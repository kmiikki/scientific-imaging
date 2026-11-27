#!/usr/bin/env python3
"""Create ROI geometry by detecting image content from the outer edges.

Single-image mode writes roi.json.  Explicit --auto mode processes supported
images in the current working directory, writes cropped images to crop/, and
creates a new crop/roi-autocrop.csv manifest containing one row for every
input image, including failed detections.

Detection compares each row/column mean against the corresponding outer-edge
mean.  For color images the largest absolute B/G/R channel difference is used.
Alpha is ignored for detection but preserved in cropped output images.

Coordinate convention follows roi_common.py: x1 and y1 are inclusive.
"""

from __future__ import annotations

# Resolve shared helpers relative to the source/payload, including symlinked commands.
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("roi-autocrop.py 1.0.0")
        raise SystemExit(0)

from pathlib import Path as _ModulePath
import sys as _module_sys
_shared_modules = _ModulePath(__file__).resolve().parents[3] / "shared" / "usb-tools" / "camera_tests_10"
if _shared_modules.is_dir():
    _module_sys.path.insert(0, str(_shared_modules))

import argparse
import csv
import math
from pathlib import Path
import sys

import cv2
import numpy as np

import roi_common


TOOL_NAME = "roi-autocrop.py"
AUTO_DIRECTORY = "crop"
AUTO_MANIFEST = "roi-autocrop.csv"
DEFAULT_THRESHOLD = 0.0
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
    "result",
    "threshold",
    "margin_x",
    "margin_y",
    "error",
)


class AutoCropError(ValueError):
    """Raised for invalid roi-autocrop.py input or operation."""


