"""Opt-in local browser authentication for a provisioned ClipForge workspace.

Not an OS sandbox, internet-facing service, or protection from malicious local
software. Cookies are shared across this workspace's loopback dashboard ports.
"""
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import stat
import threading
import time
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie, CookieError
from pathlib import Path
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ACCOUNT_FILE = 'workspace.account.json'
NAME = re.compile(r'[a-z][a-z0-9_-]{2,31}\Z')
HEX = re.compile(r'[a-f0-9]+\Z')
SESSION_SECONDS = 12 * 3600
MAX_SESSIONS = 8


def linked(path):
    st = Path(path).lstat()
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, 'st_file_attributes', 0) & 0x400)


def no_links(path):
    """Reject existing links/reparse points, including parent directories."""
    path = Path(path)
    if '..' in path.parts:
        raise ValueError('Parent traversal is not supported')
    path = Path(os.path.abspath(path))
    for p in reversed((path, *path.parents)):
        if p.exists() or p.is_symlink():
            if linked(p):
                raise ValueError('Linked directory or file is not supported')
    return path


def zone(name):
    if not isinstance(name, str) or len(name) > 100:
        raise ValueError('Invalid timezone')
    if name == 'UTC':
        return timezone.utc
    if name == 'Asia/Kolkata':
        return timezone(timedelta(hours=5, minutes=30), 'IST')
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError('Timezone unavailable. Use UTC or Asia/Kolkata, or install free IANA tzdata.') from None


def password_bytes(password):
    if not isinstance(password, str):
        raise ValueError('Invalid password')
    raw = password.encode('utf-8')
    if len(password) < 12 or len(raw) > 256 or '\x00' in password:
        raise ValueError('Use at least 12 characters and at most 256 UTF-8 bytes')
    return raw


def derive(password, salt):
    return hashlib.scrypt(password_bytes(password), salt=salt, n=32768, r=8, p=1,
                          dklen=32, maxmem=64 * 1024 * 1024)


def new_account(name, password, tz):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError('Use 3–32 lowercase letters, digits, underscores or hyphens; start with a letter')
    zone(tz)
    salt = secrets.token_bytes(16)
    return {'version': 1, 'username': name, 'workspace_id': secrets.token_hex(16),
            'salt': salt.hex(), 'password_hash': derive(password, salt).hex(),
            'timezone': tz, 'created_at': datetime.now(timezone.utc).isoformat()}


def account_record(root):
    if (Path(root)/'workspace.erasing').exists() or (Path(root)/'workspace.erasing').is_symlink():
        raise ValueError('Workspace erasure started; do not launch. Finish local removal.')
    p = Path(root) / ACCOUNT_FILE
    if not p.exists() and not p.is_symlink():
        return None
    no_links(p)
    if not p.is_file() or p.stat().st_nlink != 1 or p.stat().st_size > 4096:
        raise ValueError('Unsafe workspace account record')
    try:
        rec = json.loads(p.read_text(encoding='utf-8'))
        if not isinstance(rec, dict) or rec.get('version') != 1 or not NAME.fullmatch(rec['username']):
            raise ValueError
        for key, size in [('workspace_id', 32), ('salt', 32), ('password_hash', 64)]:
            if not isinstance(rec[key], str) or len(rec[key]) != size or not HEX.fullmatch(rec[key]):
                raise ValueError
        zone(rec['timezone'])
        return rec
    except (TypeError, KeyError, ValueError, UnicodeError):
        raise ValueError('Invalid workspace account record; repair locally before launching') from None


def inside(root, value):
    root = no_links(root)
    if not isinstance(value, (str, Path)) or not str(value):
        raise ValueError('Invalid workspace path')
    import ntpath
    import posixpath
    from pathlib import PurePosixPath
    from pipeline.channel_lifecycle import local_path, _split_portable_profile_anchor

    text = str(value).strip()
    if not text or '\x00' in text:
        raise ValueError('Invalid workspace path')
    drive, _ = ntpath.splitdrive(text)
    is_win_abs = bool(drive) or text.startswith(('\\\\', '//'))
    is_posix_abs = posixpath.isabs(text)
    if not is_win_abs and not is_posix_abs:
        no_links(root / PurePosixPath(text.replace('\\', '/')))
    else:
        foreign_syntax = (os.name != 'nt' and is_win_abs) or (os.name == 'nt' and not drive and is_posix_abs)
        anchor = _split_portable_profile_anchor(text)
        if not foreign_syntax:
            raw_path = Path(text)
            if '..' in raw_path.parts:
                raise ValueError('Parent traversal is not supported')
            raw_abs = Path(os.path.abspath(raw_path))
            try:
                native_res = raw_path.resolve()
            except OSError:
                native_res = raw_abs
            root_norm = Path(os.path.normcase(str(root)))
            if (
                Path(os.path.normcase(str(raw_abs))).is_relative_to(root_norm)
                or Path(os.path.normcase(str(native_res))).is_relative_to(root_norm)
                or anchor is None
            ):
                no_links(raw_abs)
        if anchor is not None:
            no_links(root / PurePosixPath(anchor))

    resolved = local_path(root, value)
    p = no_links(resolved)
    if not p.is_relative_to(root) or p == root:
        raise ValueError('Configured path must stay inside its workspace')
    if p.exists() and p.is_file() and p.stat().st_nlink != 1:
        raise ValueError('Shared hardlinked files are not permitted')
    return p


