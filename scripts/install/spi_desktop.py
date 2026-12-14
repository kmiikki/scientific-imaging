"""Register the two offline manuals in standard desktop application menus."""

import base64
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

LINUX_PREFIX = Path("/opt/sci")
LINUX_MENU = Path("/usr/local/share/applications")
LINUX_SYSTEM_MENU = Path("/usr/share/applications")
LABELS = {
    "manual": ("user-guide", "Scientific Imaging User Guide"),
    "color": ("color-calibration", "Scientific Imaging Color Calibration Guide"),
}

WINDOWS_SHORTCUTS = r"""
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$programs = $shell.SpecialFolders.Item('Programs')
if ([string]::IsNullOrWhiteSpace($programs)) { throw 'The Start menu Programs folder is unavailable.' }
if ($programs.StartsWith('\\') -or
        [System.IO.DriveInfo]::new([System.IO.Path]::GetPathRoot($programs)).DriveType -eq 'Network') {
    throw 'The Start menu Programs folder is on a network share.'
}
$folder = Join-Path $programs 'Scientific Imaging'
$install = $env:SPI_DOCS_SHORTCUT_ACTION -eq 'install'
if (!(Test-Path -LiteralPath $folder)) {
    if (!$install) { exit 0 }
    New-Item -ItemType Directory -Path $folder | Out-Null
}
$item = Get-Item -LiteralPath $folder -Force
if (!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw "Conflicting Start menu path: $folder"
}
$entries = [ordered]@{
    manual = 'Scientific Imaging User Guide'
    color = 'Scientific Imaging Color Calibration Guide'
}
$removed = $false
foreach ($mode in $entries.Keys) {
    $path = Join-Path $folder ($entries[$mode] + '.lnk')
    $arguments = '-NoProfile -WindowStyle Hidden -File "' + $env:SPI_DOCS_DISPATCHER + '" ' + $mode
    if (Test-Path -LiteralPath $path) {
        $item = Get-Item -LiteralPath $path -Force
        if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            Write-Warning "Leaving foreign Start menu entry unchanged: $path"
            continue
        }
        $link = $shell.CreateShortcut($path)
        if ($link.TargetPath -ne $env:SPI_DOCS_POWERSHELL -or $link.Arguments -ne $arguments -or
                $link.Description -ne 'Scientific Imaging managed documentation') {
            Write-Warning "Leaving foreign Start menu entry unchanged: $path"
            continue
        }
        if (!$install) {
            Remove-Item -LiteralPath $path
            $removed = $true
        }
        continue
    }
    if ($install) {
        $link = $shell.CreateShortcut($path)
        $link.TargetPath = $env:SPI_DOCS_POWERSHELL
        $link.Arguments = $arguments
        $link.WorkingDirectory = $programs
        $link.Description = 'Scientific Imaging managed documentation'
        $link.Save()
    }
}
if ($removed -and !(Get-ChildItem -LiteralPath $folder -Force | Select-Object -First 1)) {
    Remove-Item -LiteralPath $folder
}
"""


def linux_entry(target, mode, label):
    launcher = target / "bin/spi-docs"
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={label}\n"
        f"TryExec={launcher}\n"
        f"Exec={launcher} {mode}\n"
        "Icon=help-browser\n"
        "Terminal=false\n"
        "Categories=Education;Science;\n"
        "X-ScientificImaging-Managed=true\n"
    ).encode()


def sync_linux(target, *, install, trust):
    if target != LINUX_PREFIX or not (LINUX_MENU.is_dir() or LINUX_SYSTEM_MENU.is_dir()):
        return
    try:
        if not LINUX_MENU.exists():
            if not install:
                return
            trust(LINUX_MENU.parent)
            LINUX_MENU.mkdir(mode=0o755)
        trust(LINUX_MENU)
        for mode, (slug, label) in LABELS.items():
            path = LINUX_MENU / f"scientific-imaging-{slug}.desktop"
            contents = linux_entry(target, mode, label)
            try:
                status = path.lstat()
            except FileNotFoundError:
                if install:
                    with tempfile.NamedTemporaryFile(dir=LINUX_MENU) as temp:
                        temp.write(contents)
                        temp.flush()
                        Path(temp.name).chmod(0o644)
                        os.link(temp.name, path)
                continue
            if (not stat.S_ISREG(status.st_mode) or status.st_uid != os.geteuid()
                    or status.st_mode & 0o022 or path.read_bytes() != contents):
                print(f"SPi: foreign desktop entry preserved: {path}", file=sys.stderr)
            elif not install:
                path.unlink()
    except (OSError, ValueError) as error:
        print(f"SPi: could not update desktop shortcuts: {error}", file=sys.stderr)


def sync_windows(root, *, install):
    local = os.environ.get("LOCALAPPDATA")
    system = os.environ.get("SystemRoot")
    if os.name != "nt" or not local or not system or root != (Path(local) / "ScientificImaging").resolve():
        return
    powershell = Path(system) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = dict(os.environ, SPI_DOCS_SHORTCUT_ACTION="install" if install else "remove",
               SPI_DOCS_POWERSHELL=str(powershell),
               SPI_DOCS_DISPATCHER=str(root / "runtime/scripts/install/windows/spi-docs.ps1"))
    try:
        encoded = base64.b64encode(WINDOWS_SHORTCUTS.encode("utf-16-le")).decode("ascii")
        done = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                              env=env, capture_output=True, text=True, errors="replace", timeout=30)
        for output in (done.stdout, done.stderr):
            if output.strip():
                print(output.strip(), file=sys.stderr)
        if done.returncode:
            print(f"SPi: Start menu shortcut update exited with status {done.returncode}.", file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as error:
        print(f"SPi: could not update Start menu shortcuts: {error}", file=sys.stderr)
