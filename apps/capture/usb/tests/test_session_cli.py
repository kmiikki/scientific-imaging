import tempfile
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from vrecorder.program import Program
from vrecorder.session import RecordGate, Session
from vrecorder.session_cli import parser,configure,main

class SessionCliTests(unittest.TestCase):
    def check_supervisor_failure(self, limit):
        # Pause delivery at this boundary while the normal CLI supervisor runs.
        packet = RecordGate.packet
        sample = Session.sample
        cause = 'supervisor failed while monitoring capture'
        sessions = []

        def capped(gate, *args):
            if gate.active and gate.active[1]['accepted_packets'] >= limit:
                return
            packet(gate, *args)

        def monitor(session, label):
            sample(session, label)
            if session.gate.active and session.gate.active[1]['accepted_packets'] == limit:
                sessions.append(session)
                raise OSError(cause)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/'session'
            with patch.object(Session, 'sample', monitor), patch.object(RecordGate, 'packet', capped):
                rc = main(['--synthetic', '--headless', '--preview', 'off', '--auto-record',
                           '--width', '160', '--height', '100', '--fps', '30',
                           '--duration', '10', '--output', str(out)])
            self.assertEqual(rc, 1)
            self.assertEqual(len(sessions), 1)
            clip = json.loads((out/'record1.json').read_text())
            self.assertEqual(clip['accepted_packets'], limit)
            self.assertEqual(clip['session_status'], 'failed')
            self.assertEqual(clip['error'], cause)
            self.assertFalse(clip['integrity']['publication_performed'])
            self.assertFalse((out/'record1.mkv').exists())
            self.assertFalse((out/'record1.pts').exists())
            if limit:
                self.assertGreater((out/'record1.live.mkv').stat().st_size, 0)
            summary = (out/'session.json').read_bytes()
            self.assertEqual(json.loads(summary)['session_status'], 'failed')
            sessions[0].close()
            self.assertEqual(summary, (out/'session.json').read_bytes())

    def test_supervisor_failure_after_14_packets(self):
        self.check_supervisor_failure(14)

    def test_supervisor_failure_before_first_packet(self):
        self.check_supervisor_failure(0)

    def test_cleanup_failure_does_not_hide_supervisor_failure(self):
        original_stop = Program.stop

        def stop(program):
            original_stop(program)
            raise RuntimeError('secondary cleanup fault')

        with patch.object(Program, 'stop', stop):
            self.check_supervisor_failure(14)

    def test_defaults_are_mjpeg_preview10(self):
        a=parser().parse_args([])
        self.assertEqual(a.record_input,'mjpeg');self.assertEqual(a.preview_fps,10);self.assertEqual(a.preview,'on')
    def test_duration_validation_precedes_camera_open(self):
        with patch('vrecorder.session_cli.usb.discover_cameras') as discover:
            with self.assertRaises(ValueError):configure(parser().parse_args(['--auto-record']))
            discover.assert_not_called()
    def test_synthetic_cli_two_timed_recordings_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)/'session'
            status=main(['--synthetic','--width','64','--height','48','--fps','60','--headless',
                         '--auto-record','--duration','.3','--recordings','2','--output',str(folder)])
            self.assertEqual(status,0)
            session=json.loads((folder/'session.json').read_text());self.assertEqual(session['record_input'],'mjpeg')
            self.assertEqual(len(session['records']),2)
            for r in session['records']:
                self.assertEqual(r['session_status'],'completed');self.assertTrue(r['integrity']['passed'])
                self.assertTrue((folder/(r['name']+'.pts')).exists())
    def test_invalid_manual_exposure_preserved_in_settings(self):
        a=parser().parse_args(['--synthetic','--exposure','10','--fps','200'])
        config,duration=configure(a)
        self.assertEqual(config.fps,200) # synthetic owns no camera/control writes
    def test_ctrl_c_closes_session_without_return_in_finally(self):
        from unittest.mock import Mock
        session=Mock();session.summary={};session.gate.owner_error=None;session.gate.records=[]
        with tempfile.TemporaryDirectory() as tmp,patch('vrecorder.session_cli.Session',return_value=session),patch('vrecorder.session_cli.run_ui',side_effect=KeyboardInterrupt):
            self.assertEqual(main(['--synthetic','--headless','--output',str(Path(tmp)/'unused')]),0)
        session.open.assert_called_once();session.close.assert_called_once_with(normal_stop=True)
