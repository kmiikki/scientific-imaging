"""EXP-6 barriers reuse EXP-5's exact-PID/proc identity helper, no group kills."""
from pathlib import Path
import json,os,select,signal,subprocess,sys,threading

# Direct subprocess entry points need the source-relative application root.
if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from storage_crash_support import proc

def launch(root,source,target,native,case,approval=None):
 root.mkdir();argv=[sys.executable,'-B',str(Path(__file__).resolve()),str(root),str(source),str(target),str(native),case]
 if approval is not None:
  (root/'approval.json').write_text(json.dumps(approval));argv.append(str(root/'approval.json'))
 (root/'command.json').write_text(json.dumps(argv))
 err=(root/'stderr').open('xb');p=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=err,bufsize=0,start_new_session=True);err.close()
 try:
  assert select.select([p.stdout],[],[],20)[0],('barrier timeout',case)
  line=p.stdout.readline(8192);(root/'ready.json').write_bytes(line);ready=json.loads(line)
  now=proc(p.pid);assert ready['pid']==p.pid and ready['phase']==case and now['start']==ready['start'] and now['ppid']==os.getpid()
  assert os.fsencode(str(Path(__file__).resolve())) in now['cmd']
  return p,ready
 except BaseException:
  if p.poll() is None:p.kill();p.wait(timeout=5)
  p.stdout.close();raise

def kill_owned(p,ready,root):
 now=proc(p.pid);assert now and now['ppid']==os.getpid() and now['start']==ready['start']
 # Native read-only verifier has completed before every publication barrier.
 children=Path(f'/proc/{p.pid}/task/{p.pid}/children').read_text().split();assert not children,children
 p.kill();code=p.wait(timeout=5);p.stdout.close();assert code==-signal.SIGKILL
 result=dict(kind='REAL_PROCESS_KILL',phase=ready['phase'],pid=p.pid,start=ready['start'],exit=code,ready=ready,no_children_at_barrier=True)
 (root/'kill-result.json').write_text(json.dumps(result,indent=2)+'\n');return result

def child(root,source,target,native,case,approval=None):
 from vrecorder import storage_publication as pub
 def phase(n,d):
  if n==case:
   state=proc(os.getpid());print(json.dumps(dict(pid=os.getpid(),start=state['start'],phase=n,details=d)),flush=True)
   if not threading.Event().wait(25):raise TimeoutError('test controller did not kill blocked publication')
 if approval is None:r=pub.recover_publication(source,target,native,phase=phase)
 else:r=pub.publish(source,target,'recording',native,approval=json.loads(approval.read_text()),phase=phase)
 raise RuntimeError('publication did not stop at '+case+': '+str(r))

if __name__=='__main__':child(*map(Path,sys.argv[1:5]),sys.argv[5],Path(sys.argv[6]) if len(sys.argv)>6 else None)
