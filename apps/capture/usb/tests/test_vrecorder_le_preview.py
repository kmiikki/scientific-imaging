"""M3 camera-free transport/GUI/owner and real recording-isolation tests."""
from decimal import Decimal
import io
import json
import multiprocessing as mp
from pathlib import Path
import subprocess
import sys
import threading
import time
from unittest.mock import Mock, patch

import numpy as np
import pytest

from camera_shared.roi_common import create_roi
from camera_shared import camera_preview  # load real cv2 before per-test GUI mocks
from vrecorder import le, le_cli, le_preview
from vrecorder.preview import LatestFrame


def roi(tmp_path):
    path=tmp_path/'roi.json'
    path.write_text(json.dumps(create_roi(64,48,8,4,32,24,arbitrary_dimensions=True,adjustment='none')))
    return path


def make(tmp_path, **kwargs):
    return le.Recorder({},le.Mode(64,48,'NV12',10),tmp_path/'out',config_cwd=tmp_path,
                       source_args=['-re','-f','lavfi','-i','testsrc2=size=64x48:rate=10,format=nv12'],
                       preview_width=64,preview_fps=5,headless=True,**kwargs)


def wait(recorder, condition):
    deadline=time.monotonic()+10
    while not condition():
        assert time.monotonic()<deadline
        recorder.poll();time.sleep(.01)


def finish(recorder,duration='.8'):
    try:
        recorder.start('record0001',duration)
        wait(recorder,lambda:recorder.state not in ('STARTING','RECORDING'))
        return recorder.result
    finally:recorder.close()


def pts(path):
    raw=subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_packets','-show_entries','packet=pts_time','-of','csv=p=0',str(path)],text=True)
    values=[Decimal(x) for x in raw.splitlines()];return [x-values[0] for x in values]


def pixels(path):
    return subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-f','rawvideo','-pix_fmt','nv12','pipe:1'])


@pytest.mark.parametrize('view',['fov','roi'])
def test_builder_split_before_crop_full_fov_preview(view,tmp_path):
    spatial=le.RecordingSpatial(64,48,roi_file=roi(tmp_path),recording_mode=view).summary()
    argv=le.recording_command('ffmpeg',le.directshow_input('@device_exact',le.Mode(64,48,'NV12',10)),'record.mkv','.8',spatial=spatial,preview={'width':64,'height':48,'fps':5},progress_file='progress.txt')
    graph=argv[argv.index('-filter_complex')+1]
    assert graph.startswith('[0:v:0]split=2[r][p];[r]')
    record,preview=graph.split(';[p]')
    assert ('crop=32:24:8:4:exact=1' in record)==(view=='roi')
    assert 'scale=64:48,format=bgr24' in preview and 'crop=' not in preview
    assert 'fps=' not in record and 'setpts' not in graph and '-r' not in argv
    assert argv[argv.index('-progress')+1]=='progress.txt'
    assert argv.count('-i')==1
    tee=argv[-1];assert tee.startswith('[onfail=ignore:use_fifo=1:f=rawvideo:')
    assert 'queue_size=2' in tee and 'drop_pkts_on_overflow=1' in tee and 'f=null' in tee
    assert argv.index('record.mkv')<argv.index(tee)


def test_off_command_no_preview_and_binary_requires_progress():
    off=le.recording_command('ffmpeg',[],'out.mkv')
    assert '-filter_complex' not in off and 'tee' not in off and off[off.index('-progress')+1]=='pipe:1'
    with pytest.raises(ValueError,match='separate progress'):le.recording_command('ffmpeg',[],'out.mkv',preview=dict(width=64,height=48,fps=5))


@pytest.mark.parametrize('width,expected',[(640,480),(960,720),(1280,960)])
def test_aspect_scaling(width,expected):
    p=le_preview.Preview(le.Mode(640,480,'NV12',30),width=width,enabled=True,headless=True)
    assert p.config()['height']==expected


class Partial(io.BytesIO):
    def read1(self,size):return self.read(min(size,2))


def test_raw_partial_reads_full_frames_no_row_padding():
    slot=LatestFrame(6);reader=le_preview.RawReceiver(Partial(b'abcdefghijkl'),slot)
    reader.run();generation,frame=slot.newest(0)
    assert reader.frames==2 and frame==b'ghijkl' and generation==2
    assert reader.max_buffer==6 and reader.partial_at_eof==0 and reader.done.is_set()


