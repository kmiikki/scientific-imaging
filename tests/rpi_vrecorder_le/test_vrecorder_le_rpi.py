"""Focused offline checks for the RPi Light Edition port."""
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'apps/capture/rpi'))
sys.path.insert(0, str(ROOT / 'apps/capture/usb'))
SPEC = importlib.util.spec_from_file_location('rpi_le_test_entry', ROOT / 'apps/capture/rpi/vrecorder-le-rpi.py')
APP = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = APP
SPEC.loader.exec_module(APP)
from rpi_vrecorder_le.recording import Recorder, sensor_time
from rpi_vrecorder_le import preview as preview_module
from rpi_vrecorder_le import recording


class FakeCapture:
    actual_configuration = {'main': {'size': (16, 12), 'format': 'RGB888'}}
    metadata = {}

    def requested_controls(self):
        return {'ExposureTime': {'mode': 'manual', 'value': 8000},
                'AnalogueGain': {'mode': 'manual', 'value': 2.0},
                'ColourGains': {'mode': 'manual', 'value': (1.1, 1.2)},
                'LensPosition': {'mode': 'manual', 'value': 1.0}}


class CLITests(unittest.TestCase):
    def test_iso_wb_and_focus_selection(self):
        args = APP.parse_args(['--ISO', '800', '--rgain', '1.1', '--bgain', '1.2',
                               '--no-auto-wb', '--af-lock'])
        self.assertEqual((args.iso, args.gain), (800, 8))
        self.assertEqual((args.rgain, args.bgain, args.auto_wb), (1.1, 1.2, False))
        self.assertEqual(args.af_mode, 'manual')
        self.assertEqual(APP.parse_args(['--af-mode', 'auto']).af_mode, 'auto')
        self.assertEqual(APP.parse_args(['--lens-position', '1.5']).lens_position, 1.5)
        for bad in (['--iso', '200', '--gain', '2'], ['--rgain', '1.2'],
                    ['--rgain', '1', '--bgain', '1', '--auto-wb'],
                    ['--af-lock', '--af-mode', 'auto'],
                    ['--af-mode', 'manual'], ['--exposure', '10', '--auto-exposure']):
            with self.subTest(bad=bad), patch('sys.stderr'):
                with self.assertRaises(SystemExit):
                    APP.parse_args(bad)

    def test_interactive_wb_and_focus(self):
        modes = [{'size': (16, 12), 'bit_depth': 10, 'fps': 10}]
        for response, expected in [('auto', ('auto', False, None)),
                                   ('lock', ('manual', True, None)),
                                   ('manual', ('manual', False, 1.5))]:
            answers = iter(['', '', '', '', '', '', 'manual', '1.1', '1.2',
                            response] + (['1.5'] if response == 'manual' else []))
            args = APP.parse_args([])
            APP.interactive_controls(args, {'controls': {'AfMode': (0, 1, 0)}}, modes,
                                     read=lambda _: next(answers), write=lambda _: None)
            self.assertEqual((args.auto_wb, args.rgain, args.bgain), (False, 1.1, 1.2))
            self.assertEqual((args.af_mode, args.af_lock, args.lens_position), expected)
        answers = iter(['', '', '', '', '', '', '', ''])
        args = APP.parse_args([])
        APP.interactive_controls(args, {'controls': {}}, modes,
                                 read=lambda _: next(answers), write=lambda _: None)
        self.assertIsNone(args.af_mode)  # IMX477 receives no AF control.

    def test_stale_sensor_timestamp_rejected(self):
        with self.assertRaises(ValueError):
            sensor_time({'SensorTimestamp': 100}, 100)

    def test_working_directory_output_and_le_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(APP.Path, 'cwd', return_value=Path(tmp)):
                options = APP.choose_output(APP.parse_args(['--output', 'clips']), {})
            self.assertEqual(options['output'], Path(tmp, 'clips'))
            with self.assertRaisesRegex(ValueError, 'outside LE'):
                APP.choose_output(APP.parse_args([]), {'motion': {'resources': ['motion.json']}})


