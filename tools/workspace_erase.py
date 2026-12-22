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
# A stopped workspace can have stale local operational records. Only these
# specific recoverable state checks can be overridden for permanent erasure.
STALE_STATE_MESSAGES=frozenset({
    'Creator Studio job is pending or running; resolve it first.',
    'A processing job is still recorded as running; resolve it before changing this profile.',
    'Unresolved or in-flight upload; reconcile before permanent deletion.',
    'Unresolved upload or schedule reservation; reconcile before permanent deletion.',
})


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


def store_counts(root, files):
    """Count file categories without reading contents or exposing names/paths.

    Categories overlap, e.g. a database backup is both a database and a
    backup. All files, including unclassified ones, are removed on erasure.
    These are inventory hints, not an API-data discovery guarantee.
    """
    counts=dict(total_files=len(files), total_bytes=0, credential_files=0,
                database_files=0, database_sidecars=0, identity_receipts=0,
                log_files=0, backup_files=0, media_files=0)
    for f in files:
        parts=tuple(x.lower() for x in f.relative_to(root).parts)
        name=parts[-1]
        counts['total_bytes']+=f.stat().st_size
        if 'credentials' in parts or name in ('token.json','playlist_token.json'):
            counts['credential_files']+=1
        if f.suffix.lower() in ('.db','.sqlite','.sqlite3'):
            counts['database_files']+=1
        if name.endswith(('-wal','-shm','-journal')):
            counts['database_sidecars']+=1
        if 'channel_identity' in parts:
            counts['identity_receipts']+=1
        if 'logs' in parts or f.suffix.lower()=='.log':
            counts['log_files']+=1
        if any('backup' in x for x in parts) or f.suffix.lower() in ('.bak','.zip'):
            counts['backup_files']+=1
        if f.suffix.lower() in ('.mp4','.mov','.webm','.mkv','.wav','.mp3','.m4a','.srt','.vtt'):
            counts['media_files']+=1
    return counts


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
            revoke_online=False,external_verified=False,shared_grant_ack=False,discard_unresolved=False,send=None):
    root,rec=check_target(path,source)
    enhanced = revoke_online or external_verified
    if discard_unresolved and not enhanced:
        raise ValueError('Discarding unresolved history is restricted to explicit full workspace erasure.')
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
        unresolved=[]
        known=set()
        for name,p in configs.items():
            cfg=cl.read_config(p)
            locks.update(cl.lock_paths(root,cfg))
            try: cl.check_idle(root,cfg,erase=True)
            except ValueError as e:
                if enhanced and str(e) in STALE_STATE_MESSAGES:
                    unresolved.append(str(e))
                    if discard_unresolved is not True:
                        blockers.append('Unresolved local history: explicit discard confirmation required.')
                else:
                    blockers.append(str(e))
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
        token_files={f for f in files if f.name.lower() in ('token.json','playlist_token.json')}
        if revoke_online:
            if token_files-known:
                blockers.append('Untracked OAuth credential found; verify all grants externally before erasure.')
            if not any(p.exists() for p in known):
                blockers.append('No saved grants found. Review Google Account connections and choose external confirmation.')
        report={'profile_count':len(configs),'file_count':len(files),'blockers':sorted(set(blockers)),
                'store_inventory':store_counts(root,files),'configured_token_files_present':sum(p.exists() for p in known),
                'untracked_token_files':len(token_files-known) if enhanced else None,
                'profiles_with_unresolved_local_state':len(unresolved),
                'unresolved_history_discard_authorized':discard_unresolved is True,
                'external_copies_verified':False,'remote_videos_modified':False,
                'workspace_absence_verified':False,'erased':False}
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
    if root.exists() or root.is_symlink():
        raise RuntimeError('Workspace absence could not be confirmed.')
    report['workspace_absence_verified']=True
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
                print('Optional: discard unresolved LOCAL job/upload history after all workers stop. This does NOT cancel remote schedules. Re-creating this workspace will not restore duplicate-upload history.')
                kwargs['discard_unresolved']=input('Type DISCARD LOCAL JOB HISTORY to authorize, or press Enter to refuse: ')=='DISCARD LOCAL JOB HISTORY'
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
