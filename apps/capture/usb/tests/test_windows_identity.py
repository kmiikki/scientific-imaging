import unittest
from unittest.mock import patch
from camera_shared.backends.usb import camera_usb_windows as win
from camera_shared.backends.usb.acquisition import select_camera

class WindowsIdentityTests(unittest.TestCase):
    def setUp(self):
        self.ir={'key':'04f2:b73b','usb_interface':'02','instance_id':r'USB\VID_04F2&PID_B73B&MI_02\6&ABC&0&0002'}
        self.hd={'key':'04f2:b73b','usb_interface':'00','instance_id':r'USB\VID_04F2&PID_B73B&MI_00\6&ABC&0&0000'}
        self.other=dict(self.hd,instance_id=self.hd['instance_id'].replace('ABC','DEF'))
        self.items=[]
        for i,camera in enumerate([self.ir,self.hd,self.other]):
            path='@device_pnp_\\\\?\\'+camera['instance_id'].lower().replace('\\','#')+'#{guid}\\global'
            self.items.append(dict(index=i,name='Identical friendly name',alternative_name=path,device_path=path,
                              video_proc_amp={'white_balance':{'default_value':4000+i}},camera_control={}))
    def test_composite_ir_and_hd_share_key_but_select_separately(self):
        with patch('camera_shared.backends.usb.acquisition.sys.platform','win32'),patch('camera_shared.backends.usb.camera_usb.discover_cameras',return_value=[self.ir,self.hd]):
            self.assertEqual(select_camera({'instance_id':self.hd['instance_id']}),self.hd)
        self.assertEqual(win._select_physical_device(self.hd,self.items,'alternative_name')['index'],1)
    def test_same_vid_pid_and_interface_still_use_full_instance(self):
        self.assertEqual(win._select_physical_device(self.other,self.items,'alternative_name')['index'],2)
        with patch.object(win,'_query_directshow_capabilities',return_value=self.items):
            caps=win.get_control_capabilities(self.other)
        self.assertEqual(caps['device_path'],self.items[2]['device_path'])
        self.assertEqual(caps['white_balance_temperature']['default_value'],4002)
    def test_missing_instance_never_falls_back_to_other_device(self):
        missing=dict(self.hd,instance_id=self.hd['instance_id'].replace('ABC','GONE'))
        self.assertIsNone(win._select_physical_device(missing,self.items,'alternative_name'))
    def test_legacy_key_interface_requires_unique_target(self):
        with self.assertRaisesRegex(ValueError,'Ambiguous'):
            win._select_physical_device({'key':'04f2:b73b','usb_interface':'00'},self.items,'device_path')
        self.assertEqual(win._select_physical_device({'key':'04f2:b73b','usb_interface':'02'},self.items,'device_path')['index'],0)
    def test_duplicate_monikers_are_rejected(self):
        with self.assertRaises(ValueError):win._select_physical_device(self.hd,[self.items[1]]*2,'device_path')
