# Scientific Imaging 1.2.7 verification

## Linux installer and migration

The 1.2.6 installer bundled a broad `apps/` and `shared/` snapshot in every
ordinary Python payload. Changing one Python file changed 73 of the 76 standard
payload identities. Starting with 1.2.7, each application manifest selects its
own entrypoint and declared components. Source files are read and hashed once
per operation. Reused installed files must pass ownership, permissions and
SHA-256 checks before hard linking. An unchanged version also receives a full
installed-file and launcher check.

The Linux controller writes each verified replacement on the target filesystem
before changing its launcher. The journal tracks pending publication and the
previous receipt. The receipt is the commit point. Recovery runs under the same
lock on retry. It completes a verified publication or rolls back when the staged
replacement is unusable. Repair can restore a launcher from verified installed
files or rebuild a missing or damaged managed payload from the selected source.
Foreign launchers, unexpected files and untrusted receipts need review.

An isolated 1.2.6 to 1.2.7 upgrade on a Raspberry Pi 5 preserved the full
76-command standard selection and both installed offline guides. Five applications
were upgraded and 71 moved to compact manifests. The verification was repeated
with the deployed Python installation copied to a temporary prefix. All 76
commands passed diagnostics and their installed `--help` entrypoints ran from
outside the source checkout. A separate read-only plan checked all 77 deployed
commands and reported the optional native preview unchanged. Native preview
0.2.4 passed its own diagnosis on the deployed installation.

## Performance on Raspberry Pi 5

The controlled runs used the same `tr2` Raspberry Pi 5 and a local tmpfs source
and target. The optional native preview, package provisioning and native rebuilds
were outside the timed standard selection. Elapsed time is from the installer.
The one-file fixture appends a comment to `filesampler.py`. The broad fixture
changes the entrypoint of each of the 73 ordinary Python commands in the standard
selection.

| Scenario | 1.2.6 elapsed | 1.2.7 elapsed | Application result |
| --- | ---: | ---: | --- |
| Unchanged source | 10.574 s | 4.096–4.515 s | 76 unchanged |
| One private Python file changed | 102.085 s | 5.342 s | 73 updates before, one after |
| One shared Python component changed | — | 4.527 s | 1 component, 21 dependent payloads, 55 unchanged |
| 1.2.6 to 1.2.7 | — | 13.896 s | 5 upgrades, 71 layout migrations in the test-built prefix |
| 1.2.6 to 1.2.7, separately copied deployed payloads | — | 27.828 s | 5 upgrades, 71 layout migrations. This copy had separate inodes for the legacy shared files. |
| Broad Python patch | — | 6.979 s | 73 updates, 3 unchanged |

Laboratory field runs from a USB stick measured 127.496 s for a 1.2.4 to
1.2.6 update and 11.178 s for a 1.2.6 repeat across 77 entries, including the
optional native preview. No USB mass-storage source was present on `tr2`.
The field observations and the controlled tmpfs measurements have different
storage and selections. A controlled USB versus local comparison remains open.

### Profile of the 1.2.6 path and the replacement

These are inclusive `cProfile` times. Parent and child rows overlap. The profile
adds instrumentation overhead. The 1.2.6 update has 146 shell payload-engine
runs, including 73 removal and 73 installation calls. Those calls include
interpreter starts, child preflight, file copying or linking, installed validation,
launcher publication and cleanup.

| Phase | Observed time on `tr2` |
| --- | --- |
| Source discovery, 1.2.6 | 0.025 s unchanged and 0.026 s in the one-file update |
| Source snapshot, 1.2.6 | 0.134 s unchanged and 0.137 s in the one-file update |
| Source reads and process-local SHA-256, 1.2.6 | 0.050 s and 0.015 s unchanged. Repeated reads and hashes in the Python parent increased these to 3.292 s and 0.523 s in the one-file update. |
| Manifest and payload preparation, 1.2.6 | 0.584 s unchanged, including 0.396 s copying scratch trees. The one-file update copied 2.896 s of scratch and rollback trees. |
| Runtime dependency probes | 7.720 s for ten interpreter runs in the 1.2.6 unchanged path, compared with 4.419 s for the grouped probes in the 1.2.7 profiled repeat |
| Validation of installed trees | 1.441 s unchanged and 2.645 s for the one-file update in 1.2.6, compared with 0.179 s in the 1.2.7 profiled repeat |
| Ownership and scratch cleanup, 1.2.6 | 0.360 s for 73 receipt writes and 0.481 s for Python-side scratch cleanup in the one-file update |
| Launcher registration, linking and cleanup inside the 1.2.6 engine | 89.459 s combined for the 146 engine runs. The 1.2.7 Python controller publishes in-process. |
| Offline documentation registration | Below 0.001 s on the isolated prefix, where the system application-menu write is skipped |

