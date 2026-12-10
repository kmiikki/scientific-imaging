"""Still-session naming, provenance, image metadata, and transactional output."""
from __future__ import annotations
from copy import deepcopy
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid
from PIL import Image, PngImagePlugin, __version__ as PILLOW_VERSION
from capture_common.files import path_text  # Existing camera_session export
from capture_common.logfile import Reporter  # Existing camera_session export
from camera_shared.camera_common import validate_config, validate_filename_part, effective_camera
from camera_shared.image_metadata import image_exif, image_xmp

def image_name(number, still, fmt):
    digits = still['digits']
    if not 0 <= number < 10 ** digits:
        raise ValueError('NUMBER LIMIT')
    prefix = validate_filename_part(still['prefix'], 'prefix')
    return f'{prefix}{number:0{digits}d}.{fmt}'


def existing_numbers(directory, still, fmt):
    regex = re.compile(re.escape(still['prefix']) + r'(\d{' + str(still['digits']) + r'})\.' + re.escape(fmt) + '$')
    return sorted({int(m[1]) for p in Path(directory).iterdir() if (m := regex.fullmatch(p.name))})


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
    log = directory / f'camera-usb-{session_id}.log'
    if log.exists():
        log = directory / f'camera-usb-{session_id}-{uuid.uuid4().hex[:8]}.log'
    return session_id, directory, log


def encode_image(frame, fmt, quality, artist='', *, metadata=None, copyright=''):
    """Encode once; callers publish and hash this final metadata-bearing payload."""
    rgb = frame[:, :, ::-1] if frame.ndim == 3 else frame
    image = Image.fromarray(rgb)
    output = io.BytesIO()
    exif = image_exif(image.size, image.mode, fmt, metadata, artist, copyright)
    xmp = image_xmp(metadata, artist, copyright)
    if fmt == 'jpg':
        options = {'exif': exif} if exif else {}
        native_xmp = tuple(map(int, PILLOW_VERSION.split('.')[:2])) >= (11, 0)
        if xmp and native_xmp:
            options['xmp'] = xmp
        image.save(output, 'JPEG', quality=quality, **options)
        if xmp and not native_xmp:
            # Pillow before 11.0 cannot write JPEG XMP. Add one APP1 marker
            # after JFIF/EXIF without decoding or recompressing pixels.
            app1 = b'http://ns.adobe.com/xap/1.0/\x00' + xmp
            with output.getbuffer() as jpeg:
                pos = 2  # Start of image marker
                while jpeg[pos:pos + 2] in (b'\xff\xe0', b'\xff\xe1'):
                    pos += 2 + int.from_bytes(jpeg[pos + 2:pos + 4], 'big')
                return b''.join((jpeg[:pos], b'\xff\xe1', (len(app1) + 2).to_bytes(2, 'big'),
                                 app1, jpeg[pos:]))
    elif fmt == 'png':
        meta = PngImagePlugin.PngInfo()
        if artist:
            meta.add_itxt('Author', artist)
        if copyright:
            meta.add_itxt('Copyright', copyright)
        if xmp:
            meta.add_itxt('XML:com.adobe.xmp', xmp.decode('utf-8'))
        options = {'exif': exif} if exif else {}
        image.save(output, 'PNG', pnginfo=meta, **options)
    else:
        raise ValueError(f'Unsupported image format: {fmt}')
    return output.getvalue()


def related_snapshots(directory, image):
    found = []
    for path in Path(directory).glob('usbcam-*.json'):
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
    validate_config(snapshot, 'usb', resolved=False)
    effective_camera(snapshot, 'usb', snapshot['session']['camera'])
    first = csv_state is None or not csv_state.get('committed', False)
    outputs = [(image_file, image_bytes)]
    if first:
        outputs.append((snapshot_file, (json.dumps(snapshot, indent=2, ensure_ascii=False)+'\n').encode()))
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
    """Per-image observations; readback is not synchronized sensor metadata."""
    import csv
    import io
    session = snapshot['session']
    capture = session['capture']
    settings = effective_camera(snapshot, 'usb', session['camera'])
    controls = session['readback']['controls']
    def first(*names):
        return next((controls[n] for n in names if controls.get(n) is not None), None)
    exposure = first('exposure_time_absolute', 'exposure_absolute')
    transforms = settings.get('transforms', {})
    row = {
        'number': capture['number_text'], 'filename': capture['image_file'],
        'captured_at': capture['frame_received_at'], 'elapsed_s': capture['elapsed_s'],
        'readback_at': session['readback']['observed_at'],
        'exposure_auto': settings.get('exposure', {}).get('auto'),
        'ae_mode_actual': first('auto_exposure', 'exposure_auto'),
        'exposure_ms_requested': settings.get('exposure', {}).get('exposure_ms') if settings.get('exposure', {}).get('auto') is False else None,
        'exposure_ms_actual': exposure/10 if exposure is not None else None,
        'gain_actual': first('gain'),
        'wb_auto_actual': first('white_balance_automatic', 'white_balance_temperature_auto'),
        'ct_k_actual': first('white_balance_temperature'),
        'rgain_actual': first('red_balance'), 'bgain_actual': first('blue_balance'),
        'rotate': transforms.get('rotate', 0), 'grayscale': transforms.get('grayscale', False),
        'inverse': transforms.get('inverse', False), 'width': capture['width'],
        'height': capture['height'], 'sha256': capture['sha256'],
        'controls_json': json.dumps(controls, sort_keys=True, separators=(',', ':')),
    }
    output = io.StringIO(newline='')
    writer = csv.DictWriter(output, fieldnames=list(row), lineterminator='\n')
    if header:
        writer.writeheader()
    writer.writerow(row)
    return output.getvalue().encode('utf-8')
