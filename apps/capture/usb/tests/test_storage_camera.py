"""Focused real Full Session integration; synthetic single owner, no USB I/O."""
from pathlib import Path
import hashlib,json,os,time
from unittest.mock import patch
import pytest
from vrecorder.session import Session,RecordGate,arguments,capture_command
from vrecorder import storage_publication as pub,storage_mkv as mkv
from storage_support import command,pixels

@pytest.fixture
def native():
 value=os.environ.get('VRECORDER_STORAGE_NATIVE')
 if value is None:pytest.skip('separately built storage_native required; set VRECORDER_STORAGE_NATIVE')
 path=Path(value)
 if not path.is_file() or not os.access(path,os.X_OK):pytest.fail('configured storage_native must be an existing executable: '+str(path))
 return path

def session_args(tmp_path,native,codec='mjpeg',preview=True):
 return arguments(['--output',str(tmp_path/'out'),'--storage-backend','experimental-v3','--storage-native',str(native),
  '--synthetic','--width','64','--height','48','--fps','120','--record-input',codec,'--preview','on' if preview else 'off','--analysis','off'])


def test_backend_default_and_explicit_selection(tmp_path,native,ext4_filesystem):
 a=arguments(['--output',str(tmp_path/'legacy')]);assert a.storage_backend=='legacy'
 a=session_args(tmp_path,native);s=Session(a)
 try:
  assert s.gate.storage_factory is not None and s.args.transport=='nut'
  cmd=capture_command(a,91,92);assert cmd.count('-i')==1 and 'nut' in cmd and '-t' not in cmd
 finally:s.close()


@pytest.mark.parametrize('codec,crop',[('mjpeg',False),('ffv1',False),('mjpeg',True),('ffv1',True)])
def test_full_v3_session_camera_owner_gate_finalize_publish(tmp_path,native,ext4_filesystem,codec,crop):
 a=session_args(tmp_path,native,codec)
 if crop:
  from camera_shared.roi_common import create_roi
  a.roi_config=create_roi(64,48,8,6,32,24,arbitrary_dimensions=True,adjustment='none');a.recording_mode='roi'
 s=Session(a);pid=None
 try:
  s.open();pid=s.process.pid;assert s.cadence_evidence and s.cadence_evidence['source_span_s']>=2
  assert s.reader.frames>0
  s.start_recording('record1')
  deadline=time.monotonic()+5
  while s.gate.state=='ARMING' and time.monotonic()<deadline:s.wait(.03,'gate')
  assert s.gate.state=='RECORDING',s.gate.records
  s.wait(.65,'record');r=s.stop_recording()
  assert r['session_status']=='completed',r
  assert s.process.pid==pid and s.process.poll() is None and r['storage_backend']=='experimental-v3'
  assert r['accepted_packets']>50 and r['accepted_packets']==r['pts']['frames']
  assert r['publication_ack']['success'] and not r['publication_ack']['native_verification']['bad_count']
  assert not list(s.directory.glob('*candidate*')) and not list(s.directory.glob('*.live.mkv'))
  private=s.directory/'.record1.experimental';video=s.directory/'record1.mkv';wit=s.directory/'record1.witness'
  assert video.is_file() and wit.is_file() and not (private/'video.private.mkv').exists()
  assert mkv.check(video,wit)['packets']==r['accepted_packets']
  assert pub.inspect_publication(private,s.directory,native)['success']
  assert len(pixels(video,'yuv422p'))==r['accepted_packets']*(32*24 if crop else 64*48)*2
  command(['ffmpeg','-v','error','-ss','0.1','-threads','1','-i',video,'-frames:v','1','-enc_time_base','1:1000000','-fps_mode','passthrough','-f','null','-'])
  assert (private/'owner.timestamps').is_file() and r['publication']['approval_schema']=='recordgate-owner-period-v1'
  counts=r['storage_counts'];assert counts['accepted']==counts['encoded']==counts['witness_written']==counts['mux_written']==r['accepted_packets']
 finally:s.close()
 assert s.summary['owner_returncode']==0 and s.summary['demux_returncode']==0 and s.summary['packet_reader_stopped']


