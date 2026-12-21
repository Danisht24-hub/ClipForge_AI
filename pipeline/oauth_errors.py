"""Safe OAuth failure classification; never return remote error bodies or credentials."""
import json
import re
import socket

MESSAGES = {
    'worker_active': 'Stop the affected profile and its independent publishing worker before connecting. Then retry.',
    'client_setup_required': 'Desktop OAuth client missing. Save your Google Cloud Desktop app client as credentials/client_secrets.json in this installation, or at the profile credential path shown in Automation Setup. Then connect again.',
    'client_setup_invalid': 'Desktop OAuth client configuration is invalid or unsafe. Use a Google Cloud Desktop app client JSON, not a saved token or Web application client. Check the local credential path shown in Automation Setup.',
    'credential_storage_error': 'Saved authorization could not be safely read or written. Use the original Windows account, check credential permissions, and reconnect only after resolving the storage problem.',
    'reconnect_required': 'Reconnection required: saved Google authorization expired or was revoked. Stop this profile, then Connect / verify YouTube account.',
    'not_connected': 'No saved usable authorization. Stop this profile, then Connect / verify YouTube account.',
    'oauth_config_error': 'Google OAuth configuration or permissions need attention. Check the desktop client and requested scopes.',
    'network_error': 'Temporary connection failure. Check internet; publishing will retry automatically.',
    'quota_wait': 'YouTube API quota or upload limit reached. Publishing will defer and retry; do not reconnect just for quota.',
    'rate_limited': 'Google API temporarily rate limited. Publishing will retry automatically.',
    'mismatch': 'Connected account does not match this profile. Connect the correct YouTube channel.',
    'no_channel': 'The authorized Google account has no accessible YouTube channel. Connect the intended channel.',
    'api_error': 'Google API rejected the request. Check API access and permissions; no upload is authorized by this check.',
    'changed': 'Saved channel authorization or privacy acknowledgement changed during the check. Verify or retry.',
    'token_busy': 'Another ClipForge process is currently updating the saved authorization. Retry shortly.',
    'unverified': 'Connection could not be verified. Check the saved configuration or retry the connection check.',
}

class AuthFailure(RuntimeError):
    def __init__(self, state):
        self.state = state if state in MESSAGES else 'unverified'
        super().__init__(MESSAGES[self.state])


class GrantUnavailable(AuthFailure):
    """Google rejected a refresh grant; never use a generic 401 as proof."""
    def __init__(self):
        super().__init__('reconnect_required')


def confirmed_grant_loss(error):
    if isinstance(error, GrantUnavailable):
        return True
    try:
        from google.auth.exceptions import RefreshError
    except ImportError:
        return False
    if not isinstance(error, RefreshError) or getattr(error,'retryable',False):
        return False
    return any(isinstance(a,dict) and a.get('error')=='invalid_grant'
               and a.get('error_subtype')!='invalid_rapt' for a in error.args)


def refresh_state(error):
    # Google RefreshError normally provides a JSON dict in its arguments. Older
    # SDKs may only provide a string. Match known codes, never surface the text.
    codes = {'invalid_grant', 'invalid_rapt', 'invalid_client', 'invalid_scope',
             'unauthorized_client', 'temporarily_unavailable', 'server_error'}
    found = set()
    for arg in getattr(error, 'args', ()):
        if isinstance(arg, dict):
            for key in ('error', 'error_subtype'):
                code = arg.get(key)
                if isinstance(code, str) and code in codes: found.add(code)
        elif isinstance(arg, str):
            found.update(code for code in codes if re.search(r'(?<![\w])'+code+r'(?![\w])',arg))
    if found & {'invalid_grant','invalid_rapt'}: return 'reconnect_required'
    if found & {'invalid_client','invalid_scope','unauthorized_client'}: return 'oauth_config_error'
    if found & {'temporarily_unavailable','server_error'} or getattr(error,'retryable',False): return 'network_error'
    return 'unverified'


def http_state(error):
    status = getattr(getattr(error, 'resp', None), 'status', None)
    reasons = set()
    try:
        body = json.loads(error.content)
        for item in body.get('error', {}).get('errors', []):
            reason = item.get('reason')
            if isinstance(reason, str): reasons.add(reason)
    except (ValueError, TypeError, AttributeError, UnicodeError):
        pass
    if reasons & {'quotaExceeded','dailyLimitExceeded','dailyLimitExceededUnreg','uploadLimitExceeded'}: return 'quota_wait'
    if reasons & {'rateLimitExceeded','userRateLimitExceeded'} or status == 429: return 'rate_limited'
    if 'youtubeSignupRequired' in reasons: return 'no_channel'
    if status == 401: return 'reconnect_required'
    if reasons & {'insufficientPermissions','accessNotConfigured','ipRefererBlocked'}: return 'oauth_config_error'
    if status in (500,502,503,504): return 'network_error'
    return 'api_error'


def classify(error):
    if isinstance(error, AuthFailure): return error.state
    if isinstance(error, (ConnectionError, TimeoutError, socket.gaierror)): return 'network_error'
    # Optional dependencies are imported only when present, allowing the UI's
    # offline tests to run without a Google SDK installation.
    try:
        from google.auth.exceptions import RefreshError, TransportError
        if isinstance(error, RefreshError): return refresh_state(error)
        if isinstance(error, TransportError): return 'network_error'
    except ImportError: pass
    try:
        from googleapiclient.errors import HttpError
        if isinstance(error, HttpError): return http_state(error)
    except ImportError: pass
    try:
        from requests.exceptions import ConnectionError as RequestsConnectionError, Timeout
        if isinstance(error,(RequestsConnectionError,Timeout)): return 'network_error'
    except ImportError: pass
    try:
        from httplib2.error import ServerNotFoundError
        if isinstance(error,ServerNotFoundError): return 'network_error'
    except ImportError: pass
    return 'unverified'


def describe(error):
    state = classify(error)
    return state, MESSAGES[state]


def worker_status(state):
    if state in ('network_error','rate_limited','token_busy'): return 'network_error'
    if state in ('quota_wait','api_error'): return 'api_error'
    return 'auth_error'


class ConnectionBackoff:
    """Per-worker monotonic cooldown, cleared when token file changes or on success."""
    def __init__(self):
        self.clear()

    def clear(self):
        self.key = self.state = None
        self.until = 0
        self.failures = 0

    def pending(self, key, now):
        if self.key != key:
            self.clear()
        return self.state if self.state and now < self.until else None

    def fail(self, key, state, now):
        if (key,state) != (self.key,self.state): self.failures = 0
        self.key,self.state = key,state
        self.failures = min(self.failures+1, 8)
        if state in ('reconnect_required','not_connected','oauth_config_error','mismatch','no_channel','quota_wait'):
            delay = 900
        else:
            delay = min(300,15*2**(self.failures-1))
        self.until = now+delay
        return delay
