"""Host-side regression tests. No camera, Picamera2 or display required."""
import argparse
import contextlib
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import importlib
awb = importlib.import_module("awbgains-rpi")
from awb_runtime import GainTimeout, gain_pair, wait_for_gains, roi_text, trial_lines, summary_lines
from awb_roi_shared import Roi


class Feed:
    def __init__(self, gains, dt=.04):
        self.gains = iter(gains)
        self.last = None
        self.time = 0.
        self.dt = dt
        self.frames = []

    def capture(self):
        self.time += self.dt
        self.last = next(self.gains, self.last)
        frame = np.full((32, 32, 3), len(self.frames), np.uint8)
        meta = {"ColourGains": self.last, "SensorTimestamp": len(self.frames)+1}
        self.frames.append(frame)
        return frame, meta

    def wait(self, **kw):
        options = dict(tolerance=1e-4, seconds=.08, frames=3, timeout=2., clock=lambda: self.time)
        options.update(kw)
        return wait_for_gains(self.capture, (1., 2.), **options)


class ConfirmationTests(unittest.TestCase):
    def test_delayed_readback_returns_matching_frame(self):
        feed = Feed([(1.05, 1.9)]*7 + [(1., 2.)]*10)
        frame, meta, diag = feed.wait()
        self.assertIs(frame, feed.frames[-1])
        self.assertEqual(tuple(meta["ColourGains"]), (1., 2.))
        self.assertGreaterEqual(len(feed.frames), 10)
        self.assertLess(diag["wait_seconds"], 1.)
        self.assertEqual(diag["discarded_frames"], len(feed.frames)-1)

    def test_transient_match_resets_time_and_count(self):
        feed = Feed([(1.,2.)]*2 + [(1.,3.)]*2 + [(1.,2.)]*10)
        _, _, d = feed.wait()
        self.assertGreaterEqual(len(feed.frames), 7)
        self.assertGreaterEqual(d["matching_frames"], 3)

    def test_nearby_simplex_point_is_not_accepted(self):
        feed = Feed([(1.05, 2.)]*100)
        with self.assertRaisesRegex(GainTimeout, "last readback"):
            feed.wait(timeout=.3)

    def test_missing_nan_wrong_length_are_not_accepted(self):
        for bad in (None, (float('nan'),2), (1,), (1,2,3)):
            with self.subTest(bad=bad), self.assertRaises(GainTimeout):
                Feed([bad]*100).wait(timeout=.3)

    def test_adjacent_float32_values_are_not_representation_error(self):
        with self.assertRaises(GainTimeout):
            Feed([(1.00000012, 1.99999988)]*20).wait(timeout=.3)

    def test_no_match_timeout_has_requested_and_applied(self):
        with self.assertRaisesRegex(GainTimeout, r"requested \(1.000000, 2.000000\).*\(1.000000, 3.000000\)"):
            Feed([(1.,3.)]*100).wait(timeout=.3)

    def test_gui_abort_propagates_before_measurement(self):
        def abort(frame):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            Feed([(1.,2.)]*10).wait(on_frame=abort)

    def test_all_wait_frames_service_ui(self):
        seen = []
        f = Feed([(1.,3.)]*3+[(1.,2.)]*10)
        f.wait(on_frame=seen.append)
        self.assertEqual(len(seen), len(f.frames))

    def test_late_capture_cannot_pass_timeout(self):
        with self.assertRaises(GainTimeout):
            Feed([(1.,2.)]*10, dt=.2).wait(timeout=.3)

    def test_duplicate_source_timestamps_not_stable(self):
        f = Feed([(1.,2.)]*20)
        def duplicate():
            frame, meta = f.capture()
            meta['SensorTimestamp'] = 1
            return frame, meta
        with self.assertRaises(GainTimeout):
            wait_for_gains(duplicate,(1,2), tolerance=1e-4, seconds=0,
                           frames=2,timeout=.3,clock=lambda:f.time)

    def test_missing_timestamp_can_use_gain_metadata(self):
        f = Feed([(1.,2.)]*20)
        def capture():
            frame, meta = f.capture()
            del meta['SensorTimestamp']
            return frame, meta
        frame, md, d = wait_for_gains(capture,(1,2), tolerance=1e-4,
                            seconds=.08,frames=3,timeout=.5,clock=lambda:f.time)
        self.assertGreaterEqual(d['matching_frames'],3)

    def test_invalid_policy(self):
        for kw in ({'tolerance':0}, {'seconds':-1}, {'frames':1}, {'timeout':.08}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                Feed([(1,2)]).wait(**kw)


class AppTests(unittest.TestCase):
    def test_original_self_test(self):
        with contextlib.redirect_stdout(io.StringIO()):
            awb.self_test()

    def test_gain_command_submitted_once_and_awb_disabled(self):
        app = awb.AWBApp.__new__(awb.AWBApp)
        class Camera:
            def set_controls(self, controls):
                self.commands.append(controls)
        app.camera = Camera()
        app.camera.commands=[]
        app.args=argparse.Namespace(gain_tolerance=1e-4,settle_s=.15,settle_frames=4,control_timeout_s=5)
        app.gui_ready=False
        app.aborted=False
        app.capture=lambda: None
        with patch.object(awb,'wait_for_gains',return_value=('frame','meta','diag')) as wait:
            self.assertEqual(app.confirmed_gains((1.2,2.3)),('frame','meta','diag'))
        self.assertEqual(app.camera.commands,[{'AwbEnable':False,'ColourGains':(1.2000000476837158,2.299999952316284)}])
        self.assertEqual(wait.call_args.kwargs['frames'],4)

    def test_array_is_owned_before_request_release(self):
        app = awb.AWBApp.__new__(awb.AWBApp)
        app.width=app.height=32
        pixels=np.full((32,32,3),67,np.uint8)
        class Request:
            def make_array(self,name): return pixels
            def get_metadata(self): return {'ColourGains':(1.,2.)}
            def release(self): pixels[:]=0
        app.camera=argparse.Namespace(capture_request=lambda:Request())
        frame, meta=app.capture()
        self.assertTrue(np.all(frame==67))
        self.assertTrue(np.all(pixels==0))

    def test_roi_preview_only_crop_scaled_original_unchanged(self):
        app=awb.AWBApp.__new__(awb.AWBApp)
        app.width,app.height=120,80
        app.roi=Roi(.25,.25,.5,.5)
        image=np.zeros((80,120,3),np.uint8)
        image[20:60,30:90]=(50,100,150)
        original=image.copy()
        def resize(patch,size,interpolation):
            self.assertEqual(patch.shape,(40,60,3))
            self.assertTrue(np.all(patch==[50,100,150]))
            self.assertEqual(size,(120,80))
            return patch.copy()
        app.cv2=argparse.Namespace(resize=resize,INTER_NEAREST=0)
        before=awb.rgb_distance(image,app.roi)
        app.measurement_view(image)
        self.assertEqual(before,awb.rgb_distance(image,app.roi))
        np.testing.assert_array_equal(original,image)

    def test_busy_preview_has_no_annotations_or_full_fov(self):
        app=awb.AWBApp.__new__(awb.AWBApp)
        app.busy=True
        shown=[]
        app.cv2=argparse.Namespace(imshow=lambda name,frame:shown.append(frame))
        crop=object()
        app.measurement_view=lambda frame:crop
        app.show(object())
        self.assertEqual(shown,[crop])

    def test_results_log_and_machine_precision(self):
        row=dict(trial=1,rgain_start=1.,bgain_start=2.,rgain_opt=1.0656193642010796,
                 bgain_opt=3.221147104251082,distance=.0841,evaluations=46,seconds=10.,
                 saturation_fraction=0.,exposure_us=32029,analogue_gain=2.,
                 optimizer_success=False,optimizer_status=2,
                 optimizer_message='Maximum number of iterations has been exceeded.',optimizer_iterations=20)
        lines=trial_lines(row)
        lines+=summary_lines([row],awb.mean_ci([row['rgain_opt']]),awb.mean_ci([row['bgain_opt']]),mode='optimize',total_seconds=12.)
        self.assertIn('Optimal rgain: 1.066',lines)
        self.assertTrue(any('Not converged' in line for line in lines))
        self.assertTrue(any('Converged trials: 0/1' in line for line in lines))
        with tempfile.TemporaryDirectory() as td:
            out=awb.save_results(Path(td),'optimize',Roi(.25,.25,.5,.5),'manual',{},[row],[],False,lines)
            data=json.loads(next(Path(td).glob('*summary.json')).read_text())
            self.assertEqual(data['trials'][0]['rgain_opt'],row['rgain_opt'])
            self.assertFalse(data['trials'][0]['optimizer_success'])
            self.assertEqual(next(Path(td).glob('*.log')).read_text(),'\n'.join(lines)+'\n')
            with out.open() as f:
                saved=next(csv.DictReader(f))
            self.assertEqual(float(saved['bgain_opt']),row['bgain_opt'])

    def test_terminal_summary_matches_known_statistics(self):
        rows=[{'distance':v,'optimizer_success':True} for v in (1.,2.,3.)]
        lines=summary_lines(rows,awb.mean_ci([1,2,3]),awb.mean_ci([2,3,4]),mode='optimize',total_seconds=215.5)
        self.assertIn('Mean  : 2.000',lines)
        self.assertIn('Median: 2.000',lines)
        self.assertIn('SEM   : 0.577',lines)
        self.assertIn('Total time elapsed: 0:03:35.500',lines)

    def test_roi_message_pixels(self):
        self.assertEqual(roi_text(Roi(.25,.25,.5,.5),960,540),'480 x 270 pixels at (240, 135)')

    def test_optimizer_measures_confirmed_frame_and_records_status(self):
        app=awb.AWBApp.__new__(awb.AWBApp)
        app.args=argparse.Namespace(trials=1,awb_seed_s=0,settle_frames=2,settle_s=0,
                    max_saturation=.01,iterations=1,tolerance=.001)
        app.camera=argparse.Namespace(set_controls=lambda c:None)
        app.last_metadata={'ColourGains':(1.,2.)}
        app.gain_min,app.gain_max=.1,8.
        app.aborted=False
        app.log_lines=[]
        app.roi=Roi(0,0,1,1)
        app.exposure_us=32029
        app.analogue_gain=2.
        app.settle=lambda **kw:None
        seen=[]
        app.ui_tick=lambda frame:seen.append(frame)
        frame=np.full((32,32,3),100,np.uint8)
        def confirmed(gains):
            return frame,{'ColourGains':tuple(gains),'ExposureTime':32020,'AnalogueGain':2.1,'SensorTimestamp':123},dict(wait_seconds=.2,discarded_frames=4,matching_frames=3)
        app.confirmed_gains=confirmed
        with contextlib.redirect_stdout(io.StringIO()) as text:
            row, evals=app.run_optimize_trial(1)
        self.assertEqual(row['distance'],0.)
        self.assertFalse(row['optimizer_success'])
        self.assertEqual(row['exposure_us'],32020)
        self.assertEqual(len(evals),6)  # 3 initial vertices + 3 fresh final rechecks
        self.assertEqual(evals[0]['sensor_timestamp_ns'],123)
        self.assertTrue(all(f is frame for f in seen))
        self.assertIn('Not converged',text.getvalue())

    def test_session_json_ignores_nonserializable_camera_config_objects(self):
        app=awb.AWBApp.__new__(awb.AWBApp)
        app.args=argparse.Namespace(camera=1,trials=2,iterations=20,settle_s=.15,
            settle_frames=4,gain_tolerance=1e-4,control_timeout_s=5,awb_seed_s=2,plots=False)
        app.width,app.height=960,540
        app.mode='optimize'
        app.roi=Roi(.25,.25,.5,.5)
        app.roi_source='manual'
        app.exposure_us=32029
        app.analogue_gain=2
        app.gain_min,app.gain_max=.1,8
        commands=[]
        app.camera=argparse.Namespace(set_controls=commands.append,
            camera_configuration=lambda:{'main':{'size':(960,540),'format':'RGB888','stride':2880},'transform':object()})
        def trial(n):
            return dict(trial=n,rgain_opt=1.1,bgain_opt=2.2,distance=.01,
                        optimizer_success=True),[]
        app.run_optimize_trial=trial
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            app.args.output=Path(td)
            app.run_trials()
            data=json.loads(next(Path(td).glob('*summary.json')).read_text())
            self.assertEqual(data['settings']['main_configuration']['size'],[960,540])
            self.assertEqual(len(data['trials']),2)
        self.assertFalse(app.busy)
        self.assertEqual(commands[-1],{'AwbEnable':False})

    def test_timeout_preserves_only_previously_completed_trials(self):
        app=awb.AWBApp.__new__(awb.AWBApp)
        app.args=argparse.Namespace(camera=1,trials=2,iterations=20,settle_s=.15,
            settle_frames=4,gain_tolerance=1e-4,control_timeout_s=5,awb_seed_s=2,plots=False)
        app.width,app.height=960,540
        app.mode='optimize'
        app.roi=Roi(.25,.25,.5,.5)
        app.roi_source='manual'
        app.exposure_us=32029
        app.analogue_gain=2
        app.gain_min,app.gain_max=.1,8
        app.camera=argparse.Namespace(set_controls=lambda c:None,
            camera_configuration=lambda:{'main':{'size':(960,540),'format':'RGB888'}})
        def trial(n):
            if n==2:
                raise GainTimeout('requested (1, 2), readback (1, 3)')
            return dict(trial=n,rgain_opt=1.1,bgain_opt=2.2,distance=.01,
                        optimizer_success=False),[]
        app.run_optimize_trial=trial
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            app.args.output=Path(td)
            app.run_trials()
            data=json.loads(next(Path(td).glob('*summary.json')).read_text())
            self.assertEqual(len(data['trials']),1)
            self.assertIn('Calibration stopped:',next(Path(td).glob('*.log')).read_text())
        self.assertFalse(app.busy)


if __name__=='__main__': unittest.main()
