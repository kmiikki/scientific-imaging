"""Measured LE startup and exact source-frame alignment (camera-free)."""
from fractions import Fraction
import json
import io
from pathlib import Path
import time
from unittest.mock import patch

import pytest
from vrecorder import le, le_startup as startup


def feed(window, intervals, start=0):
    pts=Fraction(start); accepted=[]
    for delta in intervals:
        pts += Fraction(str(delta))
        if window.add(pts,float(pts)):
            accepted.append(float(pts))
    return accepted


def test_large_first_gap_needs_new_measured_window():
    window=startup.Stability(200)
    assert not feed(window,[0,1.428]+[.005]*399)
    assert window.resets==1
    assert window.add(Fraction('3.428'),3.428)


def test_quantized_four_eight_ms_and_half_window_rates():
    window=startup.Stability(200)
    accepted=feed(window,[0]+[.004,.004,.004,.008]*110)
    assert accepted and accepted[0]>=2
    assert window.evidence['source_fps']==pytest.approx(200,rel=.01)
    assert window.evidence['maximum_source_gap_s']==.008


def test_ramp_waits_for_actual_stable_delivery():
    window=startup.Stability(200)
    assert not feed(window,[0]+[.01]*250)
    accepted=feed(window,[.005]*500,start=2.5)
    assert accepted and accepted[0]>4


@pytest.mark.parametrize('intervals', [[.01]*1500, [.005]*100+[.2]+[.005]*100+[.2]])
def test_slow_or_gapped_stream_never_ready(intervals):
    assert not feed(startup.Stability(200),[0]+intervals)


@pytest.mark.parametrize('bad',[0,-.005])
def test_duplicate_or_backward_resets_preparation_only(bad):
    w=startup.Stability(200)
    feed(w,[0]+[.005]*300)
    assert not w.add(Fraction('1.5')+Fraction(str(bad)),1.505)
    assert w.resets==1 and len(w.window)==1


def test_fast_replay_cannot_masquerade_as_capture_cadence():
    w=startup.Stability(200)
    for n in range(800):
        assert w.add(Fraction(n,200),n/2000) is None


def test_observation_backlog_overflow_is_fatal(tmp_path):
    path=tmp_path/'packets';path.write_bytes(b'x'*(startup.MAX_BACKLOG+1))
    with pytest.raises(OverflowError,match='backlog'):
        startup.Observations(path).read()


def test_readiness_memory_overflow_is_fatal():
    w=startup.Stability(200);w.capacity=2
    with pytest.raises(OverflowError):feed(w,[0,.005,.005])


def test_framecrc_partial_row_key_flags(tmp_path):
    p=tmp_path/'packets';p.write_text('#tb 0: 1/1000000\n0,0,0,5000,100,0x1234\n0,4000')
    obs=startup.Observations(p)
    assert obs.read()[0]['key']
    with p.open('a') as f:f.write(',4000,5000,100,0x4567, F=0x0\n')
    row=obs.read()[0]
    assert row['index']==1 and row['pts']==4000 and not row['key']


def make(tmp_path, **kw):
    return le.Recorder({},le.Mode(64,48,'NV12',10),tmp_path,
                       source_args=['-re','-f','lavfi','-i','testsrc2=size=64x48:rate=10,format=nv12'],
                       **kw)


def run(r, duration='.6'):
    r.start('clip',duration)
    deadline=time.monotonic()+12
    while r.state in ('STARTING','RECORDING'):
        assert time.monotonic()<deadline
        r.poll();time.sleep(.02)
    return r.result


@pytest.mark.parametrize('preview',[False,True])
def test_single_owner_gate_keyframe_duration_and_source_alignment(tmp_path,preview):
    r=make(tmp_path,preview=preview,headless=True,preview_width=64,preview_fps=5)
    with patch.object(le,'spawn',wraps=le.spawn) as spawn:
        try:
            result=run(r)
        finally:r.close()
    assert spawn.call_count==1  # idle preview has its separate, post-cycle API
    assert result['packet_count']==6
    begin=result['startup']['first_packet_index']
    assert begin>=20 and result['startup']['excluded_preparation_packets']==begin
    rows=[json.loads(s) for s in (tmp_path/'clip.timestamps.jsonl').read_text().splitlines()]
    assert [row['acquisition_packet_index'] for row in rows]==list(range(begin,begin+6))
    for index,row in enumerate(rows):
        assert Fraction(row['source_pts'])*Fraction(row['source_time_base'])==Fraction(begin+index,10)
        assert Fraction(row['relative_container_pts_s'])==Fraction(index,10)
    assert rows[0]['container_pts_s']=='0'
    assert result['alignment']['first_source_time_s']==str(Fraction(begin,10))
    assert result['alignment']['utc_uncertainty_bound_ns'] is None
    assert result['integrity']['payload_comparison']['payload_sha256_identical']
    assert not result['integrity']['decode']['diagnostic_lines']
    assert not result['integrity']['verification_coverage']['native_crc']
    assert '-start_at_zero' not in result['command'] and '-t' not in result['command']
    assert result['command'].count('-i')==1