def test_raw_eof_mid_frame_visible_no_publication():
    slot=LatestFrame(6);reader=le_preview.RawReceiver(Partial(b'abc'),slot);reader.run()
    assert reader.frames==0 and reader.partial_at_eof==3 and 'Truncated' in reader.error
    assert slot.newest(0)[1] is None


def test_raw_broken_pipe_fault_is_local():
    pipe=Mock();pipe.read1.side_effect=OSError('preview broken')
    reader=le_preview.RawReceiver(pipe,LatestFrame(6));reader.run()
    assert reader.error=='preview broken' and reader.done.is_set()
    pipe.close.assert_called_once()


def test_latest_slot_slow_or_dead_gui_bounded():
    slot=LatestFrame(6)
    for i in range(10000):slot.publish(bytes([i%256])*6)
    assert len(slot.data)==6 and slot.overwritten==9999
    assert slot.newest(0)[1]==bytes([9999%256])*6
    slot.lock.acquire()
    try:assert slot.publish(b'abcdef') is False
    finally:slot.lock.release()
    assert slot.publish_dropped==1


class StopAfter:
    def __init__(self,n=3):self.n=n;self.calls=0
    def is_set(self):return self.calls>=self.n
    def wait(self,*args):self.calls+=1


def test_gui_uses_real_window_helper_full_fov_display_only_overlay():
    ctx=mp.get_context('spawn');slot=LatestFrame(64*48*3,ctx);frame=bytes([20])*slot.size;slot.publish(frame)
    controls=ctx.RawArray('d',[1,128,5]);rect=ctx.RawArray('q',[8,4,32,24]);outcome=ctx.RawValue('i',0)
    cv=Mock();cv.waitKey.return_value=-1;window=Mock();window.is_closed.return_value=False
    def paint(image,*args):image[:]=99
    cv.rectangle.side_effect=paint
    with patch.dict(sys.modules,cv2=cv),patch('camera_shared.camera_preview.PreviewWindow',return_value=window) as factory:
        le_preview.gui_loop(slot,64,48,controls,rect,StopAfter(),outcome)
    factory.assert_called_once_with('vrecorder LE preview')
    assert window.show.call_args.args[0].shape==(48,64,3)
    assert window.display_width==128 and slot.displayed.value==1
    assert bytes(memoryview(slot.data).cast('B'))==frame
    window.close.assert_called_once()


def test_gui_off_creates_no_window():
    ctx=mp.get_context('spawn');slot=LatestFrame(3,ctx)
    with patch('camera_shared.camera_preview.PreviewWindow') as factory:
        le_preview.gui_loop(slot,1,1,ctx.RawArray('d',[0,64,5]),ctx.RawArray('q',[0]*4),StopAfter(),ctx.RawValue('i',0))
    factory.assert_not_called()


def test_gui_user_close_only_consumer():
    ctx=mp.get_context('spawn');slot=LatestFrame(3,ctx);slot.publish(b'abc');outcome=ctx.RawValue('i',0)
    cv=Mock();cv.waitKey.return_value=ord('q');window=Mock();window.is_closed.return_value=False
    with patch.dict(sys.modules,cv2=cv),patch('camera_shared.camera_preview.PreviewWindow',return_value=window):
        le_preview.gui_loop(slot,1,1,ctx.RawArray('d',[1,64,5]),ctx.RawArray('q',[0]*4),StopAfter(),outcome)
    assert outcome.value==1 and slot.publish(b'def')


def test_gui_exception_degrades_only_consumer():
    ctx=mp.get_context('spawn');outcome=ctx.RawValue('i',0)
    with patch('camera_shared.camera_preview.PreviewWindow',side_effect=RuntimeError('window unavailable')):
        le_preview.gui_loop(LatestFrame(3,ctx),1,1,ctx.RawArray('d',[1,64,5]),ctx.RawArray('q',[0]*4),StopAfter(),outcome)
    assert outcome.value==2


@pytest.mark.parametrize('field,value',[('width',63),('width',3841),('width','64.5'),('fps',0),('fps','nan'),('fps',6)])
def test_runtime_validation_keeps_state(field,value,tmp_path):
    r=make(tmp_path);before=r.preview.status()
    with pytest.raises(ValueError):r.set_preview(field,value)
    assert r.preview.status()==before and r.state=='IDLE' and r.process is None


def test_headless_window_never_created(tmp_path):
    r=make(tmp_path,preview=True)
    try:
        r.open_preview();wait(r,lambda:r.preview.receiver.frames>0)
        assert r.preview.gui is None and r.preview.status()['headless']
    finally:r.close()
    assert r.preview.idle_process is None and r.preview.receiver is None


