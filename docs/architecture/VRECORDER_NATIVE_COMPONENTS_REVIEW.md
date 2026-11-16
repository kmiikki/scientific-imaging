# VRECORDER native components: architecture and historical design

Historical review, 2026-10-13, of `apps/capture/usb/`. The subsequent
[application installer](../installation/SCIENTIFIC_IMAGING_APPS.md),
[LE implementations](VRECORDER_LIGHT_EDITIONS.md) and separate CSI recorder have
their own implementation/acceptance scope. Historical design statements below
are not new tests or a claim that those later components are missing.

## 1. Conclusion and scope

Prefer a common Python transport/process contract, initially retaining both C
helpers as the Linux backend. It is not another recording/finalization/policy
engine: Session, TransitionEngine and finalization remain authoritative.

packet_bridge is neither a camera driver nor an encoder. libavformat exposes
continuous-container packet boundaries/timestamps to Python and creates a fresh
muxer per clip. ffv1_crc checks FFV1 v3/ec=1 slice CRC without pixel decode. The
responsibilities are justified; the C language itself is not a scientific invariant.

Replacing custom C is technically possible, but requires timestamp-preserving
container parsing/writing or a binding and equivalent CRC coverage. Rawvideo
stdin, nominal-FPS reconstruction or successful FFmpeg decode alone is insufficient.
Ubuntu USB has earlier validation evidence; ARM64 USB needs target qualification.
The reviewed USB path is not a CSI adapter. Windows Full requires both Python and
native portability work, not just exe compilation.

## 2. Historical rationale

Earlier one-shot recording opened one camera/FFmpeg per file. It did not implement
arbitrary independent clips inside persistent preview/setup ownership. Each clip
needs fresh headers, codec extradata, a starting keyframe and trailer; joining an
existing pipe midstream cannot supply these. tee/fifo branches are configured in
advance, automatic segmentation also records idle/setup, and sendcmd/ZMQ filter
control is not a general output-mux lifecycle API. The bridge provides a packet
gate, actual timestamps and independent containers while avoiding a new parser.

The reviewed sources evolved from continuous full-frame FFV1 setup to an MJPEG
broker and later per-clip FFV1 child. A historical 1920×1200/120 FPS setup benchmark
reported CPU falling from about 486% to 49% with preview10; it is not a Pi/Windows
performance guarantee. Live Matroska replaced an earlier NUT experiment for
compatibility/timing. The earliest examined source evidence dated 2026-10-09;
mtime and archive names do not establish the actual introduction commit/order.

The CRC helper allowed analysis-OFF verification without a full decode. An observed
packet-44 anomaly was not consistently represented by single-thread decode logs;
this supports a separate scanner without proving a camera/USB/disk/FFmpeg cause.
Historical 312/325-case results and later all-bad-frame regressions are distinct
from the then reported 1076 pytest +242 subtest baseline, not additional new runs.
Old zero-error/threshold-veto wording is superseded by the current
[integrity publication policy](../../apps/capture/usb/VRECORDER_INTEGRITY_PUBLICATION_POLICY.md).
Usable payload anomalies warn; header/framing/read/source/transaction failures stay hard.

## 3. Data flow and responsibilities

```text
USB full-source frames
 -> one persistent FFmpeg/V4L2 owner
    -> MJPEG streamcopy / live Matroska
       -> packet_bridge demux
          -> Info + codec extradata + Frame/payload
             -> Python RecordGate
                idle/setup: consume without recording
                recording: keyframe gate -> bounded BudgetQueue
                   -> packet_bridge mux (MJPEG Matroska pipe)
                      -> per-clip FFmpeg child
                         decode -> optional exact ROI crop -> FFV1 v3
                         -> clip.live.mkv
    -> isolated preview branch -> latest-frame GUI
    -> isolated motion branch -> qualified motion worker

stop -> drain accepted queue + EOF + checked child completion
     -> finite copy-remux -> candidate MKV / seek index
     -> live/candidate packet SHA + PTS + counts
     -> ffv1_crc on both
     -> geometry + candidate .pts + metadata
     -> final MKV / .pts, JSON committed last
```

