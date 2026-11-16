"""Software ROI/zoom only: this module never writes sensor ScalerCrop."""
from copy import deepcopy
import json
import math
from pathlib import Path
import cv2
from preview_deps import roi, transform_image, fit_image

ROI_MODES = ((320,240), (640,480), (800,600), (1024,768), (1280,1024), (1920,1080), None)
ZOOMS = (1,2,4,6,8)


def rectangle(value):
    if hasattr(value, 'x'):
        value = (value.x, value.y, value.width, value.height)
    if not isinstance(value, (tuple,list)) or len(value) != 4:
        raise ValueError('missing/invalid ScalerCrop rectangle')
    if any(isinstance(v, bool) or not isinstance(v, (int,float)) or not math.isfinite(v) for v in value):
        raise ValueError('non-finite ScalerCrop rectangle')
    if min(value[:2]) < 0 or min(value[2:]) <= 0:
        raise ValueError('invalid ScalerCrop bounds')
    return tuple(value)


def main_crop(metadata):
    """New Pi 5 pipelines may report per-stream crops; main is stream zero."""
    crops = metadata.get('ScalerCrops')
    if crops is not None:
        if not isinstance(crops,(tuple,list)) or not crops:
            raise ValueError('invalid per-stream ScalerCrops metadata')
        return rectangle(crops[0])
    return rectangle(metadata.get('ScalerCrop'))


def roi_source(args, settings, camera=None):
    """USB priority: disable > explicit file > embedded config > discovered JSON > centered."""
    if args.fov or (settings.get('use_roi') is False and args.roi is None):
        return None, None, None, ['ROI disabled']
    path = None
    data = settings.get('roi')
    if args.roi is not None or data is None:
        path = roi.find_roi_file(args.roi)
        data = roi.load_roi(path) if path else None
    warnings = []
    if data is not None:
        roi.validate_roi(data)
        if args.mode is not None or args.roi_width is not None:
            warnings.append('ROI JSON takes priority; centered ROI options ignored')
        reference = None
        if path:
            sidecar = path.parent/'roi-camera-metadata.json'
            if sidecar.exists():
                metadata = json.loads(sidecar.read_text())
                if metadata.get('image') != data['image']:
                    raise ValueError('ROI sidecar reference image does not match ROI JSON')
                capture = metadata.get('capture') or {}
                source_id = (capture.get('camera') or {}).get('id')
                if camera is not None and source_id is not None and camera.get('id') is not None and source_id != camera['id']:
                    raise ValueError('ROI sidecar belongs to a different camera Id; sensor coordinates are not interchangeable')
                reference = main_crop(capture.get('frame_metadata', {}))
        if reference is None:
            warnings.append('ROI reference ScalerCrop is unknown: same full-FOV reference assumed; cropped sensor modes require ROI Camera sidecar')
        return data, reference, None, warnings
    if args.mode is not None and not 0 <= args.mode < len(ROI_MODES):
        raise ValueError('ROI mode must be 0..6')
    if (args.roi_width is None) != (args.roi_height is None):
        raise ValueError('--roi-width and --roi-height must be paired')
    centered = (args.roi_width, args.roi_height) if args.roi_width is not None else (ROI_MODES[args.mode] if args.mode is not None else None)
    return None, None, centered, warnings


def map_roi(data, size, current_crop, reference_crop=None, full_crop=None):
    """Map reference pixels through sensor coordinates, then into preview pixels.

    Without sidecar, use the existing same-aspect full-FOV convention and
    reject changed sensor crops rather than silently relocating the ROI.
    """
    width, height = size
    current = rectangle(current_crop)
    if reference_crop is None:
        if full_crop is None or any(abs(a-b) > 1 for a,b in zip(current, rectangle(full_crop))):
            raise ValueError('ROI reference ScalerCrop unknown and current FOV is cropped; use matching ROI Camera metadata or --fov')
        resolved = roi.resolve_roi(data, width, height)
        a = resolved['roi']['absolute']
        return tuple(a[k] for k in ('x0','y0','width','height'))
    ref = rectangle(reference_crop)
    relative = data['roi']['relative']
    sx = ref[0] + relative['x0']*ref[2]
    sy = ref[1] + relative['y0']*ref[3]
    sw, sh = relative['width']*ref[2], relative['height']*ref[3]
    if sx < current[0]-1e-6 or sy < current[1]-1e-6 or sx+sw > current[0]+current[2]+1e-6 or sy+sh > current[1]+current[3]+1e-6:
        raise ValueError('reference ROI is outside current sensor ScalerCrop; not shifted/clipped')
    half = lambda v: int(math.floor(v+.5))
    x, y = half((sx-current[0])*width/current[2]), half((sy-current[1])*height/current[3])
    w, h = max(1,half(sw*width/current[2])), max(1,half(sh*height/current[3]))
    mapped = roi.create_roi(width,height,x,y,w,h,adjustment='grow')
    a = mapped['roi']['absolute']
    return tuple(a[k] for k in ('x0','y0','width','height'))


def centered_bounds(size, requested):
    w,h = size
    if requested is None:
        return (0,0,w,h)
    rw,rh = requested
    if min(rw,rh) <= 0 or rw>w or rh>h:
        raise ValueError('centered ROI does not fit preview resolution')
    return ((w-rw)//2, (h-rh)//2, rw,rh)


def zoom_viewport(width, height, zoom, center):
    # USB v0.11's pointer-centered, display-coordinate zoom.
    cw,ch = max(1,round(width/zoom)),max(1,round(height/zoom))
    return (max(0,min(width-cw,round(center[0]*(width-1)-cw/2))),
            max(0,min(height-ch,round(center[1]*(height-1)-ch/2))),cw,ch)


class View:
    def __init__(self, rotate=0, grayscale=False, inverse=False):
        self.rotate, self.grayscale, self.inverse = rotate, grayscale, inverse
        self.roi_view = True
        self.zoom_index = 0
        self.center = (.5,.5)
        self.frozen = None
        self.text = True

    def toggle_freeze(self, packet):
        self.frozen = None if self.frozen is not None else dict(packet, frame=packet['frame'].copy(), metadata=deepcopy(packet['metadata']))

    def zoom(self, pointer, size):
        if pointer is not None:
            w,h = size
            x,y,cw,ch = zoom_viewport(w,h,ZOOMS[self.zoom_index],self.center)
            px,py = min(max(pointer[0],0),w-1),min(max(pointer[1],0),h-1)
            self.center = ((x+px*cw/w)/max(1,w-1),(y+py*ch/h)/max(1,h-1))
        self.zoom_index = (self.zoom_index+1)%len(ZOOMS)

    def render(self, packet, bounds, canvas_size, geometry=None):
        frame = packet['frame']
        x,y,w,h = bounds
        if self.roi_view:
            image = frame[y:y+h,x:x+w].copy()
        else:
            image = frame.copy()
            if bounds != (0,0,frame.shape[1],frame.shape[0]):
                cv2.rectangle(image,(x,y),(x+w-1,y+h-1),(0,255,0),1)
        image = transform_image(image, dict(rotate=self.rotate, grayscale=self.grayscale, inverse=self.inverse), geometry)
        canvas = fit_image(image,*canvas_size)
        left,top,cw,ch = zoom_viewport(*canvas_size,ZOOMS[self.zoom_index],self.center)
        if ZOOMS[self.zoom_index] > 1:
            canvas = cv2.resize(canvas[top:top+ch,left:left+cw],canvas_size,interpolation=cv2.INTER_LINEAR)
        return canvas
