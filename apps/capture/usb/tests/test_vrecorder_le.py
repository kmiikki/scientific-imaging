"""Camera-free Windows LE M1 contract and actual FFmpeg publication tests."""
from fractions import Fraction
import json
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from vrecorder import le, le_cli, le_process


@pytest.fixture
def mode():
    return le.Mode(64, 48, 'NV12', Fraction(10))


def synthetic(tmp_path, mode, **kwargs):
    return le.Recorder({'instance_id': 'synthetic-not-a-camera', 'alternative_name': None}, mode, tmp_path,
                       source_args=['-re','-f', 'lavfi', '-i', 'testsrc2=size=64x48:rate=10,format=nv12'], **kwargs)


def complete(recorder, seconds='0.6'):
    recorder.start('record0001', seconds)
    deadline = time.monotonic() + 10
    while recorder.state in ('STARTING', 'RECORDING'):
        assert time.monotonic() < deadline
        recorder.poll()
        time.sleep(.02)
    return recorder.result


@pytest.mark.parametrize('fmt,flag,value', [('MJPG', '-vcodec', 'mjpeg'), ('H264', '-vcodec', 'h264'),
                                          ('YUYV', '-pixel_format', 'yuyv422'), ('UYVY', '-pixel_format', 'uyvy422'),
                                          ('NV12', '-pixel_format', 'nv12')])
def test_directshow_command(fmt, flag, value, tmp_path):
    mode = le.Mode(640, 480, fmt, '30000/1001')
    argv = le.recording_command('ffmpeg.exe', le.directshow_input('@device_pnp_\\usb#vid_1234', mode), tmp_path/'private.mkv')
    assert argv[argv.index(flag) + 1] == value
    assert argv[argv.index('-i') + 1] == 'video=@device_pnp_\\usb#vid_1234'
    assert argv[argv.index('-framerate') + 1] == '30000/1001'
    assert argv[argv.index('-c:v') + 1] == 'ffv1'
    assert argv[argv.index('-level') + 1] == '3'
    assert argv[argv.index('-slicecrc') + 1] == '1'
    assert argv[argv.index('-fps_mode') + 1] == 'passthrough'
    assert not any(x in argv for x in ('-r', '-vf', 'fps', 'cfr', 'setpts', 'v4l2'))


@pytest.mark.parametrize('moniker', ['Camera friendly', '0', '', '@device_pnp_bad\n', None])
def test_no_friendly_or_index_fallback(moniker, mode):
    with pytest.raises(ValueError):
        le.directshow_input(moniker, mode)


def test_discrete_modes_not_interpolated():
    modes = [{'width': 64, 'height': 48, 'pixel_format': 'MJPG', 'fps': [5, 30]}]
    with pytest.raises(ValueError):
        le.select_advertised_mode(modes, 64, 48, 'MJPG', 10)
    assert le.select_advertised_mode(modes, 64, 48, 'MJPG', 30).fps == 30


@pytest.mark.parametrize('value', [True, 0, '-1', 'nan', 'inf'])
def test_bad_fps(value):
    with pytest.raises(ValueError):
        le.Mode(64, 48, 'MJPG', value)


@pytest.mark.parametrize('value', [True, 0, '-1', 'nan', 'inf', 'not-a-duration'])
def test_bad_duration(mode, value):
    with pytest.raises(ValueError):
        le.recording_command('ffmpeg', [], 'out.mkv', value)


def test_manual_exposure_units_and_frame_period():
    mode = le.Mode(1280, 720, 'MJPG', 200)
    le.validate_exposure('5.0', mode)
    le.validate_exposure(None, mode)
    with pytest.raises(ValueError, match='frame period'):
        le.validate_exposure('5.001', mode)
    with pytest.raises(ValueError):
        le.validate_exposure(True, mode)


class FakeProcess:
    def __init__(self, waits):
        self.stdin = Mock()
        self.wait = Mock(side_effect=waits)
        self.terminate, self.kill = Mock(), Mock()
        self.poll = Mock(return_value=None)


def test_shutdown_graceful():
    process = FakeProcess([0])
    assert not le_process.shutdown(process, graceful=2)
    process.stdin.write.assert_called_once_with(b'q\n')
    process.wait.assert_called_once_with(timeout=2)
    process.terminate.assert_not_called()


def test_shutdown_forced_is_not_success():
    process = FakeProcess([subprocess.TimeoutExpired('ffmpeg', 2), subprocess.TimeoutExpired('ffmpeg', 3), 0])
    assert le_process.shutdown(process, graceful=2)
    process.terminate.assert_called_once()
    process.kill.assert_called_once()
    assert process.wait.call_count == 3


