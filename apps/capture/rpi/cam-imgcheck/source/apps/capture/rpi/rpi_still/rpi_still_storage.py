"""RPi adaptation of USB v0.3.6 transactional still output.

Publication and rollback follow camera_shared.camera_session; only RPi config,
metadata and naming differ. No durability guarantee across power loss.
"""
from __future__ import annotations
from copy import deepcopy
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import uuid
from rpi_still_deps import common
validate_config = common.validate_config
validate_filename_part = common.validate_filename_part
effective_camera = common.effective_camera

from rpi_still_deps import image_name, existing_numbers, encode_image


def create_session_paths(base, still, now=None, force=False):
    now = now or datetime.now().astimezone()
    session_id = now.strftime('%Y%m%d-%H%M%S')
    directory = Path(base)
    if still['datetime_dir']:
        name = validate_filename_part(still['name'])
        directory = directory / (session_id + ('-' + name if name else ''))
        directory.mkdir(exist_ok=force)
    # Never overwrite another session's log, even with force. Rare same-second
    # starts get a separate log name while retaining the timestamp image stem.
    log = directory / f'rpicam-{session_id}.log'
    if log.exists():
        log = directory / f'rpicam-{session_id}-{uuid.uuid4().hex[:8]}.log'
    return session_id, directory, log


def related_snapshots(directory, image):
    found = []
    for path in Path(directory).glob('rpicam-*.json'):
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if value.get('session', {}).get('capture', {}).get('image_file') == image:
            found.append(path)
    return found


class CaptureRollbackError(RuntimeError):
    """Still transaction could not restore its prior state; continuation unsafe."""


def save_capture(directory, image_file, snapshot_file, image_bytes, snapshot, force=False, csv_state=None):
    """Commit a file pair with rollback on handled errors.

    No-force uses hard links for exclusive publication, preventing TOCTOU
    overwrites. Force archives the previous image and its linked snapshots in
    replaced/<uuid>/, preserving historical metadata with the old pixels.
    A power failure between publications is detectable via the incomplete
    transaction directory; two separate files cannot be atomically renamed.
    """
    directory = Path(directory)
    validate_filename_part(image_file)
    validate_filename_part(snapshot_file)
    image = directory / image_file
    meta = directory / snapshot_file
    snapshot = deepcopy(snapshot)
    snapshot['session']['capture']['sha256'] = hashlib.sha256(image_bytes).hexdigest()
    validate_config(snapshot, 'rpi', resolved=False)
    effective_camera(snapshot, 'rpi', snapshot['session']['camera'])
    first = csv_state is None or not csv_state.get('committed', False)
    outputs = [(image_file, image_bytes)]
    if first:
        outputs.append((snapshot_file, (json.dumps(snapshot, indent=2, ensure_ascii=False)+'\n').encode()))
    if csv_state is not None:
        validate_filename_part(csv_state['filename'])
    csv_path = directory / csv_state['filename'] if csv_state is not None else None
    csv_offset = None
    csv_created = False
    stage = Path(tempfile.mkdtemp(prefix='.capture-incomplete-', dir=directory))
    published, moved = [], []
    archive = None
    rollback_failed=False
    try:
        for name, content in outputs:
            with (stage / name).open('wb') as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
        targets = [directory / name for name, _ in outputs]
        conflicts = [p for p in targets + ([csv_path] if csv_path and first else []) if p.exists() or p.is_symlink()]
        if conflicts and not force:
            raise FileExistsError(conflicts[0].name)
        if force:
            old = set(conflicts)
            if meta in old:
                try:
                    previous = json.loads(meta.read_text(encoding='utf-8'))
                    previous_name = previous.get('session', {}).get('capture', {}).get('image_file')
                    validate_filename_part(previous_name)
                    if previous_name and (directory / previous_name).is_file():
                        old.add(directory / previous_name)
                        old.update(related_snapshots(directory, previous_name))
                except (OSError, ValueError, TypeError):
                    pass
            if image.exists():
                old.update(related_snapshots(directory, image_file))
            if old:
                archive = directory / 'replaced' / uuid.uuid4().hex
                archive.mkdir(parents=True)
                for path in sorted(old):
                    target = archive / path.name
                    os.replace(path, target)
                    moved.append((path, target))
        for path in targets:
            if force:
                os.replace(stage / path.name, path)
            else:
                os.link(stage / path.name, path)
            published.append(path)
        # Archive note keeps relative original log/provenance context explicit.
        if archive:
            (archive / 'ARCHIVE.txt').write_text('Previous capture replaced by force. Image and snapshots are preserved together. Original session log and source-path context remain in the directory two levels above.\n', encoding='utf-8')
        if csv_path is not None:
            payload = csv_record(snapshot, header=first)
            with csv_path.open('xb' if first else 'r+b') as handle:
                csv_created = first
                handle.seek(0, 2)
                csv_offset = handle.tell()
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            csv_state['committed'] = True
        return snapshot
    except BaseException:
        try:
            if csv_path is not None and csv_offset is not None:
                if csv_created:
                    csv_path.unlink(missing_ok=True)
                else:
                    with csv_path.open('r+b') as handle:
                        handle.truncate(csv_offset)
                        handle.flush()
                        os.fsync(handle.fileno())
            for path in reversed(published):
                path.unlink(missing_ok=True)
            for original, backup in reversed(moved):
                os.replace(backup, original)
            if archive:
                shutil.rmtree(archive, ignore_errors=True)
        except BaseException as rollback:
            rollback_failed=True
            raise CaptureRollbackError('still transaction rollback failed: '+str(rollback)) from rollback
        raise
    finally:
        if not rollback_failed:shutil.rmtree(stage, ignore_errors=True)


