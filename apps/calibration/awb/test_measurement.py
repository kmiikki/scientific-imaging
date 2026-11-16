import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import numpy as np
import importlib
awb = importlib.import_module("awbgains-rpi")
import awb_optimizer
from awb_measurement import collect_samples, make_configuration, config_record
from awb_runtime import GainTimeout
from compare_awb import compare
rgb_distance = awb.rgb_distance
from awb_roi_shared import Roi

class MeasurementTests(unittest.TestCase):
    def run_samples(self, values, gains=None, stamps=None):
        frames=[(np.full((20,20,3),v,np.uint8),dict(ColourGains=(gains or [(1,2)]*len(values))[i],
                 SensorTimestamp=(stamps or [i*10000000 for i in range(len(values))])[i])) for i,v in enumerate(values)]
        feed=iter(frames[1:])
        shown=[]
        result,frame,meta=collect_samples(frames[0],lambda:next(feed),
            lambda f:rgb_distance(f,Roi(0,0,1,1)),count=len(values),requested=(1,2),on_frame=shown.append)
        self.assertIs(frame,frames[-1][0])
        self.assertIs(meta,frames[-1][1])
        self.assertEqual(len(shown),len(values))
        return result

    def test_mean_of_distances_not_distance_of_means(self):
        r=self.run_samples([(80,100,120),(120,100,80)])
        self.assertAlmostEqual(r['distance'],80/3)
        self.assertEqual(r['rgb'],(100,100,100))
        self.assertEqual(r['distance_std'],0)
        self.assertEqual(r['sample_fps'],100)

    def test_sample_variation(self):
        r=self.run_samples([(100,100,100),(100,100,130)])
        self.assertEqual(r['distance'],10)
        self.assertAlmostEqual(r['distance_std'],14.1421356237)

    def test_gain_drift_rejected(self):
        with self.assertRaises(GainTimeout): self.run_samples([100,100],gains=[(1,2),(1,2.1)])

    def test_repeated_timestamp_rejected(self):
        with self.assertRaises(RuntimeError): self.run_samples([100,100],stamps=[10,10])

    def test_single_frame_no_fabricated_variance_or_fps(self):
        r=self.run_samples([100])
        self.assertIsNone(r['distance_std'])
        self.assertIsNone(r['sample_fps'])

    def test_missing_metadata_rejected(self):
        with self.assertRaises(GainTimeout): self.run_samples([100],gains=[None])

    def test_configuration_factory_and_equal_processing(self):
        class LC:
            ColorSpace=argparse.Namespace(Sycc=lambda:'SYCC')
            controls=argparse.Namespace(draft=argparse.Namespace(NoiseReductionModeEnum=argparse.Namespace(Off=0,Fast=1,HighQuality=2)))
        class Camera:
            def __getattr__(self,name):
                return lambda **kw:dict(factory=name,**kw)
        outputs=[]
        for mode in ('preview','still','video'):
            args=argparse.Namespace(capture_mode=mode,noise_reduction='off',fps=None,
                width=960,height=540,sensor_size=(2304,1296),sensor_bit_depth=10)
            c=make_configuration(Camera(),args,LC)
            self.assertEqual(c.pop('factory'),'create_'+mode+'_configuration')
            outputs.append(c)
        self.assertEqual(outputs[0],outputs[1])
        self.assertEqual(outputs[1],outputs[2])
        self.assertEqual(outputs[0]['sensor']['output_size'],(2304,1296))
        self.assertIsNone(outputs[0]['raw'])

    def test_enum_serialization(self):
        self.assertIsInstance(config_record({'enum':object()})['enum'],str)

    def test_requested_fps_overrides_factory_default(self):
        lc=argparse.Namespace(ColorSpace=argparse.Namespace(Sycc=lambda:'SYCC'),
            controls=argparse.Namespace(draft=argparse.Namespace(
                NoiseReductionModeEnum=argparse.Namespace(Off=0))))
        args=argparse.Namespace(capture_mode='video',noise_reduction='off',fps=40,
            width=960,height=540,sensor_size=None,sensor_bit_depth=None)
        camera=argparse.Namespace(create_video_configuration=lambda **kw:kw)
        result=make_configuration(camera,args,lc)
        self.assertEqual(result['controls']['FrameDurationLimits'],(25000,25000))

    def test_invalid_sample_count(self):
        with self.assertRaises(ValueError):
            collect_samples(None,None,None,count=0)

    def test_fresh_verification_samples_and_separate_optimizer_tolerances(self):
        app=awb.AWBApp.__new__(awb.AWBApp)
        app.args=argparse.Namespace(trials=1,awb_seed_s=0,settle_frames=2,settle_s=0,
            max_saturation=.01,iterations=1,tolerance=.001,gain_xtol=.003,
            distance_ftol=.2,samples=3,verify_frames=4,initial_gains=(1,2))
        app.camera=argparse.Namespace(set_controls=lambda c:None)
        app.gain_min,app.gain_max=.1,8
        app.aborted=False
        app.gui_ready=False
        app.log_lines=[]
        app.roi=Roi(0,0,1,1)
        app.settle=lambda **kw:None
        app.ui_tick=lambda frame:None
        state={'timestamp':0,'gains':None}
        confirmations=[]
        def capture():
            state['timestamp']+=10000000
            return np.full((32,32,3),(90,100,110),np.uint8),dict(
                ColourGains=state['gains'],SensorTimestamp=state['timestamp'],
                ExposureTime=9000,AnalogueGain=2)
        def confirmed(gains):
            state['gains']=tuple(gains)
            confirmations.append(tuple(gains))
            frame,meta=capture()
            return frame,meta,dict(wait_seconds=.2,discarded_frames=4,matching_frames=3)
        app.capture=capture
        app.confirmed_gains=confirmed
        with patch.object(awb_optimizer.optimize,'minimize',wraps=awb_optimizer.optimize.minimize) as minimize:
            with contextlib.redirect_stdout(io.StringIO()):
                row,evals=app.run_optimize_trial(1)
        self.assertEqual(minimize.call_args.kwargs['options']['xatol'],.003)
        self.assertEqual(minimize.call_args.kwargs['options']['fatol'],.2)
        self.assertEqual(len(evals),6)
        self.assertTrue(all(e['sample_count']==3 for e in evals))
        self.assertEqual(row['verify_samples'],4)
        self.assertEqual(confirmations[-1],(row['rgain_opt'],row['bgain_opt']))
        self.assertGreater(row['verification_samples'][0]['sensor_timestamp_ns'],
                           evals[-1]['samples'][-1]['sensor_timestamp_ns'])
        with tempfile.TemporaryDirectory() as td:
            awb.save_results(Path(td),'optimize',app.roi,'manual',{},[row],evals,False)
            samples=[json.loads(s) for s in next(Path(td).glob('*samples.jsonl')).read_text().splitlines()]
            self.assertEqual(len(samples),22)
            self.assertEqual(sum(s['phase']=='verification' for s in samples),4)
            self.assertTrue(all(s['exposure_us']==9000 for s in samples))
            summary=json.loads(next(Path(td).glob('*summary.json')).read_text())
            self.assertFalse(summary['trials'][0]['optimizer_success'])

    def test_cli_defaults_and_exposure_conversion(self):
        with patch('sys.argv',['awbgains-rpi.py','--exposure-ms','15.6','--capture-mode','video',
                              '--gain-xtol','.002','--distance-ftol','.1']), patch.object(awb,'AWBApp') as app:
            awb.main()
        args=app.call_args.args[0]
        self.assertEqual(args.exposure_us,15600)
        self.assertEqual(args.gain_xtol,.002)
        self.assertEqual(args.distance_ftol,.1)
        self.assertEqual(args.samples,3)
        self.assertEqual(args.verify_frames,10)
        app.return_value.close.assert_called_once()

    def test_invalid_cli_options_rejected_before_camera(self):
        for argv in (['--samples','0'], ['--verify-frames','1'], ['--fps','nan'],
                     ['--sensor-size','2304x1296'], ['--initial-gains','1,nan'],
                     ['--exposure-ms','20','--exposure-us','20000']):
            with self.subTest(argv=argv), patch('sys.argv',['awbgains-rpi.py']+argv), \
                 patch.object(awb,'AWBApp') as app, contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit): awb.main()
                app.assert_not_called()

    def test_compare_flags_geometry_and_settings(self):
        a=dict(settings={'camera':1,'exposure_us':20000},trials=[],roi_normalized={'x':0})
        b=dict(settings={'camera':1,'exposure_us':30000},trials=[],roi_normalized={'x':.1})
        w=compare(a,b)
        self.assertTrue(any('exposure_us' in v for v in w))
        self.assertIn('Different ROI geometry',w)
        self.assertTrue(any('FOV' in v for v in w))

if __name__=='__main__': unittest.main()
