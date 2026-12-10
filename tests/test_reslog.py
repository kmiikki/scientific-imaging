"""Focused smoke coverage for the standalone Linux monitor."""
import csv
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/reslog.py'


@unittest.skipUnless(sys.platform == 'linux', 'Linux procfs required')
class ResourceLogTests(unittest.TestCase):
    def test_records_actual_samples_and_leaves_unavailable_metrics_empty(self):
        with tempfile.TemporaryDirectory() as work:
            output = Path(work) / 'samples.csv'
            subprocess.run([sys.executable, '-B', str(SCRIPT), str(os.getpid()),
                            str(output), '--interval', '.05', '--duration', '.25',
                            '--device', 'no-such-device'], check=True, timeout=5)
            with output.open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertGreaterEqual(len(rows), 2)
            self.assertEqual(rows[0]['process_cpu_pct_one_core'], '')
            self.assertEqual(rows[0]['disk_read_bytes_total'], '')
            self.assertEqual(rows[0]['pi_throttled_hex'], '')
            self.assertTrue(rows[0]['boot_id'])
            self.assertEqual(len({row['start_ticks'] for row in rows}), 1)
            elapsed = [float(row['elapsed_s']) for row in rows]
            self.assertTrue(all(b > a for a, b in zip(elapsed, elapsed[1:])))

    def test_stops_on_target_exit_and_preserves_a_complete_csv(self):
        with tempfile.TemporaryDirectory() as work, subprocess.Popen(
                [sys.executable, '-c', 'import time; time.sleep(20)']) as target:
            output = Path(work) / 'samples.csv'
            with subprocess.Popen([sys.executable, '-B', str(SCRIPT), str(target.pid),
                                   str(output), '--interval', '.05']) as monitor:
                try:
                    deadline = time.monotonic() + 3
                    while (not output.exists() or not output.stat().st_size) and time.monotonic() < deadline:
                        time.sleep(.025)
                    target.terminate()
                    target.wait(timeout=3)
                    self.assertEqual(monitor.wait(timeout=3), 0)
                finally:
                    if target.poll() is None:
                        target.kill()
                    if monitor.poll() is None:
                        monitor.kill()
            with output.open() as stream:
                self.assertGreaterEqual(len(list(csv.DictReader(stream))), 1)
