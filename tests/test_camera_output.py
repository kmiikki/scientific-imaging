"""Camera-free regressions for shared output levels and explicit ROI diagnostics."""
import argparse
import contextlib
import io
import logging
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'apps/capture/usb'))

from camera_shared.terminal_output import add_output_arguments, configure_pi_logging, resolve_output_level
from tlcam.config import resolve
from vrecorder import session_cli


class CameraTerminalOutputTests(unittest.TestCase):
    def test_normal_and_verbose_preserve_picamera2_warnings(self):
        parser = argparse.ArgumentParser()
        add_output_arguments(parser)
        capture = io.StringIO()
        logger = logging.Logger('test-camera-output')
        logger.addHandler(logging.StreamHandler(capture))
        with patch.dict(os.environ, {}), patch('logging.getLogger', return_value=logger):
            os.environ.pop('LIBCAMERA_LOG_LEVELS', None)
            for argv, verbose in (([], False), (['-v'], True), (['--verbose'], True)):
                args = resolve_output_level(parser.parse_args(argv))
                self.assertEqual(args.verbose, verbose)
                self.assertFalse(args.debug)
                configure_pi_logging(args.debug)
                self.assertEqual(os.environ['LIBCAMERA_LOG_LEVELS'], '*:WARN')
                logger.info('routine startup')
                logger.warning('measured control warning')
                logger.error('camera disconnected')
        lines = capture.getvalue().splitlines()
        self.assertEqual(lines, ['measured control warning', 'camera disconnected'] * 3)

    def test_debug_includes_verbose_and_overrides_default_camera_threshold(self):
        parser = argparse.ArgumentParser()
        add_output_arguments(parser)
        args = resolve_output_level(parser.parse_args(['--debug']))
        self.assertTrue(args.verbose)
        self.assertTrue(args.debug)
        logger = logging.Logger('test-camera-output')
        capture = io.StringIO()
        logger.addHandler(logging.StreamHandler(capture))
        with patch.dict(os.environ, {'LIBCAMERA_LOG_LEVELS': '*:WARN'}), patch('logging.getLogger', return_value=logger):
            configure_pi_logging(args.debug)
            self.assertEqual(os.environ['LIBCAMERA_LOG_LEVELS'], '*:DEBUG')
            logger.debug('request diagnostic')
            configure_pi_logging(args.debug, libcamera_level='INFO')
            self.assertEqual(os.environ['LIBCAMERA_LOG_LEVELS'], '*:INFO')
        self.assertEqual(capture.getvalue(), 'request diagnostic\n')

    def test_timelapse_keeps_optional_roi_status_in_metadata_without_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            resolved = resolve(cwd=directory, check_output=False, overrides={
                'camera': {'settings': {'resolution': {'width': 160, 'height': 100}}},
            })
            self.assertEqual(resolved.roi_status['status'], 'NOT_FOUND')
            self.assertFalse(any('ROI:' in warning for warning in resolved.warnings))

            (Path(directory) / 'roi.json').write_text('{}')
            invalid = resolve(cwd=directory, check_output=False, overrides={
                'camera': {'settings': {'resolution': {'width': 160, 'height': 100}}},
            })
            self.assertEqual(invalid.roi_status['status'], 'INVALID')
            self.assertTrue(any('ROI:' in warning for warning in invalid.warnings))

    def test_vrecorder_warns_for_explicit_missing_roi_in_fov_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            startup = ['--synthetic', '--output', directory]
            for roi_args, expected in (([], False), (['--roi', str(Path(directory) / 'absent.json')], True)):
                args = session_cli.parser().parse_args(startup + roi_args)
                stdout = io.StringIO()
                stderr = io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    _, _ = session_cli.configure(args)
                self.assertIn('RECORDING FOV', stdout.getvalue())
                self.assertEqual('WARNING: ROI:' in stderr.getvalue(), expected)
                if expected:
                    self.assertIn('absent.json', stderr.getvalue())


if __name__ == '__main__':
    unittest.main()
