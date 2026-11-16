"""LE display-only FOV/ROI preview; never feeds video or control verification."""
from copy import deepcopy
import time

import cv2

from camera_shared.camera_preview import PreviewWindow


class Preview:
    def __init__(self, still, settings, resolution, bounds, *, enabled=True,
                 width=640, fps=10, view='fov', text_style='overlay', headless=False):
        self.still, self.settings = still, deepcopy(settings)
        self.resolution, self.bounds = tuple(resolution), bounds
        self.enabled, self.headless = bool(enabled), bool(headless)
        self.width, self.fps, self.text_style = int(width), float(fps), text_style
        self.roi_view = bool(bounds) and view == 'roi'
        self.text = True
        self.window = None
        self.last_frame = None
        self.last_show = float('-inf')
        self.show_count = self.poll_count = 0
        self.aspect = None
        if self.enabled and not self.headless:
            self._open()

    def _open(self):
        flags = cv2.WINDOW_NORMAL | cv2.WINDOW_FREERATIO | cv2.WINDOW_GUI_NORMAL
        self.window = PreviewWindow('vrecorder LE RPi preview', flags=flags)
        self.window.minimum_image_size = (160, 120)

    def _size(self, shape):
        w, h = shape
        screen_w, screen_h = self.window.screen
        width = min(self.width, max(160, screen_w - 80))
        height = round(width * h / w)
        if height > screen_h - 100:
            height = max(120, screen_h - 100)
            width = round(height * w / h)
        return width, height

    def show(self, frame, status='READY'):
        if not self.enabled or self.window is None:
            return
        now = time.monotonic()
        if now - self.last_show < 1 / self.fps:
            return
        self.last_frame = frame.copy()
        image = self.still.preview_image(frame, self.settings, self.bounds,
                                         self.resolution, self.roi_view)
        shape = image.shape[1], image.shape[0]
        if shape != self.aspect:
            self.window.normal = self._size(shape)
            if not self.window.fullscreen:
                if self.aspect and shape[0] * self.aspect[1] != self.aspect[0] * shape[1]:
                    cv2.destroyWindow(self.window.name)
                    self.window._open()
                else:
                    cv2.resizeWindow(self.window.name, *self.window.normal)
            self.aspect = shape
        lines = ([status, 'VIEW ' + ('ROI' if self.roi_view else 'FOV') +
                  ' | V view | F fullscreen | T text | R rotate | G gray | I inverse | Q close preview']
                 if self.text else ())
        self.window.show(image, lines, text_style=self.text_style)
        self.last_show = now
        self.show_count += 1

    def poll(self):
        if self.window is None:
            return
        self.poll_count += 1
        key = cv2.waitKey(1) & 255
        if key in (27, ord('q'), ord('Q')) or self.window.is_closed():
            self.close()
        elif key in (ord('v'), ord('V'), 32) and self.bounds:
            self.roi_view = not self.roi_view
            self._refresh()
        elif key in (ord('f'), ord('F')):
            self.window.toggle_fullscreen()
            self._refresh()
        elif key in (ord('t'), ord('T')):
            self.text = not self.text
            self._refresh()
        elif key in (ord('r'), ord('R'), ord('g'), ord('G'), ord('i'), ord('I')):
            transforms = self.settings['transforms']
            if key in (ord('r'), ord('R')):
                transforms['rotate'] = (transforms['rotate'] + 90) % 360
            else:
                field = 'grayscale' if key in (ord('g'), ord('G')) else 'inverse'
                transforms[field] = not transforms[field]
            self._refresh()

    def _refresh(self):
        if self.last_frame is not None:
            self.last_show = float('-inf')
            self.show(self.last_frame)

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        if self.enabled and not self.headless and self.window is None:
            self._open()
            self._refresh()
        if not self.enabled and self.window is not None:
            self.window.close(); self.window = None

    def status(self):
        return {'enabled': self.enabled, 'headless': self.headless,
                'width': self.width, 'fps': self.fps,
                'view': 'roi' if self.roi_view else 'fov', 'text': self.text,
                'text_style': self.text_style, 'show_count': self.show_count,
                'poll_count': self.poll_count, 'window_open': self.window is not None}

    def close(self):
        if self.window is not None:
            self.window.close(); self.window = None
        self.enabled = False
