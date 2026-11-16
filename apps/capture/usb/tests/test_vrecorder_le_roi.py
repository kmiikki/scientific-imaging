"""LE M2 exact resource/crop/admission and real packet timeline regressions."""
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from camera_shared.roi_common import create_roi
from vrecorder import le, le_cli
from vrecorder.le_spatial import RecordingSpatial
from vrecorder.playback import recording_timeline


def document(width=64, height=48, x=8, y=4, w=32, h=24):
    return create_roi(width, height, x, y, w, h, arbitrary_dimensions=True, adjustment='none')


def save(path, data=None):
    path.write_text(json.dumps(document() if data is None else data))
    return path


def controller(tmp_path, **kwargs):
    return le.Recorder({'instance_id': 'synthetic'}, le.Mode(64,48,'NV12',10), tmp_path/'out',
                       config_cwd=tmp_path, **kwargs)


def run(recorder, duration='.8'):
    try:
        recorder.start('record0001', duration)
        deadline = time.monotonic() + 10
        while recorder.state in ('STARTING','RECORDING'):
            assert time.monotonic() < deadline
            recorder.poll()
            time.sleep(.01)
        return recorder.result
    finally:
        recorder.close()


def test_default_fov_without_resource(tmp_path):
    r=controller(tmp_path)
    s=r.status()['spatial']
    assert s['recording_mode']=='fov' and s['roi_resource']['status']=='NOT_FOUND'
    assert (s['recorded_width'],s['recorded_height'])==(64,48)
    assert s['crop_filter'] is None
    with pytest.raises(ValueError,match='ROI unavailable'):r.set_recording_mode('roi')
    assert r.spatial.summary()==s


def test_exact_resource_and_provenance(tmp_path):
    p=save(tmp_path/'roi.json');s=controller(tmp_path,recording_mode='roi').spatial.summary()
    assert s['roi_resource']['status']=='EXACT'
    assert s['roi_resource']['source']['sha256']==hashlib.sha256(p.read_bytes()).hexdigest()
    assert s['roi']['roi']['absolute']==dict(x0=8,y0=4,x1=39,y1=27,width=32,height=24)
    assert s['crop_filter']=='crop=32:24:8:4:exact=1'
    assert s['roi_resource']['original_roi']==s['roi_resource']['resolved_roi'] or s['roi_resource']['resolved_roi']['selection']['mapping']=='absolute'


@pytest.mark.parametrize('kind',['missing','json','schema','mismatch','bounds','zero_w','zero_h','odd_x','odd_y','odd_w','odd_h','inclusive','unknown'])
def test_invalid_resources_preserve_fov(kind,tmp_path):
    data=document();p=tmp_path/'bad.json'
    if kind=='json':p.write_text('{ broken')
    elif kind=='missing':pass
    else:
        if kind=='schema':data['schema_version']='99'
        if kind=='mismatch':data=document(128,96)
        if kind=='bounds':data['roi']['absolute']['x0']=60
        if kind=='zero_w':data['roi']['absolute']['width']=0
        if kind=='zero_h':data['roi']['absolute']['height']=0
        if kind=='inclusive':data['roi']['absolute']['x1']+=1
        if kind=='unknown':data['surprise']='bad'
        if kind.startswith('odd_'):
            data=document(**{'odd_x':dict(x=9),'odd_y':dict(y=5),'odd_w':dict(w=31),'odd_h':dict(h=23)}[kind])
        save(p,data)
    before=p.read_bytes() if p.exists() else None
    r=controller(tmp_path,roi_file=p)
    s=r.spatial.summary()
    assert s['recording_mode']=='fov' and s['roi_resource']['status'] in ('INVALID','UNAVAILABLE_INCOMPATIBLE')
    with pytest.raises(ValueError):r.set_recording_mode('roi')
    assert r.spatial.summary()==s
    if before is not None:assert p.read_bytes()==before
    with pytest.raises(ValueError):controller(tmp_path,roi_file=p,recording_mode='roi')


def test_relative_opt_in_and_original_resolved(tmp_path):
    data=document(32,24,4,2,16,12);data['roi']['relative_enabled']=True
    p=save(tmp_path/'roi.json',data)
    s=controller(tmp_path,recording_mode='roi').spatial.summary()
    assert s['roi_resource']['status']=='RELATIVE_RESOLVED'
    assert s['roi_resource']['original_roi']==data
    assert s['roi']['image']==dict(width=64,height=48)
    assert s['crop_bounds']==[8,4,32,24]
    assert s['roi_resource']['source']['path']==str(p.resolve())


