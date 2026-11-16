"""V4L2 boundary plus real, camera-free LE publication and cleanup."""
from copy import deepcopy
from fractions import Fraction
import io
import json
from pathlib import Path
import signal
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from camera_shared.backends.usb import camera_usb as usb
from camera_shared.roi_common import create_roi
from vrecorder import le, le_cli, le_linux
from tools import linux_le_smoke as smoke

CAMERA = {'key':'1234:5678','name':'Fixture USB','device':'/dev/video7','serial':'fixture',
          'by_id':'/dev/v4l/by-id/fixture-video-index0'}
CAPS = {'auto_exposure':{'value':1,'menu':{1:'Manual Mode',3:'Aperture Priority Mode'}},
        'exposure_time_absolute':{'value':10,'min':1,'max':10000,'step':1},
        'white_balance_automatic':{'value':1,'min':0,'max':1},
        'gain':{'value':0,'min':0,'max':255,'step':1},
        'exposure_dynamic_framerate':{'value':0,'min':0,'max':1}}


def recorder(tmp_path, **kw):
    return le.Recorder(CAMERA,le.Mode(64,48,'NV12',10),tmp_path/'out',backend='v4l2',
                       config_cwd=tmp_path,roi_file=tmp_path/'roi.json',headless=True,**kw)


def fake_controls(monkeypatch, caps=None):
    values=deepcopy(CAPS if caps is None else caps)
    monkeypatch.setattr(usb,'get_controls',lambda camera: deepcopy(values))
    def set_value(camera,name,value):
        values[name]['value']=value
        return True
    write=Mock(side_effect=set_value);monkeypatch.setattr(usb,'set_control',write)
    return values,write


@pytest.mark.parametrize('fmt,expected',[('MJPG','mjpeg'),('H264','h264'),('YUYV','yuyv422'),('UYVY','uyvy422'),('NV12','nv12')])
def test_v4l2_builder_fractional_format_no_nominal_output_grid(fmt,expected):
    mode=le.Mode(640,480,fmt,'30000/1001')
    source=le_linux.v4l2_input('/dev/v4l/by-id/fixture-video-index0',mode)
    assert source==['-f','v4l2','-input_format',expected,'-video_size','640x480',
                    '-framerate','30000/1001','-i','/dev/v4l/by-id/fixture-video-index0']
    argv=le.recording_command('ffmpeg',source,'out.mkv')
    assert argv.count('-i')==1 and '-r' not in argv and 'cfr' not in argv
    assert argv[argv.index('-fps_mode')+1]=='passthrough'


@pytest.mark.parametrize('device',[None,'0','Camera','/dev/video0\n'])
def test_invalid_path_rejected(device):
    with pytest.raises(ValueError):le_linux.v4l2_input(device,le.Mode(64,48,'NV12',10))


def test_shared_discovery_filters_and_stable_identity(monkeypatch):
    nodes=[Path('/dev/video7'),Path('/dev/video8'),Path('/dev/video9')]
    monkeypatch.setattr(Path,'glob',lambda self,pattern:iter(nodes))
    monkeypatch.setattr(usb.shutil,'which',lambda tool:'/usr/bin/'+tool)
    def run(argv,**kw):
        if '-D' in argv:
            caps='Metadata Capture' if argv[-1].endswith('8') else 'Video Capture'
            return SimpleNamespace(returncode=0,stdout='Device Caps : 0\n  '+caps+'\n  Streaming\n',stderr='')
        if '--list-formats-ext' in argv:
            return SimpleNamespace(returncode=0,stdout=" [0]: 'MJPG' (Motion-JPEG)\n Size: Discrete 640x480\n Interval: Discrete 0.033s (29.970 fps)\n",stderr='')
        return SimpleNamespace(returncode=0,stdout='ID_VENDOR_ID=1234\nID_MODEL_ID=5678\nID_SERIAL_SHORT=fixture\nID_V4L_PRODUCT=Fixture_USB\n',stderr='')
    monkeypatch.setattr(usb,'_run',run)
    monkeypatch.setattr(usb,'_by_id_for',lambda node:CAMERA['by_id'] if node.endswith('7') else None)
    camera,modes=le_linux.discover({'serial':'fixture','key':'1234:5678'})
    assert camera['device']=='/dev/video7' and camera['by_id']==CAMERA['by_id']
    assert camera['backend']=='v4l2' and len(modes)==1 and modes[0]['fps']==[29.97]
    assert len(usb.discover_cameras())==1


