#!/usr/bin/env python3
"""Build deterministic OS-specific SPi pilot ZIPs from a reviewed Git worktree."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import stat
import subprocess
import zipfile


def sha(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


def worktree(source, extra):
    names = subprocess.check_output(["git", "ls-files", "--cached", "-z"], cwd=source)
    deleted = subprocess.check_output(["git", "ls-files", "--deleted", "-z"], cwd=source)
    paths = (set(names.decode().split("\0")[:-1]) - set(deleted.decode().split("\0")[:-1])) | set(extra)
    files = {}
    for name in sorted(paths):
        relative = PurePosixPath(name)
        if (relative.is_absolute() or ".." in relative.parts or ".git" in relative.parts
                or relative.as_posix() != name or "\\" in name):
            raise ValueError(f"Invalid package path: {name}")
        if relative.parts[0] == "legacy" or relative.name.casefold() in {"numlog.py", "acropwin.py", "cadrop.py"}:
            raise ValueError(f"Historical external source is excluded from SPi packages: {name}")
        path = source / relative
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"Expected a regular source file: {path}")
        mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
        files[name] = (path.read_bytes(), mode)
    return files


def entries(files):
    return {name: {"sha256": sha(data), "bytes": len(data), "mode": oct(mode)}
            for name, (data, mode) in sorted(files.items())}


def compare(baseline, current):
    old = {}
    with zipfile.ZipFile(baseline) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            relative = info.filename.partition("/")[2]
            if not relative or relative in old:
                raise ValueError("Expected one source root and unique paths in baseline")
            old[relative] = sha(archive.read(info))
    return {"archive": baseline.name, "sha256": sha(baseline.read_bytes()),
            "comparison": "file bytes relative to package root; excludes archive metadata",
            "added": sorted(current.keys() - old.keys()), "removed": sorted(old.keys() - current.keys()),
            "changed": {p: {"before": old[p], "after": current[p]["sha256"]}
                        for p in sorted(old.keys() & current.keys()) if old[p] != current[p]["sha256"]},
            "unchanged": sum(current[p]["sha256"] == old[p] for p in old.keys() & current.keys())}


def install_manifest(files, platform):
    catalog = json.loads(files["scripts/install/app-catalog.json"][0])
    overrides = json.loads(files["scripts/install/windows/windows-catalog.json"][0])
    windows = platform == "windows-x64"
    linux_name = "rpi" if platform == "rpi-trixie-arm64" else "ubuntu"
    commands = {}
    for original in catalog:
        name = original["name"]
        if windows:
            if name not in overrides:
                continue
            row = {**original, **overrides[name]}
        else:
            if linux_name not in original["platforms"]:
                continue
            row = original
        entry = row["path"]
        source_file = entry + "/meson.build" if row.get("build") == "meson" else entry
        digest = sha(files[source_file][0])
        runtime = ("science" if windows else
                   "system" if row.get("runtime") == "system" else
                   "science" if linux_name == "ubuntu" else
                   "native" if row.get("build") == "meson" else
                   "rpi" if row["platforms"] == ["rpi"] else "lab314")
        commands[name] = {"entry": entry, "source_file": source_file, "source_sha256": digest, "runtime": runtime,
                          "source_version": row.get("version", "src " + digest[:12]),
                          "python_imports": row.get("python", []),
                          "required_commands": row.get("commands", []),
                          "optional_commands": row.get("optional_commands", [])}
        payload_files = (*row.get("payload_files", ()), *row.get("extra_payload_files", ()))
        if payload_files:
            commands[name]["payload_files"] = {p: sha(files[p][0]) for p in payload_files}
        if row.get("optional"):
            commands[name]["optional"] = True
            commands[name]["install_selector"] = "--app " + name
        if row.get("build_packages"):
            commands[name]["build_packages"] = row["build_packages"]
        if name == "cam-imgcheck":
            commands[name]["source_version"] = json.loads(files["scripts/config/cam-imgcheck.json"][0])["version"]
    return {"platform": platform, "component_count": len(commands), "commands": commands}


def package(files, platform, guide, snapshot, head, delta, destination):
    start = (f"# SPi test installation for {platform}\n\n"
             f"Start with the [{platform} installation guide]({guide}). "
             "Use the [hardware and lifecycle checklist](docs/testing/MULTIPLATFORM_PILOT.md) and [pre-release contracts](docs/testing/PRE_RELEASE.md) "
             "and the [analysis procedure](docs/testing/COLOUR_ANALYSIS.md). See the [historical tool inventory](docs/testing/HISTORICAL_INVENTORY.md). INSTALL-MANIFEST.json lists the selected commands and dependencies. "
             "Record the package ID from PACKAGE.json with each result. "
             "SHA256SUMS covers all other files inside this directory.\n").encode()
    descriptor = {"platform": platform, "source_manifest_sha256": snapshot, "git_head": head,
                  "distribution": "laboratory pilot", "install_guide": guide,
                  "baseline_sha256": delta["sha256"] if delta else None}
    identity = f"SPi-{platform}-{sha(json_bytes(descriptor) + start)[:16]}"
    descriptor["package_id"] = identity
    payload = dict(files)
    payload["START-HERE.md"] = (start, 0o644)
    payload["INSTALL-MANIFEST.json"] = (json_bytes(install_manifest(files, platform)), 0o644)
    payload["PACKAGE.json"] = (json_bytes(descriptor), 0o644)
    if delta:
        payload["BASELINE-DIFF.json"] = (json_bytes(delta), 0o644)
    payload["SOURCE-MANIFEST.json"] = (json_bytes(entries(files)), 0o644)
    sums = "".join(f"{sha(data)}  {name}\n" for name, (data, _) in sorted(payload.items()))
    payload["SHA256SUMS"] = (sums.encode(), 0o644)
    archive = destination / f"{identity}.zip"
    with zipfile.ZipFile(archive, "w") as out:
        for name, (data, mode) in sorted(payload.items()):
            info = zipfile.ZipInfo("SPi/" + name)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | mode) << 16
            out.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(archive) as check:
        if check.testzip() or any(check.read("SPi/" + n) != data for n, (data, _) in payload.items()):
            raise ValueError(f"ZIP verification failed: {archive}")
    archive.with_suffix(".zip.sha256").write_text(f"{sha(archive.read_bytes())}  {archive.name}\n")
    print(identity)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--include", action="append", default=[], metavar="UNTRACKED_PATH",
                        help="explicit new file in the reviewed worktree")
    parser.add_argument("--platform", choices=("rpi-trixie-arm64", "ubuntu-linux", "windows-x64"),
                        help="Build only the selected platform ZIP")
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1]
    destination = args.output.resolve()
    if destination.is_relative_to(source):
        parser.error("Place output outside the source tree")
    files = worktree(source, args.include)
    reserved = {"PACKAGE.json", "SHA256SUMS", "SOURCE-MANIFEST.json", "INSTALL-MANIFEST.json", "BASELINE-DIFF.json", "START-HERE.md"}
    if reserved & files.keys():
        raise ValueError("Source paths overlap package metadata")
    manifest = entries(files)
    snapshot = sha(json_bytes(manifest))
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
    delta = compare(args.baseline, manifest) if args.baseline else None
    destination.mkdir(parents=True, exist_ok=True)
    if delta:
        (destination / "BASELINE-DIFF.json").write_bytes(json_bytes(delta))
    for platform, guide in (("rpi-trixie-arm64", "docs/installation/SCIENTIFIC_IMAGING_APPS.md"),
                            ("ubuntu-linux", "docs/installation/SCIENTIFIC_IMAGING_APPS.md"),
                            ("windows-x64", "docs/installation/WINDOWS_INSTALLATION.md")):
        if args.platform and platform != args.platform:
            continue
        package(files, platform, guide, snapshot, head, delta, destination)


if __name__ == "__main__":
    main()
