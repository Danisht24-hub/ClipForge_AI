"""Safe V2.0.5 -> V2.0.6 consolidated upgrade installer with lock holding, baseline verification, backup integrity, and rollback."""
import argparse
import hashlib
import importlib.util
import json
import os
import posixpath
import subprocess
import sys
import tempfile
import uuid
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

PACKAGE_ROOT = Path(__file__).resolve().parent
PRESERVED_PREFIXES = (
    'credentials/', 'database/', 'data/', 'logs/', 'output/',
    'assets/', 'models/', '.venv/', 'profiles/', '_backups/',
)
PRESERVED_NAMES = {'config.yaml', 'sources.yaml', 'workspace.account.json', 'workspace.erasing'}
PROTECTED_SUFFIXES = ('.db', '.sqlite', '.sqlite3', '.pem', '.key')
SAFE_ANCESTOR_REPARSE_TAGS = {
    0xA0000003,  # IO_REPARSE_TAG_MOUNT_POINT
    0x80000018,  # IO_REPARSE_TAG_WOF
    0x9000001A,  # IO_REPARSE_TAG_CLOUD
    0x9000101A,
    0x9000201A,
    0x9000301A,
    0x9000401A,
    0x9000501A,
    0x9000601A,
    0x9000701A,
    0x9000801A,
    0x9000F01A,
    0x90000021,  # IO_REPARSE_TAG_ONEDRIVE
}
IO_REPARSE_TAG_SYMLINK = 0xA000000C


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _reparse_tag_win32(path: Path) -> int:
    if os.name != 'nt':
        return 0
    import ctypes
    from ctypes import wintypes

    class WIN32_FIND_DATAW(ctypes.Structure):
        _fields_ = [
            ('dwFileAttributes', wintypes.DWORD),
            ('ftCreationTime', wintypes.FILETIME),
            ('ftLastAccessTime', wintypes.FILETIME),
            ('ftLastWriteTime', wintypes.FILETIME),
            ('nFileSizeHigh', wintypes.DWORD),
            ('nFileSizeLow', wintypes.DWORD),
            ('dwReserved0', wintypes.DWORD),
            ('dwReserved1', wintypes.DWORD),
            ('cFileName', wintypes.WCHAR * 260),
            ('cAlternateFileName', wintypes.WCHAR * 14),
        ]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    data = WIN32_FIND_DATAW()
    handle = kernel.FindFirstFileW(str(path), ctypes.byref(data))
    if handle == wintypes.HANDLE(-1).value:
        return 0
    try:
        return int(data.dwReserved0)
    finally:
        kernel.FindClose(handle)


def validate_rel_path(rel: str) -> str:
    if not isinstance(rel, str) or not rel or '\\' in rel or rel.startswith('/') or ':' in rel:
        raise ValueError(f'Unsafe relative path: {rel!r}')
    norm = posixpath.normpath(rel)
    parts = PurePosixPath(rel).parts
    if norm != rel or norm in ('.', '..') or '..' in parts or rel.endswith('/'):
        raise ValueError(f'Path traversal or non-canonical relative path refused: {rel!r}')
    if any(rel.startswith(p) for p in PRESERVED_PREFIXES) or rel in PRESERVED_NAMES:
        raise ValueError(f'Path touches protected user path: {rel}')
    lower = rel.lower()
    if lower.endswith(PROTECTED_SUFFIXES) or (lower.startswith('config') and lower.endswith(('.yaml', '.yml')) and rel != 'config.example.yaml'):
        raise ValueError(f'Path touches protected runtime/database file: {rel}')
    return rel


