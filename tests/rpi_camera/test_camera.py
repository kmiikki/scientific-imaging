"""Offline still-camera acceptance: all camera and GUI boundaries are mocked."""
from contextlib import ExitStack, redirect_stdout, redirect_stderr
from copy import deepcopy
import argparse
import csv
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / 'apps/capture/rpi/camera-rpi.py'
spec = importlib.util.spec_from_file_location('still_camera_app', APP)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
CAMERAS = [dict(key='test-hq', name='HQ', model='test-hq', num=7, id='camera-A'),
           dict(key='test-af', name='AF', model='test-af', num=3, id='camera-B')]
MODES = [dict(size=(64, 48), bit_depth=10, fps=60), dict(size=(128, 96), bit_depth=12, fps=30)]
LC = SimpleNamespace(controls=SimpleNamespace(AfModeEnum=SimpleNamespace(Manual=0, Auto=1, Continuous=2),
                                             AfStateEnum=SimpleNamespace(Idle=0, Focused=2)))


class FakeRequest:
    def __init__(self, camera, metadata):
        self.camera, self.metadata = camera, metadata
        self.released = False
        self.streams = []

    def get_metadata(self):
        return deepcopy(self.metadata)

    def make_array(self, stream):
        self.streams.append(stream)
        if self.camera.array_error:
            raise RuntimeError('buffer error')
        w, h = self.camera.config[stream]['size']
        # Different stream values expose accidental preview upscaling.
        return np.full((h, w, 3), self.metadata['TestPixel'] if stream == 'main' else 3, np.uint8)

    def release(self):
        self.released = True


class FakeCamera:
    def __init__(self, af=False):
        self.sensor_modes = deepcopy(MODES)
        self.camera_controls = {'ExposureTime': (100, 2_000_000, 20000),
            'FrameDurationLimits': (10000, 3_000_000, 33333), 'AnalogueGain': (1., 8., 1.),
            'AwbEnable': (False, True, True), 'ColourGains': (0., 32., 1.)}
        if af:
            self.camera_controls.update(AfMode=(0, 2, 0), LensPosition=(0., 15., 1.), AfTrigger=(0, 1, 0))
        self.af = af
        self.controls = {}
        self.history = []
        self.requests = []
        self.started = False
        self.closed = False
        self.stop = Mock(side_effect=lambda: setattr(self, 'started', False))
        self.close = Mock(side_effect=lambda: setattr(self, 'closed', True))
        self.cancel_all_and_flush = Mock()
        self.array_error = False
        self.metadata_override = {}
        self.af_success = True
        self.af_search = False
        self.timestamp = time.monotonic_ns()+10_000_000_000
        self.bad_geometry = False
        self.wait_error = False
        self.af_job = object()

    def create_still_configuration(self, **kwargs):
        self.created = deepcopy(kwargs)
        return kwargs

    def configure(self, config):
        self.config = deepcopy(config)

    def camera_configuration(self):
        config = deepcopy(self.config)
        if self.bad_geometry:
            config['main']['size'] = (2, 2)
        return config

    def set_controls(self, controls):
        self.history.append(deepcopy(controls))
        self.controls.update(controls)
        if controls.get('AfMode') == 0:
            self.af_search = False

    def start(self, **kwargs):
        self.started = True

    def autofocus_cycle(self, **kwargs):
        self.af_search = True
        return self.af_job

    def capture_request(self, **kwargs):
        return object()

    def wait(self, job, timeout):
        if job is self.af_job:
            return self.af_success
        if self.wait_error:
            raise TimeoutError('mock timeout')
        self.timestamp += 100_000_000
        metadata = dict(SensorTimestamp=self.timestamp,
            ExposureTime=self.controls.get('ExposureTime') or 20000,
            AnalogueGain=self.controls.get('AnalogueGain') or 2., DigitalGain=1.,
            ColourGains=self.controls.get('ColourGains', (1.5, 2.5)),
            FrameDuration=33333, ScalerCrop=(16, 8, 128, 96), SensorTemperature=69.,
            TestPixel=(len(self.requests)+20) % 250)
        if self.af:
            metadata.update(LensPosition=self.controls.get('LensPosition', .9704), AfState=2 if self.af_search else 0)
        metadata.update(self.metadata_override)
        request = FakeRequest(self, metadata)
        self.requests.append(request)
        return request


