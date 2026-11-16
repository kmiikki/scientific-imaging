from pathlib import Path
import os, shutil, json, hashlib, subprocess,zlib
import pytest
from vrecorder.storage_mkv import finalize,check,verify_index,verify_seek_head,topology,children,header_nodes,write_exact


@pytest.fixture
def native():
    p=Path(os.environ.get('VRECORDER_STORAGE_NATIVE','/nonexistent'))
    if not p.is_file():pytest.skip('build storage_native separately and set VRECORDER_STORAGE_NATIVE')
    return p


@pytest.fixture
def live_fixture(tmp_path,native):
    from storage_support import make_fixture,packets_for
    fixture=make_fixture(tmp_path,n=6);c=fixture['contract']
    wire=c.wire()+b''.join(p.header()+p.payload for p in packets_for(fixture))
    wit=tmp_path/'packets.bin';video=tmp_path/'private.mkv'
    source=subprocess.Popen([native,'source',wit,'0','0','0','0','-'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    writer=subprocess.Popen([native,'write',video,tmp_path/'writer.json','-1','-1','0','0'],stdin=source.stdout,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    source.stdout.close();source.stdin.write(wire);source.stdin.close();source.wait(timeout=10)
    writer_stdout,writer_stderr=writer.communicate(timeout=10)
    assert source.returncode==writer.returncode==0,(writer_stderr,source.stderr.read())
    return video,wit


def test_adapter4_finalize_streams_one_mkv_without_payload_rewrite(live_fixture):
    video,wit=live_fixture
    from vrecorder.storage_mkv import blocks,hash_payload
    before=[]
    with video.open('rb') as f:
        for p in blocks(video):before.append((p['payload'],p['size'],hash_payload(f,p)))
    result=finalize(video,wit)
    assert result['packets']==6 and result['payload_write_bytes']==result['index_spool_bytes']==0
    assert result['close_file_growth_bytes']==result['index_append_bytes']<=64*result['keyframes']+18
    after=[]
    with video.open('rb') as f:
        for p in blocks(video):after.append((p['payload'],p['size'],hash_payload(f,p)))
    assert before==after
    assert verify_index(video)==result['keyframes'];verify_seek_head(video)
    sha=hashlib.file_digest(video.open('rb'),'sha256').hexdigest();check(video,wit)
    assert sha==hashlib.file_digest(video.open('rb'),'sha256').hexdigest()
    with pytest.raises(ValueError):finalize(video,wit)


def test_all_patch_regions_prevalidated_before_any_append(live_fixture):
    video,wit=live_fixture
    topo=topology(video)
    with video.open('r+b') as f:
        nodes=list(header_nodes(f,topo['segment']['data'],topo['first_cluster']))
        title=next(e for e,parent in nodes if e['id']==0x7BA9)
        f.seek(title['data']);f.write(b'X')
        # Keep the Info CRC valid so this exercises the sentinel/layout guard,
        # rather than failing earlier on a deliberately broken checksum.
        info=next(e for e in topo['levels'] if e['id']==0x1549A966)
        crc=next(e for e,parent in nodes if e['id']==0xBF and parent==info)
        f.seek(info['data']);left=f.read(crc['start']-info['data'])
        f.seek(crc['end']);right=f.read(info['end']-crc['end'])
        f.seek(crc['data']);f.write(zlib.crc32(left+right).to_bytes(4,'little'))
    before=video.read_bytes()
    with pytest.raises(ValueError):finalize(video,wit)
    assert video.read_bytes()==before


def test_future_wal_hook_exposes_bounded_before_after_without_claiming_recovery(live_fixture):
    video,wit=live_fixture;before=video.read_bytes()
    def reject(name,detail):
        assert name=='finalization_prepared'
        assert len(detail['header_before'])==len(detail['header_after'])<=65536
        raise OSError('journal not available')
    with pytest.raises(OSError):finalize(video,wit,phase=reject)
    assert before==video.read_bytes()


def test_short_writes_are_retried_zero_write_is_failure():
    class Short:
        def __init__(self,n):self.n=n;self.data=bytearray()
        def write(self,b):self.data.extend(b[:self.n]);return min(len(b),self.n)
    out=Short(3);write_exact(out,b'0123456789');assert out.data==b'0123456789'
    with pytest.raises(OSError):write_exact(Short(0),b'x')


def test_corrupted_cluster_crc_is_not_accepted_as_clean(live_fixture):
    video,wit=live_fixture;topo=topology(video)
    with video.open('r+b') as f:
        cluster=next(e for e in children(f,topo['segment']['data'],topo['size']) if e['id']==0x1F43B675)
        crc=next(e for e in children(f,cluster['data'],cluster['end']) if e['id']==0xBF)
        f.seek(crc['data']);b=f.read(1);f.seek(-1,1);f.write(bytes([b[0]^1]))
    before=video.read_bytes()
    with pytest.raises(ValueError,match='CLUSTER_CRC_MISMATCH'):finalize(video,wit)
    assert video.read_bytes()==before
