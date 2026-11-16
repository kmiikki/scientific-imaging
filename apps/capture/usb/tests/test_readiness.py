"""Monotonic stabilization plus camera-free production delivery/gate integration."""
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import multiprocessing as mp
import threading
from vrecorder.preview import GuiStop
from vrecorder.readiness import Readiness
from vrecorder.session import Session,RecordGate,arguments
from vrecorder.session_cli import parser,configure,run_ui


class Clock:
    def __init__(self):self.now=0.
    def __call__(self):return self.now
    def advance(self,n):self.now+=n


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.clock=Clock();self.r=Readiness(clock=self.clock);self.r.capture_started()
    def ready(self):
        self.r.frame_received();self.clock.advance(2);self.r.require_ready()
    def test_no_frame_not_ready(self):
        self.clock.advance(100);self.assertEqual(self.r.summary()['state'],'NOT_READY')
        self.assertFalse(self.r.summary()['first_frame_received'])
    def test_first_frame_starts_timer(self):
        self.r.frame_received();self.assertEqual(self.r.summary()['state'],'WARMING_UP')
        self.assertIsNone(self.r.summary()['startup_warmup_seconds_actual'])
    def test_1_9_seconds_is_not_ready(self):
        self.r.frame_received();self.clock.advance(1.9)
        with self.assertRaises(RuntimeError):self.r.require_ready()
    def test_exact_two_seconds_ready(self):
        self.ready();self.assertEqual(self.r.summary()['startup_warmup_seconds_actual'],2)
    def test_late_first_frame_does_not_use_launch_time(self):
        self.clock.advance(5);self.r.frame_received();self.clock.advance(1.9)
        self.assertEqual(self.r.summary()['state'],'WARMING_UP')
        self.clock.advance(.1);self.r.require_ready()
    def test_long_preview_does_not_repeat_warmup(self):
        self.ready();self.clock.advance(10);self.r.require_ready()
        self.assertEqual(self.r.summary()['startup_warmup_seconds_actual'],2)
    def test_reopen_requires_new_warmup(self):
        self.ready();self.r.capture_stopped();self.assertEqual(self.r.summary()['state'],'NOT_READY')
        self.r.capture_started();self.assertFalse(self.r.summary()['first_frame_received'])
        self.r.frame_received();self.assertEqual(self.r.summary()['state'],'WARMING_UP')
        self.assertEqual(self.r.summary()['capture_generation'],2)
    def test_fps_mode_change_no_startup_delay(self):
        self.ready();token=self.r.begin_mode_change()
        self.assertTrue(self.r.mode_applied_verified(token,verified=True))
        self.assertTrue(self.r.new_mode_frame(token));self.r.require_ready()
        self.assertEqual(self.clock.now,2)
    def test_mode_requires_apply_verify_and_new_frame(self):
        self.ready();token=self.r.begin_mode_change()
        self.assertFalse(self.r.new_mode_frame(token))
        self.assertFalse(self.r.mode_applied_verified(token,verified=False))
        with self.assertRaises(RuntimeError):self.r.require_ready()
        self.r.mode_applied_verified(token,verified=True)
        with self.assertRaises(RuntimeError):self.r.require_ready()
        self.r.new_mode_frame(token);self.r.require_ready()
    def test_resolution_format_settle_frames_without_seconds(self):
        r=Readiness(mode_settle_frames=2,clock=self.clock);r.capture_started();r.frame_received();self.clock.advance(2);r.require_ready()
        token=r.begin_mode_change();r.mode_applied_verified(token,verified=True)
        self.assertFalse(r.new_mode_frame(token));self.assertTrue(r.new_mode_frame(token));r.require_ready()
        self.assertEqual(self.clock.now,2)
    def test_unsupported_readback_is_explicit(self):
        self.ready();token=self.r.begin_mode_change(verification_required=False)
        self.r.mode_applied_verified(token);self.r.new_mode_frame(token);self.r.require_ready()
    def test_stale_mode_token_rejected(self):
        self.ready();old=self.r.begin_mode_change();new=self.r.begin_mode_change()
        self.assertFalse(self.r.mode_applied_verified(old,verified=True))
        self.r.mode_applied_verified(new,verified=True);self.assertFalse(self.r.new_mode_frame(old))
        with self.assertRaises(RuntimeError):self.r.require_ready()
    def test_control_settle_is_separate_and_starts_after_apply(self):
        self.ready();token=self.r.begin_control_change(settle_seconds=.25)
        self.clock.advance(5);self.assertFalse(self.r.control_applied_verified(token))
        self.r.control_applied_verified(token,verified=True);self.clock.advance(.24)
        with self.assertRaises(RuntimeError):self.r.require_ready()
        self.clock.advance(.01);self.r.require_ready()
        self.assertEqual(self.r.summary()['startup_warmup_seconds_actual'],2)
    def test_pending_mode_and_control_both_required(self):
        self.ready();mode=self.r.begin_mode_change();control=self.r.begin_control_change(settle_seconds=.5)
        self.r.mode_applied_verified(mode,verified=True);self.r.new_mode_frame(mode)
        with self.assertRaises(RuntimeError):self.r.require_ready()
        self.r.control_applied_verified(control,verified=True);self.clock.advance(.5);self.r.require_ready()
    def test_wall_clock_and_image_do_not_affect_readiness(self):
        with patch('time.time',return_value=-999999):
            # The delivery event has no brightness/color/image argument at all.
            self.ready();self.r.require_ready()
    def test_gui_stop_flag_has_no_process_owned_lock(self):
        stop=GuiStop(mp.get_context('spawn'));self.assertFalse(stop.wait(.01))
        stop.set();self.assertTrue(stop.wait());self.assertFalse(hasattr(stop.flag,'get_lock'))
    def test_gui_stop_wakes_indefinite_consumer(self):
        stop=GuiStop(mp.get_context('spawn'));worker=threading.Thread(target=stop.wait)
        worker.start();stop.set();worker.join(.2);self.assertFalse(worker.is_alive())
    def test_invalid_parameters(self):
        for value in (-1,float('inf'),float('nan')):
            with self.assertRaises(ValueError):Readiness(value)
        with self.assertRaises(ValueError):Readiness(mode_settle_frames=0)
    def test_cli_defaults_and_config(self):
        a=parser().parse_args(['--synthetic','--output','/tmp/readiness-unused'])
        b,_=configure(a);self.assertEqual(b.startup_warmup_seconds,2)
        self.assertEqual(b.mode_settle_frames,1);self.assertEqual(b.control_settle_seconds,0)
    def test_gate_rejects_without_reserving_a_clip(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate=RecordGate(Path(tmp),lambda *a,**k:None);gate.readiness=self.r;gate.opened()
            with self.assertRaises(RuntimeError):gate.start('early')
            self.assertIsNone(gate.active);self.assertEqual(list(Path(tmp).iterdir()),[])
            self.ready();gate.start('later')
            self.assertTrue(gate.active[1]['readiness']['startup_warmup_completed_before_recording'])
            gate.stop()


class DeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        subprocess.run(['sh',str(Path(__file__).resolve().parents[1]/'vrecorder/native/build.sh')],check=True,capture_output=True)
    def create(self,tmp,extra=()):
        return Session(arguments(['--output',str(Path(tmp)/'session'),'--synthetic','--width','160','--height','100','--fps','60',
                                  '--record-input','mjpeg','--preview','on','--analysis','off','--startup-warmup-seconds','.2',*extra]))
    def clip(self,s,name):
        s.gate.start(name);deadline=time.monotonic()+3
        while s.gate.state=='ARMING' and time.monotonic()<deadline:s.wait(.02,'arming')
        self.assertEqual(s.gate.state,'RECORDING');s.wait(.15,'record');return s.gate.stop()
    def test_two_clips_one_warmup_preview_and_setup_frames_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.create(tmp)
            try:
                s.open();pid=s.process.pid;warm=s.readiness.summary();setup_count=s.gate.count
                self.assertGreater(setup_count,0);self.assertGreater(s.reader.frames,0)
                self.assertGreaterEqual(warm['startup_warmup_seconds_actual'],.2)
                for name in ('one','two'):
                    r=self.clip(s,name);self.assertEqual(r['session_status'],'completed')
                    self.assertEqual(r['readiness']['capture_generation'],1)
                    self.assertEqual(r['readiness']['startup_warmup_seconds_actual'],warm['startup_warmup_seconds_actual'])
                    self.assertGreater(r['first_owner_packet_index'],setup_count)
                    self.assertEqual(r['accepted_packets'],r['pts']['frames'])
                    self.assertFalse(r['integrity']['sequence_available']);self.assertIsNone(r['integrity']['missing_frames'])
                    self.assertEqual(s.process.pid,pid)
            finally:s.close()
            summary=json.loads((s.directory/'session.json').read_text());self.assertEqual(summary['readiness']['capture_generation'],1)
    def test_nonblocking_open_gate_cannot_bypass_warmup(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.create(tmp,['--startup-warmup-seconds','.5'])
            try:
                s.open(wait=False)
                with self.assertRaises(RuntimeError):s.gate.start('too-early')
                self.assertIsNone(s.gate.active);s.wait_ready(5)
                self.assertEqual(self.clip(s,'ready')['session_status'],'completed')
            finally:s.close()
    def test_auto_record_requires_completed_warmup(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.create(tmp)
            try:
                s.open()
                a=parser().parse_args(['--auto-record','--duration','.15','--setup-seconds','0'])
                run_ui(s,a,.15)
                self.assertTrue(s.gate.records[0]['readiness']['startup_warmup_completed_before_recording'])
                self.assertGreaterEqual(s.gate.records[0]['readiness']['startup_warmup_seconds_actual'],.2)
            finally:s.close()
