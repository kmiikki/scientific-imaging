"""Camera-free regression tests for the Cam-imgcheck focus overlay."""
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_imgcheck as fixture
from imgcheck import gui
from imgcheck.regions import Region
from imgcheck.sharpness_history import (
    SECOND_NS, SAMPLE_INTERVAL_NS, SharpnessHistory, draw_history,
)

FOV = Region('fov', (0, 0, 32, 32), (32, 32))
ROI = Region('manual', (2, 2, 20, 20), FOV.size)


def shot(value, *, region=FOV, stream='lores', updated=True, size=32):
    return SimpleNamespace(
        image=np.zeros((size, size, 3), dtype=np.uint8),
        camera_record={'pixel_source': stream},
        region=region, metrics={'sharpness': value},
        timing={'histogram_updated': updated},
    )


class SharpnessHistoryTests(unittest.TestCase):
    def test_opt_in_and_duration(self):
        args = fixture.app.arguments([])
        self.assertFalse(args.sharpness_history)
        self.assertEqual(args.sharpness_seconds, 60)
        self.assertEqual((args.hist_mode, args.hist_position, args.hist_opacity), ('RGB+GRAY', 'bottom-right', 35))
        self.assertEqual((args.sharpness_position, args.sharpness_opacity), ('top-left', 76))
        args = fixture.app.arguments(['--sharpness-history', '--sharpness-seconds', '12',
                              '--sharpness-scope', 'fov', '--sharpness-position',
                              'bottom-left', '--sharpness-opacity', '45'])
        self.assertTrue(args.sharpness_history)
        self.assertEqual((args.sharpness_seconds, args.sharpness_scope), (12, 'fov'))
        self.assertEqual((args.sharpness_position, args.sharpness_opacity), ('bottom-left', 45))

    def test_elapsed_time_and_bounded_storage(self):
        history = SharpnessHistory(3, 'active')
        history.observe(shot(900), FOV, 0)
        history.advance(0)
        for now_ns in range(SAMPLE_INTERVAL_NS, 12 * SECOND_NS, 10_000_000):
            history.observe(shot(7), FOV, now_ns)
            history.advance(now_ns)
        self.assertEqual(len(history.samples), 16)
        self.assertEqual(history.maximum, 900)
        self.assertEqual(history.latest, 7)
        self.assertTrue(history.advance(19 * SECOND_NS))
        self.assertEqual(list(history.samples), [])
        self.assertEqual(history.maximum, 900)
        history.reset()
        self.assertIsNone(history.maximum)
        self.assertIsNone(history.latest)

    def test_fresh_roi_and_separate_fov(self):
        history = SharpnessHistory(60, 'active')
        with patch.object(cv2, 'cvtColor', wraps=cv2.cvtColor) as conversion:
            history.observe(shot(4, region=ROI, updated=False), ROI, 0)
            history.observe(shot(5, region=ROI), ROI, SECOND_NS)
            self.assertEqual(list(history.samples), [(SECOND_NS, 5)])
            conversion.assert_not_called()
            history = SharpnessHistory(60, 'fov')
            history.observe(shot(5, region=ROI), ROI, 0)
            history.observe(shot(5, region=ROI), ROI, SAMPLE_INTERVAL_NS // 2)
            conversion.assert_called_once()
            self.assertEqual(history.latest, 0.0)

    def test_changed_region_native_shape_or_stream_clears_peak(self):
        history = SharpnessHistory(60, 'active')
        history.observe(shot(11), FOV, 0)
        history.observe(shot(8, region=ROI), ROI, SECOND_NS)
        self.assertEqual(list(history.samples), [(SECOND_NS, 8)])
        history.observe(shot(5, region=ROI, stream='main'), ROI, 2 * SECOND_NS)
        self.assertEqual(list(history.samples), [(2 * SECOND_NS, 5)])
        history.observe(shot(3, region=ROI, stream='main', size=48), ROI, 3 * SECOND_NS)
        self.assertEqual(history.maximum, 3)
        self.assertEqual(list(history.samples), [(3 * SECOND_NS, 3)])

    def test_draw_at_each_corner_and_preserves_a_shared_corner(self):
        history = SharpnessHistory(60, 'active')
        history.observe(shot(10), FOV, SECOND_NS)
        history.advance(SECOND_NS)
        for corner in gui.CORNERS:
            with self.subTest(corner=corner):
                display = np.zeros((300, 640, 3), dtype=np.uint8)
                draw_history(display, history, active_roi=False, corner=corner, opacity=100)
                top = corner.startswith('top')
                left = corner.endswith('left')
                self.assertEqual(bool(display[:150, :].any()), top)
                self.assertEqual(bool(display[150:, :].any()), not top)
                self.assertEqual(bool(display[:, :320].any()), left)
                self.assertEqual(bool(display[:, 320:].any()), not left)

        display = np.zeros((300, 640, 3), dtype=np.uint8)
        width = 300
        histogram_metrics = {'histogram': dict.fromkeys(('R', 'G', 'B', 'BW'), [12] * 256)}
        histogram_height = gui.histogram(display, histogram_metrics, 'RGB', 'overlay', 35, 'bottom-right')
        histogram_pixels = display[-histogram_height:, -width:].copy()
        draw_history(display, history, active_roi=False, corner='bottom-right', opacity=80,
                     inset_offset=histogram_height)
        np.testing.assert_array_equal(display[-histogram_height:, -width:], histogram_pixels)
        self.assertTrue(display[:-histogram_height, -width:].any())

    def test_background_opacity_does_not_remove_the_graph(self):
        history = SharpnessHistory(60, 'active')
        transparent = np.full((300, 640, 3), 200, dtype=np.uint8)
        opaque = transparent.copy()
        draw_history(transparent, history, active_roi=True, corner='top-left', opacity=0)
        draw_history(opaque, history, active_roi=True, corner='top-left', opacity=100)
        self.assertEqual(tuple(transparent[45, 50]), (200, 200, 200))
        self.assertEqual(tuple(opaque[45, 50]), (24, 19, 14))
        self.assertTrue(np.any(transparent[:25, :320] != 200))

    def test_large_decimal_values_fit_narrow_previews_and_keep_graph_space(self):
        history = SharpnessHistory(60, 'active')
        maximum, latest = 4_161_599.9, 3_925_439.876
        history.observe(shot(maximum), FOV, 0)
        history.observe(shot(latest), FOV, SECOND_NS)
        history.advance(SECOND_NS)
        expected = ['Now 3,925,440', 'Max 4,161,600']
        for width, height, rows in ((334, 142, expected), (336, 200, expected),
                                    (480, 200, ['  '.join(expected)])):
            with self.subTest(width=width, height=height):
                display = np.zeros((height, width, 3), dtype=np.uint8)
                with (patch.object(cv2, 'putText', wraps=cv2.putText) as put_text,
                      patch.object(cv2, 'line', wraps=cv2.line) as line):
                    draw_history(display, history, active_roi=False, corner='top-left', opacity=76)
                values = [args for args, _ in put_text.call_args_list if args[1].startswith(('Now', 'Max'))]
                self.assertEqual([args[1] for args in values], rows)
                graph_top, graph_bottom = line.call_args_list[0].args[1:3]
                self.assertGreaterEqual(graph_bottom[1] - graph_top[1], 16)
                for inset, text, origin, font, scale, _, thickness, _ in values:
                    (text_width, _), baseline = cv2.getTextSize(text, font, scale, thickness)
                    self.assertLess(origin[0] + text_width, inset.shape[1])
                    self.assertLess(origin[1] + baseline, graph_top[1])
                    self.assertEqual(scale, .40)
        self.assertEqual(list(history.samples), [(0, maximum), (SECOND_NS, latest)])
        self.assertEqual(history.maximum, maximum)
        self.assertEqual(history.latest, latest)

    def test_window_keys_keep_overlay_settings_independent(self):
        gui_fixture = fixture.Tests('test_c_p_gp_priority_and_file_unchanged')
        self.addCleanup(gui_fixture.doCleanups)
        gui_fixture.setUp()

        def run(session):
            render = gui.render
            shown = {}
            presses = iter((
                ({'mode': 'LIVE', 'hist': 'RGB+GRAY', 'sharp': False}, 'z'),
                ({'mode': 'LIVE', 'sharp': True, 'peak': True}, 'p'),
                ({'mode': 'PAUSED', 'hist': 'RGB+GRAY', 'sharp': True, 'corner': 'top-left'}, '6'),
                ({'hist_corner': 'bottom-right', 'corner': 'top-right'}, '5'),
                ({'hist_opacity': 35, 'opacity': 81}, '4'),
                ({'opacity': 76, 'hist_opacity': 35}, '8'),
                ({'opacity': 76, 'hist_opacity': 40}, '7'),
                ({'hist_opacity': 35, 'opacity': 76}, 'y'),
                ({'hist_corner': 'bottom-left', 'corner': 'top-right'}, 'd'),
                ({'background': 'opaque', 'opacity': 76}, 'j'),
                ({'hist': 'RGB', 'sharp': True}, 'h'),
                ({'hist': 'off', 'sharp': True, 'peak': True}, '\b'),
                ({'hist': 'off', 'sharp': True, 'peak': False}, 'n'),
                ({'scope': 'fov', 'hist': 'off'}, 'h'),
                ({'hist': 'RGB', 'sharp': True, 'scope': 'fov'}, 'z'),
                ({'hist': 'RGB', 'sharp': False}, 'q'),
            ))
            step = next(presses)
            deadline = time.monotonic() + 8
            observed = 0

            def observe(shot, region, zoom, hist, metrics, status, args, **kwargs):
                nonlocal observed
                history = kwargs['sharpness']
                observed += 1
                shown.update(mode=kwargs['mode'], hist=hist, sharp=history is not None,
                             peak=history is not None and history.maximum is not None,
                             hist_corner=args.hist_position, hist_opacity=args.hist_opacity,
                             background=args.hist_background, corner=args.sharpness_position,
                             opacity=args.sharpness_opacity, scope=history.scope if history else None)
                return render(shot, region, zoom, hist, metrics, status, args, **kwargs)

            def next_key(_):
                nonlocal step, observed
                time.sleep(.002)
                self.assertLess(time.monotonic(), deadline, (step, shown))
                expected, key = step
                if observed and all(shown.get(k) == v for k, v in expected.items()):
                    step = next(presses, None)
                    observed = 0
                    return ord(key)
                return -1

            with patch.object(gui, 'render', side_effect=observe), patch.object(cv2, 'namedWindow'), \
                    patch.object(cv2, 'setMouseCallback'), patch.object(cv2, 'imshow'), \
                    patch.object(cv2, 'getWindowProperty', return_value=1), \
                    patch.object(cv2, 'waitKeyEx', side_effect=next_key), patch.object(cv2, 'destroyWindow'):
                gui.run_gui(session)
            self.assertIsNone(step)

        gui_fixture.session(run, '--roi-px', '21,19,80,65')


if __name__ == '__main__':
    unittest.main()
