"""LE encoder scoping and read-only null-output timestamp regressions."""
from decimal import Decimal
import json
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from vrecorder import le, le_linux


@pytest.mark.parametrize('backend', ['dshow', 'v4l2'])
@pytest.mark.parametrize('preview', [False, True])
def test_ffv1_auto_threads_scoped_to_recording_output(tmp_path, backend, preview):
    mode = le.Mode(1280, 720, 'MJPG', 200)
    source = (le.directshow_input('@device_pnp_fixture', mode) if backend == 'dshow'
              else le_linux.v4l2_input('/dev/v4l/by-id/fixture', mode))
    # A separate input decoder setting must survive the output encoder change.
    source = ['-threads', '1', *source]
    output = str(tmp_path/'record.mkv')
    argv = le.recording_command('ffmpeg', source, output, '10',
                                preview={'width': 640, 'height': 360, 'fps': 10} if preview else None,
                                progress_file=tmp_path/'progress.txt' if preview else None)
    input_end = argv.index('-i') + 2
    assert argv[input_end - len(source):input_end] == source
    assert argv[argv.index('-copyts'):argv.index('-copyts') + 2] == ['-copyts', '-start_at_zero']
    encoder = argv.index('-c:v')
    assert input_end < encoder < argv.index(output)
    assert argv[encoder:argv.index(output) + 1] == [
        '-c:v', 'ffv1', '-level', '3', '-coder', '1', '-context', '1',
        '-slicecrc', '1', '-threads', '0', '-fps_mode', 'passthrough',
        '-enc_time_base', '1:1000000', '-t', '10', '-f', 'matroska', output]
    assert argv[encoder - 1] == '-an'
    assert not any(option in argv[:argv.index(output)] for option in ('-r', '-pix_fmt', 'cfr', 'setpts'))
    if preview:
        remaining = argv[argv.index(output) + 1:]
        assert remaining[remaining.index('-c:v') + 1] == 'rawvideo'
        assert remaining[remaining.index('-threads') + 1] == '1'
        assert argv[argv.index('-filter_complex_threads') + 1] == '1'
    else:
        assert argv[input_end:encoder] == ['-map', '0:v:0', '-an']


