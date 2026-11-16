"""EXP4-J01..J07: real two-slot files; corruption is test-owned only."""
from dataclasses import replace
import hashlib,json,os,struct
from pathlib import Path
import pytest
from vrecorder.storage import PrivateOutput
from vrecorder.storage_protocol import StreamContract
from vrecorder.storage_journal import *


@pytest.fixture
def transaction(tmp_path):
    p=PrivateOutput.create(tmp_path/'private')
    tx=DurableTransaction(p,StreamContract(16,16,b'config00'),Path(__file__))
    try:yield tx
    finally:tx.close()


def latest(tx):return inspect(tx.path)


def test_exp4_j01_unique_uuid(tmp_path):
    ts=[DurableTransaction(PrivateOutput.create(tmp_path/str(i)),StreamContract(16,16,b'config00'),Path(__file__)) for i in range(2)]
    try:assert ts[0].owner['uuid']!=ts[1].owner['uuid']
    finally:
        for t in ts:t.close()


def test_exp4_j02_exclusive_reservation_files(transaction):
    t=transaction;before={p.name:p.read_bytes() for p in t.path.iterdir()}
    with pytest.raises(FileExistsError):PrivateOutput.create(t.path)
    with pytest.raises(FileExistsError):DurableTransaction(t.private,StreamContract(16,16,b'config00'),Path(__file__))
    assert before=={p.name:p.read_bytes() for p in t.path.iterdir()}
    assert all((p.stat().st_mode&0o777)==0o600 for p in t.path.iterdir())


def test_exp4_j03_generation_and_j04_latest(transaction):
    t=transaction
    for n in range(2,21):
        t.advance('RECORDING');assert t.last['generation']==n
        r=latest(t);assert r['latest']['generation']==n and not r['issues']
    assert {p.stat().st_size for p in t.path.glob('journal.*')}=={SLOT_SIZE}


@pytest.mark.parametrize('kind',['truncate','checksum','uuid','version','generation','state','counter','patch'])
def test_exp4_j04_j07_invalid_new_slot_falls_back(transaction,kind):
    t=transaction;t.advance('RECORDING');old=t.last.copy();t.advance('RECORDING');new=t.last.copy()
    name='journal.b';p=t.path/name;raw=p.read_bytes()
    if kind=='truncate':raw=raw[:-1]
    elif kind=='checksum':raw=raw[:50]+bytes([raw[50]^1])+raw[51:]
    else:
        if kind=='uuid':new['uuid']=str(uuid.uuid4())
        if kind=='version':new['schema']=2
        if kind=='generation':new['generation']=2
        if kind=='state':new['state']='COMMITTED'
        if kind=='counter':new['durable_checkpoint_packets']=1
        if kind=='patch':new['patch']='APPLIED'
        raw=encode(new)
    p.write_bytes(raw);r=latest(t)
    assert r['latest']==old and not r['slots'][name]['valid']


def test_exp4_j03_generation_conflict_is_not_largest_wins(transaction):
    t=transaction;t.advance('RECORDING');t.advance('RECORDING');d=t.last.copy();d['generation']=99
    (t.path/'journal.b').write_bytes(encode(d));r=latest(t)
    assert r['latest'] is None and 'CONFLICTING_JOURNAL_GENERATIONS' in r['issues']


def test_exp4_identity_and_missing_data_are_reported_read_only(transaction):
    t=transaction;video=t.path/NAMES[0]
    video.rename(t.path/'saved-video');video.write_bytes(b'foreign')
    before={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in t.path.iterdir()}
    r=latest(t);assert 'FILE_IDENTITY:'+NAMES[0] in r['issues']
    assert before=={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in t.path.iterdir()}
    assert not r['repair_performed'] and r['video_integrity']=='NOT_ESTABLISHED'


def test_exp4_r01_r02_bounded_record_large_virtual_packet_count(transaction):
    t=transaction;d=t.last.copy();d.update(generation=2,state='RECORDING',received_packets=10**9,
        encoded_packets=10**9,witness_written_packets=10**9,mux_written_packets=10**9,
        durable_checkpoint_packets=10**9,witness_header_bytes=60112,witness_offset=60112+56*10**9,
        video_offset=100_000_000_000,cluster_end=100_000_000_000,header_end=512,witness_header_sha256='a'*64)
    assert len(encode(d))==SLOT_SIZE;validate_record(decode(encode(d)),t.owner,0)
    assert JOURNAL_RESERVE==360448


@pytest.mark.parametrize('err',[28,122,5,27])
def test_exp4_write_errors_propagate(transaction,monkeypatch,err):
    t=transaction;before=t.last.copy()
    def bad(*args):raise OSError(err,os.strerror(err))
    monkeypatch.setattr(os,'pwrite',bad)
    with pytest.raises(OSError) as e:t.advance('RECORDING')
    assert e.value.errno==err and t.last==before


def test_exp4_short_write_retry_and_zero_error(tmp_path,monkeypatch):
    fd=os.open(tmp_path/'data',os.O_RDWR|os.O_CREAT|os.O_EXCL,0o600);real=os.pwrite
    try:
        monkeypatch.setattr(os,'pwrite',lambda fd,b,off:real(fd,b[:3],off));write_at(fd,b'1234567890',0)
        assert os.pread(fd,10,0)==b'1234567890'
        monkeypatch.setattr(os,'pwrite',lambda *args:0)
        with pytest.raises(OSError,match='SHORT_WRITE'):write_at(fd,b'config00',0)
    finally:os.close(fd)


@pytest.mark.parametrize('document',[[],True,None,'unknown'])
def test_exp4_malformed_record_object_is_rejected(document):
    with pytest.raises(ValueError,match='RECORD_OBJECT_REQUIRED'):decode(encode(document))
