"""Shared, memory-bounded homography and calibration utilities."""
from __future__ import annotations
import json
import math
from pathlib import Path
import cv2
import numpy as np

MAX_OUTPUT_PIXELS = 60_000_000
UNIT_TO_MM = {'um': 0.001, 'mm': 1, 'cm': 10, 'm': 1000, 'km': 1_000_000}


def order_corners(points):
    p = np.asarray(points, dtype=np.float64).reshape(4, 2)
    if not np.isfinite(p).all() or len(np.unique(p, axis=0)) != 4:
        raise ValueError('Four unique finite corners required')
    # Standard TL/TR/BR/BL for grid points (axes approximately image-aligned).
    y = p[np.argsort(p[:, 1])]
    top = y[:2][np.argsort(y[:2, 0])]
    bottom = y[2:][np.argsort(y[2:, 0])]
    ordered = np.stack([top[0], top[1], bottom[1], bottom[0]])
    contour = ordered.astype(np.float32).reshape((-1, 1, 2))
    if not cv2.isContourConvex(contour) or cv2.contourArea(contour) < 1:
        raise ValueError('Corners must form a convex quadrilateral')
    return ordered.astype(np.float64)


def reference_homography(points, width_mm, height_mm, pixels_per_mm=10.0):
    dst = np.array([[0,0],[width_mm*pixels_per_mm,0],
                    [width_mm*pixels_per_mm,height_mm*pixels_per_mm],
                    [0,height_mm*pixels_per_mm]], dtype=np.float32)
    h = cv2.getPerspectiveTransform(order_corners(points).astype(np.float32), dst)
    if not np.isfinite(h).all():
        raise ValueError('Non-finite homography')
    return h


def full_image_bounds(matrix, source_size):
    width, height = source_size
    corners = np.array([[0,0],[width,0],[width,height],[0,height]], dtype=np.float64)
    homogeneous = (matrix @ np.column_stack([corners, np.ones(4)]).T).T
    z = homogeneous[:, 2]
    if not np.isfinite(homogeneous).all() or np.min(np.abs(z)) < 1e-10 or (min(z)<0<max(z)):
        raise ValueError('Perspective horizon intersects source; cannot bound entire image')
    positions = homogeneous[:, :2] / z[:, None]
    minimum = np.floor(positions.min(axis=0))
    maximum = np.ceil(positions.max(axis=0))
    natural = maximum-minimum
    translation = np.array([[1,0,-minimum[0]],[0,1,-minimum[1]],[0,0,1]], dtype=np.float64)
    return translation @ matrix, natural


def create_geometry(source_size, reference_points, reference_grid, output_width_px, mode='extended', max_pixels=MAX_OUTPUT_PIXELS):
    width_mm = float(reference_grid['width']) * UNIT_TO_MM[reference_grid['unit']]
    height_mm = float(reference_grid['height']) * UNIT_TO_MM[reference_grid['unit']]
    if width_mm <= 0 or height_mm <= 0 or output_width_px <= 0:
        raise ValueError('Physical dimensions and output width must be positive')
    h = reference_homography(reference_points, width_mm, height_mm)
    if mode == 'extended':
        h, natural = full_image_bounds(h, source_size)
    elif mode == 'reference':
        natural = np.array([width_mm*10.0, height_mm*10.0])
    else:
        raise ValueError('mode must be extended or reference')
    if not np.isfinite(natural).all() or min(natural) <= 0:
        raise ValueError('Invalid geometry extent')
    scale = output_width_px/float(natural[0])
    height_px = int(math.ceil(float(natural[1])*scale))
    if output_width_px*height_px > max_pixels:
        raise ValueError(f'Output {output_width_px}x{height_px} exceeds {max_pixels:,}-pixel safety limit')
    h = np.diag([scale,scale,1.0]) @ h
    return {'mode': mode, 'output_size_px': [int(output_width_px), height_px],
            'output_homography': h.tolist()}


