"""Application-only front end to the existing rpi-images payload installer.

No package manager, Git, shell-profile edits or application wrappers. Each
command is a symlink to a versioned original script with a fixed shebang.
"""
import argparse
import ast
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
spec = importlib.util.spec_from_file_location('payload', HERE/'sci_payload.py')
payload = importlib.util.module_from_spec(spec)
spec.loader.exec_module(payload)
MANAGER = 'scientific-imaging-apps-v1'


def catalog():
    result = {}
    for f in sorted((ROOT/'apps').rglob('*.py')):
        parts = f.relative_to(ROOT).parts
        if len(parts) > 5 or any(n in parts for n in ('tests','tools','source','vrecorder','camera_shared','capture_common','rpi_still','rpi_preview','rpi_vrecorder_le','rpi_vrecorder_full','rpi_timelapse','tlcam')):
            continue
        if f.name.startswith(('test_', 'test-')) or 'windows' in f.name or f.name.startswith('probe-'):
            continue
        try:
            tree = ast.parse(f.read_text(encoding='utf-8-sig'))
        except (SyntaxError, UnicodeError):
            continue
        if not any(isinstance(n,ast.If) and '__name__' in ast.unparse(n.test) for n in tree.body):
            continue
        name = 'cam-imgcheck' if f.parent.name == 'cam-imgcheck' else f.name
        result[name] = dict(path=str(f.relative_to(ROOT)), rpi='rpi' in parts or '-rpi' in f.name)
    result['cam-preview'] = dict(path='platform/raspberry-pi/cam-preview/rpicam-apps', rpi=True, native=True)
    return result


def system():
    info = dict(line.split('=',1) for line in Path('/etc/os-release').read_text().splitlines() if '=' in line)
    info = {k:v.strip('"') for k,v in info.items()}
    if info.get('ID') == 'ubuntu':
        return 'ubuntu'
    if info.get('VERSION_CODENAME') == 'trixie' and Path('/proc/device-tree/model').exists() and b'Raspberry Pi' in Path('/proc/device-tree/model').read_bytes():
        return 'rpi'
    raise ValueError('supported hosts are Ubuntu and Raspberry Pi OS Trixie')


def science_root(explicit):
    if explicit:
        return explicit
    if os.environ.get('MAMBA_ROOT_PREFIX'):
        return Path(os.environ['MAMBA_ROOT_PREFIX'])
    index = Path.home()/'.local/state/scientific-python/installations.json'
    roots = json.loads(index.read_text()) if index.is_file() and not index.is_symlink() else []
    if len(roots) == 1:
        return Path(roots[0])
    raise ValueError('select --science-root from the existing Science installer settings; no default root is invented')


def trust(path):
    policy_path = HERE.parent/'tools/set-python-shebang.py'
    s = importlib.util.spec_from_file_location('trust_policy', policy_path)
    policy = importlib.util.module_from_spec(s);s.loader.exec_module(policy)
    try:
        with policy.directory(path, True):
            pass
    except policy.Problem as exc:
        raise ValueError(str(exc)) from exc


def statefile(target, name):
    return target/'lib/.sci-apps-v1'/ (name+'.json')


def owned(target, name):
    path = statefile(target,name)
    if not path.exists() and not path.is_symlink():
        return None
    trust(path.parent)
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o022 or path.stat().st_uid not in (0,os.geteuid()):
        raise ValueError('untrusted application ownership record')
    d = json.loads(path.read_text())
    if d.get('manager') != MANAGER or d.get('target') != str(target) or d['profile']['name'] != name:
        raise ValueError('application belongs to another installation')
    # Validate the stored release with the same strict profile parser.
    return d['profile']


def save(target, profile):
    directory = statefile(target,profile['name']).parent
    directory.mkdir(mode=0o755,exist_ok=True)
    trust(directory)
    with tempfile.NamedTemporaryFile(mode='w',dir=directory,delete=False) as f:
        tmp = Path(f.name)
        json.dump(dict(manager=MANAGER,target=str(target),profile=profile),f)
        f.flush();os.fsync(f.fileno())
    try:
        tmp.chmod(0o644)
        os.replace(tmp,statefile(target,profile['name']))
    finally:
        tmp.unlink(missing_ok=True)


