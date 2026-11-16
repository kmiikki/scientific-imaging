"""Deterministic, side-effect-free plan compilation; no execution coordinator."""
from collections.abc import Mapping
from fractions import Fraction
import hashlib
import json
from .model import (Program, CompiledProgram, CompiledPhase, CompiledEvent,
    EventOrigin, TriggerDefinition, MAX_EVENTS, FORBIDDEN_FIELDS, freeze, canonical_bytes)
from .parser import graph, parse_program
from .diagnostics import ProgramError, fail


def profile_call(fn, path, *args, **kwargs):
    try: return fn(*args, path=path, **kwargs)
    except ProgramError: raise
    except (ValueError, TypeError) as exc: fail('profile',path,str(exc))


def normalized(profile, method, value, path):
    if set(value)-set(profile.supported_fields): fail('profile_field',path,'unsupported setting field')
    result=profile_call(method,path,value)
    if not isinstance(result,Mapping) or set(result)!=set(value):
        fail('profile_contract',path,'normalization must preserve supplied field keys')
    if set(result)&FORBIDDEN_FIELDS: fail('lifecycle',path,'forbidden normalized field')
    try: canonical_bytes(result)
    except (TypeError,ValueError) as exc: fail('profile_contract',path,str(exc))
    return dict(result)


def event_id(phase, origins):
    # Type + length-delimited JSON components: never user-ID concatenation.
    return json.dumps(['compiled_event',phase,[[o.kind,o.id,o.index] for o in origins]],
                      ensure_ascii=True,separators=(',',':'))


def compile_program(program: Program, profiles: Mapping):
    """Compile a parser-produced immutable Program with an explicit profile registry."""
    if not isinstance(program,Program): fail('model','/','parsed Program required')
    if parse_program(program.source_bytes) != program:
        fail('model', '/', 'model must match its validated source bytes')
    graph(program)
    profile=profiles.get(program.profile)
    if profile is None: fail('profile','/profile','profile not registered')
    if profile.id!=program.profile or type(profile.version) is not int or profile.version<1:
        fail('profile','/profile','invalid profile identity/version')
    if profile.capture_domain!=program.capture_domain: fail('domain','/profile','profile domain mismatch')
    defaults=normalized(profile,profile.normalize_settings,program.defaults,'/defaults')
    triggers=[]
    for trigger in sorted(program.triggers,key=lambda t:t.id):
        path='/triggers/'+trigger.id
        parameters=profile_call(profile.normalize_trigger,path,trigger)
        if not isinstance(parameters,Mapping): fail('profile_contract',path,'parameters must be a mapping')
        try: canonical_bytes(parameters)
        except (TypeError,ValueError) as exc: fail('profile_contract',path,str(exc))
        triggers.append(TriggerDefinition(trigger.id,trigger.source,parameters,trigger.metadata))
    phases=[]; materialized=0
    for phase in sorted(program.phases,key=lambda p:p.id):
        path='/phases/'+phase.id
        settings=normalized(profile,profile.normalize_settings,phase.settings,path+'/settings')
        entry=dict(defaults);entry.update(settings)  # Whole-field replacement, not deep merge.
        generated=[]
        for event in phase.events:
            generated.append((event.after_s,event.set,EventOrigin('event',event.id,None,event.metadata)))
        materialized+=len(generated)
        if materialized>MAX_EVENTS: fail('limit',path,'maximum 4096 materialized events before merge')
        for ramp in sorted(phase.ramps,key=lambda r:r.id):
            rp=path+'/ramps/'+ramp.id
            profile_call(profile.validate_ramp,rp,ramp.parameter)
            args=ramp.arguments
            if ramp.type=='values':
                count=len(args['values'])
            else:
                count=int(args['duration_s']//args['step_s'])+1
                if args['duration_s']%args['step_s']: count+=1
            if materialized+count>MAX_EVENTS: fail('limit',rp,'maximum 4096 materialized events before merge')
            materialized+=count
            for i in range(count):
                if ramp.type=='values':
                    at=ramp.start_s+i*args['hold_s'];value=args['values'][i]
                else:
                    offset=min(i*args['step_s'],args['duration_s'])
                    at=ramp.start_s+offset
                    value=args['from']+(args['to']-args['from'])*offset/args['duration_s']
                generated.append((at,{ramp.parameter:value},EventOrigin('ramp',ramp.id,i,ramp.metadata)))
        exits=[t.when['after_s'] for t in phase.transitions if 'after_s' in t.when]
        deadline=min(exits) if exits else None
        merged={}
        for at,patch,origin in generated:
            if deadline is not None and at>=deadline:
                fail('event_after_exit',path,'event at/after unconditional phase-relative exit')
            patch=normalized(profile,profile.normalize_patch,patch,path+'/events/'+origin.id)
            if not patch: fail('empty_patch',path,'nonempty normalized patch required')
            values,origins=merged.setdefault(at,({},[]))
            for key,value in patch.items():
                if key in values and values[key]!=value: fail('conflict',path,f'conflicting {key} at {at}')
                values[key]=value
            origins.append(origin)
        events=[];entry_origins=()
        if Fraction(0) in merged:
            patch,origins=merged.pop(Fraction(0))
            for key,value in patch.items():
                if key in entry and entry[key]!=value: fail('conflict',path,f'zero-time conflict for {key}')
                entry[key]=value
            entry_origins=tuple(sorted(origins,key=lambda o:(o.kind,o.id,-1 if o.index is None else o.index)))
        profile_call(profile.validate_state,path+'/entry',freeze(entry),capture=phase.capture)
        state=dict(entry)
        for at,(values,origins) in sorted(merged.items()):
            ordered=tuple(sorted(origins,key=lambda o:(o.kind,o.id,-1 if o.index is None else o.index)))
            state.update(values)
            profile_call(profile.validate_state,path+'/events',freeze(state),capture=phase.capture)
            events.append(CompiledEvent(event_id(phase.id,ordered),at,values,ordered))
        phases.append(CompiledPhase(phase.id,phase.capture,phase.name,phase.metadata,entry,
            tuple(sorted(phase.transitions,key=lambda t:(t.priority,t.id))),tuple(events),entry_origins))
    plan=dict(format=program.format,version=program.version,id=program.id,name=program.name,
        capture_domain=program.capture_domain,profile=program.profile,profile_version=profile.version,
        entry_phase=program.entry_phase,metadata=program.metadata,defaults=defaults,
        phases=tuple(phases),triggers=tuple(triggers))
    try: encoded=canonical_bytes(plan)
    except (ValueError, TypeError) as exc: fail('canonicalization', '/', str(exc))
    return CompiledProgram(program.id,program.capture_domain,program.profile,profile.version,
        program.entry_phase,tuple(phases),tuple(triggers),hashlib.sha256(program.source_bytes).hexdigest(),
        hashlib.sha256(encoded).hexdigest(),encoded)
