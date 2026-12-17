"""Durable publication of an individual Linux Python application."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat

import sci_payload as payload
import spi_launcher as launcher


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def prefix_lock(target, *, shared=False):
    # The legacy lower-level installer locks the same parent directory.
    fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def write_json(path, data, temporary, *, mode=0o600):
    """Publish the file only after its content is on stable storage."""
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), 'w') as stream:
        json.dump(data, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    sync_directory(path.parent)


def identity(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f'Foreign payload path preserved: {path}')
    return [info.st_dev, info.st_ino]


def check_owned_tree(root, profile, owner):
    """Permit missing or damaged managed files. Refuse foreign tree members."""
    expected = profile['files']
    directories = {str(parent) for name in expected for parent in Path(name).parents if parent != Path('.')}

    def visit(directory):
        for entry in directory.iterdir():
            info = entry.lstat()
            name = entry.relative_to(root).as_posix()
            if info.st_uid == owner and stat.S_ISDIR(info.st_mode) and name in directories:
                visit(entry)
            elif (info.st_uid != owner or not stat.S_ISREG(info.st_mode) or name not in expected):
                raise ValueError(f'installed file list differs; foreign item preserved: {entry}')

    info = root.lstat()
    if info.st_uid != owner or not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o022:
        raise ValueError(f'Foreign payload directory preserved: {root}')
    visit(root)


class Transaction:
    """Stage on the target filesystem, then journal the launcher and receipt switch."""

    @staticmethod
    def path(target, name):
        return launcher.statefile(target, name).with_name(f'.python-{name}-transaction')

    def __init__(self, target, name):
        self.target, self.name = target, name
        self.owner = target.stat().st_uid
        self.registry = launcher.statefile(target, name)
        self.directory = self.path(target, name)
        self.journal = self.directory / 'journal.json'
        self.ready = self.directory / 'ready.json'
        self.stage = self.directory / 'payload'
        self.previous = self.directory / 'previous'
        self.swap = self.directory / 'command'
        self.old_command = self.directory / 'old-command'

    def _checked_file(self, path):
        info = path.lstat()
        if (info.st_uid != self.owner or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022):
            raise ValueError(f'Foreign transaction file preserved: {path}')
        return path

    def _read_json(self, path):
        return json.loads(self._checked_file(path).read_bytes(), object_pairs_hook=payload.unique)

    def _record(self, path):
        record = launcher.read_record(self.target, path, self.name, object_pairs_hook=payload.unique, whole=True)
        return self._validate_record(record)

    def _validate_record(self, record):
        if (not isinstance(record, dict) or record.get('manager') != launcher.MANAGER
                or record.get('target') != str(self.target) or not isinstance(record.get('profile'), dict)
                or record['profile'].get('name') != self.name):
            raise ValueError(f'Unexpected ownership record for {self.name}')
        payload.validate_profile(record['profile'])
        return record

    def current(self):
        try:
            return self._record(self.registry)
        except FileNotFoundError:
            return None

    def start(self, previous, profile, version, prepare):
        """Run prepare before any change to the installed release or launcher."""
        new = dict(manager=launcher.MANAGER, target=str(self.target), profile=profile)
        if version:
            new['application_version'] = version
        old = previous['profile'] if previous else None
        command, _ = launcher.check_command(self.target, old or profile, allow_absent=True)
        if not old and os.path.lexists(command):
            raise ValueError(f'Unowned launcher preserved: {command}')
        if old and old['category'] != profile['category']:
            raise ValueError(f'Launcher category changed for {self.name}; reinstall explicitly')
        runtime = launcher.release_path(self.target, profile)
        old_runtime = launcher.release_path(self.target, old) if old else None
        old_id = identity(old_runtime) if old else None
        if old_id is not None:
            check_owned_tree(old_runtime, old, self.owner)
        if runtime != old_runtime and os.path.lexists(runtime):
            raise ValueError(f'Unowned release path preserved: {runtime}')
        for directory in (self.target/'bin', self.target/'bin-rpi'):
            if not directory.exists():
                directory.mkdir(mode=0o755)
                sync_directory(self.target)
        if command.parent.stat().st_dev != self.registry.parent.stat().st_dev:
            raise ValueError('The launcher and payload directories must use the same filesystem')
        self.directory.mkdir(mode=0o700)
        sync_directory(self.directory.parent)
        data = dict(format=1, old=previous, new=new, old_id=old_id,
                    had_command=command.is_symlink())
        try:
            write_json(self.journal, data, self.directory/'journal.tmp')
            prepare(self.stage)
            if data['had_command']:
                os.link(command, self.old_command, follow_symlinks=False)
            for directory, _, _ in os.walk(self.stage, topdown=False):
                sync_directory(Path(directory))
            new_id = identity(self.stage)
            write_json(self.ready, new_id, self.directory/'ready.tmp')
            self.finish(data, new_id)
        except BaseException as error:
            try:
                if self.current() != new or not os.path.lexists(self.ready):
                    self.rollback(data, self._read_json(self.ready) if self.ready.exists() else None)
            except (OSError, ValueError) as recovery_error:
                error.add_note(f'Retry the update or run --repair. Recovery is pending: {recovery_error}')
            raise

    def recover(self):
        """Resolve an interrupted publication, using the journal as authority."""
        info = self.directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != self.owner or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError(f'Foreign transaction directory preserved: {self.directory}')
        try:
            data = self._read_json(self.journal)
        except FileNotFoundError:
            self.clear()
            return
        if (not isinstance(data, dict) or set(data) != {'format', 'old', 'new', 'old_id', 'had_command'}
                or data['format'] != 1 or not isinstance(data['had_command'], bool)):
            raise ValueError(f'Unreadable transaction journal: {self.journal}')
        new = self._validate_record(data['new'])['profile']
        if data['old']:
            old = self._validate_record(data['old'])['profile']
            if old['category'] != new['category']:
                raise ValueError(f'Launcher category differs in the journal: {self.journal}')
        if not self.ready.exists():
            self.clear(new)
            return
        new_id = self._read_json(self.ready)
        runtime = launcher.release_path(self.target, new)
        candidate = self.stage if identity(self.stage) == new_id else runtime
        try:
            if identity(candidate) != new_id:
                raise ValueError('staged payload is missing')
            payload.validate(new, candidate, installed=True)
        except (OSError, ValueError):
            if self.current() == data['new']:
                # A committed release can also be damaged after publication.
                # Keep the receipt as authority for the next source repair.
                self.tidy(data, new)
                return
            self.rollback(data, new_id)
            return
        self.finish(data, new_id)

    def _launcher(self, data, *, restore=False):
        new = data['new']['profile']
        old = data['old']['profile'] if data['old'] else None
        command = self.target / new['category'] / self.name

        def link(profile):
            if profile:
                return f"../lib/{launcher.release_path(self.target, profile).name}/{profile['entry']}"
            return None

        before, after = link(old), link(new)
        actual = None
        if os.path.lexists(command):
            if command.is_symlink() and command.lstat().st_uid == self.owner:
                actual = os.readlink(command)
            if actual is None or actual not in (before, after):
                raise ValueError(f'Foreign launcher preserved: {command}')
        desired = (before if data['had_command'] else None) if restore else after
        if actual == desired:
            return
        if desired is None:
            command.unlink()
        elif restore and self.old_command.is_symlink():
            if self.old_command.lstat().st_uid != self.owner or os.readlink(self.old_command) != desired:
                raise ValueError(f'Foreign backup launcher preserved: {self.old_command}')
            os.replace(self.old_command, command)
        else:
            self._remove_swap()
            self.swap.symlink_to(desired)
            if actual is None:
                os.link(self.swap, command, follow_symlinks=False)
            else:
                os.replace(self.swap, command)
        sync_directory(command.parent)

    def finish(self, data, new_id):
        if self.current() not in (data['old'], data['new']):
            raise ValueError(f'Ownership receipt changed during update: {self.registry}')
        profile = data['new']['profile']
        old = data['old']['profile'] if data['old'] else None
        runtime = launcher.release_path(self.target, profile)
        existing = identity(runtime)
        if existing != new_id:
            if existing is not None:
                if not old or runtime != launcher.release_path(self.target, old) or existing != data['old_id']:
                    raise ValueError(f'Foreign release path preserved: {runtime}')
                os.rename(runtime, self.previous)
                sync_directory(self.directory)
                sync_directory(runtime.parent)
            os.rename(self.stage, runtime)
            sync_directory(self.directory)
            sync_directory(runtime.parent)
        self._launcher(data)
        if self.current() != data['new']:
            obsolete = self.directory/'receipt.tmp'
            if obsolete.exists():
                self._checked_file(obsolete).unlink()
            write_json(self.registry, data['new'], obsolete, mode=0o644)
        self.tidy(data, profile)

    def tidy(self, data, profile):
        if data['old']:
            old = data['old']['profile']
            runtime = launcher.release_path(self.target, old)
            retired = self.previous if runtime == launcher.release_path(self.target, profile) else runtime
            self._remove_payload(retired, old, data['old_id'])
        self.clear(profile)

    def rollback(self, data, new_id):
        if new_id is not None:
            new = data['new']['profile']
            runtime = launcher.release_path(self.target, new)
            self._launcher(data, restore=True)
            if identity(runtime) == new_id:
                self._remove_payload(runtime, new, new_id)
            if self.previous.exists():
                if os.path.lexists(runtime) or identity(self.previous) != data['old_id']:
                    raise ValueError(f'Cannot restore the managed directory: {runtime}')
                os.rename(self.previous, runtime)
                sync_directory(runtime.parent)
        self.clear(data['new']['profile'])

    def _remove_payload(self, path, profile, inode):
        if not os.path.lexists(path):
            return
        if identity(path) != inode:
            raise ValueError(f'Foreign release directory preserved: {path}')
        check_owned_tree(path, profile, self.owner)
        shutil.rmtree(path)
        sync_directory(path.parent)

    def _remove_swap(self):
        if os.path.lexists(self.swap):
            if not self.swap.is_symlink() or self.swap.lstat().st_uid != self.owner:
                raise ValueError(f'Foreign transaction launcher preserved: {self.swap}')
            self.swap.unlink()

    def clear(self, profile=None):
        if os.path.lexists(self.stage):
            if profile is None:
                raise ValueError(f'Staged payload lacks its journal: {self.stage}')
            self._remove_payload(self.stage, profile, identity(self.stage))
        self._remove_swap()
        if os.path.lexists(self.old_command):
            if not self.old_command.is_symlink() or self.old_command.lstat().st_uid != self.owner:
                raise ValueError(f'Foreign backup launcher preserved: {self.old_command}')
            self.old_command.unlink()
        for name in ('journal.tmp', 'ready.tmp', 'receipt.tmp', 'ready.json', 'journal.json'):
            file = self.directory / name
            if os.path.lexists(file):
                self._checked_file(file).unlink()
        sync_directory(self.directory)
        self.directory.rmdir()
        sync_directory(self.directory.parent)
