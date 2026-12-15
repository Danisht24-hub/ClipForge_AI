"""Nonblocking process locks; shared render work is serialized per OS account."""
import os
import stat
from pathlib import Path


def resource_path():
    # Use the same account-private lock directory in all ClipForge installations.
    # This is a cooperative lock, not an OS sandbox or a cross-user resource quota.
    if os.name == 'nt':
        base = os.environ.get('LOCALAPPDATA')
        if not base:
            raise OSError('LOCALAPPDATA is required for the shared resource lock')
        return Path(base)/'ClipForgeAI'/'locks'/'render.lock'
    return Path.home()/'.local'/'share'/'clipforge'/'locks'/'render.lock'


def validate_path(path):
    for p in reversed((path, *path.parents)):
        try: st = p.lstat()
        except FileNotFoundError: continue
        if stat.S_ISLNK(st.st_mode) or getattr(st, 'st_file_attributes', 0) & 0x400:
            raise OSError('Linked application lock path refused')
        if p == path and (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1):
            raise OSError('Unsafe application lock file')


class ApplicationLock:
    def __init__(self, lock_path):
        self.lock_path = Path(lock_path)
        self.handle = None
        self.resource = None

    def acquire(self):
        if self.handle is not None:
            return True
        path = self.lock_path.absolute()
        handle = None
        try:
            validate_path(path)
            # All updated projects/workspaces share this lock, including maintenance.
            if path.name == 'shared_processing.lock':
                self.resource = ApplicationLock(resource_path())
                if not self.resource.acquire():
                    self.resource = None
                    return False
            path.parent.mkdir(parents=True, exist_ok=True)
            validate_path(path)
            flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
            fd = os.open(path, flags, 0o600)
            try:
                handle = os.fdopen(fd, 'r+b')
            except BaseException:
                os.close(fd); raise
            st = os.fstat(handle.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise OSError('Unsafe application lock file')
            if st.st_size == 0:
                handle.write(b'\0'); handle.flush()
            handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if handle is not None: handle.close()
            if self.resource is not None: self.resource.release(); self.resource = None
            return False
        self.handle = handle
        return True

    def release(self):
        if self.handle is None:
            return
        try:
            self.handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        finally:
            self.handle.close(); self.handle = None
            if self.resource is not None:
                self.resource.release(); self.resource = None

    def __enter__(self):
        if not self.acquire():
            raise RuntimeError('Another ClipForge worker is running or lock path is unsafe.')
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()
