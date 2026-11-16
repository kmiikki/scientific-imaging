"""Regression coverage for the compared Windows-tested release fixes."""
import io
import json
from pathlib import Path
from unittest.mock import Mock
import pytest
from camera_shared.camera_common import create_config
from camera_shared.config_discovery import camera_tree
from tools import windows_le_smoke as smoke
from vrecorder import le,le_cli


def diagnostics(tmp_path,fmt='YUYV',width=1920,height=1080,fps=30,lines='',synthetic=False):
    r=le.Recorder({},le.Mode(width,height,fmt,fps),tmp_path/'out',
        config_cwd=tmp_path,roi_file=tmp_path/'absent-roi.json',headless=True,
        source_args=[] if synthetic else None)
    r.process=Mock();r.process.stderr=io.BufferedReader(io.BytesIO(lines.encode()))
    r.observed=None;r.log=io.BytesIO();r.source_diagnostics={'drop_messages':0,'error_messages':0,'examples':[]}
    r._diagnostics()
    return r


@pytest.mark.parametrize('value',[30,29.97,120,200])
def test_cli_numeric_fps_compatible_shared_settings(value,tmp_path):
    from vrecorder.config import load_settings
    args=le_cli.arguments(['--fps',str(value),'--width','640','--height','480','--fourcc','MJPG'])
    assert type(args.fps) is float and args.fps==value
    settings,_=load_settings({'key':'1234:5678','name':'fixture'},args,cwd=tmp_path)
    assert settings['stream']['fps']==value
    assert le_cli.choose_mode([{'width':640,'height':480,'pixel_format':'MJPG','fps':[value]}],settings)==(640,480,'MJPG',value)


def test_cli_nonnumeric_rejected():
    with pytest.raises(SystemExit):le_cli.arguments(['--fps','not-a-number'])


@pytest.mark.parametrize('value',['0','-1','nan','inf'])
def test_invalid_numeric_rate_rejected(value):
    args=le_cli.arguments(['--fps',value])
    with pytest.raises(ValueError):le.Mode(640,480,'MJPG',args.fps)


@pytest.mark.parametrize('fmt,codec,pixel,fourcc',[
    ('MJPG','mjpeg','yuvj422p','MJPG / 0x47504A4D'),
    ('YUYV','rawvideo','yuyv422','YUY2 / 0x32595559'),
    ('UYVY','rawvideo','uyvy422','UYVY / 0x59565955'),
    ('NV12','rawvideo','nv12','NV12 / 0x3231564E')])
@pytest.mark.parametrize('width,height,fps',[(1920,1080,30),(640,480,120),(1280,720,29.97)])
def test_compared_windows_input_regex_fourcc_formats(tmp_path,fmt,codec,pixel,fourcc,width,height,fps):
    line=f'Input #0, dshow, from fixture:\n  Stream #0:0: Video: {codec} ({fourcc}), {pixel}, {width}x{height} [SAR 1:1 DAR 16:9], {fps} fps, 1000k tbn\n'
    r=diagnostics(tmp_path,fmt,width,height,fps,line)
    assert (r.observed['codec'],r.observed['width'],r.observed['height'])==(codec,width,height)
    r._verify_input()


def test_synthetic_preflight_still_verified(tmp_path):
    r=diagnostics(tmp_path,'NV12',64,48,10,'Input #0, lavfi, fixture:\n  Stream #0:0: Video: wrapped_avframe, nv12, 64x48, 10 fps, 10 tbr\n',True)
    r._verify_input();assert r.observed['width']==64


@pytest.mark.parametrize('bad',[
    'Video: rawvideo (YUY2 / 0x32595559), yuyv422, 640x480, 30 fps',
    'Video: mjpeg, yuyv422, 1920x1080, 30 fps',
    'Video: rawvideo, yuyv422, 1920x1080, 25 fps',
    'Video: rawvideo, nv12, 1920x1080, 30 fps'])
def test_wrong_mode_still_rejected(tmp_path,bad):
    r=diagnostics(tmp_path,lines='Input #0, dshow, fixture:\n Stream #0:0: '+bad+'\n')
    with pytest.raises(ValueError):r._verify_input()


def test_fourcc_hex_alone_not_geometry(tmp_path):
    r=diagnostics(tmp_path,lines='Input #0, dshow, fixture:\n Video: rawvideo (YUY2 / 0x32595559), yuyv422, 30 fps\n')
    assert r.observed is None
    with pytest.raises(ValueError):r._verify_input()


def test_output_streams_never_replace_source(tmp_path):
    lines='Input #0, dshow, fixture:\n Video: rawvideo (YUY2 / 0x32595559), yuyv422, 1920x1080, 30 fps\nOutput #0, matroska, fixture:\n Video: ffv1, yuv420p, 466x240, 30 fps\nOutput #1, tee, fixture:\n Video: rawvideo, bgr24, 640x360, 10 fps\n'
    r=diagnostics(tmp_path,lines=lines);r._verify_input()
    assert r.observed['width']==1920 and r.observed['codec']=='rawvideo'


def test_output_only_is_not_negotiated_evidence(tmp_path):
    r=diagnostics(tmp_path,lines='Output #0, matroska, fixture:\n Video: ffv1, yuv422p, 1920x1080, 30 fps\n')
    assert r.observed is None
    with pytest.raises(ValueError):r._verify_input()


def test_config_option_not_source_drop_real_dshow_drop_preserved(tmp_path):
    lines='Output #1, tee, [onfail=ignore:use_fifo=1:fifo_options=queue_size=2:drop_pkts_on_overflow=1]pipe:1\n[dshow @ fixture] real-time buffer too full, dropping frame\n[dshow @ fixture] real-time buffer near too full! frame dropped!\n'
    r=diagnostics(tmp_path,lines=lines)
    assert r.source_diagnostics['drop_messages']==2
    assert all('drop_pkts_on_overflow' not in e for e in r.source_diagnostics['examples'])


def test_discovery_report_does_not_collide_valid_camera_config_still_loads(tmp_path):
    # All WD/P/GP levels remain within the fixture.
    wd=tmp_path/'reports'/'run'/'evidence';wd.mkdir(parents=True)
    smoke.write_json(wd.parent/'camera-discovery.json',{'name':'device report','instance_id':'fixture'})
    tree,records,_=camera_tree(start=wd);assert not records
    config=create_config('usb',defaults={'exposure':{'auto':True},'white_balance':{'auto':True}})
    smoke.write_json(wd.parent/'camera.json',config)
    tree,records,_=camera_tree(start=wd)
    assert len(records)==1 and tree['defaults']['exposure']['auto']


def test_finished_local_report_new_name_public_zip_unchanged(tmp_path):
    run=smoke.new_run(tmp_path);p=smoke.Package(smoke.arguments([]),run,{'errors':[]})
    for test in smoke.TESTS:p.result(test,'NOT RUN','operator','fixture')
    assert smoke.finish(p)==2
    assert (run/'camera-discovery.json').is_file() and not (run/'camera.json').exists()
    import zipfile
    with zipfile.ZipFile(run.with_suffix('.zip')) as z:assert 'camera.json' in z.namelist()
