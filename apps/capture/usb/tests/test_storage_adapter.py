from dataclasses import replace
from pathlib import Path
import hashlib,json,os,struct,subprocess
from unittest.mock import patch
import pytest
from vrecorder.storage import ExperimentalStorageAdapter,ExperimentalStorageFactory,PrivateOutput,NativeFaults,VALIDATED
from vrecorder.storage_protocol import StreamContract,EncodedPacket,UnsupportedStorageProfile
from vrecorder.storage_mkv import Witness,blocks,check,verify_index
from vrecorder.session import create_storage_worker
from storage_support import make_fixture,packets_for,pixels,command


@pytest.fixture(scope='session')
def native():
    path=Path(os.environ.get('VRECORDER_STORAGE_NATIVE','/nonexistent'))
    if not path.is_file():pytest.skip('build separate storage_native; set VRECORDER_STORAGE_NATIVE')
    return path


@pytest.fixture(scope='session')
def inputs(tmp_path_factory):
    path=tmp_path_factory.mktemp('storage-inputs')
    return {name:make_fixture(path,codec,pixel) for name,codec,pixel in [('A','ffv1','yuv420p'),('B','mjpeg','yuvj422p'),('444','ffv1','yuv444p')]}


def adapter(tmp_path,native,fixture,*,crop=None,faults=None,available=None,phase=None,oracle=False):
    factory=ExperimentalStorageFactory(native,'fixture',crop=crop,faults=faults,available=available,phase=phase,frame_oracle=oracle)
    return create_storage_worker(tmp_path/'clip.mkv',fixture['contract'].wire(),factory=factory)


def feed(a,fixture,pts=None,durations=None):
    for p in packets_for(fixture,pts,durations):a.accept(p,provenance='accepted_ffv1' if fixture['contract'].codec==33 else 'source_mjpeg')


@pytest.mark.parametrize('branch',['A','B','C','444'])
def test_full_branches_real_packet_witness_crc_pixels_index_private_only(tmp_path,native,inputs,branch):
    f=inputs['A' if branch=='C' else branch];a=adapter(tmp_path,native,f,crop=(8,4,32,24) if branch=='C' else None,oracle=True)
    try:
        feed(a,f);a.stop();finish=a.finish();report=a.verify()
        assert report['state']==VALIDATED and not report['production_commit'] and not report['publication_performed']
        assert report['verification']['packets']==report['verification']['decoded_frames']==f['n']
        assert not report['verification']['bad_count'] and not report['verification']['broken_chains']
        assert len(list(tmp_path.rglob('*.mkv')))==1
        assert not (tmp_path/'clip.mkv').exists() and not list(tmp_path.rglob('*candidate*'))
        assert finish['payload_write_bytes']==finish['index_spool_bytes']==0
        assert finish['close_file_growth_bytes']==finish['index_append_bytes']
        assert verify_index(a.transaction.video)==finish['keyframes']
        w=Witness(a.transaction.witness);records=[w.next() for _ in range(f['n'])];w.finish()
        assert a.transaction.witness.stat().st_size==160+len(w.extra)+56*f['n']
        if branch in ('A','444'):
            assert [r[4] for r in records]==[hashlib.sha256(payload).digest() for payload,flags in f['packets']]
            assert [r[3] for r in records]==[flags for payload,flags in f['packets']]
        target='yuv422p' if branch=='B' else 'yuv444p' if branch=='444' else 'yuv420p'
        decoded=pixels(a.transaction.video,target)
        if branch=='B':
            ref=tmp_path/'range-reference.mkv'
            command(['ffmpeg','-v','error','-n','-i',f['path'],'-c:v','ffv1','-level','3','-fps_mode','passthrough',ref])
            expected=pixels(ref,target)
        else:expected=pixels(f['path'],target,'crop=32:24:8:4' if branch=='C' else None)
        assert decoded==expected
        if branch in ('B','C'):
            hashes=[json.loads(s)['sha256'] for s in (a.transaction.directory/'encoder-input.jsonl').read_text().splitlines()]
            frame_size=(32*24 if branch=='C' else 64*48)*(2 if target=='yuv422p' else 3)/ (1 if target=='yuv422p' else 2)
            frame_size=int(frame_size)
            assert hashes==[hashlib.sha256(decoded[i:i+frame_size]).hexdigest() for i in range(0,len(decoded),frame_size)]
        source_sha=report['final_sha256'];a.verify()
        assert source_sha==a.report['final_sha256']
    finally:a.close()