def test_relative_mapping_does_not_fix_odd_alignment(tmp_path):
    data=document(128,96,2,4,64,48);data['roi']['relative_enabled']=True
    save(tmp_path/'roi.json',data)
    with pytest.raises(ValueError,match='even'):controller(tmp_path,recording_mode='roi')


def test_nearest_discovery_and_explicit_override(tmp_path):
    wd=tmp_path/'p'/'wd';wd.mkdir(parents=True)
    gp=save(tmp_path/'roi.json');parent=save(wd.parent/'roi.json',document(x=16))
    assert RecordingSpatial(64,48,cwd=wd).summary()['roi_resource']['source']['path']==str(parent)
    local=save(wd/'roi.json',document(x=24))
    assert RecordingSpatial(64,48,cwd=wd).summary()['roi_resource']['source']['path']==str(local)
    assert RecordingSpatial(64,48,cwd=wd,roi_file='../../roi.json').summary()['roi_resource']['source']['path']==str(gp)


def test_idle_commands_and_atomic_reload(tmp_path,capsys):
    p=save(tmp_path/'roi.json');r=controller(tmp_path)
    le_cli.command(r,'recording roi',None,0)
    before=r.spatial.summary()
    le_cli.command(r,'roi show',None,0)
    assert 'EXACT' in capsys.readouterr().out
    bad=tmp_path/'bad.json';bad.write_text('{}')
    with pytest.raises(ValueError):le_cli.command(r,'roi load '+str(bad),None,0)
    assert r.spatial.summary()==before
    new=save(tmp_path/'space name.json',document(x=16))
    le_cli.command(r,'roi load "'+str(new)+'"',None,0)
    assert r.spatial.summary()['crop_bounds'][0]==16
    le_cli.command(r,'recording fov',None,0)
    assert r.spatial.summary()['recording_mode']=='fov'
    assert p.exists()


@pytest.mark.parametrize('state',['STARTING','RECORDING','FINALIZING','FAILED','CLOSED'])
@pytest.mark.parametrize('action',['roi','fov','reload'])
def test_active_or_terminal_changes_rejected(state,action,tmp_path):
    save(tmp_path/'roi.json');r=controller(tmp_path);before=r.spatial.summary();r.state=state
    with pytest.raises(RuntimeError,match='idle-only'):
        r.load_roi(tmp_path/'never-opened.json') if action=='reload' else r.set_recording_mode(action)
    assert r.state==state and r.spatial.summary()==before and r.process is None


def test_completed_clip_allows_next_view(tmp_path):
    save(tmp_path/'roi.json');r=controller(tmp_path);r.state='COMPLETED_WITH_INTEGRITY_WARNINGS'
    r.set_recording_mode('roi');assert r.spatial.summary()['recording_mode']=='roi'


def test_ffmpeg_crop_only_output_branch(tmp_path):
    save(tmp_path/'roi.json');r=controller(tmp_path,recording_mode='roi');s=r.spatial.summary()
    source=le.directshow_input('@device_pnp_exact',r.mode)
    argv=le.recording_command('ffmpeg',source,'out.mkv',spatial=s)
    assert argv[argv.index('-video_size')+1]=='64x48'
    assert argv[argv.index('-vf')+1]=='crop=32:24:8:4:exact=1'
    assert argv.index('-vf')>argv.index('-i')
    assert not any(x in argv for x in ('-r','scale','fps','setpts','cfr'))
    assert argv[argv.index('-fps_mode')+1]=='passthrough'
    r.set_recording_mode('fov')
    assert '-vf' not in le.recording_command('ffmpeg',source,'out.mkv',spatial=r.spatial.summary())


