#!/usr/bin/env python3
"""Run ONLY by the owner on production via the documented O1 SSH command.

Creates one private backup under /opt/jcv-imap/backups. Never starts/stops a unit,
changes current, reads credential files, or writes site/data/configuration.
"""
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import urllib.request
import uuid
from zoneinfo import ZoneInfo

BASE = Path('/opt/jcv-imap')
DATA = Path('/var/lib/jcv-imap')
SITE = Path('/srv/jcv-imap/site')
OLD = '7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291'
MANIFEST = 'dd9852f1713cc4f44499971af98c3a7e0fd3b74e303829bb2c12cc083a033a78'
WRAPPER = '468947ede9902894537b2d50e0b78031f6f4cb97282ecf4cf6ae8a9d72def17f'
UNITS = ['jcv-imap.service', 'jcv-imap.timer', 'jcv-imap-watchdog.service',
         'jcv-imap-watchdog.timer', 'jcv-imap-rollback.service',
         'jcv-imap-ledger.service', 'jcv-imap-ledger.timer',
         'jcv-imap-ledger-export.service', 'jcv-imap-ledger-export.timer']
BACKUP_DIRECTORY = None


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


def read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        require(stat.S_ISREG(os.fstat(fd).st_mode), 'not_regular')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            return stream.read()
    finally:
        os.close(fd)


def digest(path):
    return hashlib.sha256(read(path)).hexdigest()


def metadata(path):
    req = urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/' + path,
                                 headers={'Metadata-Flavor': 'Google'})
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5).read().decode()


def show(unit, prop):
    result = subprocess.run(['systemctl', 'show', unit, '--value', '--property=' + prop],
                            capture_output=True, text=True, timeout=10, check=True)
    return result.stdout.strip()