def ensure_safe_path(base: Path, target: Path):
    base_abs = base.absolute()
    t_abs = target.absolute()
    if t_abs != base_abs and not t_abs.is_relative_to(base_abs):
        raise ValueError(f'Path escapes directory boundary: {t_abs}')
    # Verify ancestors above base do not contain symlinks/unsafe reparse points,
    # and base..target contains no symlinks or reparse points at all.
    for anc in reversed((base_abs, *base_abs.parents)):
        try:
            st = anc.lstat()
        except FileNotFoundError:
            continue
        if anc.is_symlink():
            raise ValueError(f'Symlink refused on base ancestor: {anc}')
        if getattr(st, 'st_file_attributes', 0) & 0x400:
            tag = _reparse_tag_win32(anc)
            if anc == base_abs or tag == IO_REPARSE_TAG_SYMLINK or tag not in SAFE_ANCESTOR_REPARSE_TAGS:
                raise ValueError(f'Unsafe reparse point/junction refused: {anc}')
    cur = base_abs
    if t_abs != base_abs:
        for part in t_abs.relative_to(base_abs).parts:
            cur = cur / part
            try:
                st = cur.lstat()
            except FileNotFoundError:
                continue
            if cur.is_symlink() or (getattr(st, 'st_file_attributes', 0) & 0x400):
                raise ValueError(f'Symlink or junction refused inside protected directory: {cur}')


def atomic_write_bytes(dest: Path, data: bytes):
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f'.{dest.name}.{uuid.uuid4().hex}.tmp')
    try:
        tmp.write_bytes(data)
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)


def _read_yaml(path: Path) -> dict:
    try:
        import yaml
    except Exception as exc:
        raise RuntimeError(f'PyYAML is required to inspect target locks: {exc}') from exc
    data = yaml.safe_load(path.read_text(encoding='utf-8-sig'))
    return data if isinstance(data, dict) else {}


