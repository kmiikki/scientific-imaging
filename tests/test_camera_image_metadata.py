"""Embedded camera metadata, attribution, and portable reference contracts."""
from datetime import datetime, timezone
from fractions import Fraction
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'apps/capture/usb'))
from camera_shared import image_metadata as camera_meta
from camera_shared.camera_session import encode_image
from camera_shared.dataset_metadata import (
    portable_config_sources, portable_request_metadata, portable_roi, resolve_dataset_reference,
)


class ImageMetadataTests(unittest.TestCase):
    def assert_exposure(self, payload, expected):
        with Image.open(io.BytesIO(payload)) as image:
            image.load()
            exif_ifd = image.getexif().get_ifd(34665)
            self.assertEqual(image.size, (25, 17))
            self.assertEqual((exif_ifd[40962], exif_ifd[40963]), image.size)
            self.assertEqual(Fraction(exif_ifd[33434]), expected)

    def setUp(self):
        self.pixels = np.random.default_rng(42).integers(0, 256, (17, 25, 3), dtype=np.uint8)
        self.received = '2026-12-10T12:23:34.012345+02:00'
        self.device = {
            'manufacturer': 'Example Optics', 'model': 'imx708',
            'serial': 'PRIVATE_SERIAL', 'id': '/home/privateuser/lab/device',
        }

    def metadata(self, actual, **kwargs):
        return camera_meta.capture_metadata(
            software='tlcam-rpi.py 1.0.2', acquired_at=self.received, camera=self.device,
            actual=actual, session_id='fixture-session', **kwargs,
        )

    def test_jpeg_and_png_write_same_request_exposure_and_gains(self):
        for fmt in ('jpg', 'png'):
            for number, micros in enumerate((1250, 45_789), start=1):
                with self.subTest(fmt=fmt, exposure_us=micros):
                    actual = dict(ExposureTime=micros, SensorTimestamp=100 + number,
                                  AnalogueGain=1.5, DigitalGain=1.01, ColourGains=(1.2, 1.3),
                                  LensPosition=1.25, FrameDuration=50_000, AwbEnable=False,
                                  GPS={'position': 'PRIVATE_GPS'}, hostname='PRIVATE_HOSTNAME',
                                  credential='PRIVATE_CREDENTIAL', DevicePath='/dev/private_cam')
                    payload = encode_image(self.pixels, fmt, 90, 'Test Artist',
                                           metadata=self.metadata(actual, number=number, cycle=number + 1),
                                           copyright='Test Rights')
                    self.assert_exposure(payload, Fraction(micros, 1_000_000))
                    for key in (b'PRIVATE_', b'/home/privateuser', b'/dev/private_cam'):
                        self.assertNotIn(key, payload)
                    with Image.open(io.BytesIO(payload)) as image:
                        exif = image.getexif()
                        camera_ifd = exif.get_ifd(34665)
                        self.assertEqual(exif[271], 'Example Optics')
                        self.assertEqual(exif[272], 'imx708')
                        self.assertEqual(exif[305], 'tlcam-rpi.py 1.0.2')
                        self.assertEqual(exif[315], 'Test Artist')
                        self.assertEqual(exif[33432], 'Test Rights')
                        self.assertEqual(camera_ifd[36867], '2026:12:10 12:23:34')
                        self.assertEqual(camera_ifd[36881], '+02:00')
                        self.assertEqual(camera_ifd[37521], '012345')
                        self.assertEqual(camera_ifd[41987], 1)
                        self.assertNotIn(34855, camera_ifd)
                        if fmt == 'png':
                            np.testing.assert_array_equal(np.array(image), self.pixels[:, :, ::-1])
                    self.assertIn(f'<spi:SensorTimestampNs>{100 + number}</spi:SensorTimestampNs>'.encode(), payload)
                    self.assertIn(b'<spi:AnalogueGain>1.5</spi:AnalogueGain>', payload)
                    self.assertIn(b'<spi:DigitalGain>1.01</spi:DigitalGain>', payload)
                    self.assertIn(b'<spi:ColourGainBlue>1.3</spi:ColourGainBlue>', payload)
                    self.assertIn(b'<spi:FrameDurationUs>50000</spi:FrameDurationUs>', payload)

    def test_unsigned_missing_actual_is_omitted_and_attribution_supports_unicode(self):
        metadata = self.metadata({'RequestedExposureTime': 10_000, 'AnalogueGain': 2.5})
        payload = encode_image(self.pixels, 'jpg', 90, 'Ääkkönen & Saari',
                               metadata=metadata, copyright='© Åbo')
        with Image.open(io.BytesIO(payload)) as image:
            self.assertNotIn(315, image.getexif())
            self.assertNotIn(33432, image.getexif())
            self.assertNotIn(33434, image.getexif().get_ifd(34665))
        self.assertIn('Ääkkönen &amp; Saari'.encode(), payload)
        self.assertIn('© Åbo'.encode(), payload)

        anon = encode_image(self.pixels, 'jpg', 90, metadata=metadata)
        with Image.open(io.BytesIO(anon)) as image:
            self.assertNotIn(315, image.getexif())
            self.assertNotIn(33432, image.getexif())
        self.assertNotIn(b'<dc:creator>', anon)
        self.assertNotIn(b'<dc:rights>', anon)

    def test_correlation_uses_sensor_wall_clock_and_retains_ns(self):
        sensor = 123_400_000_000
        received = datetime(2026, 12, 10, 4, 20, tzinfo=timezone.utc)
        with patch.object(camera_meta.time, 'CLOCK_BOOTTIME', 7, create=True), \
             patch.object(camera_meta.time, 'clock_gettime_ns', create=True, side_effect=[sensor + 40_000_000] * 2), \
             patch.object(camera_meta.time, 'time_ns', return_value=round(received.timestamp() * 1e9)):
            result = camera_meta.capture_metadata(
                software='Camera Test', acquired_at=received, actual={'SensorTimestamp': sensor})
        self.assertEqual(result.capture_time_basis, 'sensor_timestamp_clock_correlation')
        self.assertAlmostEqual(received.timestamp() - result.acquired_at.timestamp(), .040, places=5)
        self.assertIn(('SensorTimestampNs', str(sensor)), result.scientific)

    def test_legacy_jpeg_xmp_keeps_identical_compressed_pixels(self):
        metadata = self.metadata({'ExposureTime': 1500})
        native = encode_image(self.pixels, 'jpg', 90, metadata=metadata)
        with patch('camera_shared.camera_session.PILLOW_VERSION', '9.4.0'):
            legacy = encode_image(self.pixels, 'jpg', 90, metadata=metadata)
        baseline = encode_image(self.pixels, 'jpg', 90)
        scan_header = b'\xff\xda'
        self.assertEqual(baseline[baseline.index(scan_header):], native[native.index(scan_header):])
        self.assertEqual(baseline[baseline.index(scan_header):], legacy[legacy.index(scan_header):])
        self.assertIn(b'http://ns.adobe.com/xap/1.0/', legacy)
        self.assert_exposure(legacy, Fraction(3, 2000))

    def test_legacy_artist_and_independent_copyright_precedence(self):
        with tempfile.TemporaryDirectory() as path:
            directory = Path(path)
            self.assertEqual(camera_meta.resolve_attribution(directory=directory), ('', ''))
            (directory / 'artist.txt').write_text('Ääkkönen\nExtra line\n', encoding='utf-8-sig')
            self.assertEqual(camera_meta.resolve_attribution(directory=directory), ('Ääkkönen', ''))
            self.assertEqual(camera_meta.resolve_attribution(directory=directory, legacy_copyright=True),
                             ('Ääkkönen', 'Ääkkönen'))
            self.assertEqual(camera_meta.resolve_attribution('', '© Independent', directory=directory),
                             ('', '© Independent'))
            self.assertEqual(camera_meta.resolve_attribution('CLI', '', directory=directory, legacy_copyright=True),
                             ('CLI', ''))
            with self.assertRaises(ValueError):
                camera_meta.resolve_attribution('invalid\x00unicode')

    @unittest.skipUnless(shutil.which('exiftool'), 'ExifTool unavailable')
    def test_independent_exiftool_reads_a_copied_image(self):
        metadata = self.metadata({'ExposureTime': 12345, 'SensorTimestamp': 999, 'AnalogueGain': 2.75})
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            for fmt in ('jpg', 'png'):
                source = root / f'acquired.{fmt}'
                source.write_bytes(encode_image(self.pixels, fmt, 90, 'Säde & Väisälä', metadata=metadata,
                                               copyright='© 2026'))
                destination = root / f'copied.{fmt}'
                shutil.copyfile(source, destination)
                source.unlink()
                check = subprocess.run(['exiftool', '-j', '-G1', '-u', '-n', str(destination)],
                                       check=True, capture_output=True, text=True)
                result = json.loads(check.stdout)[0]
                self.assertAlmostEqual(result['ExifIFD:ExposureTime'], .012345)
                self.assertEqual(result['XMP-spi:SensorTimestampNs'], 999)
                self.assertEqual(result['XMP-spi:AnalogueGain'], 2.75)
                self.assertEqual(result['XMP-dc:Creator'], 'Säde & Väisälä')
                self.assertEqual(result['XMP-dc:Rights'], '© 2026')