The FFV1 compatibility path encodes full-frame FFV1 persistently. Without crop,
bridge mux writes it directly; crop requires a transcoding child. The helper never
encodes. Preview/motion do not open another camera. Decimation/FIFO isolation and
latest-frame display are separate from recording; current Session transports
source-sized preview and crops/resizes only in GUI. Lower display FPS does not
remove all upstream transport/decode cost.

Each clip has fixed requested FPS/geometry. FPS changes use sequential owner
restart; spatial changes create a boundary without source reopen; preview-only
changes create none. Actual intervals must not be replaced by a nominal grid.
Packet/container PTS is not sensor exposure-start. Origin is zero; existing
Matroska timing is quantized to 1 ms regardless of encoder microsecond time base.
FPS=(N−1)/(last−first); absent authoritative sequence, exact missing count is
unknown/null and a gap cannot establish an exact loss count.

## 4. packet_bridge contract

Demux reads a libavformat-recognized stdin stream, selects video and accepts FFV1
or MJPEG. It emits an 80-byte Info header, codec extradata and, per encoded packet,
a 32-byte Frame header plus unchanged payload. Mux consumes that protocol and
writes one Matroska output.

Info contains twenty little-endian int32 values: magic 0x31524756, protocol v2,
codec ID, width/height, pixel format, color range/primaries/transfer/space/chroma,
SAR, time base, average/r-frame rates and extradata length. Frame is uint32
size/flags and int64 PTS/DTS/duration. C static assertions and Python `<20i` /
`<IIqqq` encode sizes. This is a same-host ABI, not a general network protocol.
Codec/pixel IDs are libav values. Big-endian is rejected; little-endian ARM64 still
needs target/golden tests. Only listed context fields are transported, not arbitrary
stream metadata or all packet side data.

Demux retains packet PTS rather than receipt time. Mux requires PTS/DTS and a first
keyframe before opening output, subtracts first PTS from PTS/DTS, retains duration
and rescales with libav. Finalization guards decreasing PTS; the mux parser is not
a complete validation boundary. Live clusters are limited to 1 MiB/1000 ms and
avoid duration-growing cues until finite remux creates the seekable candidate.
Those live limits do not establish whole-finalization constant memory.

The helper is a separate single-threaded process linked to libavformat/codec/util,
without camera/encoder API. Python manages reader/sender threads and gate locks.
Packet writes flush stdout; downstream backpressure can block a pipe. A continuous
reader/bounded queue mitigates this, without proving zero backpressure.

Protocol packet maximum: 32 MiB. Recording queue: **16 MiB and 64 items**, so a
protocol-valid packet need not fit the queue. Overflow is visible failure, never
silent drop. Sender stall deadline: 2 s; joins/waits/kills are bounded.
Normal return is 0, error 2; stderr carries diagnostics. Mux summary JSON reports
packet count, first/last input PTS and error code (stderr when stdout is binary).
Header/payload/mux/trailer/close failures are distinct. Empty gate may produce no
file and is handled separately from a successful recording.

POSIX dependencies include resource.h, setrlimit/RLIMIT_FSIZE, SIGXFSZ/SIGPIPE;
file limits/fail-after-packets are injection hooks. Windows needs binary stdio and
care with long/atol under LLP64. This local parser is not a hostile-input security
boundary.

## 5. ffv1_crc contract

