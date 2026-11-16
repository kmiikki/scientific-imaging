from dataclasses import replace
import struct
import pytest
from vrecorder.storage_protocol import StreamContract, EncodedPacket, UnsupportedStorageProfile, INFO, FRAME, WITNESS_RECORD


def test_exp32_schema_sizes_and_explicit_little_endian():
    assert (INFO.size, FRAME.size, WITNESS_RECORD.size) == (88, 48, 56)
    c = StreamContract(64, 48, bytes(190), origin=10**12)
    assert StreamContract.from_wire(c.wire()) == c
    assert c.wire()[:8] == struct.pack('<II', 0x33505845, 3)


def test_contract_rejects_v2_truncation_and_header_overflow():
    with pytest.raises(UnsupportedStorageProfile): StreamContract.from_wire(bytes(80))
    with pytest.raises(UnsupportedStorageProfile): StreamContract.from_wire(bytes(88))
    with pytest.raises(UnsupportedStorageProfile): StreamContract(2**32, 48, bytes(190)).wire()
    with pytest.raises(UnsupportedStorageProfile): StreamContract(64, 48, bytes(60001)).wire()


def test_exact_original_origin_duplicate_duration_and_64bit_index():
    c = StreamContract(64, 48, bytes(190), origin=2**63-100)
    p = EncodedPacket(0, c.origin, c.origin, 1, b'valid-size')
    assert p.validate(c, 0) == 0
    assert replace(p, index=1, duration=0, duration_semantics=0).validate(c, 1, 0) == 0
    assert FRAME.unpack(replace(p, index=2**32+1).header())[0] == 2**32+1
    with pytest.raises(UnsupportedStorageProfile): replace(p, index=2**32+1).validate(c, 1)


@pytest.mark.parametrize('change', [dict(dts=-1), dict(pts=1), dict(duration=0, duration_semantics=1),
    dict(duration=-1), dict(metadata_version=1), dict(side_data=((1,b'x'),)), dict(flags=2), dict(duration=10**9), dict(pts=2**63), dict(payload=b'')])
def test_invalid_packets_fail_explicitly(change):
    c = StreamContract(64, 48, bytes(190))
    with pytest.raises(UnsupportedStorageProfile): replace(EncodedPacket(0,0,0,5000,b'x'), **change).validate(c,0)


def test_nonexact_and_backward_pts_not_repaired():
    c = StreamContract(64,48,bytes(190),tb_den=3)
    with pytest.raises(UnsupportedStorageProfile, match='EXACT_TIMEBASE'):
        EncodedPacket(1,1,1,0,b'x',duration_semantics=0).validate(c,1,0)
    c = replace(c,tb_den=1000000)
    with pytest.raises(UnsupportedStorageProfile, match='BACKWARD'):
        EncodedPacket(1,1,1,0,b'x',duration_semantics=0).validate(c,1,2)
