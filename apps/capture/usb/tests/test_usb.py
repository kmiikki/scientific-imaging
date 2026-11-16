"""Exercise the actual worker's OpenCV/V4L2 integration with a driver double."""
from copy import deepcopy
import unittest
from unittest.mock import patch
from camera_shared.backends.usb.acquisition import _worker, select_camera
try:
    import cv2
    import numpy as np
    HAS_IMAGES=True
except ImportError:
    HAS_IMAGES=False


class Pipe:
    def __init__(self):self.commands=iter(['frame','readback','close']);self.sent=[];self.closed=False
    def send(self,x):self.sent.append(x)
    def poll(self):return True
    def recv(self):return next(self.commands)
    def close(self):self.closed=True


@unittest.skipUnless(HAS_IMAGES,'Capture dependencies required')
class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.props={cv2.CAP_PROP_FRAME_WIDTH:16,cv2.CAP_PROP_FRAME_HEIGHT:12,cv2.CAP_PROP_FPS:30,cv2.CAP_PROP_FOURCC:cv2.VideoWriter_fourcc(*'YUYV')}
        self.released=False
        self.controls={'auto_exposure':{'value':1,'menu':{1:'Manual Mode',3:'Aperture Priority Mode'}},
            'exposure_time_absolute':{'value':200,'min':1,'max':10000,'step':1},'white_balance_automatic':{'value':1,'min':0,'max':1}}
        self.settings={'resolution':{'width':16,'height':12},'stream':{'fourcc':'YUYV','fps':30},'exposure':{'auto':False,'exposure_ms':20},'white_balance':{'auto':True}}
        self.pipe=Pipe()
    def isOpened(self):return True
    def set(self,k,v):return True
    def get(self,k):return self.props[k]
    def read(self):return True,np.zeros((12,16,3),np.uint8)
    def release(self):self.released=True
    def execute(self,write=True):
        with patch('cv2.VideoCapture',return_value=self),patch('camera_shared.backends.usb.camera_usb.get_capture_target',return_value={'backend':'v4l2','device':'/dev/video-test'}),patch('camera_shared.backends.usb.camera_usb.get_controls',side_effect=lambda *_:deepcopy(self.controls)),patch('camera_shared.backends.usb.camera_usb.set_control',return_value=write):
            _worker(self.pipe,{'device':'/dev/video-test'},self.settings)
    def test_worker_mode_control_readback_and_fresh_frame(self):
        self.execute()
        self.assertEqual([x[0] for x in self.pipe.sent],['ready','frame','readback'])
        info=self.pipe.sent[0][1]
        self.assertEqual(info['controls']['exposure_ms'],20)
        self.assertEqual(self.pipe.sent[1][1][2].shape,(12,16,3))
        self.assertTrue(self.released)
    def test_worker_routes_control_without_requesting_an_image(self):
        self.pipe.commands=iter([dict(action='control',control='exposure',value=20),'frame','close'])
        self.execute()
        self.assertEqual([x[0] for x in self.pipe.sent],['ready','control','frame'])
        self.assertEqual(self.pipe.sent[1][1]['result'],'OK')
        self.assertEqual(self.pipe.sent[2][1][0],1)

    def test_rejected_mode_closes_camera_without_frames(self):
        self.props[cv2.CAP_PROP_FRAME_WIDTH]=32
        self.execute()
        self.assertEqual(len(self.pipe.sent),1)
        self.assertIn('not accepted',self.pipe.sent[0][1])
        self.assertTrue(self.released)
    def test_control_mismatch_is_not_claimed_as_ready(self):
        self.controls['exposure_time_absolute']['value']=100
        self.execute()
        self.assertEqual(len(self.pipe.sent),1)
        self.assertIn('verification failed',self.pipe.sent[0][1])
        self.assertTrue(self.released)


