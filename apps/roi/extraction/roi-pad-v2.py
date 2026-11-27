#!/usr/bin/env python3
"""Add padding around images.

Single-image mode writes a padded image to pad/ by default. Explicit --auto
mode processes supported images in the current working directory, writes
padded images to pad/, and creates a new pad/roi-pad.csv manifest containing
one record per input image, including failed operations.

The fill color is detected automatically by default. Automatic detection first
looks for a sufficiently uniform whole-image background and falls back to the
outer image border. White, black, or an explicit RGB color can be selected
instead. Output dimensions are adjusted to even values by growing to the right
and bottom by default.
"""

from __future__ import annotations

# Resolve shared helpers relative to the source/payload, including symlinked commands.
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("roi-pad-v2.py 1.0.0")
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
import numpy as np

import roi_common


TOOL_NAME = "roi-pad.py"
AUTO_DIRECTORY = "pad"
AUTO_MANIFEST = "roi-pad.csv"
AUTO_BACKGROUND_TOLERANCE_8BIT = 8.0
AUTO_MIN_BACKGROUND_FRACTION = 0.75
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
    "image",
    "image_width",
    "image_height",
    "output",
    "output_width",
    "output_height",
    "margin_x",
    "margin_y",
    "pad_left",
    "pad_right",
    "pad_top",
    "pad_bottom",
    "dimension_policy",
    "adjusted",
    "fill_mode",
    "fill_color",
    "result",
    "error",
)


class PadError(ValueError):
    """Raised for invalid roi-pad.py input or operation."""


class AutoFillError(PadError):
    """Raised when a sufficiently uniform automatic fill color is not found."""


def parse_rgb(value: str) -> tuple[int, int, int]:
    parts = [part.strip() for part in value.split(",")]
    if len(parts) != 3:
        raise argparse.ArgumentTypeError("color must be R,G,B")

    try:
        rgb = tuple(int(part) for part in parts)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("color must contain integer R,G,B values") from exc

    if any(channel < 0 or channel > 255 for channel in rgb):
        raise argparse.ArgumentTypeError("R,G,B values must be in range 0...255")

    return rgb  # type: ignore[return-value]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Add padding around images."
    )
    parser.add_argument(
        "image",
        nargs="?",
        metavar="IMAGE",
        help="Image used in single-image padding mode.",
    )
    parser.add_argument(
        "--auto",
        action="store_true",
        help=(
            "Batch-process supported images in the current directory, write "
            "padded images to pad/, and write pad/roi-pad.csv."
        ),
    )

    margins = parser.add_argument_group("padding margins")
    margins.add_argument(
        "-x",
        "--margin-x",
        type=int,
        default=0,
        metavar="PIXELS",
        help="Add this many pixels on both horizontal sides. Default: 0",
    )
    margins.add_argument(
        "-y",
        "--margin-y",
        type=int,
        default=0,
        metavar="PIXELS",
        help="Add this many pixels on both vertical sides. Default: 0",
    )

    fill = parser.add_mutually_exclusive_group()
    fill.add_argument(
        "--white",
        action="store_true",
        help="Use white padding instead of automatic background detection.",
    )
    fill.add_argument(
        "--black",
        action="store_true",
        help="Use black padding instead of automatic background detection.",
    )
    fill.add_argument(
        "--color",
        type=parse_rgb,
        metavar="R,G,B",
        help="Use an explicit 8-bit RGB padding color.",
    )

    dimension_policy = parser.add_mutually_exclusive_group()
    dimension_policy.add_argument(
        "-s",
        "--shrink",
        action="store_true",
        help=(
            "Shrink odd padded dimensions to even values by removing one "
            "padding pixel from the right and/or bottom. Source pixels are "
            "never removed."
        ),
    )
    dimension_policy.add_argument(
        "-a",
        "--arbitrary",
        action="store_true",
        help="Allow arbitrary output dimensions without even-dimension adjustment.",
    )

    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help=(
            "Overwrite existing outputs. In --auto mode, only conflicting files "
            "from the current run are overwritten; pad/ is never cleared."
        ),
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="FILE",
        help="Single-image output file. Default: pad/IMAGE",
    )
    parser.add_argument(
        "--full-path",
        action="store_true",
        help="Show and store full paths instead of portable relative paths.",
    )
    return parser.parse_args()


