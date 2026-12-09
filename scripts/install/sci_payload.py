"""Read the selected release manifest, validate files and perform offline checks."""
import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

IDENT = r'[a-zA-Z0-9_][a-zA-Z0-9._-]*'
FIELDS = {'name','version','source','category','entry','environment','interpreter',
          'dependencies','import_root','verify_imports','version_output','files'}


def require(ok, message):
    if not ok:
        raise ValueError(str(message))


def relative(value):
    require(isinstance(value, str) and value and all(re.fullmatch(IDENT, x)
            for x in value.split('/')), f'invalid relative path: {value!r}')
    return Path(value)


def unique(pairs):
    data = {}
    for key, value in pairs:
        require(key not in data, f'duplicate key: {key}')
        data[key] = value
    return data


def read_profile(path):
    return validate_profile(json.loads(path.read_bytes(), object_pairs_hook=unique))


def validate_profile(p):
    require(isinstance(p, dict) and set(p) in (FIELDS,FIELDS|{'native_executables'}), 'invalid profile fields')
    for key in ('name','version'):
        require(isinstance(p[key],str) and re.fullmatch(IDENT,p[key]), f'invalid {key}')
    require(p['category'] in ('bin','bin-rpi'), 'invalid category')
    for key in ('source','entry','import_root'):
        relative(p[key])
    require(isinstance(p['files'],dict) and p['entry'] in p['files'], 'missing entry')
    for name, sha in p['files'].items():
        relative(name)
        require(isinstance(sha,str) and re.fullmatch('[a-f0-9]{64}',sha), f'invalid hash: {name}')
    native=p.get('native_executables',[])
    require(isinstance(native,list) and all(isinstance(name,str) for name in native)
            and len(native)==len(set(native)), 'invalid native executable list')
    for name in native:
        relative(name)
        require(name in p['files'] and name!=p['entry'], 'native executable missing from payload')
    for key in ('dependencies','verify_imports'):
        require(isinstance(p[key],list) and all(isinstance(m,str) and
                all(n.isidentifier() for n in m.split('.')) for m in p[key]), key)
    env, exe = p['environment'], p['interpreter']
    require(isinstance(exe,str), 'invalid interpreter')
    if env == 'portable':
        require(exe == '/usr/bin/env python3', 'portable interpreter')
    elif env == 'science':
        require(Path(exe).is_absolute() and Path(exe).parent.name == 'bin' and Path(exe).parent.parent.name == 'science', 'science interpreter must belong to the existing science environment')
    elif env in ('system','rpi','lab314'):
        directory = '/usr/bin' if env=='system' else f'/opt/{env}/bin'
        require(exe in (directory+'/python',directory+'/python3'), 'environment/interpreter mismatch')
    else:
        raise ValueError('unknown environment')
    require(p['version_output'] is None or isinstance(p['version_output'], str) and p['version_output'], 'invalid version output')
    return p


def clean_path(path):
    require(path.is_absolute() and path.resolve() == path, f'noncanonical or symlinked path: {path}')


def contents(root, name):
    path = root/name
    clean_path(path)
    require(path.is_file(), f'missing regular file: {path}')
    return path.read_bytes()


def validate(p, root, installed=False):
    if installed:
        clean_path(root)
        owner = root.stat().st_uid
        require(stat.S_IMODE(root.stat().st_mode) == 0o755, f'incorrect permissions: {root}')
        actual = set()
        for f in root.rglob('*'):
            require(not f.is_symlink(), f'unexpected symlink: {f}')
            require(f.stat().st_uid == owner, f'incorrect ownership: {f}')
            if f.is_dir():
                require(stat.S_IMODE(f.stat().st_mode) == 0o755, f'incorrect permissions: {f}')
                require(any(n.startswith(str(f.relative_to(root))+'/') for n in p['files']), f'unexpected directory: {f}')
            else:
                actual.add(str(f.relative_to(root)))
        require(actual == set(p['files']), 'installed file list differs')
    for name, sha in p['files'].items():
        data = contents(root, name)
        if installed:
            path = root/name
            mode = 0o755 if name == p['entry'] or name in p.get('native_executables',[]) else 0o644
            require(stat.S_IMODE(path.stat().st_mode) == mode, f'incorrect permissions: {path}')
        if name == p['entry']:
            header, separator, body = data.partition(b'\n')
            expected = '#!'+p['interpreter'] if installed else '#!/usr/bin/env python3'
            require(header == expected.encode() and separator, f'unexpected shebang: {root/name}')
            data = b'#!/usr/bin/env python3\n'+body
        require(hashlib.sha256(data).hexdigest()==sha, f'checksum mismatch: {root/name}')


