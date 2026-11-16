"""Policy and real FFmpeg/ffprobe tests without a physical camera."""
import json
from copy import deepcopy
import os
import signal
import sys
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from vrecorder.cli import main, output_paths, parser
from vrecorder.config import load_settings, prepare_controls, select_camera, select_mode, strict_exposure, verify_live
from vrecorder.runtime import command, extract_pts, finalize, pts_rows, record
from camera_shared.backends.usb.controls import CameraControls
from camera_shared import camera_common

CAMERA = {'key': '045e:0772', 'name': 'LifeCam', 'device': '/dev/video0', 'serial': 'one'}
MODES = [{'width': 640, 'height': 480, 'pixel_format': 'YUYV', 'fps': [30, 15]},
         {'width': 1920, 'height': 1080, 'pixel_format': 'MJPG', 'fps': [30]}]
CONTROLS = {'auto_exposure': {'value': 1, 'menu': {1: 'Manual Mode', 3: 'Aperture Priority Mode'}},
            'exposure_time_absolute': {'value': 39, 'min': 1, 'max': 10000, 'step': 1}}


def synthetic_command(camera, mode, output, duration=None):
    argv = command(camera, (64, 48, 'YUYV', 10), output, duration)
    start, end = argv.index('-f'), argv.index('-map')
    argv[start:end] = ['-re', '-f', 'lavfi', '-i', 'testsrc2=size=64x48:rate=10']
    return argv


