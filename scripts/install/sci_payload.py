"""Read the selected release manifest, validate files and perform offline checks."""
import argparse
import errno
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
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode), f'missing regular file: {path}')
        data = stream.read()
        require(file_identity(info) == file_identity(os.fstat(stream.fileno())), f'source changed: {path}')
        return data


def file_identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns


def check_entry(data, digest, path, interpreter):
    header, separator, body = data.partition(b'\n')
    require(header == ('#!'+interpreter).encode() and separator, f'unexpected shebang: {path}')
    standard = b'#!/usr/bin/env python3\n'+body
    require(hashlib.sha256(standard).hexdigest() == digest, f'checksum mismatch: {path}')


def validate_installed(p, root, verified=None):
    clean_path(root)
    if verified is None:
        verified = {}
    owner = root.lstat().st_uid
    expected = p['files']
    directories = set()
    for name in expected:
        parent = name.rpartition('/')[0]
        while parent and parent not in directories:
            directories.add(parent)
            parent = parent.rpartition('/')[0]
    executables = {*p.get('native_executables', []), p['entry']}
    actual = set()
    fd_flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    def scan(directory, base):
        require(stat.S_IMODE(os.fstat(directory).st_mode) == 0o755, f'incorrect permissions: {root/base}')
        with os.scandir(directory) as entries:
            for entry in entries:
                relative_name = base+'/'+entry.name if base else entry.name
                path = root/relative_name
                info = entry.stat(follow_symlinks=False)
                require(not stat.S_ISLNK(info.st_mode), f'unexpected symlink: {path}')
                require(info.st_uid == owner, f'incorrect ownership: {path}')
                if stat.S_ISDIR(info.st_mode):
                    require(relative_name in directories, f'unexpected directory: {path}')
                    child = os.open(entry.name, fd_flags | os.O_DIRECTORY, dir_fd=directory)
                    try:
                        current = os.fstat(child)
                        require(os.path.samestat(info, current) and current.st_uid == owner,
                                f'payload changed: {path}')
                        scan(child, relative_name)
                    finally:
                        os.close(child)
                    continue
                require(stat.S_ISREG(info.st_mode) and relative_name in expected, 'installed file list differs')
                mode = 0o755 if relative_name in executables else 0o644
                require(stat.S_IMODE(info.st_mode) == mode, f'incorrect permissions: {path}')
                actual.add(relative_name)
                fingerprint = file_identity(info)
                if relative_name != p['entry'] and (digest := verified.get(fingerprint)) is not None:
                    require(digest == expected[relative_name], f'checksum mismatch: {path}')
                    continue
                with os.fdopen(os.open(entry.name, fd_flags, dir_fd=directory), 'rb') as stream:
                    before = os.fstat(stream.fileno())
                    require(os.path.samestat(info, before) and before.st_ctime_ns == info.st_ctime_ns,
                            f'payload changed: {path}')
                    data = stream.read()
                    require(os.fstat(stream.fileno()).st_ctime_ns == before.st_ctime_ns,
                            f'payload changed: {path}')
                if relative_name == p['entry']:
                    check_entry(data, expected[relative_name], path, p['interpreter'])
                else:
                    digest = hashlib.sha256(data).hexdigest()
                    require(digest == expected[relative_name], f'checksum mismatch: {path}')
                    verified[fingerprint] = digest

    directory = os.open(root, fd_flags | os.O_DIRECTORY)
    try:
        require(os.fstat(directory).st_uid == owner, f'incorrect ownership: {root}')
        scan(directory, '')
    finally:
        os.close(directory)
    require(actual == set(expected), 'installed file list differs')


def validate(p, root, installed=False, *, verified=None):
    if installed:
        validate_installed(p, root, verified)
        return
    for name, sha in p['files'].items():
        data = contents(root, name)
        if name == p['entry']:
            check_entry(data, sha, root/name, '/usr/bin/env python3')
        else:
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


def probe(p, runtime=None, *, verified_imports=None, cache=None, capture=False):
    exe = interpreter(p)
    require(exe and os.access(exe,os.X_OK), f'missing interpreter: {exe}')
    # App-local imports and native helper checks always run for the actual
    # staged/published tree. Generic requirements can use the current run's
    # matching interpreter/import result.
    if (not p['verify_imports'] and not p.get('native_executables')
            and (has_import_report(p, exe) if verified_imports is None else verified_imports)):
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
    cache = cache or os.environ.get('SCI_APP_PROBE_CACHE')
    env = probe_env(cache) if cache else None
    result = subprocess.run([exe,'-IB','-c',code,json.dumps(args)],cwd='/',env=env,
                            capture_output=capture,text=capture,timeout=45)
    if result.returncode:
        raise ValueError((result.stderr or result.stdout or '').strip() or
                         f'{exe} runtime probe exited {result.returncode}')
    if capture and result.stderr:
        print(result.stderr.rstrip(), file=sys.stderr)
    if runtime:native_probe(p,runtime)