@pytest.mark.parametrize('pts',[[j*5000 for j in range(12)], [0,1,2,5,9,17,5000,10000,10000,40000000,40005000,3600000000]])
def test_200fps_and_irregular_duplicate_microsecond_long_gaps(tmp_path,native,inputs,pts):
    f=inputs['A'];a=adapter(tmp_path,native,f)
    try:
        feed(a,f,pts);a.stop();a.finish();a.verify()
        assert [b['pts'] for b in blocks(a.transaction.video)]==pts
        d=json.loads(command(['ffprobe','-v','error','-show_streams','-show_packets','-of','json',a.transaction.video]))
        assert d['streams'][0]['time_base']=='1/1000000'
        assert [int(p['pts']) for p in d['packets']]==pts
        assert all(p['pts']==p['dts'] for p in d['packets'])
        assert len(d['packets'])==12
    finally:a.close()


def test_duration_original_unknown_positive_and_default_duration(tmp_path,native,inputs):
    f=inputs['A'];durations=[0,1,100,5000,33333,33334,5000,0,5000,100,1,5000]
    a=adapter(tmp_path,native,f)
    try:
        feed(a,f,durations=durations);a.stop();a.finish();a.verify()
        w=Witness(a.transaction.witness);r=[w.next() for _ in durations];w.finish()
        assert [row[1] for row in r]==durations
        doc=json.loads(command(['ffprobe','-v','error','-show_packets','-of','json',a.transaction.video]))
        assert int(doc['packets'][0]['duration'])==5000  # derived nominal, original remains 0
        assert int(doc['packets'][3]['duration'])==5000
    finally:a.close()


def test_seek_completed_microsecond_video_to_correct_pixels(tmp_path,native,inputs):
    f=inputs['A'];pts=[0,1,2,5,9,17,5000,10000,15000,40000000,40005000,3600000000]
    a=adapter(tmp_path,native,f)
    try:
        feed(a,f,pts);a.stop();a.finish();a.verify()
        raw=pixels(f['path'],'yuv420p');frame_size=64*48*3//2
        for index in (3,7,10,11):
            data=command(['ffmpeg','-v','error','-ss',f'{pts[index]/1e6:.6f}','-threads','1','-i',a.transaction.video,'-frames:v','1','-fps_mode','passthrough','-pix_fmt','yuv420p','-f','rawvideo','pipe:1'])
            assert data==raw[index*frame_size:(index+1)*frame_size]
    finally:a.close()


def test_default_factory_is_existing_muxworker_and_camera_selection_absent(tmp_path):
    with patch('vrecorder.session.MuxWorker') as legacy:
        result=create_storage_worker(tmp_path/'old.mkv',b'original-header',fail_after=3,byte_limit=100)
        assert result is legacy.return_value
        legacy.assert_called_once_with(tmp_path/'old.mkv',b'original-header',fail_after=3,byte_limit=100,spatial=None)
    from vrecorder.session import arguments
    args=arguments(['--output',str(tmp_path/'out'),'--synthetic'])
    assert args.storage_backend=='legacy' and args.storage_native is None


@pytest.mark.parametrize('faults',[NativeFaults(fail_after_bytes=50),NativeFaults(close_failure=True),NativeFaults(free_override=0)])
def test_native_write_close_space_failures_never_validate_or_delete(tmp_path,native,inputs,faults):
    a=adapter(tmp_path,native,inputs['A'],faults=faults)
    try:
        with pytest.raises((OSError,RuntimeError)):
            feed(a,inputs['A']);a.stop()
        assert a.state=='FAILED' and not a.report['production_commit']
        assert not (tmp_path/'clip.mkv').exists()
        assert list(a.transaction.directory.iterdir())  # retained, including partial video
    finally:a.close()


def test_native_short_writes_are_retried(tmp_path,native,inputs):
    a=adapter(tmp_path,native,inputs['A'],faults=NativeFaults(write_chunk_limit=7))
    try:feed(a,inputs['A']);a.stop();a.finish();assert a.verify()['state']==VALIDATED
    finally:a.close()


