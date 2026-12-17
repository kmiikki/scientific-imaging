"""Bounded live history of the existing Laplacian variance focus metric."""
from collections import deque
import math

import cv2
import numpy as np

from .review import focus_tool

SECOND_NS = 1_000_000_000
SAMPLE_INTERVAL_NS = SECOND_NS // 5


class SharpnessHistory:
    def __init__(self, seconds, scope):
        self.seconds = seconds
        self.duration_ns = seconds * SECOND_NS
        self.scope = scope
        self.samples = deque(maxlen=self.duration_ns // SAMPLE_INTERVAL_NS + 1)
        self.reset()

    def reset(self):
        self.samples.clear()
        self.geometry = None
        self.latest = None
        self.maximum = None
        self.attempt_ns = None
        self.plot_ns = None

    def observe(self, shot, region, now_ns):
        stream = shot.camera_record.get('pixel_source')
        geometry = (stream, shot.image.shape, region)
        if geometry != self.geometry:
            self.reset()
            self.geometry = geometry
        if self.attempt_ns is not None and now_ns - self.attempt_ns < SAMPLE_INTERVAL_NS:
            return

        use_analysis = self.scope == 'active' or region.source == 'fov'
        if use_analysis and (shot.region != region or shot.metrics is None or not shot.timing.get('histogram_updated', True)):
            return
        self.attempt_ns = now_ns
        if use_analysis:
            value = shot.metrics['sharpness']
        else:
            gray = cv2.cvtColor(shot.image, cv2.COLOR_BGR2GRAY)
            value = focus_tool.sharpness(gray)
        self.latest = value if value is not None and math.isfinite(value) else None
        if self.latest is not None:
            self.samples.append((now_ns, self.latest))
            self.maximum = self.latest if self.maximum is None else max(self.maximum, self.latest)

    def advance(self, now_ns):
        """Scroll on the host monotonic clock, even between incoming frames."""
        if self.plot_ns is not None and now_ns - self.plot_ns < SAMPLE_INTERVAL_NS:
            return False
        self.plot_ns = now_ns
        cutoff = now_ns - self.duration_ns
        while self.samples and self.samples[0][0] < cutoff:
            self.samples.popleft()
        return True


def draw_history(display, history, *, active_roi, corner, opacity, inset_offset=0):
    h, w = display.shape[:2]
    width, height = min(round(w * .49), 320), min(round(h * .45), 116)
    if width < 164 or height < 64:
        return

    font = cv2.FONT_HERSHEY_SIMPLEX
    value_scale = .40
    row_height = 13
    current = '--' if history.latest is None else f'{history.latest:,.0f}'
    maximum = '--' if history.maximum is None else f'{history.maximum:,.0f}'
    rows = (f'Now {current}', f'Max {maximum}')
    combined = '  '.join(rows)
    if cv2.getTextSize(combined, font, value_scale, 1)[0][0] <= width - 10:
        rows = (combined,)
    extra_height = (len(rows) - 1) * row_height
    height += extra_height

    left = w - width if corner.endswith('right') else 0
    top = h - height - inset_offset if corner.startswith('bottom') else inset_offset
    inset = display[top:top + height, left:left + width]
    if opacity:
        alpha = opacity / 100
        cv2.addWeighted(inset, 1 - alpha, np.full_like(inset, (24, 19, 14)), alpha, 0, dst=inset)

    color = (240, 240, 240)
    scope = 'ROI' if history.scope == 'active' and active_roi else 'FOV'
    cv2.putText(inset, f'Laplacian variance / {scope}', (4, 12), font, .37, color, 1, cv2.LINE_AA)
    for index, text in enumerate(rows):
        cv2.putText(inset, text, (4, 25 + index * row_height), font, value_scale, color, 1, cv2.LINE_AA)
    x0, x1, y0, y1 = 5, width - 6, 30 + extra_height, height - 18
    axis = (146, 146, 146)
    cv2.line(inset, (x0, y0), (x0, y1), axis)
    cv2.line(inset, (x0, y1), (x1, y1), axis)
    cv2.putText(inset, f'-{history.seconds} s', (x0, height - 4), font, .32, color, 1, cv2.LINE_AA)
    cv2.putText(inset, '0 s', (x1 - 17, height - 4), font, .32, color, 1, cv2.LINE_AA)
    if not history.samples:
        return

    scale = history.maximum or 1
    end = max(history.plot_ns or 0, history.samples[-1][0])
    start = end - history.duration_ns
    points = np.array([
        (x0 + round((x1 - x0) * (stamp - start) / history.duration_ns),
         y1 - round((y1 - y0) * value / scale))
        for stamp, value in history.samples if stamp >= start
    ], dtype=np.int32)
    line = (115, 245, 196)
    if len(points):
        cv2.polylines(inset, [points], False, line, 1, cv2.LINE_AA)
        cv2.circle(inset, tuple(points[-1]), 2, line, -1, cv2.LINE_AA)
