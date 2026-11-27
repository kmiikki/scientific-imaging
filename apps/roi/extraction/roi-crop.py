#!/usr/bin/env python3
"""Crop images using ROI geometry stored in roi.json.

Single-image mode crops one image. Explicit --auto mode processes supported
images in the current working directory. Cropped images are written to crop/
by default and keep their original file names and formats.

Absolute ROI coordinates are authoritative by default, so target image
dimensions must match the source dimensions stored in roi.json. With
--relative, the stored relative ROI is mapped to target images whose aspect
ratio matches the ROI source image to two decimal places.

Coordinate convention follows roi_common.py: x1 and y1 are inclusive.
"""

from __future__ import annotations

# Resolve shared helpers relative to the source/payload, including symlinked commands.
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("roi-crop.py 1.0.0")
        raise SystemExit(0)

from pathlib import Path as _ModulePath
import sys as _module_sys
_shared_modules = _ModulePath(__file__).resolve().parents[3] / "shared" / "usb-tools" / "camera_tests_10"
if _shared_modules.is_dir():
    _module_sys.path.insert(0, str(_shared_modules))

import argparse
from dataclasses import dataclass
from pathlib import Path
import sys

import cv2

import roi_common


TOOL_NAME = "roi-crop.py"
OUTPUT_DIRECTORY = "crop"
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
EXCLUDED_IMAGE_NAMES = {
    "roi.jpg",
    "roi-patch.jpg",
    "roi-selection.jpg",
    "roi-fov.jpg",
    "roi-fov.png",
    "roi-image.jpg",
    "roi-image.png",
}


class CropError(ValueError):
    """Raised for invalid roi-crop.py input or operation."""


@dataclass(frozen=True)
class CropBounds:
    x0: int
    x1: int
    y0: int
    y1: int

    @property
    def width(self) -> int:
        return self.x1 - self.x0 + 1

    @property
    def height(self) -> int:
        return self.y1 - self.y0 + 1


@dataclass(frozen=True)
class BatchItem:
    input_path: Path
    output_path: Path
    image_width: int
    image_height: int
    bounds: CropBounds


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Crop images using ROI geometry stored in roi.json."
    )
    parser.add_argument(
        "image",
        nargs="?",
        metavar="IMAGE",
        help="Image to crop in single-image mode.",
    )
    parser.add_argument(
        "--auto",
        action="store_true",
        help=(
            "Batch-process supported images in the current directory and write "
            f"cropped images to {OUTPUT_DIRECTORY}/."
        ),
    )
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
        "--relative",
        action="store_true",
        help=(
            "Map the stored relative ROI to target images. Target aspect ratio "
            "must match the ROI source image to two decimal places. Calculated "
            "ROI dimensions are used as-is by default."
        ),
    )
    relative_adjustment = parser.add_mutually_exclusive_group()
    relative_adjustment.add_argument(
        "-g",
        "--grow",
        action="store_true",
        help=(
            "With --relative, grow each odd mapped ROI dimension by exactly one "
            "pixel using roi_common's deterministic right/down-first rule."
        ),
    )
    relative_adjustment.add_argument(
        "-s",
        "--shrink",
        action="store_true",
        help=(
            "With --relative, shrink each odd mapped ROI dimension by exactly "
            "one pixel from the right/bottom."
        ),
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help=(
            "Overwrite existing output images. In --auto mode, crop/ is never "
            "cleared and unrelated files are untouched."
        ),
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="FILE",
        help=(
            "Single-image output file. Default: crop/IMAGE using the original "
            "file name and format."
        ),
    )
    parser.add_argument(
        "--full-path",
        action="store_true",
        help="Show full paths instead of portable relative paths.",
    )
    return parser.parse_args()


def validate_mode(args: argparse.Namespace) -> None:
    if args.auto and args.image is not None:
        raise CropError("IMAGE and --auto cannot be used together")
    if not args.auto and args.image is None:
        raise CropError("provide IMAGE or use --auto")
    if args.auto and args.output is not None:
        raise CropError("--output is only available in single-image mode")
    if (args.grow or args.shrink) and not args.relative:
        raise CropError("--grow/--shrink can only be used with --relative")


