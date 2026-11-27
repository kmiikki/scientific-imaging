#!/usr/bin/env python3
"""Create ROI geometry from image crop margins.

Single-image mode writes roi.json.  Explicit --auto mode processes supported
images in the current working directory, writes cropped images to crop/, and
creates a new crop/roi-margins.csv manifest containing one ROI record per
image.

Coordinate convention follows roi_common.py: x1 and y1 are inclusive.
"""

from __future__ import annotations

# Resolve shared helpers relative to the source/payload, including symlinked commands.
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("roi-margins.py 1.0.0")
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

import cv2

import roi_common


TOOL_NAME = "roi-margins.py"
AUTO_DIRECTORY = "crop"
AUTO_MANIFEST = "roi-margins.csv"
IMAGE_EXTENSIONS = {
    ".bmp",
    ".dib",
    ".jpe",
    ".jpeg",
    ".jpg",
    ".jp2",
    ".pbm",
    ".pgm",
    ".png",
    ".ppm",
    ".ras",
    ".sr",
    ".tif",
    ".tiff",
    ".webp",
}
CSV_FIELDS = (
    *roi_common.ROI_RECORD_FIELDS,
    "output",
    "margin_left",
    "margin_right",
    "margin_top",
    "margin_bottom",
)


class MarginROIError(ValueError):
    """Raised for invalid roi-margins.py input or operation."""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create ROI geometry from image crop margins."
    )
    parser.add_argument(
        "image",
        nargs="?",
        metavar="IMAGE",
        help="Image used for single-image ROI selection.",
    )
    parser.add_argument(
        "--auto",
        action="store_true",
        help=(
            "Batch-process supported images in the current directory, crop them "
            "to crop/, and write crop/roi-margins.csv."
        ),
    )

    margins = parser.add_argument_group("crop margins")
    margins.add_argument(
        "-c",
        "--common",
        type=int,
        default=None,
        metavar="PIXELS",
        help="Set the same crop margin on all four sides.",
    )
    margins.add_argument(
        "-l",
        "--left",
        type=int,
        default=None,
        metavar="PIXELS",
        help="Crop margin from the left edge.",
    )
    margins.add_argument(
        "-r",
        "--right",
        type=int,
        default=None,
        metavar="PIXELS",
        help="Crop margin from the right edge.",
    )
    margins.add_argument(
        "-t",
        "--top",
        type=int,
        default=None,
        metavar="PIXELS",
        help="Crop margin from the top edge.",
    )
    margins.add_argument(
        "-b",
        "--bottom",
        type=int,
        default=None,
        metavar="PIXELS",
        help="Crop margin from the bottom edge.",
    )

    dimension_policy = parser.add_mutually_exclusive_group()
    dimension_policy.add_argument(
        "-s",
        "--shrink",
        action="store_true",
        help="Shrink odd ROI dimensions to even values instead of growing them.",
    )
    dimension_policy.add_argument(
        "-a",
        "--arbitrary",
        action="store_true",
        help="Allow arbitrary ROI dimensions without even-dimension adjustment.",
    )

    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help=(
            "Overwrite existing outputs. In --auto mode, only conflicting files "
            "from the current run are overwritten; crop/ is never cleared."
        ),
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="FILE",
        default=roi_common.ROI_FILENAME,
        help=f"Single-image ROI output file. Default: {roi_common.ROI_FILENAME}",
    )
    parser.add_argument(
        "--full-path",
        action="store_true",
        help="Show and store full paths instead of portable relative paths.",
    )
    return parser.parse_args()


def get_margins(args: argparse.Namespace) -> tuple[int, int, int, int]:
    common = 0 if args.common is None else args.common
    left = common if args.left is None else args.left
    right = common if args.right is None else args.right
    top = common if args.top is None else args.top
    bottom = common if args.bottom is None else args.bottom

    values = {
        "common margin": common,
        "left margin": left,
        "right margin": right,
        "top margin": top,
        "bottom margin": bottom,
    }
    for label, value in values.items():
        if value < 0:
            raise MarginROIError(f"{label} must be a non-negative integer")

    return left, right, top, bottom


def get_dimension_policy(args: argparse.Namespace) -> tuple[bool, str]:
    if args.arbitrary:
        return True, "none"
    if args.shrink:
        return False, "shrink"
    return False, "grow"


def read_image(path: Path):
    image_path = path.expanduser()
    if not image_path.exists():
        raise FileNotFoundError(image_path)
    if not image_path.is_file():
        raise MarginROIError("image path is not a file")

    try:
        image = cv2.imread(str(image_path), cv2.IMREAD_UNCHANGED)
    except cv2.error as exc:
        raise MarginROIError("unable to read image file") from exc

    if image is None:
        raise MarginROIError("unable to read image file")

    height, width = image.shape[:2]
    if width <= 0 or height <= 0:
        raise MarginROIError("image has invalid dimensions")

    return image