class Tests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        cwd = Path.cwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, cwd)
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.stack.enter_context(redirect_stderr(io.StringIO()))
        self.stack.enter_context(patch.dict(sys.modules, libcamera=LC))
        self.stack.enter_context(patch.object(m.rc, '_picamera_factory', side_effect=AssertionError('real camera forbidden')))
        self.stack.enter_context(patch.object(m.rc.camera_rpi, 'discover_cameras', side_effect=AssertionError('real discovery forbidden')))
        self.stack.enter_context(patch.object(m.cv2, 'namedWindow', side_effect=AssertionError('real GUI forbidden')))

    def backend(self, af=False, **kwargs):
        fake = FakeCamera(af)
        cap = m.StillCapture(CAMERAS[int(af)], factory=lambda i: fake, preview_width=64)
        self.addCleanup(cap.release)
        cap.configure(MODES[1], (128, 96), {}, **kwargs)
        cap.start()
        return cap, fake

    def run_app(self, extra=(), fake=None, once=True, window=None):
        fake = fake or FakeCamera()
        args = m.parse_args(['--camera', '3' if fake.af else '7', '-o', str(self.tmp), '--format', 'png',
                             *(['--once'] if once else []), *extra])
        report = m.Reporter()
        self.addCleanup(report.close)
        code = m.run(args, report, cameras=CAMERAS, factory=lambda i: fake,
                     **({'window_factory': lambda *a, **k: window} if window else {}))
        return code, fake

    def snapshots(self):
        return [json.loads(p.read_text()) for p in self.tmp.glob('rpicam-*.json')]

    def test_cli(self):
        args = m.parse_args(['-e', '20', '-g', '2', '--focus-distance', 'inf', '--no-auto-wb', '--rgain', '1.5', '--bgain', '2'])
        self.assertEqual((args.exposure, args.gain, args.af_mode), (20., 2., 'manual'))
        self.assertEqual(args.focus_distance['lens_position'], 0.)
        for spelling in ('--iso', '--ISO'):
            iso_args = m.parse_args([spelling, '150'])
            self.assertEqual((iso_args.iso, iso_args.gain), (150., 1.5))
        for argv in (['--af-mode', 'auto', '--af-lock'], ['--af-mode', 'manual'],
                     ['--lens-position', '0', '--focus-distance', 'inf'], ['--rgain', '1'],
                     ['--auto-wb', '--rgain', '1', '--bgain', '1'], ['--exposure', '20', '--auto-exposure'],
                     ['--gain', 'nan'], ['--iso', '0'], ['--ISO', 'nan'],
                     ['--ISO', '150', '--gain', '1.5'],
                     ['--lens-position', '-1'], ['--camera-number', '0'],
                     ['--digits', '7'], ['--preview-width', '0'], ['--quality', '101']):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                m.parse_args(argv)

    def test_interactive_iso_gain_input(self):
        self.assertEqual(m.gain_input('ISO 250'), (2.5, 250.))
        self.assertEqual(m.gain_input('1.75'), (1.75, None))
        self.assertEqual(m.gain_input('auto'), (None, None))
        for bad in ('ISO 0', 'ISO nan', 'ISO', '-1'):
            with self.subTest(bad=bad), self.assertRaises((ValueError, argparse.ArgumentTypeError)):
                m.gain_input(bad)
        args = m.parse_args(['--interactive'])
        with patch.object(m.sys.stdin, 'isatty', return_value=True), patch.object(m, 'ask', side_effect=lambda label, default, *rest: 'ISO 200' if label.startswith('Analogue gain') else default):
            config = m.settings_for(args, CAMERAS[0], MODES)
        self.assertEqual(config['requested_iso'], 200.)
        self.assertEqual(config['settings']['exposure']['analogue_gain'], 2.)

    def test_camera_selection_uses_reported_index(self):
        self.assertEqual(m.rc._select_camera(CAMERAS, index=3)['id'], 'camera-B')
        self.assertEqual(m.rc._select_camera(CAMERAS, device='camera-A')['num'], 7)
        with self.assertRaises(RuntimeError):
            m.rc._select_camera(CAMERAS, index=0)

    def test_modes_and_no_upscaling(self):
        self.assertEqual(m.rc._choose_mode(MODES), MODES[1])
        self.assertEqual(m.rc._choose_mode(MODES, 0), MODES[0])
        with self.assertRaises(RuntimeError):
            m.rc._choose_mode(MODES, 2)
        cap, fake = self.backend()
        with self.assertRaisesRegex(ValueError, 'upscaling'):
            cap.configure(MODES[0], (128, 96), {})
        fake.bad_geometry = True
        with self.assertRaisesRegex(RuntimeError, 'geometry'):
            cap.configure(MODES[1], (128, 96), {})

    def test_native_configuration_objects_are_recorded_without_deepcopy(self):
        class NativeTransform:
            def __deepcopy__(self, memo):
                raise TypeError('cannot pickle native Transform')
            def __str__(self):
                return 'Transform(rotation=0)'
        fake = FakeCamera()
        original = fake.camera_configuration
        def native_configuration():
            config = original()
            config['transform'] = NativeTransform()
            return config
        with patch.object(fake, 'camera_configuration', side_effect=native_configuration):
            cap = m.StillCapture(CAMERAS[0], factory=lambda index: fake, preview_width=64)
            self.addCleanup(cap.release)
            cap.configure(MODES[1], (128, 96), {})
        self.assertEqual(cap.actual_configuration['transform'], 'Transform(rotation=0)')

    def test_still_stream_request_and_metadata(self):
        cap, fake = self.backend()
        _, preview = cap.read()
        self.assertEqual(preview.shape, (48, 64, 3))
        image, record, received = cap.capture_still()
        self.assertEqual(image.shape, (96, 128, 3))
        self.assertEqual(image[0, 0, 0], record['frame_metadata']['TestPixel'])
        self.assertNotEqual(image[0, 0, 0], preview[0, 0, 0])
        self.assertEqual(fake.created['main']['format'], 'RGB888')
        self.assertFalse(fake.created['queue'])
        self.assertFalse(fake.created['lores']['preserve_ar'])
        self.assertTrue(all(r.released for r in fake.requests))
        self.assertEqual(fake.requests[-1].streams, ['main'])
        self.assertIn('ScalerCrop', record['frame_metadata'])
        self.assertEqual(cap.picam.stream, 'lores')

    def test_capture_preview_belongs_to_the_still_request(self):
        cap, fake = self.backend()
        _, live = cap.read()
        old_timestamp = cap.preview_record['frame_metadata']['SensorTimestamp']
        image, record, _ = cap.capture_still(include_preview=True)
        paired = cap.take_capture_preview()
        self.assertEqual(paired.shape, live.shape)
        self.assertEqual(fake.requests[-1].streams, ['lores', 'main'])
        self.assertEqual(image[0, 0, 0], record['frame_metadata']['TestPixel'])
        self.assertGreater(record['frame_metadata']['SensorTimestamp'], old_timestamp)
        self.assertEqual(cap.preview_record['frame_metadata']['SensorTimestamp'], old_timestamp)
        self.assertIsNone(cap.take_capture_preview())

    def test_request_released_on_array_error(self):
        cap, fake = self.backend()
        fake.array_error = True
        with self.assertRaisesRegex(RuntimeError, 'buffer error'):
            cap.capture_still()
        self.assertTrue(all(r.released for r in fake.requests))
        cap.release()
        cap.release()
        fake.close.assert_called_once()

    def test_stale_and_precontrol_frames_rejected(self):
        for override in ({'SensorTimestamp': 0}, {'SensorTimestamp': 1}):
            cap, fake = self.backend()
            fake.metadata_override = override
            with self.assertRaises(RuntimeError):
                cap.capture_still()
            self.assertTrue(all(r.released for r in fake.requests))

    def test_exposure_gain_limits_units_steps(self):
        cap, fake = self.backend(exposure_ms=20, gain=2)
        cap.read()
        self.assertEqual(cap.manual_us, 20000)
        self.assertEqual(cap.metadata['AnalogueGain'], 2.)
        self.assertAlmostEqual(cap.step_exposure(1), 25.198, places=3)
        cap.set_exposure(1000)
        self.assertEqual(fake.controls['FrameDurationLimits'][1], 3_000_000)
        for value in (.01, 2001, float('nan')):
            with self.assertRaises((ValueError, RuntimeError)):
                cap.set_exposure(value)
        cap.set_exposure(None)
        self.assertTrue(fake.controls['AeEnable'])
        self.assertEqual(fake.controls['ExposureTime'], 0)
        with self.assertRaises((ValueError, RuntimeError)):
            self.backend(gain=9)

    def test_manual_mismatch_not_masked_by_matching_focus(self):
        cap, fake = self.backend(af=True, af_mode='manual', lens_position=0, exposure_ms=20)
        fake.metadata_override['ExposureTime'] = 10000
        with self.assertRaisesRegex(RuntimeError, 'ExposureTime'):
            cap.read()
        checks = cap.last_verification['checks']
        self.assertTrue(next(c for c in checks if c['name'] == 'LensPosition')['passed'])

    def test_wb_auto_manual_and_readback(self):
        cap, fake = self.backend(rgain=1.5, bgain=2.5)
        cap.read()
        self.assertTrue(cap.wb_state['verified'])
        cap.set_white_balance(True)
        self.assertTrue(fake.controls['AwbEnable'])
        for values in ((0, 1), (1, None), (33, 1)):
            with self.assertRaises((ValueError, RuntimeError)):
                cap.set_white_balance(False, *values)
        fake.metadata_override['ColourGains'] = (3., 4.)
        with self.assertRaisesRegex(RuntimeError, 'ColourGains'):
            cap.set_white_balance(False, 1., 2.)

    def test_af_endpoints_idle(self):
        for value in (0., .01, .1, 1., 14., 15.):
            with self.subTest(value=value):
                cap, fake = self.backend(af=True, af_mode='manual', lens_position=value)
                cap.read()
                self.assertTrue(cap.focus_state['verified'])
                self.assertEqual(cap.metadata['LensPosition'], value)
                self.assertEqual(cap.metadata['AfState'], 0)
                self.assertFalse(cap._snapshot()['af']['optical_focus_verified'])
        with self.assertRaises(RuntimeError):
            self.backend(af=False, af_mode='auto')
        with self.assertRaises(RuntimeError):
            self.backend(af=True, af_mode='manual', lens_position=15.1)

    def test_af_lock_and_distance_metadata(self):
        cap, fake = self.backend(af=True, af_mode='manual', af_lock=True)
        self.assertTrue(cap.focus_state['af_search_success'])
        self.assertTrue(cap.focus_state['verified'])
        self.assertEqual(cap.focus_target, .9704)
        self.assertEqual(m.rc._distance_label(cap._snapshot()['af']['actual_nominal_distance']), '1.03 m')
        fake.af_success = False
        with self.assertRaisesRegex(RuntimeError, 'NOT locked'):
            cap.set_focus('af-lock')
        cap.set_focus('value', 0)
        self.assertTrue(cap.focus_state['verified'])
        cap.set_focus('distance', distance=m.rc._parse_focus_distance('75mm'))
        self.assertEqual(cap.focus_state['requested_distance']['input'], '75mm')
        self.assertAlmostEqual(cap.focus_target, 13.33333333)

    def test_af_lock_requires_search_success_focused_state_and_manual_readback(self):
        cap, fake = self.backend(af=True)
        fake.af_success = False
        before = len(fake.history)
        with self.assertRaisesRegex(RuntimeError, 'NOT locked'):
            cap.set_focus('af-lock')
        self.assertFalse(any(item.get('AfMode') == 0 for item in fake.history[before:]))
        self.assertFalse(cap.focus_state['verified'])
        fake.af_success = True
        fake.metadata_override['AfState'] = 0
        before = len(fake.history)
        with self.assertRaisesRegex(RuntimeError, 'NOT locked'):
            cap.set_focus('af-lock')
        self.assertFalse(any(item.get('AfMode') == 0 for item in fake.history[before:]))
        fake.metadata_override.clear()
        original_set_controls = fake.set_controls
        def wrong_manual_readback(controls):
            original_set_controls(controls)
            if controls.get('AfMode') == 0:
                fake.metadata_override['LensPosition'] = 2.
        with patch.object(fake, 'set_controls', side_effect=wrong_manual_readback):
            with self.assertRaisesRegex(RuntimeError, 'LensPosition'):
                cap.set_focus('af-lock')
        self.assertFalse(cap.focus_state['verified'])

    def test_focus_distance_units_and_invalid(self):
        for value in ('75mm', '7.5cm', '0.075m', ' 7,5 CM ', '+7.5e1 mm'):
            self.assertAlmostEqual(m.rc._parse_focus_distance(value)['lens_position'], 1/.075)
        for value in ('inf', 'INFINITY', '∞'):
            self.assertEqual(m.rc._parse_focus_distance(value)['lens_position'], 0.)
        for value in ('0m', '-1m', 'nan', '7.5', '0cm'):
            with self.assertRaises(argparse.ArgumentTypeError):
                m.rc._parse_focus_distance(value)

    def test_roi_mapping_save_independent_of_preview(self):
        source = m.roi.create_roi(64, 48, 8, 6, 16, 12)
        resolved = m.roi.resolve_roi(source, 128, 96)
        bounds = m.roi_bounds(resolved)
        self.assertEqual(bounds, (16, 12, 32, 24))
        settings = {'transforms': {'rotate': 0, 'grayscale': False, 'inverse': False}}
        frame = np.arange(128*96*3, dtype=np.uint8).reshape(96, 128, 3)
        saved = m.saved_image(frame, settings, bounds)
        self.assertTrue(np.array_equal(saved, frame[12:36, 16:48]))
        for view in (True, False):
            m.preview_image(frame, settings, bounds, (128, 96), view)
            self.assertTrue(np.array_equal(saved, m.saved_image(frame, settings, bounds)))
        self.assertEqual(m.saved_image(frame, settings, None).shape, frame.shape)
        with self.assertRaises(ValueError):
            m.roi.resolve_roi(source, 128, 72)

    def test_preview_window_tracks_fov_roi_aspect_without_changing_saved_pixels(self):
        self.assertEqual(m.preview_window_size((960, 540), (1280, 720)), (1100, 619))
        self.assertEqual(m.preview_window_size((16, 8), (1280, 720)), (1100, 550))
        (self.tmp/'roi.json').write_text(json.dumps(m.roi.create_roi(128, 96, 40, 28, 32, 16)))
        window = SimpleNamespace(name='still', screen=(1280, 720), normal=(1100, 620),
                                 fullscreen=False, show=Mock(), is_closed=Mock(return_value=False),
                                 _open=Mock(), close=Mock())
        with patch.object(m.cv2, 'waitKey', side_effect=[ord('v'), ord('q')]), \
             patch.object(m.cv2, 'resizeWindow') as resize, \
             patch.object(m.cv2, 'destroyWindow') as destroy:
            code, _ = self.run_app(['--preview-view', 'fov'], once=False, window=window)
        self.assertEqual(code, 0)
        self.assertEqual([call.args[0].shape[:2] for call in window.show.call_args_list],
                         [(96, 128), (16, 32)])
        resize.assert_called_once_with('still', 827, 620)
        destroy.assert_called_once_with('still')
        window._open.assert_called_once()
        self.assertEqual(window.normal, (1100, 550))
        self.assertEqual(window.minimum_image_size, (160, 120))
        self.assertFalse(list(self.tmp.glob('*.png')))

    def test_transforms(self):
        frame = np.arange(6*8*3, dtype=np.uint8).reshape(6, 8, 3)
        for rotation in (0, 90, 180, 270):
            settings = {'transforms': dict(rotate=rotation, grayscale=True, inverse=True)}
            actual = m.saved_image(frame, settings, None)
            expected = m.cv2.bitwise_not(m.cv2.cvtColor(np.rot90(frame, -(rotation//90)), m.cv2.COLOR_BGR2GRAY))
            self.assertTrue(np.array_equal(actual, expected))

    def test_once_json_png_same_pixels_provenance(self):
        code, fake = self.run_app(['--artist', 'Test Artist', '--lens-position', '0'], FakeCamera(True))
        self.assertEqual(code, 0)
        snapshot = self.snapshots()[0]
        image = Image.open(self.tmp/'0001.png')
        self.assertEqual(image.size, (128, 96))
        controls = snapshot['session']['readback']['controls']
        paired = next(request.metadata for request in fake.requests
                      if request.metadata['SensorTimestamp'] == controls['SensorTimestamp'])
        self.assertEqual(image.getpixel((0, 0))[0], paired['TestPixel'])
        self.assertNotIn('TestPixel', controls)
        self.assertEqual(controls['ExposureTime'], paired['ExposureTime'])
        self.assertEqual(image.info['Author'], 'Test Artist')
        self.assertEqual(snapshot['session']['readback']['details']['af']['actual_lens_position'], 0.)
        self.assertEqual(snapshot['session']['readback']['details']['af']['method'], 'value')
        self.assertTrue(snapshot['session']['readback']['synchronized_with_image'])
        self.assertEqual(snapshot['session']['capture']['sha256'], hashlib.sha256((self.tmp/'0001.png').read_bytes()).hexdigest())
        m.common.validate_config(snapshot, 'rpi')
        fake.close.assert_called_once()
        self.assertTrue(all(r.released for r in fake.requests))

    def test_copied_jpeg_keeps_actual_exposure_and_config_is_portable(self):
        config = self.tmp / 'camera-private.json'
        config.write_text(json.dumps(m.common.create_config('rpi')))
        code, _ = self.run_app(['--format', 'jpg', '--exposure', '20', '--artist', 'Aino',
                                '--copyright', 'Laboratory', '--config', str(config)])
        self.assertEqual(code, 0)
        snapshot = self.snapshots()[0]
        self.assertEqual(snapshot['general']['output_dir'], '.')
        self.assertEqual(snapshot['config_meta']['sources'][0]['path'], config.name)
        self.assertNotIn(str(self.tmp), json.dumps(snapshot))
        path = self.tmp / '0001.jpg'
        with tempfile.TemporaryDirectory() as shared:
            copied = Path(shared) / 'standalone.jpg'
            copied.write_bytes(path.read_bytes())
            with Image.open(copied) as image:
                exif = image.getexif()
                self.assertEqual(exif[315], 'Aino')
                self.assertEqual(exif[33432], 'Laboratory')
                self.assertEqual(exif[272], 'test-hq')
                actual = snapshot['session']['readback']['controls']['ExposureTime']
                self.assertAlmostEqual(float(exif.get_ifd(34665)[33434]), actual / 1e6)
        self.assertEqual(snapshot['session']['capture']['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_iso_request_and_gain_readbacks_in_snapshot(self):
        code, _ = self.run_app(['--ISO', '150', '--lens-position', '1'], FakeCamera(True))
        self.assertEqual(code, 0)
        snapshot = self.snapshots()[0]
        self.assertEqual(snapshot['session']['options']['requested_iso'], 150.)
        self.assertEqual(snapshot['session']['readback']['details']['exposure']['requested_analogue_gain'], 1.5)
        self.assertEqual(snapshot['session']['readback']['controls']['AnalogueGain'], 1.5)
        self.assertEqual(snapshot['session']['readback']['controls']['DigitalGain'], 1.)
        self.assertEqual(snapshot['session']['readback']['details']['af']['actual_lens_position'], 1.)
        self.assertEqual(snapshot['session']['readback']['details']['af']['method'], 'value')
        with self.assertRaisesRegex(RuntimeError, 'AnalogueGain 9 outside camera limits'):
            self.run_app(['--iso', '900'], FakeCamera())

    def test_focus_modes_in_capture_metadata_and_no_af_controls_for_hq(self):
        code, fake = self.run_app(['--af-mode', 'auto'], FakeCamera(True))
        self.assertEqual(code, 0)
        self.assertEqual(fake.controls['AfMode'], 2)
        continuous = self.snapshots()[0]['session']['readback']['details']['af']
        self.assertEqual((continuous['mode'], continuous['method']), ('auto', 'continuous'))
        code, fake = self.run_app(['--af-lock'], FakeCamera(True))
        self.assertEqual(code, 0)
        self.assertEqual(fake.controls['AfMode'], 0)
        locked = next(s['session']['readback']['details']['af'] for s in self.snapshots()
                      if s['session']['readback']['details']['af']['method'] == 'af-lock')
        self.assertEqual((locked['mode'], locked['method'], locked['af_search_success']), ('manual', 'af-lock', True))
        self.assertTrue(locked['verified'])
        self.assertEqual(locked['actual_lens_position'], .9704)
        code, fake = self.run_app([], FakeCamera())
        self.assertEqual(code, 0)
        self.assertTrue(all(not any(key.startswith('Af') or key == 'LensPosition' for key in write)
                            for write in fake.history))

    def test_roi_cli_and_fov(self):
        (self.tmp/'roi.json').write_text(json.dumps(m.roi.create_roi(64, 48, 8, 6, 16, 12)))
        self.run_app()
        self.assertEqual(Image.open(self.tmp/'0001.png').size, (32, 24))
        self.run_app(['--fov'])
        self.assertEqual(Image.open(self.tmp/'0002.png').size, (128, 96))

    def test_config_inheritance_and_cli_precedence(self):
        parent = self.tmp/'a'
        child = parent/'b'
        child.mkdir(parents=True)
        base = m.common.create_config('rpi', defaults={'exposure': {'auto': False, 'exposure_ms': 10},
            'white_balance': {'auto': True}, 'image': {'format': 'png', 'quality': 90}})
        (self.tmp/'rpicam.json').write_text(json.dumps(base))
        base['defaults']['exposure']['exposure_ms'] = 30
        (parent/'rpicam.json').write_text(json.dumps(base))
        os.chdir(child)
        config = m.settings_for(m.parse_args(['-e', '40']), CAMERAS[0], MODES)
        self.assertEqual(config['settings']['exposure']['exposure_ms'], 40)
        self.assertEqual(len(config['sources']), 2)
        config = m.settings_for(m.parse_args([]), CAMERAS[0], MODES)
        self.assertEqual(config['settings']['exposure']['exposure_ms'], 30)

    def test_numbering_collision_force_archives(self):
        self.run_app(['--prefix', 'im-', '--digits', '2'])
        original = (self.tmp/'im-01.png').read_bytes()
        self.run_app(['--prefix', 'im-', '--digits', '2'])
        self.assertTrue((self.tmp/'im-02.png').exists())
        code, _ = self.run_app(['--prefix', 'im-', '--digits', '2', '--start', '1'])
        self.assertEqual(code, 1)
        self.assertEqual((self.tmp/'im-01.png').read_bytes(), original)
        self.run_app(['--prefix', 'im-', '--digits', '2', '--start', '1', '--force'])
        archives = list(self.tmp.glob('replaced/*/im-01.png'))
        self.assertEqual(len(archives), 1)
        self.assertEqual(archives[0].read_bytes(), original)
        with self.assertRaises(ValueError):
            m.storage.image_name(100, dict(prefix='', digits=2), 'png')

    def test_csv_baseline_and_rows(self):
        self.run_app(['--csv'])
        snapshot = self.snapshots()[0]
        csv_path = self.tmp/snapshot['session']['capture']['csv_file']
        rows = list(csv.DictReader(io.StringIO(csv_path.read_text())))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['number'], '0001')
        self.assertEqual(float(rows[0]['exposure_ms_actual']), 20.)
        self.assertEqual(json.loads(rows[0]['controls_json']), snapshot['session']['readback']['controls'])
        state = dict(filename=csv_path.name, committed=True)
        changed = deepcopy(snapshot)
        changed['session']['capture'].update(number=2, number_text='0002', image_file='0002.png')
        m.storage.save_capture(self.tmp, '0002.png', 'unused.json', b'next', changed, csv_state=state)
        self.assertFalse((self.tmp/'unused.json').exists())
        self.assertEqual(len(list(csv.DictReader(io.StringIO(csv_path.read_text())))), 2)

    def test_rollback_image_metadata_and_csv(self):
        self.run_app()
        snapshot = self.snapshots()[0]
        state = dict(filename='broken.csv', committed=False)
        with patch.object(m.storage, 'csv_record', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'):
                m.storage.save_capture(self.tmp, '0002.png', 'new.json', b'bytes', snapshot, csv_state=state)
        self.assertFalse((self.tmp/'0002.png').exists())
        self.assertFalse((self.tmp/'new.json').exists())
        self.assertFalse(state['committed'])
        old = (self.tmp/'0001.png').read_bytes()
        meta = next(self.tmp.glob('rpicam-*.json'))
        with patch.object(m.storage, 'csv_record', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                m.storage.save_capture(self.tmp, '0001.png', meta.name, b'replace', snapshot, force=True, csv_state=state)
        self.assertEqual((self.tmp/'0001.png').read_bytes(), old)
        self.assertTrue(meta.exists())
        self.assertFalse(list(self.tmp.glob('.capture-incomplete-*')))

    def test_encoding_failure_has_no_partial_capture(self):
        with patch.object(m.storage, 'encode_image', side_effect=OSError('disk full')):
            code, fake = self.run_app()
        self.assertEqual(code, 1)
        self.assertFalse(list(self.tmp.glob('*.png')))
        self.assertFalse(self.snapshots())
        fake.close.assert_called_once()

    def test_pending_save_finishes_on_quit_and_gui_remains_active(self):
        window = SimpleNamespace(show=Mock(), is_closed=Mock(return_value=False), close=Mock())
        entered, release = threading.Event(), threading.Event()
        original = m.storage.encode_image
        calls = 0
        def encode(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise AssertionError('UI never polled during save')
            return original(*args, **kwargs)
        def key(delay):
            nonlocal calls
            calls += 1
            if delay == 1:
                return -1
            if calls == 1:
                return 32
            if entered.is_set():
                release.set()
                return ord('q')
            return -1
        with patch.object(m.cv2, 'waitKey', side_effect=key), patch.object(m.storage, 'encode_image', side_effect=encode):
            code, fake = self.run_app(once=False, window=window)
        self.assertEqual(code, 0)
        self.assertTrue((self.tmp/'0001.png').exists())
        self.assertGreater(window.show.call_count, 2)
        self.assertTrue(any('SAVING' in str(c) for c in window.show.call_args_list))
        fake.close.assert_called_once()
        window.close.assert_called_once()

    def test_camera_open_failure_and_timeout_cleanup(self):
        args = m.parse_args(['--once', '--camera', '7'])
        with self.assertRaisesRegex(RuntimeError, 'busy'):
            m.run(args, m.Reporter(), cameras=CAMERAS, factory=Mock(side_effect=RuntimeError('busy')))
        fake = FakeCamera()
        fake.wait_error = True
        with self.assertRaisesRegex(RuntimeError, 'timeout'):
            self.run_app(fake=fake)
        fake.close.assert_called_once()

    def test_focus_menu_failure_restores_verified_zero(self):
        cap, fake = self.backend(af=True, af_mode='manual', lens_position=0)
        cap.read()
        config = m.settings_for(m.parse_args([]), CAMERAS[1], MODES)
        report = m.Reporter()
        original = cap.set_focus
        attempts = []
        def focus(method, position=None, **kwargs):
            attempts.append((method, position))
            if position == 15:
                raise RuntimeError('simulated lens readback failure')
            return original(method, position, **kwargs)
        with patch.object(sys.stdin, 'isatty', return_value=True), \
             patch.object(m.rc.cli_input, 'input_choice', side_effect=['raw', 'restore']), \
             patch.object(m.rc.cli_input, 'input_float', return_value=15), \
             patch.object(cap, 'set_focus', side_effect=focus):
            m.control_menu(cap, ord('a'), config, report)
        self.assertEqual(attempts, [('value', 15), ('value', 0.)])
        self.assertTrue(cap.focus_state['verified'])
        self.assertEqual(cap.focus_target, 0.)
        self.assertFalse(fake.closed)
        self.assertTrue(any('Control diagnostic:' in line for line in report.lines))

    def test_manual_wb_menu_failure_restores_previous(self):
        cap, fake = self.backend(rgain=1.5, bgain=2.5)
        cap.read()
        config = m.settings_for(m.parse_args([]), CAMERAS[0], MODES)
        original = cap.set_white_balance
        calls = []
        def wb(auto, red=None, blue=None, **kwargs):
            calls.append((auto, red, blue))
            if red == 3:
                raise RuntimeError('WB verification failed')
            return original(auto, red, blue, **kwargs)
        with patch.object(sys.stdin, 'isatty', return_value=True), \
             patch.object(m.rc.cli_input, 'input_choice', return_value='manual'), \
             patch.object(m.rc.cli_input, 'input_float', side_effect=[3., 4.]), \
             patch.object(cap, 'set_white_balance', side_effect=wb):
            m.control_menu(cap, ord('w'), config, m.Reporter())
        self.assertEqual(calls, [(False, 3., 4.), (False, 1.5, 2.5)])
        self.assertTrue(cap.wb_state['verified'])
        self.assertFalse(fake.closed)

    def test_ctrl_c_during_saving_finishes_before_release(self):
        window = SimpleNamespace(show=Mock(), is_closed=Mock(return_value=False), close=Mock())
        entered = threading.Event()
        original = m.storage.encode_image
        fake = FakeCamera()
        calls = 0
        def encode(*args, **kwargs):
            entered.set()
            time.sleep(.08)
            self.assertFalse(fake.closed)
            return original(*args, **kwargs)
        def key(delay):
            nonlocal calls
            calls += 1
            if delay == 1:
                return -1
            if calls == 1:
                return 32
            if entered.is_set():
                raise KeyboardInterrupt
            return -1
        with patch.object(m.cv2, 'waitKey', side_effect=key), patch.object(m.storage, 'encode_image', side_effect=encode):
            with self.assertRaises(KeyboardInterrupt):
                self.run_app(fake=fake, once=False, window=window)
        self.assertTrue((self.tmp/'0001.png').exists())
        fake.close.assert_called_once()
        window.close.assert_called_once()

    def test_window_close_releases_camera(self):
        window = SimpleNamespace(show=Mock(), is_closed=Mock(return_value=True), close=Mock())
        with patch.object(m.cv2, 'waitKey', return_value=-1):
            code, fake = self.run_app(once=False, window=window)
        self.assertEqual(code, 0)
        fake.close.assert_called_once()
        window.close.assert_called_once()

    def test_last_number_stops_without_wrap(self):
        window = SimpleNamespace(show=Mock(), is_closed=Mock(return_value=False), close=Mock())
        with patch.object(m.cv2, 'waitKey', side_effect=lambda delay: 32 if delay != 1 else -1):
            code, fake = self.run_app(['--digits', '1', '--start', '9'], once=False, window=window)
        self.assertEqual(code, 0)
        self.assertTrue((self.tmp/'9.png').exists())
        self.assertFalse((self.tmp/'0.png').exists())
        self.assertEqual(len(list(self.tmp.glob('*.png'))), 1)

    def test_timestamp_directory_and_artist_jpeg(self):
        code, fake = self.run_app(['--datetime-dir', '--name', 'sample', '--format', 'jpg', '--artist', 'Researcher'])
        directories = list(self.tmp.glob('*-sample'))
        self.assertEqual(len(directories), 1)
        image = Image.open(directories[0]/'0001.jpg')
        self.assertEqual(image.getexif()[315], 'Researcher')
        self.assertEqual(image.size, (128, 96))
        self.assertEqual(code, 0)

    def test_append_failure_rolls_back_csv_length(self):
        self.run_app(['--csv'])
        snapshot = self.snapshots()[0]
        path = self.tmp/snapshot['session']['capture']['csv_file']
        before = path.read_bytes()
        state = dict(filename=path.name, committed=True)
        original = m.storage.os.fsync
        count = 0
        def fail(fd):
            nonlocal count
            count += 1
            if count == 2:  # first image staging fsync, then CSV append fsync
                raise OSError('disk full after append')
            return original(fd)
        with patch.object(m.storage.os, 'fsync', side_effect=fail):
            with self.assertRaisesRegex(OSError, 'disk full'):
                m.storage.save_capture(self.tmp, '0002.png', 'baseline.json', b'new', snapshot, csv_state=state)
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.tmp/'0002.png').exists())

    def test_failed_pair_publication_rolls_back_image(self):
        self.run_app()
        snapshot = self.snapshots()[0]
        link = m.storage.os.link
        calls = 0
        def fail(src, dst):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError('metadata publication failed')
            return link(src, dst)
        with patch.object(m.storage.os, 'link', side_effect=fail):
            with self.assertRaises(OSError):
                m.storage.save_capture(self.tmp, '0002.png', 'pair.json', b'bytes', snapshot)
        self.assertFalse((self.tmp/'0002.png').exists())
        self.assertFalse((self.tmp/'pair.json').exists())

    def test_frame_duration_cap_uses_reported_limits(self):
        cap, fake = self.backend()
        cap.target_fps = 25
        cap.set_exposure(500)
        self.assertEqual(fake.controls['FrameDurationLimits'], (40000, 3_000_000))
        cap.target_fps = 1000
        with self.assertRaisesRegex(ValueError, 'frame duration'):
            cap.set_exposure(20)

    def test_endpoint_arrives_on_frame_16_gets_confirmation_reserve(self):
        for value in (0., 15.):
            cap, fake = self.backend(af=True, af_mode='manual', lens_position=value)
            original = fake.wait
            def delayed(job, timeout):
                request = original(job, timeout)
                request.metadata['LensPosition'] = value if len(fake.requests) >= 16 else 1.
                return request
            with patch.object(fake, 'wait', side_effect=delayed):
                cap.read()
            self.assertEqual(len(fake.requests), 18)
            self.assertTrue(cap.focus_state['verified'])
            self.assertTrue(all(request.released for request in fake.requests))

    def test_requested_actual_exposure_and_manual_gain_wb_stay_distinct(self):
        fake = FakeCamera()
        fake.metadata_override['ExposureTime'] = 19999
        code, _ = self.run_app(['-e', '20', '-g', '2', '--rgain', '1.5', '--bgain', '2.5'], fake)
        self.assertEqual(code, 0)
        snap = self.snapshots()[0]
        self.assertEqual(snap['cameras']['test-hq']['exposure']['exposure_ms'], 20.)
        self.assertEqual(snap['session']['readback']['controls']['ExposureTime'], 19999)
        self.assertTrue(snap['session']['readback']['details']['white_balance']['verified'])

    def test_interactive_out_of_range_settings_can_be_corrected(self):
        args = m.parse_args(['--once'])
        config = m.settings_for(args, CAMERAS[0], MODES)
        config['settings']['exposure'].update(auto=False, exposure_ms=4000., analogue_gain=12.)
        config['settings']['white_balance'].update(auto=False, rgain=40., bgain=2.)
        args.interactive = True
        fake = FakeCamera()
        cap = m.StillCapture(CAMERAS[0], factory=lambda index: fake, preview_width=64)
        self.addCleanup(cap.release)
        # Gain is checked before exposure; reject another invalid gain and retry.
        with patch('builtins.input', side_effect=['20', '2', '20', '1.5', '2.5']):
            m.configure_camera(cap, config, args, m.Reporter())
        self.assertEqual(cap.fixed_gain, 2.)
        self.assertEqual(cap.manual_us, 20000)
        self.assertEqual(cap.wb_gains, (1.5, 2.5))

    def test_cli_help_import_without_picamera(self):
        script = "import sys,runpy; sys.modules['picamera2']=None; sys.modules['libcamera']=None; sys.argv=[%r,'--help']; runpy.run_path(%r,run_name='__main__')" % (str(APP), str(APP))
        result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--focus-distance', result.stdout)

    def test_flat_install_direct_command_and_wd_lookup(self):
        stage = self.tmp/'stage'
        work = self.tmp/'work'
        work.mkdir()
        installed = subprocess.run([str(ROOT/'scripts/install-rpi-python.sh'), str(stage)],
                                   capture_output=True, text=True)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        env = os.environ.copy()
        env.pop('PYTHONPATH', None)
        env['PATH'] = f'{stage}:/opt/rpi/bin:{Path(sys.executable).parent}:/usr/bin:/bin'
        env['PYTHONNOUSERSITE'] = '1'
        help_result = subprocess.run(['camera-rpi.py', '--help'], cwd=work, env=env,
                                     capture_output=True, text=True)
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn('--iso, --ISO', help_result.stdout)
        tree = m.common.create_config('rpi')
        tree['general']['output_dir'] = 'outputs'
        (work/'rpicam.json').write_text(json.dumps(tree))
        (work/'roi.json').write_text(json.dumps(m.roi.create_roi(128, 96, 40, 28, 32, 24)))
        probe = '''import importlib.util, json, sys
from pathlib import Path
root=Path(sys.argv[1]); wd=Path.cwd()
spec=importlib.util.spec_from_file_location("installed_still", root/"camera-rpi.py")
app=importlib.util.module_from_spec(spec); spec.loader.exec_module(app)
import camera_shared.iso, capture_common.logfile, rpi_still_deps
from camera_shared import camera_preview
paths=[app.__file__, rpi_still_deps.__file__, app.rc.__file__,
       app.defaults.__file__, camera_shared.iso.__file__, capture_common.logfile.__file__,
       camera_preview.__file__]
assert all(Path(p).is_relative_to(root) for p in paths), paths
assert camera_preview.shortcut_panel(640, app.keyboard_sections(True)).any()
config=app.settings_for(app.parse_args(["--camera", "1"]),
    {"key":"imx708_noir", "name":"IMX708"}, [{"size":(128,96),"bit_depth":10,"fps":30}])
assert config["sources"] == [wd/"rpicam.json"], config["sources"]
assert config["roi_source"] == str(wd/"roi.json"), config["roi_source"]
assert config["directory"] == Path("outputs"), config["directory"]
assert app.roi_bounds(config["roi"]) == (40,28,32,24)
print("installed imports and WD paths PASS")'''
        result = subprocess.run(['python', '-c', probe, str(stage)], cwd=work, env=env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('installed imports and WD paths PASS', result.stdout)


if __name__ == '__main__':
    unittest.main()
