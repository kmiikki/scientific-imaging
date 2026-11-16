# One ROI and independent spatial views — 2026-10-10

## Contract and shared schema

The camera always captures full-source FOV in one fixed resolution/pixel-format/FPS
mode. ROI is a software rectangle downstream of capture, never hardware ROI.
Zero or one fixed rectangle is configured. There is no multi-ROI, tracking,
interactive editor, arbitrary runtime capture-mode switch or FPS scheduler.

The existing `camera_shared.roi_common` JSON schema is used unchanged:
`image.width/height` describe full source dimensions, and
`roi.absolute.x0/y0/width/height` describe source pixels. `x1/y1` are **inclusive**
last pixels (`x0+width-1`, `y0+height-1`), with the shared relative/geometry fields
validated for consistency. `load_roi`, `validate_roi` through `bounds`, and the
shared `crop_image` helper are reused. No grow/shrink resolver is called.

For example, create a matching existing-format file using the shared API:

```python
from camera_shared.roi_common import create_roi, save_roi
save_roi(create_roi(1920, 1200, 320, 200, 1280, 800,
                    arbitrary_dimensions=True, adjustment='none'), 'roi.json')
```

Source resolution must match exactly. Bounds must be nonnegative with positive
width/height inside the source. This first implementation conservatively requires
**even x0, y0, width and height**, compatible with both 4:2:0 and 4:2:2 chroma
alignment. This is deliberately stricter than the horizontal-only requirement of
4:2:2, because input subsampling can vary. An odd or invalid rectangle is rejected
explicitly; it is never rounded, moved, grown, shrunk or resized. Camera/shared
ROI schema still permits arbitrary dimensions for other consumers; this is a
vrecorder spatial-path validation policy.

## Independent recording and preview modes

Recording mode is `fov` (default) or `roi`. Preview mode is `follow` (default),
`fov` or `roi`. FOLLOW resolves to current recording spatial mode. Explicit preview
FOV/ROI remains independent; both recording ROI + preview FOV and recording FOV +
preview ROI are supported. Preview enabled/disabled is a separate existing flag.

CLI:

```sh
python -B vrecorder-usb.py --roi roi.json --recording-mode roi --preview-mode follow
```

The existing camera configuration's validated `roi` can supply geometry when not
explicitly disabled by `use_roi=false`. `--roi FILE` overrides inherited geometry.
Loading geometry does not by itself select recording ROI: `--recording-mode roi`
or the recording command does that explicitly. Default recording remains FOV.

Terminal commands:

```text
preview follow
preview fov
preview roi
recording fov
recording roi
roi show
roi load FILE
status
```

Quoted filenames are supported, e.g. `roi load "shared ROI.json"`. No `roi on/off`
aliases are introduced. Existing `preview on/off` toggles visibility separately
from the view selection. Selecting ROI without configured geometry fails before
changing state, reserving a clip or stopping an active clip.

`status` reports recording, configured/effective preview modes, source dimensions,
recorded dimensions, ROI coordinates and preview dimensions before display scaling.

## Preview switch

A preview-view command updates only the parent-written bounded display selection.
It does not stop/finalize a clip, change encoder geometry, reserve output names,
reset readiness, reopen the camera or start another warm-up. Active clip metadata
retains its preview snapshot **at clip start**; session events record later changes.

The persistent owner produces early-decimated preview frames at the configured
preview FPS (default 10), independent of capture FPS. These preview frames retain
**full source dimensions**, so runtime FOV/ROI selection does not lose pixel
coordinates or require a graph/camera restart. The existing FIFO remains bounded
(queue size two); partial-read assembly and one latest-frame slot remain bounded.
Its slot is now `source_width * source_height * 3` bytes rather than a 640-wide
image. The GUI reads the selected source rectangle through the shared crop helper,
then scales only that selected image to a 640-pixel display width with preserved
aspect ratio.

Temporal decimation is performed early in the owner before full-source preview
format conversion/transport. Temporal selection and the fixed spatial crop
commute: the selected frames and exact source rectangle are the same. Crucially,
**the actual display downscale happens after ROI crop**, never on an already
640-wide FOV. The owner's explicit scale filter has identical source input/output
sizes (format conversion, no spatial downsample); the real display resize is in
the GUI. Headless mode exercises the same crop selection without opening a window.
This avoids dynamic heavy graph gating or a second camera stream. A bounded
single-writer versioned selection prevents the GUI from seeing a partial ROI update.

