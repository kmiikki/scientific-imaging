from copy import deepcopy
import unittest
from unittest.mock import patch
from camera_shared.control_prompts import numeric_spec
from tlcam.interactive import setup
import test_interactive as it
from test_interactive import CAMERA, MODES

class NumericSpecTests(unittest.TestCase):
    def test_native_default_is_preferred_to_current_value(self):
        s=numeric_spec('Color temperature',{'min':2500,'max':10000,'default_value':4500,'value':5000},unit='K')
        self.assertEqual(s['default'],4500)
        self.assertEqual(s['label'],'Color temperature (2500..10000 K)')

class WindowsPromptsTests(unittest.TestCase):
    setUp=it.SetupTests.setUp
    tearDown=it.SetupTests.tearDown
    def test_ct_only_has_no_mode_prompt_and_uses_native_default_and_limits(self):
        caps={'exposure':{'min':-13,'max':-1,'default_value':-7},
              'white_balance_temperature':{'min':2500,'max':10000,'default_value':4500,'value':5000,'step':50}}
        answers=iter(['2400','2700'])
        def read(prompt):
            self.prompts.append(prompt)
            if prompt.startswith('Color temperature'):return next(answers)
            return ''
        with patch('tlcam.interactive.sys.platform','win32'),patch('tlcam.interactive.usb.discover_cameras',return_value=[CAMERA]),patch('tlcam.interactive.usb.get_modes',return_value=MODES),patch('camera_shared.backends.usb.camera_usb_windows.get_control_capabilities',return_value=caps):
            r=setup(self.resolved,read=read,write=self.output.append)
        self.assertFalse(any(p.startswith('Manual white balance') for p in self.prompts))
        self.assertIn('Color temperature (2500..10000 K) [4500]: ',self.prompts)
        self.assertTrue(any('Invalid value' in x for x in self.output))
        self.assertEqual(r.settings['camera']['settings']['white_balance']['ct_k'],2700)
        self.assertEqual(r.settings['camera']['settings']['exposure']['exposure_ms'],7.8125)

    def test_linux_channel_gains_have_ranges_and_multiple_methods_offer_choice(self):
        from test_interactive import CONTROLS
        controls=deepcopy(CONTROLS)
        controls.update(red_balance={'min':1,'max':255,'step':1,'default':100},
                        blue_balance={'min':2,'max':200,'step':1,'default':90})
        def read(prompt):
            self.prompts.append(prompt)
            return 'gains' if prompt.startswith('Manual white balance') else ''
        with patch('tlcam.interactive.sys.platform','linux'),patch('tlcam.interactive.usb.discover_cameras',return_value=[CAMERA]),patch('tlcam.interactive.usb.get_modes',return_value=MODES),patch('tlcam.interactive.usb.get_controls',return_value=controls):
            r=setup(self.resolved,read=read,write=self.output.append)
        self.assertTrue(any('Manual white balance (ct/gains)' in p for p in self.prompts))
        self.assertIn('rgain (1..255 native units) [100]: ',self.prompts)
        self.assertIn('bgain (2..200 native units) [90]: ',self.prompts)
        self.assertEqual(r.settings['camera']['settings']['white_balance']['rgain'],100)
