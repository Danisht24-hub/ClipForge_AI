"""Explicit offline regression allowlist; never discovers live diagnostics."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITES = [
    'test_source_config.py', 'test_source_registry.py', 'test_source_monitor.py',
    'test_source_retry.py', 'test_source_atomic.py', 'test_source_reevaluation.py',
    'test_source_retry_persistence.py', 'test_youtube_discovery.py',
    'test_processing_queue.py', 'test_phase19.py', 'test_phase20.py',
    'test_phase21.py', 'test_phase22.py', 'test_stabilization.py',
    'test_stabilization_integration.py', 'test_process_containment.py',
    'test_phase23_30.py', 'test_creator_studio.py', 'test_creator_polish.py', 'test_creator_pro.py', 'test_automation_preview.py', 'test_public_mode.py', 'test_lifecycle.py', 'test_backfill.py',
]

def main():
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    failed = []
    for name in SUITES:
        path = ROOT/'tests'/name
        print(f'\n=== {name} ===', flush=True)
        if not path.is_file():
            failed.append(name+' (missing)'); continue
        try:
            result = subprocess.run([sys.executable, str(path)], cwd=ROOT, env=env, timeout=180)
            if result.returncode: failed.append(name)
        except subprocess.TimeoutExpired:
            failed.append(name+' (timeout)')
    print(f'\n{len(SUITES)-len(failed)}/{len(SUITES)} suites exited successfully (platform skips reported above).')
    if failed: print('FAILED:', ', '.join(failed))
    return int(bool(failed))

if __name__ == '__main__': raise SystemExit(main())
