"""Small storage health check for local still failures; no retry/capture ownership."""
import errno
import os
from pathlib import Path
import tempfile

# Known persistent destination/resource failures must never become local success.
HARD_STORAGE_ERRNOS=frozenset((errno.ENOSPC,errno.EDQUOT,errno.EROFS,errno.EACCES,
                             errno.EPERM,errno.ENOENT,errno.ENOTDIR))

def require_usable_output(error,directory,*,attempted_path=None):
    """Raise unless a handled local error leaves a usable destination.

    A one-byte write/fsync is a health observation, not a guarantee that a later
    large image will fit. No retries or replacement measurements are performed.
    Already-published/ambiguous targets and collisions require operator action.
    """
    if not isinstance(error,(OSError,ValueError)):raise error
    if isinstance(error,FileExistsError) or getattr(error,'errno',None) in HARD_STORAGE_ERRNOS:raise error
    if attempted_path is not None and Path(attempted_path).exists():
        raise RuntimeError('failed save left an occupied output identity; continuation unsafe') from error
    fd,name=tempfile.mkstemp(prefix='.storage-health-',dir=directory)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(b'1');f.flush();os.fsync(f.fileno())
    finally:Path(name).unlink(missing_ok=True)
