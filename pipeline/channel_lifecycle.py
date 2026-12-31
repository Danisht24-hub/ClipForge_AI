"""Local profile lifecycle. No social-media API mutations. Archive before erase."""
import copy
import os
import json
import ntpath
import posixpath
import re
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path, PurePosixPath
import yaml
from pipeline.application_lock import ApplicationLock
from pipeline.channel_profiles import NAME

CONFIG_NAMES = ('config.yaml', 'config.archived.yaml', 'config.deleting.yaml')


def config_locations(root):
    root = Path(root).resolve()
    for p in (root/'data',root/'data'/'profiles'):
        if (p.exists() or p.is_symlink()) and linked(p): raise ValueError('Unsafe profiles directory')
    return [('default', root)] + [(p.name, p) for p in sorted((root/'data'/'profiles').glob('*'))
        if NAME.fullmatch(p.name) and p.name != 'default' and p.is_dir() and not linked(p)]


def linked(p):
    return p.is_symlink() or bool(getattr(p.lstat(), 'st_file_attributes', 0) & 0x400)


def configurations(root):
    """Include archived and interrupted-deletion configurations in isolation and budget checks."""
    result = {}
    for name, directory in config_locations(root):
        files = [directory/n for n in CONFIG_NAMES if (directory/n).exists() or (directory/n).is_symlink()]
        if len(files)>1 or any(linked(p) or not p.is_file() for p in files):
            raise ValueError('Conflicting or unsafe profile configuration: '+name)
        if files: result[name] = files[0]
    return result


def read_config(p):
    c = yaml.safe_load(p.read_text(encoding='utf-8-sig'))
    if not isinstance(c, dict): raise ValueError('Invalid profile configuration')
    return c


PORTABLE_ANCHOR_RE = re.compile(
    r'(?:^|/)(data/profiles/[a-z][a-z0-9_-]{0,31}(?:/.*)?|credentials/profiles/[a-z][a-z0-9_-]{0,31}(?:/.*)?|data/creator_jobs/[a-z][a-z0-9_-]{0,31}(?:/.*)?|data/creator_assets/[a-z][a-z0-9_-]{0,31}(?:/.*)?)\Z'
)


def _split_portable_profile_anchor(raw):
    text = str(raw).strip()
    if not text or '\x00' in text:
        raise ValueError('Invalid path')
    posix_view = text.replace('\\', '/')
    m = PORTABLE_ANCHOR_RE.search(posix_view)
    if not m:
        return None
    rel = m.group(1)
    if '..' in PurePosixPath(rel).parts:
        raise ValueError('Unsafe parent traversal in profile path')
    return rel


def local_path(root, value, *, host_os=None):
    root_path = Path(root).resolve()
    active_os = host_os or os.name
    text = str(value).strip()
    if not text or '\x00' in text:
        raise ValueError('Invalid configured path')
    drive, _ = ntpath.splitdrive(text)
    is_win_abs = bool(drive) or text.startswith(('\\\\', '//'))
    is_posix_abs = posixpath.isabs(text)
    if not is_win_abs and not is_posix_abs:
        rel_posix = text.replace('\\', '/')
        return (root_path / PurePosixPath(rel_posix)).resolve()

    anchor = _split_portable_profile_anchor(text)
    if anchor is not None:
        foreign_syntax = (active_os != 'nt' and is_win_abs) or (active_os == 'nt' and not drive and is_posix_abs)
        if foreign_syntax:
            return (root_path / PurePosixPath(anchor)).resolve()
        native = Path(text)
        try:
            native_res = native.resolve()
        except OSError:
            native_res = native.absolute()
        if native_res.is_relative_to(root_path):
            return native_res
        parts = PurePosixPath(anchor).parts
        profile_root = root_path / parts[0] / parts[1] / parts[2]
        # Only re-anchor same-OS absolute paths when the old profile directory is gone and the moved profile exists under root.
        anchor_token = '/' + '/'.join(parts[:3])
        posix_norm = text.replace('\\', '/')
        idx = posix_norm.rfind(anchor_token)
        old_profile_dir = Path(text[:idx + len(anchor_token)]) if idx >= 0 else native.parent
        if not old_profile_dir.exists() and profile_root.exists():
            return (root_path / PurePosixPath(anchor)).resolve()
        return native_res

    if active_os != 'nt' and is_win_abs:
        raise ValueError('Unportable Windows path cannot be accessed on POSIX host: ' + text)
    if active_os == 'nt' and not drive and is_posix_abs:
        raise ValueError('Unportable POSIX path cannot be accessed on Windows host: ' + text)
    return Path(text).resolve()


