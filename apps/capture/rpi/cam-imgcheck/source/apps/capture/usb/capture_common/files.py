"""Atomic byte publishing and JSON encoding for capture applications."""
import os
import tempfile
import json
import math

MAX_BYTES = 1024 * 1024
from pathlib import Path
from .values import ConfigError

def atomic_bytes(path,data,*,replace=False):
    """Publish complete bytes. link is atomic and refuses an existing target."""
    fd,tmp=tempfile.mkstemp(prefix='.capture-',suffix='.tmp',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if replace: os.replace(tmp,path)
        elif os.name == 'nt':
            # Windows rename publishes atomically and refuses an existing destination.
            os.rename(tmp,path)
        else: os.link(tmp,path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def json_bytes(data):
    return (json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False,default=str)+'\n').encode('utf-8')




def path_text(path, base=None, absolute=False):
    path = Path(path).expanduser().resolve()
    return str(path) if absolute else os.path.relpath(path, Path(base or Path.cwd()).resolve())



def read_json(path):
    path = Path(path)
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:raise ConfigError(f'duplicate JSON key: {key}')
            value[key] = item
        return value
    def constant(value):raise ConfigError(f'nonfinite JSON number: {value}')
    def finite(value, location='$'):
        if isinstance(value, float) and not math.isfinite(value):raise ConfigError(f'{location}: number must be finite')
        if isinstance(value, dict):
            for key, item in value.items():finite(item, location+'.'+key)
        elif isinstance(value, list):
            for i, item in enumerate(value):finite(item, f'{location}[{i}]')
    try:
        with path.open('rb') as handle:data = handle.read(MAX_BYTES+1)
        if len(data)>MAX_BYTES:raise ConfigError(f'file exceeds {MAX_BYTES} bytes')
        value = json.loads(data.decode('utf-8-sig'), object_pairs_hook=pairs, parse_constant=constant)
        finite(value)
        return value
    except (OSError, ValueError, RecursionError) as exc:
        raise ConfigError(f'{path}: {exc}') from exc

