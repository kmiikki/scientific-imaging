"""Install and maintain Scientific Imaging applications."""
import argparse
import ast
import codecs
import fcntl
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from functools import cache
import hashlib
import importlib.util
import json
import os
import re
import selectors
import shlex
import signal
import stat
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import sci_payload as payload
import sci_transaction as transaction

spec = importlib.util.spec_from_file_location('preview_deps', HERE/'preview_deps.py')
preview_deps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preview_deps)
spec = importlib.util.spec_from_file_location('spi_launcher', HERE/'spi_launcher.py')
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)
spec = importlib.util.spec_from_file_location('spi_desktop', HERE/'spi_desktop.py')
desktop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desktop)
spec = importlib.util.spec_from_file_location('spi_output', HERE/'spi_output.py')
output = importlib.util.module_from_spec(spec)
spec.loader.exec_module(output)
MANAGER = launcher.MANAGER
SUITE_VERSION = launcher.VERSION
INSTALLER_VERSION = launcher.VERSION
system = launcher.linux_platform
statefile = launcher.statefile
release_path = launcher.release_path
check_command = launcher.check_command
RETIRED_COMMANDS = frozenset({
    "aspectrum.py",
    "datamerge.py",
    "rgbmean-unit.py",
    "rgbxy-d.py",
    "rgbxy-panalyze.py",
    "rgbxy_3in1.py",
    "roi-aselect.py",
    "roi-manual.py",
    "roixy-crop.py",
    "roixy.py",
    "tlgraph-csv.py",
    "tlgraphs-rgb.py",
    "tlgraphs-xy.py",
    "xy-sgraph.py",
})


PLATFORMS = {'rpi': 'Raspberry Pi OS Trixie', 'ubuntu': 'Ubuntu'}
CATEGORIES = {
    'camera': 'Camera and capture',
    'calibration': 'Calibration and focus',
    'analysis': 'ROI and image analysis',
    'media': 'Video analysis and media conversion',
}
PREVIEW_TOOLS = ('meson', 'ninja', 'pkg-config', 'c++')
PREVIEW_LIBS = ('libcamera', 'libexif', 'libjpeg', 'libtiff-4', 'libpng', 'libdrm', 'x11', 'epoxy')
USB_TOOLS = ('cc', 'pkg-config', 'ffmpeg', 'ffprobe')
USB_LIBS = ('libavformat', 'libavcodec', 'libavutil')
PYTHON_LAYOUT = '1.1.'
ERRORS = (ValueError, OSError, subprocess.SubprocessError)
STANDALONE = frozenset({'spi', 'spi-docs'})
ACTIVE_PROGRESS = ContextVar('installer_progress', default=None)


class MissingDependency(ValueError):
    pass


def catalog():
    entries = {}
    for entry in json.loads((HERE/'app-catalog.json').read_text()):
        name = entry['name']
        if not re.fullmatch(payload.IDENT,name) or name in entries:
            raise ValueError(f'Duplicate or invalid catalog command: {name}')
        payload.relative(entry['path'])
        entry['rpi'] = entry['platforms'] == ['rpi']
        entry['native'] = entry.get('build') == 'meson'
        entries[name] = entry
    return entries


def supported(entry, platform):
    return platform in entry.get('platforms', ['rpi'] if entry.get('rpi') else PLATFORMS)


def runtime(entry, platform, root):
    if entry.get('native'):
        return 'native', None
    if entry.get('runtime') == 'system':
        return 'system', '/usr/bin/python3'
    if entry['rpi']:
        return 'rpi', '/opt/rpi/bin/python3'
    if platform == 'rpi':
        return 'lab314', '/opt/lab314/bin/python3'
    return 'science', str(root/'envs/science/bin/python3') if root else None


def preview_requirements():
    return {
        'tools': list(PREVIEW_TOOLS),
        'development_libraries': [*PREVIEW_LIBS, 'Boost.Program_options'],
        'minimum_meson': '0.64.0',
        'work_storage_mib': 512,
        'available_ram_mib': 2048,
        'jobs': 2,
    }


def build_requirements(entry):
    if entry.get('native'):
        return preview_requirements()
    if entry.get('build') == 'science-ffmpeg':
        return dict(tools=list(USB_TOOLS), development_libraries=list(USB_LIBS), sdk='science')
    return None


def work_directory():
    for path in dict.fromkeys(filter(None, (os.environ.get('TMPDIR'), '/dev/shm', '/tmp'))):
        if not os.access(path, os.W_OK | os.X_OK):
            continue
        fs = subprocess.check_output(['stat', '-f', '-c', '%T', '--', path], text=True).strip()
        if fs in ('tmpfs', 'ramfs'):
            return Path(path).resolve()
    raise ValueError('no writable RAM filesystem for application staging; set TMPDIR to a writable tmpfs')


@cache
def components():
    return json.loads((HERE/'payload-components.json').read_bytes(), object_pairs_hook=payload.unique)


def component_files(entry):
    groups = {}

    def visit(name, parents):
        if name in parents:
            raise ValueError(f'Circular payload component dependency: {name}')
        if name in groups:
            return
        if name not in components():
            raise ValueError(f'Unknown payload component: {name}')
        group = components()[name]
        for required in group['requires']:
            visit(required, parents | {name})
        groups[name] = group['files']

    for name in entry.get('payload_components', ()):
        visit(name, set())
    return groups


def paths_for(entry):
    return dict.fromkeys((entry['path'], *entry.get('payload_files', ()), *entry.get('linux_payload_files', ()),
                          *(path for paths in component_files(entry).values() for path in paths)))


def progress(message, *, verbose_only=False):
    reporter = ACTIVE_PROGRESS.get()
    if verbose_only and (reporter is None or not reporter.verbose):
        return
    if reporter is None:
        print(message, file=sys.stderr, flush=True)
    else:
        reporter.message(message)