@pytest.mark.parametrize('selector,error',[
    ({'instance_id':'windows'},'Windows'),({'device':'/dev/video7','by_id':'/dev/video9'},'Conflicting'),
    ({'serial':'missing'},'No matching')])
def test_selection_never_falls_back(monkeypatch,selector,error):
    monkeypatch.setattr(le_linux.shutil,'which',lambda x:x)
    monkeypatch.setattr(usb,'discover_cameras',lambda:[CAMERA])
    with pytest.raises(ValueError,match=error):le_linux.discover(selector)


def test_ambiguous_unavailable_and_stepwise_modes(monkeypatch):
    monkeypatch.setattr(le_linux.shutil,'which',lambda x:x)
    monkeypatch.setattr(usb,'discover_cameras',lambda:[CAMERA,{**CAMERA,'device':'/dev/video11','serial':'other'}])
    with pytest.raises(ValueError,match='Several'):le_linux.discover({})
    monkeypatch.setattr(usb,'get_modes',lambda c:[{'pixel_format':'MJPG','fps':[30],'size_type':'stepwise'}])
    with pytest.raises(ValueError,match='discrete'):le_linux.discover({'serial':'fixture'})


@pytest.mark.parametrize('fmt,video',[
    ('MJPG','mjpeg (Baseline) (MJPG / 0x47504A4D), yuvj422p(pc, bt470bg/unknown/unknown), 64x48, 10 fps, 10 tbr, 1000k tbn'),
    ('H264','h264 (High), yuv420p(progressive), 64x48 [SAR 1:1 DAR 4:3], 10 fps, 10 tbr, 1000k tbn'),
    ('YUYV','rawvideo (YUY2 / 0x32595559), yuyv422, 64x48, 10 fps, 10 tbr, 1000k tbn'),
    ('UYVY','rawvideo (UYVY / 0x59565955), uyvy422, 64x48, 10 fps, 1000k tbn'),
    ('NV12','rawvideo (NV12 / 0x3231564E), nv12, 64x48, 10/1 fps, 1000k tbn')])
def test_linux_diagnostics_strict_input_only(tmp_path,fmt,video):
    r=le.Recorder(CAMERA,le.Mode(64,48,fmt,10),tmp_path,backend='v4l2',config_cwd=tmp_path)
    r.log=io.BytesIO();r.observed=None;r.source_diagnostics={'drop_messages':0,'error_messages':0,'examples':[]}
    text='Input #0, video4linux2,v4l2, from fixture:\n Stream #0:0: Video: '+video+'\n'
    text+='Input #1, lavfi, fixture:\n Video: rawvideo, nv12, 999x999, 99 fps\n'
    text+='Output #0, matroska, fixture:\n Video: ffv1, yuv420p, 32x24, 10 fps\n'
    r.process=Mock(stderr=io.BufferedReader(io.BytesIO(text.encode())))
    r._diagnostics();r._verify_input()
    assert r.observed['width']==64 and r.observed['codec']!='ffv1'


@pytest.mark.parametrize('video',[
    'rawvideo (NV12 / 0x3231564E), nv12, 10 fps',
    'rawvideo, nv12, 32x24, 10 fps', 'rawvideo, yuyv422, 64x48, 10 fps',
    'mjpeg, nv12, 64x48, 10 fps','rawvideo, nv12, 64x48, 15 fps'])
def test_wrong_linux_negotiation_fails(tmp_path,video):
    r=recorder(tmp_path);r.observed=le_linux.parse_input('Video: '+video)
    with pytest.raises(ValueError):r._verify_input()


def test_linux_drop_diagnostics_separate_preview(tmp_path):
    r=recorder(tmp_path);r.log=io.BytesIO();r.observed=None;r.preview_config={}
    r.source_diagnostics={'drop_messages':0,'error_messages':0,'examples':[]}
    r.process=Mock(stderr=io.BufferedReader(io.BytesIO(
        b'[video4linux2,v4l2 @ fixture] Dequeued v4l2 buffer contains corrupted data\n'
        b'[v4l2 @ fixture] dropped frame\n[fifo @ fixture] FIFO queue full, dropping packet\n'
        b'Output #1 tee fifo_options=drop_pkts_on_overflow=1\n')))
    r._diagnostics()
    assert r.source_diagnostics['error_messages']==1 and r.source_diagnostics['drop_messages']==1
    assert r.preview.diagnostics['messages']==1


