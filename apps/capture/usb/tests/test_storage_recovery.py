"""EXP-5 actual small FFV1 transactions; no camera, network or real ENOSPC."""
from pathlib import Path
from dataclasses import replace
import base64,hashlib,json,os,struct
import pytest
from storage_support import make_fixture,packets_for,command,pixels
from vrecorder.storage import ExperimentalStorageAdapter,PrivateOutput
from vrecorder import storage_recovery as rec,storage_journal as j,storage_mkv as mkv


@pytest.fixture(scope='module')
def fixture(tmp_path_factory):return make_fixture(tmp_path_factory.mktemp('recovery-input'),n=40)

@pytest.fixture
def native():
 p=Path(os.environ.get('VRECORDER_STORAGE_NATIVE','/nonexistent'))
 if not p.is_file():pytest.skip('build separate storage native')
 return p


def sha(p):
 with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def files(path):return {str(p.relative_to(path)):sha(p) for p in path.rglob('*') if p.is_file() and not p.is_symlink()}


def stopped(tmp_path,native,fixture,stage=None):
 def phase(n,d):
  if n==stage:raise OSError('controlled interrupted '+stage)
 a=ExperimentalStorageAdapter(native,phase=phase).open(fixture['contract'],PrivateOutput.create(tmp_path/'private'),provenance='synthetic')
 for p in packets_for(fixture,[0,1,2,5,9]+[5000*k for k in range(5,40)]):a.accept(p,provenance='accepted_ffv1')
 a.stop()
 if stage:
  with pytest.raises(OSError):a.finish()
 a.close();return a.transaction.directory


@pytest.mark.parametrize('stage',[None,'finalization_prepared','index_appended','header_patched','AFTER_HEADER_WRITE','BEFORE_WAL_SYNC','BEFORE_CUES_WRITE','AFTER_CUES_WRITE'])
def test_exp5_wal_forward_real_video_and_idempotence(tmp_path,native,fixture,stage):
 path=stopped(tmp_path,native,fixture,stage);before=files(path)
 r=rec.inspect(path,native);assert r['recovery_possible'],r
 assert files(path)==before
 out=rec.recover(path,native);assert out['status']=='RECOVERED_PRIVATE',out
 after=files(path);second=rec.recover(path,native)
 assert second['status']==out['status'] and not second['repair_performed'] and files(path)==after
 assert second['latest_generation']==out['latest_generation']
 assert mkv.check(path/'video.private.mkv',path/'packets.witness.bin')['packets']==40
 assert mkv.verify_index(path/'video.private.mkv')==4
 assert pixels(path/'video.private.mkv','yuv420p')==pixels(fixture['path'],'yuv420p')


def test_exp5_active_owner_and_clean_private(tmp_path,native,fixture):
 a=ExperimentalStorageAdapter(native).open(fixture['contract'],PrivateOutput.create(tmp_path/'private'),provenance='fixture')
 try:
  assert rec.inspect(a.transaction.directory,native)['status']=='ACTIVE_TRANSACTION'
  assert rec.recover(a.transaction.directory,native)['reason']=='RECOVERY_ALREADY_ACTIVE'
  for p in packets_for(fixture):a.accept(p,provenance='accepted_ffv1')
  a.stop();a.finish();a.verify()
 finally:a.close()
 before=files(a.transaction.directory);r=rec.recover(a.transaction.directory,native)
 assert r['status']=='CLEAN_PRIVATE' and not r['repair_performed'] and before==files(a.transaction.directory)


@pytest.mark.parametrize('stage',['RECOVERY_UNDO_COMPLETE','RECOVERY_AFTER_CUES_WRITE','RECOVERY_AFTER_HEADER_WRITE','RECOVERY_AFTER_WITNESS_FOOTER','RECOVERY_BEFORE_VALIDATION'])
def test_exp5_recovery_interrupted_retry(tmp_path,native,fixture,stage):
 path=stopped(tmp_path,native,fixture,'AFTER_HEADER_WRITE' if stage=='RECOVERY_UNDO_COMPLETE' else None)
 if stage=='RECOVERY_AFTER_WITNESS_FOOTER':
  w=path/'packets.witness.bin'
  with w.open('r+b') as f:f.truncate(w.stat().st_size-48)
 fired=[False]
 def phase(n,d):
  if n==stage and not fired[0]:fired[0]=True;raise OSError('interrupted recovery')
 first=rec.recover(path,native,phase=phase);assert fired[0] and first['status']=='RECOVERY_BLOCKED',first
 second=rec.recover(path,native);assert second['status'] in ('RECOVERED_PRIVATE','RECOVERED_PARTIAL'),second
 after=files(path);third=rec.recover(path,native)
 assert not third['repair_performed'] and files(path)==after and third['latest_generation']==second['latest_generation']