def get_relative_adjustment(args: argparse.Namespace) -> str | None:
    if args.grow:
        return "grow"
    if args.shrink:
        return "shrink"
    return None


def resolve_roi_path(args: argparse.Namespace) -> Path:
    roi_path = roi_common.find_roi_file(args.roi, start=Path.cwd())
    if roi_path is None:
        raise CropError(
            "roi.json not found in the current directory, parent, or grandparent"
        )
    return roi_path


def read_image(path: Path):
    image_path = path.expanduser()
    if not image_path.exists():
        raise FileNotFoundError(image_path)
    if not image_path.is_file():
        raise CropError("image path is not a file")

    try:
        image = cv2.imread(str(image_path), cv2.IMREAD_UNCHANGED)
    except cv2.error as exc:
        raise CropError("unable to read image file") from exc

    if image is None:
        raise CropError("unable to read image file")

    height, width = image.shape[:2]
    if width <= 0 or height <= 0:
        raise CropError("image has invalid dimensions")

    return image


def aspect_ratio_matches(
    source_width: int,
    source_height: int,
    target_width: int,
    target_height: int,
) -> bool:
    source_ratio = round(source_width / source_height, 2)
    target_ratio = round(target_width / target_height, 2)
    return source_ratio == target_ratio


def validate_bounds(bounds: CropBounds, image_width: int, image_height: int) -> None:
    if bounds.x0 < 0 or bounds.y0 < 0:
        raise CropError("mapped ROI has negative start coordinates")
    if bounds.x1 < bounds.x0 or bounds.y1 < bounds.y0:
        raise CropError("mapped ROI has invalid dimensions")
    if bounds.x1 >= image_width or bounds.y1 >= image_height:
        raise CropError("mapped ROI is outside target image bounds")


def get_crop_bounds(
    data: dict,
    image_width: int,
    image_height: int,
    *,
    relative: bool,
    relative_adjustment: str | None = None,
) -> CropBounds:
    source_width = data["image"]["width"]
    source_height = data["image"]["height"]

    if not relative:
        if image_width != source_width or image_height != source_height:
            raise CropError(
                "image dimensions do not match roi.json: "
                f"image {image_width}x{image_height}, "
                f"ROI source {source_width}x{source_height}; "
                "use --relative only for matching aspect ratios"
            )

        absolute = data["roi"]["absolute"]
        bounds = CropBounds(
            x0=absolute["x0"],
            x1=absolute["x1"],
            y0=absolute["y0"],
            y1=absolute["y1"],
        )
        validate_bounds(bounds, image_width, image_height)
        return bounds

    if not aspect_ratio_matches(
        source_width,
        source_height,
        image_width,
        image_height,
    ):
        source_ratio = source_width / source_height
        target_ratio = image_width / image_height
        raise CropError(
            "image aspect ratio does not match roi.json to two decimal places: "
            f"image {target_ratio:.4f}, ROI source {source_ratio:.4f}"
        )

    relative_roi = data["roi"]["relative"]
    x0 = round(relative_roi["x0"] * image_width)
    y0 = round(relative_roi["y0"] * image_height)
    width = round(relative_roi["width"] * image_width)
    height = round(relative_roi["height"] * image_height)

    if width <= 0 or height <= 0:
        raise CropError("relative ROI maps to an empty target ROI")

    if relative_adjustment is None:
        bounds = CropBounds(
            x0=x0,
            x1=x0 + width - 1,
            y0=y0,
            y1=y0 + height - 1,
        )
        validate_bounds(bounds, image_width, image_height)
        return bounds

    # Relative mapping may produce odd pixel dimensions even when the stored ROI
    # was even.  When explicitly requested, delegate the parity adjustment to
    # roi_common so every ROI tool uses the same deterministic rule:
    # grow right/down first, falling back to left/up at an image edge; shrink
    # from right/bottom.  Each odd dimension changes by exactly one pixel.
    adjusted_data = roi_common.create_roi(
        image_width,
        image_height,
        x0,
        y0,
        width,
        height,
        arbitrary_dimensions=False,
        adjustment=relative_adjustment,
        selection={
            "tool": TOOL_NAME,
            "method": "relative-mapping",
        },
    )
    absolute = adjusted_data["roi"]["absolute"]
    bounds = CropBounds(
        x0=absolute["x0"],
        x1=absolute["x1"],
        y0=absolute["y0"],
        y1=absolute["y1"],
    )
    validate_bounds(bounds, image_width, image_height)
    return bounds


