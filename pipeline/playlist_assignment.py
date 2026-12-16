"""Optional playlist assignment with an independent, explicitly authorized write token."""
import re
from datetime import datetime, timezone
from pathlib import Path


def release_scope_allowed(config):
    from pipeline.local_source_policy import local_only
    return not local_only(config)


def auth(config):
    if not release_scope_allowed(config):
        raise ValueError('Playlist write permission is disabled for local-file profiles in the two-scope release candidate.')
    from pipeline.privacy_consent import require
    require(config)
    from pipeline.youtube_auth import YouTubeAuth
    yt=config['youtube']; token=Path(yt.get('token_path','credentials/token.json')).with_name('playlist_token.json')
    obj=YouTubeAuth(yt['client_secrets'],token)
    obj.SCOPES=['https://www.googleapis.com/auth/youtube.force-ssl']
    return obj


def verified_api(config,interactive=False):
    from pipeline.youtube_auth import YouTubeAuth
    api=auth(config).authenticate(interactive=interactive)
    if YouTubeAuth.get_channel_info(api)['channel_id']!=config['youtube']['expected_channel_id']: raise ValueError('Playlist token has wrong channel')
    return api


def assign(api,channel,playlist,video):
    if not re.fullmatch(r'[A-Za-z0-9_-]{10,100}',playlist): raise ValueError('Invalid playlist ID')
    info=api.playlists().list(part='snippet',id=playlist).execute().get('items',[])
    if len(info)!=1 or info[0]['snippet']['channelId']!=channel: raise ValueError('Playlist is not owned by the configured channel')
    vids=api.videos().list(part='snippet',id=video).execute().get('items',[])
    if len(vids)!=1 or vids[0]['snippet']['channelId']!=channel: raise ValueError('Video is not owned by the configured channel')
    existing=api.playlistItems().list(part='id',playlistId=playlist,videoId=video,maxResults=1).execute().get('items',[])
    if existing: return 'already_present'
    api.playlistItems().insert(part='snippet',body={'snippet':{'playlistId':playlist,'resourceId':{'kind':'youtube#video','videoId':video}}}).execute()
    return 'added'


def enqueue(config,queue,clip,video_id):
    if not release_scope_allowed(config): return
    opts=config.get('editing_v12',{}); playlists=opts.get('playlists',{})
    playlist=playlists.get(clip.get('category')) or playlists.get('default')
    if not playlist or opts.get('playlist_enabled') is not True: return
    with queue.connect() as c:
        c.execute('CREATE TABLE IF NOT EXISTS playlist_assignments (queue_id INTEGER PRIMARY KEY,video_id TEXT,playlist_id TEXT,state TEXT,attempts INTEGER DEFAULT 0,last_error TEXT)')
        c.execute('INSERT OR IGNORE INTO playlist_assignments(queue_id,video_id,playlist_id,state) VALUES(?,?,?,?)',(clip['id'],video_id,playlist,'pending'))


def retry(config,queue,logger):
    if not release_scope_allowed(config): return
    opts=config.get('editing_v12',{})
    if opts.get('playlist_enabled') is not True: return
    with queue.connect() as c:
        c.execute('CREATE TABLE IF NOT EXISTS playlist_assignments (queue_id INTEGER PRIMARY KEY,video_id TEXT,playlist_id TEXT,state TEXT,attempts INTEGER DEFAULT 0,last_error TEXT)')
        rows=c.execute("SELECT * FROM playlist_assignments WHERE state='pending' AND attempts<5 ORDER BY queue_id LIMIT 3").fetchall()
    if not rows: return
    try: api=verified_api(config)
    except Exception: logger.warning('Optional playlist OAuth unavailable; uploads unaffected'); return
    try:
        for row in rows:
            clip=queue.get_clip(row['queue_id'])
            if not clip or clip['channel_id']!=config['publishing'].get('channel_id','default') or clip.get('youtube_video_id')!=row['video_id']: continue
            try: status=assign(api,config['youtube']['expected_channel_id'],row['playlist_id'],row['video_id']); error=None
            except Exception as exc: status='pending'; error=type(exc).__name__
            with queue.connect() as c:
                c.execute('UPDATE playlist_assignments SET state=?,attempts=attempts+1,last_error=? WHERE queue_id=?',(status,error,row['queue_id']))
            logger.info('Playlist queue %s: %s',row['queue_id'],status)
    finally:
        if hasattr(api,'close'): api.close()