class RecordingTests(unittest.TestCase):
    def test_lossless_same_request_metadata_and_sensor_pts(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = Path.cwd()
            os.chdir(tmp)
            try:
                cap = FakeCapture()
                rec = Recorder(cap, {'name': 'fake', 'num': 0},
                               {'size': (16, 12), 'bit_depth': 10}, (16, 12), 5,
                               Path(tmp) / 'out', requested_iso=200)
                rec.start('record0001', 1)
                for i in range(40):
                    meta = {'SensorTimestamp': 1_000_000_000 + i * 200_000_000,
                            'ExposureTime': 8000, 'FrameDuration': 200000,
                            'AnalogueGain': 2.0, 'DigitalGain': 1.03,
                            'ColourGains': (1.1, 1.2), 'LensPosition': 1.0}
                    cap.metadata = meta
                    rec.consume(np.full((12, 16, 3), i, np.uint8), meta,
                                {'af': {'mode': 'manual', 'actual_lens_position': 1.0},
                                 'verification': {'accepted': True}},
                                100_000_000_000 + i * 200_000_000)
                    if rec.state == 'COMPLETED_WITH_INTEGRITY_WARNINGS':
                        break
                self.assertEqual(rec.state, 'COMPLETED_WITH_INTEGRITY_WARNINGS')
                paths = sorted(p.name for p in rec.output.glob('record0001.*'))
                self.assertEqual(paths, ['record0001.json', 'record0001.log',
                                         'record0001.mkv', 'record0001.pts',
                                         'record0001.timestamps.jsonl'])
                report = json.loads((rec.output / 'record0001.json').read_text())
                rows = [json.loads(line) for line in
                        (rec.output / 'record0001.timestamps.jsonl').read_text().splitlines()]
                self.assertEqual(report['requested_iso'], 200)
                self.assertEqual(report['requested_frame_duration_us'], 200000)
                self.assertEqual(len(rows), rec.frame_count)
                self.assertEqual([row['reported_exposure_us'] for row in rows], [8000] * len(rows))
                self.assertEqual([row['reported_frame_duration_us'] for row in rows], [200000] * len(rows))
                self.assertTrue(all(row['reported_colour_gains'] == [1.1, 1.2] for row in rows))
                self.assertTrue(all(row['focus']['mode'] == 'manual' for row in rows))
                self.assertEqual([row['requested_pts_us'] for row in rows],
                                 [200000 * i for i in range(len(rows))])
                decoded = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(rec.output / 'record0001.mkv'),
                                          '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-'],
                                         check=True, capture_output=True).stdout
                self.assertEqual(len(decoded), len(rows) * 16 * 12 * 3)
                for i, row in enumerate(rows):
                    self.assertEqual(set(decoded[i * 576:(i + 1) * 576]),
                                     {int((row['sensor_timestamp_ns'] - 1_000_000_000) / 200_000_000)})
                with self.assertRaises(FileExistsError):
                    rec.start('record0001', 1)
            finally:
                os.chdir(previous)


class FailureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.output = Path(tmp.name)
        self.frame = np.zeros((12, 16, 3), dtype=np.uint8)

    def active_recorder(self):
        cap = FakeCapture()
        rec = Recorder(cap, {'name': 'fake'}, {}, (16, 12), 5, self.output)
        self.addCleanup(rec.close)
        rec.start('record0001', 30)
        snapshot = {'af': {}, 'verification': {}}
        for i in range(30):
            stamp = 1_000_000_000 + i * 200_000_000
            if rec.consume(self.frame, {'SensorTimestamp': stamp}, snapshot, stamp):
                return rec
        self.fail('Fixture never reached RECORDING')

    def assert_private_failure(self, message, frames):
        self.assertEqual(list(self.output.glob('record0001.*')), [])
        pending = self.output/'.record0001.pending'
        report = json.loads((pending/'failure.json').read_text())
        self.assertEqual(report['status'], 'failed')
        self.assertFalse(report['integrity']['publication_performed'])
        self.assertEqual((report['error'], report['frames']), (message, frames))
        if frames:
            self.assertGreater((pending/'recording.mkv').stat().st_size, 0)
            self.assertEqual(len((pending/'timestamps.jsonl').read_text().splitlines()), frames)
        return report

    def run_reader_failure(self, recorded):
        # Hold the producer until the real consumer has accepted exactly N frames.
        acknowledged = threading.Event()
        cap = Mock(spec=['modes', 'configure', 'picam', '_changed', 'frame_limits', 'start',
                         'read', 'metadata', '_snapshot', 'actual_configuration',
                         'requested_controls', 'release'])
        mode = {'size': (16, 12), 'fps': 10}
        cap.modes, cap.frame_limits = [mode], (1000, 1000000)
        cap.picam.camera_configuration.return_value = {}
        cap.requested_controls.return_value = {}
        cap._snapshot.return_value = {'af': {}, 'verification': {}}
        reads = 0

        def read(**kwargs):
            nonlocal reads
            # First read is a startup control check, second opens the test gate.
            if reads == (recorded + 2 if recorded else 1):
                if recorded and not acknowledged.wait(5):
                    raise TimeoutError('Fixture consumer did not acknowledge the frames')
                raise OSError('camera link lost')
            reads += 1
            cap.metadata = {'SensorTimestamp': reads * 100000000, 'FrameDuration': 100000}
            return True, self.frame

        consume = Recorder.consume

        def observe(rec, *args):
            accepted = consume(rec, *args)
            if accepted and rec.frame_count == recorded:
                acknowledged.set()
            return accepted

        cap.read.side_effect = read
        cap.release.side_effect = RuntimeError('secondary release error')
        config = {'settings': {'exposure': {}}, 'mode': mode, 'sources': [], 'resolution': (16, 12)}
        args = APP.parse_args(['--auto-record', '--duration', '30', '--camera', '0',
                               '--resolution', '16x12', '--fps', '10', '--preview', 'off',
                               '--output', str(self.output)])
        with (patch.object(APP.still.rc, 'PicameraCapture', return_value=cap),
              patch.object(APP.still, 'settings_for', return_value=config),
              patch.object(APP.video_config, 'load', return_value=({}, [], None)),
              patch.object(recording.Stability, 'add', return_value={'fixture': True}),
              patch.object(Recorder, 'consume', observe), patch('sys.stdin', io.StringIO()),
              self.assertRaisesRegex(OSError, 'camera link lost')):
            APP.run(args, cameras=[{'num': 0, 'name': 'fixture', 'key': 'fixture'}])
        cap.release.assert_called_once()
        report = self.assert_private_failure('camera link lost', recorded)
        self.assertEqual(report['failure_phase'], 'RECORDING' if recorded else 'STARTING')

    def test_reader_fails_after_twelve_recorded_frames(self):
        self.run_reader_failure(12)

    def test_reader_fails_before_first_recorded_frame(self):
        self.run_reader_failure(0)

    def test_finalization_failure(self):
        rec = self.active_recorder()
        with patch.object(recording, 'probe_stream', side_effect=ValueError('invalid MKV')):
            with self.assertRaisesRegex(ValueError, 'invalid MKV'):
                rec.stop()
        rec.close()
        self.assert_private_failure('invalid MKV', 1)

    def test_reader_fails_during_finalization(self):
        rec = self.active_recorder()
        verify = recording.decode_diagnostics

        def verify_with_fault(*args):
            rec.capture_health.fail(OSError('reader stopped during verification'))
            return verify(*args)

        with patch.object(recording, 'decode_diagnostics', verify_with_fault):
            with self.assertRaisesRegex(OSError, 'reader stopped during verification'):
                rec.stop()
        self.assert_private_failure('reader stopped during verification', 1)

    def test_encoder_failure_and_repeated_cleanup(self):
        rec = self.active_recorder()
        rec.stream = Mock()
        rec.stream.encode.side_effect = OSError('encoder failed')
        with self.assertRaisesRegex(OSError, 'encoder failed'):
            rec.consume(self.frame, {'SensorTimestamp': rec.previous_sensor_ns + 100000000},
                        {'af': {}, 'verification': {}}, 0)
        rec.rows.close()
        rec.rows = Mock()
        rec.rows.close.side_effect = OSError('sidecar close failed')
        with self.assertRaisesRegex(OSError, 'sidecar close failed'):
            rec.close()
        rec.close()
        self.assertEqual(rec.state, 'FAILED')
        self.assertIsNone(rec.writer)
        self.assertIsNone(rec.log)
        self.assert_private_failure('encoder failed', 1)

    def test_invalid_sensor_metadata(self):
        rec = self.active_recorder()
        with self.assertRaisesRegex(ValueError, 'SensorTimestamp') as caught:
            rec.consume(self.frame, {}, {}, 0)
        rec.close()
        self.assert_private_failure(str(caught.exception), 1)

    def test_close_without_stop_cannot_publish(self):
        rec = self.active_recorder()
        rec.close()
        rec.close()
        self.assert_private_failure('Recorder closed without an explicit stop', 1)


class PreviewTests(unittest.TestCase):
    def test_overlay_gui_pump_and_display_only_transform(self):
        class Window:
            screen = (1920, 1080)
            fullscreen = False
            name = 'test'
            def __init__(self, *a, **kw):
                self.shown = []
            def show(self, image, lines, *, text_style):
                self.shown.append((image.copy(), tuple(lines), text_style))
            def is_closed(self): return False
            def close(self): pass
            def toggle_fullscreen(self): self.fullscreen = not self.fullscreen
        class Still:
            @staticmethod
            def preview_image(frame, settings, bounds, resolution, roi_view):
                result = frame.copy()
                result[0, 0] = 255  # display-only alteration
                return result
        pixels = np.zeros((12, 16, 3), np.uint8)
        settings = {'transforms': {'rotate': 0, 'grayscale': False, 'inverse': False}}
        with patch.object(preview_module, 'PreviewWindow', Window), \
             patch.object(preview_module.cv2, 'resizeWindow'):
            preview = preview_module.Preview(Still(), settings, (16, 12), (2, 2, 8, 6))
            preview.show(pixels)
            with patch.object(preview_module.cv2, 'waitKey', side_effect=[ord('t'), ord('t'), ord('v')]):
                for _ in range(3): preview.poll()
            self.assertEqual(preview.poll_count, 3)
            self.assertEqual(preview.window.shown[0][2], 'overlay')
            self.assertEqual(preview.window.shown[0][0][0, 0, 0], 255)
            self.assertEqual(pixels[0, 0, 0], 0)
            self.assertTrue(preview.roi_view)
            preview.close()


if __name__ == '__main__':
    unittest.main()
