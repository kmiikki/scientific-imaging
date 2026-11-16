"""Phase 2: fake-clock, explicit-receipt tests. No sleeps or application effects."""
from dataclasses import replace, FrozenInstanceError
from fractions import Fraction
from pathlib import Path
import ast
import unittest
from unittest.mock import patch
from camera_program_support import compile_doc, document, registry
from capture_common.program import load_program, compile_program
from capture_common.program.coordinator import Coordinator
from capture_common.program.runtime_model import (State, CoordinatorError,
    TriggerOccurrence, ApplyReceipt, ApplyRequest, InputDecision)


class Clock:
    def __init__(self): self.now = 0
    def __call__(self): return self.now
    def set(self, seconds): self.now = int(Fraction(str(seconds))*1_000_000_000)


def edge(id='end', to=None, priority=1, **when):
    return dict(id=id,to=to,priority=priority,when=when or {'after_s':10})


def event(id='e', at=1, **settings):
    return dict(id=id,after_s=at,set=settings or {'fps':60})


def plan(edges=(), events=(), extra=(), triggers=()):
    doc=document()
    doc['phases'][0]['transitions']=list(edges)
    doc['phases'][0]['events']=list(events)
    doc['phases']+=list(extra)
    doc['triggers']=list(triggers)
    return compile_doc(doc)


def phase(id='b', transitions=(), capture=False):
    return dict(id=id,capture=capture,transitions=list(transitions))


