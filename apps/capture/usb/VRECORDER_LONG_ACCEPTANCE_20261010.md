# Vrecorder long acceptance — 2026-10-10

## Result and scope

**The one physical acceptance attempt FAILED during record1 finalization.**
It was stopped immediately after a genuine encoded-payload mismatch, per the
acceptance stop policy. There was no second hardware attempt, no source fix,
no remux replay, no root-cause experiment and no injected production fault.
Record2 and the remaining preview phases were not run. This is not a 40-minute
memory acceptance PASS. The first production candidate **needs fixes / a separate
follow-up decision** before another long acceptance is authorized.

Production's fail-closed protection behaved correctly: record1 JSON says `failed`,
`files.published` is null, no final record1.mkv or record1.pts exists, and both
live/candidate evidence files remain. Caller exited 1. Capture/demux closed cleanly
with exit 0, no owner_error and no leftover descendants. No completed recording
was committed or silently repaired.

## Exact environment and invocation

Production: `${PRODUCTION_ROOT}`, current top-level candidate,
package version 0.1.0 unchanged. Platform: Linux-7.0.0-38-generic-x86_64-with-glibc2.39.
CPU: AMD Ryzen 9 9950X 16-Core Processor, 32 logical CPUs;
MemTotal:       129425592 kB. Python: 3.14.7 | packaged by conda-forge | (main, Sep  2 2026, 21:08:32) [GCC 15.3.0].
Executable: `${CONDA_PREFIX}/bin/python`. FFmpeg/ffprobe 8.1.2 (the same conda environment),
OpenCV/NumPy versions: 5.0.0 2.5.1.
Free storage at preflight: 2175509929984 bytes. GUI enabled, not headless.
Exact PATH/display environment, FFmpeg build, preflight v4l2 controls and uname
are preserved in `environment.json` and
`command.json`. CWD was the production root.

```sh
${CONDA_PREFIX}/bin/python -B ${PRODUCTION_ROOT}/vrecorder-usb.py --device /dev/video0 --width 1920 --height 1200 --fourcc MJPG --fps 120 --auto-exposure --preview-fps 10 --auto-record --duration 300 --recordings 2 --setup-seconds 600 --output ${EVIDENCE_ROOT}/acceptance/20261010/session --audit-owner
```

ELP identity 32e4:5234, Global Shutter Camera: Global S, serial 2601240001,
/dev/video0. Mode 1920×1200 MJPG @120; AE requested ON and readback auto_exposure=3;
exposure_dynamic_framerate requested/read back=0. Preview requested 10 fps;
normal default MJPEG broker + FFV1 child, stable Matroska transport. No scene,
controls, exposure units, timing contract or camera mode was changed mid-session.

## Timeline and single owner

Planned: 600 s setup / 300 s record1 / 600 s preview / 300 s record2 /
600 s preview, plus production finalization overhead.
Actual Session wall time: **982.936536 s** (16 min 22.937 s).
External harness wall: 986.505745 s including launch/cleanup checks.
Actual events relative to Session origin:

| Event | Seconds |
|---|---:|
| OPEN_PREVIEW | 0.438156 |
| ARMING record1 | 602.041402 |
| RECORDING record1 | 602.042567 |
| FINALIZING record1 | 902.098479 |
| OPEN_PREVIEW after failed clip | 981.815886 |
| CLOSED | 982.936542 |

Record1 active duration 300.055912 s; finalization 79.717406 s. It failed on SHA
comparison, not the 180 s finalization deadline. The observer detected failed
JSON and sent normal SIGINT, allowing the existing safe-close path to finish.

Capture-owner strace covers the whole session: **camera open=1, STREAMON=1,
STREAMOFF=1, camera close=1**. Control/discovery operations are not extra capture
streams. The same owner stayed alive through setup, record1 and finalization.
The native broker and FFmpeg owner return codes are both 0. No child remains.
Trace: `owner-strace.txt`.

Preview displayed/received 9559 frames, with GUI exit 0, no reader error and
slot capacity 1. During finalization the displayed counter advanced 8774→9549;
preview therefore continued during the blocked stop/finalize operation and after
failure until safe close. Record2/between-records-long/final-preview-long behavior
was not exercised because of the required early stop.

## Resources and queue bounds

External sampling covered the entire attempt including finalization: 984 samples,
mean interval 0.999985 s, min 0.985736 s,
max 1.009755 s. All production descendants were tracked
with RSS, FD, mmap, thread count, state and PID/start identity. Sum-RSS can count
shared pages more than once; it is not physical PSS.

| Phase | Samples | Median sum RSS MiB | Peak sum RSS MiB | Median FDs | Median maps | Median processes |
|---|---:|---:|---:|---:|---:|---:|
| setup | 602 | 847.14 | 847.38 | 65.0 | 4558.0 | 7.0 |
| record1 | 300 | 1051.70 | 1052.14 | 77.0 | 5694.0 | 9.0 |
| finalize1 | 80 | 890.61 | 903.93 | 71.0 | 5143.0 | 8.0 |
| post_record1_preview | 1 | 848.20 | 848.20 | 65 | 4566 | 7 |

