# Camera / tlcam USB hardware acceptance

Date: 2026-10-11, Europe/Helsinki. Production: `${PRODUCTION_ROOT}`.

## 1. Executive result

READY for this bounded development gate. Real ELP still capture, preview, publication, original-grid timelapse, timing classifications and graceful release passed. No production source, tests or configuration changed. No vrecorder run, hardware fault injection or soak. Evidence: `${EVIDENCE_ROOT}/camera-tlcam-usb-acceptance-20261011/`.

| Check | Result |
|---|---|
| Camera identity/mode/readback | PASS |
| camera-usb preview/status | PASS |
| camera-usb three successive snapshots | PASS, twice (six images) |
| Same owner between shots / Q exit | PASS |
| tlcam original grid and later captures | PASS |
| Sub-ms ON_TIME classification | PASS |
| Naturally delayed first cycle | PASS, published with warning |
| Timing metadata and image correspondence | PASS |
| tlcam quit/y and graceful interrupt | PASS |
| Image decode / geometry / publication | PASS, 48 images |
| Source and output-lock release | PASS |
| Optional failed-shot / induced DELAYED / MISSED | SKIPPED: no established safe runtime induction |
| Robustness/timing smoke | PASS, 59/59 |
| Protected production files | PASS, all 375 unchanged |

## 2. Environment

Host niobium; Linux 7.0.0-38-generic x86_64, glibc 2.39. Precheck 2026-10-11T21:13:15+03:00. Python 3.14.7; OpenCV 5.0.0. Python `${CONDA_PREFIX}/bin/python`; PATH begins with its bin directory. Runs use `-B` and PYTHONDONTWRITEBYTECODE=1. DISPLAY=:1. No environment, system, kernel or driver modifications. `precheck.txt` contains mode/control enumeration and initial fuser output.

## 3. Camera identity

ELP Global Shutter Camera: Global S; VID:PID 32e4:5234; serial 2601240001. Capture node `/dev/video0`, sibling `/dev/video1`. Production discovery and current V4L2 enumeration used. Initial and final `fuser -v /dev/video0 /dev/video1` found no owner. No unrelated process was terminated.

## 4. Selected hardware mode

Both apps: advertised 1280x720 MJPG @30 fps, full FOV. Preview requested on, width640, target10 fps, view fov. Source readback matches 1280x720/MJPG/30. Manual exposure2 ms for initial runs, 20 ms for final visible-image runs; gain0, AWB automatic. Readback exposure_time_absolute20/200 respectively and V4L2 auto_exposure1 (manual menu value). No high-rate video acceptance.

## 5. camera-usb commands/tests

Exact argv, working directory, GUI keys and elapsed times: `camera-run.json`, `camera-retry-run.json`, `camera-visible-run.json`; their separate console logs preserve all attempts. Normal launch used `--output-dir ... --no-datetime-dir --name camera-acceptance --prefix img --digits 4 --start 1 --format png --fov --preview --preview-width 640 --preview-fps 10 --preview-view fov --no-fullscreen --text --no-csv`. WD camera.json supplies identity/mode/controls. S requests status; three Space presses request shots; S then Q ends normally. GUI automation uses normal X11 key ingress, not application injection.

First harness attempt focused the window-manager decoration, so keys did not reach the app. Classified A (test setup); timed out after16.66 s, graceful SIGINT exit130, no shot. Correcting harness focus to the Python client window produced successful runs12.26 s and12.82 s, both exit0. No application fix.

## 6. camera-usb snapshots/results

`camera-retry/outputs` and `camera-visible/outputs`: each contains img0001.png..img0003.png, three corresponding usbcam snapshot JSONs and a closed camera-usb log. All images decode at1280x720, metadata SHA-256 matches image bytes, numbers/attempts1..3, failed_shots0. Readback stream verified in every snapshot. No partial transaction artifact. Initial scene very dark; after user notification and a bounded20 ms visibility check, final image shows real textured scene. No readiness/brightness algorithm was added.

## 7. camera-usb preview/status

Real mapped GUI screenshot `camera-preview.png` shows source image, READY and FOV saving/view state. S output contains SOURCE/PREVIEW/SAVING/MOTION/PROGRAM and failed shots0. Preview stayed available between saves and after third save. Display fault=None. No GUI-cadence guarantee inferred.

Non-blocking observation: GUI overlay labels V4L2 raw auto_exposure=1 as “AE Auto”, although this camera's menu/readback and requested settings are manual. This is existing cosmetic wording; authoritative config/readback retains requested exposure and raw control values. No UI cleanup made in this acceptance pass.

## 8. camera-usb stop/cleanup

Successful runs exit via Q (`Exit: preview exit event`), exit0. fuser samples show one unchanged owner PID across readiness and all shots (3131395, then3132398 in separate executions). It disappears after exit; final fuser empty. Saved images/metadatas remain intact. The failed harness's SIGINT also released owner3131050. No forced kill.

## 9. tlcam commands/tests

WD camera.json plus tlcam.json (schema_version1.0, program tlcam-usb.py), preview on/fps10/width640/fov, interval1 s, auto start. Launch uses the same output/number/format/FOV/preview arguments plus `--no-interactive --auto-start --interval 1 --duration 45 --no-motion`. The45 s limit is a safety cap; neither run reached it. Exact argv in run JSONs.

