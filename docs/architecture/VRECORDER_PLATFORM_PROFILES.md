# VRECORDER platform recording profiles

Historical design, 2026-10-13. The Windows simple and future CSI columns describe
proposals, not today's LE/CSI acceptance. See [current variants](VRECORDER_LIGHT_EDITIONS.md)
and the [Windows design](VRECORDER_WINDOWS_FFMPEG_BACKEND_DESIGN.md) for context.

## Status and contract

| Target | Implementation at design time | Validation |
|---|---|---|
| Ubuntu x86-64 strict USB/V4L2 | Existing persistent native implementation | VALIDATED in an earlier tested environment; not every FFmpeg build |
| Pi OS ARM64 strict USB/V4L2 | Same scientific contract; target build/qualification needed | LIKELY PORTABLE / UNVALIDATED |
| Windows 11 simple USB/DirectShow | Proposed FFmpeg-per-clip backend; existing Full entrypoint Linux-only | REQUIRES CHANGES; proposal unvalidated |
| Pi CSI/libcamera through USB backend | Proposed separate acquisition profile | UNSUPPORTED by that USB path |

Strict means the transport/validation contract, not a corruption publication veto.
Linux still publishes structurally usable warning clips under the current policy.

## Parallel profile model

| Property | Ubuntu strict USB | Pi ARM64 strict USB | Windows simple proposal | Future CSI profile |
|---|---|---|---|---|
| Camera owner | Persistent FFmpeg/V4L2 per source period | Same contract, target build | One DirectShow/FFmpeg owner per clip; reopen accepted | Separate libcamera/rpicam acquisition design |
| Transport | packet_bridge demux → Python gate → clip mux/FFV1 | Same; no nominal-timing shortcut | FFmpeg → private FFV1/Matroska, no custom packet wire | Undecided |
| Project natives | packet_bridge + ffv1_crc | Both built for ARM64 | Neither; native FFmpeg/FFprobe still required | Undecided |
| Idle/setup | Persistent source/preview, not measurement | Same | Exclusive idle preview or no owner; release before clip | Separate contract |
| Recording preview | Existing same-source branch/startup limits | Same isolation; target modes may be limited | No continuous MVP preview; display intent retained for next idle | No promise |
| Same-mode boundary | Fresh mux/gate, no reopen | Same | Exit/finalize, fresh FFmpeg reopen | Undecided |
| FPS boundary | Controlled sequential owner restart | Same correctness, target performance limits | Stop/finalize/reconfigure/reopen; planned gap | Sensor-specific |
| FOV/ROI boundary | New clip, same owner, exact crop | Same | New process/clip, shared exact rectangular ROI | Revalidate source geometry; no automatic ROI rescale |
| Resolution/pixfmt switching | No such fields in canonical program model | No expansion | No MVP canonical expansion; manual boundary capability separate | Future |
| PTS | Packet/container, origin-normalized, 1 ms contract | Same | DShow sample/graph → passthrough → actual FFprobe PTS; device qualification | Clock domain to prove |
| Exposure-start timestamps | Not claimed | Not claimed | DShow sample time is not sensor exposure | Separate investigation |
| Nominal frame-index/FPS PTS | Not a measured timeline | Not allowed | Not allowed | Not allowed for scientific contract |
| Exact sensor missing count | Unknown/null without authoritative sequence | Same | Unknown/null; stage loss separate | No promise without evidence |
| Pre-gate warm-up | Delivered-frame→monotonic session readiness | Same strict requirement | First-frame/start confirmation is reduced readiness, not Linux parity | Future |
| CRC/frame map | Native v3/ec=1 header/slice CRC, all bad indices | Same correctness/scanner | Reduced decoder diagnostics; exact count/map unknown; possible later Python+FFprobe CRC | Future verified profile |
| Finalization | Live/candidate SHA/count/PTS/CRC, .pts, JSON last | Same with qualified deadlines/modes | Process completion/remux/probe/hash/decode/.pts and explicit coverage | Same safe publication principle, future implementation |
| Corruption | Usable WITH_WARNINGS; thresholds alert | Same | Usable WITH_WARNINGS; reduced coverage visibly warned, never fake CLEAN | No weaker scientific policy |
| Hard failure | Source/structure/output/commit | Same | Crash/forced kill/unsafe structure/output/commit; incomplete evidence not fully verified | Same principle |
| Canonical programs | Existing Coordinator + VideoProgramAdapter | Target acceptance needed | Reuse model/Coordinator/TransitionEngine; effects adapter proposed | Future acquisition adapter |
| Motion | Existing qualified producer | Acquisition/performance acceptance | Unsupported MVP; reject request, never fake trigger | Future |