Startup first sample was 27.30 MiB before loading the session. Settled setup was
~847 MiB, recording ~1052 MiB, overall peak 1052.14 MiB.
The single post-record preview sample was 848.20 MiB, then all session processes
exited. That single post-record sample is not a long return-to-baseline test.
Per-role median RSS (wrappers/tracker are separately retained in the raw log):

| Role | Setup MiB | Recording MiB | Finalizing MiB | Post-record MiB |
|---|---:|---:|---:|---:|
| parent/session | 282.04 | 283.05 | 283.20 | 283.25 |
| capture-owner | 223.72 | 223.72 | 223.72 | 223.66 |
| preview-GUI | 298.99 | 298.99 | 298.99 | 298.80 |
| broker-demux | 23.30 | 23.48 | 23.48 | 23.42 |
| recorder-feeder | not running | 19.80 | not running | not running |
| recorder-encoder | not running | 183.60 | not running | not running |
| finalize-remux | not running | not running | 54.20 | not running |
| finalize-validation | not running | not running | 42.23 | not running |

Settled parent FD count returned 18→18; owner 11→11, GUI 15→15 and broker 4→4.
Parent maps retained 1430→1438 after the first clip; owner 832→832, GUI 1654→1654,
broker 440→440. No monotonically growing FD set or remaining process/zombie was
observed. Zero zombie samples. Recorder/feeder PIDs disappeared after stop;
finalizer/remux/probe PIDs disappeared before session close.

The native demux RSS increased modestly during setup: first/last settled median
23524→24044 KiB, fitted setup trend ~85.1 KiB/min. This is an observed small growth,
not a demonstrated bounded allocation or a proven leak. Parent/owner/GUI settled
medians were stable. Because the run aborted at ~16 minutes, resource boundedness
through the planned 40 minutes and repeated child cleanup is **NOT established**.

Recorder peak queue was 324836 bytes / 2 packets, versus configured 16 MiB / 64.
4450 existing queue samples saw current occupancy 0 (the reader drained between
samples); lifetime peak is the meaningful nonzero occupancy evidence. No queue
overflow was reported. Existing instrumentation does not expose current recorder
queue occupancy during the blocking finalizer; the external resource log still
covers that interval. Preview FIFO bound is 2 packets, latest slot 1 frame;
reader max assembled frame buffer 768000 bytes, zero observed slot overwrites or
publish drops. FIFO internal instantaneous occupancy is not exposed.

## Integrity failure — precise bounded diagnosis

Child succeeded (muxer_returncode=0); finite remux exited successfully with an
empty index error log. Accepted/live/candidate packet counts all equal **36031**;
all relative PTS values are identical. These checks were insufficient to establish
integrity, exactly why payload hashes are mandatory.

Existing live/candidate manifests differ at exactly ONE packet:

- Zero-based packet index **29714**, one-based packet 29715.
- Relative PTS **247.450 s**, payload size **574662 bytes** in both.
- Live SHA-256: `c4bd1c84cc18152326b616a51dfb8256c9748e07d357dab6775eff6580517dd9`.
- Candidate SHA-256: `ca03784ff7839b454f4a3e9c3dad97eae33a154d561cb9a0414069857894e891`.
- Exact production error: `remux payload SHA256/size mismatch at packet 29714`.

The production pipeline stopped at this hash check, before its normal CRC stage.
A single read-only independent FFV1 v3/ec1 CRC scan per retained file then found:

| Evidence file | Packets | Slices | Header CRC | Bad slices | Broken chains/read error |
|---|---:|---:|---:|---:|---|
| live | 36031 | 864744 | 0 | 1 | 0 / 0 |
| candidate | 36031 | 864744 | 0 | 2 | 0 / 0 |

Live has a bad slice at packet **31836**, PTS **265.123 s**, syndrome 1817552261.
Candidate contains that same bad slice, plus a bad slice at packet **29714**,
PTS **247.450 s**, syndrome 1935560927. Both CRC scanners return 1 with empty stderr;
this is a true integrity rejection, not inferred from exit status alone.

Thus live is NOT fully clean in this attempt. There is (a) an additional payload
change on the live→candidate/read-write path, and (b) a shared CRC-invalid payload
already present in retained live evidence. The latter's exact origin (encoder,
transport, earlier storage/write/read, hardware etc.) is **unknown**. SHA equality
for that packet across the two manifests does not make it valid. No exact bit-count
or component root cause is claimed, and no corrective experiment was started.
Confidence in the observed hashes/CRC failure is high; root-cause confidence is not.

No final video or PTS was published; failed JSON and original live/candidate files,
logs and manifests remain. Evidence files have independent whole-file hashes in
`failure-evidence-sha256.json`.

