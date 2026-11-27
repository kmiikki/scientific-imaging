"""Ownership/integrity tests for the opt-in raw-frame experiment only."""
from copy import deepcopy
import threading
import unittest
from unittest.mock import patch

import numpy as np

from vrecorder.ring_buffer_prototype import FrameRing


class RingTests(unittest.TestCase):
    def frame(self, value=1):
        return np.full((8, 12, 3), value, np.uint8)

    def test_fifo_snapshot_and_original_sensor_metadata(self):
        r = FrameRing((8, 12, 3), 3)
        m = dict(pts=9087654321, dts=9087654321, time_base=[1, 1000000000],
                 sensor_timestamp_ns=9087654321, owner_index=17, nested={'gain': 2})
        expected = deepcopy(m)
        f = self.frame(7)
        r.put(f, m)
        f.fill(99)
        m['nested']['gain'] = 42
        r.put(self.frame(8), dict(owner_index=18))
        r.close()
        with r.get() as lease:
            self.assertTrue(np.all(lease.pixels == 7))
            self.assertEqual(lease.metadata, expected)
            self.assertFalse(lease.pixels.flags.writeable)
        with r.get() as lease:
            self.assertEqual(lease.metadata['owner_index'], 18)
        self.assertIsNone(r.get())

    def test_held_slot_not_reused_and_overflow_survives_close(self):
        r = FrameRing((8, 12, 3), 1)
        r.put(self.frame(3), {})
        lease = r.get()
        with self.assertRaises(BufferError):
            r.put(self.frame(4), {})
        self.assertTrue(np.all(lease.pixels == 3))
        lease.release()
        reason = r.error
        r.close()
        r.close()
        self.assertEqual(r.error, reason)
        self.assertEqual(r.overflows, 1)
        with self.assertRaises(BufferError):
            r.get()
        with self.assertRaises(BrokenPipeError):
            r.put(self.frame(), {})

    def test_another_consumer_retains_slot_after_dispatcher_release(self):
        r = FrameRing((8, 12, 3), 2)
        r.put(self.frame(5), {})
        first = r.get()
        other = first.retain()
        original = other.pixels
        first.release()
        # Only the OTHER slot is free; exercise it multiple times.
        for value in range(6, 20):
            r.put(self.frame(value), {})
            with r.get() as new:
                self.assertFalse(np.shares_memory(original, new.pixels))
                self.assertTrue(np.all(other.pixels == 5))
        other.release()
        r.put(self.frame(20), {})
        r.put(self.frame(21), {})
        leases = [r.get(), r.get()]
        try:
            self.assertEqual(sum(np.shares_memory(original, new.pixels) for new in leases), 1)
        finally:
            for new in leases:
                new.release()

    def test_double_release_and_expired_metadata_or_retain_rejected(self):
        r = FrameRing((8, 12, 3), 1)
        r.put(self.frame(), {})
        lease = r.get()
        lease.release()
        for call in (lease.release, lease.retain, lambda: lease.pixels, lambda: lease.metadata):
            with self.assertRaises(RuntimeError):
                call()

    def test_close_drains_accepted_frames(self):
        r = FrameRing((8, 12, 3), 2)
        for i in (1, 2):
            r.put(self.frame(i), dict(index=i))
        r.close()
        for i in (1, 2):
            with r.get() as lease:
                self.assertEqual(lease.metadata['index'], i)
        self.assertIsNone(r.get())
        self.assertEqual((r.accepted, r.consumed), (2, 2))

    def test_close_wakes_waiting_reader(self):
        r = FrameRing((8, 12, 3), 1)
        got = []
        thread = threading.Thread(target=lambda: got.append(r.get(timeout=2)))
        thread.start()
        r.close()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(got, [None])

    def test_timeout_and_shape_dtype_validation(self):
        r = FrameRing((8, 12, 3), 1)
        with self.assertRaises(TimeoutError):
            r.get(timeout=.01)
        for f in (np.zeros((8, 12), np.uint8), np.zeros((8, 12, 3), np.float32)):
            with self.assertRaises(ValueError):
                r.put(f, {})
        self.assertEqual(r.accepted, 0)

    def test_budget_rejected_before_allocation(self):
        with patch('vrecorder.ring_buffer_prototype.np.empty') as allocate:
            with self.assertRaises(ValueError):
                FrameRing((3040, 4056, 3), 8, max_bytes=128 * 1024**2)
            allocate.assert_not_called()
        for shape, slots, dtype in [((0, 8), 2, np.uint8), ((8,), 0, np.uint8), ((8,), 2, object)]:
            with self.assertRaises(ValueError):
                FrameRing(shape, slots, dtype=dtype)

    def test_noncontiguous_source_copied_without_reformatting(self):
        f = np.arange(16 * 24 * 3, dtype=np.uint8).reshape(16, 24, 3)[::2, ::2]
        r = FrameRing(f.shape, 1)
        r.put(f, {})
        with r.get() as lease:
            np.testing.assert_array_equal(lease.pixels, f)
            self.assertFalse(np.shares_memory(f, lease.pixels))

    def test_close_during_copy_cannot_commit_a_late_frame(self):
        r = FrameRing((8, 12, 3), 1)
        entered, resume = threading.Event(), threading.Event()
        errors = []
        copy = np.copyto

        def paused(*args, **kwargs):
            entered.set()
            if not resume.wait(2):
                raise TimeoutError('test synchronization')
            copy(*args, **kwargs)

        def produce():
            try:
                r.put(self.frame(), {})
            except Exception as exc:
                errors.append(exc)

        with patch('vrecorder.ring_buffer_prototype.np.copyto', side_effect=paused):
            thread = threading.Thread(target=produce)
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                r.close()
            finally:
                resume.set()
                thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertIsInstance(errors[0], BrokenPipeError)
        self.assertEqual(r.accepted, 0)
        with self.assertRaises(BufferError):
            r.get()

    def test_copy_failure_releases_reservation_and_remains_failure(self):
        r = FrameRing((8, 12, 3), 1)
        with patch('vrecorder.ring_buffer_prototype.np.copyto', side_effect=MemoryError('original copy failure')):
            with self.assertRaises(MemoryError):
                r.put(self.frame(), {})
        r.close()
        with self.assertRaisesRegex(BufferError, 'original copy failure'):
            r.get()
        self.assertEqual(r.accepted, 0)

    def test_threaded_wraparound_no_torn_frames_or_order_loss(self):
        r = FrameRing((8, 12, 3), 3)
        credits = threading.Semaphore(3)
        errors, seen = [], []

        def produce():
            f = self.frame()
            try:
                for i in range(200):
                    if not credits.acquire(timeout=3):
                        raise TimeoutError('test consumer stopped')
                    f.fill(i)
                    r.put(f, dict(frame_index=i, sensor_timestamp_ns=1000000001 + i * 1234567))
                    f.fill(255)
            except Exception as exc:
                errors.append(exc)
            finally:
                r.close()

        thread = threading.Thread(target=produce)
        thread.start()
        try:
            while (lease := r.get(timeout=3)) is not None:
                with lease:
                    i = lease.metadata['frame_index']
                    self.assertTrue(np.all(lease.pixels == i))
                    self.assertEqual(lease.metadata['sensor_timestamp_ns'], 1000000001 + i * 1234567)
                    seen.append(i)
                credits.release()
        finally:
            thread.join(4)
        self.assertFalse(thread.is_alive())
        self.assertFalse(errors)
        self.assertEqual(seen, list(range(200)))


if __name__ == '__main__':
    unittest.main()
