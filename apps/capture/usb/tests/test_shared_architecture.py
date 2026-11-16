"""Guard the reusable boundary, not just the relocated import names."""
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from capture_common.terminal import Terminal
from capture_common.files import atomic_bytes
from camera_shared.backends import get_backend
from camera_shared.interfaces import Camera, CameraBackend


class ArchitectureTests(unittest.TestCase):
    def test_shared_modules_import_without_apps_or_usb_driver(self):
        # A fresh interpreter prevents cached modules from masking a dependency.
        script = '''
import importlib.abc, sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in ('tlcam','vrecorder') or fullname.startswith('camera_shared.backends.usb'):
            raise AssertionError('Unexpected dependency: '+fullname)
sys.meta_path.insert(0, Block())
from camera_shared import preview, settle, detection, roi, controls, camera_common, camera_session
from camera_shared import interfaces, errors
from capture_common import terminal, clock, values, files, logfile, prompts, integration
from capture_common.schedule import model, csvio, semantics, editor, terminal_ui
'''
        env=dict(os.environ)
        env['PYTHONPATH']=str(Path(__file__).resolve().parents[1])+os.pathsep+env.get('PYTHONPATH','')
        result=subprocess.run([sys.executable,'-c',script],env=env,text=True,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_shared_terminal_uses_application_grammar_and_confirmation(self):
        def parse(text):
            return SimpleNamespace(action=text, text=text)
        term=Terminal(False,parse_command=parse,
                      quit_event=lambda:SimpleNamespace(action='quit',text='video confirmed'),
                      help_text='Video recorder help',stream=io.StringIO())
        for key in '\tsegment\r':term.feed_key(key)
        self.assertEqual(next(term.drain()).action,'segment')
        for key in 'quit\r\r':term.feed_key(key)
        self.assertEqual(list(term.drain()),[])  # default remains No
        for key in 'quit\ry\r':term.feed_key(key)
        self.assertEqual(next(term.drain()).text,'video confirmed')
        term.page('help')
        self.assertIn('Video recorder help',term.stream.getvalue())

    def test_backend_factory_does_not_claim_rpi_implementation(self):
        self.assertIsInstance(get_backend('usb'),CameraBackend)
        with self.assertRaisesRegex(ValueError,'not implemented'):get_backend('rpi')

    def test_usb_implements_real_runtime_protocol_without_opening_device(self):
        from camera_shared.backends.usb.acquisition import USBCamera
        camera=object.__new__(USBCamera)
        camera.info={};camera.broken=False
        self.assertIsInstance(camera,Camera)

    def test_atomic_publishing_preserves_existing_file_unless_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'recording.bin'
            atomic_bytes(path,b'first')
            with self.assertRaises(FileExistsError):atomic_bytes(path,b'second')
            self.assertEqual(path.read_bytes(),b'first')
            self.assertEqual(list(Path(tmp).glob('*.tmp')),[])
            atomic_bytes(path,b'second',replace=True)
            self.assertEqual(path.read_bytes(),b'second')

    def test_runtime_uses_injected_backend_for_startup_and_closes_it(self):
        from tlcam.config import resolve
        from tlcam.runtime import run
        class FakeCamera:
            info={'controls':{},'source':'test'}
            closed=False
            def close(self):self.closed=True
        class Backend:
            name='Test CSI';calls=[];camera=FakeCamera()
            def validate(self,settings):self.calls.append('validate')
            def select(self,selector):self.calls.append('select');return {'serial':'fake'}
            def open(self,identity,settings,*,generation):
                self.calls.append(('open',generation));return self.camera
        backend=Backend()
        with tempfile.TemporaryDirectory() as tmp:
            resolved=resolve(cwd=tmp,overrides={'camera':{'settings':{
                'resolution':{'width':16,'height':12},'stream':{'fourcc':'YUYV','fps':30},
                'exposure':{'auto':True},'white_balance':{'auto':True}}},
                'preview':{'enabled':False}})
            with patch('tlcam.runtime.get_backend',side_effect=AssertionError('USB fallback')),\
                 patch('tlcam.runtime.settle',return_value={'stable':True,'frames':4}),\
                 patch('tlcam.runtime.ask_start_capture',return_value='n'),\
                 patch('tlcam.runtime.sys.stdin.isatty',return_value=True),\
                 patch('sys.stdout',io.StringIO()):
                self.assertEqual(run(resolved,backend=backend),0)
        self.assertEqual(backend.calls,['validate','select',('open',1)])
        self.assertTrue(backend.camera.closed)