class OperationWork:
    """Private, lazily allocated scratch and probe results for one plan or apply."""
    def __init__(self, resources):
        self.resources = resources
        self.directory = None
        self.data = {}
        self.digests = {}
        self.snapshot_size = 0
        self.snapshot_limit = None
        self.imports = {}
        self.verified_files = {}
        self.shared = {}
        self.version = {}

    def scratch(self):
        if self.directory is None:
            self.directory = Path(self.resources.enter_context(tempfile.TemporaryDirectory(
                prefix='sci-operation-', dir=work_directory())))
        return self.directory

    def asset(self, path, *, entry=False):
        if path not in self.data:
            if self.snapshot_limit is None:
                memory = Path('/proc/meminfo').read_text()
                available = re.search(r'^MemAvailable:\s+(\d+)', memory, re.MULTILINE)
                self.snapshot_limit = min(64 * 2**20, int(available[1]) * 1024 // 8) if available else 16 * 2**20
            relative = payload.relative(path)
            if (ROOT / relative).stat().st_size + self.snapshot_size > self.snapshot_limit:
                raise ValueError('Insufficient memory to stage the source files. Close other programs and retry.')
            data = payload.contents(ROOT, relative)
            self.snapshot_size += len(data)
            if self.snapshot_size > self.snapshot_limit:
                raise ValueError(f'Source file changed size during staging: {path}')
            self.data[path] = data
        data = self.data[path]
        if entry:
            header, separator, body = data.partition(b'\n')
            if not header.startswith(b'#!') or b'python' not in header or not separator:
                raise ValueError(f'Entry lacks an existing Python shebang: {path}')
            data = b'#!/usr/bin/env python3\n' + body
        key = path, entry
        if key not in self.digests:
            self.digests[key] = hashlib.sha256(data).hexdigest()
        return data, self.digests[key]

    def verified_dependencies(self, profile):
        key = profile['environment'], profile['interpreter']
        if key not in self.imports:
            return None
        stamp, checks = self.imports[key]
        if not stamp or checks[key[1]][0] != 'available':
            return None
        try:
            if stamp != payload.interpreter_stamp(key[1]):
                return None
        except OSError:
            return None
        return dict(environment=key[0], exe=key[1], stamp=stamp,
                    imported=[name for name, result in checks.items() if result[0]=='available'])

    def remember_files(self, target, profile):
        if profile.get('kind') == 'native' or profile['name'] == 'cam-imgcheck':
            return
        release = release_path(target,profile)
        private = {*profile.get('native_executables', []), profile['entry']}
        self.shared.update((digest, release/name) for name, digest in profile['files'].items()
                           if name not in private)


def science_root(explicit):
    if explicit:
        return explicit
    if os.environ.get('MAMBA_ROOT_PREFIX'):
        return Path(os.environ['MAMBA_ROOT_PREFIX'])
    index = Path.home()/'.local/state/scientific-python/installations.json'
    roots = json.loads(index.read_text()) if index.is_file() and not index.is_symlink() else []
    if isinstance(roots,list) and len(roots) == 1 and isinstance(roots[0],str):
        return Path(roots[0])
    raise ValueError('select --science-root from the existing Science installer settings; no default root is invented')


@cache
def shebang_policy():
    policy_path = HERE.parent/'tools/set-python-shebang.py'
    s = importlib.util.spec_from_file_location('trust_policy', policy_path)
    policy = importlib.util.module_from_spec(s);s.loader.exec_module(policy)
    return policy


def trust(path):
    policy = shebang_policy()
    try:
        with policy.directory(path, True):
            pass
    except policy.Problem as exc:
        raise ValueError(str(exc)) from exc


def owned(target, name, *, record=False):
    path = statefile(target,name)
    if not path.exists() and not path.is_symlink():
        return None
    trust(path.parent)
    data = launcher.read_record(target, path, name, object_pairs_hook=payload.unique, whole=True)
    profile = data['profile']
    if profile.get('kind') == 'native':
        validate_native_profile(profile)
    else:
        payload.validate_profile(profile)
    return data if record else profile


def save(target, profile, *, application_version=None):
    directory = statefile(target,profile['name']).parent
    directory.mkdir(mode=0o755,exist_ok=True)
    trust(directory)
    with tempfile.NamedTemporaryFile(mode='w',dir=directory,delete=False) as f:
        tmp = Path(f.name)
        try:
            data = dict(manager=MANAGER, target=str(target), profile=profile)
            if application_version:
                data['application_version'] = application_version
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
            tmp.chmod(0o644)
            os.replace(tmp,statefile(target,profile['name']))
        finally:
            tmp.unlink(missing_ok=True)


def usb_build_environment(exe):
    """Use the selected Science SDK with the existing native/build.sh recipe."""
    prefix = Path(exe).parent.parent
    env = dict(os.environ)
    env['PATH'] = str(prefix/'bin')+os.pathsep+env.get('PATH', os.defpath)
    env['PKG_CONFIG_LIBDIR'] = str(prefix/'lib/pkgconfig')+os.pathsep+str(prefix/'share/pkgconfig')
    env.pop('PKG_CONFIG_PATH', None)
    env.pop('PKG_CONFIG_SYSROOT_DIR', None)
    return env


def usb_requirements(exe):
    prefix = Path(exe).parent.parent
    env = usb_build_environment(exe)
    checks = tool_checks(USB_TOOLS, env)
    if shutil.which('pkg-config', path=env['PATH']):
        for name in USB_LIBS:
            libdir = pkg_config('--variable=libdir', name, env)
            version = pkg_config('--modversion', name, env)
            valid = libdir and Path(libdir).resolve() == (prefix/'lib').resolve()
            checks.append(check('native development library', name, version if valid else None,
                                detail=f'expected SDK in {prefix}/lib'))
    return env, checks


def check(kind, name, value, *, optional=False, detail='', status=None):
    return dict(kind=kind, name=name, value=value, optional=optional, detail=detail,
                status=status or ('available' if value else 'missing'))


def command_path(name, env):
    # An explicitly named system executable (such as GNU time) must be that file.
    if Path(name).is_absolute():
        return name if Path(name).is_file() and os.access(name, os.X_OK) else None
    return shutil.which(name, path=env.get('PATH', os.defpath))


def tool_checks(names, env):
    return [check('native build tool', name, command_path(name, env)) for name in names]


def pkg_config(option, name, env=None):
    result = subprocess.run(['pkg-config', option, name], env=env, capture_output=True,
                            text=True, timeout=15)
    return result.stdout.strip() if result.returncode == 0 else None


def preview_checks():
    progress('Checking Meson, Ninja, compiler and native development libraries.', verbose_only=True)
    checks = tool_checks(PREVIEW_TOOLS, os.environ)
    if shutil.which('meson'):
        version = subprocess.check_output(['meson', '--version'], text=True, timeout=15).strip()
        match = re.match(r'^(\d+)\.(\d+)\.(\d+)', version)
        if not match or tuple(map(int, match.groups())) < (0, 64, 0):
            checks.append(check('native build tool version', 'meson', version, detail='requires >= 0.64.0',
                                status='incompatible'))
    if shutil.which('pkg-config'):
        checks.extend(check('native development library', name, pkg_config('--modversion', name))
                      for name in PREVIEW_LIBS)
    if shutil.which('c++'):
        name = 'libboost_program_options.so'
        library = subprocess.check_output(['c++', '-print-file-name='+name], text=True, timeout=15).strip()
        # Dependency-only preprocessing checks the header without generating any object.
        header = subprocess.run(['c++', '-M', '-x', 'c++', '-'], input='#include <boost/program_options.hpp>\n',
                                text=True, capture_output=True, timeout=15)
        checks.append(check('native development library', 'Boost.Program_options',
                            library if library != name and Path(library).is_file() and header.returncode == 0 else None))
    return checks


def blockers(checks):
    return [item for item in checks if item['status'] != 'available' and not item['optional']]


def dependency_error(items):
    return MissingDependency('; '.join(f"{x['kind']} {x['name']} ({x['detail'] or x['status']})" for x in items))


def usb_helpers(src, exe, work):
    directory=src/'apps/capture/usb/vrecorder/native'
    directory.mkdir(parents=True,exist_ok=True)
    for name in ('build.sh','packet_bridge.c','ffv1_crc.c'):
        original=ROOT/'apps/capture/usb/vrecorder/native'/name
        if original.is_symlink():raise ValueError('native source symlink refused')
        shutil.copyfile(original,directory/name)
    env, checks = usb_requirements(exe)
    if missing := blockers(checks):
        raise dependency_error(missing)
    env['TMPDIR'] = str(work)
    try:
        result = subprocess.run(['sh',str(directory/'build.sh')],env=env,capture_output=True,text=True,timeout=180)
    except subprocess.SubprocessError as exc:
        raise ValueError('USB Full native/build.sh failed: '+str(exc)) from exc
    if result.returncode:
        raise ValueError('USB Full native/build.sh failed:\n'+(result.stdout+result.stderr)[-16000:])
    names=[]
    for name in ('packet_bridge','ffv1_crc'):
        f=directory/name
        if not f.is_file() or f.read_bytes()[:4]!=b'\x7fELF':raise ValueError('native build did not produce ELF: '+name)
        names.append(str(f.relative_to(src)))
    payload.native_probe(dict(environment='science',interpreter=exe,native_executables=names),src)
    return names


def build(name, entry, platform, root, work, *, operation=None):
    operation = operation or OperationWork(ExitStack())
    if name == 'cam-imgcheck':
        profile = payload.read_profile(HERE.parent/'config/cam-imgcheck.json')
        for path, digest in profile['files'].items():
            _, actual = operation.asset(f"{profile['source']}/{path}", entry=path == profile['entry'])
            if actual != digest:
                raise ValueError(f'Cam-imgcheck source checksum mismatch: {path}')
        return profile, operation
    env, exe = runtime(entry, platform, root)
    files = {path: operation.asset(path, entry=path == entry['path'])[1] for path in paths_for(entry)}
    native = []
    if name == 'vrecorder-usb.py':
        source = work/'payload'
        native = usb_helpers(source, exe, work)
        for path in (source/'apps/capture/usb/vrecorder/native').iterdir():
            if path.is_file():
                files[str(path.relative_to(source))] = hashlib.sha256(path.read_bytes()).hexdigest()
    suffix = hashlib.sha256(json.dumps([files, exe], sort_keys=True).encode()).hexdigest()[:12]
    standalone = name in STANDALONE
    version = entry['version']+'-'+suffix if standalone else PYTHON_LAYOUT+suffix
    profile = dict(name=name, version=version, source='payload', category='bin-rpi' if entry['rpi'] else 'bin',
                   entry=entry['path'], environment=env, interpreter=exe, dependencies=entry.get('python', []),
                   import_root='scripts/install' if standalone else 'apps/capture/usb', verify_imports=[],
                   version_output=f"{name} {entry['version']}" if standalone else None, files=files)
    if native:
        profile['native_executables'] = native
        return profile, (operation, source)
    return profile, operation


def stage_python(target, profile, source, stage, operation, work):
    filenames = profile['files']
    if isinstance(source, tuple):
        source, built = source
    else:
        built = None
    if isinstance(source, OperationWork):
        prefix = profile['source'] + '/' if profile['name'] == 'cam-imgcheck' else ''

        def read(name):
            if built and (built/name).is_file():
                data = (built/name).read_bytes()
                return data, hashlib.sha256(data).hexdigest()
            return source.asset(prefix + name, entry=name == profile['entry'])
    else:
        def read(name):
            data = payload.contents(source/profile['source'], name)
            return data, hashlib.sha256(data).hexdigest()

    # Count the worst case, including files that could be linked successfully.
    estimated = 128 * 1024 + sum(len(read(name)[0]) for name in filenames)
    if shutil.disk_usage(stage.parent).free < estimated:
        raise OSError(f'Insufficient storage for {profile["name"]}. Free space on {target} and retry.')
    owner = target.stat().st_uid
    stage.mkdir(mode=0o755)
    native = profile.get('native_executables', ())
    for name, digest in filenames.items():
        dst = stage/name
        dst.parent.mkdir(parents=True, exist_ok=True)
        executable = name == profile['entry'] or name in native
        if (not executable and (existing := operation.shared.get(digest)) and
                payload.link_shared(existing, dst, digest, target/'lib', owner, verified=operation.verified_files)):
            continue
        data, actual = read(name)
        if actual != digest:
            raise ValueError(f'Source checksum mismatch: {name}')
        if name == profile['entry']:
            data = b'#!' + profile['interpreter'].encode() + b'\n' + data.partition(b'\n')[2]
        with dst.open('xb') as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), 0o755 if executable else 0o644)
            os.fsync(stream.fileno())
    imports = operation.verified_dependencies(profile)
    reuse = bool(imports and set(profile['dependencies']).issubset(imports['imported']))
    cache = work/'probe-cache'
    cache.mkdir(exist_ok=True)
    payload.verify(profile, stage, verified=operation.verified_files, verified_imports=reuse,
                   cache=cache, capture=True)



def engine(profile, source, target, action, work):
    specfile=work/'profile.json';specfile.write_text(json.dumps(profile))
    args=['bash',str(HERE/'install_sci_apps.sh'),'--profile',str(specfile),'--source',str(source),'--target',str(target)]
    args.append('--'+action)
    if action == 'remove':
        args += ['--approve', profile['name']]
    env=dict(os.environ)
    cache = work/'probe-cache'
    cache.mkdir(exist_ok=True)
    env['SCI_APP_PROBE_CACHE'] = str(cache)
    if profile['environment']=='science':env['SCIENCE_APP_PYTHON']=profile['interpreter']
    env.pop('SCI_APP_IMPORT_REPORT_FD', None)
    result = subprocess.run(args, capture_output=True, text=True, env=env)
    if not result.returncode:
        warnings = (line for line in result.stdout.splitlines() if re.search(r'\bwarning\b', line, re.IGNORECASE))
        for line in dict.fromkeys((*result.stderr.splitlines(), *warnings)):
            if line:
                progress(line)
    else:
        progress((result.stderr or result.stdout).rstrip(), verbose_only=True)
    if result.returncode:
        raise ValueError((result.stderr or result.stdout).strip()[-16000:] or f'payload engine exited {result.returncode}')


def owned_names(target):
    directory = statefile(target, 'unused').parent
    if not directory.exists() and not directory.is_symlink():
        return []
    trust(directory)
    names = {p.stem for p in directory.glob('*.json') if p.name != 'cam-preview-last-error.json'}
    names.update(path.name[len('.python-'):-len('-transaction')]
                 for path in directory.glob('.python-*-transaction'))
    if (directory/'.cam-preview-transaction').exists():
        names.add('cam-preview')
    return sorted(names)


def target_check(target):
    if not target.is_absolute() or target != target.resolve() or target == Path('/'):
        raise ValueError('canonical absolute target required')
    if target.is_relative_to(ROOT) or ROOT.is_relative_to(target):
        raise ValueError('overlapping source and target')
    trust(target.parent)
    for path in (target, target/'bin', target/'bin-rpi', target/'lib',
                 statefile(target, 'unused').parent):
        if path.exists() or path.is_symlink():
            trust(path)


