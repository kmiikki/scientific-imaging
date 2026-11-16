"""Pure project-local config foundation; no application or camera imports.

Automatic layers are GP -> P -> WD, legacy first at each level. Explicit files
are overlays. ROI is a nearest selected resource, never a config merge.
"""
from copy import deepcopy
from dataclasses import dataclass
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path

MAX_BYTES = 1024 * 1024


from capture_common.values import ConfigError


def directories(start=None):
    wd = Path(start or Path.cwd()).expanduser().resolve()
    if not wd.is_dir():
        raise ConfigError(f'{wd}: config working directory must exist')
    result = [wd]
    for _ in range(2):
        parent = result[-1].parent
        if parent == result[-1] or parent == Path(parent.anchor) or parent == Path.home():
            break
        result.append(parent)
    return tuple(result)


def discover(name, *, start=None, legacy=None, explicit=None):
    result = []
    for directory in reversed(directories(start)):
        for filename in ((legacy, name) if legacy else (name,)):
            path = directory / filename
            if path.exists():
                if not path.is_file():
                    raise ConfigError(f'{path}: expected a config file')
                result.append(path)
    if explicit is not None:
        path = Path(explicit).expanduser()
        if not path.is_absolute():path = directories(start)[0] / path
        path = path.resolve()
        if not path.is_file():raise ConfigError(f'{path}: explicit config file not found')
        # Overlay once even when explicit names an automatically selected file.
        result = [p for p in result if p.resolve() != path] + [path]
    return result


from capture_common.files import read_json