def test_decode_command_scopes_time_base_to_null_output(tmp_path):
    video, log = tmp_path/'candidate.mkv', tmp_path/'decode.log'
    with patch.object(le.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as run:
        le.decode_diagnostics(video, log, 'ffmpeg', timeout=17)
    assert run.call_args.args[0] == [
        'ffmpeg', '-hide_banner', '-v', 'warning', '-threads', '1', '-i', str(video),
        '-map', '0:v:0', '-map_metadata:s:v:0', '-1', '-an', '-fps_mode', 'passthrough',
        '-enc_time_base', '1:1000000', '-f', 'null', '-']
    assert run.call_args.kwargs['timeout'] == 17
    assert run.call_args.kwargs['stdout'] == subprocess.DEVNULL


@pytest.mark.parametrize('returncode,message,corruption,hard_failure', [
    (0, '', False, False),
    (0, 'ordinary warning\n', False, False),
    (0, 'slice CRC mismatch\n', True, False),
    (1, 'error while decoding\n', True, False),
    (1, 'could not open input\n', False, True),
])
def test_decode_warning_and_failure_policy_unchanged(tmp_path, returncode, message, corruption, hard_failure):
    def run(argv, **kwargs):
        kwargs['stderr'].write(message.encode())
        return SimpleNamespace(returncode=returncode)
    with patch.object(le.subprocess, 'run', side_effect=run):
        if hard_failure:
            with pytest.raises(ValueError, match='Read-only decoder could not run successfully'):
                le.decode_diagnostics(tmp_path/'candidate.mkv', tmp_path/'decode.log', 'ffmpeg')
        else:
            result = le.decode_diagnostics(tmp_path/'candidate.mkv', tmp_path/'decode.log', 'ffmpeg')
            assert result['returncode'] == returncode
            assert result['corruption_diagnostic_detected'] is corruption
            assert result['diagnostic_lines'] == len(message.splitlines())
            assert result['corrupt_frame_count'] is None
            assert not result['frame_localization_complete']


@pytest.fixture
def ffmpeg_tools():
    ffmpeg, ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
    if not ffmpeg or not ffprobe:
        pytest.skip('Requires FFmpeg and FFprobe')
    return ffmpeg, ffprobe


@pytest.fixture
def quantized_video(tmp_path, ffmpeg_tools):
    ffmpeg, _ = ffmpeg_tools
    video = tmp_path/'4ms-packets-5ms-default-duration.mkv'
    # The nominal 200 FPS remains in DefaultDuration, while packet PTS are 4 ms
    # apart. The old null encoder rounds to 5 ms and repeats DTS values.
    subprocess.run([ffmpeg, '-hide_banner', '-v', 'error', '-n', '-f', 'lavfi',
                    '-i', 'testsrc2=size=64x48:rate=200',
                    '-vf', 'settb=1/1000,setpts=N*4', '-frames:v', '40', '-an',
                    '-c:v', 'ffv1', '-level', '3', '-coder', '1', '-context', '1',
                    '-slicecrc', '1', '-threads', '1', '-fps_mode', 'passthrough',
                    '-enc_time_base', '1:1000000', '-f', 'matroska', str(video)],
                   capture_output=True, check=True, timeout=30)
    return video


def test_actual_null_decode_avoids_dts_rounding_and_preserves_source(tmp_path, ffmpeg_tools, quantized_video):
    ffmpeg, ffprobe = ffmpeg_tools
    before = le.sha256(quantized_video)
    probe = subprocess.run([ffprobe, '-v', 'error', '-select_streams', 'v:0',
                            '-show_entries', 'stream=avg_frame_rate:packet=pts_time,duration_time',
                            '-of', 'json', str(quantized_video)],
                           capture_output=True, check=True, timeout=30)
    data = json.loads(probe.stdout)
    packets = data['packets']
    assert len(packets) == 40
    assert data['streams'][0]['avg_frame_rate'] == '200/1'
    assert {Decimal(p['duration_time']) for p in packets} == {Decimal('.005')}
    pts = [Decimal(p['pts_time']) for p in packets]
    assert {b - a for a, b in zip(pts, pts[1:])} == {Decimal('.004')}
    old = subprocess.run([ffmpeg, '-hide_banner', '-v', 'warning', '-threads', '1',
                          '-i', str(quantized_video), '-map', '0:v:0', '-an',
                          '-fps_mode', 'passthrough', '-f', 'null', '-'],
                         capture_output=True, check=True, timeout=30)
    assert b'non monotonically increasing dts' in old.stderr
    result = le.decode_diagnostics(quantized_video, tmp_path/'fixed-decode.log', ffmpeg)
    assert result['returncode'] == 0
    assert result['diagnostic_lines'] == 0
    assert not result['corruption_diagnostic_detected']
    assert le.sha256(quantized_video) == before


def test_actual_corrupt_ffv1_is_decoded_and_reported_read_only(tmp_path, ffmpeg_tools, quantized_video):
    ffmpeg, ffprobe = ffmpeg_tools
    probe = subprocess.run([ffprobe, '-v', 'error', '-select_streams', 'v:0',
                            '-show_entries', 'packet=pos,size', '-of', 'json', str(quantized_video)],
                           capture_output=True, check=True, timeout=30)
    packet = json.loads(probe.stdout)['packets'][20]
    damaged = bytearray(quantized_video.read_bytes())
    damaged[int(packet['pos']) + int(packet['size']) // 2] ^= 0x80
    video = tmp_path/'corrupt.mkv'
    video.write_bytes(damaged)
    before = le.sha256(video)
    result = le.decode_diagnostics(video, tmp_path/'corrupt-decode.log', ffmpeg)
    assert result['corruption_diagnostic_detected']
    assert result['diagnostic_lines'] > 0
    assert le.sha256(video) == before


def test_actual_invalid_video_is_reported_and_unchanged(tmp_path, ffmpeg_tools):
    ffmpeg, ffprobe = ffmpeg_tools
    video = tmp_path/'invalid.mkv'
    video.write_bytes(b'not a Matroska video\x00\xff')
    before = le.sha256(video)
    result = le.decode_diagnostics(video, tmp_path/'invalid-decode.log', ffmpeg)
    assert result['returncode'] != 0
    assert result['corruption_diagnostic_detected']
    # Existing policy reports decoder corruption as a warning; the structural
    # publication gate independently rejects an unusable container.
    with pytest.raises(subprocess.CalledProcessError):
        le.probe_stream(video, ffprobe)
    assert le.sha256(video) == before
