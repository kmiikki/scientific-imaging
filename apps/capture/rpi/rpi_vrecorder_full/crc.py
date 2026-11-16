"""Python equivalent of native/ffv1_crc.c for FFV1 v3/ec=1 on ARM64.

PyAV only demuxes packets. Footer CRCs are checked independently of pixel decode,
using stdlib CRC32 and bit-order conversion (no compiler or new dependency).
"""
import binascii
import json
import sys

REVERSE = bytes(int(f'{i:08b}'[::-1], 2) for i in range(256))


def crc32(data):
    value = binascii.crc32(data.translate(REVERSE), 0xffffffff) ^ 0xffffffff
    return int.from_bytes(value.to_bytes(4, 'little').translate(REVERSE), 'big')


def inspect_packet(data):
    end, slices, bad, broken = len(data), 0, [], 0
    while end:
        if end < 8:
            broken += 1
            break
        size = int.from_bytes(data[end-8:end-5], 'big') + 8
        if size > end:
            broken += 1
            break
        value = crc32(data[end-size:end])
        if value:
            bad.append(value)
        slices += 1
        end -= size
    return slices, bad, broken


def scan(path):
    import av
    result = dict(assumption='FFV1 v3 ec=1', header_crc=0, bad_frames=[], bad_slices=[],
                  bad_frame_count=0, slice_details_truncated=False, packets=0,
                  slices=0, bad_count=0, broken_chains=0, read_error=0)
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        if stream.codec_context.name != 'ffv1' or not stream.codec_context.extradata:
            raise ValueError('FFV1 v3 configuration record required')
        result['header_crc'] = crc32(stream.codec_context.extradata)
        for packet in container.demux(stream):
            if not packet.size:
                continue
            if packet.size > 64 * 1024**2:
                raise ValueError('CRC packet exceeds safety limit')
            n, bad, broken = inspect_packet(bytes(packet))
            index = result['packets']
            result['packets'] += 1
            result['slices'] += n
            result['broken_chains'] += broken
            result['bad_count'] += len(bad)
            if bad:
                result['bad_frames'].append(dict(packet=index, pts=packet.pts, bad_slices=len(bad)))
            for value in bad:
                if len(result['bad_slices']) < 20:
                    result['bad_slices'].append(dict(packet=index, pts=packet.pts, crc=value))
    result['bad_frame_count'] = len(result['bad_frames'])
    result['slice_details_truncated'] = result['bad_count'] > 20
    return result


if __name__ == '__main__':
    try:
        if len(sys.argv) != 3 or sys.argv[1] != '--assume-v3-ec1':
            raise ValueError('usage: crc.py --assume-v3-ec1 FILE')
        report = scan(sys.argv[2])
        print(json.dumps(report))
        raise SystemExit(int(bool(report['bad_count'] or report['broken_chains'] or report['header_crc'])))
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2)