def test_missing_helper_fails_before_camera_and_no_fallback(tmp_path):
 a=arguments(['--output',str(tmp_path/'out'),'--storage-backend','experimental-v3'])
 with patch('subprocess.Popen') as popen:
  with pytest.raises(ValueError,match='storage-native'):Session(a)
  popen.assert_not_called()
 assert not (tmp_path/'out').exists()


def test_cancel_before_key_has_no_v3_video(tmp_path,native):
 from vrecorder.storage import ExperimentalStorageFactory
 g=RecordGate(tmp_path,lambda *a,**k:None);g.storage_factory=ExperimentalStorageFactory(native,'camera-owner-v3');g.opened();g.start('early')
 r=g.stop();assert r['session_status']=='cancelled-before-first-keyframe'
 assert not list(tmp_path.glob('*.mkv')) and not (tmp_path/'early.json').exists()


@pytest.mark.parametrize('timestamps,reason',[([0,5000,25000],'OWNER_TIMESTAMP_GAP'),([0,5000,5000],'NONINCREASING_OWNER_PTS')])
def test_source_gap_or_duplicate_stays_private(tmp_path,native,timestamps,reason):
 from vrecorder.storage_camera import CameraStorageWorker
 from storage_support import make_fixture,packets_for
 f=make_fixture(tmp_path,codec='mjpeg',pixel='yuvj422p',n=3)
 worker=CameraStorageWorker(tmp_path/'bad.mkv',f['contract'].wire(),native)
 for p in packets_for(f,pts=timestamps):worker.enqueue(p.header()+p.payload,time.monotonic_ns())
 assert reason in worker.finish()
 assert not (tmp_path/'bad.mkv').exists() and not (tmp_path/'bad.json').exists()
 assert (worker.output.directory/'owner.timestamps').is_file()


def test_accepted_elp_four_eight_ms_cadence_is_preserved(tmp_path,native,ext4_filesystem):
 from vrecorder.storage_camera import CameraStorageWorker
 from vrecorder.le_startup import clock_sample
 from storage_support import make_fixture,packets_for
 f=make_fixture(tmp_path,codec='mjpeg',pixel='yuvj422p',n=9)
 times=[0,4000,8000,12000,20000,24000,28000,32000,40000]
 worker=CameraStorageWorker(tmp_path/'elp.mkv',f['contract'].wire(),native)
 for p in packets_for(f,pts=times):worker.enqueue(p.header()+p.payload,time.monotonic_ns())
 assert worker.finish() is None
 doc=dict(accepted_packets=9,owner_period_at_stop=dict(source_alive=True,normal_stop=True,source_error=None,monotonic_ns=time.monotonic_ns(),clock=clock_sample()))
 result=worker.finalize(doc);assert result['publication']['success']
 assert result['period']['measured_fps']==200 and result['period']['statistics']['max_interval_us']==8000
 pts=(tmp_path/'elp.pts').read_text().splitlines()[1:];assert [int(float(p)*1000) for p in pts]==times


def test_real_owner_demux_loss_during_record_does_not_publish(tmp_path,native,ext4_filesystem):
 s=Session(session_args(tmp_path,native))
 try:
  s.open();s.start_recording('broken');s.wait(.3,'record')
  assert s.gate.state=='RECORDING'
  s.bridge.terminate();s.bridge.wait(5);s.packet_thread.join(5)
  if s.gate.finalizer:s.gate.finalizer.join(10)
  assert s.gate.records[-1]['session_status']=='failed'
  assert s.gate.owner_error and s.args.storage_backend=='experimental-v3'
  assert not (s.directory/'broken.mkv').exists() and not (s.directory/'broken.json').exists()
 finally:s.close()


def test_v3_rejects_incompatible_start_before_any_packet(tmp_path,native):
 from vrecorder.storage import ExperimentalStorageFactory
 g=RecordGate(tmp_path,lambda *a,**k:None);g.storage_factory=ExperimentalStorageFactory(native,'camera-owner-v3');g.opened()
 for name,options in [('bad name',{}),('valid',{'fail_after':1})]:
  with pytest.raises(ValueError):g.start(name,**options)
 assert g.active is None and not list(tmp_path.iterdir())
