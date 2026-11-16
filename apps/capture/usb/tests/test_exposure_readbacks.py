import unittest
from camera_shared.controls import ExposureReadbackTracker


class ExposureReadbacks(unittest.TestCase):
    def test_steps_and_revisited_settings(self):
        tracker = ExposureReadbackTracker()
        config = {'camera':1,'sensor':[1536,864,10],'frame_limits':[50000,50000]}
        def observe(req,rep):
            return tracker.observe(config,req,rep,phase='measurement',verified=True)
        self.assertTrue(observe(995,994)['new_setting'])
        for request in (996,1000,1012):
            result=observe(request,994)
            self.assertFalse(result['new_setting'])
            self.assertTrue(result['different_request_same_setting'])
            self.assertTrue(result['same_as_previous'])
        self.assertTrue(observe(1013,1012)['new_setting'])
        self.assertFalse(observe(995,994)['new_setting'])
        self.assertFalse(observe(1013,1012)['same_as_previous'])

    def test_each_capture_control_change_resets(self):
        base={'camera':1,'sensor':[1536,864,10],'size':[1280,720],
              'frame_limits':[50000,50000],'gain':1.5,'wb':[1.,2.],'lens':1.}
        for field,value in [('camera',0),('sensor',[2304,1296,10]),('size',[640,480]),
                            ('frame_limits',[100000,100000]),('gain',2.),('wb',[2.,2.]),('lens',0.)]:
            tracker=ExposureReadbackTracker()
            tracker.observe(base,1000,994,phase='measurement',verified=True)
            result=tracker.observe(dict(base,**{field:value}),1000,994,phase='measurement',verified=True)
            self.assertTrue(result['new_setting']);self.assertEqual(result['generation'],2)
            self.assertEqual(tracker.observations,1)

    def test_mutated_identity_and_key_order(self):
        t=ExposureReadbackTracker();cfg={'sensor':[10,20],'camera':1}
        a=t.observe(cfg,1000,994,phase='measurement',verified=True)
        b=t.observe({'camera':1,'sensor':[10,20]},1001,994,phase='measurement',verified=True)
        self.assertEqual(a['configuration_id'],b['configuration_id'])
        cfg['sensor'][0]=30
        self.assertTrue(t.observe(cfg,1000,994,phase='measurement',verified=True)['new_setting'])

    def test_only_confirmed_measurements_enter(self):
        t=ExposureReadbackTracker()
        for phase,verified in [('fence',True),('measurement',False),('startup',True)]:
            self.assertIsNone(t.observe({},1000,994,phase=phase,verified=verified))
        self.assertEqual(t.observations,0);self.assertEqual(t.generation,0)
        self.assertTrue(t.observe({},1000,994,phase='measurement',verified=True)['new_setting'])

    def test_integer_units(self):
        for bad in (0,-1,1.2,True,float('nan'),None):
            with self.assertRaises(ValueError):
                ExposureReadbackTracker().observe({},1000,bad,phase='measurement',verified=True)
