"""Strict UTF-8 JSON to immutable entities; exact decimal-token parsing."""
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
import json
from .model import (Program, Phase, Transition, TriggerDefinition, TimedEvent, Ramp,
    MAX_FILE_BYTES, MAX_PHASES, MAX_EDGES, MAX_TRIGGERS, MAX_EVENTS,
    MAX_ID_LENGTH, MAX_METADATA_BYTES, MAX_DEPTH, FORBIDDEN_FIELDS, canonical_bytes)
from .diagnostics import fail, ProgramError


def number(value, path, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, Decimal, Fraction)):
        fail('number', path, 'finite JSON number required')
    if isinstance(value, Decimal) and (not value.is_finite() or abs(value.adjusted()) > 4096):
        fail('number', path, 'nonfinite or excessive numeric exponent')
    value = Fraction(value)
    if value < 0 or (positive and value == 0):
        fail('range', path, 'must be positive' if positive else 'must be nonnegative')
    return value


def ident(value, path):
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_ID_LENGTH:
        fail('id', path, 'nonempty string of at most 128 characters required')
    return value


def shape(value, required, optional, path):
    if not isinstance(value, dict): fail('object', path, 'object required')
    missing = set(required) - value.keys()
    extra = value.keys() - set(required) - set(optional)
    if missing: fail('required', path, 'missing keys: ' + ', '.join(sorted(missing)))
    if extra: fail('unknown_key', path, 'unknown keys: ' + ', '.join(sorted(extra)))


def array(value, path, limit):
    if not isinstance(value, list): fail('array', path, 'array required')
    if len(value) > limit: fail('limit', path, f'maximum {limit} entries')
    return value