def test_windows_spawn_flags_and_job():
    process = Mock()
    with patch.object(le_process, 'os', SimpleNamespace(name='nt')), \
         patch.object(le_process.subprocess, 'CREATE_NEW_PROCESS_GROUP', 512, create=True), \
         patch.object(le_process.subprocess, 'Popen', return_value=process) as popen, \
         patch.object(le_process, 'WindowsJob') as job:
        assert le_process.spawn(['ffmpeg.exe'])[0] is process
        assert popen.call_args.kwargs['shell'] is False
        assert popen.call_args.kwargs['creationflags'] == 512
        assert not set(popen.call_args.kwargs) & {'pass_fds', 'start_new_session', 'preexec_fn'}
        job.assert_called_once_with(process)


def test_job_assignment_failure_reaps_child():
    process = Mock()
    with patch.object(le_process, 'os', SimpleNamespace(name='nt')), \
         patch.object(le_process.subprocess, 'CREATE_NEW_PROCESS_GROUP', 512, create=True), \
         patch.object(le_process.subprocess, 'Popen', return_value=process), \
         patch.object(le_process, 'WindowsJob', side_effect=OSError('job failed')):
        with pytest.raises(OSError):
            le_process.spawn(['ffmpeg.exe'])
    process.kill.assert_called_once()
    process.wait.assert_called_once_with(timeout=3)


def fake_packet_probe(rows, expected=4, tmp_path=None):
    def run(argv, **kwargs):
        kwargs['stdout'].write(rows.encode())
        return SimpleNamespace(returncode=0)
    with patch.object(le.subprocess, 'run', side_effect=run):
        return le.write_pts(tmp_path/'v.mkv', tmp_path/'v.pts', expected, 'ffprobe')


def test_packet_pts_duplicate_and_gap_preserved(tmp_path):
    timing = fake_packet_probe('5.000\n5.010\n5.010\n5.110\n', tmp_path=tmp_path)
    assert (tmp_path/'v.pts').read_text().splitlines()[1:] == ['0.000000', '10.000000', '10.000000', '110.000000']
    assert timing['duplicate_pts'] == 1
    assert timing['max_interval_ms'] == 100
    assert timing['measured_fps'] == pytest.approx(3/.11)
    assert timing['exact_missing_frames'] is None


@pytest.mark.parametrize('rows', ['N/A\n', 'NaN\n', 'Infinity\n', '1\n0\n', '0\n', ''])
def test_invalid_pts_no_partial_sidecar(rows, tmp_path):
    with pytest.raises(ValueError):
        fake_packet_probe(rows, tmp_path=tmp_path)
    assert not list(tmp_path.iterdir())


def test_sidecar_no_overwrite(tmp_path):
    (tmp_path/'v.pts').write_text('existing')
    with pytest.raises(FileExistsError):
        fake_packet_probe('1\n2\n3\n4\n', tmp_path=tmp_path)
    assert (tmp_path/'v.pts').read_text() == 'existing'


