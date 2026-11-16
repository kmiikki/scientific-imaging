"""EXP-4 integration uses the real source/writer/finalizer and FFV1 decoder."""
from pathlib import Path
import base64,errno,hashlib,json,os,subprocess,threading,time
import pytest
from storage_support import make_fixture,packets_for,command,pixels
from vrecorder.storage import ExperimentalStorageAdapter,PrivateOutput,NativeFaults,VALIDATED
from vrecorder.storage_journal import *
from vrecorder import storage_mkv as mkv


@pytest.fixture(scope='module')
def fixture(tmp_path_factory):return make_fixture(tmp_path_factory.mktemp('exp4-source'),n=40)


@pytest.fixture
def native():
    p=Path(os.environ.get('VRECORDER_STORAGE_NATIVE','/nonexistent'))
    if not p.is_file():pytest.skip('build separate EXP-4 native helper')
    return p


def opened(tmp_path,native,fixture,**kwargs):
    return ExperimentalStorageAdapter(native,**kwargs).open(fixture['contract'],PrivateOutput.create(tmp_path/'owned'),provenance='synthetic')


def feed(a,f,pts=None):
    for p in packets_for(f,pts):a.accept(p,provenance='accepted_ffv1')


def wait_for(pred,timeout=5):
    end=time.monotonic()+timeout
    while not pred():
        if time.monotonic()>end:raise AssertionError('notification timeout')
        time.sleep(.005)


