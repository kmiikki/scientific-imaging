"""EXP-6 actual FFV1; explicit synthetic-only publication, no camera."""
from pathlib import Path
import errno,hashlib,json,os,struct
import pytest
from storage_support import make_fixture,packets_for,pixels,command
from vrecorder.storage import ExperimentalStorageAdapter,PrivateOutput
from vrecorder import storage_publication as pub,storage_journal as j,storage_recovery as rec,storage_mkv as mkv

@pytest.fixture(scope='module')
def fixture(tmp_path_factory):return make_fixture(tmp_path_factory.mktemp('publication-input'),n=16)
@pytest.fixture
def native():
 p=Path(os.environ.get('VRECORDER_STORAGE_NATIVE','/missing'))
 if not p.is_file():pytest.skip('separate storage-native required')
 return p

def sha(p):
 with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def files(p):return {str(f.relative_to(p)):sha(f) for f in p.rglob('*') if f.is_file() and not f.is_symlink()}

def recording(tmp_path,native,fixture,pts=None,finish=True):
 path=tmp_path/'private';a=ExperimentalStorageAdapter(native).open(fixture['contract'],PrivateOutput.create(path),provenance='synthetic')
 pts=pts or [k*5000 for k in range(fixture['n'])]
 try:
  for p in packets_for(fixture,pts):a.accept(p,provenance='accepted_ffv1')
  a.stop()
  if finish:a.finish();a.verify()
 finally:a.close()
 owner=j.decode((path/'owner.json').read_bytes(),b'VRJ4OWNR',j.OWNER_LIMIT)
 approval=dict(uuid=owner['uuid'],expected_packets=fixture['n'],first_pts_us=pts[0],last_pts_us=pts[-1],complete=True,scope='explicit-experimental-accepted-packet-period')
 target=tmp_path/'public';target.mkdir();return path,target,approval

def publish(s,t,a,native,**kwargs):return pub.publish(s,t,'recording',native,approval=a,**kwargs)


def test_exp6_noreplace_actual_kernel(ext4_filesystem,tmp_path):
 df=pub.secure_dir(tmp_path)
 try:
  assert pub.filesystem(df)=='linux-ext4'
  (tmp_path/'a').write_bytes(b'one');(tmp_path/'b').write_bytes(b'two')
  with pytest.raises(OSError) as e:pub.rename_noreplace(df,'a',df,'b')
  assert e.value.errno==errno.EEXIST and (tmp_path/'a').read_bytes()==b'one' and (tmp_path/'b').read_bytes()==b'two'
  old=(tmp_path/'a').stat().st_ino;pub.rename_noreplace(df,'a',df,'new');assert (tmp_path/'new').stat().st_ino==old
 finally:os.close(df)


def test_exp6_full_publication_json_last_and_idempotent(ext4_filesystem,tmp_path,native,fixture):
 s,t,a=recording(tmp_path,native,fixture);before={n:sha(s/n) for n in ('video.private.mkv','packets.witness.bin')};ino=(s/'video.private.mkv').stat().st_ino;events=[]
 def phase(n,d):
  events.append((n,d))
  if n=='BEFORE_RENAME_METADATA':
   assert all((t/('recording'+ext)).is_file() for ext in ('.mkv','.pts','.witness'))
   assert not (t/'recording.json').exists()
   r=pub.inspect_publication(s,t,native);assert not r['success'] # active flock
 r=publish(s,t,a,native,phase=phase);assert r['success'],r
 assert (t/'recording.mkv').stat().st_ino==ino and not (s/'video.private.mkv').exists()
 assert sha(t/'recording.mkv')==before['video.private.mkv'] and sha(t/'recording.witness')==before['packets.witness.bin']
 assert len(list(tmp_path.rglob('video.private.mkv')))+len(list(tmp_path.rglob('recording.mkv')))==1
 assert pixels(t/'recording.mkv','yuv420p')==pixels(fixture['path'],'yuv420p')
 frame=command(['ffmpeg','-v','error','-ss','0.050','-threads','1','-i',t/'recording.mkv','-frames:v','1','-fps_mode','passthrough','-pix_fmt','yuv420p','-f','rawvideo','pipe:1']);size=64*48*3//2
 assert frame==pixels(fixture['path'],'yuv420p')[10*size:11*size]
 assert (t/'recording.pts').read_text().startswith('# timecode format v2\n0.000000\n5.000000\n')
 doc=json.loads((t/'recording.json').read_text());assert doc['session_status']=='completed' and doc['publication']['uuid']==a['uuid']
 assert doc['artifacts']['video']['sha256']==before['video.private.mkv'] and r['native_verification']['bad_count']==0
 names=[n for n,d in events];assert names.index('INTENT_DURABLE')<names.index('BEFORE_RENAME_VIDEO')
 assert names.index('AFTER_ARTIFACT_TARGET_DIRECTORY_SYNC')<names.index('BEFORE_COMMIT_STAGING_WRITE')<names.index('BEFORE_RENAME_METADATA')<names.index('AFTER_COMMIT_TARGET_DIRECTORY_SYNC')<names.index('BEFORE_ACK')
 b=files(tmp_path);again=publish(s,t,a,native);assert again['success'] and not again['changed'] and b==files(tmp_path)
 assert pub.inspect_publication(s,t,native)['success'] and files(tmp_path)==b
 assert pub.recover_publication(s,t,native)['success'] and files(tmp_path)==b


