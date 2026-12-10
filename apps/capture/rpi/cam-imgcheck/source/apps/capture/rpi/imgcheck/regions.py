"""Session ROI resources. Coordinates always refer to the unscaled main stream."""
from copy import deepcopy
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path

from camera_shared import roi_common
from camera_shared.roi import bounds as exact_bounds


@dataclass(frozen=True)
class Region:
    source: str
    xywh: tuple
    size: tuple
    original: dict | None = None
    path: str | None = None
    sha256: str | None = None
    relative: bool = False

    def record(self):
        return asdict(self)


def manual_region(size, xywh):
    data = roi_common.create_roi(*size, *xywh, arbitrary_dimensions=True, adjustment='none')
    return Region('manual', exact_bounds(data, *size), size, original=data)


def stream_rect(xywh, main_size, stream_shape):
    """Cover the native main ROI with corresponding pixels in a shared-FOV stream."""
    x, y, w, h = xywh
    mw, mh = main_size
    sh, sw = stream_shape[:2]
    x0, y0 = x * sw // mw, y * sh // mh
    x1, y1 = ((x + w) * sw + mw - 1) // mw, ((y + h) * sh + mh - 1) // mh
    return x0, y0, x1 - x0, y1 - y0


def scaler_crop(metadata):
    crops = metadata.get('ScalerCrops')
    rect = crops[0] if crops else metadata.get('ScalerCrop')
    if rect is None:
        return None
    if hasattr(rect, 'x'):
        rect = (rect.x, rect.y, rect.width, rect.height)
    if len(rect) != 4 or min(rect[:2]) < 0 or min(rect[2:]) <= 0:
        raise ValueError('Invalid main ScalerCrop metadata')
    return tuple(map(int, rect))


class Regions:
    def __init__(self, size, *, manual=None, relative=False, start=None, file=None,
                 source=None, camera_id=None, camera_model=None, camera_crop=None):
        self.size = tuple(size)
        self.fov = Region('fov', (0, 0, *size), self.size)
        self.manual = manual_region(self.size, manual) if manual is not None else None
        self.default_manual = self.manual
        self.json = None
        path = roi_common.find_roi_file(file, start=start)
        if path:
            try:
                self.json = self._load(path.resolve(), relative, camera_id, camera_model, camera_crop)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                raise ValueError(f'{path}: {exc}') from exc
        self.active = self.manual or self.json or self.fov
        if source:
            self.select(source)
        self.initial = self.active

    def _load(self, path, relative, camera_id, camera_model, camera_crop):
        raw = path.read_bytes()
        data = json.loads(raw.decode('utf-8'))
        roi_common.validate_roi(data)
        width, height = self.size
        reference = data['image']['width'], data['image']['height']
        mapped = reference != self.size
        if mapped:
            if not relative or reference[0]*height != reference[1]*width:
                raise ValueError(f'ROI reference {reference} differs from {self.size}; '
                                 'relative mapping requires --roi-relative and equal aspect ratios')
            if data['roi'].get('relative_enabled') is False:
                raise ValueError('ROI disables relative coordinates')
            coords = data['roi']['relative']
            xywh = tuple(math.floor(coords[k]*n + .5) for k, n in
                         zip(('x0','y0','width','height'), (width,height,width,height)))
            xywh = manual_region(self.size, xywh).xywh
        else:
            xywh = exact_bounds(data, width, height)
        # The ROI editor optionally wrote a frame-specific camera/FOV sidecar.
        sidecar = path.with_name('roi-camera-metadata.json')
        if sidecar.is_file():
            meta = json.loads(sidecar.read_text(encoding='utf-8'))
            if meta['image'] != data['image']:
                raise ValueError('ROI editor sidecar reference image differs')
            capture = meta.get('capture') or {}
            identity = capture.get('camera') or {}
            source_id = identity.get('id')
            source_model = identity.get('model')
            if camera_model and source_model is not None and (
                    not isinstance(source_model, str) or source_model.casefold() != camera_model.casefold()):
                raise ValueError('ROI editor sidecar camera model differs')
            if source_id and source_id != camera_id:
                raise ValueError('ROI editor sidecar belongs to another camera')
            ref_crop = scaler_crop(capture.get('frame_metadata', {}))
            if ref_crop is not None and ref_crop != camera_crop:
                raise ValueError('ROI editor sidecar sensor crop differs from the current FOV')
        return Region('json', xywh, self.size, deepcopy(data), str(path),
                      hashlib.sha256(raw).hexdigest(), mapped)

    def select(self, name):
        region = {'fov': self.fov, 'json': self.json, 'manual': self.manual}[name]
        if region is None:
            raise ValueError(f'{name} ROI is unavailable')
        self.active = region

    def draw(self, xywh):
        self.manual = manual_region(self.size, xywh)
        self.active = self.manual

    def toggle(self):
        if self.active.source == 'json':
            self.select('manual')
        elif self.json:
            self.select('json')
        else:
            self.select('manual')

    def reset(self):
        self.manual = self.default_manual
        self.active = self.initial

    def capture_area(self, mode):
        if mode == 'roi' and self.active.source == 'fov':
            raise ValueError('ROI capture requires an active JSON or manual ROI')
        return self.fov if mode == 'fov' else self.active
