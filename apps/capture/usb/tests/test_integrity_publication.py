"""Publication policy: real small FFV1 containers, synthetic anomalies, no camera."""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout
import vrecorder.session as mod
import vrecorder.session_cli as cli
from vrecorder.finalization import validate_candidate
from vrecorder.integrity import CLEAN,WARNINGS,FAILED,CorruptionPolicy,policy_decision,classify_report,aggregate_status
import test_session as fixtures
import test_camera_program_video_adapter as adapter
from test_integrity_policy import report


def damage(candidate,indices):
    with candidate.open('rb') as source:wire=subprocess.check_output([str(mod.BRIDGE),'demux'],stdin=source)
    info=mod.INFO.unpack(wire[:mod.INFO.size]);off=mod.INFO.size+info[-1]
    blob=bytearray(candidate.read_bytes());cursor=0;index=0
    while off<len(wire):
        size=mod.FRAME.unpack(wire[off:off+mod.FRAME.size])[0];off+=mod.FRAME.size
        payload=wire[off:off+size];off+=size;pos=blob.find(payload,cursor)
        if pos<0:raise AssertionError('packet payload absent')
        cursor=pos+size
        if index in indices:blob[pos+size-1]^=1
        index+=1
    candidate.write_bytes(blob)
    return hashlib.sha256(blob).hexdigest()

class AlertTests(unittest.TestCase):
    def test_corruption_never_vetoes_publication(self):
        cases=[(100000,[],False),(100000,[4],False),(3611,[1883],True),
               (1000000,list(range(0,22,2)),True),(100000,[4,5],True),
               (10000,list(range(0,10000,100)),True),(100,list(range(20)),True),(10,list(range(10)),True)]
        for n,bad,exceeded in cases:
            with self.subTest(n=n,count=len(bad)):
                r=policy_decision(n,bad)
                self.assertEqual(r['status'],WARNINGS if bad else CLEAN)
                self.assertTrue(r['passed']);self.assertTrue(r['publication_allowed'])
                self.assertEqual(r['threshold_exceeded'],exceeded)
                self.assertEqual(r['corrupt_fraction'],len(bad)/n)
                self.assertEqual(r['policy_failure_reasons'],[])
    def test_strict_is_zero_error_alert(self):
        r=policy_decision(100000,[4],CorruptionPolicy('strict'))
        self.assertEqual(r['status'],WARNINGS);self.assertTrue(r['publication_allowed'])
        self.assertIn('strict alert: payload/CRC corruption',r['threshold_exceedances'])
    def test_exact_acceptance_classification_and_message(self):
        r=classify_report(report(3611,[1883],[],[1883]),{1883:15681},fps=120)
        self.assertEqual(r['corrupt_fraction'],1/3611);self.assertEqual(r['corrupt_pts_ms'],['15681'])
        self.assertEqual(r['anomalies'][0]['type'],'candidate_only_corruption')
        self.assertTrue(r['threshold_exceeded']);self.assertIsNone(r['missing_frames'])
        out=io.StringIO()
        with redirect_stdout(out):cli.finalized(dict(name='record',session_status=WARNINGS,integrity=r))
        self.assertIn('Video published successfully',out.getvalue());self.assertIn('0.02769 %',out.getvalue())
        self.assertNotIn('Recording failed',out.getvalue())
    def test_aggregate_hard_failure_wins(self):
        for records,expected in [([],CLEAN),([{'integrity_status':CLEAN}],CLEAN),
             ([{'integrity_status':CLEAN},{'session_status':WARNINGS}],WARNINGS),
             ([{'session_status':WARNINGS},{'session_status':FAILED}],FAILED)]:
            self.assertEqual(aggregate_status(records),expected)
        self.assertEqual(aggregate_status([{'session_status':WARNINGS}],hard_failure=True),FAILED)
    def test_exit_codes(self):
        for status,code in [('completed',0),(WARNINGS,0),(FAILED,1)]:
            session=SimpleNamespace(summary={},gate=SimpleNamespace(owner_error=None,records=[{'session_status':status}]),open=lambda:None,close=lambda *, normal_stop:None)
            with patch.object(cli,'configure',return_value=(SimpleNamespace(),None)),patch.object(cli,'Session',return_value=session),patch.object(cli,'run_ui'),patch.object(cli.shutil,'which',return_value='/test'):
                self.assertEqual(cli.main(['--synthetic']),code)

