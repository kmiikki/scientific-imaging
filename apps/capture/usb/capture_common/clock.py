"""Clock boundary for capture applications; never used by simulation."""
from dataclasses import dataclass
from datetime import datetime
import time


def get_sec_fractions(resolution=5):
    # Same implementation as dps_bus_logger; do not replace with a timer sleep.
    return round(datetime.now().timestamp() % 1,resolution)


def initial_sync(get_sec_fractions):
    """Keep the established initial alignment loop. Called once by a real runner.

    The fraction reader remains injected; the common get_sec_fractions helper
    retains the original implementation without another alignment algorithm.
    """
    while get_sec_fractions(4) != 0:
        pass


@dataclass(frozen=True)
class Stamp:
    timestamp: float
    ts_iso: str
    elapsed_s: float


class SessionClock:
    def __init__(self, *, counter=time.perf_counter, wall=time.time):
        self.counter, self.wall = counter, wall
        self.origin = counter()

    def now(self):
        return self.counter() - self.origin

    def sample(self):
        epoch = self.wall()
        elapsed = self.now()
        return Stamp(epoch, datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="microseconds"), elapsed)


class CycleTiming:
    """Create immediately before acquisition, then mark main-image completion.

    End-of-cycle time is separate and includes pair/readback/log/terminal work.
    """
    def __init__(self, clock):
        self.clock = clock
        self.start = clock.sample()
        self.latency_s = None

    def image_saved(self):
        if self.latency_s is not None:
            raise RuntimeError("Main-image completion already recorded")
        self.latency_s = self.clock.now() - self.start.elapsed_s
        return self.latency_s

    def cycle_end(self):
        return self.clock.now()
