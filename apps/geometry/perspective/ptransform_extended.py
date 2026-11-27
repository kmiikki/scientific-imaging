#!/usr/bin/env python3
"""Calibrate grid ROI and rectify the ENTIRE source image with bounded memory.

Four clicked points are the outermost intersections of a rectangular grid.
Reference ROI is saved separately. Lens correction intentionally out of scope.
"""
from __future__ import annotations
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("ptransform_extended.py 1.0.0")
        raise SystemExit(0)

import argparse
from pathlib import Path
import cv2
import numpy as np
from perspective_core import (order_corners, reference_crop, detect_grid, create_geometry,
                              warp, save_json, UNIT_TO_MM, MAX_OUTPUT_PIXELS)


def draw_selection_overlay(image, points):
    """Draw selected source corners on a copy, without modifying source pixels."""
    display=image.copy()
    for p in points:
        cv2.drawMarker(display,tuple(np.asarray(p,dtype=np.int32)),(0,0,255),
                       cv2.MARKER_CROSS,19,2)
    if len(points)==4:
        try:
            ordered=order_corners(points)
            cv2.polylines(display,[ordered.astype(np.int32)],True,(255,0,0),2)
        except ValueError:
            pass
    return display


def select_points(image):
    window = 'Select 4 grid corners | LMB add | RMB reset | Enter confirm | Esc cancel'
    points=[]
    cv2.namedWindow(window,cv2.WINDOW_NORMAL)
    def draw():
        cv2.imshow(window,draw_selection_overlay(image,points))
    def mouse(event,x,y,flags,param):
        if event==cv2.EVENT_RBUTTONDOWN:
            points.clear();draw()
        if event==cv2.EVENT_LBUTTONDOWN and len(points)<4:
            points.append((x,y));print(f'Point {len(points)}/4: ({x}, {y})');draw()
    cv2.setMouseCallback(window,mouse);draw()
    print('Click four outermost grid corners, Enter/Space to accept, right click to restart.')
    try:
        while True:
            key=cv2.waitKey(50)&255
            if key==27: raise RuntimeError('Selection cancelled by Esc')
            if key in (10,13,32) and len(points)==4:
                return order_corners(points)
    finally:
        try:cv2.destroyWindow(window)
        except cv2.error:pass


def ask_float(name,default):
    while True:
        try:
            raw=input(f'{name} [{default:g}]: ').strip()
            val=float(raw) if raw else float(default)
            if np.isfinite(val) and val>0:return val
        except ValueError:pass
        print('Enter a positive number.')


def ask_int(name,default):
    while True:
        try:
            raw=input(f'{name} [{default}]: ').strip()
            val=int(raw) if raw else int(default)
            if val>0:return val
        except ValueError:pass
        print('Enter a positive integer.')


def ask_unit(value):
    while True:
        chosen=input(f'Grid unit (um/mm/cm/m/km) [{value}]: ').strip().lower() or value
        chosen=chosen.replace('µ','u').replace('μ','u')
        if chosen in UNIT_TO_MM:return chosen
        print('Unsupported unit.')


