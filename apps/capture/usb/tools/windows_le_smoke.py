#!/usr/bin/env python3
"""User-operated Windows LE smoke package; no camera/recording implementation."""
import argparse
import ctypes
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
import hashlib
import importlib
import json
import os
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

USB_ROOT = Path(__file__).resolve().parents[1]
if str(USB_ROOT) not in sys.path:
    sys.path.insert(0, str(USB_ROOT))

STATES = ('PASS', 'FAIL', 'NOT RUN', 'BLOCKED')
TESTS = {'A':'Idle preview','B':'FOV preview off','C':'FOV preview on',
         'D':'ROI preview on','E':'Sequential recording / idle handoff',
         'F':'CLI duration / stdin EOF','G':'Preview window close',
         'H':'Owned process cleanup','I':'Invalid requests (no capture)'}


class SmokeError(RuntimeError):
    def __init__(self, category, message):
        super().__init__(message)
        self.category = category


def arguments(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output-dir', type=Path, default=Path.cwd()/'windows-le-tests')
    p.add_argument('--duration', type=int, choices=range(10,31), default=10)
    p.add_argument('--ffmpeg', default='ffmpeg')
    p.add_argument('--ffprobe', default='ffprobe')
    p.add_argument('--instance-id', help='Exact PnP ID; otherwise numbered interactive choice')
    p.add_argument('--width', type=int)
    p.add_argument('--height', type=int)
    p.add_argument('--fourcc', choices=('MJPG','H264','YUYV','UYVY','NV12'))
    p.add_argument('--fps', help='Explicitly advertised decimal/rational FPS')
    p.add_argument('--roi', type=Path)
    p.add_argument('--preview-width', type=int, default=640)
    p.add_argument('--preview-fps', type=float, default=10)
    p.add_argument('--skip', nargs='*', choices=[k for k in TESTS if k!='H'], default=[])
    p.add_argument('--preflight-only', action='store_true')
    p.add_argument('--include-videos', action='store_true', help='Explicit media opt-in for the ZIP')
    return p.parse_args(argv)


def sha(path):
    d=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):d.update(block)
    return d.hexdigest()


def write_json(path, data):
    with Path(path).open('x', encoding='utf-8') as f:
        json.dump(data,f,ensure_ascii=False,indent=2,default=str)
        f.write('\n')


