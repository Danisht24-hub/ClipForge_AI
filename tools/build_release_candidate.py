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
       'tools/validate_v206_release.py','tools/windows_maintenance.py','Setup_ClipForge.sh','Start_ClipForge.sh',
       'Build_ClipForge_EXE.ps1','tools/ClipForgeLauncher.cs','Build_ClipForge_EXE.cmd',
       'Setup_ClipForge.cmd','Start_ClipForge.cmd','Verify_ClipForge.cmd',
       'tools/desktop_smoke.py','tools/verify_release_manifest.py','Build_ClipForge_Distribution.cmd',
       'tools/ClipForgeInstaller.cs','tools/pack_desktop_installer.py','Prepare_Windows_Prerequisites.cmd','Verify_ClipForge_EndToEnd.cmd','tools/release_acceptance.py','requirements-windows-tested.txt','RELEASE_README.txt','RELEASE_GATES.txt','RELEASE_EVIDENCE.txt','tools/dependency_inventory.py','Inventory_ClipForge_Dependencies.cmd')
NOTICE='''ClipForge AI V2.0.6 — PRIVATE DESKTOP RELEASE CANDIDATE 5 (RC5)

FIRST RUN ON WINDOWS
1. Extract this ZIP into a NEW private folder. Do not extract over your existing ClipForge project or an account workspace.
2. Setup checks Python 3.11 x64 (with pip, Tk and the py launcher) and FFmpeg/ffprobe. Missing prerequisites may be installed via an explicit Windows Package Manager prompt. Reopen the terminal after installing dependencies. Use the standard Windows .NET Framework compiler already available on supported Windows installations.
3. Double-click Setup_ClipForge.cmd. It checks the archive manifest, creates or repairs the candidate-local Python environment, downloads the free small Whisper model to the local OS account cache, builds ClipForge.exe, and runs an isolated two-account login/channel smoke test. Internet access, sufficient disk space, and native dependencies are required. This may take several minutes. It does not change your existing production project. The resulting ClipForge.exe is an unsigned launcher requiring the full installed folder. Setup stops and prints an error if any required step fails.
4. Double-click ClipForge.exe. Select a private storage folder and create a workspace. Follow the local one-time setup code in the separate console, create a local password, and sign in. Existing accounts can be selected and launched from the same app. Use a unique port if another workspace is already running. Keep the workspace terminal open.
   Registration displays the allowed workspace name characters and refreshes the workspace list after successful creation.
   Original installation (only for unmigrated legacy projects): use Open original Master to access the existing dashboard at port 8772. If stopped, use Start original automation and select the original developer project directory, then confirm. Existing channels and history stay in that directory. Do not select the new workspace or desktop candidate as the original project.
5. Create a new channel and acknowledge privacy controls. Use original or lawfully supplied local videos via Creator Studio. The public-candidate guard blocks remote audiovisual acquisition. Connect your own authorized Google Desktop OAuth client in Testing mode only, using a disposable channel. Do not import another user's client configuration or tokens. Verify a private test upload explicitly before considering public scheduling. New workspaces have no copied channels or media.
6. Run Verify_ClipForge.cmd to repeat local native executable, login, channel creation, session isolation, and runtime checks. Run Verify_ClipForge_EndToEnd.cmd separately for actual local AI processing on a short original video. Send the count-only report to the developer. The test creates disposable fixture accounts and never contacts Google or uploads media. The disposable smoke test does not validate model inference; the separate end-to-end test does. Neither validates live OAuth or production policy compliance.

SINGLE-FILE INSTALLER BUILD (developer, Windows only)
Run Build_ClipForge_Distribution.cmd from this extracted candidate. It uses the .NET Framework compiler to embed only manifest-verified application files in ClipForge_Setup.exe, and runs its native isolated extraction self-test. This is a single-file unsigned private installer; opening it extracts into a unique local installation folder and starts the same setup. Python 3.11 and FFmpeg remain prerequisites. User media, credentials, models and accounts are never embedded. Do not share publicly before production readiness.

LINUX
Use native Python 3.11, venv, FFmpeg/ffprobe and optionally Tk and a desktop terminal.
    bash Setup_ClipForge.sh --install-model
    bash Start_ClipForge.sh
Use a private Linux-native filesystem. Do not copy Windows .venv or DPAPI tokens. Linux token storage is owner-only plaintext (0600); use encrypted disk storage for private testing.

ARCHITECTURE AND LIMITATIONS
Each installation provides local user accounts (hashed passwords and loopback browser sessions), independent profile folders and local media. No cloud account or video database, cross-device account synchronization or hosted multi-tenant service. The OS account and folder permissions protect local data; the app is not a security sandbox. User storage requires at least 20 GiB free. The manifest checks integrity against this archive, not publisher authenticity. The launcher is an unsigned bootstrap, not a standalone executable or signed installer. RC3 passed native Windows setup and installer extraction. A real local CPU Creator test passed on Windows in the prior RC3 installation with the improved acceptance script. RC5 native installer build, clean-device deployment, GPU support and Google production approval remain gates. Do not publish this archive or submit OAuth verification until all release gates are satisfied.
The archive contains selected application source only. No credentials, runtime configs, accounts, databases, logs, videos, models, virtual environments, or private assets. No live data is migrated. Existing YouTube scheduling is unaffected. If channels have already been migrated, use the existing managed workspace, not the retired original configs. See RELEASE_EVIDENCE.txt.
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
        if rel.endswith('.cmd'): data=data.replace(b'\r\n',b'\n').replace(b'\n',b'\r\n')
        if rel.endswith('.py'):compile(data,rel,'exec')
        payload[rel]=data
    from pipeline.release_guard import MARKER, MARKER_TEXT
    payload[MARKER]=MARKER_TEXT.encode('ascii')
    payload['README_PRIVATE_TEST_CANDIDATE.txt']=NOTICE.encode('utf-8')
    payload['.gitignore']=b'credentials/\ndata/\ndatabase/\nlogs/\noutput/\nassets/\nworkspace.account.json\nworkspace.erasing\nconfig*.yaml\n!config.example.yaml\n.venv/\n.clipforge-runtime-ready\nClipForge.exe\nClipForge_Setup.exe\n.env*\n*.db*\n*.sqlite*\n*.pem\n*.key\n__pycache__/\n'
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
