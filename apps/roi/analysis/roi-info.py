#!/usr/bin/env python3
"""Display information from roi.json in a human-friendly format."""

from __future__ import annotations

# Resolve shared helpers relative to the source/payload, including symlinked commands.
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("roi-info.py 1.0.0")
        raise SystemExit(0)

from pathlib import Path as _ModulePath
import sys as _module_sys
_shared_modules = _ModulePath(__file__).resolve().parents[3] / "shared" / "usb-tools" / "camera_tests_10"
if _shared_modules.is_dir():
    _module_sys.path.insert(0, str(_shared_modules))

import argparse
from pathlib import Path
import sys

import roi_common


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Display roi.json information.")
    parser.add_argument(
        "-r",
        "--roi",
        metavar="PATH",
        help=(
            "Use a specific roi.json file. Default: search the current "
            "directory, parent, then grandparent."
        ),
    )
    parser.add_argument(
        "-a",
        "--all",
        action="store_true",
        help="Show all ROI metadata.",
    )
    parser.add_argument(
        "-s",
        "--short",
        action="store_true",
        help="Use shorter numeric precision for relative values and aspect ratio.",
    )
    parser.add_argument(
        "--full-path",
        action="store_true",
        help="Show the full path of the ROI file.",
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="FILE",
        help="Write the displayed information to a text file.",
    )
    return parser.parse_args()


def yes_no(value: bool) -> str:
    return "yes" if value else "no"


def format_relative(value: float, short: bool) -> str:
    if short:
        return f"{value:.4f}"
    return repr(value)


def format_aspect_ratio(value: float, short: bool) -> str:
    return f"{value:.2f}" if short else f"{value:.4f}"


def format_rows(
    rows: list[tuple[str, object]],
    *,
    indent: int = 0,
    gap: int = 2,
) -> list[str]:
    """Format one field group with local alignment.

    ``indent`` is the left margin for the whole group and ``gap`` is the
    minimum number of spaces between the longest label and its value.
    """

    labels = [f"{label}:" for label, _ in rows]
    width = max(len(label) for label in labels)
    prefix = " " * indent
    separator = " " * gap
    return [
        f"{prefix}{label:<{width}}{separator}{value}"
        for label, (_, value) in zip(labels, rows)
    ]


def build_compact_text(
    data: dict,
    roi_path: Path,
    *,
    short: bool,
    full_path: bool,
) -> str:
    """Build the default 80x24-friendly ROI summary."""

    image = data["image"]
    absolute = data["roi"]["absolute"]
    relative = data["roi"]["relative"]
    geometry = data["geometry"]

    lines = ["ROI information", ""]
    lines.extend(
        format_rows(
            [
                ("File", roi_common.format_path(roi_path, full_path=full_path)),
                ("Image size", f"{image['width']} x {image['height']}"),
            ],
            gap=1,
        )
    )

    lines.extend(["", "Absolute ROI"])
    lines.extend(
        format_rows(
            [
                ("X0", absolute["x0"]),
                ("X1", absolute["x1"]),
                ("Y0", absolute["y0"]),
                ("Y1", absolute["y1"]),
                ("Width", absolute["width"]),
                ("Height", absolute["height"]),
            ],
            indent=2,
            gap=1,
        )
    )

    lines.extend(["", "Relative ROI"])
    lines.extend(
        format_rows(
            [
                ("X0", format_relative(relative["x0"], short)),
                ("Y0", format_relative(relative["y0"], short)),
                ("Width", format_relative(relative["width"], short)),
                ("Height", format_relative(relative["height"], short)),
            ],
            indent=2,
            gap=1,
        )
    )

    lines.extend(["", "Geometry"])
    lines.extend(
        format_rows(
            [
                ("Aspect ratio", format_aspect_ratio(geometry["aspect_ratio"], short)),
                ("Even dimensions", yes_no(geometry["even_dimensions"])),
                (
                    "Dimension rule",
                    "arbitrary" if geometry["arbitrary_dimensions"] else "even",
                ),
            ],
            indent=2,
            gap=1,
        )
    )

    return "\n".join(lines) + "\n"


