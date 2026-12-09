# Scientific Imaging 1.2.0 Phase 1 acceptance

**Laboratory acceptance pending** · 9 December 2026

The operator visually accepted the keyboard shortcut typography and layout in
both applications. The overall laboratory status remains **PENDING ACCEPTANCE**
for IMX477 and the applicable USB/UVC workflows.

Baseline `9c4807878ece0` shipped the 1.1.1 Linux installer, Cam-imgcheck 0.1.4,
Camera RPi 1.0, Aspect-ratio ROI 0.16 and cam-preview 0.2.3. The repository has an
untagged source history and independently versioned application entries. This
candidate uses the installer's minor version as the suite version. Cam-imgcheck
is 0.2.0, Camera RPi is 1.1.0 and Aspect-ratio ROI is 0.17.0. The native preview
tested here is 0.2.3. [Changelog](../../CHANGELOG.md)

## Physical platform

tr2 reported Raspberry Pi 5 Model B Rev 1.0, Raspberry Pi OS based on Debian 13.8
Trixie, aarch64 kernel `6.18.60+rpt-rpi-v8` and 4096-byte pages. One CSI IMX708
was detected, with full sensor mode 4608 × 2592 and a nominal 14.35 fps. The V4L2
inventory showed no USB/UVC camera. The baseline was 59.3 °C with historical
throttling bits `0xe0000`. Free space was 27 GiB on the root filesystem and
3.9 GiB on the temporary RAM filesystem.

| Runtime | Python | Camera and image libraries used |
|---|---|---|
| System | 3.13.5 | OpenCV 4.10.0, NumPy 2.2.4 |
| `/opt/lab314` | 3.14.10 | OpenCV 5.1.0, NumPy 2.5.5 |
| `/opt/rpi` | 3.13.18 | OpenCV 4.10.0, NumPy 2.5.5, Picamera2 0.3.39, libcamera 0.8.0 |

This is the IMX708 bench. IMX477 and a different IMX708 module, USB/UVC and
the crpi08 laboratory deployment still lack Phase 1 results.

## SPi01 · Installer write access

**PASS.** A write operation previously reached the ownership directory after
planning. The launcher now checks effective write access before planning a write
or acquiring the manager lock. It identifies the path and suggests sudo for a
root-owned target, a writable target or a read-only plan. On tr2, a regular user
received the immediate error for both `/opt/sci` and a deliberately read-only
temporary prefix. A JSON plan against the latter and a diagnostic of an installed
command also passed as that user. The read-only prefix stayed empty.
Implementation uses `scripts/install/sci_apps.py`.

## SPi02 · Progress and the native build

**PASS.** The previous controller captured the build stream in a log and
displayed progress only per application. On tr2 the candidate emitted a
flushed planning line, per-app and Python prerequisite progress, the existing
apply counter and live Meson/Ninja lines including Ninja's 39 build steps.
The controller prints elapsed time after quiet build intervals. Meson and Ninja
provide their own progress counts. Plan JSON parsed independently from stderr.
A real cam-preview 0.2.3 build took 107.282 s and returned INSTALLED, then KEEP
on the repeat. The existing OS packages supplied every prerequisite.
Implementation uses `scripts/install/sci_apps.py`.

## SPi03 · Installer time and payload

**PASS on tr2.** Both runs used the same Pi, Python environments and disposable
prefixes on `/tmp` tmpfs. Scope was the standard 74 Python commands. Four
incompatible commands were excluded and the optional preview was measured
separately. CPU seconds sum user and system time, including waited-for children.
Peak RSS is the largest reported process high-water mark, including children
where inherited by the parent, rather than total system or concurrent RSS.

| Operation | Baseline wall / CPU seconds | Candidate wall / CPU seconds | Peak RSS baseline → candidate | Temperature baseline / candidate |
|---|---:|---:|---:|---|
| Plan | 95.636 / 104.320 | 8.465 / 10.316 | 257.1 → 199.0 MiB | 60.4→76.8 / 65.9→71.4 °C |
| Fresh install | 362.687 / 419.191 | 108.284 / 111.047 | 257.1 → 199.0 MiB | 76.8→83.4 / 70.8→81.2 °C |
| Repeat install | 173.738 / 192.477 | 44.299 / 46.418 | 257.1 → 199.0 MiB | 84.0→84.0 / 81.2→82.3 °C |