def require_write_access(target):
    """Reject writes to an inaccessible prefix before building the plan."""
    registry = statefile(target, 'manager').parent
    lock = registry/'manager.lock'
    for path in (target, target/'bin', target/'bin-rpi', target/'lib', registry, lock):
        if path == lock and not os.path.lexists(lock):
            continue
        existing = path
        while not os.path.lexists(existing):
            existing = existing.parent
        mode = os.W_OK if existing == lock else os.W_OK | os.X_OK
        if os.access(existing, mode, effective_ids=True):
            continue
        hint = 'Run the same command with sudo or select a writable --target.'
        if os.geteuid() == 0:
            hint = 'Select a writable --target or check the filesystem permissions.'
        raise PermissionError(f'Write access required for {existing}. {hint} '
                              'Use --plan to inspect the operation without changes.')


@contextmanager
def manager_lock(target, write):
    if not write:
        yield
        return
    for path in (target, target/'lib', statefile(target, 'unused').parent):
        try:
            path.mkdir(mode=0o755)
        except FileExistsError:
            pass
        else:
            transaction.sync_directory(path.parent)
        trust(path)
    path = statefile(target, 'manager').with_name('manager.lock')
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, 'rb') as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError('untrusted manager lock')
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def platform_entry(profile):
    return dict(rpi=profile['category']=='bin-rpi', native=profile.get('kind')=='native',
                description='Managed legacy application')


def available_catalog(entries):
    windows = json.loads((HERE/'windows/windows-catalog.json').read_text(encoding='utf-8'))
    rows = []
    for name, entry in entries.items():
        environments = {platform: runtime(entry, platform, None)[0]
                        for platform in PLATFORMS if supported(entry, platform)}
        if name in windows:
            environments['windows'] = 'science'
        rows.append(dict(entry, name=name, platforms=list(environments), environments=environments,
                         native_build=build_requirements(entry)))
    return rows


def selection(a, entries, platform):
    if (a.all or a.category) and a.action != 'install':
        names = owned_names(a.target)
        if a.category:
            names = [name for name in names if entries.get(name, {}).get('category') == a.category]
        if (platform == 'rpi' and a.action == 'diagnose' and a.category in (None, 'camera')
                and 'cam-preview' in entries and 'cam-preview' not in names):
            names.append('cam-preview')
    elif a.app:
        names = a.app
    else:
        names = [name for name, entry in entries.items() if not a.category or entry.get('category') == a.category]
    chosen, excluded = [], []
    for name in names:
        entry = entries.get(name)
        if name == 'cam-preview' and platform == 'rpi' and a.action == 'install' and (
                a.no_cam_preview or (not a.app and not getattr(a, 'with_cam_preview', False))):
            excluded.append(dict(name=name,selected=False,status='SKIPPED',reason='optional native preview; select --with-cam-preview or --app cam-preview'))
        elif entry and not supported(entry, platform) and (a.action == 'install' or name == 'cam-preview'):
            reason = entry.get('limitations', 'available on '+', '.join(entry.get('platforms', ['rpi'])))
            excluded.append(dict(name=name,selected=False,status='UNSUPPORTED',reason=reason,requested=bool(a.app)))
        else:
            chosen.append(name)
    return chosen, excluded


def list_applications(items, installed, platform, *, numbered=False):
    for index, (name, entry) in enumerate(items, 1):
        labels = []
        if name in installed:
            labels.append('installed')
        elif supported(entry, platform):
            labels.append('available')
        if not supported(entry, platform):
            labels.append('unsupported on this host')
        prefix = f'{index:2}. ' if numbered else ''
        title = entry.get('title', name)
        description = entry.get('description')
        details = f' | {description}' if description else ''
        print(f'{prefix}{title} [{", ".join(labels)}] ({name}){details}')


def prompt(a, entries, platform):
    installed = owned_names(a.target)
    maintenance = a.action != 'install'
    applications = {**entries, **{name: {'title': name, 'platforms': [platform]}
                                   for name in installed if name not in entries}}
    selectable = list(applications.items())
    if maintenance:
        selectable = [(name, entry) for name, entry in selectable
                      if name in installed or (a.action == 'diagnose' and name == 'cam-preview' and platform == 'rpi')]
    can_add_native = (not maintenance and platform == 'rpi' and 'cam-preview' in entries
                      and not getattr(a, 'no_cam_preview', False))
    available = sum(supported(entry, platform) for entry in entries.values())
    print(f'Scientific Imaging {SUITE_VERSION} | Installer {INSTALLER_VERSION}')
    print(f'{PLATFORMS[platform]} | {a.target}')
    print(f'{available} available on this platform | {len(installed)} installed')
    selectable_plan = a.action != 'diagnose' and not getattr(a, 'plan', False)
    while True:
        mode = ' (read-only plan)' if getattr(a, 'plan', False) else ''
        print(f'\n{a.action.capitalize()}{mode}')
        print(f'1. {a.action.capitalize()} all installed applications' if maintenance
              else '1. Install standard applications (recommended)')
        print('2. Select a category')
        print('3. Select individual applications')
        print('4. List applications and installation status')
        if can_add_native:
            print('5. Install standard applications and build native cam-preview')
        if selectable_plan:
            print('P. Switch read-only planning on or off')
        print('0. Exit')
        choice = input('Selection [1]: ').strip().lower() or '1'
        if choice == 'p' and selectable_plan:
            a.plan = not getattr(a, 'plan', False)
            continue
        if choice == '0':
            return False
        if choice == '5' and can_add_native:
            a.all = True
            a.with_cam_preview = True
            return True
        if choice == '1':
            a.all = True
            return True
        if choice == '2':
            categories = list(CATEGORIES.items())
            for index, (_, label) in enumerate(categories, 1):
                print(f'{index}. {label}')
            value = input('Category number (0 returns): ').strip()
            if not value or value == '0':
                continue
            if value.isascii() and value.isdecimal() and 1 <= int(value) <= len(categories):
                a.category = categories[int(value)-1][0]
                return True
        elif choice == '3':
            if not selectable:
                print('No managed applications available for this operation.')
                continue
            list_applications(selectable, installed, platform, numbered=True)
            values = input('Application numbers, separated by spaces (0 returns): ').split()
            if not values or values == ['0']:
                continue
            if all(value.isascii() and value.isdecimal() and 1 <= int(value) <= len(selectable) for value in values):
                a.app = list(dict.fromkeys(selectable[int(value)-1][0] for value in values))
                return True
        elif choice == '4':
            list_applications(applications.items(), installed, platform)
            continue
        print('Invalid selection.')


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['install','diagnose','update','remove','list'])
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--app', action='append', default=[], metavar='NAME')
    scope.add_argument('--all', action='store_true', help='install standard compatible apps, or select managed apps for maintenance')
    scope.add_argument('--category', choices=CATEGORIES, help='select a category of applications')
    parser.add_argument('--target', type=Path, default=Path('/opt/sci'))
    parser.add_argument('--science-root', type=Path)
    parser.add_argument('--version', action='version', version='SPi application installer '+INSTALLER_VERSION)
    parser.add_argument('--plan', '--dry-run', action='store_true')
    parser.add_argument('--json', action='store_true', help='emit schema 1 catalog or plan')
    parser.add_argument('--verbose', action='store_true', help='show per-application progress and details')
    parser.add_argument('--debug', action='store_true', help='show verbose output and complete component diagnostics')
    preview = parser.add_mutually_exclusive_group()
    preview.add_argument('--with-cam-preview', action='store_true', help='include the optional native Pi preview with --all or --category camera')
    preview.add_argument('--no-cam-preview', action='store_true', help='omit the native Pi preview during installation')
    parser.add_argument('--approve-all', action='store_true', help='authorize removal of all managed applications')
    parser.add_argument('--repair', action='store_true', help='recover one managed application and restore its payload or launcher')
    parser.add_argument('--rebuild', '--reinstall', dest='rebuild', action='store_true',
                        help='compile a fresh replacement for the installed native cam-preview')
    parser.add_argument('--remove-build-deps', action='store_true', help='separate cleanup of attributed native build packages')
    parser.add_argument('--approve-remove-build-deps', action='store_true', help='explicitly approve the reviewed build package removal')
    args = parser.parse_args()
    args.verbose |= args.debug
    if args.approve_remove_build_deps and not args.remove_build_deps:
        parser.error('--approve-remove-build-deps requires --remove-build-deps')
    if args.remove_build_deps and (args.action != 'remove' or args.all or args.category or args.app or args.approve_all):
        parser.error('use 04-remove.sh --remove-build-deps as a separate operation')
    if args.with_cam_preview and not (args.action == 'install' and (args.all or args.category == 'camera')):
        parser.error('--with-cam-preview requires install --all or --category camera')
    if args.rebuild and not (args.action in ('install','update') and args.app == ['cam-preview'] and not args.repair and not args.no_cam_preview):
        parser.error('--rebuild/--reinstall requires --app cam-preview')
    if args.action == 'list':
        return parser, args
    if args.json and not args.plan:
        parser.error('--json requires --plan for lifecycle operations')
    if args.no_cam_preview and args.action != 'install':
        parser.error('--no-cam-preview is an installation option')
    if args.approve_all and not (args.action == 'remove' and args.all):
        parser.error('--approve-all requires remove --all')
    if args.action == 'remove' and args.all and not (args.plan or args.approve_all):
        parser.error('review --all --plan, then supply --all --approve-all for bulk removal')
    if args.action == 'remove' and args.category and not args.plan:
        parser.error('review the category plan, then select explicit --app names or use the interactive removal menu')
    if args.repair and not (args.action == 'install' and len(args.app) == 1 and not args.no_cam_preview):
        parser.error('--repair requires install --app NAME')
    if len(args.app) != len(set(args.app)):
        parser.error('duplicate --app')
    return parser, args


