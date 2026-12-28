"""Local OAuth token storage. Windows DPAPI is bound to the current OS user.

Linux/macOS development fallback is owner-only plaintext, not a public vault.
Never log decrypted contents or create a plaintext migration backup.
"""
from contextlib import contextmanager
import ctypes
import json
import os
import stat
import tempfile
import threading
import time
from pathlib import Path

MAGIC = b'CLIPFORGE-DPAPI-1\n'

_TOKEN_MUTEX_GUARD = threading.Lock()
_TOKEN_MUTEXES = {}
_TOKEN_LOCK_STATE = threading.local()


def _token_key(token_path):
    return os.path.normcase(os.path.abspath(os.fspath(token_path)))


class TokenStorageError(RuntimeError):
    pass


@contextmanager
def inprocess_token_mutex(token_path):
    key = _token_key(token_path)
    with _TOKEN_MUTEX_GUARD:
        lock = _TOKEN_MUTEXES.get(key)
        if lock is None:
            lock = threading.RLock()
            _TOKEN_MUTEXES[key] = lock
    with lock:
        yield


@contextmanager
def acquire_token_lock(token_path, *, nonblocking=False, timeout=10.0):
    """Acquire advisory file lock for a specific token file cleanly as a leaf lock."""
    from pipeline.application_lock import ApplicationLock
    from pipeline.oauth_errors import AuthFailure
    abs_path = os.path.abspath(os.fspath(token_path))
    key = os.path.normcase(abs_path)
    held = getattr(_TOKEN_LOCK_STATE, 'held', None)
    if held is None:
        held = {}
        _TOKEN_LOCK_STATE.held = held
    depth = held.get(key, 0)
    if depth > 0:
        # Same-thread re-entry avoids deadlocking against outer token lock handles.
        held[key] = depth + 1
        try:
            yield
        finally:
            if held.get(key, 1) <= 1:
                held.pop(key, None)
            else:
                held[key] -= 1
        return
    lock = ApplicationLock(Path(abs_path + '.lock'))
    deadline = time.monotonic() + (2.0 if nonblocking else float(timeout))
    while True:
        if lock.acquire():
            held[key] = 1
            try:
                yield
            finally:
                if held.get(key, 1) <= 1:
                    held.pop(key, None)
                else:
                    held[key] -= 1
                lock.release()
            return
        if time.monotonic() >= deadline:
            raise AuthFailure('token_busy')
        time.sleep(0.02)


def windows():
    return os.name == 'nt'


def _dpapi(data, decrypt=False):
    if not windows():
        raise TokenStorageError('Windows-protected token requires the original Windows account and device.')
    from ctypes import wintypes
    class Blob(ctypes.Structure):
        _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_ubyte))]
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    src = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    dst = Blob()
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p if decrypt else ctypes.c_wchar_p,
                   ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                   wintypes.DWORD, ctypes.POINTER(Blob)]
    fn.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    try:
        # UI forbidden; deliberately never use LOCAL_MACHINE protection.
        if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):
            raise TokenStorageError('Windows credential protection failed; check the OS account.')
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        ctypes.memset(buf, 0, len(buf))
        if dst.pbData:
            ctypes.memset(dst.pbData, 0, dst.cbData)
            kernel.LocalFree(ctypes.cast(dst.pbData, ctypes.c_void_p))


def check_path(path):
    path = Path(path).absolute()
    # Reject existing symlinks, junctions and other reparse points, including parents.
    for p in (path, *path.parents):
        try:
            s = p.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(s.st_mode) or getattr(s, 'st_file_attributes', 0) & 0x400:
            raise TokenStorageError('Linked credential path is not supported.')
        if p == path and (not stat.S_ISREG(s.st_mode) or s.st_nlink != 1):
            raise TokenStorageError('Shared or non-regular credential file is not supported.')
    return path


def read_token(path):
    raw = check_path(path).read_bytes()
    if raw.startswith(MAGIC):
        raw = _dpapi(raw[len(MAGIC):], decrypt=True)
    obj = json.loads(raw)
    if not isinstance(obj, dict):
        raise ValueError('Invalid saved authorization.')
    return obj


def encrypted(path):
    with check_path(path).open('rb') as f:
        return f.read(len(MAGIC)) == MAGIC


def save_token(path, obj):
    path = check_path(path)
    data = json.dumps(obj, separators=(',', ':')).encode('utf-8')
    if windows():
        data = MAGIC + _dpapi(data)
    elif path.exists() and encrypted(path):
        raise TokenStorageError('Refusing to downgrade a Windows-protected token.')
    path.parent.mkdir(parents=True, exist_ok=True)
    check_path(path)
    fd, name = tempfile.mkstemp(prefix='.oauth-', suffix='.tmp', dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if not windows():
            os.chmod(temp, 0o600)
        check_path(path)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def migrate_token(path):
    """Offline conversion, no refresh/revocation. Caller must stop all writers."""
    if not windows():
        raise TokenStorageError('Offline encryption migration is Windows-only.')
    if encrypted(path):
        read_token(path)  # confirm current account can decrypt
        return False
    obj = read_token(path)
    if not isinstance(obj.get('refresh_token'), str) or not obj['refresh_token'] or not obj.get('client_id'):
        raise TokenStorageError('Saved token is missing required OAuth fields; reconnect instead.')
    save_token(path, obj)
    return True
