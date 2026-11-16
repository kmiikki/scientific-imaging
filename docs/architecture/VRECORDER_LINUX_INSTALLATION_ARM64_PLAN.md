# VRECORDER: Linux installation and Raspberry Pi OS ARM64 plan

Historical design, 2026-10-13. The subsequent
[application installer](../installation/SCIENTIFIC_IMAGING_APPS.md) implements the
current lifecycle. This page preserves portability/build requirements; historical
priorities and proposed interfaces are not new implementation tasks or acceptance.

## 1. Decision and platform priorities

The design prioritized Ubuntu x86-64 and Raspberry Pi OS ARM64 USB/V4L2. Both retain
packet_bridge/ffv1_crc, persistent ownership, packet timestamps, independently
finalized clips, program phases, controlled FPS/ROI boundaries, bounded queues and
visible failures. Pi may qualify slower modes, never weaker correctness.
CSI is a separate acquisition path. Windows LE/full porting must not drive an
unrelated rewrite of Linux Session/TransitionEngine/Coordinator. A future common
backend interface is not a prerequisite for application installation.

## 2. Source and native identity

The relevant source is `apps/capture/usb/`. The historical reported baseline was
1076 pytest +242 subtests, not a new ARM64/install result. Local generated helpers
were ELF64 little-endian x86-64, requiring libavformat.so.62/libavcodec.so.62/
libavutil.so.60/glibc and an absolute developer-environment RUNPATH. They are not
portable distribution artifacts. Never copy x86 binaries to ARM64 or mask an ABI
mismatch with library-name symlinks.

build.sh uses cc/C11/-O2/-Wall/-Wextra and pkg-config's three libav libraries,
building in-place and embedding libavformat's absolute libdir. The recipe alone
does not produce a compiler/SDK/architecture manifest or prove matched CLI/SDK.
Session's helper-presence check is not loader/architecture/protocol acceptance.
Use the current installer's selected-prefix build/preflight without changing
recording logic.

## 3. Component dependencies

| Profile | Python / GUI | Runtime | Build |
|---|---|---|---|
| Ubuntu USB Full | Existing requirements: numpy>=1.24, OpenCV>=4.8, Pillow>=10; qualify actual versions | FFmpeg/FFprobe, V4L2/uvcvideo, v4l2-ctl, udevadm/sysfs, GNU time, matching libav/helpers | C11, pkg-config, libavformat/codec/util headers/libraries |
| Pi ARM64 USB Full | Same functional profile with target packages | Target Linux/libav/ELF/USB permissions | ARM64 compiler/SDK |
| Camera / tlcam USB | Their own capture/GUI requirements | Selected control/FFmpeg paths | No mandatory Full helper build |
| Windows LE | Compatible Python/HighGUI/NumPy/shared modules, optional headless use | FFmpeg/FFprobe/DirectShow and shared PowerShell/.NET COM helpers | No project C build or Linux SDK |
| Analysis-only | Selected tool dependencies | No automatic capture requirements | No Full build |

requirements.txt is a shared minimum, not a locked platform profile. Matplotlib is
conditional plotting; pts_disk imports it conditionally. Pytest/subtest support is
for testing, not every end user. --audit-owner needs strace. CUDA is not a scientific
contract requirement. Default helpers do not directly link libavdevice/libswscale;
experimental storage separately requires libswscale and exact ABI. FFmpeg CLI
still needs the required V4L2/FFV1/filter/tee/FIFO/Matroska features.

## 4. Matched FFmpeg/libav

Select one qualified toolchain: coherent distribution CLI+libav development/runtime
packages, or one approved prefix containing CLI/headers/.pc/shared libraries.
Venv isolation does not isolate FFmpeg/libav. PATH, pkg-config and loader/RUNPATH
can select different installations; cv2's multimedia libraries are not the chosen
helper SDK. Matching version strings/major sonames alone do not prove features or
pipeline conformance. CLI/helper exchange containers rather than C objects, but
codec/color/timebase behavior must pass golden/finalization tests.

