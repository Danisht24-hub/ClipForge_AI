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
    'test_phase23_30.py', 'test_creator_studio.py', 'test_creator_polish.py', 'test_creator_pro.py', 'test_automation_preview.py', 'test_public_mode.py', 'test_lifecycle.py', 'test_backfill.py', 'test_phase31.py', 'test_automatic_layout.py', 'test_v12.py', 'test_dashboard_ux.py', 'test_studio_upgrade.py', 'test_channel_connection.py', 'test_v13_laptop.py', 'test_visual_quality_hotfix.py', 'test_lowlight_quality.py', 'test_youtube_schedule_status.py', 'test_continuous_flow.py', 'test_stability_retention.py', 'test_v14_stability_audit.py', 'test_long_transcription.py', 'test_storage_recovery_v142.py', 'test_review_upload_separation.py', 'test_v15_dashboard_actions.py', 'test_v152_channel_lifecycle.py', 'test_v153_source_transfer.py', 'test_v154_shared_source.py', 'test_v161_oauth_lifecycle.py', 'test_v162_privacy_controls.py', 'test_v165_token_storage.py', 'test_v165b_privacy_consent.py', 'test_v165c_local_source.py', 'test_v165d_privacy_revocation.py', 'test_v165e_api_retention.py', 'test_v165_combined_compliance.py', 'test_v166_release_readiness.py', 'test_v17_workspaces.py', 'test_v18_workspace_management.py', 'test_v19_ui.py', 'test_v110_release.py', 'test_v2_consolidated.py', 'test_v2_linux_profiles.py', 'test_v2_windows_repair.py', 'test_v2_windows_final.py', 'test_v2_oauth_provision.py', 'test_v2_private_sources.py',
]

def main():
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONUTF8="1", PYTHONIOENCODING="utf-8:backslashreplace")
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
