"""Inspect or migrate standard profile tokens while ClipForge is stopped. No Google calls."""
import argparse
import os
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from pipeline import channel_lifecycle as cl
from pipeline.application_lock import ApplicationLock
from pipeline.master_dashboard import check_isolation
from pipeline.privacy_controls import disconnect_paths
from pipeline.token_store import encrypted, migrate_token, read_token, windows


def run(root, apply=False):
    root = Path(root).resolve()
    os.chdir(root)
    if not (root/'main.py').is_file():
        raise ValueError('Run from the ClipForge project root.')
    if apply and not windows():
        raise ValueError('DPAPI migration is supported on Windows only.')
    configs = cl.configurations(root)
    check_isolation(configs)
    locks = {root/'data'/'master.lock'}
    for path in configs.values():
        locks.update(cl.lock_paths(root, cl.read_config(path)))
    with ExitStack() as stack:
        for lock in sorted(locks, key=str):
            stack.enter_context(ApplicationLock(lock))
        planned = []
        for name, path in configs.items():
            if path.name == 'config.deleting.yaml':
                raise ValueError('Resolve interrupted deletion before migrating tokens.')
            app = SimpleNamespace(channel=name, config=cl.read_config(path), root=root)
            upload, playlist, _ = disconnect_paths(root, app, configs)
            for label, token in [('upload',upload),('playlist',playlist)]:
                if not token.exists():
                    print(f'{name} / {label}: no saved token')
                    continue
                obj = read_token(token)
                if not obj.get('client_id') or not isinstance(obj.get('refresh_token'),str) or not obj['refresh_token']:
                    raise ValueError(f'{name} / {label}: invalid saved authorization; reconnect instead.')
                protected = encrypted(token)
                print(f'{name} / {label}: '+('DPAPI protected and readable' if protected else 'legacy plaintext'))
                if not protected:
                    planned.append((name,label,token))
        if apply:
            for name,label,token in planned:
                migrate_token(token)
                print(f'{name} / {label}: encrypted successfully')
        print('Migration complete.' if apply else 'Inspection complete. No credential files changed.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    try:
        run(Path.cwd(),args.apply)
    except Exception as exc:
        # Never dump underlying token parsing errors or credential contents.
        print('Protection check stopped:',type(exc).__name__,'. Stop Master and all workers, check standard isolated credential paths and original Windows account. If migration partly completed, rerun inspection.')
        raise SystemExit(1) from None