@pytest.mark.parametrize('role',pub.ORDER)
@pytest.mark.parametrize('kind',['file','directory','symlink','broken_symlink','same_bytes_foreign'])
def test_exp6_destination_conflicts_never_overwritten(ext4_filesystem,tmp_path,native,fixture,role,kind):
 s,t,a=recording(tmp_path,native,fixture);dest=t/('recording'+pub.SUFFIXES[role]);external=tmp_path/'other';external.write_bytes(b'user')
 if kind=='directory':dest.mkdir()
 elif kind in ('symlink','broken_symlink'):dest.symlink_to(external if kind=='symlink' else tmp_path/'missing')
 elif kind=='same_bytes_foreign' and role in ('video','witness'):dest.write_bytes((s/pub.SOURCES[role]).read_bytes())
 else:dest.write_bytes(b'user')
 old=(dest.lstat().st_ino,dest.lstat().st_mode);b=files(tmp_path);r=publish(s,t,a,native)
 assert not r['success'] and 'DESTINATION_EXISTS' in r['reason'],r
 assert (dest.lstat().st_ino,dest.lstat().st_mode)==old and files(tmp_path)==b


@pytest.mark.parametrize('fault',['hardlink','source_symlink','video_bad','witness_bad','witness_missing','approval_count','approval_uuid','approval_end','approval_absent','partial','recovered_private'])
def test_exp6_private_integrity_and_completeness(ext4_filesystem,tmp_path,native,fixture,fault):
 s,t,a=recording(tmp_path,native,fixture,finish=fault not in ('partial','recovered_private'))
 if fault in ('partial','recovered_private'):
  r=rec.recover(s,native);assert r['status']=='RECOVERED_PRIVATE',r
  if fault=='partial':
   # A valid recovered-partial result from actual uncertain suffix.
   # Use another stopped transaction with suffix before its first recovery.
   other=tmp_path/'other';other.mkdir();s,t,a=recording(other,native,fixture,finish=False)
   with (s/'video.private.mkv').open('ab') as f:f.write(b'uncertain')
   assert rec.recover(s,native)['status']=='RECOVERED_PARTIAL'
 if fault=='hardlink':os.link(s/'video.private.mkv',tmp_path/'alias')
 if fault=='source_symlink':
  v=s/'video.private.mkv';v.rename(s/'original');v.symlink_to(s/'original')
 if fault in ('video_bad','witness_bad'):
  p=s/('video.private.mkv' if fault=='video_bad' else 'packets.witness.bin')
  with p.open('r+b') as f:f.seek(-10,2);v=f.read(1);f.seek(-1,1);f.write(bytes([v[0]^1]))
 if fault=='witness_missing':(s/'packets.witness.bin').rename(s/'saved-witness')
 if fault=='approval_count':a['expected_packets']-=1
 if fault=='approval_uuid':a['uuid']='foreign'
 if fault=='approval_end':a['last_pts_us']+=1
 if fault=='approval_absent':a=None
 b=files(tmp_path);r=publish(s,t,a,native);assert not r['success'],r
 assert not (t/'recording.json').exists()
 # Initial preparation may retain only new owned bounded artifacts; media stays unchanged.
 assert all(sha(tmp_path/k)==v for k,v in b.items())


