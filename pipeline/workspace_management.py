"""Local-only onboarding and offline account maintenance. Never a hosted identity service."""
import hmac
import html
import json
import os
import secrets
import tempfile
import time
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from pipeline import workspace_auth as auth
from pipeline.workspace_setup import inspect_workspace, provision


@contextmanager
def offline_workspace(path):
    """Match engine lock order; refuse changes while a managed server/worker is live."""
    from pipeline.application_lock import ApplicationLock
    from pipeline import channel_lifecycle as cl
    root, _ = inspect_workspace(path)
    with ExitStack() as stack:
        stack.enter_context(ApplicationLock(auth.inside(root, 'data/master.lock')))
        configs = cl.configurations(root)
        auth.validate_profiles(root, configs)
        locks = {root/'data/shared_processing.lock', root/'data/creator_jobs/creator.lock'}
        for config_path in configs.values():
            locks.update(cl.lock_paths(root, cl.read_config(config_path)))
        locks.discard(root/'data/master.lock')
        for lock in sorted(locks, key=str):
            stack.enter_context(ApplicationLock(auth.inside(root, lock)))
        if configs != cl.configurations(root):
            raise ValueError('Profile configuration changed; retry after stopping all workers')
        yield root, auth.account_record(root)


def verify_password(record, password):
    try:
        return hmac.compare_digest(auth.derive(password, bytes.fromhex(record['salt'])),
                                   bytes.fromhex(record['password_hash']))
    except (ValueError, UnicodeError):
        return False


def replace_record(root, previous, updated):
    target = auth.inside(root, auth.ACCOUNT_FILE)
    # Do not create backups containing old password hashes. Existing sessions
    # must already be stopped; next launch creates a fresh in-memory session store.
    fd, temp = tempfile.mkstemp(prefix='.account-', dir=root)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(updated, f, indent=2); f.flush(); os.fsync(f.fileno())
        if auth.account_record(root) != previous:
            raise ValueError('Account record changed; retry')
        os.replace(temp, target)
    finally:
        Path(temp).unlink(missing_ok=True)


def change_account(path, current=None, *, password=None, tz=None, reset_confirmation=None):
    if password is None and tz is None:
        raise ValueError('Choose a password or timezone change')
    with offline_workspace(path) as (root, previous):
        if reset_confirmation is not None:
            if password is None or reset_confirmation != 'RESET ' + previous['username']:
                raise ValueError('Incorrect local recovery confirmation')
        elif not verify_password(previous, current):
            raise ValueError('Current workspace password is incorrect')
        updated = dict(previous)
        if tz is not None:
            auth.zone(tz); updated['timezone'] = tz
        if password is not None:
            salt = secrets.token_bytes(16)
            updated.update(salt=salt.hex(), password_hash=auth.derive(password, salt).hex())
        replace_record(root, previous, updated)
    return updated['username']


class SetupSession:
    """Single-use session. The code is printed in the local terminal, never in a URL."""
    def __init__(self, source, parent, tz='UTC', *, clock=time.monotonic, ttl=600, provisioner=provision):
        self.source = auth.no_links(source)
        self.parent = auth.no_links(parent)
        auth.zone(tz)
        self.tz = tz
        self.clock = clock
        self.expires = clock() + ttl
        self.code = secrets.token_urlsafe(18)
        self.csrf = secrets.token_urlsafe(32)
        self.attempts = 0
        self.result = None
        self.provisioner = provisioner

    @property
    def closed(self):
        return self.result is not None or self.attempts >= 8 or self.clock() >= self.expires

    def register(self, fields):
        if self.closed:
            raise ValueError('Setup expired; start a new local setup session')
        if set(fields) != {'csrf','code','name','password','confirm','timezone','private'}:
            raise ValueError('Invalid setup fields')
        if not hmac.compare_digest(fields['csrf'].encode(), self.csrf.encode()):
            raise ValueError('Invalid setup confirmation')
        if not hmac.compare_digest(fields['code'].encode(), self.code.encode()):
            self.attempts += 1
            raise ValueError('Incorrect terminal setup code')
        if fields['private'] != 'yes':
            raise ValueError('Confirm that the storage directory is private')
        if fields['password'] != fields['confirm']:
            raise ValueError('Passwords do not match')
        auth.password_bytes(fields['password']); auth.zone(fields['timezone'])
        if not auth.NAME.fullmatch(fields['name']):
            raise ValueError('Invalid workspace name. Use 3–32 characters, start with a lowercase letter, and use only lowercase letters, digits, underscores or hyphens. No spaces.')
        self.result = self.provisioner(self.source, self.parent, fields['name'], fields['password'], fields['timezone'])
        self.code = ''
        return self.result

    def page(self, message='', done=False):
        esc = lambda x: html.escape(str(x), quote=True)
        head = '''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ClipForge setup</title><style>body{font:16px system-ui;background:#0c1321;color:#edf3ff;max-width:650px;margin:5vh auto;padding:24px}section{padding:24px;border:1px solid #344762;border-radius:14px;background:#17253b}label{display:block;margin:12px 0}input:not([type=checkbox]){display:block;width:95%;padding:10px;background:#20324f;color:#fff;border:1px solid #506381;border-radius:6px}button{padding:12px 20px;background:#a9e4ff;color:#101b2c;border:0;border-radius:8px;font:inherit}small{color:#b7c7de}code{overflow-wrap:anywhere}</style><body><section><h1>ClipForge AI · Local setup</h1>'''
        if done:
            return head + '<h2>Workspace created</h2><p>Return to the terminal to launch your workspace. This one-time setup session is closed.</p><p>Sign in, add your channel, acknowledge the privacy notice and configure your own OAuth desktop client.</p></section></body></html>'
        return head + f'''<p>Storage parent: <code>{esc(self.parent)}</code></p><p>This creates an independent local workspace. Your existing channels and tokens are not copied.</p><p role="status">{esc(message)}</p><form method="post" action="/"><input type="hidden" name="csrf" value="{self.csrf}"><label>One-time setup code from your terminal<input name="code" required autocomplete="off" maxlength="64"></label><label>Workspace name<input name="name" required pattern="[a-z][a-z0-9_\\-]{{2,31}}" minlength="3" maxlength="32" placeholder="e.g. abhishek_kumar" title="3–32 characters, starting with a lowercase letter; lowercase letters, digits, underscores and hyphens only" aria-describedby="workspace-name-help" autocomplete="username" autocapitalize="none" spellcheck="false"></label><small id="workspace-name-help">Use 3–32 characters. Start with a lowercase letter. Only lowercase letters, digits, underscores (_) and hyphens (-) are allowed. No spaces. This is your local username.</small><label>Local password (12+ characters)<input type="password" name="password" autocomplete="new-password" minlength="12" maxlength="256" required></label><label>Repeat password<input type="password" name="confirm" autocomplete="new-password" minlength="12" maxlength="256" required></label><label>Display timezone (IANA name)<input name="timezone" value="{esc(self.tz)}" maxlength="100" required></label><small>New profiles use this timezone. Existing profile reservations are not changed. No Google password is requested here.</small><label><input type="checkbox" name="private" value="yes" required> I selected a private folder accessible only to my OS account.</label><button>Create workspace</button></form></section></body></html>'''