def test_runtime_no_branch_on_is_next_recording_only(tmp_path):
    r=make(tmp_path)
    try:
        r.start('record0001');wait(r,lambda:r.state=='RECORDING');pid=r.process.pid
        value=r.set_preview('on')
        assert 'next recording' in value['message'] and r.process.pid==pid and r.preview.receiver is None
        r.stop();assert r.result['preview']['recording_branch_available'] is False
        assert len(list(r.output.glob('*.mkv')))==1
    finally:r.close()


def test_display_commands_no_boundary_no_source_change(tmp_path):
    roi(tmp_path);r=make(tmp_path,preview=True,recording_mode='roi')
    try:
        r.start('record0001');wait(r,lambda:r.state=='RECORDING');pid=r.process.pid;spatial=r.metadata['spatial']
        for text in ('preview width 128','preview fps 2','preview off','preview on','preview status'):
            le_cli.command(r,text,None,1)
            assert r.state=='RECORDING' and r.process.pid==pid and r.metadata['spatial']==spatial
        r.stop();assert len(list(r.output.glob('*.mkv')))==1
        assert (r.result['output_stream']['width'],r.result['output_stream']['height'])==(32,24)
    finally:r.close()


def test_idle_release_before_record_spawn_and_restore(tmp_path):
    r=make(tmp_path,preview=True)
    try:
        r.open_preview();wait(r,lambda:r.preview.receiver.frames>0)
        owner=r.preview.idle_process;receiver=r.preview.receiver_thread
        spawn=le.spawn
        def checked(argv):
            assert owner.poll() is not None and not receiver.is_alive()
            assert r.preview.idle_process is None
            return spawn(argv)
        with patch.object(le,'spawn',side_effect=checked):r.start('record0001','.3')
        assert r.process.pid!=owner.pid
        wait(r,lambda:r.state not in ('STARTING','RECORDING'))
        assert r.preview.idle_process is not None and r.preview.idle_process.pid!=r.process.pid
        assert r.process.poll()==0
    finally:r.close()
    assert r.preview.idle_process is None and r.preview.receiver is None


def test_failed_idle_release_never_opens_record_owner(tmp_path):
    r=make(tmp_path,preview=True)
    with patch.object(r.preview,'stop_idle',side_effect=RuntimeError('owner not released')),patch.object(le,'spawn') as spawn:
        with pytest.raises(RuntimeError):r.start('record0001')
    spawn.assert_not_called();assert r.process is None
    r.close()


@pytest.mark.parametrize('view',['fov','roi'])
@pytest.mark.usefixtures('finalization_ready_fixture')
def test_real_preview_off_on_nonuniform_count_pts_pixels(view,tmp_path):
    roi(tmp_path);results=[]
    source=['-re','-f','lavfi','-i',"testsrc2=size=64x48:rate=10,format=nv12,setpts='if(eq(N,14),13,if(gte(N,15),N+2,N))'"]
    for enabled in (False,True):
        directory=tmp_path/str(enabled)
        r=le.Recorder({},le.Mode(64,48,'NV12',10),directory,source_args=source,roi_file=tmp_path/'roi.json',recording_mode=view,preview=enabled,headless=True,preview_width=64,preview_fps=5)
        result=finish(r)
        assert result['packet_count']==6 and result['pts']['frames']==6
        values=pts(directory/'record0001.mkv');assert values==[Decimal(x) for x in ('0','.1','.1','.5','.6','.7')]
        assert [Decimal(x)/1000 for x in (directory/'record0001.pts').read_text().splitlines()[1:]]==values
        assert result['integrity']['payload_comparison']['relative_pts_identical']
        assert result['spatial']['recording_mode']==view
        if enabled:assert result['preview']['receiver']['frames']>0
        results.append((values,pixels(directory/'record0001.mkv'),(result['output_stream']['width'],result['output_stream']['height'])))
    assert results[0]==results[1]