PATH_KEYS = {
    'source_monitor': ('sources_file', 'database_path'),
    'processing': ('database_path', 'workspace_directory', 'log_directory'),
    'publishing': ('database_path', 'storage_directory', 'worker_lock', 'log_directory'),
    'youtube': ('client_secrets', 'token_path'),
    'orchestrator': ('instance_lock', 'state_file', 'log_directory'),
    'ingestion': ('download_directory',),
}


def validate_config_paths(root, cfg):
    if not isinstance(cfg, dict):
        raise ValueError('Invalid workspace configuration')
    for group, keys in PATH_KEYS.items():
        section = cfg.get(group, {})
        if not isinstance(section, dict):
            raise ValueError('Invalid workspace configuration section')
        for key in keys:
            if key in section:
                inside(root, section[key])
    for paths in (cfg.get('paths', {}), cfg.get('pipeline', {}).get('paths', {})):
        if not isinstance(paths, dict):
            raise ValueError('Invalid workspace paths')
        for value in paths.values():
            inside(root, value)


def validate_profiles(root, configs):
    import yaml
    claimed = {}
    destinations = set()
    for name, path in configs.items():
        inside(root, path)
        cfg = yaml.safe_load(Path(path).read_text(encoding='utf-8-sig'))
        validate_config_paths(root, cfg)
        if (cfg.get('source_acquisition') != 'local_only' or cfg.get('privacy_consent_required') is not True
                or cfg.get('source_monitor', {}).get('enabled') is True):
            raise ValueError('Managed workspaces require local-file profiles and mandatory privacy acknowledgement')
        if cfg.get('publishing', {}).get('channel_id') != name:
            raise ValueError('Managed profile identity mismatch')
        channel = cfg.get('youtube', {}).get('expected_channel_id')
        if channel:
            if channel in destinations:
                raise ValueError('Duplicate managed destination channel')
            destinations.add(channel)
        # Profile-owned data must not point at another profile's data or locks.
        for group, keys in PATH_KEYS.items():
            for key in keys:
                value = cfg.get(group, {}).get(key)
                if value is None:
                    continue
                p = inside(root, value)
                # New managed profiles have fixed ownership roots. Do not allow a
                # nested path under another profile, even if the exact name differs.
                if name != 'default':
                    owner = Path(root) / ('credentials' if group == 'youtube' else 'data') / 'profiles' / name
                    if not p.is_relative_to(owner):
                        raise ValueError('Managed profiles share or escape an owned data path')
                canonical = os.path.normcase(str(p))
                previous = claimed.get(canonical)
                if previous is not None and previous != name:
                    raise ValueError('Managed profiles share a configured data path')
                claimed[canonical] = name
        if name != 'default':
            owner = Path(root)/'data'/'profiles'/name
            for paths in (cfg.get('paths',{}),cfg.get('pipeline',{}).get('paths',{})):
                for value in paths.values():
                    if not inside(root,value).is_relative_to(owner):
                        raise ValueError('Managed profiles share or escape an owned media path')


