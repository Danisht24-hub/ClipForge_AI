"""Guarded managed-workspace erasure with optional Google grant revocation. Never deletes remote videos."""
import argparse
from contextlib import ExitStack
import getpass
import os
from pathlib import Path
import sys

SOURCE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SOURCE))
from pipeline import workspace_auth as auth, channel_lifecycle as cl
from pipeline.workspace_management import offline_workspace, verify_password
from pipeline.application_lock import ApplicationLock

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
            else:
                if p.stat().st_nlink != 1:
                    raise ValueError("Shared hard-linked file found; automatic removal refused.")
                files.append(p)
    return files,dirs


def check_target(path, source):
    root=auth.no_links(path); source=auth.no_links(source)
    if root==source or root.is_relative_to(source) or source.is_relative_to(root):
        raise ValueError('Use a separate managed workspace, never the original engine or its parent.')
    rec=auth.account_record(root)
    if rec is None or root.name!='clipforge-'+rec['username']:
        raise ValueError('Expected an independently provisioned managed workspace.')
    return root,rec


def revoke_all(root, configs, known, files, *, external_verified, send):
    """Revoke configured grants before erasing anything. All workspace locks are held."""
    from pipeline.privacy_revocation import revoke_token, save_config
    from pipeline.privacy_consent import withdraw
    from pipeline.token_store import acquire_token_lock, read_token
    from pipeline.oauth_errors import AuthFailure

    if not external_verified:
        unknown = {f for f in files if f.name.lower() in ('token.json','playlist_token.json')} - known
        if unknown:
            raise ValueError('Untracked OAuth credential found; verify all grants externally before erasure.')
        existing = sorted((p for p in known if p.exists()), key=str)
        if not existing:
            raise ValueError('No saved grants found. Review Google Account connections and choose external confirmation.')
        with ExitStack() as stack:
            tokens = set()
            try:
                for p in existing:
                    stack.enter_context(acquire_token_lock(p))
                for p in existing:
                    obj = read_token(p)
                    token = obj.get('refresh_token') or obj.get('token')
                    if not isinstance(token,str) or not token.strip():
                        raise ValueError('Invalid credential')
                    tokens.add(token)
            except (OSError, ValueError, RuntimeError, AuthFailure):
                raise ValueError('Saved grants unavailable; check Google Account connections before erasure.') from None
            pause_profiles(configs, withdraw, save_config)
            for token in sorted(tokens):
                try:
                    accepted = (send or revoke_token)(token) is True
                except Exception:
                    accepted = False
                if not accepted:
                    raise ValueError('Remote revocation not fully confirmed. Profiles paused; local files retained. Review all Google grants externally and retry using external confirmation.')
            return len(tokens)
    pause_profiles(configs, withdraw, save_config)
    return 0


def pause_profiles(configs, withdraw, save_config):
    for p in configs.values():
        cfg = cl.read_config(p)
        withdraw(cfg)
        cfg.setdefault('publishing',{})['auto_upload'] = False
        cfg.setdefault('orchestrator',{})['enabled'] = False
        save_config(p,cfg)