def test_manual_controls_apply_readback_and_dynamic_framerate(monkeypatch):
    values,write=fake_controls(monkeypatch)
    c=le_linux.LinuxControls(CAMERA,{'exposure':{'auto':False,'exposure_ms':1,'gain':12}},le.Mode(64,48,'MJPG',120))
    assert not write.called and dict(c.pairs)['exposure_time_absolute']==10
    c.apply();c.verify()
    assert c.metadata['verification']=='stream-readback' and c.metadata['actual']['exposure_ms']==1
    assert values['gain']['value']==12 and values['exposure_dynamic_framerate']['value']==0


@pytest.mark.parametrize('ms',[8.4,0.15,0,-1])
def test_bad_manual_controls_rejected_before_write(monkeypatch,ms):
    _,write=fake_controls(monkeypatch)
    with pytest.raises(ValueError):le_linux.LinuxControls(CAMERA,{'exposure':{'auto':False,'exposure_ms':ms}},le.Mode(64,48,'MJPG',120))
    assert not write.called


def test_lifecam_shared_mapping_not_replaced(monkeypatch):
    fake_controls(monkeypatch)
    c=le_linux.LinuxControls({**CAMERA,'key':'045e:0772'},{'exposure':{'auto':False,'exposure_ms':.6}},le.Mode(64,48,'MJPG',30))
    assert dict(c.pairs)['exposure_time_absolute']==4
    c.apply();c.verify()
    assert c.metadata['exposure_mapping']['active'] and c.metadata['warnings']


def test_unknown_auto_controls_warn_manual_not_unit_guessed(monkeypatch):
    _,write=fake_controls(monkeypatch,{})
    c=le_linux.LinuxControls(CAMERA,{'exposure':{'auto':True},'white_balance':{'auto':True}},le.Mode(64,48,'MJPG',30))
    c.apply();c.verify();assert len(c.metadata['warnings'])==2 and not write.called
    with pytest.raises(ValueError):le_linux.LinuxControls(CAMERA,{'exposure':{'auto':False,'exposure_ms':1}},le.Mode(64,48,'MJPG',30))


def test_readback_change_fails(monkeypatch):
    caps,_=fake_controls(monkeypatch)
    c=le_linux.LinuxControls(CAMERA,{'exposure':{'auto':False,'exposure_ms':1}},le.Mode(64,48,'MJPG',30))
    c.apply();caps['exposure_time_absolute']['value']=500
    with pytest.raises(ValueError,match='readback'):c.verify()
    assert c.metadata['verification']=='stream-readback-failed'


def test_prepare_linux_cli_no_open_no_control_mutation(monkeypatch,tmp_path):
    _,write=fake_controls(monkeypatch)
    monkeypatch.setattr(le_linux,'discover',lambda *a,**k:({**CAMERA,'backend':'v4l2'},[{'width':64,'height':48,'pixel_format':'NV12','fps':[29.97]}]))
    monkeypatch.setattr(le_cli,'camera_tree',lambda **kw:({'selector':{}},[],{}))
    monkeypatch.setattr(le_cli.video_config,'load',lambda **kw:({},[],{}))
    monkeypatch.chdir(tmp_path)
    r,_,_=le_cli.prepare(le_cli.arguments(['--width','64','--height','48','--fourcc','NV12','--fps','29.97',
        '--exposure','1','--preview','off','--headless','--output',str(tmp_path/'out')]))
    assert r.backend=='v4l2' and r.mode.fps==Fraction(2997,100)
    assert not write.called and r.process is None
    assert r._source()[-1]==CAMERA['device']


def synthetic(tmp_path, **kw):
    return recorder(tmp_path, source_args=['-re','-f','lavfi','-i',
                    'testsrc2=size=64x48:rate=10,format=nv12'],**kw)


def finish(r,seconds='.5',stem='clip'):
    r.start(stem,seconds)
    deadline=time.monotonic()+15
    while r.state in ('STARTING','RECORDING'):
        assert time.monotonic()<deadline
        r.poll();time.sleep(.02)
    return r.result


