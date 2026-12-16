"""Install and run SPi in an existing Windows Scientific Python environment."""
import argparse
from contextlib import contextmanager, ExitStack
import hashlib
import importlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import stat
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[3]
MANAGER = "scientific-imaging-windows-v1"
RETIRED_COMMANDS = frozenset({
    "aspectrum.py",
    "datamerge.py",
    "rgbmean-unit.py",
    "rgbxy-d.py",
    "rgbxy-panalyze.py",
    "rgbxy_3in1.py",
    "roi-aselect.py",
    "roi-manual.py",
    "roixy-crop.py",
    "roixy.py",
    "tlgraph-csv.py",
    "tlgraphs-rgb.py",
    "tlgraphs-xy.py",
    "xy-sgraph.py",
})
RECEIPT = ".spi-manifest.json"
LAUNCHER = "scripts/install/spi_launcher.py"
DESKTOP = "scripts/install/spi_desktop.py"
MANAGEMENT = ("scripts/install/app-catalog.json", "scripts/install/windows/windows-catalog.json",
              "scripts/install/windows/spi_windows.py", "scripts/install/windows/spi.ps1", LAUNCHER, DESKTOP,
              "scripts/install/spi_output.py")
spec = importlib.util.spec_from_file_location("spi_launcher", SOURCE / LAUNCHER)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)
spec = importlib.util.spec_from_file_location("spi_desktop", SOURCE / DESKTOP)
desktop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desktop)
spec = importlib.util.spec_from_file_location("spi_output", SOURCE / MANAGEMENT[-1])
output = importlib.util.module_from_spec(spec)
spec.loader.exec_module(output)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, indent=2).encode("ascii")


def catalog(source):
    base = {row["name"]: row for row in json.loads((source / MANAGEMENT[0]).read_text(encoding="utf-8"))}
    supported = json.loads((source / MANAGEMENT[1]).read_text(encoding="utf-8"))
    return {name: {**base[name], **overrides} for name, overrides in supported.items()}


def safe_path(path):
    """Refuse symbolic links and Windows junctions before enumerating or writing."""
    for item in (path, *path.parents):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"Redirected path: {item}")


def payload_paths(source, entries):
    """Keep dynamic imports in the original layout. Share one library per installation."""
    names = {r["path"] for r in entries.values()}
    for row in entries.values():
        for name in (*row.get("payload_files", ()), *row.get("extra_payload_files", ())):
            path = PurePosixPath(name)
            if (path.is_absolute() or ".." in path.parts or path.as_posix() != name
                    or "\\" in name or PureWindowsPath(name).drive):
                raise ValueError(f"Invalid dependency path: {name}")
            names.add(name)
    names.update(("LICENSE", "THIRD_PARTY_NOTICES.md"))
    if any(entry["path"].startswith("apps/analysis/color/") for entry in entries.values()):
        names.update(("apps/analysis/color/rpi-camera-MIT.txt",
                      "apps/analysis/color/pchip-onset-analysis-MIT.txt"))
    directories = ["LICENSES", "shared/usb-tools/camera_tests_10"]
    if {"camera-usb.py", "tlcam-usb.py", "vrecorder_le.py", "vrecorder-playback.py"} & entries.keys():
        directories.extend(("apps/capture/usb/camera_shared", "apps/capture/usb/capture_common",
                            "apps/capture/usb/tlcam", "apps/capture/usb/vrecorder"))
    for directory in directories:
        names.update(p.relative_to(source).as_posix() for p in (source / directory).rglob("*")
                     if p.suffix in (".py", ".txt") and p.is_file() and "__pycache__" not in p.parts)
    if {"imgprof.py", "build_maps.py"} & entries.keys():
        names.update(("apps/analysis/image/sres.py", "apps/analysis/image/superres.py"))
    if {"ptbatch.py", "ptransform_extended.py"} & entries.keys():
        names.add("apps/geometry/perspective/perspective_core.py")
    if "roi-camera-usb.py" in entries:
        names.add("apps/roi/editor/roi-select.py")
        for directory in ("apps/capture/usb/camera_shared", "apps/capture/usb/capture_common"):
            names.update(p.relative_to(source).as_posix() for p in (source / directory).glob("*.py"))
    if "vrecorder_le.py" in entries:
        names.update(("apps/capture/usb/tools/windows_le_smoke.py", "apps/capture/usb/tools/windows_le_smoke.ps1"))
    if "plot_awb.py" in entries:
        names.add("apps/calibration/awb/awb_analysis.py")
    return names


