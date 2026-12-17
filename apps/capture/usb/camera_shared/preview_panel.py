"""Display-only layout for the CSI and USB Python camera previews."""

from dataclasses import dataclass
from functools import lru_cache
import json
import math
import os
import re
import subprocess
import sys

import cv2
import numpy as np

from .camera_preview import PreviewWindow, ShortcutRun, _shortcut_mask, draw_shortcut_row, screen_size
from .gui_platform import qt_platform

BACKGROUND = (29, 25, 22)
HEADING = (43, 36, 31)
LABEL = (138, 225, 220)
INK = (235, 235, 235)
NOTICE = (106, 192, 255)
FONT = cv2.FONT_HERSHEY_SIMPLEX
ROW = 23
PAD = 10


@dataclass(frozen=True)
class Desktop:
    screen: tuple[int, int]
    available: tuple[int, int]


def desktop_geometry():
    """Get usable desktop dimensions once, before the GUI opens."""
    screen = available = None
    decoration = 38
    if sys.platform == 'win32':
        import ctypes
        from ctypes.wintypes import RECT

        user32 = ctypes.windll.user32
        screen = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        work = RECT()
        if user32.SystemParametersInfoW(48, 0, ctypes.byref(work), 0):
            available = work.right - work.left, work.bottom - work.top
    elif sys.platform.startswith('linux'):
        if os.environ.get('WAYLAND_DISPLAY') and not (qt_platform() or '').startswith('xcb'):
            try:
                modes = json.loads(desktop_query('wlr-randr', '--json'))
                sizes = []
                for output in modes:
                    if output['enabled']:
                        mode = next(mode for mode in output['modes'] if mode['current'])
                        width, height = mode['width'], mode['height']
                        if output['transform'].split('-')[-1] in ('90', '270'):
                            width, height = height, width
                        sizes.append((int(width / output['scale']), int(height / output['scale'])))
                screen = min(sizes, default=None)
            except (ValueError, KeyError, TypeError, StopIteration, ZeroDivisionError):
                pass
        if os.environ.get('DISPLAY'):
            result = desktop_query('xprop', '-root', '_NET_WORKAREA')
            if match := re.search(r'=\s*-?\d+,\s*-?\d+,\s*(\d+),\s*(\d+)', result):
                available = int(match[1]), int(match[2])
    screen = screen or screen_size()
    if not available or any(value <= 0 or value > limit for value, limit in zip(available, screen)):
        available = screen
        decoration = 70
    try:
        scale = max(1.0, float(os.environ.get('QT_SCALE_FACTOR', '1')))
        if math.isfinite(scale):
            screen = tuple(max(1, int(value / scale)) for value in screen)
            available = tuple(int(value / scale) for value in available)
    except ValueError:
        pass
    return Desktop(screen, (max(1, available[0] - 22), max(1, available[1] - decoration)))


def desktop_query(*command):
    try:
        return subprocess.check_output(command, text=True, stderr=subprocess.DEVNULL, timeout=1)
    except (OSError, subprocess.SubprocessError):
        return ''


def number(value, decimals, unit='', *, factor=1):
    if isinstance(value, bool):
        return ''
    try:
        measured = float(value) * factor
    except (ValueError, TypeError, OverflowError):
        return ''
    return f'{measured:.{decimals}f}{unit}' if math.isfinite(measured) else ''


@dataclass(frozen=True)
class Information:
    title: str
    groups: tuple[tuple[str, ...], ...]
    notices: tuple[str, ...] = ()


def image_state(gray, inverse):
    if gray:
        return 'GRAY INVERSE' if inverse else 'GRAY'
    return 'COLOR INVERSE' if inverse else 'COLOR'


def roi_shortcut(available):
    return 'Space', 'ROI / FOV' if available else 'ROI / FOV if set'


@dataclass(frozen=True)
class Layout:
    canvas: tuple[int, int]
    image: tuple[int, int]
    origin: tuple[int, int]
    shortcuts: np.ndarray | None = None
    footer: bool = False
    pages: int = 1

    def image_point(self, point):
        if point is None:
            return None
        return point[0] - self.origin[0], point[1] - self.origin[1]


