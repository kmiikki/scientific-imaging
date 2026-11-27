# Historical media tools and the scientific video-to-image workflow

This historical evidence describes the inventory pilot. The [current selection](../installation/PLATFORM_MATRIX.md) determines installation availability. The [final disposition](HISTORICAL_INVENTORY.md) lists the retired commands.

This inventory records the video-authoring tools for a future visualization project. Classification F means that the historical program stays in its upstream repository. The three progressive plot generators were present in the previous 67-command catalog and are retired from the current packages. A scientific plot produced directly from measurements, a single-image transformation and acquisition of a time-lapse series remain within SPi.

## Historical source inventory

The links identify individual source files at the reviewed rpi-camera snapshot. The revision column identifies the last commit that touched that file in that snapshot. Semantic versions are shown where the program declares one. The table records a source review. It does not claim execution on a current OS. [rpi-camera snapshot and MIT license](https://github.com/kmiikki/rpi-camera/tree/9e8336d355116e251e4dc71a2dbbc60c20a28cbf)

| Historical program | Revision | Inputs, outputs and distinctive behavior |
|---|---|---|
| [gtlvideo.py 1.2][gtlvideo] | 471f918 | Builds a presentation video from a numbered contiguous image sequence. Supports JPEG, PNG and Canon CR2 conversion with darktable-cli, source-size retention, anchored or custom crops, resize and interpolation, frame-rate and CRF selection. OpenCV processes the stills. FFmpeg encodes H.264/yuv420p to the selected output and the project records settings and commands. |
| [legacy/gtlvideo.py 1.00][gtlvideo-old] | f53940a | Earlier implementation of the same sequence-to-video workflow, using FFmpeg commands for the intermediate crops/scaling and final encoding. Kept as historical behavior within the same family. |
| [gen_tlfiles.py 1.0][gen_tlfiles] | f64a5c3 | Selects the more numerous lowercase JPG or PNG files, choosing PNG on ties. Copies them in lexical order to a numbered tl/img_ sequence. A mapping log records original and output filenames. |
| [labels2images.py][labels2images] | d169d50 | Burns interval, label-file and PTS-derived text into sequential images. Reads labels.ts or timelabels.pts, supports positions, styles, visibility and opacity, and writes presentation frames into labelpics. This changes pixel values on the annotated rasters. |
| [ptsgen.py][ptsgen] | 042591a | Reads file modification times in lexical filename order, records milliseconds to three decimals and optionally makes the first timestamp zero. Can add filenames and local date/time columns. These are filesystem timestamps. |
| [ptsextract.py][ptsextract] | d169d50 | Generates a timecode-v2 list for a selected frame extension using relative modification times or a fixed interval, with a user-defined time origin. |
| [pts-sampler.py][pts-sampler] | 60a12d5 | Skips the input header, copies every Nth timestamp starting with the first data row and writes a headerless timelabels.pts for overlays. |
| [pipgen.py 1.0][pipgen] | 7a09366 | Matches numbered base and inset sequences, places a second raster at a chosen anchor from nine positions, and writes composited frames. |
| [pips2frame.py][pips2frame] | bd3ea7c | Matches base frame numbers to multiple inset sequences, reads placement and opacity from pip.csv, blends layers and writes numbered presentation PNGs. |
| [tlgraphs-rgb.py][tlgraphs-rgb] | 69a6466 | Creates a sequence of progressively populated RGB measurement plots from rgb.csv for use as overlay frames. |
| [tlgraphs-xy.py][tlgraphs-xy] | 43bf81e | Builds progressive XY plot frames from xydata.csv. |
| [tlgraph-csv.py][tlgraph-csv] | 9660244 | Writes successive chart frames from selected CSV columns, with primary and secondary Y axes, axis limits, styling and legend controls. |
| [fpsvideo.py][fpsvideo] | aafce85 | Legacy high-frame-rate Pi capture using raspivid, exposure/gains, H.264 and timestamps, with an optional Matroska mux. |
| [vrecorder.py][vrecorder] | fb2d06f | Interactive raspivid capture, camera modes and exposure/gain parameters, optional configuration-file reuse, H.264, timestamps and optional mkvmerge. |
| [vidpreview.py][vidpreview] | 836968c | PiCamera live video-mode preview, display size and sensor crop/zoom geometry using legacy sensor mode tables and terminal control. |
| [campreview.py][campreview], [capturepics-preview.py][capturepics-preview], [roi-preview.py][roi-preview] | See pinned sources | Legacy PiCamera/display helpers for live framing, preview-assisted still capture, and inspection of the saved ROI. Current SPi camera/ROI tools cover the active scientific workflow. |
| [timelapse.py][timelapse] | 1d4ec08 | Configures raspistill time-lapse capture, writes the numbered still series and logs acquisition settings. |
| [tlpicam.py][tlpicam] | da2e912 | Legacy PiCamera continuous stills with interval scheduling, optional GPIO illumination and a run log. |
| [tlcron.py][tlcron], [tlcronmin.py][tlcronmin] | 5f541d0, 258e5ba | Scheduled raspistill still capture with python-crontab, old Pi paths and session files. These historical scripts modify the user's crontab. |
| [vid2mp4.py][vid2mp4] | 79b693d | Takes a video elementary stream and optional timecodes, estimates or selects the presentation frame rate, and invokes MP4Box for muxing. |
| [mkvfix.py][mkvfix] | 471f918 | Transcodes Matroska to H.264/yuv420p for an older Pi playback problem. Its suggested follow-up is vid2mp4.py. |
| [historical vid2pic.py][vid2pic] | e9ede57 | Uses ImageIO/FFmpeg to decode numbered JPEG or PNG frames. The maintained SPi implementation also exports measured presentation times and a canonical CSV. |

RATCV contains a copy of gtlvideo 1.2 for the same presentation task. An early BVI commit also contains a gtlvideo variant. BVI's tlpicam2ts.py reconstructs nominal seconds and local date/time from tlpicam.log, truncates the start to a whole second and assumes a seconds interval. That historical log reader is class E. BVI's process_video_experiment.py subsequently orchestrated experiment-specific cropping, profiles and nucleation analyses. Its public link documents the workflow. Rights and author attribution for BVI changes are recorded separately. [RATCV gtlvideo](https://github.com/kmiikki/ratcv/blob/a41f2e87fbcf4b8af4f7a2a85c99ce0732d3189c/python/gtlvideo.py) · [Initial BVI gtlvideo](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/gtlvideo.py) · [Initial BVI log converter](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/tlpicam2ts.py) · [Later BVI workflow](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/d8cdd423a866f331a737ee3c2573692f5756d741/process_video_experiment.py) · [BVI provenance and integration decisions](HISTORICAL_SOURCES.md)

## Current SPi commands

The current Full and LE recorders for CSI and supported USB platforms, tlcam-rpi.py, tlcam-usb.py, video-rescale.py 0.1, video-retime.py 1.0 and video-timing.py 1.2 remain in their applicable installers. Scientific image analysis and its figures remain available, including RGBmean, RGBXY, MGI profiles, scatter and derivative plots. frame2images.py places a single source raster on a solid-colour canvas. A future media project's architecture and distribution are separate decisions. [Platform matrix](../installation/PLATFORM_MATRIX.md) · [Still-image geometry](HISTORICAL_GEOMETRY.md) · [Colour analysis](HISTORICAL_COLOUR.md)

### FFV1 to scientific image analysis

vid2pic.py remains a general-purpose decoder for saving ordered frames and measured times, with FFmpeg and FFprobe as its external dependencies. An end-to-end test on Niobium on 27 November 2026 found that version 1.2 correctly extracted PNG pixels but rounded real acquisition intervals to a nominal frame-rate grid when creating its PTS file. Frame 6 of the USB LE recording had mux PTS 504 ms and exported as 500 ms. Its final frame had mux PTS 2912 ms and exported as 2900 ms. SPi 1.2.1 reads the original integer PTS of each decoded frame and the rational stream time base from FFprobe. Both the timestamp probe and the FFmpeg image decoder select stream v:0. Image extraction uses passthrough frame timing. A missing original PTS stops the command and identifies the stream and frame.

All three modes write the canonical CSV. Its first five fields (ts_iso, timestamp, time, cycle, delta_s) retain their existing meanings and the relative time is zero at the first frame. frame_file maps each row to its exact relative output path, or is empty in PTS-only mode. source_pts is the original integer tick, and time_base is the rational number of seconds per tick. Their product gives the original presentation time without rounding. The v2 .pts sidecar retains the original time origin and stores milliseconds with up to 50 significant decimal digits. A repeating fraction can be reconstructed exactly using the two CSV fields. Epoch fields depend on a trusted video start-time source.

From an empty work directory with the SPi commands available, use the following sequence. Pass the original MKV by absolute path so the recorder sidecars remain separate. Join the canonical CSV cycle to the RGBmean image number and to the ordered filenames in MGI frames.csv. Integer-only filename filters omit the frame-prefixed outputs.

```sh
vid2pic.py -a -png /absolute/path/to/record1.mkv
cd img
rgbmean.py
rgbxy.py -s -no_image
cd ..
mgiprofile.py img --output-dir mgi
```

The portable regression builds twelve distinguishable 32 × 24 RGB frames with different channel and X/Y gradients, encodes lossless FFV1/bgr0 with a non-zero start and two deliberate 4 ms timing steps, then runs all four programs. Each PNG pixel must equal the analytically constructed RGB source. A second FFmpeg path decodes all frames to raw RGB24. FFprobe independently supplies packet timestamps for these intra-coded FFV1 frames, checked against the CSV integer ticks, stream time base, filenames, cycles, relative time and intervals, and the v2 sidecar. For both recorded streams the original recorder-generated PTS sidecar was also checked. Pixel-domain expectations are integer RGB sums over both axes, over columns and over rows, plus the equally weighted mean of the three channels. The normalized X-BW reference is divided by 255. Tests check every frame, name, order, CSV header and spatial coordinate.

| FFV1 MKV input | Frames, dimensions | First to last mux PTS | Max PNG error, 8-bit levels | Max source PTS error | Max RGBI/BW error, levels | Max X/Y CSV error, levels | Max normalized X-MGI error |
|---|---|---|---:|---:|---:|---:|---:|
| Generated RGB gradients | 12, 32 × 24 | 0.500–1.883 s | 0 | 0 µs | 4.45e−11 | 4.45e−4 | 4.45e−16 |
| Niobium ELP, USB LE, yuv422p | 30, 640 × 480 | 0–2.912 s | 0 | 0 µs | 7.23e−11 | 5.01e−4 | 4.89e−15 |
| Niobium ELP, USB Full, yuv422p | 31, 640 × 480 | 0–3.012 s | 0 | 0 µs | 6.67e−11 | 5.01e−4 | 5.56e−15 |

A second FFV1 fixture in a NUT container tests the default extraction and PTS-only modes at a time base of 1/90000 s. Its twelve source PTS run from 45001 to 168761 ticks, with a further 5-tick shift after each four-frame block. Every source tick and the original offset round-trip exactly in the CSV. Every decimal v2 timestamp resolves back to its exact original tick. All 12 default PNG paths match their rows, and PTS-only mode leaves the image field empty. An MPEG-2 elementary stream lacking PTS fails on frame 1 before producing timing outputs. These three automatic regressions passed on Niobium.

The table gives conservative rounded upper bounds. RGBmean rounds its output to ten decimal places, RGBXY writes three decimals and MGI calculates normalized double-precision means. On the real recordings pixel identity is measured after conversion from the encoded YUV data to RGB24. The reference is the recorded image as decoded, without a claim about raw sensor samples, exposure time or optical calibration. The two physical camera captures predate this offline extraction test. Their source digests identify the inputs.

| Existing evidence file on Niobium | SHA-256 |
|---|---|
| /tmp/spi-multi-20261127/ubuntu/camera/run2/le/record0001.mkv | 23a76e7f631a5c66ce30f62406a2678f969dcb2cf9deca38f69f83f1445d0980 |
| /tmp/spi-multi-20261127/ubuntu/camera/run2/full/record1.mkv | c826c7eb57db5c07c7fd028d76268edd34b668c6db942ba332556f0e155debb3 |

Run the regression in a checkout with the suite Python environment and FFmpeg/FFprobe on PATH.

```sh
python tests/test_vid2pic_analysis.py
```

[Video-to-image regression](../../tests/test_vid2pic_analysis.py) · [Current frame extractor](../../apps/media/video-to-images/vid2pic.py)

[gtlvideo]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/gtlvideo.py
[gtlvideo-old]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/legacy/gtlvideo.py
[gen_tlfiles]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/gen_tlfiles.py
[labels2images]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/labels2images.py
[ptsgen]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/ptsgen.py
[ptsextract]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/ptsextract.py
[pts-sampler]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/pts-sampler.py
[pipgen]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/pipgen.py
[pips2frame]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/pips2frame.py
[tlgraphs-rgb]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/tlgraphs-rgb.py
[tlgraphs-xy]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/tlgraphs-xy.py
[tlgraph-csv]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/tlgraph-csv.py
[fpsvideo]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/fpsvideo.py
[vrecorder]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/vrecorder.py
[vidpreview]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/vidpreview.py
[campreview]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/campreview.py
[capturepics-preview]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/capturepics-preview.py
[roi-preview]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/roi-preview.py
[timelapse]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/timelapse.py
[tlpicam]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/tlpicam.py
[tlcron]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/tlcron.py
[tlcronmin]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/tlcronmin.py
[vid2mp4]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/vid2mp4.py
[mkvfix]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/mkvfix.py
[vid2pic]: https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/vid2pic.py