class PortableMetadataTests(unittest.TestCase):
    def test_relative_references_follow_a_moved_dataset(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_dir = root / 'original-private-folder'
            input_dir.mkdir()
            image = input_dir / '0001.jpg'
            image.write_bytes(b'dataset bytes')
            outside = root / 'private-settings-name.json'
            outside.write_text('{"private_token":"secret"}', encoding='utf-8')
            source = portable_config_sources([outside], root=input_dir)
            self.assertEqual(len(source[0]['sha256']), 64)
            self.assertEqual(set(source[0]), {'role', 'sha256'})

            moved = input_dir.rename(root / 'moved')
            outside.unlink()
            self.assertEqual(resolve_dataset_reference(moved, '0001.jpg').read_bytes(), b'dataset bytes')
            for legacy in ('/home/irrelevant/0001.jpg', r'Z:\measurements\0001.jpg'):
                with self.subTest(legacy=legacy):
                    self.assertEqual(resolve_dataset_reference(moved, legacy, historical=True).name,
                                     '0001.jpg')
                    with self.assertRaises(ValueError):
                        resolve_dataset_reference(moved, legacy)
            for traversal in ('../outside', r'..\outside', r'Z:0001.jpg', 'data/../../0001.jpg'):
                with self.assertRaises(ValueError):
                    resolve_dataset_reference(moved, traversal, historical=True)
            external = root / 'outside'
            external.write_bytes(b'wrong image')
            (moved / 'link.jpg').symlink_to(external)
            with self.assertRaises(ValueError):
                resolve_dataset_reference(moved, 'link.jpg')

    def test_portable_roi_preserves_geometry_and_omits_local_references(self):
        from camera_shared.roi_common import create_roi, validate_roi
        roi = create_roi(80, 60, 2, 4, 20, 10, selection={
            'reference': '/home/private/reference.png',
            'camera': {'id': 'private device'},
            'mapping': 'absolute',
        })
        roi['image']['path'] = r'C:\Private\frame.png'
        roi['roi']['absolute']['source'] = 'host.local'
        cleaned = portable_roi(roi)
        validate_roi(cleaned)
        self.assertEqual(cleaned['image'], {'width': 80, 'height': 60})
        self.assertEqual(cleaned['roi']['absolute']['width'], 20)
        self.assertEqual(cleaned['selection']['mapping'], 'absolute')
        self.assertNotIn('private', json.dumps(cleaned).lower())
        self.assertNotIn('host.local', json.dumps(cleaned))
        self.assertIn('reference', roi['selection'])

    def test_portable_frame_record_allows_only_sensor_readbacks(self):
        portable = portable_request_metadata({
            'ExposureTime': 123, 'ColourGains': [1.01, 2.2],
            'AnalogueGain': '/home/privateuser/not-a-number',
            'SensorSerial': 12345, 'ScalerCrop': (0, 0, 200, 300),
            'AfState': {'private_token': 'secret'},
        })
        self.assertEqual(portable, {'ExposureTime': 123, 'ColourGains': [1.01, 2.2],
                                    'ScalerCrop': [0, 0, 200, 300]})


if __name__ == '__main__':
    unittest.main()
