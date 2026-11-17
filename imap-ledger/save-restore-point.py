#!/usr/bin/env python3
"""Run ONLY by the owner on production via the documented O1 SSH command.

Creates one private backup under /opt/jcv-imap/backups. Never starts/stops a unit,
changes current, reads credential files, or writes site/data/configuration.
"""
from datetime import date, datetime
import argparse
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
OLD = '52d0d66271f1abc453d31593c5f7df2980ac385cbb72f0ae5eea116c9c9f0ec7'
MANIFEST = '34775f0857c1f77c99f2a99b1e7a17453a4533b0fe2946a2caac17502247a601'
WRAPPER = '468947ede9902894537b2d50e0b78031f6f4cb97282ecf4cf6ae8a9d72def17f'
UNITS = ['jcv-imap.service', 'jcv-imap.timer', 'jcv-imap-watchdog.service',
         'jcv-imap-watchdog.timer', 'jcv-imap-rollback.service',
         'jcv-imap-ledger.service', 'jcv-imap-ledger.timer',
         'jcv-imap-ledger-export.service', 'jcv-imap-ledger-export.timer']
BACKUP_DIRECTORY = None
MUTATION_STARTED = False
TIMER_RESERVE_SECONDS = 180
OPERATION_BUDGET_SECONDS = 300


class WindowWait(RuntimeError):
    pass


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


def read(path):
    root = DATA if path.is_relative_to(DATA) else SITE if path.is_relative_to(SITE) else None
    if root is not None:
        parts = path.relative_to(root).parts
        require(parts and '..' not in parts, 'data_path_invalid')
        parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                os.close(parent)
                parent = child
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        finally:
            os.close(parent)
        with os.fdopen(fd, 'rb') as stream:
            require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), 'not_regular')
            return stream.read()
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
                            capture_output=True, text=True, timeout=10)
    if result.returncode and prop == 'LoadState' and result.stdout.strip() == 'not-found':
        return 'not-found'
    require(result.returncode == 0, 'unit_readback_failed')
    return result.stdout.strip()