def test_timeout_does_not_publish(tmp_path):
    r=make(tmp_path,startup_timeout=.3)
    try:
        with pytest.raises(TimeoutError,match='preparation timeout'):run(r)
        assert r.process.poll() is not None
        assert not (tmp_path/'clip.json').exists()
    finally:r.close()


def test_stop_during_preparation_is_cancellation(tmp_path):
    r=make(tmp_path)
    try:
        r.start('clip',1)
        r.stop()
        assert r.result['status']=='cancelled_before_recording'
        assert not (tmp_path/'clip.mkv').exists() and not (tmp_path/'clip.json').exists()
        assert r.process.poll()==0 and all(not t.is_alive() for t in r.readers)
    finally:r.close()


def test_clock_bracket_and_windows_no_linux_domain_assumption():
    with patch.object(startup.time,'monotonic_ns',side_effect=[100,140]),patch.object(startup.time,'time_ns',return_value=1000):
        assert startup.clock_sample()==dict(monotonic_ns=120,realtime_ns=1000,bracket_ns=40)
    windows=startup.source_time_contract('dshow',False)
    assert windows['clock_domain']=='DirectShow sample/graph clock'
    assert windows['sensor_exposure_start'] is False


def test_original_source_precision_and_clock_jump_preserved(tmp_path):
    pre=tmp_path/'source';obs=tmp_path/'observed';packets=tmp_path/'packets';out=tmp_path/'out'
    pre.write_text('0 10000001 1/10000000 1000000 1/1000000\n1 10050001 1/10000000 1005000 1/1000000\n')
    rows=[]
    for n in range(2):
        rows.append(dict(index=n,pts=1000000+5000*n,time_base='1/1000000',size=10,
                         clock=dict(monotonic_ns=1_100_000_000+5_000_000*n,
                                    realtime_ns=2_100_000_000+15_000_000*n,bracket_ns=100)))
    obs.write_text(''.join(json.dumps(r)+'\n' for r in rows))
    packets.write_text('pts_time=0.000000|size=10|flags=K__\npts_time=0.005000|size=10\n')
    result=startup.write_provenance(pre,obs,packets,out,0,2,'dshow',False)
    assert result['first_source_time_s']=='10000001/10000000'
    assert result['host_clock_jump_detected']
    assert not result['monotonic_compatible_observed']
    assert json.loads(out.read_text().splitlines()[0])['source_pts']==10000001


def test_second_start_while_preparing_is_rejected(tmp_path):
    r=make(tmp_path)
    try:
        r.start('clip')
        pid=r.process.pid
        with pytest.raises(RuntimeError,match='not ready'):r.start('second')
        assert r.process.pid==pid
    finally:r.close()
    assert not (tmp_path/'clip.json').exists()


def test_ctrl_c_before_gate_releases_without_success_message(tmp_path,capsys):
    from vrecorder import le_cli
    r=make(tmp_path);r.config_provenance={}
    with patch.object(le_cli,'prepare',return_value=(r,1,True)),patch.object(r,'poll',side_effect=KeyboardInterrupt), patch.object(le_cli.sys,'stdin',io.StringIO('')):
        assert le_cli.main([])==0
    assert r.result['status']=='cancelled_before_recording'
    assert not (tmp_path/'record0001.json').exists() and r.process.poll()==0
    assert 'Video published successfully' not in capsys.readouterr().out


@pytest.mark.parametrize('backend,synthetic',[('dshow',False),('v4l2',True)])
def test_linux_clock_parameters_never_consulted_for_other_domains(backend,synthetic):
    with patch.object(startup.Path,'read_text',side_effect=AssertionError('unexpected sysfs access')):
        assert not startup.driver_clock_contract({},backend,synthetic)['host_monotonic']


@pytest.mark.parametrize('clock,hardware,known', [('CLOCK_MONOTONIC','0',True),('CLOCK_REALTIME','0',False),('CLOCK_MONOTONIC','1',False)])
def test_driver_clock_requires_both_explicit_parameters(clock,hardware,known):
    def resolve(path,**kw):return Path('/mock/uvcvideo') if path.name=='driver' else path
    def read(path,**kw):return {'clock':clock,'hwtimestamps':hardware,'boot_id':'boot-fixture'}[path.name]
    with patch.object(startup.Path,'resolve',resolve),patch.object(startup.Path,'read_text',read):
        contract=startup.driver_clock_contract({'device':'/dev/video7'},'v4l2',False)
    assert contract['host_monotonic'] is known


def test_low_fps_window_extends_to_enough_samples():
    w=startup.Stability(5)
    assert not feed(w,[0]+[.2]*14)
    assert w.add(Fraction(3),3)
    assert w.criteria['window_s']==3 and w.evidence['frames']==16


def test_preparation_backward_and_duplicate_do_not_poison_later_clip(tmp_path):
    r=make(tmp_path)
    r.source_args[-1] += ",setpts='if(eq(N,2),0,if(eq(N,3),0,PTS))'"
    try:
        result=run(r)
        assert result['startup']['readiness']['timestamp_resets'] >= 2
        assert result['packet_count']==6
        assert result['alignment']['source_backward_intervals']==0
        assert result['alignment']['source_duplicate_intervals']==0
        assert not result['integrity']['decode']['diagnostic_lines']
    finally:r.close()
