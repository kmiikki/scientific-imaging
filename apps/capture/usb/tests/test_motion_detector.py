import json
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
import tempfile
import unittest
import numpy as np
from camera_shared.motion import MotionConfig,MotionDetector,MotionProducer,load_resources
from camera_shared.roi_common import create_roi
from capture_common.program.model import TriggerDefinition


def config(**kw):return MotionConfig.from_dict(dict(analysis_width=16,blur_kernel=1,**kw))
def frame(n=0):return np.full((12,16,3),n,np.uint8)
def trigger(name='m',ref='d'):return TriggerDefinition(name,'motion',{'detector_ref':ref,'emit':'onset'}, {})


class DetectorTests(unittest.TestCase):
    def setUp(self):self.d=MotionDetector(config());self.i=0;self.t=0
    def see(self,value,advance=200000000):
        self.i+=1;self.t+=advance
        return self.d.observe(frame(value),self.i,self.t)
    def test_initial_reference(self):
        o=self.see(0);self.assertEqual(o.result,'NOT_EVALUATED');self.assertFalse(o.onset)
    def test_no_change(self):self.see(0);self.assertEqual(self.see(0).result,'NO_MOTION')
    def test_noise_one_frame(self):self.see(0);self.assertFalse(self.see(255).onset)
    def test_qualified_once(self):
        self.see(0);self.see(255);self.assertTrue(self.see(0).onset)
        self.assertFalse(self.see(255).onset);self.assertEqual(self.d.state,'MOTION')
    def test_rearm_second_onset(self):
        self.see(0);self.see(255);self.see(0);self.assertEqual(self.see(0).result,'NO_MOTION')
        self.see(255);self.assertTrue(self.see(0).onset)
    def test_invalid_no_rearm(self):
        self.see(0);self.see(255);self.see(0)
        o=self.d.observe(None,99,self.t+200000000)
        self.assertEqual((o.result,o.state_after),('NOT_EVALUATED','MOTION'))
    def test_duplicate_no_rearm(self):
        self.see(0);self.see(255);self.see(0)
        self.assertEqual(self.d.observe(frame(),self.i,self.t).result,'NOT_EVALUATED');self.assertEqual(self.d.state,'MOTION')
    def test_decimation(self):
        self.see(0);o=self.see(255,1);self.assertEqual(o.reason,'rate_decimated');self.assertEqual(self.d.count,0)
    def test_reset(self):
        self.see(0);self.see(255);self.see(0);self.d.reset()
        self.assertEqual(self.d.state,'NO_MOTION');self.assertFalse(self.see(255).onset)
    def test_long_gap_no_false_onset_or_rearm(self):
        self.see(0);self.see(255);self.see(0)
        o=self.see(255,3000000000);self.assertEqual(o.result,'NOT_EVALUATED');self.assertEqual(o.state_after,'MOTION')
        self.assertFalse(self.see(0).onset)
    def test_backward_clock(self):
        self.see(0)
        with self.assertRaises(ValueError):self.d.observe(frame(),99,0)
    def test_roi_outside_ignored(self):
        roi=create_roi(16,12,4,2,8,6,arbitrary_dimensions=True,adjustment='none')
        d=MotionDetector(config(roi=roi));d.observe(frame(),1,0)
        a=frame();a[:2]=255
        self.assertEqual(d.observe(a,2,200000000).metric,0)
    def test_roi_inside_qualifies(self):
        roi=create_roi(16,12,4,2,8,6,arbitrary_dimensions=True,adjustment='none')
        d=MotionDetector(config(roi=roi,consecutive_frames=1));d.observe(frame(),1,0)
        a=frame();a[2:8,4:12]=255
        self.assertTrue(d.observe(a,2,200000000).onset)
    def test_exact_roi_not_scaled_coordinates(self):
        roi=create_roi(64,48,20,10,24,18,arbitrary_dimensions=True,adjustment='none')
        d=MotionDetector(config(roi=roi));a=np.zeros((48,64,3),np.uint8);d.observe(a,1,0)
        self.assertEqual(d.reference.shape,(12,16))
    def test_resize_deterministic(self):
        a=np.arange(48*64*3,dtype=np.uint8).reshape(48,64,3)
        d=MotionDetector(config());self.d.observe(a,1,0);d.observe(a,1,0)
        np.testing.assert_array_equal(d.reference,self.d.reference)
    def test_gray_input(self):
        self.d.observe(np.zeros((12,16),np.uint8),1,0);self.assertEqual(self.d.reference.shape,(12,16))
    def test_bounded_memory(self):
        for i in range(200):self.see(255 if i%2 else 0)
        self.assertEqual(self.d.reference.nbytes,192);self.assertLessEqual(self.d.count,2)
    def test_shared_producer_onset_identity(self):
        p=MotionProducer({'d':config()});p.arm(('exec','p',1,1),[trigger()])
        for i,n in enumerate((0,255,0)):out=p.observe(frame(n),i,i*200000000)
        self.assertEqual(out[0].binding,('exec','p',1,1));self.assertEqual(out[0].trigger_id,'m')
    def test_producer_generation_reset(self):
        p=MotionProducer({'d':config()});p.arm(('exec','p',1,1),[trigger()]);p.observe(frame(),1,0)
        p.arm(('exec','q',2,1),[trigger()]);self.assertFalse(p.observe(frame(255),2,200000000))
    def test_disarm_no_analysis(self):
        p=MotionProducer({'d':config()});p.arm(('exec','p',1,1),[trigger()]);p.disarm()
        self.assertEqual(p.observe(frame(),1,0),());self.assertFalse(p.due(0))
    def test_shared_resource_single_analysis(self):
        p=MotionProducer({'d':config()});p.arm(('e','p',1,1),[trigger(),trigger('m2')])
        self.assertEqual(len(p.detectors),1)
    def test_config_hash_identity(self):self.assertEqual(config().sha256,config().sha256)
    def test_config_hash_change(self):self.assertNotEqual(config().sha256,config(pixel_threshold=21).sha256)


