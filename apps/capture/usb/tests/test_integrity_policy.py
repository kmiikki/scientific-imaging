import io,json,tempfile,subprocess,unittest
from pathlib import Path
from fractions import Fraction
from unittest.mock import patch
from contextlib import redirect_stdout
from vrecorder.integrity import *
from vrecorder.finalization import compare_manifests,check_crc,validate_candidate,IntegrityFailure
from vrecorder.playback import recording_timeline,playback_pts_bytes
from vrecorder.session_cli import parser,finalized
import vrecorder.session as mod
import test_session as fixtures


def report(n,changed=(),live=(),candidate=()):
    crc=lambda ids:dict(packets=n,bad_count=len(ids),bad_slices=[dict(packet=i) for i in ids],header_crc=0,broken_chains=0,read_error=0)
    return dict(packets=n,payload_changes=[dict(frame_index=i) for i in changed],live_crc=crc(live),candidate_crc=crc(candidate),timing_gaps=dict(max_interval_ms='13'))

class PolicyTests(unittest.TestCase):
    def test_clean(self):self.assertEqual(policy_decision(20000,[])['status'],CLEAN)
    def test_one_isolated_long_clip(self):self.assertEqual(policy_decision(20000,[8])['status'],WARNINGS)
    def test_acceptance_fixture(self):
        r=classify_report(report(36031,[29714],[31836],[29714,31836]),{29714:247450,31836:265123},fps=120)
        self.assertEqual(r['status'],WARNINGS);self.assertEqual(r['corrupt_frame_indices'],[29714,31836])
        self.assertEqual(r['corrupt_pts_ms'],['247450','265123']);self.assertAlmostEqual(r['corrupt_fraction'],2/36031)
        self.assertEqual([a['type'] for a in r['anomalies']],['candidate_only_corruption','shared_corruption'])
        self.assertFalse(r['sequence_available']);self.assertIsNone(r['missing_frames']);self.assertIsNone(r['missing_fraction'])
        self.assertEqual(classify_report(report(36031,[29714],[31836],[29714,31836]),{29714:247450,31836:265123},CorruptionPolicy('strict'),fps=120)['status'],WARNINGS)
    def test_strict_one_frame(self):self.assertEqual(policy_decision(20000,[4],CorruptionPolicy('strict'))['status'],WARNINGS)
    def test_fraction_above(self):self.assertIn('corrupt fraction exceeded',policy_decision(9999,[0])['threshold_exceedances'])
    def test_fraction_boundary(self):self.assertEqual(policy_decision(10000,[0])['status'],WARNINGS)
    def test_absolute_above(self):self.assertIn('absolute corrupt frame limit exceeded',policy_decision(1000000,list(range(0,22,2)))['threshold_exceedances'])
    def test_absolute_boundary(self):self.assertEqual(policy_decision(1000000,list(range(0,20,2)))['status'],WARNINGS)
    def test_consecutive_cluster(self):self.assertIn('consecutive corrupt frame limit exceeded',policy_decision(100000,[8,9])['threshold_exceedances'])
    def test_multiple_slices_one_frame(self):
        r=classify_report(report(20000,[],[8,8],[8,8,8]),{8:40},fps=200)
        self.assertEqual(r['corrupt_frames'],1);self.assertEqual(r['anomalies'][0]['type'],'shared_corruption')
    def test_candidate_only(self):self.assertEqual(classify_report(report(20000,[5],[],[5]),{5:25},fps=200)['anomalies'][0]['type'],'candidate_only_corruption')
    def test_shared(self):self.assertEqual(classify_report(report(20000,[],[5],[5]),{5:25},fps=200)['anomalies'][0]['type'],'shared_corruption')
    def test_changed_crc_valid(self):
        r=classify_report(report(20000,[5]),{5:25},fps=200)
        self.assertEqual(r['corrupt_frames'],1);self.assertEqual(r['anomalies'][0]['type'],'payload_changed_but_crc_valid')
    def test_live_only(self):self.assertEqual(classify_report(report(20000,[],[5]),{5:25},fps=200)['anomalies'][0]['type'],'other_integrity_anomaly')
    def test_sequence_unavailable(self):
        r=sequence_summary(None,20000,None);self.assertIsNone(r['missing_frames']);self.assertIsNone(r['missing_ranges'])
    def test_authoritative_slots_and_ranges(self):
        r=sequence_summary([100,101,102,105,106],5,200)
        self.assertEqual(r['missing_frames'],2);self.assertEqual(r['missing_ranges'],[dict(first_sequence=103,last_sequence=104,count=2)])
        self.assertEqual(r['nominal_slots_ms'],['0','5','10','25','30']);self.assertEqual(r['expected_frames'],7)
    def test_permissive_missing_independent_of_corrupt_limits(self):
        seq=list(range(10))+list(range(110,120));missing=sequence_summary(seq,20,200)
        r=policy_decision(20,[],missing=missing,drop_policy=DropPolicy(.9,100,100))
        self.assertEqual(r['status'],WARNINGS);self.assertEqual(r['corrupt_frames'],0);self.assertEqual(r['missing_frames'],100)
    def test_missing_cluster_above(self):
        missing=sequence_summary([1,2,20,21],4,200)
        self.assertEqual(policy_decision(4,[],missing=missing,drop_policy=DropPolicy(.99,100,5))['status'],FAILED)
    def test_missing_without_platform_policy(self):self.assertEqual(policy_decision(2,[],missing=sequence_summary([0,2],2,200))['status'],FAILED)
    def test_missing_fraction_above(self):self.assertEqual(policy_decision(2,[],missing=sequence_summary([0,4],2,200),drop_policy=DropPolicy(.2,10,10))['status'],FAILED)
    def test_missing_absolute_above(self):self.assertEqual(policy_decision(2,[],missing=sequence_summary([0,4],2,200),drop_policy=DropPolicy(.99,2,10))['status'],FAILED)
    def test_invalid_sequence(self):
        for seq in ([1,1],[2,1],[1],[-1,0]):
            with self.assertRaises(ValueError):sequence_summary(seq,2,200)
    def test_invalid_policy(self):
        for kw in (dict(max_corrupt_fraction=float('nan')),dict(max_corrupt_frames=-1),dict(max_corrupt_fraction=2),dict(mode='none')):
            with self.assertRaises(ValueError):CorruptionPolicy(**kw)
    def test_complete_crc_frame_locations(self):
        r=dict(bad_count=24,bad_slices=[dict(packet=i) for i in range(20)])
        with self.assertRaises(ValueError):crc_frames(r,100)
        r['bad_frames']=[dict(packet=i) for i in range(24)];self.assertEqual(len(crc_frames(r,100)),24)
    def test_cli_defaults_and_override(self):
        a=parser().parse_args([]);self.assertEqual(policy_from_args(a),CorruptionPolicy())
        a=parser().parse_args(['--integrity-policy','strict','--max-corrupt-frames','3']);self.assertEqual(policy_from_args(a).mode,'strict')
    def test_visible_warning(self):
        r=classify_report(report(36031,[29714],[31836],[29714,31836]),{29714:247450,31836:265123},fps=120)
        stream=io.StringIO()
        with redirect_stdout(stream):finalized(dict(name='record1',session_status=WARNINGS,integrity=r))
        self.assertIn('WARNING',stream.getvalue());self.assertIn('0.00555 %',stream.getvalue());self.assertIn('unknown',stream.getvalue())
    def test_timing_gap_not_missing_and_payload_collection(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=Path(tmp)/'a';b=Path(tmp)/'b'
            def rows(changed=False):return ''.join(f'pts_time={t}|size=40|data_hash=SHA256:{("b" if changed and i==2 else "a")*64}\n' for i,t in enumerate(('0','.005','.010','.020','.025')))
            a.write_text(rows());b.write_text(rows(True));r=compare_manifests(a,b,5,collect_changes=True,fps=200)
            self.assertEqual(r['changed_packet_indices'],[2]);self.assertEqual(r['timing_gaps']['max_interval_ms'],'10');self.assertIsNone(r['timing_gaps']['possible_drop_count'])
            self.assertEqual(r['timing_gaps']['larger_than_nominal_intervals'],1)
    def test_structural_packet_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=Path(tmp)/'a';b=Path(tmp)/'b';a.write_text('pts_time=0|size=2|data_hash=SHA256:'+'a'*64+'\n');b.write_text('')
            with self.assertRaises(ValueError):compare_manifests(a,b,1,collect_changes=True)
    def test_crc_structural_errors_never_tolerated(self):
        with tempfile.TemporaryDirectory() as tmp:
            for key in ('header_crc','broken_chains','read_error'):
                info=report(1)['live_crc'];info[key]=1
                with patch('vrecorder.finalization.subprocess.run',return_value=subprocess.CompletedProcess([],1,json.dumps(info))):
                    with self.assertRaises(ValueError):check_crc(Path(tmp)/'file',Path('checker'),Path(tmp)/key,1)
    def test_warning_playback_preserves_gap_and_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            v=Path(tmp)/'a.mkv';v.write_bytes(b'fixture');v.with_suffix('.pts').write_text('# timecode format v2\n0\n5\n10\n20\n25\n')
            meta=dict(session_status=WARNINGS,capture_context=dict(requested_mode=[1,1,'MJPG',200]),integrity=dict(status=WARNINGS,corrupt_frame_indices=[2]))
            v.with_suffix('.json').write_text(json.dumps(meta));probe=lambda p:dict(pts_ms=list(map(Fraction,[0,5,10,20,25])),frames=5,span_ms=Fraction(25),time_base='1/1000')
            r=recording_timeline(v,probe=probe);self.assertTrue(r['committed_input']);self.assertTrue(r['integrity_warning']);self.assertEqual(r['source_integrity'],meta['integrity'])
            self.assertEqual([row['playback_timestamp_ms'] for row in r['rows']],['0','40','80','160','200']);self.assertIn(b'160.000000',playback_pts_bytes(r))
            meta['session_status']='failed';v.with_suffix('.json').write_text(json.dumps(meta))
            with self.assertRaises(ValueError):recording_timeline(v,probe=probe)

class PublicationTests(unittest.TestCase):
    setUpClass=fixtures.IntegrationTests.__dict__['setUpClass']
    session=fixtures.IntegrationTests.session
    wait_recording=fixtures.IntegrationTests.wait_recording
    assert_closed=fixtures.IntegrationTests.assert_closed
    def test_actual_corrupt_candidate_publishes_warning_then_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off','--analysis','off','--max-corrupt-fraction','1'])
            try:
                s.gate.start('warning');self.wait_recording(s);s.wait(.3,'record');owner=s.process.pid
                def corrupt(live,candidate,**kw):
                    with candidate.open('rb') as source:wire=subprocess.check_output([str(mod.BRIDGE),'demux'],stdin=source)
                    info=mod.INFO.unpack(wire[:mod.INFO.size]);off=mod.INFO.size+info[-1];size=mod.FRAME.unpack(wire[off:off+mod.FRAME.size])[0];off+=mod.FRAME.size
                    payload=wire[off:off+size];blob=bytearray(candidate.read_bytes());pos=blob.find(payload);self.assertGreaterEqual(pos,0)
                    blob[pos+size-1]^=1;candidate.write_bytes(blob);return validate_candidate(live,candidate,**kw)
                with patch.object(mod,'validate_candidate',side_effect=corrupt):r=s.gate.stop()
                self.assertEqual(r['session_status'],WARNINGS);self.assertEqual(r['integrity']['corrupt_frames'],1)
                self.assertTrue((s.directory/'warning.mkv').exists());self.assertFalse((s.directory/'warning.candidate.mkv').exists())
                self.assertEqual(json.loads((s.directory/'warning.json').read_text()),r)
                playback=recording_timeline(s.directory/'warning.mkv');self.assertTrue(playback['integrity_warning']);self.assertEqual(playback['frames'],r['pts']['frames'])
                s.gate.start('next');self.wait_recording(s);s.wait(.2,'record');self.assertEqual(s.gate.stop()['session_status'],'completed');self.assertEqual(owner,s.process.pid)
            finally:s.close()
            self.assert_closed(s);self.assertEqual(s.summary['recording_status_counts'][WARNINGS],1)
    def test_remux_failure_still_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off','--analysis','off'])
            try:
                s.gate.start('remux');self.wait_recording(s);s.wait(.2,'record');original=mod.subprocess.run
                def fail(argv,*a,**kw):
                    if '-cues_to_front' in argv:raise subprocess.CalledProcessError(1,argv)
                    return original(argv,*a,**kw)
                with patch.object(mod.subprocess,'run',side_effect=fail):r=s.gate.stop()
                self.assertEqual(r['session_status'],'failed');self.assertEqual(r['integrity']['status'],'failed');self.assertFalse((s.directory/'remux.mkv').exists())
            finally:s.close()
    def test_warning_decision_cannot_override_capture_loss(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off','--analysis','off'])
            try:
                s.gate.start('fence');self.wait_recording(s);s.wait(.2,'record')
                def source_loss(live,candidate,**kw):
                    info=validate_candidate(live,candidate,**kw)
                    info.update(status=WARNINGS,clean=False)
                    s.gate.source_failed('capture loss during warning validation')
                    return info
                with patch.object(mod,'validate_candidate',side_effect=source_loss):r=s.gate.stop()
                self.assertEqual(r['session_status'],'failed');self.assertEqual(r['integrity']['status'],'failed')
                self.assertEqual(r['stop_reason'],'capture-source-failure');self.assertEqual(s.gate.state,'FAILED')
                self.assertFalse((s.directory/'fence.mkv').exists());self.assertTrue((s.directory/'fence.candidate.mkv').exists())
            finally:s.close()
    def test_native_crc_all_locations_and_slice_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'frames.mkv';subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=64x48:rate=30','-frames:v','30','-c:v','ffv1','-level','3','-g','1','-slices','4','-slicecrc','1',str(p)],check=True)
            with p.open('rb') as source:wire=subprocess.check_output([str(mod.BRIDGE),'demux'],stdin=source)
            info=mod.INFO.unpack(wire[:mod.INFO.size]);off=mod.INFO.size+info[-1];blob=bytearray(p.read_bytes());cursor=0
            for index in range(30):
                size=mod.FRAME.unpack(wire[off:off+mod.FRAME.size])[0];off+=mod.FRAME.size;payload=wire[off:off+size];off+=size;pos=blob.find(payload,cursor);self.assertGreaterEqual(pos,0);cursor=pos+size
                if index<25:
                    blob[pos+size-1]^=1
                    if index==0:
                        last_length=int.from_bytes(payload[-8:-5],'big')+8;blob[pos+size-last_length-1]^=1
            damaged=Path(tmp)/'damaged.mkv';damaged.write_bytes(blob)
            crc=subprocess.run([str(mod.BRIDGE.with_name('ffv1_crc')),'--assume-v3-ec1',str(damaged)],capture_output=True,text=True)
            self.assertEqual(crc.returncode,1);info=json.loads(crc.stdout)
            self.assertEqual(info['bad_count'],26);self.assertEqual(info['bad_frame_count'],25);self.assertEqual(len(info['bad_frames']),25);self.assertTrue(info['slice_details_truncated'])
            self.assertEqual(crc_frames(info,30),set(range(25)))