def test_actual_nv12_pixels_exact_off_origin_and_bottom_right(tmp_path):
    y,x=np.mgrid[:48,:64];plane=((x+3*y)%256).astype(np.uint8)
    # NV12 has exact luma and interleaved chroma. No RGB/colorspace interpolation.
    chroma=np.tile(np.array([90,170],np.uint8),(24,32))
    raw=tmp_path/'positions.nv12';raw.write_bytes((plane.tobytes()+chroma.tobytes())*6)
    path=save(tmp_path/'roi.json',document(x=32,y=24,w=32,h=24))
    r=controller(tmp_path,roi_file=path,recording_mode='roi',source_args=['-re','-f','rawvideo','-pixel_format','nv12','-video_size','64x48','-framerate','10','-i',str(raw)])
    video=tmp_path/'pixels.mkv'
    subprocess.run(le.recording_command('ffmpeg',r.source_args,video,'.6',spatial=r.spatial.summary()),
                   stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,check=True,timeout=10)
    stream=le.probe_stream(video,'ffprobe')
    decoded=subprocess.check_output(['ffmpeg','-v','error','-i',str(video),'-frames:v','1','-f','rawvideo','-pix_fmt','nv12','pipe:1'])
    actual=np.frombuffer(decoded[:32*24],np.uint8).reshape(24,32)
    np.testing.assert_array_equal(actual,plane[24:48,32:64])
    assert actual[0,0]==plane[24,32] and actual[-1,-1]==plane[47,63]
    np.testing.assert_array_equal(np.frombuffer(decoded[32*24:],np.uint8).reshape(12,32),chroma[12:24,32:64])
    assert (stream['width'],stream['height'])==(32,24) and int(stream['nb_read_packets'])==6


def packet_pts(path):
    result=subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_packets','-show_entries','packet=pts_time','-of','csv=p=0',str(path)],text=True)
    values=[Decimal(x) for x in result.splitlines()];return [x-values[0] for x in values]


@pytest.mark.usefixtures('finalization_ready_fixture')
def test_real_nonuniform_duplicate_gap_fov_roi_packet_equivalence(tmp_path):
    save(tmp_path/'roi.json')
    # Test-source-only PTS construction: duplicate at frame 2, real gap before 3.
    source=['-re','-f','lavfi','-i',"testsrc2=size=64x48:rate=10,format=nv12,setpts='if(eq(N,14),13,if(gte(N,15),N+2,N))'"]
    plans=[]
    for mode in ('fov','roi'):
        out=tmp_path/mode
        r=le.Recorder({'instance_id':'synthetic'},le.Mode(64,48,'NV12',10),out,config_cwd=tmp_path,recording_mode=mode,source_args=source)
        result=run(r)
        assert (result['verified_source_mode']['width'],result['verified_source_mode']['height'])==(64,48)
        assert (result['output_stream']['width'],result['output_stream']['height'])==((64,48) if mode=='fov' else (32,24))
        timeline=recording_timeline(out/'record0001.mkv')
        assert timeline['source_spatial']==result['spatial'] and timeline['frames']==6
        assert result['status']=='completed_with_integrity_warnings'
        assert result['integrity']['verification_coverage']['native_crc'] is False
        pts=packet_pts(out/'record0001.mkv')
        rows=[Decimal(x)/1000 for x in (out/'record0001.pts').read_text().splitlines()[1:]]
        assert pts==rows and len(pts)==result['packet_count']==result['pts']['frames']==6
        assert pts==[Decimal(x) for x in ('0','.1','.1','.5','.6','.7')]
        assert result['timing']['duplicate_pts']==1 and result['timing']['max_interval_ms']==400
        assert result['timing']['exact_missing_frames'] is None
        assert result['integrity']['payload_comparison']['relative_pts_identical']
        assert result['integrity']['payload_comparison']['payload_sha256_identical']
        plans.append(pts)
    assert plans[0]==plans[1]


def test_resource_frozen_until_explicit_reload(tmp_path):
    p=save(tmp_path/'roi.json');r=controller(tmp_path,recording_mode='roi');before=r.spatial.summary()
    save(p,document(x=16));assert r.spatial.summary()==before
    r.load_roi(p);assert r.spatial.summary()['crop_bounds'][0]==16
    snapshot=r.status()['spatial'];snapshot['roi']['roi']['absolute']['x0']=999
    assert r.spatial.summary()['crop_bounds'][0]==16


def test_bad_final_roi_geometry_still_hard_failure(tmp_path):
    save(tmp_path/'roi.json');r=controller(tmp_path,recording_mode='roi',source_args=['-re','-f','lavfi','-i','testsrc2=size=64x48:rate=10,format=nv12'])
    original=le.probe_stream
    def wrong(*args,**kw):s=original(*args,**kw);s['width']=64;return s
    with patch.object(le,'probe_stream',side_effect=wrong),pytest.raises(ValueError,match='recording view'):run(r,'.6')
    assert r.state=='FAILED' and not (r.output/'record0001.mkv').exists()
    assert (r.output/'.record0001.pending/failure.json').exists()