def test_early_space_loss_before_next_payload_and_dts_rejection(tmp_path,native,inputs):
    free=[10**12];a=adapter(tmp_path,native,inputs['A'],available=lambda:free[0])
    try:
        free[0]=0
        with pytest.raises(OSError,match='INSUFFICIENT_SPACE'):a.accept(next(packets_for(inputs['A'])),provenance='accepted_ffv1')
        assert a.accepted==0 and a.state=='FAILED'
    finally:a.close()
    second=tmp_path/'other';second.mkdir();a=adapter(second,native,inputs['A'])
    try:
        p=replace(next(packets_for(inputs['A'])),dts=-1)
        with pytest.raises(UnsupportedStorageProfile,match='DTS_NOT_PTS'):a.accept(p,provenance='accepted_ffv1')
        assert a.state=='FAILED'
    finally:a.close()


def test_private_namespace_no_clobber_no_legacy_v2_or_camera(tmp_path,native,inputs):
    final=tmp_path/'clip.mkv';final.write_bytes(b'user video')
    factory=ExperimentalStorageFactory(native,'fixture')
    a=create_storage_worker(final,inputs['A']['contract'].wire(),factory=factory)
    a.close();assert final.read_bytes()==b'user video'
    with pytest.raises(FileExistsError):create_storage_worker(final,inputs['A']['contract'].wire(),factory=factory)
    with pytest.raises(UnsupportedStorageProfile):create_storage_worker(tmp_path/'bad.mkv',bytes(80),factory=factory)
    with pytest.raises(UnsupportedStorageProfile):create_storage_worker(tmp_path/'camera.mkv',inputs['A']['contract'].wire(),factory=ExperimentalStorageFactory(native,'camera'))