def resolve_config_paths(root, cfg):
    """Resolve profile-owned paths for active host OS while leaving external storage intact."""
    if not isinstance(cfg, dict):
        return cfg
    root_path = Path(root).resolve()
    out = copy.deepcopy(cfg)
    key_groups = (
        ('source_monitor', ('sources_file', 'database_path')),
        ('processing', ('database_path', 'workspace_directory', 'log_directory')),
        ('publishing', ('database_path', 'storage_directory', 'worker_lock', 'log_directory')),
        ('youtube', ('client_secrets', 'token_path')),
        ('instagram', ('token_path', 'worker_lock')),
        ('orchestrator', ('instance_lock', 'state_file', 'log_directory')),
        ('ingestion', ('download_directory',)),
    )
    for sec, keys in key_groups:
        section = out.get(sec)
        if isinstance(section, dict):
            for k in keys:
                if section.get(k):
                    section[k] = str(local_path(root_path, section[k]))
    for paths_map in (out.get('paths'), (out.get('pipeline') or {}).get('paths')):
        if isinstance(paths_map, dict):
            for k, val in list(paths_map.items()):
                if val:
                    paths_map[k] = str(local_path(root_path, val))
    return out


def migrate_portable_paths(root, *, apply=False):
    """Safely convert profile-owned absolute paths to portable relative POSIX paths while preserving external storage."""
    root_path = Path(root).resolve()
    configs = configurations(root_path)
    report = {}
    key_groups = (
        ('source_monitor', ('sources_file', 'database_path')),
        ('processing', ('database_path', 'workspace_directory', 'log_directory')),
        ('publishing', ('database_path', 'storage_directory', 'worker_lock', 'log_directory')),
        ('youtube', ('client_secrets', 'token_path')),
        ('instagram', ('token_path', 'worker_lock')),
        ('orchestrator', ('instance_lock', 'state_file', 'log_directory')),
        ('ingestion', ('download_directory',)),
    )
    for name, cpath in configs.items():
        cfg = read_config(cpath)
        changes = 0
        def _portable(val):
            nonlocal changes
            if not isinstance(val, str) or not val.strip():
                return val
            anchor = _split_portable_profile_anchor(val)
            if anchor is not None and val != anchor:
                changes += 1
                return anchor
            try:
                resolved = local_path(root_path, val)
                if resolved.is_relative_to(root_path):
                    rel = resolved.relative_to(root_path).as_posix()
                    if val != rel:
                        changes += 1
                        return rel
            except ValueError:
                pass
            return val
        for sec, keys in key_groups:
            sec_map = cfg.get(sec)
            if isinstance(sec_map, dict):
                for k in keys:
                    if k in sec_map:
                        sec_map[k] = _portable(sec_map[k])
        for pmap in (cfg.get('paths'), (cfg.get('pipeline') or {}).get('paths')):
            if isinstance(pmap, dict):
                for k, v in list(pmap.items()):
                    pmap[k] = _portable(v)
        if apply and changes and cpath.name == 'config.yaml':
            with idle_guard(root_path, resolve_config_paths(root_path, cfg)):
                from pipeline.automation_ui import write_yaml
                write_yaml(cpath, cfg)
        report[name] = changes
    return report


def lock_paths(root, c):
    locks = {local_path(root,c.get('orchestrator',{}).get('instance_lock','database/orchestrator.lock')),
            local_path(root,c.get('publishing',{}).get('worker_lock','database/publishing_worker.lock')),
            Path(root)/'data'/'shared_processing.lock', Path(root)/'data'/'creator_jobs'/'creator.lock'}
    ig = c.get('instagram', {}) if isinstance(c, dict) else {}
    if isinstance(ig, dict) and ig.get('worker_lock'):
        locks.add(local_path(root, ig['worker_lock']))
    return locks


@contextmanager
def idle_guard(root, c):
    # Do not interrupt another profile's processing or an independent publisher.
    with ExitStack() as stack:
        for p in sorted(lock_paths(root,c),key=str):
            lock=ApplicationLock(p)
            if not lock.acquire(): raise ValueError('A worker is active. Stop the affected profile and wait for shared processing / Creator Studio to finish.')
            stack.callback(lock.release)
        yield


def rows(path, table, columns):
    if not path.exists(): return []
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=2)) as con:
        if not con.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?',('table',table)).fetchone(): return []
        existing={r[1] for r in con.execute('PRAGMA table_info('+table+')')}
        if not set(columns)<=existing: raise ValueError('Cannot verify queue schema safely')
        return con.execute('SELECT '+','.join(columns)+' FROM '+table).fetchall()


