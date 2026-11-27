#!/usr/bin/env python3
"""Apply a saved v2 extended perspective calibration to an image directory.

All images must share source image dimensions and camera geometry.
Only one source image and one transformed output are resident at once.
"""
from __future__ import annotations
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("ptbatch.py 1.0.0")
        raise SystemExit(0)

import argparse
import csv
import numpy as np
from pathlib import Path
import cv2
from perspective_core import load_calibration, warp, create_geometry, MAX_OUTPUT_PIXELS

EXTENSIONS={'.jpg','.jpeg','.png','.tif','.tiff','.bmp','.webp'}

def legacy_geometry(path, max_pixels):
    """Read the transform and dimensions recorded by rpi-camera's ptbatch protocol."""
    sections = {}
    header = None
    with path.open(newline='', encoding='utf-8-sig') as stream:
        for row in csv.reader(stream):
            if len(row) == 1 and row[0].startswith('# '):
                header = row[0][2:].strip()
                sections[header] = []
            elif header and row:
                sections[header].append(row)

    if 'Extended perspective transformation matrix' in sections:
        matrix_name, points_name = 'Extended perspective transformation matrix', 'EPTS2'
    else:
        matrix_name, points_name = 'Perspective transformation matrix', 'PTS2'
    try:
        # The original consumer narrows the CSV matrix to float32 before warping.
        matrix = np.asarray(sections[matrix_name], dtype=np.float32)
        points = np.asarray(sections[points_name], dtype=int)
        if matrix.shape != (3,3) or not np.isfinite(matrix).all() or points.shape != (4,2):
            raise ValueError('expected a finite 3x3 matrix and four destination points')
        width, height = map(int, points[3])
        if min(width, height) <= 0 or width*height > max_pixels:
            raise ValueError('invalid or oversized destination')
    except (KeyError, ValueError) as exc:
        raise ValueError(f'Invalid legacy calibration {path}: {exc}') from exc
    return {'output_homography': matrix, 'output_size_px': [width,height]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('calibration',type=Path,help='SPi calibration JSON or historical ptmdata.csv')
    parser.add_argument('--input-dir',type=Path,default=Path('.'))
    parser.add_argument('--output-dir',type=Path,default=Path('pt'))
    parser.add_argument('--format',choices=['same','png','jpg'],default='same',help='Output format')
    parser.add_argument('--extension',action='append',help='Only include specified source extensions (repeatable)')
    parser.add_argument('--max-output-pixels',type=int,default=MAX_OUTPUT_PIXELS)
    args=parser.parse_args()
    if args.calibration.suffix.lower() == '.csv':
        try:
            transformation = legacy_geometry(args.calibration, args.max_output_pixels)
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        source_size = None
        print('Historical calibration has no source dimensions. Use frames with the original capture geometry.')
    else:
        calibration=load_calibration(args.calibration)
        source_size=calibration['source_image_size_px']
        selected=calibration['reference_corners_px_TL_TR_BR_BL']
        grid=calibration['reference_grid']
        transformation=calibration['transformation']
        output_width=transformation['output_size_px'][0]
        mode=transformation['mode']
        expected=create_geometry(tuple(source_size),selected,grid,output_width,mode,args.max_output_pixels)
        if expected['output_size_px'] != transformation['output_size_px']:
            parser.error('Saved calibration geometry is inconsistent; recalibrate')
    allowed=set(x.lower() if x.startswith('.') else '.'+x.lower() for x in args.extension) if args.extension else EXTENSIONS
    args.output_dir.mkdir(parents=True,exist_ok=True)
    sources=[p for p in sorted(args.input_dir.iterdir()) if p.is_file() and p.suffix.lower() in allowed]
    success=skipped=0
    for source in sources:
        if source.resolve().parent==args.output_dir.resolve():continue
        image=cv2.imread(str(source),cv2.IMREAD_COLOR)
        if image is None:
            print(f'SKIP cannot read: {source.name}');skipped+=1;continue
        if source_size is not None and list(image.shape[1::-1])!=source_size:
            print(f'SKIP dimension mismatch: {source.name} {image.shape[1]}x{image.shape[0]} != {source_size}');skipped+=1;continue
        transformed=warp(image,transformation)
        suffix=source.suffix if args.format=='same' else '.'+args.format
        output=args.output_dir / f'pt-{source.stem}{suffix}'
        if not cv2.imwrite(str(output),transformed):
            print(f'SKIP write failed: {output}');skipped+=1;continue
        print(f'OK {source.name} -> {output.name}')
        success+=1
        del image,transformed
    print(f'Completed: {success} transformed; {skipped} skipped.')

if __name__=='__main__':main()