def source_map(source, entries):
    names = set(MANAGEMENT) | payload_paths(source, entries)
    for name in names:
        safe_path(source / name)
    return {name: digest((source / name).read_bytes()) for name in sorted(names)}


def manifest(source, root, entries, selection):
    files = source_map(source, entries)
    commands = {name: r["path"] for name, r in entries.items()}
    body = {"manager": MANAGER, "target": str(root), "python": sys.executable,
            "commands": commands, "files": files, "selection": selection}
    body["version"] = digest(encoded(body))
    return body


def read_receipt(folder, root):
    safe_path(folder)
    marker = folder / RECEIPT
    safe_path(marker)
    record = json.loads(marker.read_text(encoding="ascii"))
    check = dict(record)
    claimed = check.pop("version")
    if (check["manager"] != MANAGER or check["target"] != str(root)
            or digest(encoded(check)) != claimed):
        raise ValueError(f"Unrecognized or invalid SPi manifest in {folder}")
    return record


def inspect(folder, root, *, partial=False):
    record = read_receipt(folder, root)
    marker = folder / RECEIPT
    found = {}
    directories = []
    known_dirs = {p.as_posix() for name in record["files"] for p in Path(name).parents}

    def walk_error(error):
        raise error

    for directory, dirs, files in os.walk(folder, onerror=walk_error):
        base = Path(directory)
        for n in dirs:
            item = base / n
            safe_path(item)
            if item.relative_to(folder).as_posix() not in known_dirs:
                raise ValueError(f"Unmanaged directory: {item}")
            directories.append(item)
        for n in files:
            item = base / n
            safe_path(item)
            if item == marker:
                continue
            name = item.relative_to(folder).as_posix()
            if name not in record["files"] or digest(item.read_bytes()) != record["files"][name]:
                raise ValueError(f"Unmanaged or modified file: {item}")
            found[name] = item
    if not partial and found.keys() != record["files"].keys():
        raise ValueError(f"Missing managed files in {folder}. Use reinstall to restore them.")
    return record, found, directories


def purge(folder, root):
    record, found, directories = inspect(folder, root, partial=True)
    for item in found.values():
        item.unlink()
    for item in sorted(directories, key=lambda p: len(p.parts), reverse=True):
        item.rmdir()
    (folder / RECEIPT).unlink()
    folder.rmdir()