Pi mode limits are acceptable performance/capability bounds. Hiding gaps, weakening
CRC or silently dropping recording frames is not an acceptable optimization.

## Windows differences

The proposed Windows profile accepts reopen gaps without calling them continuous
acquisition. Metadata separates planned transition gaps and old/new ownership,
observed in-clip PTS intervals, confirmed application-stage loss/count domain, and
unknown upstream/sensor missing frames.

Host-monotonic release/open/first-frame observations are application evidence,
not exact last-exposure→first-exposure gaps. Each .pts starts at its first packet
with zero origin. Phase ordering does not make concatenated timelines seamless.
[DirectShow documentation](https://ffmpeg.org/ffmpeg-devices.html) and its
[Receive implementation](https://raw.githubusercontent.com/FFmpeg/FFmpeg/n8.0/libavdevice/dshow_pin.c)
distinguish sample time, graph clock and fallback. An enabled timestamp option
alone does not prove hardware timestamps. Qualified buffer-drop diagnostics and
stage accounting are required; exit 0 alone is insufficient.

## Capability, validation and clip evidence

Capability states what a backend supports. Device verification qualifies a
camera/driver/mode/build combination. Clip evidence records actual timestamps,
counts, verifier coverage and outcome for one recording.

For example, `packet_pts_preserved` needs synthetic qualification before becoming
a capability; actual clip properties need packet/stage evidence. Decode exit 0
does not make `ffv1_slice_crc=false` true. Full-map capability needs complete CRC
verification. SHA-256 proves artifact fixity, not correctness of the observation.

Requests for persistent ownership, continuous recording preview, Linux pre-gate
stabilization, full CRC maps or unsupported motion must be rejected before camera
mutation unless the user explicitly selects a documented reduced profile. No
silent fallback or program rewriting.

## Per-component installation

- Ubuntu: existing compatible Python environment and matched FFmpeg/FFprobe/libav
  SDK; explicit native build/install. GUI/CUDA are not universal analysis needs.
- Pi USB: ARM64 target build and Linux/POSIX/libav requirements, never x86 ELF
  copying. Qualify camera/CPU/storage separately; CSI is not a USB default.
- Windows simple proposal: Python, approved FFmpeg/FFprobe, optional OpenCV/NumPy
  idle GUI, and existing PowerShell/.NET COM control helpers. No custom C/Linux
  development packages; test ctypes Job containment. Runtime Add-Type C# is a
  real dependency, not something supplied by FFmpeg CLI alone.
- CSI: separate libcamera/rpicam dependencies and timestamp/capture adapter.

Installation without cameras checks features and synthetic finalization; device
qualification checks identity, mode, controls, timing and ownership. These design
profiles do not claim either test was executed.

## Shared gates and remaining risks

Pure model/config/PTS/ROI/Coordinator/TransitionEngine tests can be shared. The
historical reported baseline was 1076 pytest +242 subtests. Windows additionally
needs DShow identity, commands, process/Job/pipe, timestamp, reopen-gap, reduced
integrity and file-lock/commit tests. Skipping Linux-native tests on Windows is not
PASS for their scientific invariants.

Hardware acceptance needs short real clips, preview handoff, exposure/readback,
sequential modes/phases, gaps and cleanup. Windows VALIDATED status requires device
timestamps, recording-loss diagnostics and publication evidence. Long resource,
duration and seek-index soak are separate release gates.

Linux USB PTS is not exposure-start or authoritative sensor sequence. Pi USB/CSI
do not inherit Ubuntu hardware validation. The historical Windows simple proposal
needed control persistence, timestamp provenance, pinned diagnostics and explicit
reduced CRC coverage. Media Foundation was a future alternative outside scope.
The proposed next step was a common capability/evidence contract and camera-free
Windows runner/finalization, followed by device qualification and sequential/
exclusive-preview tests, preserving existing Linux behavior and native dependencies.