def build_all_text(
    data: dict,
    roi_path: Path,
    *,
    short: bool,
    full_path: bool,
) -> str:
    """Build the complete, sectioned ROI report."""

    image = data["image"]
    absolute = data["roi"]["absolute"]
    relative = data["roi"]["relative"]
    geometry = data["geometry"]
    selection = data["selection"]

    lines = ["ROI information", "---------------"]

    header_rows: list[tuple[str, object]] = [
        ("File", roi_common.format_path(roi_path, full_path=full_path)),
        ("Schema version", data["schema_version"]),
    ]
    if "name" in data:
        header_rows.append(("Name", data["name"]))
    lines.extend(format_rows(header_rows))

    lines.extend(["", "Image", "-----"])
    lines.extend(
        format_rows(
            [
                ("Width", image["width"]),
                ("Height", image["height"]),
            ]
        )
    )

    lines.extend(["", "Absolute ROI", "------------"])
    lines.extend(
        format_rows(
            [
                ("X0", absolute["x0"]),
                ("X1", absolute["x1"]),
                ("Y0", absolute["y0"]),
                ("Y1", absolute["y1"]),
                ("Width", absolute["width"]),
                ("Height", absolute["height"]),
            ]
        )
    )

    lines.extend(["", "Relative ROI", "------------"])
    lines.extend(
        format_rows(
            [
                ("X0", format_relative(relative["x0"], short)),
                ("Y0", format_relative(relative["y0"], short)),
                ("Width", format_relative(relative["width"], short)),
                ("Height", format_relative(relative["height"], short)),
            ]
        )
    )

    lines.extend(["", "Geometry", "--------"])
    lines.extend(
        format_rows(
            [
                ("Aspect ratio", format_aspect_ratio(geometry["aspect_ratio"], short)),
                ("Even dimensions", yes_no(geometry["even_dimensions"])),
                (
                    "Dimension rule",
                    "arbitrary" if geometry["arbitrary_dimensions"] else "even",
                ),
            ]
        )
    )

    selection_rows: list[tuple[str, object]] = []
    labels = (
        ("tool", "Tool"),
        ("method", "Method"),
        ("source", "Source"),
        ("reference", "Reference"),
    )
    for key, label in labels:
        if key in selection:
            selection_rows.append((label, selection[key]))

    selection_rows.append(("Adjustment", selection.get("adjustment", "none")))
    selection_rows.append(("Adjusted", yes_no(bool(selection.get("adjusted", False)))))

    lines.extend(["", "Selection", "---------"])
    lines.extend(format_rows(selection_rows))

    return "\n".join(lines) + "\n"


def main() -> int:
    args = parse_args()

    try:
        roi_path = roi_common.find_roi_file(args.roi)
    except FileNotFoundError:
        requested = Path(args.roi).name if args.roi else roi_common.ROI_FILENAME
        print(f"Error: ROI file not found: {requested}", file=sys.stderr)
        return 1
    except roi_common.ROIError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if roi_path is None:
        print(
            "Error: roi.json not found in current directory, parent or grandparent.",
            file=sys.stderr,
        )
        return 1

    try:
        data = roi_common.load_roi(roi_path)
    except FileNotFoundError:
        print("Error: ROI file disappeared before it could be read.", file=sys.stderr)
        return 1
    except roi_common.ROIError as exc:
        display = roi_common.format_path(roi_path, full_path=args.full_path)
        print(f"Error: invalid ROI file {display}: {exc}", file=sys.stderr)
        return 1

    builder = build_all_text if args.all else build_compact_text
    text = builder(
        data,
        roi_path,
        short=args.short,
        full_path=args.full_path,
    )
    print(text, end="")

    if args.output:
        output_path = Path(args.output).expanduser()
        try:
            output_path.write_text(text, encoding="utf-8")
        except OSError as exc:
            print(f"Error: unable to write output file: {exc}", file=sys.stderr)
            return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