def recover_abandoned(root,c):
    """Caller must hold idle_guard and have confirmed the local worker stopped."""
    p=c.get('processing',{})
    path=local_path(root,p.get('database_path','database/processing_queue.db'))
    if not any(state=='running' for state, in rows(path,'processing_jobs',['status'])):
        return []
    from pipeline.processing_queue import ProcessingQueue
    from pipeline.processing_scheduler import ProcessingScheduler
    from pipeline.source_registry import SourceRegistry
    timeout=int(p.get('stale_job_timeout_seconds',180))
    if timeout<1: raise ValueError('Invalid stale job timeout')
    # Each lease is checked independently by ProcessingQueue; unknown or fresh leases are retained.
    q=ProcessingQueue(path)
    recovered=q.recover_stale_jobs(stale_after_seconds=timeout,
        retry_delay_seconds=int(p.get('retry_delay_seconds',60)),
        max_retry_delay_seconds=int(p.get('max_retry_delay_seconds',900)),
        confirmed_worker_stopped=True)
    if recovered:
        registry=SourceRegistry(local_path(root,c.get('source_monitor',{}).get('database_path','database/source_registry.db')))
        scheduler=ProcessingScheduler(c,queue=q,registry=registry)
        for item in recovered:
            scheduler.synchronize_job(q.get_job(item['job_id']))
    return recovered


def check_idle(root,c,erase=False):
    name=c.get('publishing',{}).get('channel_id','default')
    for p in (Path(root)/'data'/'creator_jobs'/name).glob('*/state.json'):
        if json.loads(p.read_text(encoding='utf-8')).get('status') in ('pending','running'):
            raise ValueError('Creator Studio job is pending or running; resolve it first.')
    proc=local_path(root,c.get('processing',{}).get('database_path','database/processing_queue.db'))
    pub=local_path(root,c.get('publishing',{}).get('database_path','database/publishing_queue.db'))
    if any(s=='running' for s, in rows(proc,'processing_jobs',['status'])):
        raise ValueError('A processing job is still recorded as running; resolve it before changing this profile.')
    if erase:
        if any(s=='uploading' for s, in rows(pub,'publishing_queue',['status'])):
            raise ValueError('Unresolved or in-flight upload; reconcile before permanent deletion.')
        for state,hold,at,confirmed in rows(pub,'upload_recovery',['state','visibility_hold','publish_at','schedule_confirmed']):
            if state not in ('ready','completed','failed') or hold or (at and not confirmed):
                raise ValueError('Unresolved upload or schedule reservation; reconcile before permanent deletion.')


def path_strings(value):
    if isinstance(value,dict):
        for v in value.values(): yield from path_strings(v)
    elif isinstance(value,list):
        for v in value: yield from path_strings(v)
    elif isinstance(value,str) and ('/' in value or '\\' in value) and '://' not in value:
        yield value


def overlaps(p, q):
    return p.is_relative_to(q) or q.is_relative_to(p)


def safe_tree(root,p):
    """Reject links/reparse points at every existing path component and in subtree."""
    root=Path(root).resolve()
    if not p.is_relative_to(root) or p==root: raise ValueError('Unsafe deletion directory')
    cursor=root
    for part in p.relative_to(root).parts:
        cursor=cursor/part
        if cursor.exists() or cursor.is_symlink():
            if linked(cursor) or not cursor.is_dir(): raise ValueError('Unsafe linked or non-directory profile path')
    if not p.exists(): return
    for base,dirs,files in os.walk(p,followlinks=False):
        for name in dirs+files:
            item=Path(base)/name
            if linked(item): raise ValueError('Linked/reparse-point content found; no automatic deletion')
            if not item.is_file() and not item.is_dir(): raise ValueError('Unsupported file type in profile directory')


def owned_trees(root,name,c,all_configs):
    if name=='default': raise ValueError('The original default profile uses shared project paths. Archive it instead; permanent deletion is not supported yet.')
    if not NAME.fullmatch(name): raise ValueError('Invalid profile name')
    root=Path(root).resolve()
    trees=[root/'data'/'profiles'/name,root/'credentials'/'profiles'/name,
           root/'data'/'creator_jobs'/name,root/'data'/'creator_assets'/name]
    for p in trees: safe_tree(root,p)
    # Every important runtime path must belong to this profile; don't erase custom external paths.
    for group,key in [('source_monitor','database_path'),('source_monitor','sources_file'),('processing','database_path'),('processing','workspace_directory'),('processing','log_directory'),('publishing','database_path'),('publishing','storage_directory'),('publishing','worker_lock'),('publishing','log_directory'),('orchestrator','instance_lock'),('orchestrator','state_file'),('orchestrator','log_directory'),('youtube','token_path'),('youtube','client_secrets'),('ingestion','download_directory')]:
        value=c.get(group,{}).get(key)
        if not value or not any(local_path(root,value).is_relative_to(t) for t in trees):
            raise ValueError('Custom or shared path detected ('+group+'.'+key+'); archive instead.')
    for section in (c.get('paths',{}),c.get('pipeline',{}).get('paths',{})):
        for key in ('raw','audio','transcripts','highlights','clips','subtitles','metadata'):
            value=section.get(key)
            if value and not any(local_path(root,value).is_relative_to(t) for t in trees):
                raise ValueError('Custom media path detected; archive instead.')
    def reject_references(values):
        for value in path_strings(values):
            if any(local_path(root,value).is_relative_to(t) for t in trees):
                raise ValueError('Another profile references this media; archive instead.')
    for other,path in all_configs.items():
        if other==name: continue
        cfg=read_config(path)
        for value in path_strings(cfg):
            p=local_path(root,value)
            if any(overlaps(p,t) for t in trees): raise ValueError('Another profile references this storage; archive instead.')
        proc=local_path(root,cfg.get('processing',{}).get('database_path','database/processing_queue.db'))
        for raw, in rows(proc,'processing_jobs',['result_json']):
            if raw: reject_references(json.loads(raw))
        for spec in (root/'data'/'creator_jobs'/other).glob('*/*.json'):
            if spec.name in ('job.json','state.json'): reject_references(json.loads(spec.read_text(encoding='utf-8')))
        pub=local_path(root,cfg.get('publishing',{}).get('database_path','database/publishing_queue.db'))
        for table,col in [('publishing_queue','video_path'),('upload_recovery','stored_path')]:
            for value, in rows(pub,table,[col]):
                if value and any(local_path(root,value).is_relative_to(t) for t in trees):
                    raise ValueError('Another publishing queue references this media; archive instead.')
    return trees