@pytest.mark.parametrize('view,preview',[('fov',False),('fov',True),('roi',True)])
def test_linux_synthetic_outputs_roi_pts_and_consecutive(tmp_path,view,preview):
    (tmp_path/'roi.json').write_text(json.dumps(create_roi(64,48,8,4,32,24,arbitrary_dimensions=True,adjustment='none')))
    r=synthetic(tmp_path,preview=preview,preview_width=64,preview_fps=5,recording_mode=view)
    try:
        result=finish(r)
        assert result['backend']=='linux-le-v4l2' and result['integrity']['publication_performed']
        stats=smoke.common.inspect_clip(r.paths['mkv'],'ffprobe',(32,24) if view=='roi' else (64,48),10)
        assert stats['count']>=4 and stats['first_ms']=='0.000000'
        assert stats['timestamp_provenance']['source']=='ffprobe-finalized-ffv1-video-packet-pts'
        assert stats['exact_missing_frames'] is None and not result['integrity']['verification_coverage']['native_crc']
        if preview:assert result['preview']['receiver']['frames']>0
        old=r.process;finish(r,stem='clip2');assert old.poll()==0
    finally:r.close()
    assert r.process.poll()==0 and r.preview.idle_process is None


def test_linux_manual_stop_and_control_readback(tmp_path):
    c=Mock();c.metadata={'warnings':[],'verification':'stream-readback'}
    r=synthetic(tmp_path,control_adapter=c)
    try:
        r.start('manual');deadline=time.monotonic()+10
        while r.state!='RECORDING':
            assert time.monotonic()<deadline;r.poll();time.sleep(.03)
        r.stop()
        assert c.apply.call_count==1 and c.verify.called and r.result['stop_reason']=='user-stop'
    finally:r.close()
    assert r.process.poll()==0


def test_linux_source_ends_unrequested_failure_evidence(tmp_path):
    r=recorder(tmp_path,source_args=['-f','lavfi','-i','testsrc2=size=64x48:rate=10:duration=.3,format=nv12'])
    try:
        r.start('disconnect');deadline=time.monotonic()+10
        with pytest.raises(RuntimeError,match='unexpectedly'):
            while True:
                assert time.monotonic()<deadline;r.poll();time.sleep(.02)
        assert r.state=='FAILED' and not r.paths['mkv'].exists()
        assert (r.private/'failure.json').exists()
    finally:r.close()
    assert r.process.poll() is not None


def test_linux_apply_failure_never_spawns(monkeypatch,tmp_path):
    c=Mock();c.metadata={};c.apply.side_effect=RuntimeError('control failure')
    r=synthetic(tmp_path,control_adapter=c)
    spawn=Mock();monkeypatch.setattr(le,'spawn',spawn)
    with pytest.raises(RuntimeError):r.start('failed')
    assert not spawn.called and r.state=='FAILED' and not r.paths['mkv'].exists()


def test_sigterm_requests_graceful_close_and_restores_handler(monkeypatch,tmp_path):
    r=synthetic(tmp_path);r.config_provenance={}
    old=signal.getsignal(signal.SIGTERM)
    def prepare(args):
        # Simulate SIGTERM during setup: signal handler fences the next safe loop point.
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM,None)
        return r,None,False
    monkeypatch.setattr(le_cli,'prepare',prepare)
    assert le_cli.main(['--headless','--preview','off'])==0
    assert r.state=='CLOSED' and signal.getsignal(signal.SIGTERM)==old


def test_sigterm_during_recording_publishes(monkeypatch,tmp_path):
    r=synthetic(tmp_path);r.config_provenance={}
    monkeypatch.setattr(le_cli,'prepare',lambda a:(r,None,True))
    original=r.poll
    def poll():
        result=original()
        if r.state=='RECORDING':signal.getsignal(signal.SIGTERM)(signal.SIGTERM,None)
        return result
    monkeypatch.setattr(r,'poll',poll)
    # Keep stdin open conceptually; EOF is a separate existing regression.
    class Input:
        def __iter__(self):
            while r.state not in ('CLOSED','FAILED'):
                time.sleep(.03)
            return iter(())
    monkeypatch.setattr(le_cli.sys,'stdin',Input())
    assert le_cli.main([])==0 and r.result['integrity']['publication_performed']
    assert r.process.poll()==0


