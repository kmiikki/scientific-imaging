"""Batch channel operations adapted from Kim Miikki's rpi-camera tools (2019–2020)."""
# SPDX-License-Identifier: MIT
# Copyright (c) 2019-2020 Kim Miikki
import argparse
import os
from pathlib import Path
import tempfile
from datetime import datetime

import cv2
import numpy as np

COLOUR = ("B-", "G-", "R-")
PLANES = ("BWB-", "BWG-", "BWR-")
GENERATED = COLOUR + PLANES + ("BW-",)
EXTENSIONS = {".jpg", ".png"}


def read_image(path, flags):
    data = np.fromfile(path, dtype=np.uint8)
    image = cv2.imdecode(data, flags) if data.size else None
    if image is None:
        raise ValueError(f"Cannot decode image: {path}")
    return image


def write_image(path, image):
    success, data = cv2.imencode(path.suffix.lower(), image)
    if not success:
        raise OSError(f"Cannot encode image: {path}")
    # Do not truncate an existing image if writing fails.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp_path = Path(tmp.name)
    try:
        data.tofile(temp_path)
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def split_image(path, dest, planes):
    # RGBsplit historically uses OpenCV's default 8-bit colour decode. BW-RGBsplit
    # keeps input depth and orientation, skips grayscale and discards alpha.
    image = read_image(path, cv2.IMREAD_UNCHANGED if planes else cv2.IMREAD_COLOR)
    if planes and image.ndim == 2:
        print(f"{path.name} has only one channel. Skipping.")
        return None
    for index, prefix in enumerate(PLANES if planes else COLOUR):
        if planes:
            result = image[:, :, index]
        else:
            result = np.zeros_like(image)
            result[:, :, index] = image[:, :, index]
        write_image(dest / (prefix + path.name), result)
    if not planes:
        write_image(dest / ("BW-" + path.name), cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
    return image.shape[:2]


def combine_image(name, folder, dest, prefixes, planes):
    components = []
    missing = []
    for channel, prefix in enumerate(prefixes):
        path = folder / (prefix + name)
        if not path.is_file():
            components.append(None)
            missing.append(path.name)
            continue
        image = read_image(path, cv2.IMREAD_UNCHANGED)
        if planes and image.ndim != 2:
            raise ValueError(f"Expected a single-channel plane: {path}")
        if not planes and (image.ndim != 3 or image.shape[2] < 3):
            raise ValueError(f"Expected a colour channel image: {path}")
        components.append(image if planes else image[:, :, channel])
    ref = next(channel for channel in components if channel is not None)
    if any(c is not None and (c.shape != ref.shape or c.dtype != ref.dtype) for c in components):
        raise ValueError(f"Channel dimensions or bit depths differ for {name}")
    channels = [np.zeros_like(ref) if c is None else c for c in components]
    write_image(dest / name, cv2.merge(channels))
    return ref.shape, missing


def main(command, *, combine, planes):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=f"{command} 1.0.1")
    parser.add_argument("--input-dir", type=Path, default=Path.cwd(), help="folder of PNG/JPG files")
    parser.add_argument("--output-dir", type=Path, help="default: input folder (split), input/img (combine)")
    args = parser.parse_args()
    folder = args.input_dir.resolve()
    if not folder.is_dir():
        parser.error(f"Input directory does not exist: {folder}")
    dest = (args.output_dir or (folder / "img" if combine else folder)).resolve()
    if combine and dest == folder:
        parser.error("Choose a separate output directory for recombined images")
    dest.mkdir(parents=True, exist_ok=True)
    candidates = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in EXTENSIONS)
    created, missing = [], []
    start = datetime.now()
    prefixes = PLANES if planes else COLOUR
    if combine:
        groups = sorted({p.name[len(prefix):] for p in candidates for prefix in prefixes
                         if p.name.startswith(prefix) and len(p.name) > len(prefix)})
        for name in groups:
            shape, absent = combine_image(name, folder, dest, prefixes, planes)
            created.append(f"{name}: {shape[1]}x{shape[0]}")
            missing.extend(absent)
    else:
        for path in candidates:
            if dest == folder and path.name.startswith(GENERATED):
                continue
            shape = split_image(path, dest, planes)
            if shape:
                created.append(f"{path.name}: {shape[1]}x{shape[0]}")
    lines = ["List of processed pictures:", *created]
    if missing:
        lines.extend(["Skipped or missing files:", *missing])
    lines.extend([f"Pictures processed: {len(created)}", f"Time elapsed: {datetime.now() - start}"])
    print("\n".join(lines))
    log_dir = folder if not args.output_dir else dest
    (log_dir / f"{command}-{folder.name}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0
