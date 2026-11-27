"""Check that the ROI menu resolves only commands in its managed prefix."""
import importlib.util
import json
from pathlib import Path
import tempfile
from unittest import TestCase, main
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "apps/roi/editor/roiapps.py"
SPEC = importlib.util.spec_from_file_location("spi_roi_menu", SOURCE)
MENU = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MENU)


class MenuInstallation(TestCase):
    def test_explicit_windows_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "runtime"
            entry = runtime / "apps/roi/editor/roiapps.py"
            entry.parent.mkdir(parents=True)
            (entry.parent / "roi-select.py").touch()  # Payload dependency only.
            (entry.parent / "roi-camera-usb.py").touch()
            (runtime / ".spi-manifest.json").write_text(json.dumps(
                {"commands": {"roi-camera-usb.py": "apps/roi/editor/roi-camera-usb.py"}}))
            with patch.object(MENU, "__file__", str(entry)):
                self.assertEqual([row["program"] for row in MENU.flatten_menu()], ["roi-camera-usb.py"])

    def test_pi_uses_csi_launcher_beside_general_bin(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entry = root / "lib/roiapps.py-build/apps/roi/editor/roiapps.py"
            (root / "lib/.sci-apps-v1").mkdir(parents=True)
            entry.parent.mkdir(parents=True)
            csi = root / "bin-rpi/roi-camera-rpi.py"
            csi.parent.mkdir()
            csi.write_text("#!/usr/bin/env python3\n")
            csi.chmod(0o755)
            with patch.object(MENU, "__file__", str(entry)):
                self.assertEqual(MENU.resolve_executable(csi.name), str(csi))
                self.assertIsNone(MENU.resolve_executable("roi-camera-usb.py"))


if __name__ == "__main__":
    main()