def create_margin_roi(
    image_width: int,
    image_height: int,
    margins: tuple[int, int, int, int],
    *,
    arbitrary_dimensions: bool,
    adjustment: str,
    selection: dict[str, str],
) -> dict:
    left, right, top, bottom = margins

    roi_width = image_width - left - right
    roi_height = image_height - top - bottom
    if roi_width <= 0:
        raise MarginROIError(
            f"horizontal margins {left}+{right} leave no image pixels"
        )
    if roi_height <= 0:
        raise MarginROIError(
            f"vertical margins {top}+{bottom} leave no image pixels"
        )

    return roi_common.create_roi(
        image_width,
        image_height,
        left,
        top,
        roi_width,
        roi_height,
        name="roi",
        arbitrary_dimensions=arbitrary_dimensions,
        adjustment=adjustment,
        selection=selection,
    )


def build_selection(
    image_path: Path,
    output_path: Path,
    *,
    full_path: bool,
) -> dict[str, str]:
    return {
        "tool": TOOL_NAME,
        "method": "margins",
        "reference": roi_common.format_path(
            image_path,
            base=output_path.parent,
            full_path=full_path,
        ),
    }


def print_single_summary(
    data: dict,
    image_path: Path,
    output_path: Path,
    margins: tuple[int, int, int, int],
    *,
    full_path: bool,
) -> None:
    left, right, top, bottom = margins
    absolute = data["roi"]["absolute"]
    geometry = data["geometry"]
    selection = data["selection"]

    print("")
    print("ROI margin selection")
    print("--------------------")
    print("Image:      " + roi_common.format_path(image_path, full_path=full_path))
    print(f"Image size: {data['image']['width']} x {data['image']['height']}")
    print(f"Margins:    left={left}, right={right}, top={top}, bottom={bottom}")
    print(
        "ROI:        "
        f"{absolute['x0']},{absolute['y0']},"
        f"{absolute['width']},{absolute['height']}"
    )
    print(f"ROI size:   {absolute['width']} x {absolute['height']}")
    if selection["adjusted"]:
        print(f"Adjustment: {selection['adjustment']}")
    elif geometry["arbitrary_dimensions"]:
        print("Dimensions: arbitrary")
    else:
        print("Dimensions: even")
    print("Output:     " + roi_common.format_path(output_path, full_path=full_path))


def list_auto_images(directory: Path) -> list[Path]:
    return [
        path
        for path in sorted(directory.iterdir(), key=lambda item: item.name.lower())
        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
    ]


def manifest_path_text(path: Path, manifest_path: Path, *, full_path: bool) -> str:
    return roi_common.format_path(
        path,
        base=manifest_path.parent,
        full_path=full_path,
    )


def build_auto_jobs(
    images: list[Path],
    crop_directory: Path,
    manifest_path: Path,
    margins: tuple[int, int, int, int],
    *,
    arbitrary_dimensions: bool,
    adjustment: str,
    full_path: bool,
) -> list[dict]:
    jobs: list[dict] = []
    left, right, top, bottom = margins

    for image_path in images:
        image = read_image(image_path)
        image_height, image_width = image.shape[:2]
        output_path = crop_directory / image_path.name

        data = create_margin_roi(
            image_width,
            image_height,
            margins,
            arbitrary_dimensions=arbitrary_dimensions,
            adjustment=adjustment,
            selection={
                "tool": TOOL_NAME,
                "method": "margins-auto",
                "reference": manifest_path_text(
                    image_path,
                    manifest_path,
                    full_path=full_path,
                ),
            },
        )

        record = roi_common.roi_to_record(
            data,
            manifest_path_text(image_path, manifest_path, full_path=full_path),
        )
        record.update(
            {
                "output": manifest_path_text(
                    output_path,
                    manifest_path,
                    full_path=full_path,
                ),
                "margin_left": left,
                "margin_right": right,
                "margin_top": top,
                "margin_bottom": bottom,
            }
        )
        jobs.append(
            {
                "image_path": image_path,
                "output_path": output_path,
                "data": data,
                "record": record,
            }
        )

    return jobs


def preflight_auto_outputs(
    crop_directory: Path,
    manifest_path: Path,
    jobs: list[dict],
    *,
    force: bool,
    full_path: bool,
) -> None:
    if crop_directory.exists() and not crop_directory.is_dir():
        raise MarginROIError(
            "auto output path exists but is not a directory: "
            + roi_common.format_path(crop_directory, full_path=full_path)
        )

    targets = [manifest_path, *(job["output_path"] for job in jobs)]

    for path in targets:
        if path.exists() and path.is_dir():
            raise MarginROIError(
                "output path is a directory: "
                + roi_common.format_path(path, full_path=full_path)
            )

    conflicts = [path for path in targets if path.exists()]
    if conflicts and not force:
        shown = conflicts[:10]
        message = ["output files already exist:"]
        message.extend(
            "  " + roi_common.format_path(path, full_path=full_path)
            for path in shown
        )
        if len(conflicts) > len(shown):
            message.append(f"  ... and {len(conflicts) - len(shown)} more")
        message.append("Use -f/--force to overwrite conflicting output files.")
        raise FileExistsError("\n".join(message))


