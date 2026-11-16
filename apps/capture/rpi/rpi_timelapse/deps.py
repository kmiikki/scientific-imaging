"""Load the existing still application and shared timing from either layout."""
from pathlib import Path
import importlib.util
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent if (HERE.parent / "camera_shared/__init__.py").is_file() else HERE.parents[3]
USB = ROOT if ROOT == HERE.parent else ROOT / "apps/capture/usb"
for directory in (USB,):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

still_path = ROOT / "camera-rpi.py" if ROOT == HERE.parent else ROOT / "apps/capture/rpi/camera-rpi.py"
spec = importlib.util.spec_from_file_location("_rpi_timelapse_still", still_path)
still = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = still
spec.loader.exec_module(still)

from tlcam.scheduler import Scheduler
from tlcam.capture_timing import CaptureWindow, estimate_capture_budget
from capture_common.clock import SessionClock, CycleTiming, initial_sync, get_sec_fractions
from camera_shared.camera_preview import PreviewWindow
from camera_shared.iso import iso_to_analogue_gain
