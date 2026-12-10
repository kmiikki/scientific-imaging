"""Frame-specific EXIF and XMP for Scientific Imaging stills."""
from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction
import math
from numbers import Integral, Real
from pathlib import Path
import re
import time
from xml.sax.saxutils import escape

from PIL import Image, TiffImagePlugin


XMP_NAMESPACE = 'https://kmiikki.github.io/scientific-imaging/ns/camera/1.0/'
CAMERA_LABEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9 _().+\-]{0,127}')
SENSOR_MODEL = re.compile(r'(?:imx|ov|ar|os|gc|sc)\d{3,5}(?:[a-z][a-z0-9]{0,6})?', re.I)
SESSION_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}')
INVALID_XML_TEXT = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')


@dataclass(frozen=True)
class CaptureMetadata:
    software: str
    acquired_at: datetime | None
    capture_time_basis: str | None
    make: str | None
    model: str | None
    exposure_us: int | float | None
    iso: int | None
    white_balance: int | None
    scientific: tuple[tuple[str, str], ...]


def _attribution_text(value, label):
    if not isinstance(value, str) or len(value) > 1024 or INVALID_XML_TEXT.search(value):
        raise ValueError(f'{label} must be valid Unicode text up to 1024 characters')
    return value


def resolve_attribution(artist=None, copyright=None, *, legacy_copyright=False, directory=None):
    """Use explicit values (including blank), then the first line of local artist.txt."""
    if artist is None:
        path = Path(directory or Path.cwd()) / 'artist.txt'
        try:
            with path.open(encoding='utf-8-sig') as file:
                artist = file.readline(1026).strip()
        except FileNotFoundError:
            artist = ''
    artist = _attribution_text(artist, 'Artist')
    if copyright is None:
        copyright = artist if legacy_copyright else ''
    return artist, _attribution_text(copyright, 'Copyright')


def _camera_label(value):
    if (isinstance(value, str) and CAMERA_LABEL.fullmatch(value)
            and not re.fullmatch(r'\d+(?:\.\d+){3}', value)):
        return value


def public_camera_identity(camera):
    """Describe the camera without local selectors, serials or arbitrary properties."""
    camera = camera or {}
    make = next((name for key in ('manufacturer', 'make', 'vendor')
                 if (name := _camera_label(camera.get(key)))), None)
    model = _camera_label(camera.get('model'))
    sensor = _camera_label(camera.get('sensor_model'))
    if sensor is None and model and SENSOR_MODEL.fullmatch(model):
        sensor = model.upper()
    return {key: value for key, value in (('manufacturer', make), ('model', model),
                                          ('sensor_model', sensor)) if value is not None}


def _integer(value, minimum=0, maximum=None):
    if (isinstance(value, Integral) and not isinstance(value, bool) and value >= minimum
            and (maximum is None or value <= maximum)):
        return int(value)


def _number(value, minimum=0, maximum=None):
    if (isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)
            and value >= minimum and (maximum is None or value <= maximum)):
        return int(value) if isinstance(value, Integral) else float(value)


def _sensor_wall_time(sensor_ns, received, exposure_us, duration_us):
    """Correlate libcamera's CLOCK_BOOTTIME timestamp with the local wall clock."""
    if (sensor_ns is None or received is None or received.utcoffset() is None
            or not hasattr(time, 'CLOCK_BOOTTIME')):
        return None
    try:
        before = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        real_ns = time.time_ns()
        after = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    except OSError:
        return None
    maximum_age = max(10, 2 * max(exposure_us or 0, duration_us or 0) / 1_000_000)
    if (after - before > 10_000_000 or abs(real_ns / 1e9 - received.timestamp()) > 10
            or not 0 <= after - sensor_ns <= maximum_age * 1e9):
        return None
    sensor_wall_ns = real_ns + sensor_ns - (before + after) // 2
    return datetime.fromtimestamp(sensor_wall_ns / 1e9, timezone.utc).astimezone()