def source(path, role):
    path = Path(path).resolve()
    return {'path':str(path), 'role':role, 'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            'legacy':path.name=='usbcam.json'}


def leaf_sources(value, origin, prefix=''):
    result = {}
    for key, item in value.items():
        path = f'{prefix}.{key}' if prefix else key
        if isinstance(item, dict) and item:result.update(leaf_sources(item, origin, path))
        else:result[path] = origin
    return result


def camera_tree(*, start=None, explicit=None, include_legacy=True, paths=None, builtins=True):
    from . import camera_common as common
    result = common.create_config('usb') if builtins else common.create_config('usb',defaults={})
    sources = []; origins = {}
    for path in (paths if paths is not None else discover('camera.json', start=start, legacy='usbcam.json' if include_legacy else None, explicit=explicit)):
        try:
            data = read_json(path)
            if not isinstance(data,dict):raise ConfigError("camera document must be an object")
            selector = data.get('selector', {}) if isinstance(data,dict) else {}
            if not isinstance(selector,dict) or set(selector)-{'key','device','by_id','serial','instance_id'}:
                raise ConfigError('selector: unsupported fields or non-object')
            if any(not isinstance(v,str) or not v.strip() for v in selector.values()):raise ConfigError('selector: values must be nonempty strings')
            clean = deepcopy(data);clean.pop('selector',None)
            # Canonical defaults can declare source resolution (legacy requires entry).
            if not isinstance(clean.get('defaults'),dict) or not isinstance(clean.get('cameras'),dict):raise ConfigError('defaults/cameras must be objects')
            resolutions=[]
            for context,block in [('defaults',clean.get('defaults',{})),*[(f'cameras.{k}',v) for k,v in clean.get('cameras',{}).items()]]:
                if isinstance(block,dict) and 'resolution' in block:
                    resolution=block.pop('resolution')
                    if not isinstance(resolution,dict) or not resolution:raise ConfigError(context+'.resolution: nonempty object required')
                    common._validate_resolution({'width':1,'height':1,**resolution},context+'.resolution')
                    resolutions.append((block,resolution))
            common.validate_config(clean,'usb')
            for block,resolution in resolutions:block['resolution']=resolution
            payload = common.settings_payload(clean)
            if 'output_dir' in payload.get('general',{}):
                payload['general']['output_dir'] = str(relative_path(payload['general']['output_dir'],path))
            result = common.deep_merge(result,payload)
            selector={k:(str(relative_path(v,path)) if k in ('device','by_id') and (v.startswith('.') or v.startswith('~')) else v) for k,v in selector.items()}
            if selector:result['selector'] = common.deep_merge(result.get('selector',{}),selector)
            record = source(path,'camera');sources.append(record);origins.update(leaf_sources(payload,record))
            origins.update(leaf_sources({'selector':selector},record))
        except (ValueError, TypeError, KeyError) as exc:raise ConfigError(f'{path}: {exc}') from exc
    return result,sources,origins


def relative_path(value, document):
    if not isinstance(value,str) or not value.strip():raise ConfigError(f'{document}: path must be nonempty string')
    p = Path(value).expanduser()
    return (Path(document).parent/p).resolve() if not p.is_absolute() else p.resolve()


@dataclass(frozen=True)
class ROISelection:
    status: str
    data: dict | None = None
    provenance: dict | None = None
    reason: str | None = None

    def summary(self):
        return {'status':self.status,'source':self.provenance,'reason':self.reason}


def compatible_roi(data, width, height):
    from .roi_common import validate_roi,create_roi
    validate_roi(data)
    for block,allowed,name in ((data,{'schema_version','name','image','roi','geometry','selection'},'$'),
        (data['image'],{'width','height'},'image'),
        (data['roi'],{'absolute','relative','relative_enabled'},'roi'),
        (data['roi']['absolute'],{'x0','y0','x1','y1','width','height'},'roi.absolute'),
        (data['roi']['relative'],{'x0','y0','width','height'},'roi.relative'),
        (data['geometry'],{'aspect_ratio','even_dimensions','arbitrary_dimensions'},'geometry')):
        if set(block)-allowed:raise ConfigError(f'{name}: unknown ROI fields {sorted(set(block)-allowed)}')
    if (width,height)==(data['image']['width'],data['image']['height']):
        exact=deepcopy(data)
        exact.setdefault('selection',{})['mapping']='absolute'
        return ROISelection('EXACT',exact)
    if data['roi'].get('relative_enabled',False) is not True:
        return ROISelection('UNAVAILABLE_INCOMPATIBLE',reason='ROI source resolution differs; relative_enabled is false')
    # Nearest integer, positive ties upwards, independently for each coordinate.
    # No grow/shrink/alignment fix. Fractions avoid repeated rounded arithmetic.
    a=data['roi']['absolute'];source=data['image']
    r={k:Fraction(a[k],source['width' if k in ('x0','width') else 'height']) for k in ('x0','y0','width','height')}
    def pixel(value,size):
        v=value*size
        return (2*v.numerator+v.denominator)//(2*v.denominator)
    x,y,w,h=(pixel(r[k],size) for k,size in (('x0',width),('y0',height),('width',width),('height',height)))
    resolved=create_roi(width,height,x,y,w,h,arbitrary_dimensions=True,adjustment='none')
    resolved['roi']['relative_enabled']=True
    resolved['selection']['mapping']='relative-explicit'
    return ROISelection('RELATIVE_RESOLVED',resolved)


def select_roi(width, height, *, start=None, explicit=None, embedded=None, required=False, video=False):
    from .roi_common import validate_roi
    provenance=None
    try:
        if explicit is not None:
            path=relative_path(str(explicit),directories(start)[0]/'cli')
        elif embedded is None:
            path=next((d/'roi.json' for d in directories(start) if (d/'roi.json').exists()),None)
        else:path=None
        if path is not None:
            data=read_json(path);provenance=source(path,'roi')
        elif embedded is not None:data=deepcopy(embedded);provenance={'role':'roi','path':'embedded'}
        else:
            result=ROISelection('NOT_FOUND',reason='No measurement ROI selected')
            if required:raise ConfigError(result.reason)
            return result
        validate_roi(data)
        result=compatible_roi(data,width,height)
        if result.data is not None and video:
            a=result.data['roi']['absolute']
            if any(a[k]%2 for k in ('x0','y0','width','height')):
                result=ROISelection('UNAVAILABLE_INCOMPATIBLE',reason='Video ROI x0/y0/width/height must be even; no adjustment')
        result=ROISelection(result.status,result.data,provenance,result.reason)
        if required and result.data is None:raise ConfigError(result.reason)
        return result
    except (ValueError,OSError,TypeError,KeyError) as exc:
        if required:raise ConfigError(f'ROI unavailable: {exc}') from exc
        return ROISelection('INVALID',provenance=provenance,reason=str(exc))