def operate(path,source,*,apply=False,password=None,confirmation=None,remote_revoked=False,
            revoke_online=False,external_verified=False,shared_grant_ack=False,send=None):
    root,rec=check_target(path,source)
    enhanced = revoke_online or external_verified
    if revoke_online and external_verified:
        raise ValueError('Choose exactly one revocation method.')
    if enhanced:
        from pipeline.release_guard import MARKER as LOCAL_MARKER
        if not auth.inside(root,LOCAL_MARKER).is_file():
            raise ValueError('Enhanced erasure is limited to restricted local-file workspaces.')
    required = ('REVOKE AND ERASE ' if enhanced else 'ERASE ') + rec['username']
    if apply and (confirmation != required or not verify_password(rec,password)
                  or (not shared_grant_ack if enhanced else not remote_revoked)):
        raise ValueError('Password, exact erasure confirmation and grant review required.')
    if apply:
        from pipeline.workspace_auth import __file__ as auth_file
        installed=auth.inside(root,'pipeline/workspace_auth.py')
        if not installed.is_file() or installed.read_bytes().replace(b'\r\n',b'\n')!=Path(auth_file).read_bytes().replace(b'\r\n',b'\n'):
            raise ValueError('Upgrade the managed workspace to the current release before erasure.')
    creation_lock=auth.inside(root,"data/profile_creation.lock")
    with ApplicationLock(creation_lock), offline_workspace(root) as (root,current):
        if current!=rec: raise ValueError('Account changed; retry.')
        configs=cl.configurations(root)
        auth.validate_profiles(root,configs)
        locks={creation_lock, root/'data/master.lock', root/'data/shared_processing.lock',root/'data/creator_jobs/creator.lock'}
        blockers=[]
        known=set()
        for name,p in configs.items():
            cfg=cl.read_config(p)
            locks.update(cl.lock_paths(root,cfg))
            try: cl.check_idle(root,cfg,erase=True)
            except ValueError as e: blockers.append(str(e))
            token=auth.inside(root,cfg.get('youtube',{}).get('token_path','credentials/token.json'))
            if enhanced:
                from pipeline.privacy_revocation import paths
                known.update(paths(root,name,cfg,configs)[:2])
            if not enhanced and (token.exists() or token.with_name('playlist_token.json').exists()):
                blockers.append('Saved OAuth authorization remains; revoke and disconnect before erasure.')
        files,dirs=inventory(root)
        # Also refuse orphaned saved token files, not only tokens referenced by current profiles.
        for f in files:
            if not enhanced and f.is_relative_to(root/'credentials') and f.name.lower() in ('token.json','playlist_token.json'):
                blockers.append('Saved OAuth token found in credentials; revoke and disconnect first.')
        report={'profile_count':len(configs),'file_count':len(files),'blockers':sorted(set(blockers)), 'erased':False}
        if not apply: return report
        if blockers: raise ValueError('Erasure refused: '+ '; '.join(sorted(set(blockers))))
        if enhanced:
            report['confirmed_remote_token_revocations'] = revoke_all(root,configs,known,files,external_verified=external_verified,send=send)
            report['external_grant_review_confirmed'] = external_verified
            files,dirs=inventory(root)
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
    p.add_argument('--revoke-and-erase',action='store_true',help='Restricted workspace: revoke or verify all grants before full local deletion')
    a=p.parse_args()
    try:
        kwargs={'revoke_online':True} if a.revoke_and_erase else {}
        if a.apply:
            if not sys.stdin.isatty():raise ValueError('Use a local interactive terminal.')
            print('IRREVERSIBLE: all files in the selected managed workspace will be removed. Remote videos and external backups will NOT be removed.')
            password=getpass.getpass('Workspace password: ')
            if a.revoke_and_erase:
                print('Stop all workers and close Master first. Shared Google grants can affect other installations. Review every connected Google account, including backup and external copies.')
                print('Google Account connections: https://myaccount.google.com/connections')
                print('A: revoke saved grants online; B: I already removed all grants externally (or never authorized any).')
                choice=input('Type A or B: ').strip().upper()
                if choice not in ('A','B'): raise ValueError('Cancelled.')
                kwargs={'apply':True,'password':password,'confirmation':input('Type REVOKE AND ERASE followed by workspace username: '),
                        'revoke_online':choice=='A','external_verified':choice=='B',
                        'shared_grant_ack':input('Type REVIEWED ALL GRANTS to confirm the grant review and shared-grant impact: ')=='REVIEWED ALL GRANTS'}
            else:
                kwargs={'apply':True,'password':password,'confirmation':input('Type ERASE followed by workspace username: '),'remote_revoked':input('Type REVOKED to confirm Google authorization has been revoked and all external grants reviewed: ')=='REVOKED'}
        result=operate(a.workspace,SOURCE,**kwargs)
        import json
        print(json.dumps(result,indent=2));return int(bool(result['blockers']))
    except (OSError,ValueError,RuntimeError,TypeError,KeyboardInterrupt) as e:
        print('Workspace removal stopped:',str(e),file=sys.stderr);return 1

if __name__=='__main__':
    code=main()
    if os.environ.get('CLIPFORGE_DESKTOP_KEEP_CONSOLE')=='1' and sys.stdin.isatty():
        try: input('Press Enter to close this window.')
        except (EOFError,KeyboardInterrupt): pass
    raise SystemExit(code)
