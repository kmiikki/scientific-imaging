"""Exclusive session logs, atomic main images and one first-image snapshot."""
from copy import deepcopy
from datetime import datetime
import csv
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import uuid
from tlcam import __version__
from tlcam.config import preflight_output
from camera_shared.dataset_metadata import portable_config_sources, portable_roi
from camera_shared.image_metadata import capture_metadata, resolve_attribution
from capture_common.files import atomic_bytes, json_bytes
from capture_common.logfile import DataLog
from tlcam.final_settings import FinalChanges,active_settings

IMAGE_COLUMNS = ['ts_iso','timestamp','time','cycle','timing_id','number','filename','scheduled_s','frame_received_s','interval_s','latency_s','settings_id','status','capture_start_s','lateness_s','relative_lateness','timing_classification','lag_trend','capture_budget_s','latest_start_s','frame_received_at','sha256']
VALUE_COLUMNS = ['time','cycle','number','settings_id','parameter','value','source']


def portable_settings(settings, camera_key=None):
    value = deepcopy(settings)
    value['output']['base_dir'] = '.'
    value['roi'] = portable_roi(value['roi'])
    camera_key = camera_key or value['camera']['selector'].get('key')
    value['camera']['selector'] = {'key': camera_key} if camera_key else {}
    return value


