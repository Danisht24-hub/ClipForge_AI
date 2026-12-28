"""Read-only channel-wide schedule snapshot with bounded quota caching and synchronized OAuth."""
import copy
import threading
from pipeline.oauth_errors import describe
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from pipeline.channel_connection import token_binding
from pipeline.lifecycle import utc, schedule_zone

REFRESH_SECONDS = 1800
IDLE_REFRESH_SECONDS = 3600
MIN_REFRESH_SECONDS = 120
MAX_PAGES = 5  # Bounded at <= 11 calls cold, <= 10 warm per scan; incomplete scans always set complete=False.
OWNERSHIP_CACHE_SECONDS = 21600

_CACHE_LOCK = threading.Lock()
_UPLOADS_PLAYLIST_CACHE = {}   # (channel_id, binding) -> (uploads_playlist_id, monotonic_expires)
_SHARED_RESULT_CACHE = {}     # (channel_id, binding) -> (result_copy, monotonic_timestamp)
_INFLIGHT_EVENTS = {}         # (channel_id, binding) -> threading.Event
_INFLIGHT_RESULTS = {}        # (channel_id, binding) -> (result, exception)


def clear_scan_cache(channel_id=None):
    with _CACHE_LOCK:
        if channel_id is None:
            _UPLOADS_PLAYLIST_CACHE.clear()
            _SHARED_RESULT_CACHE.clear()
        else:
            for d in (_UPLOADS_PLAYLIST_CACHE, _SHARED_RESULT_CACHE):
                for k in [key for key in d if key[0] == channel_id]:
                    d.pop(k, None)


def scan(api, channel_id, now=None, max_pages=MAX_PAGES, uploads_playlist_id=None):
    now = now or datetime.now(timezone.utc)
    if uploads_playlist_id:
        playlist = uploads_playlist_id
    else:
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
    return dict(rows=sorted(scheduled.values(), key=lambda row: row['at']), attention=list(attention.values()), complete=complete, uploads_playlist_id=playlist, scanned=len(seen), checked_at=datetime.now(timezone.utc).isoformat())


def _token_binding_for_yt(root, yt):
    try:
        from types import SimpleNamespace
        return token_binding(SimpleNamespace(root=Path(root), config={'youtube': yt}), yt)
    except Exception:
        return None


def remote_scan(root, yt, *, before_save=None):
    from pipeline.youtube_auth import YouTubeAuth
    root = Path(root)
    channel_id = yt['expected_channel_id']
    binding = _token_binding_for_yt(root, yt)
    cache_key = (channel_id, binding) if channel_id and binding else None

    if cache_key is not None:
        with _CACHE_LOCK:
            cached = _SHARED_RESULT_CACHE.get(cache_key)
            if cached is not None and (time.monotonic() - cached[1]) < MIN_REFRESH_SECONDS:
                return copy.deepcopy(cached[0])
            event = _INFLIGHT_EVENTS.get(cache_key)
            if event is None:
                event = threading.Event()
                _INFLIGHT_EVENTS[cache_key] = event
                owner = True
            else:
                owner = False
        if not owner:
            event.wait(timeout=30)
            with _CACHE_LOCK:
                res, exc = _INFLIGHT_RESULTS.get(cache_key, (None, None))
            if exc is not None:
                raise exc
            if res is not None:
                return copy.deepcopy(res)

    result = None
    caught = None
    try:
        auth = YouTubeAuth(root/Path(yt.get('client_secrets','credentials/client_secrets.json')), root/Path(yt.get('token_path','credentials/token.json')))
        api = auth.authenticate(interactive=False, nonblocking_lock=True, require_existing_on_refresh=True, before_save=before_save)
        try:
            http = getattr(getattr(api, '_http', None), 'http', None)
            if http is not None and hasattr(http, 'timeout'):
                http.timeout = 20
            cached_playlist = None
            if cache_key is not None:
                with _CACHE_LOCK:
                    entry = _UPLOADS_PLAYLIST_CACHE.get(cache_key)
                    if entry is not None and time.monotonic() < entry[1]:
                        cached_playlist = entry[0]
            try:
                result = scan(api, channel_id, uploads_playlist_id=cached_playlist)
            except Exception:
                if cached_playlist is not None:
                    with _CACHE_LOCK:
                        _UPLOADS_PLAYLIST_CACHE.pop(cache_key, None)
                    result = scan(api, channel_id, uploads_playlist_id=None)
                else:
                    raise
            if cache_key is not None:
                with _CACHE_LOCK:
                    if result.get('uploads_playlist_id'):
                        _UPLOADS_PLAYLIST_CACHE[cache_key] = (result['uploads_playlist_id'], time.monotonic() + OWNERSHIP_CACHE_SECONDS)
                    _SHARED_RESULT_CACHE[cache_key] = (copy.deepcopy(result), time.monotonic())
            return result
        finally:
            if hasattr(api, 'close'):
                api.close()
    except Exception as exc:
        caught = exc
        raise
    finally:
        if cache_key is not None and owner:
            with _CACHE_LOCK:
                _INFLIGHT_RESULTS[cache_key] = (copy.deepcopy(result) if result is not None else None, caught)
                ev = _INFLIGHT_EVENTS.pop(cache_key, None)
                if ev is not None:
                    ev.set()


