# Shared capture helpers and schedule editor

Consolidated from tlcam-usb 0.5.5 and schedule editor v1.14 (2026-10-09).
This is a source-layout change, not a new framework or video recorder.

## Layout and ownership

```text
camera_shared/
    backends/                  # USB discovery/acquisition/native controls/quirks
    camera_common.py           # camera schema, WB/ROI-aware config merging
    camera_session.py          # image encoding and legacy still output policy
    roi.py, roi_common.py
    preview.py, camera_preview.py
    controls.py, control_prompts.py
    settle.py, detection.py, interfaces.py, errors.py
capture_common/
    clock.py                   # perf_counter/session stamps, original alignment
    files.py                   # atomic bytes, JSON bytes/read, path display
    logfile.py                 # DataLog/ErrorLog/EventLog, privacy-aware Reporter
    values.py                  # scalar/time validation and compact presentation
    prompts.py                 # generic Prompts and numbered choice UI
    terminal.py                # application-independent runtime terminal engine
    integration.py             # existing NullIntegration, no new transport
    schedule/
        __init__.py
        model.py               # format, time parsing, normalization, validation
        csvio.py               # existing editor load/save + strict runtime rows
        editor.py              # existing editor engine and direct module CLI
        semantics.py           # declarative meaning; never executes capture
        terminal_ui.py         # editor ANSI/key handling on POSIX and Windows
tlcam/                         # unchanged timelapse execution and policies
vrecorder/                     # single-segment video application; shared packages unchanged
vrecorder-usb.py                # video entry point
tlcam-usb.py                    # existing application entry point
tests/
examples/schedule-editor/
```

Applications depend directly on shared packages. `capture_common` does not
import `camera_shared`, `tlcam`, `vrecorder`, OpenCV or NumPy. The editor can be
imported/launched without camera libraries. `camera_shared` may import common
helpers; the reverse dependency is not allowed. There are no new wrappers.

## Migration map

| Previous owner | New owner | Behavior |
| --- | --- | --- |
| capture_common/schedule_model.py | schedule/model.py and schedule/semantics.py | Original model/validation/interpretation; old module removed |
| schedule editor v1.14: schedule_csv.py | schedule/csvio.py | Original load/save and stable normalization |
| schedule editor v1.14: schedule_editor.py + schedule-edit.py | schedule/editor.py | Engine and CLI co-located; no launcher wrapper |
| schedule editor v1.14: terminal_ui.py | schedule/terminal_ui.py | Original cross-platform ANSI/key handling |
| tlcam/schedule.py CSV transport | schedule/csvio.py: load_runtime_rows | Same strict headers, BOM and extra-column rejection |
| tlcam/interactive.py: Prompts, choose_index | capture_common/prompts.py | Original defaults, locks, validation and choice behavior |
| tlcam/interactive.py: compact_number | capture_common/values.py | Presentation only, original value retained |
| tlcam/config.py: read_json | capture_common/files.py | Duplicate/nonfinite rejection, same ConfigError |
| camera_session.py: path_text, Reporter | files.py and logfile.py | Same relative-path privacy and buffered logging |
| tlcam/runtime.py: get_sec_fractions | capture_common/clock.py | Exact original rounding implementation |

Former application modules directly import the moved objects. Their existing
call sites keep working without duplicate implementations. External users of
the removed schedule_model import must use the new package paths.

## Deliberately retained camera helpers

Discovery, native backends, controls/readback/rollback and LifeCam quirks remain
in `camera_shared`. ROI bounds/schema, preview/crop/transforms, stabilization,
image detection and encoding remain there too. `numeric_spec` stays camera-aware
because it interprets control capabilities. Camera configuration `deep_merge`
retains WB-method exclusivity, ROI barriers and legacy rotation handling.

The broader legacy still-session helpers in camera_session are not forced into
capture_common: naming, snapshot pairs, image metadata and transaction policy
are not a generic video-session API. Only neutral reporting primitives moved.

## Deliberately retained tlcam behavior

`tlcam/scheduler.py` owns interval/adaptive grids, capture attempts, event
priorities, motion holds/return and failure accounting. `runtime.py` owns camera
budgets, startup/capture orchestration and recovery. No runtime scheduler moved.
The exact startup busy-wait and perf_counter origin remain unchanged.

`tlcam/schedule.py` still owns conversion to time_s/end_s/hold_s event objects,
tlcam validation/ordering and runtime_settle. Live command grammar, simulation,
session config/defaults, storage numbering/force and final settings also stay
in tlcam. Shared model semantics are descriptions, not an execution engine.

## Supported schedule tool

From the extracted project root, in a real terminal:

```bash
python3 -m capture_common.schedule.editor --help
python3 -m capture_common.schedule.editor schedule.csv
python3 -m capture_common.schedule.editor new.csv --kind timelapse --time-mode seconds
python3 -m capture_common.schedule.editor clock.csv --time-mode clock
python3 -m capture_common.schedule.editor video.csv --kind video --value-mode fps
python3 -m capture_common.schedule.editor period.csv --kind video --value-mode frame_ms
```

No third-party modules are required. Existing CSV kind/value/time modes are
auto-detected. Keyboard and display behavior comes from v1.14, whose editor
engine already includes v1.12 behavior; later overlap diagnostics are retained.

| Key | Action |
| --- | --- |
| Arrows / Tab | Move between rows/fields |
| Enter | Edit the selected field |
| F2 | Toggle direct numeric/time editing |
| Ctrl+N | Insert before the current row |
| Ctrl+E | Append a row and select it |
| Ctrl+D | Delete with confirmation |
| Ctrl+S | Validate and save |
| Q / Esc | Exit; repeat to discard unsaved changes |

CSV columns remain `time,action,value`, with `end,hold,return` when motion is
present. Timelapse uses interval; video uses fps or frame_ms. Motion/stop/resume
are common. Mixed interval/video or fps/frame_ms formats are rejected. Saving
stably sorts/normalizes times. Adjacent motion windows are allowed; overlap and
return=previous without a normal-setting context are diagnosed by the editor.

Editor import remains permissive to permit repair of old CSVs. Runtime import
remains strict. The editor's historical validation and tlcam runtime validation
are intentionally distinct: for example, live commands can establish a previous
interval before a tlcam motion event, while the standalone editor has no live
session context. `runtime_settle` is a tlcam extension; this consolidation does
not add it to the editor action list or video model.

Examples ship in examples/schedule-editor. Video schedules are declarative;
rate-change semantics describe a new segment, not continuous FPS ramping or a
working recorder. Vrecorder execution and authoritative timestamps remain future
application work.

## Verification and installation

```bash
python3 -m unittest discover -s tests -v
python3 tlcam-usb.py --check
```

Unpack into a clean directory; merging over an old tree leaves the removed
schedule_model.py behind. Configuration and output formats are unchanged.
Tests cover the original tlcam suite, helper identity/behavior, schedule formats,
CSV round trips, editor validation/save, terminal cleanup and import isolation.
No physical camera validation or real Windows-console test is claimed.
