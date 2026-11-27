# Scientific colour analysis and acceptance

## Capture and coordinates

On tr2 use the enumerated IMX708 on camera 0. Compose the specimen on the Pi
desktop with the standard `"$TARGET/bin-rpi/campreview-rpi.py" --camera 0 --fov`
or the optional `"$TARGET/bin-rpi/cam-preview" --camera 0 --vf fast`. Close each
camera program before opening the next. For one-shot focus run
`"$TARGET/bin-rpi/cam-imgcheck" --camera 0 --af-mode auto`; repeat with
`--af-lock` in place of `--af-mode auto`. The 0.1.3 acceptance on this sensor
recorded three Focused results and three verified manual locks. Record the
accepted lens position, camera ID, physical orientation and illumination.

Use the [calibrated capture commands](MULTIPLATFORM_PILOT.md#scientific-capture-under-calibrated-lighting)
to measure AWB on the neutral Manfrotto Lastolite card in the actual light,
select and save the measurement ROI, establish exposure at fixed analogue gain
and verify the sensor readbacks. Keep the calibration patch and specimen
measurement ROI as separately identified geometries when they differ. Lock
exposure, gain, measured R/B gains and focus for the PNG timelapse. Archive the
ROI, original session files and frame metadata. Do not reuse gain numbers from
a previous illumination. The examples use the session’s measured frame times.

Use the saved pixel raster as the coordinate system. Origin is upper left,
column X increases to the right and row Y downwards. X profiles average over
rows; Y profiles average over columns. In a saved acquisition ROI, the first
column/row is again zero. For a software crop with bounds (x0, y0, w, h) use
the half-open rectangle [x0,x0+w) × [y0,y0+h) in the source stream. The Pi
frame path crops before applying the saved clockwise rotation. Relative to the
unrotated crop, 90° maps (x,y) to (h−1−y,x), 180° to (w−1−x,h−1−y), and 270°
to (y,w−1−x). Dimensions exchange at 90° and 270°. A display-only orientation
does not rotate saved pixels. Use sensor crop/stream geometry from metadata
when connecting stream pixels to the sensor. Never crop a saved ROI twice.

## Analyse the saved series

In Bash set SESSION to the actual capture directory containing the numbered
PNG files and TARGET to the existing installation. This creates a separate
analysis directory. Keep originals and previous results for comparison.

```bash
: "${SESSION:?Set the saved timelapse directory}" "${TARGET:?Set the SPi install prefix}"
: "${TIMESTAMPS:?Set the absolute path to the session images CSV}"
A=$(mktemp -d "$HOME/spi-colour.XXXXXXXX")
mkdir "$A/frames"
cp -- "$SESSION"/[0-9]*.png "$A/frames/"
cd "$A/frames"
export MPLBACKEND=Agg PYTHONDONTWRITEBYTECODE=1
B="$TARGET/bin"
"$B/rgbmean.py" --timestamps "$TIMESTAMPS"
"$B/mgiprofile.py" . --output-dir "$A/mgi" --plots
"$B/rgbxy.py" -s -i -rgb -bw -x -y
"$B/rgbxy-masd.py" --input-dir rgbx --output-dir "$A/mad-x" --timestamps "$TIMESTAMPS"
"$B/rgbxy-masd.py" -y --input-dir rgby --output-dir "$A/mad-y" --timestamps "$TIMESTAMPS"
"$B/build_maps.py" --input-dir rgbx
"$B/build_maps.py" --input-dir rgby
(cd rgbx && "$B/rgbxy-iratios.py" x-0001.csv && "$B/rgbxy-peaks.py" x-0001.csv -p -v -d 20 -w 2)
"$B/imgprof.py" 0001.png --batch-csv "$A/profile-summary.csv"
```

On Windows, start from a new analysis directory containing only copies of the
numbered PNGs. Use the installed PowerShell dispatcher. A custom installer
target also needs `--target $Target` before `run`. Substitute the actual frame
stem for 0001 when necessary.

```powershell
$spi = Join-Path $env:LOCALAPPDATA 'ScientificImaging\runtime\scripts\install\windows\spi.ps1'
$env:MPLBACKEND = 'Agg'
$TIMESTAMPS = Read-Host "Absolute path to the session images CSV"
& $spi run rgbmean.py --timestamps "$TIMESTAMPS"
& $spi run mgiprofile.py . --output-dir mgi --plots
& $spi run rgbxy.py -s -i -rgb -bw -x -y
& $spi run rgbxy-masd.py --input-dir rgbx --output-dir mad-x --timestamps "$TIMESTAMPS"
& $spi run rgbxy-masd.py -y --input-dir rgby --output-dir mad-y --timestamps "$TIMESTAMPS"
& $spi run build_maps.py --input-dir rgbx
& $spi run build_maps.py --input-dir rgby
```

## Expected results

* RGBmean 1.2.0 writes `rgb/rgb.csv` with picture name, time (or ordinal), BW,
  red, green and blue, plus RGB and BW figures for a series. RGBI is the three
  channel means and MGI here is their equally weighted arithmetic mean in
  digital numbers (DN). Histograms use a separately labelled OpenCV grayscale.
* The standalone Python **mgiprofile 1.0** is the first port of the R 1.0
  method. It reads lowercase PNGs directly, retains native sample depth,
  ignores RGB alpha and normalises by the encoded full scale (255 or 65535
  for 8/16-bit samples). At each column, it averages (R+G+B)/3 over all
  rows; a grayscale PNG contributes its own samples. It writes full-precision
  `mgi.csv` (width × frame count; columns t1…tN, first row x=0) and
  `frames.csv` (t-column to filename). The R package returns that matrix in
  memory. For mixed names use C collation when comparing R and Python; use
  zero-padded ASCII frame names for routine acquisition. Frames may differ in
  height but must have the same width. R 1.0 rejects grayscale with alpha,
  including grayscale tRNS, and colour images with a singleton spatial axis.
  Importable functions include read_png_matrix, mgi_profile, mgi_from_dir and
  scale_image. `--plots` produces first/all profiles, a heatmap, a waterfall
  and a surface. The matrix uses [0,1]; waterfall curves have a visual offset
  of 20/255 per frame. Create a new directory for each run.
* RGBXY 2.1.1 writes one three-decimal `x,R,G,B,BW` table per frame under rgbx
  and an analogous Y table under rgby. Its legacy BVI switches `-k N` and
  `-no_image` select numbered frames and suppress profile plots. RGBXY's
  8-bit/three-decimal CSV cannot reproduce the original R precision. The
  Python MGI port uses the saved pixels directly. For an 8-bit frame,
  `255 × mgi[x,t]` must agree with the RGBXY X-BW cell within 0.0005 DN
  plus floating-point roundoff. Check an asymmetric ROI and its 90° rotation.
* `rgbxy-masd.py` is the historical program **name**. It writes **MAD**,
  mean absolute difference in DN, and **MSD**, mean squared difference in
  DN²: for successive frames average abs(delta) or delta² over corresponding
  coordinates in each saved R/G/B/BW profile. The reader validates the header,
  channel order, equal geometry and orientation. A sequence of N frames gives
  N−1 rows indexed by the second frame of each pair, with
  four MAD then four MSD columns. Two frames yield one CSV row; at least
  three give the four RGB/BW MAD/MSD plots. Keep X/Y results in separate
  directories. Identical adjacent profiles give zero. Here MASD is a filename
  abbreviation for the program, not a third reported statistic.
* RGBmean and MAD/MSD accept `--timestamps` with the Timelapse images CSV or
  Vid2pic's companion CSV. With no timestamps and no explicit nominal interval
  they operate by frame index. Use `-i` only for an explicitly nominal axis.
  [Timing contract](PRE_RELEASE.md#measurement-time)
* Use the original validated CSV files and camera data for quantitative checks.
  Record tolerances, frame count, camera/ROI/rotation and rejected or missing
  frames. A new physical operator run covers composition through specimen
  analysis under the current lighting. Archive its results separately.

## Commands and prerequisites

In Bash prefix each command with the absolute installation's bin/ path. On
Windows use the dispatcher followed by run and the same command and options.

| Command example | Version or source | Python imports | Output/purpose |
|---|---|---|---|
| `mgiprofile.py frames --output-dir mgi --plots` | 1.0 | cv2, matplotlib, numpy | Compute full-precision column means on a 0–1 scale and a position-by-frame matrix. |
| `rgb-der.py -f rgb.csv` | 1.0.0 | matplotlib, numpy, pandas | Calculate time derivatives of BW and RGB from a timed RGBmean series. |
| `rgb-histograms.py` | 1.0.1 | cv2, matplotlib, numpy | Count RGB and OpenCV luminance bins in the image series. |
| `rgb-iratios.py rgb.csv` | 1.0.1 | matplotlib, numpy | Measure channel ratios over time from RGBmean data. |
| `rgb-scatter.py -f rgb.csv` | 1.0.1 | matplotlib, numpy | Plot RGBmean values against frame number or time. |
| `rgb-sgraph.py rgb.csv` | 1.0.0 | matplotlib, numpy, scipy | Smooth an RGB time series with a moving average or Savitzky–Golay filter. |
| `rgbinfo.py` | 1.0 | cv2, numpy | Report channel and equal-weight BW means in DN and as fractions of 255. |
| `rgbmean.py --timestamps run-images.csv` | 1.2.0 | cv2, matplotlib, numpy | Measure per-image R, G, B and unweighted BW means. |
| `rgbratio.py rgb.csv rgbref.csv` | 1.0.1 | matplotlib, numpy | Compare two matched RGBmean time series by channel. |
| `rgbxy-iratios.py x-0001.csv` | 1.1.2 | matplotlib, numpy | Calculate internal channel ratios from an RGBXY profile. |
| `rgbxy-masd.py --input-dir rgbx --output-dir mad-x -i 2 -u s` | 1.0.0 | matplotlib, numpy, pandas | Measure channel-wise mean absolute and mean squared differences between consecutive profiles. |
| `rgbxy-peaks.py x-0001.csv -p -v -d 20 -w 2` | 1.0.2 | matplotlib, numpy, scipy, sklearn | Measure peaks, valleys and their areas in RGBXY profiles. |
| `rgbxy.py -s -rgb -bw -x -y` | 2.1.1 | cv2, matplotlib, numpy | Measure column and row means in saved image coordinates. |
| `build_maps.py --input-dir rgbx` | 1.0.0 | cv2, numpy, pandas | Stack numeric profiles over ordered frames into maps. |
| `imgprof.py 0001.png` | 1.0.0 | cv2, matplotlib, numpy, pandas | Per-image profiles, channel stats and maps. |

Use independent working directories for analysis programs that share output names.
Ratios and peaks require RGB columns and allow an optional BW column.
Maps support RGB, BW or all channels with one common orientation and coordinate grid.
MAD/MSD requires all four channels. Headerless and reordered files are incompatible.
Ratios with the minimum disabled require nonzero denominators.
RGBratio requires a corresponding reference series in the same order.
