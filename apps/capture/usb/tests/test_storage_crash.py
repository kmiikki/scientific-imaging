"""Actual SIGKILL at observed barriers, distinct from filesystem models."""
from pathlib import Path
import os,json
import pytest
from storage_crash_support import run_kill
from test_storage_recovery import stopped,files
from vrecorder import storage_recovery as rec

@pytest.fixture
def native():
 p=Path(os.environ.get('VRECORDER_STORAGE_NATIVE','/nonexistent'))
 if not p.is_file():pytest.skip('separate storage native required')
 return p

@pytest.fixture(scope='module')
def fixture(tmp_path_factory):
 from storage_support import make_fixture
 return make_fixture(tmp_path_factory.mktemp('crash-recovery-source'),n=40)

CASES=['RECORDING_BEFORE_CHECKPOINT','RECORDING_AFTER_VIDEO_SYNC','RECORDING_AFTER_WITNESS_SYNC','RECORDING_BEFORE_JOURNAL_SYNC','RECORDING_AFTER_JOURNAL_SYNC',
 'STOPPING_BEFORE_FINAL_CLUSTER','STOPPING_AFTER_FINAL_CLUSTER','BEFORE_CUES_APPEND','DURING_CUES_APPEND','CUES_MIDDLE','CUES_LAST_POINT','BEFORE_CUES_SIZE','AFTER_CUES_APPEND',
 'BEFORE_WAL_SYNC','AFTER_WAL_SYNC','BEFORE_HEADER_PATCH','DURING_HEADER_PATCH','AFTER_HEADER_PATCH','BEFORE_SEALED','AFTER_SEALED','BEFORE_VALIDATED_PRIVATE','AFTER_VALIDATED_PRIVATE']

@pytest.mark.parametrize('case',CASES)
def test_exp5_real_process_kill_phase_recovery(tmp_path,native,case):
 path,evidence=run_kill(tmp_path/'kill',native,case)
 before=files(path);r=rec.inspect(path,native)
 assert files(path)==before and r['recovery_possible'],r
 out=rec.recover(path,native);assert out['status'] in ('CLEAN_PRIVATE','RECOVERED_PRIVATE','RECOVERED_PARTIAL'),out
 after=files(path);again=rec.recover(path,native)
 assert again['status']==out['status'] and not again['repair_performed'] and files(path)==after
 assert again['latest_generation']==out['latest_generation']
 assert out['native_verification']['packets']==out['native_verification']['decoded_frames']==out['verified_prefix']['packets']
 (tmp_path/'outcome.json').write_text(json.dumps(dict(kind='REAL_PROCESS_KILL',case=case,inspection=r,recovery=out,second=again),indent=2)+'\n')

@pytest.mark.parametrize('phase',['RECOVERY_UNDO_COMPLETE','RECOVERY_AFTER_CUES_WRITE','RECOVERY_AFTER_HEADER_WRITE','RECOVERY_AFTER_VIDEO_TRUNCATE'])
def test_exp5_sigkill_during_recovery(tmp_path,native,fixture,phase):
 base=tmp_path/'base';base.mkdir();path=stopped(base,native,fixture,'AFTER_HEADER_WRITE' if phase=='RECOVERY_UNDO_COMPLETE' else None)
 if phase=='RECOVERY_AFTER_VIDEO_TRUNCATE':
  with (path/'video.private.mkv').open('ab') as f:f.write(b'uncertain tail')
 _,e=run_kill(tmp_path/'kill',native,phase,recovery_directory=path)
 out=rec.recover(path,native);assert out['status'] in ('RECOVERED_PRIVATE','RECOVERED_PARTIAL'),out
 after=files(path);again=rec.recover(path,native);assert not again['repair_performed'] and files(path)==after
 (tmp_path/'outcome.json').write_text(json.dumps(dict(kind='REAL_PROCESS_KILL',case=phase,recovery=out,second=again),indent=2)+'\n')


def test_exp5_concurrent_recovery_real_flock(tmp_path,native,fixture):
 # run_kill kills a blocked recovery after exercising the competing invocation
 # through a dedicated phase callback in a separate launcher below.
 import subprocess,sys,select,signal
 from pathlib import Path
 from storage_crash_support import proc
 base=tmp_path/'base';base.mkdir();path=stopped(base,native,fixture)
 launcher=Path(__file__).with_name('storage_crash_support.py');control=tmp_path/'child';control.mkdir()
 with (control/'stderr').open('xb') as err:
  p=subprocess.Popen([sys.executable,'-B',str(launcher),'child',str(control),str(native),'RECOVERY_INSPECTED',str(path)],stdout=subprocess.PIPE,stderr=err)
  try:
   assert select.select([p.stdout],[],[],15)[0];ready=json.loads(p.stdout.readline(8192));assert ready['pid']==p.pid
   before=files(path);out=rec.recover(path,native)
   assert out['status']=='ACTIVE_TRANSACTION' and out['reason']=='RECOVERY_ALREADY_ACTIVE' and files(path)==before
   # An unrelated/stale PID text is not used as an owner/death oracle.
   (path/'stale.pid').write_text(str(p.pid))
  finally:p.kill();assert p.wait(timeout=5)==-signal.SIGKILL;p.stdout.close()
 after=rec.recover(path,native);assert after['status']=='RECOVERED_PRIVATE'
 (control/'concurrency.json').write_text(json.dumps(dict(kind='REAL_PROCESS_KILL',case='RECOVERY_CONCURRENT_LOCK',ready=ready,competing=out,parent_exit=p.returncode,after=after),indent=2)+'\n')
