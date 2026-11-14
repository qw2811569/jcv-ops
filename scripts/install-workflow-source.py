#!/usr/bin/env python3
"""只匯出已提交的 jcv-ops 規則並切換開發機設定；不安裝舊派工 CLI。"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent
CONFIG = Path.home() / '.config/jcv-workflow/installation.json'
EXPORTS = (
    'workflow/AGENTS.shared.md', 'workflow/review-policy.md',
    'workflow/source-files.tsv', 'workflow/README.md',
    'scripts/sync-work-order-rules.mjs', 'scripts/audit-workflow-rules.mjs',
    'scripts/install-workflow-source.py',
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def no_symlinks(file):
    for item in (file, *file.parents):
        if item.is_symlink():
            raise ValueError(f'symlink_refused:{item}')


def atomic(file, data, mode=0o600):
    no_symlinks(file)
    fd, temp = tempfile.mkstemp(prefix='.workflow-source-', dir=file.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, file)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()


@contextmanager
def lock(config):
    no_symlinks(config)
    lockfile = config.parent / '.workflow-source.lock'
    no_symlinks(lockfile)
    with lockfile.open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def committed_payload(repo):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(repo), *args])
    commit = git('rev-parse', 'HEAD').decode().strip()
    files = {}
    for name in EXPORTS:
        no_symlinks(repo / name)
        files[name] = git('show', f'{commit}:{name}')
        if (repo / name).read_bytes() != files[name]:
            raise ValueError(f'uncommitted_source:{name}')
    return commit, files


def audit(root, entries=None, installation=None):
    argv = ['node', str(root / 'scripts/audit-workflow-rules.mjs')]
    argv += ['--installation', str(installation)] if installation else ['--root', str(root)]
    if entries is not None:
        if not entries:
            raise ValueError('entries_required')
        argv += list(map(str, entries))
    result = subprocess.run(argv, capture_output=True, text=True, check=False)
    report = json.loads(result.stdout)
    if result.returncode or not report['pass']:
        raise ValueError('rule_audit_failed:' + json.dumps(report['errors'], ensure_ascii=False))
    return report


def development_only():
    if socket.gethostname().split('.')[0] != 'jcv-code-dev':
        raise ValueError('development_host_required')


def install(repo=ROOT, config=CONFIG, *, apply=False, expected_config_sha=None, entries=None):
    repo, config = Path(repo).absolute(), Path(config).absolute()
    no_symlinks(config)
    before = config.read_bytes()
    old = json.loads(before)
    if not isinstance(old.get('sourceRoot'), str) or not Path(old['sourceRoot']).is_absolute():
        raise ValueError('invalid_installation_source_root')
    commit, files = committed_payload(repo)
    verified = audit(repo, entries)
    release = config.parent / 'sources/jcv-ops' / commit
    after = encoded({**old, 'sourceRoot': str(release), 'ruleSha256': verified['ruleSha256']})
    report = dict(pass_=True, applied=False, sourceCommit=commit,
                  sourceRoot=str(release), previousSourceRoot=old['sourceRoot'],
                  beforeSha256=digest(before), afterSha256=digest(after),
                  ruleSha256=verified['ruleSha256'])
    if not apply:
        return report
    development_only()
    if expected_config_sha != digest(before):
        raise ValueError('expected_config_sha_mismatch')
    with lock(config):
        if config.read_bytes() != before:
            raise ValueError('concurrent_installation_edit')
        no_symlinks(release)
        release.parent.mkdir(parents=True, exist_ok=True)
        if not release.exists():
            with tempfile.TemporaryDirectory(prefix='.candidate-', dir=release.parent) as temporary:
                candidate = Path(temporary) / commit
                candidate.mkdir()
                for name, data in files.items():
                    dest = candidate / name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(data)
                audit(candidate, entries)
                os.rename(candidate, release)
        actual = {str(file.relative_to(release)) for file in release.rglob('*') if not file.is_dir()}
        if actual != set(files):
            raise ValueError('existing_release_files_drift')
        for name, data in files.items():
            no_symlinks(release / name)
            if (release / name).read_bytes() != data:
                raise ValueError(f'existing_release_drift:{name}')
        audit(release, entries)
        if before == after:
            report['unchanged'] = True
            return report
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
        backup = config.parent / 'backups' / f'workflow-source-{stamp}-{os.getpid()}'
        no_symlinks(backup)
        backup.mkdir(parents=True, mode=0o700)
        atomic(backup / 'installation.json', before)
        receipt = {**report, 'config': str(config), 'backup': str(backup / 'installation.json'),
                   'createdAt': stamp, 'state': 'prepared', 'auditBefore': verified,
                   'exportSha256': {name: digest(data) for name, data in files.items()}}
        receipt_file = backup / 'switch.json'
        atomic(receipt_file, encoded(receipt))
        if config.read_bytes() != before:
            raise ValueError('concurrent_installation_edit')
        try:
            atomic(config, after, config.stat().st_mode & 0o777)
            if config.read_bytes() != after:
                raise ValueError('installation_readback_mismatch')
            verified_after = audit(release, entries, installation=config)
            if verified_after['entries'] != verified['entries']:
                raise ValueError('consumer_changed_during_switch')
            receipt.update(state='installed', applied=True, auditAfter=verified_after)
            atomic(receipt_file, encoded(receipt))
        except Exception:
            if config.read_bytes() == after:
                atomic(config, before, config.stat().st_mode & 0o777)
                receipt['state'] = 'rolled_back'
            else:
                receipt['state'] = 'failed_concurrent_edit'
            atomic(receipt_file, encoded(receipt))
            raise
        report.update(applied=True, receipt=str(receipt_file))
    return report


def restore(receipt_file, *, apply=False):
    receipt_file = Path(receipt_file).absolute()
    no_symlinks(receipt_file)
    receipt = json.loads(receipt_file.read_bytes())
    if receipt['state'] != 'installed':
        raise ValueError('installed_receipt_required')
    config, backup = Path(receipt['config']), Path(receipt['backup'])
    no_symlinks(config)
    no_symlinks(backup)
    original = backup.read_bytes()
    if digest(original) != receipt['beforeSha256']:
        raise ValueError('backup_drift')
    if digest(config.read_bytes()) != receipt['afterSha256']:
        raise ValueError('restore_concurrent_edit')
    if apply:
        development_only()
        with lock(config):
            if digest(config.read_bytes()) != receipt['afterSha256']:
                raise ValueError('restore_concurrent_edit')
            atomic(config, original, config.stat().st_mode & 0o777)
    return {'pass_': True, 'restored': apply, 'configSha256': digest(original)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=ROOT)
    parser.add_argument('--config', type=Path, default=CONFIG)
    parser.add_argument('--expected-config-sha')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--restore', type=Path)
    args = parser.parse_args()
    try:
        result = restore(args.restore, apply=args.apply) if args.restore else install(
            args.repo, args.config, apply=args.apply, expected_config_sha=args.expected_config_sha)
        result['pass'] = result.pop('pass_')
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except Exception as error:
        print(json.dumps({'pass': False, 'error': str(error)}, ensure_ascii=False))
        raise SystemExit(1)


if __name__ == '__main__':
    main()