def dependencies(entry, exe, environment, cache, *, build=True, reason='', operation=None):
    checks = []
    if environment != 'native':
        modules = tuple(dict.fromkeys(entry.get('python', [])+entry.get('optional_python', [])))
        if exe:
            key = environment, exe
            reports = operation.imports if operation is not None else cache
            try:
                stamp = payload.interpreter_stamp(exe)
            except OSError:
                stamp = None
            last_stamp, known = reports.get(key, (None, {}))
            if stamp != last_stamp:
                known = {}
            remaining = tuple(name for name in modules if name not in known)
            if exe not in known or remaining:
                scope = ', '.join(remaining) if remaining else 'interpreter'
                progress(f'Checking {environment} Python ({scope}).', verbose_only=True)
                parent = operation.scratch() if operation else work_directory()
                with tempfile.TemporaryDirectory(prefix='sci-probe-', dir=parent) as temp:
                    result = payload.python_checks(environment, exe, remaining, Path(temp))
                if result[0][1] == 'available':
                    known.update((name, (status, value)) for name, status, value in result)
                    reports[key] = stamp, known
                else:
                    # A failed group startup cannot establish anything about
                    # modules other than those already checked successfully.
                    known = {name: (status, value) for name, status, value in result}
            for name in (exe, *modules):
                if name not in known:
                    continue
                status, value = known[name]
                kind = 'Python interpreter' if name == exe else 'Python module'
                checks.append(check(kind, name, value if status == 'available' else None,
                                    status=status, detail='' if status == 'available' else value,
                                    optional=name in entry.get('optional_python', [])))
        else:
            checks.append(check('Python interpreter', environment, None, detail=reason))
        env = usb_build_environment(exe) if exe and entry.get('build') == 'science-ffmpeg' else os.environ
        for field in ('commands','optional_commands'):
            for name in entry.get(field, []):
                key = 'command', name, env.get('PATH', os.defpath)
                if key not in cache:
                    cache[key] = command_path(name, env)
                checks.append(check('external command', name, cache[key], optional=field == 'optional_commands'))
    if build and entry.get('native'):
        if 'preview' not in cache:
            cache['preview'] = preview_checks()
        checks.extend(cache['preview'])
    elif build and exe and entry.get('build') == 'science-ffmpeg':
        if 'usb' not in cache:
            _, cache['usb'] = usb_requirements(exe)
        checks.extend(cache['usb'])
    return checks


def prime_dependencies(a, names, entries, platform, operation):
    if len(names) < 4 or a.repair or a.action not in ('install', 'update'):
        return
    grouped = {}
    for name in names:
        entry = entries.get(name)
        if not entry or entry.get('native') or not supported(entry, platform):
            continue
        root = a.science_root
        if platform == 'ubuntu' and not root and entry.get('runtime') != 'system':
            try:
                previous = owned(a.target, name) if a.action == 'update' else None
                root = (Path(previous['interpreter']).parents[3] if previous and previous.get('environment') == 'science'
                        else science_root(root))
            except ERRORS:
                continue
        env, exe = runtime(entry, platform, root)
        if not exe:
            continue
        try:
            stamp = payload.interpreter_stamp(exe)
        except OSError:
            continue
        if exe not in grouped:
            grouped[exe] = env, stamp, {}
        grouped[exe][2].update(dict.fromkeys((*entry.get('python', ()), *entry.get('optional_python', ()))))
    if not grouped:
        return
    base = operation.scratch()

    def load(exe, env, stamp, modules):
        with tempfile.TemporaryDirectory(prefix='sci-probe-', dir=base) as directory:
            result = payload.python_checks(env, exe, tuple(modules), Path(directory))
        if result[0][1] == 'available':
            return (env, exe), (stamp, {name: (status, value) for name, status, value in result})
        return None

    with ThreadPoolExecutor(max_workers=min(3, len(grouped))) as pool:
        pending = [pool.submit(load, exe, env, stamp, modules) for exe, (env, stamp, modules) in grouped.items()
                   if operation.imports.get((env, exe), (None,))[0] != stamp]
        for task in pending:
            if result := task.result():
                key, checks = result
                operation.imports[key] = checks


def describe(target, profile, entry, platform, root):
    env, exe = runtime(entry, platform, root)
    category = 'bin-rpi' if entry['rpi'] else 'bin'
    if profile:
        exe = profile.get('interpreter')
        env = profile.get('environment','native')
        category = profile['category']
    name = entry['name']
    command = target/category/name
    return dict(name=name, title=entry.get('title',name), description=entry.get('description',''),
                category=entry.get('category'), managed=bool(profile), environment=env,
                interpreter=exe, command=str(command), path_resolution=shutil.which(name),
                installed_version=profile['version'] if profile else None,
                limitations=entry.get('limitations'), hardware=entry.get('hardware'),
                native_build=build_requirements(entry), source_version=entry.get('version'))


