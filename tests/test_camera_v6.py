#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "shared/usb-tools/camera_tests_10"))

import camera_common
import camera_defaults
import camera_usb
import camera_rpi
import cli_input
import roi_common


class ROIParityTests(unittest.TestCase):
    def test_grow_right_down_keeps_anchor(self):
        data = roi_common.create_roi(20, 20, 3, 5, 5, 7, adjustment="grow")
        absolute = data["roi"]["absolute"]
        self.assertEqual((absolute["x0"], absolute["y0"]), (3, 5))
        self.assertEqual((absolute["width"], absolute["height"]), (6, 8))

    def test_grow_at_right_edge_is_error(self):
        with self.assertRaises(roi_common.ROIError):
            roi_common.create_roi(10, 10, 9, 2, 1, 2, adjustment="grow")

    def test_grow_at_bottom_edge_is_error(self):
        with self.assertRaises(roi_common.ROIError):
            roi_common.create_roi(10, 10, 2, 9, 2, 1, adjustment="grow")

    def test_shrink_keeps_anchor(self):
        data = roi_common.create_roi(20, 20, 3, 5, 5, 7, adjustment="shrink")
        absolute = data["roi"]["absolute"]
        self.assertEqual((absolute["x0"], absolute["y0"]), (3, 5))
        self.assertEqual((absolute["width"], absolute["height"]), (4, 6))

    def test_roi_timestamp_name(self):
        self.assertEqual(
            roi_common.timestamped_roi_filename("20260913-181500"),
            "roi-20260913-181500.json",
        )


class DefaultsTests(unittest.TestCase):
    def test_base_rpi_cameras_exist(self):
        for key in ("imx219", "imx477", "imx708"):
            defaults = camera_defaults.get_camera_defaults("rpi", key)
            self.assertIn("resolution", defaults)
            self.assertIn("exposure_ms", defaults["exposure"])
            self.assertIn("rgain", defaults["white_balance"])
            self.assertIn("bgain", defaults["white_balance"])

    def test_ct_is_not_fabricated_for_rpi_defaults(self):
        for key in ("imx219", "imx477", "imx708"):
            self.assertNotIn(
                "ct_k",
                camera_defaults.get_camera_defaults("rpi", key)["white_balance"],
            )


class CliInputTests(unittest.TestCase):
    @patch("builtins.input", side_effect=["1,234 567"])
    def test_gain_style_float_accepts_comma_and_grouping(self, _mock_input):
        value = cli_input.input_float("Gain", max_decimals=6, display_decimals=2)
        self.assertAlmostEqual(value, 1.234567)

    @patch("builtins.input", side_effect=["1.2345678", "1.234567"])
    def test_float_rejects_more_than_six_decimals(self, _mock_input):
        value = cli_input.input_float("Gain", max_decimals=6)
        self.assertAlmostEqual(value, 1.234567)


class BackendTests(unittest.TestCase):
    def test_rpi_module_import_is_safe_without_picamera2_import_side_effect(self):
        # camera_rpi must be importable on ordinary Ubuntu/Windows hosts.
        self.assertTrue(hasattr(camera_rpi, "discover_cameras"))

    def test_v4l2_control_parser_matches_ar0234_sample(self):
        sample = """
        white_balance_automatic 0x0098090c (bool)   : default=1 value=0
                           gain 0x00980913 (int)    : min=0 max=190 step=1 default=128 value=100 flags=0x00001000
      white_balance_temperature 0x0098091a (int)    : min=2800 max=6500 step=1 default=4650 value=4650 flags=0x00001000
         exposure_time_absolute 0x009a0902 (int)    : min=1 max=10000 step=1 default=156 value=3828 flags=0x00001000
        """
        controls = camera_usb._parse_v4l2_controls(sample)
        self.assertEqual(controls["gain"]["default"], 128)
        self.assertEqual(controls["gain"]["max"], 190)
        self.assertEqual(controls["white_balance_temperature"]["default"], 4650)
        self.assertEqual(controls["exposure_time_absolute"]["default"], 156)

    def test_known_usb_gain_defaults(self):
        self.assertEqual(
            camera_defaults.get_camera_defaults("usb", "32e4:5234")["exposure"]["gain"],
            128,
        )
        self.assertEqual(
            camera_defaults.get_camera_defaults("usb", "046d:082d")["exposure"]["gain"],
            0,
        )

    def test_usb_gain_must_be_integral(self):
        with self.assertRaises(camera_common.CameraConfigError):
            camera_common.create_config(
                "usb",
                cameras={"32e4:5234": {"name": "GS", "exposure": {"gain": 1.5}}},
            )

    def test_legacy_integral_float_usb_gain_is_accepted(self):
        data = camera_common.create_config(
            "usb",
            cameras={"32e4:5234": {"name": "GS", "exposure": {"gain": 1.0}}},
        )
        self.assertEqual(data["cameras"]["32e4:5234"]["exposure"]["gain"], 1.0)