def test_cli_options_and_video_config_path_resolution(tmp_path):
    from vrecorder import video_config
    p=save(tmp_path/'resource.json')
    config=tmp_path/'video.json';config.write_text(json.dumps({'schema_version':'1.0','program':'vrecorder-usb.py','settings':{'recording':{'view':'roi','roi':'resource.json'}}}))
    app,records,_=video_config.load(cwd=tmp_path)
    assert app['recording']['roi']==str(p.resolve()) and records[0]['role']=='video'
    a=le_cli.arguments(['--recording-mode','fov','--roi',str(p)])
    assert a.recording_mode=='fov' and a.roi_file==str(p)

@pytest.mark.parametrize('override',[False,True])
def test_prepare_roi_config_and_cli_override(override,tmp_path,monkeypatch,capsys):
    monkeypatch.chdir(tmp_path)
    p=save(tmp_path/'roi.json')
    config=tmp_path/'video.json';config.write_text(json.dumps({'schema_version':'1.0','program':'vrecorder-usb.py','settings':{'recording':{'view':'roi','roi':'roi.json'}}}))
    camera={'key':'1234:5678','instance_id':'exact','name':'Synthetic listing'}
    settings={'resolution':{'width':64,'height':48},'stream':{'fourcc':'NV12','fps':10},'exposure':{'auto':True},'white_balance':{'auto':True}}
    with patch.object(le_cli,'os',SimpleNamespace(name='nt')), \
         patch.object(le_cli.shutil,'which',side_effect=lambda name:'/tools/'+name), \
         patch.object(le_cli,'camera_tree',return_value=({},[],{})), \
         patch.object(le_cli,'load_settings',return_value=(settings,[])), \
         patch.object(le_cli.camera_usb,'discover_cameras',return_value=[camera]), \
         patch.object(le_cli.windows,'_directshow_device',return_value={'alternative_name':'@device_exact'}), \
         patch.object(le_cli.windows,'_run',return_value=SimpleNamespace(stdout='',stderr='pixel_format=nv12 s=64x48 fps=10')):
        args=le_cli.arguments(['--output',str(tmp_path/'out'),*(['--recording-mode','fov'] if override else [])])
        r,_,_=le_cli.prepare(args)
    assert r.spatial.summary()['recording_mode']==('fov' if override else 'roi')
    assert r.spatial.summary()['roi_resource']['source']['path']==str(p)
    assert r.config_provenance['files'][0]['path']==str(config)
    assert r.process is None and 'EXACT' in capsys.readouterr().out


def test_running_clip_commands_do_not_stop_or_split(tmp_path):
    save(tmp_path/'roi.json');r=controller(tmp_path,source_args=['-re','-f','lavfi','-i','testsrc2=size=64x48:rate=10,format=nv12'])
    try:
        r.start('record0001')
        deadline=time.monotonic()+8
        while r.state!='RECORDING':
            assert time.monotonic()<deadline;r.poll();time.sleep(.02)
        pid=r.process.pid;before=r.spatial.summary()
        for text in ('recording roi','recording fov','roi load nonexistent.json'):
            with pytest.raises(RuntimeError):le_cli.command(r,text,None,1)
            assert r.process.pid==pid and r.state=='RECORDING' and r.spatial.summary()==before
        r.stop()
        assert len(list(r.output.glob('*.mkv')))==1
        assert r.result['spatial']['recording_mode']=='fov'
        r.set_recording_mode('roi')
        r.start('record0002','.3')
        while r.state in ('STARTING','RECORDING'):
            assert time.monotonic()<deadline;r.poll();time.sleep(.02)
        assert r.result['spatial']['recording_mode']=='roi'
        assert r.result['output_stream']['width']==32
    finally:r.close()


def test_roi_warning_still_publishes_and_no_overwrite(tmp_path):
    save(tmp_path/'roi.json');r=controller(tmp_path,recording_mode='roi',source_args=['-re','-f','lavfi','-i','testsrc2=size=64x48:rate=10,format=nv12'])
    with patch.object(le,'decode_diagnostics',return_value={'diagnostic_lines':1,'corruption_diagnostic_detected':True,'corrupt_frame_count':None}):
        result=run(r,'.6')
    assert result['status']=='completed_with_integrity_warnings'
    assert result['integrity']['publication_performed']
    assert all(Path(result['artifacts'][ext]).exists() for ext in ('mkv','pts','json','log'))
    digest=le.sha256(r.output/'record0001.mkv')
    other=le.Recorder({},r.mode,r.output,config_cwd=tmp_path,recording_mode='roi',source_args=r.source_args)
    with pytest.raises(FileExistsError):other.start('record0001','.6')
    assert le.sha256(r.output/'record0001.mkv')==digest and other.process is None
