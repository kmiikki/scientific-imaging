#!/usr/bin/env python3
"""Bounded Linux LE smoke, reusing LE and platform-neutral Windows smoke checks."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import uuid

USB_ROOT = Path(__file__).resolve().parents[1]
if str(USB_ROOT) not in sys.path:
    sys.path.insert(0, str(USB_ROOT))
from tools import windows_le_smoke as common


def arguments(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output-dir', type=Path, default=Path.cwd()/'linux-le-tests')
    p.add_argument('--device'); p.add_argument('--camera-key'); p.add_argument('--serial')
    p.add_argument('--width', type=int); p.add_argument('--height', type=int)
    p.add_argument('--fourcc', choices=('MJPG', 'H264', 'YUYV', 'UYVY', 'NV12'))
    p.add_argument('--fps', type=float)
    p.add_argument('--duration', type=int, choices=range(2,31), default=10)
    p.add_argument('--roi', type=Path)
    p.add_argument('--exposure', help='Manual ms, otherwise request shared automatic exposure')
    p.add_argument('--preview-width', type=int, default=640)
    p.add_argument('--preview-fps', type=float, default=10)
    p.add_argument('--headless', action='store_true', help='Transport checks only; GUI stages NOT RUN')
    p.add_argument('--preflight-only', action='store_true')
    p.add_argument('--skip', nargs='*', choices=list(common.TESTS), default=[])
    p.add_argument('--ffmpeg', default='ffmpeg'); p.add_argument('--ffprobe', default='ffprobe')
    return p.parse_args(argv)


def ownership(device):
    """Never terminate a foreign owner. Unknown ownership blocks hardware smoke."""
    if not shutil.which('fuser'):
        raise common.SmokeError('ownership', 'Install psmisc/fuser to check camera ownership')
    result = common.run_command(['fuser', device])
    if result['returncode'] == 0:
        raise common.SmokeError('ownership', 'Camera is in use; no owner recovery attempted')
    if result['returncode'] != 1 or result['stderr'].strip():
        raise common.SmokeError('ownership', 'Camera ownership check unavailable: '+result['stderr'])
    return {'device_unowned': True, 'scope': 'fuser visibility for current user; no intrusive recovery'}


def hardware_access(sysfs=Path('/sys/class/video4linux'), dev=Path('/dev')):
    nodes = sorted(sysfs.glob('video*')) if sysfs.exists() else []
    visible = sorted(dev.glob('video*'))
    blocked = bool(nodes) and not visible
    return {'hostname': platform.node(), 'sysfs_nodes': [p.name for p in nodes],
            'visible_device_nodes': [str(p) for p in visible],
            'status': 'HARDWARE ACCESS BLOCKED' if blocked else 'UNVERIFIED',
            'reason': 'Host sysfs exposes camera nodes but execution /dev hides them' if blocked else
                      'Device discovery/access still requires verification; no claim of physical absence'}


def preflight(args, run):
    env = {'platform': platform.platform(), 'architecture': platform.machine(),
           'python': platform.python_version(), 'tools': {}, 'errors': []}
    if not sys.platform.startswith('linux'):
        env['errors'].append('Linux V4L2 required')
    for name in ('ffmpeg', 'ffprobe', 'v4l2-ctl', 'udevadm', 'fuser'):
        executable = shutil.which(getattr(args, name, name))
        env['tools'][name] = {'path': executable}
        if not executable:
            env['errors'].append(name+' unavailable')
        elif name in ('ffmpeg', 'ffprobe'):
            result = common.run_command([executable, '-version'])
            env['tools'][name].update(version=result['stdout'].splitlines()[0], sha256=common.sha(executable))
    if not env['errors']:
        for feature, kind in (('v4l2', 'demuxer'), ('ffv1', 'encoder'), ('matroska', 'muxer'), ('tee', 'muxer'), ('fifo', 'muxer')):
            result = common.run_command([env['tools']['ffmpeg']['path'], '-hide_banner', '-h', kind+'='+feature])
            common.write_json(run/'logs'/('feature-'+feature+'.json'), result)
            if 'Unknown format' in result['stdout']+result['stderr'] or 'not recognized' in result['stdout']+result['stderr']:
                env['errors'].append('Missing FFmpeg feature: '+feature)
        common.publication_probe(run/'evidence')
        common.graph_probe(env, run)
    return env


class Package(common.Package):
    def recorder(self, preview, view='fov'):
        from vrecorder.le import Recorder
        from vrecorder.le_linux import LinuxControls
        return Recorder(self.camera, self.mode, self.run/'recordings', backend='v4l2',
                        control_adapter=LinuxControls(self.camera, self.settings, self.mode),
                        ffmpeg=self.environment['tools']['ffmpeg']['path'], ffprobe=self.environment['tools']['ffprobe']['path'],
                        roi_file=self.args.roi or self.run/'evidence'/'absent-roi.json', recording_mode=view,
                        preview=preview, preview_width=self.args.preview_width, preview_fps=self.args.preview_fps,
                        headless=self.args.headless, config_cwd=self.run)

    def clip(self, r, stem, preview=False, **kw):
        detail = super().clip(r, stem, preview=preview and not self.args.headless, **kw)
        if preview and not (r.result['preview'].get('receiver') or {}).get('frames', 0):
            raise common.SmokeError('preview', 'Preview transport received no frames')
        self.pts[stem].update(recording_pass=True, fps_target_met=None,
                             fps_assessment='Requested/negotiated/measured reported separately; no arbitrary tolerance',
                             negotiated_fps=r.result['verified_source_mode']['fps'],
                             preview_scope='transport-only' if self.args.headless else 'GUI-confirmed' if preview else 'disabled')
        return detail

    def duration_cli(self):
        from camera_shared.camera_common import create_config
        config = self.run/'evidence'/'duration-config'; config.mkdir()
        common.write_json(config/'camera.json', create_config('usb', defaults=self.settings))
        common.write_json(config/'video.json', {'schema_version':'1.0','program':'vrecorder-usb.py',
                                               'settings':{'preview':{'enabled':False}}})
        argv = [sys.executable, str(USB_ROOT/'vrecorder_le.py'), '--device', self.camera['device'],
                '--config', str(config/'camera.json'), '--video-config', str(config/'video.json'),
                '--width', str(self.mode.width), '--height', str(self.mode.height), '--fourcc', self.mode.pixel_format,
                '--fps', str(float(self.mode.fps)), '--duration', str(self.args.duration), '--auto-record',
                '--preview', 'off', '--headless', '--recording-mode', 'fov',
                '--roi', str(config/'absent-roi.json'), '--output', str(self.run/'recordings'/'F'),
                '--ffmpeg', self.environment['tools']['ffmpeg']['path'], '--ffprobe', self.environment['tools']['ffprobe']['path']]
        with (self.run/'logs'/'F-cli.txt').open('xb') as log:
            child = subprocess.Popen(argv, cwd=config, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            self.owned.append(child)
            try:
                child.wait(timeout=self.args.duration+180)
            except subprocess.TimeoutExpired:
                child.terminate()  # CLI SIGTERM requests graceful finalization
                try: child.wait(timeout=45)
                except subprocess.TimeoutExpired:
                    child.kill(); child.wait(timeout=5); self.cleanup_failed=True
                raise common.SmokeError('cleanup', 'CLI exceeded bounded wait; inspect local evidence')
            finally:
                if child.poll() is None:
                    child.terminate()
                    try: child.wait(timeout=45)
                    except subprocess.TimeoutExpired:
                        child.kill(); child.wait(timeout=5); self.cleanup_failed=True
        if child.returncode:
            raise common.SmokeError('recording', 'CLI failed; see F-cli.txt')
        clips = list((self.run/'recordings'/'F').glob('*.mkv'))
        if len(clips) != 1:
            raise common.SmokeError('publication', 'Expected exactly one CLI clip')
        self.pts['F'] = common.inspect_clip(clips[0], self.environment['tools']['ffprobe']['path'],
                                           (self.mode.width,self.mode.height), self.mode.fps)
        self.pts['F'].update(recording_pass=True, fps_target_met=None)
        return {'stdin_eof':True, 'exit_code':child.returncode}

    def hardware(self):
        from vrecorder import le_cli, le_linux, le
        access = hardware_access()
        self.environment['hardware_access'] = access
        if access['status'] == 'HARDWARE ACCESS BLOCKED':
            for stage in common.TESTS:
                self.result(stage, 'BLOCKED', 'hardware_access', access)
            return
        cameras = le_linux.usb.discover_cameras()
        if not cameras:
            for stage in common.TESTS:
                self.result(stage, 'NOT RUN', 'hardware', 'No accessible USB capture device discovered; physical connection not established by this result')
            return
        self.camera, modes = le_linux.discover({k:v for k,v in {'device':self.args.device,
            'key':self.args.camera_key,'serial':self.args.serial}.items() if v}, interactive=False)
        self.settings = {'resolution':{'width':self.args.width,'height':self.args.height},
                         'stream':{'fourcc':self.args.fourcc,'fps':self.args.fps},
                         'exposure':{'auto':self.args.exposure is None}, 'white_balance':{'auto':True}}
        if self.args.exposure is not None:
            self.settings['exposure']['exposure_ms'] = float(self.args.exposure)
        self.mode = le.select_advertised_mode(modes, *le_cli.choose_mode(modes,self.settings))
        common.write_json(self.run/'camera-discovery.json', {'camera':self.camera, 'modes':modes})
        before = ownership(self.camera['device'])
        for stage in common.TESTS:
            if stage == 'H': continue
            if stage in self.args.skip or (self.args.headless and stage in ('A','G')) or (stage=='D' and not self.args.roi):
                self.result(stage,'NOT RUN','operator','Skipped / headless GUI / ROI resource absent'); continue
            if self.cleanup_failed:
                self.result(stage,'BLOCKED','cleanup','Prior cleanup unsafe'); continue
            r = None
            try:
                if stage == 'I':
                    try: le.select_advertised_mode(modes,1,1,'MJPG',self.mode.fps)
                    except ValueError: pass
                    else: raise common.SmokeError('validation','Invalid mode accepted')
                    detail = {'invalid_mode_rejected':True,'source_opened':False}
                elif stage == 'F': detail = self.duration_cli()
                else:
                    r = self.recorder(stage!='B','roi' if stage=='D' else 'fov')
                    if stage == 'A': detail = self.idle(r,'Idle FOV')
                    elif stage == 'E':
                        detail = {'clips':[self.clip(r,'E1',preview=True),self.clip(r,'E2',preview=True)]}
                    else: detail = self.clip(r,stage,preview=stage!='B',close_window=stage=='G')
                self.result(stage,'PASS','hardware',detail)
            except Exception as exc:
                self.result(stage,'FAIL',getattr(exc,'category','application'),str(exc))
            finally:
                if r:
                    try: self.close(r)
                    except Exception as exc:
                        self.cleanup_failed=True; self.result(stage+'-cleanup','FAIL','cleanup',str(exc))
        live = [p.pid for p in self.owned if p.poll() is None]
        after = ownership(self.camera['device'])
        self.result('H','FAIL' if live or self.cleanup_failed else 'PASS','cleanup',
                    {'before':before,'after':after,'owned':[{'pid':p.pid,'returncode':p.poll()} for p in self.owned],'live':live})


def finish(package):
    for stage in common.TESTS:
        if not any(r['test']==stage for r in package.results):
            package.result(stage,'NOT RUN','not-executed','Hardware not executed')
    statuses = [r['status'] for r in package.results]
    state = 'FAIL' if 'FAIL' in statuses else 'BLOCKED' if 'BLOCKED' in statuses else 'NOT RUN' if 'NOT RUN' in statuses else 'PASS'
    data = {'hardware_status':state, 'stages':package.results, 'pts':package.pts,
            'environment':package.environment, 'created_utc':datetime.now(timezone.utc).isoformat(),
            'privacy':'Local evidence may contain device identity and paths; do not publish raw reports',
            'fps_target_met':None,'fps_policy':'No numeric tolerance; inspect requested/negotiated/measured rates'}
    common.write_json(package.run/'summary.json', data)
    lines=['# Linux LE smoke','','| Stage | Result |','|---|---|']
    lines += [f"| {r['test']} | {r['status']} |" for r in package.results]
    lines += ['','Hardware: '+state,'','Recording success does not establish requested FPS. See summary.json, evidence and logs.']
    (package.run/'summary.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    print('Report: '+str(package.run))
    return 0 if state=='PASS' else 1 if state=='FAIL' else 2


def main(argv=None):
    args=arguments(argv)
    run=args.output_dir.resolve()/('linux-le-smoke-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8])
    for name in ('logs','evidence','recordings'): (run/name).mkdir(parents=True,exist_ok=True)
    package=Package(args,run,{})
    try:
        package.environment=preflight(args,run)
        if package.environment['errors']:
            for stage in common.TESTS: package.result(stage,'BLOCKED','environment',package.environment['errors'])
        elif not args.preflight_only: package.hardware()
    except (Exception,KeyboardInterrupt) as exc:
        package.result('execution','BLOCKED',getattr(exc,'category','environment'),str(exc) or 'Interrupted')
    return finish(package)


if __name__=='__main__':
    raise SystemExit(main())
