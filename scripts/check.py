#!/usr/bin/env python3
"""只在隔離測試與暫存檔工作；不啟動現役維運入口。"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import py_compile
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent

CD_PULLER_NAME = 'macmini/cd-puller/test_cd_puller.py'
CD_PULLER_SHARD_ENV = 'CD_PULLER_SHARD'
CD_PULLER_SHARDS = 4
DEFAULT_ESTIMATED_SECONDS = 5
_PART_RE = re.compile(r'^[1-9]\d*/[1-9]\d*$')

# Legacy test files intentionally not executed by scripts/check.py.
EXCLUDED_TESTS = (
    'imap-monitor/macos/test_reader_boundary.py',
    'imap-monitor/macos/test_reader_launch.py',
    'imap-monitor/macos/test_reader_service.py',
    'imap-monitor/sender/offline.test.mjs',
    'macbook-ci/test_setup_vm.py',
    'macbook-pilot/tests/test_pilot.py',
    'maintenance/shared-context-slim-20261029/autosync/test_autosync.py',
    'maintenance/shared-context-slim-20261029/test_detail_mirror.py',
    'maintenance/shared-context-slim-20261029/test_slim.py',
)

# Approximate Python 3.9 wall-clock durations (seconds) used for greedy LPT balancing.
# Any unlisted test file automatically uses DEFAULT_ESTIMATED_SECONDS.
ESTIMATED_SECONDS = {
    CD_PULLER_NAME: 399,
    'imap-backup/test_macos.py': 250,
    'macmini/prod-watch/test_prod_watch.py': 116,
    'macmini/ha-pending/test_ops_prod_check.py': 25,
    'ci-runner/test_manage.py': 20,
    'macmini/prod-watch/test_produce_check.py': 20,
    'macmini/ha-pending/test_ha_pending.py': 20,
    'macmini/podcast-login/test_podcast_login.py': 20,
    'macmini/drive-backup/test_drive_backup.py': 20,
    'live-edit/tests/test_live_edit.py': 20,
    'imap-ledger/test_control.py': 20,
    'imap-backup/test_control.py': 20,
    'imap-monitor/test_control.py': 15,
    'syntax': 5,
}


@dataclass(frozen=True)
class CheckCommand:
    name: str
    argv: tuple[str, ...] = ()
    cwd: Path = ROOT
    env_overrides: tuple[tuple[str, str], ...] = ()
    isolated_jobs_env: bool = False
    kind: str = 'cmd'
    weight: float | None = None


def parse_part_spec(raw: str) -> tuple[int, int]:
    """Parse a 1-based partition spec 'i/n' with strict positive integers."""
    if not isinstance(raw, str) or not _PART_RE.fullmatch(raw):
        raise ValueError(f"invalid --part value {raw!r}; expected 'i/n' with 1 <= i <= n")
    idx_str, count_str = raw.split('/', 1)
    part_index = int(idx_str)
    part_count = int(count_str)
    if part_index > part_count:
        raise ValueError(f"invalid --part value {raw!r}; index {part_index} exceeds count {part_count}")
    return part_index, part_count


def _py(rel: str, *extra: str, python: str = sys.executable) -> CheckCommand:
    return CheckCommand(name=rel, argv=(python, '-B', str(ROOT / rel), *extra))


def build_commands(python: str = sys.executable) -> list[CheckCommand]:
    return [
        CheckCommand(name='syntax', kind='syntax'),
        _py('macbook-ci/test_daily_sync.py', python=python),
        _py('macbook-monitors/test_macbook_monitors.py', python=python),
        _py('macmini/tests/test_macmini.py', python=python),
        _py('macmini/mount/test_mount.py', python=python),
        _py('macmini/toolchains/test_toolchains.py', python=python),
        _py('macmini/worker-tmpdir/test_worker_tmpdir.py', python=python),
        _py('macmini/tool-cache/test_tool_cache.py', python=python),
        _py('macmini/prod-watch/test_prod_watch.py', python=python),
        _py('macmini/prod-watch/test_produce_check.py', python=python),
        _py('macmini/prod-watch/test_band_check.py', python=python),
        _py('macmini/prod-watch/test_feed_offload.py', python=python),
        _py('macmini/prod-watch/test_deadman.py', python=python),
        _py(
            'macmini/cd-puller/validate_contract.py',
            str(ROOT / 'deploy/cd.json'),
            '--registry',
            str(ROOT / 'macmini/cd-puller/registry.example.json'),
            '--json',
            python=python,
        ),
        _py('macmini/prod-watch/test_release_cd.py', python=python),
        _py('macmini/ha-pending/test_ha_pending.py', python=python),
        _py('macmini/ha-pending/test_ops_prod_check.py', python=python),
        _py('macmini/ha-pending/test_prod_versions_heartbeat.py', python=python),
        _py('macmini/podcast-login/test_podcast_login.py', python=python),
        _py('macmini/replay-gate/test_replay_gate.py', python=python),
        _py('macmini/replay-gate/test_launchd_gate.py', python=python),
        _py('macmini/drive-backup/test_drive_backup.py', python=python),
        _py('macmini/drive-backup/test_compare_live.py', python=python),
        _py(CD_PULLER_NAME, python=python),
        CheckCommand(
            name='macmini/jobs/tests/test_jobs.py',
            argv=(python, '-B', str(ROOT / 'macmini/jobs/tests/test_jobs.py')),
            isolated_jobs_env=True,
        ),
        CheckCommand(
            name='scripts/test_workflow_rules.mjs',
            argv=('node', '--test', str(ROOT / 'scripts/test_workflow_rules.mjs')),
        ),
        _py('scripts/test_workflow_source.py', python=python),
        _py('scripts/test_check_up_to_date.py', python=python),
        _py('scripts/test_check_parts.py', python=python),
        _py('scripts/test_check_gate.py', python=python),
        _py('ci-control/test_ci_control.py', python=python),
        _py('ci-control/test_public_lanes.py', python=python),
        _py('ci-control/test_ops30_disable_ci_wake.py', python=python),
        _py('ci-usage/test_hosted_month.py', python=python),
        _py('ci-runner/test_manage.py', python=python),
        _py('ci-runner/test_cleanup.py', python=python),
        _py('ci-runner/test_drain.py', python=python),
        _py('scripts/test_drift_check.py', python=python),
        _py('tools/test_dev_boot.py', python=python),
        _py('tools/public-guard/test_public_guard.py', python=python),
        _py('imap-carry/test_transport.py', python=python),
        _py('imap-carry/test_probe.py', python=python),
        _py('imap-carry/test_universe_removal.py', python=python),
        _py('imap-carry/test_control.py', python=python),
        _py('imap-carry/test_jc84.py', python=python),
        _py('imap-carry/test_jc93.py', python=python),
        _py('imap-carry/test_jc96.py', python=python),
        _py('imap-monitor/test_control.py', python=python),
        _py('imap-monitor/sender/test_control.py', python=python),
        _py('imap-ledger/test_pull_exports.py', python=python),
        _py('imap-backup/test_backup.py', python=python),
        _py('imap-backup/test_control.py', python=python),
        _py('imap-backup/test_macos.py', python=python),
        _py('shared-context/shared-context.test.py', python=python),
        _py('retention/test_retention.py', python=python),
        # OPS-54：只用暫存內容 git、本地 bare remote 與 loopback 假服務，不碰正式內容／launchd／Funnel。
        _py('live-edit/tests/test_live_edit.py', python=python),
        _py('live-edit/tests/test_public_router.py', python=python),
        _py('live-edit/tests/test_deploy.py', python=python),
        # 這些既有案例只用隔離 fixture；不跑需要現役 profile 的歷史驗收案例。
        CheckCommand(
            name='autosync/test_autosync.py',
            argv=(
                python,
                '-B',
                '-m',
                'unittest',
                '-v',
                'test_autosync.AtomicMirror',
                'test_autosync.RetryAndRefresh.test_failure_warning_retry_without_new_revision_then_clear',
                'test_autosync.RetryAndRefresh.test_authority_advances_during_transfer_retries_newest',
            ),
            cwd=ROOT / 'autosync',
        ),
        _py('imap-ledger/test_export.py', python=python),
        _py('imap-ledger/test_control.py', python=python),
        _py('imap-ledger/test_stage.py', 'RetainedCandidateBoundary', python=python),
        _py('imap-ledger/test_transport.py', python=python),
        _py('imap-ledger/test_adoption_probe.py', python=python),
        _py('imap-ledger/test_release_plan.py', python=python),
        _py(
            'imap-ledger/test_cli.py',
            'CandidateBindingBoundary',
            'UnitConfigurationBoundary',
            python=python,
        ),
        _py(
            'imap-ledger/test_c09.py',
            'ClientBoundary',
            'PackageBoundary',
            'WindowBoundary',
            'LifecycleBoundary',
            python=python,
        ),
    ]


def expand_sharded_commands(
    commands: list[CheckCommand],
    part_count: int,
    *,
    cd_puller_shards: int = CD_PULLER_SHARDS,
    weights=ESTIMATED_SECONDS,
) -> list[CheckCommand]:
    if part_count <= 1 or cd_puller_shards <= 1:
        return list(commands)
    shard_count = min(cd_puller_shards, part_count)
    shard_weight = weights.get(CD_PULLER_NAME, DEFAULT_ESTIMATED_SECONDS) / shard_count
    expanded: list[CheckCommand] = []
    for cmd in commands:
        if cmd.name == CD_PULLER_NAME:
            for shard_index in range(1, shard_count + 1):
                spec = f'{shard_index}/{shard_count}'
                expanded.append(
                    CheckCommand(
                        name=f'{CD_PULLER_NAME}#{spec}',
                        argv=cmd.argv,
                        cwd=cmd.cwd,
                        env_overrides=cmd.env_overrides + ((CD_PULLER_SHARD_ENV, spec),),
                        isolated_jobs_env=cmd.isolated_jobs_env,
                        kind=cmd.kind,
                        weight=shard_weight,
                    )
                )
        else:
            expanded.append(cmd)
    return expanded


def partition_commands(
    commands: list[CheckCommand],
    part_count: int,
    *,
    weights=ESTIMATED_SECONDS,
    default_weight: float = DEFAULT_ESTIMATED_SECONDS,
) -> list[list[CheckCommand]]:
    if part_count < 1:
        raise ValueError(f'part_count must be >= 1, got {part_count}')
    buckets: list[list[tuple[int, CheckCommand]]] = [[] for _ in range(part_count)]
    loads = [0.0 for _ in range(part_count)]

    indexed = []
    for original_index, cmd in enumerate(commands):
        est = cmd.weight if cmd.weight is not None else float(weights.get(cmd.name, default_weight))
        indexed.append((original_index, est, cmd))

    for original_index, est, cmd in sorted(indexed, key=lambda item: (-item[1], item[0])):
        target = min(range(part_count), key=lambda idx: (loads[idx], idx))
        buckets[target].append((original_index, cmd))
        loads[target] += est

    return [[cmd for _, cmd in sorted(bucket, key=lambda item: item[0])] for bucket in buckets]


def plan_commands(
    part: tuple[int, int] | None = None,
    *,
    python: str = sys.executable,
    cd_puller_shards: int = CD_PULLER_SHARDS,
) -> list[CheckCommand]:
    base = build_commands(python=python)
    if part is None:
        return base
    part_index, part_count = part
    if part_index < 1 or part_count < 1 or part_index > part_count:
        raise ValueError(f'invalid part {part_index}/{part_count}; expected 1 <= i <= n')
    expanded = expand_sharded_commands(base, part_count, cd_puller_shards=cd_puller_shards)
    return partition_commands(expanded, part_count)[part_index - 1]


def build_run_env(base_env, env_overrides=()) -> dict[str, str]:
    env = dict(base_env)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env.pop(CD_PULLER_SHARD_ENV, None)
    for key, value in env_overrides:
        env[key] = value
    return env


def run(argv, cwd=ROOT, env_overrides=()):
    prefix = ''.join(f'{k}={v} ' for k, v in env_overrides)
    print('+ ' + prefix + ' '.join(map(str, argv)), flush=True)
    env = build_run_env(os.environ, env_overrides)
    subprocess.run(argv, cwd=cwd, check=True, env=env)


def run_syntax_check() -> None:
    counts = {'.py': 0, '.sh': 0, '.mjs': 0}
    with tempfile.TemporaryDirectory(prefix='jcv-ops-compile-') as directory:
        for path in sorted(ROOT.rglob('*')):
            relative = path.relative_to(ROOT)
            if (
                any(
                    part in {'.git', '.tmp', '.venv', 'node_modules', '__pycache__', '.agy-context', '.blameprompt'}
                    for part in relative.parts
                )
                or not path.is_file()
            ):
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


def run_command(cmd: CheckCommand, temporary_root: Path) -> None:
    if cmd.kind == 'syntax':
        run_syntax_check()
        return
    if cmd.isolated_jobs_env:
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
            for key, value in cmd.env_overrides:
                isolated_env[key] = value
            print('+ env -i ... ' + str(ROOT / cmd.name), flush=True)
            subprocess.run(list(cmd.argv), cwd=cmd.cwd, check=True, env=isolated_env)
        return
    run(list(cmd.argv), cwd=cmd.cwd, env_overrides=cmd.env_overrides)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Run isolated jcv-ops checks.')
    parser.add_argument('--part', help='Run only partition i/n (e.g. 1/6).')
    parser.add_argument('--list-commands', action='store_true', help='Print planned commands and exit.')
    args = parser.parse_args(argv)

    part = None
    if args.part is not None:
        try:
            part = parse_part_spec(args.part)
        except ValueError as exc:
            print(f'ERROR: {exc}', file=sys.stderr)
            return 2

    planned = plan_commands(part)
    if args.list_commands:
        for cmd in planned:
            prefix = ' '.join(f'{k}={v}' for k, v in cmd.env_overrides)
            print(f'{prefix} {cmd.name}' if prefix else cmd.name)
        return 0

    temporary_root = ROOT / '.tmp'
    if temporary_root.is_symlink():
        raise RuntimeError('checks temporary directory must stay in the checkout')
    temporary_root.mkdir(mode=0o700, exist_ok=True)
    for cmd in planned:
        run_command(cmd, temporary_root)
    if part is None:
        print('jcv-ops checks PASS', flush=True)
    else:
        print(f'jcv-ops checks PASS (part {part[0]}/{part[1]})', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