def validate_options(args: argparse.Namespace) -> None:
    if args.margin_x < 0:
        raise PadError("horizontal margin must be a non-negative integer")
    if args.margin_y < 0:
        raise PadError("vertical margin must be a non-negative integer")


def get_dimension_policy(args: argparse.Namespace) -> str:
    if args.arbitrary:
        return "none"
    if args.shrink:
        return "shrink"
    return "grow"


def get_fill_mode(args: argparse.Namespace) -> tuple[str, tuple[int, int, int] | None]:
    if args.white:
        return "white", (255, 255, 255)
    if args.black:
        return "black", (0, 0, 0)
    if args.color is not None:
        return "color", args.color
    return "auto", None


def read_image(path: Path):
    image_path = path.expanduser()
    if not image_path.exists():
        raise FileNotFoundError(image_path)
    if not image_path.is_file():
        raise PadError("image path is not a file")

    try:
        image = cv2.imread(str(image_path), cv2.IMREAD_UNCHANGED)
    except cv2.error as exc:
        raise PadError("unable to read image file") from exc

    if image is None:
        raise PadError("unable to read image file")
    if image.ndim not in (2, 3):
        raise PadError("image has unsupported dimensions")

    height, width = image.shape[:2]
    if width <= 0 or height <= 0:
        raise PadError("image has invalid dimensions")

    if image.ndim == 3 and image.shape[2] not in (1, 2, 3, 4):
        raise PadError(f"unsupported image channel count: {image.shape[2]}")

    return image


def calculate_padding(
    image_width: int,
    image_height: int,
    margin_x: int,
    margin_y: int,
    dimension_policy: str,
) -> tuple[int, int, int, int, bool]:
    left = margin_x
    right = margin_x
    top = margin_y
    bottom = margin_y
    adjusted = False

    output_width = image_width + left + right
    output_height = image_height + top + bottom

    if dimension_policy == "none":
        return left, right, top, bottom, adjusted

    if output_width % 2:
        if dimension_policy == "grow":
            right += 1
        elif dimension_policy == "shrink":
            if right == 0:
                raise PadError(
                    "unable to shrink odd output width because horizontal padding "
                    "is zero; use grow (default), add horizontal padding, or use "
                    "-a/--arbitrary"
                )
            right -= 1
        else:
            raise PadError(f"invalid dimension policy: {dimension_policy}")
        adjusted = True

    if output_height % 2:
        if dimension_policy == "grow":
            bottom += 1
        elif dimension_policy == "shrink":
            if bottom == 0:
                raise PadError(
                    "unable to shrink odd output height because vertical padding "
                    "is zero; use grow (default), add vertical padding, or use "
                    "-a/--arbitrary"
                )
            bottom -= 1
        else:
            raise PadError(f"invalid dimension policy: {dimension_policy}")
        adjusted = True

    return left, right, top, bottom, adjusted


def _native_scale(image) -> float:
    dtype = image.dtype
    if np.issubdtype(dtype, np.integer):
        info = np.iinfo(dtype)
        if info.min < 0:
            raise PadError("signed integer image data is not supported")
        return float(info.max)

    if np.issubdtype(dtype, np.floating):
        finite = image[np.isfinite(image)]
        if finite.size == 0:
            raise PadError("image contains no finite pixel values")
        maximum = float(np.max(finite))
        return 1.0 if maximum <= 1.0 else 255.0

    raise PadError(f"unsupported image data type: {dtype}")


def _analysis_channels(image):
    if image.ndim == 2:
        return image[:, :, None]

    channels = image.shape[2]
    if channels == 1:
        return image
    if channels == 2:
        return image[:, :, :1]
    if channels in (3, 4):
        return image[:, :, :3]
    raise PadError(f"unsupported image channel count: {channels}")