def crop_from_roi(image, data: dict):
    absolute = data["roi"]["absolute"]
    x0 = absolute["x0"]
    x1 = absolute["x1"]
    y0 = absolute["y0"]
    y1 = absolute["y1"]
    crop = image[y0 : y1 + 1, x0 : x1 + 1]
    if crop.size == 0:
        raise MarginROIError("final ROI crop is empty")
    return crop


def write_image(path: Path, image) -> None:
    try:
        ok = cv2.imwrite(str(path), image)
    except cv2.error as exc:
        raise MarginROIError(f"unable to write image: {path.name}") from exc
    if not ok:
        raise MarginROIError(f"unable to write image: {path.name}")


def write_manifest(path: Path, jobs: list[dict]) -> None:
    # The manifest always represents exactly one batch run: write a new file,
    # never append to an earlier run.
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for job in jobs:
            writer.writerow(job["record"])


def run_auto(
    args: argparse.Namespace,
    margins: tuple[int, int, int, int],
    *,
    arbitrary_dimensions: bool,
    adjustment: str,
) -> int:
    work_directory = Path.cwd()
    crop_directory = work_directory / AUTO_DIRECTORY
    manifest_path = crop_directory / AUTO_MANIFEST

    images = list_auto_images(work_directory)
    if not images:
        print("Error: no supported image files found in the current directory.", file=sys.stderr)
        return 2

    jobs = build_auto_jobs(
        images,
        crop_directory,
        manifest_path,
        margins,
        arbitrary_dimensions=arbitrary_dimensions,
        adjustment=adjustment,
        full_path=args.full_path,
    )

    preflight_auto_outputs(
        crop_directory,
        manifest_path,
        jobs,
        force=args.force,
        full_path=args.full_path,
    )

    crop_directory.mkdir(exist_ok=True)

    for job in jobs:
        image = read_image(job["image_path"])
        crop = crop_from_roi(image, job["data"])
        write_image(job["output_path"], crop)

    write_manifest(manifest_path, jobs)

    print("ROI margin batch")
    print("----------------")
    print(f"Images:     {len(jobs)}")
    print(
        "Output dir: "
        + roi_common.format_path(crop_directory, full_path=args.full_path)
    )
    print(
        "Manifest:   "
        + roi_common.format_path(manifest_path, full_path=args.full_path)
    )
    return 0


def run_single(
    args: argparse.Namespace,
    margins: tuple[int, int, int, int],
    *,
    arbitrary_dimensions: bool,
    adjustment: str,
) -> int:
    if args.image is None:
        raise MarginROIError("IMAGE is required unless --auto is used")

    image_path = Path(args.image).expanduser()
    output_path = Path(args.output).expanduser()

    if output_path.exists() and not args.force:
        raise FileExistsError(
            "output file already exists: "
            + roi_common.format_path(output_path, full_path=args.full_path)
            + "\nUse -f/--force to overwrite it."
        )
    if not output_path.parent.exists():
        raise MarginROIError("destination directory does not exist")
    if not output_path.parent.is_dir():
        raise MarginROIError("destination parent is not a directory")

    image = read_image(image_path)
    image_height, image_width = image.shape[:2]
    data = create_margin_roi(
        image_width,
        image_height,
        margins,
        arbitrary_dimensions=arbitrary_dimensions,
        adjustment=adjustment,
        selection=build_selection(
            image_path,
            output_path,
            full_path=args.full_path,
        ),
    )
    roi_common.save_roi(data, output_path, overwrite=args.force)
    print_single_summary(
        data,
        image_path,
        output_path,
        margins,
        full_path=args.full_path,
    )
    return 0


def main() -> int:
    args = parse_args()

    if args.auto and args.image is not None:
        print("Error: IMAGE cannot be used together with --auto.", file=sys.stderr)
        return 2
    if args.auto and args.output != roi_common.ROI_FILENAME:
        print("Error: -o/--output is not used with --auto.", file=sys.stderr)
        return 2

    try:
        margins = get_margins(args)
        arbitrary_dimensions, adjustment = get_dimension_policy(args)

        if args.auto:
            return run_auto(
                args,
                margins,
                arbitrary_dimensions=arbitrary_dimensions,
                adjustment=adjustment,
            )
        return run_single(
            args,
            margins,
            arbitrary_dimensions=arbitrary_dimensions,
            adjustment=adjustment,
        )

    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except FileNotFoundError as exc:
        # Preflight conflicts use FileExistsError, which is a FileNotFoundError
        # sibling rather than a subclass; file-not-found exceptions reach here.
        path = exc.filename if exc.filename is not None else exc.args[0]
        print(
            "Error: file not found: "
            + roi_common.format_path(path, full_path=args.full_path),
            file=sys.stderr,
        )
        return 2
    except FileExistsError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except (MarginROIError, roi_common.ROIError, OSError, ValueError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
