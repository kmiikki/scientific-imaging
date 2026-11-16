"""Small camera-free Full CSI regressions. Codec cases run with Pi's /opt/rpi.

No physical camera is opened; only synthetic pixels reach the real FIFO/FFV1/
remux/CRC/publication chain. The same pure cases run on the development host without PyAV.
"""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/'apps/capture/rpi'), str(ROOT/'apps/capture/usb')]
import numpy as np
from rpi_vrecorder_full.recording import CaptureSession, FrameWorker, pack_frame
from rpi_vrecorder_full.crc import crc32, inspect_packet

HAS_AV = importlib.util.find_spec('av') is not None


class PureTests(unittest.TestCase):
    def test_crc_and_footer_detect_damage(self):
        # Independently compute non-reflected CRC32, init=0, as native helper.
        def reference(data):
            value = 0
            for byte in data:
                value ^= byte << 24
                for _ in range(8):
                    value = ((value << 1) ^ (0x04c11db7 if value & 0x80000000 else 0)) & 0xffffffff
            return value
        body = b'original FFV1 slice payload'
        footer = len(body).to_bytes(3, 'big') + b'\0'
        part = body+footer
        self.assertEqual(crc32(part), reference(part))
        valid = part+reference(part).to_bytes(4, 'big')
        self.assertEqual(inspect_packet(valid), (1, [], 0))
        damaged = b'X'+valid[1:]
        self.assertEqual(len(inspect_packet(damaged)[1]), 1)
        self.assertEqual(inspect_packet(b'bad')[2], 1)

    def test_frame_owns_pixels_and_exact_metadata(self):
        pixels = np.full((12, 16, 3), 19, np.uint8)
        meta = dict(SensorTimestamp=1234567890123, ExposureTime=123)
        raw, header = pack_frame(pixels, meta, 27, 987654321, 10)
        pixels.fill(0)
        meta['SensorTimestamp'] = 0
        self.assertEqual(header[2], 1234567890123)
        self.assertIn(b'1234567890123', raw)
        self.assertTrue(raw.endswith(bytes([19])*(12*16*3)))


@unittest.skipUnless(HAS_AV, 'run real PyAV chain with /opt/rpi/bin/python3 on Pi')
class CodecTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir='/dev/shm' if Path('/dev/shm').exists() else '/tmp')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cap = Mock()
        self.cap.actual_configuration = {'main': {'size': (16, 12), 'format': 'RGB888'}}
        self.cap.requested_controls.return_value = {}
        self.s = CaptureSession(self.cap, {'name': 'synthetic'}, {}, (16, 12), 10, self.root/'session')
        self.s.gate.readiness = None
        self.s.gate.source_alive = lambda: not self.s.error
        self.addCleanup(self.s.close)

    def feed(self, count=12, *, repeated=False):
        for i in range(count):
            stamp = 1234567890123 + (0 if repeated else i*100123456)
            raw, frame = pack_frame(np.full((12, 16, 3), i, np.uint8),
                                    dict(SensorTimestamp=stamp), i, time.monotonic_ns(), 10)
            self.s.gate.packet(raw, frame)

    def failed(self, reason):
        self.s.close()
        self.s.close()
        self.assertFalse((self.s.output/'record.mkv').exists())
        result = json.loads((self.s.output/'record.json').read_text())
        self.assertEqual(result['session_status'], 'failed')
        self.assertFalse(result['integrity']['publication_performed'])
        self.assertIn(reason, result['error'])
        self.cap.release.assert_called_once()

    def test_normal_real_ffv1_sensor_pts_and_decoded_order(self):
        self.s.start('record')
        self.feed()
        result = self.s.stop()
        self.assertEqual(result['session_status'], 'completed', result)
        self.assertEqual(result['accepted_packets'], 12)
        self.assertEqual(result['rpi_capture']['received_frames'], 12)
        self.assertEqual(result['rpi_capture']['encoded_packets'], 12)
        self.assertAlmostEqual(result['rpi_capture']['measured_sensor_fps'], 1e9/100123456)
        import av
        with av.open(str(self.s.output/'record.mkv')) as movie:
            frames = list(movie.decode(video=0))
        self.assertEqual(len(frames), 12)
        for i, frame in enumerate(frames):
            self.assertTrue(np.all(frame.to_ndarray(format='bgr24') == i))
        records = [json.loads(row) for row in (self.s.output/'.record.sensor.jsonl').read_text().splitlines()]
        self.assertEqual([r['owner_index'] for r in records], list(range(12)))
        self.assertEqual(records[-1]['metadata']['SensorTimestamp'], 1234567890123+11*100123456)

    def test_reader_failure_after_twelve_never_publishes(self):
        self.s.start('record')
        self.feed()
        self.s.fail(RuntimeError('reader failed after 12'))
        self.failed('reader failed after 12')

    def test_reader_failure_before_first_never_publishes(self):
        self.s.start('record')
        self.s.fail(RuntimeError('reader before first'))
        self.failed('reader before first')

    def test_metadata_timestamp_failure(self):
        self.s.start('record')
        self.feed(3, repeated=True)
        worker = self.s.gate.worker
        deadline = time.monotonic()+3
        while not worker.error and time.monotonic() < deadline:
            time.sleep(.01)
        self.s.gate.check()
        self.failed('SensorTimestamp')

    def test_fifo_overflow_is_visible_and_not_success(self):
        self.s.queue_packets = 1
        ready = threading.Event()
        encode = FrameWorker._encode
        def delayed(worker):
            ready.wait(3)
            encode(worker)
        with patch.object(FrameWorker, '_encode', delayed):
            self.s.start('record')
            try:
                self.feed(2)
            finally:
                ready.set()
            self.failed('capacity exceeded')

    def test_finalization_failure_preserves_partial_data(self):
        self.s.start('record')
        self.feed()
        with patch('vrecorder.session.validate_candidate', side_effect=RuntimeError('finalization failed')):
            self.s.stop()
        self.failed('finalization failed')
        self.assertTrue((self.s.output/'record.live.mkv').exists())
        self.assertTrue((self.s.output/'.record.sensor.jsonl').exists())

    def test_encoder_write_failure(self):
        with patch('av.open', side_effect=OSError('encoder/write failed')):
            self.s.start('record')
            self.feed(1)
            worker = self.s.gate.worker
            deadline = time.monotonic()+3
            while not worker.error and time.monotonic() < deadline:
                time.sleep(.01)
            self.s.gate.check()
            self.failed('encoder/write failed')


if __name__ == '__main__':
    unittest.main()