def _border_pixels(image) -> np.ndarray:
    analysis = _analysis_channels(image)
    height, width = analysis.shape[:2]

    parts = [analysis[0, :, :].reshape(-1, analysis.shape[2])]
    if height > 1:
        parts.append(analysis[-1, :, :].reshape(-1, analysis.shape[2]))
    if height > 2:
        parts.append(analysis[1:-1, 0, :].reshape(-1, analysis.shape[2]))
        if width > 1:
            parts.append(analysis[1:-1, -1, :].reshape(-1, analysis.shape[2]))

    return np.concatenate(parts, axis=0).astype(np.float64, copy=False)


def _whole_image_pixels(image) -> np.ndarray:
    analysis = _analysis_channels(image)
    return analysis.reshape(-1, analysis.shape[2])


def _uniform_sample_color(
    pixels: np.ndarray,
    image,
) -> tuple[tuple[float, ...], float]:
    if pixels.size == 0:
        raise AutoFillError("unable to sample image pixels")

    median = np.median(pixels, axis=0)
    difference = np.abs(
        pixels.astype(np.float64, copy=False) - median
    )
    per_pixel_difference = difference.max(axis=1)

    scale = _native_scale(image)
    tolerance = AUTO_BACKGROUND_TOLERANCE_8BIT * scale / 255.0
    background_fraction = float(np.mean(per_pixel_difference <= tolerance))
    return tuple(float(value) for value in median), background_fraction


def detect_auto_fill(image) -> tuple[float, ...]:
    whole_color, whole_fraction = _uniform_sample_color(
        _whole_image_pixels(image),
        image,
    )
    if whole_fraction >= AUTO_MIN_BACKGROUND_FRACTION:
        return whole_color

    border_color, border_fraction = _uniform_sample_color(
        _border_pixels(image),
        image,
    )
    if border_fraction >= AUTO_MIN_BACKGROUND_FRACTION:
        return border_color

    raise AutoFillError(
        "neither the whole image nor its border is sufficiently uniform for "
        "automatic fill "
        f"(whole image {whole_fraction:.1%}, border {border_fraction:.1%} "
        f"within tolerance; need at least {AUTO_MIN_BACKGROUND_FRACTION:.0%}); "
        "use --white, --black, or --color R,G,B"
    )


def _scale_rgb(rgb: tuple[int, int, int], image) -> tuple[float, float, float]:
    scale = _native_scale(image)
    factor = scale / 255.0
    return tuple(channel * factor for channel in rgb)


def _native_channel_to_8bit(value: float, image) -> int:
    scale = _native_scale(image)
    if scale <= 0:
        raise PadError("invalid image value scale")
    return int(np.clip(round(value * 255.0 / scale), 0, 255))


def _format_fill_hex(native: tuple[float, ...], image) -> str:
    analysis_channels = _analysis_channels(image).shape[2]
    if analysis_channels == 1:
        value = _native_channel_to_8bit(native[0], image)
        r = g = b = value
    else:
        # OpenCV image order is B,G,R; manifest color is always R,G,B.
        b = _native_channel_to_8bit(native[0], image)
        g = _native_channel_to_8bit(native[1], image)
        r = _native_channel_to_8bit(native[2], image)
    return f"0x{r:02X}{g:02X}{b:02X}"


def resolve_fill_values(
    image,
    fill_mode: str,
    explicit_rgb: tuple[int, int, int] | None,
) -> tuple[tuple[float, ...], str]:
    analysis_channels = _analysis_channels(image).shape[2]

    if fill_mode == "auto":
        native = detect_auto_fill(image)
        return native, _format_fill_hex(native, image)

    if explicit_rgb is None:
        raise PadError("explicit fill mode is missing a color")

    scaled_rgb = _scale_rgb(explicit_rgb, image)
    if analysis_channels == 1:
        if not (explicit_rgb[0] == explicit_rgb[1] == explicit_rgb[2]):
            raise PadError(
                "--color R,G,B on a grayscale image requires equal R, G and B values"
            )
        native = (scaled_rgb[0],)
    else:
        r, g, b = scaled_rgb
        native = (b, g, r)

    return native, _format_fill_hex(native, image)


def _cast_fill_value(value: float, dtype) -> int | float:
    if np.issubdtype(dtype, np.integer):
        info = np.iinfo(dtype)
        return int(np.clip(round(value), info.min, info.max))
    return float(value)