class WorkspaceAuth:
    def __init__(self, record, *, clock=time.monotonic):
        self.record = dict(record)
        self.cookie_name = 'cf_session_' + record['workspace_id']
        self.nonce = secrets.token_urlsafe(32)
        self.clock = clock
        self.lock = threading.RLock()
        self.sessions = {}  # store token digests only, no plaintext session tokens
        self.failures = 0
        self.retry_at = 0

    @classmethod
    def load(cls, root):
        record = account_record(root)
        return cls(record) if record is not None else None

    def _prune(self, now):
        for key, expires in list(self.sessions.items()):
            if expires <= now:
                del self.sessions[key]

    def _key(self, raw):
        return hashlib.sha256(raw.encode('ascii')).hexdigest()

    def _cookie(self, headers):
        values = headers.get_all('Cookie', []) if hasattr(headers, 'get_all') else [headers.get('Cookie', '')]
        if len(values) != 1 or len(values[0]) > 8192:
            return None
        try:
            cookie = SimpleCookie(); cookie.load(values[0])
            item = cookie.get(self.cookie_name)
            raw = item.value if item else ''
            return raw if re.fullmatch(r'[A-Za-z0-9_-]{43}', raw) else None
        except (CookieError, ValueError):
            return None

    def authenticated(self, headers):
        raw = self._cookie(headers)
        if not raw:
            return False
        with self.lock:
            self._prune(self.clock())
            return self._key(raw) in self.sessions

    def login(self, password):
        with self.lock:
            now = self.clock()
            self._prune(now)
            if now < self.retry_at:
                return None
            try:
                got = derive(password, bytes.fromhex(self.record['salt']))
                valid = hmac.compare_digest(got, bytes.fromhex(self.record['password_hash']))
            except (ValueError, UnicodeError):
                valid = False
            if not valid:
                self.failures += 1
                self.retry_at = self.clock() + min(60, 2 ** min(self.failures, 6))
                return None
            self.failures = 0; self.retry_at = 0
            while len(self.sessions) >= MAX_SESSIONS:
                del self.sessions[next(iter(self.sessions))]
            raw = secrets.token_urlsafe(32)
            self.sessions[self._key(raw)] = self.clock() + SESSION_SECONDS
            return raw

    def logout(self, headers):
        raw = self._cookie(headers)
        with self.lock:
            if raw:
                self.sessions.pop(self._key(raw), None)

    def cookie_header(self, raw=None):
        # HTTP loopback only. Do not expose these ports or proxy to the internet.
        return (f'{self.cookie_name}={raw or ""}; Path=/; HttpOnly; SameSite=Strict; '
                f'Max-Age={SESSION_SECONDS if raw else 0}')

    def read_form(self, handler, port):
        if handler.headers.get_all('Origin', []) != [f'http://127.0.0.1:{port}']:
            raise ValueError('Origin rejected')
        if ('Transfer-Encoding' in handler.headers or len(handler.headers.get_all('Content-Type', [])) != 1
                or handler.headers['Content-Type'].split(';')[0] != 'application/x-www-form-urlencoded'):
            raise ValueError('Invalid form type')
        lengths = handler.headers.get_all('Content-Length', [])
        if len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,4}', lengths[0]):
            raise ValueError('Invalid form length')
        size = int(lengths[0])
        if not 0 < size <= 4096:
            raise ValueError('Invalid form length')
        raw = handler.rfile.read(size)
        if len(raw) != size:
            raise ValueError('Incomplete form')
        data = parse_qs(raw.decode('utf-8'), max_num_fields=3, strict_parsing=True,
                        keep_blank_values=True, errors='strict')
        if set(data) != ({'csrf', 'password'} if handler.path == '/login' else {'csrf'}):
            raise ValueError('Invalid form fields')
        if any(len(v) != 1 for v in data.values()) or not hmac.compare_digest(data.get('csrf', [''])[0].encode('utf-8'), self.nonce.encode('ascii')):
            raise ValueError('Invalid form confirmation')
        return {k: v[0] for k, v in data.items()}

    def page(self, logout=False, error=''):
        e = lambda s: html.escape(str(s), quote=True)
        action = 'logout' if logout else 'login'
        field = '' if logout else '<label>Password <input type="password" name="password" autocomplete="current-password" maxlength="256" required autofocus></label>'
        message = 'Sign out of browser access? Running automation is not stopped.' if logout else 'Sign in to your local workspace. No Google password is requested here.'
        from pipeline.ui_theme import auth_page
        return auth_page('''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ClipForge workspace</title><style>body{font:16px system-ui;background:#0c1321;color:#edf3ff;max-width:480px;margin:10vh auto;padding:20px}section{background:#17253b;padding:24px;border:1px solid #344762;border-radius:14px}input,button{font:inherit;padding:10px;margin:8px 0;border-radius:8px;background:#20324f;color:white;border:1px solid #506381}input{display:block;width:95%}a{color:#82dfff}</style><body><section><h1>ClipForge AI</h1>'''
                + f'<h2>{e(self.record["username"])}</h2><p>{e(message)}</p><p role="status">{e(error)}</p><form method="post" action="/{action}"><input type="hidden" name="csrf" value="{self.nonce}">{field}<button>{"Sign out" if logout else "Sign in"}</button></form>'
                + ('<p><a href="/">Return to workspace</a></p>' if logout else '') + '</section></body></html>')

    def banner(self):
        e = lambda s: html.escape(str(s), quote=True)
        now = datetime.now(zone(self.record['timezone'])).strftime('%d %b %Y %H:%M %Z')
        return (f'<p class="cf-workspace-banner">Workspace: <strong>{e(self.record["username"])}</strong> · Local time at page load: {e(now)} '
                '· New profiles use your timezone; existing profiles retain their saved schedule timezone · <a href="/logout">Sign out</a></p>')