def interpreter(p):
    return shutil.which('python3') if p['environment']=='portable' else p['interpreter']


def native_probe(p, runtime):
    for name in p.get('native_executables',[]):
        exe=runtime/name
        require(os.access(exe,os.X_OK), 'native helper is not executable: '+str(exe))
        result=subprocess.run(['/usr/bin/ldd',str(exe)],capture_output=True,text=True,timeout=30)
        require(not result.returncode and 'not found' not in result.stdout+result.stderr,
                'native helper loader failure: '+str(exe)+'\n'+result.stdout+result.stderr)
        if p['environment']=='science':
            libdir=Path(p['interpreter']).parent.parent/'lib'
            libraries=[line.split('=>',1)[1].strip().split()[0] for line in result.stdout.splitlines()
                       if line.strip().startswith(('libavformat.so','libavcodec.so','libavutil.so')) and '=>' in line]
            require(libraries and all(Path(lib).resolve().is_relative_to(libdir.resolve()) for lib in libraries),
                    'native FFmpeg libraries do not resolve inside the selected science environment')
        result=subprocess.run([str(exe)],capture_output=True,text=True,timeout=30)
        require(result.returncode==2 and ('usage:' in result.stderr if exe.name=='packet_bridge' else 'ffv1_crc --assume-v3-ec1' in result.stderr),
                'native helper startup/protocol usage check failed: '+str(exe))


def probe_env(cache):
    env = dict(os.environ)
    for key in ('HOME','XDG_CACHE_HOME','XDG_CONFIG_HOME','XDG_DATA_HOME','XDG_STATE_HOME','MPLCONFIGDIR'):
        env[key] = str(cache)
    return env


def interpreter_stamp(exe):
    """Identify the interpreter and prefix for the duration of one operation."""
    path = Path(exe)
    paths = (path, path.parent.parent)
    return [[info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns]
            for info in (path.stat() for path in paths)]


def has_import_report(p, exe):
    """Read the current manager run's import results from its inherited descriptor."""
    raw_fd = os.environ.get('SCI_APP_IMPORT_REPORT_FD')
    if not raw_fd:
        return False
    try:
        fd = int(raw_fd)
        info = os.fstat(fd)
        if not (fd > 2 and stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077 and 0 < info.st_size <= 65536
                and fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY):
            return False
        report = json.loads(os.pread(fd, info.st_size, 0))
        return (report['environment'] == p['environment'] and report['exe'] == exe
                and report['stamp'] == interpreter_stamp(exe)
                and set(p['dependencies']).issubset(report['imported']))
    except (OSError, ValueError, TypeError, KeyError):
        return False


def python_checks(environment, exe, modules, cache):
    if not Path(exe).is_file() or not os.access(exe,os.X_OK):
        return [(exe,'missing','missing or non-executable interpreter')]
    code = """
import importlib,json,sys
from pathlib import Path
environment,exe,modules = json.loads(sys.argv[1])
if environment != 'portable' and Path(sys.prefix).resolve() != Path(exe).parent.parent.resolve():
    raise SystemExit('unexpected runtime prefix: '+sys.prefix)
checks = [(exe,'available',sys.version.split()[0])]
for name in modules:
    try:
        module = importlib.import_module(name)
        checks.append((name,'available',str(getattr(module,'__version__',getattr(module,'__file__',name)))))
    except ModuleNotFoundError as exc:
        checks.append((name,'missing',str(exc)))
    except Exception as exc:
        checks.append((name,'incompatible',f'{type(exc).__name__}: {exc}'))
print(json.dumps(checks))
"""
    try:
        result = subprocess.run([exe,'-IB','-c',code,json.dumps([environment,exe,modules])],
                                cwd='/',env=probe_env(cache),capture_output=True,text=True,timeout=45)
        if result.returncode == 0:
            return json.loads(result.stdout.splitlines()[-1])
        detail = (result.stderr or result.stdout).strip()
        return [(exe,'incompatible',detail.splitlines()[-1] if detail else f'exited {result.returncode}')]
    except (OSError,ValueError,IndexError,subprocess.SubprocessError) as exc:
        return [(exe,'incompatible',str(exc))]


