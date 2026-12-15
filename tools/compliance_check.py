"""Offline local inventory and optional bounded maintenance. No Google requests."""
import argparse
import os
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pipeline import channel_lifecycle as cl
from pipeline.compliance_maintenance import audit_profile, maintain_profile, prune_orphan_analytics
from pipeline.privacy_revocation import stopped_profiles
from pipeline.local_source_policy import local_only
from pipeline.privacy_consent import accepted, allowed
from pipeline.token_store import encrypted


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project',type=Path,default=ROOT)
    p.add_argument('--maintain',action='store_true',help='With Master and all workers closed, remove expired analytics and identity receipts only.')
    a=p.parse_args(); root=a.project.resolve(); os.chdir(root)
    if not (root/'clipforge.py').is_file(): p.error('Choose configured project root')
    def run(configs):
        for name,path in configs.items():
            c=cl.read_config(path)
            print(f'\n=== {name} ({path.name}) ===')
            print('Local-file-only:',local_only(c),'| notice accepted:',accepted(c),'| operations allowed:',allowed(c))
            for label,t in [('upload',Path(c.get('youtube',{}).get('token_path','credentials/token.json'))),('playlist',Path(c.get('youtube',{}).get('token_path','credentials/token.json')).with_name('playlist_token.json'))]:
                try: state='missing' if not t.is_file() else ('encrypted envelope' if encrypted(t) else 'plaintext / unknown')
                except (RuntimeError,OSError,ValueError): state='unavailable'
                print(label,'token:',state)
            if a.maintain:
                print('Bounded maintenance:',maintain_profile(root,name,c,configs))
                print('Unassigned analytics removed:',prune_orphan_analytics(root,name,c,configs))
            print('Counts:',audit_profile(root,name,c,configs))
        print('\nProduction readiness: NOT CERTIFIED.')
        print('Review API identifiers and recovery provenance, legacy source acquisition, backup/log retention, all-account erasure, verified contact, and live OAuth before submission.')
        print('No videos, publishing queues, reservations, source records or credentials changed by this tool.')
    if a.maintain:
        with stopped_profiles(root) as configs: run(configs)
    else: run(cl.configurations(root))

if __name__=='__main__':main()
