"""Camera-free tests for the RPi tlcam bridge and reused USB motion policy."""
import importlib.util
from contextlib import redirect_stdout, redirect_stderr
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace

import numpy as np


ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / 'apps/capture/rpi/tlcam-rpi.py'
spec = importlib.util.spec_from_file_location('tlcam_rpi_under_test', PROGRAM)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
from motion import MotionObserver
from preview import TimelapsePreview
from camera_shared.camera_preview import PreviewWindow, fit_image
import cv2


class TimelapseTests(unittest.TestCase):
    def test_fake_request_capture_motion_and_release(self):
        camera_spec = importlib.util.spec_from_file_location(
            'rpi_camera_test_fakes', ROOT / 'tests/rpi_camera/test_camera.py')
        fakes = importlib.util.module_from_spec(camera_spec)
        camera_spec.loader.exec_module(fakes)
        fake = fakes.FakeCamera(af=True)
        with tempfile.TemporaryDirectory() as directory:
            args = app.parse_args(['--camera', '3', '--sensor-mode', '1', '--resolution', '128x96',
                                   '--output-dir', directory, '--no-preview', '--auto-start',
                                   '--interval', '1', '--max-frames', '3', '--motion',
                                   '--motion-interval', '.5', '--detect-interval', '.2',
                                   '--detect-threshold', '1', '--detect-area-percent', '10',
                                   '--iso', '200', '--rgain', '1.5', '--bgain', '2.5',
                                   '--af-lock', '--format', 'png'])
            output_text, error_text = io.StringIO(), io.StringIO()
            with patch.dict(sys.modules, libcamera=fakes.LC), patch('os.getcwd', return_value=directory), \
                 redirect_stdout(output_text), redirect_stderr(error_text):
                code = app.run(args, cameras=fakes.CAMERAS, factory=lambda i: fake,
                               sync=lambda _: None)
            self.assertEqual(code, 0, error_text.getvalue() + output_text.getvalue())
            self.assertTrue(fake.closed)
            self.assertTrue(all(request.released for request in fake.requests))
            paths = list(Path(directory).rglob('*-frames.jsonl'))
            self.assertEqual(len(paths), 1)
            import json
            records = [json.loads(line) for line in paths[0].read_text().splitlines()]
            self.assertEqual(len(records), 3)
            self.assertTrue(all(item['requested_iso'] == 200 for item in records))
            self.assertTrue(all(item['requested_controls']['ColourGains']['value'] == [1.5, 2.5]
                                for item in records))
            self.assertTrue(all(item['focus']['mode'] == 'manual' for item in records))
            pairs = list(Path(directory).rglob('*-motion/*-metadata.json'))
            self.assertGreaterEqual(len(pairs), 1)
            first_pair = json.loads(pairs[0].read_text())
            self.assertIn(first_pair['after_request_metadata']['SensorTimestamp'],
                          {item['metadata']['SensorTimestamp'] for item in records})
            import csv
            timing_path = next(Path(directory).rglob('*-timing.csv'))
            with timing_path.open(newline='') as handle:
                diagnostics = [json.loads(row['diagnostic']) for row in csv.DictReader(handle)]
            self.assertIn('delivered_frame_selection',
                          {row['timestamp_basis'] for row in diagnostics})

    def test_failed_request_releases_camera(self):
        camera_spec = importlib.util.spec_from_file_location(
            'rpi_camera_failure_fakes', ROOT / 'tests/rpi_camera/test_camera.py')
        fakes = importlib.util.module_from_spec(camera_spec)
        camera_spec.loader.exec_module(fakes)
        fake = fakes.FakeCamera()
        fake.array_error = True
        with tempfile.TemporaryDirectory() as directory:
            args = app.parse_args(['--camera', '7', '--sensor-mode', '1',
                                   '--resolution', '128x96', '--output-dir', directory,
                                   '--auto-start', '--no-preview', '--max-frames', '3'])
            with patch.dict(sys.modules, libcamera=fakes.LC), patch('os.getcwd', return_value=directory), \
                 redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = app.run(args, cameras=fakes.CAMERAS, factory=lambda i: fake,
                               sync=lambda _: None)
            self.assertEqual(code, 1)
            self.assertTrue(fake.closed)
            self.assertTrue(all(request.released for request in fake.requests))

    def test_iso_wb_focus_arguments(self):
        args = app.parse_args(['--ISO', '250', '--rgain', '1.4', '--bgain', '1.6',
                               '--af-lock', '-m', '--motion-interval', '1'])
        self.assertEqual(args.gain, 2.5)
        self.assertEqual(args.af_mode, 'manual')
        config, _ = app.timelapse_settings(args)
        self.assertTrue(config['detection']['enabled'])
        self.assertEqual(config['detection']['motion_capture']['interval_s'], 1)
        for argv in (['--iso', '100', '--gain', '2'], ['--rgain', '1.3'],
                     ['--af-lock', '--af-mode', 'auto']):
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                app.parse_args(argv)

    def test_preview_text_style_cli_and_config(self):
        default, _ = app.timelapse_settings(app.parse_args([]))
        self.assertEqual(default['preview']['text_style'], 'overlay')
        panel, _ = app.timelapse_settings(app.parse_args(['--text-style', 'panel']))
        self.assertEqual(panel['preview']['text_style'], 'panel')
        hidden, _ = app.timelapse_settings(app.parse_args(['--text-style', 'panel', '--no-text']))
        self.assertFalse(hidden['preview']['text'])
        self.assertEqual(hidden['preview']['text_style'], 'panel')
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            app.parse_args(['--text-style', 'other'])

    def test_absolute_grid_and_stop(self):
        machine = app.Scheduler(2, max_frames=2)
        self.assertEqual(float(machine.next_capture), 0)
        a = machine.begin(0)
        self.assertEqual(a.number, 1)
        machine.finish(1.1, saved=True)
        self.assertEqual(float(machine.next_capture), 2)
        machine.begin(2)
        machine.finish(2.3, saved=True)
        self.assertEqual(machine.stopped, 'max_frames')
        # The wait uses the supplied absolute counter target.
        clock = iter((0., .5, 1.0))
        self.assertTrue(app.wait_absolute(1., threading.Event(), counter=lambda: next(clock)))

    def test_motion_no_change_change_and_roi(self):
        args = app.parse_args(['--motion', '--motion-interval', '1',
                               '--detect-threshold', '10', '--detect-area-percent', '10'])
        config, _ = app.timelapse_settings(args)
        observer = MotionObserver(config['detection'])
        machine = app.Scheduler(4)
        machine.queue(0, 'base_motion', interval=1, hold=0, return_mode='previous')
        machine.advance(0)
        bounds = (0, 0, 20, 20)
        still = np.zeros((40, 40, 3), np.uint8)
        outside = still.copy()
        outside[25:35, 25:35] = 255
        inside = still.copy()
        inside[5:15, 5:15] = 255
        self.assertIsNone(observer.observe(still, {'SensorTimestamp': 1}, bounds, .1, machine, image_saved=False))
        self.assertIsNone(observer.observe(outside, {'SensorTimestamp': 2}, bounds, .2, machine, image_saved=False))
        machine.advance(.2)
        self.assertFalse(machine.burst)
        pair = observer.observe(inside, {'SensorTimestamp': 3}, bounds, .3, machine, image_saved=False)
        self.assertIsNotNone(pair)
        self.assertEqual(pair[0]['before_metadata']['SensorTimestamp'], 2)
        self.assertEqual(pair[0]['after_metadata']['SensorTimestamp'], 3)
        machine.advance(.3)
        self.assertTrue(machine.burst)
        self.assertEqual(float(machine.next_capture), .3)
        self.assertTrue(any(e['kind'] == 'motion_trigger' for e in machine.events))

    def test_same_request_metadata_and_preview_isolation(self):
        settings = {'transforms': {'rotate': 0, 'grayscale': False, 'inverse': False}}
        view = TimelapsePreview(False, settings, (40, 40), (0, 0, 20, 20))
        view.settings['transforms']['inverse'] = True
        self.assertFalse(settings['transforms']['inverse'])
        with tempfile.TemporaryDirectory() as root:
            output = dict(base_dir=root, datetime_dir=True, name='', prefix='image-',
                          digits=4, first_number=1, format='png', jpeg_quality=90, artist='')
            session = {'camera': {'settings': settings}, 'roi': None,
                       'detection': {'disabled': True, 'enabled': False}, 'schedule': None}
            class Cap:
                sensor_mode = {'size': (40, 40)}
                actual_configuration = {'main': {'size': (40, 40)}}
            store = app.SessionStore(root, output, session, {'name': 'fake'}, Cap(), [], 200)
            store.capture_window = app.CaptureWindow(.1)
            clock = app.SessionClock()
            timing = app.CycleTiming(clock)
            machine = app.Scheduler(2)
            attempt = machine.begin(0)
            record = {'frame_metadata': {'SensorTimestamp': 100, 'ExposureTime': 1000,
                                         'AnalogueGain': 2., 'DigitalGain': 1.,
                                         'ColourGains': (1., 1.)},
                      'requested_controls': {'ExposureTime': {'value': 1000},
                                             'AnalogueGain': {'value': 2.},
                                             'ColourGains': {'value': (1., 1.)}},
                      'af': {'mode': 'manual'}, 'verification': {'accepted': True}}
            row = store.save(1, np.zeros((40, 40, 3), np.uint8), record,
                             '2026-01-01T00:00:00', .1, timing, attempt, clock, 2)
            self.assertEqual(row['frame_received_s'], '0.100000000')
            frame = store.frames.name
            store.close()
            import json
            item = json.loads(Path(frame).read_text().splitlines()[0])
            self.assertEqual(item['metadata']['SensorTimestamp'], 100)
            self.assertEqual(item['requested_iso'], 200)

    def test_preview_fov_roi_geometry_and_initial_window_guard(self):
        window = SimpleNamespace(name='tlcam', screen=(1280, 720), normal=(900, 600),
                                 fullscreen=False, show=Mock(), _open=Mock(), close=Mock(),
                                 is_closed=Mock(return_value=False))
        settings = {'transforms': {'rotate': 0, 'grayscale': False, 'inverse': False}}
        factory = Mock(return_value=window)
        view = TimelapsePreview(True, settings, (128, 96), (40, 28, 32, 16),
                                view='fov', window_factory=factory)
        self.assertEqual(factory.call_args.kwargs['flags'],
                         cv2.WINDOW_NORMAL | cv2.WINDOW_FREERATIO | cv2.WINDOW_GUI_NORMAL)
        pixels = np.zeros((96, 128, 3), np.uint8)
        with patch('cv2.resizeWindow'), patch('cv2.destroyWindow'):
            view.show(pixels)
            self.assertEqual(window.show.call_args.args[0].shape[:2], (96, 128))
            self.assertEqual(window.show.call_args.kwargs['text_style'], 'overlay')
            view.roi_view = True
            view.show(pixels)
            self.assertEqual(window.show.call_args.args[0].shape[:2], (16, 32))
            with patch('cv2.waitKey', return_value=ord('t')):
                view.poll()
            self.assertEqual(window.show.call_args.args[1], ())
            self.assertEqual(window.show.call_args.kwargs['text_style'], 'overlay')
        self.assertEqual(window.minimum_image_size, (160, 120))
        window._open.assert_called_once()
        self.assertFalse(settings['transforms']['inverse'])
        with patch('cv2.getWindowProperty', return_value=1), \
             patch('cv2.getWindowImageRect', return_value=(0, 0, 1100, 550)):
            diagnostic = view.diagnostics()
        self.assertEqual(diagnostic['show_count'], 3)
        self.assertEqual(diagnostic['created_thread'], diagnostic['show_thread'])
        self.assertEqual(diagnostic['image_rect'], (0, 0, 1100, 550))
        with patch('cv2.waitKey', return_value=ord('q')):
            view.poll()
        self.assertEqual(view.diagnostics()['close_reason'], 'quit_key')
        self.assertEqual(view.diagnostics()['poll_count'], 2)

    def test_text_styles_are_display_only_and_shared_default_stays_panel(self):
        source = np.full((90, 240, 3), 180, np.uint8)
        window = PreviewWindow.__new__(PreviewWindow)
        window.name = 'test'
        window.display_width = None
        window.size = Mock(return_value=(240, 90))
        with patch('cv2.imshow') as shown, patch('cv2.rectangle', wraps=cv2.rectangle) as rectangles:
            window.show(source, ['READY'], text_style='overlay')
            overlay = shown.call_args.args[1].copy()
            self.assertEqual(rectangles.call_count, 0)
            self.assertFalse(np.array_equal(overlay, source))
            self.assertTrue(np.array_equal(source, np.full_like(source, 180)))
            window.show(source, ['READY'], text_style='panel')
            self.assertGreater(rectangles.call_count, 0)
            self.assertTrue(np.array_equal(source, np.full_like(source, 180)))
            rectangles.reset_mock()
            window.show(source, ['READY'])
            self.assertGreater(rectangles.call_count, 0)
            rectangles.reset_mock()
            window.show(source, [], text_style='overlay')
            self.assertEqual(rectangles.call_count, 0)
            window.show(source, [], text_style='panel')
            self.assertEqual(rectangles.call_count, 0)

    def test_display_fits_complete_fov_without_stretching(self):
        image = np.full((2, 4, 3), 153, np.uint8)
        image[:, 0] = 50
        image[:, -1] = 200
        fitted = fit_image(image, 8, 8)
        self.assertEqual(fitted.shape, (8, 8, 3))
        self.assertTrue(np.all(fitted[:2] == 0))
        self.assertTrue(np.all(fitted[6:] == 0))
        self.assertTrue(np.all(fitted[2:6, :2] == 50))
        self.assertTrue(np.all(fitted[2:6, -2:] == 200))

    def test_window_flags_default_and_reopen(self):
        with patch('camera_shared.camera_preview.screen_size', return_value=(1280, 720)), \
             patch('cv2.namedWindow') as named, patch('cv2.resizeWindow'):
            window = PreviewWindow('default')
            named.assert_called_once_with('default', cv2.WINDOW_NORMAL | cv2.WINDOW_KEEPRATIO)
            custom = cv2.WINDOW_NORMAL | cv2.WINDOW_FREERATIO | cv2.WINDOW_GUI_NORMAL
            window = PreviewWindow('tlcam', flags=custom)
            window._open()
            self.assertEqual(named.call_args.args, ('tlcam', custom))


if __name__ == '__main__':
    unittest.main()
