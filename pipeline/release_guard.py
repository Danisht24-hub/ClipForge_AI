"""Local-only distribution guard. A local OS owner can edit source; not a sandbox."""
from pathlib import Path

MARKER = 'CLIPFORGE_LOCAL_ONLY.txt'
MARKER_TEXT = 'ClipForge private local-file candidate. Remote audiovisual acquisition disabled.\n'
ROOT = Path(__file__).resolve().parents[1]


def restricted(root=None):
    root = ROOT if root is None else Path(root)
    # Existence, including a dangling symlink, is enough to fail closed.
    return any((root/n).exists() or (root/n).is_symlink() for n in
               (MARKER, 'workspace.account.json', 'workspace.erasing'))


def require_legacy(root=None):
    if restricted(root):
        raise ValueError('This distribution permits local video files only; remote acquisition is disabled.')


def model_cache():
    """Share model weights (not transcripts, tokens or user media) within one OS account."""
    import os
    from pipeline.workspace_auth import no_links
    if os.name == 'nt':
        base = os.environ.get('LOCALAPPDATA')
        if not base:
            raise ValueError('LOCALAPPDATA unavailable; model cache cannot be selected')
        path = Path(base)/'ClipForgeAI'/'models'
    else:
        path = Path.home()/'.local'/'share'/'clipforge'/'models'
    return no_links(path)