def digest(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def test_exp4_c01_c02_c03_c04_checkpoint_real_order(tmp_path,native,fixture):
    events=[];hold=threading.Event();arrived=threading.Event();arm=[False]
    def phase(name,d):
        events.append((name,d.copy()))
        if arm[0] and name=='BEFORE_VIDEO_SYNC':
            arrived.set();assert hold.wait(5)
    a=opened(tmp_path,native,fixture,phase=phase,checkpoint_interval=.02)
    try:
        arm[0]=True
        p=next(packets_for(fixture));a.accept(p,provenance='accepted_ffv1')
        assert arrived.wait(5)
        assert a.accepted==1 and a.durable.last['durable_checkpoint_packets']==0
        # Complete Cluster exists, but it is not claimed durable yet.
        assert list(mkv.blocks(a.transaction.video))
        arm[0]=False;hold.set();wait_for(lambda:a.durable.last['durable_checkpoint_packets']==1)
        names=[n for n,d in events];v=names.index('BEFORE_VIDEO_SYNC')
        ordered=['BEFORE_VIDEO_SYNC','AFTER_VIDEO_SYNC','BEFORE_WITNESS_SYNC','AFTER_WITNESS_SYNC',
                 'BEFORE_JOURNAL_WRITE','BEFORE_JOURNAL_SYNC','AFTER_JOURNAL_SYNC','BEFORE_DIRECTORY_SYNC','AFTER_DIRECTORY_SYNC','JOURNAL_ACCEPTED']
        assert names[v:v+len(ordered)]==ordered
        d=a.durable.last;assert d['video_offset']==a.transaction.video.stat().st_size==d['cluster_end']
        assert d['witness_offset']==d['witness_header_bytes']+56
        for p in list(packets_for(fixture))[1:]:a.accept(p,provenance='accepted_ffv1')
        a.stop();assert a.durable.last['state']=='STOPPING'
        assert a.durable.last['durable_checkpoint_packets']==40
        a.finish();a.verify();assert inspect(a.transaction.directory)['latest']['state']=='VALIDATED_PRIVATE'
    finally:hold.set();a.close()


def test_exp4_c03_reject_incomplete_cluster(tmp_path,native,fixture):
    a=opened(tmp_path,native,fixture)
    try:
        feed(a,fixture);a.stop();d=a.durable.last.copy();a.durable.last.update(durable_checkpoint_packets=0,video_offset=0,cluster_end=0,witness_offset=0)
        with pytest.raises(ValueError):a.durable.checkpoint(40,d['video_offset']-1,40,'STOPPING')
        a.durable.last=d
    finally:a.close()


def test_exp4_w01_w02_w03_w07_w08_w09_w10_r05(tmp_path,native,fixture):
    events=[];header_at_sync=[]
    def phase(n,d):events.append((n,d.copy()))
    a=opened(tmp_path,native,fixture,phase=phase,checkpoint_bytes=4096)
    pts=[0,1,2,5,9]+[j*5000+7*(j%3) for j in range(5,40)]
    try:
        feed(a,fixture,pts);a.stop();before=a.transaction.video.read_bytes();size=len(before)
        payloads=[(p['payload'],p['size']) for p in mkv.blocks(a.transaction.video)]
        a.finish();result=a.verify();r=inspect(a.transaction.directory)
        assert r['latest']['state']=='VALIDATED_PRIVATE' and not r['issues'] and r['header_state']=='APPLIED'
        w=decode((a.transaction.directory/'header.undo').read_bytes(),b'VRJ4UNDO',WAL_LIMIT)
        old=base64.b64decode(w['before']);new=base64.b64decode(w['after'])
        assert old==before[:len(old)] and w['original_size']==size and w['video_identity']==a.durable.last['video_identity']
        final=a.transaction.video.read_bytes()
        assert final[len(old):size]==before[len(old):]
        assert final[:len(old)]==new
        for row in w['ranges']:
            i=row['offset'];j=i+row['length'];assert j<=len(old)
            assert row['old_sha256']==hashlib.sha256(old[i:j]).hexdigest()
            assert row['new_sha256']==hashlib.sha256(new[i:j]).hexdigest()
        names=[n for n,d in events]
        assert names.index('AFTER_WAL_SYNC')<names.index('BEFORE_PATCH_PREPARED')<names.index('AFTER_PATCH_PREPARED')<names.index('BEFORE_HEADER_WRITE')
        assert names.index('BEFORE_CUES_WRITE')>names.index('AFTER_PATCH_PREPARED')
        assert names.index('AFTER_HEADER_WRITE')<names.index('BEFORE_SEALED')<names.index('AFTER_SEALED')
        assert result['verification']['packets']==result['verification']['decoded_frames']==40
        assert result['verification']['bad_count']==result['verification']['header_crc']==0
        assert a.report['writer']['seek_calls']==0
        assert [p['pts'] for p in mkv.blocks(a.transaction.video)]==pts
        doc=json.loads(command(['ffprobe','-v','error','-show_streams','-show_packets','-of','json',a.transaction.video]))
        assert doc['streams'][0]['time_base']=='1/1000000'
        assert [int(p['pts']) for p in doc['packets']]==pts
        assert all(p['pts']==p['dts'] for p in doc['packets'])
        assert mkv.verify_index(a.transaction.video)==4
        # Independent FFmpeg random seek and decode; no source modification.
        seek=command(['ffmpeg','-v','error','-ss','0.060','-threads','1','-i',a.transaction.video,'-frames:v','1','-pix_fmt','yuv420p','-f','rawvideo','pipe:1'])
        assert seek and len(pixels(a.transaction.video,'yuv420p'))==40*64*48*3//2
        sha=digest(a.transaction.video);a.verify();assert digest(a.transaction.video)==sha
        assert not result['publication_performed'] and not (tmp_path/'owned.mkv').exists()
        assert len(list(a.transaction.directory.glob('*.mkv')))==1
    finally:a.close()


def test_exp4_w03_native_guard_denies_every_persisted_rewrite(tmp_path,native):
    path=tmp_path/'guard.data';command([native,'guard-test',path]);assert path.read_bytes()==b'old'


def test_exp4_w04_payload_patch_rejected(tmp_path,native,fixture):
    a=opened(tmp_path,native,fixture)
    try:
        feed(a,fixture);a.stop();a.finish();p=next(mkv.blocks(a.transaction.video))
        before=digest(a.transaction.video)
        with a.transaction.video.open('r+b',buffering=0) as out:
            with pytest.raises(ValueError,match='UNAUTHORIZED'):a.durable.patch(out,p['payload'],p['payload']+1)
        assert digest(a.transaction.video)==before
    finally:a.close()


def test_exp4_w05_unsupported_header_layout_has_no_wal_or_append(tmp_path,native,fixture):
    a=opened(tmp_path,native,fixture)
    try:
        feed(a,fixture);a.stop();path=a.transaction.video
        # Invalid EBML header layout rejected before index/WAL/header mutations.
        with path.open('r+b') as f:f.write(b'BAD!')
        before=path.read_bytes()
        with pytest.raises(ValueError):a.finish()
        assert path.read_bytes()==before and (a.transaction.directory/'header.undo').stat().st_size==0
        assert inspect(a.transaction.directory)['latest']['state']=='RECOVERABLE_ERROR'
    finally:a.close()


@pytest.mark.parametrize('stage,code',[
 ('BEFORE_VIDEO_SYNC',errno.EIO),('BEFORE_WITNESS_SYNC',errno.EIO),
 ('BEFORE_JOURNAL_WRITE',errno.ENOSPC),('BEFORE_JOURNAL_SYNC',errno.EIO),
 ('BEFORE_WAL_WRITE',errno.ENOSPC),('BEFORE_WAL_SYNC',errno.EDQUOT),
 ('BEFORE_PATCH_PREPARED',errno.EIO),('AFTER_PATCH_PREPARED',errno.EIO),
 ('BEFORE_CUES_WRITE',errno.EFBIG),('BEFORE_HEADER_WRITE',errno.EIO),
 ('AFTER_HEADER_WRITE',errno.EIO),('BEFORE_SEALED',errno.EIO)])
def test_exp4_c05_w06_e01_e05_injected_boundaries(tmp_path,native,fixture,stage,code):
    arm=[False];fired=[False]
    def phase(n,d):
        if arm[0] and n==stage and not fired[0]:fired[0]=True;raise OSError(code,os.strerror(code))
    a=opened(tmp_path,native,fixture,phase=phase)
    try:
        feed(a,fixture)
        if stage in ('BEFORE_VIDEO_SYNC','BEFORE_WITNESS_SYNC','BEFORE_JOURNAL_WRITE','BEFORE_JOURNAL_SYNC'):arm[0]=True
        try:
            a.stop();arm[0]=True;a.finish()
        except (OSError,ValueError,RuntimeError,BrokenPipeError):pass
        else:pytest.fail('fault did not fail')
        assert fired[0] and a.state=='FAILED' and a.transaction.video.exists() and a.transaction.witness.exists()
        r=inspect(a.transaction.directory);assert r['latest']['state']=='RECOVERABLE_ERROR'
        assert a.report['durable_failure_recorded']
        if stage=='AFTER_HEADER_WRITE':assert r['header_state']=='PARTIAL_OR_CONFLICT' and 'HEADER_PATCH_INCONSISTENT' in r['issues']
        assert not a.report['publication_performed']
    finally:a.close()


def test_exp4_e05_actual_fsync_failure_not_false_durable(tmp_path,native,fixture,monkeypatch):
    a=opened(tmp_path,native,fixture);real=os.fsync;failed=[False]
    try:
        feed(a,fixture)
        def fsync(fd):
            s=os.fstat(fd)
            if [s.st_dev,s.st_ino]==a.durable.last['video_identity'] and not failed[0]:failed[0]=True;raise OSError(errno.EIO,'injected syscall EIO')
            return real(fd)
        monkeypatch.setattr(os,'fsync',fsync)
        with pytest.raises(OSError):a.stop()
        assert failed[0] and a.durable.last['durable_checkpoint_packets']==0
        assert inspect(a.transaction.directory)['latest']['state']=='RECOVERABLE_ERROR'
    finally:a.close()


def test_exp4_e01_cannot_persist_error_reports_stderr(tmp_path,native,fixture,capsys):
    arm=[False]
    def phase(n,d):
        if arm[0] and n=='BEFORE_JOURNAL_WRITE':raise OSError(errno.ENOSPC,'no room even for error journal')
    a=opened(tmp_path,native,fixture,phase=phase)
    try:
        feed(a,fixture);arm[0]=True
        with pytest.raises(OSError):a.stop()
        assert a.report['durable_failure_recorded'] is False
        assert 'failure journal not durable' in capsys.readouterr().err
        assert a.transaction.video.exists() and a.state=='FAILED'
    finally:a.close()


def test_exp4_e03_native_video_eio_and_short_writes(tmp_path,native,fixture):
    a=opened(tmp_path,native,fixture,faults=NativeFaults(fail_after_bytes=1000,write_chunk_limit=7))
    try:
        try:feed(a,fixture);a.stop()
        except (OSError,ValueError,RuntimeError):pass
        else:pytest.fail('native EIO accepted')
        assert a.state=='FAILED' and a.transaction.video.exists()
        assert inspect(a.transaction.directory)['latest']['state']=='RECOVERABLE_ERROR'
    finally:a.close()


def test_exp4_r01_explicit_budget():
    from vrecorder.storage_budget import durable_stop_reserve,stop_reserve,durable_capacity_model
    assert durable_stop_reserve(10,99)==stop_reserve(10,99)+JOURNAL_RESERVE
    d=durable_capacity_model(100_000_000_000,17_280_000,1_440_000)
    assert d['admitted_by_model'] and d['journal_wal_reserve_bytes']==JOURNAL_RESERVE


def test_exp4_r04_default_full_and_le_not_activated():
    from vrecorder.session import create_storage_worker
    from unittest.mock import patch
    from vrecorder import le_cli
    with patch('vrecorder.session.MuxWorker') as worker:
        create_storage_worker(Path('x'),b'header',fail_after=2,byte_limit=3,spatial=None)
        worker.assert_called_once()
    assert 'ExperimentalStorage' not in Path(le_cli.__file__).read_text()


def test_exp4_e03_native_witness_partial_eio_retained(tmp_path,native,fixture):
    a=opened(tmp_path,native,fixture,faults=NativeFaults(witness_fail_after_bytes=200))
    try:
        with pytest.raises((OSError,RuntimeError,ValueError)):
            feed(a,fixture);a.stop()
        assert a.state=='FAILED' and a.transaction.witness.stat().st_size==200
        assert 'WITNESS_WRITE_EIO' in (a.transaction.directory/'source.log').read_text()
        assert inspect(a.transaction.directory)['latest']['state']=='RECOVERABLE_ERROR'
    finally:a.close()


@pytest.mark.parametrize('role',['journal.a','header.undo'])
def test_exp4_actual_write_enospc(tmp_path,native,fixture,monkeypatch,role):
    a=opened(tmp_path,native,fixture);real=os.pwrite;failed=[False]
    try:
        feed(a,fixture);a.stop();target=a.durable.fds[role]
        def bad(fd,data,offset):
            # For journal, either alternating slot is the target.
            matches=fd in [a.durable.fds['journal.a'],a.durable.fds['journal.b']] if role=='journal.a' else fd==target
            if matches and not failed[0]:failed[0]=True;raise OSError(errno.ENOSPC,'injected write syscall')
            return real(fd,data,offset)
        monkeypatch.setattr(os,'pwrite',bad)
        with pytest.raises(OSError):a.finish()
        assert failed[0] and a.state=='FAILED' and inspect(a.transaction.directory)['latest']['state']=='RECOVERABLE_ERROR'
    finally:a.close()


def test_exp4_incomplete_index_is_not_sealed(tmp_path,native,fixture):
    count=[0]
    def phase(n,d):
        if n=='BEFORE_CUES_WRITE':
            count[0]+=1
            if count[0]==2:raise OSError(errno.ENOSPC,'mid-index append')
    a=opened(tmp_path,native,fixture,phase=phase)
    try:
        feed(a,fixture);a.stop()
        with pytest.raises(OSError):a.finish()
        r=inspect(a.transaction.directory)
        assert r['latest']['state']=='RECOVERABLE_ERROR' and not r['index']['sealed']
        assert 0<r['index']['observed_bytes']<r['index']['planned'] and r['header_state']=='ORIGINAL'
    finally:a.close()


@pytest.mark.parametrize('file_role',['video.private.mkv','packets.witness.bin'])
def test_exp4_inspector_missing_durable_bytes_read_only(tmp_path,native,fixture,file_role):
    a=opened(tmp_path,native,fixture)
    try:
        feed(a,fixture);a.stop();p=a.transaction.directory/file_role
        with p.open('r+b') as f:f.truncate(100)
        before=digest(p);r=inspect(a.transaction.directory)
        assert any(x.startswith('MISSING_DURABLE_DATA:') for x in r['issues'])
        assert digest(p)==before and not r['repair_performed']
    finally:a.close()


@pytest.mark.parametrize('role',['WAL','JOURNAL','DIRECTORY','WITNESS'])
def test_exp4_real_fsync_syscall_failure_in_finish(tmp_path,native,fixture,monkeypatch,role):
    arm=[False];next_failure=[False];fired=[False];real=os.fsync
    def phase(n,d):
        if arm[0] and not fired[0] and n=='BEFORE_'+role+'_SYNC':next_failure[0]=True
    a=opened(tmp_path,native,fixture,phase=phase)
    try:
        feed(a,fixture);a.stop();arm[0]=True
        def fail(fd):
            if next_failure[0]:next_failure[0]=False;fired[0]=True;raise OSError(errno.EIO,'fsync syscall injected')
            return real(fd)
        monkeypatch.setattr(os,'fsync',fail)
        with pytest.raises(OSError):a.finish()
        assert fired[0] and a.state=='FAILED'
        assert inspect(a.transaction.directory)['latest']['state']=='RECOVERABLE_ERROR'
    finally:a.close()


def test_exp4_j02_preexisting_diagnostic_never_overwritten(tmp_path,native,fixture):
    p=PrivateOutput.create(tmp_path/'owned');state=p.directory/'adapter.state.json';state.write_bytes(b'foreign-state')
    a=ExperimentalStorageAdapter(native)
    with pytest.raises(FileExistsError):a.open(fixture['contract'],p,provenance='synthetic')
    assert state.read_bytes()==b'foreign-state' and a.source is a.writer is None
    a.close()


def test_exp4_inspector_requires_final_witness_footer(tmp_path,native,fixture):
    a=opened(tmp_path,native,fixture)
    try:
        feed(a,fixture);a.stop();a.finish();w=a.transaction.witness
        with w.open('r+b') as f:f.truncate(a.durable.last['witness_offset'])
        sha=digest(w);r=inspect(a.transaction.directory)
        assert 'MISSING_OR_CONFLICTING_FINAL_WITNESS_FOOTER' in r['issues'] and digest(w)==sha
    finally:a.close()
