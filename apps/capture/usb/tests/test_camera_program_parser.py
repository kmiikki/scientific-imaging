import json
from pathlib import Path
import tempfile
import unittest
from camera_program_support import document,compile_doc
from capture_common.program import parse_program,load_program,ProgramError


class ParserTests(unittest.TestCase):
    def bad(self,doc,code=None):
        with self.assertRaises(ProgramError) as c:compile_doc(doc)
        if code:self.assertEqual(c.exception.diagnostics[0].code,code)
        self.assertTrue(c.exception.diagnostics[0].path.startswith('/'))
    def phase(self,doc=None):return (doc or document())['phases'][0]
    def edge(self,**changes):
        e=dict(id='end',to=None,priority=0,when={'after_s':10});e.update(changes);return e
    def test_wrong_format(self):
        d=document();d['format']='other';self.bad(d,'format')
    def test_wrong_version(self):
        for value in (2,True,1.0):
            with self.subTest(value=value):d=document();d['version']=value;self.bad(d,'version')
    def test_missing_required(self):
        for key in document():
            with self.subTest(key=key):d=document();del d[key];self.bad(d,'required')
    def test_domain_profile_mismatch(self):
        d=document();d['capture_domain']='timelapse';self.bad(d,'domain')
    def test_domain_mutation_below_root(self):
        for field in ('capture_domain','profile'):
            d=document();d['phases'][0][field]='video';self.bad(d,'unknown_key')
    def test_missing_entry_phase(self):
        d=document();d['entry_phase']='missing';self.bad(d,'reference')
    def test_unreachable(self):
        d=document();d['phases'].append(dict(id='b',capture=False,transitions=[]));self.bad(d,'unreachable')
    def test_cycle(self):
        d=document();d['phases'][0]['transitions']=[self.edge(to='b')];d['phases'].append(dict(id='b',capture=False,transitions=[self.edge(to='a')]));self.bad(d,'cycle')
    def test_self_edge(self):
        d=document();d['phases'][0]['transitions']=[self.edge(to='a')];self.bad(d,'self_edge')
    def test_duplicate_phase_id(self):
        d=document();d['phases']*=2;self.bad(d,'duplicate_id')
    def test_duplicate_trigger_id(self):
        d=document();d['triggers']=[dict(id='go',source='manual')]*2;self.bad(d,'duplicate_id')
    def test_duplicate_transition_id(self):
        d=document();d['phases'][0]['transitions']=[self.edge(),self.edge(priority=1)];self.bad(d,'duplicate_id')
    def test_duplicate_event_id(self):
        d=document();d['phases'][0]['events']=[dict(id='e',after_s=1,set={'fps':60})]*2;self.bad(d,'duplicate_id')
    def test_duplicate_ramp_id(self):
        d=document();d['phases'][0]['ramps']=[dict(id='r',type='values',parameter='fps',start_s=1,hold_s=1,values=[60])]*2;self.bad(d,'duplicate_id')
    def test_dangling_phase(self):
        d=document();d['phases'][0]['transitions']=[self.edge(to='missing')];self.bad(d,'reference')
    def test_undeclared_trigger(self):
        d=document();d['phases'][0]['transitions']=[self.edge(when={'trigger':'missing'})];self.bad(d,'reference')
    def test_priority_types_and_range(self):
        for value in (-1,True,1.5,'2'):
            with self.subTest(value=value):d=document();d['phases'][0]['transitions']=[self.edge(priority=value)];self.bad(d,'priority')
    def test_duplicate_priorities(self):
        d=document();d['phases'][0]['transitions']=[self.edge(),self.edge(id='two')];self.bad(d,'priority')
    def test_condition_exactly_one(self):
        for when in ({},{'after_s':1,'trigger':'go'},{'unknown':1}):
            d=document();d['phases'][0]['transitions']=[self.edge(when=when)];self.bad(d,'condition')
    def test_after_positive(self):
        for v in (0,-1,True,'1',None):
            d=document();d['phases'][0]['transitions']=[self.edge(when={'after_s':v})];self.bad(d)
    def test_program_time_nonnegative(self):
        for v in (-1,True,'1'):
            d=document();d['phases'][0]['transitions']=[self.edge(when={'at_program_s':v})];self.bad(d)
        d=document();d['phases'][0]['transitions']=[self.edge(when={'at_program_s':0})];compile_doc(d)
    def test_nonfinite_json(self):
        for token in ('NaN','Infinity','-Infinity','1e99999'):
            raw=json.dumps(document()).replace('120',token)
            with self.subTest(token=token),self.assertRaises(ProgramError):parse_program(raw)
    def test_invalid_numeric_event(self):
        for v in (True,'1',None,-1):
            d=document();d['phases'][0]['events']=[dict(id='e',after_s=v,set={'fps':60})];self.bad(d)
    def test_empty_patch(self):
        d=document();d['phases'][0]['events']=[dict(id='e',after_s=1,set={})];self.bad(d,'empty_patch')
    def test_forbidden_patch(self):
        for key in ('capture','stop','resume','trigger','next_phase','next phase','capture_domain','profile'):
            with self.subTest(key=key):d=document();d['phases'][0]['events']=[dict(id='e',after_s=1,set={key:True})];self.bad(d,'lifecycle')
    def test_unknown_keys_each_entity(self):
        for location in ('root','phase','event','ramp','transition','trigger'):
            d=document();p=d['phases'][0]
            target=d if location=='root' else p
            if location=='event':p['events']=[dict(id='e',after_s=1,set={'fps':60})];target=p['events'][0]
            if location=='ramp':p['ramps']=[dict(id='r',type='values',parameter='fps',start_s=1,hold_s=1,values=[60])];target=p['ramps'][0]
            if location=='transition':p['transitions']=[self.edge()];target=p['transitions'][0]
            if location=='trigger':d['triggers']=[dict(id='go',source='manual')];target=d['triggers'][0]
            target['extra']=1;self.bad(d,'unknown_key')
    def test_duplicate_json_keys_nested(self):
        for raw in ('{"id":1,"id":2}',json.dumps(document()).replace('"fps": 120','"fps": 120, "fps": 60')):
            with self.assertRaises(ProgramError) as c:parse_program(raw)
            self.assertEqual(c.exception.diagnostics[0].code,'duplicate_key')
    def test_file_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'large.json';p.write_bytes(b' '*(1024*1024+1))
            with self.assertRaises(ProgramError) as c:load_program(p)
            self.assertEqual(c.exception.diagnostics[0].code,'limit')
    def test_io_failure_structured(self):
        with self.assertRaises(ProgramError) as c:load_program('/this/path/does/not/exist')
        self.assertEqual(c.exception.diagnostics[0].code,'io')
    def test_id_limits(self):
        for v in ('','  ','x'*129,1):d=document();d['id']=v;self.bad(d,'id')
    def test_metadata_bounds_and_shape(self):
        for value in ([],None,{'text':'x'*16385}):d=document();d['metadata']=value;self.bad(d)
    def test_settings_structure(self):
        for value in (None,[],1):d=document();d['phases'][0]['settings']=value;self.bad(d,'object')
    def test_capture_boolean(self):
        d=document();d['phases'][0]['capture']=1;self.bad(d,'capture')
    def test_phase_trigger_edge_caps(self):
        d=document();d['phases']=[dict(id=str(i),capture=False,transitions=[]) for i in range(257)];self.bad(d,'limit')
        d=document();d['triggers']=[dict(id=str(i),source='manual') for i in range(65)];self.bad(d,'limit')
        d=document();d['phases'][0]['transitions']=[self.edge(id=str(i),priority=i) for i in range(1025)];self.bad(d,'limit')
    def test_depth_bound(self):
        d=document();nested={}
        for i in range(35):nested={'a':nested}
        d['metadata']=nested;self.bad(d,'limit')
    def test_bad_encoding_and_json(self):
        for raw in (b'\xff',b'{'):
            with self.assertRaises(ProgramError):parse_program(raw)
