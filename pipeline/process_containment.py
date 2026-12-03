"""Windows kill-on-close job containment for supervised subprocesses."""
import os


def attach_process(process):
    if os.name != 'nt':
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
    # Explicit termination avoids relying solely on last-handle closure.
    if not kernel.TerminateJobObject(handle, 1):
        import ctypes
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.CloseHandle(handle):
        import ctypes
        raise ctypes.WinError(ctypes.get_last_error())
    process._clipforge_job = None
    return True
