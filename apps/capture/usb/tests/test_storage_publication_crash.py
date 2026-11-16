"""Real EXP-6 SIGKILL and cross-process flock validation."""
from pathlib import Path
import json,os
import pytest
from test_storage_publication import recording,files,fixture,native,PHASES,publish
from storage_publication_support import launch,kill_owned
from vrecorder import storage_publication as pub

@pytest.mark.parametrize('case',PHASES)
def test_exp6_real_publication_sigkill(ext4_filesystem,tmp_path,native,fixture,case):
 s,t,a=recording(tmp_path,native,fixture);root=tmp_path/'kill';p,ready=launch(root,s,t,native,case,a)
 try:e=kill_owned(p,ready,root)
 finally:
  if p.poll() is None:p.kill();p.wait(timeout=5);p.stdout.close()
 before=files(tmp_path);r=pub.inspect_publication(s,t,native);assert files(tmp_path)==before
 assert r['status']==('PUBLICATION_COMMITTED' if case=='BEFORE_ACK' else 'PUBLICATION_INCOMPLETE'),r
 out=pub.recover_publication(s,t,native);assert out['success'],out
 before=files(tmp_path);again=pub.recover_publication(s,t,native);assert again['success'] and not again['changed'] and files(tmp_path)==before
 (tmp_path/'outcome.json').write_text(json.dumps(dict(inspection=r,recovery=out,second=again),indent=2)+'\n')


def test_exp6_concurrent_same_transaction_lock_and_stale_pid(ext4_filesystem,tmp_path,native,fixture):
 s,t,a=recording(tmp_path,native,fixture);root=tmp_path/'kill';p,ready=launch(root,s,t,native,'BEFORE_RENAME_VIDEO',a)
 try:
  before=files(s);r=pub.recover_publication(s,t,native)
  assert not r['success'] and r['reason']=='PUBLICATION_ALREADY_ACTIVE' and files(s)==before
  (s/'stale.pid').write_text(str(p.pid));kill_owned(p,ready,root)
 finally:
  if p.poll() is None:p.kill();p.wait(timeout=5);p.stdout.close()
 assert pub.recover_publication(s,t,native)['success']
 (tmp_path/'concurrency.json').write_text(json.dumps(dict(competing=r,lock_released_after_kill=True)))


def test_exp6_two_transactions_same_name_real_processes(ext4_filesystem,tmp_path,native,fixture):
 one=tmp_path/'one';two=tmp_path/'two';one.mkdir();two.mkdir();s,t,a=recording(one,native,fixture);s2,t2,a2=recording(two,native,fixture)
 root=tmp_path/'kill';p,ready=launch(root,s,t,native,'BEFORE_RENAME_VIDEO',a)
 try:
  before=files(t);r=publish(s2,t,a2,native);assert not r['success'] and 'DESTINATION_EXISTS' in r['reason'] and files(t)==before
  kill_owned(p,ready,root)
 finally:
  if p.poll() is None:p.kill();p.wait(timeout=5);p.stdout.close()
 assert pub.recover_publication(s,t,native)['success']
 assert not pub.publish(s2,t,'recording',native,approval=a2)['success']
 (tmp_path/'concurrency.json').write_text(json.dumps(dict(competing=r,only_first_committed=True)))
