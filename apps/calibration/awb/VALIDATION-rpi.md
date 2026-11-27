# Validation — v0.4.2 (2026-10-28)

83/83 host tests PASS, zero skips; compilation and self-test PASS.
Six additional regression tests cover --plot-all flags and preserved TI gating,
-e millisecond conversion, existing defaults, explicit still/optimize/fast mode,
seed help text and grouped D labels. No capture/optimizer/settling changes.
Physical RPi validation of the new CLI/presentation is pending.

The prior v0.4.1 validation follows:

# Validation — v0.4.1 (2026-10-28)

- **77/77 host tests PASS**, zero skips: all 69 v0.4 tests plus eight image tests.
- Self-test, Python compilation and version CLI PASS.
- Lossless ROI PNG decoded and compared pixel-for-pixel with the original ROI.
- Reference PNG checked for native-size equal touching panes, correct same-frame
  gray level and unchanged source pixels.
- Integration test verifies exactly 22 captures: six three-frame evaluations and
  four verification frames. Saving performs no extra capture; metadata and PNG
  correspond to the last verification sample and selected gain command.
- Wrong manual gain metadata is rejected. Auto-image metadata uses actual gains.
- Output filenames match CSV/summary references and the common session stem.
- PNG encoding failure and existing-file protection tested. Numerical results
  survive image failure or interruption during image saving.
- Native-size comparison image visually inspected.

The user has physically exercised v0.4.0 on IMX708 with both settling policies.
The v0.4.1 image-saving addition has not yet been exercised on the Pi. Run the same
command as v0.4.0; confirm two PNGs per completed trial, their relative filenames
in the summary/CSV and matching sample index/timestamp/gains. No new flag is needed.

The following is the retained v0.4.0 validation background:

## v0.4.0 validation background

## Host checks completed

- **69/69 unit tests PASS**, zero skips. All 37 inherited test cases remain,
  with expectations updated for explicit float32 commands and three fresh
  final-simplex measurements. 32 additional tests cover v0.4 behavior.
- `awbgains-rpi.py --self-test`: PASS without camera libraries.
- Python compilation and CLI help/version: PASS.
- Headless rendering tests: basic plots, histogram, Q–Q, normal TI and grayness.
- Offline replot of the user's v0.3 five-trial run: eight basic figures produced;
  histogram/QQ/TI trial analyses correctly skipped for insufficient N.
- Visual inspection: split panes touch, have equal area and preserve aspect;
  markers and captions are outside measured/reference pixels. Gain/CI and
  evaluation/RGB/gain figures have legible labels and legends.
- Frozen regression fixture: original trial 5 / evaluation 47 readbacks. Its two
  old-command samples are rejected; its actual new-command sample is accepted.
- Replay of all 876 objective samples from the supplied 14:17 v0.3 run:
  **108 rejected old-command samples in 54 evaluations** under the new criterion.
  This does not re-run calibration or manufacture replacement measurements.
- The ROI helper is byte-identical to v0.3. Configuration-factory parity,
  same-request pixel/metadata ownership, saturation and timestamp checks remain
  covered by regression tests.
- Plot failure test confirms numerical results remain saved.

Host versions: Python 3.12.14, NumPy 2.3.5, SciPy 1.17.0, Matplotlib 3.10.8;
OpenCV-headless 5.0.0 used only for headless rendering tests. None of these packages
is bundled or installed on the user's Pi by this archive.

## What is not established by host tests

No physical camera, RPi desktop window, target Pi dependency versions or speedup
was tested here. Float32 control identity is supported by libcamera's type and
the supplied metadata; a different backend that quantizes readback differently
will fail closed. A readback match does not prove the ISP/illumination has settled.

The optimizer tests include a known deterministic quadratic minimum, a stale
lucky minimum, noisy final rechecks, periodic refreshes, degeneracy at control
resolution, evaluation/iteration budgets and camera failure/cancellation.
They do not demonstrate a global minimum of a noisy physical color response.

## First Pi acceptance run

1. Keep v0.3 and extract v0.4 into its own directory.
2. Run self-test and start camera 1 with `--capture-mode video --iterations 60
   --gain-xtol 0.002 --distance-ftol 0.1 --plots --grayness`.
3. Select a neutral nonsaturated ROI. Check G view before and during optimization
   and verification. Press G off to make a new ROI selection. Check Escape during
   measurement and normal shutdown; only completed trials belong in statistics.
4. Confirm there is no gain/readback mismatch. Inspect requested/applied CSV fields
   and per-frame metadata, fresh selection D and independent verification D/SD.
5. Check plots and stop statuses. A non-converged noise/drift or budget stop is
   not a software failure or proof of poor calibration; verification matters.

## Settling A/B experiment

Use the same v0.4 version for both policies, stable warmed-up illumination, a
fixed camera/target and explicit exposure, analogue gain, sensor geometry, ROI,
initial gains, frame samples, stopping tolerances and budgets. The measured
v0.3 office setup cannot establish stable illumination.

Alternate `--settling conservative` and `--settling fast` in repeated pairs.
Compare optimization plus verification time, readback waits, gain estimates,
verification D/SD, saturation, actual exposure/gains/CCM/crop and frame timestamps.
Do not accept faster operation only because the convergence flag becomes true.
Do not switch the default settling policy based on host tests.

The two-frame policy retains command latency and exact control matching. The
expected removal of roughly 0.13 s per evaluation at about 30 fps is a hypothesis
from the probe, not a measured v0.4 speedup. Periodic rechecks add measurements;
compare total trial durations as well as time per evaluation.

## Optional statistical analysis

Start with the descriptive trial/gain/D plots. For sufficient trials and reviewed
stable illumination request histogram, QQ and normality analyses explicitly.
TI additionally requires --stable-light and N>=30. These are application policies,
not proof of normality or independence. A normal TI is explicitly approximate
(Howe); Student t mean CIs remain unchanged for all N. No old histogram-MSE
"perfect gray" threshold or normality guarantee is imported.
