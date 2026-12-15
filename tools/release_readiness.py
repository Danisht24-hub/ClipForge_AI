"""Offline V1.6.6 readiness report. No Google API calls or persistent data mutation."""
import argparse
import json
import os
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pipeline.release_readiness import report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project',type=Path,default=ROOT)
    p.add_argument('--json',action='store_true')
    p.add_argument('--require-ready',action='store_true',help='Fail the release gate until remaining requirements are implemented.')
    a=p.parse_args();root=a.project.resolve();os.chdir(root)
    if not (root/'clipforge.py').is_file(): p.error('Select configured project root')
    try: result=report(root)
    except Exception as exc:
        print('Assessment unavailable: '+type(exc).__name__);return 1
    if a.json: print(json.dumps(result,indent=2))
    else:
        for profile in result['profiles']:
            print('\n=== '+profile['profile']+' ===')
            print('Token:',profile['token_status']);print('Record counts:',profile['counts'])
            for issue in profile['local_findings']: print('REVIEW:',issue)
        print('\nPRODUCTION SUBMISSION: BLOCKED')
        for issue in result['manual_gates']: print('REQUIRED:',issue)
    return int(a.require_ready and not result['production_ready'])

if __name__=='__main__':raise SystemExit(main())