def archive(path):
    if path.name!=CONFIG_NAMES[0]: raise ValueError('Profile is not active')
    target=path.with_name(CONFIG_NAMES[1]); path.rename(target)
    return target


def restore(path):
    if path.name!=CONFIG_NAMES[1]: raise ValueError('Interrupted deletion cannot be restored')
    # Gate is always paused on restoration. Never silently resume publishing.
    c=read_config(path); c.setdefault('editing_v12',{})['pause_uploads']=True
    from pipeline.automation_ui import write_yaml
    write_yaml(path,c)
    path.rename(path.with_name(CONFIG_NAMES[0]))


def purge(root,name,path,c,trees):
    """Caller holds idle_guard. Never force deletion of files held open by another process."""
    try:
        _purge(root,name,path,c,trees)
    except PermissionError as exc:
        if path.with_name(CONFIG_NAMES[2]).is_file():
            raise PermissionError(
                'Deletion interrupted: file busy or access denied. Close applications using this profile’s files, '
                'then retry permanent deletion. The profile cannot be restored after partial deletion.'
            ) from exc
        raise


def _purge(root,name,path,c,trees):
    """Keep config until all media is gone; interrupted purge is retryable."""
    if path.name==CONFIG_NAMES[1]:
        check_idle(root,c,erase=True)
        target=path.with_name(CONFIG_NAMES[2]); path.rename(target); path=target
    elif path.name!=CONFIG_NAMES[2]: raise ValueError('Archive before permanent deletion')
    locks=lock_paths(root,c)
    # Windows cannot unlink open lock files. Leave their empty directories until release.
    for tree in trees:
        safe_tree(root,tree)
        if not tree.exists(): continue
        for base,dirs,files in os.walk(tree,topdown=False,followlinks=False):
            for filename in files:
                item=Path(base)/filename
                if item==path or item in locks: continue
                if linked(item): raise ValueError('Unsafe file encountered; deletion stopped')
                if filename in ('token.json', 'playlist_token.json'):
                    from pipeline.token_store import acquire_token_lock
                    from pipeline.youtube_schedule_status import clear_scan_cache
                    with acquire_token_lock(item):
                        item.unlink()
                    lock_stub = Path(str(item) + '.lock')
                    if lock_stub.is_file() and not linked(lock_stub):
                        lock_stub.unlink(missing_ok=True)
                    clear_scan_cache(c.get('youtube', {}).get('expected_channel_id'))
                    continue
                if filename in ('token.json.lock', 'playlist_token.json.lock'):
                    item.unlink()
                    continue
                item.unlink()
            for d in dirs:
                item=Path(base)/d
                if not any(l.is_relative_to(item) for l in locks): item.rmdir()
    receipt=Path(root)/'data'/'channel_identity'/(name+'.json')
    if receipt.is_symlink() or (receipt.exists() and linked(receipt)): raise ValueError('Unsafe identity receipt')
    receipt.unlink(missing_ok=True)
    path.unlink()


def remove_empty_trees(trees,locks):
    # Only remove known lock stubs and empty directories, never recursively erase more files.
    for tree in trees:
        for p in locks:
            if p.is_relative_to(tree) and p.is_file() and not linked(p):
                try: p.unlink(missing_ok=True)
                except OSError: pass
        if tree.is_dir():
            for base,dirs,files in os.walk(tree,topdown=False):
                try: Path(base).rmdir()
                except OSError: pass