def crop_image(image, bounds: CropBounds):
    crop = image[bounds.y0 : bounds.y1 + 1, bounds.x0 : bounds.x1 + 1]
    if crop.size == 0:
        raise CropError("ROI crop is empty")
    if crop.shape[1] != bounds.width or crop.shape[0] != bounds.height:
        raise CropError("cropped image dimensions do not match ROI dimensions")
    return crop


def write_image(path: Path, image) -> None:
    try:
        ok = cv2.imwrite(str(path), image)
    except cv2.error as exc:
        raise CropError(f"unable to write image: {path.name}") from exc
    if not ok:
        raise CropError(f"unable to write image: {path.name}")


def list_batch_images(directory: Path) -> list[Path]:
    return [
        path
        for path in sorted(directory.iterdir())
        if path.is_file()
        and path.suffix.lower() in IMAGE_EXTENSIONS
        and path.name.lower() not in EXCLUDED_IMAGE_NAMES
    ]


def prepare_batch_item(
    input_path: Path,
    output_directory: Path,
    data: dict,
    *,
    relative: bool,
    relative_adjustment: str | None,
) -> BatchItem:
    image = read_image(input_path)
    image_height, image_width = image.shape[:2]
    bounds = get_crop_bounds(
        data,
        int(image_width),
        int(image_height),
        relative=relative,
        relative_adjustment=relative_adjustment,
    )
    return BatchItem(
        input_path=input_path,
        output_path=output_directory / input_path.name,
        image_width=int(image_width),
        image_height=int(image_height),
        bounds=bounds,
    )


def find_conflicts(items: list[BatchItem]) -> list[Path]:
    return [item.output_path for item in items if item.output_path.exists()]


def display_path(path: Path, *, base: Path | None = None, full_path: bool) -> str:
    return roi_common.format_path(path, base=base, full_path=full_path)


def run_single(args: argparse.Namespace, data: dict, roi_path: Path) -> int:
    input_path = Path(args.image).expanduser()
    relative_adjustment = get_relative_adjustment(args)
    image = read_image(input_path)
    image_height, image_width = image.shape[:2]
    bounds = get_crop_bounds(
        data,
        int(image_width),
        int(image_height),
        relative=args.relative,
        relative_adjustment=relative_adjustment,
    )

    if args.output is None:
        output_directory = Path.cwd() / OUTPUT_DIRECTORY
        output_path = output_directory / input_path.name
    else:
        output_path = Path(args.output).expanduser()
        output_directory = output_path.parent

    if output_path.resolve() == input_path.resolve():
        raise CropError("output file must not overwrite the input image")

    if output_path.exists() and not args.force:
        raise FileExistsError(output_path)

    if args.output is None:
        output_directory.mkdir(parents=False, exist_ok=True)
    else:
        if not output_directory.exists():
            raise CropError("output directory does not exist")
        if not output_directory.is_dir():
            raise CropError("output parent is not a directory")

    crop = crop_image(image, bounds)
    write_image(output_path, crop)

    print("ROI crop")
    print("--------")
    print("Image:      " + display_path(input_path, full_path=args.full_path))
    print(f"Image size: {image_width} x {image_height}")
    print("ROI file:   " + display_path(roi_path, full_path=args.full_path))
    print(
        "ROI:        "
        f"{bounds.x0},{bounds.y0},{bounds.width},{bounds.height}"
    )
    print(f"ROI size:   {bounds.width} x {bounds.height}")
    print(f"Mode:       {'relative' if args.relative else 'absolute'}")
    if args.relative:
        print(f"Adjustment: {relative_adjustment or 'none'}")
    print("Output:     " + display_path(output_path, full_path=args.full_path))
    return 0