class CoordinatorTests(unittest.TestCase):
    def make(self, compiled=None, **kwargs):
        self.clock=Clock()
        self.c=Coordinator(compiled or plan(),clock=self.clock,id_factory=lambda:'execution-1',**kwargs)
        return self.c

    def ack(self, request=None, success=True, **kwargs):
        request=request or self.c.snapshot().active_operation
        return self.c.submit_receipt(ApplyReceipt(request.operation_id,request.execution_id,
            request.phase_generation,success,self.clock.now,**kwargs))

    def active(self, compiled=None, **kwargs):
        self.make(compiled,**kwargs)
        self.initial=self.c.start()
        self.ack(self.initial)
        return self.c

    def trigger(self, id='o', trigger='go', source='manual', **kwargs):
        snap=self.c.snapshot()
        return TriggerOccurrence(id,snap.execution_id,snap.phase_generation,trigger,source,
                                 self.clock.now,snap.phase_id,**kwargs)

    def triggers_plan(self, edges=None, events=()):
        return plan(edges or [edge('go-edge',trigger='go')],events=events,
                    triggers=[dict(id='go',source='manual'),dict(id='unused',source='manual')])

    def kinds(self): return [e.kind for e in self.c.snapshot().provenance]

    def test_unloaded_load(self):
        c=self.make(); d=Coordinator(clock=self.clock,id_factory=lambda:'x')
        self.assertEqual(d.snapshot().state,State.UNLOADED)
        d.load(plan()); self.assertEqual(d.snapshot().state,State.LOADED)

    def test_initial_receipt_required(self):
        self.make(); req=self.c.start()
        s=self.c.snapshot(); self.assertEqual(s.state,State.TRANSITIONING)
        self.assertIsNone(s.phase_id); self.assertEqual(s.phase_generation,0)
        self.assertIsNone(s.phase_elapsed_s)
        self.ack(req);s=self.c.snapshot()
        self.assertEqual((s.state,s.phase_id,s.phase_generation),(State.ACTIVE,'a',1))

    def test_invalid_state_calls(self):
        self.make()
        for call in (self.c.pause,self.c.resume):
            with self.assertRaises(CoordinatorError):call()
        self.c.start()
        for call in (self.c.start,self.c.pause,self.c.resume,lambda:self.c.load(plan())):
            with self.assertRaises(CoordinatorError):call()

    def test_invalid_load_preserves_loaded(self):
        self.make();before=self.c.snapshot()
        with self.assertRaises(CoordinatorError):self.c.load('json')
        self.assertEqual(before,self.c.snapshot())

    def test_initial_latency_program_origin(self):
        self.make();self.c.start();self.clock.set(3);self.ack()
        s=self.c.snapshot();self.assertEqual(s.program_elapsed_s,3);self.assertEqual(s.phase_elapsed_s,0)

    def test_transition_latency_program_clock(self):
        self.active(plan([edge('next','b',after_s=2)],extra=[phase()]))
        self.clock.set(2);req=self.c.advance();self.clock.set(5)
        self.assertEqual(self.c.snapshot().phase_elapsed_s,2)
        self.ack(req);s=self.c.snapshot()
        self.assertEqual((s.program_elapsed_s,s.phase_elapsed_s,s.phase_generation),(5,0,2))

    def test_delayed_receipt_not_backdated(self):
        self.make();req=self.c.start();self.clock.set(3)
        r=ApplyReceipt(req.operation_id,req.execution_id,0,True,1_000_000_000)
        self.c.submit_receipt(r);self.assertEqual(self.c.snapshot().phase_elapsed_s,0)
        log=self.c.snapshot().provenance[-2]
        self.assertEqual(log.details['acknowledgement_delay_ns'],2_000_000_000)

    def test_after_exact_boundary(self):
        self.active(plan([edge(after_s=0.1)]));self.clock.set('0.099999999')
        self.assertIsNone(self.c.advance());self.clock.set('0.1')
        req=self.c.advance();self.assertEqual(req.eligible_program_s,Fraction(1,10))

    def test_absolute_exact_boundary(self):
        self.active(plan([edge(at_program_s=2)]));self.clock.set('1.999999999')
        self.assertIsNone(self.c.advance());self.clock.set(2);self.assertEqual(self.c.advance().intent,'complete')

    def test_relative_not_preexpired(self):
        self.make(plan([edge(after_s=2)]));self.c.start();self.clock.set(10);self.ack()
        self.assertIsNone(self.c.advance());self.clock.set(12);self.assertIsNotNone(self.c.advance())

    def test_timer_lateness(self):
        self.active(plan([edge(after_s=2)]));self.clock.set(7);req=self.c.advance()
        self.assertEqual(req.requested_program_s-req.eligible_program_s,5)

    def test_expired_target_skip(self):
        self.active(plan([edge('next','b',after_s=2)],extra=[phase('b',[edge(at_program_s=3)])]))
        self.clock.set(4);req=self.c.advance();self.assertEqual(req.intent,'complete')
        self.assertIsNone(req.target_phase_id);self.assertIn('phase_skipped_deadline_expired',self.kinds())
        self.assertEqual(self.c.snapshot().phase_generation,1)

    def test_chained_skip(self):
        self.active(plan([edge('next','b',after_s=2)],extra=[
            phase('b',[edge('bc','c',at_program_s=3)]),phase('c',[edge(at_program_s=4)])]))
        self.clock.set(5);req=self.c.advance();self.assertEqual(req.intent,'complete')
        self.assertEqual(self.kinds().count('phase_skipped_deadline_expired'),2)

    def test_initial_zero_absolute_skip(self):
        self.make(plan([edge(at_program_s=0)]));req=self.c.start()
        self.assertEqual(req.intent,'complete');self.ack(req)
        self.assertEqual(self.c.snapshot().state,State.COMPLETED)
        self.assertEqual(self.c.snapshot().phase_generation,0)

    def test_relative_target_enters(self):
        self.active(plan([edge('next','b',after_s=2)],extra=[phase('b',[edge(after_s=1)])]))
        self.clock.set(10);self.assertEqual(self.c.advance().target_phase_id,'b')

    def test_skip_earliest_then_priority(self):
        self.active(plan([edge('next','b',after_s=1)],extra=[phase('b',[
            edge('late',None,0,at_program_s=4),edge('early',None,10,at_program_s=2)])]))
        self.clock.set(5);self.assertEqual(self.c.advance().transition_id,'early')

    def test_indefinite_not_implicit_completion(self):
        self.active();self.clock.set(1_000_000);self.assertIsNone(self.c.advance())
        self.assertEqual(self.c.snapshot().state,State.ACTIVE)

    def test_completion_needs_receipt(self):
        self.active(plan([edge(after_s=1)]));self.clock.set(1);req=self.c.advance()
        self.assertEqual(self.c.snapshot().state,State.TRANSITIONING)
        self.ack(req);self.assertEqual(self.c.snapshot().state,State.COMPLETED)
        self.assertFalse(self.c.snapshot().capture)

    def test_terminal_requires_fresh_coordinator(self):
        self.active();self.ack(self.c.stop())
        for call in (self.c.start,lambda:self.c.load(plan()),self.c.resume):
            with self.assertRaises(CoordinatorError):call()
        other=Coordinator(plan(),clock=self.clock,id_factory=lambda:'fresh')
        self.assertEqual(other.start().execution_id,'fresh')

    def test_manual_trigger(self):
        self.active(self.triggers_plan());self.assertTrue(self.c.submit_trigger(self.trigger()).accepted)
        req=self.c.advance();self.assertEqual(req.transition_id,'go-edge')
        self.assertEqual(req.trigger.occurrence_id,'o')

    def test_motion_same_path(self):
        doc=document();doc.update(capture_domain='timelapse',profile='timelapse.v1',triggers=[
            dict(id='go',source='motion',parameters=dict(detector_ref='detector',emit='onset'))])
        doc['phases'][0].update(settings=dict(interval_s=1),transitions=[edge(trigger='go')])
        self.active(compile_doc(doc));self.assertTrue(self.c.submit_trigger(self.trigger(source='motion')).accepted)
        self.assertEqual(self.c.advance().trigger.source,'motion')

    def test_unmatched_trigger(self):
        self.active(self.triggers_plan());self.assertEqual(self.c.submit_trigger(self.trigger(trigger='unused')).reason,'unmatched_trigger')

    def test_unknown_trigger(self):
        self.active(self.triggers_plan());self.assertEqual(self.c.submit_trigger(self.trigger(trigger='missing')).reason,'unknown_trigger')

    def test_wrong_source(self):
        self.active(self.triggers_plan());self.assertEqual(self.c.submit_trigger(self.trigger(source='motion')).reason,'wrong_source')

    def test_wrong_execution(self):
        self.active(self.triggers_plan());o=replace(self.trigger(),execution_id='old')
        self.assertEqual(self.c.submit_trigger(o).reason,'wrong_execution')

    def test_wrong_phase(self):
        self.active(self.triggers_plan());self.assertEqual(self.c.submit_trigger(replace(self.trigger(),phase_id='b')).reason,'wrong_phase')

    def test_stale_generation(self):
        self.active(self.triggers_plan());self.assertEqual(self.c.submit_trigger(replace(self.trigger(),phase_generation=0)).reason,'stale_generation')

    def test_bool_generation(self):
        self.active(self.triggers_plan());self.assertFalse(self.c.submit_trigger(replace(self.trigger(),phase_generation=True)).accepted)

    def test_duplicate_occurrence(self):
        self.active(self.triggers_plan());o=self.trigger();self.c.submit_trigger(o)
        self.assertEqual(self.c.submit_trigger(o).reason,'duplicate_occurrence')

    def test_paused_trigger(self):
        self.active(self.triggers_plan());self.c.pause()
        self.assertEqual(self.c.submit_trigger(self.trigger()).reason,'state_rejects_trigger')

    def test_transition_trigger(self):
        self.active(self.triggers_plan());o=self.trigger();self.c.submit_trigger(o);self.c.advance()
        self.assertEqual(self.c.submit_trigger(o).reason,'state_rejects_trigger')

    def test_terminal_trigger(self):
        self.active(self.triggers_plan());o=self.trigger();self.ack(self.c.stop())
        self.assertFalse(self.c.submit_trigger(o).accepted)

    def test_queue_exact_capacity(self):
        self.active(self.triggers_plan())
        for i in range(256):self.assertTrue(self.c.submit_trigger(self.trigger(str(i))).accepted)
        self.assertEqual(self.c.snapshot().pending_occurrences,256)
        self.assertEqual(self.c.submit_trigger(self.trigger('overflow')).reason,'occurrence_capacity')
        self.assertEqual(self.c.snapshot().pending_occurrences,256)

    def test_dedup_cleared_on_exit(self):
        self.active(plan([edge('next','b',trigger='go')],extra=[phase('b',[edge(trigger='go')])],
                         triggers=[dict(id='go',source='manual')]))
        old=self.trigger();self.c.submit_trigger(old);self.ack(self.c.advance())
        self.assertEqual(self.c.snapshot().dedup_count,0)
        self.assertFalse(self.c.submit_trigger(old).accepted)
        self.assertTrue(self.c.submit_trigger(self.trigger()).accepted)

    def test_invalid_timestamp(self):
        self.active(self.triggers_plan());o=replace(self.trigger(),received_monotonic_ns=1)
        self.assertEqual(self.c.submit_trigger(o).reason,'malformed_timestamp')

    def test_observed_time_not_eligibility(self):
        self.active(self.triggers_plan([edge('timer',after_s=2),edge('go-edge',priority=0,trigger='go')]))
        self.clock.set(3);self.c.submit_trigger(self.trigger(observed_monotonic_ns=0))
        self.assertEqual(self.c.advance().transition_id,'timer')

    def test_coordinator_receipt_time_not_backdated(self):
        self.active(self.triggers_plan([edge('timer',after_s=2),edge('go-edge',priority=0,trigger='go')]))
        self.clock.set(3);o=replace(self.trigger(),received_monotonic_ns=0)
        self.c.submit_trigger(o);self.assertEqual(self.c.advance().transition_id,'timer')

    def test_trigger_earlier_than_timer_polled_late(self):
        self.active(self.triggers_plan([edge('timer',priority=20,after_s=2),edge('go-edge',priority=10,trigger='go')]))
        self.clock.set(1);self.c.submit_trigger(self.trigger());self.clock.set(3)
        self.assertEqual(self.c.advance().transition_id,'go-edge')

    def test_exact_tie_priority(self):
        self.active(self.triggers_plan([edge('timer',priority=20,after_s=2),edge('go-edge',priority=10,trigger='go')]))
        self.clock.set(2);self.c.submit_trigger(self.trigger());self.assertEqual(self.c.advance().transition_id,'go-edge')

    def test_same_trigger_occurrence_serial(self):
        self.active(self.triggers_plan());self.c.submit_trigger(self.trigger('first'));self.c.submit_trigger(self.trigger('second'))
        self.assertEqual(self.c.advance().trigger.occurrence_id,'first')
        self.assertIn('trigger_superseded',self.kinds());self.assertEqual(self.c.snapshot().pending_occurrences,0)

    def test_different_trigger_priority(self):
        p=plan([edge('m',priority=20,trigger='go'),edge('u',priority=10,trigger='unused')],triggers=[dict(id='go',source='manual'),dict(id='unused',source='manual')])
        self.active(p);self.c.submit_trigger(self.trigger('first'));self.c.submit_trigger(self.trigger('second',trigger='unused'))
        self.assertEqual(self.c.advance().transition_id,'u')

    def test_json_order_irrelevant(self):
        edges=[edge('later',priority=0,after_s=3),edge('early',priority=9,after_s=2)]
        requests=[]
        for order in (edges,list(reversed(edges))):
            self.active(plan(order));self.clock.set(4);requests.append(self.c.advance())
        self.assertNotEqual(requests[0].provenance['source_sha256'],requests[1].provenance['source_sha256'])
        self.assertEqual(requests[0].provenance['normalized_sha256'],requests[1].provenance['normalized_sha256'])
        self.assertEqual((requests[0].transition_id,requests[0].eligible_program_s),
                         (requests[1].transition_id,requests[1].eligible_program_s))

    def test_event_due(self):
        self.active(plan(events=[event()]));self.clock.set(1);req=self.c.advance()
        self.assertEqual(req.intent,'settings');self.assertEqual(req.settings['fps'],60)
        self.assertEqual(req.event_origins[0].id,'e');self.assertEqual(req.scheduled_phase_s,(Fraction(1),))

    def test_event_before_deadline(self):
        self.active(plan(events=[event()]));self.clock.set('0.999999999');self.assertIsNone(self.c.advance())

    def test_overdue_event_coalescing(self):
        self.active(plan(events=[event('first',1,fps=60),event('second',2,fps=30),event('preview',3,preview_view='fov')]))
        self.clock.set(4);req=self.c.advance()
        self.assertEqual(dict(req.settings),dict(fps=30,preview_view='fov'))
        self.assertEqual([o.id for o in req.event_origins],['first','second','preview'])

    def test_exit_wins_over_overdue_event(self):
        self.active(plan([edge(after_s=3)],[event('e',1)]));self.clock.set(4)
        self.assertEqual(self.c.advance().intent,'complete');self.assertIn('event_cancelled',self.kinds())

    def test_absolute_exit_equal_event_cancelled(self):
        self.active(plan([edge(at_program_s=1)],[event('e',1)]));self.clock.set(1)
        self.assertEqual(self.c.advance().intent,'complete');self.assertIn('event_cancelled',self.kinds())

    def test_event_receipt_required_one_inflight(self):
        self.active(plan(events=[event('e',1),event('f',2,fps=30)]));self.clock.set(1);req=self.c.advance()
        self.clock.set(3);self.assertIsNone(self.c.advance());self.assertEqual(self.c.snapshot().active_operation,req)
        self.ack(req);self.assertEqual(self.c.advance().settings['fps'],30)

    def test_exit_waits_for_active_setting(self):
        self.active(plan([edge(after_s=3)],[event('e',1),event('f',2,fps=30)]))
        self.clock.set(1);req=self.c.advance();self.clock.set(4);self.assertIsNone(self.c.advance())
        self.ack(req);self.assertEqual(self.c.advance().intent,'complete')

    def test_setting_failure(self):
        self.active(plan(events=[event()]));self.clock.set(1);req=self.c.advance();self.ack(req,False,error='setting failed')
        self.assertEqual(self.c.snapshot().state,State.FAILED);self.assertIsNone(self.c.advance())

    def test_pause_freezes_both_clocks(self):
        self.active();self.clock.set(2);self.c.pause();self.clock.set(20)
        self.assertEqual((self.c.snapshot().program_elapsed_s,self.c.snapshot().phase_elapsed_s),(2,2))
        self.c.resume();self.clock.set(21);self.assertEqual(self.c.snapshot().program_elapsed_s,3)

    def test_pause_busy_inflight(self):
        self.active(plan(events=[event()]));self.clock.set(1);self.c.advance()
        with self.assertRaisesRegex(CoordinatorError,'busy'):self.c.pause()

    def test_resume_no_trigger_replay(self):
        self.active(self.triggers_plan());self.c.pause();self.c.submit_trigger(self.trigger());self.clock.set(10);self.c.resume()
        self.assertIsNone(self.c.advance());self.assertEqual(self.c.snapshot().pending_occurrences,0)

    def test_pause_shifts_deadline(self):
        self.active(plan([edge(after_s=2)]));self.clock.set(1);self.c.pause();self.clock.set(11);self.c.resume()
        self.assertIsNone(self.c.advance());self.clock.set(12);self.assertIsNotNone(self.c.advance())

    def test_paused_no_events(self):
        self.active(plan(events=[event()]));self.c.pause();self.clock.set(10);self.assertIsNone(self.c.advance())
        self.c.resume();self.assertIsNone(self.c.advance())

    def test_stop_loaded(self):
        self.make();req=self.c.stop();self.assertEqual(req.intent,'stop');self.assertEqual(self.c.snapshot().state,State.STOPPING)
        self.ack(req);self.assertEqual(self.c.snapshot().state,State.STOPPED)

    def test_stop_active(self):
        self.active();req=self.c.stop();self.clock.set(5)
        self.assertEqual(self.c.snapshot().program_elapsed_s,0)
        self.ack(req);self.assertEqual(self.c.snapshot().state,State.STOPPED)

    def test_stop_paused(self):
        self.active();self.c.pause();self.ack(self.c.stop());self.assertEqual(self.c.snapshot().state,State.STOPPED)

    def test_stop_initial_inflight_fences_entry(self):
        self.make();req=self.c.start();self.assertIsNone(self.c.stop())
        cleanup=self.ack(req);self.assertIsInstance(cleanup,ApplyRequest);self.assertEqual(cleanup.intent,'stop')
        self.assertEqual(self.c.snapshot().phase_generation,0);self.assertIsNone(self.c.snapshot().phase_id)
        self.ack(cleanup);self.assertEqual(self.c.snapshot().state,State.STOPPED)

    def test_stop_transition_fences_target(self):
        self.active(plan([edge('next','b',after_s=1)],extra=[phase()]))
        self.clock.set(1);req=self.c.advance();self.c.stop();cleanup=self.ack(req)
        self.assertEqual(self.c.snapshot().phase_id,'a');self.assertEqual(self.c.snapshot().phase_generation,1)
        self.ack(cleanup);self.assertEqual(self.c.snapshot().state,State.STOPPED)

    def test_stop_setting_inflight(self):
        self.active(plan(events=[event()]));self.clock.set(1);req=self.c.advance();self.c.stop()
        self.assertIsNone(self.c.advance());cleanup=self.ack(req);self.assertEqual(cleanup.intent,'stop')

    def test_stop_wins_due_work(self):
        self.active(plan([edge(after_s=1)],[event('e',0.5)]));self.clock.set(2)
        self.assertEqual(self.c.stop().intent,'stop');self.assertIsNone(self.c.advance())

    def test_stop_cleanup_failure(self):
        self.active();self.ack(self.c.stop(),False,error='cleanup failed')
        s=self.c.snapshot();self.assertEqual(s.state,State.FAILED);self.assertEqual(s.stop_reason,'operator_stop')

    def test_completion_cleanup_failure(self):
        self.active(plan([edge(after_s=1)]));self.clock.set(1);self.ack(self.c.advance(),False)
        self.assertEqual(self.c.snapshot().state,State.FAILED)

    def test_terminal_application_failure_fence(self):
        self.active(self.triggers_plan(events=[event()]));self.c.submit_trigger(self.trigger());self.c.fail_application('broker died')
        self.clock.set(10);s=self.c.snapshot();self.assertEqual(s.state,State.FAILED)
        self.assertEqual(s.pending_occurrences,0);self.assertIsNone(self.c.advance());self.assertTrue(s.cleanup_pending)

    def test_initial_apply_failure(self):
        self.make();self.ack(self.c.start(),False,error='entry failed');self.assertEqual(self.c.snapshot().state,State.FAILED)

    def test_failure_during_apply_retains_operation(self):
        self.make();req=self.c.start();self.c.fail_application('terminal')
        self.assertEqual(self.c.snapshot().active_operation,req)
        self.ack(req);self.assertIsNone(self.c.snapshot().active_operation)
        self.assertEqual(self.c.snapshot().state,State.FAILED);self.assertEqual(self.c.snapshot().phase_generation,0)

    def test_warning_receipt_continues(self):
        self.make();self.ack(self.c.start(),warnings=('integrity warnings',))
        self.assertEqual(self.c.snapshot().state,State.ACTIVE)

    def test_receipt_wrong_operation(self):
        self.make();req=self.c.start();r=ApplyReceipt('wrong',req.execution_id,0,True,0)
        self.assertFalse(self.c.submit_receipt(r).accepted);self.assertEqual(self.c.snapshot().active_operation,req)

    def test_receipt_wrong_generation(self):
        self.make();req=self.c.start();r=ApplyReceipt(req.operation_id,req.execution_id,1,True,0)
        self.assertFalse(self.c.submit_receipt(r).accepted)

    def test_receipt_wrong_execution(self):
        self.make();req=self.c.start();r=ApplyReceipt(req.operation_id,'other',0,True,0)
        self.assertFalse(self.c.submit_receipt(r).accepted)

    def test_duplicate_receipt_rejected(self):
        self.make();req=self.c.start();self.ack(req);self.assertFalse(self.ack(req).accepted)

    def test_future_receipt_rejected(self):
        self.make();req=self.c.start();r=ApplyReceipt(req.operation_id,req.execution_id,0,True,1)
        self.assertFalse(self.c.submit_receipt(r).accepted)

    def test_timeout_exact_boundary(self):
        self.make(apply_timeout_ns=2_000_000_000);self.c.start();self.clock.set('1.999999999');self.c.advance()
        self.assertEqual(self.c.snapshot().state,State.TRANSITIONING)
        self.clock.set(2);self.c.advance();self.assertEqual(self.c.snapshot().failure_reason,'apply_timeout')

    def test_timeout_late_receipt_cannot_revive(self):
        self.make(apply_timeout_ns=1);req=self.c.start();self.clock.now=2;self.ack(req)
        self.assertEqual(self.c.snapshot().state,State.FAILED)

    def test_timeout_stop_cleanup_real_clock(self):
        self.active(apply_timeout_ns=1);req=self.c.stop();self.clock.now=2;self.c.advance()
        self.assertEqual(self.c.snapshot().state,State.FAILED)

    def test_provenance_bounded(self):
        self.active(self.triggers_plan(),provenance_limit=4)
        for i in range(20):self.c.submit_trigger(replace(self.trigger(str(i)),execution_id='wrong'))
        s=self.c.snapshot();self.assertEqual(len(s.provenance),4);self.assertGreater(s.provenance_evicted,0)

    def test_dedup_bounded_after_pauses(self):
        self.active(self.triggers_plan(),occurrence_limit=2)
        self.c.submit_trigger(self.trigger('one'));self.c.pause();self.c.resume()
        self.c.submit_trigger(self.trigger('two'));self.c.pause();self.c.resume()
        self.assertEqual(self.c.submit_trigger(self.trigger('three')).reason,'occurrence_capacity')
        self.assertEqual(self.c.snapshot().dedup_count,2)

    def test_snapshot_immutable(self):
        self.active();snap=self.c.snapshot()
        with self.assertRaises(FrozenInstanceError):snap.capture=False
        with self.assertRaises(TypeError):snap.provenance[-1].details['anything']=1

    def test_request_immutable(self):
        self.make();req=self.c.start()
        with self.assertRaises(TypeError):req.settings['fps']=10

    def test_waiting_annotation(self):
        doc=document();doc['phases'][0].update(capture=False,settings={})
        self.active(compile_doc(doc));self.assertTrue(self.c.snapshot().waiting)
        self.assertEqual(self.c.snapshot().state,State.ACTIVE)

    def test_clock_backward_rejected(self):
        self.active();self.clock.set(1);self.c.snapshot();self.clock.now=0
        with self.assertRaises(CoordinatorError):self.c.advance()

    def test_float_clock_rejected(self):
        self.make();self.clock.now=0.0
        with self.assertRaises(CoordinatorError):self.c.start()

    def test_invalid_limits(self):
        for kwargs in ({'occurrence_limit':257},{'occurrence_limit':True},{'provenance_limit':0},{'apply_timeout_ns':True}):
            with self.assertRaises(CoordinatorError):self.make(**kwargs)

    def test_no_effect_imports_or_calls(self):
        import capture_common.program.coordinator as module
        tree=ast.parse(Path(module.__file__).read_text())
        names=[n.module for n in ast.walk(tree) if isinstance(n,ast.ImportFrom)]
        self.assertFalse(any(n and n.startswith(('tlcam','vrecorder','camera_shared')) for n in names))
        with patch('builtins.open',side_effect=AssertionError('I/O')),patch('subprocess.Popen',side_effect=AssertionError('process')):
            self.active();self.c.advance();self.c.snapshot();self.ack(self.c.stop())

    def test_four_examples_fake_receipt_smoke(self):
        root=Path(__file__).parent/'fixtures'/'camera_program'
        examples=sorted(root.glob('example*.json'))
        self.assertEqual(len(examples),4,'The four bundled camera-program fixtures are required')
        for p in examples:
            self.active(compile_program(load_program(p),registry()))
            self.assertEqual(self.c.snapshot().state,State.ACTIVE)
            self.ack(self.c.stop());self.assertEqual(self.c.snapshot().state,State.STOPPED)

    def test_paused_delayed_occurrence_not_replayed(self):
        self.active(self.triggers_plan());self.clock.set(1);self.c.pause()
        self.clock.set(2);old=self.trigger();self.clock.set(3);self.c.resume()
        self.assertEqual(self.c.submit_trigger(old).reason,'malformed_timestamp')
        self.assertIsNone(self.c.advance())

    def test_trigger_before_entry_rejected(self):
        self.make(self.triggers_plan());self.c.start();self.clock.set(2);self.ack()
        self.assertFalse(self.c.submit_trigger(replace(self.trigger(),received_monotonic_ns=0)).accepted)

    def test_stop_completion_inflight_fences_completed(self):
        self.active(plan([edge(after_s=1)]));self.clock.set(1);req=self.c.advance()
        self.c.stop();cleanup=self.ack(req);self.assertEqual(cleanup.intent,'stop')
        self.assertEqual(self.c.snapshot().state,State.STOPPING)
        self.ack(cleanup);self.assertEqual(self.c.snapshot().state,State.STOPPED)

    def test_event_clocks_continue_during_apply(self):
        self.active(plan(events=[event()]));self.clock.set(1);self.c.advance();self.clock.set(5)
        self.assertEqual((self.c.snapshot().program_elapsed_s,self.c.snapshot().phase_elapsed_s),(5,5))

    def test_phase_entered_generation_in_receipt_provenance(self):
        self.active();entry=self.c.snapshot().provenance[-1]
        self.assertEqual((entry.kind,entry.phase_id,entry.phase_generation),('phase_entered','a',1))

    def test_apply_request_identity_and_times(self):
        self.active(plan([edge(after_s=2)]));self.clock.set(4);req=self.c.advance()
        self.assertEqual((req.execution_id,req.phase_generation,req.source_phase_id),('execution-1',1,'a'))
        self.assertEqual((req.requested_program_s,req.requested_phase_s,req.eligible_program_s),(4,4,2))
        self.assertEqual(req.provenance['program_id'],'plan')

    def test_failure_from_paused_and_stopping(self):
        for pause_first in (True,False):
            self.active()
            if pause_first:self.c.pause()
            else:self.c.stop()
            self.c.fail_application('terminal');self.assertEqual(self.c.snapshot().state,State.FAILED)

    def test_invalid_occurrence_payload_rejected(self):
        self.active(self.triggers_plan())
        self.assertFalse(self.c.submit_trigger(self.trigger(source_detail={'bad':'x'*20000})).accepted)

    def test_malformed_occurrence_rejected(self):
        self.active();self.assertFalse(self.c.submit_trigger(None).accepted)

    def test_malformed_receipt_warnings_rejected(self):
        self.make();req=self.c.start()
        r=ApplyReceipt(req.operation_id,req.execution_id,0,True,0,warnings=('x'*1025,))
        self.assertFalse(self.c.submit_receipt(r).accepted)

    def test_timeout_disabled_waits_for_receipt(self):
        self.make();req=self.c.start();self.clock.set(10000);self.c.advance()
        self.assertEqual(self.c.snapshot().active_operation,req)
        self.assertEqual(self.c.snapshot().state,State.TRANSITIONING)

    def test_fraction_deadline_finer_than_nanosecond(self):
        # JSON compiler supports exact rational values with sub-ns deadlines;
        # the first eligible integer-ns poll is after that deadline, not snapped.
        doc=document();doc['phases'][0]['transitions']=[edge(after_s=0.0000000005)]
        self.active(compile_doc(doc));self.assertIsNone(self.c.advance())
        self.clock.now=1;req=self.c.advance()
        self.assertEqual(req.eligible_program_s,Fraction(1,2_000_000_000))

    def test_late_target_receipt_latency_not_hidden(self):
        self.active(plan([edge('next','b',after_s=1)],extra=[phase('b',[edge(at_program_s=2)])]))
        self.clock.set(1);req=self.c.advance();self.assertEqual(req.target_phase_id,'b')
        self.clock.set(3);self.ack(req)
        # App had already been asked to enter. It cannot be retroactively skipped;
        # common immediately requests exit on the next pump, reporting latency.
        self.assertEqual(self.c.snapshot().phase_id,'b')
        self.assertEqual(self.c.advance().intent,'complete')
        self.assertNotIn('phase_skipped_deadline_expired',self.kinds())

    def test_stop_then_failed_inflight_never_requests_next(self):
        self.make();req=self.c.start();self.c.stop();result=self.ack(req,False,error='apply failed')
        self.assertIsInstance(result,InputDecision)
        self.assertEqual(self.c.snapshot().state,State.FAILED)
        self.assertIsNone(self.c.advance());self.assertIsNone(self.c.snapshot().active_operation)

    def test_pause_rejected_during_phase_boundary(self):
        self.active(plan([edge(after_s=1)]));self.clock.set(1);self.c.advance()
        with self.assertRaises(CoordinatorError):self.c.pause()

    def test_no_phase_event_inheritance(self):
        doc=document();doc['phases'][0].update(events=[event('change',1,fps=30)],
            transitions=[edge('next','b',after_s=3)])
        doc['phases'].append(dict(id='b',capture=True,settings=dict(fps=120,recording_view='fov',preview_view='follow'),transitions=[]))
        self.active(compile_doc(doc));self.clock.set(1);self.ack(self.c.advance())
        self.clock.set(3);req=self.c.advance();self.assertEqual(req.settings['fps'],120)

    def test_empty_terminal_queue_and_no_work(self):
        self.active(self.triggers_plan());self.c.submit_trigger(self.trigger());self.ack(self.c.advance())
        s=self.c.snapshot();self.assertEqual((s.pending_occurrences,s.dedup_count,s.unsubmitted_events),(0,0,0))
        self.assertIsNone(self.c.advance())

    def test_model_and_runtime_have_no_thread_or_hidden_clock_import(self):
        import capture_common.program.coordinator as module
        import capture_common.program.runtime_model as runtime
        for file in (module.__file__,runtime.__file__):
            tree=ast.parse(Path(file).read_text())
            imports=[]
            for node in ast.walk(tree):
                if isinstance(node,ast.Import):imports.extend(a.name for a in node.names)
                elif isinstance(node,ast.ImportFrom):imports.append(node.module or '')
            self.assertFalse(set(imports)&{'time','threading','asyncio','subprocess','cv2','os'})
            self.assertFalse(any(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='sleep' for n in ast.walk(tree)))

    def test_reproducible_trace(self):
        traces=[]
        for _ in range(2):
            self.active(plan([edge(after_s=3)],[event('e',1)]));self.clock.set(1);self.ack(self.c.advance())
            self.clock.set(3);self.ack(self.c.advance());traces.append(self.c.snapshot())
        self.assertEqual(traces[0],traces[1])


if __name__=='__main__':unittest.main()
