"""Resolve immutable start settings without camera access or filesystem writes."""
from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from capture_common.values import ConfigError, number
from camera_shared import camera_common as camera
from camera_shared.roi_common import load_roi, validate_roi
from camera_shared.roi import bounds
from tlcam import schedule
from camera_shared.config_discovery import (read_json, discover, camera_tree, source, select_roi)


DEFAULTS = {
    "camera": {"selector": {}, "settings": {}}, "roi": None,
    "capture": {"interval_s": 2.0, "timing_mode": "adaptive", "adaptive_limit": 3,
                "duration_s": None, "max_frames": None, "camera_failure_limit": 3,
                "auto_start_capture": False, "runtime_settle": True,
                "settle": {"timeout_s": 8.0, "image_check": True, "comparisons": 3, "threshold": 1.0}},
    "detection": {"enabled": False, "disabled": False, "mode": "motion", "channel": "gray",
                  "metric": "pixels", "interval_s": 1.0, "size": "auto",
                  "pixels": {"threshold": 10, "area_percent": 1.0,
                             "denoise": {"method": "median", "kernel_size": 3}},
                  "mean": {"threshold": 10.0, "direction": "either"},
                  "motion_capture": {"interval_s": None, "hold_s": 0.0, "return": None}},
    "output": {"base_dir": ".", "datetime_dir": True, "name": "", "prefix": "",
               "digits": 4, "first_number": 1, "format": "jpg", "jpeg_quality": 90, "artist": "", "copyright": None, "legacy_copyright": False},
    "preview": {"enabled": True, "max_fps": 2.0, "width": None, "view": "follow"}, "schedule": None,
    "terminal": {"pretty": False},
    "integration": {"enabled": False, "backend": "none"},
}


def merge(base, override):
    # Camera-common merge also implements CT/gains exclusivity and atomic ROI.
    return camera.deep_merge(base, override)




def inherited(cwd, name):
    return discover(name, start=cwd)


def absolute(value, parent):
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("Path must be a non-empty string")
    p = Path(value).expanduser()
    return (parent / p).resolve() if not p.is_absolute() else p.resolve()


def check_keys(value, template, path="settings"):
    if not isinstance(value, dict):
        raise ConfigError(f"{path} must be an object")
    unknown = set(value) - set(template)
    if unknown:
        raise ConfigError(f"Unknown {path} fields: {', '.join(sorted(unknown))}")
    for key, child in value.items():
        if path == "settings" and key in ("camera", "roi", "schedule"):
            if key == "camera":
                if not isinstance(child, dict) or set(child) - {"selector", "settings"}:
                    raise ConfigError("camera must contain selector/settings objects")
                if any(not isinstance(v, dict) for v in child.values()):
                    raise ConfigError("camera.selector and camera.settings must be objects")
            elif child is not None and not isinstance(child, (dict, str)):
                raise ConfigError(f"{key} must be null, an object or a source path")
            continue
        if isinstance(template[key], dict):
            check_keys(child, template[key], f"{path}.{key}")


def document_settings(path, resources=None):
    doc = read_json(path)
    if not isinstance(doc, dict) or set(doc) - {"schema_version", "program", "settings", "history", "session"}:
        raise ConfigError("Invalid tlcam document fields")
    if doc.get("schema_version") != "1.0" or doc.get("program") != "tlcam-usb.py":
        raise ConfigError("Expected schema_version 1.0 and program tlcam-usb.py")
    s = deepcopy(doc.get("settings"))
    if not isinstance(s,dict):raise ConfigError(f"{path}: settings must be an object")
    if "fps" in s.get("preview",{}):
        if "max_fps" in s["preview"]:raise ConfigError(f"{path}: preview.fps and max_fps are alternatives")
        from camera_shared.preview_controls import rate
        rate(s["preview"]["fps"])
        s["preview"]["max_fps"]=s["preview"].pop("fps")
    check_keys(s, DEFAULTS)
    if "base_dir" in s.get("output", {}):
        s["output"]["base_dir"] = str(absolute(s["output"]["base_dir"], path.parent))
    if isinstance(s.get("roi"), str):
        roi_path=absolute(s["roi"], path.parent)
        s["roi"] = read_json(roi_path)
        validate_roi(s["roi"])
        if resources is not None:resources.append(str(roi_path))
    if isinstance(s.get("schedule"), str):
        s["schedule"] = schedule.load_csv(absolute(s["schedule"], path.parent))
    selector = s.get("camera", {}).get("selector", {}) if isinstance(s.get("camera"), dict) else {}
    for key in ("by_id", "device"):
        v = selector.get(key)
        if isinstance(v, str) and (v.startswith(".") or v.startswith("~")):
            selector[key] = str(absolute(v, path.parent))
    return s


