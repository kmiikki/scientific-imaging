"""Hardware-lazy access to existing ROI camera controls and preview geometry."""
import importlib.util
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
INSTALLED_ROOT = HERE.parent if (HERE.parent/'camera_shared'/'__init__.py').is_file() else None
ROOT = INSTALLED_ROOT or HERE.parents[3]
for path in ((ROOT,) if INSTALLED_ROOT else (ROOT/'shared/usb-tools/camera_tests_10', ROOT/'apps/capture/usb')):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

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

rc = load('_campreview_roi_camera', ROOT/'roi-camera-rpi.py' if INSTALLED_ROOT else ROOT/'apps/roi/editor/roi-camera-rpi.py')
common, roi = rc.camera_common, rc.roi_common
from camera_shared.camera_preview import PreviewWindow, transform_image, fit_image