This design raises preview transport bandwidth and source-sized slot memory versus
the previous 640-wide pipe. It remains bounded, but high-FPS/platform performance
must not be called neutral without later hardware measurement. Preview OFF behavior
is unchanged in principle: runtime OFF disables display publication, while owner
preview processing can remain active. No dynamic graph removal is added.

## Recording geometry and spatial boundary

FOV child output retains source width/height. ROI uses the exact filter
`crop=width:height:x0:y0:exact=1` before FFV1 encoding, with no fps/select/setpts/resize
filter in the recorder. The intended MJPEG broker remains full-source; the child
alone selects recording geometry. Explicit FFV1-owner compatibility can decode and
re-encode only when ROI requires a crop. FOV compatibility copy behavior remains.
Candidate geometry is probed and must match the clip snapshot before publication.

Idle `recording fov/roi` changes the next clip and FOLLOW preview immediately.
Explicit preview FOV/ROI stays unchanged. During ARMING/RECORDING, changing to a
*different* spatial mode:

1. stops and transactionally finalizes the current clip;
2. requires a successful clean/warning completion (or cancellation before a first frame);
3. updates spatial selection;
4. starts the next normal `recordN` clip on the same owner.

A same-value command does nothing: no boundary, rename or restart. A failed
finalization blocks the new boundary and keeps the previous requested spatial mode.
ROI reload is conservatively **idle OPEN_PREVIEW only**, including when an active
clip records FOV. Stop first, reload, then start. Invalid reload preserves prior
configuration. There is no silent geometry mutation inside a clip.

Frames delivered while the old clip finalizes belong to the between-recording
phase and are not silently joined into the next clip. Session clip order and owner
packet/PTS provenance remain available. This is a spatial-only boundary, not a
general piecewise timing/mode scheduler.

## Readiness, timing and integrity

FOV/ROI is downstream selection, not a camera mode. Owner PID, source capture
resolution/FPS/pixel format and readiness generation stay unchanged. Startup
warm-up runs once for the capture generation; no new two-second delay is invoked
by spatial or preview commands. First/setup frames still stay outside measurement.

Each clip retains one accepted source frame per recorded frame, its own normalized
PTS beginning at zero, and existing 1 ms timing semantics. There is no cross-clip
MKV timeline or automatic missing-slot inference. Missing count stays null without
authoritative sequence/cycle. Frame gaps are preserved, not compressed.

Tolerant/strict thresholds, SHA/CRC validation, failure fences and JSON-last commit
are unchanged. ROI/FOV clips can independently be clean, warning-completed or
failed. Corrupt indices refer to the clip's recorded frame positions; no repair,
removal or interpolation is performed. Playback accepts committed clean/warning
ROI clips as before and propagates the full `source_spatial` snapshot, with unchanged
PTS/average calculation and playback.pts serialization.

## Metadata

Per-clip `spatial` stores recording mode, source width/height, recorded width/height,
the existing full ROI schema if configured, validated `crop_bounds`, preview mode,
effective preview at start, and preview geometry before scaling. `capture_context`
still describes the full-source camera/owner, not cropped output. Session/checkpoint
summaries and spatial events describe current selection. The frozen clip snapshot
is the encoder's geometry source of truth.

## Development validation

Full regressions and deterministic pixel fixtures cover exact non-origin corners,
right/bottom boundaries, active preview switches, spatial clip boundaries, metadata,
readiness, PTS and warning playback. No physical camera or 40-minute soak is required
for this pass. Future runtime FPS/mode/schedule/trigger features must remain separate
and consume the existing lifecycle/readiness contracts rather than infer timing
from this crop mechanism.

## Common transition follow-up (2026-10-10)

Recording and preview spatial requests now use the same transition engine as
manual/program FPS. Geometry, crop/pixel validation and independent views are
unchanged. Combined FPS+FOV/ROI requests produce one clip boundary. Spatial-only
boundaries still retain the physical owner; FPS uses a controlled sequential owner
restart with mode settle, not startup warm-up. See
`VRECORDER_PROGRAM_AND_TRANSITIONS.md`.
