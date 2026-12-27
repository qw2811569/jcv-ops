#!/usr/bin/env python3
"""只在隔離測試與暫存檔工作；不啟動現役維運入口。"""
from pathlib import Path
import hashlib
import os
import py_compile
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent


def run(argv, cwd=ROOT):
    print('+ ' + ' '.join(map(str, argv)), flush=True)
    subprocess.run(argv, cwd=cwd, check=True,
                   env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})


def main():
    temporary_root = ROOT / '.tmp'
    if temporary_root.is_symlink():
        raise RuntimeError('checks temporary directory must stay in the checkout')
    temporary_root.mkdir(mode=0o700, exist_ok=True)
    counts = {'.py': 0, '.sh': 0, '.mjs': 0}
    with tempfile.TemporaryDirectory(prefix='jcv-ops-compile-') as directory:
        for path in sorted(ROOT.rglob('*')):
            relative = path.relative_to(ROOT)
            if any(part in {'.git', '.tmp', '.venv', 'node_modules', '__pycache__', '.agy-context', '.blameprompt'}
                   for part in relative.parts) or not path.is_file():
                continue
            if path.suffix == '.py':
                output = Path(directory) / (hashlib.sha256(str(relative).encode()).hexdigest() + '.pyc')
                py_compile.compile(str(path), cfile=str(output), doraise=True)
            elif path.suffix == '.sh':
                run(['bash', '-n', str(path)])
            elif path.suffix == '.mjs':
                run(['node', '--check', str(path)])
            else:
                continue
            counts[path.suffix] += 1
    print('Syntax PASS: ' + ', '.join(f'{key}={value}' for key, value in counts.items()), flush=True)
    run([sys.executable, '-B', str(ROOT / 'macbook-ci/test_daily_sync.py')])
    run([sys.executable, '-B', str(ROOT / 'macbook-monitors/test_macbook_monitors.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/tests/test_macmini.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/mount/test_mount.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/toolchains/test_toolchains.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/worker-tmpdir/test_worker_tmpdir.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/tool-cache/test_tool_cache.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/prod-watch/test_prod_watch.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/prod-watch/test_produce_check.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/prod-watch/test_band_check.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/prod-watch/test_feed_offload.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/prod-watch/test_deadman.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/cd-puller/validate_contract.py'),
         str(ROOT / 'deploy/cd.json'),
         '--registry', str(ROOT / 'macmini/cd-puller/registry.example.json'),
         '--json'])
    run([sys.executable, '-B', str(ROOT / 'macmini/prod-watch/test_release_cd.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/ha-pending/test_ha_pending.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/ha-pending/test_ops_prod_check.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/ha-pending/test_prod_versions_heartbeat.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/podcast-login/test_podcast_login.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/replay-gate/test_replay_gate.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/replay-gate/test_launchd_gate.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/drive-backup/test_drive_backup.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/drive-backup/test_compare_live.py')])
    run([sys.executable, '-B', str(ROOT / 'macmini/cd-puller/test_cd_puller.py')])
    with tempfile.TemporaryDirectory(prefix='jcv-ops-jobs-', dir=temporary_root) as jobs_tmp:
        isolated_env = {
            'HOME': jobs_tmp,
            'TMPDIR': jobs_tmp,
            'DRIVE_API_BASE': 'http://127.0.0.1:9',
            'GITHUB_API_BASE': 'http://127.0.0.1:9',
            'TELEGRAM_API_BASE': 'http://127.0.0.1:9',
            'PATH': os.environ.get('PATH', ''),
            'PYTHONDONTWRITEBYTECODE': '1',
        }
        print('+ env -i ... ' + str(ROOT / 'macmini/jobs/tests/test_jobs.py'), flush=True)
        subprocess.run([sys.executable, '-B', str(ROOT / 'macmini/jobs/tests/test_jobs.py')],
                       cwd=ROOT, check=True, env=isolated_env)
    run(['node', '--test', str(ROOT / 'scripts/test_workflow_rules.mjs')])
    run([sys.executable, '-B', str(ROOT / 'scripts/test_workflow_source.py')])
    run([sys.executable, '-B', str(ROOT / 'scripts/test_check_up_to_date.py')])
    run([sys.executable, '-B', str(ROOT / 'ci-control/test_ci_control.py')])
    run([sys.executable, '-B', str(ROOT / 'ci-control/test_public_lanes.py')])
    run([sys.executable, '-B', str(ROOT / 'ci-control/test_ops30_disable_ci_wake.py')])
    run([sys.executable, '-B', str(ROOT / 'ci-usage/test_hosted_month.py')])
    run([sys.executable, '-B', str(ROOT / 'ci-runner/test_manage.py')])
    run([sys.executable, '-B', str(ROOT / 'ci-runner/test_cleanup.py')])
    run([sys.executable, '-B', str(ROOT / 'ci-runner/test_drain.py')])
    run([sys.executable, '-B', str(ROOT / 'scripts/test_drift_check.py')])
    run([sys.executable, '-B', str(ROOT / 'tools/test_dev_boot.py')])
    run([sys.executable, '-B', str(ROOT / 'tools/public-guard/test_public_guard.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-carry/test_transport.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-carry/test_probe.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-carry/test_universe_removal.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-carry/test_control.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-carry/test_jc84.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-carry/test_jc93.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-carry/test_jc96.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-monitor/test_control.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-monitor/sender/test_control.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-ledger/test_pull_exports.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-backup/test_backup.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-backup/test_control.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-backup/test_macos.py')])
    run([sys.executable, '-B', str(ROOT / 'shared-context/shared-context.test.py')])
    run([sys.executable, '-B', str(ROOT / 'retention/test_retention.py')])
    # OPS-54：只用暫存內容 git、本地 bare remote 與 loopback 假服務，不碰正式內容／launchd／Funnel。
    run([sys.executable, '-B', str(ROOT / 'live-edit/tests/test_live_edit.py')])
    run([sys.executable, '-B', str(ROOT / 'live-edit/tests/test_public_router.py')])
    run([sys.executable, '-B', str(ROOT / 'live-edit/tests/test_deploy.py')])
    # 這些既有案例只用隔離 fixture；不跑需要現役 profile 的歷史驗收案例。
    run([sys.executable, '-B', '-m', 'unittest', '-v',
         'test_autosync.AtomicMirror',
         'test_autosync.RetryAndRefresh.test_failure_warning_retry_without_new_revision_then_clear',
         'test_autosync.RetryAndRefresh.test_authority_advances_during_transfer_retries_newest'],
        cwd=ROOT / 'autosync')
    run([sys.executable, '-B', str(ROOT / 'imap-ledger/test_export.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-ledger/test_control.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-ledger/test_stage.py'), 'RetainedCandidateBoundary'])
    run([sys.executable, '-B', str(ROOT / 'imap-ledger/test_transport.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-ledger/test_adoption_probe.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-ledger/test_release_plan.py')])
    run([sys.executable, '-B', str(ROOT / 'imap-ledger/test_cli.py'),
         'CandidateBindingBoundary', 'UnitConfigurationBoundary'])
    run([sys.executable, '-B', str(ROOT / 'imap-ledger/test_c09.py'),
         'ClientBoundary', 'PackageBoundary', 'WindowBoundary', 'LifecycleBoundary'])
    print('jcv-ops checks PASS', flush=True)


if __name__ == '__main__':
    main()