def test_synthetic_duration_finalization_metadata(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    try:
        result = complete(recorder)
        assert result['status'] == 'completed_with_integrity_warnings'
        assert result['packet_count'] == result['timing']['count'] == 6
        assert result['integrity']['verification_coverage']['native_crc'] is False
        assert result['integrity']['corrupt_frame_count'] is None
        assert result['verified_source_mode']['width'] == 64
        assert result['final_video_sha256'] == le.sha256(tmp_path/'record0001.mkv')
        assert result['pts_sha256'] == le.sha256(tmp_path/'record0001.pts')
        assert result['timing']['sensor_exposure_start'] is False
        assert result['output_stream']['time_base'] == '1/1000'
        assert result['ffmpeg_returncode'] == 0
        assert not result['forced_termination']
        assert result['versions']['ffmpeg'].startswith('ffmpeg version')
        assert result['versions']['ffprobe'].startswith('ffprobe version')
        assert json.loads((tmp_path/'record0001.json').read_text())['status'] == result['status']
        assert all((tmp_path/('record0001.'+ext)).stat().st_size for ext in ('mkv','pts','json','log'))
        assert recorder.process.poll() == 0
        assert all(not reader.is_alive() for reader in recorder.readers)
    finally:
        recorder.close()


def test_manual_stop_then_second_clip(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    recorder.source_args.insert(0, '-re')
    try:
        recorder.start('record0001')
        deadline = time.monotonic() + 20
        while recorder.state != 'RECORDING':
            assert time.monotonic() < deadline
            recorder.poll()
            time.sleep(.02)
        pid = recorder.process.pid
        recorder.stop()
        assert recorder.state == 'COMPLETED_WITH_INTEGRITY_WARNINGS'
        assert recorder.result['stop_reason'] == 'user-stop'
        recorder.start('record0002', '0.3')
        assert recorder.process.pid != pid
        while recorder.state in ('STARTING','RECORDING'):
            assert time.monotonic() < deadline
            recorder.poll()
            time.sleep(.02)
        assert (tmp_path/'record0002.json').exists()
        with pytest.raises(FileExistsError):
            recorder.start('record0001')
    finally:
        recorder.close()


def test_mode_mismatch_fails_without_publication(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    recorder.source_args[-1] = 'testsrc2=size=80x48:rate=10,format=nv12'
    try:
        with pytest.raises(ValueError, match='different source'):
            complete(recorder)
        assert recorder.state == 'FAILED'
        assert not (tmp_path/'record0001.json').exists()
        assert (tmp_path/'.record0001.pending/failure.json').exists()
        assert recorder.process.poll() is not None
    finally:
        recorder.close()


def test_ffmpeg_failure_not_published(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    recorder.source_args = ['-f', 'lavfi', '-i', 'no_such_filter']
    try:
        with pytest.raises(RuntimeError):
            complete(recorder)
        assert recorder.state == 'FAILED'
        assert not (tmp_path/'record0001.json').exists()
        assert recorder.process.returncode != 0
    finally:
        recorder.close()


def test_metadata_publication_failure_is_hard(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    actual = le.atomic_bytes
    def publish(path, data, **kw):
        if path.name == 'record0001.json':
            raise OSError('publication unavailable')
        return actual(path, data, **kw)
    with patch.object(le, 'atomic_bytes', side_effect=publish):
        try:
            with pytest.raises(OSError):
                complete(recorder)
            assert recorder.state == 'FAILED'
            assert not (tmp_path/'record0001.json').exists()
            assert (tmp_path/'.record0001.pending/recording.mkv').exists()
        finally:
            recorder.close()


def test_unusable_probe_is_hard(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    with patch.object(le, 'probe_stream', side_effect=ValueError('unusable container')):
        try:
            with pytest.raises(ValueError, match='unusable'):
                complete(recorder)
            assert recorder.state == 'FAILED'
            assert not (tmp_path/'record0001.mkv').exists()
        finally:
            recorder.close()


def test_decode_corruption_diagnostics_do_not_veto(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    with patch.object(le, 'decode_diagnostics', return_value={'diagnostic_lines': 20, 'corruption_diagnostic_detected': True,
                                                            'corrupt_frame_count': None}):
        try:
            result = complete(recorder)
            assert result['status'] == 'completed_with_integrity_warnings'
            assert (tmp_path/'record0001.mkv').exists()
            assert any('decoder reported' in warning for warning in result['integrity']['warnings'])
        finally:
            recorder.close()


def test_cli_has_no_program_or_preview_view_runtime(tmp_path):
    args = le_cli.arguments(['--width','640','--height','480','--fps','30'])
    assert not any(k in vars(args) for k in ('program', 'roi', 'motion'))
    recorder = le.Recorder({}, le.Mode(64,48,'NV12',10), tmp_path, config_cwd=tmp_path)
    for text in ('program start','preview view roi','recording roi','trigger motion'):
        with pytest.raises(ValueError):
            le_cli.command(recorder, text, None, 0)
    assert recorder.process is None and recorder.state == 'IDLE'


def test_cli_linux_is_explicitly_rejected():
    with patch.object(le_cli, 'os', SimpleNamespace(name='posix')):
        assert le_cli.main([]) == 1


@pytest.mark.usefixtures('finalization_ready_fixture')
def test_actual_nonuniform_packet_timing_survives_remux(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    recorder.source_args[-1] += ",setpts='if(gte(N,15),PTS+0.2/TB,PTS)'"
    try:
        result = complete(recorder, '0.8')
        rows = (tmp_path/'record0001.pts').read_text().splitlines()[1:]
        assert rows == ['0.000000','100.000000','200.000000','500.000000','600.000000','700.000000']
        assert result['timing']['max_interval_ms'] == 300
        assert result['timing']['measured_fps'] == pytest.approx(5/.7)
        assert result['integrity']['payload_comparison']['relative_pts_identical']
        assert result['integrity']['payload_comparison']['payload_sha256_identical']
        assert result['timing']['exact_missing_frames'] is None
    finally:
        recorder.close()


def test_remux_failure_retains_live_and_no_final_artifacts(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    with patch.object(le, 'remux', side_effect=subprocess.CalledProcessError(1, ['ffmpeg'])):
        try:
            with pytest.raises(subprocess.CalledProcessError):
                complete(recorder)
            assert recorder.state == 'FAILED'
            assert (tmp_path/'.record0001.pending/recording.mkv').exists()
            assert not (tmp_path/'record0001.mkv').exists()
        finally:
            recorder.close()


def test_missing_mandatory_pts_is_hard(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    with patch.object(le, 'write_pts', side_effect=ValueError('missing recorded packet PTS')):
        try:
            with pytest.raises(ValueError, match='missing'):
                complete(recorder)
            assert recorder.state == 'FAILED'
            assert not (tmp_path/'record0001.json').exists()
        finally:
            recorder.close()


def test_generated_identity_no_overwrite_race(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    original = le.write_pts
    def race(*args, **kwargs):
        timing = original(*args, **kwargs)
        (tmp_path/'record0001.pts').write_text('independent existing artifact')
        return timing
    with patch.object(le, 'write_pts', side_effect=race):
        try:
            with pytest.raises(FileExistsError):
                complete(recorder)
            assert not (tmp_path/'record0001.mkv').exists()  # rolled back our link
            assert (tmp_path/'record0001.pts').read_text() == 'independent existing artifact'
            assert not (tmp_path/'record0001.json').exists()
        finally:
            recorder.close()


def test_popen_is_not_start_success(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    # Pure status assertion; no physical source or fabricated successful start.
    recorder.state, recorder.frames, recorder.observed = 'STARTING', 0, None
    assert recorder.status()['state'] == 'STARTING'
    assert recorder.status()['reported_frames'] == 0


def test_failed_recording_cannot_restart_same_controller(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    recorder.state = 'FAILED'
    with pytest.raises(RuntimeError):
        recorder.start('record0001')


def test_unicode_output_directory(mode, tmp_path):
    recorder = synthetic(tmp_path/'tutkimus ääö', mode)
    try:
        result = complete(recorder)
        assert Path(result['artifacts']['mkv']).exists()
        assert Path(result['artifacts']['json']).exists()
    finally:
        recorder.close()


def test_automatic_duration_ignores_stdin_eof(mode, tmp_path):
    import io
    recorder = synthetic(tmp_path, mode)
    recorder.config_provenance = {'files': []}
    with patch.object(le_cli, 'prepare', return_value=(recorder, '0.4', True)), \
         patch.object(le_cli.sys, 'stdin', io.StringIO('')):
        assert le_cli.main([]) == 0
    assert recorder.result['stop_reason'] == 'duration'
    assert recorder.result['packet_count'] == 4


def test_cli_graceful_interrupt_finalizes_active_clip(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    recorder.config_provenance = {'files': []}
    recorder.source_args.insert(0, '-re')
    original = recorder.poll
    original_thread = le.threading.Thread
    def thread_factory(*args, **kwargs):
        if kwargs.get('target').__name__ == 'read_commands':
            return Mock()
        return original_thread(*args, **kwargs)
    def interrupt():
        outcome = original()
        if recorder.state == 'RECORDING':
            raise KeyboardInterrupt
        return outcome
    with patch.object(le_cli, 'prepare', return_value=(recorder, None, True)), \
         patch.object(recorder, 'poll', side_effect=interrupt), \
         patch.object(le_cli.threading, 'Thread', side_effect=thread_factory):
        assert le_cli.main([]) == 0
    assert recorder.result['status'] == 'completed_with_integrity_warnings'
    assert recorder.result['stop_reason'] == 'session-close'
    assert recorder.process.poll() == 0


def test_prepare_windows_uses_exact_moniker(tmp_path):
    camera = {'key':'1234:5678','instance_id':r'USB\VID_1234&PID_5678\serial', 'name':'Duplicate friendly', 'serial':None}
    settings = {'resolution':{'width':64,'height':48}, 'stream':{'fourcc':'NV12','fps':10},
                'exposure':{'auto':True},'white_balance':{'auto':True}}
    with patch.object(le_cli, 'os', SimpleNamespace(name='nt')), \
         patch.object(le_cli.shutil, 'which', side_effect=lambda x: '/tools/'+x), \
         patch.object(le_cli, 'camera_tree', return_value=({'selector':{'instance_id':camera['instance_id']}},[],{})), \
         patch.object(le_cli.video_config, 'load', return_value=({},[],{})), \
         patch.object(le_cli, 'load_settings', return_value=(settings,[])), \
         patch.object(le_cli.camera_usb, 'discover_cameras', return_value=[camera]), \
         patch.object(le_cli.windows, '_directshow_device', return_value={'alternative_name':'@device_pnp_exact'}) as resolve, \
         patch.object(le_cli.windows, '_run', return_value=SimpleNamespace(stdout='',stderr='pixel_format=nv12 s=64x48 fps=10')) as listing:
        recorder, duration, auto = le_cli.prepare(le_cli.arguments(['--output',str(tmp_path)]))
    resolve.assert_called_once_with(camera, '/tools/ffmpeg')
    assert listing.call_args.args[0][-1] == 'video=@device_pnp_exact'
    assert recorder.camera['instance_id'] == camera['instance_id']
    assert recorder.controls['exposure']['actual'] is None
    assert recorder.process is None


def test_windows_h264_selection_not_v4l2_allowlist():
    modes = [{'width': 64,'height': 48,'pixel_format':'H264','fps':[10]}]
    settings = {'resolution':{'width':64,'height':48},'stream':{'fourcc':'H264','fps':10}}
    assert le_cli.choose_mode(modes, settings) == (64,48,'H264',10)


def test_windows_mode_selection_does_not_interpolate():
    modes = [{'width':64,'height':48,'pixel_format':'MJPG','fps':[5,30]}]
    settings = {'resolution':{'width':64,'height':48},'stream':{'fourcc':'MJPG','fps':10}}
    with pytest.raises(ValueError):
        le_cli.choose_mode(modes, settings)


def test_cli_next_name_respects_completed_and_failed_reservations(tmp_path):
    (tmp_path/'record0001.json').write_text('existing')
    (tmp_path/'.record0002.pending').mkdir()
    recorder = Mock()
    recorder.output = tmp_path
    recorder.config_provenance = {'files':[]}
    recorder.metadata = {}
    done, sequence = le_cli.command(recorder, 'start', '1', 0)
    assert not done and sequence == 3
    recorder.start.assert_called_once_with('record0003','1')


def test_startup_and_stall_timeouts_are_hard(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    recorder.metadata = {}
    recorder.private = tmp_path
    recorder.state = 'STARTING'
    recorder.reader_error = None
    recorder.frames, recorder.observed = 0, None
    recorder.begun = recorder.last_frame_at = 10
    recorder.startup_timeout = 1
    recorder.stability = le.Stability(mode.fps)
    recorder.phase = 'stabilizing'
    recorder.startup_diagnostic_count = 0
    recorder.source_diagnostics = dict(drop_messages=0, error_messages=0)
    recorder.observations = Mock(); recorder.observations.read.return_value = []
    recorder.observation_log = Mock()
    recorder.live = tmp_path/'not-created.mkv'
    recorder.gate_end = None
    recorder.last_packet_at = 10
    recorder.process = Mock()
    recorder.process.poll.return_value = None
    with patch.object(le.time, 'monotonic', return_value=12), patch.object(le, 'shutdown', return_value=True):
        with pytest.raises(TimeoutError, match='startup'):
            recorder.poll()
    assert recorder.state == 'FAILED'


def test_le_metadata_works_with_existing_playback_reader(mode, tmp_path):
    from vrecorder.playback import recording_timeline
    recorder = synthetic(tmp_path, mode)
    try:
        complete(recorder)
        timeline = recording_timeline(tmp_path/'record0001.mkv')
        assert timeline['committed_input']
        assert timeline['integrity_warning']
        assert timeline['frames'] == 6
        assert timeline['source_spatial']['recording_mode'] == 'fov'
    finally:
        recorder.close()


def test_forced_stop_never_publishes(mode, tmp_path):
    recorder = synthetic(tmp_path, mode)
    actual_shutdown = le.shutdown
    def forced(process, **kwargs):
        actual_shutdown(process, **kwargs)
        return True
    with patch.object(le, 'shutdown', side_effect=forced):
        try:
            with pytest.raises(RuntimeError, match='gracefully'):
                complete(recorder)
            assert recorder.state == 'FAILED'
            assert not (tmp_path/'record0001.json').exists()
        finally:
            recorder.close()
