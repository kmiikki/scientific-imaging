import csv
import io
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
try:
    import numpy, cv2
    HAS_IMAGES=True
except ImportError:HAS_IMAGES=False

@unittest.skipUnless(os.name=='posix' and HAS_IMAGES,'POSIX PTY and capture dependencies required')
class PtyTests(unittest.TestCase):
    def test_sigint_restores_bottom_line_from_command_status_and_help(self):
        import pty
        import termios
        for mode,command,token in [('command',b'\t',b'C000'),('status',b'\tstatus\r',b'Session status'),('help',b'\thelp\r',b'tlcam-usb live commands')]:
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as tmp:
                master,slave=pty.openpty();original=termios.tcgetattr(slave)
                p=subprocess.Popen([sys.executable,str(Path(__file__).with_name('pty_harness.py')),tmp],
                    stdin=slave,stdout=slave,stderr=slave,env=dict(os.environ,COLUMNS='80',LINES='24'))
                output=bytearray()
                def read_until(expected):
                    end=time.monotonic()+3
                    while expected not in output and time.monotonic()<end:
                        if select.select([master],[],[],.02)[0]:output.extend(os.read(master,65536))
                    self.assertIn(expected,output,output.decode(errors='replace'))
                try:
                    read_until(b'HARNESS_READY')
                    os.write(master,command);read_until(token)
                    os.kill(p.pid,signal.SIGINT)
                    read_until(b'HARNESS_STOP requested');p.wait(timeout=3)
                    self.assertEqual(p.returncode,0)
                    cleanup=b'\x1b[r\x1b[24;1H\x1b[2K\x1b[?25h\r\n'
                    self.assertIn(cleanup,output)
                    self.assertTrue(bytes(output).split(cleanup)[-1].startswith(b'HARNESS_STOP requested\r\n'))
                    if mode!='command':
                        self.assertLess(output.rfind(b'\x1b[?1049l'),output.rfind(cleanup))
                    self.assertEqual(termios.tcgetattr(slave),original)
                finally:
                    if p.poll() is None:p.kill();p.wait()
                    os.close(master);os.close(slave)

    def test_plain_capture_and_final_summary_never_reposition_cursor(self):
        import pty
        master,slave=pty.openpty()
        with tempfile.TemporaryDirectory() as tmp:
            process=subprocess.Popen([sys.executable,str(Path(__file__).with_name('pty_harness.py')),tmp,'3'],
                                     stdin=slave,stdout=slave,stderr=slave)
            output=bytearray()
            try:
                end=time.monotonic()+3
                while process.poll() is None and time.monotonic()<end:
                    if select.select([master],[],[],.02)[0]:output.extend(os.read(master,65536))
                process.wait(timeout=2)
                while select.select([master],[],[],0)[0]:
                    try:output.extend(os.read(master,65536))
                    except OSError:break
                self.assertEqual(process.returncode,0)
                self.assertNotIn(b'\x1b[',output)
                text=output.decode(errors='replace')
                self.assertLess(text.index('0001.png'),text.index('0002.png'))
                self.assertLess(text.index('0003.png'),text.index('HARNESS_STOP max_frames'))
            finally:
                if process.poll() is None:process.kill();process.wait()
                os.close(master);os.close(slave)

    def test_confirmation_and_overlay_do_not_block_capture_and_terminal_restores(self):
        import pty
        import termios
        with tempfile.TemporaryDirectory() as tmp:
            master,slave=pty.openpty();original=termios.tcgetattr(slave)
            p=subprocess.Popen([sys.executable,str(Path(__file__).with_name('pty_harness.py')),tmp],stdin=slave,stdout=slave,stderr=slave)
            output=bytearray()
            def read_until(token,timeout=3):
                end=time.monotonic()+timeout
                while token not in output and time.monotonic()<end:
                    if select.select([master],[],[],.02)[0]:output.extend(os.read(master,65536))
                self.assertIn(token,output,output.decode(errors='replace'))
            def count():
                paths=list(Path(tmp).glob('*/*-images.csv'))
                if not paths:return 0
                return len(list(csv.DictReader(io.StringIO(paths[0].read_text()))))
            try:
                read_until(b'HARNESS_READY')
                os.write(master,b'\tquit\r');read_until(b'End capture session?')
                before=count();time.sleep(.18);self.assertGreater(count(),before)
                os.write(master,b'\rhelp\r');read_until(b'tlcam-usb live commands')
                before=count();time.sleep(.18);self.assertGreater(count(),before)
                os.write(master,b'xquit\ry\r') # x dismisses help and must be consumed
                p.wait(timeout=3);read_until(b'HARNESS_STOP requested')
                self.assertEqual(p.returncode,0)
                self.assertEqual(termios.tcgetattr(slave),original)
            finally:
                if p.poll() is None:p.kill();p.wait()
                os.close(master);os.close(slave)
