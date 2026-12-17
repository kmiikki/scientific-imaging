"""Choose the Qt platform for this process and estimate its desktop work area."""

from functools import lru_cache
import json
import os
import re
import subprocess

from camera_shared.camera_preview import screen_size
from camera_shared.gui_platform import qt_platform


def command_output(*command):
    try:
        return subprocess.check_output(command, text=True, stderr=subprocess.DEVNULL, timeout=1)
    except (OSError, subprocess.SubprocessError):
        return ''


def wayland_size():
    try:
        outputs = json.loads(command_output('wlr-randr', '--json'))
        sizes = []
        for output in outputs:
            if not output['enabled']:
                continue
            mode = next(mode for mode in output['modes'] if mode['current'])
            width, height = mode['width'], mode['height']
            if output['transform'].split('-')[-1] in ('90', '270'):
                width, height = height, width
            scale = output['scale']
            sizes.append((int(width / scale), int(height / scale)))
        return min(sizes) if sizes else None
    except (ValueError, KeyError, TypeError, StopIteration, ZeroDivisionError):
        return None


@lru_cache(maxsize=1)
def x11_work_area():
    geometry = re.search(r'=\s*(-?\d+),\s*(-?\d+),\s*(\d+),\s*(\d+)',
                         command_output('xprop', '-root', '_NET_WORKAREA'))
    return tuple(map(int, geometry.groups())) if geometry else None


def window_origin(platform):
    """Position an X11 window once so growing its first frame keeps it visible."""
    env = os.environ
    if not env.get('DISPLAY') or (env.get('WAYLAND_DISPLAY') and not (platform or '').startswith('xcb')):
        return None
    if area := x11_work_area():
        return area[0] + 8, area[1] + 8
    # Some XWayland desktops do not publish work-area hints. Leave room for
    # the usual top panel whenever the desktop size is the fallback as well.
    return 8, 40


def desktop_viewport(platform):
    """Reserve desktop panel and window decoration space in display coordinates."""
    env = os.environ
    wayland = not (platform or '').startswith('xcb') and env.get('WAYLAND_DISPLAY')
    width, height = (wayland_size() if wayland else None) or screen_size()
    # XWayland also exposes the desktop work area in the usual Pi session.
    work_area = x11_work_area() if env.get('DISPLAY') else None
    if work_area and 0 < work_area[2] <= width and 0 < work_area[3] <= height:
        width, height = work_area[2:]
        decoration = 36
    else:
        decoration = 76
    try:
        scale = max(1.0, float(env.get('QT_SCALE_FACTOR', '1')))
        width, height = int(width / scale), int(height / scale)
    except (ValueError, OverflowError):
        pass
    return max(120, width - 24), max(180, height - decoration)
