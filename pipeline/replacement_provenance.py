"""Link legacy locally regenerated clips to their exact original verified report.
Never use filename resemblance or title alone; keep source/duplicate/quality gates.
"""
import json
import re
from pathlib import Path
from pipeline.publishing_queue import PublishingQueue
from pipeline.intelligent_editing import digest


def resolve_replacement(config, clip, job, report):
    if job.get('status')!='completed' or not job.get('metadata_verified') or report.get('source_url')!=clip.get('source_url'): return None
    workspace=Path(config.get('processing',{}).get('workspace_directory','data/processing')).resolve()
    path=Path(clip['video_path']).resolve()
    try:
        relative=path.relative_to(workspace/'regenerated')
        if len(relative.parts)!=3 or relative.parts[1]!='clips': return None
        match=re.fullmatch(r'q(\d+)-[a-f0-9]{10}',relative.parts[0])
        if not match: return None
        folder=workspace/'regenerated'/relative.parts[0]
        marker=folder/'replacement.json'
        if marker.resolve().parent!=folder or marker.stat().st_size>16384: return None
        data=json.loads(marker.read_text(encoding='utf-8'))
        if (data.get('status')!='regenerated_pending_review' or data.get('old_queue_id')!=int(match[1]) or data.get('new_queue_id')!=clip['id'] or Path(data['path']).resolve()!=path): return None
        pub=config['publishing']; queue=PublishingQueue(pub['database_path']); old=queue.get_clip(int(match[1]))
        if not old or old['id']==clip['id'] or old['channel_id']!=clip['channel_id'] or old['source_url']!=clip['source_url'] or old.get('youtube_video_id') or old.get('attempts'): return None
        old_path=Path(old['video_path']).resolve()
        if not old_path.is_relative_to(workspace) or not old_path.is_file() or digest(old_path)!=old['video_hash']: return None
        item=next((r for r in report.get('clips',[]) if Path(r['video']).resolve()==old_path),None)
        if not item: return None
        # New and old files are hash checked; duration must match the original segment.
        if digest(path)!=clip['video_hash'] or abs(float(clip['duration'])-(float(item['end'])-float(item['start'])))>10: return None
        return item
    except (OSError,ValueError,KeyError,TypeError,AttributeError): return None
