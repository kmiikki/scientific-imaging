"""Experimental storage v1: EXP-3.2 v3 wire and 56-byte witness contract.

This does not decode the production packet_bridge v2 ABI. Original rational
PTS/duration and origin are evidence; the MKV uses exact relative microseconds.
"""
from dataclasses import dataclass
from enum import IntEnum
import struct

MAGIC = 0x33505845
INFO = struct.Struct('<20iq')
FRAME = struct.Struct('<QqqqIIII')
WITNESS_RECORD = struct.Struct('<qqII32s')
MAX_PACKET = 32 * 1024 * 1024
MAX_EXTRADATA = 60000  # leave bounded room inside the 64 KiB header
MAX_PACKETS = 1_000_000_000
FFV1, MJPEG = 33, 7


class UnsupportedStorageProfile(ValueError):
    """The input cannot be represented by the measured storage profile."""


class DurationSemantics(IntEnum):
    UNKNOWN = 0
    EXPLICIT_ZERO = 1  # deliberately unsupported, not an alias of UNKNOWN
    POSITIVE = 2


def integer(value, low, high, label):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise UnsupportedStorageProfile('INVALID_' + label)
    return value


def microseconds(value, numerator, denominator):
    """Python integer arithmetic cannot overflow; never round a rational tick."""
    quotient, remainder = divmod(value * numerator * 1_000_000, denominator)
    if remainder:
        raise UnsupportedStorageProfile('UNSUPPORTED_EXACT_TIMEBASE')
    if not 0 <= quotient <= (2**63 - 1) // 1000:
        raise UnsupportedStorageProfile('UNSUPPORTED_TIMESTAMP_RANGE')
    return quotient


@dataclass(frozen=True)
class StreamContract:
    width: int
    height: int
    extra: bytes
    codec: int = FFV1
    pixel_format: int = 0
    color_range: int = 0
    primaries: int = 2
    transfer: int = 2
    color_space: int = 2
    chroma: int = 0
    sar_num: int = 0
    sar_den: int = 1
    tb_num: int = 1
    tb_den: int = 1_000_000
    rate_num: int = 200
    rate_den: int = 1
    profile: int = -99
    metadata_version: int = 0
    origin: int = 0

    def validate(self):
        fields = self.fields()
        for n, value in enumerate(fields[:20]):
            integer(value, -(2**31), 2**31 - 1, 'HEADER_FIELD_' + str(n))
        integer(self.origin, -(2**63) + 1, 2**63 - 1, 'ORIGIN')
        if self.codec not in (FFV1, MJPEG):
            raise UnsupportedStorageProfile('UNSUPPORTED_CODEC')
        if not 1 <= self.width <= 4096 or not 1 <= self.height <= 4096:
            raise UnsupportedStorageProfile('UNSUPPORTED_GEOMETRY')
        if self.codec == FFV1 and self.pixel_format not in (0, 4, 5):
            raise UnsupportedStorageProfile('UNSUPPORTED_PIXEL_FORMAT')
        if self.codec==MJPEG and self.pixel_format not in (12,13,14):
            raise UnsupportedStorageProfile('UNSUPPORTED_MJPEG_PIXEL_FORMAT')
        if not isinstance(self.extra, bytes) or len(self.extra) > MAX_EXTRADATA or self.codec == FFV1 and len(self.extra) < 8:
            raise UnsupportedStorageProfile('UNSUPPORTED_EXTRADATA')
        if self.metadata_version or self.tb_num <= 0 or self.tb_den <= 0 or self.rate_num <= 0 or self.rate_den <= 0:
            raise UnsupportedStorageProfile('UNSUPPORTED_STREAM_PROFILE')
        if self.sar_num < 0 or self.sar_den <= 0:
            raise UnsupportedStorageProfile('UNSUPPORTED_SAR')
        if self.color_range not in range(3) or not 0 <= self.primaries < 23 or not 0 <= self.transfer < 19 or not 0 <= self.color_space < 19 or not 0 <= self.chroma < 7:
            raise UnsupportedStorageProfile('UNSUPPORTED_COLOR_METADATA')
        nominal = 1_000_000_000 * self.rate_den // self.rate_num
        if not 0 < nominal < 2**56:
            raise UnsupportedStorageProfile('UNSUPPORTED_NOMINAL_RATE')
        return self

    def fields(self):
        return (MAGIC, 3, self.codec, self.width, self.height, self.pixel_format,
                self.color_range, self.primaries, self.transfer, self.color_space,
                self.chroma, self.sar_num, self.sar_den, self.tb_num, self.tb_den,
                self.rate_num, self.rate_den, self.profile, self.metadata_version,
                len(self.extra), self.origin)

    def wire(self):
        self.validate()
        return INFO.pack(*self.fields()) + self.extra

    @classmethod
    def from_wire(cls, data):
        if len(data) < INFO.size:
            raise UnsupportedStorageProfile('TRUNCATED_STREAM_HEADER')
        f = INFO.unpack(data[:INFO.size])
        if f[:2] != (MAGIC, 3):
            raise UnsupportedStorageProfile('PROTOCOL_MAGIC_OR_VERSION_MISMATCH')
        if not 0 <= f[19] <= MAX_EXTRADATA or len(data) != INFO.size + f[19]:
            raise UnsupportedStorageProfile('INVALID_HEADER_LENGTH')
        return cls(f[3], f[4], data[INFO.size:], f[2], *f[5:19], f[20]).validate()