def ask_yes(message,default=True):
    default_text='Y/n' if default else 'y/N'
    while True:
        answer=input(f'{message} [{default_text}]: ').strip().lower()
        if not answer:return default
        if answer in ('y','yes'):return True
        if answer in ('n','no'):return False


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image',type=Path)
    parser.add_argument('--corners',type=float,nargs=8,metavar=('TLX','TLY','TRX','TRY','BRX','BRY','BLX','BLY'))
    parser.add_argument('--grid-cells-x',type=int)
    parser.add_argument('--grid-cells-y',type=int)
    parser.add_argument('--cell-width',type=float,default=None,help='Grid cell width in --grid-unit (default physically 10 mm)')
    parser.add_argument('--cell-height',type=float,default=None,help='Grid cell height in --grid-unit (default physically 10 mm)')
    parser.add_argument('--grid-unit',choices=list(UNIT_TO_MM),default='mm')
    parser.add_argument('--output-width-px',type=int,default=1600)
    parser.add_argument('--mode',choices=['extended','reference'],default='extended')
    parser.add_argument('--output',type=Path)
    parser.add_argument('--calibration',type=Path)
    parser.add_argument('--no-detection',action='store_true',help='Skip automatic grid profile detection')
    parser.add_argument('--non-interactive',action='store_true',help='Require grid cell counts on command line')
    parser.add_argument('--max-output-pixels',type=int,default=MAX_OUTPUT_PIXELS)
    args=parser.parse_args()
    image=cv2.imread(str(args.image),cv2.IMREAD_COLOR)
    if image is None:parser.error(f'Cannot load image: {args.image}')
    points=order_corners(np.array(args.corners).reshape(4,2)) if args.corners else select_points(image)
    source_height,source_width=image.shape[:2]
    if np.any(points<0) or np.any(points[:,0]>=source_width) or np.any(points[:,1]>=source_height):
        parser.error('Reference corners must be within the source image.')

    # Initial ROI in a convenient normalized geometry; no full-size projection required.
    # Fixed 1024x1024 square ROI: count cells without assuming physical aspect ratio.
    preliminary_roi=reference_crop(image,points,1,1,1024)
    detection={'x':{'cells':None,'reliable':False}, 'y':{'cells':None,'reliable':False}}
    if not args.no_detection:
        try:detection=detect_grid(preliminary_roi)
        except ImportError:
            print('SciPy not installed; automatic detection unavailable. Manual entry is supported.')
    print('ROI grid detection (boundary lines assumed at outermost edges):')
    for axis in ('x','y'):
        print(f'  {axis.upper()}: {detection[axis]["cells"]}, reliable={detection[axis]["reliable"]}')
    cells_x=args.grid_cells_x or detection['x']['cells']
    cells_y=args.grid_cells_y or detection['y']['cells']
    unit=args.grid_unit
    # The default size is always physically 10 x 10 mm, regardless of display unit.
    cell_w=args.cell_width if args.cell_width is not None else 10.0/UNIT_TO_MM[unit]
    cell_h=args.cell_height if args.cell_height is not None else 10.0/UNIT_TO_MM[unit]
    detection_accepted=False
    if args.non_interactive:
        if cells_x is None or cells_y is None:
            parser.error('--non-interactive requires valid X and Y cell counts if detection is inconclusive')
    else:
        print('\nReference grid count (no physical size inferred from the image):')
        if cells_x is not None and cells_y is not None:
            print(f'  Suggested grid: {cells_x} x {cells_y} cells')
            detection_accepted=ask_yes('Accept detected grid cell counts?')
        else:
            print('  Detection incomplete; enter grid cell counts manually.')
        if not detection_accepted:
            cells_x=ask_int('Grid cells X',cells_x or 10)
            cells_y=ask_int('Grid cells Y',cells_y or 5)

        # Unit and physical grid cell dimensions belong to a separate calibration stage.
        while True:
            prior_unit=unit
            unit=ask_unit(unit)
            unit_factor=UNIT_TO_MM[prior_unit]/UNIT_TO_MM[unit]
            cell_w=ask_float(f'Grid cell width ({unit})',cell_w*unit_factor)
            cell_h=ask_float(f'Grid cell height ({unit})',cell_h*unit_factor)
            width=cells_x*cell_w
            height=cells_y*cell_h
            print('\nReference grid calibration:')
            print(f'  Grid cells: {cells_x} x {cells_y}')
            print(f'  Cell size: {cell_w:g} x {cell_h:g} {unit} (user-specified/default, not detected)')
            print(f'  Reference size: {width:g} x {height:g} {unit}')
            print(f'  Aspect ratio (W/H): {width/height:.6g}')
            if ask_yes('Accept calibration?'):
                break
            print('Enter revised calibration values (Enter retains the shown defaults).')
            cells_x=ask_int('Grid cells X',cells_x)
            cells_y=ask_int('Grid cells Y',cells_y)

    width=float(cells_x)*cell_w;height=float(cells_y)*cell_h
    grid={'cells_x':int(cells_x),'cells_y':int(cells_y),'cell_width':cell_w,
          'cell_height':cell_h,'width':width,'height':height,'unit':unit}
    geometry=create_geometry((source_width,source_height),points,grid,args.output_width_px,args.mode,args.max_output_pixels)
    output=args.output or args.image.with_name(f'rectified-{args.image.stem}.png')
    output.parent.mkdir(parents=True,exist_ok=True)
    # Reference crop uses actual reference aspect ratio and is saved separately.
    ref_width=max(200,min(1600,round(args.output_width_px*0.65)))
    ref_height=max(1,round(ref_width*height/width))
    if ref_width*ref_height>12_000_000:
        scale=(12_000_000/(ref_width*ref_height))**0.5
        ref_width=max(1,int(ref_width*scale));ref_height=max(1,int(ref_height*scale))
    target=np.float32([[0,0],[ref_width-1,0],[ref_width-1,ref_height-1],[0,ref_height-1]])
    ref_h=cv2.getPerspectiveTransform(points.astype(np.float32),target)
    ref_image=cv2.warpPerspective(image,ref_h,(ref_width,ref_height))
    reference_path=output.with_name(output.stem+'-reference'+output.suffix)
    if not cv2.imwrite(str(reference_path),ref_image):raise OSError(f'Cannot write {reference_path}')
    transformed=warp(image,geometry)
    if not cv2.imwrite(str(output),transformed):raise OSError(f'Cannot write {output}')
    # Restore the legacy m- (markers) source overlay, at source resolution.
    overlay_path=output.with_name('m-'+args.image.name)
    if overlay_path.resolve() in (args.image.resolve(),output.resolve(),reference_path.resolve()):
        raise OSError(f'Overlay path conflicts with an existing input/output: {overlay_path}')
    if not cv2.imwrite(str(overlay_path),draw_selection_overlay(image,points)):
        raise OSError(f'Cannot write {overlay_path}')
    calibration_path=args.calibration or output.with_name(output.stem+'-calibration.json')
    info={'schema_version':2,'source_image_size_px':[source_width,source_height],
          'reference_corners_px_TL_TR_BR_BL':points.tolist(),'reference_grid':grid,
          'grid_detection':{'roi_only':True,'boundary_lines_included':True,
                            'estimated':detection,'accepted_automatic':detection_accepted},
          'transformation':geometry,'lens_distortion_correction':False,
          'reference_image':reference_path.name,'overlay_image':overlay_path.name}
    save_json(calibration_path,info)
    print(f'Saved output: {output} ({geometry["output_size_px"]})')
    print(f'Saved selected reference area: {reference_path}')
    print(f'Saved source selection overlay: {overlay_path}')
    print(f'Saved calibration: {calibration_path}')

if __name__=='__main__':main()