def csv_record(snapshot, header=False):
    """USB-style baseline JSON + per-frame CSV, now with synchronized metadata."""
    import csv
    session = snapshot['session']
    shot = session['capture']
    settings = effective_camera(snapshot, 'rpi', session['camera'])
    readback = session['readback']
    controls = readback['controls']
    gains = controls.get('ColourGains') or (None, None)
    transforms = settings.get('transforms', {})
    row = {
        'number': shot['number_text'], 'filename': shot['image_file'],
        'captured_at': shot['frame_received_at'], 'elapsed_s': shot['elapsed_s'],
        'save_started_at': shot['save_started_at'], 'readback_at': shot['frame_received_at'],
        'exposure_auto': settings['exposure']['auto'],
        'exposure_ms_requested': settings['exposure'].get('exposure_ms') if not settings['exposure']['auto'] else None,
        'exposure_ms_actual': controls.get('ExposureTime', 0) / 1000 if controls.get('ExposureTime') is not None else None,
        'gain_actual': controls.get('AnalogueGain'), 'digital_gain_actual': controls.get('DigitalGain'),
        'wb_auto_requested': settings['white_balance']['auto'],
        'rgain_actual': gains[0], 'bgain_actual': gains[1],
        'lens_position_actual': controls.get('LensPosition'),
        'sensor_timestamp': controls.get('SensorTimestamp'),
        'sensor_temperature': controls.get('SensorTemperature'),
        'frame_duration': controls.get('FrameDuration'),
        'rotate': transforms['rotate'], 'grayscale': transforms['grayscale'], 'inverse': transforms['inverse'],
        'width': shot['width'], 'height': shot['height'], 'sha256': shot['sha256'],
        'controls_json': json.dumps(controls, sort_keys=True, separators=(',', ':')),
        'settings_json': json.dumps(settings, sort_keys=True, separators=(',', ':')),
        'readback_json': json.dumps(readback, sort_keys=True, separators=(',', ':')),
        'capture_json': json.dumps(shot, sort_keys=True, separators=(',', ':')),
    }
    output = io.StringIO(newline='')
    writer = csv.DictWriter(output, fieldnames=list(row), lineterminator='\n')
    if header:
        writer.writeheader()
    writer.writerow(row)
    return output.getvalue().encode('utf-8')
