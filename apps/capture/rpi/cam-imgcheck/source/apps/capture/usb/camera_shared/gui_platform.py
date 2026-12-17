"""Select an available OpenCV Qt platform for this process."""

import os
from pathlib import Path
import re
import sys
import sysconfig

import cv2


def qt_platform():
    """Use native Wayland when Qt supports it, with XWayland as a fallback."""
    env = os.environ
    requested = env.get('QT_QPA_PLATFORM')
    wayland = env.get('WAYLAND_DISPLAY') or env.get('WAYLAND_SOCKET')
    if not sys.platform.startswith('linux') or requested is not None or not (
            wayland or env.get('XDG_SESSION_TYPE') == 'wayland'):
        return requested
    qt = re.search(r'^\s*GUI:\s*QT(?:\s*([56]))?\b', cv2.getBuildInformation(), re.MULTILINE)
    if not qt:
        return None
    version = qt[1] or '5'
    bundled = Path(cv2.__file__).parent / 'qt/plugins/platforms'
    paths = [Path(p) / 'platforms' for p in env.get('QT_PLUGIN_PATH', '').split(os.pathsep) if p]
    if override := env.get('QT_QPA_PLATFORM_PLUGIN_PATH'):
        paths.append(Path(override))
    if bundled.is_dir():
        paths.append(bundled)
    else:
        roots = [Path(sys.prefix) / 'lib', Path('/usr/lib'), Path('/usr/lib64')]
        if multiarch := sysconfig.get_config_var('MULTIARCH'):
            roots.append(Path('/usr/lib') / multiarch)
        paths.extend(root / f'qt{version}/plugins/platforms' for root in roots)
    plugins = {file.name for path in paths for file in path.glob('libq*.so')}
    supported = []
    if wayland or not env.get('DISPLAY'):
        if plugins.intersection({'libqwayland.so', 'libqwayland-generic.so'}):
            supported.append('wayland')
        elif 'libqwayland-egl.so' in plugins:
            supported.append('wayland-egl')
    if env.get('DISPLAY') and 'libqxcb.so' in plugins:
        supported.append('xcb')
    if supported:
        requested = ';'.join(supported)
        env['QT_QPA_PLATFORM'] = requested
    return requested
