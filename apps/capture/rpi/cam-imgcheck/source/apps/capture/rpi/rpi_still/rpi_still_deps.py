"""Hardware-lazy still-camera dependencies from this file's install layout."""
from pathlib import Path
import importlib.util
import sys

HERE = Path(__file__).resolve().parent
INSTALLED_ROOT = HERE.parent if (HERE.parent/'camera_shared'/'__init__.py').is_file() else None
ROOT = INSTALLED_ROOT or HERE.parents[3]
USB = ROOT if INSTALLED_ROOT else ROOT/'apps/capture/usb'
SHARED = ROOT/'rpi_preview' if INSTALLED_ROOT else ROOT/'shared/usb-tools/camera_tests_10'
for directory in (SHARED, USB):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))


def load(name, path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


roi_camera = load('_still_rpi_roi_camera', ROOT/'roi-camera-rpi.py' if INSTALLED_ROOT else ROOT/'apps/roi/editor/roi-camera-rpi.py')
common = roi_camera.camera_common
roi = roi_camera.roi_common
defaults = load('_still_rpi_defaults', HERE/'camera_defaults.py' if INSTALLED_ROOT else SHARED/'camera_defaults.py')
from camera_shared.camera_preview import PreviewWindow, crop_image, transform_image
from camera_shared.camera_session import encode_image, image_name, existing_numbers
from capture_common.logfile import Reporter