def usb_build_environment(exe):
    """Use the selected Science SDK with the existing native/build.sh recipe."""
    prefix=Path(exe).parent.parent
    env=dict(os.environ)
    env['PATH']=str(prefix/'bin')+os.pathsep+env.get('PATH',os.defpath)
    # A sudo invocation must not accidentally choose the system or another SDK.
    env['PKG_CONFIG_LIBDIR']=str(prefix/'lib/pkgconfig')+os.pathsep+str(prefix/'share/pkgconfig')
    env.pop('PKG_CONFIG_PATH',None)
    env.pop('PKG_CONFIG_SYSROOT_DIR',None)
    for name in ('cc','pkg-config','ffmpeg','ffprobe'):
        if not shutil.which(name,path=env['PATH']):raise ValueError('USB Full build/runtime tool missing: '+name)
    for name in ('libavformat','libavcodec','libavutil'):
        result=subprocess.run(['pkg-config','--variable=libdir',name],env=env,capture_output=True,text=True)
        if result.returncode or not result.stdout.strip() or Path(result.stdout.strip()).resolve()!=(prefix/'lib').resolve():
            raise ValueError('USB Full requires '+name+' development files in the selected Science environment; no packages will be installed')
    return env


def usb_helpers(src, exe, work):
    directory=src/'apps/capture/usb/vrecorder/native'
    directory.mkdir(parents=True,exist_ok=True)
    for name in ('build.sh','packet_bridge.c','ffv1_crc.c'):
        original=ROOT/'apps/capture/usb/vrecorder/native'/name
        if original.is_symlink():raise ValueError('native source symlink refused')
        shutil.copyfile(original,directory/name)
    env=usb_build_environment(exe)
    result=subprocess.run(['sh',str(directory/'build.sh')],env=env,capture_output=True,text=True,timeout=180)
    if result.returncode:raise ValueError('USB Full native/build.sh failed:\n'+(result.stdout+result.stderr)[-16000:])
    names=[]
    for name in ('packet_bridge','ffv1_crc'):
        f=directory/name
        if not f.is_file() or f.read_bytes()[:4]!=b'\x7fELF':raise ValueError('native build did not produce ELF: '+name)
        names.append(str(f.relative_to(src)))
    payload.native_probe(dict(environment='science',interpreter=exe,native_executables=names),src)
    return names


def build(name, entry, platform, root, work):
    if entry['rpi'] and platform != 'rpi':
        raise ValueError(name+' requires Raspberry Pi; Ubuntu has no /opt/rpi assumption')
    if name == 'cam-imgcheck':
        return json.loads((HERE.parent/'config/cam-imgcheck.json').read_text()), ROOT
    if name == 'vrecorder-usb.py' and platform!='ubuntu':
        raise ValueError('USB Full native packaging is supported on Ubuntu; RPi USB hardware remains unqualified')
    env = 'rpi' if entry['rpi'] else 'lab314' if platform == 'rpi' else 'science'
    exe = '/opt/rpi/bin/python3' if env == 'rpi' else '/opt/lab314/bin/python3' if env == 'lab314' else str(root/'envs/science/bin/python3')
    if env == 'science':
        os.environ['SCIENCE_APP_PYTHON'] = exe
    src = work/'payload'
    # Preserve the original import layout, including dynamically loaded helpers.
    for base in ('apps','shared'):
        for f in (ROOT/base).rglob('*'):
            if not f.is_file() or f.suffix.lower() not in ('.py','.json','.csv','.txt','.png','.xml','.ini') or '__pycache__' in f.parts:
                continue
            if f.is_symlink():
                raise ValueError('source symlink refused: '+str(f))
            rel=f.relative_to(ROOT);dst=src/rel;dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(f,dst)
    path = src/entry['path']
    data = path.read_bytes()
    if not data.startswith(b'#!') or b'python' not in data.partition(b'\n')[0]:
        raise ValueError('entry lacks an existing Python shebang: '+str(path))
    # Installed shebang is explicitly managed; original checkout is untouched.
    path.write_bytes(b'#!/usr/bin/env python3\n'+data.partition(b'\n')[2])
    native=usb_helpers(src,exe,work) if name=='vrecorder-usb.py' else []
    files={str(f.relative_to(src)):hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(src.rglob('*')) if f.is_file()}
    version='1.0.'+hashlib.sha256(json.dumps([files,exe],sort_keys=True).encode()).hexdigest()[:12]
    deps=['numpy','cv2'] + (['picamera2','libcamera'] if entry['rpi'] else [])
    if name == 'vrecorder-full-rpi.py':
        deps.append('av')
    p=dict(name=name,version=version,source='payload',category='bin-rpi' if entry['rpi'] else 'bin',
           entry=entry['path'],environment=env,interpreter=exe,dependencies=deps,
           import_root='apps/capture/usb',verify_imports=[],version_output=None,files=files)
    if native:p['native_executables']=native
    return p,work