@pytest.mark.parametrize('fault',['slow','closed','broken','stalled'])
@pytest.mark.usefixtures('finalization_ready_fixture')
def test_real_preview_channel_failures_preserve_recording(fault,tmp_path):
    roi(tmp_path)
    original=le_preview.RawReceiver.run
    def affected(reader):
        if fault=='closed':reader.error='injected preview closed';reader.pipe.close();reader.done.set();return
        if fault=='broken':reader.error='injected broken channel';reader.pipe.close();reader.done.set();return
        if fault=='slow':reader.stop.wait(.3)
        if fault=='stalled':reader.stop.wait(.4)
        original(reader)
    source=['-re','-f','lavfi','-i',"testsrc2=size=64x48:rate=10,format=nv12,setpts='if(eq(N,14),13,if(gte(N,15),N+2,N))'"]
    with patch.object(le_preview.RawReceiver,'run',affected):
        r=le.Recorder({},le.Mode(64,48,'NV12',10),tmp_path/'out',source_args=source,preview=True,headless=True,preview_width=64,preview_fps=5)
        result=finish(r)
    assert result['packet_count']==6 and pts(r.output/'record0001.mkv')==[Decimal(x) for x in ('0','.1','.1','.5','.6','.7')]
    assert r.process.poll()==0 and result['integrity']['publication_performed']
    assert r.preview.receiver is None


def test_real_fifo_overflow_is_preview_only(tmp_path):
    original=le_preview.RawReceiver.run
    def stall(reader):reader.stop.wait(.8);original(reader)
    # Each BGR packet exceeds OS pipe capacity; FIFO fills and discards preview.
    with patch.object(le_preview.RawReceiver,'run',stall):
        r=le.Recorder({},le.Mode(320,240,'NV12',120),tmp_path,source_args=['-re','-f','lavfi','-i','testsrc2=size=320x240:rate=120,format=nv12'],preview=True,headless=True,preview_width=320,preview_fps=30)
        result=finish(r,'1')
    assert result['packet_count']==result['pts']['frames']==120
    assert 'FIFO queue full' in (tmp_path/'record0001.log').read_text()
    assert result['preview']['receiver']['frames'] < result['reported_frames']/4  # preparation is also previewed
    assert result['integrity']['publication_performed']


def asleep():time.sleep(30)


def test_stalled_gui_process_cannot_block_stop(tmp_path):
    r=make(tmp_path,preview=True)
    try:
        r.start('record0001');wait(r,lambda:r.state=='RECORDING')
        r.preview.gui=r.preview.ctx.Process(target=asleep);r.preview.gui.start();gui=r.preview.gui
        began=time.monotonic();r.stop();assert time.monotonic()-began<8
        assert r.process.poll()==0 and r.result['integrity']['publication_performed']
        assert gui._closed and r.preview.receiver is not None  # new idle receiver, old recording reaped
    finally:r.close()


def test_record_failure_not_hidden_by_preview(tmp_path):
    r=make(tmp_path,preview=True);r.source_args=['-re','-f','lavfi','-i','no_such_filter']
    with pytest.raises(RuntimeError):finish(r)
    assert r.state=='FAILED' and not (r.output/'record0001.mkv').exists()
    assert r.preview.idle_process is None and r.preview.receiver is None


def test_cli_preview_config_and_help():
    a=le_cli.arguments(['--preview','off','--preview-width','960','--preview-fps','5','--headless'])
    assert a.preview=='off' and a.preview_width==960 and a.preview_fps==5 and a.headless


def test_preview_fault_diagnostics_are_not_measurement_loss(tmp_path):
    r=make(tmp_path,preview=True)
    r.preview_config=r.preview.config();r.source_diagnostics={'drop_messages':0,'error_messages':0,'examples':[]}
    r.log=io.BytesIO();r.process=Mock();r.process.stderr=io.BufferedReader(io.BytesIO(b'[fifo @ 123] FIFO queue full, dropping preview packet\n[tee @ 123] Slave muxer #0 failed: Broken pipe\n[dshow @ 123] real-time buffer too full, dropping frame\n'))
    r._diagnostics()
    assert r.preview.status()['diagnostics']['messages']==2
    assert r.source_diagnostics['drop_messages']==1
    assert len(r.source_diagnostics['examples'])==1


def test_idle_preview_failure_degrades_not_recorder(tmp_path):
    r=make(tmp_path,preview=True)
    with patch.object(le_preview,'spawn',side_effect=OSError('preview source unavailable')):
        r.open_preview()
    assert r.state=='IDLE' and r.preview.status()['state']=='degraded'
    r.set_preview('off')
    result=finish(r,'.3')
    assert result['packet_count']==3 and result['integrity']['publication_performed']


