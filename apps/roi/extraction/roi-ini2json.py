#!/usr/bin/env python3
"""Convert legacy roi.ini or roixy.ini files to ROI JSON 1.0.

Default behaviour:
  * no TARGET: recursively search the current working directory
  * TARGET is a directory: recursively search that directory
  * TARGET is a file: convert only that file

Legacy roi.ini files are never modified or removed.
"""

from __future__ import annotations

# Resolve shared helpers relative to the source/payload, including symlinked commands.
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("roi-ini2json.py 1.1")
        raise SystemExit(0)

from pathlib import Path as _ModulePath
import sys as _module_sys
_shared_modules = _ModulePath(__file__).resolve().parents[3] / "shared" / "usb-tools" / "camera_tests_10"
if _shared_modules.is_dir():
    _module_sys.path.insert(0, str(_shared_modules))

import argparse
import csv
from pathlib import Path
import sys

import roi_common


DEFAULT_DELIMITER = ";"
LEGACY_FILENAME = "roi.ini"
MATRIX_FILENAME = "roixy.ini"

REQUIRED_ORIGINAL_KEYS = (
    "img_x0",
    "img_x1",
    "img_y0",
    "img_y1",
    "crop_x0",
    "crop_x1",
    "crop_y0",
    "crop_y1",
)


class ConversionError(ValueError):
    """Raised when a legacy ROI file cannot be converted safely."""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Convert legacy roi.ini or roixy.ini files to ROI JSON 1.0."
    )
    parser.add_argument(
        "target",
        nargs="?",
        default=None,
        help=(
            "roi.ini or roixy.ini file, or directory. A directory is searched recursively. "
            "Default: current working directory."
        ),
    )
    parser.add_argument(
        "--delimiter",
        default=DEFAULT_DELIMITER,
        help="Legacy file delimiter (default: ';').",
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Replace an existing roi.json file.",
    )
    parser.add_argument(
        "--full-path",
        action="store_true",
        help="Show full paths in terminal output.",
    )
    return parser.parse_args()


def normalize_delimiter(value: str) -> str:
    aliases = {
        "tab": "\t",
        "\\t": "\t",
        "comma": ",",
        "semicolon": ";",
    }
    delimiter = aliases.get(value.lower(), value)
    if len(delimiter) != 1:
        raise ConversionError("--delimiter must be one character (or 'tab').")
    return delimiter


def read_legacy_roi(path: Path, delimiter: str) -> dict[str, int]:
    values: dict[str, str] = {}

    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, delimiter=delimiter)
            for line_number, row in enumerate(reader, start=1):
                if not row or all(not item.strip() for item in row):
                    continue
                if len(row) < 3:
                    raise ConversionError(
                        f"line {line_number}: expected at least 3 fields"
                    )

                key = row[1].strip()
                value = row[2].strip()

                # Header row and unrelated fields are harmless.
                if key in REQUIRED_ORIGINAL_KEYS:
                    if key in values:
                        raise ConversionError(
                            f"line {line_number}: duplicate field '{key}'"
                        )
                    values[key] = value
    except UnicodeDecodeError as exc:
        raise ConversionError(f"unable to decode file as UTF-8: {exc}") from exc
    except csv.Error as exc:
        raise ConversionError(f"CSV parsing error: {exc}") from exc
    except OSError as exc:
        raise ConversionError(f"unable to read file: {exc}") from exc

    missing = [key for key in REQUIRED_ORIGINAL_KEYS if key not in values]
    if missing:
        raise ConversionError("missing field(s): " + ", ".join(missing))

    result: dict[str, int] = {}
    for key in REQUIRED_ORIGINAL_KEYS:
        try:
            result[key] = int(values[key])
        except ValueError as exc:
            raise ConversionError(
                f"field '{key}' is not an integer: {values[key]!r}"
            ) from exc

    return result


def convert_values(legacy: dict[str, int], name: str | None) -> dict:
    """Convert legacy half-open coordinates to the new inclusive schema."""

    img_x0 = legacy["img_x0"]
    img_x1 = legacy["img_x1"]  # legacy exclusive end
    img_y0 = legacy["img_y0"]
    img_y1 = legacy["img_y1"]  # legacy exclusive end
    crop_x0 = legacy["crop_x0"]
    crop_x1 = legacy["crop_x1"]  # legacy exclusive end
    crop_y0 = legacy["crop_y0"]
    crop_y1 = legacy["crop_y1"]  # legacy exclusive end

    if img_x0 < 0 or img_y0 < 0:
        raise ConversionError("legacy image origin must not be negative")
    if img_x1 <= img_x0 or img_y1 <= img_y0:
        raise ConversionError("invalid legacy image dimensions")

    if not (img_x0 <= crop_x0 < crop_x1 <= img_x1):
        raise ConversionError("legacy X crop coordinates are out of range")
    if not (img_y0 <= crop_y0 < crop_y1 <= img_y1):
        raise ConversionError("legacy Y crop coordinates are out of range")

    image_width = img_x1 - img_x0
    image_height = img_y1 - img_y0

    # Legacy coordinates are half-open.  Rebase to the new universal image
    # coordinate system x=0..M-1, y=0..N-1.  Width/height stay unchanged.
    x0 = crop_x0 - img_x0
    y0 = crop_y0 - img_y0
    roi_width = crop_x1 - crop_x0
    roi_height = crop_y1 - crop_y0

    try:
        return roi_common.create_roi(
            image_width,
            image_height,
            x0,
            y0,
            roi_width,
            roi_height,
            name=name,
            # Every legacy conversion preserves the original ROI exactly.
            # This policy flag is true even when W and H happen to be even.
            arbitrary_dimensions=True,
            adjustment="none",
            selection={
                "tool": "roi-ini2json.py",
                "method": "conversion",
                "source": LEGACY_FILENAME,
            },
        )
    except roi_common.ROIError as exc:
        raise ConversionError(str(exc)) from exc


