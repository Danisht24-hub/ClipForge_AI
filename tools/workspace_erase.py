"""Offline managed-workspace erasure. Never contacts Google or deletes remote videos."""
import argparse
import getpass
import os
from pathlib import Path
import sys

SOURCE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SOURCE))
from pipeline import workspace_auth as auth, channel_lifecycle as cl
from pipeline.workspace_management import offline_workspace, verify_password

MARKER='workspace.erasing'


def fail(exc):
    raise exc


def inventory(root):
    files=[]; dirs=[]
    for base, folders, names in os.walk(root, followlinks=False, onerror=fail):
        for n in folders+names:
            p=Path(base)/n
            if auth.linked(p) or not (p.is_dir() or p.is_file()):
                raise ValueError('Linked or unsupported content; automatic removal refused.')
            if n in (auth.ACCOUNT_FILE,MARKER) and p.parent!=root:
                raise ValueError('Nested workspace found; automatic removal refused.')
            if n=='.git': raise ValueError('Git repository inside workspace; automatic removal refused.')
            if p.is_dir(): dirs.append(p)
            else: files.append(p)
    return files,dirs


def check_target(path, source):
    root=auth.no_links(path); source=auth.no_links(source)
    if root==source or root.is_relative_to(source) or source.is_relative_to(root):
        raise ValueError('Use a separate managed workspace, never the original engine or its parent.')
    rec=auth.account_record(root)
    if rec is None or root.name!='clipforge-'+rec['username']:
        raise ValueError('Expected an independently provisioned managed workspace.')
    return root,rec


def operate(path,source,*,apply=False,password=None,confirmation=None,remote_revoked=False):
    root,rec=check_target(path,source)
    if apply and (confirmation!='ERASE '+rec['username'] or not remote_revoked or not verify_password(rec,password)):
        raise ValueError('Password, exact erasure confirmation and remote revocation confirmation required.')
    if apply:
        from pipeline.workspace_auth import __file__ as auth_file
        installed=auth.inside(root,'pipeline/workspace_auth.py')
        if not installed.is_file() or installed.read_bytes().replace(b'\r\n',b'\n')!=Path(auth_file).read_bytes().replace(b'\r\n',b'\n'):
            raise ValueError('Upgrade the managed workspace to the current release before erasure.')
    with offline_workspace(root) as (root,current):
        if current!=rec: raise ValueError('Account changed; retry.')
        configs=cl.configurations(root)
        auth.validate_profiles(root,configs)
        locks={root/'data/master.lock', root/'data/shared_processing.lock',root/'data/creator_jobs/creator.lock'}
        blockers=[]
        for name,p in configs.items():
            cfg=cl.read_config(p)
            locks.update(cl.lock_paths(root,cfg))
            try: cl.check_idle(root,cfg,erase=True)
            except ValueError as e: blockers.append(str(e))
            token=auth.inside(root,cfg.get('youtube',{}).get('token_path','credentials/token.json'))
            if token.exists() or token.with_name('playlist_token.json').exists():
                blockers.append('Saved OAuth authorization remains; revoke and disconnect before erasure.')
        files,dirs=inventory(root)
        # Also refuse orphaned saved token files, not only tokens referenced by current profiles.
        for f in files:
            if f.is_relative_to(root/'credentials') and f.name.lower() in ('token.json','playlist_token.json'):
                blockers.append('Saved OAuth token found in credentials; revoke and disconnect first.')
        report={'profile_count':len(configs),'file_count':len(files),'blockers':sorted(set(blockers)), 'erased':False}
        if not apply: return report
        if blockers: raise ValueError('Erasure refused: '+ '; '.join(sorted(set(blockers))))
        marker=root/MARKER
        # Fail closed if interrupted. Never remove the marker until all runnable source is gone.
        with marker.open('x',encoding='ascii') as out:
            out.write('Local workspace erasure started. Do not launch.\n');out.flush();os.fsync(out.fileno())
        try:
            for f in files:
                if f in locks: continue
                if auth.linked(f): raise ValueError('Workspace changed; erasure stopped.')
                f.unlink()
        except (OSError,ValueError) as e:
            raise RuntimeError('Erasure interrupted; workspace is disabled. Close all applications and finish removing this directory locally.') from e
    # Windows lock files can only be unlinked after release. All application source is gone.
    files,dirs=inventory(root)
    if any(f not in locks and f!=marker for f in files):
        raise RuntimeError('Unexpected files appeared; workspace remains disabled. Finish removal locally.')
    for f in files:
        if f!=marker: f.unlink()
    for d in sorted(dirs,key=lambda x:len(x.parts),reverse=True): d.rmdir()
    marker.unlink();root.rmdir()
    report['erased']=True
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--workspace',type=Path,required=True);p.add_argument('--apply',action='store_true')
    a=p.parse_args()
    try:
        kwargs={}
        if a.apply:
            if not sys.stdin.isatty():raise ValueError('Use a local interactive terminal.')
            print('IRREVERSIBLE: all files in the selected managed workspace will be removed. Remote videos and external backups will NOT be removed.')
            kwargs={'apply':True,'password':getpass.getpass('Workspace password: '),'confirmation':input('Type ERASE followed by workspace username: '),'remote_revoked':input('Type REVOKED to confirm Google authorization has been revoked and all external grants reviewed: ')=='REVOKED'}
        result=operate(a.workspace,SOURCE,**kwargs)
        import json
        print(json.dumps(result,indent=2));return int(bool(result['blockers']))
    except (OSError,ValueError,RuntimeError,TypeError,KeyboardInterrupt) as e:
        print('Workspace removal stopped:',str(e),file=sys.stderr);return 1

if __name__=='__main__':raise SystemExit(main())
