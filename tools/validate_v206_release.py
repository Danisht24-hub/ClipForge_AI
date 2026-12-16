"""Standalone V2.0.6 release and source-integrity validator.

Verifies source manifests, 64+ regression suite enumeration, Creator Studio
dependencies, isolated fixture execution with explicit skip reporting,
fresh workspace provisioning, public-release restrictions, and private test
candidate ZIP generation (excluding all private data).
"""
import argparse
import hashlib
import importlib
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PRIVATE_PREFIXES = ('credentials/', 'data/', 'database/', 'logs/', 'output/', '.venv/', '_backups/', 'models/')
PRIVATE_NAMES = {'config.yaml', 'sources.yaml', 'workspace.account.json', 'workspace.erasing'}
PRIVATE_SUFFIXES = ('.db', '.sqlite', '.sqlite3', '.pem', '.key')


def validate_source_manifest(root: Path, manifest_path: Path = None) -> dict:
    from pipeline import workspace_setup as ws
    from tools import build_release_candidate as brc

    missing = []
    syntax_errors = []
    all_required = list(dict.fromkeys((*ws.REQUIRED, *brc.EXTRA)))
    for rel in all_required:
        p = root / rel
        if not p.is_file():
            missing.append(rel)
            continue
        if rel.endswith('.py'):
            try:
                compile(p.read_bytes(), rel, 'exec')
            except SyntaxError as exc:
                syntax_errors.append(f'{rel}: {exc}')

    ws.read_public_template(root)

    manifest_checked = None
    if manifest_path is not None:
        m = json.loads(manifest_path.read_text(encoding='utf-8'))
        files = m.get('files', {})
        payload_dir = manifest_path.parent / 'payload'
        if not files or not payload_dir.is_dir():
            raise ValueError('Invalid MANIFEST_V206.json or payload directory')
        for rel, meta in files.items():
            f = payload_dir / rel
            if not f.is_file() or hashlib.sha256(f.read_bytes()).hexdigest() != meta['sha256']:
                raise ValueError(f'Upgrade manifest payload mismatch for {rel}')
        manifest_checked = len(files)

    if missing or syntax_errors:
        raise ValueError(f'Source manifest check failed: missing={missing}, syntax={syntax_errors}')
    return {
        'required_count': len(ws.REQUIRED),
        'candidate_files_count': len(all_required),
        'upgrade_manifest_files': manifest_checked,
        'template_blob_verified': True,
    }


def validate_regression_enumeration(root: Path) -> dict:
    from tests import run_regression as rr

    suites = list(rr.SUITES)
    if len(suites) < 64:
        raise ValueError(f'Expected at least 64 regression suites, found {len(suites)}')
    if len(set(suites)) != len(suites):
        raise ValueError('Duplicate entries in tests/run_regression.py SUITES')
    if 'test_v206_stability_repair.py' not in suites:
        raise ValueError('V2.0.6 stability suite test_v206_stability_repair.py missing from SUITES')
    missing = [s for s in suites if not (root / 'tests' / s).is_file()]
    if missing:
        raise ValueError(f'Missing regression suites on disk: {missing}')
    return {
        'total_suites': len(suites),
        'v206_suite_present': True,
        'all_suites_present': True,
    }


def validate_dependencies(root: Path) -> dict:
    req = (root / 'requirements.txt').read_text(encoding='utf-8')
    creator_req = (root / 'requirements-creator.txt').read_text(encoding='utf-8')
    if '-r requirements-creator.txt' not in req:
        raise ValueError('requirements.txt does not include -r requirements-creator.txt')
    for pkg in ('python-multipart', 'Pillow'):
        if pkg.lower() not in creator_req.lower():
            raise ValueError(f'requirements-creator.txt missing required package: {pkg}')

    checks = {
        'yaml': 'yaml',
        'multipart': 'python_multipart',
        'PIL.Image': 'Pillow',
        'numpy': 'numpy',
        'scipy': 'scipy',
        'cv2': 'opencv-python',
        'faster_whisper': 'faster-whisper',
        'ctranslate2': 'ctranslate2',
        'yt_dlp': 'yt-dlp',
        'googleapiclient': 'google-api-python-client',
        'google_auth_oauthlib': 'google-auth-oauthlib',
        'soundfile': 'soundfile',
        'librosa': 'librosa',
        'scenedetect': 'scenedetect',
        'sklearn': 'scikit-learn',
    }
    imported = {}
    missing_imports = []
    for mod_name, label in checks.items():
        if mod_name == 'multipart':
            ok = importlib.util.find_spec('multipart') is not None or importlib.util.find_spec('python_multipart') is not None
        else:
            ok = importlib.util.find_spec(mod_name) is not None
        imported[label] = ok
        if not ok:
            missing_imports.append(label)

    ffmpeg_ok = shutil.which('ffmpeg') is not None and shutil.which('ffprobe') is not None
    if missing_imports:
        raise RuntimeError(f'Missing required Python dependencies: {missing_imports}')
    if not ffmpeg_ok:
        raise RuntimeError('ffmpeg or ffprobe not found on PATH')
    return {'python_dependencies': imported, 'ffmpeg_and_ffprobe': ffmpeg_ok}