def run_batch(args: argparse.Namespace, data: dict, roi_path: Path) -> int:
    working_directory = Path.cwd()
    relative_adjustment = get_relative_adjustment(args)
    output_directory = working_directory / OUTPUT_DIRECTORY
    input_paths = list_batch_images(working_directory)

    if not input_paths:
        raise CropError("no supported image files found in the current directory")

    items: list[BatchItem] = []
    skipped: list[tuple[Path, str]] = []

    # First pass: validate every input and determine every intended output before
    # writing anything. Images that cannot use this ROI are skipped, as in the
    # legacy batch crop workflow, but are reported explicitly.
    for input_path in input_paths:
        try:
            item = prepare_batch_item(
                input_path,
                output_directory,
                data,
                relative=args.relative,
                relative_adjustment=relative_adjustment,
            )
        except (FileNotFoundError, CropError, cv2.error, OSError) as exc:
            skipped.append((input_path, str(exc)))
            continue
        items.append(item)

    if not items:
        details = skipped[0][1] if skipped else "no usable images"
        raise CropError(f"no images can be cropped: {details}")

    conflicts = find_conflicts(items)
    if conflicts and not args.force:
        print("Error: output files already exist:", file=sys.stderr)
        for path in conflicts[:10]:
            print(
                "  " + display_path(path, full_path=args.full_path),
                file=sys.stderr,
            )
        if len(conflicts) > 10:
            print(f"  ... and {len(conflicts) - 10} more", file=sys.stderr)
        print("Use -f/--force to overwrite them.", file=sys.stderr)
        return 2

    output_directory.mkdir(parents=False, exist_ok=True)

    cropped_count = 0
    write_failures: list[tuple[Path, str]] = []
    for item in items:
        try:
            image = read_image(item.input_path)
            crop = crop_image(image, item.bounds)
            write_image(item.output_path, crop)
        except (FileNotFoundError, CropError, cv2.error, OSError) as exc:
            write_failures.append((item.input_path, str(exc)))
            continue
        cropped_count += 1

    print("ROI crop batch")
    print("--------------")
    print(f"Images:     {len(input_paths)}")
    print(f"Cropped:    {cropped_count}")
    print(f"Skipped:    {len(skipped) + len(write_failures)}")
    print(f"Mode:       {'relative' if args.relative else 'absolute'}")
    if args.relative:
        print(f"Adjustment: {relative_adjustment or 'none'}")
    print("ROI file:   " + display_path(roi_path, full_path=args.full_path))
    print("Output dir: " + display_path(output_directory, full_path=args.full_path))

    all_failures = skipped + write_failures
    if all_failures:
        print("")
        print("Skipped images:")
        for path, error in all_failures:
            print(
                "  "
                + display_path(path, full_path=args.full_path)
                + f": {error}"
            )

    return 0 if cropped_count > 0 else 2


def main() -> int:
    args = parse_args()

    try:
        validate_mode(args)
        roi_path = resolve_roi_path(args)
        data = roi_common.load_roi(roi_path)

        if args.auto:
            return run_batch(args, data, roi_path)
        return run_single(args, data, roi_path)

    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except FileExistsError as exc:
        path = exc.filename if exc.filename is not None else exc.args[0]
        print(
            "Error: output file already exists: "
            + display_path(Path(path), full_path=args.full_path),
            file=sys.stderr,
        )
        print("Use -f/--force to overwrite it.", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        path = exc.filename if exc.filename is not None else exc.args[0]
        print(
            "Error: file not found: "
            + display_path(Path(path), full_path=args.full_path),
            file=sys.stderr,
        )
        return 2
    except (CropError, roi_common.ROIError, OSError, ValueError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
