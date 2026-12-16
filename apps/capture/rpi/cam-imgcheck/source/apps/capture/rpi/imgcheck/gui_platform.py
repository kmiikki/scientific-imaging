"""Choose the Qt platform for this process and estimate its desktop work area."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import sysconfig

import cv2
from camera_shared.camera_preview import screen_size


def qt_version():
    return re.search(r'^\s*GUI:\s*QT([56])\b', cv2.getBuildInformation(), re.MULTILINE)


def qt_platform():
    """Keep the caller's choice and account for OpenCV wheels' private Qt."""
    env = os.environ
    requested = env.get('QT_QPA_PLATFORM')
    if not sys.platform.startswith('linux') or requested or not (qt := qt_version()):
        return requested
    if not (env.get('WAYLAND_DISPLAY') or env.get('WAYLAND_SOCKET') or env.get('XDG_SESSION_TYPE') == 'wayland'):
        return requested
    if not env.get('DISPLAY'):
        return requested

    version = qt[1]
    bundled = Path(cv2.__file__).parent / 'qt/plugins/platforms'
    paths = [Path(p) / 'platforms' for p in env.get('QT_PLUGIN_PATH', '').split(os.pathsep) if p]
    if override := env.get('QT_QPA_PLATFORM_PLUGIN_PATH'):
        paths.append(Path(override))
    if bundled.is_dir():
        paths.append(bundled)
    else:
        multiarch = sysconfig.get_config_var('MULTIARCH')
        roots = [Path(sys.prefix) / 'lib', Path('/usr/lib'), Path('/usr/lib64')]
        if multiarch:
            roots.append(Path('/usr/lib') / multiarch)
        paths.extend(root / f'qt{version}/plugins/platforms' for root in roots)
    plugins = {file.name for path in paths for file in path.glob('libq*.so')}
    supported = []
    if plugins.intersection({'libqwayland.so', 'libqwayland-generic.so'}):
        supported.append('wayland')
    elif 'libqwayland-egl.so' in plugins:
        supported.append('wayland-egl')
    if 'libqxcb.so' in plugins:
        supported.append('xcb')
    requested = ';'.join(supported) or None
    if requested:
        env['QT_QPA_PLATFORM'] = requested
    return requested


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


def desktop_viewport(platform):
    """Reserve desktop panel and window decoration space in display coordinates."""
    env = os.environ
    wayland = not (platform or '').startswith('xcb') and env.get('WAYLAND_DISPLAY')
    width, height = (wayland_size() if wayland else None) or screen_size()
    # XWayland also exposes the desktop work area in the usual Pi session.
    work_area = re.search(r'=\s*-?\d+,\s*-?\d+,\s*(\d+),\s*(\d+)',
                          command_output('xprop', '-root', '_NET_WORKAREA')) if env.get('DISPLAY') else None
    if work_area and int(work_area[1]) <= width and int(work_area[2]) <= height:
        width, height = int(work_area[1]), int(work_area[2])
        decoration = 36
    else:
        decoration = 76
    try:
        scale = max(1.0, float(env.get('QT_SCALE_FACTOR', '1')))
        width, height = int(width / scale), int(height / scale)
    except (ValueError, OverflowError):
        pass
    return max(120, width - 24), max(180, height - decoration)