def test_idle_stop_timeout_forced_owner_reaped_before_next_open(tmp_path):
    r=make(tmp_path,preview=True)
    r.open_preview();wait(r,lambda:r.preview.receiver.frames>0)
    owner=r.preview.idle_process
    actual=le_preview.shutdown
    def forced(process,**kw):
        value=actual(process,**kw)
        assert process.poll() is not None
        return True
    try:
        with patch.object(le_preview,'shutdown',side_effect=forced):r.preview.stop_idle()
        assert owner.poll() is not None and r.preview.idle_process is None
        result=finish(r,'.3');assert result['packet_count']==3
    finally:r.close()


def test_progress_file_partial_lines_binary_channel_separate(tmp_path):
    r=make(tmp_path,preview=True)
    r.progress_file=tmp_path/'progress.txt';r.frames=0;r.first_frame_progress_at=None;r.last_frame_at=0
    r.progress_file.write_bytes(b'fra');r._read_progress_file();assert r.frames==0
    with r.progress_file.open('ab') as f:f.write(b'me=3\nprogress=continue\n')
    r._read_progress_file();assert r.frames==3 and r.first_frame_progress_at is not None
    assert r.preview.receiver is None


def test_raw_drain_continues_after_gui_close(tmp_path):
    r=make(tmp_path,preview=True)
    r.start('record0001')
    try:
        wait(r,lambda:r.state=='RECORDING');before=r.preview.receiver.frames
        r.preview.outcome.value=1
        wait(r,lambda:r.preview.receiver.frames>before)
        assert r.preview.status()['state']=='degraded' and r.process.poll() is None
        r.stop();assert r.result['integrity']['publication_performed']
    finally:r.close()


def test_abrupt_gui_process_exit_visible_recording_keeps_progressing(tmp_path):
    r=make(tmp_path,preview=True)
    try:
        r.start('record0001');wait(r,lambda:r.state=='RECORDING')
        r.preview.gui=r.preview.ctx.Process(target=asleep);r.preview.gui.start()
        r.preview.gui.terminate();r.preview.gui.join(2)
        r.poll();assert 'GUI exited unexpectedly' in r.preview.status()['error']
        assert r.state=='RECORDING'
        r.stop();assert r.result['integrity']['publication_performed']
    finally:r.close()


def test_gui_startup_failure_still_drains_binary_preview(tmp_path):
    r=make(tmp_path,preview=True)
    # Failure before GUI launch, after the fixed shared slot exists.
    original=r.preview._new_display
    def failed(config,spatial):original(config,spatial);raise OSError('GUI spawn failure')
    with patch.object(r.preview,'_new_display',side_effect=failed):result=finish(r,'.6')
    assert result['packet_count']==6 and result['preview']['receiver']['frames']>0
    assert 'GUI startup failed' in result['preview']['error']


def test_idle_roi_reload_updates_only_display_outline(tmp_path):
    r=make(tmp_path,preview=True,roi_file=roi(tmp_path))
    try:
        r.open_preview();wait(r,lambda:r.preview.receiver.frames>0)
        owner=r.preview.idle_process.pid
        data=create_roi(64,48,16,8,32,24,arbitrary_dimensions=True,adjustment='none')
        p=tmp_path/'new.json';p.write_text(json.dumps(data));r.load_roi(p)
        assert list(r.preview.roi)==[16,8,32,24] and r.preview.idle_process.pid==owner
        assert r.spatial.summary()['recording_mode']=='fov'
    finally:r.close()


def test_unicode_preview_progress_and_off_next_clip_has_no_stale_frames(tmp_path):
    r=make(tmp_path/'ää space',preview=True)
    try:
        r.start('record0001','.3');wait(r,lambda:r.state not in ('STARTING','RECORDING'))
        assert r.result['preview']['receiver']['frames']>0
        r.set_preview('off')
        r.start('record0002','.3');wait(r,lambda:r.state not in ('STARTING','RECORDING'))
        assert r.result['preview']['recording_branch_available'] is False
        assert r.result['preview']['receiver'] is None
        assert r.result['packet_count']==3
    finally:r.close()


def test_idle_restore_failure_cannot_invalidate_published_recording(tmp_path):
    r=make(tmp_path,preview=True)
    with patch.object(r.preview,'start_idle',side_effect=RuntimeError('restore failed')):
        result=finish(r,'.3')
    assert result['integrity']['publication_performed']
    assert result['status']=='completed_with_integrity_warnings'
    assert all(r.paths[key].exists() for key in ('mkv','pts','json','log'))
    assert 'restore failed' in r.preview.error
