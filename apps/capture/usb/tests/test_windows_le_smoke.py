"""Camera-free smoke package coverage; no physical Windows acceptance claim."""
from decimal import Decimal
import json
from unittest.mock import Mock,patch
import zipfile
import pytest
from tools import windows_le_smoke as s
from vrecorder import le


def environment():
    return {'python_version':'3.14','python_architecture':'64bit','filesystem':'NTFS','imports':{},'errors':[],
        'tools':{'ffmpeg':{'path':r'C:\Users\secret\ffmpeg.exe','version':'ffmpeg version 8.1','sha256':'a','build_configuration':'--enable-gpl --prefix=C:\\Users\\secret'},'ffprobe':{'path':'ffprobe','version':'ffprobe version 8.1'}}}


def clip(path):
    r=le.Recorder({},le.Mode(64,48,'NV12',10),path,headless=True,preview_width=64,preview_fps=5,
        source_args=['-re','-f','lavfi','-i',"testsrc2=size=64x48:rate=10,format=nv12,setpts='if(eq(N,14),13,if(gte(N,15),N+2,N))'"])
    try:
        # Artifact validation is isolated from readiness; anomalies follow key packet 12.
        with patch.object(le.Stability,'add',return_value={'fixture':'artifact-validation-only'}):
            r.start('sample','.8');s.pump(r,lambda:r.state not in ('STARTING','RECORDING'),20)
        return r.paths['mkv'],r.result
    finally:r.close()


@pytest.mark.parametrize('v',['0','9','31','-1'])
def test_duration_bounds(v):
    with pytest.raises(SystemExit):s.arguments(['--duration',v])


def test_cli_defaults():
    a=s.arguments(['--roi','roi.json','--skip','D','G'])
    assert a.duration==10 and a.skip==['D','G'] and a.preview_width==640 and not a.include_videos


def test_run_exclusive(tmp_path):
    a=s.new_run(tmp_path);b=s.new_run(tmp_path);assert a!=b
    s.write_json(a/'test.json',{'old':True})
    with pytest.raises(FileExistsError):s.write_json(a/'test.json',{})
    assert json.loads((a/'test.json').read_text())['old']


def test_feature_parser():
    t={'dshow':'Demuxer dshow','ffv1':'Encoder ffv1','matroska':'Muxer matroska','tee':'Muxer tee\nuse_fifo\nfifo_options','fifo':'Muxer fifo\nqueue_size\ndrop_pkts_on_overflow'}
    assert all(s.feature_checks(t).values())
    t['fifo']='unknown';assert not s.feature_checks(t)['fifo_drop_overflow']


def test_publication_probe(tmp_path):
    assert all(s.publication_probe(tmp_path).values()) and not list(tmp_path.iterdir())


@pytest.mark.parametrize('v',[[],[1,2],[0,-1],[0,'NaN'],[0,'Infinity']])
def test_bad_pts(v):
    with pytest.raises(s.SmokeError):s.pts_statistics(v,10)


def test_pts_gap_dup():
    p=s.pts_statistics([0,100,100,500,600,700],10)
    assert p['duplicate_pts']==1 and p['max_interval_ms']=='400' and p['exact_missing_frames'] is None
    assert Decimal(p['measured_fps'])==Decimal(5)*1000/700


def test_real_nonuniform_clip(tmp_path):
    v,_=clip(tmp_path);p=s.inspect_clip(v,'ffprobe',(64,48),10)
    assert p['duplicate_pts']==1 and p['max_interval_ms']=='400.000000' and p['count']==6
    assert p['container_time_base']=='1/1000' and p['integrity_status']=='completed_with_integrity_warnings'


@pytest.mark.parametrize('failure',['pts','json','geometry','mismatch','count','false_clean','publication','returncode'])
def test_artifact_failures(tmp_path,failure):
    v,d=clip(tmp_path)
    if failure in ('pts','json'):v.with_suffix('.'+failure).unlink()
    elif failure=='mismatch':v.with_suffix('.pts').write_text('# timecode format v2\n0\n20\n')
    elif failure!='geometry':
        if failure=='count':d['packet_count']=1
        if failure=='false_clean':d['status']='clean'
        if failure=='publication':d['integrity']['publication_performed']=False
        if failure=='returncode':d['ffmpeg_returncode']=1
        v.with_suffix('.json').write_text(json.dumps(d))
    with pytest.raises((s.SmokeError,ValueError)):s.inspect_clip(v,'ffprobe',(32,24) if failure=='geometry' else (64,48),10)