def import_camera(paths, key=None):
    tree = camera.create_config("usb", defaults={})
    preview, output = {}, {}
    tree, _, _ = camera_tree(paths=paths,builtins=False)
    key = key or tree.get("selector",{}).get("key")
    keys = list(tree["cameras"])
    if key is None and len(keys) == 1:
        key = keys[0]
    if key is None and len(keys) > 1:
        raise ConfigError("Several camera models configured; supply camera.selector.key or --camera-key")
    settings = merge(tree["defaults"], tree["cameras"].get(key, {}))
    for old, new in (("format", "format"), ("quality", "jpeg_quality")):
        if old in settings.get("image", {}):
            output[new] = settings["image"][old]
    settings.pop("image", None)
    selection=deepcopy(tree.get("selector",{}))
    if key:selection["key"]=key
    result = {"camera": {"selector": selection, "settings": settings}}
    if settings.get("use_roi") is False:
        result["roi"] = None
    elif "roi" in settings:
        result["roi"] = settings["roi"]
    settings.pop("roi", None)
    settings.pop("use_roi", None)
    capture = tree.get("capture", {})
    if "enabled" in capture.get("preview", {}):
        preview["enabled"] = capture["preview"]["enabled"]
    for field in ("artist", "copyright", "legacy_copyright"):
        if field in capture:
            output[field] = capture[field]
    if "output_dir" in tree["general"]:
        output["base_dir"] = tree["general"]["output_dir"]
    result.update(preview=preview, output=output)
    return result


def camera_complete(value):
    s = value.get("camera", {}).get("settings", {})
    return (all(k in s for k in ("resolution", "stream", "exposure", "white_balance"))
            and {"fourcc", "fps"} <= set(s.get("stream", {}))
            and "auto" in s.get("exposure", {}) and "auto" in s.get("white_balance", {}))


@dataclass
class Resolved:
    settings: dict
    sources: list[str]
    warnings: list[str]
    deferred: list[str]
    force: bool = False
    provenance: list | None = None
    roi_status: dict | None = None
    start_dir: str | None = None

    def document(self):
        return {"schema_version": "1.0", "program": "tlcam-usb.py", "settings": deepcopy(self.settings)}


def resolve(*, cwd=None, tlconfig=None, camera_file=None, schedule_file=None, overrides=None, force=False, check_output=True):
    cwd = Path(cwd or Path.cwd()).resolve()
    overrides = deepcopy(overrides or {})
    check_keys(overrides, DEFAULTS)
    paths = discover("tlcam.json", start=cwd, explicit=tlconfig)
    supplied = {}
    sources = []
    resource_sources = []
    for path in paths:
        try:supplied = merge(supplied, document_settings(path,resource_sources))
        except (ValueError,TypeError,KeyError) as exc:raise ConfigError(f"{path}: {exc}") from exc
        sources.append(str(path))
    selector = merge(supplied.get("camera", {}).get("selector", {}), overrides.get("camera", {}).get("selector", {}))
    baseline = {}
    if not camera_complete(supplied) or discover("camera.json", start=cwd):
        camera_paths = discover("camera.json", start=cwd, legacy="usbcam.json")
        baseline = import_camera(camera_paths, selector.get("key"))
        sources.extend(map(str, camera_paths))
    supplied = merge(baseline, supplied)
    if camera_file:
        path = absolute(str(camera_file), cwd)
        supplied = merge(supplied, import_camera([path], selector.get("key")))
        sources.append(str(path))
    supplied = merge(supplied, overrides)
    if schedule_file:
        path = absolute(str(schedule_file), cwd)
        supplied["schedule"] = schedule.load_csv(path)
        sources.append(str(path))
    # Relative CLI output path is relative to cwd, not a config source.
    if "base_dir" in overrides.get("output", {}):
        supplied["output"]["base_dir"] = str(absolute(overrides["output"]["base_dir"], cwd))
    defaults = deepcopy(DEFAULTS)
    defaults["output"]["base_dir"] = str(cwd)
    if supplied.get("schedule") is not None:
        defaults["capture"]["interval_s"] = None
    s = merge(defaults, supplied)
    from camera_shared.image_metadata import resolve_attribution
    configured_output = supplied.get("output", {})
    s["output"]["artist"], _ = resolve_attribution(configured_output.get("artist"), "", directory=cwd)
    sources.extend(resource_sources)
    roi_status = {"status":"DISABLED","source":None,"reason":None} if "roi" in supplied and s["roi"] is None else None
    resolution = s["camera"]["settings"].get("resolution")
    if resolution:
        selection = select_roi(resolution["width"], resolution["height"], start=cwd,
                               embedded=s["roi"], required=s["roi"] is not None) if s["roi"] is not None or "roi" not in supplied else None
        if selection is not None:
            s["roi"] = selection.data
            roi_status = selection.summary()
    warnings, deferred = validate(s)
    if resolution and s['preview']['view']=='roi' and s['roi'] is None:
        warnings.append('ROI unavailable; preview remains FOV');s['preview']['view']='fov'
    if resolution and s['preview']['width'] is not None:
        from camera_shared.preview_controls import dimensions
        rect=s['roi']['roi']['absolute'] if s['roi'] and s['preview']['view']!='fov' else resolution
        w,h=rect['width'],rect['height']
        rotate=s['camera']['settings'].get('transforms',{}).get('rotate',0)
        if rotate in (90,270):w,h=h,w
        dimensions(w,h,s['preview']['width'])
    if roi_status and roi_status["reason"] and roi_status["status"] != "NOT_FOUND":
        warnings.append("ROI: " + roi_status["reason"])
    if check_output:
        preflight_output(s["output"], force=force)
    if force:
        warnings.append("Force is authorized for this invocation only; existing image files may be replaced.")
    return Resolved(s, sources, warnings, deferred, force,
                    [source(path,"tlcam" if Path(path).name=="tlcam.json" else "config") for path in sources], roi_status, str(cwd))


