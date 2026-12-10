# Optimal AWB — Picamera2 v0.4.3

By Kim Miikki. Continuation of the original
[awbgains.py](https://github.com/kmiikki/rpi-camera/blob/master/python/awbgains.py).
A standalone Raspberry Pi tool for repeated ROI-based white-balance calibration.
It retains the Nelder–Mead method and the original RGB-distance objective.

**Status:** v0.4.0 completed physical IMX708 runs with fast and conservative
settling. v0.4.1 adds native ROI images; that new saving path has host tests but
still needs a Pi run. Fast remains experimental; the office runs used different
ROIs and uncontrolled illumination and do not establish equivalent accuracy.

Trial PNGs carry the reported exposure, gains, camera model and timing from
the final accepted sample. The comparison PNG records the source sample with
the dimensions of the derived image. Use `--artist` and `--copyright` for
optional attribution. A working-directory `artist.txt` can supply Artist, and
`--legacy-copyright` can reuse Artist for Copyright.

## Start on the Pi

Extract the whole archive into a new directory and keep v0.3 for reference.
Use the system Python: the activated Conda/hybrid environment previously lacked
NumPy. Picamera2/libcamera, NumPy, SciPy, Pillow and OpenCV are required; Matplotlib is
needed only for plots. Tkinter is optional for display-size detection.

```bash
unzip awb-rpi-picamera2-prototype-v0.4.2.zip
cd awb-rpi-picamera2-prototype-v0.4.2
/opt/rpi/bin/python awbgains-rpi.py --version
/opt/rpi/bin/python awbgains-rpi.py --self-test
DISPLAY=:0 /opt/rpi/bin/python awbgains-rpi.py \
  --camera 1 --capture-mode video \
  --iterations 60 --gain-xtol 0.002 --distance-ftol 0.1 \
  --settling conservative --plots --grayness
```

This opens the window on the Pi desktop. Drag a neutral ROI and press **S**.
Exposure and analogue gain are initialized from AE, then fixed. Use
`--exposure-ms` and `--analogue-gain` to choose them explicitly. The example
stopping tolerances are experimental settings, not certified quality limits.
The existing defaults (20 iterations, 0.001 for both tolerances) remain available.

## Controls and neutral reference

| Key/action | Function |
|---|---|
| Mouse drag | Select manual ROI in the full source view; disabled while measuring or showing split view |
| R | Toggle available roi.json / manual ROI |
| O | Reset manual ROI |
| M | Switch camera auto-AWB measurement / gain optimization |
| S | Run repeated trials |
| G | Toggle ROI + neutral-reference view, including during optimization/verification |
| V | Toggle the full-source selection overlay |
| Esc / Q | Interrupt measurement, or exit while idle |

**G view:** the left pane is the acquired ROI; the right is a uniform gray patch
with `m = (Rmean + Gmean + Bmean) / 3` from that same original frame.
The two panes have identical display dimensions and touch directly. Small white
triangles above and below the seam lie in outer margins; no separator or marker
is drawn over either image. Captions are also outside the image area.
Only the displayed 8-bit gray is rounded. Source pixels and the measurement
metric are unchanged. This is a visual aid, not an independent color standard.

`--gray-reference` starts in that view. Press G to return to the source view
before selecting a new ROI. `--preview-width` / `--preview-height` bound the
split view (defaults 960 x 540); an available screen size can reduce both panes
together, preserving aspect ratio. Without Tk/display discovery these explicit
bounds are used. Existing full-source selection remains at acquisition size so
mouse coordinates remain valid. Measurement without G retains ROI-only preview.

## Readback correction

libcamera declares ColourGains as a pair of **float32** values. v0.4 explicitly
converts the command to that representation and requires the same representable
pair in each accepted frame's metadata. Different adjacent float32 values are
not accepted as rounding error. The original requested numbers and per-frame
applied values remain separate in saved data.

The old absolute 1e-4 test accepted previous, nearby simplex commands. In the
supplied v0.3 run it admitted 108 wrong-command samples in 54 evaluations.
`--gain-tolerance` remains as an additional legacy upper bound; it cannot relax
the float32 identity check. Unsupported readback quantization causes a clear
error, not silent acceptance. Representation identity does not prove sensor
precision or optical settling. Pixels and metadata always come from the same
request, copied before request release. AWB is disabled during manual optimization.
Auto-mode measurements intentionally allow changing gains and log each value.

## Faster settling experiment

| Policy | Delay after first matching frame | Consecutive matching frames |
|---|---:|---:|
| `--settling conservative` (default) | at least 0.15 s | at least 4 |
| `--settling fast` | 0 s | at least 2 |

Both time and frame conditions must be met. `--settle-s` and `--settle-frames`
override the chosen preset. A mismatch restarts confirmation. Neither preset
removes command propagation latency, readback validation, three-frame sampling
or ten-frame final verification. The timeout is checked between capture calls;
it cannot interrupt a blocked driver call. No capture/compute threads were added:
the probe identified control/frame waiting as the dominant cost.

Repeat the first command with `--settling fast`. For a valid speed/quality
comparison use stable, warmed-up illumination and identical explicit exposure,
analogue gain, sensor mode, ROI and `--initial-gains R,B`. Alternate run order.
Compare verification D/SD, repeated gain estimates and total times, not only
convergence flags. Office window light plus ceiling lighting can drift even when
camera metadata is constant. Fast settling remains opt-in pending that test.

## Refreshed, bounded Nelder–Mead

The optimizer still uses SciPy Nelder–Mead and does not perform exhaustive search.
It runs blocks of at most `--refresh-iterations 10` reported SciPy iterations.
The final simplex is carried into the next block, but its three scores are
measured again. Old scores cannot survive indefinitely across blocks.

`--iterations` bounds the sum of reported block iterations; each SciPy block
includes initialization in its iteration count. `--max-evaluations 120` bounds
all search, refresh and final-recheck measurements per trial. Three evaluations
are reserved for a fresh final-simplex recheck. Verification frames are additional.
The selected candidate comes from that recheck, not the historical minimum.
Historical minima are retained as diagnostics. No measurements are cached as
substitutes for new observations.

| Saved status | Meaning |
|---|---|
| `converged_rechecked` | Gain displacement and fresh D-spread stopping tolerances met |
| `noise_or_drift_limited` | Gain simplex is small, but fresh D variation still exceeds tolerance |
| `control_resolution_limit` | Simplex vertices share float32 command values; no convergence claim |
| `iteration_limit` | Iteration budget reached |
| `evaluation_limit` | Measurement budget reached |

The gain criterion is SciPy's maximum coordinate displacement from its current
best simplex vertex. D spread is recomputed from fresh final measurements.
Convergence is a local numerical stopping condition, not proof of a global
minimum, stationary illumination or calibration accuracy. Independent final
verification remains separate and is not used to choose the winning candidate.
All completed trials, including non-converged ones, remain in the reported
statistics with an explicit warning. Interrupted partial trials are not included.

The objective remains the mean of per-frame
`D = (|Rmean-Gmean| + |Rmean-Bmean| + |Gmean-Bmean|) / 3`.
It is not D of temporally averaged RGB. No overlay pixels enter D. Saturation,
missing/mismatched gain metadata and non-increasing available timestamps stop
the measurement. Missing timestamps are never invented.

## Plots and statistics

`--plots` produces gain-versus-trial plots with mean CIs, gain scatter with
marginal CI bounds, selection-versus-verification D, and per-trial optimization
traces (D, RGB and applied gains). Refresh/recheck evaluations are marked.
Verification error bars are frame SD, **not** confidence intervals.

Gain mean CIs use **Student t with n-1 degrees of freedom at every N**.
`--confidence` defaults to 0.95. Single-trial CIs are undefined. Gain CI rectangles
are marginal intervals and are not described as joint 95% confidence regions.
Adjacent frames are never counted as independent calibration trials.

Optional analyses are explicitly requested:

```bash
# Example for controlled, stable illumination and sufficient repeated trials:
DISPLAY=:0 /opt/rpi/bin/python awbgains-rpi.py --camera 1 --capture-mode video \
  --trials 50 --iterations 60 --gain-xtol 0.002 --distance-ftol 0.1 \
  --plots --analysis histogram,qq,ti,normality --stable-light \
  --confidence 0.95 --ti-coverage 0.99
```

| Analysis | Application policy |
|---|---|
| `histogram`, `qq` | At least 20 completed trials |
| `normality` (Shapiro–Wilk) | 20–5000 nonconstant trial estimates |
| `ti` | At least 30 trials and explicit `--stable-light` |

These minima are practical display policies, **not mathematical guarantees**;
50–100 trials are often more informative than 20–30. A large Shapiro p-value
does not prove normality. Stable lighting does not prove independence or absence
of drift. Inspect gain-versus-trial plots first. Skipped analyses and their reasons
are saved in `-analysis.json` and printed.

TI is a separate **Howe approximate two-sided normal tolerance interval**, with
population coverage and confidence as separate arguments. It does not change
the t-based mean CI. It uses the lower chi-square quantile `1-confidence` and
`z((1+coverage)/2)`. The old scripts' unused coverage argument and incorrect
chi-square tail are not copied. No automatic normality assertion or acceptance
threshold is derived from these plots.

## Grayness

`--grayness` records normalized 256-bin R/G/B histograms and their pairwise MSE
for each verification frame (or each auto-mode sample), and produces histogram
and histogram-difference figures after calibration. Channel labels use the
correct OpenCV BGR-to-RGB mapping. Pixel-count normalization makes the metric
independent of a simple change in ROI pixel count. The mean per-pixel channel
distance is also saved as a separate descriptive quantity.

Histogram similarity alone does not prove pixel-wise grayness: channels can
have identical histograms at different pixel locations. No old raw-count MSE
threshold such as "2000 = perfectly gray" is used. Neither histogram MSE nor
visual reference replaces the calibration objective or proves spectral neutrality.

## Trial ROI images (new in v0.4.1)

Every completed optimization trial automatically saves two lossless PNGs:

- `awbgains-TIMESTAMP-trial-0001-roi.png`: original native-size ROI pixels,
  without overlays, resizing, recomputation or perspective/color changes.
- `awbgains-TIMESTAMP-trial-0001-roi-reference.png`: the exact same ROI at left
  and a same-sized uniform gray patch at right, touching at the seam. Gray is
  `(Rmean+Gmean+Bmean)/3` from that frame, rounded only for 8-bit display.
  Markers/captions are in outer margins; tiny panes omit captions if they do not fit.

The source is the **last accepted frame of independent final verification**,
with the selected gains reapplied and checked. No new capture, control write,
minimum-D frame selection, frame averaging or trial-mean gain command is used.
The image's D may differ from the mean verification D over ten frames.
It records the selected result even when the optimizer did not converge; the
stop status remains visible in the trial data. Auto mode similarly saves its
last measured frame and reports that frame's actual gains, not the trial average.

Both PNGs are saved regardless of `--plots`, `--grayness` or the G-toggle state.
Image names are in the trial CSV. Each summary trial's `image_capture` records
relative filenames, sample index/phase, source timestamp, requested/applied
ColourGains, RGB means, single-frame D, exposure/gain, ROI dimensions and neutral
reference geometry. Ordinary write failures are reported without discarding the
numerical trial. Existing files are not overwritten.

The common stem is now chosen when S starts the calibration series, rather than
at its end. Completed trial images are written immediately after verification;
only the current frame is needed in memory. Final CSV/JSON/logs/plots use the same
stem. Image writing is outside optimization/verification timers but inside the
whole-series elapsed time. No changes to optimization, exposure or settling are
introduced in this patch.

## Saved files and replotting

All files share `awbgains-YYYYMMDD-HHMMSS-microseconds`:

- `-trials.csv`: selected gains, fresh selection D, historical minimum, stop status,
  timing, separate verification statistics.
- `-evaluations.csv`: requested/applied gains, RGB, D/SD, readback wait, phase
  (`search`, `refresh`, `final_recheck`) and evaluation duration.
- `-samples.jsonl`: per-frame observations and metadata; verification is a separate phase.
- `-summary.json`: settings, actual configuration, ROI, trials and t CIs.
- `-analysis.json`: optional statistics, eligibility, assumptions and plot filenames.
- `.log`: readable session/trial report.
- Two automatic ROI `.png` images per completed trial; optional plot `.png` figures.

CSV/JSON retain numerical precision; terminal presentation is compact. v0.4
`distance` in a trial is the selected fresh-recheck score; v0.3 used the historical
minimum. `program_version` and new diagnostic fields distinguish these semantics.
The additive summary structure retains its existing schema identifier.

Numerical outputs are written before plotting. A plotting failure leaves them
available. Regenerate figures on the Pi or another machine without camera libraries:

```bash
python plot_awb.py results/awbgains-TIMESTAMP-summary.json --output figures
python plot_awb.py results/awbgains-TIMESTAMP-summary.json \
  --analysis histogram,qq --output figures
python compare_awb.py conservative/awbgains-A-summary.json fast/awbgains-B-summary.json
```

Grayness replotting requires grayness data collected by `--grayness`; pixels
cannot be reconstructed from old RGB means. The replotter also accepts v0.3
summaries/evaluation files; their original minimum-selection semantics remain.

## Still/video comparison and unchanged behavior

`--capture-mode preview|still|video` selects a configuration factory. The camera
runs continuously in all cases; video mode here does not encode video. All three
retain RGB888/SYCC, four buffers, no raw output, queue=False and default noise
reduction off. `--fps` and paired `--sensor-size WIDTHxHEIGHT --sensor-bit-depth N`
remain available. Without explicit FPS there is no new implicit frame-rate cap.
Legacy `--exposure-us` remains supported alongside public `--exposure-ms`.

For matched still/video tests hold sensor mode, exposure/gain, ROI, initial gains,
settling, sampling and optimizer limits constant. Inspect actual sensor/FOV,
ScalerCrop and per-frame readback using compare_awb.py. Do not equate requested
settings or identical output sizes with identical camera pipelines.
ROI JSON lookup, inclusive/relative-coordinate semantics, saturation policy,
camera auto-AWB behavior and camera discovery are unchanged.

## Tests and implementation references

```bash
/usr/bin/python3 -m unittest discover -v
```

See VALIDATION.md for the host checks and pending hardware checks.
Primary references:

- [libcamera ColourGains control type](https://docs.libcamera.org/master/public-api/control__ids_8h.html)
- [SciPy Nelder–Mead options](https://docs.scipy.org/doc/scipy/reference/optimize.minimize-neldermead.html)
- [NIST normal tolerance intervals](https://www.itl.nist.gov/div898/handbook/prc/section2/prc263.htm)
- [SciPy Shapiro–Wilk](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.shapiro.html)

## CLI/presentation update in v0.4.2

`-e` aliases `--exposure-ms`: for example `-e 35` requests 35 milliseconds.
`--plot-all` enables basic figures, grayness collection/figures and optional
histogram, QQ, normal TI and normality analyses. All existing trial-count and
stable-light requirements remain: requesting all does not assert stable light.
In a five-trial run the eligible basic/grayness figures are saved and analyses
requiring more trials are explicitly skipped. Plain `--plots` keeps its meaning.

Defaults remain `--capture-mode preview --mode optimize --settling conservative`.
To use still/optimize/fast, select them explicitly:

```bash
DISPLAY=:0 /opt/rpi/bin/python awbgains-rpi.py --camera 1 \
  --capture-mode still --mode optimize --settling fast \
  -e 35 --iterations 60 --gain-xtol 0.002 --distance-ftol 0.1 --plot-all
```

`--awb-seed-s 2` is the camera auto-AWB settling time before each optimization
trial when obtaining an initial gain pair. AWB is then disabled and manual
optimization starts. This seed wait is skipped with explicit `--initial-gains R,B`.
In `--mode auto`, it is the auto-AWB wait before each measurement. It is separate
from startup settling and from the per-candidate `--settling` policy. The capture
loop also satisfies its minimum frame count; the elapsed time can exceed this
seconds value. The default is still two seconds in both fast/conservative modes.

Trial output groups `Earlier minimum D`, `Final selection D`, and `Verification D`
together. There is no diagnostic mode implied and no change to numerical results.