def elapsed(seconds):
    milliseconds = round(seconds * 1000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02}:{minutes:02}:{milliseconds // 1000:02}.{milliseconds % 1000:03}'


def application_version(record, entry=None):
    if not record:
        return None
    old = record['profile']
    if version := record.get('application_version') or old.get('application_version'):
        return version
    if old['name'] in STANDALONE or old['name'] == 'cam-imgcheck':
        return (old.get('version_output') or '').rpartition(' ')[2] or None
    # Older generic receipts store only hashes. Match the catalog entry to
    # the installed entry point without executing older applications.
    if entry and entry.get('version') and entry.get('path') == old.get('entry'):
        try:
            relative = payload.relative(entry['path'])
            checksum = old['files'][old['entry']]
            data = payload.contents(ROOT, relative)
            body = data.partition(b'\n')[2]
            if hashlib.sha256(b'#!/usr/bin/env python3\n' + body).hexdigest() == checksum:
                return entry['version']
            runtime = release_path(Path(record['target']), old)
            installed = payload.contents(runtime, relative)
            payload.check_entry(installed, checksum, runtime / relative, old['interpreter'])
            for statement in ast.parse(installed).body:
                if (isinstance(statement, ast.Assign) and isinstance(statement.value, ast.Constant)
                        and any(isinstance(target, ast.Name) and target.id in ('VERSION', '__version__')
                                for target in statement.targets)):
                    version = statement.value.value
                    if isinstance(version, str) and re.fullmatch(r'\d+(?:\.\d+)+', version):
                        return version
        except (OSError, ValueError, SyntaxError):
            pass
    return None


def installed_suite(target):
    for name in ('spi', 'spi-docs'):
        try:
            if record := owned(target, name, record=True):
                return output.version_label(application_version(record))
        except ERRORS:
            return 'Unknown'
    return 'Unknown' if owned_names(target) else '-'


def lifecycle_row(report, row):
    status = row['status']
    info = report['_versions'].get(row['name'], {})
    installed = output.version_label(info.get('before'), present=info.get('present', False))
    target = output.version_label(info.get('target'))
    result = {
        'KEEP': 'Keep', 'REPAIRED': 'Repair', 'REMOVED': 'Remove',
        'FAIL': 'Error', 'MISSING DEPENDENCY': 'Error', 'REBUILD REQUIRED': 'Error',
        'UNSUPPORTED': 'Error' if row.get('requested') else 'Skipped', 'SKIPPED': 'Skipped',
    }.get(status)
    if result is None:
        result = info.get('operation') or (
            output.version_action(info.get('before'), info.get('target')) if info.get('present') else 'Install')
    if result == 'Remove':
        target = '-'
    if result == 'Keep' or (not report['plan'] and result in ('Error', 'Skipped')):
        target = info.get('current', installed)
    messages = [row['reason']] if row.get('reason') else []
    if packages := row.get('system_packages'):
        if packages.get('index_refresh_required'):
            messages.append('APT index refresh required for ' + ', '.join(packages['requested']))
        elif packages['install']:
            messages.append('System packages to add: ' + ', '.join(packages['install']))
    for check in row.get('dependencies', ()):
        if check['status'] != 'available':
            message = f"{check['status']}: {check['kind']} {check['name']}"
            if check['optional']:
                message += ' (optional)'
            if check['detail']:
                message += ': ' + check['detail']
            messages.append(message)
    details = []
    if 'command' in row:
        details.append(f"Interpreter: {row['interpreter'] or row['environment']}")
        details.append(f"Command: {row['command']}")
    if old := info.get('old_payload'):
        details.append(f'Installed payload: {old}')
        details.append(f"Installed runtime: {report['target']}/lib/{row['name']}-{old}")
    if candidate := info.get('target_payload'):
        details.append(f'Target payload: {candidate}')
        details.append(f"Target runtime: {report['target']}/lib/{row['name']}-{candidate}")
    if row.get('limitations'):
        details.append(row['limitations'])
    if row.get('native_build'):
        details.append('Native build: ' + ', '.join(row['native_build']['tools']))
    return dict(name=row['name'], before=installed, after=target, action=result,
                warnings=messages, details=details, reason=info.get('change_reason'),
                shared_components=info.get('shared_components', ()))


def display(report, *, verbose=False):
    if report['action'] in ('install', 'update'):
        rows = [lifecycle_row(report, row) for row in report['applications']
                if row['selected'] or row.get('requested')]
        output.lifecycle_summary(report['action'], report['_suite_before'], report['_suite_after'], rows,
                                 plan=report['plan'], verbose=verbose, source=report['suite_version'])
        if verbose:
            print(f"Platform: {report['platform_label']} | Target: {report['target']}")
            for row in report['applications']:
                if not row['selected'] and not row.get('requested'):
                    print(f"{row['status']} {row['name']} | {row.get('reason', '')}")
        if report['known_payload_bytes'] is not None:
            print(f"Selected Python payloads: approximately {report['known_payload_bytes']/1024**2:.1f} MiB before filesystem overhead and native binaries")
        if report['native_build_failures']:
            print(f"Native build failures: {report['native_build_failures']}")
        print('Result: ' + report['result'])
        print('Elapsed time: ' + elapsed(report['elapsed_seconds']))
        return
    operation = f"{report['action'].capitalize()} plan" if report['plan'] else report['action'].capitalize()
    detailed = verbose or report['action'] == 'diagnose' or report['plan']
    print(f"\n{operation} | {report['platform_label']} | {report['target']}")
    print(f"Selected: {report['selected_count']}")
    for row in report['applications']:
        if not detailed and report['scope'] != 'individual' and row['status'] == 'KEEP':
            continue
        reason = row.get('reason','')
        print(f"{row['status']:<20} {row['name']}" + (f" | {reason}" if reason else ''))
        if row.get('source_version') and row['name'] == 'cam-preview':
            print('  Source version: '+row['source_version'])
        if row.get('installed_application_version'):
            print('  Installed cam-preview version: '+row['installed_application_version'])
        if provisioning := row.get('system_packages'):
            if provisioning.get('index_refresh_required'):
                print('  APT index refresh required to resolve: '+', '.join(provisioning['requested']))
            else:
                print('  System packages to add: '+(', '.join(provisioning['install']) or 'none'))
        if 'command' in row and detailed:
            present = f"installed {row['installed_version']}" if row['managed'] else 'no managed record'
            print(f"  {row['interpreter'] or row['environment']} | {row['command']} | {present}")
            if report['action'] == 'diagnose':
                print(f"  PATH: {row['path_resolution'] or 'absent'}")
                if row['path_resolution'] != row['command']:
                    print('  LIMITED: command is absent or shadowed on PATH')
            if row['native_build'] and report['action'] in ('install','update'):
                print('  Native build: '+', '.join(row['native_build']['tools']))
        for item in row.get('dependencies', []):
            if item['status'] != 'available':
                print(f"  {item['status']}: {item['kind']} {item['name']}"+
                      (' (optional)' if item['optional'] else '')+
                      (': '+item['detail'] if item['detail'] else ''))
        if row.get('limitations'):
            print('  LIMITED: '+row['limitations'])
    if report.get('known_payload_bytes') is not None:
        print(f"Selected Python payloads: approximately {report['known_payload_bytes']/1024**2:.1f} MiB before filesystem overhead and native binaries")
    print('Result: '+report['result'])
    if report['counts']:
        print('  '+', '.join(f'{key}: {value}' for key,value in report['counts'].items()))
    if report['native_build_failures']:
        print(f"Native build failures: {report['native_build_failures']}")
    print('Elapsed time: '+elapsed(report['elapsed_seconds']))


def run(a, entries, platform, *, plan, operation=None):
    started = time.monotonic()
    reporter = output.Progress(verbose=getattr(a, 'verbose', False), json_output=getattr(a, 'json', False))
    token = ACTIVE_PROGRESS.set(reporter)
    try:
        with ExitStack() as resources:
            report, result = run_selection(a, entries, platform, plan, operation or OperationWork(resources))
    finally:
        reporter.clear()
        ACTIVE_PROGRESS.reset(token)
    report['elapsed_seconds'] = time.monotonic() - started
    return report, result


def run_selection(a, entries, platform, plan, operation):
    a.plan = plan
    reporter = ACTIVE_PROGRESS.get()
    progress(f'Preparing {a.action} plan.' if plan else f'Checking selected applications for {a.action}.')
    names, excluded = selection(a, entries, platform)
    managed = owned_names(a.target)
    if a.all and a.action == "install":
        names.extend(sorted(RETIRED_COMMANDS.intersection(managed)))
    additions = set()
    if a.all and a.action == 'update' and managed:
        additions = {name for name in STANDALONE if name in entries and name not in managed}
        names.extend(sorted(additions))
    scope = ('all compatible' if a.action == 'install' else 'all managed') if a.all else a.category or 'individual'
    report = dict(schema=1, suite_version=SUITE_VERSION, installer_version=INSTALLER_VERSION,
                  action=a.action, plan=plan, platform=platform,
                  platform_label=PLATFORMS[platform], target=str(a.target), scope=scope,
                  catalog_count=len(entries), selected_count=len(names), applications=[],
                  managed_at_start=managed, known_payload_bytes=None)
    if a.action in ('install', 'update'):
        report.update(_versions={}, _suite_before=installed_suite(a.target))
    sizes = None
    if plan and a.action == 'install' and not a.repair:
        try:
            sizes = sum((ROOT/payload.relative(path)).stat().st_size
                        for name in names if name in entries and name != 'cam-imgcheck'
                        and not entries[name].get('native') for path in paths_for(entries[name]))
            if 'cam-imgcheck' in names:
                pilot = json.loads((HERE.parent/'config/cam-imgcheck.json').read_text())
                sizes += sum((ROOT/pilot['source']/name).stat().st_size for name in pilot['files'])
        except (OSError,ValueError):
            # Component validation below reports an incomplete source separately.
            sizes = None
    report['known_payload_bytes'] = sizes
    rows = report['applications']
    cache = {}
    prime_dependencies(a, names, entries, platform, operation)
    for index, name in enumerate(names,1):
        if reporter:
            reporter.update(f'[{index}/{len(names)}] {name}')
        row = dict(name=name, selected=True)
        rows.append(row)
        version = {}
        operation.version = version
        if '_versions' in report:
            report['_versions'][name] = version
        try:
            entry = entries.get(name)
            version['target'] = entry.get('version') if entry else None
            journal_path = transaction.Transaction.path(a.target, name)
            recovered = False
            if os.path.lexists(journal_path):
                if plan or a.action == 'diagnose':
                    row.update(managed=name in managed, status='READY' if plan else 'FAIL',
                               reason='Interrupted installation. Repeat the update or run --repair.')
                    version['operation'] = 'Repair'
                    continue
                with transaction.prefix_lock(a.target):
                    transaction.Transaction(a.target, name).recover()
                recovered = True
            record = owned(a.target, name, record=True)
            old = record['profile'] if record else None
            version.update(before=application_version(record, entry), present=bool(old),
                           old_payload=old['version'] if old else None)
            if (a.action == 'update' or getattr(a,'rebuild',False)) and not old and name not in additions and not recovered:
                raise ValueError('no managed installation; use install to select a new application')
            if old and name in RETIRED_COMMANDS and a.action in ("install", "update"):
                removal = argparse.Namespace(**{**vars(a), "action": "remove"})
                status = python_component(removal, name, {}, platform, None, operation=operation)
                row.update(status=status, reason="retired command; remove managed installation")
                version['operation'] = 'Remove'
                continue
            if not entry and old:
                entry = platform_entry(old)
            if not entry:
                raise ValueError('unknown application')
            entry = dict(entry, name=name)
            if a.action == 'update' and (name not in entries or not supported(entry,platform)):
                raise ValueError('managed release has no supported update in this source')
            root, reason = a.science_root, ''
            if (platform == 'ubuntu' and a.action in ('install','update') and not entry['rpi']
                    and entry.get('runtime') != 'system'):
                try:
                    root = (Path(old['interpreter']).parents[3] if (a.action == 'update' or a.repair) and not root
                            and old and old.get('environment') == 'science' else science_root(root))
                    if not root.is_absolute() or root != root.resolve() or not (root/'envs/science/conda-meta').is_dir():
                        raise ValueError(f'{root} does not contain an existing science environment')
                except ValueError as exc:
                    root, reason = None, str(exc)
            use_installed = a.action in ('diagnose','remove') or a.repair
            row.update(describe(a.target, old if use_installed else None, entry, platform, root))
            row['managed'] = bool(old)
            row['installed_version'] = old['version'] if old else None
            if name == 'cam-preview' and old and old.get('application_version'):
                row['installed_application_version'] = old['application_version']
            if entry.get('native') and platform == 'rpi' and a.action in ('install','update') and not a.repair:
                if not old and os.path.lexists(a.target/'bin-rpi/cam-preview') and not native_journal(a.target).exists():
                    raise ValueError('unowned preview binary exists; it will not be replaced')
                if not old or getattr(a, 'rebuild', False):
                    native_capacity()
                if reporter:
                    reporter.clear()
                progress('Checking installed system packages for cam-preview.', verbose_only=True)
                system_packages = preview_deps.ensure(plan=plan)
                row['system_packages'] = system_packages
                if plan and (system_packages['install'] or system_packages.get('index_refresh_required')):
                    native_capacity()
                    row.update(status='READY', reason='install the listed system packages before compilation')
                    continue
            missing = []
            inspect = a.action != 'remove' and not a.repair
            if inspect and (a.action != 'diagnose' or old):
                metadata = entry if not use_installed else dict(entry, python=list(dict.fromkeys(
                    old.get('dependencies',[])+entry.get('python',[]))))
                checks = dependencies(metadata, row['interpreter'], row['environment'], cache,
                                      build=a.action != 'diagnose', reason=reason, operation=operation)
                # Structural diagnostics still run if a runtime dependency is missing.
                row['dependencies'] = checks
                missing = blockers(checks)
                if missing and a.action != 'diagnose':
                    raise dependency_error(missing)
            if missing:
                python_component(a,name,{name:entry},platform,root,verify_runtime=False,operation=operation)
                raise dependency_error(missing)
            if entry.get('native'):
                result = native_component(a, platform, version=version)
            else:
                result = python_component(a,name,{name:entry},platform,root,operation=operation)
            if name == 'spi-docs' and not plan:
                if result in ('INSTALLED', 'UPDATED', 'KEEP', 'REPAIRED'):
                    desktop.sync_linux(a.target, install=True, trust=trust)
            if result == 'SKIPPED':
                row['reason'] = 'verified existing installation outside the ownership registry'
            if result in ('INSTALLED', 'UPDATED', 'REPAIRED'):
                if current_record := owned(a.target, name, record=True):
                    current = current_record['profile']
                    row.update(managed=True,installed_version=current['version'])
                    version['target'] = application_version(current_record, entry)
                    if name == 'cam-preview' and current.get('application_version'):
                        row['installed_application_version'] = current['application_version']
                    operation.remember_files(a.target,current)
            elif result == 'KEEP' and old:
                operation.remember_files(a.target,old)
            if recovered and result == 'KEEP':
                result = 'REPAIRED'
            row.update(status=result or 'PASS')
            if version.get('change_reason'):
                row['change_reason'] = version['change_reason']
            if version.get('shared_components'):
                row['shared_components'] = version['shared_components']
        except ERRORS as exc:
            reason = str(exc).strip()
            status = 'FAIL'
            if isinstance(exc, MissingDependency):
                status = 'MISSING DEPENDENCY'
            elif isinstance(exc, NativeRebuildRequired):
                status = 'REBUILD REQUIRED'
            row.update(status=status,
                       reason=reason.splitlines()[0] if reason else type(exc).__name__)
            if not plan and a.action in ('install', 'update'):
                try:
                    current_record = owned(a.target, name, record=True)
                    version['current'] = output.version_label(application_version(current_record, entry),
                                                              present=bool(current_record))
                except ERRORS:
                    pass
            if getattr(a, 'debug', False) and '\n' in reason:
                progress(reason)
            row['native_build_failure'] = any(label in reason for label in
                ('Meson/Ninja build failed','USB Full native/build.sh failed'))
            if name == 'cam-preview' and not plan and a.action in ('install','update') and not a.repair:
                native_error(a.target,reason)
    rows.extend(excluded)
    report['counts'] = {status: sum(row['status'] == status for row in rows)
                        for status in sorted({row['status'] for row in rows})}
    report['native_build_failures'] = sum(bool(row.get('native_build_failure')) for row in rows)
    failures = sum(row['status'] in ('FAIL','REBUILD REQUIRED','MISSING DEPENDENCY') or bool(row.get('requested')) for row in rows)
    successes = sum(row['status'] not in ('FAIL','REBUILD REQUIRED','MISSING DEPENDENCY','UNSUPPORTED','SKIPPED') for row in rows)
    result = 0 if not failures else 2 if successes else 1
    report['result'] = ('SUCCESS','FAILED','PARTIAL')[result]
    if '_suite_before' in report:
        report['_suite_after'] = SUITE_VERSION if plan else installed_suite(a.target)
    return report, result


def main():
    started = time.monotonic()
    os.umask(0o022)
    parser, a = parse_args()
    entries = catalog()
    if a.action == 'list':
        if a.json:
            print(json.dumps(dict(schema=1, installer_version=INSTALLER_VERSION, categories=CATEGORIES, applications=available_catalog(entries)), indent=2))
        else:
            for entry in available_catalog(entries):
                print(f'{entry["name"]:25} {", ".join(entry["platforms"]):20} {entry["description"]}')
        return 0
    platform = system()
    if a.remove_build_deps:
        if platform != 'rpi':
            parser.error('cam-preview build dependencies are managed only on Raspberry Pi OS')
        result = preview_deps.cleanup(plan=a.plan, approved=a.approve_remove_build_deps)
        result['elapsed_seconds'] = time.monotonic() - started
        if a.json:
            print(json.dumps(result, indent=2))
        else:
            print('Build packages selected for removal: '+(', '.join(result['remove']) or 'none'))
            for name, reason in result['retain'].items():
                print(f'Keeping {name}: {reason}')
            print('Elapsed time: '+elapsed(result['elapsed_seconds']))
        return 0
    if a.with_cam_preview and platform != 'rpi':
        parser.error('--with-cam-preview requires Raspberry Pi OS')
    target_check(a.target)
    unknown = set(a.app)-entries.keys()
    if a.action != 'install':
        unknown -= set(owned_names(a.target))
    if unknown:
        parser.error('unknown application: '+', '.join(sorted(unknown)))
    confirmed_plan = False
    if not (a.app or a.all or a.category):
        if a.json or not (sys.stdin.isatty() and sys.stdout.isatty()):
            parser.error(f'select --all, --category or --app NAME; argumentless {a.action} requires a terminal')
        try:
            while True:
                choice = argparse.Namespace(**vars(a))
                if not prompt(choice,entries,platform):
                    return 0
                if a.action == 'diagnose' and not a.plan:
                    a = choice
                    started = time.monotonic()
                    break
                only_plan = choice.plan
                if not only_plan and (a.action == 'install' or owned_names(a.target)):
                    require_write_access(a.target)
                report, result = run(choice,entries,platform,plan=True)
                display(report,verbose=a.verbose)
                if only_plan or result == 1 or not report['selected_count']:
                    return result
                operation = {'install': 'installation', 'update': 'update', 'remove': 'removal'}[a.action]
                answer = input(f'Apply this {operation} plan? [y/N, r returns] ').strip().lower()
                if answer == 'r':
                    continue
                if answer not in ('y','yes'):
                    return 0
                choice.plan = False
                a = choice
                confirmed_plan = True
                started = time.monotonic()
                break
        except (EOFError,KeyboardInterrupt):
            print(f'{a.action.capitalize()} cancelled.')
            return 0
    plan = a.plan
    write = not plan and a.action != 'diagnose' and (a.action == 'install' or bool(owned_names(a.target)))
    if write:
        require_write_access(a.target)
    with manager_lock(a.target, write), ExitStack() as resources:
        operation = OperationWork(resources)
        if a.action == 'update' and not plan and not confirmed_plan:
            report, result = run(a, entries, platform, plan=True, operation=operation)
            changes = any(row['status'] != 'KEEP' for row in report['applications'] if row['selected'])
            if changes or result:
                display(report, verbose=a.verbose)
                report, result = run(a, entries, platform, plan=False, operation=operation)
            else:
                report.update(plan=False, _suite_after=installed_suite(a.target))
        else:
            report, result = run(a, entries, platform, plan=plan, operation=operation)
    report['elapsed_seconds'] = time.monotonic() - started
    if a.json:
        print(json.dumps({key: value for key, value in report.items() if not key.startswith('_')}, indent=2))
    else:
        display(report,verbose=a.verbose)
    return result


def repair_link(target, profile, plan):
    if not profile:
        raise ValueError('repair requires an existing ownership record')
    command, link = check_command(target,profile,allow_absent=True)
    runtime = release_path(target,profile)
    if runtime.stat().st_uid != target.stat().st_uid:
        raise ValueError('payload ownership differs from the installation prefix')
    if profile.get('kind') == 'native':
        native_tree(target,profile,check_link=False)
    else:
        trust(runtime)
        payload.validate(profile,runtime,installed=True)
    if command.is_symlink():
        return 'KEEP'
    if plan:
        return 'READY'
    command.parent.mkdir(mode=0o755,exist_ok=True)
    trust(command.parent)
    command.symlink_to(link)
    transaction.sync_directory(command.parent)
    return 'REPAIRED'


def check_python(target, profile, work, operation, *, checks=False):
    with transaction.prefix_lock(target, shared=True):
        command, _ = check_command(target, profile)
        runtime = release_path(target, profile)
        if runtime.stat().st_uid != target.stat().st_uid:
            raise ValueError('payload ownership differs from the installation prefix')
        verified = operation.verified_files if operation else None
        if checks:
            imports = operation.verified_dependencies(profile) if operation else None
            imported = bool(imports and set(profile['dependencies']).issubset(imports['imported']))
            cache_path = work/'probe-cache'
            cache_path.mkdir(exist_ok=True)
            payload.verify(profile, runtime, command, verified=verified, verified_imports=imported,
                           cache=cache_path, capture=True)
        else:
            payload.validate(profile, runtime, installed=True, verified=verified)


def change_reason(operation, entry, old, new, restoring):
    version = operation.version
    version['target_payload'] = new['version']
    if restoring:
        version.update(operation='Repair', change_reason='Restore the managed payload or launcher')
        return
    if old is None:
        return
    changed = {path for path, digest in new['files'].items() if old['files'].get(path) != digest}
    groups = component_files(entry)
    shared = {name for name, paths in groups.items() if changed.intersection(paths)}
    version['shared_components'] = sorted(shared)
    if old['version'].startswith('1.0.') and new['version'].startswith(PYTHON_LAYOUT):
        version['migration'] = True
        if old['files'].get(new['entry']) == new['files'][new['entry']] and version.get('before') == version.get('target'):
            version.update(operation='Migrate layout', change_reason='Install the smaller application manifest')
            return
    if new['entry'] in changed or version.get('before') != version.get('target'):
        version['change_reason'] = 'Application code or version changed'
    elif shared:
        version.update(operation='Shared components', change_reason=', '.join(sorted(shared)).replace('-', ' '))
    elif old['interpreter'] != new['interpreter'] or old['dependencies'] != new['dependencies']:
        version['change_reason'] = 'Python runtime or requirements changed'
    else:
        version['change_reason'] = 'Packaged files changed'


def python_component(a, name, entries, platform, root, *, verify_runtime=True, operation=None):
    previous = owned(a.target, name, record=True)
    old = previous['profile'] if previous else None
    repair = getattr(a, 'repair', False)
    entry = entries.get(name, {})
    with ExitStack() as resources:
        operation = operation or OperationWork(resources)
        work = Path(resources.enter_context(tempfile.TemporaryDirectory(prefix='sci-apps-', dir=operation.scratch())))
        if a.action in ('diagnose', 'remove'):
            if old is None:
                if name == 'cam-imgcheck' and a.action == 'diagnose':
                    pilot = json.loads((HERE.parent/'config/cam-imgcheck.json').read_text())
                    engine(pilot, ROOT, a.target, 'verify', work)
                    return 'SKIPPED'
                raise ValueError('not managed by this installer: '+name)
            check_python(a.target, old, work, operation, checks=a.action == 'diagnose' and verify_runtime)
            if a.action == 'remove' and not a.plan:
                if name == 'spi-docs':
                    desktop.sync_linux(a.target, install=False, trust=trust)
                try:
                    engine(old, ROOT, a.target, 'remove', work)
                except BaseException:
                    if name == 'spi-docs':
                        desktop.sync_linux(a.target, install=True, trust=trust)
                    raise
                statefile(a.target, name).unlink()
                return 'REMOVED'
            return 'PASS' if a.action == 'diagnose' else 'READY'
        if repair and old is None:
            raise ValueError('repair requires an existing ownership record or transaction')
        restoring = False
        if old:
            if repair:
                try:
                    result = repair_link(a.target, old, a.plan)
                    version = application_version(previous, entry)
                    operation.version.update(operation='Repair', target=version, target_payload=old['version'])
                    return result
                except (OSError, ValueError):
                    if entry.get('path') is None or not supported(entry, platform):
                        raise ValueError('Reinstall from a source containing a supported release of this application.') from None
            try:
                check_python(a.target, old, work, operation)
                operation.remember_files(a.target, old)
            except (OSError, ValueError):
                if a.action != 'update' and not repair:
                    raise
                check_command(a.target, old, allow_absent=True)
                runtime_path = release_path(a.target, old)
                if os.path.lexists(runtime_path):
                    transaction.check_owned_tree(runtime_path, old, a.target.stat().st_uid)
                restoring = True
        if name == 'vrecorder-usb.py' and a.plan:
            operation.version['operation'] = 'Check at apply'
            return 'READY'
        new, source = build(name, entry, platform, root, work, operation=operation)
        payload.validate_profile(new)
        operation.version['target_payload'] = new['version']
        if old == new and not restoring:
            return 'KEEP'
        if old and not (a.action == 'update' or repair):
            raise ValueError('different installed release; use update')
        if not old:
            command = a.target/new['category']/name
            runtime_path = release_path(a.target, new)
            if os.path.lexists(command) or os.path.lexists(runtime_path):
                checked, _ = check_command(a.target, new)
                payload.verify(new, runtime_path, checked, capture=True)
                return 'SKIPPED'
        elif release_path(a.target, new) != release_path(a.target, old) and os.path.lexists(release_path(a.target, new)):
            raise ValueError('new release path already exists; preserve it and check installer diagnostics')
        change_reason(operation, entry, old, new, restoring or repair)
        if a.plan:
            return 'READY'
        progress(f'Deploying {name}.', verbose_only=True)
        with transaction.prefix_lock(a.target):
            for path in (a.target, a.target/'lib', statefile(a.target, name).parent):
                if not path.exists():
                    path.mkdir(mode=0o755)
                    transaction.sync_directory(path.parent)
                trust(path)
            journal = transaction.Transaction(a.target, name)
            journal.start(previous, new, entry.get('version'),
                          lambda stage: stage_python(a.target, new, source, stage, operation, work))
        return 'REPAIRED' if restoring or repair else 'UPDATED' if old else 'INSTALLED'


class NativeRebuildRequired(ValueError):
    """The owned binary or its camera stack needs a target rebuild."""


def validate_native_profile(profile):
    files = profile.get('files')
    if (profile.get('name') != 'cam-preview' or profile.get('category') != 'bin-rpi'
            or profile.get('kind') != 'native' or not isinstance(files, dict)
            or 'apps/cam-preview' not in files or not isinstance(profile.get('version'), str)
            or not re.fullmatch(payload.IDENT, profile['version'])):
        raise ValueError('invalid native ownership profile')
    for filename, digest in files.items():
        payload.relative(filename)
        if not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest):
            raise ValueError('invalid native SHA-256: '+filename)