@dataclass(frozen=True)
class EncodedPacket:
    index: int
    pts: int
    dts: int
    duration: int
    payload: bytes
    flags: int = 1
    duration_semantics: int = DurationSemantics.POSITIVE
    metadata_version: int = 0
    side_data: tuple = ()

    def validate(self, contract, expected_index, last_us=None):
        integer(self.index, 0, 2**64 - 1, 'PACKET_INDEX')
        for name in ('pts', 'dts', 'duration'):
            integer(getattr(self, name), -(2**63) + 1, 2**63 - 1, name.upper())
        if self.index != expected_index or self.index >= MAX_PACKETS:
            raise UnsupportedStorageProfile('PROTOCOL_BOUNDS_OR_SEQUENCE')
        if self.dts != self.pts:
            raise UnsupportedStorageProfile('UNSUPPORTED_DTS_NOT_PTS')
        if self.duration_semantics == DurationSemantics.EXPLICIT_ZERO:
            raise UnsupportedStorageProfile('UNSUPPORTED_EXPLICIT_ZERO_DURATION')
        if self.duration < 0 or (self.duration == 0 and self.duration_semantics != 0) or (self.duration > 0 and self.duration_semantics != 2):
            raise UnsupportedStorageProfile('INVALID_DURATION_SEMANTICS')
        if self.metadata_version != contract.metadata_version or self.side_data:
            raise UnsupportedStorageProfile('UNSUPPORTED_METADATA_OR_SIDE_DATA')
        if not isinstance(self.payload, bytes) or not 0 < len(self.payload) <= MAX_PACKET or self.flags not in (0, 1):
            raise UnsupportedStorageProfile('UNSUPPORTED_PAYLOAD_OR_FLAGS')
        pts = microseconds(self.pts - contract.origin, contract.tb_num, contract.tb_den)
        duration = microseconds(self.duration, contract.tb_num, contract.tb_den)
        if duration >= 10**9 or pts + duration > 2**53 - 1:
            raise UnsupportedStorageProfile('UNSUPPORTED_DURATION_RANGE')
        if last_us is not None and pts < last_us:
            raise UnsupportedStorageProfile('UNSUPPORTED_BACKWARD_PTS')
        if expected_index == 0 and (pts != 0 or not self.flags & 1):
            raise UnsupportedStorageProfile('FIRST_PACKET_MUST_BE_ORIGIN_KEYFRAME')
        return pts

    def header(self):
        return FRAME.pack(self.index, self.pts, self.dts, self.duration,
                          len(self.payload), self.flags, int(self.duration_semantics), len(self.side_data))
