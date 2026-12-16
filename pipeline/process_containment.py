"""Windows kill-on-close job containment and POSIX/Windows shutdown signals."""
import os
import signal
import subprocess
import threading
from pathlib import Path


def probe_media_duration(path):
    """Best-effort duration probe in seconds without raising on synthetic/mock files."""
    if not path:
        return None
    p = Path(path)
    if not p.is_file() or p.stat().st_size == 0:
        return None
    try:
        out = subprocess.check_output(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'default=nw=1:nk=1', str(p)],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=15,
        ).strip()
        val = float(out)
        return val if val > 0 else None
    except Exception:
        return None


def ffmpeg_timeout(
    duration_seconds=None,
    *,
    media_path=None,
    factor=2.0,
    overhead=600,
    min_seconds=900,
    max_seconds=14400,
):
    """Compute bounded, workload-aware FFmpeg execution timeout in seconds."""
    dur = None
    if duration_seconds is not None:
        try:
            d = float(duration_seconds)
            if d > 0:
                dur = d
        except (TypeError, ValueError):
            pass
    if dur is None and media_path is not None:
        dur = probe_media_duration(media_path)
    if dur is None and media_path is not None:
        try:
            size_mb = Path(media_path).stat().st_size / (1024 * 1024)
            # Conservative offline fallback assuming ~0.25 MB/s processing floor when ffprobe cannot read header.
            dur = size_mb * 4.0
        except OSError:
            dur = 0.0
    if dur is None:
        return int(min_seconds)
    computed = int(dur * float(factor) + int(overhead))
    return max(int(min_seconds), min(int(max_seconds), computed))


def attach_process(process):
    if os.name != 'nt' or process is None or not hasattr(process, '_handle'):
        return
    import ctypes as c
    from ctypes import wintypes as w

    class Basic(c.Structure):
        _fields_ = [('PerProcessUserTimeLimit', c.c_longlong),
                    ('PerJobUserTimeLimit', c.c_longlong), ('LimitFlags', w.DWORD),
                    ('MinimumWorkingSetSize', c.c_size_t), ('MaximumWorkingSetSize', c.c_size_t),
                    ('ActiveProcessLimit', w.DWORD), ('Affinity', c.c_size_t),
                    ('PriorityClass', w.DWORD), ('SchedulingClass', w.DWORD)]

    class IO(c.Structure):
        _fields_ = [(name, c.c_ulonglong) for name in ('ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount', 'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]

    class Extended(c.Structure):
        _fields_ = [('BasicLimitInformation', Basic), ('IoInfo', IO),
                    ('ProcessMemoryLimit', c.c_size_t), ('JobMemoryLimit', c.c_size_t),
                    ('PeakProcessMemoryUsed', c.c_size_t), ('PeakJobMemoryUsed', c.c_size_t)]

    kernel = c.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [c.c_void_p, w.LPCWSTR]
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
    kernel.SetInformationJobObject.restype = w.BOOL
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    kernel.AssignProcessToJobObject.restype = w.BOOL
    kernel.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
    kernel.TerminateJobObject.restype = w.BOOL
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.CloseHandle.restype = w.BOOL
    handle = kernel.CreateJobObjectW(None, None)
    try:
        if not handle:
            raise c.WinError(c.get_last_error())
        limits = Extended()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(handle, 9, c.byref(limits), c.sizeof(limits)):
            raise c.WinError(c.get_last_error())
        if not kernel.AssignProcessToJobObject(handle, int(process._handle)):
            raise c.WinError(c.get_last_error())
        process._clipforge_job = (kernel, handle)
    except BaseException:
        if handle:
            kernel.CloseHandle(handle)
        if process.poll() is None:
            process.kill()
        process.wait(timeout=30)
        raise


def close_process_job(process):
    if process is None or os.name != 'nt':
        return False
    job = getattr(process, '_clipforge_job', None)
    if job is None:
        return False
    kernel, handle = job
    import ctypes
    term_err = None
    close_err = None
    try:
        # Explicit termination avoids relying solely on last-handle closure.
        if not kernel.TerminateJobObject(handle, 1):
            term_err = ctypes.WinError(ctypes.get_last_error())
    finally:
        if not kernel.CloseHandle(handle):
            close_err = ctypes.WinError(ctypes.get_last_error())
        process._clipforge_job = None
    if term_err is not None:
        raise term_err
    if close_err is not None:
        raise close_err
    return True


def install_shutdown_handlers(on_stop=None, raise_keyboard_interrupt=False):
    """Register clean SIGTERM (and Windows SIGBREAK) shutdown handlers on main thread."""
    if threading.current_thread() is not threading.main_thread():
        return []
    signals = [signal.SIGTERM]
    sigbreak = getattr(signal, 'SIGBREAK', None)
    if sigbreak is not None:
        signals.append(sigbreak)
    stopped_once = {'flag': False}

    def handler(_signum, _frame):
        if on_stop is not None:
            on_stop()
        if raise_keyboard_interrupt or stopped_once['flag']:
            raise KeyboardInterrupt()
        stopped_once['flag'] = True

    installed = []
    for sig in signals:
        try:
            signal.signal(sig, handler)
            installed.append(sig)
        except (OSError, RuntimeError, ValueError):
            continue
    return installed