def main():
    global BACKUP_DIRECTORY
    require(os.geteuid() == 0, 'root_required')
    require(metadata('instance/name') == 'jcv-dev' and metadata('project/project-id') == 'jcv-dev-joyce-20260605'
            and metadata('instance/id') == '6713727124463636319', 'wrong_host')
    now = datetime.now(ZoneInfo('Asia/Taipei'))
    require(now < datetime(2026, 11, 16, 15, 0, tzinfo=ZoneInfo('Asia/Taipei')), 'window_expired')
    require(now.weekday() >= 5 or not (15 <= now.hour <= 16 or (now.hour, now.minute) in [(18, 30), (20, 0), (22, 40)]), 'publisher_window')
    require(now.minute not in {4, 5, 6, 34, 35, 36}, 'watchdog_window_choose_another_gap')
    require(shutil.disk_usage(BASE).free >= 2 * 1024**3, 'disk_reserve')
    locks = []
    try:
        for path in [BASE / '.deployment.lock', DATA / 'state/run.lock']:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            locks.append(fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for unit in ['jcv-imap.service', 'jcv-imap-watchdog.service', 'jcv-imap-ledger.service']:
            require(show(unit, 'MainPID') in {'', '0'} and show(unit, 'ControlPID') in {'', '0'}, 'writer_active')
        require(not (DATA / 'prediction-ledger/.writer').exists(), 'ledger_writer_exists')
        program = (BASE / 'current').resolve(strict=True)
        require(program == BASE / 'releases' / OLD, 'program_changed_since_preflight')
        require(digest(program / 'bundle-manifest.json') == MANIFEST, 'manifest_changed_since_preflight')
        require(digest(BASE / 'bin/run-production.sh') == WRAPPER, 'wrapper_changed_since_preflight')
        manifest = json.loads(read(program / 'bundle-manifest.json'))
        actual = set()
        allowed_links = {'node_modules/.bin/playwright': '../playwright/cli.js',
                         'node_modules/.bin/playwright-core': '../playwright-core/cli.js'}
        for path in program.rglob('*'):
            name = str(path.relative_to(program))
            if path.is_symlink():
                require(allowed_links.get(name) == os.readlink(path), 'unexpected_program_symlink')
            elif path.is_file():
                actual.add(name)
            else:
                require(path.is_dir(), 'program_special_file')
        require(actual == {row['path'] for row in manifest['files']} | {'bundle-manifest.json'}, 'unlisted_program_file_do_not_copy')
        for row in manifest['files']:
            path = program / row['path']
            require(path.resolve().is_relative_to(program) and not path.is_symlink(), 'manifest_path')
            require(path.stat().st_size == row['bytes'] and digest(path) == row['sha256'], 'program_drift')
        require(len(manifest['files']) == 1366, 'manifest_count')
        approved = json.loads(read(BASE / 'approved-bundles.json'))
        require(approved.get('schema') == 'imap.approved-program/v1'
                and isinstance(approved.get('bundleSha256'), list) and OLD in approved['bundleSha256'], 'approved_list_shape_or_base_missing')
        for unit in ['jcv-imap-ledger.service', 'jcv-imap-ledger.timer']:
            require(show(unit, 'LoadState') == 'not-found', 'ledger_already_installed')
        paths = [BASE / 'bin' / name for name in ['imap-admin', 'imap-deploy-gate', 'run-production.sh',
                 'production-maintenance.mjs', 'site-permissions.py']]
        paths += [BASE / 'approved-bundles.json', BASE / 'active-judgment-id']
        paths += [Path('/etc/systemd/system') / unit for unit in UNITS]
        paths += [Path('/etc/jcv-imap-ledger.conf')]
        for unit in UNITS:
            directory = Path('/etc/systemd/system') / (unit + '.d')
            if directory.exists():
                require(not directory.is_symlink(), 'dropin_directory_symlink')
                paths += sorted(directory.iterdir())
        # This is an explicit non-secret allowlist, never /etc/*.env or private keys.
        content = {}
        absent = []
        for path in paths:
            if not path.exists() and not path.is_symlink():
                absent.append(str(path))
                continue
            require(path.lstat().st_uid == 0 and not path.is_symlink(), 'root_control_file_owner_or_type')
            data = read(path)
            import re
            require(not re.search(rb'(?im)^\s*(?:Environment=)?[\"\x27]?(?:FINMIND_TOKEN|HOST_TOKEN|AGENT_BRIDGE_REMOTE_TOKEN|PASSWORD)=[^\s$]{8,}', data), 'inline_secret_withheld')
            if str(path) == '/etc/jcv-imap-ledger.conf':
                require(set(data.decode().splitlines()) == {
                    'IMAP_REPO_ROOT=/opt/jcv-imap/current', 'IMAP_DATA_ROOT=/var/lib/jcv-imap',
                    'IMAP_LEDGER_ROOT=/var/lib/jcv-imap/prediction-ledger'}, 'unexpected_ledger_conf_do_not_copy')
            content[path] = data
        parent = BASE / 'backups'
        require(not parent.is_symlink(), 'backup_parent_symlink')
        if parent.exists():
            require(parent.is_dir() and parent.stat().st_uid == 0 and not (stat.S_IMODE(parent.stat().st_mode) & 0o022), 'backup_parent_owner_or_mode')
        directory = parent / ('ops11-' + now.strftime('%Y%m%dT%H%M%S%z') + '-' + uuid.uuid4().hex[:8])
        directory.mkdir(parents=True, mode=0o700, exist_ok=False)
        BACKUP_DIRECTORY = str(directory)
        os.chmod(directory, 0o700)
        inventory = []
        for path, data in content.items():
            target = directory / 'files' / str(path).lstrip('/')
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            target.write_bytes(data)
            os.chmod(target, 0o600)
            meta = path.lstat()
            inventory.append({'path': str(path), 'backup': str(target.relative_to(directory)),
                              'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data),
                              'mode': stat.S_IMODE(meta.st_mode), 'uid': meta.st_uid, 'gid': meta.st_gid})
        shutil.copytree(program, directory / 'program', symlinks=True)
        for row in manifest['files']:
            require(digest(directory / 'program' / row['path']) == row['sha256'], 'backup_copy_hash')
        original = BASE / 'accepted' / OLD / 'bundle.tar'
        original_saved = False
        if original.is_file() and digest(original) == OLD:
            shutil.copyfile(original, directory / 'previous-approved.tar')
            os.chmod(directory / 'previous-approved.tar', 0o600)
            original_saved = True
        receipt = {'schema': 'imap.ops11-restore-point/v1', 'at': now.isoformat(), 'directory': str(directory),
                   'programCurrent': os.readlink(BASE / 'current'), 'programManifestSha256': MANIFEST,
                   'previousBundleSha256': OLD, 'previousApprovedTarSaved': original_saved,
                   'approvedListSha256': digest(BASE / 'approved-bundles.json'),
                   'siteCurrent': os.readlink(SITE / 'current'),
                   'siteStatusSha256': digest(SITE / 'status.json'),
                   'latestSha256': digest(DATA / 'runs/latest.json'),
                   'files': inventory, 'absent': absent,
                   'timers': {unit: {prop: show(unit, prop) for prop in ['UnitFileState', 'ActiveState', 'NextElapseUSecRealtime']}
                              for unit in ['jcv-imap.timer', 'jcv-imap-watchdog.timer']},
                   'mutations': ['new private backup directory only'], 'runtimeChanged': False}
        (directory / 'receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
        os.chmod(directory / 'receipt.json', 0o600)
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
    finally:
        for fd in reversed(locks):
            os.close(fd)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(json.dumps({'status': 'STOP', 'exceptionType': type(error).__name__,
                          'partialBackupDirectory': BACKUP_DIRECTORY,
                          'reason': str(error) if isinstance(error, RuntimeError) else 'operation_failed_no_secret_echo'}))
        raise SystemExit(2)
