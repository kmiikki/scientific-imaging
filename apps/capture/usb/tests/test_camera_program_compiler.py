from fractions import Fraction
from pathlib import Path
import json
import unittest
from camera_program_support import document,compile_doc,registry,DummyProfile
from capture_common.program import parse_program,load_program,compile_program,ProgramError


class CompilerTests(unittest.TestCase):
    def event(self,id='e',at=1,**patch):return dict(id=id,after_s=at,set=patch or {'fps':60})
    def ramp(self,**changes):
        r=dict(id='r',type='values',parameter='fps',start_s=1,hold_s=.1,values=[120,60,30]);r.update(changes);return r
    def bad(self,d,code=None,profiles=None):
        with self.assertRaises(ProgramError) as c:compile_doc(d,profiles)
        if code:self.assertEqual(c.exception.diagnostics[0].code,code)
    def test_all_four_examples(self):
        for n in range(1,5):
            with self.subTest(n=n):
                p=load_program(Path(__file__).parent/'fixtures'/'camera_program'/f'example{n}.json')
                a=compile_program(p,registry());b=compile_program(parse_program(p.source_bytes),registry())
                self.assertEqual(a,b);self.assertEqual(len(a.normalized_sha256),64)
    def test_zero_fold(self):
        d=document();del d['phases'][0]['settings']['fps'];d['phases'][0]['events']=[self.event(at=0)]
        p=compile_doc(d).phases[0];self.assertEqual(p.entry_settings['fps'],60);self.assertEqual(p.events,());self.assertEqual(p.entry_origins[0].id,'e')
    def test_zero_conflict_with_entry(self):
        d=document();d['phases'][0]['events']=[self.event(at=0)];self.bad(d,'conflict')
    def test_zero_conflict_between_events(self):
        d=document();d['phases'][0]['events']=[self.event(at=0),self.event('b',0,fps=30)];self.bad(d,'conflict')
    def test_same_time_compatible(self):
        d=document();d['phases'][0]['events']=[self.event(),self.event('b',1,preview_view='roi')]
        p=compile_doc(d).phases[0];self.assertEqual(len(p.events),1);self.assertEqual(len(p.events[0].origins),2);self.assertEqual(p.events[0].set['preview_view'],'roi')
    def test_same_time_identical(self):
        d=document();d['phases'][0]['events']=[self.event(),self.event('b')];self.assertEqual(len(compile_doc(d).phases[0].events),1)
    def test_same_time_conflict(self):
        d=document();d['phases'][0]['events']=[self.event(),self.event('b',1,fps=30)];self.bad(d,'conflict')
    def test_defaults_replace_whole_field(self):
        d=document();d['defaults']={'controls':{'a':1,'b':2}};d['phases'][0]['settings']['controls']={'a':3}
        p=compile_doc(d,{'video.v1':DummyProfile(nested=True)});self.assertEqual(dict(p.phases[0].entry_settings['controls']),{'a':3})
    def test_no_previous_phase_inheritance(self):
        d=document();d['phases'][0]['transitions']=[dict(id='next',to='b',priority=0,when={'after_s':10})];d['phases'].append(dict(id='b',capture=True,transitions=[]));self.bad(d,'profile')
    def test_disabled_phase_no_required_settings(self):
        d=document();d['phases'][0].update(capture=False,settings={});self.assertFalse(compile_doc(d).phases[0].capture)
    def test_enabled_phase_missing_required(self):
        d=document();d['phases'][0]['settings']={};self.bad(d,'profile')
    def test_unsupported_setting(self):
        d=document();d['phases'][0]['settings']['recording']='fov';self.bad(d,'profile_field')
    def test_unsupported_ramp(self):
        for parameter in ('preview_view','interval_s','other'):
            d=document();d['phases'][0]['ramps']=[self.ramp(parameter=parameter)];self.bad(d,'profile')
    def test_timelapse_no_interval_ramp(self):
        d=document();d.update(capture_domain='timelapse',profile='timelapse.v1');d['phases'][0]['settings']={'interval_s':1};d['phases'][0]['ramps']=[self.ramp(parameter='interval_s')];self.bad(d,'profile')
    def test_values_exact_points_and_origin(self):
        d=document();d['phases'][0]['ramps']=[self.ramp()];events=compile_doc(d).phases[0].events
        self.assertEqual([e.after_s for e in events],[Fraction(1),Fraction(11,10),Fraction(6,5)])
        self.assertEqual([e.origins[0].index for e in events],[0,1,2]);self.assertEqual(events[0].origins[0].id,'r')
    def test_decimal_token_not_binary_float(self):
        raw=json.dumps(document()).replace('120','120.000000000000000000000000001')
        self.assertEqual(compile_program(parse_program(raw),registry()).phases[0].entry_settings['fps'],Fraction('120.000000000000000000000000001'))
    def test_linear_endpoint_and_fractional_value(self):
        d=document();d['phases'][0]['ramps']=[dict(id='r',type='linear',parameter='fps',start_s=1,**{'from':120,'to':60},duration_s=1,step_s=.3)]
        events=compile_doc(d).phases[0].events
        self.assertEqual([e.after_s for e in events],[Fraction(1),Fraction(13,10),Fraction(8,5),Fraction(19,10),Fraction(2)])
        self.assertEqual(events[-1].set['fps'],60);self.assertEqual(events[1].set['fps'],102)
    def test_linear_step_larger_than_duration(self):
        d=document();d['phases'][0]['ramps']=[dict(id='r',type='linear',parameter='fps',start_s=1,**{'from':120,'to':60},duration_s=1,step_s=2)]
        self.assertEqual(len(compile_doc(d).phases[0].events),2)
    def test_oversized_linear(self):
        d=document();d['phases'][0]['ramps']=[dict(id='r',type='linear',parameter='fps',start_s=1,**{'from':120,'to':60},duration_s=5000,step_s=1)];self.bad(d,'limit')
    def test_global_event_cap_before_merge(self):
        d=document();d['phases'][0]['ramps']=[self.ramp(id='r1',values=[60]*3000),self.ramp(id='r2',values=[60]*2000)];self.bad(d,'limit')
    def test_global_cap_across_phases(self):
        d=document();d['phases'][0]['events']=[self.event(str(i),i+1) for i in range(3000)];d['phases'][0]['transitions']=[dict(id='next',to='b',priority=0,when={'trigger':'go'})];d['triggers']=[dict(id='go',source='manual')];d['phases'].append(dict(id='b',capture=False,transitions=[],events=[self.event(str(i),i+1) for i in range(2000)]));self.bad(d,'limit')
    def test_generated_ids_collision_safe(self):
        d=document();d['phases'][0]['ramps']=[self.ramp(id='e',values=[30])];d['phases'][0]['events']=[self.event('e',2)]
        p=compile_doc(d).phases[0];self.assertEqual(len({e.id for e in p.events}),2);self.assertEqual({e.origins[0].kind for e in p.events},{'ramp','event'})
    def test_cumulative_state_validation(self):
        d=document();d['phases'][0]['events']=[self.event('a',1,recording_view='roi'),self.event('b',2,fps=300)];self.bad(d,'profile')
    def test_ramp_each_value_validated(self):
        d=document();d['phases'][0]['ramps']=[self.ramp(values=[60,0])];self.bad(d,'profile')
    def test_manual_capability(self):
        d=document();d['triggers']=[dict(id='go',source='manual')];compile_doc(d)
        self.bad(d,'profile',{'video.v1':DummyProfile(manual=False)})
    def test_motion_capability_and_typed_parameters(self):
        d=document();d['triggers']=[dict(id='go',source='motion',parameters={'detector_ref':'detector','emit':'onset'})]
        self.bad(d,'profile');compile_doc(d,{'video.v1':DummyProfile(motion=True)})
        d['triggers'][0]['parameters']={};self.bad(d,'profile',{'video.v1':DummyProfile(motion=True)})
    def test_normalized_hash_whitespace_key_order(self):
        d=document();a=compile_program(parse_program(json.dumps(d)),registry());b=compile_program(parse_program(json.dumps(d,sort_keys=True,indent=2)),registry())
        self.assertEqual(a.normalized_sha256,b.normalized_sha256);self.assertNotEqual(a.source_sha256,b.source_sha256)
    def test_normalized_hash_number_spellings(self):
        raw=json.dumps(document());a=compile_program(parse_program(raw),registry());b=compile_program(parse_program(raw.replace('120','1.2e2')),registry());self.assertEqual(a.normalized_sha256,b.normalized_sha256)
    def test_hash_covers_metadata_and_ids(self):
        d=document();a=compile_doc(d);d['metadata']={'note':'changed'};self.assertNotEqual(a.normalized_sha256,compile_doc(d).normalized_sha256)
        d['id']='new';self.assertNotEqual(a.normalized_sha256,compile_doc(d).normalized_sha256)
    def test_event_order_irrelevant(self):
        d=document();d['phases'][0]['events']=[self.event('a',1),self.event('b',2,fps=30)];a=compile_doc(d);d['phases'][0]['events'].reverse();self.assertEqual(a.normalized_sha256,compile_doc(d).normalized_sha256)
    def test_unconditional_exit_half_open(self):
        for at in (10,11):
            d=document();d['phases'][0]['transitions']=[dict(id='end',to=None,priority=0,when={'after_s':10})];d['phases'][0]['events']=[self.event(at=at)];self.bad(d,'event_after_exit')
    def test_profile_registry_required(self):self.bad(document(),'profile',{})
    def test_profile_cannot_insert_hidden_fields(self):
        class Bad(DummyProfile):
            def normalize_settings(self,settings,*,path):return dict(settings,hidden=1)
        self.bad(document(),'profile_contract',{'video.v1':Bad()})
    def test_no_compile_io_or_processes(self):
        from unittest.mock import patch
        p=parse_program(json.dumps(document()))
        with patch('builtins.open',side_effect=AssertionError('I/O forbidden')),patch('subprocess.Popen',side_effect=AssertionError('process forbidden')):
            compile_program(p,registry())

    def test_forged_model_rejected(self):
        from dataclasses import replace
        p=parse_program(json.dumps(document()))
        with self.assertRaises(ProgramError):compile_program(replace(p,capture_domain='timelapse'),registry())
    def test_global_edge_limit_across_phases(self):
        d=document();d['phases'][0]['transitions']=[dict(id=str(i),to='b',priority=i,when={'after_s':i+1}) for i in range(600)]
        d['phases'].append(dict(id='b',capture=False,transitions=[dict(id=str(i),to=None,priority=i,when={'after_s':i+1}) for i in range(500)]))
        self.bad(d,'limit')
    def test_phase_array_order_not_semantic(self):
        d=document();d['phases'][0]['transitions']=[dict(id='next',to='b',priority=0,when={'after_s':10})]
        d['phases'].append(dict(id='b',capture=False,transitions=[]));a=compile_doc(d);d['phases'].reverse();self.assertEqual(a.normalized_sha256,compile_doc(d).normalized_sha256)
    def test_ramp_numeric_constraints(self):
        for key,value in (('hold_s',0),('hold_s',True),('start_s',-1),('values',[]),('values',[True])):
            d=document();d['phases'][0]['ramps']=[self.ramp(**{key:value})];self.bad(d)
    def test_event_and_ramp_merge_provenance(self):
        d=document();d['phases'][0]['ramps']=[self.ramp(values=[60])];d['phases'][0]['events']=[self.event()]
        e=compile_doc(d).phases[0].events[0];self.assertEqual(len(e.origins),2);self.assertEqual({o.kind for o in e.origins},{'event','ramp'})
    def test_metadata_does_not_execute(self):
        d=document();d['metadata']={'capture_domain':'timelapse','capture':False,'profile':'other'}
        p=compile_doc(d);self.assertEqual(p.capture_domain,'video');self.assertTrue(p.phases[0].capture)
