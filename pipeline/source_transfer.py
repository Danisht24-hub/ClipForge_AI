"""Local, stopped-profile source transfers; never migrate destination-specific authorization/history."""
import copy
import hashlib
from pathlib import Path
import yaml
from pipeline import channel_lifecycle as cl
from pipeline.channel_profiles import CHANNEL
from pipeline.source_config import SourceConfig
from pipeline.automation_ui import SID, write_yaml


def source_file(root, config):
    root = Path(root).resolve()
    raw = root / Path(config.get('source_monitor', {}).get('sources_file', 'sources.yaml'))
    # Reject links and custom external paths rather than writing through them.
    p = raw.resolve()
    if not p.is_relative_to(root) or raw.absolute() != p:
        raise ValueError('Source file must be an ordinary file inside the project')
    for parent in (p, *p.parents):
        if parent == root:
            break
        if parent.exists() or parent.is_symlink():
            if cl.linked(parent):
                raise ValueError('Linked source path is not supported')
    if not p.is_file():
        raise ValueError('Source configuration missing')
    return p


def load(root, config):
    p = source_file(root, config)
    before = p.read_bytes()
    sources = yaml.safe_load(before.decode('utf-8-sig'))
    if not isinstance(sources, dict) or sources.get('version') != 1 or not isinstance(sources.get('sources'), list):
        raise ValueError('Invalid source configuration')
    seen = set()
    for item in sources['sources']:
        if not isinstance(item, dict):
            raise ValueError('Invalid source entry')
        s = SourceConfig(**item).validate()
        if s.id in seen:
            raise ValueError('Duplicate source ID')
        seen.add(s.id)
    return p, sources, before


def digest(data):
    return hashlib.sha256(data).hexdigest()


def identity(item):
    cid = item.get('channel_id')
    url = item.get('channel_url')
    if not isinstance(cid, str) or not CHANNEL.fullmatch(cid):
        raise ValueError('Transfers require a canonical YouTube UC source ID; edit the source first')
    # Accept the canonical identity, not arbitrary URL aliases. A conflicting URL
    # must not become an independently monitored source under a different identity.
    if url and url.rstrip('/') not in ('https://www.youtube.com/channel/'+cid, 'https://youtube.com/channel/'+cid):
        raise ValueError('Source URL does not match its canonical channel ID; edit the source first')
    return cid


def transfer(root, origin, destination, selection, mode, snapshot):
    """Caller holds all relevant locks. Copy first, then disable origin for move.

    New entries are always disabled and unauthorized. If interrupted between
    writes, no active extra monitoring is created. Retry an identical staged
    copy by selecting Move again with a fresh source snapshot.
    """
    from pipeline.local_source_policy import require_remote
    require_remote(destination)
    if mode not in ('copy','move'):
        raise ValueError('Choose Copy or Move')
    a, src, before = load(root, origin)
    b, dst, dest_before = load(root, destination)
    if a == b or a.samefile(b):
        raise ValueError('Source files are shared; transfer refused')
    if digest(before) != snapshot:
        raise ValueError('Source list changed; refresh the dashboard before transferring')
    selected = [x for x in src['sources'] if selection == '*' or x['id'] == selection]
    if not selected:
        raise ValueError('No matching sources selected')
    ids = {x['id'] for x in selected}
    if mode == 'move':
        proc = cl.local_path(root, origin['processing']['database_path'])
        if any(sid in ids and state in ('pending','retry_wait','running')
               for sid,state in cl.rows(proc,'processing_jobs',['source_id','status'])):
            raise ValueError('Selected sources have unfinished processing jobs; finish or resolve them before moving')
    historical = cl.local_path(root,destination['source_monitor']['database_path'])
    old_ids = {sid for sid, in cl.rows(historical,'monitored_sources',['source_id'])}
    proc = cl.local_path(root,destination['processing']['database_path'])
    old_ids.update(sid for sid, in cl.rows(proc,'processing_jobs',['source_id']))
    # Never reuse an ID with existing history, or overwrite an existing source.
    existing = {x['id']:x for x in dst['sources']}
    by_channel = {identity(x):x for x in dst['sources']}
    additions = []
    already = 0
    for item in selected:
        if not SID.fullmatch(item['id']):
            raise ValueError('Invalid local source ID; edit it first')
        cid = identity(item)
        new = copy.deepcopy(item)
        new.update(enabled=False,reuse_authorized=False,channel_id=cid,channel_url='https://www.youtube.com/channel/'+cid)
        SourceConfig(**new).validate()
        prior = by_channel.get(cid)
        if prior is not None:
            # For copy, duplicate destination identity is harmless; for move,
            # require the identical staged entry to avoid silently changing policy.
            if mode=='copy' or prior==new:
                already += 1
                continue
            raise ValueError('Destination already has this source with different settings; no changes made')
        if new['id'] in existing or new['id'] in old_ids:
            raise ValueError('Destination source ID is already used or has historical records; no changes made')
        additions.append(new)
        existing[new['id']]=new
        by_channel[cid]=new
    if a.read_bytes()!=before or b.read_bytes()!=dest_before:
        raise ValueError('Source configuration changed during transfer; refresh and retry')
    if additions:
        dst['sources'].extend(additions)
        write_yaml(b,dst)
    disabled = 0
    if mode=='move':
        for item in selected:
            if item.get('enabled') or item.get('reuse_authorized'):
                item.update(enabled=False,reuse_authorized=False)
                disabled+=1
        if disabled:
            try:
                write_yaml(a,src)
            except OSError as exc:
                raise OSError('Destination copies are safely disabled; origin was not changed. Refresh and retry Move.') from exc
    return dict(added=len(additions),existing=already,disabled=disabled)