def load_target_locking(target: Path):
    """Fail-closed import of ApplicationLock directly from the target installation."""
    app_lock_path = target / 'pipeline' / 'application_lock.py'
    ensure_safe_path(target, app_lock_path)
    if not app_lock_path.is_file():
        raise RuntimeError(f'Required locking component missing in target: {app_lock_path}')
    mod_name = f'_clipforge_target_lock_{uuid.uuid4().hex}'
    spec = importlib.util.spec_from_file_location(mod_name, str(app_lock_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f'Cannot load locking component spec from {app_lock_path}')
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:
        raise RuntimeError(f'Cannot load target ApplicationLock ({type(exc).__name__}): {exc}') from exc
    if not hasattr(mod, 'ApplicationLock') or not hasattr(mod, 'resource_path'):
        raise RuntimeError('Target pipeline/application_lock.py is missing ApplicationLock or resource_path.')
    return mod


def _pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        return False
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        h = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5  # ACCESS_DENIED -> alive
        try:
            code = wintypes.DWORD()
            if kernel.GetExitCodeProcess(h, ctypes.byref(code)):
                return code.value == 259  # STILL_ACTIVE
            return False
        finally:
            kernel.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _ancestor_pids() -> set:
    ancestors = {os.getpid()}
    if os.name != 'posix':
        ancestors.add(os.getppid())
        return ancestors
    cur = os.getpid()
    while cur > 1:
        try:
            stat_text = Path(f'/proc/{cur}/stat').read_text(encoding='utf-8', errors='replace')
            ppid = int(stat_text.rsplit(')', 1)[1].split()[1])
        except Exception:
            break
        if ppid in ancestors or ppid <= 0:
            break
        ancestors.add(ppid)
        cur = ppid
    return ancestors


def detect_active_processes(target: Path):
    """Detect active ClipForge workers, orchestrators, dashboards, or interrupted erasures."""
    target_abs = target.resolve()
    erasing = target_abs / 'workspace.erasing'
    if erasing.exists() or erasing.is_symlink():
        raise RuntimeError('Target workspace has an active or interrupted erasure (workspace.erasing).')

    # Check creator job states for live/unreconciled background workers
    for state_file in target_abs.glob('data/creator_jobs/*/*/state.json'):
        try:
            st = json.loads(state_file.read_text(encoding='utf-8'))
            pid = st.get('pid')
            if st.get('status') in ('pending', 'running') and isinstance(pid, int) and _pid_alive(pid):
                raise RuntimeError(f'Active Creator Studio job PID {pid} detected ({state_file}).')
        except (OSError, ValueError):
            pass

    # Check orchestrator state files for running PIDs
    state_candidates = [target_abs / 'database' / 'orchestrator_state.json']
    state_candidates.extend(target_abs.glob('data/profiles/*/database/orchestrator_state.json'))
    for sf in state_candidates:
        if not sf.is_file():
            continue
        try:
            st = json.loads(sf.read_text(encoding='utf-8'))
            if st.get('status') == 'running' and _pid_alive(st.get('pid')):
                raise RuntimeError(f'Active ClipForge orchestrator PID {st.get("pid")} detected in {sf}.')
        except (OSError, ValueError):
            pass

    # OS process scan matching this exact target directory
    ignore_pids = _ancestor_pids()
    markers = ('clipforge', 'orchestrator', 'processing_worker', 'processing_executor',
               'publishing_worker', 'publishing_service', 'source_monitor', 'creator_jobs',
               'master_dashboard', 'ffmpeg', 'main.py')
    norm_target = os.path.normcase(str(target_abs))

    if os.name == 'posix' and Path('/proc').is_dir():
        for entry in Path('/proc').iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if pid in ignore_pids:
                continue
            try:
                cmd = (entry / 'cmdline').read_bytes().replace(b'\x00', b' ').decode('utf-8', 'replace')
                cwd = str((entry / 'cwd').resolve())
            except OSError:
                continue
            low = cmd.lower()
            if 'install_v206' in low:
                continue
            if (norm_target in os.path.normcase(cmd) or os.path.normcase(cwd) == norm_target or os.path.normcase(cwd).startswith(norm_target + os.sep)) and any(m in low for m in markers):
                raise RuntimeError(f'Active ClipForge process PID {pid} detected in target workspace.')
    elif os.name == 'nt':
        ps_cmd = (
            "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine } | "
            "ForEach-Object { [pscustomobject]@{ProcessId=$_.ProcessId;CommandLine=$_.CommandLine} } | ConvertTo-Json -Compress"
        )
        try:
            out = subprocess.check_output(
                ['powershell', '-NoProfile', '-Command', ps_cmd],
                stderr=subprocess.DEVNULL, text=True, timeout=10
            ).strip()
            if out:
                rows = json.loads(out)
                if isinstance(rows, dict):
                    rows = [rows]
                for row in rows:
                    pid = int(row.get('ProcessId') or 0)
                    cmd = str(row.get('CommandLine') or '')
                    if pid in ignore_pids or pid <= 0:
                        continue
                    low = cmd.lower()
                    if 'install_v206' in low or 'unittest' in low:
                        continue
                    if norm_target in os.path.normcase(cmd) and any(m in low for m in markers):
                        raise RuntimeError(f'Active ClipForge process PID {pid} detected referencing {target_abs}.')
        except (OSError, ValueError, subprocess.SubprocessError):
            pass


def collect_lock_paths(target: Path) -> list:
    target = target.resolve()
    paths = [
        target / 'data' / 'master.lock',
        target / 'data' / 'creator_jobs' / 'creator.lock',
        target / 'data' / 'shared_processing.lock',
        target / 'data' / 'inbox.lock',
        target / 'data' / 'profile_creation.lock',
        target / 'database' / 'orchestrator.lock',
        target / 'database' / 'publishing_worker.lock',
    ]

    def add_cfg_locks(cfg_path: Path, profile_dir: Path = None):
        cfg = _read_yaml(cfg_path)
        for sec, key, default_rel in (
            ('orchestrator', 'instance_lock', 'database/orchestrator.lock'),
            ('publishing', 'worker_lock', 'database/publishing_worker.lock'),
        ):
            raw = cfg.get(sec, {}).get(key)
            if raw:
                p = Path(raw)
                if not p.is_absolute():
                    p = (target / p) if (profile_dir is None or str(raw).replace('\\', '/').startswith(('data/', 'database/'))) else (profile_dir / p)
                paths.append(p)
        if profile_dir is not None:
            paths.append(profile_dir / 'database' / 'orchestrator.lock')
            paths.append(profile_dir / 'database' / 'publishing_worker.lock')

    root_cfg = target / 'config.yaml'
    if root_cfg.is_file():
        add_cfg_locks(root_cfg)

    profiles_dir = target / 'data' / 'profiles'
    if profiles_dir.is_dir():
        ensure_safe_path(target, profiles_dir)
        for prof in sorted(profiles_dir.iterdir()):
            if not prof.is_dir():
                continue
            ensure_safe_path(target, prof)
            for cname in ('config.yaml', 'config.archived.yaml', 'config.deleting.yaml'):
                cpath = prof / cname
                if cpath.is_file():
                    add_cfg_locks(cpath, prof)

    for pattern in ('database/*.lock', 'data/*.lock', 'data/profiles/*/database/*.lock', 'profiles/*/database/*.lock'):
        for lp in target.glob(pattern):
            paths.append(lp)

    unique = {}
    for p in paths:
        ensure_safe_path(target, p)
        key = os.path.normcase(str(p.absolute()))
        unique[key] = p.absolute()

    master_key = os.path.normcase(str((target / 'data' / 'master.lock').absolute()))
    ordered = []
    if master_key in unique:
        ordered.append(unique.pop(master_key))
    for k in sorted(unique):
        ordered.append(unique[k])
    return ordered


@contextmanager
def acquire_target_locks(target: Path, *, probe_only: bool = False):
    """Acquire and hold all ClipForge locks in consistent order across the operation."""
    target = target.resolve()
    ensure_safe_path(target, target)
    lock_mod = load_target_locking(target)
    detect_active_processes(target)
    lock_paths = collect_lock_paths(target)

    # Probe shared OS-user render lock safely even when shared_processing.lock is absent on disk.
    try:
        render_lock = lock_mod.resource_path()
    except OSError as exc:
        raise RuntimeError(f'Cannot resolve shared render lock path: {exc}') from exc

    if probe_only:
        for lp in lock_paths:
            if not lp.exists():
                continue
            lk = lock_mod.ApplicationLock(lp)
            if not lk.acquire():
                raise RuntimeError(f'Active ClipForge process holds lock {lp}; stop workers/dashboards before upgrading.')
            lk.release()
        shared_lp = target / 'data' / 'shared_processing.lock'
        if not shared_lp.exists() and render_lock.exists():
            rlk = lock_mod.ApplicationLock(render_lock)
            if not rlk.acquire():
                raise RuntimeError(f'Active ClipForge render holds shared lock {render_lock}.')
            rlk.release()
        yield
        return

    with ExitStack() as stack:
        for lp in lock_paths:
            lk = lock_mod.ApplicationLock(lp)
            if not lk.acquire():
                raise RuntimeError(f'Active ClipForge process holds lock {lp}; stop workers/dashboards before upgrading.')
            stack.callback(lk.release)
        yield


def validate_manifest(package_dir: Path) -> dict:
    manifest_path = package_dir / 'MANIFEST_V206.json'
    if not manifest_path.is_file():
        raise FileNotFoundError(f'Missing upgrade manifest: {manifest_path}')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    files = manifest.get('files', {})
    payload_dir = package_dir / 'payload'
    if not isinstance(files, dict) or not files or not payload_dir.is_dir():
        raise ValueError('Invalid or incomplete V2.0.6 upgrade package manifest')
    actual = set()
    for p in payload_dir.rglob('*'):
        if p.is_symlink():
            raise ValueError(f'Symlink refused in upgrade payload: {p}')
        if p.is_file():
            actual.add(p.relative_to(payload_dir).as_posix())
    expected = set(files.keys())
    if actual != expected:
        raise ValueError(
            f'Payload mismatch: extra={sorted(actual - expected)}, missing={sorted(expected - actual)}'
        )
    for rel, meta in sorted(files.items()):
        validate_rel_path(rel)
        if meta.get('status') not in ('modified', 'added'):
            raise ValueError(f'Invalid status in manifest for {rel}: {meta.get("status")!r}')
        if meta.get('status') == 'modified' and not meta.get('baseline_sha256'):
            raise ValueError(f'Manifest missing baseline_sha256 for modified file {rel}')
        src = payload_dir / rel
        digest = sha256_file(src)
        if digest != meta['sha256'] or src.stat().st_size != meta['size']:
            raise ValueError(f'SHA-256 or size verification failed for payload/{rel}')
    return manifest


def verify_target_baseline(target: Path, manifest: dict) -> dict:
    """Verify target matches verified V2.0.5 baseline or identical V2.0.6 state."""
    files = manifest['files']
    classifications = {}
    errors = []
    for rel, meta in sorted(files.items()):
        validate_rel_path(rel)
        dest = target / rel
        ensure_safe_path(target, dest)
        status = meta['status']
        baseline = meta.get('baseline_sha256')
        expected = meta['sha256']
        if status == 'modified':
            if dest.is_symlink():
                errors.append(f'{rel} (symlink)')
            elif not dest.exists():
                errors.append(f'{rel} (missing required V2.0.5 baseline file)')
            elif not dest.is_file():
                errors.append(f'{rel} (not a regular file)')
            else:
                cur = sha256_file(dest)
                if cur == baseline:
                    classifications[rel] = 'UPDATE (V2.0.5 -> V2.0.6)'
                elif cur == expected:
                    classifications[rel] = 'ALREADY V2.0.6'
                else:
                    errors.append(f'{rel} (modified locally: got {cur[:12]}, expected V2.0.5 {baseline[:12]} or V2.0.6 {expected[:12]})')
        else:
            if dest.exists() or dest.is_symlink():
                if dest.is_symlink() or not dest.is_file():
                    errors.append(f'{rel} (unexpected symlink/non-file collision)')
                else:
                    cur = sha256_file(dest)
                    if cur == expected:
                        classifications[rel] = 'ALREADY V2.0.6'
                    else:
                        errors.append(f'{rel} (unexpected file exists: got {cur[:12]}, expected V2.0.6 {expected[:12]})')
            else:
                classifications[rel] = 'NEW (ADD)'
    if errors:
        preview = '; '.join(errors[:8])
        more = f' (+{len(errors) - 8} more)' if len(errors) > 8 else ''
        raise ValueError(f'Baseline verification failed; refusing to overwrite unexpected modifications or incomplete installation: {preview}{more}')
    return classifications


def _validate_backup_dir(target: Path, backup_dir: Path, force: bool, interrupted_install: bool) -> dict:
    ensure_safe_path(backup_dir, backup_dir)
    for root_dir, dirs, fnames in os.walk(backup_dir, followlinks=False):
        for name in dirs + fnames:
            item = Path(root_dir) / name
            if item.is_symlink() or (getattr(item.lstat(), 'st_file_attributes', 0) & 0x400):
                raise ValueError(f'Unsafe link or reparse point inside backup directory: {item}')

    manifest_file = backup_dir / 'backup_manifest.json'
    if not manifest_file.is_file():
        raise FileNotFoundError(f'Missing backup manifest: {manifest_file}')
    bmanifest = json.loads(manifest_file.read_text(encoding='utf-8'))
    if not isinstance(bmanifest, dict) or not isinstance(bmanifest.get('backed_up'), dict) or not isinstance(bmanifest.get('added_files'), list):
        raise ValueError('Malformed backup_manifest.json')
    recorded_target = bmanifest.get('target')
    if not recorded_target:
        raise ValueError('Backup manifest missing bound target path')
    if os.path.normcase(str(Path(recorded_target).resolve())) != os.path.normcase(str(target.resolve())):
        raise ValueError(f'Backup belongs to a different installation ({recorded_target}), refusing rollback on {target}.')

    files_dir = backup_dir / 'files'
    if not files_dir.is_dir():
        raise ValueError(f'Missing backup files directory: {files_dir}')

    backed_up = bmanifest['backed_up']
    added_files = bmanifest['added_files']
    expected_post = bmanifest.get('post_install_sha256') or bmanifest.get('expected_post_sha256') or {}

    actual_backup_rels = {
        p.relative_to(files_dir).as_posix()
        for p in files_dir.rglob('*')
        if p.is_file()
    }
    if actual_backup_rels != set(backed_up.keys()):
        raise ValueError('Backup files directory does not match backup_manifest.json entries.')

    for rel, old_sha in sorted(backed_up.items()):
        validate_rel_path(rel)
        bfile = files_dir / rel
        ensure_safe_path(files_dir, bfile)
        if not bfile.is_file() or sha256_file(bfile) != old_sha:
            raise ValueError(f'Backup integrity check failed for {rel}')
        dest = target / rel
        ensure_safe_path(target, dest)
        if dest.exists() and not dest.is_file():
            raise ValueError(f'Unsafe destination for rollback restore: {rel}')
        if not interrupted_install and not force and bmanifest.get('upgrade_completed') and dest.exists():
            cur = sha256_file(dest)
            exp = expected_post.get(rel)
            if cur != old_sha and (exp is None or cur != exp):
                raise ValueError(
                    f'Post-upgrade modification detected in {rel}; refusing rollback to avoid overwriting newer edits (pass --force-rollback to override).'
                )

    for rel in sorted(added_files):
        validate_rel_path(rel)
        if rel in backed_up:
            raise ValueError(f'Invalid backup manifest: {rel} listed in both backed_up and added_files')
        dest = target / rel
        ensure_safe_path(target, dest)
        if not interrupted_install and not force and bmanifest.get('upgrade_completed') and dest.exists():
            cur = sha256_file(dest)
            exp = expected_post.get(rel)
            if exp is not None and cur != exp:
                raise ValueError(
                    f'Post-upgrade modification detected in added file {rel}; refusing deletion (pass --force-rollback to override).'
                )

    return bmanifest


def run_rollback(
    target: Path,
    backup_dir: Path,
    dry_run: bool = False,
    *,
    force: bool = False,
    already_locked: bool = False,
    _interrupted_install: bool = False,
):
    target = target.resolve()
    backup_dir = backup_dir.resolve()
    if not (target / 'clipforge.py').is_file():
        raise ValueError(f'Invalid ClipForge target directory: {target}')
    lock_ctx = nullcontext() if already_locked else acquire_target_locks(target, probe_only=dry_run)
    with lock_ctx:
        bmanifest = _validate_backup_dir(target, backup_dir, force=force, interrupted_install=_interrupted_install)
        files_dir = backup_dir / 'files'
        restored = 0
        removed = 0
        for rel in sorted(bmanifest['backed_up']):
            bfile = files_dir / rel
            dest = target / rel
            if dry_run:
                print(f'[DRY-RUN ROLLBACK] RESTORE {rel}')
            else:
                atomic_write_bytes(dest, bfile.read_bytes())
                if sha256_file(dest) != bmanifest['backed_up'][rel]:
                    raise RuntimeError(f'Post-rollback hash mismatch for {rel}')
            restored += 1
        for rel in sorted(bmanifest['added_files']):
            dest = target / rel
            if dry_run:
                print(f'[DRY-RUN ROLLBACK] REMOVE  {rel}')
            elif dest.exists():
                dest.unlink()
            removed += 1
        mode = 'DRY-RUN ' if dry_run else ''
        print(f'[OK] {mode}Rollback complete: {restored} restored, {removed} added files removed.')


def run_install(package_dir: Path, target: Path, dry_run: bool = False, *, _fault_hook=None):
    manifest = validate_manifest(package_dir)
    target = target.resolve()
    for req in ('clipforge.py', 'requirements.txt', 'pipeline'):
        if not (target / req).exists():
            raise ValueError(f'Target is not a complete ClipForge installation (missing {req}): {target}')

    with acquire_target_locks(target, probe_only=dry_run):
        classifications = verify_target_baseline(target, manifest)
        payload_dir = package_dir / 'payload'
        files = manifest['files']
        overwrite = [rel for rel in sorted(files) if (target / rel).exists()]
        added = [rel for rel in sorted(files) if not (target / rel).exists()]

        if dry_run:
            print(f'[DRY-RUN] Verified {len(files)} payload files against SHA-256 manifest.')
            print(f'[DRY-RUN] Baseline verified ({manifest.get("baseline_version", "2.0.5")} / {manifest.get("baseline_commit", "")}).')
            print(f'[DRY-RUN] Target: {target}')
            print(f'[DRY-RUN] Existing files: {len(overwrite)}, new files: {len(added)}')
            for rel in sorted(files):
                print(f'  {classifications[rel]:26s} {rel} ({files[rel]["sha256"][:12]})')
            print('[DRY-RUN] Protected directories/files (config.yaml, sources.yaml, credentials/, database/, data/, logs/, output/, .venv/) untouched.')
            return None

        stamp = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
        backup_dir = target / '_backups' / f'v205_to_v206_{stamp}_{uuid.uuid4().hex[:6]}'
        files_dir = backup_dir / 'files'
        files_dir.mkdir(parents=True, exist_ok=False)
        backed_up = {}
        for rel in overwrite:
            src = target / rel
            bdest = files_dir / rel
            bdest.parent.mkdir(parents=True, exist_ok=True)
            data = src.read_bytes()
            bdest.write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            if sha256_file(bdest) != digest:
                raise RuntimeError(f'Backup write verification failed for {rel}')
            backed_up[rel] = digest

        expected_post = {rel: meta['sha256'] for rel, meta in files.items()}
        bmanifest = {
            'format_version': 2,
            'created_at': datetime.now(timezone.utc).isoformat(),
            'target': str(target),
            'from_version': manifest.get('baseline_version', '2.0.5'),
            'to_version': manifest.get('version', '2.0.6'),
            'upgrade_completed': False,
            'backed_up': backed_up,
            'added_files': added,
            'expected_post_sha256': expected_post,
        }
        manifest_file = backup_dir / 'backup_manifest.json'
        atomic_write_bytes(manifest_file, json.dumps(bmanifest, indent=2).encode('utf-8'))
        rollback_doc = package_dir / 'ROLLBACK.md'
        if rollback_doc.is_file():
            atomic_write_bytes(backup_dir / 'ROLLBACK.md', rollback_doc.read_bytes())

        try:
            for rel, meta in sorted(files.items()):
                if _fault_hook is not None:
                    _fault_hook(rel)
                dest = target / rel
                atomic_write_bytes(dest, (payload_dir / rel).read_bytes())
                if sha256_file(dest) != meta['sha256']:
                    raise RuntimeError(f'Post-write verification failed for {rel}')
                if rel.endswith('.py'):
                    compile(dest.read_bytes(), str(dest), 'exec')
        except BaseException:
            print('[ERROR] Installation failed; rolling back automatically under active locks...', file=sys.stderr)
            run_rollback(target, backup_dir, dry_run=False, force=True, already_locked=True, _interrupted_install=True)
            raise

        bmanifest['upgrade_completed'] = True
        bmanifest['post_install_sha256'] = expected_post
        atomic_write_bytes(manifest_file, json.dumps(bmanifest, indent=2).encode('utf-8'))

        print(f'[OK] ClipForge V2.0.6 upgrade applied cleanly ({len(overwrite)} updated, {len(added)} new).')
        print(f'[OK] Pre-upgrade backup saved at: {backup_dir}')
        print('[OK] All user configs, OAuth tokens, SQLite databases, and media were preserved untouched.')
        return backup_dir


def main(argv=None):
    p = argparse.ArgumentParser(description='ClipForge V2.0.6 consolidated upgrade installer')
    p.add_argument('--target', type=Path, help='Path to existing ClipForge V2.0.5 directory')
    p.add_argument('--package', type=Path, default=PACKAGE_ROOT, help='Path to extracted upgrade package root')
    p.add_argument('--dry-run', action='store_true', help='Verify manifest, locks & baseline without modifying files')
    p.add_argument('--verify-only', action='store_true', help='Only verify package payload SHA-256 hashes and exit')
    p.add_argument('--rollback', type=Path, help='Rollback using specified backup directory under _backups/')
    p.add_argument('--force-rollback', action='store_true', help='Allow rollback even if files were modified after upgrade')
    args = p.parse_args(argv)
    pkg = args.package.resolve()
    if args.verify_only:
        manifest = validate_manifest(pkg)
        print(f'[OK] Verified {len(manifest["files"])} payload files in {pkg}.')
        return 0
    if not args.target:
        p.error('--target is required unless --verify-only is used')
    if args.rollback:
        run_rollback(args.target, args.rollback, dry_run=args.dry_run, force=args.force_rollback)
        return 0
    run_install(pkg, args.target, dry_run=args.dry_run)
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, SyntaxError) as exc:
        print(f'[FAILED] {exc}', file=sys.stderr)
        raise SystemExit(1)
