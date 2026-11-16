import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock,patch

from vrecorder.session import BudgetQueue,RecordGate,Session,arguments,read_exact,FRAME,INFO,capture_command


class GateTests(unittest.TestCase):
    def test_pts_analysis_honors_expired_total_deadline(self):
        from vrecorder.pts_disk import analyze_disk
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'t.pts';path.write_text('# timecode format v2\n0\n8\n')
            with self.assertRaises(TimeoutError):analyze_disk(path,Path(tmp)/'out.png',deadline=time.monotonic()-1)
            self.assertFalse(list(Path(tmp).glob('session-pts-*')))
    def test_seek_rounding_compares_the_same_actual_packet_pts(self):
        from vrecorder.validate_mkv import validate
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'quantized.mkv'
            subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=32x32:rate=250',
                '-frames:v','100','-c:v','ffv1','-level','3','-fps_mode','passthrough',
                '-enc_time_base','1:1000','-bsf:v','setts=duration=5',str(path)],check=True)
            result=validate(path)
            check=result['seek_checks'][0]
            self.assertTrue(check['match']);self.assertAlmostEqual(check['seconds'],.10025)
            self.assertAlmostEqual(check['returned_pts_s'],.100)
    def test_queue_bytes_and_packet_count_are_bounded(self):
        q=BudgetQueue(max_bytes=6,max_packets=2);q.put(b'abc');q.put(b'def')
        with self.assertRaises(BufferError):q.put(b'x')
        self.assertEqual(q.get(),b'abc');q.close();self.assertEqual(q.get(),b'def');self.assertIsNone(q.get())
        with self.assertRaises(BrokenPipeError):q.put(b'x')
        q=BudgetQueue(max_bytes=100,max_packets=1);q.put(b'a')
        with self.assertRaises(BufferError):q.put(b'b')
    def test_wire_partial_reads_and_truncation(self):
        class Short(io.BytesIO):
            def read(self,n):return super().read(min(n,3))
        self.assertEqual(read_exact(Short(b'abcdefg'),7),b'abcdefg')
        with self.assertRaises(EOFError):read_exact(Short(b'ab'),3)
        self.assertIsNone(read_exact(Short(b''),3,True))
    def test_stop_during_startup_cancels_without_spawning_muxer(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate=RecordGate(Path(tmp),lambda *a,**k:None);gate.opened();gate.start('early')
            with patch('vrecorder.session.MuxWorker') as mux:
                # No keyframe has yet been delivered. STOP is a gate fence.
                gate.packet(FRAME.pack(0,0,0,0,0),(0,0,0,0,0));result=gate.stop();mux.assert_not_called()
            self.assertEqual(gate.state,'OPEN_PREVIEW');self.assertEqual(result['session_status'],'cancelled-before-first-keyframe')
            self.assertFalse((Path(tmp)/'early.mkv').exists())
    def test_output_path_error_leaves_preview_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate=RecordGate(Path(tmp),lambda *a,**k:None);gate.opened()
            with self.assertRaises(ValueError):gate.start('../bad')
            (Path(tmp)/'existing.mkv').write_bytes(b'old')
            with self.assertRaises(FileExistsError):gate.start('existing')
            with patch('vrecorder.session.atomic_bytes',side_effect=PermissionError('read-only output')):
                with self.assertRaises(PermissionError):gate.start('blocked')
            self.assertEqual(gate.state,'OPEN_PREVIEW');self.assertIsNone(gate.active)
    def test_invalid_transitions_and_keyframe_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate=RecordGate(Path(tmp),lambda *a,**k:None)
            with self.assertRaises(RuntimeError):gate.start('bad')
            gate.opened();gate.start('ok')
            with self.assertRaises(RuntimeError):gate.start('another')
            gate.stop()
    def test_capture_graph_has_one_input_and_no_finite_duration(self):
        a=arguments(['--output','/tmp/new']);cmd=capture_command(a,42,43)
        self.assertEqual(cmd.count('-i'),1);self.assertNotIn('-t',cmd)
        self.assertIn('pipe:42',cmd);self.assertIn('matroska',cmd)
        self.assertNotIn('-r',cmd);self.assertNotIn('setpts',' '.join(cmd))
        a=arguments(['--output','/tmp/new','--fps','200']);self.assertFalse(a.preview)
        a=arguments(['--output','/tmp/new','--fps','200','--preview','on']);self.assertTrue(a.preview)
    def test_preview_fps_is_independent_and_decimates_first(self):
        for capture in (30,60,120,200):
            for preview in (5,10,15,30):
                a=arguments(['--output','/tmp/new','--fps',str(capture),'--preview-fps',str(preview)])
                graph=capture_command(a,42,43)[capture_command(a,42,43).index('-filter_complex')+1]
                self.assertLess(graph.index('select='),graph.index('scale='))
                self.assertNotIn('setpts',graph);self.assertNotIn('-r',capture_command(a,42,43))
                self.assertEqual(a.preview_fps,preview);self.assertEqual(a.fps,capture)


class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        subprocess.run(['sh',str(Path(__file__).resolve().parents[1]/'vrecorder/native/build.sh')],check=True,capture_output=True)
    def session(self,tmp,extra=()):
        a=arguments(['--output',str(Path(tmp)/'out'),'--synthetic','--width','160','--height','100',
                     '--fps','60',*extra])
        s=Session(a)
        try:s.open();return s
        except BaseException:s.close();raise
    def wait_recording(self,s):
        deadline=time.monotonic()+3
        while s.gate.state=='ARMING' and time.monotonic()<deadline:s.wait(.05,'start-test')
        self.assertEqual(s.gate.state,'RECORDING')
    def assert_closed(self,s):
        self.assertEqual(s.process.poll(),0);self.assertEqual(s.bridge.poll(),0)
        self.assertTrue(s.summary['packet_reader_stopped'])
        if s.reader:self.assertTrue(s.summary['preview_reader']['stopped'])
    def test_slow_preview_consumer_preserves_record_and_bounded_slot(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--gui-policy','slow','--analysis','off'])
            try:
                s.wait(.3,'setup');owner=s.process.pid
                s.gate.start('slow-preview');self.wait_recording(s);s.wait(.7,'record');result=s.gate.stop()
                self.assertEqual(result['session_status'],'completed')
                self.assertEqual(result['accepted_packets'],result['pts']['frames'])
                self.assertGreater(result['pts']['frames'],30)
                self.assertGreater(s.slot.overwritten,0);self.assertEqual(len(s.slot.data),s.slot.size)
                self.assertEqual(owner,s.process.pid);self.assertIsNone(s.process.poll())
            finally:s.close()
            self.assert_closed(s)
    def test_two_recordings_and_preview_between(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                s.wait(.3,'setup');owner=s.process.pid
                for name in ('record1','record2'):
                    s.gate.start(name);self.wait_recording(s);s.wait(.5,name);result=s.gate.stop()
                    self.assertEqual(result['session_status'],'completed');self.assertGreater(result['pts']['frames'],20)
                    self.assertEqual(result['pts']['frames'],result['accepted_packets']);self.assertEqual(result['decode_check_returncode'],0)
                    self.assertEqual(result['pts_analysis']['first_pts_ms'],0)
                    self.assertIsNone(result['pts_analysis']['startup_gap'])
                    before=s.reader.frames;s.wait(.3,'between');self.assertGreater(s.reader.frames,before)
                    self.assertEqual(s.process.pid,owner);self.assertIsNone(s.process.poll())
            finally:s.close()
            self.assert_closed(s)
    def test_preview_reader_failure_does_not_stop_owner_or_recording(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview-fault','failure'])
            try:
                s.wait(2.3,'preview-fault');self.assertIsNotNone(s.reader.error)
                s.gate.start('after-reader-fault');self.wait_recording(s);s.wait(.4,'record');r=s.gate.stop()
                self.assertEqual(r['session_status'],'completed');self.assertIsNone(s.process.poll())
            finally:s.close()
            self.assert_closed(s)
    def test_gui_close_does_not_close_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--gui-policy','closed'])
            try:
                s.wait(2.5,'close-gui');self.assertTrue(s.slot.closed.value);self.assertIsNone(s.process.poll())
                before=s.reader.frames;s.wait(.3,'still-preview-reader');self.assertGreater(s.reader.frames,before)
            finally:s.close()
            self.assert_closed(s)
    def test_recorder_child_kill_is_reaped_and_second_record_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off'])
            try:
                s.gate.start('broken');self.wait_recording(s);s.wait(.2,'record');child=s.gate.worker.process
                child.kill();s.wait(.1,'kill-child');r=s.gate.stop() or s.gate.records[-1]
                self.assertEqual(r['session_status'],'failed');self.assertIsNotNone(child.poll());self.assertIsNone(s.process.poll())
                s.gate.start('recovered');self.wait_recording(s);s.wait(.4,'recovered');r=s.gate.stop()
                self.assertEqual(r['session_status'],'completed')
            finally:s.close()
            self.assert_closed(s)
    def test_actual_file_write_error_is_record_only_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off'])
            try:
                # RLIMIT_FSIZE causes actual write(EFBIG), not a simulated Python error.
                s.gate.start('disk-broken',byte_limit=4096);self.wait_recording(s);s.wait(.4,'disk-limit');r=s.gate.stop() or s.gate.records[-1]
                self.assertEqual(r['session_status'],'failed');self.assertIsNone(s.process.poll())
                log=(s.directory/'disk-broken.mux.log').read_text()
                self.assertTrue('File too large' in log or r['muxer_returncode']==-signal.SIGXFSZ)
            finally:s.close()
            self.assert_closed(s)
    def test_injected_enospc_does_not_leave_zombie(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off'])
            try:
                s.gate.start('enospc',fail_after=3);self.wait_recording(s);s.wait(.4,'enospc');r=s.gate.stop() or s.gate.records[-1]
                self.assertEqual(r['session_status'],'failed');self.assertIn('No space left', (s.directory/'enospc.mux.log').read_text())
            finally:s.close()
            self.assert_closed(s)
    def test_close_without_recording_and_preview_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off']);s.wait(.2,'idle');s.close();s.close()
            self.assert_closed(s);self.assertEqual(s.gate.records,[]);self.assertEqual(s.gate.state,'CLOSED')
    def test_close_during_capture_startup_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=arguments(['--output',str(Path(tmp)/'out'),'--synthetic','--width','160','--height','100','--fps','30','--preview','off'])
            s=Session(a);s.open(wait=False);s.close()
            self.assert_closed(s);self.assertEqual(s.gate.records,[])

    def test_owner_startup_failure_cleanup_reaps_all_children(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=arguments(['--output',str(Path(tmp)/'out'),'--synthetic','--width','160','--height','100','--fps','30'])
            s=Session(a)
            with patch('vrecorder.session.capture_command',return_value=['ffmpeg','-invalid-lab-option']):
                try:
                    with self.assertRaises(RuntimeError):s.open()
                finally:s.close()
            self.assertIsNotNone(s.process.poll());self.assertIsNotNone(s.bridge.poll())
            self.assertFalse(s.gui.is_alive());self.assertTrue(s.summary['preview_reader']['stopped'])
    def test_runtime_preview_off_on_does_not_reopen_or_stop_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                s.wait(.2,'on');pid=s.process.pid;s.set_preview(False)
                generation=s.slot.generation.value;frames=s.reader.frames;s.wait(.3,'off')
                self.assertEqual(s.slot.generation.value,generation);self.assertGreater(s.reader.frames,frames)
                s.set_preview(True);s.wait(.3,'on-again');self.assertGreater(s.slot.generation.value,generation)
                self.assertEqual(s.process.pid,pid);self.assertIsNone(s.process.poll())
            finally:s.close()
    def test_gui_process_failure_is_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                old=s.gui.pid;s.gui.kill();s.gui.join(2);s.wait(.2,'gui-killed')
                s.set_preview(True);self.assertNotEqual(s.gui.pid,old);self.assertTrue(s.gui.is_alive())
                s.gate.start('after-gui');self.wait_recording(s);s.wait(.2,'record');r=s.gate.stop()
                self.assertEqual(r['session_status'],'completed');self.assertIsNone(s.process.poll())
            finally:s.close()
    def test_recorder_hang_is_bounded_and_capture_survives(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off'])
            try:
                s.gate.start('hung');self.wait_recording(s);child=s.gate.worker.process
                os.kill(child.pid,signal.SIGSTOP);s.wait(3,'hang');began=time.monotonic();r=s.gate.stop() or s.gate.records[-1]
                self.assertLess(time.monotonic()-began,10);self.assertEqual(r['session_status'],'failed')
                self.assertIsNotNone(child.poll());self.assertIsNone(s.process.poll())
            finally:s.close()
    def test_closed_record_pipe_is_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off'])
            try:
                s.gate.start('pipe');self.wait_recording(s);s.gate.worker.input.close();s.wait(.2,'pipe-close')
                r=s.gate.stop() or s.gate.records[-1];self.assertEqual(r['session_status'],'failed');self.assertIsNone(s.process.poll())
            finally:s.close()
    def test_repeated_recordings_standalone_seek_and_close_after_finalization(self):
        from vrecorder.validate_mkv import validate
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off','--analysis','off'])
            try:
                pid=s.process.pid
                for n in range(4):
                    s.gate.start('repeat'+str(n));self.wait_recording(s);s.wait(.2,'record');r=s.gate.stop()
                    self.assertEqual(r['session_status'],'completed');self.assertTrue(r['remux_pts_identical'])
                    self.assertEqual(pid,s.process.pid)
                result=validate(s.directory/'repeat3.mkv');self.assertTrue(result['cues'])
            finally:s.close()
            self.assert_closed(s)
    def test_mjpeg_broker_child_encode_and_restart(self):
        from vrecorder.validate_mkv import validate
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--record-input','mjpeg','--preview','off','--analysis','off'])
            try:
                self.assertEqual(s.summary['wire_info'][2],7)
                for name in ('first','second'):
                    s.gate.start(name);self.wait_recording(s);s.wait(.4,'record');r=s.gate.stop()
                    self.assertEqual(r['session_status'],'completed');self.assertTrue(r['remux_pts_identical'])
                result=validate(s.directory/'second.mkv');self.assertEqual(result['stream']['codec_name'],'ffv1')
            finally:s.close()
    def test_known_color_metadata_survives_matroska_broker(self):
        original=capture_command
        def with_color(a,fd,preview):
            cmd=original(a,fd,preview);i=cmd.index('-enc_time_base');cmd[i:i]=['-vf','setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709'];return cmd
        with tempfile.TemporaryDirectory() as tmp:
            with patch('vrecorder.session.capture_command',side_effect=with_color):s=self.session(tmp,['--preview','off','--record-input','ffv1'])
            try:
                self.assertEqual(s.summary['wire_info'][7:10],[1,1,1],s.summary['wire_info'])
                s.gate.start('color');self.wait_recording(s);s.wait(.3,'color');r=s.gate.stop()
                self.assertEqual(r['session_status'],'completed')
                info=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',str(s.directory/'color.mkv')]))['streams'][0]
                self.assertEqual(info['color_range'],'tv')
                for field in ('color_space','color_primaries','color_transfer'):self.assertEqual(info[field],'bt709')
            finally:s.close()
    def test_mjpeg_encoder_spawn_failure_reaps_feeder(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--record-input','mjpeg','--preview','off']);real=subprocess.Popen;children=[]
            def spawning(argv,*a,**k):
                if argv[0]=='ffmpeg':raise OSError('encoder spawn failed')
                child=real(argv,*a,**k);children.append(child);return child
            try:
                with patch('vrecorder.session.subprocess.Popen',side_effect=spawning):
                    s.gate.start('spawn-failure');s.wait(.3,'failed-start');s.gate.stop()
                self.assertEqual(s.gate.records[-1]['session_status'],'failed')
                self.assertTrue(children);self.assertTrue(all(c.poll() is not None for c in children))
                self.assertIsNone(s.process.poll())
            finally:s.close()
    def test_capture_demux_spawn_failure_closes_parent_fds(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=arguments(['--output',str(Path(tmp)/'out'),'--synthetic','--width','160','--height','100'])
            s=Session(a)
            with patch('vrecorder.session.subprocess.Popen',side_effect=PermissionError('demux unavailable')):
                try:
                    with self.assertRaises(PermissionError):s.open()
                finally:s.close()
            self.assertEqual(s.startup_fds,set());self.assertTrue(s.bridge_log.closed)
            self.assertFalse(s.reader_thread.is_alive());self.assertFalse(s.gui.is_alive())
    def test_independent_crc_detects_corrupted_slice(self):
        from vrecorder.session import BRIDGE
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--preview','off','--analysis','off'])
            try:
                s.gate.start('crc');self.wait_recording(s);s.wait(.2,'record');doc=s.gate.stop()
                self.assertEqual(doc['packet_crc']['bad_count'],0)
                path=s.directory/'crc.mkv'
                with path.open('rb') as data:wire=subprocess.check_output([str(BRIDGE),'demux'],stdin=data)
                info=INFO.unpack(wire[:INFO.size]);offset=INFO.size+info[-1]
                size=FRAME.unpack(wire[offset:offset+FRAME.size])[0];offset+=FRAME.size
                payload=wire[offset:offset+size];blob=bytearray(path.read_bytes());pos=blob.find(payload)
                self.assertGreaterEqual(pos,0);blob[pos+size//2]^=1
                damaged=s.directory/'damaged.mkv';damaged.write_bytes(blob)
                result=subprocess.run([str(BRIDGE.with_name('ffv1_crc')),'--assume-v3-ec1',str(damaged)],capture_output=True,text=True)
                self.assertEqual(result.returncode,1);self.assertGreater(json.loads(result.stdout)['bad_count'],0)
            finally:s.close()