class ModeValidationTests(unittest.TestCase):
    def test_fractional_directshow_readback_and_linux_remain_distinct(self):
        from camera_shared.backends.usb.acquisition import validate_mode
        for requested,reported in ((7.5,8),(7.5,7),(14.5,14),(14.5,15)):
            with self.subTest(requested=requested,reported=reported):
                actual=dict(width=1920,height=1080,fourcc='YUY2',fps=reported)
                resolution=dict(width=1920,height=1080)
                stream=dict(fourcc='YUYV',fps=requested)
                self.assertTrue(validate_mode(actual,resolution,stream,'dshow'))
                with self.assertRaises(ValueError):validate_mode(actual,resolution,stream,'v4l2')

    def test_other_mismatches_still_fail(self):
        from camera_shared.backends.usb.acquisition import validate_mode
        r=dict(width=1920,height=1080);s=dict(fourcc='YUYV',fps=7.5)
        for change in ({'fps':9},{'fps':7.7},{'fps':0},{'fps':float('nan')},
                       {'fps':float('inf')},{'width':1280},{'fourcc':'MJPG'}):
            with self.subTest(change=change):
                actual=dict(width=1920,height=1080,fourcc='YUY2',fps=8)
                actual.update(change)
                with self.assertRaises(ValueError):validate_mode(actual,r,s,'dshow')
        with self.assertRaises(ValueError):
            validate_mode(dict(width=1920,height=1080,fourcc='YUY2',fps=8),r,dict(fourcc='YUYV',fps=7),'dshow')
        self.assertEqual(validate_mode(dict(width=1920,height=1080,fourcc='YUY2',fps=7.5),r,s,'dshow'),[])

    @unittest.skipUnless(HAS_IMAGES,'Capture dependencies required')
    def test_directshow_worker_continues_and_retains_both_modes(self):
        from types import SimpleNamespace
        pipe=Pipe()
        props={cv2.CAP_PROP_FRAME_WIDTH:1920,cv2.CAP_PROP_FRAME_HEIGHT:1080,
               cv2.CAP_PROP_FOURCC:cv2.VideoWriter_fourcc(*'YUY2'),cv2.CAP_PROP_FPS:8}
        cap=SimpleNamespace(isOpened=lambda:True,set=lambda *_:True,get=lambda p:props[p],
            read=lambda:(True,np.zeros((1080,1920,3),np.uint8)),release=lambda:None)
        controls=SimpleNamespace(apply=lambda s:None,readback=lambda:{},source='test')
        settings=dict(resolution=dict(width=1920,height=1080),stream=dict(fourcc='YUYV',fps=7.5))
        with patch('cv2.VideoCapture',return_value=cap),             patch('camera_shared.backends.usb.camera_usb.get_capture_target',return_value={'backend':'dshow','index':0}),             patch('camera_shared.backends.usb.controls.CameraControls',return_value=controls):
            _worker(pipe,{},settings)
        self.assertEqual([x[0] for x in pipe.sent],['ready','frame','readback'])
        info=pipe.sent[0][1]
        self.assertEqual(info['requested_mode']['fps'],7.5)
        self.assertEqual(info['mode']['fps'],8)
        self.assertFalse(info['fps_measured'])
        self.assertTrue(info['warnings'])


class SelectionTests(unittest.TestCase):
    def test_no_fallback_to_another_camera(self):
        with patch('camera_shared.backends.usb.camera_usb.discover_cameras',return_value=[{'key':'a:b','device':'/dev/video0'}]):
            with self.assertRaisesRegex(ValueError,'matched 0'):
                select_camera({'key':'c:d'})
    def test_windows_duplicate_native_identity_is_rejected(self):
        devices=[{'key':'a:b','device':'0'},{'key':'a:b','device':'1'}]
        with patch('camera_shared.backends.usb.acquisition.sys.platform','win32'),patch('camera_shared.backends.usb.camera_usb.discover_cameras',return_value=devices):
            with self.assertRaisesRegex(ValueError,'cannot safely distinguish'):
                select_camera({'key':'a:b','device':'1'})

    def test_ambiguous_key_requires_precise_selection(self):
        devices=[{'key':'a:b','device':'/dev/video0'},{'key':'a:b','device':'/dev/video2'}]
        with patch('camera_shared.backends.usb.camera_usb.discover_cameras',return_value=devices):
            with self.assertRaisesRegex(ValueError,'matched 2'):select_camera({'key':'a:b'})

if __name__=='__main__':unittest.main()
