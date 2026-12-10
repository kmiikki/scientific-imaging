#!/usr/bin/env python3
"""Read-only integrity audit for Raspberry Pi timelapse JPEG or PNG datasets."""
import argparse
import csv
import hashlib
from itertools import zip_longest
import json
from pathlib import Path
import re
import sys

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'apps/capture/usb'))
from camera_shared.dataset_metadata import resolve_dataset_reference


def load_session(source):
    sources = source.glob('tlcam-*.json') if source.is_dir() else [source]
    sessions = []
    for path in sources:
        with path.open(encoding='utf-8') as file:
            data = json.load(file)
        if (isinstance(data, dict) and data.get('program') == 'tlcam-rpi.py'
                and 'frames' in data.get('session', {}).get('files', {})):
            sessions.append((path.resolve(), data))
    if len(sessions) != 1:
        raise ValueError(f'expected one timelapse session, found {len(sessions)}; provide its session JSON')
    path, data = sessions[0]
    if data['schema_version'] not in ('1.0', '1.1'):
        raise ValueError(f"unsupported session schema {data['schema_version']}")
    return path, data


def verify(source, *, expect_count=None, expect_final_sha256=None):
    """Check all numbered images against the CSV and JSONL ledgers."""
    session_path, data = load_session(source)
    session = data['session']
    output = data['settings']['output']
    historical = data['schema_version'] == '1.0'
    expected_format = {'jpg': 'JPEG', 'png': 'PNG'}[output['format']]

    def reference(value):
        return resolve_dataset_reference(session_path.parent, value, historical=historical)

    counts = dict(records=0, decoded=0, checksums=0, errors=0)
    final_digest = None
    final_number = None
    last_sensor_ns = 0
    filenames = set()

    def error(message):
        counts['errors'] += 1
        if counts['errors'] <= 20:
            print(f'FAIL {message}', file=sys.stderr)

    with reference(session['files']['frames']).open(encoding='utf-8') as frame_file, \
         reference(session['files']['images']).open(encoding='utf-8', newline='') as image_file:
        images = (row for row in csv.DictReader(image_file) if row['status'] == 'OK')
        for line_num, (line, row) in enumerate(zip_longest(frame_file, images), 1):
            if line is None:
                error(f'CSV record {line_num} has no matching frame record')
                continue
            counts['records'] += 1
            try:
                frame = json.loads(line)
                number = frame['number']
                expected = output['first_number'] + line_num - 1
                if type(number) is not int or number != expected:
                    error(f'frame record {line_num} has number {number}, expected {expected}')
                image = reference(frame['filename'])
                expected_name = f"{output['prefix']}{expected:0{output['digits']}d}.{output['format']}"
                if image != session_path.parent / expected_name or image in filenames:
                    error(f'frame record {line_num} has an unexpected or duplicate filename')
                filenames.add(image)
                if (row is None or int(row['number']) != number or reference(row['filename']) != image):
                    error(f'frame record {line_num} does not match the image CSV')
                sensor_ns = frame['metadata']['SensorTimestamp']
                if type(sensor_ns) is not int or sensor_ns <= last_sensor_ns:
                    error(f'frame record {line_num} has a missing or non-increasing sensor timestamp')
                else:
                    last_sensor_ns = sensor_ns
                final_digest = None
                with image.open('rb') as file:
                    digest = hashlib.file_digest(file, 'sha256').hexdigest()
                    final_number, final_digest = number, digest
                    if digest == frame['sha256']:
                        counts['checksums'] += 1
                    else:
                        error(f'{image.name} SHA-256 does not match the frame record')
                    file.seek(0)
                    with Image.open(file) as decoded:
                        decoded.load()
                        if decoded.format != expected_format:
                            error(f'{image.name} has format {decoded.format}, expected {expected_format}')
                        else:
                            counts['decoded'] += 1
            except (OSError, ValueError, TypeError, KeyError, Image.DecompressionBombError) as exc:
                error(f'frame record {line_num}: {exc}')

    if output.get('datetime_dir'):
        pattern = re.compile(re.escape(output['prefix']) + r'\d+' + re.escape('.' + output['format']))
        for path in session_path.parent.iterdir():
            if pattern.fullmatch(path.name) and path not in filenames:
                error(f'{path.name} has no frame record')
    saved = session.get('counters', {}).get('images')
    if saved is not None and counts['records'] != saved:
        error(f'{counts["records"]} frame records, session lists {saved} saved images')
    if expect_count is not None and counts['records'] != expect_count:
        error(f'{counts["records"]} frame records, expected {expect_count}')
    if not counts['records']:
        error('no frame records')
    if expect_final_sha256 is not None and final_digest != expect_final_sha256:
        error('final image does not match the supplied SHA-256')
    print(f'{counts["records"]} records, {counts["decoded"]} decoded images, '
          f'{counts["checksums"]} matching SHA-256 checksums, {counts["errors"]} errors')
    if final_digest:
        print(f'Final image {final_number} SHA-256 {final_digest}')
    return counts['errors'] == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('session', type=Path, help='session JSON or directory containing one session')
    parser.add_argument('--expect-count', type=int)
    parser.add_argument('--expect-final-sha256')
    args = parser.parse_args()
    if args.expect_count is not None and args.expect_count < 1:
        parser.error('--expect-count must be positive')
    if args.expect_final_sha256 is not None and not re.fullmatch(r'[0-9a-f]{64}', args.expect_final_sha256):
        parser.error('--expect-final-sha256 must have 64 lowercase hexadecimal digits')
    try:
        return 0 if verify(args.session, expect_count=args.expect_count,
                           expect_final_sha256=args.expect_final_sha256) else 1
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f'FAIL {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