def test_user_confirmation_required():
    a=iter(['maybe','ei']);assert not s.confirm('FOV?',lambda q:next(a))
    assert s.confirm('FOV?',lambda q:'Kyllä')


def test_camera_no_name_fallback():
    cams=[{'instance_id':'a','name':'same'},{'instance_id':'b','name':'same'}]
    assert s.choose_camera(cams,read=lambda q:'2') is cams[1]
    with pytest.raises(s.SmokeError):s.choose_camera(cams,'wrong')
    with pytest.raises(s.SmokeError):s.choose_camera([cams[0],cams[0]],'a')


def test_mode_no_interpolation():
    m=[{'width':64,'height':48,'pixel_format':'NV12','fps':[10,30]}]
    with pytest.raises(ValueError):s.choose_mode(m,s.arguments(['--width','64','--height','48','--fourcc','NV12','--fps','20']))
    with pytest.raises(s.SmokeError):s.choose_mode(m,s.arguments(['--width','64']))
    assert s.choose_mode(m,s.arguments([]),read=lambda q:'').fps==10


def test_redacted_zip(tmp_path):
    r=s.new_run(tmp_path);secret='SECRET_USERNAME_MONIKER'
    (r/'recordings'/'sample.mkv').write_bytes(b'video');(r/'recordings'/'snap.png').write_bytes(b'pixels')
    s.write_json(r/'recordings'/'sample.json',{'secret':secret})
    (r/'logs'/'ffmpeg.txt').write_text(secret+' dshow warning')
    z=s.zip_report(r,{'hardware_status':'NOT RUN','counts':{}},environment(),{'instance_id':secret,'alternative_name':secret},[{'test':'A','status':'FAIL','category':'preview','detail':secret}],{})
    with zipfile.ZipFile(z) as archive:
        content=b'\n'.join(archive.read(n) for n in archive.namelist())
        assert secret.encode() not in content and b'C:\\Users' not in content
        assert not any(n.endswith(('.mkv','.png','.pts')) for n in archive.namelist())
        assert 'logs/logs_ffmpeg.txt.json' in archive.namelist()
    assert (r/'recordings'/'sample.mkv').exists()


def test_video_optin_zip_exclusive(tmp_path):
    r=s.new_run(tmp_path);(r/'recordings'/'sample.mkv').write_bytes(b'video')
    z=s.zip_report(r,{'hardware_status':'NOT RUN','counts':{}},{},{},[],{},True)
    with zipfile.ZipFile(z) as a:assert a.read('media/recordings/sample.mkv')==b'video'
    with pytest.raises(FileExistsError):s.zip_report(r,{'hardware_status':'NOT RUN','counts':{}},{},{},[],{})


@pytest.mark.parametrize('state,code',[('PASS',0),('FAIL',1),('BLOCKED',2),('NOT RUN',2)])
def test_result_report(state,code,tmp_path):
    p=s.Package(s.arguments([]),s.new_run(tmp_path),environment())
    for k in s.TESTS:p.result(k,state,'test','evidence')
    assert s.finish(p)==code and p.run.with_suffix('.zip').exists()
    assert json.loads((p.run/'summary.json').read_text())['hardware_status']==state


def test_missing_deps_blocks(tmp_path):
    r=s.new_run(tmp_path)
    with patch.object(s,'run_command',side_effect=AssertionError('absent binary must not run')):
        e=s.preflight(s.arguments(['--ffmpeg','NO_SUCH_FFMPEG','--ffprobe','NO_SUCH_FFPROBE']),r)
    assert e['errors'] and not e['tools']


def test_main_blocked_no_camera(tmp_path,monkeypatch):
    monkeypatch.setattr(s.tempfile,'tempdir',None);monkeypatch.setenv('TMP',str(tmp_path));monkeypatch.setenv('TEMP',str(tmp_path))
    with patch.object(s,'preflight',return_value={'errors':['Windows required']}),patch.object(s.Package,'hardware') as h:
        assert s.main(['--output-dir',str(tmp_path)])==2
    h.assert_not_called();assert list(tmp_path.glob('*.zip'))


def test_negative_no_open(tmp_path):
    p=s.Package(s.arguments([]),s.new_run(tmp_path),environment());p.mode=le.Mode(64,48,'NV12',10)
    p.camera={'key':'32e4:5234','instance_id':'USB\\x','name':'test','alternative_name':'@device_x'}
    p.negative();assert p.results[-1]['status']=='PASS' and not list((p.run/'recordings').iterdir())


