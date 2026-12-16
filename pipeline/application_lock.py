"""Nonblocking process locks; shared render work is serialized per OS account."""
import errno
import os
import stat
from pathlib import Path

IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
IO_REPARSE_TAG_SYMLINK = 0xA000000C
SAFE_ANCESTOR_REPARSE_TAGS = {
    IO_REPARSE_TAG_MOUNT_POINT,
    0x80000018,  # IO_REPARSE_TAG_WOF
    0x9000001A,  # IO_REPARSE_TAG_CLOUD
    0x9000101A,  # IO_REPARSE_TAG_CLOUD_1
    0x9000201A,  # IO_REPARSE_TAG_CLOUD_2
    0x9000301A,  # IO_REPARSE_TAG_CLOUD_3
    0x9000401A,  # IO_REPARSE_TAG_CLOUD_4
    0x9000501A,  # IO_REPARSE_TAG_CLOUD_5
    0x9000601A,  # IO_REPARSE_TAG_CLOUD_6
    0x9000701A,  # IO_REPARSE_TAG_CLOUD_7
    0x9000801A,  # IO_REPARSE_TAG_CLOUD_8
    0x9000F01A,  # IO_REPARSE_TAG_CLOUD_MASK
    0x90000021,  # IO_REPARSE_TAG_ONEDRIVE
}


def _reparse_tag_win32(path):
    """Return Win32 reparse tag for an existing reparse point, or 0 if unavailable."""
    if os.name != 'nt':
        return 0
    import ctypes
    from ctypes import wintypes

    class WIN32_FIND_DATAW(ctypes.Structure):
        _fields_ = [
            ('dwFileAttributes', wintypes.DWORD),
            ('ftCreationTime', wintypes.FILETIME),
            ('ftLastAccessTime', wintypes.FILETIME),
            ('ftLastWriteTime', wintypes.FILETIME),
            ('nFileSizeHigh', wintypes.DWORD),
            ('nFileSizeLow', wintypes.DWORD),
            ('dwReserved0', wintypes.DWORD),
            ('dwReserved1', wintypes.DWORD),
            ('cFileName', wintypes.WCHAR * 260),
            ('cAlternateFileName', wintypes.WCHAR * 14),
        ]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    data = WIN32_FIND_DATAW()
    handle = kernel.FindFirstFileW(str(path), ctypes.byref(data))
    if handle == wintypes.HANDLE(-1).value:
        return 0
    try:
        return int(data.dwReserved0)
    finally:
        kernel.FindClose(handle)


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
        if stat.S_ISLNK(st.st_mode):
            raise OSError('Linked application lock path refused')
        if getattr(st, 'st_file_attributes', 0) & 0x400:
            tag = _reparse_tag_win32(p)
            # Never permit symlinks anywhere, nor any reparse point directly on
            # the lock file or its containing lock directory. Only known ancestor
            # mount-point/cloud tags strictly above the lock directory are permitted.
            if p in (path, path.parent) or tag == IO_REPARSE_TAG_SYMLINK or tag not in SAFE_ANCESTOR_REPARSE_TAGS:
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
        except BlockingIOError:
            if handle is not None: handle.close()
            if self.resource is not None: self.resource.release(); self.resource = None
            return False
        except OSError as exc:
            if handle is not None: handle.close()
            if self.resource is not None: self.resource.release(); self.resource = None
            if exc.errno in (errno.ENOSYS, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOLCK):
                raise OSError(f'Advisory file locking unsupported for {path}: {exc}') from exc
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or getattr(exc, 'winerror', None) in (32, 33):
                return False
            raise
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
