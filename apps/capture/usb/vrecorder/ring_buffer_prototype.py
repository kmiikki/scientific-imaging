"""Isolated SPSC NumPy frame-slot experiment; not used by recording code.

put() snapshots a borrowed frame before returning. get() transfers a read lease;
retain() creates another lease for an asynchronous consumer. Release every lease
only AFTER that consumer has stopped accessing all its NumPy views. Python cannot
revoke an escaped ndarray: using a view after releasing its lease violates this
API. No camera requests, encoder ownership rules or publication policy change.
"""
from collections import deque
from copy import deepcopy
import operator
import threading

import numpy as np


class ReadLease:
    def __init__(self, ring, index, generation):
        self._ring, self._index, self._generation = ring, index, generation
        self._released = False
        self._view = ring._pixels[index].view()
        self._view.flags.writeable = False

    def _check(self):
        r, i = self._ring, self._index
        if self._released or r._state[i] != 'held' or r._generation[i] != self._generation:
            raise RuntimeError('expired frame lease')

    @property
    def pixels(self):
        with self._ring._cv:
            self._check()
            return self._view

    @property
    def metadata(self):
        """Owned snapshot; consumers must treat it as read-only."""
        with self._ring._cv:
            self._check()
            return self._ring._metadata[self._index]

    def retain(self):
        with self._ring._cv:
            self._check()
            lease = ReadLease(self._ring, self._index, self._generation)
            self._ring._readers[self._index] += 1
            return lease

    def release(self):
        r, i = self._ring, self._index
        with r._cv:
            self._check()
            self._released = True
            r._readers[i] -= 1
            if r._readers[i] == 0:
                r._metadata[i] = None
                r._state[i] = 'free'
                r._free.append(i)
                r._cv.notify_all()

    def __enter__(self):
        with self._ring._cv:
            self._check()
        return self

    def __exit__(self, *_):
        self.release()


class FrameRing:
    """One producer, one FIFO dispatcher, explicitly retained read leases.

    Capacity includes WRITING, READY and HELD slots. Overflow is fail-fast and
    sticky: accepted frames may drain, then get() raises the original error.
    close() never clears failure or turns overflow into a normal end of stream.
    Copying/metadata snapshotting happens outside the condition's critical section.
    """
    def __init__(self, shape, slots=8, *, dtype=np.uint8, max_bytes=256 * 1024**2):
        shape = tuple(operator.index(n) for n in shape)
        slots, max_bytes = operator.index(slots), operator.index(max_bytes)
        dtype = np.dtype(dtype)
        if not shape or any(n <= 0 for n in shape) or slots <= 0 or max_bytes <= 0 or dtype.hasobject:
            raise ValueError('positive shape/slots/byte budget and non-object dtype required')
        self.frame_bytes = dtype.itemsize
        for n in shape:
            self.frame_bytes *= n
        self.nbytes = self.frame_bytes * slots
        if self.nbytes > max_bytes:
            raise ValueError(f'slot allocation {self.nbytes} exceeds byte budget {max_bytes}')
        self._pixels = np.empty((slots, *shape), dtype=dtype)
        self.shape, self.dtype, self.slots = shape, dtype, slots
        self._free, self._ready = deque(range(slots)), deque()
        self._state = ['free'] * slots
        self._generation, self._readers = [0] * slots, [0] * slots
        self._metadata = [None] * slots
        self._cv = threading.Condition()
        self._writing = False
        self.closed, self.error = False, None
        self.accepted = self.consumed = self.overflows = self.peak_slots = 0

    def _fail(self, reason):
        self.error = self.error or reason
        self.closed = True
        self._cv.notify_all()

    def put(self, pixels, metadata):
        if not isinstance(pixels, np.ndarray) or pixels.shape != self.shape or pixels.dtype != self.dtype:
            raise ValueError('frame shape/dtype differs from preallocated slots')
        with self._cv:
            if self.closed:
                raise BrokenPipeError(self.error or 'ring closed')
            if self._writing:
                raise RuntimeError('only one concurrent producer is supported')
            if not self._free:
                self.overflows += 1
                self._fail('ring capacity exceeded; recording failed, no silent drops')
                raise BufferError(self.error)
            i = self._free.popleft()
            self._state[i] = 'writing'
            self._generation[i] += 1
            self._writing = True
            self.peak_slots = max(self.peak_slots, self.slots - len(self._free))
        try:
            snapshot = deepcopy(metadata)
            np.copyto(self._pixels[i], pixels, casting='no')
            with self._cv:
                if self.closed:
                    raise BrokenPipeError(self.error or 'ring closed during frame copy')
                self._metadata[i] = snapshot
                self._state[i] = 'ready'
                self._ready.append(i)
                self.accepted += 1
        except BaseException as exc:
            with self._cv:
                self._metadata[i] = None
                self._state[i] = 'free'
                self._free.append(i)
                self._fail(str(exc) or type(exc).__name__)
            raise
        finally:
            with self._cv:
                self._writing = False
                self._cv.notify_all()

    def get(self, timeout=None):
        with self._cv:
            if not self._cv.wait_for(lambda: self._ready or (self.closed and not self._writing), timeout):
                raise TimeoutError('waiting for a frame')
            if not self._ready:
                if self.error:
                    raise BufferError(self.error)
                return None
            i = self._ready[0]
            lease = ReadLease(self, i, self._generation[i])
            self._ready.popleft()
            self._state[i] = 'held'
            self._readers[i] = 1
            self.consumed += 1
            return lease

    def close(self):
        with self._cv:
            self.closed = True
            self._cv.notify_all()