def read_matrix_roi(path: Path) -> dict:
    """Read the six integer fields produced by the historical roixy writer."""
    required = {"width", "height", "roi_x0", "roi_y0", "roi_w", "roi_h"}
    values = {}
    try:
        with path.open(encoding="utf-8-sig", newline="") as source:
            for row in csv.reader(source):
                if len(row) != 2 or row[0] not in required or row[0] in values:
                    raise ConversionError("unexpected, duplicate or malformed roixy field")
                values[row[0]] = int(row[1])
        if values.keys() != required:
            raise ConversionError("incomplete historical roixy geometry")
        return roi_common.create_roi(
            values["width"], values["height"], values["roi_x0"], values["roi_y0"],
            values["roi_w"], values["roi_h"], arbitrary_dimensions=True, adjustment="none",
            selection={"tool": "roi-ini2json.py", "method": "conversion", "source": path.name},
        )
    except (OSError, ValueError, csv.Error) as exc:
        raise ConversionError(f"{path.name}: {exc}") from exc


def convert_file(path: Path, delimiter: str, *, overwrite: bool = False) -> Path:
    output = path.parent / roi_common.ROI_FILENAME
    if output.exists() and not overwrite:
        raise FileExistsError(output)

    if path.name == MATRIX_FILENAME:
        data = read_matrix_roi(path)
    else:
        legacy = read_legacy_roi(path, delimiter)
        data = convert_values(legacy, path.parent.resolve().name or None)

    try:
        roi_common.save_roi(data, output, overwrite=overwrite)
    except FileExistsError:
        raise
    except (roi_common.ROIError, OSError) as exc:
        raise ConversionError(f"unable to write {roi_common.ROI_FILENAME}: {exc}") from exc

    return output


def discover_inputs(target: Path) -> tuple[list[Path], Path, bool]:
    """Return input files, display base, and whether this is a recursive run."""

    if target.is_file():
        if target.name not in (LEGACY_FILENAME, MATRIX_FILENAME):
            raise ConversionError(
                f"expected {LEGACY_FILENAME} or {MATRIX_FILENAME}: {target.name}"
            )
        return [target], target.parent, False

    if target.is_dir():
        files = sorted(p for name in (LEGACY_FILENAME, MATRIX_FILENAME)
                       for p in target.rglob(name) if p.is_file())
        seen = set()
        for path in files:
            if path.parent in seen:
                raise ConversionError(f"Two legacy ROIs in {path.parent}. Select the desired file explicitly.")
            seen.add(path.parent)
        return files, target, True

    raise ConversionError(f"target does not exist: {target}")


def main() -> int:
    args = parse_args()

    try:
        delimiter = normalize_delimiter(args.delimiter)
    except ConversionError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    target = Path(args.target).expanduser() if args.target else Path.cwd()

    try:
        inputs, display_base, recursive = discover_inputs(target)
    except ConversionError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    print("ROI INI to JSON conversion")
    print("--------------------------")
    print(f"Mode:      {'recursive' if recursive else 'single file'}")
    print(f"Delimiter: {delimiter!r}")
    print("")

    if not inputs:
        print("No historical ROI files found.")
        print("")
        print("Summary")
        print("-------")
        print("Found:     0")
        print("Converted: 0")
        print("Skipped:   0")
        print("Errors:    0")
        return 0

    converted = 0
    skipped = 0
    errors = 0

    for source in inputs:
        destination = source.parent / roi_common.ROI_FILENAME
        src_display = roi_common.format_path(
            source, base=display_base, full_path=args.full_path
        )
        dst_display = roi_common.format_path(
            destination, base=display_base, full_path=args.full_path
        )

        destination_exists = destination.exists()
        if destination_exists and not args.force:
            print(f"SKIP  {src_display}")
            print(f"      {dst_display} already exists")
            skipped += 1
            continue

        try:
            convert_file(source, delimiter, overwrite=args.force)
        except FileExistsError:
            print(f"SKIP  {src_display}")
            print(f"      {dst_display} already exists")
            skipped += 1
        except ConversionError as exc:
            print(f"ERROR {src_display}")
            print(f"      {exc}")
            errors += 1
        else:
            suffix = " (replaced)" if destination_exists else ""
            print(f"OK    {src_display} -> {dst_display}{suffix}")
            converted += 1

    print("")
    print("Summary")
    print("-------")
    print(f"Found:     {len(inputs)}")
    print(f"Converted: {converted}")
    print(f"Skipped:   {skipped}")
    print(f"Errors:    {errors}")

    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
