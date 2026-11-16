# cam-imgcheck.py v0.1.2

## Scientific Imaging correction, 2026-11-13

- LIVE S requests a new capture with P. REVIEW S uses the displayed still.
- The analysis panel and console show image-pair sensor timestamp separation.
  JSON and hardware-driver results include `sensor_delta_ns`.
- 34/34 software tests passed with simulated cameras and synthetic images.
  IMX477/IMX708 hardware measurements remain pending.

## Original version changes

This version continues v0.1.1. The default view shows the camera image,
RGB + GRAY histogram and two information rows: mode/camera/requested and actual
EXP/AG, followed by settling/error status.

| Main-window key | Change |
|---|---|
| R | Rotate LIVE/REVIEW 90° clockwise; default 0°, configurable with `--rotate`. Rotation applies to PNG/JPEG and `--once`. |
| T | Toggle detailed analysis rows; default `--analysis hide`. Hidden rows release their space; computation/metadata continue. |
| U | Switch JSON/manual ROI; moved from R. |
| D | Toggle histogram overlay/opaque background; moved from T. H, J, Y and 7/8 remain. |
| ? | Extended keyboard help, initially enabled with `--show-keys`. |

W → R still enters Rgain/Bgain. Mouse drags map from rotated display back to native
main coordinates, including enlarged ROI. A still retains its capture-time save
region. S uses the requested save angle, allowing the same still in another
orientation.

JSON adds `rotation_cw_degrees`, `saved_xywh_space` and optional
`reference_rotation_cw_degrees`. `source_size`/`saved_xywh` use native geometry;
`saved_size` describes written dimensions. Hardware drivers accept `--rotate`.

The same verified main stream supplies preview/still pixels. Exposure, gain, WB,
focus controls and WYSIWYG limits retain v0.1.1 semantics.