The baseline showed a current soft-temperature limit during install and repeat.
The candidate showed it at the end of repeat. Starting temperatures differed
and these times describe the RAM-backed test configuration. The wall time fell
91%, 70% and 75% respectively. The CPU times and process counts independently
show the effect of removing repeated work.

Three-app operation profiling used `roi-select-ar.py`, `camera-rpi.py` and
`cam-imgcheck`. Function timing includes nested work and is not additive.
Python starts count successful execs in a separate `strace -f -e execve` run.

| Measured phase | Baseline → candidate |
|---|---|
| Three-app plan and fresh install wall time | 4.297 → 1.647 s and 15.839 → 9.213 s |
| Python process starts in plan and fresh install | 15 → 3 and 93 → 57 |
| Initial runtime and dependency checks during install | 1.250 → 1.504 s in the manager. Two dependency import processes on each side for this selection. |
| Repeated payload interpreter/import probes during install | 12 calls, 8.708 s → 9 calls, 3.347 s. Calls backed by the operation's checked imports are included. |
| Scratch copy and shared data | 788 scratch copies took 0.041 s on tmpfs. One candidate source snapshot of 351 generic files, with checksums, took 0.067 s. |
| SHA-256 inside the payload tool | 5,742 calls, 0.058 s → 4,055 calls, 0.053 s |
| Source and installed tree verification | 16 calls, 1.608 s → 13 calls, 1.078 s. Both include source checks, file lists, installed bytes, ownership and mode checks. |
| Permission checks and ownership record publication | Initial trusted-target check 0.020 → 0.022 s. Write check rounded to <0.001 s. Three records took 0.029 → 0.034 s. |
| Shebang environment discovery and application | 54 → 36 interpreter probe calls. Three approved shebang applications took about 0.002 s in each run, excluding probes. |

The baseline plan's 354.0 MiB consisted of 73 × 5,079,163 bytes plus the
412,494-byte, 32-file Cam-imgcheck payload. The per-app replica consisted of
2,249,089 bytes of the remaining applications, 1,946,396 bytes of USB capture
source, 691,310 bytes of the private Cam-imgcheck bundle and 192,368 bytes of
shared helpers. Copying that private bundle into every generic application
accounted for about 48 MiB. The candidate plan measured 306.3 MiB. Actual
allocated size and filesystem overhead depend on storage.

Shared Python requirements now reuse checked results within one plan or apply
for an identified interpreter. The installer uses a private snapshot and a
read-only import report descriptor. Separate app-local and native checks still
run against their actual payloads. Versioned release trees, manifest hashes,
trusted directories and rollback handling still govern installation. The
standalone Cam-imgcheck manifest retains its private bundle. Generic apps still
carry the apps/shared layout because runtime lookups cross application directories.

The standard install and repeat returned 74 INSTALLED and 74 KEEP. An update from
the baseline prefix returned 74 UPDATED. Its old release paths disappeared, all
74 command links resolved and two unrelated markers survived. Subsequent
individual updates exercised the final display changes in the isolated
prefixes. Diagnostics and the fixture tests exercised foreign and modified
files and rollback after a handled install error. Sudden power loss remains a
separate storage acceptance case.

On the final source, the standard plan took 8.516 s and estimated 321,897,292
payload bytes. The install took 105.384 s and its repeat took 41.219 s. They
reported 74 INSTALLED and 74 KEEP respectively. All 74 relative launchers
resolved to one release tree each. The two camera applications alone included
the font assets. The unprivileged write-access check still failed early, and
the read-only plan succeeded.

Implementation uses `scripts/install/sci_apps.py`, `sci_payload.py` and
`install_sci_apps.sh`. [Lifecycle guide](../installation/SCIENTIFIC_IMAGING_APPS.md)

## SPi04 · FAST, VERIFIED and the display