def probe(p, runtime=None):
    exe = interpreter(p)
    require(exe and os.access(exe,os.X_OK), f'missing interpreter: {exe}')
    # App-local imports and native helper checks always run for the actual
    # staged/published tree. Generic requirements can use the current run's
    # matching interpreter/import result.
    if not p['verify_imports'] and not p.get('native_executables') and has_import_report(p, exe):
        return
    # Test with the caller's inherited environment, including its library paths.
    # cwd=/ prevents project-local modules from satisfying external dependencies.
    code = """
import importlib,sys,json
from pathlib import Path
env,exe,modules,root,local=json.loads(sys.argv[1])
if env != 'portable' and Path(sys.prefix).resolve()!=Path(exe).parent.parent.resolve():
    raise SystemExit('wrong runtime prefix: '+sys.prefix)
print('Python',sys.executable,sys.version.split()[0],'prefix',sys.prefix)
for name in modules:
    m=importlib.import_module(name)
    print(name,getattr(m,'__file__',None))
if root:
    sys.path.insert(0,root)
    for name in local:
        m=importlib.import_module(name)
        if not Path(m.__file__).resolve().is_relative_to(Path(root)):
            raise SystemExit('unexpected location: '+str(m.__file__))
"""
    args = [p['environment'],exe,p['dependencies'],str(runtime/p['import_root']) if runtime else '',p['verify_imports']]
    cache = os.environ.get('SCI_APP_PROBE_CACHE')
    env = probe_env(cache) if cache else None
    subprocess.run([exe,'-IB','-c',code,json.dumps(args)],cwd='/',env=env,check=True,timeout=45)
    if runtime:native_probe(p,runtime)


def run():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('fields','preflight','stage','verify','tree','target'))
    parser.add_argument('profile',type=Path)
    parser.add_argument('source',type=Path)
    parser.add_argument('runtime',type=Path,nargs='?')
    parser.add_argument('extra',type=Path,nargs='?')
    a=parser.parse_args()
    p=read_profile(a.profile)
    src=a.source/relative(p['source'])
    runtime=a.runtime
    if a.action=='target':
        # Apply the same trusted-directory and checkout policy before making
        # directories or removing a release, including an empty target.
        tool = Path(__file__).resolve().parents[1]/'tools/set-python-shebang.py'
        spec = importlib.util.spec_from_file_location('shebang_policy',tool)
        policy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(policy)
        for path in (runtime.parent,runtime,runtime/'bin',runtime/'bin-rpi',runtime/'lib'):
            if path.exists():
                with policy.directory(path, True):
                    pass
        return
    if a.action=='fields':
        for k in ('name','version','category','entry','environment','interpreter'):
            print(p[k])
        return
    if a.action=='tree':
        validate(p,runtime,installed=True)
        return
    if a.action in ('preflight','stage'):
        validate(p,src)
        if a.action=='preflight':
            probe(p)
            return
        runtime.mkdir(mode=0o755)
        for name in p['files']:
            data=contents(src,name)
            require(hashlib.sha256(data).hexdigest()==p['files'][name],f'source changed: {name}')
            dst=runtime/name
            dst.parent.mkdir(parents=True,exist_ok=True)
            dst.write_bytes(data)
            dst.chmod(0o755 if name==p['entry'] or name in p.get('native_executables',[]) else 0o644)
        rule={'path':p['entry'],'env':p['environment'],'from':'#!/usr/bin/env python3',
              'to':'#!'+p['interpreter'],'sha256':p['files'][p['entry']]}
        local={Path(n).stem for n in p['files'] if n.endswith('.py')}
        local.update(Path(n).parent.name for n in p['files'] if n.endswith('/__init__.py'))
        rule['local_modules']=','.join(sorted(n for n in local if n.isidentifier()))
        a.extra.write_text(json.dumps(dict(version=1,profile=p['name'],target=str(runtime),files=[rule])))
    else:
        validate(p,runtime,installed=True)
        probe(p,runtime)
        entry=a.extra or runtime/p['entry']
        require(entry.resolve()==runtime/p['entry'], f'unexpected command: {entry}')
        if p['version_output'] is not None:
            result=subprocess.check_output([entry,'--version'],cwd='/',text=True,timeout=30)
            require(result.strip()==p['version_output'],f'unexpected version: {result!r}')
            print(result.strip())


if __name__=='__main__':
    try:
        run()
    except (OSError,ValueError,TypeError,subprocess.SubprocessError) as exc:
        sys.exit(f'ERROR: {exc}')
