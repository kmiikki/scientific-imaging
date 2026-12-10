"""Portable provenance and file references for camera measurements."""
import hashlib
from math import isfinite
from numbers import Integral, Real
from pathlib import Path, PureWindowsPath
import re


def portable_config_sources(sources, *, root):
    """Record identities by content, with references only for dataset-local files."""
    root = Path(root).resolve()
    entries = []
    for source in sources:
        if isinstance(source, dict):
            path = source.get('path')
            role = source.get('role', 'config')
            digest = source.get('sha256')
        else:
            path, role, digest = source, 'config', None
        entry = {'role': role if role in ('camera', 'config', 'timelapse', 'roi', 'schedule') else 'config'}
        if path is not None:
            path = Path(path).resolve()
            if path.is_file():
                if digest is None:
                    with path.open('rb') as file:
                        digest = hashlib.file_digest(file, 'sha256').hexdigest()
                if path.is_relative_to(root):
                    entry['path'] = path.relative_to(root).as_posix()
        if isinstance(digest, str) and re.fullmatch(r'[0-9a-f]{64}', digest):
            entry['sha256'] = digest
        entries.append(entry)
    return entries


def resolve_dataset_reference(root, reference, *, historical=False):
    """Resolve a portable file from its dataset root; legacy absolute paths use the local basename."""
    root = Path(root).resolve()
    if not isinstance(reference, str) or not reference:
        raise ValueError('dataset reference must be a non-empty path')
    path = PureWindowsPath(reference)
    if path.is_absolute() or path.root == '/' or reference.startswith('/'):
        if not historical:
            raise ValueError('absolute dataset reference')
        reference = path.name
    elif path.drive:
        raise ValueError('drive-relative dataset reference')
    elif '\\' in reference:
        if not historical:
            raise ValueError('dataset references must use forward slashes')
        reference = reference.replace('\\', '/')
    parts = reference.split('/')
    if any(part in ('', '.', '..') or ':' in part or any(ord(char) < 32 for char in part) for part in parts):
        raise ValueError('invalid dataset reference')
    target = root.joinpath(*parts).resolve()
    if not target.is_relative_to(root):
        raise ValueError('reference escapes the dataset')
    return target


# Numeric, sensor-specific libcamera readbacks permitted in a portable record.
REQUEST_FIELDS = frozenset({
    'AeEnable', 'AeLocked', 'AeState', 'Aperture', 'AfMode', 'AfPauseState', 'AfRange', 'AfSpeed',
    'AfState', 'AnalogueGain', 'AnalogueGainMode', 'AwbEnable', 'AwbLocked', 'AwbMode',
    'AwbState', 'Brightness', 'ColourCorrectionMatrix', 'ColourGains', 'ColourTemperature',
    'Contrast', 'DigitalGain', 'ExposureTime', 'ExposureTimeMode', 'ExposureValue',
    'FocusFoM', 'FrameDuration', 'FrameWallClock', 'HdrChannel', 'HdrMode', 'LensPosition',
    'Lux', 'PdafFocus', 'Saturation', 'SensorBlackLevels', 'SensorSensitivity',
    'SensorTemperature', 'SensorTimestamp', 'Sharpness',
})


def portable_request_metadata(metadata):
    """Retain measured controls and geometry, excluding private device data."""
    if metadata is None:
        return None
    def scalar(value):
        if isinstance(value, bool):
            return value
        if isinstance(value, Integral):
            return int(value)
        if isinstance(value, Real) and isfinite(value):
            return float(value)
        return None

    approved = {}
    for key in REQUEST_FIELDS.intersection(metadata):
        value = metadata[key]
        if isinstance(value, (list, tuple)):
            values = [scalar(item) for item in value]
            if all(item is not None for item in values):
                approved[key] = values
        elif (value := scalar(value)) is not None:
            approved[key] = value
    def rectangle(crop):
        coords = crop if isinstance(crop, (tuple, list)) else [
            getattr(crop, attr, None) for attr in ('x', 'y', 'width', 'height')
        ]
        if len(coords) == 4 and all(isinstance(item, Integral) for item in coords):
            return list(map(int, coords))

    if (crop := rectangle(metadata.get('ScalerCrop'))) is not None:
        approved['ScalerCrop'] = crop
    for key in ('ScalerCrops', 'AfWindows'):
        items = metadata.get(key)
        if isinstance(items, (list, tuple)):
            rects = [rectangle(item) for item in items]
            if all(item is not None for item in rects):
                approved[key] = rects
    return approved


def portable_roi(roi):
    """Retain a validated ROI's geometry without inheriting machine-local provenance."""
    if roi is None:
        return None
    region = roi['roi']
    selection = roi['selection']
    result = {
        'schema_version': roi['schema_version'],
        'image': {key: roi['image'][key] for key in ('width', 'height')},
        'roi': {
            'absolute': {key: region['absolute'][key] for key in ('x0', 'y0', 'x1', 'y1', 'width', 'height')},
            'relative': {key: region['relative'][key] for key in ('x0', 'y0', 'width', 'height')},
        },
        'geometry': {key: roi['geometry'][key] for key in ('aspect_ratio', 'even_dimensions', 'arbitrary_dimensions')},
        'selection': {key: selection[key] for key in ('adjustment', 'adjusted')},
    }
    if 'relative_enabled' in region:
        result['roi']['relative_enabled'] = region['relative_enabled']
    if selection.get('mapping') in ('absolute', 'relative', 'relative-explicit'):
        result['selection']['mapping'] = selection['mapping']
    if isinstance(roi.get('name'), str) and re.fullmatch(r'[\w .-]{1,128}', roi['name']):
        result['name'] = roi['name']
    return result