def native_record(path, data):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            json.dump(data, out)
            out.flush()
            os.fsync(out.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def native_error(target, reason):
    """Persist the last failure without replacing an installed executable."""
    try:
        folder = statefile(target, 'cam-preview').parent
        folder.mkdir(mode=0o755, parents=True, exist_ok=True)
        trust(folder)
        native_record(folder/'cam-preview-last-error.json',
                      dict(component='cam-preview', status='failed', reason=reason[-65536:]))
    except (OSError, ValueError) as exc:
        print('Could not persist optional preview diagnostic: '+str(exc), file=sys.stderr)


def native_tree(target, profile, *, check_link=True, retiring=False):
    validate_native_profile(profile)
    runtime = release_path(target, profile)
    trust(runtime)
    expected = profile['files']
    owner = target.stat().st_uid
    if runtime.stat().st_uid != owner or stat.S_IMODE(runtime.stat().st_mode) != 0o755:
        raise ValueError('native runtime ownership or permissions mismatch')
    actual = set()
    expected_dirs = {parent for name in expected for parent in Path(name).parents if parent != Path('.')}
    for item in runtime.rglob('*'):
        path = item.relative_to(runtime)
        info = item.lstat()
        if info.st_uid != owner or item.is_symlink():
            raise ValueError('untrusted native runtime entry: '+str(item))
        if item.is_dir():
            if path not in expected_dirs or stat.S_IMODE(info.st_mode) != 0o755:
                raise ValueError('unexpected native directory: '+str(item))
            continue
        name = str(path)
        if name not in expected or not stat.S_ISREG(info.st_mode):
            raise ValueError('native installed file list differs')
        if hashlib.sha256(item.read_bytes()).hexdigest() != expected[name]:
            raise ValueError('native checksum mismatch: '+str(item))
        if stat.S_IMODE(info.st_mode) != (0o755 if name == 'apps/cam-preview' else 0o644):
            raise ValueError('native permissions mismatch: '+str(item))
        actual.add(name)
    if not retiring and actual != expected.keys():
        raise ValueError('native installed file list differs')
    if check_link:
        check_command(target, profile)
    return runtime


def native_build_identity():
    """For system-prefix installations drop privileges before invoking Meson."""
    if os.geteuid() != 0:
        return {}
    import pwd
    uid = int(os.environ.get('SUDO_UID') or 0)
    user = pwd.getpwuid(uid) if uid else pwd.getpwnam('nobody')
    if user.pw_uid == 0 or user.pw_gid == 0:
        raise ValueError('unprivileged build account required')
    return dict(user=user.pw_uid, group=user.pw_gid, extra_groups=[])


def native_smoke(runtime):
    """Check ELF resolution, all registered display backends and libcamera identity."""
    staged = runtime.name == 'runtime'
    identity = native_build_identity()
    env = (dict(PATH='/usr/bin:/bin', HOME='/nonexistent') if identity else dict(os.environ))
    env.update(LC_ALL='C', LD_BIND_NOW='1')
    for key in ('LD_PRELOAD', 'LD_AUDIT', 'LD_LIBRARY_PATH'):
        env.pop(key, None)
    if staged:
        env['LD_LIBRARY_PATH'] = str(runtime)
    executable = runtime/'apps/cam-preview'
    camera_libs = {}
    for artifact in [executable, *sorted(runtime.rglob('*.so'))]:
        result = subprocess.run(['/usr/bin/ldd', str(artifact)], cwd='/', env=env, capture_output=True,
                                text=True, timeout=30, **identity)
        if result.returncode or 'not found' in result.stdout+result.stderr:
            raise NativeRebuildRequired('native loader check failed; rebuild required: '+str(artifact)+'\n'+result.stdout+result.stderr)
        if artifact == executable:
            mapping = dict(re.findall(r'^\s*(\S+) => (.+?) \(0x[\da-f]+\)', result.stdout, re.M))
            core = [Path(path) for name, path in mapping.items() if name.startswith('librpicam_app.so')]
            if len(core) != 1 or core[0].resolve().parent != runtime.resolve():
                raise NativeRebuildRequired('native binary resolves an unexpected rpicam_app library; rebuild required')
            camera_libs = {name: hashlib.sha256(Path(path).read_bytes()).hexdigest()
                           for name, path in mapping.items() if re.match(r'libcamera(?:-base)?\.so\.', name)}
    if not camera_libs:
        raise NativeRebuildRequired('libcamera dependency missing; rebuild required')
    for args in (['--help'], ['--version']+(['--preview-libs', str(runtime/'rpicam-apps-preview')] if staged else [])):
        try:
            result = subprocess.run([str(executable), *args], cwd='/', env=env, text=True, capture_output=True,
                                    timeout=30, **identity)
        except OSError as exc:
            raise NativeRebuildRequired('preview execution failed; verify architecture, permissions and ABI: '+str(exc)) from exc
        if result.returncode:
            raise NativeRebuildRequired('preview '+args[0]+' failed; rebuild required: '+(result.stderr or result.stdout).strip())
    version = result.stdout+result.stderr
    if not all(item in version for item in ('rpicam-apps build:', 'libcamera build:', 'egl:1', 'drm:1')):
        raise NativeRebuildRequired('native version or display plugin verification failed; rebuild required: '+version)
    if staged:
        expected = catalog()['cam-preview']['version']
        if 'cam-preview version: '+expected not in version.splitlines():
            raise NativeRebuildRequired('staged cam-preview does not report the catalog version '+expected)
    return camera_libs


def native_verify(runtime, profile):
    current = native_smoke(runtime)
    if 'libcamera_abi' in profile and current != profile['libcamera_abi']:
        raise NativeRebuildRequired('installed libcamera differs from the verified build; rebuild required')

def native_build(target):
    """Reuse the vendored Meson/Ninja project and its historical feature options."""
    source=ROOT/'platform/raspberry-pi/cam-preview/rpicam-apps'
    checks = preview_checks()
    if missing := blockers(checks):
        raise dependency_error(missing)
    versions = [[item['name'],item['value']] for item in checks
                if item['kind'] == 'native development library' and item['name'] in PREVIEW_LIBS]
    abi=[versions,subprocess.check_output(['c++','--version'],text=True).splitlines()[0]]
    files={str(f.relative_to(source)):hashlib.sha256(f.read_bytes()).hexdigest()
           for f in sorted(source.rglob('*')) if f.is_file() and 'build' not in f.relative_to(source).parts and '.git' not in f.parts}
    if not files or any(f.is_symlink() for f in source.rglob('*')):
        raise ValueError('missing or symlinked preview source')
    version='1.0.'+hashlib.sha256(json.dumps([files,abi,str(target),'meson-drm-egl-verified-v2'],sort_keys=True).encode()).hexdigest()[:12]
    return source,version


def native_capacity():
    # The native build and its bounded workspace stay on /dev/shm.
    if shutil.disk_usage('/dev/shm').free < 512*1024**2:
        raise MissingDependency('cam-preview requires 512 MiB free on /dev/shm')
    available=next(int(line.split()[1])*1024 for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:'))
    if available < 2*1024**3:
        raise MissingDependency('cam-preview requires 2 GiB available RAM for two compiler jobs')
    if not os.access('/dev/shm',os.W_OK | os.X_OK):
        raise MissingDependency('cam-preview requires writable /dev/shm')


def native_work_prefix(target):
    return '.spi-preview-'+hashlib.sha256(os.fsencode(target)).hexdigest()[:16]+'-'


def native_inventory(work):
    """Identify generated staging entries without following links."""
    entries = {}
    for path in work.rglob('*'):
        rel = str(path.relative_to(work))
        if rel in ('.spi-native-workspace', '.spi-native-files'):
            continue
        if path.is_symlink():
            value = 'link '+os.readlink(path)
        elif path.is_dir():
            value = 'directory'
        elif path.is_file():
            with path.open('rb') as stream:
                value = hashlib.file_digest(stream, 'sha256').hexdigest()
        else:
            raise ValueError('unexpected staging entry: '+str(path))
        entries[rel] = value
    return entries


def native_stamp(work):
    native_record(work/'.spi-native-files', native_inventory(work))


def native_workspaces(target, *, clean):
    for parent in (Path('/dev/shm'), target/'lib'):
        for path in parent.glob(native_work_prefix(target)+'*'):
            marker = path/'.spi-native-workspace'
            if (path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.geteuid()
                    or stat.S_IMODE(path.stat().st_mode) not in (0o700, 0o711)
                    or marker.is_symlink() or not marker.is_file()
                    or marker.stat().st_uid != os.geteuid() or marker.read_text() != str(target)):
                continue
            if not clean:
                raise ValueError('interrupted cam-preview staging: '+str(path))
            inventory = path/'.spi-native-files'
            if os.path.lexists(inventory):
                info = inventory.lstat()
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or info.st_uid != os.geteuid() or info.st_mode & 0o022):
                    raise ValueError('untrusted staging inventory: '+str(path))
                expected = json.loads(inventory.read_text(), object_pairs_hook=payload.unique)
            else:
                expected = {}
            actual = native_inventory(path)
            if not isinstance(expected, dict) or any(expected.get(k) != v for k, v in actual.items()):
                raise ValueError('interrupted build has unverified files; inspect the retained workspace: '+str(path))
            shutil.rmtree(path)


@contextmanager
def native_workspace(target, parent):
    with tempfile.TemporaryDirectory(prefix=native_work_prefix(target), dir=parent) as tmp:
        folder = Path(tmp)
        (folder/'.spi-native-workspace').write_text(str(target))
        yield folder


def native_journal(target):
    return statefile(target, 'cam-preview').with_name('.cam-preview-transaction')


def native_transaction(target, old, new):
    native_record(native_journal(target), dict(target=str(target), old=old, new=new))


def native_recover(target, *, apply):
    """Finish a committed switch or undo a switch with the previous receipt."""
    journal = native_journal(target)
    if not os.path.lexists(journal):
        return
    info = journal.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != target.stat().st_uid
            or info.st_nlink != 1 or info.st_mode & 0o022):
        raise ValueError('untrusted native transaction journal')
    if not apply:
        raise ValueError('interrupted cam-preview transaction; retry installation or removal')
    record = json.loads(journal.read_text(), object_pairs_hook=payload.unique)
    if not isinstance(record, dict) or record.get('target') != str(target):
        raise ValueError('native transaction target mismatch')
    old, new = record['old'], record['new']
    for profile in (old, new):
        if profile is not None:
            validate_native_profile(profile)
    current = owned(target, 'cam-preview')
    if current not in (old, new) or old == new or (old and new and old['version'] == new['version']):
        raise ValueError('inconsistent native transaction receipts')
    other = old if current == new else new
    command = target/'bin-rpi/cam-preview'
    def destination(profile):
        return '../lib/'+release_path(target, profile).name+'/apps/cam-preview'
    if command.is_symlink():
        if (command.lstat().st_uid != target.stat().st_uid
                or os.readlink(command) not in [destination(p) for p in (old,new) if p]):
            raise ValueError('foreign command conflicts with pending native transaction')
    elif command.exists():
        raise ValueError('foreign command conflicts with pending native transaction')
    if current:
        native_tree(target, current, check_link=False)
        if not command.is_symlink() or os.readlink(command) != destination(current):
            with native_workspace(target, target/'lib') as stage:
                replacement = stage/'link'
                replacement.symlink_to(destination(current))
                os.replace(replacement, command)
    else:
        command.unlink(missing_ok=True)
    if other and os.path.lexists(release_path(target, other)):
        retired = native_tree(target, other, check_link=False, retiring=True)
        shutil.rmtree(retired)
    journal.unlink()