PHASES=['BEFORE_RENAME_VIDEO','AFTER_RENAME_VIDEO','AFTER_RENAME_WITNESS','AFTER_RENAME_PTS',
 'BEFORE_ARTIFACT_TARGET_DIRECTORY_SYNC','AFTER_ARTIFACT_TARGET_DIRECTORY_SYNC',
 'BEFORE_RENAME_METADATA','AFTER_RENAME_METADATA','BEFORE_COMMIT_TARGET_DIRECTORY_SYNC','AFTER_COMMIT_TARGET_DIRECTORY_SYNC','BEFORE_ACK']
@pytest.mark.parametrize('phase_name',PHASES)
def test_exp6_interruption_resume_and_readonly(ext4_filesystem,tmp_path,native,fixture,phase_name):
 s,t,a=recording(tmp_path,native,fixture);fired=[]
 def phase(n,d):
  if n==phase_name:fired.append(n);raise OSError(5,'controlled interruption')
 r=publish(s,t,a,native,phase=phase);assert fired and not r['success'],r
 b=files(tmp_path);inspection=pub.inspect_publication(s,t,native);assert files(tmp_path)==b
 assert inspection['status']==('PUBLICATION_COMMITTED' if phase_name=='BEFORE_ACK' else 'PUBLICATION_INCOMPLETE'),inspection
 out=pub.recover_publication(s,t,native);assert out['success'],out
 b=files(tmp_path);assert pub.recover_publication(s,t,native)['success'] and files(tmp_path)==b


@pytest.mark.parametrize('code',[28,122,5,13,1,27])
@pytest.mark.parametrize('point',['BEFORE_COMMIT_STAGING_WRITE','BEFORE_COMMIT_FILE_SYNC','BEFORE_ARTIFACT_TARGET_DIRECTORY_SYNC','BEFORE_COMMIT_TARGET_DIRECTORY_SYNC','BEFORE_PUBLICATION_JOURNAL_SYNC'])
def test_exp6_errno_and_fsync_fail_no_ack(ext4_filesystem,tmp_path,native,fixture,code,point):
 s,t,a=recording(tmp_path,native,fixture);fired=[]
 def phase(n,d):
  if n==point and not fired:fired.append(n);raise OSError(code,'injected')
 r=publish(s,t,a,native,phase=phase);assert fired and not r['success'] and r['errno']==code,r
 assert pub.recover_publication(s,t,native)['success']


@pytest.mark.parametrize('code',[errno.EXDEV,errno.EEXIST,errno.ENOSYS,errno.EOPNOTSUPP,errno.EACCES,errno.EIO])
def test_exp6_move_errors_no_copy_fallback(ext4_filesystem,tmp_path,native,fixture,monkeypatch,code):
 s,t,a=recording(tmp_path,native,fixture);before=sha(s/'video.private.mkv')
 def fail(*args):raise OSError(code,'injected renameat2')
 real=pub.rename_noreplace;monkeypatch.setattr(pub,'rename_noreplace',fail)
 r=publish(s,t,a,native);assert not r['success'] and r['errno']==code and sha(s/'video.private.mkv')==before and not (t/'recording.json').exists()
 monkeypatch.setattr(pub,'rename_noreplace',real);assert pub.recover_publication(s,t,native)['success']


