import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch
import unittest
import numpy as np
import cv2

ROOT=Path(__file__).resolve().parents[1]
APPS=ROOT/'apps/calibration/camera-characterization'
spec=importlib.util.spec_from_file_location('preview_test',APPS/'campreview-usb.py')
p=importlib.util.module_from_spec(spec);sys.modules[spec.name]=p;spec.loader.exec_module(p)
spec=importlib.util.spec_from_file_location('config_test',APPS/'camera-config.py')
c=importlib.util.module_from_spec(spec);sys.modules[spec.name]=c;spec.loader.exec_module(c)

# Use the existing public schema builder instead of a missing adjacent test module.
from camera_common import create_config
CAMERA={'key':'1234:5678'}
def config():
    tree=create_config('usb',cameras={CAMERA['key']:{'name':'Fixture camera','white_balance':{'auto':False,'ct_k':5000}}})
    tree['capture']={}
    return tree

class Tests(unittest.TestCase):
    def test_interactive_camera_selection(self):
        from argparse import Namespace
        cameras=[{'key':'32e4:5234','name':'GS','serial':'a','device':'/dev/video0'}, {'key':'046d:082d','name':'C920','serial':'b','device':'/dev/video2'}]
        args=Namespace(interactive=True,camera=None,device=None,camera_number=None)
        with patch.object(sys.stdin,'isatty',return_value=True),patch('builtins.input',side_effect=['3','bad','2']),patch('builtins.print'):
            self.assertEqual(p.choose_preview_camera(cameras,args),cameras[1])
        with patch.object(sys.stdin,'isatty',return_value=True),patch('builtins.input',return_value=''),patch('builtins.print'):
            self.assertEqual(p.choose_preview_camera(cameras,args),cameras[0])
        args.device='b'
        with patch.object(sys.stdin,'isatty',return_value=True),patch('builtins.input',return_value=''),patch('builtins.print'):
            self.assertEqual(p.choose_preview_camera(cameras,args),cameras[1])

    def test_camera_selection_errors_and_no_prompt(self):
        from argparse import Namespace
        args=Namespace(interactive=True,camera=None,device=None,camera_number=None)
        cameras=[{'key':'32e4:5234','name':'GS','device':'/dev/video0'}]
        with self.assertRaisesRegex(RuntimeError,'No matching'):p.choose_preview_camera([],args)
        with patch.object(sys.stdin,'isatty',return_value=False):
            with self.assertRaisesRegex(RuntimeError,'interactive terminal'):p.choose_preview_camera(cameras,args)
        args.interactive=False
        with patch('builtins.input',side_effect=AssertionError('unexpected prompt')):
            self.assertEqual(p.choose_preview_camera(cameras,args),cameras[0])

    def render(self,frame,bounds,roi_view,rotate):
        with patch.object(p,'fit_image',side_effect=lambda image,*size:image):
            return p.draw_preview(frame,bounds,roi_enabled=True,roi_view=roi_view,roi_description='test',capture=p.CaptureMode('YUYV',20,12,30,False),live=p.LiveControls(),auto_exposure_info=None,auto_wb_info=None,show_text=False,rotate=rotate)

    def test_fov_frame_and_marker_rotate_together(self):
        frame=np.full((12,20,3),100,np.uint8)
        baseline=self.render(frame,(2,4,8,6),False,0)
        for degrees in (90,180,270):
            result=self.render(frame,(2,4,8,6),False,degrees)
            np.testing.assert_array_equal(result,np.rot90(baseline,-degrees//90))

    def test_roi_view_rotates_after_crop(self):
        frame=np.arange(12*20*3,dtype=np.uint8).reshape(12,20,3)
        result=self.render(frame,(2,4,8,6),True,90)
        np.testing.assert_array_equal(result,np.rot90(frame[4:10,2:10],-1))

    def test_config_rotate_preserves_other_capture_sections(self):
        tree=config();tree['capture']['video']={'codec':'ffv1'}
        args=c.build_parser().parse_args(['usb','--camera',CAMERA['key'],'-r','270'])
        c._apply_field_args(tree,args)
        self.assertEqual(tree['cameras'][CAMERA['key']]['transforms']['rotate'],270)
        self.assertEqual(tree['capture']['video']['codec'],'ffv1')

    def test_config_wb_method_change(self):
        from camera_common import validate_config
        tree=config()
        args=c.build_parser().parse_args(['usb','--camera',CAMERA['key'],'--rgain','1.5','--bgain','1.2'])
        c._apply_field_args(tree,args)
        validate_config(tree,'usb',resolved=True)
        self.assertNotIn('ct_k',tree['cameras'][CAMERA['key']]['white_balance'])

if __name__=='__main__':unittest.main()
