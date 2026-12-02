"""Windows-only real process tree smoke test; no external programs."""
import os
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from pipeline.process_containment import attach_process, close_process_job


def main():
    if os.name != 'nt':
        print('SKIP: Windows Job Object test requires Windows')
        return
    import ctypes as c
    from ctypes import wintypes as w
    kernel = c.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    kernel.WaitForSingleObject.restype = w.DWORD
    kernel.CloseHandle.argtypes = [w.HANDLE]
    with TemporaryDirectory() as tmp:
        gate, pidfile = Path(tmp)/'gate', Path(tmp)/'pid'
        script = '''import sys,time,subprocess\nfrom pathlib import Path\nwhile not Path(sys.argv[1]).exists(): time.sleep(.05)\np=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])\nPath(sys.argv[2]).write_text(str(p.pid))\ntime.sleep(60)'''
        process = subprocess.Popen([sys.executable, '-c', script, str(gate), str(pidfile)], creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        child = None
        try:
            attach_process(process)
            gate.touch()
            deadline = time.monotonic()+10
            while not pidfile.exists() or not pidfile.read_text():
                assert time.monotonic()<deadline, 'Child failed to start'
                time.sleep(.05)
            child = kernel.OpenProcess(0x00100000, False, int(pidfile.read_text()))
            assert child, 'Cannot open test child process'
            assert close_process_job(process)
            process.wait(timeout=10)
            assert kernel.WaitForSingleObject(child, 10000) == 0
        finally:
            close_process_job(process)
            if process.poll() is None:
                process.kill(); process.wait(timeout=10)
            if child: kernel.CloseHandle(child)
    print('PASS: Windows Job Object terminates supervised process and child')

if __name__ == '__main__': main()
