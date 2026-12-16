# Scientific Imaging 1.2.4 deployment and verification

This patch updates the Scientific Imaging suite, installers, `spi` and
`spi-docs` to 1.2.4. Cam-imgcheck is 0.3.1. The
[application catalog](../installation/APPLICATION_VERSIONS.md) lists the
versions for the rest of the suite.

## User interface

- The main `spi` menu reads the current terminal width and displays the
  actions in aligned columns. The `0. Exit` action fits on a single line in
  the default desktop terminal.
- Cam-imgcheck places Now and Max on separate lines when the combined text
  exceeds the available width. The plot keeps its height and the text uses
  rounded decimal integers with thousands separators. Samples keep their
  original precision.

## Upgrade

From the reviewed source, preview the existing selections with
`./update.sh --all --plan`. For a system installation, run
`sudo ./update.sh --all`, then `./diagnose.sh --all`. On Windows, use the
new source and the [managed update procedure](../installation/WINDOWS_INSTALLATION.md).

The new [User Guide](https://github.com/kmiikki/scientific-imaging/blob/cc94e0a7bb2230bfa01e5942c03f4b7ae6b9338b/docs/manuals/Scientific_Imaging_1.2.4_User_Guide.pdf)
and [Color Calibration Guide](https://github.com/kmiikki/scientific-imaging/blob/cc94e0a7bb2230bfa01e5942c03f4b7ae6b9338b/docs/manuals/Scientific_Imaging_1.2.4_Color_Calibration_Guide.pdf)
are available offline through `spi-docs manual` and `spi-docs color`.

## Verification

| Area | Evidence |
| --- | --- |
| Linux and Windows installer regression tests | 68 Linux installer tests, 15 Windows manager tests run on Linux, 3 catalog tests and 2 ROI installation tests passed. Package manifests retained 77 Raspberry Pi, 67 Ubuntu and 63 Windows commands. |
| Raspberry Pi OS Trixie upgrade | An isolated installation from the published 1.2.3 tag updated the three affected components and kept the fourth selected command. Diagnostics passed for all four. The sample ROI file and the active installation receipts matched their pre-test checksums. A read-only upgrade plan for the active installation selected all 77 existing commands. |
| `spi` | The installed command listed and searched the selected applications and launched Cam-imgcheck with arguments in the chosen working directory. Terminal widths of 32, 48, 80 and 120 columns passed. An XDG desktop launcher opened the default 80 × 24 LXTerminal on a virtual display. `0. Exit` fit and typing `0` exited the menu. |
| Cam-imgcheck | All 43 camera-free regressions and 8 overlay regressions passed on OpenCV 4.10.0. Two-line labels fit the 334- and 336-pixel test previews, and a 480-pixel preview used one line. The tests covered the original plotting space, independent overlay controls, defaults and numerical precision. The [336-pixel window](../cam-imgcheck/sharpness-narrow.png) shows a synthetic line-pair target on the virtual display. |
| Manuals | The 29-page User Guide and 10-page Color Calibration Guide were rendered and reviewed. Both PDFs returned by the updated `spi-docs` matched the candidate documentation byte for byte. |

The Raspberry Pi test used a temporary prefix and synthetic camera data. The
active installation continues to run the published 1.2.3 release. Windows
manager coverage comes from automated tests on Linux.