class ArtifactTests(unittest.TestCase):
    setUpClass=fixtures.IntegrationTests.__dict__['setUpClass']
    def finalize(self,tmp,n,bad=(),fault=None,sequence=None):
        directory=Path(tmp);log=directory/'events.jsonl'
        def event(kind,**detail):
            with log.open('a') as f:f.write(json.dumps(dict(kind=kind,**detail))+'\n')
        gate=mod.RecordGate(directory,event);gate.analysis=False;gate.fps=120;gate.opened();gate.start('record')
        live=directory/'record.live.mkv'
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=32x32:rate=120','-frames:v',str(n),'-c:v','ffv1','-level','3','-g','1','-slices','4','-slicecrc','1','-fps_mode','passthrough','-enc_time_base','1:1000',str(live)],check=True)
        original=hashlib.sha256(live.read_bytes()).hexdigest();captured={}
        gate.active[1]['accepted_packets']=n
        gate.worker=SimpleNamespace(finish=lambda abort:None,process=SimpleNamespace(returncode=0),queue=SimpleNamespace(peak_bytes=0,peak_packets=0,close=lambda:None))
        gate.state='RECORDING'
        def inspect(live,candidate,**kw):
            captured['candidate']=damage(candidate,set(bad))
            return validate_candidate(live,candidate,sequence=sequence,**kw)
        with patch.object(mod,'validate_candidate',side_effect=inspect):
            if fault:
                with fault:r=gate.stop()
            else:r=gate.stop()
        self.assertEqual(hashlib.sha256(live.read_bytes()).hexdigest(),original)
        return r,captured
    def assert_published(self,n,bad):
        with tempfile.TemporaryDirectory() as tmp:
            r,hashes=self.finalize(tmp,n,bad);p=Path(tmp)/'record.mkv'
            self.assertEqual(r['session_status'],WARNINGS if bad else 'completed')
            integrity=r['integrity'];self.assertTrue(integrity['structural_ok']);self.assertTrue(integrity['publication_performed'])
            self.assertEqual(integrity['corrupt_frames'],len(bad));self.assertEqual(integrity['corrupt_frame_indices'],list(bad))
            self.assertEqual(integrity['corrupt_fraction'],len(bad)/n)
            self.assertEqual(integrity['final_sha256'],hashes['candidate'])
            self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(),hashes['candidate'])
            self.assertTrue(p.with_suffix('.pts').exists());self.assertTrue((Path(tmp)/'events.jsonl').exists())
            self.assertEqual(json.loads(p.with_suffix('.json').read_text()),r)
            check=Path(tmp)/'check.pts';mod.extract_pts(p,check)
            self.assertEqual(check.read_bytes(),p.with_suffix('.pts').read_bytes());self.assertEqual(r['pts']['frames'],n)
            self.assertFalse((Path(tmp)/'record.candidate.mkv').exists())
            return r
    def test_clean_artifacts(self):self.assert_published(30,[])
    def test_exact_3611_publishes_all_artifacts(self):
        r=self.assert_published(3611,[1883]);self.assertTrue(r['integrity']['threshold_exceeded'])
        self.assertEqual(r['integrity']['anomalies'][0]['type'],'candidate_only_corruption')
    def test_one_percent_publishes(self):self.assert_published(100,[40])
    def test_twenty_percent_cluster_publishes(self):self.assert_published(100,list(range(20)))
    def test_missing_pts_remains_hard(self):
        with tempfile.TemporaryDirectory() as tmp:
            r,_=self.finalize(tmp,30,[4],patch.object(mod,'extract_pts',side_effect=OSError('mandatory PTS unavailable')))
            self.assertEqual(r['session_status'],FAILED);self.assertFalse(r['integrity']['publication_performed'])
            self.assertFalse((Path(tmp)/'record.mkv').exists());self.assertTrue((Path(tmp)/'record.candidate.mkv').exists())
    def test_atomic_video_publication_failure(self):
        replace=mod.os.replace
        def fail(src,dst):
            if str(dst).endswith('record.mkv'):raise OSError('atomic video publish failed')
            return replace(src,dst)
        with tempfile.TemporaryDirectory() as tmp:
            r,_=self.finalize(tmp,30,[4],patch.object(mod.os,'replace',side_effect=fail))
            self.assertEqual(r['session_status'],FAILED);self.assertFalse(r['integrity']['publication_performed'])
            self.assertFalse((Path(tmp)/'record.json').exists());self.assertTrue((Path(tmp)/'record.candidate.mkv').exists())
    def test_future_authoritative_missing_contract_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            r,_=self.finalize(tmp,30,sequence=[0]+list(range(2,31)))
            self.assertEqual(r['session_status'],FAILED)
            self.assertEqual(r['integrity']['missing_frames'],1)
            self.assertIn('authoritative missing-frame policy exceeded',r['error'])
            self.assertFalse(r['integrity']['publication_performed'])
    def test_warning_json_commit_failure(self):
        link=mod.os.link
        def fail(src,dst):
            if Path(dst).name=='record.json':raise OSError('commit unavailable')
            return link(src,dst)
        with tempfile.TemporaryDirectory() as tmp:
            r,_=self.finalize(tmp,30,[4],patch.object(mod.os,'link',side_effect=fail))
            self.assertEqual(r['session_status'],FAILED);self.assertFalse(r['integrity']['publication_performed'])
            self.assertFalse((Path(tmp)/'record.json').exists());self.assertTrue((Path(tmp)/'record.pending.json').exists())

class ProgramTests(unittest.TestCase):
    session=adapter.AdapterTests.session
    load=adapter.AdapterTests.load
    drain=adapter.AdapterTests.drain
    start=adapter.AdapterTests.start
    hold=adapter.AdapterTests.hold
    jump=adapter.AdapterTests.jump
    def test_real_warning_above_threshold_continues_program(self):
        d=adapter.document([adapter.phase('a',edges=[adapter.edge('b',after_s=1)]),adapter.phase('b',edges=[adapter.edge(after_s=1)])])
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,d)
            try:
                self.start(s);self.hold(s)
                def inspect(live,candidate,**kw):damage(candidate,{0});return validate_candidate(live,candidate,**kw)
                with patch.object(mod,'validate_candidate',side_effect=inspect):self.jump(s,1)
                self.assertEqual(s.gate.records[0]['session_status'],WARNINGS)
                self.assertTrue(s.gate.records[0]['integrity']['threshold_exceeded'])
                self.assertEqual(s.camera_program.status()['phase_id'],'b')
                self.hold(s);self.jump(s,2,adapter.State.COMPLETED)
            finally:s.close()
            self.assertEqual(s.summary['integrity_status'],WARNINGS)
