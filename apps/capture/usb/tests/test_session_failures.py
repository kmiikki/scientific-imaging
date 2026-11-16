"""Targeted post-audit regressions. Real small codecs; never a physical camera."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import vrecorder.session as mod
import test_session as fixtures
from vrecorder.finalization import compare_manifests, validate_candidate


class ManifestTests(unittest.TestCase):
    def test_default_is_intended_mjpeg_production_path(self):
        self.assertEqual(mod.arguments(['--output','/tmp/unused']).record_input,'mjpeg')
    def test_payload_pts_count_and_order_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=Path(tmp)/'a';b=Path(tmp)/'b'
            row=lambda pts,h: f'pts_time={pts}|size=40|data_hash=SHA256:{h*64}\n'
            a.write_text(row('2','a')+row('2.005','b'))
            b.write_text(row('0','a')+row('.005','b'))
            self.assertTrue(compare_manifests(a,b,2)['payload_sha256_identical'])
            for bad in (row('0','a')+row('.005','c'),row('0','a'),
                        row('0','a')+row('.006','b'),row('0','a')+row('-.005','b')):
                b.write_text(bad)
                with self.assertRaises(ValueError):compare_manifests(a,b,2)


# Reuse fixtures only, without running inherited tests twice.
class FixIntegrationTests(unittest.TestCase):
    setUpClass=fixtures.IntegrationTests.__dict__['setUpClass']
    session=fixtures.IntegrationTests.session
    wait_recording=fixtures.IntegrationTests.wait_recording
    assert_closed=fixtures.IntegrationTests.assert_closed
    def record(self,s,name):
        s.gate.start(name);self.wait_recording(s);s.wait(.25,name)
    def test_close_requires_explicit_normal_stop_to_publish_active_clip(self):
        for normal_stop in (False, True):
            with self.subTest(normal_stop=normal_stop), tempfile.TemporaryDirectory() as tmp:
                session = self.session(tmp, ['--preview', 'off', '--analysis', 'off'])
                try:
                    self.record(session, 'active')
                    if normal_stop:
                        session.close(normal_stop=True)
                    else:
                        session.close()
                    clip = json.loads((session.directory/'active.json').read_text())
                    self.assertEqual(clip['session_status'], 'completed' if normal_stop else 'failed')
                    self.assertEqual((session.directory/'active.mkv').exists(), normal_stop)
                    self.assertEqual(clip['integrity']['publication_performed'], normal_stop)
                finally:
                    session.close()

    def test_owner_dies_after_candidate_checks_before_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = self.session(tmp, ['--preview','off','--analysis','off'])
            try:
                self.record(session, 'late')
                # The poll has observed death; the asynchronous EOF notice is still pending.
                with patch.object(session.gate, 'source_alive', return_value=False):
                    result = session.stop_recording()
                self.assertEqual(result['session_status'], 'failed')
                self.assertFalse(result['integrity']['publication_performed'])
                self.assertFalse((session.directory/'late.mkv').exists())
                self.assertTrue((session.directory/'late.candidate.mkv').exists())
            finally:
                session.close()

    def test_supervisor_failure_after_preparing_success_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self.session(tmp, ['--preview', 'off', '--analysis', 'off'])
            try:
                self.record(s, 'late')
                write = mod.atomic_bytes
                def prepare(path, data):
                    write(path, data)
                    if path.name == '.late.candidate.json':
                        self.assertTrue((s.directory/'late.pts').exists())
                        self.assertFalse((s.directory/'late.json').exists())
                        s.gate.source_failed('late supervisor failure')
                with patch.object(mod, 'atomic_bytes', side_effect=prepare):
                    result = s.stop_recording()
                self.assertEqual(result['error'], 'late supervisor failure')
                self.assertEqual(json.loads((s.directory/'late.json').read_text())['session_status'], 'failed')
                self.assertFalse((s.directory/'late.mkv').exists())
                self.assertFalse((s.directory/'late.pts').exists())
                self.assertTrue((s.directory/'late.candidate.mkv').exists())
                self.assertFalse((s.directory/'.late.candidate.json').exists())
            finally:
                s.close()

    def test_corrupt_candidate_preserves_live_and_allows_next_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--record-input','mjpeg','--preview','off','--analysis','off'])
            try:
                owner=s.process.pid;self.record(s,'bad');captured={}
                def corrupt(live,candidate,**kw):
                    captured['sha']=hashlib.sha256(live.read_bytes()).hexdigest()
                    with candidate.open('rb') as stream:
                        wire=subprocess.check_output([str(mod.BRIDGE),'demux'],stdin=stream)
                    info=mod.INFO.unpack(wire[:mod.INFO.size]);off=mod.INFO.size+info[-1]
                    size=mod.FRAME.unpack(wire[off:off+mod.FRAME.size])[0];off+=mod.FRAME.size
                    payload=wire[off:off+size];blob=bytearray(candidate.read_bytes());pos=blob.find(payload)
                    self.assertGreaterEqual(pos,0);blob[pos+size//2]^=1;candidate.write_bytes(blob)
                    crc=subprocess.run([str(mod.BRIDGE.with_name('ffv1_crc')),'--assume-v3-ec1',str(candidate)],capture_output=True)
                    self.assertEqual(crc.returncode,1)
                    return validate_candidate(live,candidate,**kw)
                with patch.object(mod,'validate_candidate',side_effect=corrupt):r=s.gate.stop()
                self.assertEqual(r['session_status'],'completed_with_integrity_warnings');self.assertTrue(r['integrity']['threshold_exceeded']);self.assertEqual(r['integrity']['corrupt_frame_indices'],[0])
                live=s.directory/'bad.live.mkv'
                self.assertEqual(hashlib.sha256(live.read_bytes()).hexdigest(),captured['sha'])
                self.assertFalse((s.directory/'bad.candidate.mkv').exists())
                self.assertTrue((s.directory/'bad.mkv').exists());self.assertTrue((s.directory/'bad.pts').exists())
                self.assertEqual(json.loads((s.directory/'bad.json').read_text())['session_status'],'completed_with_integrity_warnings')
                self.record(s,'recovered');r=s.gate.stop()
                self.assertEqual(r['session_status'],'completed');self.assertEqual(owner,s.process.pid)
            finally:s.close()
            self.assert_closed(s)
    def test_normal_atomic_publish_and_metadata_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off','--analysis','off'])
            try:
                self.record(s,'ok');calls=[];replace=mod.os.replace
                def publish(src,dst):
                    if Path(dst).name=='ok.mkv':
                        self.assertTrue(s.gate.active[1]['integrity']['passed'])
                        self.assertTrue((s.directory/'ok.live.mkv').exists())
                        self.assertFalse((s.directory/'ok.json').exists())
                    calls.append(Path(dst).name);return replace(src,dst)
                link=mod.os.link
                def metadata_link(src,dst):
                    calls.append(Path(dst).name);return link(src,dst)
                with patch.object(mod.os,'replace',side_effect=publish),patch.object(mod.os,'link',side_effect=metadata_link):r=s.gate.stop()
                self.assertEqual(r['session_status'],'completed');self.assertTrue(r['integrity']['payload_sha256_identical'])
                self.assertLess(calls.index('ok.mkv'),calls.index('ok.json'))
                self.assertTrue((s.directory/'ok.live.mkv').exists());self.assertFalse((s.directory/'ok.candidate.mkv').exists())
                self.assertFalse((s.directory/'ok.pending.json').exists())
                self.assertEqual(json.loads((s.directory/'ok.json').read_text()),r)
                check=s.directory/'check.pts';mod.extract_pts(s.directory/'ok.mkv',check)
                self.assertEqual(check.read_bytes(),(s.directory/'ok.pts').read_bytes())
            finally:s.close()
    def test_final_json_enospc_fails_without_stale_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off','--analysis','off'])
            try:
                self.record(s,'json');link=mod.os.link
                def fail(src,dst):
                    if Path(dst).name=='json.json':raise OSError(28,'ENOSPC final JSON')
                    return link(src,dst)
                with patch.object(mod.os,'link',side_effect=fail):r=s.gate.stop()
                self.assertEqual(r['session_status'],'failed');self.assertIn('metadata_write_error',r)
                self.assertFalse((s.directory/'json.json').exists())
                self.assertEqual(json.loads((s.directory/'json.pending.json').read_text()),{'name':'json','uncommitted':True})
                self.assertTrue((s.directory/'json.live.mkv').exists())
                self.assertTrue((s.directory/'json.candidate.mkv').exists())
                self.assertFalse((s.directory/'json.mkv').exists())
                self.assertFalse((s.directory/'json.pts').exists())
                self.assertIsNone(s.gate.active);self.assertEqual(s.gate.state,'OPEN_PREVIEW')
                self.record(s,'next');self.assertEqual(s.gate.stop()['session_status'],'completed')
            finally:s.close()
    def test_event_log_failure_cannot_strand_finalizer(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off','--analysis','off'])
            try:
                self.record(s,'event')
                with patch.object(s.gate,'event_callback',side_effect=OSError(5,'EIO events')):r=s.gate.stop()
                self.assertEqual(r['session_status'],'completed');self.assertFalse(s.gate.finalizer.is_alive())
                self.assertIsNone(s.gate.active);self.assertIsNone(s.gate.worker);self.assertEqual(s.gate.state,'OPEN_PREVIEW')
                self.assertTrue(s.gate.diagnostic_errors)
                with patch.object(s.events,'write',side_effect=OSError(28,'ENOSPC event log')):
                    s.event('injected-disk-failure')
                self.assertTrue(s.summary['event_log_errors'])
                self.record(s,'next');self.assertEqual(s.gate.stop()['session_status'],'completed')
            finally:s.close()
            self.assert_closed(s)
    def test_broker_death_active_clip_is_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off','--analysis','off'])
            try:
                self.record(s,'broker');s.bridge.kill();s.bridge.wait(2)
                s.packet_thread.join(2)
                if s.gate.state=='FINALIZING':s.gate.stop()
                r=s.gate.records[-1]
                self.assertEqual(r['session_status'],'failed');self.assertEqual(r['stop_reason'],'capture-source-failure')
                self.assertEqual(s.gate.state,'FAILED');self.assertIsNone(s.gate.active)
                self.assertFalse((s.directory/'broker.mkv').exists());self.assertTrue((s.directory/'broker.live.mkv').exists())
                self.assertEqual(json.loads((s.directory/'broker.json').read_text())['session_status'],'failed')
                with self.assertRaises(RuntimeError):s.gate.start('forbidden')
            finally:s.close()
            self.assertIsNotNone(s.process.poll());self.assertIsNotNone(s.bridge.poll())
