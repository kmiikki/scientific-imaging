#!/usr/bin/env python3
"""Browse and run the installed Scientific Imaging applications."""

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import textwrap

VERSION = "1.2.7"
MANAGER = "scientific-imaging-apps-v1"
IDENT = r"[a-zA-Z0-9_][a-zA-Z0-9._-]*"
HERE = Path(__file__).resolve().parent
CATEGORIES = {
    "rpi": "Raspberry Pi Camera",
    "usb": "USB Camera",
    "roi": "ROI Tools",
    "exposure": "Exposure and White Balance",
    "calibration": "Calibration and Focusing",
    "analysis": "Image Analysis",
    "processing": "Image Processing",
    "media": "Video and Media",
    "tools": "Measurement and Resource Tools",
}


def linux_platform(release=Path("/etc/os-release"), model=Path("/proc/device-tree/model")):
    info = {}
    for line in release.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and key in ("ID", "VERSION_CODENAME"):
            info[key] = " ".join(shlex.split(value))
    if info.get("ID") == "ubuntu":
        return "ubuntu"
    if (info.get("ID") in ("debian", "raspbian")
            and info.get("VERSION_CODENAME") == "trixie"
            and model.is_file() and b"Raspberry Pi" in model.read_bytes()):
        return "rpi"
    raise ValueError("supported hosts are Ubuntu and Raspberry Pi OS Trixie")


def statefile(target, name):
    return target / "lib/.sci-apps-v1" / (name + ".json")


def release_path(target, profile):
    return target / "lib" / (profile["name"] + "-" + profile["version"])


def check_command(target, profile, *, allow_absent=False):
    runtime = release_path(target, profile)
    entry = "apps/cam-preview" if profile.get("kind") == "native" else profile["entry"]
    command = target / profile["category"] / profile["name"]
    link = "../lib/" + runtime.name + "/" + entry
    if command.is_symlink():
        if os.readlink(command) != link or command.lstat().st_uid != target.stat().st_uid:
            raise ValueError("command symlink does not match the owned relative path: " + str(command))
    elif command.exists() or not allow_absent:
        raise ValueError("managed command is missing or foreign: " + str(command))
    return command, link


def read_record(target, path, name, *, object_pairs_hook=None, whole=False):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022
            or info.st_uid not in (0, os.geteuid())):
        raise ValueError("untrusted application ownership record: " + str(path))
    record = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=object_pairs_hook)
    if (not isinstance(record, dict) or record.get("manager") != MANAGER
            or record.get("target") != str(target) or not isinstance(record.get("profile"), dict)
            or record["profile"].get("name") != name):
        raise ValueError("application belongs to another installation: " + str(path))
    return record if whole else record["profile"]


def linux_applications(target, platform):
    entries = json.loads((HERE / "app-catalog.json").read_text(encoding="utf-8"))
    registry = statefile(target, "unused").parent
    if not registry.exists():
        return {}
    if target.resolve() != target or registry.resolve() != registry:
        raise ValueError("installation prefix and registry must be canonical: " + str(target))
    owner = target.stat().st_uid
    for folder in (target, target / "lib", registry):
        info = folder.stat()
        if info.st_uid != owner or info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o022:
            raise ValueError("untrusted installation directory: " + str(folder))
    installed = {}
    for entry in entries:
        name = entry["name"]
        if platform not in entry["platforms"] or not re.fullmatch(IDENT, name):
            continue
        path = statefile(target, name)
        try:
            profile = read_record(target, path, name)
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as error:
            print(f"SPi: skipping {name}: {error}. Run installer diagnostics.", file=sys.stderr)
            continue
        try:
            group = "bin-rpi" if entry["platforms"] == ["rpi"] else "bin"
            internal = profile.get("entry", "apps/cam-preview")
            if (not re.fullmatch(IDENT, profile["version"]) or profile["category"] != group
                    or not all(re.fullmatch(IDENT, part) for part in internal.split("/"))
                    or internal not in profile["files"] or path.stat().st_uid != owner):
                raise ValueError("invalid application ownership profile")
            command, _ = check_command(target, profile)
            executable = release_path(target, profile) / internal
            info = executable.stat()
            if (command.parent.resolve() != command.parent or executable.resolve() != executable
                    or not stat.S_ISREG(info.st_mode) or info.st_uid != owner
                    or command.parent.stat().st_uid != owner or command.parent.stat().st_mode & 0o022
                    or info.st_mode & 0o022 or not os.access(executable, os.X_OK)):
                raise ValueError("managed entry point is not a trusted executable")
        except (KeyError, OSError, TypeError, ValueError) as error:
            print(f"SPi: skipping {name}: {error}. Run installer diagnostics.", file=sys.stderr)
            continue
        installed[name] = dict(entry, command=[str(command)], installed=profile["version"],
                               installed_version=profile.get("application_version"))
    return installed


