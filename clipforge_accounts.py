"""Local account registration, storage onboarding, dependency checks and login launcher."""
import argparse
import getpass
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys

from pipeline.workspace_auth import account_record, no_links
from pipeline.workspace_setup import inspect_workspace, provision
from pipeline.workspace_management import browser_register, change_account

ROOT = Path(__file__).resolve().parent


def default_parent():
    if os.name == 'nt':
        base = os.environ.get('LOCALAPPDATA')
        if not base:
            raise ValueError('LOCALAPPDATA is unavailable; select an existing private directory')
        return Path(base) / 'ClipForgeAI' / 'workspaces'
    return Path.home() / '.local' / 'share' / 'clipforge' / 'workspaces'


def doctor():
    packages = ('cv2','numpy','soundfile','faster_whisper','ctranslate2','yt_dlp','googleapiclient','httplib2','yaml','python_multipart','PIL')
    missing = [n for n in packages if importlib.util.find_spec(n) is None]
    missing += [n for n in ('ffmpeg','ffprobe') if not shutil.which(n)]
    print('Python:', sys.version.split()[0])
    print('Missing runtime components:', ', '.join(missing) if missing else 'none detected')
    print('Model availability and GPU capability require separate checks.')
    return not missing


def launch(path, port):
    path, record = inspect_workspace(path)
    if not 1024 <= port <= 65000:
        raise ValueError('Choose a loopback port between 1024 and 65000')
    if not doctor():
        raise ValueError('Use the existing ClipForge virtual environment with its dependencies installed')
    # Do not inherit the original source directory through PYTHONPATH.
    env = dict(os.environ, PYTHONPATH=str(path), PYTHONNOUSERSITE='1', PYTHONUTF8='1')
    print('Account:', record['username'])
    print(f'Open http://127.0.0.1:{port}/ and sign in with your local workspace password.', flush=True)
    print('The existing production installation is separate. Stop it first if GPU or disk contention is possible.', flush=True)
    # Run in the foreground so stopping the terminal follows the engine shutdown path.
    return subprocess.call([sys.executable, str(path/'clipforge.py'), 'master', '--port', str(port)], cwd=path, env=env)


def main():
    if os.name != 'nt': os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    r = sub.add_parser('register'); r.add_argument('--name', required=True); r.add_argument('--parent', type=Path); r.add_argument('--timezone', default='Asia/Kolkata'); r.add_argument('--launch', action='store_true'); r.add_argument('--port', type=int, default=8872)
    l = sub.add_parser('launch'); l.add_argument('--workspace', type=Path, required=True); l.add_argument('--port', type=int, default=8872)
    s = sub.add_parser('list'); s.add_argument('--parent', type=Path)
    w = sub.add_parser('register-web'); w.add_argument('--parent',type=Path); w.add_argument('--timezone',default='Asia/Kolkata'); w.add_argument('--setup-port',type=int,default=8871); w.add_argument('--port',type=int,default=8872); w.add_argument('--launch',action='store_true'); w.add_argument('--open-browser',action='store_true')
    for command in ('change-password','reset-password','timezone'):
        m = sub.add_parser(command); m.add_argument('--workspace',type=Path,required=True)
        if command == 'timezone': m.add_argument('--value',required=True)
    sub.add_parser('doctor')
    a = p.parse_args()
    try:
        if a.command == 'doctor': return int(not doctor())
        if a.command == 'launch': return launch(a.workspace, a.port)
        if a.command in ('change-password','reset-password','timezone'):
            if not sys.stdin.isatty(): raise ValueError('Use an interactive terminal; never pass passwords on the command line')
            path, record = inspect_workspace(a.workspace)
            print('Stop Master Control and all workers for this workspace before changing its account.')
            if a.command == 'reset-password':
                print('Local recovery trusts the operating-system account with access to this private folder. It is not remote password recovery.')
                confirmation = input('Type RESET '+record['username']+' to confirm: ')
                if confirmation != 'RESET '+record['username']: raise ValueError('Recovery cancelled')
                current = None
            else:
                confirmation = None
                current = getpass.getpass('Current password: ')
            if a.command == 'timezone':
                change_account(path,current,tz=a.value)
                print('Display timezone updated. New profiles use it; existing profiles retain their saved schedule timezone.')
            else:
                password=getpass.getpass('New password (12+ characters): ')
                if password != getpass.getpass('Repeat new password: '): raise ValueError('Passwords do not match')
                change_account(path,current,password=password,reset_confirmation=confirmation)
                print('Password updated. Next launch requires the new password. YouTube authorization is unchanged.')
            return 0
        parent = no_links(a.parent if a.parent else default_parent())
        if a.command == 'list':
            for path in sorted(parent.glob('clipforge-*')):
                if path.is_symlink() or not path.is_dir(): continue
                try:
                    rec = account_record(path)
                    if rec: print(rec['username'], '|', rec['timezone'], '|', path)
                except (OSError, ValueError): print('Skipped invalid workspace')
            return 0
        if not a.parent: parent.mkdir(parents=True, exist_ok=True)
        print('Local workspace storage:', parent)
        print('Choose a private directory accessible only to your operating-system account. This is not an internet-facing login service.')
        print('New profiles use your selected timezone. Existing reservations retain their UTC timestamps.')
        if not doctor(): raise ValueError('Runtime preflight failed; use your working ClipForge virtual environment')
        if a.command == 'register-web':
            if not sys.stdin.isatty(): raise ValueError('Start setup from an interactive local terminal')
            if a.launch and a.setup_port == a.port: raise ValueError('Choose separate setup and dashboard ports')
            workspace=browser_register(ROOT,parent,a.timezone,a.setup_port,open_browser=a.open_browser)
            print('Workspace created:',workspace)
            if a.launch: return launch(workspace,a.port)
            print(f'Launch: python clipforge_accounts.py launch --workspace "{workspace}" --port {a.port}')
            return 0
        if not sys.stdin.isatty(): raise ValueError('Register in an interactive terminal; never pass passwords on the command line')
        password = getpass.getpass('New local workspace password (12+ characters): ')
        confirm = getpass.getpass('Repeat password: ')
        if password != confirm: raise ValueError('Passwords do not match')
        workspace = provision(ROOT, parent, a.name, password, a.timezone)
        del password, confirm
        print('Workspace created:', workspace)
        print('No existing channels, credentials, media, queues or settings were copied.')
        print('Create a channel after login, acknowledge privacy notice, then add your own desktop OAuth client and connect.')
        if a.launch: return launch(workspace, a.port)
        print(f'Launch: python clipforge_accounts.py launch --workspace "{workspace}" --port {a.port}')
        return 0
    except (OSError, ValueError, RuntimeError, KeyboardInterrupt) as exc:
        print('Workspace operation stopped:', str(exc) if not isinstance(exc, KeyboardInterrupt) else 'cancelled', file=sys.stderr)
        return 1


if __name__ == '__main__': raise SystemExit(main())