def test_exp5_stale_inspection_rejected(tmp_path,native,fixture):
 path=stopped(tmp_path,native,fixture);r=rec.inspect(path,native)
 with (path/'packets.witness.bin').open('ab') as f:f.write(b'extra')
 before=files(path);out=rec.recover(path,native,expected_fingerprint=r['fingerprint'])
 assert out['status']=='RECOVERY_BLOCKED' and out['reason']=='INSPECTION_RESULT_STALE' and files(path)==before


def journals(path):
 docs=[]
 for name in ('journal.a','journal.b'):
  try:
   raw=(path/name).read_bytes();d=j.decode(raw,versions=(1,2));docs.append((d['generation'],name,d))
  except ValueError:pass
 return sorted(docs)


@pytest.mark.parametrize('kind',['new_checksum','both_bad','uuid','generation','transition','count','witness_profile'])
def test_exp5_journal_and_checkpoint_claims(tmp_path,native,fixture,kind):
 path=stopped(tmp_path,native,fixture);docs=journals(path);_,name,d=docs[-1];p=path/name
 if kind=='new_checksum':
  b=p.read_bytes();p.write_bytes(b[:60]+bytes([b[60]^1])+b[61:])
 elif kind=='both_bad':
  for name in ('journal.a','journal.b'):(path/name).write_bytes(b'bad')
 else:
  if kind=='uuid':d['uuid']='12345678-1234-1234-1234-123456789012'
  if kind=='generation':d['generation']+=4
  if kind=='transition':d.update(state='RESERVED',received_packets=0,encoded_packets=0,witness_written_packets=0,mux_written_packets=0,durable_checkpoint_packets=0,video_offset=0,cluster_end=0,witness_offset=0)
  if kind=='count':d.update(durable_checkpoint_packets=1,witness_offset=d['witness_header_bytes']+56)
  if kind=='witness_profile':d['witness_header_sha256']='0'*64
  p.write_bytes(j.encode(d))
 before=files(path);r=rec.inspect(path,native);assert files(path)==before
 if kind in ('both_bad','uuid','generation','transition'):
  assert r['status'] in ('CORRUPT_EVIDENCE','OWNERSHIP_CONFLICT'),r
  assert not r['recovery_possible']
  out=rec.recover(path,native);assert out['status'] in ('CORRUPT_EVIDENCE','OWNERSHIP_CONFLICT') and files(path)==before
 else:
  assert r['recovery_possible'],r
  if kind in ('count','witness_profile'):assert r['rejected_checkpoints'] and r['prospective_status']=='RECOVERED_PARTIAL'
  assert rec.recover(path,native)['status'] in ('RECOVERED_PRIVATE','RECOVERED_PARTIAL')


@pytest.mark.parametrize('tailkind',['video_packet','witness_record','witness_behind','extra_video','witness_ahead'])
def test_exp5_partial_tail_saved_without_payload_rewrite(tmp_path,native,fixture,tailkind):
 path=stopped(tmp_path,native,fixture);v=path/'video.private.mkv';w=path/'packets.witness.bin'
 if tailkind=='video_packet':
  with v.open('r+b') as f:f.truncate(v.stat().st_size-100)
 if tailkind in ('witness_record','witness_behind'):
  wh=journals(path)[-1][2]['witness_header_bytes'];n=39 if tailkind=='witness_record' else 20
  with w.open('r+b') as f:f.truncate(wh+56*n+(28 if tailkind=='witness_record' else 0))
 if tailkind=='extra_video':
  with v.open('ab') as f:f.write(b'uncertain video bytes')
 if tailkind=='witness_ahead':
  with w.open('ab') as f:f.write(b'uncertain witness bytes')
 original_v=v.read_bytes();original_w=w.read_bytes();before=files(path)
 r=rec.inspect(path,native);assert r['recovery_possible'] and r['prospective_status']=='RECOVERED_PARTIAL',r
 assert before==files(path)
 result=rec.recover(path,native);assert result['status']=='RECOVERED_PARTIAL',result
 p=j.decode((path/'recovery.plan').read_bytes(),b'VR5PLAN_',rec.PLAN_LIMIT)
 tail=(path/'recovery.tail').read_bytes();m=j.decode(tail[:rec.TAIL_HEADER],b'VR5TAIL_',rec.TAIL_HEADER)
 assert tail[rec.TAIL_HEADER:rec.TAIL_HEADER+m['video_bytes']]==original_v[m['video_offset']:m['video_offset']+m['video_bytes']]
 assert tail[rec.TAIL_HEADER+m['video_bytes']:]==original_w[m['witness_offset']:m['witness_offset']+m['witness_bytes']]
 start=len(base64.b64decode(j.decode((path/'recovery.undo').read_bytes(),b'VRJ4UNDO',j.WAL_LIMIT)['before']))
 assert v.read_bytes()[start:p['video_end']]==original_v[start:p['video_end']]
 assert w.read_bytes()[:m['witness_offset']]==original_w[:m['witness_offset']]
 assert result['payload_rewrite_bytes']==0
 after=files(path);again=rec.recover(path,native);assert again['status']=='RECOVERED_PARTIAL' and not again['repair_performed'] and after==files(path)


