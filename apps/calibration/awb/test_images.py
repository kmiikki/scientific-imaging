"""Trial PNG provenance, native-pixel integrity and save-failure regression tests."""
import argparse
import contextlib
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import cv2
import numpy as np
import importlib
awb = importlib.import_module("awbgains-rpi")
from awb_images import save_trial_images
from awb_roi_shared import Roi
from awb_runtime import control_gains


class ImageTests(unittest.TestCase):
    def setUp(self):
        self.frame=np.full((100,160,3),(60,100,140),np.uint8)
        self.roi=Roi(.25,.25,.5,.5)
        self.sample=dict(sample=10,applied_rgain=1.,applied_bgain=2.,sensor_timestamp_ns=123456789,
                         exposure_us=35000,analogue_gain=2.,r_mean=140.,g_mean=100.,b_mean=60.,distance=160/3)

    def test_lossless_native_roi_and_same_frame_reference(self):
        original=self.frame.copy()
        with tempfile.TemporaryDirectory() as td:
            info=save_trial_images(Path(td)/'awbgains-demo',1,self.frame,self.roi,self.sample,
                                   phase='verification',requested=(1,2))
            self.assertEqual(info['errors'],{})
            self.assertEqual(info['files']['roi'],'awbgains-demo-trial-0001-roi.png')
            plain=cv2.imread(str(Path(td)/info['files']['roi']))
            split=cv2.imread(str(Path(td)/info['files']['roi-reference']))
            np.testing.assert_array_equal(plain,self.frame[25:75,40:120])
            self.assertEqual(plain.shape,(50,80,3))
            self.assertEqual(split.shape,(114,160,3))
            np.testing.assert_array_equal(split[42:92,:80],plain)
            np.testing.assert_array_equal(split[42:92,80:],np.full_like(plain,100))
            self.assertEqual(info['reference_geometry']['gray_mean'],100)
            self.assertEqual(info['sensor_timestamp_ns'],123456789)
            self.assertEqual(info['sample'],10)
            self.assertEqual(info['applied_colour_gains'],[1.,2.])
            self.assertEqual(info['distance'],160/3)
            self.assertFalse(Path(info['files']['roi']).is_absolute())
        np.testing.assert_array_equal(self.frame,original)

    def test_saved_trial_png_has_exposure_and_dimensions_of_its_pixels(self):
        from PIL import Image
        app = awb.AWBApp.__new__(awb.AWBApp)
        app.cv2, app.roi, app.log_lines = cv2, self.roi, []
        app.camera_identity = {'model': 'imx708'}
        app.attribution = 'Aino', 'Team'
        actual = dict(ExposureTime=35000, AnalogueGain=2., SensorTimestamp=123456789,
                      frame_received_at='2026-12-10T12:15:00+02:00')
        row = dict(trial=1)
        with tempfile.TemporaryDirectory() as td:
            app.session_stem = Path(td) / 'awb-trial'
            app.save_trial_snapshot(row, self.frame, self.sample, phase='verification',
                                    requested=(1, 2), actual=actual)
            for key, size in (('roi_image', (80, 50)), ('roi_reference_image', (160, 114))):
                with Image.open(Path(td) / row[key]) as image:
                    self.assertEqual(image.info['Author'], 'Aino')
                    exif = image.getexif()
                    self.assertEqual(exif[272], 'imx708')
                    values = exif.get_ifd(34665)
                    self.assertEqual((values[40962], values[40963]), size)
                    self.assertAlmostEqual(float(values[33434]), .035)

    def test_wrong_manual_gains_rejected_without_files(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(ValueError,'ColourGains'):
                save_trial_images(Path(td)/'test',1,self.frame,self.roi,self.sample,
                                  phase='verification',requested=(1,2.00001))
            self.assertEqual(list(Path(td).iterdir()),[])

    def test_auto_records_actual_frame_gains_not_trial_mean(self):
        with tempfile.TemporaryDirectory() as td:
            info=save_trial_images(Path(td)/'test',1,self.frame,self.roi,self.sample,phase='auto_measurement')
            self.assertIsNone(info['requested_colour_gains'])
            self.assertEqual(info['applied_colour_gains'],[1.,2.])

    def test_encoding_failures_are_explicit(self):
        with tempfile.TemporaryDirectory() as td,patch.object(cv2,'imencode',return_value=(False,None)):
            info=save_trial_images(Path(td)/'test',1,self.frame,self.roi,self.sample,phase='verification')
            self.assertEqual(info['files'],{})
            self.assertEqual(len(info['errors']),2)
            self.assertEqual(list(Path(td).iterdir()),[])

    def test_existing_file_never_overwritten(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'test-trial-0001-roi.png'
            path.write_bytes(b'existing')
            info=save_trial_images(Path(td)/'test',1,self.frame,self.roi,self.sample,phase='verification')
            self.assertEqual(path.read_bytes(),b'existing')
            self.assertIn('roi',info['errors'])
            self.assertIn('roi-reference',info['files'])

    def test_failed_image_does_not_discard_trial(self):
        app=awb.AWBApp.__new__(awb.AWBApp)
        app.session_stem=Path('unused'); app.cv2=cv2; app.roi=self.roi; app.log_lines=[]
        row=dict(trial=1,distance=.123,rgain_opt=1.,bgain_opt=2.)
        with patch.object(awb,'save_trial_images',side_effect=OSError('test disk error')),contextlib.redirect_stdout(io.StringIO()):
            app.save_trial_snapshot(row,self.frame,self.sample,phase='verification',requested=(1,2))
        self.assertEqual(row['distance'],.123)
        self.assertEqual(row['image_capture']['errors']['snapshot'],'test disk error')
        self.assertTrue(any('numerical results retained' in s for s in app.log_lines))

    def test_optimizer_uses_last_verification_frame_no_extra_capture(self):
        app=awb.AWBApp.__new__(awb.AWBApp)
        app.args=argparse.Namespace(trials=1,awb_seed_s=0,settle_frames=2,settle_s=0,
            max_saturation=.01,iterations=1,tolerance=.001,gain_xtol=.003,
            distance_ftol=.2,samples=3,verify_frames=4,initial_gains=(1,2))
        app.cv2=cv2
        app.camera=argparse.Namespace(set_controls=lambda c:None)
        app.gain_min,app.gain_max=.1,8
        app.aborted=False; app.gui_ready=False; app.log_lines=[]
        app.roi=Roi(.25,.25,.5,.5)
        app.settle=lambda **kw:None; app.ui_tick=lambda frame:None
        state={'n':0,'gains':None}
        frames=[]
        def capture():
            state['n']+=1
            frame=np.full((40,60,3),(state['n'],80,100),np.uint8)
            frames.append(frame)
            return frame,dict(ColourGains=state['gains'],SensorTimestamp=state['n']*10000000,
                              ExposureTime=35000,AnalogueGain=2.)
        def confirmed(gains):
            state['gains']=control_gains(gains)
            frame,meta=capture()
            return frame,meta,dict(wait_seconds=.2,discarded_frames=4,matching_frames=3)
        app.capture=capture; app.confirmed_gains=confirmed
        with tempfile.TemporaryDirectory() as td,contextlib.redirect_stdout(io.StringIO()):
            app.session_stem=Path(td)/'awbgains-same-stem'
            row,evaluations=app.run_optimize_trial(1)
            self.assertEqual(state['n'],22)  # six 3-frame evaluations + 4 verification frames
            info=row['image_capture']
            self.assertEqual(info['sample'],4)
            self.assertEqual(info['sensor_timestamp_ns'],row['verification_samples'][-1]['sensor_timestamp_ns'])
            self.assertEqual(info['distance'],row['verification_samples'][-1]['distance'])
            image=cv2.imread(str(Path(td)/row['roi_image']))
            np.testing.assert_array_equal(image,frames[-1][10:30,15:45])
            self.assertEqual(info['requested_colour_gains'],[row['rgain_opt'],row['bgain_opt']])
            out=awb.save_results(Path(td),'optimize',app.roi,'manual',{},[row],evaluations,False,
                                 stem_name=app.session_stem.name)
            self.assertEqual(out.name,'awbgains-same-stem-trials.csv')
            summary=json.loads((Path(td)/'awbgains-same-stem-summary.json').read_text())
            self.assertEqual(summary['trials'][0]['image_capture'],info)
            with out.open() as f: saved=next(csv.DictReader(f))
            self.assertEqual(saved['roi_image'],row['roi_image'])
            self.assertEqual(saved['roi_reference_image'],row['roi_reference_image'])

    def test_interrupt_while_saving_keeps_completed_numeric_trial(self):
        app=awb.AWBApp.__new__(awb.AWBApp)
        app.session_stem=Path('unused'); app.cv2=cv2; app.roi=self.roi; app.log_lines=[]
        app.aborted=False
        row=dict(trial=1,distance=.123)
        with patch.object(awb,'save_trial_images',side_effect=KeyboardInterrupt),contextlib.redirect_stdout(io.StringIO()):
            app.save_trial_snapshot(row,self.frame,self.sample,phase='verification',requested=(1,2))
        self.assertTrue(app.aborted)
        self.assertEqual(row['distance'],.123)
        self.assertIn('Interrupted',row['image_capture']['errors']['snapshot'])


if __name__=='__main__': unittest.main()