The no-change run remains above the preferred three-second target. Import checks
in two distinct scientific runtimes account for most of its time. Local source
asset reads and hashes account for approximately 0.091 s in the profiled 1.2.7
repeat. Manual file version comparison by itself would miss damage.

## Recovery regression tests

The isolated tests inject missing source files, an I/O read error, low capacity,
a keyboard interrupt, a failed payload write, an ownership receipt write error,
and a launcher replacement error. They also kill the installer while writing a
stage, after payload publication, after launcher publication and after the
receipt commit. Each retry verifies the selected application and leaves one
owned release. Missing and corrupted files can be repaired, while foreign
launchers and unexpected files survive. Forced process termination exercises the
journal boundaries. Physical power-loss and USB-eject tests remain open.

## Raspberry Pi desktop

An ordinary user ran `05-desktop.sh` twice with a localized XDG desktop folder
containing spaces. Launching the installed desktop entry on Trixie opened a
terminal in a new experiment directory. The test created and entered two
subdirectories and opened `spi` twice in the same shell. A separate interactive
test verified Unicode experiment names and actual ROI conversion output in the
selected working directory. Both PDF shortcuts opened the correct files in
Evince after a software update with the source directory unavailable. This
also exercised the reader selection on a desktop where PDF files are associated
with GIMP.

## Camera and display verification

`tr2` enumerated CSI index 0 as IMX708 and index 1 as IMX477. The operator
identified the HQ module as NoIR. A Logitech C920 was present on USB. The camera
readback tests recorded exposure time, analogue and digital gain, white balance,
frame duration, and `SensorTimestamp` from completed requests.

The brightness check compared the center half of the same view in both streams.
The script measured mean OpenCV gray values over this region and kept full
exposure metadata for the preview and still requests. It made two independent
starts per sensor at 8 ms and 24 ms with fixed gain 2, switched to automatic
exposure, and then requested 20 ms. Automatic frames changed as the controls
converged. Comparing a previous displayed frame to the saved frame therefore
included an exposure change. With synchronized main and lores, the difference
was small and consistent with stream processing. The 12 verification pairs
gave the following maximum absolute differences in mean gray value.

| Sensor | Synchronized preview vs. still | Earlier live vs. captured still during automatic exposure |
| --- | ---: | ---: |
| IMX708 | 0.189 DN | 6.905–8.633 DN |
| IMX477 HQ NoIR | 0.214 DN | 5.342–7.374 DN |

Manual requests of 8, 20, and 24 ms produced approximately 7,986–7,992,
19,979–19,980, and 23,976–23,986 µs across the sensors. The 24 ms series
included manual red and blue gains of 1.5 and 2.0. All 12 stills used sensor
timestamps later than those of the previous live preview. The paired preview
comes from the same completed request as the still. Saved image values retain
the camera's capture processing. The physical scene used ambient lighting
and no separate irradiance reference.

CamPreview RPi was exercised on IMX708 at 1280 × 720 and IMX477 at 1024 × 768.
Exposure and gain were set separately and verified in each camera's readback.
Returning to automatic exposure retained manual gain. Both preview sessions
closed with the keyboard. In the short measured sessions the display averaged
28.18 and 26.72 fps, and the final measured delivery rates were 26.74 and
24.98 fps, respectively. A Logitech C920 passed a live start and close in the
USB preview. Its driver-specific controls keep their existing semantics.

Physical Cam-imgcheck display tests used HDMI modes at 1024 × 768,
1280 × 720, and 1920 × 1080. The decorated window fit at each size, including
with the help open. Tests covered help paging in both directions, overlay
visibility, ROI dragging, rotation, and pause. Layout tests also covered
2560 × 1440 and 3840 × 2160 with synthetic work areas. The actual desktop
tested both automatic Qt Wayland selection and explicit XWayland. The retained
help screenshots were regenerated with the application and synthetic images.

## Documentation and platform scope

Both 1.2.7 offline manuals were rendered and reviewed. Editable Word files stay
local. The suite, installer, `spi` and `spi-docs` use 1.2.7. Cam-imgcheck uses
0.3.3, and Camera RPi and CamPreview RPi use 1.1.3. The USB preview continues to
use 0.11.2. Its exposure is configured through existing startup arguments, with
no combined interactive exposure and gain prompt.

Automated checks passed on Linux: 79 installer and desktop setup tests, 16
Windows installer tests, 51 CamPreview RPi tests, 45 Camera RPi tests, 45
Cam-imgcheck tests, and eight sharpness-history tests. An isolated Ubuntu
installation covered `spi`, both guides and ROI applications. Native Windows
desktop and DirectShow verification remain open.