def main():
    global BACKUP_DIRECTORY, MUTATION_STARTED
    parser = argparse.ArgumentParser()
    parser.add_argument('--deployment-date', required=True)
    args = parser.parse_args()
    chosen = date.fromisoformat(args.deployment_date)
    require(os.geteuid() == 0, 'root_required')
    require(metadata('instance/name') == 'jcv-dev' and metadata('project/project-id') == 'jcv-dev-joyce-20260605'
            and metadata('instance/id') == '6713727124463636319', 'wrong_host')
    now = datetime.now(ZoneInfo('Asia/Taipei'))
    if now.date() != chosen or now.hour >= 15:
        raise WindowWait('window_expired')
    require(now.weekday() >= 5 or not (15 <= now.hour <= 16 or (now.hour, now.minute) in [(18, 30), (20, 0), (22, 40)]), 'publisher_window')
    if now.minute in {4, 5, 6, 34, 35, 36}:
        raise WindowWait('watchdog_window')
    if now.weekday() == 5 and 9 * 60 + 50 <= now.hour * 60 + now.minute < 10 * 60 + 35:
        raise WindowWait('publisher_window')
    require(shutil.disk_usage(BASE).free >= 2 * 1024**3, 'disk_reserve')
    locks = []
    try:
        for path in [BASE / '.deployment.lock', DATA / 'state/run.lock']:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            locks.append(fd)
            require(stat.S_ISREG(os.fstat(fd).st_mode), 'lock_not_regular')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise WindowWait('writer_lock_busy') from None
        writers = {}
        for unit in ['jcv-imap.service', 'jcv-imap-watchdog.service']:
            require(show(unit,'LoadState') == 'loaded', 'writer_state_unknown')
            if show(unit,'MainPID') != '0' or show(unit,'ControlPID') != '0':
                raise WindowWait('writer_running')
            writers[unit] = show(unit,'InvocationID')
        require(not (DATA / 'prediction-ledger/.writer').exists() and not (DATA / 'prediction-ledger/.writer').is_symlink(), 'ledger_writer_exists')
        timers = {}
        for unit in ['jcv-imap.timer', 'jcv-imap-watchdog.timer']:
            require(show(unit, 'LoadState') == 'loaded' and show(unit, 'ActiveState') == 'active'
                    and show(unit, 'UnitFileState') == 'enabled', 'timer_state_changed')
            timers[unit] = {prop: show(unit, prop) for prop in ['LoadState', 'ActiveState', 'UnitFileState', 'NextElapseUSecRealtime']}
            try:
                next_at = datetime.strptime(timers[unit]['NextElapseUSecRealtime'], '%a %Y-%m-%d %H:%M:%S UTC').replace(tzinfo=ZoneInfo('UTC'))
            except ValueError:
                raise RuntimeError('timer_next_unknown') from None
            if (next_at - datetime.now(ZoneInfo('UTC'))).total_seconds() < TIMER_RESERVE_SECONDS + OPERATION_BUDGET_SECONDS:
                raise WindowWait('timer_too_close')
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
        require(len(manifest['files']) == 1368, 'manifest_count')
        approved = json.loads(read(BASE / 'approved-bundles.json'))
        require(approved.get('schema') == 'imap.approved-program/v1'
                and isinstance(approved.get('bundleSha256'), list) and OLD in approved['bundleSha256'], 'approved_list_shape_or_base_missing')
        for unit in ['jcv-imap-ledger.service', 'jcv-imap-ledger.timer', 'jcv-imap-ledger-export.service', 'jcv-imap-ledger-export.timer']:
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
        original = BASE / 'accepted' / OLD / 'bundle.tar'
        require(original.is_file() and digest(original) == OLD, 'previous_approved_tar_missing_or_drift')
        directory = parent / ('ops11-ledger-' + now.strftime('%Y%m%dT%H%M%S%z') + '-' + uuid.uuid4().hex[:8])
        MUTATION_STARTED = True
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
        for unit, invocation in writers.items():
            require(show(unit,'MainPID') == '0' and show(unit,'ControlPID') == '0'
                    and show(unit,'InvocationID') == invocation, 'writer_changed_during_backup')
        require({unit: {prop: show(unit, prop) for prop in before} for unit, before in timers.items()} == timers,
                'timer_changed_during_backup')
        for row in inventory:
            path = Path(row['path']); meta = path.lstat()
            require(not path.is_symlink() and digest(path) == row['sha256']
                    and (meta.st_uid, meta.st_gid, stat.S_IMODE(meta.st_mode)) == (row['uid'], row['gid'], row['mode']),
                    'control_changed_during_backup')
        require(original_saved and digest(directory / 'previous-approved.tar') == OLD, 'previous_approved_tar_backup_failed')
        receipt = {'status': 'RESTORE_POINT_SAVED_RUNTIME_UNCHANGED', 'mutationStarted': True, 'withdrawalRequired': False, 'deploymentDate': args.deployment_date, 'schema': 'imap.ops11-restore-point/v1', 'at': now.isoformat(), 'directory': str(directory),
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


def cli():
    global MUTATION_STARTED, BACKUP_DIRECTORY
    MUTATION_STARTED = False
    BACKUP_DIRECTORY = None
    try:
        main()
    except Exception as error:
        waiting = isinstance(error, WindowWait) and not MUTATION_STARTED
        print(json.dumps({'status': 'WAIT_WINDOW' if waiting else ('STOP_BACKUP_INCOMPLETE' if MUTATION_STARTED else 'STOP_NO_CHANGE'),
                          'reasonCode': str(error) if isinstance(error, RuntimeError) else type(error).__name__,
                          'partialBackupDirectory': BACKUP_DIRECTORY, 'mutationStarted': MUTATION_STARTED,
                          'withdrawalRequired': False, 'runtimeChanged': False}))
        return 75 if waiting else 2
    return 0


if __name__ == '__main__':
    raise SystemExit(cli())