[Ubuntu package information](https://packages.ubuntu.com/libavformat-dev) and
[Debian Trixie ARM64](https://packages.debian.org/trixie/arm64/libavformat-dev)
show package availability, not application acceptance. A stock distribution's
FFmpeg family may differ from historical .so.62; do not call it an already
validated replacement.

## 5. Installation/preflight responsibilities

Before measurement, record selected component, OS/CPU/Python/compiler target;
FFmpeg/FFprobe paths/build/features; pkg-config/.pc prefixes/versions/flags;
helper build exits/logs; ELF architecture/endian/hash/NEEDED/RUNPATH; resolved
libraries and camera-free protocol conformance. Missing compiler/SDK is an explicit
install failure, never hidden compilation on first recording. Stage/build/check
before exposing helpers; a failed new build cannot leave an old binary presented
as its result. These responsibilities now belong to the existing application
installer, not another Session or installer architecture.

The following manual system-toolchain example was a proposal, not acceptance of
stock packages. Prefer the documented application lifecycle when using existing
Science/lab314/rpi environments. Replace paths and provision packages through the
host's approved workflow before use:

```bash
sudo apt install python3-venv python3-pip build-essential pkg-config binutils \
  ffmpeg libavformat-dev libavcodec-dev libavutil-dev v4l-utils time
cd /path/to/scientific-imaging/apps/capture/usb
python3 -m venv /path/to/venv-vrecorder
/path/to/venv-vrecorder/bin/python -m pip install -r requirements.txt
# First qualify the selected system or separate FFmpeg toolchain.
# After SDK/CLI/paths are qualified:
sh vrecorder/native/build.sh
file vrecorder/native/packet_bridge vrecorder/native/ffv1_crc
readelf -d vrecorder/native/packet_bridge
readelf -d vrecorder/native/ffv1_crc
```

No universal GPU/CUDA environment or sudo pip. Use normal package management and
verified USB permissions, not world-writable chmod/root camera capture. strace is
unnecessary without audit-owner.

## 6. RUNPATH and binary checks

A local target build in a stable prefix is the initial practical model. Moving or
removing its prefix or changing libav major requires rebuild/preflight. A relocatable
$ORIGIN bundle is a separate licensing/transitive-library/loader/update decision.
Report whether using system-libdir or private-prefix linkage.

file/readelf do not execute the binary. Loader diagnostics apply only to trusted
self-built helpers, followed by actual wire/synthetic FFV1/CRC conformance.
Loading or usage exit 2 proves neither scientific correctness nor a passing run.

## 7. Raspberry Pi ARM64

Require a real 64-bit OS/userland, not merely a 64-bit-capable CPU. Record
/etc/os-release, uname -m, dpkg architecture, Python pointer width and compiler
target; ARMHF/x86-64/ARM64 artifacts are not interchangeable. See
[Pi OS documentation](https://www.raspberrypi.com/documentation/computers/os.html).

Prefer local target builds. Future cross-builds need target sysroot/pkg-config/
loader manifests and actual target tests; never leak host .pc files. Verify
AArch64 ELF, little-endian wire, 80/32-byte static sizes, version and load.
Do not transfer an Ubuntu Python/CUDA environment as a Pi default. Package
availability alone is not regression acceptance. Lite/headless supplies no GUI;
preview needs a qualified HighGUI desktop without weakening recording/PTS/CRC.

Start with a reasonable advertised USB mode and qualify CPU/storage/USB budgets.
Do not disable CRC, hide overflow/drop frames or replace PTS with a nominal grid.
Ubuntu 120/200 FPS results are not a Pi guarantee. CSI/rpicam/libcamera acquisition
is not automatically part of the USB profile.

## 8. Acceptance gates

| Gate | Camera-free | Physical camera |
|---|---|---|
| Dependencies | Imports/compiler/pkg-config/paths/features/ELF/load | Same installation identity |
| Native | Wire ABI/partial/EOF/overflow/error and FFV1 CRC vectors | Same invariant contract |
| Pipeline | Accepted=recorded=.pts counts; nonuniform timing/gaps; payload checks | Identity/mode/control/readback, exposure≤frame period |
| Lifecycle | Independent clips, FPS/spatial/phase barriers, failure fences | Sequential FPS ownership, same-owner spatial, preview isolation |
| Publication | Usable 1/3611,1%,20% corruption warns; hard failures fail | Artifacts/metadata/PTS/cleanup |
| Regression | Existing suite + install tests, runner/counts separately | Bounded target USB qualification |

Timing remains packet/container, first origin zero, 1 ms contract, (N−1)/span and
missing_frames:null absent authoritative sequence. Thresholds alert, never repair/
drop/interpolate data or veto usable corruption. A fresh system/ARM64 install does
not inherit validation. Short hardware runs are separately authorized, typically
30–120 s and at most 2–5 minutes; long resource/duration soak is another release gate.

## 9. Historical order and remaining risks

The proposed order was Ubuntu dependencies/preflight/staged build, ARM64 USB
conformance/regression/short acceptance, other imaging tools, then Windows LE and
possible full Windows/CSI work. Later implementation status is in the current
application/variant guides. No new work order is created here.

Risks include stock SDK/features, prefix relocation, ARM64 Python/HighGUI packages,
FFV1 CPU/disk/RSS, USB mode qualification and incomplete install evidence. Do not
solve them by weakening correctness.

## 10. Repository source evidence

Under apps/capture/usb: requirements.txt; native/build.sh, packet_bridge.c and
ffv1_crc.c; Session open/close/capture_command/finalization; preview.command;
config strict_exposure/prepare_controls/verify_live; pts_disk.analyze_disk;
shared USB discovery/control functions and vrecorder/README.md. Refer to those
functions for the current contract; historical line numbers and private test paths
are not installation dependencies. Source/build inspection, loader/runtime checks
and hardware performance remain distinct evidence classes.
