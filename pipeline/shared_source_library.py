"""Opportunistic same-workspace reuse of verified completed processing artifacts.

No central media copy, no cross-user cache, no credential sharing. Caller is the
managed executor, under its parent's shared processing lock, AFTER verification
of current source and job authorization. All other profiles are read-only donors.
"""
import json
import math
import os
import re
import sqlite3
import subprocess
import yaml
from contextlib import closing
from pathlib import Path

from pipeline import lifecycle
from pipeline.channel_lifecycle import configurations, read_config
from pipeline.intelligent_editing import digest
from pipeline.processing_checkpoint import atomic, record_transcript
from pipeline.source_config import SourceConfigManager
from pipeline.storage_planning import downstream_bytes, headroom


def ordinary(path):
    """Reject junctions/symlinks including ancestors, not just final file."""
    p = Path(path).absolute()
    try:
        return p.resolve() == p and all(not lifecycle.is_junction(x) and not x.is_symlink()
                                        for x in (p, *p.parents) if x.exists() or x.is_symlink())
    except (OSError, RuntimeError):
        return False


def local(root, value):
    p = (root / value).absolute()
    if not p.is_relative_to(root) or not ordinary(p):
        raise ValueError('Unsafe shared library path')
    return p


def source_matches(source, metadata):
    return (source.enabled is True and source.reuse_authorized is True
            and source.platform == 'youtube' and source.channel_id == metadata.channel_id)


def donors(config_path, workspace, metadata, *, root=None):
    """Find completed matching attempts from other active authorized profiles.
    Only registered local profiles are eligible; configuration/DB errors are misses.
    """
    root = Path(root or Path(__file__).resolve().parents[1]).resolve()
    workspace = Path(workspace).absolute()
    try:
        paths = configurations(root)
        current = Path(config_path).absolute()
        if current not in paths.values() or current.name != 'config.yaml': return []
        cfg = read_config(current)
        if cfg.get('processing', {}).get('shared_source_reuse', True) is not True: return []
        own = local(root, cfg['processing']['workspace_directory'])
        if not workspace.is_relative_to(own) or not ordinary(workspace): return []
        if not any(source_matches(s, metadata) for s in SourceConfigManager(local(root, cfg['source_monitor']['sources_file'])).load()): return []
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, yaml.YAMLError):
        return []
    result = []
    for name, path in paths.items():
        if path == current or path.name != 'config.yaml': continue
        try:
            c = read_config(path)
            p = c['processing']
            if p.get('shared_source_reuse', True) is not True: continue
            work = local(root, p['workspace_directory'])
            if work.is_relative_to(own) or own.is_relative_to(work): continue
            ids = {s.id for s in SourceConfigManager(local(root, c['source_monitor']['sources_file'])).load() if source_matches(s, metadata)}
            if not ids: continue
            db = local(root, p['database_path'])
            if not db.is_file(): continue
            with closing(sqlite3.connect(db.as_uri()+'?mode=ro', uri=True, timeout=2)) as con:
                rows = con.execute("SELECT id,source_id,result_json FROM processing_jobs WHERE platform='youtube' AND video_id=? AND status='completed' AND metadata_verified=1 AND reuse_authorized=1", (metadata.video_id,)).fetchall()
            for jid, sid, raw in rows:
                if sid not in ids: continue
                item = json.loads(raw or '{}'); info = item.get('source_metadata') or {}
                if item.get('success') is not True or item.get('metadata_verified') is not True: continue
                if info.get('video_id') != metadata.video_id or info.get('channel_id') != metadata.channel_id: continue
                duration = float(info['duration_seconds'])
                if not math.isfinite(duration) or abs(duration - metadata.duration_seconds)>2: continue
                attempt = local(root, item['workspace'])
                if attempt.parent != work / f'job_{jid}' or not re.fullmatch(r'attempt_[A-Za-z0-9_-]+', attempt.name): continue
                if not attempt.is_dir(): continue
                result.append(attempt)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, sqlite3.Error, yaml.YAMLError):
            continue
    return result


def checkpoint(attempt, metadata):
    side = attempt/'source_checkpoint.json'
    if not lifecycle.scoped_file(side, attempt): raise ValueError('Missing source checkpoint')
    e = json.loads(side.read_text(encoding='utf-8'))
    duration = float(e['duration'])
    if (e['version'] != 1 or e['video_id'] != metadata.video_id or e['channel_id'] != metadata.channel_id
            or not math.isfinite(duration) or abs(duration-metadata.duration_seconds)>2
            or not re.fullmatch(r'[0-9a-f]{64}', e['sha256'])):
        raise ValueError('Source checkpoint mismatch')
    return e


