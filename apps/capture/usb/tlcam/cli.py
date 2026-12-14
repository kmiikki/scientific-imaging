"""English CLI for real USB capture, read-only checks and deterministic simulation."""
import argparse
import traceback
from pathlib import Path
import json
import sys
from tlcam import __version__
from tlcam.config import resolve, read_json, camera_complete, preflight_output
from camera_shared.terminal_output import add_output_arguments, resolve_output_level
from capture_common.values import ConfigError, human_time, nominal_time, number, seconds


def parser():
    p = argparse.ArgumentParser(description="USB timelapse capture, configuration checking and scheduling simulation", allow_abbrev=False)
    add_output_arguments(p)
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("-t", "--tlconfig", type=Path,help="tlcam.json app/preview overlay after GP/P/WD")
    p.add_argument("-c", "--camera", type=Path, help="Camera configuration FILE (not VID:PID)")
    p.add_argument("-s", "--schedule", type=Path)
    p.add_argument("-i", "--interactive", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("-a", "--auto-start", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("-I", "--interval", type=float)
    p.add_argument("-d", "--duration", type=float)
    p.add_argument("-n", "--max-frames", type=int)
    p.add_argument("-f", "--force", action="store_true")
    p.add_argument("-m", "--motion", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("-P", "--pretty", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("-p", "--preview", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--preview-width",type=int,help="display width 64..3840; source unchanged")
    p.add_argument("--preview-fps",type=float,help="display target 1..30 fps; independent of saving interval")
    p.add_argument("--preview-view",choices=("follow","fov","roi"))
    p.add_argument("-e", "--exposure", type=float, metavar="MS")
    p.add_argument("-g", "--gain", type=int)
    p.add_argument("-w", "--ct", type=int)
    p.add_argument("-R", "--rgain", type=float)
    p.add_argument("-B", "--bgain", type=float)
    p.add_argument("--auto-exposure", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--awb", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--camera-key", help="Optional VID:PID selection within the camera config")
    p.add_argument("--device", help="Persistent device selector; exact device path or persistent selector")
    p.add_argument("--resolution", metavar="WIDTHxHEIGHT")
    p.add_argument("--fourcc")
    p.add_argument("--fps", type=float)
    p.add_argument("--rotate", type=int, choices=(0,90,180,270), help="Rotate saved images and preview clockwise (degrees)")
    p.add_argument("--timing-mode", choices=("adaptive", "strict"))
    p.add_argument("--adaptive-limit", type=int)
    p.add_argument("--output-dir")
    p.add_argument("--datetime-dir", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--name")
    p.add_argument("--prefix")
    p.add_argument("--digits", type=int)
    p.add_argument("--start", type=int)
    p.add_argument("--format", choices=("jpg", "png"))
    p.add_argument("--quality", type=int)
    p.add_argument("--artist", help="optional image author, or empty to disable artist.txt")
    p.add_argument("--copyright", help="optional image copyright notice")
    p.add_argument("--legacy-copyright", action=argparse.BooleanOptionalAction, default=None,
                   help="use Artist as Copyright when no independent notice is configured")
    p.add_argument("--roi", type=Path)
    p.add_argument("--fov", action="store_true")
    p.add_argument("--motion-interval", type=float)
    p.add_argument("--motion-hold", type=float)
    p.add_argument("--motion-return", choices=("previous", "none"))
    p.add_argument("--detect-interval", type=float)
    p.add_argument("--detect-mode", choices=("motion", "change"))
    p.add_argument("--detect-channel", choices=("gray", "r", "g", "b", "rgb"))
    p.add_argument("--detect-metric", choices=("pixels", "mean"))
    p.add_argument("--detect-size", choices=("auto", "original"))
    p.add_argument("--runtime-settle", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--settle-timeout", type=float)
    p.add_argument("--settle-image", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--settle-comparisons", type=int)
    p.add_argument("--settle-threshold", type=float)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="Read-only file/configuration check; no camera and no writes")
    group.add_argument("--simulate", action="store_true", help="Run a virtual clock; simulated CSV on stdout, no images")
    p.add_argument("--show-settings", action="store_true", help="Print resolved replay JSON instead of a check summary")
    p.add_argument("--simulate-until", type=float, default=30.0)
    p.add_argument("--cycle-cost", type=float, default=0.1, help="Whole simulated cycle cost in seconds")
    p.add_argument("--scenario", type=Path, help="Simulation-only timed commands/detection results")
    return p


def overrides(args):
    result = {}
    def put(path, value):
        if value is None:
            return
        target = result
        parts = path.split(".")
        for part in parts[:-1]:
            target = target.setdefault(part, {})
        target[parts[-1]] = value
    mapping = {
        "interval":"capture.interval_s", "duration":"capture.duration_s", "max_frames":"capture.max_frames",
        "auto_start":"capture.auto_start_capture", "timing_mode":"capture.timing_mode", "adaptive_limit":"capture.adaptive_limit",
        "preview_width":"preview.width", "preview_fps":"preview.max_fps", "preview_view":"preview.view",
        "pretty":"terminal.pretty", "preview":"preview.enabled", "output_dir":"output.base_dir", "datetime_dir":"output.datetime_dir",
        "name":"output.name", "prefix":"output.prefix", "digits":"output.digits", "start":"output.first_number",
        "format":"output.format", "quality":"output.jpeg_quality", "artist":"output.artist", "copyright":"output.copyright", "legacy_copyright":"output.legacy_copyright",
        "camera_key":"camera.selector.key", "device":"camera.selector.device",
        "exposure":"camera.settings.exposure.exposure_ms", "gain":"camera.settings.exposure.gain",
        "auto_exposure":"camera.settings.exposure.auto", "ct":"camera.settings.white_balance.ct_k",
        "rgain":"camera.settings.white_balance.rgain", "bgain":"camera.settings.white_balance.bgain",
        "awb":"camera.settings.white_balance.auto", "fourcc":"camera.settings.stream.fourcc", "fps":"camera.settings.stream.fps",
        "rotate":"camera.settings.transforms.rotate",
        "motion_interval":"detection.motion_capture.interval_s", "motion_hold":"detection.motion_capture.hold_s",
        "motion_return":"detection.motion_capture.return", "detect_interval":"detection.interval_s",
        "detect_mode":"detection.mode", "detect_channel":"detection.channel", "detect_metric":"detection.metric",
        "detect_size":"detection.size", "settle_timeout":"capture.settle.timeout_s",
        "settle_image":"capture.settle.image_check", "settle_comparisons":"capture.settle.comparisons",
        "settle_threshold":"capture.settle.threshold", "runtime_settle":"capture.runtime_settle",
    }
    from camera_shared.preview_controls import rate
    if args.preview_fps is not None:rate(args.preview_fps)
    for arg, path in mapping.items():
        put(path, getattr(args, arg))
    if args.exposure is not None and args.auto_exposure is not True:
        put("camera.settings.exposure.auto", False)
    if args.ct is not None and (args.rgain is not None or args.bgain is not None):
        raise ConfigError("CT and channel gains are alternative white-balance methods")
    if args.ct is not None or args.rgain is not None or args.bgain is not None:
        put("camera.settings.white_balance.auto", False if args.awb is None else args.awb)
        put("camera.settings.white_balance.manual_mode", "ct" if args.ct is not None else "gains")
    if args.motion is not None:
        put("detection.enabled", args.motion)
        put("detection.disabled", not args.motion)
    if args.resolution:
        try:
            w, h = map(int, args.resolution.lower().split("x"))
        except ValueError:
            raise ConfigError("Resolution must be WIDTHxHEIGHT") from None
        put("camera.settings.resolution", {"width":w, "height":h})
    if args.roi and args.fov:
        raise ConfigError("--roi and --fov are mutually exclusive")
    if args.roi:
        result["roi"] = read_json(args.roi)
    if args.fov:
        result["roi"] = None
    return result


def summary(resolved, out=sys.stdout, *, verbose=False):
    s = resolved.settings
    c, o = s["capture"], s["output"]
    count = 10**o["digits"] - o["first_number"]
    print(f"tlcam-usb.py {__version__}", file=out)
    if verbose:
        print("Config sources: " + (", ".join(map(str, resolved.sources)) or "defaults/CLI"), file=out)
        if resolved.roi_status:
            print("ROI resource: " + resolved.roi_status["status"], file=out)
        print("Resolved settings: " + json.dumps(s, default=str), file=out)
    interval_text = 'none' if c['interval_s'] is None else f"{seconds(c['interval_s']):f} s"
    print("\nTiming", file=out)
    print(f"Initial interval: {interval_text}; timing: {c['timing_mode']}", file=out)
    print("Duration: " + ("unlimited" if c["duration_s"] is None else f"{seconds(c['duration_s']):f} s ({human_time(c['duration_s'])})"), file=out)
    print("\nImage numbering", file=out)
    print(f"Image range: {o['first_number']}..{10**o['digits']-1}; capacity: {count}", file=out)
    motion = not s["detection"]["disabled"] and (s["detection"]["enabled"] or any(e["action"]=="motion" for e in (s["schedule"] or {}).get("events", [])))
    if c["interval_s"] is not None and not motion and s["schedule"] is None:
        frames = min(count, c["max_frames"]) if c["max_frames"] is not None else count
        span = (frames-1)*c["interval_s"]
        print(f"Nominal image-number limit: {seconds(span).normalize():f} s ({nominal_time(span)}); excludes overruns/pauses", file=out)
        if c['duration_s'] is not None and c['duration_s'] <= span:
            print("Nominal limiting condition: requested duration", file=out)
        else:
            reason = 'max_frames' if c['max_frames'] is not None and c['max_frames'] < count else 'number range'
            print(f"Nominal limiting condition: {reason}", file=out)
            if c['duration_s'] is not None and c['duration_s'] > span:
                print(f"Warning: {reason} can stop capture before the requested duration. Increase digits/max_frames if needed.", file=out)
    else:
        print("Nominal span: depends on schedule/motion", file=out)
    print(f"First image: {o['prefix']}{o['first_number']:0{o['digits']}d}.{o['format']}", file=out)
    print("\nOutput directory", file=out)
    print(o['base_dir'], file=out)
    print("New datetime directory: " + ("yes" if o['datetime_dir'] else "no"), file=out)
    print("\nCamera", file=out)
    cam = s['camera']
    print("Selection: " + (", ".join(f"{k}={v}" for k,v in cam['selector'].items()) or "not selected"), file=out)
    cs = cam['settings']
    r, stream = cs.get('resolution', {}), cs.get('stream', {})
    if r and stream:
        print(f"Mode: {r['width']} x {r['height']}, {stream['fourcc']}, {stream['fps']:g} fps", file=out)
    exposure = cs.get('exposure', {})
    if 'auto' in exposure:
        print('Exposure: ' + ('automatic' if exposure['auto'] else f"manual, {exposure.get('exposure_ms')} ms"), file=out)
        if not exposure['auto']:
            print('  Standard exposure control only; internal camera processing may remain automatic.',file=out)
        if 'gain' in exposure:print(f"Gain: {exposure['gain']} (native units)", file=out)
    wb = cs.get('white_balance', {})
    if 'auto' in wb:
        detail='automatic' if wb['auto'] else (
            f"manual, CT {wb['ct_k']} K" if 'ct_k' in wb else
            f"manual, R {wb.get('rgain')}, B {wb.get('bgain')}")
        print('White balance: '+detail,file=out)
    roi=s['roi']
    if roi is not None:
        rect=roi['roi']['absolute']
        print(f"ROI: {rect['width']} x {rect['height']} at ({rect['x0']}, {rect['y0']})",file=out)
    elif r:print('ROI: full frame',file=out)
    print(f"Image format: {o['format'].upper()}" +
          (f", quality {o['jpeg_quality']}" if o['format']=='jpg' else ''),file=out)
    pp=s['preview'];effective='roi' if pp['view']!='fov' and s['roi'] else 'fov'
    print(f"Preview: {'enabled' if pp['enabled'] else 'disabled'}, {pp['max_fps']:g} fps, width {pp['width'] or 'legacy 960x720 canvas'}, {pp['view']} -> {effective}; ROI {'active' if s['roi'] else 'none'}",file=out)
    print('MOTION: legacy '+('configured' if motion else 'off')+'; canonical resources loaded explicitly before program',file=out)
    print('PROGRAM: manual startup; camera-program commands available after source ready',file=out)
    if resolved.warnings or resolved.deferred:
        print("\nChecks", file=out)
    for text in resolved.warnings:
        print("Warning: " + text, file=out)
    for text in resolved.deferred:
        print("Deferred check: " + text, file=out)


def main(argv=None):
    args = resolve_output_level(parser().parse_args(argv))
    try:
        explicit = overrides(args)
        readonly = args.check or args.simulate or args.show_settings
        may_prompt = not readonly and args.interactive is not False and sys.stdin.isatty()
        r = resolve(tlconfig=args.tlconfig, camera_file=args.camera, schedule_file=args.schedule,
                    overrides=explicit, force=args.force, check_output=not may_prompt)
        if args.scenario and not args.simulate:
            raise ConfigError("--scenario requires --simulate")
        if args.show_settings and not args.simulate:
            print(json.dumps(r.document(), indent=2, ensure_ascii=False, allow_nan=False))
            return 0
        if args.check or args.simulate:
            summary(r, sys.stderr if args.simulate else sys.stdout, verbose=args.verbose)
        if args.check:
            print("\nFile checks passed. No camera was opened and no files were written.")
            return 0
        if args.simulate:
            from tlcam.simulation import run
            number(args.simulate_until, "simulate-until", positive=True)
            number(args.cycle_cost, "cycle-cost", positive=True)
            run(r.settings, until=args.simulate_until, cost=args.cycle_cost,
                scenario=read_json(args.scenario) if args.scenario else None)
            return 0
        if args.interactive is True and not sys.stdin.isatty():
            raise ConfigError('Interactive setup requires a terminal.')
        if may_prompt and (args.interactive is True or not camera_complete(r.settings)):
            from tlcam.interactive import setup
            r = setup(r, locked=explicit)
        preflight_output(r.settings['output'], force=r.force)
        from tlcam.runtime import run
        return run(r, verbose=args.verbose, debug=args.debug)
    except (EOFError, KeyboardInterrupt):
        print("\nSetup cancelled.", file=sys.stderr)
        return 130
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, ImportError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        if args.debug:
            traceback.print_exc()
        return 2