def build_canvas_fill(image, native_fill: tuple[float, ...]):
    dtype = image.dtype
    scale = _native_scale(image)
    opaque = _cast_fill_value(scale, dtype)

    if image.ndim == 2:
        return _cast_fill_value(native_fill[0], dtype)

    channels = image.shape[2]
    if channels == 1:
        return (_cast_fill_value(native_fill[0], dtype),)
    if channels == 2:
        return (
            _cast_fill_value(native_fill[0], dtype),
            opaque,
        )
    if channels == 3:
        return tuple(_cast_fill_value(value, dtype) for value in native_fill[:3])
    if channels == 4:
        return (
            *tuple(_cast_fill_value(value, dtype) for value in native_fill[:3]),
            opaque,
        )
    raise PadError(f"unsupported image channel count: {channels}")


def pad_image(
    image,
    padding: tuple[int, int, int, int],
    canvas_fill,
):
    left, right, top, bottom = padding
    output_height = image.shape[0] + top + bottom
    output_width = image.shape[1] + left + right

    if image.ndim == 2:
        canvas = np.full(
            (output_height, output_width),
            canvas_fill,
            dtype=image.dtype,
        )
    else:
        channels = image.shape[2]
        canvas = np.empty(
            (output_height, output_width, channels),
            dtype=image.dtype,
        )
        canvas[...] = canvas_fill

    canvas[top : top + image.shape[0], left : left + image.shape[1]] = image
    return canvas


def format_path(
    path: Path,
    *,
    base: Path | None = None,
    full_path: bool,
) -> str:
    return roi_common.format_path(path, base=base, full_path=full_path)


def list_auto_images(directory: Path) -> list[Path]:
    return [
        path
        for path in sorted(directory.iterdir(), key=lambda item: item.name.lower())
        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
    ]


def manifest_path_text(path: Path, manifest_path: Path, *, full_path: bool) -> str:
    return format_path(
        path,
        base=manifest_path.parent,
        full_path=full_path,
    )


def empty_record(
    image_path: Path,
    manifest_path: Path,
    *,
    margin_x: int,
    margin_y: int,
    dimension_policy: str,
    fill_mode: str,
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
            "margin_x": margin_x,
            "margin_y": margin_y,
            "dimension_policy": dimension_policy,
            "fill_mode": fill_mode,
            "result": "failed",
            "error": "",
        }
    )
    return record


def build_job(
    image_path: Path,
    output_path: Path,
    manifest_path: Path,
    *,
    margin_x: int,
    margin_y: int,
    dimension_policy: str,
    fill_mode: str,
    explicit_rgb: tuple[int, int, int] | None,
    full_path: bool,
) -> dict:
    record = empty_record(
        image_path,
        manifest_path,
        margin_x=margin_x,
        margin_y=margin_y,
        dimension_policy=dimension_policy,
        fill_mode=fill_mode,
        full_path=full_path,
    )
    job = {
        "image_path": image_path,
        "output_path": output_path,
        "image": None,
        "padding": None,
        "canvas_fill": None,
        "record": record,
    }

    try:
        image = read_image(image_path)
        image_height, image_width = image.shape[:2]
        left, right, top, bottom, adjusted = calculate_padding(
            image_width,
            image_height,
            margin_x,
            margin_y,
            dimension_policy,
        )

        padding = (left, right, top, bottom)
        output_width = image_width + left + right
        output_height = image_height + top + bottom

        fill_color = ""
        canvas_fill = None
        if any(padding):
            native_fill, fill_color = resolve_fill_values(
                image,
                fill_mode,
                explicit_rgb,
            )
            canvas_fill = build_canvas_fill(image, native_fill)

        record.update(
            {
                "image_width": image_width,
                "image_height": image_height,
                "output": manifest_path_text(
                    output_path,
                    manifest_path,
                    full_path=full_path,
                ),
                "output_width": output_width,
                "output_height": output_height,
                "pad_left": left,
                "pad_right": right,
                "pad_top": top,
                "pad_bottom": bottom,
                "adjusted": "yes" if adjusted else "no",
                "fill_color": fill_color,
                "result": "padded",
                "error": "",
            }
        )
        job["image"] = image
        job["padding"] = padding
        job["canvas_fill"] = canvas_fill
    except (FileNotFoundError, PadError, cv2.error, OSError, ValueError, TypeError) as exc:
        record["error"] = error_text(exc)

    return job