def category(entry):
    if entry.get("launcher_category"):
        return entry["launcher_category"]
    path = entry["path"]
    if path.startswith("apps/roi/"):
        return "roi"
    if entry["category"] == "camera":
        return "rpi" if entry["platforms"] == ["rpi"] else "usb"
    if path.startswith(("apps/calibration/awb/", "apps/calibration/exposure/")):
        return "exposure"
    if path.startswith("apps/calibration/camera-characterization/") and entry["category"] == "calibration":
        return "exposure"
    if entry["category"] == "calibration" or path.startswith("apps/geometry/"):
        return "calibration"
    return "media" if entry["category"] == "media" else "analysis"


def find(entries, query=""):
    words = query.casefold().split()
    return [entry for name, entry in sorted(entries.items())
            if all(word in " ".join((name, entry["title"], entry["description"],
                                    CATEGORIES[category(entry)])).casefold() for word in words)]


def describe(entry):
    print(f'{entry["name"]} | {entry["title"]}')
    print(entry["description"])
    print(f'Catalog version: {entry["version"]}')
    if entry.get("installed_version"):
        print(f'Installed application version: {entry["installed_version"]}')
    print(f'Managed release or file ID: {entry["installed"]}')
    if entry.get("limitations"):
        print(entry["limitations"])


def split_arguments(value):
    if os.name != "nt":
        return shlex.split(value)
    if not value.strip():
        return []
    import ctypes
    from ctypes import wintypes

    split = ctypes.windll.shell32.CommandLineToArgvW
    split.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int))
    split.restype = ctypes.POINTER(wintypes.LPWSTR)
    release = ctypes.windll.kernel32.LocalFree
    release.argtypes = (wintypes.HLOCAL,)
    release.restype = wintypes.HLOCAL
    size = ctypes.c_int()
    result = split("spi " + value, ctypes.byref(size))
    if not result:
        raise ctypes.WinError()
    try:
        return [result[index] for index in range(1, size.value)]
    finally:
        release(ctypes.cast(result, wintypes.HLOCAL))


def working_directory(value, current):
    path = (current / Path(value).expanduser()).resolve(strict=True)
    if not path.is_dir() or not os.access(path, os.X_OK):
        raise ValueError("inaccessible working directory: " + str(path))
    return path


def execute(entry, arguments, cwd, run):
    name = entry["name"]
    if name == "spi":
        print("Scientific Imaging is the current launcher.")
        return 0
    command = [*entry["command"], *arguments]
    format_command = subprocess.list2cmdline if os.name == "nt" else shlex.join
    print(f"Launching in {cwd}: {format_command(command)}", flush=True)
    try:
        result = run(name, command, arguments, cwd)
    except KeyboardInterrupt:
        print("Application interrupted.", file=sys.stderr)
        return 130
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"{name}: {error}", file=sys.stderr)
        return 1
    if result:
        problem = f"signal {-result}" if result < 0 else f"exit status {result}"
        print(f"{name}: {problem}.", file=sys.stderr)
    return 128 - result if result < 0 else result


def display(entries, *, numbered=False):
    if not entries:
        print("No matching installed applications.")
    for index, entry in enumerate(entries, 1):
        prefix = f"{index:2}. " if numbered else ""
        print(f'{prefix}{entry["name"]:24} {entry["version"]:8} {entry["title"]}')


def choose(entries, cwd, run):
    if not entries:
        display(entries)
        return
    display(entries, numbered=True)
    answer = input("Application number [Enter = back]: ").strip()
    if not answer:
        return
    if not answer.isascii() or not answer.isdecimal() or not 1 <= int(answer) <= len(entries):
        print("Invalid application number.")
        return
    entry = entries[int(answer) - 1]
    describe(entry)
    arguments = split_arguments(input("Arguments [Enter = none]: "))
    execute(entry, arguments, cwd, run)