**PASS on IMX708.** The baseline defaulted to settled main frames. The new
default is LIVE FAST with RGB lores and sampled histograms, clipping and sharpness.
X changes the source and mode label. VERIFIED analyses native RGB888 main pixels
and checks fresh sensor timestamps, post-request exposure start and a sequence
of matching exposure, analogue gain, manual WB and lens readbacks when configured.
The inner verification and full-size analysis account for the longer interval
between frames. VERIFIED is useful for native-pixel analysis and for comparing
the displayed main reference with the next settled still. FAST and VERIFIED live
saves both use the same verified still path. Paused lores saves are identified
explicitly. Real IMX708 mode changes, displayed measurements and capture
inputs ran through the graphical application.
Implementation uses bundled `cam-imgcheck.py` and `imgcheck/gui.py`,
`review.py` and `rpi_still/rpi_still_backend.py`.

## SPi05 · Exposure response

**PASS on IMX708.** The old FAST adjustment requested the new setting promptly
but then waited for settling and full main acquisition and analysis. Both versions
run the same active camera configuration throughout adjustment. The candidate
displays the request over the existing picture and reads actual camera values
from incoming lores frames in FAST. Full still capture retains the existing
manual control verification.

Six alternating shutter changes near 8–10 ms used the same full 4608 × 2592
main and 960 × 540 lores geometry, AG 2, manual WB and focus in an isolated
labwc/Xwayland session. A real Picamera2 callback recorded the first in-tolerance
frame. The UI test injected key events at HighGUI's event loop and timed the first
rendered acknowledgement and matching frame. The figures are median (maximum).

| Mode | Displayed fps baseline → candidate | Key to UI feedback | Key to request | Key to matching camera metadata | Key to matching displayed frame |
|---|---:|---:|---:|---:|---:|
| FAST | 9.96 → 9.76 | 1.65 (3.26) → 7.67 (8.21) ms | 0.44 (0.93) → 0.56 (1.64) ms | 595.64 (599.91) → 602.27 (603.64) ms | 2,994.90 (3,012.03) → 621.67 (678.90) ms |
| VERIFIED | 0.435 → 0.435 | 5.21 (8.97) → 32.74 (45.05) ms | 4.13 (6.66) → 4.79 (6.37) ms | 585.61 (615.37) → 599.89 (604.52) ms | 3,042.57 (3,050.51) → 2,754.88 (2,859.80) ms |

The FAST run used 23.218 → 7.849 s wall, 15.441 → 4.861 CPU seconds and
592.81 → 355.90 MiB peak RSS. Temperature was 63.7→70.8 °C before and 67.0→72.5 °C
after with no current throttle. VERIFIED used 81.196 → 81.837 s wall, 66.659 →
71.923 CPU seconds and 666.08 → 660.07 MiB peak RSS. Temperature was 70.8→81.8 °C
before and 74.1→82.9 °C after, with the current soft-temperature limit at the end.
Candidate VERIFIED timing was recorded before the final typography adjustment.
A separate 300,000 µs physical still read back 299,998 µs.
Implementation uses Cam-imgcheck GUI, Session and private still backend.

## SPi06 · Generic image size

**PASS.** The generic prompts previously required both dimensions. They now
offer 1920 × 1080 on Enter. On tr2 the real application accepted both defaults
and custom 800 × 600, reprompted after three bad inputs and handled an actual
SIGINT at the prompt with exit 130. Implementation uses `apps/roi/editor/roi-select-ar.py`.

## SPi07 · ROI movement steps

**PASS with automated input.** Movement formerly used fixed steps. The position
window displays small and large steps, starts at 1/10 and handles +, - and 0.
Doubling and floor-halving clamp to the valid range. The tr2 window tests
injected ordinary and keypad codes, checked minimum and maximum, reset and
unchanged ROI before movement, and checked a 2 px arrow and 20 px Shift-arrow
move. A real keypad's mapping depends on the display backend.
Implementation uses `apps/roi/editor/roi-select-ar.py`.

## SPi08 · Camera RPi logging

**PASS.** Camera-library INFO output previously obscured user messages.
Normal mode sets a process-local warning threshold and reports the active
settings, help and saves. `-v` keeps the verbose CLI and adds configuration
details. `--debug` includes the backend logs and frame metadata. Three real
headless IMX708 invocations produced the levels and their PNGs. The ordinary
run showed no INFO or DEBUG lines, and an out-of-range setting still raised a
visible error. Implementation uses `apps/capture/rpi/camera-rpi.py`.