class CameraCommonTests(unittest.TestCase):
    def test_usb_key_normalization(self):
        self.assertEqual(
            camera_common.normalize_hardware_key("usb", "32E4:5234"),
            "32e4:5234",
        )

    def test_rpi_key_normalization(self):
        self.assertEqual(
            camera_common.normalize_hardware_key("rpi", "IMX708"),
            "imx708",
        )

    def test_ct_key_and_rpi_ct_rejected(self):
        with self.assertRaises(camera_common.CameraConfigError):
            camera_common.create_config(
                "rpi",
                cameras={
                    "imx708": {
                        "name": "Camera 3",
                        "white_balance": {"auto": False, "ct_k": 5000},
                    }
                },
            )

    def test_wb_method_override_replaces_inherited_method(self):
        base = {"white_balance": {"auto": False, "rgain": 1.2, "bgain": 1.3}}
        override = {"white_balance": {"ct_k": 5000}}
        merged = camera_common.deep_merge(base, override)
        self.assertEqual(merged["white_balance"]["ct_k"], 5000)
        self.assertNotIn("rgain", merged["white_balance"])
        self.assertNotIn("bgain", merged["white_balance"])

    def test_directory_inheritance_farthest_to_nearest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            parent = root / "a"
            child = parent / "b"
            child.mkdir(parents=True)

            root_cfg = camera_common.create_config(
                "rpi",
                cameras={
                    "imx708": {
                        "name": "Camera 3",
                        "resolution": {"width": 4608, "height": 2592},
                        "exposure": {"auto": False, "exposure_ms": 20.0},
                        "white_balance": {"auto": False, "rgain": 1.2, "bgain": 1.3},
                    }
                },
            )
            camera_common.save_config(root_cfg, "rpi", root / "rpicam.json")

            parent_cfg = camera_common.create_config("rpi")
            parent_cfg["cameras"] = {"imx708": {"exposure": {"exposure_ms": 10.0}}}
            camera_common.save_config(parent_cfg, "rpi", parent / "rpicam.json")

            child_cfg = camera_common.create_config("rpi")
            child_cfg["cameras"] = {"imx708": {"white_balance": {"rgain": 1.25, "bgain": 1.35}}}
            camera_common.save_config(child_cfg, "rpi", child / "rpicam.json")

            resolved, paths = camera_common.resolve_config_tree("rpi", start=child)
            self.assertEqual(paths, [root / "rpicam.json", parent / "rpicam.json", child / "rpicam.json"])
            eff = camera_common.effective_camera(resolved, "rpi", "imx708")
            self.assertEqual(eff["exposure"]["exposure_ms"], 10.0)
            self.assertEqual(eff["white_balance"]["rgain"], 1.25)
            self.assertEqual(eff["resolution"], {"width": 4608, "height": 2592})

    def test_timestamped_files_are_not_inherited(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap = camera_common.committed_config(
                camera_common.create_config("usb"),
                "usb",
                tool="test",
                now=datetime(2026, 9, 13, 18, 15, tzinfo=timezone.utc),
            )
            camera_common.save_config(
                snap,
                "usb",
                root / "usbcam-20260913-181500.json",
            )
            resolved, paths = camera_common.resolve_config_tree("usb", start=root)
            self.assertEqual(paths, [])
            self.assertEqual(resolved["cameras"], {})

    def test_session_and_config_meta_do_not_inherit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = camera_common.create_config(
                "rpi",
                cameras={
                    "imx708": {
                        "name": "Camera 3",
                        "exposure": {"auto": False, "exposure_ms": 20.0},
                        "white_balance": {"auto": False, "rgain": 1.0, "bgain": 1.0},
                    }
                },
            )
            snap = camera_common.committed_config(
                data,
                "rpi",
                tool="tlcam.py",
                stem="20260913-181500",
                hardware_key="imx708",
                remark="old session",
                now=datetime(2026, 9, 13, 18, 15, tzinfo=timezone.utc),
            )
            camera_common.save_config(snap, "rpi", root / "rpicam.json")
            resolved, _ = camera_common.resolve_config_tree("rpi", start=root)
            self.assertNotIn("session", resolved)
            self.assertNotIn("config_meta", resolved)
            self.assertIn("imx708", resolved["cameras"])

    def test_promote_replaces_metadata_and_removes_session(self):
        data = camera_common.create_config(
            "usb",
            cameras={"32e4:5234": {"name": "GS"}},
        )
        snap = camera_common.committed_config(
            data,
            "usb",
            tool="camera-usb.py",
            stem="20260913-181500",
            hardware_key="32e4:5234",
            now=datetime(2026, 9, 13, 18, 15, tzinfo=timezone.utc),
        )
        promoted = camera_common.promote_config(
            snap,
            "usb",
            tool="camera-config.py",
            now=datetime(2026, 9, 13, 19, 0, tzinfo=timezone.utc),
        )
        self.assertNotIn("session", promoted)
        self.assertEqual(promoted["config_meta"]["tool"], "camera-config.py")
        self.assertEqual(promoted["config_meta"]["created_at"], "2026-09-13T19:00:00+00:00")


class CameraConfigCLITests(unittest.TestCase):
    def run_cli(
        self,
        cwd: Path,
        *args: str,
        stdin: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(HERE.parent / "apps/calibration/camera-characterization/camera-config.py"), *args],
            cwd=cwd,
            text=True,
            input=stdin,
            capture_output=True,
            check=False,
        )

    def _one_snapshot(self, cwd: Path, prefix: str) -> Path:
        found = sorted(cwd.glob(f"{prefix}-????????-??????.json"))
        self.assertEqual(len(found), 1, found)
        return found[0]

    def test_noninteractive_usb_commit_is_timestamped_not_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            result = self.run_cli(
                cwd,
                "usb",
                "--camera", "32e4:5234",
                "--name", "Global Shutter Camera",
                "--resolution", "1920x1200",
                "--manual-exposure",
                "--exposure-ms", "20",
                "--gain", "0",
                "--manual-wb",
                "--ct-k", "4600",
                "--image-format", "png",
                "--silent",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((cwd / "usbcam.json").exists())
            path = self._one_snapshot(cwd, "usbcam")
            data = json.loads(path.read_text())
            self.assertIn("config_meta", data)
            self.assertNotIn("session", data)
            cam = data["cameras"]["32e4:5234"]
            self.assertEqual(cam["white_balance"]["ct_k"], 4600)
            self.assertNotIn("temperature_k", cam["white_balance"])

    def test_gain_accepts_six_decimals_and_comma(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            result = self.run_cli(
                cwd,
                "rpi",
                "--camera", "imx708",
                "--name", "Camera 3",
                "--manual-exposure",
                "--exposure-ms", "20",
                "--analogue-gain", "1,000001",
                "--manual-wb",
                "--rgain", "1,234567",
                "--bgain", "1,345678",
                "--silent",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(self._one_snapshot(cwd, "rpicam").read_text())
            wb = data["cameras"]["imx708"]["white_balance"]
            self.assertEqual(wb["rgain"], 1.234567)
            self.assertEqual(wb["bgain"], 1.345678)

    def test_gain_rejects_seven_decimals(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_cli(
                Path(tmp),
                "rpi",
                "--camera", "imx708",
                "--analogue-gain", "1.0000001",
                "--silent",
            )
            self.assertEqual(result.returncode, 2)

    def test_usb_cli_gain_is_stored_as_integer(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            result = self.run_cli(
                cwd,
                "usb",
                "--camera", "32e4:5234",
                "--name", "GS",
                "--gain", "128.0",
                "--silent",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(self._one_snapshot(cwd, "usbcam").read_text())
            self.assertEqual(data["cameras"]["32e4:5234"]["exposure"]["gain"], 128)
            self.assertIsInstance(data["cameras"]["32e4:5234"]["exposure"]["gain"], int)

    def test_usb_cli_fractional_gain_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_cli(
                Path(tmp),
                "usb",
                "--camera", "32e4:5234",
                "--gain", "1.5",
                "--silent",
            )
            self.assertEqual(result.returncode, 2)

    def test_promote_writes_clean_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            data = camera_common.create_config(
                "rpi",
                cameras={
                    "imx708": {
                        "name": "Camera 3",
                        "exposure": {"auto": False, "exposure_ms": 20.0},
                        "white_balance": {"auto": False, "rgain": 1.0, "bgain": 1.0},
                    }
                },
            )
            snap = camera_common.committed_config(
                data,
                "rpi",
                tool="tlcam.py",
                stem="20260913-181500",
                hardware_key="imx708",
            )
            source = cwd / "rpicam-20260913-181500.json"
            camera_common.save_config(snap, "rpi", source)

            result = self.run_cli(cwd, "rpi", "--promote", str(source), "--silent")
            self.assertEqual(result.returncode, 0, result.stderr)
            baseline = json.loads((cwd / "rpicam.json").read_text())
            self.assertNotIn("session", baseline)
            self.assertEqual(baseline["config_meta"]["tool"], "camera-config.py")

    def test_existing_baseline_is_not_modified_by_new_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            baseline = camera_common.create_config(
                "usb",
                cameras={"046d:082d": {"name": "C920", "resolution": {"width": 1920, "height": 1080}}},
            )
            camera_common.save_config(baseline, "usb", cwd / "usbcam.json")
            original = (cwd / "usbcam.json").read_text()

            result = self.run_cli(
                cwd,
                "usb",
                "--camera", "046d:082d",
                "--ev", "0.5",
                "--silent",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((cwd / "usbcam.json").read_text(), original)
            snap = json.loads(self._one_snapshot(cwd, "usbcam").read_text())
            self.assertEqual(snap["cameras"]["046d:082d"]["exposure"]["ev"], 0.5)
            self.assertEqual(snap["cameras"]["046d:082d"]["resolution"], {"width": 1920, "height": 1080})


class V4ModeAndFormattingTests(unittest.TestCase):
    def test_v4l2_mode_parser_groups_resolution_and_fps(self):
        sample = """
Type: Video Capture

[0]: 'MJPG' (Motion-JPEG, compressed)
    Size: Discrete 1920x1200
        Interval: Discrete 0.008s (120.000 fps)
        Interval: Discrete 0.013s (80.000 fps)
    Size: Discrete 1920x1080
        Interval: Discrete 0.017s (60.000 fps)
[1]: 'YUYV' (YUYV 4:2:2)
    Size: Discrete 1920x1200
        Interval: Discrete 0.100s (10.000 fps)
"""
        import camera_usb
        modes = camera_usb._parse_v4l2_modes(sample)
        self.assertEqual(len(modes), 3)
        self.assertEqual(modes[0]["pixel_format"], "MJPG")
        self.assertEqual((modes[0]["width"], modes[0]["height"]), (1920, 1200))
        self.assertEqual(modes[0]["fps"], [120.0, 80.0])
        self.assertEqual(modes[2]["pixel_format"], "YUYV")
        self.assertEqual(modes[2]["fps"], [10.0])

    def test_prompt_number_format_removes_float_noise(self):
        import cli_input
        text = cli_input._format_numeric_prompt(
            "Exposure time (ms)",
            default=15.600000000000001,
            min_value=0.1,
            max_value=1000.0,
        )
        self.assertEqual(text, "Exposure time (ms) [0.1...1000] (15.6): ")



class V5DiscoveryAndMenuTests(unittest.TestCase):
    def test_device_caps_distinguish_video_from_metadata(self):
        video = """
Driver Info:
    Driver name      : uvcvideo
    Device Caps      : 0x04200001
        Video Capture
        Streaming
"""
        metadata = """
Driver Info:
    Driver name      : uvcvideo
    Device Caps      : 0x04a00000
        Metadata Capture
        Streaming
"""
        self.assertIn("Video Capture", camera_usb._parse_v4l2_device_caps(video))
        self.assertNotIn("Video Capture", camera_usb._parse_v4l2_device_caps(metadata))
        self.assertIn("Metadata Capture", camera_usb._parse_v4l2_device_caps(metadata))

    def test_physical_camera_dedup_prefers_by_id_index0(self):
        cameras = [
            {
                "key": "32e4:5234",
                "name": "GS",
                "device": "/dev/video1",
                "serial": "2601240001",
                "path": "pci-x-usb-0:3:1.0",
                "by_id": None,
            },
            {
                "key": "32e4:5234",
                "name": "GS",
                "device": "/dev/video0",
                "serial": "2601240001",
                "path": "pci-x-usb-0:3:1.0",
                "by_id": "/dev/v4l/by-id/usb-GS-video-index0",
            },
        ]
        result = camera_usb._dedupe_physical_cameras(cameras)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["device"], "/dev/video0")

    def test_same_model_different_serials_remain_separate(self):
        cameras = [
            {"key": "32e4:5234", "device": "/dev/video0", "serial": "A", "path": None, "by_id": None},
            {"key": "32e4:5234", "device": "/dev/video2", "serial": "B", "path": None, "by_id": None},
        ]
        self.assertEqual(len(camera_usb._dedupe_physical_cameras(cameras)), 2)

    def test_menu_control_parser_keeps_labels(self):
        sample = """
                  auto_exposure 0x009a0901 (menu)   : min=0 max=3 default=3 value=1 (Manual Mode)
                1: Manual Mode
                3: Aperture Priority Mode
           power_line_frequency 0x00980918 (menu)   : min=0 max=2 default=1 value=1 (50 Hz)
                0: Disabled
                1: 50 Hz
                2: 60 Hz
"""
        controls = camera_usb._parse_v4l2_controls(sample)
        self.assertEqual(controls["auto_exposure"]["menu"][1], "Manual Mode")
        self.assertEqual(controls["auto_exposure"]["menu"][3], "Aperture Priority Mode")
        self.assertEqual(controls["power_line_frequency"]["menu"][1], "50 Hz")
        self.assertEqual(controls["auto_exposure"]["value_label"], "Manual Mode")


if __name__ == "__main__":
    unittest.main(verbosity=2)