def stream_build(command, *, timeout, env, cwd, output, **identity):
    """Forward Meson/Ninja's own output while retaining the temporary build log."""
    phase = 'Meson configuration' if command[1] == 'setup' else 'Ninja compilation'
    progress(f'cam-preview: {phase} started.')
    start = time.monotonic()
    decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')

    def forward(data, *, final=False):
        decoded = decoder.decode(data, final)
        if decoded:
            output.write(decoded)
            output.flush()
            print(decoded, end='', file=sys.stderr, flush=True)

    with subprocess.Popen(command, env=env, cwd=cwd, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, start_new_session=True, **identity) as process:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    remaining = start + timeout - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    if not selector.select(min(remaining, 15)):
                        progress(f'cam-preview: {phase}, {int(time.monotonic()-start)} s elapsed.')
                        continue
                    data = os.read(process.stdout.fileno(), 8192)
                    if not data:
                        break
                    forward(data)
            forward(b'', final=True)
            result = process.wait(timeout=max(0, start+timeout-time.monotonic()))
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise
    if result:
        raise subprocess.CalledProcessError(result, command)


def native_compile(source, final, work):
    build = work/'build'
    log = work/'build.log'
    options = ['-Denable_drm=enabled', '-Denable_egl=enabled', '-Denable_qt=disabled',
               '-Denable_libav=disabled', '-Denable_opencv=disabled', '-Denable_tflite=disabled',
               '-Denable_hailo=disabled', '-Denable_imx500=false', '-Ddisable_rpi_features=false',
               '-Dneon_flags=auto', '--wrap-mode=nodownload', '--prefix='+str(final), '--libdir=.',
               '-Dcpp_args=-Wno-error=deprecated-declarations', '-Dcpp_link_args=-Wl,-rpath,'+str(final)]
    identity = native_build_identity()
    env = dict(os.environ, TMPDIR=str(work), PYTHONUNBUFFERED='1')
    if identity:
        # The build account cannot traverse the private checkout of a sudo caller.
        # The outer workspace and marker stay owned by the installing account.
        work.chmod(0o711)
        snapshot = work/'source'
        shutil.copytree(source, snapshot)
        for path in (snapshot, *snapshot.rglob('*')):
            path.chmod(0o755 if path.is_dir() or os.access(path, os.X_OK) else 0o644)
        source = snapshot
        build.mkdir()
        os.chown(build, identity['user'], identity['group'])
        env = dict(PATH='/usr/bin:/bin', HOME=str(build), TMPDIR=str(build),
                   LC_ALL='C.UTF-8', PYTHONUNBUFFERED='1')
    with log.open('w') as output:
        try:
            for command, timeout in ((['meson','setup',str(build),str(source),*options], 180),
                                     (['meson','compile','-C',str(build),'-j','2','cam-preview',
                                       'egl-preview','drm-preview','core-postproc'], 900)):
                stream_build(command, env=env, cwd=build if identity else work,
                             output=output, timeout=timeout, **identity)
        except subprocess.SubprocessError as exc:
            raise ValueError('optional cam-preview Meson/Ninja build failed: '+str(exc)+'\n'+log.read_text(errors='replace')[-60000:]) from exc
    return build


