"""Read-only channel-wide schedule snapshot, independent of the local upload queue."""
import copy
import threading
from pipeline.oauth_errors import describe
import time
from datetime import datetime, timezone
from pathlib import Path
from pipeline.channel_connection import token_binding
from pipeline.lifecycle import utc, schedule_zone

REFRESH_SECONDS = 600
MIN_REFRESH_SECONDS = 30
MAX_PAGES = 20  # At most 41 list calls per scan, including the channel request.


def scan(api, channel_id, now=None, max_pages=MAX_PAGES):
    now = now or datetime.now(timezone.utc)
    channels = api.channels().list(part='contentDetails', mine=True, maxResults=50).execute()
    matches = [c for c in channels.get('items', []) if c.get('id') == channel_id]
    if len(matches) != 1:
        raise ValueError('Saved account does not match configured channel')
    playlist = matches[0]['contentDetails']['relatedPlaylists']['uploads']
    seen, scheduled, page_tokens = set(), {}, set()
    attention = {}
    page_token = None
    complete = True
    for _ in range(max_pages):
        args = dict(part='contentDetails', playlistId=playlist, maxResults=50)
        if page_token:
            args['pageToken'] = page_token
        page = api.playlistItems().list(**args).execute()
        ids = []
        for entry in page.get('items', []):
            vid = entry.get('contentDetails', {}).get('videoId')
            if not vid:
                complete = False
            elif vid not in seen:
                seen.add(vid)
                ids.append(vid)
        if ids:
            response = api.videos().list(part='snippet,status', id=','.join(ids), maxResults=50).execute()
            returned = set()
            for item in response.get('items', []):
                vid = item.get('id')
                if vid not in ids or item.get('snippet', {}).get('channelId') != channel_id:
                    complete = False
                    continue
                returned.add(vid)
                status = item.get('status', {})
                if status.get('uploadStatus') in ('uploaded','failed','rejected'):
                    attention[vid] = dict(id=vid,title=str(item['snippet'].get('title') or 'Untitled')[:160],status={'uploaded':'Processing pending on YouTube','failed':'YouTube processing failed','rejected':'YouTube rejected upload'}[status['uploadStatus']])
                if status.get('privacyStatus') != 'private' or not status.get('publishAt'):
                    continue
                try:
                    at = utc(status['publishAt'])
                except (ValueError, TypeError, AttributeError):
                    complete = False
                    continue
                if at > now and status.get('uploadStatus') in ('uploaded', 'processed'):
                    scheduled[vid] = dict(id=vid, at=at.isoformat(), title=str(item['snippet'].get('title') or 'Untitled')[:160], processing=status['uploadStatus']=='uploaded')
                elif at > now and status.get('uploadStatus') not in ('failed','rejected','deleted'):
                    complete = False
            if returned != set(ids):
                complete = False
        page_token = page.get('nextPageToken')
        if not page_token:
            break
        if page_token in page_tokens:
            complete = False
            break
        page_tokens.add(page_token)
    if page_token:
        complete = False
    return dict(rows=sorted(scheduled.values(), key=lambda row: row['at']), attention=list(attention.values()), complete=complete, scanned=len(seen), checked_at=datetime.now(timezone.utc).isoformat())


def remote_scan(root, yt):
    from pipeline.youtube_auth import YouTubeAuth
    class ReadOnlyAuth(YouTubeAuth):
        def save_credentials(self, credentials):
            pass  # Do not compete with the publishing worker's token writes.
    auth = ReadOnlyAuth(root/Path(yt.get('client_secrets','credentials/client_secrets.json')), root/Path(yt.get('token_path','credentials/token.json')))
    api = auth.authenticate(interactive=False)
    try:
        http = getattr(getattr(api, '_http', None), 'http', None)
        if http is not None and hasattr(http, 'timeout'):
            http.timeout = 20
        return scan(api, yt['expected_channel_id'])
    finally:
        if hasattr(api, 'close'):
            api.close()


class ScheduleSnapshot:
    def __init__(self):
        self.lock = threading.Lock()
        self.key = None
        self.result = None
        self.error = None
        self.busy = False
        self.last_attempt = float('-inf')

    def poll(self, app, force=False):
        """Start at most one scan; return immediately, never block dashboard on API."""
        from pipeline.privacy_consent import allowed, REQUIRED_MESSAGE
        with app.control_lock:
            if not allowed(app.config):
                with self.lock:
                    self.key = self.result = self.error = None
                    self.last_attempt = float('-inf')
                return dict(state='unavailable', count=None, message=REQUIRED_MESSAGE)
            zone = schedule_zone(app.config)
            yt = copy.deepcopy(app.config.get('youtube', {}))
            key = (yt.get('expected_channel_id'), yt.get('token_path','credentials/token.json'), token_binding(app, yt))
        with self.lock:
            if self.key != key:
                self.key = key
                self.result = self.error = None
                self.last_attempt = float('-inf')
            tick = time.monotonic()
            if not key[0] or not key[2]:
                return dict(state='unavailable', count=None, message='Connect the saved YouTube account first.')
            if not self.busy and tick-self.last_attempt >= (MIN_REFRESH_SECONDS if force else REFRESH_SECONDS):
                self.busy = True
                self.last_attempt = tick
                def work():
                    result = error = None
                    try:
                        result = remote_scan(app.root, yt)
                    except Exception as exc:
                        state, error = describe(exc)
                        if state in ('reconnect_required','mismatch','no_channel'):
                            with self.lock:
                                if self.key == key: self.result = None
                    with app.control_lock:
                        current = app.config.get('youtube', {})
                        current_key = (current.get('expected_channel_id'), current.get('token_path','credentials/token.json'), token_binding(app, current))
                    with self.lock:
                        if self.key == key == current_key:
                            if result is not None:
                                self.result = result
                            self.error = error
                        self.busy = False
                threading.Thread(target=work, daemon=True, name='yt-schedule-'+app.channel).start()
            if self.result is None:
                return dict(state='checking' if self.busy else 'unavailable', count=None, message='Checking YouTube…' if self.busy else self.error or 'No snapshot yet.')
            now = datetime.now(timezone.utc)
            from pipeline.api_data_retention import current
            if not current(self.result.get('checked_at'),now):
                self.result = None
                return dict(state='checking' if self.busy else 'unavailable', count=None, message='Expired cached schedule; refresh required.')
            rows = [r for r in self.result['rows'] if utc(r['at']) > now]
            stale = bool(self.error or (now-utc(self.result['checked_at'])).total_seconds()>REFRESH_SECONDS*2)
            attention=self.result.get('attention',[])
            future_ids={r['id'] for r in rows}
            return dict(remote_attention=attention[:10],processing_other=sum(r['status']=='Processing pending on YouTube' and r['id'] not in future_ids for r in attention),remote_failed=sum(r['status']!='Processing pending on YouTube' for r in attention),state='stale' if stale else 'partial' if not self.result['complete'] else 'verified', count=len(rows), complete=self.result['complete'], checked_at=self.result['checked_at'], refreshing=self.busy, processing=sum(r['processing'] for r in rows), scanned=self.result['scanned'], next_at=utc(rows[0]['at']).astimezone(zone).strftime('%d %b %H:%M %Z') if rows else None, message=self.error or ('Scan incomplete; total may be higher.' if not self.result['complete'] else 'Future schedules reported by YouTube.'), rows=[dict(title=r['title'], at=utc(r['at']).astimezone(zone).strftime('%d %b %H:%M %Z'), processing=r['processing']) for r in rows[:10]])
