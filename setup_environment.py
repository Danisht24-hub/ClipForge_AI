"""V2.0 private candidate runtime bootstrap. No system-wide package installs or paid services."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project',type=Path,required=True)
    p.add_argument('--install',action='store_true',help='Create a new project .venv and install the reviewed project requirements')
    p.add_argument('--install-tzdata',action='store_true',help='Install free IANA timezone data in the project environment (network required)')
    p.add_argument('--repair',action='store_true',help='Explicitly repair project packages using pinned requirements')
    p.add_argument('--install-model',action='store_true',help='Download the free small Whisper model; requires network and storage')
    args=p.parse_args()
    root=args.project.absolute()
    for path in (root,*root.parents,root/'.venv',root/'requirements.txt'):
        if path.exists() or path.is_symlink():
            st=path.lstat()
            if path.is_symlink() or bool(getattr(st,'st_file_attributes',0)&0x400):
                raise ValueError('Linked project or environment path refused')
    if not all((root/n).is_file() for n in ('clipforge_accounts.py','clipforge.py','requirements.txt','requirements-creator.txt')):
        raise ValueError('Use a complete, trusted ClipForge V2.0.6 source tree')
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        print('FFmpeg and ffprobe must be installed and on PATH. No system tools were installed.');return 1
    constraints=[]
    if os.name=='nt' and (root/'requirements-windows-tested.txt').is_file():
        constraints=['-c',str(root/'requirements-windows-tested.txt')]
        print('Using the dependency versions from the verified Windows installation.',flush=True)
    target=root/'.venv'; interpreter=target/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
    if not target.exists():
        if not args.install:
            print('No project virtual environment found. Review requirements.txt, then rerun with --install if desired.');return 1
        if sys.version_info[:2] != (3,11):
            raise ValueError('Use Python 3.11 for the new environment, matching the tested Windows baseline')
        print('Creating a new isolated .venv and installing requirements.txt and requirements-creator.txt from pip. Network access is required.',flush=True)
        venv.EnvBuilder(with_pip=True).create(target)
        subprocess.run([str(interpreter),'-m','pip','install',*constraints,'-r',str(root/'requirements.txt'),'-r',str(root/'requirements-creator.txt')],cwd=root,check=True)
    elif not interpreter.is_file():
        raise ValueError('Existing .venv is incomplete. Repair it explicitly; this tool will not replace it')
    elif args.repair:
        subprocess.run([str(interpreter),'-m','pip','install',*constraints,'-r',str(root/'requirements.txt'),'-r',str(root/'requirements-creator.txt')],cwd=root,check=True)
    elif args.install:
        print('Existing environment preserved; no packages upgraded or replaced. Use --repair if an earlier installation was incomplete.')
    if args.install_tzdata:
        subprocess.run([str(interpreter),'-m','pip','install',*constraints,'tzdata'],cwd=root,check=True)
    for executable in ('ffmpeg','ffprobe'):
        subprocess.run([executable,'-version'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=20)
    subprocess.run([str(interpreter),'-m','pip','check'],cwd=root,check=True)
    if subprocess.call([str(interpreter),str(root/'clipforge_accounts.py'),'doctor'],cwd=root): return 1
    if args.install_model:
        subprocess.run([str(interpreter),str(root/'tools/prepare_models.py'),'--download'],cwd=root,check=True)
    return 0

if __name__=='__main__':
    try: raise SystemExit(main())
    except (ValueError,OSError,subprocess.SubprocessError) as e:
        print('Runtime setup stopped:',e,file=sys.stderr);raise SystemExit(1)
