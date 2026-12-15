"""Profile-specific settings and cached disk usage for the master overview."""
import time
from pathlib import Path
from pipeline.lifecycle import MEDIA,GIB,roots,walk_files,settings,scheduled_upload_limits,shared_storage_stats,media_usage as count_media


def media_usage(app):
    # Lifecycle admission counts shared Creator Studio roots; the card must not
    # attribute the other profile's Creator Studio media to this channel.
    base=app.root/'data'
    shared={ (base/'creator_jobs').resolve(), (base/'creator_assets').resolve() }
    dirs=set(roots(app.config))-shared
    # roots() resolves relative paths against the application working directory.
    dirs-={Path('data/creator_jobs').resolve(),Path('data/creator_assets').resolve()}
    dirs.update((base/folder/app.channel).resolve() for folder in ('creator_jobs','creator_assets'))
    return round(count_media(dirs)['media_bytes']/GIB,3)


def details(app):
    c=app.config; p=c.get('automation_policy',{}); opts=c.get('editing_v12',{}); lifecycle=c.get('lifecycle',{})
    cached=getattr(app,'_master_storage_cache',None); now=time.monotonic()
    if not cached or cached[0]!=app.original or now-cached[1]>=30:
        try: media=media_usage(app)
        except (OSError,ValueError,TypeError): media=None
        try: shared=shared_storage_stats(c)['media_gb']
        except Exception: shared=None
        cached=(app.original,now,media,shared);app._master_storage_cache=cached
    try:
        lc=settings(c); rates=scheduled_upload_limits(c)
    except (ValueError,TypeError): lc={};rates=(None,None)
    try:
        from pipeline.automation_ui import current_sources
        _,data=current_sources(app); sources=data['sources']; enabled=sum(bool(s.get('enabled') and s.get('reuse_authorized')) for s in sources); source_count=len(sources)
    except (OSError,ValueError,TypeError,KeyError): enabled=source_count=None
    return dict(mode=p.get('mode','review'),source_count=source_count,authorized_sources=enabled,
        monitoring=app.source.get('enabled') is True,processing=app.proc.get('enabled') is True and app.proc.get('auto_process') is True,
        automation_enabled=app.orch.get('enabled') is True,auto_upload=app.pub.get('auto_upload') is True,
        min_clip=p.get('min_duration',30),max_clip=p.get('max_duration',60),language=p.get('language','en'),
        schedule=lc.get('schedule',False),publish_times=lc.get('publish_times',[]),publish_timezone=c.get('lifecycle',{}).get('publish_timezone','Asia/Kolkata'),backlog_days=lc.get('backlog_days'),
        scheduled_upload_limit=rates[0],scheduled_upload_interval_minutes=rates[1],
        media_gib=cached[2],shared_media_used_gib=cached[3],media_budget_gib=lc.get('max_media_gb'),min_free_gib=lc.get('min_free_gb'),
        shared_media_budget_gib=opts.get('shared_media_gb',30),cleanup=lc.get('cleanup',False),protect=lc.get('protect',False),
        music='Automatic rotation' if opts.get('default_music')=='__auto__' else ('Selected track' if opts.get('default_music') else 'Off'),music_gain=opts.get('default_music_volume',.06))
