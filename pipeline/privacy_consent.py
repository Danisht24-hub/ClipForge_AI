"""Versioned local operational acknowledgement; not a substitute for legal consent.

Legacy development profiles have no gate unless explicitly enrolled. New UI/CLI
profiles require affirmative acknowledgement. This is not a security boundary
against a person who can edit their own local YAML or Python files.
"""
from datetime import datetime, timezone

NOTICE_VERSION = 'local-preview-2026-12-09-v3'
REQUIRED_MESSAGE = 'Privacy acknowledgement required. Open this profile’s Privacy & data controls in Master Control, read the current notice and acknowledge it before continuing.'


def accepted(config):
    notice = config.get('privacy_notice')
    if not isinstance(notice, dict) or notice.get('version') != NOTICE_VERSION:
        return False
    if notice.get('acknowledged') is not True:
        return False
    try:
        stamp = datetime.fromisoformat(notice['acknowledged_at'])
        return stamp.utcoffset() is not None and stamp <= datetime.now(timezone.utc)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def allowed(config):
    if config.get('oauth_grant_review_required') is True:
        return False
    # Missing flag means a pre-existing developer profile. Any value other than
    # explicit False (including malformed YAML) fails closed for enrolled profiles.
    from pipeline.local_source_policy import local_only
    # Local-file profiles are enrolled regardless of a stale/missing consent flag.
    return accepted(config) or (not local_only(config) and config.get('privacy_consent_required', False) is False)


def require(config):
    if not allowed(config):
        raise ValueError(REQUIRED_MESSAGE)


def acknowledge(config):
    if config.get('oauth_grant_review_required') is True:
        raise ValueError('Stop the profile and complete local disconnect before acknowledging again.')
    config['privacy_notice'] = {'version': NOTICE_VERSION, 'acknowledged': True,
                                'acknowledged_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}


def withdraw(config):
    config['privacy_consent_required'] = True
    config.pop('privacy_notice', None)
    config.setdefault('editing_v12', {})['pause_uploads'] = True