def preflight_auto_outputs(
    pad_directory: Path,
    manifest_path: Path,
    jobs: list[dict],
    *,
    force: bool,
    full_path: bool,
) -> None:
    if pad_directory.exists() and not pad_directory.is_dir():
        raise PadError(
            "auto output path exists but is not a directory: "
            + format_path(pad_directory, full_path=full_path)
        )

    output_targets = [
        job["output_path"]
        for job in jobs
        if job["record"]["result"] == "padded"
    ]
    targets = [manifest_path, *output_targets]

    for path in targets:
        if path.exists() and path.is_dir():
            raise PadError(
                "output path is a directory: "
                + format_path(path, full_path=full_path)
            )

    conflicts = [path for path in targets if path.exists()]
    if conflicts and not force:
        shown = conflicts[:10]
        message = ["output files already exist:"]
        message.extend(
            "  " + format_path(path, full_path=full_path)
            for path in shown
        )
        if len(conflicts) > len(shown):
            message.append(f"  ... and {len(conflicts) - len(shown)} more")
        message.append("Use -f/--force to overwrite conflicting output files.")
        raise FileExistsError("\n".join(message))


def write_image(path: Path, image) -> None:
    try:
        ok = cv2.imwrite(str(path), image)
    except cv2.error as exc:
        raise PadError(f"unable to write image: {path.name}") from exc
    if not ok:
        raise PadError(f"unable to write image: {path.name}")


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
    dimension_policy: str,
    fill_mode: str,
    explicit_rgb: tuple[int, int, int] | None,
) -> int:
    work_directory = Path.cwd()
    pad_directory = work_directory / AUTO_DIRECTORY
    manifest_path = pad_directory / AUTO_MANIFEST

    images = list_auto_images(work_directory)
    if not images:
        print("Error: no supported image files found in the current directory.", file=sys.stderr)
        return 2

    jobs = [
        build_job(
            image_path,
            pad_directory / image_path.name,
            manifest_path,
            margin_x=args.margin_x,
            margin_y=args.margin_y,
            dimension_policy=dimension_policy,
            fill_mode=fill_mode,
            explicit_rgb=explicit_rgb,
            full_path=args.full_path,
        )
        for image_path in images
    ]

    preflight_auto_outputs(
        pad_directory,
        manifest_path,
        jobs,
        force=args.force,
        full_path=args.full_path,
    )

    pad_directory.mkdir(exist_ok=True)

    for job in jobs:
        if job["record"]["result"] != "padded":
            continue

        try:
            image = job["image"]
            padding = job["padding"]
            canvas_fill = job["canvas_fill"]
            if image is None or padding is None:
                raise PadError("internal error: incomplete padding job")

            if any(padding):
                if canvas_fill is None:
                    raise PadError("internal error: missing padding fill")
                output = pad_image(image, padding, canvas_fill)
            else:
                output = image.copy()

            write_image(job["output_path"], output)
        except (PadError, cv2.error, OSError, ValueError, TypeError) as exc:
            mark_write_failure(job, exc)

    write_manifest(manifest_path, jobs)

    padded = sum(job["record"]["result"] == "padded" for job in jobs)
    failed = sum(job["record"]["result"] == "failed" for job in jobs)

    print("ROI padding batch")
    print("-----------------")
    print(f"Images:     {len(jobs)}")
    print(f"Padded:     {padded}")
    print(f"Failed:     {failed}")
    print(
        "Output dir: "
        + format_path(pad_directory, full_path=args.full_path)
    )
    print(
        "Manifest:   "
        + format_path(manifest_path, full_path=args.full_path)
    )
    return 0 if failed == 0 else 1


def default_single_output(image_path: Path) -> Path:
    return Path.cwd() / AUTO_DIRECTORY / image_path.name


