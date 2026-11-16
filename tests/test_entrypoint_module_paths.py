"""Camera-free startup checks from a foreign working directory and symlink path."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINTS = (
    'apps/analysis/video/video-rescale.py',
    'apps/analysis/video/video-timing.py',
    'apps/calibration/awb/awbcal-usb.py',
    'apps/calibration/awb/ct-hysteresis-usb.py',
    'apps/calibration/awb/ct-settling-usb.py',
    'apps/calibration/awb/ct-sweep-usb.py',
    'apps/calibration/camera-characterization/camera-config.py',
    'apps/calibration/camera-characterization/campreview-usb.py',
    'apps/media/video-to-images/vid2pic.py',
    'apps/roi/analysis/roi-info.py',
    'apps/roi/editor/roi-camera-usb.py',
    'apps/roi/editor/roi-select-ar.py',
    'apps/roi/editor/roi-select.py',
    'apps/roi/extraction/roi-autocrop.py',
    'apps/roi/extraction/roi-crop.py',
    'apps/roi/extraction/roi-ini2json.py',
    'apps/roi/extraction/roi-margins.py',
    'apps/roi/extraction/roi-pad-v2.py',
)

class EntrypointTests(unittest.TestCase):
    def check_help(self, command, relative, cwd):
        env = dict(os.environ)
        env.pop('PYTHONPATH', None)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        result = subprocess.run([sys.executable, '-EB', str(command), '--help'],
                                cwd=cwd, env=env, text=True, capture_output=True,
                                timeout=30)
        if Path(relative).name.startswith('ct-') and sys.platform != 'win32':
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn('Windows/DirectShow', result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('usage:', result.stdout.lower())
        self.assertNotIn('ModuleNotFoundError', result.stderr)
        self.assertNotIn('ImportError', result.stderr)

    def test_absolute_paths_from_unrelated_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            for relative in ENTRYPOINTS:
                with self.subTest(entrypoint=relative):
                    self.check_help(ROOT / relative, relative, temp)

    @unittest.skipUnless(hasattr(os, 'symlink'), 'symlinks unavailable')
    def test_symlinked_commands_resolve_payload(self):
        with tempfile.TemporaryDirectory() as temp:
            for relative in ENTRYPOINTS:
                link = Path(temp) / Path(relative).name
                try:
                    link.symlink_to(ROOT / relative)
                except OSError as exc:
                    self.skipTest(str(exc))
                with self.subTest(entrypoint=relative):
                    self.check_help(link, relative, temp)

if __name__ == '__main__':
    unittest.main()