def test_smoke_detects_masked_host_devices(tmp_path):
    sysfs=tmp_path/'sys';sysfs.mkdir();(sysfs/'video0').mkdir()
    dev=tmp_path/'dev';dev.mkdir()
    assert smoke.hardware_access(sysfs,dev)['status']=='HARDWARE ACCESS BLOCKED'
    (dev/'video0').touch()
    assert smoke.hardware_access(sysfs,dev)['status']=='UNVERIFIED'


@pytest.mark.parametrize('rc,stderr',[(0,''),(2,'permission denied'),(1,'inaccessible')])
def test_smoke_never_recovers_foreign_or_unknown_owner(monkeypatch,rc,stderr):
    monkeypatch.setattr(smoke.shutil,'which',lambda x:x)
    monkeypatch.setattr(smoke.common,'run_command',lambda *a,**k:{'returncode':rc,'stderr':stderr})
    with pytest.raises(smoke.common.SmokeError):smoke.ownership('/dev/video7')


def test_smoke_blocked_access_not_no_camera(monkeypatch,tmp_path):
    for name in ('evidence','logs','recordings'):(tmp_path/name).mkdir()
    monkeypatch.setattr(smoke,'hardware_access',lambda:{'status':'HARDWARE ACCESS BLOCKED'})
    p=smoke.Package(smoke.arguments([]),tmp_path,{})
    p.hardware();assert len(p.results)==9 and all(row['status']=='BLOCKED' for row in p.results)
    assert smoke.finish(p)==2
    data=json.loads((tmp_path/'summary.json').read_text())
    assert data['hardware_status']=='BLOCKED' and data['fps_target_met'] is None


def test_smoke_unrun_not_pass(tmp_path):
    for name in ('evidence','logs','recordings'):(tmp_path/name).mkdir()
    p=smoke.Package(smoke.arguments(['--preflight-only']),tmp_path,{})
    assert smoke.finish(p)==2
    assert all(row['status']=='NOT RUN' for row in p.results)


def test_cleanup_failure_exit_nonzero(monkeypatch,tmp_path):
    r=synthetic(tmp_path)
    r.close=Mock(side_effect=RuntimeError('cleanup stuck'))
    monkeypatch.setattr(le_cli,'prepare',lambda a:(r,None,False))
    monkeypatch.setattr(le_cli.sys,'stdin',io.StringIO('close\n'))
    assert le_cli.main([])==1


def test_linux_failed_readback_preserves_recording_evidence(tmp_path):
    c=Mock();c.metadata={'warnings':[]};c.verify.side_effect=ValueError('changed readback')
    r=synthetic(tmp_path,control_adapter=c)
    try:
        r.start('mismatch');deadline=time.monotonic()+10
        with pytest.raises(ValueError,match='readback'):
            while True:
                assert time.monotonic()<deadline;r.poll();time.sleep(.02)
        assert r.state=='FAILED' and (r.private/'failure.json').exists() and not r.paths['mkv'].exists()
    finally:r.close()
    assert r.process.poll() is not None


def test_publication_controls_snapshot_not_mutated_by_idle_restore(tmp_path):
    c=Mock();c.metadata={'warnings':[],'verification':'stream-readback'}
    r=synthetic(tmp_path,control_adapter=c,preview=True,preview_width=64,preview_fps=5)
    def apply(): c.metadata['verification']='pre-open-readback'
    def verify(): c.metadata['verification']='stream-readback'
    c.apply.side_effect=apply;c.verify.side_effect=verify
    try:
        data=finish(r)
        assert c.metadata['verification']=='pre-open-readback'
        assert data['controls']['verification']=='stream-readback'
        assert json.loads(r.paths['json'].read_text())['controls']==data['controls']
    finally:r.close()


def test_cli_selector_controls_help_and_numeric_exposure():
    a=le_cli.arguments(['--device','/dev/video7','--serial','fixture','--exposure','1.2',
                         '--gain','12','--ct','5000','--preview','off'])
    assert a.exposure==1.2 and a.gain==12 and a.ct==5000 and a.device=='/dev/video7'