## SPi09 · Window help, Pause, Resume and Save

**PASS on IMX708.** Camera RPi lacked window help and freeze/save. Cam-imgcheck
used P for capture and save. Both now show in-window help with ? and use P to
pause/resume preview. Cam-imgcheck uses S for the live, paused and reviewed
save paths, with Space/Enter retained for capture or reference approval. Camera
RPi retains F for fullscreen and Cam-imgcheck retains F for autofocus. The
window decoration is applied to a display copy.

On tr2, the Cam-imgcheck GUI saved one paused 960 × 540 view and three fresh or
reviewed 1280 × 720 stills through FAST, VERIFIED and review. The paused PNG
matched the frozen pixel array and its sensor timestamp. All four PNGs matched
their SHA-256 and sidecar resolution. The VERIFIED and review paths recorded
settled main references with comparison results within bounds on the observed
scene. Camera RPi saved one frozen preview and two main stills, and confirmed
help toggling, resume, fullscreen and windowed mode. GUI keys were automated
through real HighGUI windows and the CSI camera was physical.
Implementation uses `apps/capture/rpi/camera-rpi.py`, bundled
`imgcheck/gui.py` and `review.py`, and the two matching
`camera_shared/camera_preview.py` modules.

## Visual comparison for the operator

**Visually accepted on 9 December 2026** in Camera RPi and Cam-imgcheck.

The previous candidate drew shortcut and action text with OpenCV strokes.
The updated panels use the bundled Inter Semibold (600) and Regular (400)
OpenType faces at 16 px. Shortcuts use `#E8E8E8` and actions use `#B8B8B8`.
Pillow/FreeType supplies antialiased glyph masks. The renderer fits the
measured masks into the existing text slots and caches the masks and static
panels. Turquoise headings, the dark background and separators keep their
original appearance.

The weight comparison isolates Regular, Medium and Semibold labels at one
size and colour. [Side-by-side Inter samples](phase1/shortcut-weight-comparison.png)

### Synthetic window evidence

The screenshots show real HighGUI windows with synthetic camera pixels on
Niobium. On a 1280 × 800 display, the windows were 960 px wide for Cam-imgcheck
and 1100 px for Camera RPi. On a 960 × 640 display, they were 936 and 880 px.
All line breaks and offsets matched across 11,532 group/width combinations
from 160 to 1120 px, and the measured glyph masks fit their slots.

| Application and view | Before | After |
|---|---|---|
| Cam-imgcheck compact commands | [OpenCV text](phase1/cam-imgcheck-compact-before.png) | [Inter text](../cam-imgcheck/live-fast.png) |
| Cam-imgcheck expanded help | [OpenCV text](phase1/cam-imgcheck-help-before.png) | [Inter text](../cam-imgcheck/paused-help.png) |
| Camera RPi compact commands | [OpenCV text](phase1/camera-rpi-compact-before.png) | [Inter text](phase1/camera-rpi-compact.png) |
| Camera RPi expanded help | [OpenCV text](phase1/camera-rpi-help-before.png) | [Inter text](phase1/camera-rpi-help.png) |

### Niobium tests

Cam-imgcheck, Camera RPi and installer suites passed 144 tests. A managed
update in an isolated local prefix used a portable Python runtime for the
package check. Both commands updated from the OpenCV candidate, retained one
runtime apiece and reported `KEEP` on a repeat update. Checks verified both
font weights, their license and the installed command launchers.

### Physical tr2 tests

The typography update was installed over the OpenCV candidate in an isolated
prefix on tr2. Both managed commands passed diagnostics and resolved to their
updated payloads. Each payload contained the two 16 px faces and their license.
The installer left one runtime and one launcher per application.