def fit_size(size, limits):
    scale = min(maximum / value for maximum, value in zip(limits, size))
    return tuple(max(1, round(value * scale)) for value in size)


def layout_for(size, desktop, limits, commands, *, fullscreen=False, page=0):
    available = desktop.screen if fullscreen else desktop.available
    maximum = available if fullscreen else tuple(min(a, b) for a, b in zip(available, limits))
    width, height = fit_size(size, maximum)
    shortcuts = None
    footer = False
    pages = 1
    if commands and width >= 80 and height >= 3 * ROW:
        panel, _ = command_panel(width, commands, len(commands), 0)
        footer = height + len(panel) <= available[1]
        if footer:
            shortcuts = panel
        else:
            shortcuts, pages = command_panel(width, commands, max(2, height // (3 * ROW)), page)
    stack_height = height + (len(shortcuts) if footer else 0)
    canvas = available if fullscreen else (width, stack_height)
    origin = (canvas[0] - width) // 2, (canvas[1] - stack_height) // 2
    return Layout(canvas, (width, height), origin, shortcuts, footer, pages)


def text_width(text, *, title=False):
    return cv2.getTextSize(text, FONT, .59 if title else .49, 1)[0][0]


def shorten(text, width, measure=text_width):
    if measure(text) <= width:
        return text
    while text and measure(text.rstrip() + '...') > width:
        text = text[:-1]
    return text.rstrip() + '...' if measure('...') <= width else ''


def lines_within(fields, width):
    """Wrap on whitespace, abbreviating a single overlong token in place."""
    lines = []
    current = ''
    for field in filter(None, fields):
        full = f'{current} | {field}' if current else field
        if text_width(full) <= width:
            current = full
            continue
        if current:
            lines.append(current)
            current = ''
        for word in field.split():
            trial = f'{current} {word}'.strip()
            if current and text_width(trial) > width:
                lines.append(current)
                current = ''
            current = f'{current} {shorten(word, width)}'.strip()
    if current:
        lines.append(current)
    return lines


@lru_cache(maxsize=48)
def information_panel(information, width, rows):
    maximum = min(width, 630)
    useable = maximum - 2 * PAD
    if useable < 32 or rows < 1:
        return None
    measure_title = lambda value: text_width(value, title=True)
    title = information.title
    parts = title.split(' | ')
    if len(parts) == 3 and measure_title(title) > useable:
        state, name, color = parts
        name_budget = useable - measure_title(f'{state} |  | {color}')
        if name_budget > 20:
            title = f'{state} | {shorten(name, name_budget, measure_title)} | {color}'
    title = shorten(title, useable, measure_title)
    content = [(line, NOTICE if notice else INK)
               for groups, notice in ((information.groups, False), (((n,) for n in information.notices), True))
               for group in groups for line in lines_within(group, useable)]
    # Put errors and control warnings first when a very short image limits the text.
    if len(content) >= rows and information.notices:
        content.sort(key=lambda item: item[1] != NOTICE)
    content = content[:rows - 1]
    panel_width = 2 * PAD + max(text_width(title, title=True),
                                max((text_width(line) for line, _ in content), default=0))
    panel = np.full((ROW * (len(content) + 1), panel_width, 3), BACKGROUND, np.uint8)
    panel[:ROW] = HEADING
    cv2.putText(panel, title, (PAD, ROW - 6), FONT, .59, LABEL, 1, cv2.LINE_AA)
    for row, (line, color) in enumerate(content, 2):
        cv2.putText(panel, line, (PAD, row * ROW - 6), FONT, .49, color, 1, cv2.LINE_AA)
    panel.setflags(write=False)
    return panel


@lru_cache(maxsize=1)
def has_shortcut_fonts():
    try:
        _shortcut_mask('P', True)
        return True
    except (ImportError, OSError):
        return False


def key_width(text, key=False):
    if has_shortcut_fonts():
        alpha, left, _ = _shortcut_mask(text, key)
        return left + alpha.shape[1]
    font = cv2.FONT_HERSHEY_DUPLEX if key else FONT
    return cv2.getTextSize(text, font, .49, 1)[0][0]


def paint_keys(row, runs):
    if has_shortcut_fonts():
        draw_shortcut_row(row, runs)
    else:
        for run in runs:
            font = cv2.FONT_HERSHEY_DUPLEX if run.key else FONT
            cv2.putText(row, run.text, (run.x, ROW - 6), font, .49, INK, 1, cv2.LINE_AA)


@lru_cache(maxsize=36)
def command_panel(width, commands, max_rows, page):
    key_space = max(key_width(key, True) for key, _ in commands) + 10
    cell = 2 * PAD + key_space + max(key_width(action) for _, action in commands) + 8
    columns = max(1, min(5, width // cell))
    stride = width // columns
    rows = math.ceil(len(commands) / columns)
    pages = 1
    capacity = len(commands)
    if rows > max_rows:
        capacity = max(1, max_rows - 1) * columns
        pages = math.ceil(len(commands) / capacity)
        page %= pages
    visible = commands[page * capacity:(page + 1) * capacity]
    count = math.ceil(len(visible) / columns) + (pages > 1)
    panel = np.full((ROW * count, width, 3), HEADING, np.uint8)
    for index, (key, action) in enumerate(visible):
        row, column = divmod(index, columns)
        offset = column * stride
        runs = (ShortcutRun(PAD, shorten(key, stride - PAD, lambda value: key_width(value, True)), True),
                ShortcutRun(PAD + key_space, shorten(action, stride - 2 * PAD - key_space, key_width)))
        paint_keys(panel[row * ROW:(row + 1) * ROW, offset:offset + stride], tuple(run for run in runs if run.text))
    if pages > 1:
        label = shorten(f'Next page ({page + 1}/{pages})', width - 63, key_width)
        paint_keys(panel[-ROW:], (ShortcutRun(PAD, 'Tab', True), ShortcutRun(52, label)))
    panel.setflags(write=False)
    return panel, pages


def paint_preview(image, layout, information):
    x, y = layout.origin
    width, height = layout.image
    if layout.canvas == layout.image:
        canvas = image
    else:
        allocate = np.empty if layout.footer and not (x or y) and layout.canvas[0] == width else np.zeros
        canvas = allocate((*layout.canvas[::-1], 3), np.uint8)
        canvas[y:y + height, x:x + width] = image
    shortcut_height = len(layout.shortcuts) if layout.shortcuts is not None else 0
    if information:
        room = height - (0 if layout.footer else shortcut_height)
        panel = information_panel(information, width, room // ROW)
        if panel is not None:
            canvas[y:y + len(panel), x:x + panel.shape[1]] = panel
    if layout.shortcuts is not None:
        bottom = y + height if layout.footer else y + height - shortcut_height
        canvas[bottom:bottom + shortcut_height, x:x + width] = layout.shortcuts
    return canvas


class CameraPreviewWindow(PreviewWindow):
    """Fit the HighGUI client to the composed preview at layout changes."""

    def __init__(self, name, *, desktop, initial, fullscreen=False):
        flags = cv2.WINDOW_NORMAL | cv2.WINDOW_KEEPRATIO | cv2.WINDOW_GUI_NORMAL
        super().__init__(name, fullscreen=fullscreen, flags=flags, screen=desktop.screen, normal=initial.canvas)

    def show(self, image, information=None, *, layout):
        if not self.fullscreen and layout.canvas != self.normal:
            self.normal = layout.canvas
            cv2.resizeWindow(self.name, *self.normal)
        cv2.imshow(self.name, paint_preview(image, layout, information))

    def toggle_fullscreen(self):
        self._reset_visibility()
        previous = self.fullscreen
        cv2.setWindowProperty(self.name, cv2.WND_PROP_FULLSCREEN,
                              cv2.WINDOW_NORMAL if previous else cv2.WINDOW_FULLSCREEN)
        if previous:
            try:
                fullscreen = cv2.getWindowProperty(self.name, cv2.WND_PROP_FULLSCREEN)
            except cv2.error:
                fullscreen = cv2.WINDOW_FULLSCREEN
            if fullscreen == cv2.WINDOW_FULLSCREEN:
                cv2.destroyWindow(self.name)
                self._open()
            else:
                cv2.resizeWindow(self.name, *self.normal)
        self.fullscreen = not previous
