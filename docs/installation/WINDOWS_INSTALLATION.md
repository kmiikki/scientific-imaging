# Scientific Imaging installation on Windows

Use an ordinary local account on Windows 11 x64, a reviewed extracted SPi Windows
test package, and the existing Scientific Python `science` environment. Retain
the package SHA-256 with the test record. The installer uses the catalog in
`scripts/install/app-catalog.json` and the Windows support and dependency
overrides in `scripts/install/windows/windows-catalog.json`. This selects 63
commands, including DirectShow still capture, timelapse, the Light Edition
recorder, ROI and color-temperature tools, general image/video analysis, and the Scientific Imaging application launcher.
The source package also includes the original platform-specific applications.
CSI requires Raspberry Pi. USB Full and the V4L2-specific calibrators require
Linux. Windows camera configuration discovery uses best-effort PnP enumeration.

## Install, run and inspect

In Windows PowerShell 5.1 or PowerShell 7, start at the extracted package root.
The default destination is `%LOCALAPPDATA%\ScientificImaging`. A custom NTFS
target can be supplied before the action with `--target PATH`. Its parent
must already exist. Use a separate local directory for user data.

```powershell
$spi = (Resolve-Path .\scripts\install\windows\spi.ps1).Path
& $spi list
& $spi plan
& $spi install
& $spi diagnose
& $spi list
```

The launcher prefers `SPI_SCIENCE_PREFIX`, then an active `science` environment,
then `MAMBA_ROOT_PREFIX\envs\science`. It also checks the normal Home location
and the user's Conda environment registry. Resolve ambiguous installations by
selecting the exact existing environment, for example
`$env:SPI_SCIENCE_PREFIX = "$HOME\micromamba\envs\science"`. The launcher
sets the interpreter, Library DLL and Scripts search paths for its process.
Use the existing Scientific Python installer to provision Python packages.
The plan reports missing imports/commands and checks FFmpeg for DirectShow when
required. The complete catalog includes `mkvmerge` for video retiming. To install
selected tools use the same repeated `--app NAME` arguments on plan and install:

```powershell
$picks = @('--app','camera-usb.py','--app','tlcam-usb.py','--app','vrecorder_le.py','--app','roi-info.py')
& $spi plan @picks
& $spi install @picks
```

Run programs from the desired data directory. The installed dispatcher works
after the package is moved. Use the extracted **new** package for updates.
The catalog tracks launcher availability; some commands share library files.
The manifest records the exact source digest of each file, the selected
interpreter, installed commands and a SHA-256 payload identifier. `list`
displays per-command entry-file digests and `diagnose` verifies the full
installed file set and selected runtime dependencies.

```powershell
$installed = Join-Path $env:LOCALAPPDATA 'ScientificImaging\runtime\scripts\install\windows\spi.ps1'
& $installed
& $installed menu --list
& $installed menu --search timelapse
& $installed menu --info roi-info.py
& $installed menu run roi-info.py --help
& $installed menu run spi-docs manual
& $installed menu run spi-docs color
& $installed run roi-info.py --help
& $installed run camera-usb.py --list-cameras
& $spi reinstall --plan
& $spi reinstall
& $spi repair --plan
& $spi repair
& $spi update --plan
& $spi update
& $spi diagnose
& $spi remove --plan
& $spi remove
```

Run the installed `spi.ps1` without arguments for the umbrella launcher or use
the explicit `menu` action. It reads the installed command selection and uses
the existing `science` interpreter. The menu returns after each command and
shows unsuccessful exits. Its working directory starts in your current
PowerShell directory. Use `c` to change it for the menu session or pass
`menu --cwd "C:\Data\Run folder" run NAME`. In the launcher, use `a` to list
and `s` to search. An existing
explicit Windows selection can add `spi` with `update` by passing all retained
command names and `--app spi` as the replacement selection. The management
dispatcher also provides the menu with other selections.

The standard installation includes both offline PDFs. From the installed
dispatcher's folder, the dedicated command also accepts the same selections.

```powershell
$manuals = Join-Path (Split-Path -Parent $installed) 'spi-docs.ps1'
& $manuals --help
& $manuals manual
& $manuals color
```

