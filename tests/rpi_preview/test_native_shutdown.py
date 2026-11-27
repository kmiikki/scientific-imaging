"""Opt-in repeated EGL quit/reopen regression on a CSI camera and X11/XWayland desktop."""
import ctypes
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import unittest
import uuid


class XKeyEvent(ctypes.Structure):
    _fields_ = [
        ('type', ctypes.c_int), ('serial', ctypes.c_ulong), ('send_event', ctypes.c_int),
        ('display', ctypes.c_void_p), ('window', ctypes.c_ulong), ('root', ctypes.c_ulong),
        ('subwindow', ctypes.c_ulong), ('time', ctypes.c_ulong), ('x', ctypes.c_int),
        ('y', ctypes.c_int), ('x_root', ctypes.c_int), ('y_root', ctypes.c_int),
        ('state', ctypes.c_uint), ('keycode', ctypes.c_uint), ('same_screen', ctypes.c_int),
    ]


class XEvent(ctypes.Union):
    _fields_ = [('key', XKeyEvent), ('pad', ctypes.c_long * 24)]


def send_quit(window, keysym):
    x11 = ctypes.CDLL('libX11.so.6')
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    x11.XKeysymToKeycode.restype = ctypes.c_uint
    x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x11.XDefaultRootWindow.restype = ctypes.c_ulong
    x11.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                               ctypes.c_long, ctypes.POINTER(XEvent)]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    display = x11.XOpenDisplay(None)
    if not display:
        raise RuntimeError('Cannot open the current X11/XWayland display')
    try:
        event = XEvent()
        event.key.type = 2  # KeyPress
        event.key.display = display
        event.key.window = window
        event.key.root = x11.XDefaultRootWindow(display)
        event.key.same_screen = 1
        event.key.keycode = x11.XKeysymToKeycode(display, keysym)
        if not event.key.keycode or not x11.XSendEvent(display, window, False, 1, ctypes.byref(event)):
            raise RuntimeError('Cannot deliver the quit key to the preview')
    finally:
        x11.XCloseDisplay(display)  # flushes pending requests


def find_preview(process, title):
    deadline = time.monotonic() + 10
    while process.poll() is None and time.monotonic() < deadline:
        tree = subprocess.check_output(['xwininfo', '-root', '-tree'], text=True, timeout=3)
        match = re.search(r'^\s*(0x[\da-f]+) "' + re.escape(title) + '"', tree, re.M)
        if match:
            return int(match[1], 16)
        time.sleep(0.05)
    raise AssertionError('Running preview window did not appear')


@unittest.skipUnless(os.environ.get('SPI_TEST_CAM_PREVIEW'),
                     'set SPI_TEST_CAM_PREVIEW to the installed binary on the Pi desktop')
class NativePreviewShutdown(unittest.TestCase):
    def test_quit_and_reopen(self):
        binary = str(Path(os.environ['SPI_TEST_CAM_PREVIEW']).resolve(strict=True))
        camera = os.environ.get('SPI_TEST_CAMERA', '0')
        version = subprocess.check_output([binary, '--version'], text=True, timeout=5)
        self.assertIn('cam-preview version: 0.2.3', version)
        for index in range(12):
            # Escape and Q in each aspect ratio, with a different frame timing per run.
            keysym = (0xff1b, ord('q'))[index % 2]
            dimensions = ('960,540', '640,480')[(index // 2) % 2]
            title = 'SPi-quit-' + uuid.uuid4().hex
            args = [binary, '--camera', camera, '--vf', 'fast', '--fullscreen=0',
                    '--preview', '20,70,' + dimensions, '--viewfinder-width', '960',
                    '--viewfinder-height', '540', '--info-text', title, '--framerate', '30',
                    '-t', '20000', '-v', '2']
            with self.subTest(cycle=index + 1, key=keysym, dimensions=dimensions):
                with tempfile.TemporaryFile() as output:
                    process = subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT)
                    try:
                        window = find_preview(process, title)
                        time.sleep(0.03 * (index % 5))
                        send_quit(window, keysym)
                        status = process.wait(timeout=8)
                    finally:
                        if process.poll() is None:
                            process.kill()
                            process.wait()
                    output.seek(0)
                    log = output.read().decode(errors='replace')
                self.assertEqual(status, 0, log[-1500:])
                self.assertIn('Preview window has quit', log)
                self.assertRegex(log, r'frames displayed [1-9]\d*')
                self.assertIn('Camera closed', log)


if __name__ == '__main__':
    unittest.main()
