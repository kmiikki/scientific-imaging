"""Select an experiment directory and start the user's interactive shell."""

from datetime import date
import os
from pathlib import Path
import pwd
import stat
import unicodedata


def description(text):
    stem = '-'.join(text.split())
    if (stem in ('', '.', '..') or any(char in '/\\' for char in stem)
            or any(unicodedata.category(char) in ('Cc', 'Cs') for char in stem)):
        raise ValueError('Enter a description using valid filename characters.')
    return stem


def choice(prompt, options, default):
    while True:
        value = input(prompt).strip().lower() or default
        if value in options:
            return value
        print('Select one of the displayed choices.')


def confirm(prompt):
    return choice(prompt, ('y', 'yes', 'n', 'no'), 'y') in ('y', 'yes')


def numbered(path):
    index = 2
    while os.path.lexists(candidate := path.with_name(f'{path.name}-{index:02}')):
        index += 1
    return candidate


def new_experiment(base, prefix):
    stem = ''
    while True:
        print(f'Date prefix: {prefix}')
        value = input(f'Description [{stem}] (or /cancel): ').strip()
        if value == '/cancel':
            return None
        try:
            stem = description(value or stem)
        except ValueError as exc:
            print(exc)
            continue
        directory = base / (prefix + stem)
        limit = os.pathconf(base if base.is_dir() else base.parent, 'PC_NAME_MAX')
        if limit > 0 and len(os.fsencode(directory.name)) > limit:
            print('The directory name is too long. Enter a shorter description.')
            continue
        while True:
            print(f'\n{directory}')
            try:
                info = directory.lstat()
            except FileNotFoundError:
                selected = choice('1. Create directory\n2. Modify description\n0. Cancel\nSelection [1]: ', '120', '1')
                if selected == '0':
                    return None
                if selected == '2':
                    break
                if not base.is_dir():
                    if not confirm(f'Create the base directory {base}? [Y/n]: '):
                        return None
                    base.mkdir(exist_ok=True)
                try:
                    directory.mkdir()
                except FileExistsError:
                    print('The directory name was just taken. Choose how to proceed.')
                    continue
                return directory
            is_directory = stat.S_ISDIR(info.st_mode)
            try:
                empty = is_directory and next_member(directory) is None
            except (FileNotFoundError, NotADirectoryError):
                continue
            if empty:
                print('Directory exists and is empty.')
                if confirm('Use this directory? [Y/n]: '):
                    if same_directory(directory, info) and next_member(directory) is None:
                        return directory
                    print('The directory changed. Review it again.')
                    continue
                break
            if is_directory:
                print('Directory exists and contains files.\n\n1. Use existing directory')
            else:
                print('A file or symbolic link already occupies this name.')
            print('2. Modify description\n3. Create a new numbered directory\n0. Cancel')
            selected = choice('Selection [2]: ', '1230' if is_directory else '230', '2')
            if selected == '0':
                return None
            if selected == '2':
                break
            if selected == '1':
                if same_directory(directory, info):
                    return directory
                print('The directory changed. Review it again.')
                continue
            candidate = numbered(directory)
            print(f'\n{candidate}')
            if not confirm('Create this directory? [Y/n]: '):
                continue
            try:
                candidate.mkdir()
            except FileExistsError:
                print('The proposed name was just taken. Choose a new suffix.')
                continue
            except OSError as exc:
                if len(os.fsencode(candidate.name)) <= limit:
                    raise
                print('The numbered name is too long. Enter a shorter description.')
                break
            return candidate


def next_member(directory):
    with os.scandir(directory) as entries:
        return next(entries, None)


def same_directory(directory, original):
    try:
        return os.path.samestat(directory.lstat(), original)
    except FileNotFoundError:
        return False


def select(home, resolve, today=None):
    print('Scientific Imaging\n\nWorking directory\n')
    print('1. Create a new experiment directory\n2. Select an existing directory\n0. Exit\n')
    answer = choice('Selection [1]: ', '120', '1')
    if answer == '0':
        return None
    if answer == '1':
        return new_experiment(home / 'data', f'{today or date.today():%Y-%m-%d}-')
    while True:
        value = input('Existing directory (or /cancel): ').strip()
        if value == '/cancel':
            return None
        if value:
            try:
                return resolve(value, home)
            except (OSError, ValueError) as exc:
                print(exc)


def start(target, resolve):
    try:
        directory = select(Path.home(), resolve)
    except (EOFError, KeyboardInterrupt):
        return 0
    if directory is None:
        return 0
    shell = os.environ.get('SHELL') or pwd.getpwuid(os.getuid()).pw_shell or '/bin/sh'
    if not Path(shell).is_absolute() or not os.access(shell, os.X_OK):
        raise ValueError(f'Cannot run the configured interactive shell: {shell}')
    env = dict(os.environ)
    paths = env.get('PATH', os.defpath).split(os.pathsep)
    for path in (str(target / 'bin'), str(target / 'bin-rpi')):
        if path not in paths:
            paths.append(path)
    env['PATH'] = os.pathsep.join(paths)
    os.chdir(directory)
    print(f'\nScientific Imaging\n\nWorking directory:\n{Path.cwd()}\n\n'
          'Type spi to open the Scientific Imaging application menu.\n', flush=True)
    os.execve(shell, [shell, '-i'], env)
