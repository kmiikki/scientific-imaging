# VRECORDER: Linux LE, Windows LE and Linux Full

LE shares a Python recording core and FFmpeg, using Linux V4L2 or Windows
DirectShow. Full retains its persistent Session implementation.

| Feature | Linux LE | Windows LE | Linux Full |
|---|---|---|---|
| Entrypoint | `vrecorder_le.py` | `vrecorder_le.py` | `vrecorder-usb.py` |
| Source | FFmpeg V4L2 | FFmpeg DirectShow | Persistent MJPEG broker + FFV1 child |
| Project C helpers | None | None | packet_bridge, ffv1_crc |
| FOV / exact rectangular ROI | Yes | Yes | Yes |
| Recording preview | FOV + ROI border | FOV + ROI border | FOLLOW/FOV/ROI |
| Ownership | Idle preview → clip → idle preview; sequential opens | Same | Persistent session; controlled restart at FPS changes |
| Controls | Shared V4L2 + readback | Existing bounded Windows policy | Shared controls + readiness |
| Programs/motion/automatic transitions | No | No | Yes |
| Integrity | SHA, packet PTS, decoder diagnostics; no native CRC map | Same | Broader CRC location coverage |

See the [Windows smoke procedure](../testing/WINDOWS_LE_HARDWARE_SMOKE_TEST.md)
for bounded acceptance and high-FPS limits, and the
[Linux smoke procedure](../testing/LINUX_LE_HARDWARE_SMOKE_TEST.md) for host-camera
validation. Prior software tests do not replace physical acceptance.

## Installation and dependencies

Linux needs FFmpeg/FFprobe with FFV1, Matroska, V4L2 and, for preview,
tee/FIFO/rawvideo/filter support. Discovery uses v4l2-ctl (v4l-utils) and udevadm;
smoke ownership checks use fuser (psmisc). Python dependencies are in
[requirements.txt](../../apps/capture/usb/requirements.txt): NumPy, OpenCV, Pillow.
GUI preview requires HighGUI and a working desktop; headless recording needs no
display server. LE requires neither CUDA, x86 nor a project C build.

Use a compatible Python environment or OS packages; do not install competing
OpenCV wheel variants in one environment. Windows FFmpeg must support DirectShow.
Ubuntu x86-64 software tests do not establish ARM64 USB performance. Python,
FFmpeg and OpenCV distributions are architecture-specific even though LE's Python
source is portable. Pi CSI LE is a separate application/backend.

## Launch and configuration

From `apps/capture/usb`, or using an absolute entrypoint path, with configuration
WD equal to the process working directory:

```sh
python vrecorder_le.py --help
python vrecorder_le.py -i --preview on
python vrecorder_le.py --device /dev/v4l/by-id/SELECTED-CAMERA-video-index0 \
  --width 640 --height 480 --fourcc MJPG --fps 30 \
  --auto-exposure --preview off --headless --duration 10 --auto-record \
  --output ./recordings
```

Replace device/mode with actual advertised values. `-i` lists cameras and discrete
modes; no `/dev/video0` assumption. Linux also supports `--camera-key VID:PID` and
`--serial SERIAL`; ambiguity is rejected. Shared discovery filters metadata nodes
and chooses one capture node per physical camera, preferring index0/by-id, without
automatic fallback across all nodes. Identity is rechecked before each owner;
unplug/recycled paths require reselection.

MJPG/H264/YUYV/UYVY/NV12 are accepted only when advertised. Stepwise/continuous modes
are not converted into an invented list. CLI accepts decimal FPS such as 29.97;
shared v4l2-ctl precision remains. Python Mode/API accepts Fraction 30000/1001.
Three displayed decimals are not proof of an exact sensor clock. Negotiated source
codec/size/raw format/FPS come only from Input #0 diagnostics, never output lines.

Existing camera.json, video.json, roi.json and GP→P→WD inheritance remain.
`--config`/`--video-config` overlay them; CLI wins. video.json retains the
`program: "vrecorder-usb.py"` family; no new LE schema. Windows selection remains
instance-id based.

## Exposure and controls

`--exposure 5` means 5 ms. Both requested and mapped manual settings must fit the
frame period. Linux uses shared `--auto-exposure`, `--gain N`, `--ct K`, `--auto-wb`.
The validated set is applied before every owner and read back after capture
starts; exposure_dynamic_framerate=0 is set when supported.