@contextmanager
def lock(root):
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.ReleaseMutex.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        name = "Global\\SPi-" + digest(os.path.normcase(str(root)).encode())
        handle = kernel.CreateMutexW(None, False, name)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if kernel.WaitForSingleObject(handle, 0) not in (0, 128):
                raise ValueError("Another SPi operation is active")
            try:
                yield
            finally:
                kernel.ReleaseMutex(handle)
        finally:
            kernel.CloseHandle(handle)
    else:
        # Allows regression testing the transaction on a POSIX filesystem.
        import fcntl
        descriptor = os.open(root.parent, os.O_RDONLY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(descriptor)


@contextmanager
def runtime_lease(folder, *, shared):
    """Readers may coexist. Check exclusive access before replacing the runtime."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                      wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        # Open the directory for reading; share reads while a launched application is active.
        handle = kernel.CreateFileW(str(folder), 0x80000000, 1 if shared else 0,
                                    None, 3, 0x02000000, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            kernel.CloseHandle(handle)
    else:
        import fcntl
        descriptor = os.open(folder, os.O_RDONLY)
        try:
            fcntl.flock(descriptor, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            yield
        finally:
            os.close(descriptor)


def recover(root, *, apply):
    current, previous, stage, removed = (root / n for n in ("runtime", ".spi-previous", ".spi-next", ".spi-removed"))
    for folder in (previous, stage, removed):
        safe_path(folder)
        if folder.exists():
            if not apply:
                raise ValueError(f"Incomplete transaction at {folder}; retry a lifecycle operation")
            if folder == previous and not current.exists():
                inspect(folder, root, partial=True)
                folder.rename(current)
            else:
                if folder == previous:
                    inspect(current, root)
                purge(folder, root)



def remove_runtime(current, root):
    """Move a verified runtime aside and purge only its owned files under the management lock."""
    tomb = root / ".spi-removed"
    current.rename(tomb)
    purge(tomb, root)


def stage_payload(source, stage, record):
    stage.mkdir()
    (stage / RECEIPT).write_bytes(encoded(record))
    for name, checksum in record["files"].items():
        dest = stage / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = (source / name).read_bytes()
        if digest(data) != checksum:
            raise ValueError(f"Source changed during installation: {name}")
        with dest.open("xb") as stream:
            stream.write(data)


def dependencies(entries):
    problems = []
    for name in sorted({n for row in entries.values() for n in row.get("python", [])}):
        try:
            importlib.import_module(name)
        except (ImportError, OSError) as error:
            problems.append(f"{name}: {error}")
    for tool in sorted({n for row in entries.values() for n in row.get("commands", [])}):
        path = shutil.which(tool)
        if not path:
            problems.append(f"Missing command {tool}")
    if any("ffmpeg" in r.get("commands", []) and r.get("hardware") for r in entries.values()) and shutil.which("ffmpeg"):
        result = subprocess.run(["ffmpeg", "-hide_banner", "-devices"], capture_output=True,
                                text=True, errors="replace", timeout=15)
        if result.returncode or "dshow" not in result.stdout + result.stderr:
            problems.append("FFmpeg DirectShow input unavailable")
    if problems:
        raise ValueError("\n".join(problems))


def require_write_access(root):
    directory = root if root.is_dir() else root.parent
    try:
        # Windows access() tests read-only attributes and cannot check ACLs.
        # An immediately closed delete-on-close file tests actual creation rights.
        with tempfile.TemporaryFile(dir=directory, prefix=".spi-permissions-"):
            pass
    except PermissionError as error:
        raise PermissionError(f"Write access required for {directory}. Select a writable --target "
                              "or use an account with permission for this installation. "
                              "Use plan for read-only inspection.") from error


def installed_command(current, receipt, name):
    return [sys.executable, "-B", str(current / receipt["commands"][name])]


def menu_applications(root):
    safe_path(root)
    root = root.resolve()
    current = root / "runtime"
    with lock(root):
        recover(root, apply=False)
        if not current.exists():
            raise ValueError("Installation not found")
        receipt = read_receipt(current, root)
        if os.path.normcase(receipt["python"]) != os.path.normcase(sys.executable):
            raise ValueError("Select the installed Scientific Python interpreter: " + receipt["python"])
        compatible = catalog(current)
        installed = {}
        for name, path in receipt["commands"].items():
            entry = compatible.get(name)
            if not entry or path != entry["path"]:
                continue
            safe_path(current / path)
            if (current / path).is_file():
                installed[name] = dict(entry, command=installed_command(current, receipt, name),
                                       installed=receipt["files"][path])
        return installed


def lifecycle_rows(current, source, old, found, new, previous, selected, reinstall):
    installed = old["commands"] if old else {}
    old_files = old["files"] if old else {}
    missing = old_files.keys() - found.keys()
    rows = []
    for name in sorted(installed.keys() | selected.keys()):
        before = previous.get(name, {}).get("version")
        after = selected.get(name, {}).get("version")
        if name in installed:
            old_entry = dict(previous.get(name, {}), path=installed[name])
            before_paths = payload_paths(current, {name: old_entry})
        else:
            before_paths = set()
        if name in selected:
            after_paths = payload_paths(source, {name: selected[name]})
            if name in ("spi", "spi-docs"):
                after_paths.update(MANAGEMENT)
                before_paths.update(MANAGEMENT)
        else:
            after_paths = set()
        if name not in selected:
            kind = "Remove"
        elif name not in installed:
            kind = "Install"
        elif reinstall and missing.intersection(before_paths | after_paths):
            kind = "Repair"
        elif before != after or any(old_files.get(path) != new["files"].get(path)
                                    for path in before_paths | after_paths):
            kind = output.version_action(before, after)
        else:
            kind = "Reinstall" if reinstall else "Keep"
        target_path = selected[name]["path"] if name in selected else None
        command = current / (target_path or installed[name])
        before_sha = old_files.get(installed.get(name), "-")
        after_sha = new["files"].get(target_path, "-")
        rows.append(dict(name=name, before=output.version_label(before, present=name in installed),
                         after=output.version_label(after, present=name in selected), action=kind,
                         details=[f"Command: {command}",
                                  f"Command SHA-256: {before_sha} -> {after_sha}"]))
    return rows


def perform(action, root, source, requested=(), dry=False, command=(), probe=dependencies, *,
            cwd=None, verbose=False, debug=False):
    safe_path(root)
    root = root.resolve()
    interpreter_root = Path(sys.prefix).resolve()
    if root == interpreter_root or root.is_relative_to(interpreter_root):
        raise ValueError("Select a target outside the Python environment")
    current = root / "runtime"
    safe_path(current)
    if root == source or root.is_relative_to(source) or (source.is_relative_to(root) and source != current):
        raise ValueError("Overlapping source and installation target")
    if action in ("install", "update", "reinstall") and source == current:
        raise ValueError("Use the extracted distribution for installation and updates")
    if not root.parent.is_dir():
        raise ValueError(f"Target parent does not exist: {root.parent}")
    mutate = action in ("install", "update", "reinstall", "remove") and not dry
    with ExitStack() as management:
        management.enter_context(lock(root))
        if mutate and (action != "remove" or root.exists()):
            require_write_access(root)
        recover(root, apply=mutate)
        old = None
        found = {}
        if current.exists():
            old, found, _ = inspect(current, root, partial=action == "reinstall")
        if mutate and old:
            with runtime_lease(current, shared=False):
                pass
        if action == "remove":
            if mutate:
                if old:
                    remove_runtime(current, root)
                desktop.sync_windows(root, install=False)
            print("REMOVE" if old else "ABSENT", current)
            return 0
        if action in ("diagnose", "run", "update", "reinstall") and not old:
            raise ValueError("Installation not found")
        lookup = catalog(current if action in ("diagnose", "run") else source)
        if action == "list":
            for name in sorted(set(lookup) | (set(old["commands"]) if old else set())):
                installed = old and name in old["commands"]
                version = old["files"][old["commands"][name]] if installed else "-"
                print(name, "installed" if installed else "available", version)
            return 0
        selection = "explicit" if requested else old["selection"] if old else "all"
        if requested:
            names = requested
        elif action in ("run", "diagnose") or selection == "explicit":
            names = [name for name in old["commands"] if name in lookup]
        else:
            names = list(lookup)
        if old and action in ("update", "reinstall"):
            retired = (old["commands"].keys() - lookup.keys()) & RETIRED_COMMANDS
            if retired:
                print("Retired commands", ", ".join(sorted(retired)))
                names = [name for name in names if name not in retired]
                if not names and old["commands"].keys() == retired:
                    if mutate:
                        remove_runtime(current, root)
                    print("REMOVE" if mutate else "PLAN REMOVE", current)
                    return 0
        if not names:
            raise ValueError("No selected commands remain available; use update --app NAME or remove")
        unknown = set(names) - lookup.keys()
        if unknown:
            raise ValueError(f"Unknown or unsupported Windows command: {sorted(unknown)}")
        selected = {name: lookup[name] for name in names}
        if action in ("run", "diagnose") and os.path.normcase(old["python"]) != os.path.normcase(sys.executable):
            raise ValueError("Select the installed Scientific Python interpreter: " + old["python"])
        if action == "run":
            if not command or command[0] not in old["commands"]:
                raise ValueError("Select an installed command using run NAME [arguments]")
            if (cwd or Path.cwd()).resolve().is_relative_to(current):
                raise ValueError("Start in a separate data directory")
            env = os.environ.copy()
            folders = sorted({str((current / path).parent) for path in old["commands"].values()})
            env["PATH"] = os.pathsep.join(folders + [env["PATH"]])
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            invocation = installed_command(current, old, command[0])
            with runtime_lease(current, shared=True):
                management.close()
                return subprocess.run([*invocation, *command[1:]], env=env, cwd=cwd).returncode
        if action == "diagnose":
            print("Python", sys.executable, sys.version.split()[0])
            print("Windows commands", ", ".join(sorted(names)))
            probe(selected)
            print("PASS", old["version"])
            return 0

        reporter = management.enter_context(output.Progress(verbose=verbose or debug))
        reporter.update("Checking selected applications and dependencies.")
        new = manifest(source, root, selected, selection)
        try:
            previous_catalog = catalog(current) if old else {}
        except FileNotFoundError:
            # A repair can restore either catalog from the new distribution.
            previous_catalog = {}
        suite = output.version_label(previous_catalog.get("spi", {}).get("version"), present=bool(old))
        target_suite = lookup.get("spi", {}).get("version") or launcher.VERSION
        rows = lifecycle_rows(current, source, old, found, new, previous_catalog, selected, action == "reinstall")

        def summarize(*, blocked=False):
            reporter.clear()
            title = ("update" if old else "install") if action == "plan" else action
            display_rows = rows
            if blocked:
                display_rows = [dict(row, action="Blocked", after=row["before"] if mutate else row["after"])
                                if row["action"] != "Keep" else row for row in rows]
            resulting_suite = suite if blocked and mutate else target_suite
            output.lifecycle_summary(title, suite, resulting_suite, display_rows, plan=not mutate,
                                     verbose=verbose or debug, source=target_suite, errors=int(blocked))
            if not blocked and old and old["version"] != new["version"] and all(row["action"] == "Keep" for row in rows):
                print("Shared installer or runtime metadata " + ("updated." if mutate else "will be updated."))
            if verbose or debug:
                print(f"Interpreter: {sys.executable} ({sys.version.split()[0]})")
                print(f"Installation: {current}")
                print(f"Installed payload SHA-256: {old['version'] if old else '-'}")
                print(f"Target payload SHA-256: {new['version']} ({len(new['files'])} files)")

        try:
            probe(selected)
        except (ValueError, OSError, subprocess.SubprocessError):
            summarize(blocked=True)
            raise
        if old == new and action != "reinstall":
            if mutate and "spi-docs" in old["commands"]:
                desktop.sync_windows(root, install=True)
            summarize()
            return 0
        if not mutate:
            summarize()
            return 0
        if action == "install" and old:
            raise ValueError("Use update for a changed installation")
        root.mkdir(exist_ok=True)
        stage = root / ".spi-next"
        previous = root / ".spi-previous"
        try:
            reporter.update("Staging the managed runtime.")
            stage_payload(source, stage, new)
            reporter.update("Verifying the staged runtime.")
            inspect(stage, root)
            if old:
                current.rename(previous)
            stage.rename(current)
        except BaseException:
            recover(root, apply=True)
            summarize(blocked=True)
            raise
        if old:
            purge(previous, root)
        if "spi-docs" in new["commands"]:
            desktop.sync_windows(root, install=True)
        elif old and "spi-docs" in old["commands"]:
            desktop.sync_windows(root, install=False)
        summarize()
        return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    default = Path(os.environ.get("LOCALAPPDATA", ".")) / "ScientificImaging"
    if SOURCE.name == "runtime" and (SOURCE / RECEIPT).is_file():
        default = SOURCE.parent
    parser.add_argument("--target", type=Path, default=default)
    parser.add_argument("--version", action="version", version=f"SPi Windows installer {launcher.VERSION}")
    commands = parser.add_subparsers(dest="action")
    for action in ("plan", "install", "update", "reinstall", "repair", "diagnose", "list", "remove", "run"):
        sub = commands.add_parser(action)
        if action in ("install", "plan", "update", "reinstall", "repair"):
            sub.add_argument("--app", action="append", default=[])
            sub.add_argument("--verbose", action="store_true", help="show unchanged applications and payload details")
            sub.add_argument("--debug", action="store_true", help="show detailed installer output and error tracebacks")
        if action in ("install", "update", "reinstall", "repair", "remove"):
            sub.add_argument("--plan", action="store_true")
        if action == "run":
            sub.add_argument("command", nargs=argparse.REMAINDER)
    launcher.add_arguments(commands.add_parser("menu", help="open the Scientific Imaging application launcher"))
    argv = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(argv)
    if os.name != "nt":
        parser.error("The Windows installer requires Windows")
    if args.action is None:
        args = parser.parse_args([*argv, "menu"])
    if args.action == "run" and args.command and args.command[0] == "spi":
        if "spi" not in menu_applications(args.target):
            raise ValueError("Select an installed command using run NAME [arguments]")
        args = parser.parse_args(["--target", str(args.target), "menu", *args.command[1:]])
    if args.action == "menu":
        def run(name, invocation, arguments, cwd):
            return perform("run", args.target, SOURCE, command=[name, *arguments], cwd=cwd)

        return launcher.dispatch(args, lambda: menu_applications(args.target), run)
    action = "reinstall" if args.action == "repair" else args.action
    return perform(action, args.target, SOURCE, getattr(args, "app", ()),
                   getattr(args, "plan", False), getattr(args, "command", ()),
                   verbose=getattr(args, "verbose", False), debug=getattr(args, "debug", False))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as error:
        if "--debug" in sys.argv[1:]:
            raise
        print(f"SPi: {error}", file=sys.stderr)
        sys.exit(1)