def validate(s):
    check_keys(s, DEFAULTS)
    warnings, deferred = [], []
    def boolean(v, name):
        if type(v) is not bool:
            raise ConfigError(f"{name} must be boolean")
    def choice(v, values, name):
        if v not in values:
            raise ConfigError(f"Invalid {name}: {v!r}")
    c, d, o = s["capture"], s["detection"], s["output"]
    for key in ("interval_s", "duration_s"):
        if c[key] is not None:
            number(c[key], key, positive=True)
    for key in ("max_frames", "adaptive_limit", "camera_failure_limit"):
        if c[key] is not None or key != "max_frames":
            number(c[key], key, positive=True, integer=True)
    choice(c["timing_mode"], ("adaptive", "strict"), "timing_mode")
    boolean(c["auto_start_capture"], "auto_start_capture")
    boolean(c["runtime_settle"], "runtime_settle")
    settle = c["settle"]
    number(settle["timeout_s"], "settle.timeout_s", positive=True)
    number(settle["comparisons"], "settle.comparisons", positive=True, integer=True)
    number(settle["threshold"], "settle.threshold", maximum=255)
    boolean(settle["image_check"], "settle.image_check")
    for key in ("enabled", "disabled"):
        boolean(d[key], f"detection.{key}")
    choice(d["mode"], ("motion", "change"), "detection.mode")
    choice(d["channel"], ("gray", "r", "g", "b", "rgb"), "detection.channel")
    choice(d["metric"], ("pixels", "mean"), "detection.metric")
    choice(d["size"], ("auto", "original"), "detection.size")
    number(d["interval_s"], "detection.interval_s", positive=True)
    number(d["pixels"]["threshold"], "pixels.threshold", maximum=255, positive=True)
    number(d["pixels"]["area_percent"], "area_percent", maximum=100, positive=True)
    number(d["mean"]["threshold"], "mean.threshold", maximum=255, positive=True)
    choice(d["mean"]["direction"], ("increase", "decrease", "either"), "mean.direction")
    choice(d["pixels"]["denoise"]["method"], ("median", "off"), "denoise.method")
    k = number(d["pixels"]["denoise"]["kernel_size"], "kernel_size", minimum=3, integer=True)
    if k % 2 == 0:
        raise ConfigError("Median kernel_size must be odd")
    m = d["motion_capture"]
    number(m["hold_s"], "motion.hold_s")
    choice(m["return"], (None, "none", "previous"), "motion.return")
    if m["interval_s"] is not None:
        number(m["interval_s"], "motion.interval_s", positive=True)
    if d["enabled"] and not d["disabled"]:
        if m["interval_s"] is None:
            raise ConfigError("Full-session motion requires motion_capture.interval_s")
        if m["return"] == "previous" and c["interval_s"] is None:
            raise ConfigError("Full-session return=previous requires an initial interval")
    events = schedule.validate(s["schedule"], c["interval_s"], motion_enabled=not d["disabled"])
    known_interval=c['interval_s']
    for event in events:
        if event['action']=='interval':known_interval=event['value']
        elif event['action']=='motion' and event['return']=='previous' and known_interval is None and not d['disabled']:
            warnings.append('Scheduled return=previous has no initial/earlier CSV interval; a live interval must exist when the motion event is applied, otherwise that event is rejected.')
    if s["schedule"] is not None:
        s["schedule"]["events"] = events
    if d["disabled"] and (d["enabled"] or any(e["action"] == "motion" for e in events)):
        warnings.append("Motion explicitly disabled, including schedule motion windows.")
    boolean(o["datetime_dir"], "datetime_dir")
    number(o["digits"], "digits", minimum=1, maximum=6, integer=True)
    number(o["first_number"], "first_number", maximum=10**o["digits"]-1, integer=True)
    number(o["jpeg_quality"], "jpeg_quality", minimum=1, maximum=100, integer=True)
    choice(o["format"], ("jpg", "png"), "format")
    for key in ("name", "prefix"):
        if not isinstance(o[key], str):
            raise ConfigError(f"{key} must be a string")
        camera.validate_filename_part(o[key], key)
    if not isinstance(o["artist"], str):
        raise ConfigError("artist must be a string")
    if o["copyright"] is not None and not isinstance(o["copyright"], str):
        raise ConfigError("copyright must be a string when configured")
    boolean(o["legacy_copyright"], "legacy_copyright")
    boolean(s["preview"]["enabled"], "preview.enabled")
    boolean(s["terminal"]["pretty"], "terminal.pretty")
    number(s["preview"]["max_fps"], "preview.max_fps", positive=True)
    if s["preview"]["width"] is not None:number(s["preview"]["width"],"preview.width",minimum=64,maximum=3840,integer=True)
    choice(s["preview"]["view"],("follow","fov","roi"),"preview.view")
    boolean(s["integration"]["enabled"], "integration.enabled")
    if s["integration"]["enabled"] or s["integration"]["backend"] != "none":
        raise ConfigError("No active integration backend is installed in this build")
    cam = s["camera"]
    if not isinstance(cam, dict) or set(cam) != {"selector", "settings"}:
        raise ConfigError("camera requires selector and settings objects")
    sel = cam["selector"]
    if not isinstance(sel, dict) or set(sel) - {"key", "serial", "by_id", "device", "instance_id"}:
        raise ConfigError("Invalid camera selector")
    for key, value in sel.items():
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"camera.selector.{key} must be a nonempty string")
    key = camera.normalize_hardware_key("usb", sel.get("key", "0000:0000"))
    cs = cam["settings"]
    if not isinstance(cs, dict) or set(cs) & {"roi", "use_roi", "image"}:
        raise ConfigError("Use settings.roi and settings.output, not duplicate camera fields")
    checked_cs=deepcopy(cs)
    gain_auto=checked_cs.get('exposure',{}).pop('gain_auto',None)
    if gain_auto is not None:boolean(gain_auto,'camera.settings.exposure.gain_auto')
    tree = camera.create_config("usb", defaults={}, cameras={key: checked_cs})
    camera.validate_config(tree, "usb", resolved=False)
    if cs.get("exposure", {}).get("auto") is False and "exposure_ms" not in cs["exposure"]:
        deferred.append("Manual exposure requires exposure_ms before capture.")
    if cs.get("white_balance", {}).get("auto") is False and not ({"ct_k"} <= set(cs["white_balance"]) or {"rgain", "bgain"} <= set(cs["white_balance"])):
        deferred.append("Manual white balance requires CT or a complete channel-gain pair before capture.")
    if s["roi"] is not None:
        validate_roi(s["roi"])
        if "resolution" in cs:
            bounds(s["roi"], cs["resolution"]["width"], cs["resolution"]["height"])
    if not camera_complete(s) or not sel:
        deferred.append("Camera identity/mode/control settings are incomplete; select and resolve them before USB capture.")
    deferred.append("Camera availability, control ranges, exposure/frame-period compatibility and settle budget require hardware.")
    intervals = [c["interval_s"]] + [e["value"] for e in events if e["action"] in ("interval", "motion")]
    if d["enabled"] and not d["disabled"]:
        intervals.append(m["interval_s"])
    if any(v is not None and v < 2 for v in intervals):
        warnings.append("Interval below 2 s: check exposure and total cycle cost on the target camera.")
    exposure = cs.get("exposure", {})
    if exposure.get("auto") is False and "exposure_ms" in exposure:
        if any(v is not None and exposure["exposure_ms"] / 1000 > v for v in intervals):
            warnings.append("Requested exposure exceeds a capture interval; sustainable timing requires hardware verification.")
    return warnings, deferred


def preflight_output(o, *, force=False):
    base = Path(o["base_dir"])
    if base.exists() and not base.is_dir():
        raise ConfigError("Output base is not a directory")
    parent = base
    while not parent.exists() and parent.parent != parent:
        parent = parent.parent
    if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
        raise ConfigError("Output parent is not writable")
    if o["datetime_dir"] or not base.exists():
        return []
    pattern = re.compile(re.escape(o["prefix"]) + r"(\d+)\." + re.escape(o["format"]) + r"$", re.I)
    conflicts = [p for p in base.iterdir() if (m := pattern.fullmatch(p.name))
                 and o["first_number"] <= int(m[1]) < 10**o["digits"]]
    if conflicts and not force:
        raise ConfigError(f"Output range contains {len(conflicts)} existing image(s), e.g. {conflicts[0].name}; use a new directory or explicit -f")
    return conflicts