def verify(p, runtime, entry=None, *, verified=None, verified_imports=None, cache=None, capture=False):
    validate(p,runtime,installed=True,verified=verified)
    probe(p,runtime,verified_imports=verified_imports,cache=cache,capture=capture)
    entry = entry or runtime/p['entry']
    require(entry.resolve()==runtime/p['entry'], f'unexpected command: {entry}')
    if p['version_output'] is not None:
        result = subprocess.check_output([entry,'--version'],cwd='/',text=True,timeout=30)
        require(result.strip()==p['version_output'],f'unexpected version: {result!r}')
        return result.strip()
    return None


def link_shared(source, dst, digest, root, owner, *, verified=None):
    """Reuse only an intact, manager-owned nonexecutable file inside this prefix."""
    if not source.is_relative_to(root):
        return False
    try:
        clean_path(source)
        info = source.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner
                or stat.S_IMODE(info.st_mode) != 0o644):
            return False
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        with os.fdopen(os.open(source, flags), 'rb') as stream:
            current = os.fstat(stream.fileno())
            if not os.path.samestat(info, current) or info.st_ctime_ns != current.st_ctime_ns:
                return False
            known = verified.get(file_identity(current)) if verified is not None else None
            if known is None:
                known = hashlib.file_digest(stream, 'sha256').hexdigest()
            if known != digest:
                return False
            if os.fstat(stream.fileno()).st_ctime_ns != current.st_ctime_ns:
                return False
            os.link(source, dst, follow_symlinks=False)
    except (FileNotFoundError, RuntimeError, ValueError):
        return False
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.ELOOP, errno.EMLINK, errno.ENOTDIR,
                         errno.EOPNOTSUPP, errno.EPERM, errno.EXDEV):
            return False
        raise
    linked = dst.lstat()
    if (os.path.samestat(info, linked) and info.st_mtime_ns == linked.st_mtime_ns
            and info.st_size == linked.st_size):
        if verified is not None:
            verified.pop(file_identity(info), None)
            verified[file_identity(linked)] = digest
        return True
    dst.unlink()
    return False


def run():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('fields','preflight','stage','verify','tree','target'))
    parser.add_argument('profile',type=Path)
    parser.add_argument('source',type=Path)
    parser.add_argument('runtime',type=Path,nargs='?')
    parser.add_argument('extra',type=Path,nargs='?')
    parser.add_argument('--shared-files',type=Path)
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
        shared = json.loads(a.shared_files.read_bytes(), object_pairs_hook=unique) if a.shared_files else {}
        target_lib = runtime.parent.parent
        owner = target_lib.stat().st_uid
        for name, digest in p['files'].items():
            dst=runtime/name
            dst.parent.mkdir(parents=True,exist_ok=True)
            executable = name == p['entry'] or name in p.get('native_executables',[])
            if (not executable and name in shared
                    and link_shared(Path(shared[name]), dst, digest, target_lib, owner)):
                continue
            data=contents(src,name)
            require(hashlib.sha256(data).hexdigest()==digest,f'source changed: {name}')
            dst.write_bytes(data)
            dst.chmod(0o755 if executable else 0o644)
        rule={'path':p['entry'],'env':p['environment'],'from':'#!/usr/bin/env python3',
              'to':'#!'+p['interpreter'],'sha256':p['files'][p['entry']]}
        local={Path(n).stem for n in p['files'] if n.endswith('.py')}
        local.update(Path(n).parent.name for n in p['files'] if n.endswith('/__init__.py'))
        rule['local_modules']=','.join(sorted(n for n in local if n.isidentifier()))
        a.extra.write_text(json.dumps(dict(version=1,profile=p['name'],target=str(runtime),files=[rule])))
    else:
        if version := verify(p,runtime,a.extra):
            print(version)


if __name__=='__main__':
    try:
        run()
    except (OSError,ValueError,TypeError,subprocess.SubprocessError) as exc:
        sys.exit(f'ERROR: {exc}')