The standard install also adds both manuals to the **Scientific Imaging**
group in the user's Start menu when available. They open in the default PDF
viewer. In SSH and headless sessions the command prints the absolute local
path. Updates replace the managed PDFs and removal clears managed shortcuts.
Custom prefixes support the PowerShell launcher and the umbrella menu.

Install and update show the suite and application versions, the changes,
and counts for unchanged applications. A changed payload can retain its
application version. Use `--verbose` for unchanged commands, the
interpreter and installation paths, and the payload SHA-256. Use
`--debug` for error tracebacks. Reinstall restores
missing managed files. An update of a full installation selects every command in the new catalog. An explicit installation keeps its previous selection by default.
When updating or reinstalling from the 90-command pilot, the installer
reports the eleven retired commands and removes their verified files.
Earlier progressive graph commands are also recognized. If the entire previous
selection was retired, a dry run reports `PLAN REMOVE` and applying the operation
removes the owned runtime. `repair` runs the verified reinstall transaction.
Measurement files and
operator configuration beside it remain intact. Modified or foreign files
inside the runtime cause the operation to stop.

Explicit `--app` arguments to update define the replacement selection. SPi
builds the replacement in a sibling directory, verifies it, switches the
runtime and removes the previous verified files. A retry handles interrupted
directory swaps. Close running applications before maintenance. Existing
data beside the runtime remains user-owned. If SPi finds unexpected or edited
files **inside** its runtime, it reports their paths and stops. Move that data
to your measurement/configuration directory and restore any edited managed
file from the matching trusted package, or remove that individual managed file
after retaining your copy and use `reinstall`. Reparse points are refused.
After a process/power interruption, a partially written file may require
inspection before another attempt. Save the original diagnostic before recovery.

## Physical Windows acceptance (pending)

1. Verify the archive checksum, record Windows build, camera ID/model/driver,
   Science prefix, FFmpeg build, installed payload identifier and display.
   Run plan on a fresh NTFS test target. Verify that a failing prerequisite
   returns nonzero and the plan creates no runtime. Install and diagnose.
2. Save a user-owned `camera.json` or measurement beside the managed
   `runtime` directory and record its SHA-256. Repeat install, reinstall,
   and update from a second package with a real payload change (or update
   to a different explicit command selection). Expect one active runtime,
   correct installed versions, no previous/staging directories, and the same
   user-file hash. Add a synthetic foreign file inside the runtime to verify
   removal refuses it; move the test file to the data directory and retry.
3. From an unrelated user-data directory start `roi-info.py --help` and an
   installed general GUI tool. From `camera-usb.py --list-cameras` select the
   reported one-based number and record `camera-usb.py --camera-number N --once
   --output-dir PATH` through the dispatcher. Verify the saved image, size,
   metadata and camera reopen. For timelapse use a verified camera.json,
   launch `tlcam-usb.py --auto-start --interval 1 --max-frames 3 --output-dir PATH`
   and check numbered images, timing and clean exit. Check each selected
   calibration or ROI tool using a fixed target and controls advertised by that
   specific camera; record unsupported controls and observation separately.
4. Run the installed LE smoke runner pointing `-Python` to the same verified
   `science\python.exe`; supply a fresh NTFS output directory. Complete
   the existing FOV, ROI, display, timestamp, cleanup and reopen checks.
   Check FFprobe frame/PTS evidence and actual measured frame rate.
   [Windows LE smoke procedure](../testing/WINDOWS_LE_HARDWARE_SMOKE_TEST.md)
5. Remove, check saved user data and the absence of the managed runtime,
   then reinstall once from the same archive and check clean startup.
   Record the outcomes separately for the installer, each camera and each
   application. Earlier Windows 11 ELP and LifeCam LE runs passed A–I in
   separate sessions; high requested frame rates were not achieved. That
   previous physical evidence and Linux-hosted lifecycle tests precede the
   physical acceptance of this Windows installer.

The camera-free lifecycle suite is `python -B scripts/install/windows/test_spi_windows.py -v`.
It exercises install, KEEP, reinstall, update, recovery, rollback, ownership
and removal with temporary targets. Windows runs also exercise its native
mutex, file sharing and reparse-point behavior.