@pytest.mark.parametrize('fault',['target_race','source_race','pts_missing','pts_corrupt','metadata_corrupt','uuid','generation','target_directory','unknown_fs','stale_intent'])
def test_exp6_races_and_corrupt_intent(tmp_path,native,fixture,monkeypatch,fault,request):
 if fault!='unknown_fs':request.getfixturevalue('ext4_filesystem')
 s,t,a=recording(tmp_path,native,fixture);oldvideo=sha(s/'video.private.mkv')
 if fault=='unknown_fs':
  monkeypatch.setattr(pub,'filesystem',lambda fd:(_ for _ in ()).throw(pub.Blocked('UNSUPPORTED_FILESYSTEM')))
  r=publish(s,t,a,native);assert not r['success'] and r['reason']=='UNSUPPORTED_FILESYSTEM';return
 def phase(n,d):
  if n=='BEFORE_RENAME_VIDEO':
   if fault=='target_race':(t/'recording.mkv').write_bytes(b'user race')
   elif fault=='source_race':
    p=s/'video.private.mkv';p.rename(s/'saved-video');p.write_bytes(b'replacement')
   raise OSError('stop before move') if fault not in ('target_race','source_race') else OSError('race stopped')
 r=publish(s,t,a,native,phase=phase);assert not r['success']
 if fault=='pts_missing':(s/'publication.pts').rename(s/'saved-pts')
 if fault=='pts_corrupt':(s/'publication.pts').write_bytes(b'wrong pts')
 if fault=='metadata_corrupt':(s/'publication.commit').write_bytes(b'{"session_status":"completed"}')
 if fault=='uuid':
  p=s/'publication.intent';d=j.decode(p.read_bytes(),b'VR6PLAN_',pub.INTENT_LIMIT,versions=(3,));d['uuid']='foreign';p.write_bytes(j.encode(d,b'VR6PLAN_',pub.INTENT_LIMIT,version=3))
 if fault=='generation':
  for p in (s/'publication.a',s/'publication.b'):
   try:d=j.decode(p.read_bytes(),pub.MAGIC,j.SLOT_SIZE,versions=(3,))
   except ValueError:continue
   d['generation']+=2;p.write_bytes(j.encode(d,pub.MAGIC,j.SLOT_SIZE,version=3))
 if fault=='target_directory':
  t.rename(tmp_path/'saved-public');t.mkdir()
 if fault=='stale_intent':
  a=dict(a,last_pts_us=a['last_pts_us']+1);r=publish(s,t,a,native);assert not r['success'] and 'STALE' in r['reason'];return
 b=files(tmp_path);out=pub.recover_publication(s,t,native);assert not out['success'],out
 assert files(tmp_path)==b and not (t/'recording.json').exists()
 if fault=='target_race':assert (t/'recording.mkv').read_bytes()==b'user race'


def test_exp6_short_write_and_actual_fsync_error(ext4_filesystem,tmp_path,native,fixture,monkeypatch):
 s,t,a=recording(tmp_path,native,fixture);real=os.pwrite;short=[]
 def partial(fd,data,offset):
  if len(data)>1 and not short:short.append(True);return real(fd,data[:1],offset)
  return real(fd,data,offset)
 monkeypatch.setattr(os,'pwrite',partial);r=publish(s,t,a,native);assert short and r['success'],r


