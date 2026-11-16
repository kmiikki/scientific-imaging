"""Reusable input/event syntax; no camera, terminal or scheduler mutations."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
import shlex
from capture_common.values import seconds as D


@dataclass(frozen=True)
class RuntimeEvent:
    action: str
    data: dict = field(default_factory=dict)
    source: str = 'live'
    text: str = ''


def parse_command(line):
    words=shlex.split(line)
    if not words:return None
    action=words.pop(0).lower()
    if action=='awb':words.insert(0,'auto')
    action={'exp':'exposure','?':'help','awb':'ct'}.get(action,action)
    data={}
    if action=='camera-program':
        if not words or words[0] not in ('load','detectors','start','pause','resume','stop','status'):
            raise ValueError('Use camera-program load FILE|start|pause|resume|stop|status')
        command=words[0]
        if len(words)!=(2 if command in ('load','detectors') else 1):raise ValueError('Invalid camera-program arguments')
        data={'command':command}
        if command in ('load','detectors'):data['path']=words[1]
    elif action=='trigger':
        if len(words)!=1:raise ValueError('Use trigger NAME')
        data={'name':words[0]}
    elif action=='status':
        if words not in ([],['verbose']):raise ValueError('Use status [verbose]')
        data={'verbose':bool(words)}
    elif action=='preview':
        if words in (['on'],['off']):data={'value':words[0]=='on'}
        elif words==['status']:data={'command':'status'}
        elif len(words)==2 and words[0] in ('fps','width','view'):
            from camera_shared import preview_controls as ui
            value=ui.rate(words[1]) if words[0]=='fps' else ui.width(words[1]) if words[0]=='width' else words[1]
            if words[0]=='view' and value not in ui.VIEWS:raise ValueError('Use preview view follow/fov/roi')
            data={'command':words[0],'value':value}
        else:raise ValueError('Use preview on|off|view follow/fov/roi|fps VALUE|width PIXELS|status')
    elif action in ('help','pause','resume','quit','capture'):

        if words:raise ValueError(f'{action} takes no arguments')
    elif action in ('interval','digits'):
        if len(words)!=1:raise ValueError(f'Use {action} VALUE')
        data['value']=D(words[0],zero=False)
        if action=='digits':
            if data['value']!=int(data['value']) or not 1<=data['value']<=6:raise ValueError('Digits must be an integer from 1 to 6')
            data['value']=int(data['value'])
    elif action in ('exposure','gain','ct','rgain','bgain'):
        if len(words) not in (1,2) or (len(words)==2 and words[1] not in ('s','ns')):
            raise ValueError(f'Use {action} VALUE'+(' | auto' if action in ('exposure','gain','ct') else '')+' [s|ns]')
        value=words[0]
        if value=='auto':
            if action not in ('exposure','gain','ct'):raise ValueError('Channel gains do not have independent auto mode')
        else:
            value=float(D(value,zero=action=='gain'))
        data={'value':value,'settle':None if len(words)==1 else words[1]=='s'}
    elif action=='echo':
        if action=='echo' and not words:pass
        elif len(words)==1 and words[0] in ('on','off'):data['value']=words[0]=='on'
        else:raise ValueError(f'Use {action} on|off')
    elif action=='motion':
        if words==['off']:action='motion_off'
        else:
            if not words:raise ValueError('Use motion INTERVAL [end=TIME] [hold=SECONDS] [return=previous|none]')
            data['interval']=D(words.pop(0),zero=False)
            for arg in words:
                k,sep,v=arg.partition('=')
                if not sep or k not in ('end','hold','return') or k in data:raise ValueError('Invalid or repeated motion option')
                if k=='hold':v=D(v)
                if k=='return' and v not in ('previous','none'):raise ValueError('Return must be previous or none')
                data[k]=v
    else:raise ValueError(f'Unknown command: {action}. Use help or ?.')
    return RuntimeEvent(action,data,text=line.strip())


def resolve_end(text,now,wall_epoch):
    """Resolve once to monotonic session seconds. Local clock uses next occurrence."""
    if text is None:return None
    if text.startswith('+'):return D(now)+D(text[1:],zero=False)
    if ':' not in text:
        value=D(text)
        if value<=D(now):raise ValueError('Motion End must be in the future')
        return value
    try:
        h,m,s=map(int,text.split(':'))
        if not (0<=h<24 and 0<=m<60 and 0<=s<60):raise ValueError()
    except ValueError:raise ValueError('Clock End must be HH:MM:SS') from None
    wall=datetime.fromtimestamp(wall_epoch)
    candidate=wall.replace(hour=h,minute=m,second=s,microsecond=0)
    if candidate.timestamp()<=wall_epoch:candidate+=timedelta(days=1)
    return D(now)+D(candidate.timestamp()-wall_epoch)