With the physical IMX708 and a 1280 × 720 main stream, both applications displayed the
guide and completed pause, resume and quit through their real HighGUI windows
in an isolated compositor session. Cam-imgcheck also switched from FAST lores
to VERIFIED main. A FAST adjustment requested 25,198 µs and the displayed
lores metadata reported 25,186 µs. Cam-imgcheck saved a frozen 960 × 540 frame
and three 1280 × 720 images in FAST, VERIFIED and review. The paused PNG
matched the frozen pixels and sensor timestamp. Camera RPi saved a frozen
960 × 540 view and a fresh 1280 × 720 still, then completed three headless
captures with normal, verbose and debug output. All six GUI PNGs matched the
sidecar sizes and hashes. The session used `/opt/rpi` Python 3.13.18, OpenCV
4.10.0 and Pillow 13.0.0 with FreeType enabled. CPU temperature went from
64.2 to 74.1 °C and `get_throttled` stayed at `0xe0000` with no active flags.
The test files and prefix were removed.

### User acceptance

The operator accepted keyboard readability in the compact bars and expanded
help. On the IMX477 laboratory camera, repeat FAST/VERIFIED comparison, manual
focus and WB, and the Save actions with a stable contrast chart. Review the
resulting pixels and metadata. Run the applicable USB/UVC install, launch,
preview, ROI and capture checks with a USB camera before overall acceptance.
[Cam-imgcheck hardware procedure](../../apps/capture/rpi/cam-imgcheck/source/docs/cam-imgcheck/LAITETESTIT.md)

## Final automated regression coverage

| Execution | Evidence |
|---|---|
| Niobium, installer regressions | 58 passed, including ownership, idempotency, rollback, native lifecycle and package integrity. |
| Niobium, simulated cameras and preview | 43 Cam-imgcheck and 43 Camera RPi tests passed. The preview suite had 50 passing tests and one skip. |
| Niobium, project and ROI regressions | 184 passed. The final ROI aspect-ratio smoke test covered defaults, invalid dimensions, step changes and keypad codes. |
| Niobium, simulated Windows packaging | 12 passed. The tests exercise packaging without a native Windows desktop. |
| Niobium, USB regression suite | 1,483 passed and 313 skipped with the FFmpeg helpers compiled in the isolated test tree. |
| tr2, simulated CSI ROI backend | 94 passed with the Pi camera Python environment. |

Niobium totals were 1,873 passing tests, 314 skips and 438 passing subtests.
The suites ran separately to isolate similarly named helper modules. The
physical CSI runs used IMX708. USB regression tests exercised software pathways
and leave the applicable physical USB/UVC checks pending.

## Scope and reproducibility

Use the two source revisions, the same interpreters and new absolute prefixes
under one RAM-backed location. Time `01-install.sh --all --plan`,
`01-install.sh --all` and the repeat of the last command. Collect child resource
usage and `vcgencmd measure_temp` and `get_throttled` around each run. Profile a
separate three-app run to avoid mixing tracing overhead into the wall times.
For camera comparison, use mode 2, 4608 × 2592, 8000 µs, AG 2, WB 1.5/1.5,
lens 1.5 D and the same display backend. Keep the camera and lighting fixed and
alternate exposure up/down. Record each displayed sensor timestamp and the
matching callback and UI timestamps.

Package and application files on tr2 were staged in task-specific temporary
prefixes. Native dependencies were already present. The test image outputs,
build records and temporary display sessions were cleaned up. Persistent writes
were confined to the project repository. Timelapse and recorder long-run
performance and thermal behavior remain outside Phase 1.

## Result summary

| Item | Status | Remaining acceptance |
|---|---|---|
| SPi01 | PASS | |
| SPi02 | PASS | |
| SPi03 | PASS | Measurements apply to the tr2 configuration above. |
| SPi04 | PASS on IMX708 | Layout visually accepted. IMX477 native-pixel and target checks pending. |
| SPi05 | PASS | IMX708 timing verified on tr2. |
| SPi06 | PASS | |
| SPi07 | PASS | The physical numpad and target display backend can be checked during acceptance. |
| SPi08 | PASS | |
| SPi09 | PASS on IMX708 | Keyboard presentation visually accepted. IMX477 capture and pause/review workflow pending. |
| Phase 1 on IMX477 or USB/UVC | NOT TESTED | Requires the corresponding available camera. |
| Release 1.2.0 | PENDING ACCEPTANCE | IMX477 and applicable USB/UVC laboratory results. |