def engine(profile, source, target, action, work):
    specfile=work/'profile.json';specfile.write_text(json.dumps(profile))
    args=['bash',str(HERE/'install_sci_apps.sh'),'--profile',str(specfile),'--source',str(source),'--target',str(target)]
    if action=='verify':args+=['--verify']
    elif action=='remove':args+=['--remove','--approve',profile['name']]
    elif action=='plan':args+=['--plan']
    else:args+=['--approve',profile['name']]
    env=dict(os.environ)
    if profile['environment']=='science':env['SCIENCE_APP_PYTHON']=profile['interpreter']
    subprocess.run(args,check=True,env=env)


def main():
    os.umask(0o022)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['install','diagnose','update','remove','list'])
    p.add_argument('--app',action='append',default=[])
    p.add_argument('--target',type=Path,default=Path('/opt/sci'))
    p.add_argument('--science-root',type=Path)
    p.add_argument('--plan',action='store_true')
    a=p.parse_args();entries=catalog()
    if a.action=='list':
        for name,d in entries.items():print(name, 'RPi native (optional)' if d.get('native') else 'Ubuntu science + native helpers' if name=='vrecorder-usb.py' else 'RPi /opt/rpi' if d['rpi'] else 'RPi lab314 / Ubuntu science',d['path'])
        return
    if not a.app or any(n not in entries for n in a.app) or len(set(a.app))!=len(a.app):
        p.error('select known applications with --app NAME (see list)')
    platform=system()
    if a.target != a.target.resolve() or not a.target.is_absolute() or a.target==Path('/'):
        raise ValueError('canonical absolute target required')
    if a.target==ROOT or a.target.is_relative_to(ROOT) or ROOT.is_relative_to(a.target):
        raise ValueError('overlapping source and target')
    # Diagnostics is read-only and uses persisted interpreter selection.
    root=science_root(a.science_root) if platform=='ubuntu' and a.action in ('install','update') and any(not entries[n]['rpi'] for n in a.app) else None
    if root and (not root.is_absolute() or root!=root.resolve() or not (root/'envs/science/conda-meta').is_dir()):
        raise ValueError('selected Science root does not contain an existing science environment')
    lock=None
    if a.action in ('install','update','remove') and not a.plan:
        trust(a.target.parent)
        # Keep bookkeeping inside the agreed prefix. The payload engine keeps
        # its original parent-directory lock for its own publish operations.
        for directory in (a.target,a.target/'lib',a.target/'lib/.sci-apps-v1'):
            if directory.exists():trust(directory)
            elif a.action=='remove':raise ValueError('no managed installation at '+str(a.target))
            else:directory.mkdir(mode=0o755)
        lock_path=a.target/'lib/.sci-apps-v1/manager.lock'
        if lock_path.is_symlink():raise ValueError('symlinked lock refused')
        fd=os.open(lock_path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        lock=os.fdopen(fd,'r+');fcntl.flock(lock,fcntl.LOCK_EX)
    try:
        results=[]
        for name in a.app:
            if a.action=='diagnose':
                print('PATH lookup '+name+': '+str(shutil.which(name)))
                if a.target==Path('/opt/sci') and shutil.which(name)!=str(a.target/('bin-rpi' if entries[name]['rpi'] else 'bin')/name):
                    print('WARNING: command absent or shadowed on PATH; use the existing sci-path.sh settings')
            try:
                if entries[name].get('native'):
                    native_component(a, platform)
                else:
                    python_component(a,name,entries,platform,root)
                results.append((name,'PASS',''))
            except (ValueError,OSError,subprocess.SubprocessError) as exc:
                reason=str(exc)
                results.append((name,'FAIL',reason))
                print('ERROR '+name+': '+reason, file=sys.stderr, flush=True)
                if name=='cam-preview' and not a.plan and a.action in ('install','update'):
                    native_error(a.target,reason)
        failed=sum(status=='FAIL' for _,status,_ in results)
        print('\nSUMMARY: '+('SUCCESS' if not failed else 'PARTIAL' if failed<len(results) else 'FAILED'),flush=True)
        for name,status,reason in results: print(status,name,reason.splitlines()[0] if reason else '',flush=True)
        return 0 if not failed else 2 if failed<len(results) else 1
    finally:
        if lock:lock.close()


def python_component(a, name, entries, platform, root):
    old=owned(a.target,name)
    with tempfile.TemporaryDirectory(prefix='sci-apps-',dir='/dev/shm' if platform=='rpi' else '/tmp') as tmp:
        work=Path(tmp)
        if a.action in ('diagnose','remove'):
            if old is None:
                if name=='cam-imgcheck' and a.action=='diagnose':
                    old=json.loads((HERE.parent/'config/cam-imgcheck.json').read_text())
                    print('Existing pilot: verified only; not adopted or owned by this installer')
                else:raise ValueError('not managed by this installer: '+name)
            if old['environment']=='science':os.environ['SCIENCE_APP_PYTHON']=old['interpreter']
            engine(old,ROOT,a.target,'verify' if a.action=='diagnose' or a.plan else 'remove',work)
            if a.action=='remove' and not a.plan:statefile(a.target,name).unlink()
            return
        if name=='vrecorder-usb.py' and a.plan:
            if platform!='ubuntu':raise ValueError('USB Full native packaging requires Ubuntu')
            usb_build_environment(str(root/'envs/science/bin/python3'))
            if old:engine(old,ROOT,a.target,'verify',work)
            print('PLAN USB Full: existing native/build.sh, selected science SDK, two executable helpers; no compilation')
            return
        new,source=build(name,entries[name],platform,root,work)
        if old is None or old==new:
            engine(new,source,a.target,'plan',work)
        else:
            specfile=work/'profile.json';specfile.write_text(json.dumps(new))
            subprocess.run(['/usr/bin/python3','-IB',str(HERE/'sci_payload.py'),'preflight',str(specfile),str(source)],check=True)
        if old is not None:
            engine(old,ROOT,a.target,'verify',work)
            if old==new:
                print('KEEP '+name);return
            if a.action!='update':raise ValueError('different installed release; use update')
        else:
            command=a.target/new['category']/name
            if command.exists() or command.is_symlink():
                # Preserve existing pilot or any other install; never adopt implicitly.
                engine(new,source,a.target,'verify',work)
                print('KEEP external installation; not owned: '+name);return
        if a.plan:return
        backup=work/'rollback';backup.mkdir()
        if old:
            installed=a.target/'lib'/(old['name']+'-'+old['version'])
            cached=backup/old['source'];shutil.copytree(installed,cached)
            entry=cached/old['entry'];data=entry.read_bytes()
            entry.write_bytes(b'#!/usr/bin/env python3\n'+data.partition(b'\n')[2])
            engine(old,ROOT,a.target,'remove',work)
        try:
            engine(new,source,a.target,'install',work)
            save(a.target,new)
        except BaseException:
            # New payload engine already rolls back its own partial publish.
            if (a.target/new['category']/name).is_symlink():engine(new,source,a.target,'remove',work)
            if old:engine(old,backup,a.target,'install',work)
            raise

def native_error(target, reason):
    """Persist the optional component's last failure, without touching its binary."""
    try:
        for directory in (target,target/'lib',target/'lib/.sci-apps-v1'):
            if directory.exists(): trust(directory)
            else: directory.mkdir(mode=0o755)
        path=target/'lib/.sci-apps-v1/cam-preview-last-error.json'
        if path.is_symlink():raise ValueError('symlinked failure record refused')
        path.write_text(json.dumps(dict(component='cam-preview',status='failed',reason=reason[-65536:])))
        path.chmod(0o644)
    except (OSError,ValueError) as exc:
        print('ERROR: could not persist optional component diagnostic: '+str(exc),file=sys.stderr)


def native_tree(target, profile):
    payload.relative('cam-preview-'+profile['version'])
    runtime=target/'lib'/('cam-preview-'+profile['version'])
    trust(runtime)
    expected=set(profile['files'])
    if any(f.is_symlink() or f.is_dir() and f.stat().st_mode & 0o022 for f in runtime.rglob('*')):
        raise ValueError('untrusted native runtime directory or symlink')
    actual={str(f.relative_to(runtime)) for f in runtime.rglob('*') if not f.is_dir()}
    if actual!=expected:raise ValueError('native installed file list differs')
    for name,sha in profile['files'].items():
        payload.relative(name)
        f=runtime/name
        if f.is_symlink() or not f.is_file() or hashlib.sha256(f.read_bytes()).hexdigest()!=sha:
            raise ValueError('native checksum mismatch: '+str(f))
        if f.stat().st_mode & 0o777 != (0o755 if name=='apps/cam-preview' else 0o644):
            raise ValueError('native permissions mismatch: '+str(f))
    command=target/'bin-rpi/cam-preview'
    if not command.is_symlink() or command.resolve()!=runtime/'apps/cam-preview':
        raise ValueError('native command is missing or foreign')
    return runtime


def native_smoke(runtime):
    # No camera or preview window is opened by --help. Check plugins as well.
    for f in [runtime/'apps/cam-preview',*runtime.rglob('*.so')]:
        result=subprocess.run(['/usr/bin/ldd',str(f)],capture_output=True,text=True,timeout=30)
        if result.returncode or 'not found' in result.stdout+result.stderr:
            raise ValueError('native loader check failed: '+str(f)+'\n'+result.stdout+result.stderr)
    subprocess.run([str(runtime/'apps/cam-preview'),'--help'],check=True,stdout=subprocess.DEVNULL,timeout=30)


def native_build(target):
    """Reuse the vendored Meson/Ninja project and its historical feature options."""
    source=ROOT/'platform/raspberry-pi/cam-preview/rpicam-apps'
    for tool in ('meson','ninja','pkg-config','c++'):
        if not shutil.which(tool):raise ValueError('optional preview build tool missing: '+tool)
    packages=['libcamera','libexif','libjpeg','libtiff-4','libpng','libdrm','x11','epoxy']
    versions=[]
    for package in packages:
        result=subprocess.run(['pkg-config','--modversion',package],capture_output=True,text=True)
        if result.returncode:raise ValueError('optional preview development dependency missing: '+package+'; provision it with the Trixie base installer')
        versions.append([package,result.stdout.strip()])
    abi=[versions,subprocess.check_output(['c++','--version'],text=True).splitlines()[0]]
    files={str(f.relative_to(source)):hashlib.sha256(f.read_bytes()).hexdigest()
           for f in sorted(source.rglob('*')) if f.is_file() and 'build' not in f.relative_to(source).parts and '.git' not in f.parts}
    if not files or any(f.is_symlink() for f in source.rglob('*')):
        raise ValueError('missing or symlinked preview source')
    version='1.0.'+hashlib.sha256(json.dumps([files,abi,str(target),'meson-drm-egl-deprecations-v1'],sort_keys=True).encode()).hexdigest()[:12]
    return source,version


def native_component(a, platform):
    if platform!='rpi':raise ValueError('cam-preview requires Raspberry Pi; it is optional')
    old=owned(a.target,'cam-preview')
    failure=a.target/'lib/.sci-apps-v1/cam-preview-last-error.json'
    if failure.is_symlink():raise ValueError('symlinked optional failure record refused')
    if a.action in ('diagnose','remove'):
        if not old or old.get('kind')!='native':
            if failure.is_file() and not failure.is_symlink():
                detail=json.loads(failure.read_text()).get('reason','unknown build failure')
                print(detail)
                raise ValueError('last optional build failed; no managed preview binary: '+detail.splitlines()[0])
            raise ValueError('cam-preview is not managed by this installer')
        runtime=native_tree(a.target,old)
        if a.action=='diagnose' or a.plan:
            native_smoke(runtime)
            native_build(a.target)
            if failure.is_symlink():raise ValueError('symlinked optional failure record refused')
            if failure.exists():raise ValueError('previous optional build failed; working binary retained: '+failure.read_text())
        else:
            (a.target/'bin-rpi/cam-preview').unlink()
            shutil.rmtree(runtime)
            statefile(a.target,'cam-preview').unlink()
            failure.unlink(missing_ok=True)
        return
    source,version=native_build(a.target)
    if old:
        runtime=native_tree(a.target,old)
        if old['version']==version:
            native_smoke(runtime)
            if not a.plan:failure.unlink(missing_ok=True)
            print('KEEP cam-preview');return
        if a.action!='update':raise ValueError('different native release installed; use update')
    elif (a.target/'bin-rpi/cam-preview').exists() or (a.target/'bin-rpi/cam-preview').is_symlink():
        raise ValueError('unowned preview binary exists; it will not be replaced')
    if a.plan:
        print('PLAN optional cam-preview: Meson/Ninja, two jobs, /opt/sci/bin-rpi command, same-fork runtime libraries');return
    # Build in RAM; do not assume /tmp is RAM on all Raspberry Pis.
    if shutil.disk_usage('/dev/shm').free < 512*1024**2:
        raise ValueError('optional preview build needs at least 512 MiB free in /dev/shm')
    available=next(int(line.split()[1])*1024 for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:'))
    if available < 2*1024**3:raise ValueError('optional preview build needs 2 GiB available RAM for two compiler jobs')
    final=a.target/'lib'/('cam-preview-'+version)
    if final.exists() or final.is_symlink():raise ValueError('native release path already exists: '+str(final))
    command=a.target/'bin-rpi/cam-preview'
    with tempfile.TemporaryDirectory(prefix='sci-preview-',dir='/dev/shm') as tmp:
        work=Path(tmp);build=work/'build';log=work/'build.log'
        options=['-Denable_drm=enabled','-Denable_egl=enabled','-Denable_qt=disabled','-Denable_libav=disabled',
                 '-Denable_opencv=disabled','-Denable_tflite=disabled','-Denable_hailo=disabled','-Denable_imx500=false',
                 '-Ddisable_rpi_features=false','-Dneon_flags=auto','--wrap-mode=nodownload',
                 '--prefix='+str(final),'--libdir=.', '-Dcpp_args=-Wno-error=deprecated-declarations', '-Dcpp_link_args=-Wl,-rpath,'+str(final)]
        with log.open('w') as output:
            try:
                subprocess.run(['meson','setup',str(build),str(source),*options],stdout=output,stderr=subprocess.STDOUT,check=True,timeout=180)
                subprocess.run(['meson','compile','-C',str(build),'-j','2'],stdout=output,stderr=subprocess.STDOUT,check=True,timeout=900)
            except subprocess.SubprocessError as exc:
                raise ValueError('optional cam-preview Meson/Ninja build failed: '+str(exc)+'\n'+log.read_text(errors='replace')[-60000:]) from exc
        for directory in (a.target,a.target/'bin',a.target/'bin-rpi',a.target/'lib'):
            if directory.exists():trust(directory)
            else:directory.mkdir(mode=0o755)
        with tempfile.TemporaryDirectory(prefix='.install-cam-preview-',dir=a.target/'lib') as stage:
            staged=Path(stage)/'runtime';staged.mkdir(mode=0o755)
            artifacts=[build/'apps/cam-preview',*sorted(f for f in build.rglob('*') if f.is_file() and '.so' in f.name and f.read_bytes()[:4]==b'\x7fELF')]
            for f in artifacts:
                rel=f.relative_to(build)
                if rel.parts[0]=='preview':rel=Path('rpicam-apps-preview')/f.name
                elif rel.parts[0]=='post_processing_stages':rel=Path('rpicam-apps-postproc')/f.name
                dst=staged/rel;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(f,dst)
                dst.chmod(0o755 if rel==Path('apps/cam-preview') else 0o644)
            shutil.copyfile(source/'license.txt',staged/'license.txt');(staged/'license.txt').chmod(0o644)
            profile=dict(kind='native',name='cam-preview',version=version,category='bin-rpi',
                         files={str(f.relative_to(staged)):hashlib.sha256(f.read_bytes()).hexdigest() for f in staged.rglob('*') if f.is_file()})
            native_smoke(staged)
            previous=os.readlink(command) if old else None
            link=Path(stage)/'command';link.symlink_to('../lib/'+final.name+'/apps/cam-preview')
            published=False;switched=False
            try:
                os.rename(staged,final);published=True
                native_smoke(final)
                if old:os.replace(link,command)
                else:os.link(link,command,follow_symlinks=False)
                switched=True
                save(a.target,profile)
            except BaseException:
                if switched:
                    if previous:
                        restore=Path(stage)/'restore';restore.symlink_to(previous);os.replace(restore,command)
                    else:command.unlink()
                if published:shutil.rmtree(final)
                raise
            failure.unlink(missing_ok=True)
            if old:shutil.rmtree(a.target/'lib'/('cam-preview-'+old['version']))
            print('Installed optional '+str(command))


if __name__=='__main__':
    try:sys.exit(main())
    except (ValueError,OSError,subprocess.SubprocessError) as exc:
        sys.exit('ERROR: '+str(exc))