class FixedFPSControlTests(unittest.TestCase):
    def setUp(self):
        self.camera = dict(CAMERA, key='32e4:5234', name='Generic UVC')
        self.controls = deepcopy(CONTROLS)
        self.controls.update({
            'exposure_dynamic_framerate': {'value': 1, 'min': 0, 'max': 1, 'step': 1},
            'white_balance_automatic': {'value': 1, 'min': 0, 'max': 1, 'step': 1},
        })

    def apply(self, settings, *, fixed=True, mismatch=False):
        def write(camera, name, value):
            if not (mismatch and name == 'exposure_dynamic_framerate'):
                self.controls[name]['value'] = value
            return True
        adapter = CameraControls(self.camera, None, True, fixed_fps=fixed)
        with patch('camera_shared.backends.usb.camera_usb.get_controls', side_effect=lambda _: deepcopy(self.controls)), \
             patch('camera_shared.backends.usb.camera_usb.set_control', side_effect=write) as setter:
            pairs = prepare_controls(adapter, settings, 120)
            actual = adapter.apply(settings)
            return adapter, pairs, actual, setter.call_args_list

    def test_supported_control_zero_and_auto_exposure_kept_on(self):
        _, pairs, _, calls = self.apply({'exposure': {'auto': True}})
        self.assertEqual(dict(pairs)['exposure_dynamic_framerate'], 0)
        self.assertEqual(self.controls['auto_exposure']['value'], 3)
        self.assertEqual(self.controls['exposure_dynamic_framerate']['value'], 0)
        self.assertEqual(calls[-1].args[1:], ('exposure_dynamic_framerate', 0))

    def test_manual_zero_preserves_ms_and_native_raw_units(self):
        settings = {'exposure': {'auto': False, 'exposure_ms': 1}}
        _, pairs, actual, _ = self.apply(settings)
        self.assertEqual(self.controls['auto_exposure']['value'], 1)
        self.assertEqual(dict(pairs)['exposure_time_absolute'], 10)
        self.assertEqual(dict(pairs)['exposure_dynamic_framerate'], 0)
        self.assertEqual(actual['exposure_ms'], 1)
        self.assertEqual(settings['exposure']['exposure_ms'], 1)

    def test_missing_control_does_not_attempt_write(self):
        del self.controls['exposure_dynamic_framerate']
        _, pairs, _, calls = self.apply({'exposure': {'auto': True}})
        self.assertNotIn('exposure_dynamic_framerate', dict(pairs))
        self.assertTrue(all(c.args[1] != 'exposure_dynamic_framerate' for c in calls))

    def test_readback_mismatch_is_existing_fatal_error(self):
        with self.assertRaisesRegex(RuntimeError, 'Control verification failed: exposure_dynamic_framerate=0'):
            self.apply({'exposure': {'auto': True}}, mismatch=True)

    def test_nonvideo_default_keeps_dynamic_policy(self):
        _, pairs, _, _ = self.apply({'exposure': {'auto': True}}, fixed=False)
        self.assertNotIn('exposure_dynamic_framerate', dict(pairs))
        self.assertEqual(self.controls['exposure_dynamic_framerate']['value'], 1)

    def test_invalid_exposure_rejected_before_any_control_write(self):
        adapter = CameraControls(self.camera, None, True, fixed_fps=True)
        with patch('camera_shared.backends.usb.camera_usb.get_controls', return_value=self.controls), \
             patch('camera_shared.backends.usb.camera_usb.set_control') as setter:
            with self.assertRaisesRegex(ValueError, 'frame period'):
                prepare_controls(adapter, {'exposure': {'auto': False, 'exposure_ms': 8.4}}, 120)
            setter.assert_not_called()

    def test_fixed_policy_does_not_bypass_lifecam_applied_exposure_check(self):
        adapter = CameraControls(CAMERA, None, True, fixed_fps=True)
        with patch('camera_shared.backends.usb.camera_usb.get_controls', return_value=self.controls), \
             patch('camera_shared.backends.usb.camera_usb.set_control') as setter:
            with self.assertRaisesRegex(ValueError, 'Applied exposure'):
                prepare_controls(adapter, {'exposure': {'auto': False, 'exposure_ms': .7}}, 1250)
            setter.assert_not_called()

    def test_dynamic_change_on_stream_open_is_fatal(self):
        text = "Width/Height : 640/480\nPixel Format : 'YUYV'\nFrames per second: 30.000 (30/1)\n"
        with patch('vrecorder.config.subprocess.run', return_value=Mock(stdout=text)), \
             patch('camera_shared.backends.usb.camera_usb.get_controls', return_value=self.controls):
            with self.assertRaisesRegex(RuntimeError, 'Control changed.*exposure_dynamic_framerate'):
                verify_live(self.camera, (640,480,'YUYV',30), [('exposure_dynamic_framerate',0)])

    def test_cli_real_adapter_records_fixed_control_or_continues_when_absent(self):
        # Exercise the application's actual adapter opt-in, requested JSON and live
        # verification. Only capture/ffprobe/device ioctls are replaced, no hardware.
        for supported, auto in [(True, True), (True, False), (False, True)]:
            with self.subTest(supported=supported, auto=auto), tempfile.TemporaryDirectory() as td:
                self.setUp()
                if not supported:
                    del self.controls['exposure_dynamic_framerate']
                def write(camera, name, value):
                    self.controls[name]['value'] = value
                    return True
                def capture(argv, log, verify, stop):
                    observed = verify()
                    Path(argv[-1]).write_bytes(b'fake video')
                    return {'error':None, 'reported_frames':3, 'stop_reason':'completed', 'observed':observed}
                def pts(video, output):
                    output.write_text('# timecode format v2\n0\n100\n200\n')
                    return {'frames':3, 'sensor_exposure_start':False}
                video = Path(td)/'test.mkv'
                text = "Width/Height : 640/480\nPixel Format : 'YUYV'\nFrames per second: 30.000 (30/1)\n"
                with patch('vrecorder.cli.shutil.which', return_value='/bin/tool'), \
                     patch('vrecorder.cli.usb.discover_cameras', return_value=[self.camera]), \
                     patch('vrecorder.cli.usb.get_modes', return_value=MODES), \
                     patch('camera_shared.backends.usb.camera_usb.get_controls', side_effect=lambda _: deepcopy(self.controls)), \
                     patch('camera_shared.backends.usb.camera_usb.set_control', side_effect=write), \
                     patch('vrecorder.config.subprocess.run', return_value=Mock(stdout=text)), \
                     patch('vrecorder.cli.record', side_effect=capture), \
                     patch('vrecorder.cli.extract_pts', side_effect=pts):
                    args = ['--width','640','--height','480','--fourcc','YUYV','--fps','30','-t','.3','-o',str(video)]
                    args += ['--auto-exposure'] if auto else ['--exposure','1']
                    self.assertEqual(main(args),0)
                doc = json.loads(video.with_suffix('.json').read_text())
                self.assertEqual(doc['session']['status'], 'completed')
                self.assertEqual(doc['camera_config']['cameras'][self.camera['key']]['exposure']['auto'], auto)
                if not auto:
                    self.assertEqual(doc['camera_config']['cameras'][self.camera['key']]['exposure']['exposure_ms'],1)
                    self.assertEqual(doc['requested_controls']['exposure_time_absolute'],10)
                if supported:
                    self.assertEqual(doc['requested_controls']['exposure_dynamic_framerate'],0)
                    self.assertEqual(doc['recording_result']['observed']['controls']['exposure_dynamic_framerate'],0)
                else:
                    self.assertNotIn('exposure_dynamic_framerate',doc['requested_controls'])