def test_changed_payload_after_witness_detected_readonly_and_evidence_retained(tmp_path,native,inputs):
    a=adapter(tmp_path,native,inputs['A'])
    try:
        feed(a,inputs['A']);a.stop();a.finish()
        packet=next(blocks(a.transaction.video))
        with a.transaction.video.open('r+b') as f:
            f.seek(packet['payload']+packet['size']//2);b=f.read(1);f.seek(-1,1);f.write(bytes([b[0]^1]))
        before=a.transaction.video.read_bytes()
        with pytest.raises(ValueError,match='PAYLOAD_HASH_MISMATCH'):a.verify()
        assert a.state=='FAILED' and a.transaction.video.read_bytes()==before and a.transaction.witness.exists()
        scanner=Path(__file__).resolve().parents[1]/'vrecorder/native/ffv1_crc'
        crc=subprocess.run([scanner,'--assume-v3-ec1',a.transaction.video],capture_output=True,timeout=10)
        assert crc.returncode and json.loads(crc.stdout)['bad_count']>0
    finally:a.close()


@pytest.mark.parametrize('known',[True,False])
def test_color_sar_extradata_known_and_unknown_preserved(tmp_path,native,inputs,known):
    f=dict(inputs['A']);c=f['contract']
    if not known:c=replace(c,color_range=0,primaries=2,transfer=2,color_space=2,chroma=0,sar_num=0,sar_den=1)
    f['contract']=c;a=adapter(tmp_path,native,f)
    try:
        feed(a,f);a.stop();a.finish();a.verify()
        d=json.loads(command(['ffprobe','-v','error','-show_streams','-show_data_hash','sha256','-of','json',a.transaction.video]))['streams'][0]
        assert d['extradata_hash'].split(':')[-1]==hashlib.sha256(c.extra).hexdigest()
        assert (d['width'],d['height'],d['pix_fmt'])==(64,48,'yuv420p')
        expected={'color_range':'tv','color_space':'bt709','color_transfer':'bt709','color_primaries':'bt709','sample_aspect_ratio':'4:3'}
        assert all(d.get(k)==(v if known else None) for k,v in expected.items())
    finally:a.close()


@pytest.mark.parametrize('origin,tb_den',[(-(2**62),1000000),(2**63-1000000,1000000),(10**12,2000000)])
def test_original_origin_and_exact_rational_conversion(tmp_path,native,inputs,origin,tb_den):
    f=dict(inputs['A']);f['contract']=replace(f['contract'],origin=origin,tb_den=tb_den)
    step=5000*(tb_den//1000000);pts=[origin+j*step for j in range(12)];a=adapter(tmp_path,native,f)
    try:
        feed(a,f,pts,[step]*12);a.stop();a.finish();a.verify()
        assert [b['pts'] for b in blocks(a.transaction.video)]==[j*5000 for j in range(12)]
        w=Witness(a.transaction.witness);records=[w.next() for _ in pts];w.finish()
        assert w.info[20]==origin and w.info[14]==tb_den and [r[0] for r in records]==pts
    finally:a.close()


def test_crc_oracle_agrees_with_unchanged_production_scanner(tmp_path,native,inputs):
    a=adapter(tmp_path,native,inputs['A'])
    try:
        feed(a,inputs['A']);a.stop();a.finish();a.verify()
        scanner=Path(__file__).resolve().parents[1]/'vrecorder/native/ffv1_crc'
        before=hashlib.file_digest(scanner.open('rb'),'sha256').hexdigest()
        r=json.loads(command([scanner,'--assume-v3-ec1',a.transaction.video]))
        assert (r['bad_count'],r['broken_chains'],r['header_crc'])==(0,0,0)
        assert (r['packets'],r['slices'])==(a.report['verification']['packets'],a.report['verification']['slices'])
        assert before==hashlib.file_digest(scanner.open('rb'),'sha256').hexdigest()
    finally:a.close()


def test_finalization_exception_retains_sole_video_and_failed_state(tmp_path,native,inputs):
    def error(stage,detail):
        if stage=='index_appended':raise OSError('test finalization write boundary failure')
    a=adapter(tmp_path,native,inputs['A'],phase=error)
    try:
        feed(a,inputs['A']);a.stop()
        with pytest.raises(OSError):a.finish()
        assert a.state=='FAILED' and a.transaction.video.exists() and a.transaction.witness.exists()
        assert json.loads((a.transaction.directory/'adapter.state.json').read_text())['state']=='FAILED'
        assert not (tmp_path/'clip.mkv').exists()
    finally:a.close()


def test_mjpeg_crop_reuses_decode_range_and_crop_without_feeder(tmp_path,native,inputs):
    a=adapter(tmp_path,native,inputs['B'],crop=(8,4,32,24))
    try:
        feed(a,inputs['B']);a.stop();a.finish();a.verify()
        assert a.report['branch']=='B_CROP'
        assert a.report['verification']['decoded_frames']==inputs['B']['n']
        assert len(pixels(a.transaction.video,'yuv422p'))==inputs['B']['n']*32*24*2
    finally:a.close()


def test_alternate_ffv1_configuration_rejected_before_video_write(tmp_path,native,inputs):
    # Real FFV1 v3 with another coder/context is valid media, but outside the
    # current Full-default direct profile. Do not infer level from profile=-99.
    from storage_support import unhex
    source=tmp_path/'alternate.mkv'
    command(['ffmpeg','-v','error','-n','-f','lavfi','-i','testsrc2=size=64x48:rate=200','-frames:v','1','-c:v','ffv1','-level','3','-coder','1','-context','1',source])
    stream=json.loads(command(['ffprobe','-v','error','-show_streams','-show_data','-of','json',source]))['streams'][0]
    contract=replace(inputs['A']['contract'],extra=unhex(stream['extradata']))
    witness=tmp_path/'rejected.witness.bin'
    p=subprocess.run([native,'source',witness,'0','0','0','0','-'],input=contract.wire(),capture_output=True,timeout=10)
    assert p.returncode and b'UNSUPPORTED_FFV1_FULL_CONFIG' in p.stderr
    assert not witness.exists() and not p.stdout


def test_close_is_terminal_and_idempotent(tmp_path,native,inputs):
    a=adapter(tmp_path,native,inputs['A'])
    feed(a,inputs['A']);a.stop();a.finish();a.verify();a.close();a.close()
    with pytest.raises(RuntimeError):a.verify()
    with pytest.raises(RuntimeError):a.accept(next(packets_for(inputs['A'])),provenance='accepted_ffv1')


def test_optional_pixel_oracle_is_limited_to_small_fixtures(tmp_path,native,inputs):
    a=adapter(tmp_path,native,inputs['A'],oracle=True)
    try:
        for index in range(96):
            payload,flags=inputs['A']['packets'][index%12]
            a.accept(EncodedPacket(index,index*5000,index*5000,5000,payload,flags),provenance='accepted_ffv1')
        with pytest.raises(UnsupportedStorageProfile,match='SMALL_FIXTURE_ORACLE_LIMIT'):
            a.accept(EncodedPacket(96,480000,480000,5000,inputs['A']['packets'][0][0]),provenance='accepted_ffv1')
        assert a.state=='FAILED' and a.accepted==96
    finally:a.close()
