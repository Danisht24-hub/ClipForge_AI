"""Local dependency license inventory; no network, user files or credentials."""
from importlib.metadata import distributions
import json
import platform
import subprocess
import sys

def report():
    packages=[]
    for dist in distributions():
        m=dist.metadata
        name=m.get('Name')
        if not name: continue
        packages.append({
            'name':name,'version':dist.version,
            'license_expression':m.get('License-Expression'),
            'license_classifiers':[c for c in m.get_all('Classifier',[]) if c.startswith('License ::')],
            'license_metadata_present':bool(m.get('License') or m.get('License-Expression') or any(c.startswith('License ::') for c in m.get_all('Classifier',[]))),
            'license_files':[str(f) for f in (dist.files or ()) if '.dist-info/licenses/' in str(f).replace('\\','/') or str(f).split('/')[-1].upper().startswith(('LICENSE','COPYING','NOTICE'))][:30],
        })
    try:
        ffmpeg=subprocess.run(['ffmpeg','-version'],capture_output=True,text=True,timeout=15,check=True).stdout.splitlines()[0]
    except (OSError,subprocess.SubprocessError,IndexError):
        ffmpeg='unavailable'
    return {'platform':platform.system(),'python':platform.python_version(),'ffmpeg':ffmpeg,
            'packages':sorted(packages,key=lambda p:p['name'].lower()),
            'license_review_complete':False,
            'note':'Package metadata is not a licensing opinion. Review actual license texts, transitive dependencies, FFmpeg build and model terms before redistribution.'}

if __name__=='__main__':
    print(json.dumps(report(),indent=2,ensure_ascii=True))
