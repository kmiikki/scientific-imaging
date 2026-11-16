"""Main-loop command application. UI thread submits immutable RuntimeEvents only."""
from collections import deque
from datetime import datetime
from tlcam.events import resolve_end
from capture_common.values import nominal_time
from tlcam.final_settings import active_settings,get


class LiveControl:
    def __init__(self,machine,storage,terminal,preview,settings,clock):
        self.machine=machine;self.storage=storage;self.terminal=terminal;self.preview=preview
        self.settings=settings;self.clock=clock;self.camera_commands=deque()
    def apply(self,event):
        m=self.machine;action=event.action;d=event.data;now=self.clock.now()
        if action in ('preview','status'):
            try:
                if action=='status' or d.get('command')=='status':
                    if action=='status':self.status_verbose=d.get('verbose',False)
                    self.snapshot()
                    if hasattr(self.preview,'display_status'):
                        self.terminal.emit(self.display_summary(verbose=d.get('verbose',False),preview_only=action=='preview'),essential=True)
                    if action=='status':self.terminal.page('status')
                elif 'command' in d:
                    before=active_settings(self.settings,m,self.storage.o,self.preview)
                    self.preview.configure_display(settings=self.settings,**{d['command']:d['value']})
                    key={'fps':'max_fps'}.get(d['command'],d['command'])
                    self.settings['preview'][key]=d['value']
                    self.storage.final_changes.record(m,'preview.'+key,before['preview'][key],d['value'])
                else:
                    old_enabled=self.preview.enabled
                    if d['value']:self.preview.enabled=True
                    else:self.preview.close()
                    self.storage.final_changes.record(m,'preview.enabled',old_enabled,self.preview.enabled)
                if action=='preview' and d.get('command')!='status':
                    self.terminal.emit(event.text+': OK',essential=True)
                self.storage.event(now,action,event.text,m.cycle,source=event.source,new=d)
            except ValueError as exc:
                self.terminal.emit(f'Command error: {exc}',essential=True)
            return
        m.advance(now)
        if m.stopped:return
        self.storage.final_changes.sync(m)
        before=active_settings(self.settings,m,self.storage.o,self.preview)
        old='';new=d
        try:
            if action in ('interval','pause','resume','capture','quit','motion_off'):
                if action=='interval':old=m.current
                m.queue(now,action,source=event.source,**d);m.advance(now)
            elif action=='motion':
                if self.settings['detection']['disabled']:raise ValueError('Motion was explicitly disabled by --no-motion')
                end=resolve_end(d.get('end'),now,self.clock.wall())
                ret=d.get('return',self.settings['detection']['motion_capture']['return'])
                if ret is None:ret='previous' if m.current is not None else 'none'
                if ret=='previous' and m.current is None:raise ValueError('return=previous requires a normal interval')
                hold=d.get('hold',self.settings['detection']['motion_capture']['hold_s'])
                m.queue(now,'motion_start',interval=d['interval'],hold=hold,return_mode=ret,end=end)
                m.advance(now)
                if end is not None:
                    m.queue(end,'motion_end',rule_id=m.motion['id'])
                    wall_end=self.clock.wall()+float(end)-self.clock.now()
                    self.terminal.emit(f'Motion End: {datetime.fromtimestamp(wall_end).astimezone().isoformat()} (session {end} s)',essential=True)
            elif action=='digits':
                old=self.storage.o['digits'];value=d['value']
                if self.storage.change_digits(value,m.number,now):m.maximum=10**value-1
                capacity=m.maximum-m.number+1
                message=f'Digits: {old} -> {value}; remaining capacity: {capacity} images.'
                if m.current is not None and not m.motion and self.settings['schedule'] is None:
                    span=max(0,capacity-1)*m.current
                    message+=f' Nominal first-to-last span: {span:f} s ({nominal_time(span)}). Duration/max-frames limits still apply.'
                else:message+=' Remaining time depends on schedule/motion.'
                self.terminal.emit(message,essential=True)
            elif action in ('exposure','gain','ct','rgain','bgain'):
                if len(self.camera_commands)>=256:raise ValueError('Camera command queue full; retry later')
                self.camera_commands.append(event)
                self.terminal.emit(f'{event.text}: queued for the next safe camera-control point.',essential=True)
                self.storage.event(now,action,event.text,m.cycle,source='live',new=d,result='QUEUED')
                return
            elif action=='echo':
                old=self.terminal.echo
                if 'value' in d:self.terminal.set_echo(d['value'])
                self.terminal.emit('Echo: '+('on' if self.terminal.echo else 'off'),essential=True)
            elif action=='help':self.terminal.page(action)
            else:raise ValueError(f'Unsupported action: {action}')
            paths={'interval':['capture.interval_s'],'digits':['output.digits'],
                'motion':['detection.enabled','detection.motion_capture'],
                'motion_off':['detection.enabled'],'preview':['preview.enabled']}.get(action,[])
            if paths:
                after=active_settings(self.settings,m,self.storage.o,self.preview)
                for path in paths:self.storage.final_changes.record(m,path,get(before,path),get(after,path))
            if action not in ('help','status','digits','echo','motion'):
                self.terminal.emit(f'{event.text or action}: OK',essential=True)
            self.storage.event(now,action,event.text,m.cycle,source=event.source,old=old,new=new)
        except ValueError as exc:
            self.terminal.emit(f'Command error: {exc}',essential=True)
            self.storage.event(now,action,event.text,m.cycle,source=event.source,old=old,new=new,result=str(exc))
    def display_summary(self, *, verbose=False, preview_only=False):
        from camera_shared.preview_controls import render,controls
        cs=self.settings['camera']['settings'];m=self.machine
        preview=self.preview.display_status(self.settings)
        if preview_only:return render({'PREVIEW':preview})
        r=cs.get('resolution',{});st=cs.get('stream',{})
        program=getattr(self,'program',None)
        ps=program.status() if program else {'state':'inactive'}
        resources=getattr(getattr(program,'motion',None),'resources',{})
        blocks={'SOURCE':dict(camera=self.settings['camera'].get('selector',{}),resolution=f"{r.get('width','?')}x{r.get('height','?')}",fourcc=st.get('fourcc'),fps=st.get('fps'),exposure=cs.get('exposure'),white_balance=cs.get('white_balance')),
                'PREVIEW':preview,
                'SAVING':dict(enabled=m.normal_allowed and not m.pauses,interval_s=str(m.current),view='roi' if self.settings['roi'] else 'fov',images=m.saved,missed=m.failed+m.dropped,failed_writes=getattr(m,'failed_writes',0),timing_warnings=getattr(m,'timing_warnings',0),timing=getattr(m,'latest_timing_classification','ON_TIME'),lag=getattr(m,'latest_lag_trend','ON_TIME'),session='WARNING' if m.failed or m.dropped or getattr(m,'recoverable_errors',0) or getattr(m,'timing_warnings',0) else 'running',cycle=m.completed_cycle),
                'MOTION':dict(configured=bool(resources),legacy_enabled=bool(m.motion),detectors=', '.join(resources) or 'none',armed=bool(getattr(getattr(program,'motion',None),'binding',None)),state={k:v.get('state_after',v.get('result')) for k,v in getattr(getattr(program,'motion',None),'last',{}).items()},analysis=[f'{k}: {v.analysis_width}px @{float(v.analysis_fps):g} fps; ROI {"configured" if v.roi_json else "FOV"}' for k,v in resources.items()]),
                'PROGRAM':{k:ps.get(k) for k in ('state','phase_id','phase_generation','capture')}}
        blocks['SOURCE'].update(controls(cs))
        exp=cs.get('exposure',{});values=self.storage.last_values
        source=blocks['SOURCE']
        source['exposure']='auto' if exp.get('auto') else f"manual {exp.get('exposure_ms')} ms"
        source['gain']=exp.get('gain')
        if 'exposure_readback_semantics' in values:
            if exp.get('auto'):source['Exposure setting readback']='AE seed/setting; integration time unknown'
            else:
                source['Requested exposure']=f"{exp.get('exposure_ms'):g} ms"
                applied=values.get('exposure_applied_setting_ms',(None,))[0]
                if applied is not None:source['Applied exposure setting']=f'{applied:g} ms'
            quirk=values.get('exposure_quirk',(None,))[0]
            if quirk:source['Camera quirk']=quirk
        if verbose:blocks['PROGRAM']['pending']=ps.get('active_operation');blocks['SAVING']['next_capture']=str(m.next_capture)
        return render(blocks,verbose=verbose,provenance=dict(files=getattr(self.storage,'document',{}).get('session',{}).get('config_provenance') or [],roi_resource=getattr(self.storage,'document',{}).get('session',{}).get('roi_resource')))

    def snapshot(self):
        m=self.machine;now=self.clock.now();o=self.storage.o
        grid=m.grid;next_time=m.next_capture
        hold=None if m.hold_until is None else max(0,float(m.hold_until)-now)
        cs=self.settings['camera']['settings'];exp=cs['exposure'];wb=cs['white_balance']
        status={'Session':'WARNING' if m.failed or m.dropped or getattr(m,'recoverable_errors',0) or getattr(m,'timing_warnings',0) else 'running','Capture':'paused' if m.pauses else 'running','Cycle':m.completed_cycle,
            'Images':m.saved,'Dropped':m.dropped,'Digits':o['digits'],'Next file':f"{o['prefix']}{m.number:0{o['digits']}d}.{o['format']}",
            'Normal interval':str(m.current),'Effective interval':str(m.effective_interval),'Next capture':None if next_time is None else f'{max(0,float(next_time)-now):.3f} s',
            'Exposure':str(exp.get('exposure_ms'))+' ms','Exposure mode':'auto' if exp['auto'] else 'manual','Gain':exp.get('gain'),
            'CT': 'auto' if wb['auto'] else wb.get('ct_k'),'Motion detector':'enabled' if m.motion else 'disabled','Motion override':'active' if m.burst else 'inactive',
            'Hold remaining':hold,'Motion end':m.motion.get('end') if m.motion else None,'Return':m.active_rule.get('return_mode') if m.active_rule else None,
            'Runtime settle':m.runtime_settle,'Echo':'on' if self.terminal.echo else 'off'}
        # Backend-provided setting provenance; no camera identity logic in the UI.
        values=self.storage.last_values
        if 'exposure_readback_semantics' in values:
            status.pop('Exposure')
            if exp['auto']:
                status['Exposure setting readback']='AE seed/setting; integration time unknown'
            else:
                status['Requested exposure']=f"{exp.get('exposure_ms'):g} ms"
                applied=values.get('exposure_applied_setting_ms',(None,))[0]
                if applied is not None:status['Applied exposure setting']=f'{applied:g} ms'
            quirk=values.get('exposure_quirk',(None,))[0]
            if quirk:status['Camera quirk']=quirk
        if getattr(self,'program',None) and self.program.owns_capture:
            status['Camera program']=self.program.status()
        if hasattr(self.preview,'display_status'):
            # Existing terminal owns the page. Project concise blocks at each
            # snapshot so the owner loop does not replace them with old raw dumps.
            text=self.display_summary(verbose=getattr(self,'status_verbose',False))
            blocks={};name=None
            for line in text.splitlines():
                if not line.startswith('  '):name=line;blocks[name]=''
                else:blocks[name]+=('; ' if blocks[name] else '')+line.strip()
            if getattr(self,'status_verbose',False):
                status.pop('Camera program',None);blocks.update(status)
            blocks['Cycle']=m.completed_cycle  # existing terminal prompt context
            self.terminal.update(blocks)
        else:self.terminal.update(status)