def test_idle_no_user_confirm_is_failure(tmp_path):
    p=s.Package(s.arguments([]),s.new_run(tmp_path),environment());r=Mock();r.preview.receiver.frames=1
    r.preview.status.return_value={'gui_present':True,'displayed_frames':5,'error':None}
    with patch.object(s,'confirm',return_value=False):
        with pytest.raises(s.SmokeError):p.idle(r,'test')


def test_owned_only_cleanup(tmp_path):
    p=s.Package(s.arguments([]),s.new_run(tmp_path),environment());r=Mock()
    r.process=None;r.preview.idle_temp=None;r.preview.idle_process=None;r.preview.gui=None;r.preview.receiver_thread=None
    p.close(r);assert not p.owned and not p.cleanups[-1]['live_owned']


def test_ps_structure():
    t=(s.USB_ROOT/'tools'/'windows_le_smoke.ps1').read_text()
    assert 'Set-ExecutionPolicy' not in t and 'taskkill' not in t and 'RunAs' not in t
    assert '@arguments' in t and '$PSScriptRoot' in t and 'Get-Command py' in t


def test_actual_m3_preflight_graph(tmp_path):
    e=environment();e['tools']['ffmpeg']['path']='ffmpeg';e['tools']['ffprobe']['path']='ffprobe'
    r=s.new_run(tmp_path);s.graph_probe(e,r)
    assert (r/'evidence'/'synthetic-preflight'/'graph.mkv').exists()


def test_sequential_orchestration_and_roi_not_run(tmp_path):
    from camera_shared.backends.usb import camera_usb_windows as w
    p=s.Package(s.arguments(['--skip','A','B','C','D','E','F','G','I']),s.new_run(tmp_path),environment())
    c={'key':'32e4:5234','instance_id':'USB\\x','name':'test'}
    with patch.object(s,'choose_camera',return_value=c),patch.object(s,'choose_mode',return_value=le.Mode(64,48,'NV12',10)),patch('camera_shared.backends.usb.camera_usb.discover_cameras',return_value=[c]),patch.object(w,'_directshow_device',return_value={'alternative_name':'@device_x'}),patch.object(w,'_run',return_value=Mock(stdout='',stderr='')),patch.object(w,'_parse_dshow_modes',return_value=[]):
        p.hardware()
    assert next(t for t in p.results if t['test']=='D')['status']=='NOT RUN'
    assert next(t for t in p.results if t['test']=='H')['status']=='PASS'


def test_duration_child_argv_configs_eof_and_inspection(tmp_path):
    import io
    from vrecorder import le_process
    from camera_shared.config_discovery import camera_tree
    p=s.Package(s.arguments([]),s.new_run(tmp_path),environment());p.mode=le.Mode(64,48,'NV12',10)
    p.camera={'instance_id':'USB\\exact'};p.args.duration=.5
    v,_=clip(p.run/'recordings'/'F')
    p.environment['tools']['ffprobe']['path']='ffprobe'
    child=Mock(pid=123,returncode=0,stdin=io.BytesIO(),stdout=io.BytesIO(b'progress'),stderr=io.BytesIO())
    child.poll.return_value=0;job=Mock();seen={}
    def spawn(argv):
        seen['argv']=argv;seen['cwd']=s.Path.cwd()
        tree,records,_=camera_tree(start=s.Path.cwd())
        assert tree['defaults']['exposure']['auto'] and tree['defaults']['white_balance']['auto']
        assert all(p.run in s.Path(r['path']).parents for r in records)
        return child,job
    previous=s.Path.cwd()
    with patch.object(le_process,'spawn',side_effect=spawn):result=p.duration_cli()
    assert s.Path.cwd()==previous and child.stdin.closed and result['stdin_eof']
    assert '--auto-record' in seen['argv'] and '--duration' in seen['argv']
    assert seen['cwd']==p.run/'evidence'/'duration-config'
    job.close.assert_called_once();assert p.pts['F']['count']==6


def test_actual_manual_clip_and_cleanup(tmp_path):
    p=s.Package(s.arguments([]),s.new_run(tmp_path),environment());p.mode=le.Mode(64,48,'NV12',10);p.args.duration=.3
    p.environment['tools']['ffprobe']['path']='ffprobe'
    r=le.Recorder({},p.mode,p.run/'recordings',headless=True,preview_width=64,preview_fps=5,
        source_args=['-re','-f','lavfi','-i','testsrc2=size=64x48:rate=10,format=nv12'])
    try:result=p.clip(r,'B');assert result['warning_not_failure'] and p.pts['B']['count']>0
    finally:p.close(r)
    assert all(c.poll() is not None for c in p.owned)