class PolicyTests(unittest.TestCase):
    def _final_metadata_failure(self, exception):
        # Fail during controls, then fail final JSON publication. No camera.
        with tempfile.TemporaryDirectory() as td:
            adapter = Mock()
            adapter.prepare.return_value = []
            adapter.apply.side_effect = exception
            video = Path(td) / 'failure.mkv'
            with patch('vrecorder.cli.shutil.which', return_value='/bin/tool'), patch('vrecorder.cli.usb.discover_cameras', return_value=[CAMERA]), patch('vrecorder.cli.usb.get_modes', return_value=MODES), patch('vrecorder.cli.usb.get_controls', return_value={}), patch('vrecorder.cli.CameraControls', return_value=adapter), patch('vrecorder.cli.atomic_bytes', side_effect=[None, None, OSError('final metadata failed')]):
                return main(['--width', '640', '--height', '480', '--fourcc', 'YUYV', '--fps', '30', '-o', str(video)])

    def test_final_metadata_failure_returns_failure(self):
        self.assertEqual(self._final_metadata_failure(RuntimeError('setup failed')), 1)

    def test_final_metadata_failure_preserves_pending_system_exit(self):
        with self.assertRaises(SystemExit) as caught:
            self._final_metadata_failure(SystemExit(7))
        self.assertEqual(caught.exception.code, 7)

    def test_exact_manual_mode_and_interactive_choices(self):
        settings = {'resolution': {'width': 640, 'height': 480}, 'stream': {'fourcc': 'YUYV', 'fps': 15}}
        self.assertEqual(select_mode(MODES, settings), (640, 480, 'YUYV', 15))
        for n, expected in [(1, (640, 480, 'YUYV', 30)), (2, (640, 480, 'YUYV', 15)), (3, (1920, 1080, 'MJPG', 30))]:
            self.assertEqual(select_mode(MODES, {}, interactive=True, read=lambda _: str(n), write=lambda _: None), expected)

    def test_invalid_modes_fail(self):
        for modes, settings in [([], {}), (MODES, {}), (MODES, {'stream': {'fps': 200}}),
                                ([dict(MODES[0], fps=[float('nan')])], {})]:
            with self.assertRaises(ValueError):
                select_mode(modes, settings)

    def test_camera_identity_and_ambiguity(self):
        other = dict(CAMERA, device='/dev/video2', serial='two')
        self.assertEqual(select_camera([CAMERA, other], serial='two'), other)
        self.assertEqual(select_camera([CAMERA], device='/dev/video0'), CAMERA)
        for kwargs in ({}, {'key': '046d:082d'}):
            with self.assertRaises(ValueError):
                select_camera([CAMERA, other], **kwargs)

    def test_strict_requested_and_applied_exposure(self):
        names = {'exposure': 'exposure_time_absolute'}
        strict_exposure({'exposure': {'auto': False, 'exposure_ms': 10}}, [('exposure_time_absolute', 100)], names, 100)
        for ms, raw in [(10.1, 100), (7, 90)]:
            with self.assertRaisesRegex(ValueError, 'frame period'):
                strict_exposure({'exposure': {'auto': False, 'exposure_ms': ms}}, [('exposure_time_absolute', raw)], names, 125)
        strict_exposure({'exposure': {'auto': True, 'exposure_ms': 500}}, [], names, 200)

    def test_shared_lifecam_mapping_precedes_writes(self):
        settings = {'exposure': {'auto': False, 'exposure_ms': .7}}
        adapter = CameraControls(CAMERA, None, True)
        with patch('camera_shared.backends.usb.camera_usb.get_controls', return_value=CONTROLS), patch('camera_shared.backends.usb.camera_usb.set_control') as setter:
            self.assertEqual(dict(prepare_controls(adapter, settings, 1000))['exposure_time_absolute'], 9)
            with self.assertRaisesRegex(ValueError, 'Applied exposure'):
                prepare_controls(adapter, settings, 1250)
            setter.assert_not_called()
        self.assertEqual(settings['exposure']['exposure_ms'], .7)

    def test_other_camera_conversion_unchanged(self):
        adapter = CameraControls(dict(CAMERA, key='32e4:5234'), None, True)
        with patch('camera_shared.backends.usb.camera_usb.get_controls', return_value=CONTROLS):
            pairs = prepare_controls(adapter, {'exposure': {'auto': False, 'exposure_ms': .7}}, 1000)
            self.assertEqual(dict(pairs)['exposure_time_absolute'], 7)

    def test_inheritance_cli_and_ignored_dated_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            child = root / 'child'
            child.mkdir()
            base = camera_common.create_config('usb', defaults={}, cameras={CAMERA['key']: {
                'name': 'LifeCam', 'resolution': {'width': 1920, 'height': 1080},
                'stream': {'fourcc': 'MJPG', 'fps': 30}, 'exposure': {'auto': False, 'exposure_ms': 15.6}}})
            (root / 'usbcam.json').write_text(json.dumps(base))
            (child / 'usbcam.json').write_text(json.dumps(camera_common.create_config('usb', defaults={}, cameras={CAMERA['key']: {'exposure': {'exposure_ms': 7.8}}})))
            (child / 'usbcam-20261009-120000.json').write_text('not inherited')
            settings, sources = load_settings(CAMERA, parser().parse_args(['-e', '.6']), cwd=child)
            self.assertFalse(settings['exposure']['auto'])
            self.assertEqual(settings['exposure']['exposure_ms'], .6)
            self.assertEqual(settings['stream']['fps'], 30)
            self.assertEqual(sources, [root / 'usbcam.json', child / 'usbcam.json'])

    def test_live_negotiation_and_readback(self):
        text = "Width/Height : 1920/1080\nPixel Format : 'MJPG'\nFrames per second: 30.000 (30/1)\n"
        with patch('vrecorder.config.subprocess.run', return_value=Mock(stdout=text)), patch('camera_shared.backends.usb.camera_usb.get_controls', return_value=CONTROLS):
            self.assertEqual(verify_live(CAMERA, (1920, 1080, 'MJPG', 30), [('exposure_time_absolute', 39)])['stream']['fps'], 30)
            with self.assertRaisesRegex(RuntimeError, 'mode'):
                verify_live(CAMERA, (1920, 1080, 'MJPG', 60), [])
            with self.assertRaisesRegex(RuntimeError, 'Control changed'):
                verify_live(CAMERA, (1920, 1080, 'MJPG', 30), [('exposure_time_absolute', 40)])

    def test_one_input_no_resampling_and_list_arguments(self):
        argv = command(CAMERA, (1920, 1080, 'MJPG', 30), Path('test file.mkv'), 2)
        self.assertIsInstance(argv, list)
        self.assertEqual(argv.count('-i'), 1)
        self.assertEqual(argv[argv.index('-input_format') + 1], 'mjpeg')
        self.assertIn('passthrough', argv)
        self.assertNotIn('-r', argv)
        self.assertNotIn('-vf', argv)
        self.assertEqual(argv[-1], 'test file.mkv')

    def test_all_output_collisions_preserve_existing_files(self):
        with tempfile.TemporaryDirectory() as td:
            output = Path(td) / 'sample.mkv'
            for ext in ('mkv', 'pts', 'json', 'log'):
                existing = output.with_suffix('.' + ext)
                existing.write_bytes(b'original')
                with self.assertRaises(FileExistsError):
                    output_paths(output)
                self.assertEqual(existing.read_bytes(), b'original')
                existing.unlink()

    def test_pts_relative_ms_and_irregular_cadence(self):
        self.assertEqual(list(pts_rows(['1234.000000', '1234.010000', '1234.043000'])), [0, 10, 43])
        for rows in [['N/A'], ['nan'], ['1', '.9']]:
            with self.assertRaises(ValueError):
                list(pts_rows(rows))

    def test_startup_stall_requests_graceful_finalization(self):
        argv = [sys.executable, '-u', '-c', 'import sys; sys.stdin.readline()']
        result = record(argv, lambda _: None, lambda: {}, threading.Event(), startup_timeout=.05)
        self.assertIn('startup timeout', result['error'])
        self.assertFalse(result['forced_termination'])

    def test_running_frame_stall_requests_graceful_finalization(self):
        argv = [sys.executable, '-u', '-c', 'import sys; print("frame=1", flush=True); sys.stdin.readline()']
        result = record(argv, lambda _: None, lambda: {}, threading.Event(), stall_timeout=.05)
        self.assertIn('stopped delivering', result['error'])
        self.assertFalse(result['forced_termination'])

    def test_bounded_finalization_escalates(self):
        process = Mock()
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired('ffmpeg', 1), subprocess.TimeoutExpired('ffmpeg', 3), 0]
        self.assertTrue(finalize(process, timeout=1))
        process.stdin.write.assert_called_once_with('q\n')
        process.terminate.assert_called_once()
        process.kill.assert_called_once()


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'Requires FFmpeg tools')
class FFmpegTests(unittest.TestCase):
    def test_real_finite_video_with_matching_pts(self):
        with tempfile.TemporaryDirectory() as td:
            video, pts = Path(td) / 'test.mkv', Path(td) / 'test.pts'
            verify = Mock(return_value={'verified': True})
            result = record(synthetic_command(CAMERA, None, video, .5), lambda _: None, verify, threading.Event())
            self.assertIsNone(result['error'], result)
            verify.assert_called_once()
            self.assertEqual(extract_pts(video, pts)['frames'], 5)
            self.assertEqual(result['reported_frames'], 5)
            self.assertEqual(pts.read_text().splitlines(), ['# timecode format v2', '0.000000', '100.000000', '200.000000', '300.000000', '400.000000'])

    def test_real_user_stop_finalizes_playable_video(self):
        with tempfile.TemporaryDirectory() as td:
            video = Path(td) / 'stop.mkv'
            stop = threading.Event()
            timer = threading.Timer(.8, stop.set)
            timer.start()
            try:
                result = record(synthetic_command(CAMERA, None, video), lambda _: None, lambda: {}, stop)
            finally:
                timer.cancel()
            self.assertIsNone(result['error'], result)
            self.assertEqual(result['stop_reason'], 'user-stop')
            self.assertFalse(result['forced_termination'])
            self.assertGreater(extract_pts(video, video.with_suffix('.pts'))['frames'], 0)

    def test_ffmpeg_failure_is_reported(self):
        with tempfile.TemporaryDirectory() as td:
            argv = command(CAMERA, (64, 48, 'YUYV', 10), Path(td) / 'fail.mkv', .1)
            argv[argv.index('-i') + 1] = '/dev/nonexistent-vrecorder-test'
            result = record(argv, lambda _: None, lambda: {}, threading.Event())
            self.assertIsNotNone(result['error'])
            self.assertNotEqual(result['ffmpeg_returncode'], 0)

    def test_full_cli_metadata_without_physical_hardware(self):
        with tempfile.TemporaryDirectory() as td:
            video = Path(td) / 'session.mkv'
            adapter = Mock()
            adapter.prepare.return_value = []
            adapter.apply.return_value = {'exposure_ms': None}
            adapter.readback.return_value = {'exposure_ms': None}
            adapter.notices.return_value = []
            adapter.diagnostics.return_value = {}
            with patch('vrecorder.cli.shutil.which', return_value='/bin/tool'), patch('vrecorder.cli.usb.discover_cameras', return_value=[CAMERA]), patch('vrecorder.cli.usb.get_modes', return_value=MODES), patch('vrecorder.cli.usb.get_controls', return_value={}), patch('vrecorder.cli.CameraControls', return_value=adapter), patch('vrecorder.cli.verify_live', return_value={'verified': True}), patch('vrecorder.cli.command', side_effect=synthetic_command):
                code = main(['--width', '640', '--height', '480', '--fourcc', 'YUYV', '--fps', '30', '-t', '.3', '-o', str(video)])
            self.assertEqual(code, 0)
            doc = json.loads(video.with_suffix('.json').read_text())
            self.assertEqual(doc['session']['status'], 'completed')
            self.assertEqual(doc['pts']['frames'], 3)
            self.assertFalse(doc['pts']['sensor_exposure_start'])
            self.assertIn('started_epoch_s', doc['session'])
            self.assertTrue(all(not Path(path).is_absolute() for path in doc['outputs'].values()))
            self.assertFalse(Path(doc['camera']['device']).is_absolute())
            for suffix in ('.mkv', '.pts', '.json', '.log'):
                self.assertTrue(video.with_suffix(suffix).is_file())

    def test_actual_ctrl_c_finalizes_and_restores_signal_handler(self):
        with tempfile.TemporaryDirectory() as td:
            video = Path(td) / 'interrupt.mkv'
            original = signal.getsignal(signal.SIGINT)
            timer = None
            def verified(*args):
                nonlocal timer
                timer = threading.Timer(.1, lambda: os.kill(os.getpid(), signal.SIGINT))
                timer.start()
                return {'verified': True}
            adapter = Mock()
            adapter.prepare.return_value = []
            adapter.apply.return_value = {}
            adapter.readback.return_value = {}
            adapter.notices.return_value = []
            adapter.diagnostics.return_value = {}
            with patch('vrecorder.cli.shutil.which', return_value='/bin/tool'), patch('vrecorder.cli.usb.discover_cameras', return_value=[CAMERA]), patch('vrecorder.cli.usb.get_modes', return_value=MODES), patch('vrecorder.cli.usb.get_controls', return_value={}), patch('vrecorder.cli.CameraControls', return_value=adapter), patch('vrecorder.cli.verify_live', side_effect=verified), patch('vrecorder.cli.command', side_effect=synthetic_command):
                try:
                    code = main(['--width', '640', '--height', '480', '--fourcc', 'YUYV', '--fps', '30', '-o', str(video)])
                finally:
                    if timer:
                        timer.cancel()
                        timer.join()
            self.assertEqual(code, 0)
            self.assertEqual(signal.getsignal(signal.SIGINT), original)
            doc = json.loads(video.with_suffix('.json').read_text())
            self.assertEqual(doc['recording_result']['stop_reason'], 'user-stop')
            self.assertFalse(doc['recording_result']['forced_termination'])
            self.assertGreater(doc['pts']['frames'], 0)

    def test_control_verification_failure_still_finalizes(self):
        with tempfile.TemporaryDirectory() as td:
            video = Path(td) / 'verify-failure.mkv'
            result = record(synthetic_command(CAMERA, None, video), lambda _: None,
                            Mock(side_effect=RuntimeError('mode rejected')), threading.Event())
            self.assertEqual(result['error'], 'mode rejected')
            self.assertFalse(result['forced_termination'])
            self.assertGreater(extract_pts(video, video.with_suffix('.pts'))['frames'], 0)