Standard UVC absolute exposure retains shared unit mapping. LifeCam mapping is
capability-guarded and reported; unknown vendor units are not guessed. Readback is
a control setting, not measured sensor integration time. Unsupported auto AE/AWB
produces a visible warning/unknown. Unsupported manual requests, write failure or
required readback mismatch reject the operation; partial application is not
verified. Restoring idle preview cannot mutate published control snapshots.

## Recording and preview

Commands: start, `start duration SECONDS`, stop, status, close/exit.
Idle accepts `recording fov/roi`, `roi show`, `roi load FILE`. Define ROI with the
existing shared schema/tool. `--roi FILE --recording-mode roi` requires valid ROI;
FOV needs none. Crop is an exact source-pixel rectangle, without recording resize,
interpolation or silent alignment changes. Existing shared alignment rules remain.
FFmpeg/FFV1 color-format conversion is separate from crop geometry; cross-format
raw-bit identity is not claimed.

Preview commands: on/off, `width PIXELS`, `fps VALUE`, status. LE always shows FOV
with optional ROI borders. Overlays affect GUI only. Recording opens the camera
once and splits the same FFmpeg source before crop. Preview uses bounded
latest-frame/FIFO buffering; GUI close/preview-branch failure must not stop a
healthy recording.

Transport size/FPS is fixed at startup; display FPS cannot exceed it. Enabling
preview mid-clip without a prepared branch waits for the next clip.
`--headless --preview on` tests transport without GUI; off omits the branch.
Reducing preview does not prove lower total decode cost. Idle→recording reopens
the camera. Preparation and clip share one owner; idle preview is a separate cycle.

## Files, timing and integrity

Outputs: recordNNNN.mkv/.pts/.json/.log and per-frame .timestamps.jsonl.
FFV1/Matroska packet PTS comes from finalized MKV with first origin zero,
`-fps_mode passthrough`, no nominal FPS grid, duplicate insertion or gap compression.
Measured FPS is `(N-1)/(last-first)`. Metadata separates requested_mode,
verified_source_mode and packet-derived timing. Smoke reports min/median/max
intervals, duplicates and >2× requested-period gap alerts, not exact sensor loss.
Packet/container time is not exposure-start; missing-frame count remains null.

Publication retains remux, structural/probe checks, payload SHA comparison,
read-only decode diagnostics, no-overwrite links and JSON-last commit. Missing
native CRC location coverage is an integrity warning, not an exact corrupt-frame
count. Corruption alone does not veto otherwise usable publication. Hard
source/mux/transaction failure retains private pending evidence and never reports
successful publication or silently reuses a reserved name.

Normal stop and Linux SIGINT/SIGTERM finalize in order. Linux FFmpeg has its own
process group so Ctrl-C cannot bypass Python's q-stop. Escalation is bounded;
forced termination is a hard failure. SIGKILL, power loss and arbitrary driver
hang recovery are outside the guarantee.

## Shared FFmpeg correction, 2026-10-23

FFV1 output uses `-threads 0` instead of 1; other codec/pixel/preview/ROI/timestamp
settings stay unchanged. Read-only decode null output uses `-enc_time_base 1:1000000`
to avoid coarse nominal-FPS DTS rounding; input decoder `-threads 1` and passthrough
remain. Source video/PTS are unchanged; warning/failure and reduced CRC coverage
remain distinct.

An earlier Linux ELP run's 1428 ms initial interval was a separate startup issue,
never a reason to remove frames or alter timestamps. Report whole-file FPS and
FPS after the first two PTS seconds separately. The later controlled-start behavior
is specified below. Linux results do not qualify Windows performance. These
changes retained application version 0.1.0; they did not create a release tag.

## Limits and troubleshooting

- Sysfs presence without `/dev/videoN` means HARDWARE ACCESS BLOCKED, not proof of
  disconnection. Run smoke from an authorized host terminal; no permission changes,
  privilege escalation or termination of unrelated owners is performed.
- For permission/busy errors close your other capture client normally and check
  host permissions with the administrator; no automatic chmod/recovery.
- Negotiated-mode mismatch is rejected; inspect .log and select an advertised mode.
- Missing GUI requires headless or a working HighGUI desktop. Preview isolation
  does not establish delivered physical-camera FPS.
- Device controls and USB/driver/recording load affect throughput. No invented FPS
  tolerance or x86→ARM64 performance guarantee.
- LE has no programs, motion, automatic FPS/ROI transitions or reconnect engine.

## Controlled start and source time, 2026-10-24