Initial setup rejected an unsupported app-config `motion` group before opening camera (categoryB). Removed only from lab test config; existing `--no-motion` used. First actual run31.33 s: status overlay consumed first quit character, so harness later used graceful SIGINT;28 images, exit0. Final harness explicitly closes status overlay before quit/y:18.00 s,14 images, exit0 and `quit confirmed: OK`. No runtime defect or code change.

## 10. tlcam grid verification

Both actual runs: timing_id1, grid_origin_s0, public cycles1..N, target=(cycle-1)*1 s. Targets exactly0..27 and0..13; no origin reset, renumbering or completion-based rescheduling. First-cycle delay did not shift subsequent targets. All image rows statusOK with unique corresponding filenames. No missing/dropped or catch-up burst. Completion/write latencies remain separate from targets.

## 11. Observed lateness statistics

| Run | Images | First-cycle lateness | Later min/max | Later median |
|---|---:|---:|---:|---:|
| tlcam-retry,2 ms |28|16.600248 ms|0.091374 /0.189943 ms|0.127433 ms|
| tlcam-visible,20 ms |14|16.900779 ms|0.080947 /0.159314 ms|0.122488 ms|

These are application acquisition-dispatch differences, not sensor exposure-start timestamps. Short run observations are not hard real-time/performance guarantees.

## 12. ON_TIME classification

Tolerance0.001 s. Every later sample is ON_TIME (27 and13). Both first samples genuinely exceed tolerance, are DELAYED, publish normally and increment timing_warnings1. Both final sessions correctly `completed_with_warnings`, not falsely clean or failed. No sub-ms sample classified DELAYED. Stored actual times are not rounded onto targets.

## 13. Timing metadata verification

Images CSV includes cycle,timing_id,scheduled_s,capture_start_s,lateness_s,relative_lateness,timing_classification,lag_trend,B,latest_start,filename/status. Dedicated timing CSV contains target/origin/interval, wake/dispatch/request time, receipt/acquisition completion, preparation/encode/write durations and previous-cycle completion. Timestamp basis `application_acquisition_dispatch`. First previous-cycle completion is null. No fabricated sensor timestamp.

B=exposure_s+1/30:0.035333333... s and0.053333333... s. G=.001 s. For both1 s grids latest_start=target+.5 (half-interval bound wins). Every successful dispatch precedes its latest_start. `check_outputs.py` verifies exact grid, formulas, classifications and CSV/image correspondence; `output-check.json` contains statistics/session summaries and image hashes.

## 14. User-stop behavior

Final run quit/y finishes the current protected image then reports `Capture ended: requested`,14 images, failed0,dropped0. JSON ended_at,stop_reason=requested,counters and CSVs finalized. Earlier real run also validates existing graceful interrupt, retaining28 images. No partial image, burst or corrupted final output observed.

## 15. Optional DELAYED test

No deliberate delay injected: no established safe debug mechanism, and no new feature/kernel/load trick introduced. Natural startup dispatch supplied two useful real DELAYED observations: both published, warning visible, later samples return to original grid. Synthetic boundary equations remain authoritative.

## 16. Optional MISSED test

SKIPPED. No safe existing deterministic induction identified; no unplug/storage damage/clock manipulation. Existing fake-clock capture-window tests cover expiry, equality, bounded ranges, no catch-up debt and cycle provenance. No hardware MISSED claim.

## 17. Process cleanup

Run JSONs preserve fuser samples/owner IDs and confirm sampled owner processes no longer exist. Final `cleanup.json` stores full ps plus empty fuser results; no camera-usb/tlcam-usb application remains. Tlcam child owners3131943/3132678 gone. `.tlcam.lock` is an intentional persistent lock inode, not a partial image: nonblocking exclusive flock succeeds after both runs. No relevant orphan/zombie found. Sequential camera then tlcam launches demonstrate device available to next application.

## 18. Files/artifacts created

All test configs, images, run/console logs, screenshots, image checks/hashes, environment/process checks, before/after manifests and harness scripts live in the lab evidence directory. Exact source config paths and hashes also preserved by application metadata. Six camera images plus42 timelapse images (48 total). No roi.json; explicitFOV used, camera ROI NOT_FOUND and tlcam ROI DISABLED are truthful. No canonical config altered. This report is the only production addition.

## 19. Source/test changes

ZERO. Only lab harness/config corrections. All375 preexisting production files hash-identical, including protected program/Coordinator/motion/Scheduler/vrecorder/readiness/PTS/playback/native/ROI/config and historical/reference files. Manifest excludes bytecode. No Git/release/deploy operations.

## 20. Regression

Authoritative prior full baseline1076/1076 PASS retained. Since no source/test change, no full rerun by ritual. Post-hardware focused smoke: `test_robustness_policy` + `test_tlcam_capture_windows`:59/59 PASS,0.310 s, zero skips, `focused-smoke.log`. Output verification passes; first checker mistakenly treated persistent .tlcam.lock as a partial file, corrected checker to verify its released flock instead.

## 21. Limitations

No induced shot error or MISSED hardware cycle; synthetic tests cover those semantics. Dark initial scene cannot establish scientific quality; visible final scene confirms obvious capture function only. Existing AE overlay wording described above is non-blocking. No disconnect/reconnect, motion/program, ROI campaign, video, other platform or long-term endurance acceptance. Startup delay remains visible rather than hidden. Preview target rate is not measured GUI cadence.

## 22. Exact next step

LOCAL GIT REPOSITORY / GITHUB FOUNDATION plus documentation consolidation in a separate pass. Do not start RPi or reopen vrecorder feature development here.

CAMERA/TLCAM USB HARDWARE ACCEPTANCE READY