def menu_actions(width):
    actions = ("a. All installed", "s. Search", "w. Working directory",
               "c. Change directory", "0. Exit")
    gap = "   "
    cell_width = max(map(len, actions))
    if width < cell_width:
        return "\n".join(textwrap.fill(action, width) for action in actions)
    columns = (width + len(gap)) // (cell_width + len(gap))
    rows = (actions[start:start + columns] for start in range(0, len(actions), columns))
    return "\n".join(gap.join(action.ljust(cell_width) for action in row).rstrip() for row in rows)


def menu(discover, cwd, run):
    while True:
        entries = discover()
        width = shutil.get_terminal_size().columns
        print("\n" + textwrap.fill(f"Scientific Imaging | {cwd}", width))
        installed = find(entries)
        groups = {
            str(index): (label, [entry for entry in installed if category(entry) == key])
            for index, (key, label) in enumerate(CATEGORIES.items(), 1)
        }
        for index, (label, candidates) in groups.items():
            if candidates:
                print(textwrap.fill(f"{index}. {label} ({len(candidates)})", width))
        print("\n" + menu_actions(width))
        try:
            choice = input("Selection: ").strip().lower()
            if choice in ("0", "q", "quit"):
                return 0
            if choice in groups and groups[choice][1]:
                choose(groups[choice][1], cwd, run)
            elif choice == "a":
                choose(installed, cwd, run)
            elif choice == "s":
                choose(find(entries, input("Search: ")), cwd, run)
            elif choice == "w":
                print(cwd)
            elif choice == "c":
                path = input("Directory [Enter = back]: ").strip()
                if path:
                    cwd = working_directory(path, cwd)
            else:
                print("Invalid selection.")
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        except (OSError, ValueError) as error:
            print(f"SPi: {error}", file=sys.stderr)


def add_arguments(parser):
    listing = parser.add_mutually_exclusive_group()
    listing.add_argument("--list", action="store_true", help="list installed compatible applications")
    listing.add_argument("--search", metavar="QUERY", help="search installed applications")
    listing.add_argument("--info", metavar="NAME", help="describe an installed application")
    parser.add_argument("--cwd", metavar="DIRECTORY", help="choose the working directory for applications")
    parser.add_argument("--version", action="version", version=f"spi {VERSION}")
    commands = parser.add_subparsers(dest="launcher_action")
    run = commands.add_parser("run", help="run an installed application")
    run.add_argument("application")
    run.add_argument("arguments", nargs=argparse.REMAINDER)


def dispatch(args, discover, run):
    cwd = Path.cwd()
    if args.cwd is not None:
        cwd = working_directory(args.cwd, cwd)
    listing = args.list or args.search is not None or args.info is not None
    if args.launcher_action and listing:
        raise ValueError("use either run or an application listing option")
    if args.launcher_action is None and not listing:
        return menu(discover, cwd, run)
    entries = discover()
    if args.list or args.search is not None:
        display(find(entries, args.search or ""))
        return 0
    name = args.info if args.info is not None else args.application
    if name not in entries:
        raise ValueError("application is not installed and compatible: " + name)
    if args.info is not None:
        describe(entries[name])
        return 0
    return execute(entries[name], args.arguments, cwd, run)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    lib = HERE.parents[2]
    target = lib.parent if lib.name == "lib" and HERE.parents[1].name.startswith("spi-") else Path("/opt/sci")
    parser.add_argument("--target", type=Path, default=target, help="managed installation prefix")
    parser.add_argument("--desktop", action="store_true", help=argparse.SUPPRESS)
    add_arguments(parser)
    args = parser.parse_args(argv)
    if args.desktop:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            parser.error('the desktop workflow requires an interactive terminal')
        if any((args.cwd, args.list, args.search is not None, args.info, args.launcher_action)):
            parser.error('the desktop workflow does not accept application arguments')
        # The installed command also runs with Python's isolated search path.
        sys.path.insert(0, str(HERE))
        from spi_experiment import start
        return start(args.target, working_directory)

    def run(name, command, arguments, cwd):
        return subprocess.run(command, cwd=cwd).returncode

    def discover():
        import fcntl

        platform = linux_platform()
        if not args.target.parent.exists():
            return linux_applications(args.target, platform)
        fd = os.open(args.target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            return linux_applications(args.target, platform)
        finally:
            os.close(fd)

    return dispatch(args, discover, run)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit("SPi: " + str(error))