def test_capture_access_discovery_error_never_claims_absence(monkeypatch,tmp_path):
    for name in ('evidence','logs','recordings'):(tmp_path/name).mkdir()
    p=smoke.Package(smoke.arguments([]),tmp_path,{})
    monkeypatch.setattr(smoke,'hardware_access',lambda:{'status':'UNVERIFIED'})
    monkeypatch.setattr(usb,'discover_cameras',lambda:[])
    p.hardware()
    assert all(row['status']=='NOT RUN' for row in p.results)
    assert all('physical connection not established' in row['detail'] for row in p.results)


def test_linux_child_isolated_from_terminal_signal_group(tmp_path):
    import os
    from vrecorder.le_process import spawn,shutdown
    import sys
    p,job=spawn([sys.executable,'-c','import time; time.sleep(30)'])
    try:
        assert job is None and os.getpgid(p.pid)==p.pid and os.getpgid(p.pid)!=os.getpgrp()
    finally:
        shutdown(p,graceful=.01,escalation=2)
        for pipe in (p.stdin,p.stdout,p.stderr):pipe.close()
    assert p.poll() is not None


@pytest.mark.parametrize('changes',[{'serial':'other'},{'device':'/dev/video9'},{'key':'9999:9999'}])
def test_recycled_device_or_disconnect_never_opens_wrong_camera(monkeypatch,changes):
    monkeypatch.setattr(usb,'discover_cameras',lambda:[{**CAMERA,**changes}])
    with pytest.raises(OSError,match='identity'):le_linux.verify_device(CAMERA)


def test_matching_identity_reopen_and_missing_device(monkeypatch):
    monkeypatch.setattr(usb,'discover_cameras',lambda:[CAMERA])
    le_linux.verify_device(CAMERA)
    monkeypatch.setattr(usb,'discover_cameras',lambda:[])
    with pytest.raises(OSError):le_linux.verify_device(CAMERA)


def test_identity_checked_before_control_write_or_spawn(monkeypatch,tmp_path):
    r=recorder(tmp_path,control_adapter=Mock(metadata={}))
    monkeypatch.setattr(usb,'discover_cameras',lambda:[])
    spawn=Mock();monkeypatch.setattr(le,'spawn',spawn)
    with pytest.raises(OSError):r.start('gone')
    assert not spawn.called and not r.control_adapter.apply.called
    assert r.state=='FAILED'


@pytest.mark.parametrize('signum',[signal.SIGINT,signal.SIGTERM])
def test_real_cli_signal_finalizes_and_reaps(tmp_path,signum):
    import os
    import subprocess
    import sys
    root=Path(__file__).resolve().parents[1]
    script=tmp_path/'signal_cli.py'
    script.write_text('''import sys
from pathlib import Path
from vrecorder import le,le_cli
root=Path(sys.argv[1])
r=le.Recorder({},le.Mode(64,48,'NV12',10),root/'recordings',backend='v4l2',headless=True,
    roi_file=root/'missing-roi.json',config_cwd=root,
    source_args=['-re','-f','lavfi','-i','testsrc2=size=64x48:rate=10,format=nv12'])
r.config_provenance={}
original=r.poll
def poll():
    result=original()
    if r.state=='RECORDING':(root/'active').write_text(str(r.process.pid))
    return result
r.poll=poll
le_cli.prepare=lambda args:(r,'30',True)
raise SystemExit(le_cli.main([]))
''')
    env=dict(os.environ,PYTHONPATH=str(root)+os.pathsep+os.environ.get('PYTHONPATH',''))
    with (tmp_path/'signal.log').open('wb') as log:
        p=subprocess.Popen([sys.executable,'-B',str(script),str(tmp_path)],stdin=subprocess.DEVNULL,
                           stdout=log,stderr=log,env=env,start_new_session=True)
        try:
            deadline=time.monotonic()+15
            while not (tmp_path/'active').exists():
                assert p.poll() is None and time.monotonic()<deadline
                time.sleep(.03)
            child=int((tmp_path/'active').read_text())
            assert os.getpgid(child)!=p.pid
            os.killpg(p.pid,signum)
            assert p.wait(timeout=30)==0
        finally:
            if p.poll() is None:p.terminate();p.wait(timeout=30)
    data=json.loads((tmp_path/'recordings'/'record0001.json').read_text())
    assert data['integrity']['publication_performed'] and data['ffmpeg_returncode']==0
    with pytest.raises(ProcessLookupError):os.kill(child,0)
