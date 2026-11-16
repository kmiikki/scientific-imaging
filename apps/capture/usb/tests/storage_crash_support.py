"""Phase-synchronized EXP-5 subprocess harness. Signals only owned exact PIDs."""
from pathlib import Path
import ctypes,json,os,select,signal,subprocess,sys,threading,time

# Direct subprocess entry points need the source-relative application root.
if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def proc(pid):
 try:
  raw=Path(f'/proc/{pid}/stat').read_text();fields=raw[raw.rfind(')')+2:].split()
  return dict(pid=pid,ppid=int(fields[1]),start=int(fields[19]),cmd=Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0'))
 except (OSError,ValueError):return None


def run_kill(root,native,case,*,recovery_directory=None):
 # Reap only these explicitly tracked descendants after their parent exits.
 if ctypes.CDLL(None,use_errno=True).prctl(36,1,0,0,0):raise OSError(ctypes.get_errno(),'PR_SET_CHILD_SUBREAPER')
 root.mkdir();argv=[sys.executable,'-B',str(Path(__file__).resolve()),'child',str(root),str(native),case]
 if recovery_directory is not None:argv.append(str(recovery_directory))
 (root/'command.json').write_text(json.dumps(argv))
 with (root/'child.stderr').open('xb') as err:
  p=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=err,bufsize=0,start_new_session=True)
  ready=None;owned=[]
  try:
   if not select.select([p.stdout],[],[],15)[0]:raise AssertionError('phase timeout: '+case)
   line=p.stdout.readline(8192);(root/'ready.json').write_bytes(line);ready=json.loads(line)
   assert ready['stage']==case and ready['pid']==p.pid,ready
   for child in ready['children']:
    now=proc(child['pid'])
    assert now and now['ppid']==p.pid and now['start']==child['start'],('not owned',child,now)
    assert os.fsencode(str(native)) in now['cmd'],now
    owned.append(child)
   # Freeze exact owned native children, then SIGKILL the blocked adapter. No
   # process-group signals, name matching or random timing-based kill guesses.
   for child in owned:
    now=proc(child['pid'])
    if now and now['start']==child['start']:os.kill(child['pid'],signal.SIGSTOP)
   p.kill();parent_exit=p.wait(timeout=5)
   exits=[]
   for child in owned:
    now=proc(child['pid'])
    if now and now['start']==child['start']:os.kill(child['pid'],signal.SIGKILL)
    try:
     waited,status=os.waitpid(child['pid'],0);exits.append(dict(pid=waited,exitcode=os.waitstatus_to_exitcode(status)))
    except ChildProcessError:exits.append(dict(pid=child['pid'],exitcode=None))
   assert parent_exit==-signal.SIGKILL,parent_exit
   result=dict(case=case,kind='REAL_PROCESS_KILL',phase_observed=True,ready=ready,parent_exit=parent_exit,native_exits=exits)
   (root/'kill-result.json').write_text(json.dumps(result,indent=2)+'\n')
   return Path(ready['private']),result
  finally:
   if p.poll() is None:p.kill();p.wait(timeout=5)
   for child in owned:
    now=proc(child['pid'])
    if now and now['start']==child['start']:
     try:os.kill(child['pid'],signal.SIGKILL);os.waitpid(child['pid'],0)
     except (ProcessLookupError,ChildProcessError):pass
   p.stdout.close()