def capture_metadata(*, software, acquired_at, camera=None, actual=None, session_id=None,
                     number=None, cycle=None, capture_time_basis='frame_received',
                     white_balance_mode=None):
    """Select approved scientific values from the same request as the saved pixels.

    A time correlated to a valid libcamera sensor timestamp is an estimate on
    the wall clock. The exact sensor nanoseconds are still recorded unchanged.
    """
    when = datetime.fromisoformat(acquired_at) if isinstance(acquired_at, str) else acquired_at
    actual = actual or {}
    identity = public_camera_identity(camera)
    exposure_us = _number(actual.get('ExposureTime'), 1, 0xFFFFFFFF)
    sensor_ns = _integer(actual.get('SensorTimestamp'), 1, (1 << 63) - 1)
    frame_duration_us = _integer(actual.get('FrameDuration'), 1, 0xFFFFFFFF)
    if capture_time_basis == 'frame_received':
        sensor_time = _sensor_wall_time(sensor_ns, when, exposure_us, frame_duration_us)
        if sensor_time is not None:
            when, capture_time_basis = sensor_time, 'sensor_timestamp_clock_correlation'
    iso = _integer(actual.get('SensorSensitivity'), 1, 65535)
    white_balance = actual.get('AwbEnable')
    if not isinstance(white_balance, bool):
        white_balance = {'auto': True, 'manual': False}.get(white_balance_mode)
    gains = actual.get('ColourGains')
    red, blue = gains if isinstance(gains, (tuple, list)) and len(gains) == 2 else (None, None)
    extra = (
        ('SensorModel', identity.get('sensor_model')),
        ('SensorTimestampNs', sensor_ns),
        ('FrameDurationUs', frame_duration_us),
        ('AnalogueGain', _number(actual.get('AnalogueGain'))),
        ('DigitalGain', _number(actual.get('DigitalGain'))),
        ('ColourGainRed', _number(red)),
        ('ColourGainBlue', _number(blue)),
        ('ColourTemperatureK', _number(actual.get('ColourTemperature'))),
        ('AfMode', _integer(actual.get('AfMode'), 0, 3)),
        ('AfState', _integer(actual.get('AfState'), 0, 3)),
        ('FocusFigureOfMerit', _number(actual.get('FocusFoM'))),
        ('LensPositionDioptres', _number(actual.get('LensPosition'))),
        ('ExposureTimeMode', _integer(actual.get('ExposureTimeMode'), 0, 1)),
        ('CaptureTimeBasis', capture_time_basis if when is not None else None),
        ('SessionId', session_id if isinstance(session_id, str) and SESSION_ID.fullmatch(session_id) else None),
        ('ImageNumber', _integer(number)),
        ('CycleNumber', _integer(cycle)),
    )
    return CaptureMetadata(software, when, capture_time_basis if when is not None else None, identity.get('manufacturer'),
                           identity.get('model'), exposure_us, iso,
                           None if white_balance is None else int(not white_balance),
                           tuple((key, str(value)) for key, value in extra if value is not None))


def image_exif(size, mode, fmt, metadata, artist, copyright):
    """IFD0 and ExifIFD tags. Unicode attribution is kept losslessly in XMP."""
    exif = Image.Exif()
    if artist and artist.isascii():
        exif[315] = artist  # Artist
    if copyright and copyright.isascii():
        exif[33432] = copyright  # Copyright
    if metadata is None:
        return exif
    if fmt == 'jpg':
        exif[531] = 1  # YCbCrPositioning: centered
    if metadata.make:
        exif[271] = metadata.make
    if metadata.model:
        exif[272] = metadata.model
    exif[305] = metadata.software
    width, height = size
    when = metadata.acquired_at
    camera_ifd = {
        36864: b'0232',  # ExifVersion
        40961: 65535,  # ColorSpace: uncalibrated
        40962: width,  # PixelXDimension
        40963: height,  # PixelYDimension
    }
    if fmt == 'jpg':
        # Pillow infers TIFF UNDEFINED from this mutable byte sequence.
        components = (1, 0, 0, 0) if mode == 'L' else (1, 2, 3, 0)
        camera_ifd[37121] = [bytearray(components)]  # ComponentsConfiguration
    if when is not None:
        camera_ifd[36867] = when.strftime('%Y:%m:%d %H:%M:%S')  # DateTimeOriginal
        camera_ifd[37521] = f'{when.microsecond:06d}'  # SubSecTimeOriginal
        if when.utcoffset() is not None:
            offset = when.strftime('%z')
            camera_ifd[36881] = f'{offset[:3]}:{offset[3:5]}'  # OffsetTimeOriginal
    if metadata.exposure_us is not None:
        seconds = (Fraction(metadata.exposure_us) / 1_000_000).limit_denominator(1_000_000)
        if seconds.numerator <= 0xFFFFFFFF:
            camera_ifd[33434] = TiffImagePlugin.IFDRational(seconds.numerator, seconds.denominator)
    if metadata.iso is not None:
        camera_ifd[34855] = metadata.iso
    if metadata.white_balance is not None:
        camera_ifd[41987] = metadata.white_balance
    exif[34665] = camera_ifd  # ExifIFD pointer
    return exif


def image_xmp(metadata, artist, copyright):
    if metadata is None and not artist and not copyright:
        return b''
    elements = [] if metadata is None else [
        f'<spi:{name}>{escape(value)}</spi:{name}>' for name, value in metadata.scientific
    ]
    if artist:
        elements.append(f'<dc:creator><rdf:Seq><rdf:li>{escape(artist)}</rdf:li></rdf:Seq></dc:creator>')
    if copyright:
        elements.append('<dc:rights><rdf:Alt><rdf:li xml:lang="x-default">'
                        f'{escape(copyright)}</rdf:li></rdf:Alt></dc:rights>')
    return ('<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" '
            f'xmlns:spi="{XMP_NAMESPACE}">{"".join(elements)}</rdf:Description>'
            '</rdf:RDF></x:xmpmeta><?xpacket end="w"?>').encode('utf-8')