class ScheduleSnapshot:
    def __init__(self):
        self.lock = threading.Lock()
        self.key = None
        self.result = None
        self.error = None
        self.busy = False
        self.last_attempt = float('-inf')
        self.consecutive_errors = 0

    def _poll_interval(self, force, now_utc):
        if force:
            if self.consecutive_errors > 0:
                return max(MIN_REFRESH_SECONDS, min(600, MIN_REFRESH_SECONDS * (2 ** min(self.consecutive_errors - 1, 3))))
            return MIN_REFRESH_SECONDS
        if self.consecutive_errors > 0:
            return min(REFRESH_SECONDS * (2 ** min(self.consecutive_errors - 1, 4)), 21600)
        if self.result is not None:
            cutoff = now_utc + timedelta(hours=24)
            has_near = any(utc(r['at']) <= cutoff for r in self.result.get('rows', [])) or bool(self.result.get('attention'))
            return REFRESH_SECONDS if has_near else IDLE_REFRESH_SECONDS
        return REFRESH_SECONDS

    def poll(self, app, force=False):
        """Start at most one scan; return immediately, never block dashboard on API."""
        from pipeline.privacy_consent import allowed, REQUIRED_MESSAGE
        with app.control_lock:
            if not allowed(app.config):
                with self.lock:
                    self.key = self.result = self.error = None
                    self.last_attempt = float('-inf')
                    self.consecutive_errors = 0
                return dict(state='unavailable', count=None, message=REQUIRED_MESSAGE)
            zone = schedule_zone(app.config)
            yt = copy.deepcopy(app.config.get('youtube', {}))
            key = (yt.get('expected_channel_id'), yt.get('token_path','credentials/token.json'), token_binding(app, yt))
        with self.lock:
            if self.key != key:
                self.key = key
                self.result = self.error = None
                self.last_attempt = float('-inf')
                self.consecutive_errors = 0
            tick = time.monotonic()
            now_utc = datetime.now(timezone.utc)
            if not key[0] or not key[2]:
                return dict(state='unavailable', count=None, message='Connect the saved YouTube account first.')
            interval = self._poll_interval(force, now_utc)
            if not self.busy and tick-self.last_attempt >= interval:
                self.busy = True
                self.last_attempt = tick
                config_path = getattr(app, 'config_path', None)
                def still_allowed():
                    # Never block on control_lock while holding token locks (avoids AB-BA deadlock with check_remote).
                    acquired = False
                    deadline = time.monotonic() + 0.05
                    while not acquired:
                        acquired = app.control_lock.acquire(blocking=False)
                        if acquired or time.monotonic() >= deadline:
                            break
                        time.sleep(0.005)
                    if not acquired:
                        return False
                    try:
                        if not allowed(app.config):
                            return False
                        cur = app.config.get('youtube', {})
                        if (cur.get('expected_channel_id'), cur.get('token_path','credentials/token.json'), token_binding(app, cur)) != key:
                            return False
                    finally:
                        app.control_lock.release()
                    if config_path is not None and not Path(config_path).is_file():
                        return False
                    return True
                def work():
                    result = error = None
                    try:
                        import inspect
                        sig = inspect.signature(remote_scan)
                        if 'before_save' in sig.parameters:
                            result = remote_scan(app.root, yt, before_save=still_allowed)
                        else:
                            result = remote_scan(app.root, yt)
                    except Exception as exc:
                        state, error = describe(exc)
                        if state in ('reconnect_required','mismatch','no_channel','not_connected'):
                            with self.lock:
                                if self.key == key:
                                    self.result = None
                                    clear_scan_cache(key[0])
                    with app.control_lock:
                        current = app.config.get('youtube', {})
                        current_key = (current.get('expected_channel_id'), current.get('token_path','credentials/token.json'), token_binding(app, current))
                    with self.lock:
                        if self.key == key == current_key:
                            if result is not None:
                                self.result = result
                                self.consecutive_errors = 0
                            elif error is not None:
                                self.consecutive_errors += 1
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
            stale = bool(self.error or (now-utc(self.result['checked_at'])).total_seconds()>IDLE_REFRESH_SECONDS*2)
            attention=self.result.get('attention',[])
            future_ids={r['id'] for r in rows}
            return dict(remote_attention=attention[:10],processing_other=sum(r['status']=='Processing pending on YouTube' and r['id'] not in future_ids for r in attention),remote_failed=sum(r['status']!='Processing pending on YouTube' for r in attention),state='stale' if stale else 'partial' if not self.result['complete'] else 'verified', count=len(rows), complete=self.result['complete'], checked_at=self.result['checked_at'], refreshing=self.busy, processing=sum(r['processing'] for r in rows), scanned=self.result['scanned'], next_at=utc(rows[0]['at']).astimezone(zone).strftime('%d %b %H:%M %Z') if rows else None, message=self.error or ('Scan incomplete; total may be higher.' if not self.result['complete'] else 'Future schedules reported by YouTube.'), rows=[dict(title=r['title'], at=utc(r['at']).astimezone(zone).strftime('%d %b %H:%M %Z'), processing=r['processing']) for r in rows[:10]])
