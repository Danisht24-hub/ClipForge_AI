"""Export a private, source-only test candidate, not a public release."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pipeline.workspace_auth import account_record, inside, no_links
from pipeline.workspace_setup import REQUIRED, read_public_template

EXTRA=('clipforge_desktop.py','setup_environment.py','tools/workspace_erase.py',
       'tools/privacy_revocation.py','tools/release_readiness.py','tools/compliance_check.py',
       'tools/protect_oauth_tokens.py','tools/prepare_models.py','tools/v2_health_audit.py',
       'tools/validate_v206_release.py','tools/windows_maintenance.py','Setup_ClipForge.sh','Start_ClipForge.sh')
NOTICE='''ClipForge AI V2.0 — PRIVATE TEST CANDIDATE (not approved for public distribution)

Windows setup: install Python 3.11 and FFmpeg/ffprobe using trusted sources, then put both on PATH.
From the extracted directory run:
    py -3.11 setup_environment.py --project . --install --install-tzdata
    .\\.venv\\Scripts\\python.exe clipforge_desktop.py
Linux setup (native Python 3.11, venv, FFmpeg/ffprobe and optionally Tk and a desktop terminal):
    bash Setup_ClipForge.sh --install-model
    bash Start_ClipForge.sh --register
    bash Start_ClipForge.sh
Use a private Linux-native filesystem and a new workspace. Do not copy Windows .venv, absolute config paths or DPAPI tokens. Authorize again using your own desktop OAuth client. Linux token storage is owner-only plaintext (0600), not encrypted at rest; use encrypted disk storage for private testing. Native GPU drivers, Tk, dependency wheels and live OAuth still need verification. CPU is the default for new workspaces.
Create a local workspace, then create a channel, acknowledge the privacy notice, and save your own authorized Google Desktop app client as credentials/client_secrets.json in the new workspace (not the source installation), in Testing mode. Other channels in that workspace can reuse the client configuration at explicit Connect, but each must authorize independently. Do not import a different user's client configuration or tokens. Use original or lawfully supplied local videos. Configure the publishing timezone explicitly. Existing schedules are never migrated by this package.
Model weights must be available locally; native Windows setup, dependency availability, model download/setup, GPU support and Google production approval still require validation. This is not a standalone executable, signed installer, or hosted multi-tenant service. Legacy acquisition code is retained for developer compatibility, but the exported candidate and managed workspaces enforce local-only mode. Do not publish this archive or submit OAuth verification until all release gates are satisfied.
This export contains selected source files only. It does not contain credentials, runtime configs, accounts, databases, logs, media, models, virtual environments, or private assets. Review source contents separately for hardcoded secrets before sharing. No external backups are included or removed.
'''


def export(root, output):
    root=no_links(root); output=no_links(output)
    if account_record(root) is not None: raise ValueError('Export from the original trusted source installation, not a workspace.')
    if output.suffix.lower()!='.zip' or not output.parent.is_dir() or output.is_relative_to(root):
        raise ValueError('Choose a new ZIP outside the project, in an existing private directory.')
    if output.exists(): raise ValueError('Output already exists; refusing overwrite.')
    if any((d/'workspace.account.json').exists() for d in (output.parent,*output.parent.parents)):
        raise ValueError('Choose a location outside managed workspaces.')
    template,_=read_public_template(root)
    payload={}
    for rel in dict.fromkeys((*REQUIRED,*EXTRA)):
        f=inside(root,rel)
        if not f.is_file(): raise ValueError('Missing required release source: '+rel)
        data=template if rel=='config.example.yaml' else f.read_bytes()
        if rel.endswith('.sh'): data=data.replace(b'\r\n',b'\n')
        if rel.endswith('.py'):compile(data,rel,'exec')
        payload[rel]=data
    from pipeline.release_guard import MARKER, MARKER_TEXT
    payload[MARKER]=MARKER_TEXT.encode('ascii')
    payload['README_PRIVATE_TEST_CANDIDATE.txt']=NOTICE.encode('utf-8')
    payload['Start_ClipForge.cmd']=b'@echo off\r\ncd /d "%~dp0"\r\nif not exist .venv\\Scripts\\python.exe (echo Run Setup_ClipForge.cmd first. & pause & exit /b 1)\r\n.venv\\Scripts\\python.exe clipforge_desktop.py\r\nif errorlevel 1 pause\r\n'
    payload['Setup_ClipForge.cmd']=b'@echo off\r\ncd /d "%~dp0"\r\npy -3.11 setup_environment.py --project . --install --install-tzdata --install-model\r\nif errorlevel 1 (echo Setup incomplete. See README and retry after correcting the error. & pause & exit /b 1)\r\necho Setup complete. Open Start_ClipForge.cmd.\r\npause\r\n' 
    payload['.gitignore']=b'credentials/\ndata/\ndatabase/\nlogs/\noutput/\nassets/\nworkspace.account.json\nworkspace.erasing\nconfig*.yaml\n!config.example.yaml\n.venv/\n.env*\n*.db*\n*.sqlite*\n*.pem\n*.key\n__pycache__/\n'
    payload['SHA256_MANIFEST.json']=json.dumps({k:hashlib.sha256(v).hexdigest() for k,v in sorted(payload.items())},indent=2).encode('utf-8')
    buffer=io.BytesIO()
    with zipfile.ZipFile(buffer,'w',zipfile.ZIP_DEFLATED) as z:
        for k,v in sorted(payload.items()):z.writestr(k,v)
    # Exclusive creation: never replace an existing file.
    with output.open('xb') as f:
        try:f.write(buffer.getvalue())
        except BaseException:
            f.close();output.unlink(missing_ok=True);raise
    return len(payload)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',required=True,type=Path);a=p.parse_args()
    try:count=export(ROOT,a.output)
    except (OSError,ValueError,RuntimeError,SyntaxError) as e:
        print('Candidate export refused:',str(e),file=sys.stderr);return 1
    print(f'Private test candidate created: {count} files. Review code contents before sharing. Public release remains blocked.');return 0

if __name__=='__main__':raise SystemExit(main())
