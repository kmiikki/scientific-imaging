import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


usb = load('panel_usb', 'apps/calibration/camera-characterization/campreview-usb.py')
pi = load('panel_csi', 'apps/capture/rpi/campreview-rpi.py')
from camera_shared import preview_panel as panel


class PreviewPanelTests(unittest.TestCase):
    def test_existing_shortcuts_are_documented_with_and_without_roi(self):
        common = {'Space', 'P', 'R', 'Z', 'G', 'I', 'T', 'F', 'Q / Esc'}
        for roi in (False, True):
            usb_keys = dict(usb.usb_keys(roi))
            csi_keys = dict(pi.preview_keys(roi, False))
            self.assertEqual(set(usb_keys), common)
            self.assertEqual(set(csi_keys), common | {'E', 'W', '+ / -', '0'})
            self.assertEqual(usb_keys['Space'], 'ROI / FOV' if roi else 'ROI / FOV if set')
            self.assertEqual(csi_keys['Space'], usb_keys['Space'])
            self.assertEqual(dict(pi.preview_keys(roi, True))['A'], 'Focus')

    def test_xga_shortcut_panel_keeps_space_visible_without_roi(self):
        desktop = panel.Desktop((1024, 768), (1002, 698))
        for keys in (usb.usb_keys(False), pi.preview_keys(False, True)):
            with patch.object(panel, 'paint_keys', wraps=panel.paint_keys) as paint:
                panel.command_panel.cache_clear()
                layout = panel.layout_for((720, 1280), desktop, (1100, 800), keys)
                self.assertLessEqual(layout.canvas[0], desktop.available[0])
                self.assertLessEqual(layout.canvas[1], desktop.available[1])
                captions = {run.text for call in paint.call_args_list for run in call.args[1]}
                self.assertIn('Space', captions)
                self.assertIn('ROI / FOV if set', captions)

    def test_xga_landscape_has_complete_shortcut_descriptions(self):
        desktop = panel.Desktop((1024, 768), (1002, 698))
        for keys in (usb.usb_keys(True), pi.preview_keys(True, True)):
            with patch.object(panel, 'paint_keys', wraps=panel.paint_keys) as paint:
                panel.command_panel.cache_clear()
                layout = panel.layout_for((1280, 960), desktop, (1100, 800), keys)
                self.assertEqual(layout.pages, 1)
                captions = {run.text for call in paint.call_args_list for run in call.args[1]}
                self.assertEqual(captions, {text for pair in keys for text in pair})

    def test_csi_formats_display_without_rounding_metadata(self):
        state = {'ExposureTime': 'SETTLING', 'AnalogueGain': 'VERIFIED', 'ColourGains': 'AUTO'}
        metadata = {'FrameDuration': 38202, 'ExposureTime': 37981,
                    'AnalogueGain': 2.0034567, 'DigitalGain': 1.000155,
                    'ColourGains': (2.11238980293, 3.850235462), 'SensorTemperature': 24.067}
        record = dict(status=state, exposure={'mode':'manual','requested_us':38000,'requested_analogue_gain':2},
                      white_balance={'mode':'auto'}, af={'supported':False}, measured_fps=26.192)
        view = pi.View(90, True)
        result = pi.overlay(dict(record=record, metadata=metadata), view,
                            {'model':'imx477','num':1}, {'size':(1280,958),'index':12,'fps':30,'requested_fps':32})
        shown = str(result)
        for value in ('IMX477 #1 | GRAY', '26.2', 'Frame 38.202 ms', '37.981 ms', '38.000 ms', 'SETTLING',
                      'Analogue gain 2.00', 'Digital gain 1.000', 'R 2.112 / B 3.850', '24.1 C',
                      'Configured FPS 30.0', 'Requested FPS 32.0', 'Rotation 90 deg'):
            self.assertIn(value, shown)
        self.assertEqual(metadata['AnalogueGain'], 2.0034567)
        self.assertEqual(metadata['ColourGains'][0], 2.11238980293)
        self.assertEqual(record['measured_fps'], 26.192)

    def test_missing_and_unverified_usb_readback(self):
        mode = usb.CaptureMode('MJPG', 1280, 720, 30, True)
        requested = SimpleNamespace(exposure=5.123456, ct=4850, gain=12, fps=30)
        info = usb.usb_information('C920', mode, usb.LiveControls(), None, requested=requested)
        shown = str(info)
        self.assertIn('Requested 5.123 ms', shown)
        self.assertIn('Requested gain 12', shown)
        self.assertIn('Requested WB 4850 K', shown)
        for missing in ('readback', 'Digital gain', 'Sensor mode', 'n/a', 'None', 'Frame duration'):
            self.assertNotIn(missing, shown)
        reported = SimpleNamespace(read_runtime_controls=lambda *_: dict(exposure_ms=5.125135, gain_raw=12.25,
                                                                           wb_temperature=4850.8, auto_wb=1))
        with patch.dict(sys.modules, {'camera_usb_windows': reported}):
            live = usb.refresh_windows_live_controls(None)
        self.assertEqual(live.gain, 12.25)
        self.assertEqual(live.ct, 4850.8)
        self.assertEqual(live.exposure_ms, 5.125135)
        with_live = str(usb.usb_information('C920', mode, live, None, requested=requested, measured_fps=27.733))
        for value in ('FPS delivered 27.7', 'Nominal FPS 30.0', '5.125 ms', '12.25 device units', 'WB auto', '4851 K'):
            self.assertIn(value, with_live)
        self.assertEqual(requested.exposure, 5.123456)

    def test_wall_to_wall_windowed_and_aspect_correct_fullscreen(self):
        desktop_sizes = ((1024, 768), (1280, 720), (1920, 1080), (2560, 1440), (3840, 2160))
        applications = [(pi.preview_keys(True, True), pi.DISPLAY_LIMIT), (usb.usb_keys(True), (1200, 900))]
        for screen in desktop_sizes:
            desktop = panel.Desktop(screen, (screen[0] - 22, screen[1] - 80))
            for native in ((1920,1080), (1280,960), (1080,1920), (960,1280)):
                for keys, limits in applications:
                    for fullscreen in (False, True):
                        with self.subTest(screen=screen,native=native,fullscreen=fullscreen):
                            layout = panel.layout_for(native, desktop, limits, keys, fullscreen=fullscreen)
                            width, height = layout.image
                            self.assertLessEqual(abs(width - height * native[0] / native[1]), 1)
                            if fullscreen:
                                self.assertEqual(layout.canvas, screen)
                            else:
                                self.assertEqual(width, layout.canvas[0])
                                self.assertEqual(layout.origin, (0, 0))
                                self.assertLessEqual(layout.canvas[0], desktop.available[0])
                                self.assertLessEqual(layout.canvas[1], desktop.available[1])
                            self.assertIsNotNone(layout.shortcuts)
                            self.assertEqual(layout.image_point(layout.origin), (0, 0))

    def test_deterministic_overlay_and_visibility(self):
        desktop = panel.Desktop((1024,768), (1002,690))
        layout = panel.layout_for((1200,1800), desktop, (1100,800), pi.preview_keys(True, True))
        info = panel.Information('LIVE | ' + ('ExtremelyLongCameraName' * 8) + ' | GRAY',
                                 (('Exposure readback 13.123 ms', 'Requested 14.000 ms', 'SETTLING'),
                                  ('Long ' + 'metadatawithoutspaces' * 15,)), ('ROI error: reference outside sensor crop',))
        x, y = layout.origin
        width, height = layout.image
        frame = np.full((height,width,3), 250, np.uint8)
        with patch.object(cv2, 'putText', wraps=cv2.putText) as draw:
            panel.information_panel.cache_clear()
            first = panel.paint_preview(frame.copy(), layout, info)
            self.assertIn('GRAY', draw.call_args_list[0].args[1])
            self.assertIn('...', draw.call_args_list[0].args[1])
            for call in draw.call_args_list:
                target, text, origin, font, scale, _, weight, _ = call.args
                (text_width, text_height), baseline = cv2.getTextSize(text,font,scale,weight)
                self.assertLessEqual(origin[0]+text_width, target.shape[1])
                self.assertLessEqual(origin[1]+baseline, target.shape[0])
                self.assertGreaterEqual(origin[1]-text_height, 0)
            calls = draw.call_count
            second = panel.paint_preview(frame.copy(), layout, info)
            np.testing.assert_array_equal(first, second)
            self.assertEqual(draw.call_count, calls)
        self.assertFalse((first[y:y+height,x:x+width] == 0).all(axis=2).any())
        hidden = panel.layout_for((1200,1800), desktop, (1100,800), ())
        self.assertEqual(hidden.image, layout.image)
        np.testing.assert_array_equal(panel.paint_preview(frame.copy(), hidden, None), frame)

    def test_narrow_help_pages_keep_all_commands_accessible(self):
        keys = pi.preview_keys(True, True)
        narrow = panel.Desktop((150,220), (150,220))
        first = panel.layout_for((150,220), narrow, (150,220), keys)
        second = panel.layout_for((150,220), narrow, (150,220), keys, page=1)
        self.assertFalse(first.footer)
        self.assertGreater(first.pages, 1)
        self.assertFalse(np.array_equal(first.shortcuts, second.shortcuts))


if __name__ == '__main__':
    unittest.main()