def payload(value, path, depth=0):
    if depth > MAX_DEPTH: fail('limit', path, 'maximum nesting depth 32')
    if isinstance(value, dict):
        return {k: payload(v, path + '/' + k, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return tuple(payload(v, path + '/' + str(i), depth + 1) for i, v in enumerate(value))
    if type(value) in (int, Decimal):
        if isinstance(value, Decimal) and (not value.is_finite() or abs(value.adjusted()) > 4096):
            fail('number', path, 'nonfinite or excessive numeric exponent')
        return Fraction(value)
    if value is None or type(value) in (str, bool): return value
    fail('type', path, 'JSON value required')


def object_payload(value, path, metadata=False):
    if not isinstance(value, dict): fail('object', path, 'object required')
    result = payload(value, path)
    if metadata and len(canonical_bytes(result)) > MAX_METADATA_BYTES:
        fail('limit', path, 'metadata exceeds 16 KiB canonical encoding')
    if not metadata and set(value) & FORBIDDEN_FIELDS:
        fail('lifecycle', path, 'lifecycle/domain/profile fields forbidden in desired state')
    return result


def unique(rows, path):
    seen = set()
    for row in rows:
        if row.id in seen: fail('duplicate_id', path, f'duplicate ID {row.id!r}')
        seen.add(row.id)


def graph(program):
    by_id = {p.id: p for p in program.phases}
    if program.entry_phase not in by_id: fail('reference', '/entry_phase', 'phase does not exist')
    triggers = {t.id for t in program.triggers}
    adjacency = {}
    indegree = {k: 0 for k in by_id}
    for p in program.phases:
        path = '/phases/' + p.id
        unique(p.transitions, path + '/transitions')
        priorities = [t.priority for t in p.transitions]
        if len(set(priorities)) != len(priorities): fail('priority', path, 'priorities must be distinct')
        adjacency[p.id] = []
        for t in p.transitions:
            if t.to == p.id: fail('self_edge', path, 'self edge forbidden')
            if t.to is not None:
                if t.to not in by_id: fail('reference', path, f'unknown phase {t.to!r}')
                adjacency[p.id].append(t.to); indegree[t.to] += 1
            if 'trigger' in t.when and t.when['trigger'] not in triggers:
                fail('reference', path, 'undeclared trigger')
    ready = sorted(k for k, v in indegree.items() if v == 0)
    visited = 0
    while ready:
        k = ready.pop(); visited += 1
        for target in adjacency[k]:
            indegree[target] -= 1
            if indegree[target] == 0: ready.append(target)
    if visited != len(by_id): fail('cycle', '/phases', 'graph must be a DAG')
    reachable = set(); todo = [program.entry_phase]
    while todo:
        k = todo.pop()
        if k not in reachable: reachable.add(k); todo.extend(adjacency[k])
    if len(reachable) != len(by_id): fail('unreachable', '/phases', 'all phases must be reachable')


def parse_program(data):
    """Accept bytes or UTF-8 text. Profile checks happen during compilation."""
    if isinstance(data, str):
        try: data = data.encode('utf-8')
        except UnicodeError: fail('encoding', '/', 'valid UTF-8 required')
    if not isinstance(data, bytes): fail('type', '/', 'bytes or text required')
    if len(data) > MAX_FILE_BYTES: fail('limit', '/', 'file exceeds 1 MiB')
    def pairs(rows):
        result = {}
        for k, v in rows:
            if k in result: fail('duplicate_key', '/', f'duplicate JSON key {k!r}')
            result[k] = v
        return result
    def constant(value): fail('number', '/', f'{value} is not a finite JSON number')
    try:
        doc = json.loads(data.decode('utf-8'), parse_float=Decimal, object_pairs_hook=pairs,
                         parse_constant=constant)
    except ProgramError: raise
    except (UnicodeError, ValueError, RecursionError) as exc: fail('json', '/', str(exc))
    shape(doc, ('format','version','id','capture_domain','profile','entry_phase','phases'),
          ('name','metadata','defaults','triggers'), '/')
    if doc['format'] != 'camera-program': fail('format', '/format', 'camera-program required')
    if type(doc['version']) is not int or doc['version'] != 1: fail('version', '/version', 'version 1 required')
    if doc['capture_domain'] not in ('timelapse','video'): fail('domain', '/capture_domain', 'timelapse or video required')
    for key in ('id','profile','entry_phase'): ident(doc[key], '/' + key)
    def meta(o, path): return object_payload(o.get('metadata', {}), path + '/metadata', True)
    def name(o, path):
        value = o.get('name')
        if value is not None and (not isinstance(value,str) or len(value)>256): fail('name', path, 'name must be at most 256 characters')
        return value
    triggers = []
    for i, t in enumerate(array(doc.get('triggers', []), '/triggers', MAX_TRIGGERS)):
        path = f'/triggers/{i}'; shape(t, ('id','source'), ('parameters','metadata'), path)
        ident(t['id'], path + '/id')
        if t['source'] not in ('manual','motion'): fail('trigger', path, 'manual or motion source required')
        triggers.append(TriggerDefinition(t['id'],t['source'],object_payload(t.get('parameters',{}),path+'/parameters'),meta(t,path)))
    unique(triggers,'/triggers')
    phases = []; edge_count = event_count = 0
    for i, p in enumerate(array(doc['phases'], '/phases', MAX_PHASES)):
        path = f'/phases/{i}'
        shape(p, ('id','capture','transitions'), ('name','metadata','settings','events','ramps'), path)
        ident(p['id'],path+'/id')
        if type(p['capture']) is not bool: fail('capture',path+'/capture','boolean required')
        transitions = []
        for j, t in enumerate(array(p['transitions'],path+'/transitions',MAX_EDGES)):
            tp=f'{path}/transitions/{j}'; shape(t,('id','to','priority','when'),('metadata',),tp)
            ident(t['id'],tp+'/id')
            if t['to'] is not None: ident(t['to'],tp+'/to')
            if type(t['priority']) is not int or t['priority']<0: fail('priority',tp,'nonnegative integer required')
            when=t['when']
            if not isinstance(when,dict) or len(when)!=1 or set(when)-{'after_s','at_program_s','trigger'}: fail('condition',tp+'/when','exactly one supported condition required')
            key=next(iter(when)); value=ident(when[key],tp+'/when/trigger') if key=='trigger' else number(when[key],tp+'/when/'+key,key=='after_s')
            transitions.append(Transition(t['id'],t['to'],t['priority'],{key:value},meta(t,tp)))
        edge_count += len(transitions)
        if edge_count>MAX_EDGES: fail('limit','/phases','maximum 1024 edges')
        events=[]
        for j,e in enumerate(array(p.get('events',[]),path+'/events',MAX_EVENTS)):
            ep=f'{path}/events/{j}'; shape(e,('id','after_s','set'),('metadata',),ep);ident(e['id'],ep+'/id')
            patch=object_payload(e['set'],ep+'/set')
            if not patch: fail('empty_patch',ep+'/set','nonempty patch required')
            events.append(TimedEvent(e['id'],number(e['after_s'],ep+'/after_s'),patch,meta(e,ep)))
        ramps=[]
        for j,r in enumerate(array(p.get('ramps',[]),path+'/ramps',MAX_EVENTS)):
            rp=f'{path}/ramps/{j}'
            if not isinstance(r,dict) or r.get('type') not in ('values','linear'): fail('ramp',rp,'values or linear ramp required')
            required=('id','type','parameter','start_s') + (('hold_s','values') if r['type']=='values' else ('from','to','duration_s','step_s'))
            shape(r,required,('metadata',),rp);ident(r['id'],rp+'/id');ident(r['parameter'],rp+'/parameter')
            if r['parameter'] in FORBIDDEN_FIELDS: fail('lifecycle',rp,'forbidden ramp parameter')
            args={}
            if r['type']=='values':
                args['hold_s']=number(r['hold_s'],rp+'/hold_s',True)
                vals=array(r['values'],rp+'/values',MAX_EVENTS)
                if not vals: fail('ramp',rp,'nonempty values required')
                args['values']=tuple(number(v,rp+'/values') for v in vals)
            else:
                for k in ('from','to','duration_s','step_s'): args[k]=number(r[k],rp+'/'+k,k in ('duration_s','step_s'))
            ramps.append(Ramp(r['id'],r['type'],r['parameter'],number(r['start_s'],rp+'/start_s'),args,meta(r,rp)))
        unique(events,path+'/events');unique(ramps,path+'/ramps')
        event_count += len(events)
        if event_count>MAX_EVENTS: fail('limit','/phases','maximum 4096 events')
        phases.append(Phase(p['id'],p['capture'],tuple(transitions),name(p,path),meta(p,path),object_payload(p.get('settings',{}),path+'/settings'),tuple(events),tuple(ramps)))
    if not phases: fail('empty_program','/phases','at least one phase required')
    unique(phases,'/phases')
    program=Program(doc['format'],doc['version'],doc['id'],doc['capture_domain'],doc['profile'],doc['entry_phase'],tuple(phases),name(doc,'/'),meta(doc,''),object_payload(doc.get('defaults',{}),'/defaults'),tuple(triggers),data)
    graph(program)
    return program


def load_program(path):
    """Bounded file read, including files that grow after stat."""
    try:
        with Path(path).open('rb') as stream: raw=stream.read(MAX_FILE_BYTES+1)
    except OSError as exc: fail('io','/',str(exc))
    return parse_program(raw)
