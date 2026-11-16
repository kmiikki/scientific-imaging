"""Display-only still/ROI preview; saved pixels never pass through this module."""
from copy import deepcopy
import threading
import time
import cv2

from deps import still, PreviewWindow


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
        self.width = width
        self.window = (window_factory('tlcam-rpi preview', fullscreen=fullscreen,
                                      flags=cv2.WINDOW_NORMAL | cv2.WINDOW_FREERATIO |
                                      cv2.WINDOW_GUI_NORMAL) if enabled else None)
        self.aspect = None
        self.last_frame = None
        self.created_thread = threading.get_ident()
        self.show_count = 0
        self.poll_count = 0
        self.show_thread = None
        self.poll_thread = None
        self.first_show_at = None
        self.last_show_at = None
        self.last_image_shape = None
        self.close_reason = None
        if self.window is not None:
            # HighGUI may report 98x28 before its image area is mapped.
            self.window.minimum_image_size = (160, 120)

    def show(self, frame, status='READY'):
        if self.window is None:
            return
        self.last_frame = frame.copy()
        image = still.preview_image(frame, self.settings, self.bounds,
                                    self.resolution, self.roi_view)
        self.show_count += 1
        self.show_thread = threading.get_ident()
        self.first_show_at = self.first_show_at or time.monotonic()
        self.last_show_at = time.monotonic()
        self.last_image_shape = tuple(image.shape)
        shape = image.shape[1], image.shape[0]
        if shape != self.aspect and hasattr(self.window, 'normal'):
            self.window.normal = still.preview_window_size(shape, self.window.screen)
            if not self.window.fullscreen:
                if self.aspect and shape[0] * self.aspect[1] != self.aspect[0] * shape[1]:
                    cv2.destroyWindow(self.window.name)
                    self.window._open()
                else:
                    cv2.resizeWindow(self.window.name, *self.window.normal)
            self.aspect = shape
        lines = ([status, 'VIEW ' + ('ROI' if self.roi_view else 'FOV') +
                  ' | Space/V view | F fullscreen | R rotate | G gray | I inverse | T text | Q close preview']
                 if self.text else ())
        self.window.show(image, lines, text_style=self.text_style)

    def poll(self):
        if self.window is None:
            return
        self.poll_count += 1
        self.poll_thread = threading.get_ident()
        key = cv2.waitKey(1) & 0xff
        closed = self.window.is_closed()
        if closed or key in (27, ord('q'), ord('Q')):
            self.close('window_closed' if closed else 'quit_key')
        elif key in (32, ord('v'), ord('V')) and self.bounds:
            self.roi_view = not self.roi_view
            if self.last_frame is not None:
                self.show(self.last_frame)
        elif key in (ord('f'), ord('F')):
            self.window.toggle_fullscreen()
            if self.last_frame is not None:
                self.show(self.last_frame)
        elif key in (ord('r'), ord('R'), ord('g'), ord('G'), ord('i'), ord('I')):
            transforms = self.settings['transforms']
            if key in (ord('r'), ord('R')):
                transforms['rotate'] = (transforms['rotate'] + 90) % 360
            else:
                name = 'grayscale' if key in (ord('g'), ord('G')) else 'inverse'
                transforms[name] = not transforms[name]
            if self.last_frame is not None:
                self.show(self.last_frame)
        elif key in (ord('t'), ord('T')):
            self.text = not self.text
            if self.last_frame is not None:
                self.show(self.last_frame)

    def diagnostics(self):
        result = {'enabled': self.enabled, 'window_open': self.window is not None,
                  'show_count': self.show_count, 'poll_count': self.poll_count,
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
        if self.close_reason is None:
            self.close_reason = reason
        if self.window is not None:
            self.window.close()
            self.window = None
        self.enabled = False