class ConfigTests(unittest.TestCase):
    def test_bad_fps(self):
        for v in (0,11,True,float('nan'),float('inf'),'5'):
            with self.subTest(v=v),self.assertRaises(ValueError):config(analysis_fps=v)
    def test_fraction(self):
        for v in (0,2,True):
            with self.subTest(v=v),self.assertRaises(ValueError):config(changed_fraction_threshold=v)
    def test_bad_width(self):
        with self.assertRaises(ValueError):MotionConfig.from_dict({'analysis_width':15})
    def test_bad_kernel(self):
        with self.assertRaises(ValueError):MotionConfig.from_dict({'blur_kernel':2})
    def test_bad_count(self):
        with self.assertRaises(ValueError):config(consecutive_frames=0)
    def test_bad_reference(self):
        with self.assertRaises(ValueError):config(reference_mode='adaptive')
    def test_unknown_field(self):
        with self.assertRaises(ValueError):config(hold=5)
    def test_roi_source_mismatch(self):
        c=config(roi=create_roi(32,24,0,0,16,12))
        with self.assertRaises(ValueError):c.validate_geometry(16,12)
    def test_loader(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'r.json';p.write_text(json.dumps({'format':'motion-detectors','version':1,'detectors':{'d':{}}}))
            self.assertEqual(load_resources(p)['d'].analysis_fps,5)
    def test_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'r.json';p.write_text('{"format":"motion-detectors","format":"x"}')
            with self.assertRaises(ValueError):load_resources(p)
    def test_resource_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'r.json';p.write_text(' '*65537)
            with self.assertRaises(ValueError):load_resources(p)
    def test_immutable_config(self):
        from dataclasses import FrozenInstanceError
        with self.assertRaises(FrozenInstanceError):config().analysis_width=10
    def test_evidence_immutable(self):
        p=MotionProducer({'d':config()});p.arm(('e','p',1,1),[trigger()]);p.observe(frame(),1,0)
        with self.assertRaises(TypeError):p.last['d']['config']['pixel_threshold']=1


class AdditionalTests(unittest.TestCase):
    def test_direct_constructor_validation(self):
        with self.assertRaises(ValueError):MotionConfig(analysis_fps=True)
    def test_resource_roi_load_uses_existing_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'r.json';roi=create_roi(16,12,4,2,8,6,arbitrary_dimensions=True,adjustment='none')
            p.write_text(json.dumps(dict(format='motion-detectors',version=1,detectors={'d':{'roi':roi}})))
            c=load_resources(p)['d'];self.assertEqual(c.validate_geometry(16,12),(4,2,8,6))
    def test_config_change_is_new_reference(self):
        a=MotionDetector(config());a.observe(frame(),1,0)
        b=MotionDetector(config(pixel_threshold=40));self.assertFalse(b.observe(frame(255),2,200000000).onset)
    def test_not_evaluated_preserves_qualification(self):
        a=MotionDetector(config());a.observe(frame(),1,0);a.observe(frame(255),2,200000000)
        a.observe(None,3,400000000);self.assertEqual(a.count,1)
        self.assertTrue(a.observe(frame(),4,600000000).onset)
    def test_no_upscale(self):
        a=MotionDetector(MotionConfig());o=a.observe(frame(),1,0);self.assertEqual(o.analysis_size,(16,12))

    def test_resource_count_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'r.json';p.write_text(json.dumps(dict(format='motion-detectors',version=1,detectors={str(i):{} for i in range(9)})))
            with self.assertRaises(ValueError):load_resources(p)
    def test_nonfinite_loader_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'r.json';p.write_text('{"format":"motion-detectors","version":1,"detectors":{"d":{"analysis_fps":NaN}}}')
            with self.assertRaises(ValueError):load_resources(p)