def child(root,native,case,recovery_directory=None):
 from storage_support import make_fixture,packets_for
 from vrecorder.storage import ExperimentalStorageAdapter,PrivateOutput
 from vrecorder import storage_mkv as mkv,storage_recovery as rec
 a=None;counter=0;jstate=None;jgen=0
 def ready():
  actors=[]
  if a:
   for p in (a.source,a.writer):
    if p and p.poll() is None:
     info=proc(p.pid)
     if info:actors.append(dict(pid=p.pid,start=info['start']))
  private=Path(recovery_directory) if recovery_directory else a.transaction.directory
  out=dict(stage=case,pid=os.getpid(),uuid=a.durable.owner['uuid'] if a else __import__('vrecorder.storage_journal',fromlist=['decode']).decode((private/'owner.json').read_bytes(),b'VRJ4OWNR',16384)['uuid'],private=str(private),children=actors,
           journal_generation=a.durable.last['generation'] if a else None,checkpoint_packets=a.durable.last['durable_checkpoint_packets'] if a else None)
  print(json.dumps(out),flush=True)
  if not threading.Event().wait(25):raise TimeoutError('test controller did not kill blocked phase')
 def phase(name,data):
  nonlocal counter,jstate,jgen
  if name=='BEFORE_JOURNAL_WRITE':jstate=data['state'];jgen=data['generation']
  if name=='AFTER_CUES_WRITE':counter+=1
  match={
   'RECORDING_AFTER_VIDEO_SYNC':name=='AFTER_VIDEO_SYNC',
   'RECORDING_AFTER_WITNESS_SYNC':name=='AFTER_WITNESS_SYNC',
   'RECORDING_BEFORE_JOURNAL_SYNC':name=='BEFORE_JOURNAL_SYNC' and jstate=='RECORDING' and jgen>2,
   'RECORDING_AFTER_JOURNAL_SYNC':name=='AFTER_JOURNAL_SYNC' and jstate=='RECORDING' and jgen>2,
   'STOPPING_BEFORE_FINAL_CLUSTER':name=='STOPPING',
   'STOPPING_AFTER_FINAL_CLUSTER':name=='STOPPED',
   'BEFORE_CUES_APPEND':name=='BEFORE_CUES_WRITE',
   'BEFORE_CUES_SIZE':name=='BEFORE_CUES_WRITE',
   'DURING_CUES_APPEND':name=='AFTER_CUES_WRITE' and counter==2,
   'CUES_MIDDLE':name=='AFTER_CUES_WRITE' and counter==3,
   'CUES_LAST_POINT':name=='AFTER_CUES_WRITE' and counter==5,
   'AFTER_CUES_APPEND':name=='index_appended',
   'BEFORE_WAL_SYNC':name=='BEFORE_WAL_SYNC',
   'AFTER_WAL_SYNC':name=='AFTER_WAL_SYNC',
   'BEFORE_HEADER_PATCH':name=='BEFORE_HEADER_WRITE',
   'DURING_HEADER_PATCH':name=='AFTER_HEADER_WRITE',
   'AFTER_HEADER_PATCH':name=='header_patched',
   'BEFORE_SEALED':name=='BEFORE_SEALED',
   'AFTER_SEALED':name=='AFTER_SEALED',
   'BEFORE_VALIDATED_PRIVATE':name=='BEFORE_JOURNAL_WRITE' and data.get('state')=='VALIDATED_PRIVATE',
   'AFTER_VALIDATED_PRIVATE':name=='JOURNAL_ACCEPTED' and data.get('state')=='VALIDATED_PRIVATE',
  }
  if case==name and case.startswith('RECOVERY_'):ready()
  if match.get(case,False):ready()
 if recovery_directory:
  out=rec.recover(recovery_directory,native,phase=phase);raise RuntimeError('recovery failed to reach phase: '+str(out))
 f=make_fixture(root,n=40)
 recording=case.startswith('RECORDING_')
 a=ExperimentalStorageAdapter(native,phase=phase,checkpoint_interval=60,checkpoint_bytes=4096 if recording and case!='RECORDING_BEFORE_CHECKPOINT' else 64*1024**2).open(f['contract'],PrivateOutput.create(root/'private'),provenance='synthetic')
 for p in packets_for(f,[0,1,2,5,9]+[k*5000 for k in range(5,40)]):a.accept(p,provenance='accepted_ffv1')
 if case=='RECORDING_BEFORE_CHECKPOINT':
  deadline=time.monotonic()+5
  while True:
   try:
    if next(mkv.blocks(a.transaction.video),None) is not None:break
   except (ValueError,OSError):pass
   if time.monotonic()>deadline:raise TimeoutError('no naturally closed Cluster')
   threading.Event().wait(.005)
  assert a.durable.last['durable_checkpoint_packets']==0;ready()
 if not recording:
  # Stage is STOPPING, but require an observed existing complete Cluster so
  # the experiment tests final-Cluster interruption rather than empty startup.
  deadline=time.monotonic()+5
  while True:
   try:
    if next(mkv.blocks(a.transaction.video),None) is not None:break
   except (ValueError,OSError):pass
   if time.monotonic()>deadline:raise TimeoutError('no complete Cluster before stop')
   threading.Event().wait(.005)
 if recording:
  threading.Event().wait(12)
  raise RuntimeError('recording checkpoint phase not reached: '+case)
 a.stop();a.finish();a.verify();a.close();raise RuntimeError('phase not reached: '+case)


if __name__=='__main__':child(Path(sys.argv[2]),Path(sys.argv[3]),sys.argv[4],Path(sys.argv[5]) if len(sys.argv)>5 else None)