def make_handler(session):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(5)
            super().setup()
        def log_message(self, *args):
            pass
        def valid_host(self):
            return self.headers.get_all('Host') == [f'127.0.0.1:{self.server.server_port}'] and self.path == '/'
        def reply(self, status, body):
            from pipeline.ui_theme import auth_page
            raw = auth_page(body).encode('utf-8')
            self.send_response(status)
            for k,v in {'Content-Type':'text/html; charset=utf-8','Content-Length':str(len(raw)),
                        'Cache-Control':'no-store','X-Frame-Options':'DENY','X-Content-Type-Options':'nosniff',
                        'Referrer-Policy':'same-origin','Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"}.items():
                self.send_header(k,v)
            self.end_headers(); self.wfile.write(raw)
        def do_GET(self):
            if not self.valid_host(): return self.reply(403,'Forbidden')
            if session.closed: return self.reply(410,'Setup session closed')
            self.reply(200,session.page())
        def do_POST(self):
            if not self.valid_host() or self.headers.get_all('Origin') != [f'http://127.0.0.1:{self.server.server_port}']:
                return self.reply(403,'Forbidden')
            if session.closed: return self.reply(410,'Setup session closed')
            try:
                if self.headers.get('Transfer-Encoding') or self.headers.get('Content-Type','').split(';')[0] != 'application/x-www-form-urlencoded':
                    raise ValueError('Invalid form type')
                lengths=self.headers.get_all('Content-Length',[])
                if len(lengths)!=1 or not 0<int(lengths[0])<=8192: raise ValueError('Invalid form length')
                raw=self.rfile.read(int(lengths[0]))
                fields=parse_qs(raw.decode('utf-8'),strict_parsing=True,max_num_fields=7,keep_blank_values=True)
                if any(len(v)!=1 for v in fields.values()): raise ValueError('Duplicate form fields')
                session.register({k:v[0] for k,v in fields.items()})
            except ValueError as exc:
                return self.reply(400,session.page(str(exc)))
            except (OSError, RuntimeError):
                return self.reply(500,session.page('Workspace creation failed. Check disk space and local folder permissions.'))
            self.reply(200,session.page(done=True))
    return Handler


def browser_register(source, parent, tz, port=8871, *, open_browser=False):
    if not 1024 <= port <= 65000: raise ValueError('Invalid setup port')
    session=SetupSession(source,parent,tz)
    with HTTPServer(('127.0.0.1',port),make_handler(session)) as server:
        server.timeout=.5
        url=f'http://127.0.0.1:{port}/'
        print('Open:',url,flush=True)
        print('One-time local setup code:',session.code,flush=True)
        print('Setup expires in 10 minutes; Ctrl+C cancels. Do not share the code.',flush=True)
        if open_browser:
            import webbrowser
            webbrowser.open(url)
        while not session.closed:
            server.handle_request()
    if session.result is None: raise ValueError('Setup expired or too many invalid code attempts')
    return session.result
