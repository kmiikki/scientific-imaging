# Camera image metadata and portable measurements

## Saved pixels and reported values

The shared still-image encoder in `camera_shared` writes metadata into the only
JPEG or PNG encoding pass. The capture caller supplies the finished image pixels
and values from the same camera request when the API supports them. It computes
integrity hashes over the final bytes after the metadata has been serialized.
If encoding or metadata serialization raises an error, the caller rejects the
capture before publishing that image. Successful image publication never depends
on an ExifTool subprocess.

For Picamera2, actual exposure, gain and other available readbacks come from the
request that owns the saved pixels. Requested exposure, requested gain and
gain-derived ISO are controls or convenience conversions, so they remain in the
settings and diagnostic records. EXIF ISO is available only when the camera
reports sensor sensitivity explicitly. OpenCV/V4L2 and Media Foundation do not
provide verified per-frame exposure, gain, ISO or a hardware timestamp via the
USB capture API used here. The corresponding fields are absent on that path.
A frame-receipt timestamp remains available where the USB acquisition caller
records one.

EXIF IFD0 stores Make and Model when the camera reports a suitable identity, plus
Software. ExifIFD contains the dimensions of the saved pixels and, when available,
ExposureTime in seconds, DateTimeOriginal, SubSecTimeOriginal, OffsetTimeOriginal,
ISO and WhiteBalance. Dimensions always reflect the encoded raster after crop or
rotation. Colour space is uncalibrated when a calibrated space is unavailable.
A sensor model such as IMX708 does not identify the camera module manufacturer.

When a valid libcamera sensor timestamp can be correlated with Linux
`CLOCK_BOOTTIME` and the realtime clock near frame receipt, the estimated wall
time of the sensor timestamp supplies DateTimeOriginal. Otherwise DateTimeOriginal
uses application frame receipt. SensorTimestamp is kept as an unrounded integer
in XMP and structured records. Clock correlation is an estimate based on the
system clock. An unknown acquisition time produces no DateTimeOriginal.

## XMP

The project namespace is `https://kmiikki.github.io/scientific-imaging/ns/camera/1.0/`
with prefix `spi`. Properties are optional and omitted when unavailable.

| Property | Meaning |
| --- | --- |
| `SensorModel` | Identified sensor model, such as IMX477 |
| `SensorTimestampNs` | Libcamera sensor timestamp in nanoseconds since boot |
| `FrameDurationUs` | Reported duration between sensor frames in microseconds |
| `AnalogueGain`, `DigitalGain` | Reported gain multipliers |
| `ColourGainRed`, `ColourGainBlue` | Reported red and blue gain multipliers |
| `ColourTemperatureK` | Reported colour temperature in kelvin |
| `AfMode`, `AfState` | Reported libcamera enum values |
| `FocusFigureOfMerit` | Camera-reported focus statistic in device units |
| `LensPositionDioptres` | Reported lens setting in dioptres, approximate for focus distance |
| `ExposureTimeMode` | Reported libcamera exposure-mode enum |
| `CaptureTimeBasis` | `sensor_timestamp_clock_correlation` or `frame_received` |
| `SessionId` | Dataset-local acquisition identifier |
| `ImageNumber`, `CycleNumber` | Saved sequence number and measurement cycle when applicable |

JPEG stores the XMP packet in APP1. Pillow versions before 11.0 receive an XMP
APP1 segment following the existing JPEG headers without recompression. PNG
keeps ExifIFD values in `eXIf` and XMP in `XML:com.adobe.xmp` international text.
PNG pixel storage remains lossless. Review/export callers can use known source
request metadata without copying unrelated EXIF tags from an input file. Existing
RAW/DNG and video paths keep format-native sensor metadata and synchronized
sidecars where available. Exposure calibration writes metadata into the final
full frame and ROI PNG. The Pi files carry the decision frame's actual readbacks
and final-image SHA-256 values are kept in the calibration summary. The USB files
include frame receipt and camera model when available.

## Optional attribution

The still/measurement caller resolves attribution once per session. The priority
is an explicit command-line value, the resolved application configuration,
then the first UTF-8 line in working-directory `artist.txt` for Artist. An
explicit empty value disables the field. Copyright is independent. Choose
`--legacy-copyright` where supported to use the resolved Artist when no
independent Copyright is configured. A blank Copyright explicitly disables
that fallback.

ASCII Artist and Copyright are stored in EXIF. The same attribution is also
available in XMP Dublin Core `dc:creator` and `dc:rights`, including Unicode.
PNG additionally stores `Author` and `Copyright` international text for
compatible readers. Unset attribution has no machine-derived substitute.

## Dataset references and privacy

No camera API dictionary is copied wholesale into an image. Embedded scientific
fields and hardware identity come from explicit allowlists. The camera's local
device path and persistent serial are private. The photographer and copyright
fields are user-entered publication information. Machine-local paths can still
appear in opt-in verbose or diagnostic output, and in a terminal error needed
to recover from an operation.

Raspberry Pi timelapse session schema `1.1` uses references relative to the
directory containing the session JSON. The output directory and effective
output base are `.`. Files and per-image names are relative and use forward
slashes. Configuration provenance records role and SHA-256, with a filename
only for a source inside the dataset directory. The saved settings snapshot
still describes the effective configuration. The request ledger preserves
allowlisted numeric camera readbacks and measured geometry. It still records
the saved-image SHA-256, acquisition receipt, exposure/gain readbacks and
verification. Precision of the existing timing fields is preserved.

The read-only verifier accepts existing schema `1.0` datasets and schema
`1.1`. When a historical record contains a Windows or POSIX absolute
filename, the verifier uses only its basename inside the current dataset.
It rejects escaping references and symlinks to external files and never uses
the original-machine absolute location. Historical data is not rewritten.

From the source checkout, use a Python environment with Pillow to run a
complete read-only audit. It checks number/filename correspondence, decodes all
frames, verifies all image SHA-256 values, compares the JSONL and image CSV
ledgers, and checks for strictly increasing sensor timestamps.

```bash
python3 scripts/tools/verify-timelapse.py /path/to/measurement --expect-count 9999
exiftool -u -G1 -n /path/to/measurement/0001.jpg
```

A session JSON path can be supplied instead of a directory containing a single
session. Supply `--expect-final-sha256` when an external final digest is available.

API timing reference [libcamera SensorTimestamp](https://docs.libcamera.org/master/internal-api/namespacelibcamera_1_1controls.html).