start/auto-record queues one clip. STARTING exposes opening, stabilizing and
ready-awaiting-keyframe; another start is rejected. One FFmpeg owner serves
preparation/recording. The encoder runs continuously into private acquisition MKV
and a synchronous framecrc observation branch. Pre-encoder statistics retain
original input PTS ticks/time base. Framecrc is packet observation, **not native
CRC verification**. Preview remains the pre-crop split. Idle preview is released
first and does not provide readiness evidence; auto-record avoids needless idle
preview.

The gate opens at a qualifying later FFV1 key packet without restarting camera or
encoder. Duration uses that frame's original source PTS; the first packet reaching
the limit is excluded. Stop/Ctrl-C before the gate retains cancellation evidence
and releases ownership without public video. After the gate it finalizes the
selected interval. Unexpected source EOF is failure.

For nominal rate F, admission requires:

- Matching negotiated codec/size/pixel format/FPS and required stream readback.
- Rolling source window ≥`max(2,15/F)` seconds with ≥`max(16,ceil(1.9*F))` valid
  encoded packets.
- Strictly increasing source PTS. Duplicates/backsteps/gaps >`max(3/F,.010)` s restart
  the window; capture/drop errors reset it. Normal 4/8 ms cadence at 200 FPS is valid.
- Whole-window source FPS within ±5%, each half within ±10% of requested.
- Host-observed packet delivery FPS within ±10%, observation duration ≥90% of
  window duration and maximum poll gap `max(4/F,.250)` s. This observes encoded
  packet receipt, not camera dequeue/exposure.
- Default timeout `max(15,max(2,15/F)+12/F+3)` s (15 s at 200 FPS). Waiting alone
  cannot satisfy readiness; explicit API timeout remains.

Window memory is bounded to ceil(4*F)+64 observations, maximum 65536. Unread packet
observations are limited to 1 MiB; overflow is explicit failure, never silent
queue clearing. Preparation video is capped at 8 GiB. Actual video and disk-backed
provenance grow with recording; disk full cannot produce successful publication.
Preview's existing two-packet FIFO/latest slot may drop display frames only.

Finalization selects exact half-open acquisition packet interval [start,end) by
stream copy. The noise BSF drop expression excludes only outside-boundary packets;
it adds no payload noise. setts moves only the origin. Each selected packet's
interval, size and payload SHA is compared with the private source interval before
probe/decode/no-overwrite/JSON-last checks. Preparation/shutdown tail is excluded;
in-clip gaps/duplicates stay. Backstep/mux-repair structural ambiguity blocks
publication and preserves original timestamps privately. Tee may advance coincident
mux PTS by 1 µs, reported separately; duplicates must remain representable in the
published MKV time base or publication fails.

The .pts format remains. Mandatory SHA256-checked .timestamps.jsonl has one row per
published frame. frame_index joins .pts, `source_pts * source_time_base` gives exact
source time and acquisition_packet_index identifies gate/preparation. MKV millisecond
rounding cannot be undone by a constant shift, so alignment uses per-row provenance.
startup records request time, admission window, first selected packet, bounds and
excluded preparation/tail counts. alignment records first/last source time.

Each observation has monotonic_ns/realtime_ns/bracket_ns: realtime sampled between
two monotonic reads. Linux host-monotonic identity is accepted only for recognized
uvcvideo with CLOCK_MONOTONIC, hwtimestamps=0, matching pre/post settings and
compatible frame evidence. Boot ID/kernel are recorded. This is a driver's UVC
frame-boundary buffer timestamp, not sensor exposure-start. Unknown V4L2 clocks
and DirectShow sample/graph clocks remain separate domains without invented UTC
mapping, retaining source times and host observations.

When `alignment.utc_mapping_available=true`, estimated frame UTC ns is
`round(source_pts * source_time_base * 1e9) + realtime_ns - monotonic_ns`.
The first estimate is also in JSON. Estimated host-offset uncertainty is half the
largest bracket plus largest adjacent offset change. **It is not a measured error
bound**: host UTC synchronization error and between-observation clock deviations
are excluded. Offset jumps >1 ms + bracket disable automatic mapping for the whole
clip; anchors/source times remain. Other instruments need the same host clock or
separately verified common UTC synchronization.

FFmpeg must support stats_enc_pre, framecrc, tee, noise and setts. Synthetic runs
were verified with 6.1.1 and 8.1.2; missing capabilities fail. The shared gate applies
to Linux/Windows, without claiming new physical Windows performance/clock alignment.
Full, shared camera/ROI schemas and application version remain unchanged by that
historical LE correction.