The scanner takes a file and explicit --assume-v3-ec1. It selects an FFV1 stream,
checks extradata header CRC and walks packet slices backward using a three-byte
size, one-byte status and four-byte CRC. AV_CRC_32_IEEE, initial zero, expects a
zero protected-region remainder. [RFC 9043](https://www.rfc-editor.org/rfc/rfc9043.html)
defines the footer/CRC; default zlib.crc32 is not an established substitute without
bit-order/initialization/inversion vectors.

This helper does not generally parse version/ec header semantics or separately
interpret error_status. Its explicit limited profile must remain visible.
JSON includes header CRC, packets/slices/bad_count/bad_frame_count, every bad-frame
packet index/raw PTS, broken_chains/read_error, at most 20 detailed bad slices and
a truncation flag. Multiple bad slices in one packet count as one corrupt frame.
Exit 0 is clean, 1 is CRC/header/framing/read anomaly, 2 usage/open/codec failure;
Python uses structured evidence to distinguish payload warning from hard structure.

Packet/detail memory is bounded but all-bad-frame JSON grows with anomalies and
is read into Python memory. No end-to-end constant RSS claim. It neither decodes,
repairs pixels nor modifies payload/PTS; valid CRC does not prove original camera
observations or catch all errors. It is independent of pixel decoding, not an
independent container/CRC-library implementation, since it shares libav.

It lacks the bridge's resource/signal hooks and is easier to port to Windows, but
exe discovery, Unicode paths, matched SDK/DLLs and runtime tests remain necessary.

## 6. When helpers are required

The reviewed persistent Session.open requires both before any source, including
synthetic/headless/preview-off/preview-only. Preview-only does not execute CRC,
but its startup existence check still requires the file. Analysis OFF retains
recorded-finalization CRC. Existence alone cannot establish executable mode,
architecture, library availability or protocol ABI.

Legacy cli/runtime.record one-shot and offline playback/PTS analysis are separate
paths and not substitutes for persistent Session. Standalone validator's
conditional CRC is another diagnostic path. Camera/tlcam users do not need a
mandatory Full native installation. The current installer exposes component
selection without changing the recorder's scientific logic.

## 7. Replacement alternatives

| Approach | Provides | Remaining responsibility / risk |
|---|---|---|
| Camera → FFmpeg → one MKV | Acquisition/FFV1/mux/trailer/passthrough | Persistent user clip gates absent; stop/reopen changes ownership/readiness |
| tee/fifo/segment | Branch isolation, predefined segmentation | Not arbitrary dynamic output lifecycle; can record idle |
| Rawvideo/MJPEG → stdin | Encoder/container output | No original packet timestamps; arrival/nominal rate invents timeline; bandwidth/backpressure |
| Timestamped container → stdin | Embedded timing/decode/encode/copy | Python must parse packets and rebuild valid per-clip headers |
| FFprobe packet data/hash | Diagnostic PTS/extradata/payload hash | Expensive text dump; hash is not CRC validation, gate or mux lifecycle |
| Decode/stderr/framehash | Decoder diagnostics, decoded hash | Not encoded-payload identity or automatic all-packet CRC/frame map |
| stdlib parser/writer/CRC | Technically implementable | Coverage, exact CRC, bounded CPU/memory/shutdown and invariants need proof |
| PyAV/binding | libav API without helper process | Native ABI/wheel dependency remains; process isolation changes |

[FFmpeg formats](https://ffmpeg.org/ffmpeg-formats.html),
[CLI](https://ffmpeg.org/ffmpeg.html) and [FFprobe](https://ffmpeg.org/ffprobe.html)
document primitives, not sensor-clock guarantees. Probe features on the actual
installed version rather than assuming latest online options exist in 8.1.2.

The [FFV1 decoder](https://raw.githubusercontent.com/FFmpeg/FFmpeg/n8.0/libavcodec/ffv1dec.c)
checks CRC but includes damaged-frame/concealment behavior. Exit or decoded hash
cannot alone recover encoded integrity. Multiple slices, duplicate PTS and threads
complicate exact stderr→frame mapping; first-error -xerror cannot enumerate all
anomalies. [Encoder level-3 behavior](https://raw.githubusercontent.com/FFmpeg/FFmpeg/n8.0/libavcodec/ffv1enc.c)
supports the reviewed ec1 assumption, not every future build.

A possible C-free candidate uses persistent FFmpeg/live Matroska → bounded stdlib
incremental single-video subset parser → gate → per-clip timestamped writer →
FFmpeg → existing finalization. It must support or explicitly reject Tracks,
CodecPrivate/timebase/color/SAR, Cluster/Block/lacing, preserve order/PTS/DTS/
duration/gaps/keyframe starts and never substitute receipt time. FFprobe payload
extraction plus exact Python CRC is possible but hex/text costs and full error
mapping must be measured; shared EBML parsing expands custom container code.
Conformance/shadow comparison and measured deadlines are prerequisites, not proof
of an already drop-in replacement.

All alternatives retain bounded queues/visible overflow, no silent recorded loss,
fixed clip mode, one combined FPS/spatial barrier, passthrough time, bounded EOF/
shutdown, hard source/output fences and warning publication. Removing C proves
neither faster execution nor less memory.

## 8. Portability boundaries

Ubuntu USB validation is limited to its tested environment, not arbitrary stock
Ubuntu FFmpeg. ARM64 USB is plausible but needs target build/ABI/endian/codec-ID,
CPU/storage/mode/timing acceptance. Historical raw yuv422p estimates of 553/369 MB/s
at named source modes exclude copies/output and do not establish Pi 120/200 FPS.
MJPEG reduces idle encoding, not recorded FFV1 cost. Legacy raspivid/H264/mkvmerge
is a different contract, not this FFV1/PTS/CRC CSI adapter.

Windows Full portability work includes:

- Replace hardcoded V4L2/default timestamps with qualified DirectShow discovery,
  mode/readback and clock provenance, not an assumed equivalent PTS domain.
- Replace POSIX pass_fds with validated handle inheritance/standard handles/named
  pipes; replace pipe select with Windows-capable I/O. os.set_blocking alone is
  insufficient.
- Replace killpg/SIGTERM/SIGKILL groups with bounded cancellation and owned child-tree
  containment, for example Job Objects.
- Separate GNU time, strace/prlimit and /proc diagnostics from portable runtime.
- Handle exe suffixes, binary stdio, resource hooks, Unicode paths, matched DLL
  loading and MSVC/MinGW toolchain differences.

See [subprocess](https://docs.python.org/3/library/subprocess.html),
[select](https://docs.python.org/3/library/select.html),
[FFmpeg devices](https://ffmpeg.org/ffmpeg-devices.html) and
[Windows toolchains](https://ffmpeg.org/platform.html). A toolchain cannot
implicitly port application I/O.

## 9. Architecture decision

[The decision matrix](VRECORDER_NATIVE_DECISION_MATRIX.md) compares retaining both,
replacing only bridge/CRC, replacing both, and a platform interface with native
Linux first. Choose the last, initially retaining both helpers: integrity and
frame/PTS accounting precede portability/maintenance/install simplicity. A later
replacement requires conformance/shadow evidence, not automatic nominal timing or
decode-only fallback.

The interface should return codec context, exact timestamped packets, bounded
write/drain and checked shutdown/failure results. The platform adapter owns I/O,
polling and cancellation; the CRC interface returns a versioned structured
packet/slice report. Session/gate/TransitionEngine/finalization/policy stay shared.

## 10. Installation and redistribution

Select dependencies per component. Analysis-only needs no capture/GUI/native
stack; analysis/capture-usb/vrecorder-native were suggested extras names, not
implemented package extras. Use the [current installer](../installation/SCIENTIFIC_IMAGING_APPS.md)
with existing environments, not an additional installer implementation.

Ubuntu native build requires C compiler/pkg-config/libavformat/codec/util headers,
matching runtimes and FFmpeg/FFprobe/V4L2 tools. A selected separate prefix must
supply coherent CLI/headers/pc-files/libraries. Python venv isolation and a CLI
version alone do not establish native linkage. OpenCV/CUDA is not a universal need.

The existing build.sh embeds pkg-config's absolute libdir rpath and builds
in-place; the application installer runs it in staged payload. Local target builds
need stable prefixes and explicit preflight. ARM64 must never receive x86 ELFs.
Windows Full would need a completed platform port plus matched SDK/DLLs and
architecture/version/hash/license evidence. A future prebuilt bundle needs its own
license/SBOM review. Sources/build recipes belong in Git; generated helpers and
third-party SDK environments do not enter the proposed source release.

## 11. Conformance and acceptance plan

These are test requirements, not a claim they all ran in the historical review:

1. Preserve the runner/environment and report pytest/subtests separately. The
   reported historical baseline was 1076 +242; do not weaken expectations.
2. Golden Info/Frame/endian/ABI/context vectors; partial reads, magic/version,
   missing PTS, oversize/EOF/keyframe/EPIPE/empty gate.
3. Synthetic accepted=FFV1=.pts counts, independent origins, variable intervals,
   gaps/duplicates preserved, decreasing PTS rejected; FPS/ROI/combined barriers,
   no boundary for preview-only.
4. CRC header/multiple slices/one-frame dedup, >20 slices/full frame map, broken
   footer/read errors, ec profile, bit ordering and status-byte limitations.
5. Live-FFV1→candidate-FFV1 SHA/PTS/count equality; MJPEG→FFV1 intentionally changes
   payload and is not the equality comparison.
6. Usable corruption 1/3611,1%,20% publishes warnings and retains timing while
   programs continue. Header/container/commit/source errors are hard failures.
7. Inject overflow/stall/helper/encoder death/write/close/trailer/remux/metadata/
   timeout failures; retain evidence, fence new gates and reap owned processes.
8. Platform binary newline/Ctrl-Z/Unicode/cancellation/child-tree tests; ARM64 local
   compile/load and matching golden vectors, camera-free capabilities first.
9. Shadow replacement against current backend with synthetic/offline packet,
   timestamp/context/CRC-map equality and measured CPU/RSS/queue/deadline results.

Example software checks, after selecting a matched toolchain:

```sh
cd /path/to/scientific-imaging/apps/capture/usb
sh vrecorder/native/build.sh
python -B -m unittest tests.test_session tests.test_session_failures \
  tests.test_integrity_policy tests.test_integrity_publication \
  tests.test_camera_program_video_adapter
python -B -m pytest tests
```

Record compiler/SDK/architecture/hash, actual runner/plugins/counts and elapsed
time. Probe FFV1/Matroska/tee/fifo/cues_to_front/fps_mode/stats_enc_post support;
an arbitrary minimum version is not a feature qualification.

Separate bounded hardware acceptance covers real FOV/ROI, preview/motion isolation,
idle→record→idle→record, capture:false/same-mode phases, supported FPS restart,
manual/auto stop, source readback/count/PTS/integrity/publication and cleanup.
ARM64 uses target advertised modes; Windows additionally needs DShow timestamps,
controls/GUI/tree cleanup; CSI needs sensor-domain evidence rather than a USB rerun.
Keep short acceptance bounded (typically 2–5 minutes). Long cue/index/RSS/disk/
timeout-growth soak is a separately planned release gate, not an automatic task.

## 12. Remaining limitations

- No proven introduction commit, C-free equivalence or measured replacement speed.
- v3/ec1 assumption and missing error_status interpretation are explicit limits.
- Bounded transport does not imply constant finalization RSS; bad-frame JSON and
  mux indexes can grow, with ARM64 budgets requiring measurement.
- Publication is ordered atomic file operations with JSON last, not a power-loss
  atomic multi-file transaction. A later failure can leave video without success
  metadata; live.mkv retention must be budgeted separately.
- Historical “Lab-only FFV1 NUT”/threshold-veto comments are not the current policy.
- Absolute prefixes, executable checks and numeric libav ABI need target preflight.

## 13. Source references

All paths below are relative to `apps/capture/usb/`; historical line numbers can
move. Inspect functions rather than relying on private external report paths.

| File / component | Evidence |
|---|---|
| vrecorder/native/packet_bridge.c | Info/Frame/read_exact, demux, mux/main, endian/resource/trailer handling |
| vrecorder/native/ffv1_crc.c | main/slice scan, profile assumption, complete frame positions, detail cap |
| vrecorder/native/build.sh | C11/pkg-config/libav/rpath |
| vrecorder/session.py | read_exact/BudgetQueue/MuxWorker/RecordGate finalization, capture_command, Session open/FPS/close |
| vrecorder/finalization.py | packet_manifest/manifest_rows/compare_manifests/check_crc/validate_candidate |
| vrecorder/preview.py | command/RawReader/gui_worker, pipe/FIFO/isolation |
| vrecorder/runtime.py | legacy command/finalize/record and pts_rows/extract_pts |
| vrecorder/session_cli.py | defaults/configure, analysis/preflight |
| tests/test_session.py, test_session_failures.py | native/session/payload/failure/transaction coverage |
| tests/test_integrity_policy.py, test_integrity_publication.py | frame counting and warning-publication regressions |
| tests/test_camera_program_video_adapter.py | phase barriers and warning/hard-failure distinction |

## 14. Historical implementation direction

The proposed first pass was component dependencies/preflight and camera-free
native protocol conformance, preserving source/PTS/publication behavior. Platform
transport extraction and Windows/ARM64 VALIDATED status require their own evidence.
This document does not request or implement a new development cycle.