class AutoCropDetectionError(AutoCropError):
    """Raised when a usable automatic ROI cannot be detected."""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create ROI geometry by automatically detecting image content."
    )
    parser.add_argument(
        "image",
        nargs="?",
        metavar="IMAGE",
        help="Image used for single-image automatic ROI selection.",
    )
    parser.add_argument(
        "--auto",
        action="store_true",
        help=(
            "Batch-process supported images in the current directory, crop them "
            "to crop/, and write crop/roi-autocrop.csv."
        ),
    )
    parser.add_argument(
        "-t",
        "--threshold",
        type=float,
        default=DEFAULT_THRESHOLD,
        metavar="VALUE",
        help=(
            "Maximum allowed edge-background difference before content is "
            f"detected, 0...255. Default: {DEFAULT_THRESHOLD:g}"
        ),
    )
    parser.add_argument(
        "-x",
        "--margin-x",
        type=int,
        default=0,
        metavar="PIXELS",
        help="Add this many horizontal pixels around the detected ROI. Default: 0",
    )
    parser.add_argument(
        "-y",
        "--margin-y",
        type=int,
        default=0,
        metavar="PIXELS",
        help="Add this many vertical pixels around the detected ROI. Default: 0",
    )

    parser.add_argument(
        "--legacy-channel-mean", action="store_true",
        help="Compare arithmetic channel means as in historical autocrop.py (inclusive nonzero threshold).",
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
        "-F",
        "--full",
        action="store_true",
        help=(
            "In --auto mode, use the full image when automatic ROI detection "
            "fails. Unreadable images still fail."
        ),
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


def validate_options(args: argparse.Namespace) -> None:
    if not math.isfinite(args.threshold) or not 0.0 <= args.threshold <= 255.0:
        raise AutoCropError("threshold must be a finite value in range 0...255")
    if args.margin_x < 0:
        raise AutoCropError("horizontal margin must be a non-negative integer")
    if args.margin_y < 0:
        raise AutoCropError("vertical margin must be a non-negative integer")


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
        raise AutoCropError("image path is not a file")

    try:
        image = cv2.imread(str(image_path), cv2.IMREAD_UNCHANGED)
    except cv2.error as exc:
        raise AutoCropError("unable to read image file") from exc

    if image is None:
        raise AutoCropError("unable to read image file")

    if image.ndim < 2:
        raise AutoCropError("image has invalid dimensions")
    height, width = image.shape[:2]
    if width <= 0 or height <= 0:
        raise AutoCropError("image has invalid dimensions")

    return image


def analysis_image(image):
    """Return image channels used for edge-background detection.

    Grayscale data is used directly.  For gray+alpha data, alpha is ignored.
    For BGR/BGRA data, B/G/R are used and alpha is ignored.
    """

    if image.ndim == 2:
        return image
    if image.ndim != 3:
        raise AutoCropError("unsupported image channel layout")

    channels = image.shape[2]
    if channels == 1:
        return image[:, :, 0]
    if channels == 2:
        return image[:, :, 0]
    if channels in (3, 4):
        return image[:, :, :3]
    raise AutoCropError(f"unsupported image channel count: {channels}")


def channel_difference(means, reference):
    """Return absolute difference from a reference mean for each row/column."""

    difference = np.abs(means - reference)
    if difference.ndim == 1:
        return difference
    return difference.max(axis=1)


def detect_content_bounds(
    image,
    threshold: float,
    legacy_channel_mean: bool = False,
) -> tuple[int, int, int, int]:
    """Return detected inclusive bounds x0, y0, x1, y1.

    Each side is detected independently against that side's outer-edge mean.
    A boundary is found when the largest absolute B/G/R mean difference is
    strictly greater than ``threshold``.  Grayscale images use one channel.
    """

    analysis = analysis_image(image)
    height, width = analysis.shape[:2]

    column_means = analysis.mean(axis=0, dtype=np.float64)
    row_means = analysis.mean(axis=1, dtype=np.float64)
    if legacy_channel_mean and analysis.ndim == 3:
        column_means = column_means.mean(axis=1)
        row_means = row_means.mean(axis=1)
    crosses = np.greater_equal if legacy_channel_mean and threshold > 0 else np.greater

    left_diff = channel_difference(column_means, column_means[0])
    right_diff = channel_difference(column_means, column_means[-1])
    top_diff = channel_difference(row_means, row_means[0])
    bottom_diff = channel_difference(row_means, row_means[-1])

    left_hits = np.flatnonzero(crosses(left_diff, threshold))
    right_hits = np.flatnonzero(crosses(right_diff, threshold))
    top_hits = np.flatnonzero(crosses(top_diff, threshold))
    bottom_hits = np.flatnonzero(crosses(bottom_diff, threshold))

    missing: list[str] = []
    if left_hits.size == 0:
        missing.append("left")
    if right_hits.size == 0:
        missing.append("right")
    if top_hits.size == 0:
        missing.append("top")
    if bottom_hits.size == 0:
        missing.append("bottom")
    if missing:
        raise AutoCropDetectionError(
            "no content boundary detected from: " + ", ".join(missing)
        )

    x0 = int(left_hits[0])
    x1 = int(right_hits[-1])
    y0 = int(top_hits[0])
    y1 = int(bottom_hits[-1])

    if not (0 <= x0 <= x1 < width and 0 <= y0 <= y1 < height):
        raise AutoCropDetectionError("detected ROI boundaries do not overlap")

    return x0, y0, x1, y1


def expand_bounds(
    bounds: tuple[int, int, int, int],
    image_width: int,
    image_height: int,
    margin_x: int,
    margin_y: int,
) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = bounds
    return (
        max(0, x0 - margin_x),
        max(0, y0 - margin_y),
        min(image_width - 1, x1 + margin_x),
        min(image_height - 1, y1 + margin_y),
    )


def create_detected_roi(
    image,
    *,
    threshold: float,
    legacy_channel_mean: bool = False,
    margin_x: int,
    margin_y: int,
    arbitrary_dimensions: bool,
    adjustment: str,
    selection: dict[str, str],
) -> dict:
    image_height, image_width = image.shape[:2]
    bounds = detect_content_bounds(image, threshold, legacy_channel_mean)
    x0, y0, x1, y1 = expand_bounds(
        bounds,
        image_width,
        image_height,
        margin_x,
        margin_y,
    )

    roi_width = x1 - x0 + 1
    roi_height = y1 - y0 + 1
    if roi_width <= 0 or roi_height <= 0:
        raise AutoCropDetectionError("detected ROI is empty")

    try:
        return roi_common.create_roi(
            image_width,
            image_height,
            x0,
            y0,
            roi_width,
            roi_height,
            name="roi",
            arbitrary_dimensions=arbitrary_dimensions,
            adjustment=adjustment,
            selection=selection,
        )
    except roi_common.ROIError as exc:
        raise AutoCropDetectionError(str(exc)) from exc


def create_full_image_roi(
    image,
    *,
    selection: dict[str, str],
) -> dict:
    """Create an exact whole-image fallback ROI without parity adjustment."""

    image_height, image_width = image.shape[:2]
    return roi_common.create_roi(
        image_width,
        image_height,
        0,
        0,
        image_width,
        image_height,
        name="roi",
        arbitrary_dimensions=True,
        adjustment="none",
        selection=selection,
    )


def build_selection(
    image_path: Path,
    output_path: Path,
    *,
    method: str,
    full_path: bool,
) -> dict[str, str]:
    return {
        "tool": TOOL_NAME,
        "method": method,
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
    *,
    threshold: float,
    margin_x: int,
    margin_y: int,
    full_path: bool,
) -> None:
    absolute = data["roi"]["absolute"]
    geometry = data["geometry"]
    selection = data["selection"]

    print("")
    print("ROI autocrop selection")
    print("----------------------")
    print("Image:      " + roi_common.format_path(image_path, full_path=full_path))
    print(f"Image size: {data['image']['width']} x {data['image']['height']}")
    print(f"Threshold:  {threshold:g}")
    print(f"Margins:    x={margin_x}, y={margin_y}")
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


def empty_auto_record(
    image_path: Path,
    manifest_path: Path,
    *,
    threshold: float,
    margin_x: int,
    margin_y: int,
    full_path: bool,
) -> dict:
    record = {field: "" for field in CSV_FIELDS}
    record.update(
        {
            "image": manifest_path_text(
                image_path,
                manifest_path,
                full_path=full_path,
            ),
            "result": "failed",
            "threshold": threshold,
            "margin_x": margin_x,
            "margin_y": margin_y,
            "error": "",
        }
    )
    return record


def build_auto_jobs(
    images: list[Path],
    crop_directory: Path,
    manifest_path: Path,
    *,
    threshold: float,
    legacy_channel_mean: bool = False,
    margin_x: int,
    margin_y: int,
    arbitrary_dimensions: bool,
    adjustment: str,
    full_on_fail: bool,
    full_path: bool,
) -> list[dict]:
    jobs: list[dict] = []

    for image_path in images:
        output_path = crop_directory / image_path.name
        record = empty_auto_record(
            image_path,
            manifest_path,
            threshold=threshold,
            margin_x=margin_x,
            margin_y=margin_y,
            full_path=full_path,
        )
        job = {
            "image_path": image_path,
            "output_path": output_path,
            "data": None,
            "record": record,
        }

        try:
            image = read_image(image_path)
        except (FileNotFoundError, AutoCropError, cv2.error, OSError) as exc:
            record["error"] = error_text(exc)
            jobs.append(job)
            continue

        image_height, image_width = image.shape[:2]
        record["image_width"] = int(image_width)
        record["image_height"] = int(image_height)

        reference = manifest_path_text(
            image_path,
            manifest_path,
            full_path=full_path,
        )

        try:
            data = create_detected_roi(
                image,
                legacy_channel_mean=legacy_channel_mean,
                threshold=threshold,
                margin_x=margin_x,
                margin_y=margin_y,
                arbitrary_dimensions=arbitrary_dimensions,
                adjustment=adjustment,
                selection={
                    "tool": TOOL_NAME,
                    "method": "autocrop-auto-legacy-mean" if legacy_channel_mean else "autocrop-auto",
                    "reference": reference,
                },
            )
            result = "detected"
            detection_error = ""
        except AutoCropDetectionError as exc:
            detection_error = str(exc)
            if not full_on_fail:
                record["error"] = detection_error
                jobs.append(job)
                continue
            data = create_full_image_roi(
                image,
                selection={
                    "tool": TOOL_NAME,
                    "method": "autocrop-full",
                    "reference": reference,
                },
            )
            result = "full-image"

        roi_record = roi_common.roi_to_record(data, reference)
        record.update(roi_record)
        record.update(
            {
                "output": manifest_path_text(
                    output_path,
                    manifest_path,
                    full_path=full_path,
                ),
                "result": result,
                "threshold": threshold,
                "margin_x": margin_x,
                "margin_y": margin_y,
                "error": detection_error,
            }
        )
        job["data"] = data
        jobs.append(job)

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
        raise AutoCropError(
            "auto output path exists but is not a directory: "
            + roi_common.format_path(crop_directory, full_path=full_path)
        )

    output_targets = [
        job["output_path"]
        for job in jobs
        if job["record"]["result"] in {"detected", "full-image"}
    ]
    targets = [manifest_path, *output_targets]

    for path in targets:
        if path.exists() and path.is_dir():
            raise AutoCropError(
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
        raise AutoCropError("final ROI crop is empty")
    return crop


def write_image(path: Path, image) -> None:
    try:
        ok = cv2.imwrite(str(path), image)
    except cv2.error as exc:
        raise AutoCropError(f"unable to write image: {path.name}") from exc
    if not ok:
        raise AutoCropError(f"unable to write image: {path.name}")


def write_manifest(path: Path, jobs: list[dict]) -> None:
    # The manifest always represents exactly one batch run: write a new file,
    # never append to an earlier run.
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for job in jobs:
            writer.writerow(job["record"])


def error_text(exc: BaseException) -> str:
    if isinstance(exc, FileNotFoundError):
        return "file not found"
    text = str(exc).strip()
    return text if text else exc.__class__.__name__


def mark_write_failure(job: dict, exc: BaseException) -> None:
    job["record"]["result"] = "failed"
    job["record"]["output"] = ""
    message = error_text(exc)
    earlier = str(job["record"].get("error", "")).strip()
    if earlier:
        job["record"]["error"] = f"{earlier}; {message}"
    else:
        job["record"]["error"] = message


def run_auto(
    args: argparse.Namespace,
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
        threshold=args.threshold,
        margin_x=args.margin_x,
        margin_y=args.margin_y,
        arbitrary_dimensions=arbitrary_dimensions,
        adjustment=adjustment,
        full_on_fail=args.full,
        legacy_channel_mean=args.legacy_channel_mean,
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
        if job["record"]["result"] not in {"detected", "full-image"}:
            continue

        try:
            image = read_image(job["image_path"])
            crop = crop_from_roi(image, job["data"])
            write_image(job["output_path"], crop)
        except (FileNotFoundError, AutoCropError, cv2.error, OSError) as exc:
            mark_write_failure(job, exc)

    write_manifest(manifest_path, jobs)

    detected = sum(job["record"]["result"] == "detected" for job in jobs)
    full_image = sum(job["record"]["result"] == "full-image" for job in jobs)
    failed = sum(job["record"]["result"] == "failed" for job in jobs)

    print("ROI autocrop batch")
    print("------------------")
    print(f"Images:     {len(jobs)}")
    print(f"Detected:   {detected}")
    print(f"Full image: {full_image}")
    print(f"Failed:     {failed}")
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
    *,
    arbitrary_dimensions: bool,
    adjustment: str,
) -> int:
    if args.image is None:
        raise AutoCropError("IMAGE is required unless --auto is used")

    image_path = Path(args.image).expanduser()
    output_path = Path(args.output).expanduser()

    if output_path.exists() and not args.force:
        raise FileExistsError(
            "output file already exists: "
            + roi_common.format_path(output_path, full_path=args.full_path)
            + "\nUse -f/--force to overwrite it."
        )
    if not output_path.parent.exists():
        raise AutoCropError("destination directory does not exist")
    if not output_path.parent.is_dir():
        raise AutoCropError("destination parent is not a directory")

    image = read_image(image_path)
    data = create_detected_roi(
        image,
        legacy_channel_mean=args.legacy_channel_mean,
        threshold=args.threshold,
        margin_x=args.margin_x,
        margin_y=args.margin_y,
        arbitrary_dimensions=arbitrary_dimensions,
        adjustment=adjustment,
        selection=build_selection(
            image_path,
            output_path,
            method="autocrop-legacy-mean" if args.legacy_channel_mean else "autocrop",
            full_path=args.full_path,
        ),
    )
    roi_common.save_roi(data, output_path, overwrite=args.force)
    print_single_summary(
        data,
        image_path,
        output_path,
        threshold=args.threshold,
        margin_x=args.margin_x,
        margin_y=args.margin_y,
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
    if args.full and not args.auto:
        print("Error: -F/--full can only be used with --auto.", file=sys.stderr)
        return 2

    try:
        validate_options(args)
        arbitrary_dimensions, adjustment = get_dimension_policy(args)

        if args.auto:
            return run_auto(
                args,
                arbitrary_dimensions=arbitrary_dimensions,
                adjustment=adjustment,
            )
        return run_single(
            args,
            arbitrary_dimensions=arbitrary_dimensions,
            adjustment=adjustment,
        )

    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except FileNotFoundError as exc:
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
    except (AutoCropError, roi_common.ROIError, OSError, ValueError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
