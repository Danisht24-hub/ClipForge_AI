"""Build a single unsigned Windows installer that embeds only the verified candidate."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tools.verify_release_manifest import verify


def write_payload(root,output):
    count=verify(root)
    names=sorted(json.loads((root/'SHA256_MANIFEST.json').read_text(encoding='utf-8')))
    with zipfile.ZipFile(output,'x',zipfile.ZIP_DEFLATED) as z:
        for name in names+['SHA256_MANIFEST.json']:
            z.write(root/name,name)
    return count+1


def build(root):
    if os.name!='nt':raise ValueError('Run the native executable build on Windows')
    base=Path(os.environ['WINDIR'])/'Microsoft.NET'
    compilers=[base/f/'v4.0.30319'/'csc.exe' for f in ('Framework64','Framework')]
    compiler=next((p for p in compilers if p.is_file()),None)
    if compiler is None:raise ValueError('Windows .NET Framework C# compiler unavailable')
    output=root/'ClipForge_Setup.exe'
    if output.exists():raise FileExistsError('ClipForge_Setup.exe already exists; use a clean candidate folder')
    with tempfile.TemporaryDirectory(prefix='clipforge-installer-build-') as td:
        archive=Path(td)/'payload.zip';count=write_payload(root,archive)
        staged=Path(td)/'ClipForge_Setup.exe'
        command=[str(compiler),'/nologo','/target:winexe','/optimize+',
                 '/reference:System.Windows.Forms.dll','/reference:System.IO.Compression.dll',
                 '/reference:System.IO.Compression.FileSystem.dll',f'/out:{staged}',
                 f'/resource:{archive},ClipForge.Payload.zip',str(root/'tools/ClipForgeInstaller.cs')]
        subprocess.run(command,cwd=root,check=True,timeout=90)
        subprocess.run([str(staged),'--self-test'],cwd=root,check=True,timeout=60)
        with output.open('xb') as f:
            try:f.write(staged.read_bytes())
            except BaseException:
                f.close();output.unlink(missing_ok=True);raise
    print('Built and self-tested ClipForge_Setup.exe with',count,'application files.')
    print('Unsigned private candidate. Do not distribute publicly until native runtime and production release gates are satisfied.')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--payload-only',type=Path,help='Create an archive for offline verification without compiling an EXE');a=p.parse_args()
    try:
        if a.payload_only:print('Verified payload files:',write_payload(ROOT,a.payload_only.absolute()))
        else:build(ROOT)
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:print('Installer build stopped:',exc,file=sys.stderr);raise SystemExit(1)
