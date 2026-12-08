"""Local profile lifecycle. No social-media API mutations. Archive before erase."""
import os
import json
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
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


def local_path(root, value):
    return (Path(root)/Path(value)).resolve()


def lock_paths(root, c):
    return {local_path(root,c.get('orchestrator',{}).get('instance_lock','database/orchestrator.lock')),
            local_path(root,c.get('publishing',{}).get('worker_lock','database/publishing_worker.lock')),
            Path(root)/'data'/'shared_processing.lock', Path(root)/'data'/'creator_jobs'/'creator.lock'}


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
    from datetime import datetime, timezone, timedelta
    timeout=int(p.get('stale_job_timeout_seconds',180))
    if timeout<1: raise ValueError('Invalid stale job timeout')
    # Do not interpret malformed or timezone-naive heartbeat data as abandoned.
    cutoff=datetime.now(timezone.utc)-timedelta(seconds=timeout)
    for state,heartbeat,start,updated in rows(path,'processing_jobs',['status','heartbeat_at','started_at','updated_at']):
        if state!='running': continue
        try:
            stamp=datetime.fromisoformat(heartbeat or start or updated)
            if stamp.tzinfo is None or stamp>cutoff: return []
        except (ValueError,TypeError): return []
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