@pytest.mark.parametrize('fps',[30,60,120,200])
def test_exp6_timestamp_profiles(ext4_filesystem,tmp_path,native,fixture,fps):
 pts=[k*1000000//fps for k in range(16)];pts[1]=1;pts[2]=1;pts[10:]=[p+1234567 for p in pts[10:]]
 s,t,a=recording(tmp_path,native,fixture,pts=pts);vsha=sha(s/'video.private.mkv');r=publish(s,t,a,native);assert r['success'],r
 assert sha(t/'recording.mkv')==vsha and [b['pts'] for b in mkv.blocks(t/'recording.mkv')]==pts
 assert (t/'recording.pts').read_bytes()==b'# timecode format v2\n'+b''.join(pub.pts_line(p) for p in pts)


def test_exp6_virtual_resource_budget():
 for fps in (30,60,120,200,1000):
  n=fps*86400;assert pub.publication_reserve(n)==pub.PUBLICATION_FIXED+32*n+64
 assert len(mkv.length(100_000_000_000,8))==8

@pytest.mark.parametrize('point',['BEFORE_COMMIT_FILE_SYNC','BEFORE_COMMIT_TARGET_DIRECTORY_SYNC','BEFORE_PUBLICATION_JOURNAL_SYNC'])
def test_exp6_actual_fsync_eio_replay(ext4_filesystem,tmp_path,native,fixture,monkeypatch,point):
 s,t,a=recording(tmp_path,native,fixture);real=os.fsync;armed=[];failed=[]
 def phase(n,d):
  if n==point and not failed:armed.append(True)
 def fsync(fd):
  if armed and not failed:failed.append(True);raise OSError(errno.EIO,'actual fsync wrapper EIO')
  return real(fd)
 monkeypatch.setattr(os,'fsync',fsync);r=publish(s,t,a,native,phase=phase);assert failed and not r['success'],r
 monkeypatch.setattr(os,'fsync',real);assert pub.recover_publication(s,t,native)['success']

@pytest.mark.parametrize('mode',['partial_error','zero'])
def test_exp6_actual_commit_partial_write_retry(ext4_filesystem,tmp_path,native,fixture,monkeypatch,mode):
 s,t,a=recording(tmp_path,native,fixture);real=os.pwrite;armed=[];wrote=[];failed=[]
 def phase(n,d):
  if n=='BEFORE_COMMIT_STAGING_WRITE':armed.append(True)
 def write(fd,data,offset):
  if armed and not wrote:wrote.append(True);return real(fd,data[:3],offset)
  if armed and not failed:
   failed.append(True)
   if mode=='zero':return 0
   raise OSError(errno.ENOSPC,'actual short commit write')
  return real(fd,data,offset)
 monkeypatch.setattr(os,'pwrite',write);r=publish(s,t,a,native,phase=phase);assert failed and not r['success'] and not (t/'recording.json').exists(),r
 monkeypatch.setattr(os,'pwrite',real);assert pub.recover_publication(s,t,native)['success']


def test_exp6_live_target_race_hits_real_noreplace(ext4_filesystem,tmp_path,native,fixture):
 s,t,a=recording(tmp_path,native,fixture);raced=[]
 def phase(n,d):
  if n=='BEFORE_RENAME_VIDEO':(t/'recording.mkv').write_bytes(b'user race');raced.append(True)
 r=publish(s,t,a,native,phase=phase);assert raced and not r['success'] and (t/'recording.mkv').read_bytes()==b'user race'
 assert not (t/'recording.json').exists()


def test_exp6_symlink_parent_and_target_hardlink(ext4_filesystem,tmp_path,native,fixture):
 s,t,a=recording(tmp_path,native,fixture);link=tmp_path/'alias-public';link.symlink_to(t,target_is_directory=True)
 assert not publish(s,link,a,native)['success']
 def phase(n,d):
  if n=='AFTER_RENAME_VIDEO':os.link(t/'recording.mkv',tmp_path/'external-alias');raise OSError('interrupt with alias')
 assert not publish(s,t,a,native,phase=phase)['success']
 b=files(tmp_path);assert not pub.recover_publication(s,t,native)['success'] and files(tmp_path)==b


def test_exp6_atomic_race_inside_rename_boundary(ext4_filesystem,tmp_path,native,fixture,monkeypatch):
 s,t,a=recording(tmp_path,native,fixture);real=pub.rename_noreplace;hit=[]
 def race(sf,source,tf,target):
  if target=='recording.mkv':
   fd=os.open(target,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600,dir_fd=tf)
   try:os.write(fd,b'user-created-after-last-check')
   finally:os.close(fd)
   hit.append(True)
  return real(sf,source,tf,target)
 monkeypatch.setattr(pub,'rename_noreplace',race);r=publish(s,t,a,native)
 assert hit and not r['success'] and r['errno']==errno.EEXIST and (t/'recording.mkv').read_bytes()==b'user-created-after-last-check'
 assert (s/'video.private.mkv').exists() and not (t/'recording.json').exists()


def test_exp6_real_cross_device_is_readonly_rejected(ext4_filesystem,tmp_path,native,fixture):
 s,t,a=recording(tmp_path,native,fixture);other=Path('/dev/shm')
 if not other.is_dir() or other.stat().st_dev==s.stat().st_dev:pytest.skip('no different device directory available')
 b=files(tmp_path);r=publish(s,other,a,native)
 assert not r['success'] and r['reason']=='PUBLICATION_CROSS_DEVICE_UNSUPPORTED' and files(tmp_path)==b


def test_exp6_before_commit_changed_evidence_blocks_marker(ext4_filesystem,tmp_path,native,fixture):
 s,t,a=recording(tmp_path,native,fixture)
 def phase(n,d):
  if n=='BEFORE_RENAME_METADATA':(t/'recording.pts').write_bytes(b'changed')
 r=publish(s,t,a,native,phase=phase);assert not r['success'] and not (t/'recording.json').exists()


@pytest.mark.parametrize('suffix',['.publication','publication.intent','publication.pts','publication.commit','publication.a','publication.b'])
def test_exp6_existing_internal_reservation_never_replaced(ext4_filesystem,tmp_path,native,fixture,suffix):
 s,t,a=recording(tmp_path,native,fixture);p=t/'.recording.publication' if suffix=='.publication' else s/suffix;p.write_bytes(b'user-owned-existing')
 b=sha(p);ino=p.stat().st_ino;r=publish(s,t,a,native)
 assert not r['success'] and sha(p)==b and p.stat().st_ino==ino and not (t/'recording.json').exists()


def test_exp6_corrupt_actual_ffv1_payload_blocks_publication(ext4_filesystem,tmp_path,native,fixture):
 s,t,a=recording(tmp_path,native,fixture);v=s/'video.private.mkv';block=next(mkv.blocks(v))
 with v.open('r+b') as f:
  f.seek(block['payload']+min(10,block['size']-1));b=f.read(1);f.seek(-1,1);f.write(bytes([b[0]^1]))
 before=files(tmp_path);r=publish(s,t,a,native)
 assert not r['success'] and not (t/'recording.json').exists() and files(tmp_path)==before


@pytest.mark.parametrize('role',pub.ORDER)
def test_exp6_resume_rejects_identical_foreign_inode(ext4_filesystem,tmp_path,native,fixture,role):
 s,t,a=recording(tmp_path,native,fixture)
 def phase(n,d):
  if n==('AFTER_RENAME_METADATA' if role=='metadata' else 'BEFORE_RENAME_METADATA'):raise OSError('controlled stop')
 assert not publish(s,t,a,native,phase=phase)['success']
 dest=t/('recording'+pub.SUFFIXES[role]);data=dest.read_bytes();dest.rename(t/('saved'+pub.SUFFIXES[role]));dest.write_bytes(data)
 before=files(tmp_path);r=pub.recover_publication(s,t,native)
 assert not r['success'] and files(tmp_path)==before and dest.read_bytes()==data


def test_exp6_publication_schema3_not_legacy_journal():
 d=dict(schema=3,uuid='test',generation=1,state=pub.STATES[0],intent_sha256='0'*64)
 raw=j.encode(d,pub.MAGIC,j.SLOT_SIZE,version=3)
 with pytest.raises(ValueError):j.decode(raw,pub.MAGIC,j.SLOT_SIZE)
 assert j.decode(raw,pub.MAGIC,j.SLOT_SIZE,versions=(3,))==d


@pytest.mark.parametrize('kind',['latest_torn','both_bad'])
def test_exp6_publication_torn_journal_safety(ext4_filesystem,tmp_path,native,fixture,kind):
 s,t,a=recording(tmp_path,native,fixture)
 def phase(n,d):
  if n=='BEFORE_RENAME_METADATA':raise OSError('stopped after commit prepared')
 assert not publish(s,t,a,native,phase=phase)['success']
 if kind=='latest_torn':
  p=s/'publication.a';b=p.read_bytes();p.write_bytes(b[:40]+bytes(j.SLOT_SIZE-40))
 else:
  for n in ('publication.a','publication.b'):(s/n).write_bytes(b'bad'+bytes(j.SLOT_SIZE-3))
 before=files(tmp_path);r=pub.inspect_publication(s,t,native);assert files(tmp_path)==before
 if kind=='latest_torn':
  assert pub.recover_publication(s,t,native)['success']
 else:
  # Neither checksummed journal generation is readable; retain evidence and block.
  out=pub.recover_publication(s,t,native)
  assert not out['success'] and files(tmp_path)==before,out


def test_exp6_metadata_rename_syscall_eio_retry(ext4_filesystem,tmp_path,native,fixture,monkeypatch):
 s,t,a=recording(tmp_path,native,fixture);real=pub.rename_noreplace
 def move(sf,src,tf,dst):
  if dst.endswith('.json'):raise OSError(errno.EIO,'metadata rename EIO')
  return real(sf,src,tf,dst)
 monkeypatch.setattr(pub,'rename_noreplace',move);r=publish(s,t,a,native)
 assert not r['success'] and r['errno']==errno.EIO and not (t/'recording.json').exists() and (t/'recording.mkv').exists()
 monkeypatch.setattr(pub,'rename_noreplace',real);assert pub.recover_publication(s,t,native)['success']



def test_native_result_reused_only_inside_one_freshly_hashed_transaction(ext4_filesystem,tmp_path,native,fixture,monkeypatch):
 s,t,a=recording(tmp_path,native,fixture);real=rec.native_verify;calls=[]
 def counted(*args,**kwargs):calls.append(1);return real(*args,**kwargs)
 monkeypatch.setattr(rec,'native_verify',counted)
 r=publish(s,t,a,native);assert r['success'],r
 assert len(calls)==2  # Independent capture/WAL preflight + actual final MKV.
 assert r['metrics']['NATIVE_VALIDATION']['count']==1 and r['metrics']['NATIVE_VALIDATION']['reused']==3
 assert pub.inspect_publication(s,t,native)['success'] and len(calls)==3
 assert pub.recover_publication(s,t,native)['success'] and len(calls)==4
 assert publish(s,t,a,native)['success'] and len(calls)==5


@pytest.mark.parametrize('role',['video','witness','pts'])
@pytest.mark.parametrize('fault',['same_inode_same_size_restored_mtime','new_inode_same_bytes','truncate'])
def test_warm_native_result_cannot_approve_changed_artifact(ext4_filesystem,tmp_path,native,fixture,role,fault):
 s,t,a=recording(tmp_path,native,fixture);fired=[]
 def phase(name,detail):
  if name!='INTENT_DURABLE':return
  # Native validation was completed in prepare; this is before examine/moves.
  path=s/pub.SOURCES[role];old=path.stat();fired.append(True)
  if fault=='new_inode_same_bytes':
   saved=path.with_name(path.name+'.retained');path.rename(saved);path.write_bytes(saved.read_bytes())
   assert path.stat().st_ino!=old.st_ino
  elif fault=='truncate':
   with path.open('r+b') as f:f.truncate(old.st_size-1)
  else:
   with path.open('r+b') as f:
    f.seek(-1,2);b=f.read(1);f.seek(-1,1);f.write(bytes([b[0]^1]))
   os.utime(path,ns=(old.st_atime_ns,old.st_mtime_ns));assert path.stat().st_size==old.st_size and path.stat().st_mtime_ns==old.st_mtime_ns
 r=publish(s,t,a,native,phase=phase);assert fired and not r['success'],r
 assert not (t/'recording.json').exists()
 assert not pub.inspect_publication(s,t,native)['success']
 assert not pub.recover_publication(s,t,native)['success']


def test_native_result_not_issued_if_bytes_change_during_decode(ext4_filesystem,tmp_path,native,fixture,monkeypatch):
 s,t,a=recording(tmp_path,native,fixture);real=rec.native_verify;calls=[]
 def change_after_decode(*args,**kwargs):
  result=real(*args,**kwargs);calls.append(True)
  # First call is rec.analyzed's virtual-prefix check; second is the cache issuer.
  if len(calls)==2:
   with (s/'video.private.mkv').open('r+b') as f:f.seek(-1,2);b=f.read(1);f.seek(-1,1);f.write(bytes([b[0]^1]))
  return result
 monkeypatch.setattr(rec,'native_verify',change_after_decode)
 r=publish(s,t,a,native);assert not r['success'] and len(calls)==2,r
 assert 'ARTIFACT_CHANGED_DURING_NATIVE_VERIFICATION' in r['reason'] and not (t/'recording.json').exists()
