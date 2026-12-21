"""Verify the extracted private candidate against its bundled source manifest."""
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT=Path(__file__).resolve().parents[1]


def verify(root):
    from pathlib import PurePosixPath
    root=Path(root).resolve()
    manifest=json.loads((root/'SHA256_MANIFEST.json').read_text(encoding='utf-8'))
    if not isinstance(manifest,dict) or not manifest: raise ValueError('Missing or empty manifest')
    for rel,expected in manifest.items():
        path=PurePosixPath(rel)
        if path.is_absolute() or '..' in path.parts or '\\' in rel or ':' in rel or not re.fullmatch('[a-f0-9]{64}',expected):
            raise ValueError('Invalid manifest entry')
        target=root/path
        if not target.is_file() or target.is_symlink() or not target.resolve().is_relative_to(root): raise ValueError('Missing or unsafe candidate file: '+rel)
        if hashlib.sha256(target.read_bytes()).hexdigest()!=expected: raise ValueError('Candidate file differs: '+rel)
    return len(manifest)

if __name__=='__main__':
    try: print('Manifest integrity verified:',verify(ROOT),'files')
    except (OSError,ValueError,TypeError) as exc: print('Verification failed:',exc,file=sys.stderr);raise SystemExit(1)