def validate_provisioning_and_release_gates(root: Path) -> dict:
    from pipeline import workspace_setup as ws
    from pipeline.release_readiness import report
    from pipeline.release_guard import restricted, MARKER
    from tools.build_release_candidate import export

    readiness = report(root)
    if readiness.get('production_ready') is not False:
        raise ValueError('Application must NOT report production_ready=True')

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        provision_dir = base / 'provision_parent'
        provision_dir.mkdir()
        ws_path = ws.provision(
            root, provision_dir, 'validator', 'Validator-Pass-123!', 'UTC',
            min_free_bytes=min(20 * 1024**3, max(0, shutil.disk_usage(provision_dir).free - 64 * 1024**2)),
        )
        if not (ws_path / MARKER).is_file():
            raise ValueError('Provisioned workspace missing local-only restriction marker')
        if not restricted(ws_path):
            raise ValueError('Provisioned workspace failed restricted() guard')

        out_dir = base / 'export'
        out_dir.mkdir()
        zip_path = out_dir / 'candidate_test.zip'
        count = export(root, zip_path)
        with zipfile.ZipFile(zip_path) as z:
            names = set(z.namelist())
            leaks = [
                n for n in names
                if n.startswith(PRIVATE_PREFIXES) or n in PRIVATE_NAMES or n.lower().endswith(PRIVATE_SUFFIXES)
            ]
            if leaks:
                raise ValueError(f'Private files leaked into candidate export: {leaks}')
            if MARKER not in names:
                raise ValueError('Candidate archive missing CLIPFORGE_LOCAL_ONLY.txt')
            manifest = json.loads(z.read('SHA256_MANIFEST.json'))
            for fname, digest in manifest.items():
                if hashlib.sha256(z.read(fname)).hexdigest() != digest:
                    raise ValueError(f'Candidate archive hash mismatch for {fname}')
    return {
        'public_release_ready': False,
        'fresh_workspace_provisioned': True,
        'private_candidate_files': count,
        'private_data_leaks': 0,
    }


def run_regression_suite(root: Path, strict: bool = False) -> dict:
    cmd = [sys.executable, str(root / 'tests' / 'run_regression.py')]
    if strict:
        cmd.append('--strict')
    proc = subprocess.run(
        cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding='utf-8', errors='replace', timeout=1800,
    )
    out = proc.stdout or ''
    summary = {'returncode': proc.returncode, 'strict': strict}
    for line in out.splitlines():
        if 'Passed without skips' in line or 'Passed with skips' in line or 'Failed' in line or 'Skipped breakdown' in line:
            summary.setdefault('lines', []).append(line.strip())
    if proc.returncode != 0:
        raise RuntimeError(f'Regression execution failed (exit={proc.returncode}):\n' + '\n'.join(out.splitlines()[-40:]))
    return summary


def validate_release(root: Path, *, manifest_path: Path = None, run_tests: bool = False, strict: bool = False) -> dict:
    root = root.resolve()
    result = {
        'version': '2.0.6',
        'public_release_ready': False,
        'source_manifest': validate_source_manifest(root, manifest_path),
        'regression_enumeration': validate_regression_enumeration(root),
        'dependencies': validate_dependencies(root),
        'provisioning_and_candidate': validate_provisioning_and_release_gates(root),
    }
    if run_tests:
        result['regression_execution'] = run_regression_suite(root, strict=strict)
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project', type=Path, default=ROOT)
    p.add_argument('--manifest', type=Path, help='Optional path to MANIFEST_V206.json in upgrade package')
    p.add_argument('--run-regression', action='store_true', help='Execute full 64+ regression suite')
    p.add_argument('--strict', action='store_true', help='Fail if any regression check is skipped')
    p.add_argument('--json', action='store_true')
    args = p.parse_args(argv)
    report_data = validate_release(args.project, manifest_path=args.manifest, run_tests=args.run_regression, strict=args.strict)
    if args.json:
        print(json.dumps(report_data, indent=2))
    else:
        print('[OK] V2.0.6 Release Validator passed offline checks.')
        print('  Suites enumerated   :', report_data['regression_enumeration']['total_suites'])
        print('  Candidate files     :', report_data['provisioning_and_candidate']['private_candidate_files'])
        print('  Public release ready:', report_data['public_release_ready'])
        if 'regression_execution' in report_data:
            for line in report_data['regression_execution'].get('lines', []):
                print(' ', line)
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f'[FAILED] {exc}', file=sys.stderr)
        raise SystemExit(1)
