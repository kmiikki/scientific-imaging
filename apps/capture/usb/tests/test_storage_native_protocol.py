from pathlib import Path
import os,struct,subprocess
import pytest
from vrecorder.storage_protocol import INFO,FRAME,StreamContract
from storage_support import make_fixture


@pytest.mark.parametrize('case',['old-version','oversized-extra','truncated-header','truncated-payload','wrong-index64','side-data-overflow','dts-not-pts','known-zero','bad-duration','time-overflow','first-non-key'])
def test_native_protocol_faults_reject_before_false_success(tmp_path,case):
    native=Path(os.environ.get('VRECORDER_STORAGE_NATIVE','/nonexistent'))
    if not native.is_file():pytest.skip('separately built storage_native not supplied')
    fixture=make_fixture(tmp_path,n=1);c=fixture['contract'];payload=fixture['packets'][0][0]
    frame=[0,0,0,5000,len(payload),1,2,0];head=bytearray(c.wire());tail=payload
    if case=='old-version':struct.pack_into('<i',head,4,2)
    elif case=='oversized-extra':struct.pack_into('<i',head,76,60001)
    elif case=='truncated-header':head=head[:30]
    elif case=='truncated-payload':tail=payload[:-1]
    elif case=='wrong-index64':frame[0]=2**32+1
    elif case=='side-data-overflow':frame[7]=2**32-1
    elif case=='dts-not-pts':frame[2]=-1
    elif case=='known-zero':frame[3]=0;frame[6]=1
    elif case=='bad-duration':frame[3]=-1
    elif case=='time-overflow':frame[1]=frame[2]=2**63-1
    elif case=='first-non-key':frame[5]=0
    data=bytes(head) if case=='truncated-header' else bytes(head)+FRAME.pack(*frame)+tail
    p=subprocess.run([native,'write',tmp_path/'bad.private.mkv',tmp_path/'bad-result.json','-1','-1','0','0'],input=data,capture_output=True,timeout=10)
    assert p.returncode!=0 and b'STORAGE_ERROR' in p.stderr
    (tmp_path/'failure.stderr').write_bytes(p.stderr)
    assert not (tmp_path/'bad-result.json').exists()
