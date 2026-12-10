"""A single display window fed by owned, rate-limited Picamera2 lores frames."""
from collections import deque
from copy import deepcopy
import sys
import threading
import time

import cv2
import numpy as np

from deps import still, PreviewWindow
from camera_shared.camera_preview import crop_image, transform_image


HELP = (
    ('Measurement', (('Enter', 'Start when ready'), ('Ctrl+C', 'Stop in terminal after current image'))),
    ('Preview', (('P', 'Pause / resume view'), ('O', 'Preview off / on'), ('[ / ]', 'Preview FPS'),
                 ('F', 'Fullscreen'),
                 ('Space / V', 'ROI / FOV'), ('R', 'Rotate'), ('G', 'Grayscale'),
                 ('I', 'Inverse'), ('T', 'Status text'), ('?', 'Hide help'),
                 ('Q / Esc', 'Close preview only'))),
)
COMPACT = (('', (('?', 'Help'), ('P', 'Pause / resume'), ('O', 'Off / on'), ('[ / ]', 'FPS'))),)
PREVIEW_FPS_STEPS = (1, 2, 3, 5, 10, 15, 20, 25, 30)


class TimelapsePreview:
    def __init__(self, enabled, settings, resolution, bounds, *, width=None,
                 view='follow', fullscreen=False, text_style='overlay', window_factory=PreviewWindow):
        self.enabled = enabled
        self.settings = deepcopy(settings)
        self.resolution = resolution
        self.bounds = bounds
        self.roi_view = bool(bounds) and view != 'fov'
        self.text = True
        self.text_style = text_style
        self.window = None
        if enabled:
            try:
                self.window = window_factory('tlcam-rpi preview', fullscreen=fullscreen,
                                             flags=cv2.WINDOW_NORMAL | cv2.WINDOW_FREERATIO |
                                             cv2.WINDOW_GUI_NORMAL)
            except Exception as exc:
                print(f'WARNING: Preview unavailable: {exc}', file=sys.stderr)
                self.enabled = False
        self.last_frame = None
        self.paused = self.off = self.help = self.start_requested = False
        self.status = 'READY'
        self.period = .5
        self.collecting = False
        self.last_sample_at = None
        # The Picamera2 callback is the sole producer, the GUI the sole consumer.
        # deque append/pop are atomic and maxlen bounds retained data during a save.
        self.frames = deque(maxlen=1)
        self.created_thread = threading.get_ident()
        self.show_count = self.poll_count = self.sample_count = 0
        self.show_thread = self.poll_thread = None
        self.first_show_at = self.last_show_at = self.last_image_shape = None
        self.first_live_at = self.last_live_at = None
        self.live_renders = 0
        self.close_reason = None
        if self.window is not None:
            self.window.minimum_image_size = (160, 120)

    def receive(self, request):
        """Picamera2 callback. Never hold a request or call GUI/camera control APIs."""
        if not self.collecting:
            return
        now = time.monotonic()
        if self.last_sample_at is not None and now - self.last_sample_at < self.period:
            return
        self.last_sample_at = now
        try:
            frame = request.make_array('lores')
            if self.collecting:
                self.frames.append(frame)
                self.sample_count += 1
        except Exception as exc:
            self.collecting = False
            self.frames.append(str(exc))

    def service(self, remaining=float('inf')):
        """Service the window off the measurement deadline; return time to the next GUI poll."""
        if not self.enabled or remaining <= .035:
            self.collecting = False
            return remaining
        try:
            self.poll()
            self.collecting = self.enabled and not self.paused and not self.off
            if self.collecting and self.frames:
                frame = self.frames.pop()
                if isinstance(frame, str):
                    raise RuntimeError(frame)
                self.show(frame, self.status, live=True)
        except Exception as exc:
            print(f'WARNING: Preview closed: {exc}', file=sys.stderr, flush=True)
            self.close('display_error')
        if not self.enabled:
            return remaining
        return min(.1, self.period, remaining)

    def show(self, frame, status='READY', *, live=False):
        if self.window is None:
            return
        image = np.zeros((2, 2, 3), np.uint8) if self.off else self.display_image(frame)
        if self.last_frame is None and hasattr(self.window, 'normal'):
            # Size only when mapping the window; subsequent edits belong to the user.
            self.window.normal = still.preview_window_size((image.shape[1], image.shape[0]), self.window.screen)
            if not self.window.fullscreen:
                cv2.resizeWindow(self.window.name, *self.window.normal)
        self.last_frame = frame
        self.status = status
        lines = []
        if self.off:
            lines = ['PREVIEW OFF | O restores live view']
        elif self.paused:
            lines = ['PAUSED | P restores live view']
        elif self.text:
            lines = [status]
        if self.text and not self.off and not self.help:
            lines.append('VIEW ' + ('ROI' if self.roi_view else 'FOV'))
        if self.text or self.help:
            lines.append(f'Preview limit {1 / self.period:g} fps')
        sections = HELP if self.help else COMPACT
        overlay = None
        if self.help or self.text:
            overlay = lambda canvas: still.paint_keyboard(canvas, sections, compact=not self.help)
        self.window.show(image, tuple(lines), text_style=self.text_style, overlay=overlay)
        self.show_count += 1
        self.show_thread = threading.get_ident()
        self.last_show_at = time.monotonic()
        self.first_show_at = self.first_show_at or self.last_show_at
        if live:
            self.live_renders += 1
            self.last_live_at = self.last_show_at
            if self.first_live_at is None:
                self.first_live_at = self.last_live_at
        self.last_image_shape = tuple(image.shape)

    def display_image(self, frame):
        region = still.preview_bounds(self.bounds, self.resolution, frame.shape)
        if region and self.roi_view:
            frame = crop_image(frame, region)
        elif region:
            x, y, w, h = region
            frame = frame.copy()
            cv2.rectangle(frame, (x, y), (x+w-1, y+h-1), (0, 220, 0), 1)
        return transform_image(frame, self.settings['transforms'], self.settings.get('geometry'))

    def poll(self):
        if self.window is None:
            return
        self.poll_count += 1
        self.poll_thread = threading.get_ident()
        key = cv2.waitKey(1) & 0xff
        closed = self.window.is_closed()
        if closed or key in (27, ord('q'), ord('Q')):
            self.close('window_closed' if closed else 'quit_key')
            return
        if key in (10, 13):
            self.start_requested = True
            return
        key = chr(key).lower()
        if key == 'p' and not self.off:
            self.paused = not self.paused
        elif key == 'o':
            self.off = not self.off
            self.paused = False
        elif key in ('[', ']'):
            fps = 1 / self.period
            if key == '[':
                fps = max((step for step in PREVIEW_FPS_STEPS if step < fps), default=PREVIEW_FPS_STEPS[0])
            else:
                fps = min((step for step in PREVIEW_FPS_STEPS if step > fps), default=PREVIEW_FPS_STEPS[-1])
            self.period = 1 / fps
        elif key == '?':
            self.help = not self.help
        elif key in (' ', 'v') and self.bounds:
            self.roi_view = not self.roi_view
        elif key == 'f':
            self.window.toggle_fullscreen()
        elif key == 'r':
            transforms = self.settings['transforms']
            transforms['rotate'] = (transforms['rotate'] + 90) % 360
        elif key in ('g', 'i'):
            name = 'grayscale' if key == 'g' else 'inverse'
            transforms = self.settings['transforms']
            transforms[name] = not transforms[name]
        elif key == 't':
            self.text = not self.text
        else:
            return
        if key in ('p', 'o', '[', ']'):
            self.collecting = False
            self.frames.clear()
        if self.last_frame is not None:
            self.show(self.last_frame, self.status)

    def diagnostics(self):
        result = {'enabled': self.enabled, 'window_open': self.window is not None,
                  'show_count': self.show_count, 'poll_count': self.poll_count,
                  'lores_samples': self.sample_count,
                  'requested_preview_fps': 1 / self.period,
                  'live_renders': self.live_renders,
                  'first_live_at': self.first_live_at, 'last_live_at': self.last_live_at,
                  'created_thread': self.created_thread,
                  'show_thread': self.show_thread, 'poll_thread': self.poll_thread,
                  'first_show_at': self.first_show_at, 'last_show_at': self.last_show_at,
                  'last_image_shape': self.last_image_shape,
                  'close_reason': self.close_reason}
        if self.window is not None:
            result['ever_visible'] = getattr(self.window, '_seen_visible', None)
            try:
                result['visible_property'] = cv2.getWindowProperty(self.window.name, cv2.WND_PROP_VISIBLE)
                result['image_rect'] = cv2.getWindowImageRect(self.window.name)
            except cv2.error as exc:
                result['display_error'] = str(exc)
        return result

    def close(self, reason='session_end'):
        self.collecting = False
        self.frames.clear()
        self.last_frame = None
        if self.close_reason is None:
            self.close_reason = reason
        if self.window is not None:
            try:
                self.window.close()
            except cv2.error as exc:
                print(f'WARNING: Preview window cleanup: {exc}', file=sys.stderr)
            self.window = None
        self.enabled = False
