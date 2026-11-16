"""Pure test profiles, deliberately not production camera capability validators."""
from dataclasses import dataclass
from fractions import Fraction
import json
from capture_common.program import parse_program,compile_program,ProgramError


@dataclass(frozen=True)
class DummyProfile:
    id: str = 'video.v1'
    version: int = 1
    capture_domain: str = 'video'
    motion: bool = False
    manual: bool = True
    nested: bool = False

    @property
    def supported_fields(self):
        fields={'fps','recording_view','preview_view'} if self.capture_domain=='video' else {'interval_s'}
        return frozenset(fields|({'controls'} if self.nested else set()))

    def normalize_settings(self,settings,*,path):
        if set(settings)-self.supported_fields: raise ValueError('unsupported field')
        for k,v in settings.items():
            if k in ('fps','interval_s') and (not isinstance(v,Fraction) or v<=0): raise ValueError('positive exact cadence required')
            if k=='recording_view' and v not in ('fov','roi'): raise ValueError('invalid recording view')
            if k=='preview_view' and v not in ('follow','fov','roi'): raise ValueError('invalid preview view')
        return dict(settings)

    normalize_patch=normalize_settings

    def validate_state(self,settings,*,capture,path):
        self.normalize_settings(settings,path=path)
        required={'fps','recording_view','preview_view'} if self.capture_domain=='video' else {'interval_s'}
        if capture and not required<=settings.keys(): raise ValueError('missing capture settings')
        # Synthetic cross-field constraint verifies cumulative state validation.
        if settings.get('fps',0)>200 and settings.get('recording_view')=='roi': raise ValueError('synthetic combination unsupported')

    def validate_ramp(self,parameter,*,path):
        if self.capture_domain!='video' or parameter!='fps': raise ValueError('unsupported ramp parameter')

    def normalize_trigger(self,trigger,*,path):
        if trigger.source=='manual':
            if not self.manual or trigger.parameters: raise ValueError('manual capability/parameters rejected')
        else:
            if not self.motion: raise ValueError('motion unsupported')
            if set(trigger.parameters)!={'detector_ref','emit'} or trigger.parameters['emit']!='onset' or not isinstance(trigger.parameters['detector_ref'],str): raise ValueError('typed motion parameters required')
        return trigger.parameters


def registry():
    return {'video.v1':DummyProfile(), 'timelapse.v1':DummyProfile('timelapse.v1',1,'timelapse',True)}


def document():
    return dict(format='camera-program',version=1,id='plan',capture_domain='video',
                profile='video.v1',entry_phase='a',phases=[dict(id='a',capture=True,
                settings=dict(fps=120,recording_view='fov',preview_view='follow'),transitions=[])])


def compile_doc(doc,profiles=None):
    return compile_program(parse_program(json.dumps(doc)),registry() if profiles is None else profiles)