def new_run(parent):
    parent=Path(parent).expanduser().resolve()
    parent.mkdir(parents=True,exist_ok=True)
    run=parent/('windows-le-smoke-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8])
    run.mkdir()
    for directory in ('logs','evidence','recordings'): (run/directory).mkdir()
    return run


def filesystem(path):
    if os.name!='nt': return 'NOT_WINDOWS'
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.GetVolumePathNameW.argtypes=[ctypes.c_wchar_p,ctypes.c_wchar_p,ctypes.c_uint]
    kernel.GetVolumePathNameW.restype=ctypes.c_int
    kernel.GetVolumeInformationW.argtypes=[ctypes.c_wchar_p,ctypes.c_wchar_p,ctypes.c_uint,
        ctypes.POINTER(ctypes.c_uint),ctypes.POINTER(ctypes.c_uint),ctypes.POINTER(ctypes.c_uint),ctypes.c_wchar_p,ctypes.c_uint]
    kernel.GetVolumeInformationW.restype=ctypes.c_int
    volume=ctypes.create_unicode_buffer(32768);name=ctypes.create_unicode_buffer(256)
    if not kernel.GetVolumePathNameW(str(path),volume,len(volume)):raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.GetVolumeInformationW(volume.value,None,0,None,None,None,name,len(name)):raise ctypes.WinError(ctypes.get_last_error())
    return name.value


def publication_probe(directory):
    from capture_common.files import atomic_bytes
    with tempfile.TemporaryDirectory(prefix='publication-',dir=directory) as tmp:
        p=Path(tmp);(p/'source').write_bytes(b'publication-probe')
        os.link(p/'source',p/'linked')
        assert (p/'linked').read_bytes()==b'publication-probe'
        atomic_bytes(p/'marker.json',b'{}',replace=False)
        try:atomic_bytes(p/'marker.json',b'overwrite',replace=False)
        except FileExistsError:pass
        else:raise SmokeError('publication','No-overwrite probe overwrote metadata')
    return {'hard_link':True,'json_last_primitive':True,'no_overwrite':True}


def run_command(argv, timeout=20):
    p=subprocess.run([str(v) for v in argv],stdin=subprocess.DEVNULL,
        capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=timeout,shell=False)
    return {'returncode':p.returncode,'stdout':p.stdout,'stderr':p.stderr}


def feature_checks(texts):
    expected={'dshow':'Demuxer dshow','ffv1':'Encoder ffv1','matroska':'Muxer matroska',
              'tee':'Muxer tee','fifo':'Muxer fifo'}
    flags={name: expected[name].lower() in texts.get(name,'').lower() for name in expected}
    flags['tee_use_fifo']='use_fifo' in texts.get('tee','')
    flags['tee_fifo_options']='fifo_options' in texts.get('tee','')
    flags['fifo_queue_size']='queue_size' in texts.get('fifo','')
    flags['fifo_drop_overflow']='drop_pkts_on_overflow' in texts.get('fifo','')
    return flags


def preflight(args, run):
    env={'platform':platform.platform(),'windows_version':platform.win32_ver(),
         'python_version':platform.python_version(),'python_architecture':platform.architecture()[0],
         'python_executable':sys.executable,'filesystem':filesystem(run),'imports':{},'tools':{},'checks':{}}
    errors=[]
    if os.name!='nt':errors.append('Windows 11 is required for hardware stages')
    elif platform.release()!='11':errors.append('This hardware package targets Windows 11')
    for name in ('numpy','cv2','vrecorder.le','vrecorder.le_cli','vrecorder.le_preview','vrecorder.le_process','vrecorder.le_spatial'):
        try:
            module=importlib.import_module(name)
            env['imports'][name]={'ok':True,'version':getattr(module,'__version__',None)}
            if name=='cv2':
                build=module.getBuildInformation();env['opencv_build']=build
                gui=next((s.strip() for s in build.splitlines() if s.strip().startswith('GUI:')),'GUI: unknown')
                env['checks']['highgui_build']=bool(gui!='GUI: unknown' and 'NONE' not in gui.upper())
                env['highgui']=gui
        except Exception as exc:env['imports'][name]={'ok':False,'error':str(exc)};errors.append('Import failed: '+name)
    texts={}
    for name,spec in (('ffmpeg',args.ffmpeg),('ffprobe',args.ffprobe)):
        exe=shutil.which(spec)
        if not exe:errors.append(name+' not found');continue
        try:
            version=run_command([exe,'-version'])
            if version['returncode']:raise RuntimeError('Version query failed')
            env['tools'][name]={'path':exe,'sha256':sha(exe),'version':version['stdout'].splitlines()[0],
                                'build_configuration':version['stdout']}
            if name=='ffmpeg':
                for feature,kind in (('dshow','demuxer'),('ffv1','encoder'),('matroska','muxer'),('tee','muxer'),('fifo','muxer')):
                    result=run_command([exe,'-hide_banner','-h',kind+'='+feature])
                    texts[feature]=result['stdout']+'\n'+result['stderr']
                    write_json(run/'logs'/('feature-'+feature+'.json'),result)
        except Exception as exc:errors.append(name+': '+str(exc))
    env['checks'].update(feature_checks(texts))
    if env['filesystem']!='NTFS':errors.append('NTFS test directory required')
    try:env['publication_probe']=publication_probe(run/'evidence')
    except Exception as exc:errors.append('Publication probe: '+str(exc))
    errors.extend('Required feature absent: '+k for k,v in env['checks'].items() if not v)
    # Execute the actual M3 graph synthetically before opening a real camera.
    if not errors:
        try:
            graph_probe(env,run)
            env['checks']['actual_m3_graph']=True
        except Exception as exc:errors.append('M3 tee/FIFO graph probe failed: '+str(exc));env['checks']['actual_m3_graph']=False
    env['errors']=errors
    return env


def graph_probe(env, run):
    from vrecorder.le import Recorder, Mode
    r=Recorder({},Mode(64,48,'NV12',10),run/'evidence'/'synthetic-preflight',
        ffmpeg=env['tools']['ffmpeg']['path'],ffprobe=env['tools']['ffprobe']['path'],
        source_args=['-re','-f','lavfi','-i','testsrc2=size=64x48:rate=10,format=nv12'],
        preview=True,preview_width=64,preview_fps=5,headless=True,
        roi_file=run/'evidence'/'no-roi.json')
    try:
        r.start('graph', '.3');pump(r,lambda:r.state not in ('STARTING','RECORDING'),30)
        if not r.result['integrity']['publication_performed']:raise RuntimeError('Graph did not publish')
    finally:r.close()



def pts_statistics(values, requested_fps):
    v=[Decimal(str(x)) for x in values]
    if not v or any(not x.is_finite() for x in v) or v[0]!=0:raise SmokeError('pts','Missing/nonfinite/nonzero origin PTS')
    gaps=[b-a for a,b in zip(v,v[1:])]
    if any(g<0 for g in gaps):raise SmokeError('pts','Decreasing PTS')
    period=Decimal(1000)*Decimal(Fraction(str(requested_fps)).denominator)/Decimal(Fraction(str(requested_fps)).numerator)
    return {'count':len(v),'first_ms':str(v[0]),'last_ms':str(v[-1]),
        'duplicate_pts':sum(g==0 for g in gaps),'min_interval_ms':str(min(gaps)) if gaps else None,
        'max_interval_ms':str(max(gaps)) if gaps else None,'median_interval_ms':str(statistics.median(gaps)) if gaps else None,
        'large_intervals':[{'after_packet':i,'interval_ms':str(g)} for i,g in enumerate(gaps) if g>period*2],
        'gap_alert_rule':'observed interval > 2 * requested period; not an exact drop count',
        'measured_fps':str(Decimal(len(v)-1)*1000/v[-1]) if len(v)>1 and v[-1]>0 else None,
        'requested_fps':str(requested_fps),'exact_missing_frames':None,'sensor_exposure_start':False}


def inspect_clip(video, ffprobe, expected_geometry, requested_fps):
    from vrecorder.le import probe_stream
    video=Path(video);stem=video.with_suffix('')
    paths={ext:stem.with_suffix('.'+ext) for ext in ('mkv','pts','json','log')}
    if any(not p.is_file() or not p.stat().st_size for p in paths.values()):raise SmokeError('publication','Mandatory artifact missing/empty')
    stream=probe_stream(video,ffprobe,timeout=60)
    if (stream['width'],stream['height'])!=tuple(expected_geometry):raise SmokeError('recording','Wrong output geometry')
    data=json.loads(paths['json'].read_text(encoding='utf-8'))
    if data.get('ffmpeg_returncode')!=0 or not data.get('integrity',{}).get('publication_performed'):raise SmokeError('publication','No verified successful publication')
    if data.get('integrity',{}).get('verification_coverage',{}).get('native_crc') is False and data.get('status')=='clean':raise SmokeError('integrity','Reduced CRC must not be CLEAN')
    result=run_command([ffprobe,'-v','error','-select_streams','v:0','-show_packets','-show_entries','packet=pts_time','-of','csv=p=0',video],60)
    if result['returncode'] or result['stderr'].strip():raise SmokeError('pts','Packet probe failed')
    raw=[Decimal(s.strip()) for s in result['stdout'].splitlines() if s.strip()]
    rows=paths['pts'].read_text(encoding='utf-8').splitlines()
    if not rows or rows[0]!='# timecode format v2':raise SmokeError('pts','Invalid sidecar header')
    side=[Decimal(s.strip()) for s in rows[1:] if s.strip()]
    # Match published six-decimal-ms values without synthesizing an FPS grid.
    expected=[Decimal(format((x-raw[0])*1000,'.6f')) for x in raw] if raw else []
    stats=pts_statistics(side,requested_fps)
    if side!=expected or len(side)!=int(stream['nb_read_packets']) or len(side)!=data.get('packet_count'):raise SmokeError('pts','Packet / sidecar / metadata mismatch')
    stats.update(container_time_base=stream['time_base'],geometry=[stream['width'],stream['height']],
        codec=stream['codec_name'],timestamp_provenance=data.get('timing'),
        source_diagnostics=data.get('source_diagnostics'),preview_diagnostics=data.get('preview'),
        integrity_status=data['integrity']['status'],integrity_warnings=data['integrity'].get('warnings'),
        artifacts={e:{'path':str(p),'sha256':sha(p),'bytes':p.stat().st_size} for e,p in paths.items()})
    return stats


def pump(recorder, predicate, timeout, observe=None):
    deadline=time.monotonic()+timeout
    while not predicate():
        recorder.poll()
        if observe:observe(recorder)
        if time.monotonic()>deadline:raise SmokeError('source_open','Application exceeded bounded smoke deadline')
        time.sleep(.05)


def confirm(question, read=input):
    while True:
        reply=read(question+' [yes/no]: ').strip().casefold()
        if reply in ('y','yes','kyllä','k','j'):return True
        if reply in ('n','no','ei','e'):return False
        print('Please answer yes/no.')


def choose_camera(cameras, instance=None, read=input):
    choices=[c for c in cameras if not instance or (c.get('instance_id') or '').casefold()==instance.casefold()]
    if not choices:raise SmokeError('device_discovery','No matching USB PnP camera')
    for i,c in enumerate(choices,1):print(f"{i}: {c.get('name')} {c.get('key')} interface={c.get('usb_interface')} instance={c.get('instance_id')}")
    if instance and len(choices)!=1:raise SmokeError('device_discovery','Ambiguous instance ID')
    if instance:return choices[0]
    # No friendly-name auto-selection, even when only one camera is present.
    while True:
        try:
            index=int(read('Valitse kamera (numero): '))-1
            if 0<=index<len(choices):return choices[index]
        except ValueError:pass
        print('Virheellinen valinta.')


def choose_mode(modes, args, read=input):
    from vrecorder.le import select_advertised_mode
    values=(args.width,args.height,args.fourcc,args.fps)
    choices=[(m['width'],m['height'],m['pixel_format'],f) for m in modes for f in m.get('fps',[]) if m['pixel_format'] in ('MJPG','H264','YUYV','UYVY','NV12')]
    choices.sort(key=lambda m:(m[0]*m[1],Fraction(str(m[3]))>30,Fraction(str(m[3])),m[2]))
    if not choices:raise SmokeError('device_discovery','No advertised LE-compatible modes')
    if any(v is not None for v in values):
        if any(v is None for v in values):raise SmokeError('environment','Specify width/height/fourcc/fps together')
        return select_advertised_mode(modes,*values)
    for i,(w,h,fmt,fps) in enumerate(choices,1):print(f'{i}: {w}x{h} {fmt} @ {fps}')
    while True:
        try:
            value=read('Valitse moodi (numero, Enter=1 pienin ilmoitettu): ')
            index=int(value or '1')-1
            if 0<=index<len(choices):return select_advertised_mode(modes,*choices[index])
        except ValueError:pass
        print('Virheellinen valinta.')


class Package:
    def __init__(self,args,run,environment):
        self.args,self.run,self.environment=args,run,environment
        self.results=[];self.pts={};self.owned=[];self.cleanups=[];self.camera={};self.mode=None;self.cleanup_failed=False;self.idle_log_count=0

    def track(self,r):
        for p in (r.process,r.preview.idle_process):
            if p and all(p is not old for old in self.owned):self.owned.append(p)

    def result(self,test,status,category,detail):
        if status not in STATES:raise ValueError('Invalid result status')
        row={'test':test,'name':TESTS.get(test,test),'status':status,'category':category,'detail':detail}
        self.results.append(row);print(f'{test} {status}: {detail}')
        write_json(self.run/'evidence'/f'result-{len(self.results):03d}.json',row)

    def recorder(self,preview,view='fov'):
        from vrecorder.le import Recorder
        return Recorder(self.camera,self.mode,self.run/'recordings',
            ffmpeg=self.environment['tools']['ffmpeg']['path'],ffprobe=self.environment['tools']['ffprobe']['path'],
            roi_file=self.args.roi or self.run/'evidence'/'absent-roi.json',recording_mode=view,
            preview=preview,preview_width=self.args.preview_width,preview_fps=self.args.preview_fps,
            config_cwd=self.run,inspection_timeout=45,controls={'verification':'unknown-not-applied-by-smoke-or-M3'})

    def save_idle_log(self,r):
        if r.preview.idle_temp:
            path=Path(r.preview.idle_temp.name)/'idle.log'
            if path.exists():
                self.idle_log_count+=1
                shutil.copyfile(path,self.run/'logs'/f'idle-snapshot-{self.idle_log_count:03d}.log')

    def close(self,r):
        self.save_idle_log(r)
        self.track(r)
        try:r.close()
        finally:
            self.track(r)
            self.cleanups.append({'process_pids':[p.pid for p in self.owned],
                                  'live_owned':[p.pid for p in self.owned if p.poll() is None]})
        if any(p.poll() is None for p in self.owned) or r.preview.gui is not None or r.preview.receiver_thread is not None:
            raise SmokeError('cleanup','Owned FFmpeg/preview worker remains alive; later stages blocked')

    def idle(self,r,label):
        r.open_preview();self.track(r)
        pump(r,lambda:bool(r.preview.receiver and r.preview.receiver.frames),20,self.track)
        answer=confirm(label+' — was the camera field-of-view image visible?')
        status=r.preview.status()
        if not answer or not status['gui_present'] or not status['displayed_frames'] or status['error']:raise SmokeError('preview','User/GUI did not confirm a working FOV window')
        return {'user_confirmed_fov':answer,'preview':status}

    def clip(self,r,stem,preview=False,close_window=False,duration=False):
        self.save_idle_log(r)
        geometry=r.spatial.summary()
        expected=(geometry['recorded_width'],geometry['recorded_height'])
        r.start(stem,str(self.args.duration) if duration else None);self.track(r)
        pump(r,lambda:r.state=='RECORDING' or r.state=='FAILED',r.startup_timeout+5,self.track)
        began=time.monotonic();closed_seen=False;frames_at_close=None;continued_after_close=False
        print('Recording: '+stem)
        if close_window:print('Close only the preview window during the first 5 seconds (X or q). Keep the console open.')
        while r.state in ('STARTING','RECORDING'):
            r.poll();self.track(r)
            if close_window and r.preview.outcome and r.preview.outcome.value==1:
                if not closed_seen:frames_at_close=r.frames
                closed_seen=True
                continued_after_close |= r.frames>frames_at_close
            if time.monotonic()-began>=self.args.duration:
                if duration:
                    pump(r,lambda:r.state not in ('STARTING','RECORDING'),25,self.track)
                else:r.stop();self.track(r)
                break
            time.sleep(.05)
        if not r.result or r.result.get('status')=='failed':raise SmokeError('recording','Recording did not complete')
        stats=inspect_clip(r.paths['mkv'],self.environment['tools']['ffprobe']['path'],
            expected,self.mode.fps)
        self.pts[stem]=stats
        write_json(self.run/'evidence'/(stem+'-inspection.json'),stats)
        if preview:
            answer=confirm('Was the full FOV visible during recording'+(' even though the recording used ROI' if r.result['spatial']['recording_mode']=='roi' else '')+'?')
            stats['user_confirmed_fov']=answer
            write_json(self.run/'evidence'/(stem+'-user.json'),{'user_confirmed_fov':answer})
            if not answer:raise SmokeError('preview','User did not confirm recording FOV preview')
            if r.result['preview']['effective_view']!='fov' or not r.result['preview']['recording_branch_available']:raise SmokeError('preview','No FOV recording-preview branch')
            if not r.result['preview'].get('displayed_frames'):raise SmokeError('preview','GUI rendered no frame')
        if close_window:
            if not closed_seen or not continued_after_close:raise SmokeError('preview','No confirmed recording progress after GUI-close; close earlier and repeat')
            stats['window_close_observed']=True
            stats['recording_progress_after_window_close']=True
        return {'clip':stem,'integrity':stats['integrity_status'],'warning_not_failure':True}

    def hardware(self):
        from camera_shared.backends.usb import camera_usb, camera_usb_windows as windows
        from vrecorder.le_spatial import RecordingSpatial
        ffmpeg=self.environment['tools']['ffmpeg']['path']
        cameras=camera_usb.discover_cameras()
        write_json(self.run/'evidence'/'pnp-discovery.json',cameras)
        camera=choose_camera(cameras,self.args.instance_id)
        device=windows._directshow_device(camera,ffmpeg)
        if not device or not device.get('alternative_name'):raise SmokeError('device_discovery','No exact alternative moniker; no friendly-name fallback')
        self.camera={**camera,'alternative_name':device['alternative_name'],'friendly_name':device.get('name')}
        listing=windows._run([ffmpeg,'-hide_banner','-f','dshow','-list_options','true','-i','video='+device['alternative_name']])
        if listing is None:raise SmokeError('device_discovery','Mode listing failed')
        (self.run/'logs'/'mode-listing.txt').write_text(listing.stdout+'\n'+listing.stderr,encoding='utf-8')
        modes=windows._parse_dshow_modes(listing.stdout+'\n'+listing.stderr)
        self.mode=choose_mode(modes,self.args)
        self.camera.update(advertised_modes=modes,selected_mode=self.mode.metadata(),
            duplicate_friendly_names=sum(c.get('name')==camera.get('name') for c in cameras),
            controls_actual=None,controls_verification='unknown-not-applied')
        write_json(self.run/'camera-discovery.json',self.camera)
        self.negative()
        for test in ('A','B','C','D','E','F','G'):
            if test in self.args.skip:self.result(test,'NOT RUN','operator','Skipped by user');continue
            if self.cleanup_failed or any(p.poll() is None for p in self.owned):self.result(test,'BLOCKED','cleanup','Prior cleanup unsafe');continue
            if test=='D':
                if not self.args.roi:self.result(test,'NOT RUN','resource','Supply --roi FILE to run exact ROI later');continue
                try:RecordingSpatial(self.mode.width,self.mode.height,roi_file=self.args.roi,recording_mode='roi')
                except Exception as exc:self.result(test,'NOT RUN','resource','Invalid optional ROI: '+str(exc));continue
            r=None
            try:
                if test=='F':detail=self.duration_cli()
                else:
                    r=self.recorder(test!='B','roi' if test=='D' else 'fov')
                    if test=='A':detail=self.idle(r,'Idle preview')
                    elif test=='E':
                        steps=[self.idle(r,'Before the first recording')]
                        steps.append(self.clip(r,'E1',preview=True));steps.append(self.idle(r,'Between recordings'))
                        steps.append(self.clip(r,'E2',preview=True));steps.append(self.idle(r,'After the second recording'))
                        detail={'handoffs':steps}
                    else:detail=self.clip(r,test,preview=test!='B',close_window=test=='G')
                self.result(test,'PASS','hardware',detail)
            except Exception as exc:self.result(test,'FAIL',getattr(exc,'category','application'),str(exc))
            finally:
                if r:
                    try:self.close(r)
                    except Exception as exc:
                        self.cleanup_failed=True
                        self.result(test+'-cleanup','FAIL','cleanup',str(exc))
        live=[p.pid for p in self.owned if p.poll() is None]
        self.result('H','FAIL' if live or self.cleanup_failed else 'PASS','cleanup',{'owned':[{'pid':p.pid,'returncode':p.poll()} for p in self.owned],'live':live})

    def duration_cli(self):
        # Isolated app configs: never copy/modify user's defaults or controls.
        from vrecorder import le_process
        from camera_shared.camera_common import create_config
        config=self.run/'evidence'/'duration-config';config.mkdir()
        write_json(config/'camera.json',create_config('usb',defaults={'exposure':{'auto':True},'white_balance':{'auto':True}}))
        write_json(config/'video.json',{'schema_version':'1.0','program':'vrecorder-usb.py','settings':{'preview':{'enabled':False}}})
        # Child WD/P/GP are all inside this fresh run, so experiment controls
        # and selectors cannot leak from the launching directory.
        argv=[sys.executable,str(USB_ROOT/'vrecorder_le.py'),'--config',str(config/'camera.json'),'--video-config',str(config/'video.json'),
              '--instance-id',self.camera['instance_id'],'--width',str(self.mode.width),'--height',str(self.mode.height),
              '--fourcc',self.mode.pixel_format,'--fps',str(self.mode.fps),'--output',str(self.run/'recordings'/'F'),
              '--recording-mode','fov','--roi',str(self.run/'evidence'/'absent-roi.json'),
              '--preview','off','--headless','--duration',str(self.args.duration),'--auto-record',
              '--ffmpeg',self.environment['tools']['ffmpeg']['path'],'--ffprobe',self.environment['tools']['ffprobe']['path']]
        with (self.run/'logs'/'F-cli.txt').open('xb') as log:
            # Job contains this app and its descendants; EOF is immediate.
            previous=Path.cwd()
            try:
                os.chdir(config)
                child,job=le_process.spawn(argv)
            finally:os.chdir(previous)
            child.stdin.close();self.owned.append(child)
            import threading
            def drain(pipe):
                while block:=pipe.read(4096):log.write(block)
            readers=[threading.Thread(target=drain,args=(pipe,),daemon=True) for pipe in (child.stdout,child.stderr)]
            for reader in readers:reader.start()
            try:child.wait(timeout=self.args.duration+150)
            except subprocess.TimeoutExpired:
                child.terminate()
                try:child.wait(timeout=5)
                except subprocess.TimeoutExpired:child.kill();child.wait(timeout=5)
                raise SmokeError('recording','Duration child exceeded bounded wait')
            finally:
                if job:job.close()
                for reader in readers:reader.join(5)
                if any(reader.is_alive() for reader in readers):raise SmokeError('cleanup','CLI readers did not finish')
            if child.returncode:raise SmokeError('recording','Duration/EOF CLI failed; see F-cli log')
        clips=list((self.run/'recordings'/'F').glob('*.mkv'))
        if len(clips)!=1:raise SmokeError('publication','Duration CLI did not publish one clip')
        stats=inspect_clip(clips[0],self.environment['tools']['ffprobe']['path'],(self.mode.width,self.mode.height),self.mode.fps)
        if Decimal(stats['last_ms'])<Decimal(self.args.duration)*800:raise SmokeError('recording','Duration recording ended substantially early')
        self.pts['F']=stats
        return {'stdin_eof':True,'returncode':child.returncode,'inspection':stats}

    def negative(self):
        if 'I' in self.args.skip:self.result('I','NOT RUN','operator','Skipped');return
        from vrecorder.le_spatial import RecordingSpatial
        from vrecorder import le_cli
        from unittest.mock import patch
        invalid=self.run/'evidence'/'invalid-roi.json';write_json(invalid,{'invalid':True})
        try:RecordingSpatial(self.mode.width,self.mode.height,roi_file=invalid,recording_mode='roi')
        except ValueError:pass
        else:raise SmokeError('validation','Invalid ROI accepted')
        # Actual admission function, fake discovery boundary: must reject before Recorder.
        args=le_cli.arguments(['--exposure','1','--width',str(self.mode.width),'--height',str(self.mode.height),'--fourcc',self.mode.pixel_format,'--fps',str(self.mode.fps)])
        mode_list=[{'width':self.mode.width,'height':self.mode.height,'pixel_format':self.mode.pixel_format,'fps':[float(self.mode.fps)]}]
        settings={'resolution':{'width':self.mode.width,'height':self.mode.height},'stream':{'fourcc':self.mode.pixel_format,'fps':float(self.mode.fps)},'exposure':{'auto':False,'exposure_ms':min(1.,500/float(self.mode.fps))}}
        with patch.object(le_cli.os,'name','nt'),patch.object(le_cli,'camera_tree',return_value=({'selector':{}},[],{})),patch.object(le_cli.video_config,'load',return_value=({},[],{})),patch.object(le_cli.camera_usb,'discover_cameras',return_value=[self.camera]),patch.object(le_cli.windows,'_directshow_device',return_value={'alternative_name':self.camera['alternative_name']}),patch.object(le_cli.windows,'_run',return_value=type('Listing',(),{'stdout':'','stderr':''})()),patch.object(le_cli.windows,'_parse_dshow_modes',return_value=mode_list),patch.object(le_cli,'load_settings',return_value=(settings,{})),patch.object(le_cli,'Recorder') as ctor:
            try:le_cli.prepare(args)
            except ValueError as exc:
                if 'Manual control application' not in str(exc):raise
            else:raise SmokeError('validation','Unsupported manual control accepted')
            if ctor.called:raise SmokeError('validation','Invalid request constructed a Recorder')
        self.result('I','PASS','validation',{'invalid_roi_rejected':True,'manual_control_rejected':True,'camera_opened':False,'test_scope':'actual admission with mocked discovery; no artifact publication'})


def public_environment(env):
    return {k:env.get(k) for k in ('python_version','python_architecture','filesystem','highgui','checks')} | {
        'imports':{k:{'ok':v.get('ok'),'version':v.get('version')} for k,v in env.get('imports',{}).items()},
        'tools':{k:{'sha256':v.get('sha256'),'version':v.get('version','').split(' Copyright')[0],
                    'build_flags':[part.split('=')[0]+('=[redacted]' if '=' in part else '') for part in v.get('build_configuration','').split() if part.startswith('--')]}
                 for k,v in env.get('tools',{}).items()},'error_count':len(env.get('errors',[]))}


def public_pts(pts):
    return {name:{k:v for k,v in stats.items() if k in ('count','first_ms','last_ms','duplicate_pts','min_interval_ms','max_interval_ms','median_interval_ms','large_intervals','gap_alert_rule','measured_fps','requested_fps','exact_missing_frames','sensor_exposure_start','container_time_base','geometry','codec','integrity_status','user_confirmed_fov','window_close_observed','recording_progress_after_window_close')} | {
        'artifacts':{e:{'sha256':v['sha256'],'bytes':v['bytes']} for e,v in stats.get('artifacts',{}).items()},
        'recording_diagnostic_counts':{k:(stats.get('source_diagnostics') or {}).get(k) for k in ('drop_messages','error_messages')},
        'preview_diagnostic_counts':{k:(stats.get('preview_diagnostics') or {}).get(k) for k in ('displayed_frames','overwritten','publish_dropped')},
        'timestamp_source':(stats.get('timestamp_provenance') or {}).get('source'),
        'integrity_warning_count':len(stats.get('integrity_warnings') or [])} for name,stats in pts.items()}


def zip_report(run, summary, env, camera, results, pts, include_videos=False):
    # Allowlist, not best-effort regex: unknown free text, source config documents,
    # exact IDs, paths and raw log messages cannot enter the default archive.
    public={'summary.json':{'hardware_status':summary['hardware_status'],'counts':summary['counts'],'privacy':'technical allowlist; raw logs transformed; no media by default'},
        'environment.json':public_environment(env),
        'camera.json':{k:camera.get(k) for k in ('key','usb_interface','selected_mode','duplicate_friendly_names','controls_actual','controls_verification')},
        'tests.json':[{'test':t['test'],'name':TESTS.get(t['test'],'Cleanup'),'status':t['status'],'category':t['category'],
                       'detail':'[redacted; full evidence retained locally]'} for t in results],
        'pts_analysis.json':public_pts(pts)}
    target=run.with_suffix('.zip')
    with zipfile.ZipFile(target,'x',compression=zipfile.ZIP_DEFLATED) as z:
        for name,data in public.items():z.writestr(name,json.dumps(data,indent=2,ensure_ascii=False))
        z.writestr('summary.md',markdown(summary,public['tests.json']))
        for file in run.rglob('*'):
            if not file.is_file():continue
            rel=file.relative_to(run)
            if file.suffix.lower() in ('.log','.txt') and ('logs' in rel.parts or 'recordings' in rel.parts):
                text=file.read_text(encoding='utf-8',errors='replace')
                diagnostic={'sha256':sha(file),'lines':len(text.splitlines()),'redaction':'raw text excluded',
                    'categories':{word:sum(word in s.lower() for s in text.splitlines()) for word in ('error','warning','corrupt','drop','fifo','tee','ffv1','dshow')}}
                z.writestr('logs/'+str(rel).replace('\\','/').replace('/','_')+'.json',json.dumps(diagnostic))
            if include_videos and file.suffix.lower()=='.mkv':z.write(file,'media/'+str(rel).replace('\\','/'))
    return target


def markdown(summary,results):
    lines=['# Windows LE Hardware Smoke','',f"Hardware: {summary['hardware_status']}",'', '| Test | Result | Category |','|---|---|---|']
    lines += [f"| {r['test']} | {r['status']} | {r['category']} |" for r in results]
    lines += ['','Integrity warnings are completed publications, not automatic FAIL.','PTS is packet/container timing; exact sensor losses remain unknown.','Full local logs may contain identifying paths/monikers. Default ZIP contains only technical allowlists and log counts/hashes.']
    return '\n'.join(lines)+'\n'


def finish(package):
    results=package.results
    required=list(TESTS)
    passed={r['test'] for r in results if r['status']=='PASS'}
    failures=any(r['status'] in ('FAIL','BLOCKED') for r in results)
    status='FAIL' if any(r['status']=='FAIL' for r in results) else 'BLOCKED' if failures else 'PASS' if all(k in passed for k in required) else 'NOT RUN'
    summary={'hardware_status':status,'counts':{s:sum(r['status']==s for r in results) for s in STATES},
             'run_directory':str(package.run),'created_utc':datetime.now(timezone.utc).isoformat(),
             'privacy':'Full report local; default ZIP redacted; videos retained locally'}
    for name,data in (('summary',summary),('environment',package.environment),('tests',results),('pts_analysis',package.pts)):
        write_json(package.run/(name+'.json'),data)
    if not (package.run/'camera-discovery.json').exists():write_json(package.run/'camera-discovery.json',package.camera)
    (package.run/'summary.md').write_text(markdown(summary,results),encoding='utf-8')
    archive=zip_report(package.run,summary,package.environment,package.camera,results,package.pts,package.args.include_videos)
    print('Raportti: '+str(package.run));print('Redaktoitu ZIP: '+str(archive))
    return 0 if status=='PASS' else 1 if status=='FAIL' else 2


def main(argv=None):
    args=arguments(argv);run=new_run(args.output_dir)
    # Keep library temporary files and spawned duration app temp files in this run.
    tempfile.tempdir=str(run/'evidence')
    os.environ['TMP']=os.environ['TEMP']=str(run/'evidence')
    package=Package(args,run,{})
    try:
        package.environment=preflight(args,run)
        if package.environment['errors'] or args.preflight_only:
            why='; '.join(package.environment['errors']) or 'Preflight-only; camera tests not requested'
            for k in TESTS:package.result(k,'BLOCKED' if package.environment['errors'] else 'NOT RUN','environment',why)
        else:package.hardware()
    except (Exception,KeyboardInterrupt) as exc:
        package.result('execution','FAIL' if isinstance(exc,KeyboardInterrupt) else 'BLOCKED',getattr(exc,'category','environment'),str(exc) or 'User interrupt')
        for k in TESTS:
            if not any(r['test']==k for r in package.results):package.result(k,'BLOCKED','prior_failure','Earlier critical step did not complete')
    finally:
        # Only Popen objects actually created by this run; never global taskkill.
        for child in package.owned:
            if child.poll() is None:
                try:
                    child.terminate()
                    try:child.wait(timeout=5)
                    except subprocess.TimeoutExpired:child.kill();child.wait(timeout=5)
                except Exception as exc:package.result('cleanup','FAIL','cleanup',str(exc))
    return finish(package)


if __name__=='__main__':
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())
