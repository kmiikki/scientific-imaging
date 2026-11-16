# Recording filesystems — Raspberry Pi and Linux

**The initial Raspberry Pi VRecorder Full supports ext4 for persistent video
recordings.** exFAT is not supported as a direct recording target. Other persistent
filesystems have not been qualified. RAM-backed tmpfs has been used for short
software tests and does not retain recordings across reboot.

## Why ext4 is required

Full finalization renames checked MKV/PTS candidates and publishes success metadata
JSON last using a hard link. That final link is the successful-publication marker.
It links metadata, not a copy of the video. Writing video bytes alone does not
establish successful finalization/publication.

- ext4 supports hard links; exFAT does not.
- A hard link cannot cross filesystems.
- Temporary files, checked candidates and final outputs must remain in the same
  recording directory on one ext4 filesystem under the existing lifecycle.

This is a publication-method compatibility requirement, not just a performance
recommendation. The Pi port checks hard-link support before recording starts.

## Bounded ext4 evidence

A short Raspberry Pi microSD test on 2026-11-14 had these results:

| Check | Result |
|---|---|
| Filesystem | ext4, `/dev/mmcblk0p2`, verified with findmnt |
| Camera | IMX477 |
| Format/resolution | FFV1/MKV, 640×480 |
| Sensor-timestamp duration | 2.999916 s |
| Frames | 31 |
| Measured rate | 10.00028 FPS |
| Finalization/publication | PASS |
| Open MKV / verify frame count | PASS |
| Complete decode | PASS |

No candidate/pending files remained after successful publication. Retained audit
logs/live intermediates were removed from that test directory only after checking;
video, PTS, metadata and original sensor timestamps were retained. This demonstrates
short ext4 finalization, not long-duration or other-device performance acceptance.
RPi Full's other sensor/mode/preview limits remain application-specific.

## Practical use

Use an ext4 microSD or external Linux storage volume. Qualify external storage at
the intended capture mode; this guide does not instruct you to reformat an existing
volume. Check the destination filesystem and available space before recording:

```sh
findmnt -T /path/to/recording-directory
df -h /path/to/recording-directory
```

Completed published recordings may be copied to exFAT transfer media or moved over
the network for Windows use. Transfer media does not become a supported direct
recording target. This document concerns Full's Linux/RPi publication lifecycle;
it does not define Windows or separate LE filesystem requirements.
