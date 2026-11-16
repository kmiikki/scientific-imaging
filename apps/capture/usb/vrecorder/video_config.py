"""Application-owned video.json schema and final argparse mapping (no runtime)."""
from copy import deepcopy
from pathlib import Path
from camera_shared.config_discovery import (ConfigError,discover,read_json,relative_path,source,leaf_sources)
from camera_shared import camera_common as common
from capture_common.values import number
from .integrity import CorruptionPolicy

SCHEMA = {
 'camera':{'selector':{},'settings':{}},
 'recording':{'fps':None,'view':'fov','roi':None,'duration_s':None,'auto_record':False,'recordings':1},
 'preview':{'enabled':True,'fps':10,'width':640,'view':'follow'},
 'output':{'directory':None},
 'integrity':{'policy':'tolerant','max_corrupt_fraction':.0001,'max_corrupt_frames':10,'max_consecutive_corrupt_frames':1},
 'motion':{'resources':None},
}
MAPPING = {'recording.fps':'fps','recording.view':'recording_mode','recording.roi':'roi_file',
 'recording.duration_s':'duration','recording.auto_record':'auto_record','recording.recordings':'recordings',
 'preview.enabled':'preview','preview.fps':'preview_fps','preview.width':'preview_width','preview.view':'preview_mode','output.directory':'output',
 'integrity.policy':'integrity_policy','integrity.max_corrupt_fraction':'max_corrupt_fraction',
 'integrity.max_corrupt_frames':'max_corrupt_frames','integrity.max_consecutive_corrupt_frames':'max_consecutive_corrupt_frames',
 'motion.resources':'motion_detectors'}


def check(value,template,path='$'):
    if not isinstance(value,dict):raise ConfigError(f'{path}: must be object')
    for key,item in value.items():
        if key not in template:raise ConfigError(f'{path}.{key}: unknown field')
        if isinstance(template[key],dict) and not (path=='$' and key=='camera'):
            check(item,template[key],path+'.'+key)


def load(*,cwd=None,explicit=None):
    settings={};records=[];origins={}
    for path in discover('video.json',start=cwd,explicit=explicit):
        try:
            doc=read_json(path)
            if not isinstance(doc,dict) or set(doc)-{'schema_version','program','settings'}:raise ConfigError('unknown document fields')
            if doc.get('schema_version')!='1.0' or doc.get('program')!='vrecorder-usb.py':raise ConfigError('expected schema_version 1.0 / program vrecorder-usb.py')
            patch=deepcopy(doc.get('settings'));check(patch,SCHEMA)
            for group,key in (('recording','roi'),('output','directory'),('motion','resources')):
                if patch.get(group,{}).get(key) is not None:patch[group][key]=str(relative_path(patch[group][key],path))
            for key in ('device','by_id'):
                value=patch.get('camera',{}).get('selector',{}).get(key)
                if isinstance(value,str) and (value.startswith('.') or value.startswith('~')):patch['camera']['selector'][key]=str(relative_path(value,path))
            validate(patch)
            settings=common.deep_merge(settings,patch)
            record=source(path,'video');records.append(record);origins.update(leaf_sources(patch,record))
        except (ValueError,TypeError,KeyError) as exc:raise ConfigError(f'{path}: {exc}') from exc
    return settings,records,origins


def validate(patch):
    check(patch,SCHEMA)
    cam=patch.get('camera',{})
    if not isinstance(cam,dict) or set(cam)-{'selector','settings'}:raise ConfigError('camera: selector/settings only')
    sel=cam.get('selector',{})
    if not isinstance(sel,dict) or set(sel)-{'key','device','serial','by_id'} or any(not isinstance(v,str) or not v for v in sel.values()):raise ConfigError('camera.selector: invalid selector')
    cs=cam.get('settings',{})
    if not isinstance(cs,dict):raise ConfigError('camera.settings: must be object')
    checked=deepcopy(cs)
    resolution=checked.pop('resolution',None)
    if resolution is not None:
        if not isinstance(resolution,dict) or not resolution:raise ConfigError('camera.settings.resolution: nonempty object required')
        common._validate_resolution({'width':1,'height':1,**resolution},'camera.settings.resolution')
    common.create_config('usb',defaults={},cameras={'0000:0000':checked})
    for group,key in (('recording','fps'),('recording','duration_s'),('preview','fps')):
        if key in patch.get(group,{}) and patch[group][key] is not None:number(patch[group][key],f'{group}.{key}',positive=True)
    for group,key in (('recording','auto_record'),('preview','enabled')):
        if key in patch.get(group,{}) and type(patch[group][key]) is not bool:raise ConfigError(f'{group}.{key}: must be boolean')
    for group,key,choices in (('recording','view',('fov','roi')),('preview','view',('follow','fov','roi'))):
        if key in patch.get(group,{}) and patch[group][key] not in choices:raise ConfigError(f'{group}.{key}: invalid view')
    if 'fps' in patch.get('preview',{}) and patch['preview']['fps'] not in (5,10,15,30):raise ConfigError('preview.fps: current transport supports 5/10/15/30')
    if 'width' in patch.get('preview',{}):number(patch['preview']['width'],'preview.width',minimum=64,maximum=3840,integer=True)
    if 'recordings' in patch.get('recording',{}):number(patch['recording']['recordings'],'recording.recordings',minimum=1,maximum=128,integer=True)
    i=common.deep_merge(SCHEMA['integrity'],patch.get('integrity',{}))
    number(i['max_corrupt_fraction'],'integrity.max_corrupt_fraction',minimum=0,maximum=1)
    CorruptionPolicy(i['policy'],i['max_corrupt_fraction'],i['max_corrupt_frames'],i['max_consecutive_corrupt_frames'])


def apply(args, *, cwd=None):
    settings,records,origins=load(cwd=cwd,explicit=getattr(args,'video_config',None))
    explicit=getattr(args,'_config_cli_fields',set())
    for field,dest in MAPPING.items():
        group,key=field.split('.')
        if key not in settings.get(group,{}) or dest in explicit:continue
        value=settings[group][key]
        if field=='preview.enabled':value='on' if value else 'off'
        setattr(args,dest,value)
    args._video_camera_settings=settings.get('camera',{}).get('settings',{})
    for key,dest in (('key','camera_key'),('device','device'),('by_id','device'),('serial','serial')):
        value=settings.get('camera',{}).get('selector',{}).get(key)
        if value is not None and dest not in explicit:setattr(args,dest,value)
    args.config_provenance={'files':records,'fields':origins,'cli_fields':sorted(explicit)}
    return args