def test_exp5_valid_tail_beyond_checkpoint_retained(tmp_path,native,fixture):
 path=stopped(tmp_path,native,fixture);v=path/'video.private.mkv';t=mkv.topology(v)
 with v.open('rb') as f:clusters=[e for e in mkv.children(f,t['segment']['data'],t['size']) if e['id']==0x1F43B675]
 boundary=clusters[1]['end'];n=sum(p['cluster']<boundary for p in mkv.blocks(v))
 docs=journals(path)
 for _,name,d in docs:
  d['state']='RECORDING'
  if name==docs[-1][1]:d.update(durable_checkpoint_packets=n,video_offset=boundary,cluster_end=boundary,witness_offset=d['witness_header_bytes']+56*n)
  (path/name).write_bytes(j.encode(d))
 r=rec.inspect(path,native);assert r['checkpoint']['packets']==n and r['tail']['additional_verified_packets']==40-n,r
 out=rec.recover(path,native);assert out['status']=='RECOVERED_PARTIAL' and out['verified_prefix']['packets']==40,out


@pytest.mark.parametrize('fault',['wal_header','wal_data','unknown_header','unknown_cues','directory_identity','video_replaced','witness_missing'])
def test_exp5_torn_and_reorder_block_unproven_changes(tmp_path,native,fixture,fault):
 path=stopped(tmp_path,native,fixture,'index_appended')
 if fault.startswith('wal'):
  p=path/'header.undo';raw=p.read_bytes();p.write_bytes(raw[:8] if fault=='wal_header' else raw[:len(raw)//2])
 if fault=='unknown_header':
  with (path/'video.private.mkv').open('r+b') as f:f.seek(0);f.write(b'X')
 if fault=='unknown_cues':
  d=journals(path)[-1][2]
  with (path/'video.private.mkv').open('r+b') as f:f.seek(d['cues_start']+15);f.write(b'X')
 if fault=='directory_identity':
  p=path/'owner.json';d=j.decode(p.read_bytes(),b'VRJ4OWNR',j.OWNER_LIMIT);d['directory'][1]+=1;p.write_bytes(j.encode(d,b'VRJ4OWNR',j.OWNER_LIMIT))
 if fault=='video_replaced':
  p=path/'video.private.mkv';p.rename(path/'original-video.data');p.write_bytes((path/'original-video.data').read_bytes())
 if fault=='witness_missing':(path/'packets.witness.bin').rename(path/'original-witness.data')
 before=files(path);r=rec.inspect(path,native)
 assert not r['recovery_possible'] and r['status'] in ('CORRUPT_EVIDENCE','OWNERSHIP_CONFLICT'),r
 assert rec.recover(path,native)['status'] in ('CORRUPT_EVIDENCE','OWNERSHIP_CONFLICT','RECOVERY_BLOCKED') and files(path)==before


@pytest.mark.parametrize('code',[28,122,5,27])
def test_exp5_recovery_io_errno_is_retryable_after_bound_plan(tmp_path,native,fixture,code):
 path=stopped(tmp_path,native,fixture);fired=[False]
 def phase(n,d):
  if n=='RECOVERY_BEFORE_HEADER_WRITE' and not fired[0]:fired[0]=True;raise OSError(code,os.strerror(code))
 first=rec.recover(path,native,phase=phase);assert fired[0] and first['status']=='RECOVERY_BLOCKED',first
 second=rec.recover(path,native);assert second['status']=='RECOVERED_PRIVATE',second


def test_exp5_recovery_journal_failure_before_binding_is_visible_block(tmp_path,native,fixture):
 path=stopped(tmp_path,native,fixture);vsha=sha(path/'video.private.mkv');wsha=sha(path/'packets.witness.bin')
 def phase(n,d):
  if n=='RECOVERY_BEFORE_JOURNAL_WRITE':raise OSError(28,'ENOSPC before plan journal')
 assert rec.recover(path,native,phase=phase)['status']=='RECOVERY_BLOCKED'
 out=rec.recover(path,native);assert out['status']=='RECOVERY_BLOCKED' and 'UNBOUND' in out['reason']
 assert sha(path/'video.private.mkv')==vsha and sha(path/'packets.witness.bin')==wsha


def test_exp5_tail_budget_block_preserves_original(tmp_path,native,fixture):
 path=stopped(tmp_path,native,fixture)
 with (path/'packets.witness.bin').open('ab') as f:f.write(bytes(rec.TAIL_LIMIT+1))
 before=files(path);r=rec.inspect(path,native)
 assert r['status']=='RECOVERY_BLOCKED' and r['reason']=='TAIL_EVIDENCE_LIMIT_EXCEEDED'
 assert rec.recover(path,native)['status']=='RECOVERY_BLOCKED' and files(path)==before


def test_exp5_change_after_inspection_hook_is_rechecked(tmp_path,native,fixture):
 path=stopped(tmp_path,native,fixture)
 def phase(n,d):
  if n=='RECOVERY_INSPECTED':
   with (path/'video.private.mkv').open('ab') as f:f.write(b'new bytes')
 r=rec.recover(path,native,phase=phase)
 assert r['status']=='RECOVERY_BLOCKED' and r['reason']=='SOURCE_CHANGED_AFTER_INSPECTION'
 assert not (path/'recovery.plan').exists()


@pytest.mark.parametrize('fps',[30,60,120,200,1000])
def test_exp5_virtual_long_duration_offsets_and_bounded_journal(fps):
 from vrecorder.storage_budget import durable_stop_reserve,recovery_stop_reserve,durable_capacity_model
 n=fps*86400;q=(n+11)//12
 assert n<10**9
 assert recovery_stop_reserve(q)==durable_stop_reserve(q)+rec.RECOVERY_RESERVE
 assert len(mkv.length(100_000_000_000,8))==8
 assert len(j.encode(dict(schema=2,generation=2**40,packets=n,offset=2**48),version=2))==8192
 with pytest.raises(ValueError):j.decode(j.encode(dict(schema=2),version=2))
 assert durable_capacity_model(100_000_000_000,n,q)['admitted_by_model']


def test_exp5_inspection_does_not_claim_unpatched_video_recovered(tmp_path,native,fixture):
 path=stopped(tmp_path,native,fixture)
 r=rec.inspect(path,native)
 assert r['status']=='RECOVERY_REQUIRED' and r['repair_needed'] and r['header_state']=='ORIGINAL'
 assert r['prospective_status']=='RECOVERED_PRIVATE' and not r['repair_performed']


def test_exp5_prefix_sync_before_recovery_durable_counter(tmp_path,native,fixture):
 path=stopped(tmp_path,native,fixture);events=[]
 out=rec.recover(path,native,phase=lambda n,d:events.append((n,d)))
 assert out['status']=='RECOVERED_PRIVATE'
 names=[n for n,d in events]
 first=next(k for k,(n,d) in enumerate(events) if n=='RECOVERY_BEFORE_JOURNAL_WRITE' and d['state']=='RECOVERY_PREPARED')
 assert names.index('RECOVERY_AFTER_VIDEO_PREFIX_SYNC')<names.index('RECOVERY_AFTER_WITNESS_PREFIX_SYNC')<first


@pytest.mark.parametrize('branch',['B','C'])
def test_exp5_transcoded_branches_recovery(tmp_path,native,branch):
 f=make_fixture(tmp_path,'mjpeg','yuvj422p',n=12) if branch=='B' else make_fixture(tmp_path,n=12)
 def phase(n,d):
  if n=='AFTER_HEADER_WRITE':raise OSError('interrupted header')
 a=ExperimentalStorageAdapter(native,crop=(8,4,32,24) if branch=='C' else None,phase=phase).open(f['contract'],PrivateOutput.create(tmp_path/'private'),provenance='synthetic')
 try:
  for p in packets_for(f):a.accept(p,provenance='source_mjpeg' if branch=='B' else 'accepted_ffv1')
  a.stop()
  with pytest.raises(OSError):a.finish()
 finally:a.close()
 path=a.transaction.directory;out=rec.recover(path,native)
 assert out['status']=='RECOVERED_PRIVATE' and out['native_verification']['decoded_frames']==12,out
 if branch=='C':assert pixels(path/'video.private.mkv','yuv420p')==pixels(f['path'],'yuv420p','crop=32:24:8:4')
 else:assert len(pixels(path/'video.private.mkv','yuv422p'))==12*64*48*2


def test_exp5_witness_footer_checksum_is_hard_error(tmp_path,native,fixture):
 path=stopped(tmp_path,native,fixture);w=path/'packets.witness.bin'
 with w.open('r+b') as f:f.seek(-1,2);b=f.read(1);f.seek(-1,2);f.write(bytes([b[0]^1]))
 before=files(path);r=rec.inspect(path,native)
 assert r['status']=='CORRUPT_EVIDENCE' and r['reason']=='WITNESS_FOOTER_HASH_MISMATCH'
 assert rec.recover(path,native)['status']=='CORRUPT_EVIDENCE' and files(path)==before


def test_exp5_large_origin_and_unknown_duration_preserved(tmp_path,native,fixture):
 from dataclasses import replace
 from vrecorder.storage_protocol import EncodedPacket
 origin=int.from_bytes(b'EXW32END','little')  # also exercises the footer-magic/PTS distinction
 c=replace(fixture['contract'],origin=origin)
 a=ExperimentalStorageAdapter(native).open(c,PrivateOutput.create(tmp_path/'private'),provenance='synthetic')
 pts=[];durations=[]
 try:
  for k,(data,key) in enumerate(fixture['packets']):
   t=origin+k*5000;dur=0 if k%3==0 else 5000;pts.append(t);durations.append(dur)
   a.accept(EncodedPacket(k,t,t,dur,data,key,2 if dur else 0),provenance='accepted_ffv1')
  a.stop()
 finally:a.close()
 path=a.transaction.directory;out=rec.recover(path,native);assert out['status']=='RECOVERED_PRIVATE',out
 w=mkv.Witness(path/'packets.witness.bin');rows=[w.next() for _ in pts];w.finish()
 assert [r[0] for r in rows]==pts and [r[1] for r in rows]==durations
 assert [b['pts'] for b in mkv.blocks(path/'video.private.mkv')]==[t-origin for t in pts]


def test_exp5_empty_reserved_is_blocked_not_repaired(tmp_path,native,fixture):
 p=PrivateOutput.create(tmp_path/'private');t=j.DurableTransaction(p,fixture['contract'],native);t.close()
 before=files(p.directory);r=rec.inspect(p.directory,native)
 assert r['status']=='RECOVERY_BLOCKED' and r['reason']=='NO_WITNESS_DATA'
 assert rec.recover(p.directory,native)['status']=='RECOVERY_BLOCKED' and files(p.directory)==before


@pytest.mark.parametrize('code',[28,5])
def test_exp5_actual_partial_pwrite_error_replay(tmp_path,native,fixture,monkeypatch,code):
 path=stopped(tmp_path,native,fixture);real=os.pwrite;armed=[False];short=[False];failed=[False]
 def phase(n,d):
  if n=='RECOVERY_BEFORE_HEADER_WRITE' and not short[0]:armed[0]=True
 def write(fd,data,offset):
  if armed[0] and not short[0]:short[0]=True;return real(fd,data[:1],offset)
  if armed[0] and not failed[0]:failed[0]=True;armed[0]=False;raise OSError(code,'injected partial pwrite syscall')
  return real(fd,data,offset)
 monkeypatch.setattr(os,'pwrite',write)
 out=rec.recover(path,native,phase=phase)
 assert short[0] and failed[0] and out['status']=='RECOVERY_BLOCKED' and out['mutations_may_have_occurred'],out
 monkeypatch.setattr(os,'pwrite',real)
 assert rec.recover(path,native)['status']=='RECOVERED_PRIVATE'


def test_exp5_actual_post_patch_fsync_error_replay(tmp_path,native,fixture,monkeypatch):
 path=stopped(tmp_path,native,fixture);real=os.fsync;armed=[False];failed=[False]
 def phase(n,d):
  if n=='RECOVERY_BEFORE_VIDEO_SYNC' and not failed[0]:armed[0]=True
 def fsync(fd):
  if armed[0]:armed[0]=False;failed[0]=True;raise OSError(5,'injected post-header fsync syscall')
  return real(fd)
 monkeypatch.setattr(os,'fsync',fsync)
 out=rec.recover(path,native,phase=phase);assert failed[0] and out['status']=='RECOVERY_BLOCKED',out
 monkeypatch.setattr(os,'fsync',real);before=sha(path/'video.private.mkv')
 again=rec.recover(path,native);assert again['status']=='RECOVERED_PRIVATE' and sha(path/'video.private.mkv')==before


@pytest.mark.parametrize('cut',[5,40])
def test_exp5_torn_cues_size_or_point_resumes_exact_prefix(tmp_path,native,fixture,cut):
 path=stopped(tmp_path,native,fixture,'index_appended');d=journals(path)[-1][2];v=path/'video.private.mkv'
 with v.open('r+b') as f:f.truncate(d['cues_start']+cut)
 before=v.read_bytes();r=rec.inspect(path,native)
 assert r['status']=='RECOVERY_REQUIRED' and r['cues']['valid_prefix'] and not r['cues']['complete'],r
 out=rec.recover(path,native);assert out['status']=='RECOVERED_PRIVATE',out
 assert v.read_bytes()[d['cues_start']:d['cues_start']+cut]==before[d['cues_start']:]
 after=files(path);assert not rec.recover(path,native)['repair_performed'] and files(path)==after


def test_exp5_half_journal_and_raw_original_slots_preserved(tmp_path,native,fixture):
 path=stopped(tmp_path,native,fixture);_,name,d=journals(path)[-1];p=path/name;p.write_bytes(p.read_bytes()[:4096])
 originals={name:(path/name).read_bytes() for name in ('journal.a','journal.b')}
 r=rec.inspect(path,native);assert r['recovery_possible'] and not r['slots'][name]['valid'],r
 out=rec.recover(path,native);assert out['status']=='RECOVERED_PRIVATE',out
 plan=j.decode((path/'recovery.plan').read_bytes(),b'VR5PLAN_',rec.PLAN_LIMIT)
 assert {name:base64.b64decode(raw) for name,raw in plan['journal_before'].items()}==originals


def test_exp5_oversized_journal_evidence_is_never_discarded(tmp_path,native,fixture):
 path=stopped(tmp_path,native,fixture);_,name,d=journals(path)[-1]
 with (path/name).open('ab') as f:f.write(b'unknown bytes')
 before=files(path);r=rec.recover(path,native)
 assert r['status']=='CORRUPT_EVIDENCE' and r['reason']=='OVERSIZED_JOURNAL_EVIDENCE' and files(path)==before


def test_exp5_recovered_seek_returns_exact_source_pixels(tmp_path,native,fixture):
 path=stopped(tmp_path,native,fixture,'AFTER_HEADER_WRITE');out=rec.recover(path,native)
 assert out['status']=='RECOVERED_PRIVATE',out
 frame=command(['ffmpeg','-v','error','-ss','0.060','-threads','1','-i',path/'video.private.mkv','-frames:v','1','-fps_mode','passthrough','-pix_fmt','yuv420p','-f','rawvideo','pipe:1'])
 expected=pixels(fixture['path'],'yuv420p');size=64*48*3//2
 assert frame==expected[12*size:13*size]


def test_exp5_well_formed_unknown_header_master_is_unsupported(tmp_path,native,fixture):
 path=stopped(tmp_path,native,fixture);v=path/'video.private.mkv';top=mkv.topology(v)
 tags=next(e for e in top['levels'] if e['id']==0x1254C367)
 with v.open('r+b') as f:f.seek(tags['start']);f.write(bytes.fromhex('12345678'))
 before=files(path);r=rec.inspect(path,native)
 assert r['status']=='UNSUPPORTED_PROFILE' and r['reason']=='UNSUPPORTED_HEADER_MASTER',r
 assert rec.recover(path,native)['status']=='UNSUPPORTED_PROFILE' and files(path)==before