def warp(image, geometry):
    return cv2.warpPerspective(image, np.asarray(geometry['output_homography'], dtype=np.float64),
                               tuple(geometry['output_size_px']), flags=cv2.INTER_LINEAR,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=(0,0,0))


def reference_crop(image, points, cells_x, cells_y, cell_preview_px=80):
    # Small temporary grid ROI; crop is returned and also saved as an artifact.
    w = max(160, int(cells_x*cell_preview_px))
    h = max(160, int(cells_y*cell_preview_px))
    if w*h > 12_000_000:
        factor = math.sqrt(12_000_000/(w*h)); w=max(2,int(w*factor)); h=max(2,int(h*factor))
    target = np.float32([[0,0],[w-1,0],[w-1,h-1],[0,h-1]])
    matrix = cv2.getPerspectiveTransform(order_corners(points).astype(np.float32), target)
    return cv2.warpPerspective(image, matrix, (w,h))


def detect_grid(roi, maximum_cells=150):
    """Detect dominant grid-line peaks from a small, preliminarily rectified ROI.

    ROI edges are *assumed* to be grid boundaries. A robust prominence gate
    suppresses secondary lines, and periodicity against the boundaries is
    required; detection can report None rather than an invented count.
    """
    from scipy.signal import find_peaks
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY).astype(np.float64)
    result = {}
    for axis, direction in ((0, 'x'), (1, 'y')):
        profile = gray.mean(axis=axis)
        span = len(profile)
        # Remove gradual changes in illumination; keep thin line responses.
        window = max(9, (span // 8) | 1)
        baseline = cv2.GaussianBlur(profile[None, :], (window, 1), 0).ravel()
        residual = profile - baseline
        best = None
        for polarity in (1, -1):
            signal = cv2.GaussianBlur((polarity * residual)[None, :], (5, 1), 0).ravel()
            peaks, properties = find_peaks(signal, prominence=max(0.8, signal.std() * 0.35),
                                           distance=max(3, span // (maximum_cells * 2)))
            if not len(peaks):
                continue
            prominences = properties['prominences']
            # Major grid lines should dominate weaker sub-grid markings.
            major = prominences >= max(1.2, prominences.max() * 0.23)
            significant = np.asarray(peaks[major], dtype=float)
            strengths = prominences[major]
            if not len(significant):
                continue
            # n cells means n-1 internal lines and two assumed boundary lines.
            for count in range(2, min(maximum_cells, span // 4) + 1):
                spacing = (span - 1) / count
                expected = np.arange(1, count) * spacing
                tolerance = max(3.5, spacing * 0.17)
                distances = np.abs(significant[:, None] - expected[None, :])
                near = distances.min(axis=0) <= tolerance
                supported = near.sum()
                recall = supported / len(expected)
                precision = (distances.min(axis=1) <= tolerance).sum() / len(significant)
                # Penalize complex/harmonic solutions and spurious peaks.
                score = 0.58 * recall + 0.42 * precision - count * 0.001
                candidate = (score, count, int(supported), float(recall), float(precision),
                             polarity, significant.tolist())
                if best is None or candidate[0] > best[0]:
                    best = candidate
        if best is not None and best[3] >= 0.75 and best[4] >= 0.68 and best[2] >= 2:
            result[direction] = {'cells': best[1], 'reliable': True,
                                 'matched_internal_lines': best[2],
                                 'support': round(best[3], 3),
                                 'precision': round(best[4], 3),
                                 'peak_polarity': 'bright' if best[5] > 0 else 'dark'}
        else:
            result[direction] = {'cells': None, 'reliable': False,
                                 'matched_internal_lines': best[2] if best else 0}
    return result


def save_json(path, info):
    Path(path).write_text(json.dumps(info, indent=2, ensure_ascii=False)+'\n', encoding='utf-8')


def load_calibration(path):
    info = json.loads(Path(path).read_text(encoding='utf-8'))
    if info.get('schema_version') != 2:
        raise ValueError('Unsupported calibration schema. Run ptransform_extended.py to create v2 JSON.')
    return info