## Cadence and MKV correctness status

These statistics are from the retained LIVE packet manifest, **not** a successful
final measurement recording:

- N=36031; first PTS=0 ms; last PTS=300048 ms; span=300.048 s.
- Measured FPS=(N−1)/span = **120.080787074**.
- Tail-half FPS=**120.080787074**.
- Intervals: 7 ms: 162, 8 ms: 32730, 9 ms: 188, 11 ms: 26, 12 ms: 2916, 13 ms: 8.
- Maximum interval=13 ms; duplicate PTS=0; decreasing PTS=0.

Cadence is close to the previously accepted ~120.08 fps. Rare 7/9/11/13 ms intervals
appear in this longer sample versus the short sample's 8/12 ms; no large gap was
observed. This does not override the integrity failure or identify exact camera
frame drops. The accepted 1 ms container timing contract remains unchanged.

Successful final-MKV duration/Cues/index/full-decode/random-seek/PTS-agreement
acceptance is **NOT RUN / NOT SATISFIED**: there is no published final MKV/PTS.
Record2 has no file. Do not mark the incomplete checks PASS on the basis of
candidate packet count or a partial decode. Read-only header probes on retained live/candidate files exited 0 with empty
stderr. Candidate reports duration 300.056 s and contains Cues/SeekHead; these
container checks do not override its CRC failure. Both streams report yuv422p,
range tv, color_space bt470bg, unknown/unprovided primaries and transfer. Live
is the original streaming container, not an indexed successful final file.
Raw CRC, existing packet manifests, header metadata and first20 brightness are
the limited failure diagnostics performed; no full forensic decode project
was opened.

## First recorded frame brightness

After safe close, the first 20 frames of retained **record1.live.mkv evidence**
were decoded as full-resolution uint8 BGR24. This is evidence-only diagnostics,
not successful published-input processing or raw sensor photometry. Grayscale
uses OpenCV conversion; no frame was removed, corrected or used for a new gate.

| Metric | Frame1 | Frames2–20 median | Frames2–20 mean | Frame1/median | First20 slope/frame |
|---|---:|---:|---:|---:|---:|
| luminance_gray_mean | 81.963449 | 81.949157 | 81.942206 | 1.00017440 | 0.000888 |
| blue_mean | 81.598734 | 81.592173 | 81.580079 | 1.00008041 | 0.000854 |
| green_mean | 80.742852 | 80.728259 | 80.728715 | 1.00018077 | 0.001843 |
| red_mean | 84.367317 | 84.328091 | 84.334702 | 1.00046516 | -0.000910 |

Gray-mean range over the first20: 81.850444–
82.034702. Frame1 is not noticeably darker in
this clip (ratio ~1.00017); no systematic first-frame conclusion is possible with
record2 unrun or an uncontrolled scene. CSV and full per-frame JSON are retained:
`record1.live.first20.csv`,
`record1.live.first20.json`.

## Playback, regression and source integrity

Production regression before the physical attempt: **357/357 PASS**, 49.630 s.
No production tests or features were added; acceptance helpers are separate
scripts, not part of that production count. No source modification was made to
achieve a test result. Native test builds did not change meaningful tree hashes.

Playback was **NOT RUN**: no completed final clip exists. Failed/live/candidate
inputs were not treated as successful recordings; no override or video export
was used. Playback JSON/PTS/local-gap/serialization acceptance therefore remains
unexercised by this failed run, while existing regression tests remain green.

Before/after production inventory contains 344 entries (pycache/pyc
excluded), identical hashes/targets/types, **zero changes**, including current
source, native binaries, historical/reference trees/ZIPs and root evidence.
The acceptance report itself is a new authorized document; it is not a source
change. Baselines: `tree-before.json`,
`tree-after.json`, `run-state.json`.
No release tag, push, deployment or production-code patch was made.

## Findings, limits and next decision

BLOCKING acceptance finding: genuine encoded-payload/FFV1 CRC integrity failures
in both the retained live evidence and remux candidate. Transactional protection
and cleanup passed their actual exercised failure path, but recording integrity
did not. Small broker RSS growth and retained parent mappings are reported, with
40-minute boundedness/repeated-cycle conclusions deferred because of the early stop.
The GTK atk-bridge `unknown signature` warning appeared once; GUI frame delivery
continued normally. No new timestamp/exposure/preview architecture was introduced.

The exact CRC component root cause remains open. Evidence is preserved; this pass
ends here. A separately authorized follow-up must decide fixes/diagnosis before
another long acceptance. Record2 integrity, long post-record memory behavior,
standalone correctness, playback acceptance and the planned 40-minute completion
remain unmet. There is no RPi/200fps/platform acceptance or production deployment
approval from this result.

Detailed evidence: `failure-diagnostics.json`,
`resource-analysis.json`,
`resources-1hz.jsonl`,
`production-regression.log`,
`production-console.log`.

LONG ACCEPTANCE FAILED
