# VRECORDER native decision matrix

Historical design, 2026-10-13. This compares the Full USB backend at that time;
subsequent LE/CSI implementations are described in
[VRECORDER_LIGHT_EDITIONS.md](VRECORDER_LIGHT_EDITIONS.md). Details and source
references: [native component review](VRECORDER_NATIVE_COMPONENTS_REVIEW.md).
This is architecture guidance, not a new platform acceptance result.

## Decision

Recommend option 5: platform transport/process adapters behind a common contract,
starting with the Linux backend retaining both C helpers (option 1). Scientific
Session, TransitionEngine, finalization and policy stay shared; no parallel mutation
engine is needed.

C itself is optional in principle. The packet gate, original relative PTS,
per-clip muxer lifecycle and complete FFV1 packet/slice-integrity report are not.
FFmpeg supplies codec/mux/demux primitives; the CLI does not automatically supply
this application's gate or complete corrupt-frame-index report.

## Alternatives

Effort is a relative design estimate, not a measured schedule or benchmark.

| Option | Scientific contract / regression risk | Portability | Installation | Effort / performance | Recommendation |
|---|---|---|---|---|---|
| 1. Both C helpers, platform builds | Best preserves existing behavior; low Linux risk | ARM64 target build likely; Windows also needs Python port | Two helpers + matched libav | Small Linux effort, substantial Windows work; existing efficient packet/CRC path | Initial backend for option 5 |
| 2. Remove bridge, retain CRC | High container/gate/PTS reimplementation risk | stdlib parser/writer possible; I/O remains platform-specific | One helper remains | Large effort; copies/CPU/memory unmeasured | Later conformance/shadow investigation only |
| 3. Retain bridge, replace CRC | CLI exit/stderr/framehash not equivalent to all-packet CRC contract | FFprobe/Python CRC possible | Fewer helpers; FFmpeg still required | Medium/large effort; decode/dump may cost more | Do not replace scanner with decode check alone |
| 4. Replace both | Highest timing/CRC/shutdown risk | stdlib + FFmpeg possible, unproven | No custom C build; native FFmpeg remains | Largest effort; no demonstrated performance advantage | Not the first step |
| 5. Common interface, platform backends | Preserve baseline, make invariants explicit | Isolate V4L2/DirectShow and POSIX/Windows I/O | Component/platform dependencies | Controlled phases, no duplicated runtime | Selected direction |

Priority: integrity → timing/frame accounting → validated behavior → portability →
maintainability → installation simplicity. Removing C is not an acceptance criterion.

## Separate component responsibilities

| Component | Actual responsibility | Possible replacement | Reason to retain |
|---|---|---|---|
| packet_bridge | libav demux → timestamped packet wire; fresh Matroska mux per clip; no camera API/encoder | Bounded streaming Matroska parser + timestamped writer → FFmpeg stdin, or binding | Persistent owner, exact gate, codec context and original relative PTS; equivalence not demonstrated |
| ffv1_crc | FFV1 v3/ec=1 header/slice CRC, all bad-frame indices, no pixel decode | FFprobe encoded payload + exact Python CRC/parser; decoder logs are weaker | Slice/frame deduplication, complete positions, independence from decoder concealment; Python throughput unmeasured |

The reviewed persistent Session.open requires both helpers even for preview-only,
where CRC is not run. Analysis OFF does not disable recorded-finalization CRC.
Legacy one-shot and offline playback are separate paths, not Session replacements.

## Full USB platform status at design time

| Target | Status | Requirements |
|---|---|---|
| Ubuntu x86-64 USB/V4L2 | VALIDATED in the earlier tested environment | Matched Python/FFmpeg/libav/toolchain; explicit install/preflight |
| RPi OS ARM64 USB/V4L2 | LIKELY PORTABLE / UNVALIDATED | Target build, ABI/endianness, CPU/storage/mode/readiness/PTS acceptance |
| RPi CSI/libcamera through USB path | UNSUPPORTED | Separate acquisition adapter and sensor timestamp acceptance |
| Windows 11 Full USB/DirectShow | REQUIRES CHANGES | Remove V4L2 command assumptions; port pipe select/pass_fds/process groups/time wrapper; exe/DLL, C binary stdio/resource hooks |

[Python select](https://docs.python.org/3/library/select.html) and
[subprocess](https://docs.python.org/3/library/subprocess.html) document Windows
pipe-select/POSIX pass_fds limits. [FFmpeg devices](https://ffmpeg.org/ffmpeg-devices.html)
and [Pi camera software](https://www.raspberrypi.com/documentation/computers/camera_software.html)
describe acquisition stacks; their existence does not validate this application's port.

## Installation and acceptance gates

1. Analysis tools need only their selected dependencies; camera/tlcam do not inherit
   mandatory VRECORDER helper builds. Full has an explicit native profile.
2. Ubuntu/Pi need matched CLI + libav headers/libraries/compiler/pkg-config and a
   target build. An absolute local rpath is not a relocatable package.
3. A future Windows Full port needs matched SDK/DLL/helpers or a documented
   toolchain. Executable packaging alone does not port acquisition/process I/O.
4. Camera-free protocol/CRC/pipeline conformance precedes regression. The historical
   reported baseline was 1076 pytest cases +242 subtests, not a new run here.
5. Short platform-specific USB hardware acceptance is separate from CSI and from
   later long duration/RSS/index qualification.

Corruption warnings do not veto usable clip publication or change PTS. Hard
source/structure/I/O/finalization/commit errors remain failures. A replacement must
not restore the old corruption-threshold veto.

## Uncertainty

The earliest reviewed native evidence dated 2026-10-09; its introduction commit
was unavailable. Local ignored helpers matched their historical source-delivery
hashes, not portable-distribution qualification. ARM64/Windows Full, Python
performance/equivalence and broader FFV1 assumptions require their own evidence.
No new build, installation, regression or hardware acceptance is implied by this
design comparison.