class SessionStorage:
    def __init__(self,resolved,identity,info):
        self.o = deepcopy(resolved.settings['output'])
        self.o['artist'], self.o['copyright'] = resolve_attribution(
            self.o['artist'], self.o['copyright'], legacy_copyright=self.o['legacy_copyright'])
        self.settings_id=1
        self.final_changes=FinalChanges()
        self.final_path=None
        self.camera_settings=deepcopy(resolved.settings['camera']['settings'])
        self.image_columns=list(IMAGE_COLUMNS)
        self.pair_count=0
        self.force=resolved.force
        self.lock=None
        self.logs={}
        self.last_values={}
        self.first=False
        self.closed=False
        self.counter=time.perf_counter
        self.last_save_timing={}
        base=Path(self.o['base_dir'])
        base.mkdir(parents=True,exist_ok=True)
        stamp=datetime.now().astimezone().strftime('%Y%m%d-%H%M%S')
        self.session_id=stamp+'-'+uuid.uuid4().hex[:8]
        suffix=('-'+self.o['name']) if self.o['name'] else ''
        self.directory=base
        if self.o['datetime_dir']:
            for i in range(10000):
                candidate=base/(stamp+suffix+(f'-{i}' if i else ''))
                try: candidate.mkdir()
                except FileExistsError: continue
                self.directory=candidate
                break
            else: raise FileExistsError('Cannot allocate a datetime directory')
        try:
            self.lock=(self.directory/'.tlcam.lock').open('a+b')
            self.lock.seek(0)
            if os.name=='nt':
                import msvcrt
                if self.lock.read(1)==b'': self.lock.write(b'0'); self.lock.flush()
                self.lock.seek(0)
                msvcrt.locking(self.lock.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            check=dict(self.o,base_dir=str(self.directory),datetime_dir=False)
            preflight_output(check,force=self.force)
            self.stem='tlcam-'+self.session_id+suffix
            self.meta_path=self.directory/(self.stem+'.json')
            self.document = resolved.document()
            self.document['settings']['output'] = self.o
            self.document['settings'] = portable_settings(self.document['settings'], identity.get('key'))
            self.camera_identity = {k: identity[k] for k in ('key', 'name') if k in identity}
            provenance = portable_config_sources(resolved.provenance or resolved.sources, root=self.directory)
            roi_resource = resolved.roi_status
            if roi_resource:
                roi_resource = {'status': roi_resource['status'],
                                'source': portable_config_sources([roi_resource['source']], root=self.directory)
                                if roi_resource.get('source') else []}
            self.document['history']={'settings':[{'settings_id':1,'time':None,'settings':deepcopy(resolved.settings['camera']['settings'])}]}
            self.document['session']={'id':self.session_id,'state':'prepared','created_at':datetime.now().astimezone().isoformat(),
                'camera_identity':self.camera_identity,
                'hardware':{key: info[key] for key in ('source', 'stream', 'mode', 'requested_mode', 'fps_source', 'fps_measured', 'controls', 'control_diagnostics') if key in info},
                'config_sources':provenance,'config_provenance':provenance,'roi_resource':roi_resource,'force_used':self.force,
                'output_directory':'.','path_style':'dataset-relative','source':'usb','files':{},'first_image':None}
            self._json(replace=False)
            self.images=self._log('images',self.image_columns)
            self.values=self._log('camera-values',VALUE_COLUMNS)
            self._json()
        except BaseException:
            self.close()
            raise
    def _log(self,name,columns):
        if name not in self.logs:
            self.logs[name]=DataLog(int(time.time()),str(self.directory),self.stem+'-'+name,'csv',subdirs=False,exclusive=True)
            self.logs[name].write(columns)
            self.document['session']['files'][name]=Path(self.logs[name].full_path).name
        return self.logs[name]
    def _json(self,*,replace=True):
        atomic_bytes(self.meta_path,json_bytes(self.document),replace=replace)
    def started(self):
        self.document['session'].update(state='running',started_at=datetime.now().astimezone().isoformat())
        self._json()
    def save_image(self, number, pixels, frame_received_at=None, cycle=None):
        from camera_shared.camera_session import encode_image
        filename=f"{self.o['prefix']}{number:0{self.o['digits']}d}.{self.o['format']}"
        if number>=10**self.o['digits']: raise ValueError('Image number exceeds digit capacity')
        start=self.counter();self.last_save_timing={}
        self.last_image_sha256 = None
        try:
            metadata = capture_metadata(
                software=f'tlcam-usb.py {__version__}', acquired_at=frame_received_at,
                camera={'model': self.camera_identity.get('name')},
                session_id=self.session_id, number=number, cycle=cycle)
            payload = encode_image(pixels, self.o['format'], self.o['jpeg_quality'], self.o['artist'],
                                   metadata=metadata, copyright=self.o['copyright'])
            digest = hashlib.sha256(payload).hexdigest()
        finally:
            self.last_save_timing['encode_duration_s'] = self.counter()-start
        start=self.counter()
        try:atomic_bytes(self.directory/filename,payload,replace=self.force)
        finally:self.last_save_timing['write_duration_s']=self.counter()-start
        self.last_image_sha256 = digest
        return filename
    def record_image(self,row):
        if 'timing' in row:
            self._log('timing',['cycle','timing_id','number','status','diagnostic']).write(
                [row['cycle'],row['timing_id'],row['number'],row['status'],json.dumps(row['timing'],sort_keys=True,allow_nan=False)])
        if 'camera_program' in row:
            context=row['camera_program']
            self._log('program-images',['cycle','number','filename','camera_program']).write(
                [row['cycle'],row['number'],row['filename'],json.dumps(context,sort_keys=True,allow_nan=False)])
        self.images.write([row.get(k,'') for k in self.image_columns])
        if row['status']=='OK' and not self.first:
            self.first=True
            name=self.stem+'-first-image.json'
            atomic_bytes(self.directory/name,json_bytes({'schema_version':'1.0','program':'tlcam-usb.py','capture':row,'camera':dict(self.document['settings']['camera'],settings=deepcopy(self.camera_settings)),'roi':self.document['settings']['roi']}))
            self.document['session']['first_image']=name
            self._json()
    def readback(self,at,cycle,values,source):
        for parameter,value in values.items():
            signature=(value,source,self.settings_id)
            if parameter not in self.last_values or self.last_values[parameter]!=signature:
                self.values.write([f'{at:.9f}' if at is not None else '',cycle,'',self.settings_id,parameter,'' if value is None else value,source])
                self.last_values[parameter]=signature
    def event(self,at,kind,detail,cycle='',*,source='runtime',old='',new='',result='OK'):
        log=self._log('events',['timestamp','time','cycle','source','event','old','new','result','detail'])
        if isinstance(detail,dict):
            source=detail.get('source',source);old=detail.get('old',old);new=detail.get('new',new);result=detail.get('result',result)
        log.write([datetime.now().astimezone().isoformat(timespec='microseconds'),str(at),cycle,source,kind,str(old),str(new),result,str(detail)])
    def settings_changed(self,at,settings,values):
        self.settings_id+=1;self.camera_settings=deepcopy(settings)
        self.document['history']['settings'].append(dict(settings_id=self.settings_id,time=at,settings=deepcopy(settings),readback=values))
        self._json() # Commit history before any image references this ID.
    def runtime_changed(self,at,action,value):
        self.document['history'].setdefault('runtime',[]).append(dict(time=at,action=action,value=value))
        self._json()
    def change_digits(self,digits,next_number,at):
        if digits<self.o['digits']:raise ValueError('Digits can only increase')
        if digits==self.o['digits']:return False
        check=dict(self.o,digits=digits,first_number=next_number,base_dir=str(self.directory),datetime_dir=False)
        preflight_output(check,force=self.force)
        self.runtime_changed(at,'digits',digits)
        self.o['digits']=digits
        return True
    def enable_motion(self,at,settings):
        if 'trigger' in self.image_columns:return
        columns=[k for k in IMAGE_COLUMNS if k!='status']+['detection_settings_id','trigger','status']
        path=Path(self.images.full_path)
        fd,tmp=tempfile.mkstemp(prefix='.tlcam-',dir=path.parent)
        try:
            with os.fdopen(fd,'w',encoding='utf-8',newline='') as out,path.open(encoding='utf-8',newline='') as src:
                writer=csv.DictWriter(out,columns,lineterminator='\n');writer.writeheader()
                for row in csv.DictReader(src):writer.writerow(row)
                out.flush();os.fsync(out.fileno())
            os.replace(tmp,path)
        finally:Path(tmp).unlink(missing_ok=True)
        self.image_columns=columns
        self.document['history']['detection']=[dict(detection_settings_id=1,time=at,algorithm='opencv-difference/1',settings=deepcopy(settings))]
        self._json()
    def detection_pair(self, observation, rule_id, settings_id, wall_origin=None):
        from camera_shared.camera_session import encode_image
        self.pair_count+=1
        folder=self.directory/(self.stem+'-motion');folder.mkdir(exist_ok=True)
        names=[]
        for label in ('before','after'):
            name=f'{self.pair_count:06d}-{label}.png'
            acquired = (datetime.fromtimestamp(wall_origin + observation[f'{label}_s']).astimezone()
                        if wall_origin is not None else None)
            metadata = capture_metadata(
                software=f'tlcam-usb.py {__version__}', acquired_at=acquired,
                camera={'model': self.camera_identity.get('name')}, session_id=self.session_id)
            atomic_bytes(folder/name, encode_image(observation[label], 'png', 90, self.o['artist'],
                                                    metadata=metadata, copyright=self.o['copyright']))
            names.append((Path(folder.name)/name).as_posix())
        log=self._log('motion',['pair','rule_id','settings_id','detection_settings_id','before_s','after_s','score','before_file','after_file'])
        log.write([self.pair_count,rule_id,settings_id,1,observation['before_s'],observation['after_s'],observation['score'],*names])
    def finish(self,machine,reason,elapsed):
        normal=reason in ('max_frames','duration','number_limit','requested')
        warning=bool(machine.failed or machine.dropped or getattr(machine,'recoverable_errors',0) or getattr(machine,'timing_warnings',0))
        self.document['session'].update(state=('completed_with_warnings' if warning else 'completed') if normal else 'failed',
            stop_reason=reason,ended_at=datetime.now().astimezone().isoformat(),elapsed_s=elapsed,
            counters=dict(images=machine.saved,failed=machine.failed,dropped=machine.dropped,cycle=machine.cycle,motion_pairs=self.pair_count,recoverable_errors=getattr(machine,'recoverable_errors',0),failed_writes=getattr(machine,'failed_writes',0),timing_warnings=getattr(machine,'timing_warnings',0)))
        self._json()
    def save_final(self,machine,settings,preview):
        final=active_settings(settings,machine,self.o,preview)
        changed=self.final_changes.remaining(machine,final)
        if not changed:return
        self.final_path=self.directory/(self.stem+'-final.json')
        document=dict(schema_version='1.0',program='tlcam-usb.py',settings=portable_settings(final, self.camera_identity.get('key')),
            session=dict(kind='final_settings',source_session_id=self.session_id,
                source_metadata=self.meta_path.name,program_row=machine.program_row,
                changed_fields=changed,created_at=datetime.now().astimezone().isoformat()))
        atomic_bytes(self.final_path,json_bytes(document))
        self.document['session']['files']['final_settings']=self.final_path.name
    def close(self):
        if self.lock:
            self.lock.close()
            self.lock=None
        self.logs.clear()
        self.closed=True
