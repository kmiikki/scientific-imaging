"""Trigger-neutral phase-bound producer. Caller owns synchronization/ingress."""
from dataclasses import dataclass, asdict
from fractions import Fraction
from types import MappingProxyType
from .core import MotionConfig, MotionDetector


def frozen(v):
    if isinstance(v,float):return Fraction(str(v))
    if isinstance(v,dict):return MappingProxyType({k:frozen(x) for k,x in v.items()})
    if isinstance(v,(list,tuple)):return tuple(frozen(x) for x in v)
    return v


def validate_trigger(trigger,resources):
    if trigger.source=='manual':
        if trigger.parameters:raise ValueError('manual trigger parameters unsupported')
        return trigger.parameters
    p=trigger.parameters
    if trigger.source!='motion' or set(p)!={'detector_ref','emit'} or p['emit']!='onset':
        raise ValueError('motion requires detector_ref and emit=onset')
    if not isinstance(p['detector_ref'],str) or p['detector_ref'] not in resources:
        raise ValueError('motion detector resource unavailable')
    if not isinstance(resources[p['detector_ref']],MotionConfig):raise ValueError('invalid detector resource')
    return p


@dataclass(frozen=True)
class QualifiedOnset:
    binding: tuple  # execution, phase, generation, source generation
    trigger_id: str
    observation_ns: int
    evidence: object
    arm_id: int = 0


class MotionProducer:
    def __init__(self,resources):
        self.resources=dict(resources);self.binding=None;self.detectors={};self.triggers={}
        self.last={};self.episodes=0;self.arm_id=0

    def arm(self,binding,triggers):
        refs={}
        for t in triggers:
            validate_trigger(t,self.resources)
            if t.source=='motion':refs.setdefault(t.parameters['detector_ref'],[]).append(t.id)
        signature=(binding,tuple((k,tuple(sorted(v))) for k,v in sorted(refs.items())))
        if signature==self.binding:return
        self.arm_id+=1;self.binding=signature
        self.triggers=refs;self.detectors={k:MotionDetector(self.resources[k]) for k in refs};self.last={}

    def disarm(self):
        if self.binding is not None:self.arm_id+=1
        self.binding=None;self.detectors={};self.triggers={};self.last={}
    def reset(self):
        for d in self.detectors.values():d.reset()
        self.last={}
    def due(self,now):return any(d.due(now) for d in self.detectors.values())
    def observe(self,frame,frame_id,now):
        if not self.binding:return ()
        binding=self.binding[0];output=[]
        for ref,d in self.detectors.items():
            obs=d.observe(frame,frame_id,now)
            evidence=dict(detector_ref=ref,config=d.config.record(),config_sha256=d.config.sha256,**asdict(obs))
            evidence['arm_id']=self.arm_id
            self.last[ref]=frozen(evidence)
            if obs.onset:
                self.episodes+=1
                for trigger in sorted(self.triggers[ref]):output.append(QualifiedOnset(binding,trigger,now,frozen(evidence),self.arm_id))
        return tuple(output)
