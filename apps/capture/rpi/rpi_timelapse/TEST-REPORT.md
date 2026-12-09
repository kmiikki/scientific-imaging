# Raspberry Pi timelapse validation history

The [Phase 2 acceptance report](../../../../docs/testing/PHASE_2_ACCEPTANCE.md) covers
version 1.0.1. The observations below apply to the earlier 1.0 implementation.

`tlcam-rpi.py` 1.0 uses Picamera2, the existing absolute `perf_counter`/busy-wait
timing grid, the shared USB motion detector and scheduler, and same-request
image/metadata capture. Motion detection receives raw ROI pixels before any
preview transform. The installer places the real entrypoint at
`/opt/scientific-imaging/tlcam-rpi.py` with its helpers in `rpi_timelapse/` and
the existing shared packages. Installation from another working directory
without repository `PYTHONPATH` was verified.

The initial port's camera-free checks passed: RPi timelapse 7/7, RPi
still/preview 43/43, shared/USB motion detector 43/43, USB scheduler 34/34,
and USB capture windows 31/31. Later targeted timelapse checks passed 11/11;
the USB preview default checks passed 9/9. These results are bounded to the
tested code and configurations.

The three initial hardware sessions saved numbered images with zero failed or
dropped capture cycles. IMX477's bright rerun produced four motion-trigger
pairs; IMX708 produced one pair and verified a one-shot AF lock. The operator
did not confirm deliberate target movement in those runs, so the intended
physical motion-trigger procedure remains unverified. In the bright IMX477
rerun and the first short IMX708 session, the operator did not see the live
preview. Subsequent bounded IMX708 sessions established that the installed
program displays an updating live preview and V switches FOV/ROI. A later
IMX708 display check confirmed full FOV, correct aspect ratio, and removal of
the extra white outer margin. These observations do not establish visual
acceptance for IMX477 or every sensor mode.

The default text style is now direct white overlay; `--text-style panel`
selects a black background. In the final two installed IMX708 sessions, the
operator confirmed white overlay text without black boxes in the default run.
The T, V, and F keys were confirmed in the panel run. The operator could not
reliably recall whether the panel background was visible. Frame updates,
aspect ratio, and outer margin were not expressly reconfirmed by the operator
in those final two sessions. The panel appearance therefore remains visually
unconfirmed despite the offline rendering test. The final two runs ended
normally and the camera reopened after each.

Full commands, logs, frame metadata, CSV/JSONL, images, and operator observations
are retained outside the repository in:

- `${EVIDENCE_ROOT}/tlcam-rpi-20261101/`
- `${EVIDENCE_ROOT}/tlcam-preview-fix-20261102-041901/`
- `${EVIDENCE_ROOT}/tlcam-preview-margin-20261102-043828/`
- `${EVIDENCE_ROOT}/tlcam-text-style-20261102-045117/`

Overall hardware acceptance remains open for deliberate physical motion
triggering, IMX477 live-preview behavior, and the final panel-style visual
observation. The short runs do not validate timing accuracy over long sessions.
