"""Application policy; discovery, inheritance and controls remain shared."""
import math
import os
import re
from pathlib import Path
import subprocess
from camera_shared import camera_common as common
from camera_shared.backends.usb import camera_usb as usb
from camera_shared.backends.usb.camera_capture_usb import control_names
from capture_common.values import number

from . import __version__

# FFmpeg's documented V4L2 raw pixel format / compressed codec names.
INPUT_FORMATS = {'MJPG': 'mjpeg', 'YUYV': 'yuyv422', 'UYVY': 'uyvy422', 'NV12': 'nv12', 'RGB3': 'rgb24', 'BGR3': 'bgr24',
                 'GREY': 'gray', 'Y16 ': 'gray16le'}


def select_camera(cameras, *, device=None, key=None, serial=None, interactive=False, read=input, write=print):
    candidates = [c for c in cameras if (not device or os.path.realpath(c['device']) == os.path.realpath(device)
                  or c.get('by_id') == device) and (not key or c['key'].lower() == key.lower())
                  and (not serial or c.get('serial') == serial)]
    if not candidates:
        raise ValueError('No matching USB capture camera detected')
    if len(candidates) == 1 and not interactive:
        return candidates[0]
    from capture_common.prompts import Prompts, choose_index
    if not interactive:
        raise ValueError('Several cameras match; use --device, --camera-key, --serial or -i')
    ui = Prompts({}, read=read, write=write)
    labels = [f"{c['key']}  {c['name']}  serial {c.get('serial') or '-'}" for c in candidates]
    return candidates[choose_index(ui, 'Camera', labels)]


def load_settings(camera, args, *, cwd=None):
    from camera_shared.config_discovery import camera_tree
    tree, records, origins = camera_tree(start=cwd, explicit=args.config)
    sources = [Path(r['path']) for r in records]
    args.config_provenance = getattr(args,'config_provenance',{})
    args.config_provenance.setdefault('files',[]).extend(records)
    args.config_provenance.setdefault('fields',{}).update(origins)
    settings = common.deep_merge(tree['defaults'], tree['cameras'].get(camera['key'], {}))
    settings = common.deep_merge(settings,getattr(args,'_video_camera_settings',{}))
    # Still-image geometry/transforms/ROI are deliberately outside this milestone.
    settings.setdefault('name', camera['name'])
    exp = settings.setdefault('exposure', {})
    if args.exposure is not None:
        exp.update(auto=False, exposure_ms=number(args.exposure, 'Exposure (ms)', positive=True))
    elif args.auto_exposure:
        exp['auto'] = True
    if args.gain is not None:
        exp['gain'] = args.gain
    wb = settings.setdefault('white_balance', {})
    if args.ct is not None:
        wb.clear()
        wb.update(auto=False, manual_mode='ct', ct_k=args.ct)
    elif args.auto_wb:
        wb.clear()
        wb['auto'] = True
    res = settings.setdefault('resolution', {})
    stream = settings.setdefault('stream', {})
    for name in ('width', 'height'):
        value = getattr(args, name)
        if value is not None:
            res[name] = number(value, name, positive=True, integer=True)
    if args.fourcc is not None:
        stream['fourcc'] = args.fourcc
    if args.fps is not None:
        stream['fps'] = number(args.fps, 'FPS', positive=True)
    return settings, sources


def select_mode(modes, settings, *, interactive=False, read=input, write=print):
    # Enumerate every discrete FPS; retain unknown formats in the menu, failing
    # explicitly on recording rather than quietly substituting another format.
    choices = [(m['width'], m['height'], m['pixel_format'], number(float(f), 'FPS', positive=True))
               for m in modes for f in m.get('fps', [])]
    if not choices:
        raise ValueError('Camera advertises no discrete capture modes')
    res, stream = settings.get('resolution', {}), settings.get('stream', {})
    requested = (res.get('width'), res.get('height'), stream.get('fourcc'), stream.get('fps'))
    complete = all(v is not None for v in requested)
    matches = [i for i, m in enumerate(choices) if all(v is None or
               (math.isclose(v, m[j], rel_tol=1e-6) if j == 3 else v == m[j])
               for j, v in enumerate(requested))]
    if not matches and not interactive:
        raise ValueError('Requested resolution/pixel format/FPS is not advertised; use -i to select a mode')
    if not interactive and not complete:
        raise ValueError('Capture mode is incomplete; supply --width --height --fourcc --fps or use -i')
    default = matches[0] if matches else 0
    if interactive:
        from capture_common.prompts import Prompts, choose_index
        labels = [f'{w} x {h}, {fmt}, {fps:g} fps' for w, h, fmt, fps in choices]
        default = choose_index(Prompts({}, read=read, write=write), 'Mode', labels, default)
    chosen = choices[default]
    if chosen[2] not in INPUT_FORMATS:
        raise ValueError(f'FFmpeg input mapping for {chosen[2]!r} is not supported in v{__version__}')
    settings['resolution'] = dict(zip(('width', 'height'), chosen[:2]))
    settings['stream'] = {'fourcc': chosen[2], 'fps': chosen[3]}
    return chosen


def strict_exposure(settings, pairs, names, fps):
    if settings.get('exposure', {}).get('auto') is not False:
        return
    requested = number(settings['exposure']['exposure_ms'], 'Exposure (ms)', positive=True)
    raw = dict(pairs).get(names['exposure'])
    if raw is None:
        raise ValueError('Manual exposure requires a verified V4L2 exposure setting')
    limit = 1000 / fps
    for label, value in [('Requested exposure', requested), ('Applied exposure setting', raw / 10)]:
        if value > limit and not math.isclose(value, limit, rel_tol=1e-12):
            raise ValueError(f'{label} {value:g} ms exceeds frame period {limit:g} ms at {fps:g} fps')


def prepare_controls(adapter, settings, fps):
    # Shared adapter selects the LifeCam mapping. Validate both user intention
    # and native mapped setting BEFORE the first write; no FPS fallback here.
    pairs = adapter.prepare(settings)
    names = control_names(usb.get_controls(adapter.camera))
    strict_exposure(settings, pairs, names, fps)
    return pairs


def verify_live(camera, mode, pairs):
    result = subprocess.run(['v4l2-ctl', '-d', camera['device'], '--get-fmt-video', '--get-parm'],
                            capture_output=True, text=True, timeout=4, check=True)
    text = result.stdout
    size = re.search(r'Width/Height\s*:\s*(\d+)\s*/\s*(\d+)', text)
    fmt = re.search(r"Pixel Format\s*:\s*'(.{4})'", text)
    rate = re.search(r'Frames per second\s*:\s*([\d.]+)', text)
    if not size or not fmt or not rate:
        raise RuntimeError('Cannot verify negotiated V4L2 capture mode')
    actual = (int(size[1]), int(size[2]), fmt[1], float(rate[1]))
    if actual[:3] != mode[:3] or not math.isclose(actual[3], mode[3], rel_tol=1e-4):
        raise RuntimeError(f'V4L2 changed the requested capture mode: {actual}')
    controls = usb.get_controls(camera)
    for name, value in pairs:
        if controls.get(name, {}).get('value') != value:
            raise RuntimeError(f'Control changed when stream opened: {name} (expected {value})')
    return {'resolution': {'width': actual[0], 'height': actual[1]},
            'stream': {'fourcc': actual[2], 'fps': actual[3]},
            'controls': {n: c.get('value') for n, c in controls.items()}}
