"""Pixel transforms and display-only fitting shared by USB camera programs."""
from __future__ import annotations
import cv2
import textwrap
import time
import numpy as np


def rotate_image(image, degrees=0):
    codes = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
    if degrees == 0:
        return image
    if degrees not in codes:
        raise ValueError('rotate must be 0, 90, 180 or 270')
    return cv2.rotate(image, codes[degrees])


def crop_image(frame, bounds):
    if frame is None or frame.ndim != 3 or frame.shape[2] != 3 or frame.dtype != np.uint8:
        raise ValueError('Expected a nonempty 8-bit BGR capture frame')
    if bounds is None:
        return frame
    x, y, w, h = bounds
    if min(x, y) < 0 or min(w, h) <= 0 or x + w > frame.shape[1] or y + h > frame.shape[0]:
        raise ValueError('ROI exceeds capture frame bounds')
    return frame[y:y+h, x:x+w]


def transform_image(image, transforms, geometry=None):
    geometry = geometry or {}
    image = rotate_image(image, transforms.get('rotate', geometry.get('rotation', 0)))
    if geometry.get('hflip'):
        image = cv2.flip(image, 1)
    if geometry.get('vflip'):
        image = cv2.flip(image, 0)
    if transforms.get('grayscale') and image.ndim == 3:
        image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if transforms.get('inverse'):
        image = cv2.bitwise_not(image)
    return image


def fit_image(image, width, height):
    width, height = max(1, int(width)), max(1, int(height))
    h, w = image.shape[:2]
    scale = min(width / w, height / h)
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    scaled = cv2.resize(image, size, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_NEAREST)
    if scaled.ndim == 2:
        scaled = cv2.cvtColor(scaled, cv2.COLOR_GRAY2BGR)
    canvas = np.zeros((height, width, 3), np.uint8)
    x, y = (width - size[0]) // 2, (height - size[1]) // 2
    canvas[y:y+size[1], x:x+size[0]] = scaled
    return canvas


def screen_size():
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        size = root.winfo_screenwidth(), root.winfo_screenheight()
        root.destroy()
        return size
    except Exception:
        return 1280, 720


class PreviewWindow:
    def __init__(self, name, fullscreen=False, *, flags=None):
        self.name = name
        self.flags = (cv2.WINDOW_NORMAL | cv2.WINDOW_KEEPRATIO) if flags is None else flags
        self.display_width = None
        self.display_error = None
        self.screen = screen_size()
        self.normal = min(1100, self.screen[0]-80), min(800, self.screen[1]-100)
        self.fullscreen = False
        self._open()
        if fullscreen:
            self.toggle_fullscreen()

    def _open(self):
        self._reset_visibility()
        cv2.namedWindow(self.name, self.flags)
        cv2.resizeWindow(self.name, *self.normal)

    def toggle_fullscreen(self):
        self._reset_visibility()
        if self.fullscreen:
            # Recreate on return: several GTK/Wayland backends ignore NORMAL.
            cv2.destroyWindow(self.name)
            self._open()
        else:
            cv2.setWindowProperty(self.name, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
        self.fullscreen = not self.fullscreen

    def _reset_visibility(self):
        self._seen_visible = False
        self._visibility_ready_at = time.monotonic() + .5

    def is_closed(self):
        """Only trust a supported, previously working visibility property.

        Some HighGUI backends return zero before mapping or -1 when the
        property is unsupported. Neither is evidence of a user closing it.
        Esc/Q remains available when the backend cannot report visibility.
        """
        if time.monotonic() < self._visibility_ready_at:
            return False
        try:
            visible = cv2.getWindowProperty(self.name, cv2.WND_PROP_VISIBLE)
        except cv2.error:
            return False
        if visible > 0:
            self._seen_visible = True
        return visible == 0 and self._seen_visible

    def size(self):
        if self.fullscreen:
            return self.screen
        try:
            _, _, w, h = cv2.getWindowImageRect(self.name)
            minimum = getattr(self, 'minimum_image_size', None)
            if w > 1 and h > 1 and (minimum is None or (w >= minimum[0] and h >= minimum[1])):
                return min(w, self.screen[0]), min(h, self.screen[1])
        except cv2.error:
            pass
        return self.normal

    def show(self, image, lines=(), color=None, *, text_style='panel'):
        if text_style not in ('overlay', 'panel'):
            raise ValueError('text_style must be overlay or panel')
        if self.display_width is None:canvas = fit_image(image, *self.size())
        else:
            from camera_shared.preview_controls import dimensions
            try:size=dimensions(image.shape[1],image.shape[0],self.display_width)
            except ValueError as exc:
                if str(exc)!=getattr(self,'display_error',None):print(f'Preview unavailable: {exc}; saving remains independent')
                self.display_error=str(exc);return
            self.display_error=None
            canvas=fit_image(image,*size)
        wrapped = []
        for line in lines:
            wrapped.extend(textwrap.wrap(line, width=max(12, (canvas.shape[1]-20)//11)) or [''])
        for i, line in enumerate(wrapped):
            y = 24 + i * 24
            # Readable over both bright and dark scenes.
            if text_style == 'panel':
                (tw, th), baseline = cv2.getTextSize(line, cv2.FONT_HERSHEY_SIMPLEX, .55, 1)
                cv2.rectangle(canvas, (6, y-th-4), (min(canvas.shape[1]-6, tw+14), y+baseline+2), (0,0,0), -1)
            cv2.putText(canvas, line, (10, y), cv2.FONT_HERSHEY_SIMPLEX, .55, (255, 255, 255), 1, cv2.LINE_AA)
        if color is not None:
            cv2.rectangle(canvas, (2, 2), (canvas.shape[1]-3, canvas.shape[0]-3), color, 5)
        cv2.imshow(self.name, canvas)

    def close(self):
        cv2.destroyWindow(self.name)
