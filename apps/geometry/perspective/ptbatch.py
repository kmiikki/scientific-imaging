#!/usr/bin/env python3
"""Apply a saved v2 extended perspective calibration to an image directory.

All images must share source image dimensions and camera geometry.
Only one source image and one transformed output are resident at once.
"""
from __future__ import annotations
import argparse
from pathlib import Path
import cv2
from perspective_core import load_calibration, warp, create_geometry, MAX_OUTPUT_PIXELS

EXTENSIONS={'.jpg','.jpeg','.png','.tif','.tiff','.bmp','.webp'}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('calibration',type=Path,help='Calibration JSON produced by ptransform_extended.py')
    parser.add_argument('--input-dir',type=Path,default=Path('.'))
    parser.add_argument('--output-dir',type=Path,default=Path('pt'))
    parser.add_argument('--format',choices=['same','png','jpg'],default='same',help='Output format')
    parser.add_argument('--extension',action='append',help='Only include specified source extensions (repeatable)')
    parser.add_argument('--max-output-pixels',type=int,default=MAX_OUTPUT_PIXELS)
    args=parser.parse_args()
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
        if list(image.shape[1::-1])!=source_size:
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
