"""System packages for the optional native preview on Raspberry Pi OS Trixie."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import uuid
from contextlib import contextmanager

TOOLS = {'g++': 'c++', 'meson': 'meson', 'ninja-build': 'ninja', 'pkgconf': 'pkg-config'}
SDKS = {'libcamera-dev': 'libcamera', 'libexif-dev': 'libexif', 'libjpeg-dev': 'libjpeg',
        'libtiff-dev': 'libtiff-4', 'libpng-dev': 'libpng', 'libdrm-dev': 'libdrm',
        'libx11-dev': 'x11', 'libepoxy-dev': 'epoxy'}
PACKAGES = (*TOOLS, *SDKS, 'libboost-program-options-dev')
STATE = Path(os.environ.get('XDG_STATE_HOME', Path.home()/'.local/state'))/'spi/cam-preview-build-deps.json'
MACHINE = Path('/etc/machine-id')
HISTORY = Path('/var/log/apt/history.log')
STATUS = Path('/var/lib/dpkg/status')
AUTO = Path('/var/lib/apt/extended_states')
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C', 'TZ': 'UTC0'}
APT = ['/usr/bin/apt-get', '-o', 'APT::Get::AutomaticRemove=false',
       '--no-install-recommends', '--no-remove', '--no-upgrade', '--mark-auto']
NAME = r'[a-z0-9][a-z0-9+.-]*'
VERSION = r'[A-Za-z0-9.+:~_-]+'
DIRECT_TOOL = frozenset(TOOLS)


def output(args):
    result = subprocess.run(args, capture_output=True, text=True, env=ENV)
    if result.returncode:
        raise ValueError(result.stderr.strip() or f'{args[0]} failed ({result.returncode})')
    return result.stdout


def privileged(args):
    command = (['/usr/bin/sudo', '--'] if os.geteuid() else []) + args
    subprocess.run(command, env=ENV, check=True)


def distro():
    fields = Path('/etc/os-release').read_text().splitlines()
    if ('VERSION_CODENAME=trixie' not in fields or
            not Path('/proc/device-tree/model').read_bytes().startswith(b'Raspberry Pi') or
            output(['/usr/bin/dpkg', '--print-architecture']).strip() != 'arm64'):
        raise ValueError('cam-preview package management requires Raspberry Pi OS Trixie arm64')


def installed():
    fmt = (r'${Package}\t${Architecture}\t${db:Status-Abbrev}\t${Version}\t${Essential}\t'
           r'${Protected}\t${Priority}\t${Pre-Depends},${Depends},${Recommends},${Suggests},${Enhances}\t${Provides}\n')
    db = {}
    for line in output(['/usr/bin/dpkg-query', '-W', '-f='+fmt]).splitlines():
        name, arch, status, version, essential, protected, priority, deps, provides = line.split('\t')
        if status[1] not in 'inc' or status[2] != ' ':
            raise ValueError(f'Unfinished dpkg state for {name}. Complete package maintenance first.')
        ident = name+':'+arch
        db[ident] = dict(name=name, arch=arch, status=status, version=version,
                         protected=(essential == 'yes' or protected == 'yes' or priority in ('required','important')
                                    or status[0] != 'i'),
                         deps=set(re.findall(r'(?:^|[,|])\s*('+NAME+r')', deps)),
                         provides=set(re.findall(r'(?:^|,)\s*('+NAME+r')', provides)))
    return db


def native_records(db):
    return {v['name']: v for v in db.values() if v['arch'] in ('arm64','all') and v['status'][1]=='i'}


def missing(db):
    have = native_records(db)
    absent = []
    for name in PACKAGES:
        if name in have:
            continue
        if name in TOOLS and shutil.which(TOOLS[name]):
            if name != 'g++' or shutil.which('cc'):
                continue
        if name in SDKS and shutil.which('pkg-config') and subprocess.run(
                ['pkg-config','--exists',SDKS[name]], stderr=subprocess.DEVNULL).returncode == 0:
            continue
        absent.append(name)
    return absent


def install_set(requested, db):
    if not requested:
        return {}
    simulation = output(APT+['--simulate','install','--',*requested])
    additions = {}
    for line in simulation.splitlines():
        if line.startswith(('Remv ', 'Purg ')):
            raise ValueError('APT would remove existing packages')
        if line.startswith('Inst '):
            m = re.fullmatch(r'Inst ('+NAME+r')(?::(?:arm64|all))? \(('+VERSION+r') .*\[(arm64|all)\]\)',line)
            if not m or m[1] in native_records(db):
                raise ValueError('APT would change an existing or unrecognised package: '+line)
            additions[m[1]] = m[2]
        if line.startswith('Conf ') and line.split()[1].split(':')[0] not in additions:
            raise ValueError('APT would configure a pre-existing package: '+line)
    if not set(requested) <= additions.keys():
        raise ValueError('Incomplete APT transaction for '+', '.join(requested))
    return additions


def build_only(name):
    return name in DIRECT_TOOL or name.endswith('-dev')


def stamp(pkg):
    root = Path('/var/lib/dpkg/info')
    for file in (root/(pkg['name']+':'+pkg['arch']+'.list'), root/(pkg['name']+'.list')):
        try:
            info = file.lstat()
        except FileNotFoundError:
            continue
        if info.st_uid == 0 and stat.S_ISREG(info.st_mode):
            return [info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size]
    return None


def history_entries(path=HISTORY):
    """Only the current root-owned log proves attribution; rotation fails closed."""
    try:
        st = path.lstat()
        if st.st_uid != 0 or st.st_mode & 0o022 or not stat.S_ISREG(st.st_mode):
            return {}
        data = path.read_text(errors='replace')
    except (FileNotFoundError, PermissionError):
        return {}
    return parse_history(data)


def parse_history(data):
    transactions = {}
    for section in data.split('\n\n'):
        # Later APT acts on the same name also invalidate an old grant, even
        # when a reinstall kept the same version. The dpkg fingerprint covers
        # direct dpkg operations that are absent from APT's history.
        for event in re.findall(r'^(?:Install|Remove|Purge|Upgrade|Downgrade|Reinstall): (.+)$', section, re.M):
            for name in re.findall(r'(?:^|, )('+NAME+r'):[a-z0-9-]+ \(', event):
                for previous in transactions.values():
                    previous.pop(name, None)
        marker = re.search(r'^Commandline: /usr/bin/apt-get .*? SPi::PreviewTransaction=([a-f0-9]{32}) ', section, re.M)
        entries = re.search(r'^Install: (.+)$',section,re.M)
        if marker and entries and '\nEnd-Date:' in section and '\nError:' not in section:
            transactions[marker[1]] = dict(re.findall(
                r'(?:^|, )('+NAME+r'):(?:arm64|all) \(('+VERSION+r')(?:, automatic)?\)',entries[1]))
    return transactions


def load_state():
    default = dict(schema=1, machine=MACHINE.read_text().strip(), baseline=[], added={})
    if not STATE.exists():
        return default
    info = STATE.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError(f'Untrusted package ledger: {STATE}')
    data = json.loads(STATE.read_text())
    if (data.get('schema') != 1 or data.get('machine') != default['machine'] or
            not isinstance(data.get('baseline'),list) or not isinstance(data.get('added'),dict)):
        raise ValueError('Incompatible package ledger. Retaining packages.')
    for name, row in data['added'].items():
        if (not re.fullmatch(NAME, name) or not isinstance(row,dict) or
                not re.fullmatch('[0-9a-f]{32}',str(row.get('transaction'))) or
                not re.fullmatch(VERSION,str(row.get('version',''))) or 'stamp' not in row):
            raise ValueError('Invalid package provenance. Retaining packages.')
    return data


@contextmanager
def ledger_lock():
    STATE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if STATE.parent.resolve() != STATE.parent or STATE.parent.stat().st_uid != os.geteuid() or STATE.parent.stat().st_mode & 0o022:
        raise ValueError(f'Unsafe package ledger directory: {STATE.parent}')
    fd = os.open(STATE.with_suffix('.lock'), os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'r+') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def save(data):
    with tempfile.NamedTemporaryFile(mode='w', dir=STATE.parent, delete=False) as stream:
        json.dump(data,stream,sort_keys=True,indent=2)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, STATE)
    fd = os.open(STATE.parent, os.O_RDONLY|os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def state_guard():
    # Both simulations and mutations must see the same dpkg and APT mark state.
    # Only fixed distro paths and a locally generated hex digest enter a root hook.
    files = [str(STATUS)]
    absent = ''
    if AUTO.exists():
        files.append(str(AUTO))
    else:
        absent = 'test ! -e /var/lib/apt/extended_states && '
    args = ['/usr/bin/stat', '-c', '%d:%i:%s:%y:%z', *files]
    digest = hashlib.sha256(output(args).encode()).hexdigest()
    return (absent+'test "$(LC_ALL=C TZ=UTC0 /usr/bin/stat -c %d:%i:%s:%y:%z '+
            ' '.join(files)+' | /usr/bin/sha256sum)" = "'+digest+'  -"')


def install_hook(guard, additions):
    # APT's version-1 Pre-Install-Pkgs hook receives archive names under its
    # package-system lock. Reject new/changed resolver decisions before dpkg.
    digest = hashlib.sha256(''.join(k+'='+v+'\n' for k,v in sorted(additions.items())).encode()).hexdigest()
    inspect = ('while IFS= read -r deb; do /usr/bin/dpkg-deb --show '
               '--showformat=\'${Package}=${Version}\\n\' "$deb" || exit 1; done')
    return guard+' && test "$('+inspect+' | LC_ALL=C /usr/bin/sort | /usr/bin/sha256sum)" = "'+digest+'  -"'


def result(requested=(), add=(), remove=(), retain=None):
    return dict(requested=list(requested), install=sorted(add), remove=sorted(remove),
                retain=retain or {}, ledger=str(STATE))


def ensure(plan=False):
    distro()
    guard = state_guard()
    db = installed()
    requested = missing(db)
    try:
        additions = install_set(requested, db)
    except ValueError as exc:
        # A clean image may not yet have downloaded its archive indexes.
        if not any(msg in str(exc) for msg in ('Unable to locate package', 'has no installation candidate')):
            raise
        if plan:
            return dict(result(requested), index_refresh_required=True)
        print('Refreshing APT indexes for the selected preview dependencies.', flush=True)
        privileged(['/usr/bin/apt-get', 'update', '--error-on=any'])
        guard = state_guard()
        db = installed()
        requested = missing(db)
        additions = install_set(requested, db)
    if plan or (not additions and STATE.is_file()):
        return result(requested,additions)
    with ledger_lock():
        if guard != state_guard():
            raise ValueError('Package state changed. Run installation again.')
        state = load_state()
        if not STATE.exists():
            state['baseline'] = sorted({p['name'] for p in db.values()})
        if not additions:
            save(state)
            return result()
        transaction = uuid.uuid4().hex
        # Save intent before invoking APT. Incomplete transactions have no
        # installation fingerprint and cannot be used to authorize removal.
        for name, version in additions.items():
            state['added'][name] = dict(version=version,transaction=transaction,stamp=None)
        save(state)
        print('System packages to install: '+', '.join(sorted(additions)),flush=True)
        hook = install_hook(guard,additions)
        privileged(APT+['-y','-o','SPi::PreviewTransaction='+transaction,
                        '-o','DPkg::Pre-Install-Pkgs::='+hook,'install','--',*requested])
        after = native_records(installed())
        for name, version in additions.items():
            if name not in after or after[name]['version'] != version:
                raise ValueError('Installed package state differs from plan. Retaining ambiguous packages.')
            state['added'][name]['stamp'] = stamp(after[name])
        save(state)
        return result(requested,additions)


def removal_set(state, db, manual, history):
    native = native_records(db)
    baseline = set(state['baseline'])
    candidates, retained = set(), {}
    for name, row in state['added'].items():
        pkg = native.get(name)
        if not pkg:
            continue
        if name in baseline or not build_only(name):
            retained[name] = 'pre-existing or shared runtime/support package'
        elif pkg['protected'] or name in manual:
            retained[name] = 'protected, held or manually marked'
        elif (history.get(row['transaction'],{}).get(name) != row['version'] or
              pkg['version'] != row['version'] or not row['stamp'] or stamp(pkg) != row['stamp']):
            retained[name] = 'unconfirmed or changed installation identity'
        else:
            candidates.add(name)
    while True:
        others = (p for p in db.values() if p['status'][1]=='i' and
                  (p['name'] not in candidates or p['arch'] not in ('arm64','all')))
        deps = set().union(*(p['deps'] for p in others))
        shared = {n for n in candidates if deps & (native[n]['provides']|{n})}
        if not shared:
            return sorted(candidates), retained
        for name in shared:
            retained[name] = 'referenced by another installed package'
        candidates -= shared


def clean_plan():
    guard = state_guard()
    state = load_state()
    if not state['added']:
        return guard, state, result()
    manual = {line.split(':')[0] for line in output(['/usr/bin/apt-mark','showmanual']).splitlines()}
    names, retained = removal_set(state, installed(), manual, history_entries())
    if guard != state_guard():
        raise ValueError('Package state changed during planning. Retry cleanup.')
    return guard, state, result(remove=names, retain=retained)


def cleanup(plan=False, approved=False):
    distro()
    guard, state, report = clean_plan()
    if plan or not report['remove']:
        return report
    print('Build packages to remove: '+', '.join(report['remove']),flush=True)
    if not approved:
        raise ValueError('Review the removal plan, then supply --approve-remove-build-deps.')
    with ledger_lock():
        current_guard, state, current = clean_plan()
        if guard != current_guard or report != current:
            raise ValueError('Removal plan changed. Review the new plan.')
        # dpkg locks the database, rechecks dependencies, and removes only the
        # exact arguments. An APT resolver cannot extend the removal set.
        qualified = [n+':arm64' if pkg['arch']=='arm64' else n
                     for n,pkg in native_records(installed()).items() if n in report['remove']]
        if len(qualified) != len(report['remove']):
            raise ValueError('Removal candidates changed. Review the new plan.')
        privileged(['/usr/bin/dpkg','--pre-invoke='+guard,'--remove','--',*qualified])
        for name in report['remove']:
            state['added'].pop(name)
        save(state)
    return report