def native_stage(source, build, stage):
    stage.mkdir(mode=0o755)
    artifacts = [build/'apps/cam-preview']
    for candidate in sorted(build.rglob('*.so*')):
        if candidate.is_file():
            if not candidate.resolve().is_relative_to(build):
                raise ValueError('native build produced an external library link')
            with candidate.open('rb') as stream:
                if stream.read(4) == b'\x7fELF':
                    artifacts.append(candidate)
    for artifact in artifacts:
        if not artifact.resolve().is_relative_to(build):
            raise ValueError('native build produced an external artifact')
        rel = artifact.relative_to(build)
        if rel.parts[0] == 'preview':
            rel = Path('rpicam-apps-preview')/artifact.name
        elif rel.parts[0] == 'post_processing_stages':
            rel = Path('rpicam-apps-postproc')/artifact.name
        dst = stage/rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(artifact, dst)
        dst.chmod(0o755 if rel == Path('apps/cam-preview') else 0o644)
    shutil.copyfile(source/'license.txt', stage/'license.txt')
    (stage/'license.txt').chmod(0o644)
    return {str(f.relative_to(stage)): hashlib.sha256(f.read_bytes()).hexdigest()
            for f in stage.rglob('*') if f.is_file()}


def native_component(a, platform, *, version=None):
    if platform != 'rpi':
        raise ValueError('cam-preview requires Raspberry Pi')
    mutate = not a.plan and a.action != 'diagnose'
    native_recover(a.target, apply=mutate)
    native_workspaces(a.target, clean=mutate)
    old = owned(a.target, 'cam-preview')
    failure = statefile(a.target, 'cam-preview-last-error')
    if failure.is_symlink():
        raise ValueError('symlinked optional failure record refused')
    command = a.target/'bin-rpi/cam-preview'
    if old is None and os.path.lexists(command):
        raise ValueError('unowned preview binary exists; it will not be replaced')
    if getattr(a, 'repair', False):
        if old:
            native_verify(native_tree(a.target, old, check_link=False), old)
        return repair_link(a.target, old, a.plan)
    if a.action in ('diagnose','remove'):
        if not old:
            if a.action == 'remove':
                if mutate:
                    failure.unlink(missing_ok=True)
                return 'ABSENT'
            if failure.is_file():
                detail = json.loads(failure.read_text()).get('reason','unknown build failure')
                raise ValueError('last optional build failed; no managed preview binary: '+detail.splitlines()[0])
            return 'OPTIONAL NOT INSTALLED'
        runtime = native_tree(a.target, old)
        if a.action == 'diagnose':
            native_verify(runtime, old)
            if failure.is_file():
                raise ValueError('previous optional build failed; working binary retained: '+failure.read_text())
            return 'PASS'
        if a.plan:
            return 'READY'
        native_transaction(a.target, old, None)
        statefile(a.target, 'cam-preview').unlink()
        native_recover(a.target, apply=True)
        failure.unlink(missing_ok=True)
        return 'REMOVED'
    source, build_id = native_build(a.target)
    force = getattr(a, 'rebuild', False)
    if version is None:
        version = {}
    if force:
        version['operation'] = 'Rebuild'
    if old:
        runtime = native_tree(a.target, old)
        same = old.get('build_id', old['version']) == build_id
        if same and not force:
            try:
                native_verify(runtime, old)
            except NativeRebuildRequired:
                if a.action != 'update':
                    raise
                version['operation'] = 'Repair'
            else:
                if mutate:
                    failure.unlink(missing_ok=True)
                return 'KEEP'
        if a.action != 'update' and not force:
            raise ValueError('different native release installed; use update')
    native_capacity()
    # A forced rebuild needs its own final plugin path while the old release runs.
    payload_id = build_id+'.r' if old and old['version'] == build_id else build_id
    version['target_payload'] = payload_id
    final = a.target/'lib'/('cam-preview-'+payload_id)
    if os.path.lexists(final):
        raise ValueError('native release path already exists: '+str(final))
    if a.plan:
        return 'READY'
    with native_workspace(a.target, '/dev/shm') as work:
        build = native_compile(source, final, work)
        native_stamp(work)
        for directory in (a.target/'bin-rpi', a.target/'lib', statefile(a.target,'cam-preview').parent):
            directory.mkdir(mode=0o755, parents=True, exist_ok=True)
            trust(directory)
        with native_workspace(a.target, a.target/'lib') as stage:
            if os.geteuid() == 0:
                stage.chmod(0o711)
            candidate = stage/'runtime'
            files = native_stage(source, build, candidate)
            profile = dict(kind='native', name='cam-preview', category='bin-rpi',
                           version=payload_id, build_id=build_id, files=files,
                           application_version=catalog()['cam-preview']['version'])
            profile['libcamera_abi'] = native_smoke(candidate)
            link = stage/'command'
            link.symlink_to('../lib/'+final.name+'/apps/cam-preview')
            native_stamp(stage)
            native_transaction(a.target, old, profile)
            try:
                os.rename(candidate, final)
                native_verify(final, profile)
                if old:
                    os.replace(link, command)
                else:
                    os.link(link, command, follow_symlinks=False)
                save(a.target, profile)
            except BaseException:
                native_recover(a.target, apply=True)
                raise
            native_recover(a.target, apply=True)
            failure.unlink(missing_ok=True)
            return 'UPDATED' if old else 'INSTALLED'


if __name__=='__main__':
    started = time.monotonic()
    try:
        sys.exit(main())
    except (ValueError,OSError,subprocess.SubprocessError) as exc:
        progress('ERROR: '+str(exc))
        progress('Elapsed time: '+elapsed(time.monotonic() - started))
        sys.exit(1)
    except KeyboardInterrupt:
        progress('Interrupted. Repeat the update or run 01-install.sh --app NAME --repair if needed.')
        sys.exit(130)
