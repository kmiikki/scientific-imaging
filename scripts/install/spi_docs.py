#!/usr/bin/env python3
"""Open the installed Scientific Imaging manuals without network access."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
TITLES = {
    "manual": ("User Guide", "User_Guide"),
    "color": ("Color Calibration Guide", "Color_Calibration_Guide"),
}


def version():
    catalog = json.loads((HERE / "app-catalog.json").read_text(encoding="utf-8"))
    return next(row["version"] for row in catalog if row["name"] == "spi-docs")


def manual_path(selection, release):
    base = HERE.parents[1] / "docs" / "manuals"
    return base / f"Scientific_Imaging_{release}_{TITLES[selection][1]}.pdf"


def desktop_available():
    if any(os.environ.get(key) for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")):
        return False
    if os.name == "nt":
        return os.environ.get("SESSIONNAME", "").casefold() not in ("", "services")
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def open_pdf(path):
    if os.name == "nt":
        os.startfile(str(path))
        return
    mime = shutil.which('xdg-mime')
    if sys.platform.startswith('linux') and mime:
        try:
            default = subprocess.run([mime, 'query', 'default', 'application/pdf'], text=True,
                                     capture_output=True, timeout=3).stdout.strip().lower()
        except (OSError, subprocess.SubprocessError):
            default = ''
        # Some Trixie desktops associate PDFs with GIMP's image import dialog.
        # Open the guide directly in a locally available PDF reader in that case.
        if default in ('gimp.desktop', 'org.gimp.gimp.desktop'):
            viewer = next((exe for name in ('evince', 'atril', 'okular', 'qpdfview', 'zathura', 'mupdf')
                           if (exe := shutil.which(name))), None)
            if viewer:
                process = subprocess.Popen([viewer, str(path)], stdin=subprocess.DEVNULL, start_new_session=True)
                try:
                    if process.wait(timeout=.25) == 0:
                        return
                except subprocess.TimeoutExpired:
                    return
    viewer = shutil.which("xdg-open")
    if viewer:
        invocation = [viewer, str(path)]
    else:
        gio = shutil.which("gio")
        if not gio:
            raise OSError("no desktop PDF opener was found")
        invocation = [gio, "open", str(path)]
    subprocess.run(invocation, check=True)


def main(argv=None):
    release = version()
    parser = argparse.ArgumentParser(prog="spi-docs", description=__doc__)
    parser.add_argument("--version", action="version", version=f"spi-docs {release}")
    commands = parser.add_subparsers(dest="selection")
    for name, (title, _) in TITLES.items():
        commands.add_parser(name, help=f"open or print the path to the {title}")
    args = parser.parse_args(argv)
    selection = args.selection
    if selection is None:
        if not sys.stdin.isatty():
            parser.print_help()
            return 0
        choices = {"0": None, **{str(index): name for index, name in enumerate(TITLES, 1)}}
        for number, name in choices.items():
            label = TITLES[name][0] if name else "Exit"
            print(f"{number}. {label}")
        try:
            choice = input("Select a manual [0]: ").strip() or "0"
        except (EOFError, KeyboardInterrupt):
            return 0
        if choice not in choices:
            parser.error("select an available manual")
        selection = choices[choice]
        if selection is None:
            return 0
    path = manual_path(selection, release)
    if not path.is_file():
        raise FileNotFoundError(f"manual missing: {path}. Run installer diagnostics or repair.")
    if desktop_available():
        try:
            open_pdf(path)
            return 0
        except (OSError, subprocess.SubprocessError) as error:
            print(f"SPi: could not open the PDF viewer: {error}", file=sys.stderr)
    print(path)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, StopIteration, ValueError) as error:
        sys.exit(f"SPi: {error}")