def acceptable_media(path, metadata, preferred):
    r = subprocess.run(['ffprobe','-v','error','-show_entries','format=duration:stream=codec_type,height','-of','json',str(path)],
                       capture_output=True, check=True, timeout=30)
    info = json.loads(r.stdout)
    duration = float(info['format']['duration'])
    if not math.isfinite(duration) or abs(duration-metadata.duration_seconds)>max(3,min(10,metadata.duration_seconds*.001)): return False
    video = [s for s in info['streams'] if s['codec_type']=='video']
    return (bool(video) and min(480,preferred)<=int(video[0]['height'])<=preferred
            and any(s['codec_type']=='audio' for s in info['streams']))


def restore_shared_source(workspace, metadata, config, max_clips, attempts):
    """Hardlink only; never copy a multi-GB input or keep an extra cache root."""
    workspace = Path(workspace).absolute()
    if not ordinary(workspace): return None,None,None
    for attempt in attempts:
        try:
            if not ordinary(attempt): continue
            e = checkpoint(attempt, metadata)
            src = attempt/e['relative']
            if not src.is_relative_to(attempt/'raw') or not lifecycle.scoped_file(src,attempt): continue
            if src.suffix.lower() not in ('.mp4','.mkv','.webm','.mov'): continue
            if not acceptable_media(src,metadata,int(config.get('ingestion',{}).get('preferred_resolution',1080))): continue
            p = lifecycle.settings(config)
            if p['protect']:
                local = lifecycle.storage_stats(config)
                need = downstream_bytes(metadata.duration_seconds,max_clips)
                # The shared physical total does not grow, but this profile's
                # independent accounting now includes the linked file.
                if local['media_bytes']+src.stat().st_size+need>p['max_media_gb']*lifecycle.GIB or headroom(config)<need: continue
            if digest(src)!=e['sha256']: continue
            raw = workspace/'raw'; raw.mkdir(parents=True,exist_ok=True)
            if not ordinary(raw): continue
            dst = raw/src.name
            if dst.exists() or dst.is_symlink() or (workspace/'source_checkpoint.json').exists(): continue
            os.link(src,dst)
            try:
                e = dict(e,relative=str(dst.relative_to(workspace)))
                atomic(workspace/'source_checkpoint.json',e)
            except Exception:
                dst.unlink(missing_ok=True)
                raise
            print('[SHARED SOURCE] Reused verified recording from another authorized profile',flush=True)
            return dst,attempt,e
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            continue
    return None,None,None


def restore_shared_transcript(workspace, metadata, source, settings, video_name, attempts):
    """Exact source hash + transcription settings, even after donor raw cleanup."""
    workspace = Path(workspace).absolute()
    if not ordinary(workspace): return False
    for attempt in attempts:
        try:
            if not ordinary(attempt) or checkpoint(attempt,metadata)['sha256']!=source['sha256']: continue
            side=attempt/'transcript_checkpoint.json'
            if not lifecycle.scoped_file(side,attempt): continue
            e=json.loads(side.read_text(encoding='utf-8'))
            if e['version']!=1 or e['source_hash']!=source['sha256'] or e['settings']!=settings: continue
            src=attempt/e['relative']
            if not src.is_relative_to(attempt/'transcripts') or not lifecycle.scoped_file(src,attempt) or src.suffix!='.json': continue
            if digest(src)!=e['sha256']: continue
            transcript=json.loads(src.read_text(encoding='utf-8')); duration=float(transcript['duration'])
            if not isinstance(transcript.get('segments'),list) or not math.isfinite(duration) or abs(duration-float(source['duration']))>5: continue
            directory=workspace/'transcripts'; directory.mkdir(parents=True,exist_ok=True)
            if not ordinary(directory): continue
            dst=directory/(video_name+'.json')
            if dst.parent!=directory or dst.exists() or dst.is_symlink(): continue
            try:
                atomic(dst,transcript); record_transcript(workspace,dst,settings)
            except Exception:
                dst.unlink(missing_ok=True)
                raise
            print('[SHARED SOURCE] Reused matching verified transcript from another authorized profile',flush=True)
            return True
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return False