def print_single_summary(
    record: dict,
    image_path: Path,
    output_path: Path,
    *,
    full_path: bool,
) -> None:
    print("")
    print("ROI image padding")
    print("-----------------")
    print("Image:       " + format_path(image_path, full_path=full_path))
    print(f"Image size:  {record['image_width']} x {record['image_height']}")
    print(f"Margins:     x={record['margin_x']}, y={record['margin_y']}")
    print(
        "Padding:     "
        f"left={record['pad_left']}, right={record['pad_right']}, "
        f"top={record['pad_top']}, bottom={record['pad_bottom']}"
    )
    if record["fill_color"]:
        print(f"Fill:        {record['fill_mode']} ({record['fill_color']})")
    else:
        print(f"Fill:        {record['fill_mode']} (not used)")
    print(f"Dimensions:  {record['dimension_policy']}")
    if record["adjusted"] == "yes":
        print("Adjustment:  applied")
    print(f"Output size: {record['output_width']} x {record['output_height']}")
    print("Output:      " + format_path(output_path, full_path=full_path))


def run_single(
    args: argparse.Namespace,
    *,
    dimension_policy: str,
    fill_mode: str,
    explicit_rgb: tuple[int, int, int] | None,
) -> int:
    if args.image is None:
        raise PadError("IMAGE is required unless --auto is used")

    image_path = Path(args.image).expanduser()
    output_path = (
        Path(args.output).expanduser()
        if args.output is not None
        else default_single_output(image_path)
    )

    if output_path.exists() and not args.force:
        raise FileExistsError(
            "output file already exists: "
            + format_path(output_path, full_path=args.full_path)
            + "\nUse -f/--force to overwrite it."
        )

    if output_path.exists() and output_path.is_dir():
        raise PadError(
            "output path is a directory: "
            + format_path(output_path, full_path=args.full_path)
        )

    output_parent = output_path.parent
    if output_parent.exists() and not output_parent.is_dir():
        raise PadError("destination parent is not a directory")

    # Use a synthetic manifest location only for portable path formatting in the
    # shared job builder; single-image mode does not write a manifest.
    synthetic_manifest = output_parent / AUTO_MANIFEST
    job = build_job(
        image_path,
        output_path,
        synthetic_manifest,
        margin_x=args.margin_x,
        margin_y=args.margin_y,
        dimension_policy=dimension_policy,
        fill_mode=fill_mode,
        explicit_rgb=explicit_rgb,
        full_path=args.full_path,
    )
    if job["record"]["result"] != "padded":
        raise PadError(job["record"]["error"] or "padding failed")

    output_parent.mkdir(parents=True, exist_ok=True)

    image = job["image"]
    padding = job["padding"]
    canvas_fill = job["canvas_fill"]
    if image is None or padding is None:
        raise PadError("internal error: incomplete padding job")

    if any(padding):
        if canvas_fill is None:
            raise PadError("internal error: missing padding fill")
        output = pad_image(image, padding, canvas_fill)
    else:
        output = image.copy()

    write_image(output_path, output)
    print_single_summary(
        job["record"],
        image_path,
        output_path,
        full_path=args.full_path,
    )
    return 0


def main() -> int:
    args = parse_args()

    if args.auto and args.image is not None:
        print("Error: IMAGE cannot be used together with --auto.", file=sys.stderr)
        return 2
    if args.auto and args.output is not None:
        print("Error: -o/--output is not used with --auto.", file=sys.stderr)
        return 2

    try:
        validate_options(args)
        dimension_policy = get_dimension_policy(args)
        fill_mode, explicit_rgb = get_fill_mode(args)

        if args.auto:
            return run_auto(
                args,
                dimension_policy=dimension_policy,
                fill_mode=fill_mode,
                explicit_rgb=explicit_rgb,
            )
        return run_single(
            args,
            dimension_policy=dimension_policy,
            fill_mode=fill_mode,
            explicit_rgb=explicit_rgb,
        )

    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except FileNotFoundError as exc:
        path = exc.filename if exc.filename is not None else exc.args[0]
        print(
            "Error: file not found: "
            + format_path(Path(path), full_path=args.full_path),
            file=sys.stderr,
        )
        return 2
    except FileExistsError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except (PadError, cv2.error, OSError, ValueError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
