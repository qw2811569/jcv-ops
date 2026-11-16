#!/usr/bin/env python3
"""Reviewed OPS-17 controller, executed only by the Assistant's fixed transport.

INSPECT, PACKAGE and ASSETS are injected reviewed bytes, never production imports.
"""
import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import grp
import json
import os
from pathlib import Path
import pwd
import re
import select
import stat
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

ROOT = Path('/opt/jcv-imap-monitor')
PRODUCER = Path('/opt/jcv-imap')
DATA = Path('/var/lib/jcv-imap')
STATE = Path('/var/lib/jcv-imap-monitor')
HEARTBEAT = Path('/var/lib/jcv-imap-monitor-heartbeat')
UNITS = ['jcv-imap-reader.service', 'jcv-imap-monitor.service', 'jcv-imap-monitor.timer',
         'jcv-imap-monitor-heartbeat.service', 'jcv-imap-monitor-heartbeat.timer']
TIMERS = ['jcv-imap-monitor.timer', 'jcv-imap-monitor-heartbeat.timer']
SERVICES = ['jcv-imap-monitor.service', 'jcv-imap-monitor-heartbeat.service', 'jcv-imap-reader.service']
SYSTEM = Path('/etc/systemd/system')
OPERATION_DEADLINE = None
PROTECTED_PATHS = ['/opt/jcv-imap/current', '/opt/jcv-imap/bin/run-production.sh',
                   '/srv/jcv-imap/site/current', '/srv/jcv-imap/site/status.json',
                   '/var/lib/jcv-imap', '/srv/jcv-imap/site']


class WindowWait(RuntimeError):
    pass


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


def remaining_seconds():
    if OPERATION_DEADLINE is None:
        return None
    remaining = OPERATION_DEADLINE - time.monotonic()
    if remaining <= 0:
        raise WindowWait('operation_deadline')
    return remaining


def operation_deadline(action, now, next_triggers=(), monotonic_now=None):
    """Bound the action by its budget and the next safety-window boundary."""
    monotonic_now = time.monotonic() if monotonic_now is None else monotonic_now
    local = now.astimezone(ZoneInfo('Asia/Taipei'))
    budget = {'stage': 120, 'activate': 480, 'verify': 90, 'rollback': 120}[action]
    points = list(next_triggers)
    for delta in [-1, 0, 1, 2]:
        hour = local.replace(minute=0, second=0, microsecond=0) + timedelta(hours=delta)
        points.extend(hour.replace(minute=m) for m in [5, 35])
    if local.weekday() < 5:
        points.extend(local.replace(hour=h, minute=m, second=0, microsecond=0)
                      for h, m in [(15, 10), (18, 30), (20, 0), (22, 40)])
    if local.date().isoformat() == '2026-11-16':
        points.extend(local.replace(hour=16, minute=m, second=0, microsecond=0) for m in [47])
        points.extend(local.replace(hour=17, minute=m, second=0, microsecond=0) for m in [7, 37])
    future_boundaries = [point.astimezone(timezone.utc).timestamp() - 480
                         for point in points
                         if point.astimezone(timezone.utc).timestamp() - 480 > now.timestamp()]
    wall_deadline = min([now.timestamp() + budget, *future_boundaries])
    return monotonic_now + max(0.0, wall_deadline - now.timestamp())


def check_deadline():
    remaining_seconds()


def read_stdin_limited(limit):
    chunks = []
    size = 0
    descriptor = sys.stdin.fileno()
    while size < limit:
        remaining = remaining_seconds()
        ready, _, _ = select.select([descriptor], [], [], remaining)
        if not ready:
            raise WindowWait('operation_deadline')
        chunk = os.read(descriptor, min(65536, limit - size))
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    return b''.join(chunks)


def run(*argv, codes=(0,)):
    remaining = remaining_seconds()
    timeout = 210 if remaining is None else min(210, remaining)
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        if OPERATION_DEADLINE is not None and time.monotonic() >= OPERATION_DEADLINE:
            raise WindowWait('operation_deadline')
        raise RuntimeError('command_timeout:' + ':'.join(argv[:3]))
    require(p.returncode in codes, 'command_failed:' + ':'.join(argv[:3]) + ':' + str(p.returncode))
    return p.stdout


def show(unit, prop):
    return run('systemctl', 'show', unit, '--value', '--property=' + prop, codes=(0, 1)).strip()


def real_directory(path, mode=None, create=False):
    # Every ancestor must be an actual root-owned directory, never a symlink.
    for parent in reversed(path.parents):
        meta = parent.lstat()
        require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == 0 and not meta.st_mode & 0o022,
                'unsafe_parent:' + str(parent))
    if create:
        path.mkdir(mode=mode or 0o755, exist_ok=True)
    meta = path.lstat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == 0 and not meta.st_mode & 0o022,
            'unsafe_directory:' + str(path))
    if mode is not None:
        require(stat.S_IMODE(meta.st_mode) == mode, 'directory_mode:' + str(path))


def atomic(path, data, mode=0o600):
    real_directory(path.parent)
    require(not path.is_symlink(), 'file_symlink')
    fd, temporary = tempfile.mkstemp(prefix='.ops17-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.chown(temporary, 0, 0)
        os.replace(temporary, path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def save(point, name, value):
    path = point / name
    require(not path.exists() and not path.is_symlink(), 'receipt_exists:' + name)
    atomic(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode())


def load(point, name):
    path = point / name
    meta = path.lstat()
    require(stat.S_ISREG(meta.st_mode) and meta.st_uid == 0 and stat.S_IMODE(meta.st_mode) == 0o600,
            'receipt_metadata')
    return json.loads(path.read_bytes())


def window(now, next_triggers=(), reserve_seconds=0):
    """Eight minute margin around known and effective producer/OPS-11 triggers."""
    local = now.astimezone(ZoneInfo('Asia/Taipei'))
    if local.weekday() < 5:
        start = local.replace(hour=15, minute=0, second=0, microsecond=0)
        end = local.replace(hour=16, minute=45, second=0, microsecond=0)
        if local < end and local + timedelta(seconds=reserve_seconds) >= start:
            raise WindowWait('publisher_1500_1645_window')
    points = list(next_triggers)
    for delta in [-1, 0, 1]:
        hour = local.replace(minute=0, second=0, microsecond=0) + timedelta(hours=delta)
        points.extend(hour.replace(minute=m) for m in [5, 35])
    if local.weekday() < 5:
        points.extend(local.replace(hour=h, minute=m, second=0, microsecond=0)
                      for h, m in [(15, 10), (18, 30), (20, 0), (22, 40)])
    if local.date().isoformat() == '2026-11-16':
        points.extend(local.replace(hour=17, minute=m, second=0, microsecond=0) for m in [7, 37])
        points.append(local.replace(hour=16, minute=47, second=0, microsecond=0))
    if any(-480 <= (point - local).total_seconds() <= 480 + reserve_seconds for point in points):
        raise WindowWait('producer_or_ops11_window')
    return local.isoformat()


def operational_guard(action):
    global OPERATION_DEADLINE
    check_deadline()
    INSPECT.get('set_deadline', lambda deadline: None)(OPERATION_DEADLINE)
    INSPECT['identity']()
    triggers = []
    for unit in INSPECT['PRODUCER_UNITS']:
        if unit.endswith('.timer') and show(unit, 'LoadState') == 'loaded':
            for prop in ['NextElapseUSecRealtime', 'LastTriggerUSec']:
                text = show(unit, prop)
                if text and text not in {'n/a', '0'}:
                    stamp = run('date', '--date=' + text, '+%s').strip()
                    triggers.append(datetime.fromtimestamp(int(stamp), timezone.utc))
        if unit.endswith('.service'):
            if show(unit, 'MainPID') not in {'', '0'} or show(unit, 'ControlPID') not in {'', '0'}:
                raise WindowWait('producer_service_busy:' + unit)
    monotonic_now = time.monotonic()
    now = datetime.now(timezone.utc)
    at = window(now, triggers,
                reserve_seconds={'stage': 120, 'activate': 480, 'verify': 90, 'rollback': 120}[action])
    bounded = operation_deadline(action, now, triggers, monotonic_now=monotonic_now)
    if OPERATION_DEADLINE is None or bounded < OPERATION_DEADLINE:
        OPERATION_DEADLINE = bounded
        INSPECT.get('set_deadline', lambda deadline: None)(OPERATION_DEADLINE)
    fds = []
    try:
        for path in [PRODUCER / '.deployment.lock', DATA / 'state/run.lock']:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            fds.append(fd)
            require(stat.S_ISREG(os.fstat(fd).st_mode), 'lock_type')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check_deadline()
        return at, fds
    except BaseException:
        for fd in fds:
            os.close(fd)
        raise


def protected(snapshot, stable=False):
    config = {}
    for unit in INSPECT['PRODUCER_UNITS']:
        values = snapshot['units'][unit]
        config[unit] = {key: values.get(key) for key in ['LoadState', 'UnitFileState', 'ExecStartSha256', 'ExecStartPreSha256',
                         'WorkingDirectory', 'User', 'Group', 'unitFiles']}
    paths = [p for p in PROTECTED_PATHS if not stable or p not in ['/srv/jcv-imap/site/current', '/srv/jcv-imap/site/status.json']]
    return {'units': config, 'paths': {p: snapshot['paths'][p] for p in paths},
            'producerAcl': snapshot['producerAcl'], 'monitorRuntime': snapshot['monitorRuntime'],
            'sender': snapshot['runtime'].get('/run/jcv-imap-alert'),
            'senderSocket': snapshot['runtime'].get('/run/jcv-imap-alert/sender.sock'),
            'otherUnits': {u: {key: v.get(key) for key in ['LoadState', 'UnitFileState', 'ExecStartSha256', 'ExecStartPreSha256',
                                                        'User', 'Group', 'unitFiles']}
                           for u, v in snapshot['units'].items() if u not in UNITS + INSPECT['PRODUCER_UNITS']}}


def assert_no_user_monitor(snapshot):
    require(snapshot.get('discovery') == {'list-unit-files': 0, 'list-units': 0}, 'system_discovery_failed')
    user = snapshot.get('user', {})
    require(user.get('inventoryComplete') is True, 'user_inventory_incomplete')
    if user.get('managerPresent'):
        require(user.get('discovery') == {'list-unit-files': 0, 'list-units': 0}, 'user_discovery_failed')
    require(not any('jcv-imap-monitor' in p or 'jcv-imap-reader' in p for p in user.get('installedUnits', {})),
            'existing_installed_user_monitor')
    require(not set(UNITS) & set(user.get('units', {})), 'existing_user_monitor')


def no_previous_install(snapshot):
    assert_no_user_monitor(snapshot)
    for unit in UNITS:
        require(snapshot['units'][unit].get('LoadState') == 'not-found', 'existing_monitor_unit:' + unit)
        for directory in [SYSTEM, Path('/run/systemd/system'), Path('/usr/lib/systemd/system'), Path('/lib/systemd/system')]:
            path = directory / unit
            require(not path.exists() and not path.is_symlink() and not Path(str(path) + '.d').exists(),
                    'existing_monitor_control:' + str(path))
    require(not snapshot['runtime'].get('/run/jcv-imap-reader', {}).get('exists'), 'existing_reader_runtime')
    require(not (ROOT / 'current').exists() and not (ROOT / 'current').is_symlink(), 'existing_monitor_current')
    for path in [STATE, HEARTBEAT]:
        require(not path.exists() and not path.is_symlink(), 'existing_monitor_state')


def point_path(text, exists=True):
    require(re.fullmatch(r'/opt/jcv-imap-monitor/backups/ops17-[A-Za-z0-9_-]+', text), 'restore_point_path')
    point = Path(text)
    if exists:
        real_directory(point, 0o700)
    return point


def stage(point, raw):
    check_deadline()
    snapshot = INSPECT['inspect']()
    check_deadline()
    require(snapshot['producerAcl']['exitCode'] == 0
            and snapshot['producerAcl']['method'] == 'linux-posix-acl-xattr/v1', 'acl_readback_failed')
    no_previous_install(snapshot)
    runtime = snapshot['monitorRuntime']
    require(runtime.get('trusted') is True and runtime.get('entry') == '/opt/jcv-imap/runtime/bin/node'
            and runtime.get('version', [1])[0] == 0, 'monitor_runtime_unavailable')
    require(re.fullmatch(r'v(?:2[2-9]|[3-9][0-9])\.\d+\.\d+', runtime['version'][1].strip()) is not None,
            'node_version')
    PACKAGE['verify_archive'](raw, check=check_deadline)
    check_deadline()
    real_directory(ROOT, 0o755, create=True)
    for directory in [ROOT / 'releases', ROOT / 'backups']:
        real_directory(directory, 0o755, create=True)
    require(not point.exists() and not point.is_symlink(), 'restore_point_exists')
    point.mkdir(mode=0o700)
    save(point, 'baseline.json', snapshot)
    save(point, 'stage-intent.json', {'archiveSha256': PACKAGE['TAR_SHA'], 'manifestSha256': PACKAGE['MANIFEST_SHA']})
    candidate = ROOT / 'releases' / PACKAGE['TAR_SHA']
    if candidate.exists():
        PACKAGE['verify_tree'](candidate, check=check_deadline)
    else:
        PACKAGE['unpack'](raw, candidate, check=check_deadline)
    check_deadline()
    save(point, 'staged.json', {'candidate': str(candidate), 'archiveSha256': PACKAGE['TAR_SHA'],
                               'manifestSha256': PACKAGE['MANIFEST_SHA'],
                               'assetHashes': {name: PACKAGE['sha'](data.encode()) for name, data in ASSETS.items()}})
    return {'status': 'STAGED_SENDER_DISABLED', 'restorePoint': str(point), 'candidate': str(candidate),
            'verification': PACKAGE['verify_tree'](candidate, check=check_deadline), 'monitorRuntime': snapshot['monitorRuntime'],
            'producerAcl': snapshot['producerAcl']}


def groups_and_user(create=True):
    # Existing supplementary groups may belong to a P3 broker; never alter their membership.
    for name in ['jcv-imap-monitor', 'jcv-imap-readers', 'imap-alert-callers']:
        try:
            existing = grp.getgrnam(name)
        except KeyError:
            require(create, 'activation_group_missing:' + name)
            run('groupadd', '--system', name)
            existing = grp.getgrnam(name)
        require(0 < existing.gr_gid < 1000, 'foreign_group:' + name)
    try:
        account = pwd.getpwnam('jcv-imap-monitor')
    except KeyError:
        require(create, 'activation_account_missing')
        run('useradd', '--system', '--gid', 'jcv-imap-monitor', '--no-create-home',
            '--home-dir', '/nonexistent', '--shell', '/usr/sbin/nologin', 'jcv-imap-monitor')
        account = pwd.getpwnam('jcv-imap-monitor')
    require(0 < account.pw_uid < 1000 and account.pw_gid == grp.getgrnam('jcv-imap-monitor').gr_gid
            and account.pw_dir == '/nonexistent' and account.pw_shell == '/usr/sbin/nologin', 'foreign_monitor_account')
    validate_unique_uid(account, pwd.getpwall())
    require(not any(g.gr_gid != account.pw_gid and ('jcv-imap-monitor' in g.gr_mem)
                    for g in grp.getgrall()), 'foreign_monitor_membership')
    require(not (set(grp.getgrnam('jcv-imap-monitor').gr_mem) - {'jcv-imap-monitor'})
            and not any(p.pw_gid == account.pw_gid and p.pw_name != account.pw_name for p in pwd.getpwall()),
            'foreign_dedicated_group_membership')
    return {'uid': account.pw_uid, 'gid': account.pw_gid,
            'groups': {name: grp.getgrnam(name).gr_gid for name in ['jcv-imap-monitor', 'jcv-imap-readers', 'imap-alert-callers']}}


def validate_unique_uid(account, passwd_entries):
    require(not any(p.pw_uid == account.pw_uid and p.pw_name != account.pw_name for p in passwd_entries),
            'foreign_dedicated_uid_membership')


def runtime_bind_allowed(name, value):
    if 'heartbeat' in name:
        return value == ''
    return value in {'/run/jcv-imap-reader', '/run/jcv-imap-reader:/run/jcv-imap-reader',
                     '/run/jcv-imap-reader:/run/jcv-imap-reader:rbind'}


def assert_unit_files():
    for name in UNITS:
        path = SYSTEM / name
        meta = path.lstat()
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == 0 and stat.S_IMODE(meta.st_mode) == 0o644
                and path.read_text() == ASSETS[name], 'installed_unit_drift:' + name)
        require(not Path(str(path) + '.d').exists(), 'unreviewed_dropin:' + name)
        values = INSPECT['units']([name])[name]
        require(values.get('FragmentPath') == str(path) and not values.get('DropInPaths'), 'effective_unit_override:' + name)
        require(not values['liveFlagsPresent'], 'live_sender_forbidden')
        if name.endswith('.service'):
            require(values.get('WorkingDirectory') == str(ROOT / 'current'), 'working_directory')
            require(values.get('ProtectSystem') == 'strict' and values.get('ProtectHome') == 'yes'
                    and values.get('NoNewPrivileges') == 'yes', 'sandbox_mismatch')
            if 'monitor' in name:
                require(values.get('TemporaryFileSystem') == '/run:ro'
                        and values.get('senderPathPreflight') and values.get('namespacePreflight'), 'sender_not_isolated')
                require(runtime_bind_allowed(name, values.get('BindReadOnlyPaths', '')),
                        'unexpected_runtime_bind')
                require(values.get('User') == 'jcv-imap-monitor' and values.get('Group') == 'jcv-imap-monitor', 'monitor_identity')
                expected_state = str(HEARTBEAT if 'heartbeat' in name else STATE)
                require(values.get('ReadWritePaths') == expected_state, 'monitor_writable_scope')
                require('/var/lib/jcv-imap' in values.get('InaccessiblePaths', '')
                        and '/srv/jcv-imap/site' in values.get('InaccessiblePaths', ''), 'producer_not_isolated')
            else:
                require(values.get('User') == 'root' and values.get('Group') == 'jcv-imap-readers'
                        and values.get('ReadWritePaths') == '/run/jcv-imap-reader', 'reader_scope')


def private_json(path, limit=8_000_000):
    check_deadline()
    account = pwd.getpwnam('jcv-imap-monitor')
    root = path.parent.lstat()
    require(stat.S_ISDIR(root.st_mode) and root.st_uid == account.pw_uid and stat.S_IMODE(root.st_mode) == 0o700,
            'private_state_directory')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        meta = os.fstat(stream.fileno())
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == account.pw_uid
                and stat.S_IMODE(meta.st_mode) == 0o600 and meta.st_size <= limit, 'private_state_file')
        raw = stream.read(limit + 1)
        require(len(raw) <= limit, 'private_state_size')
    check_deadline()
    return json.loads(raw), PACKAGE['sha'](raw)


def state_readback():
    result = {}
    for root in [STATE, HEARTBEAT]:
        check_deadline()
        outbox = root / 'outbox.json'
        state, digest = private_json(outbox)
        events = [{k: e.get(k) for k in ['id', 'type', 'state', 'attempts', 'firstAttemptId', 'createdAt']}
                  for e in state['outbox']]
        require(not any(e['state'] in {'sent', 'mock-sent', 'dispatching', 'unconfirmed'} for e in events), 'unexpected_delivery')
        result[str(root)] = {'checkedAt': state['checkedAt'], 'active': state['active'], 'events': events,
                             'outboxSha256': digest,
                             'flock': INSPECT['metadata'](root / 'monitor.flock')}
    path = STATE / 'heartbeat.json'
    heartbeat, _ = private_json(path, 4096)
    require(heartbeat['schema'] == 'imap.monitor-heartbeat/v1', 'heartbeat_schema')
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(heartbeat['checkedAt'].replace('Z', '+00:00'))).total_seconds()
    require(0 <= age < 600, 'heartbeat_not_fresh')
    result['heartbeat'] = heartbeat
    return result


def assert_release():
    real_directory(ROOT, 0o755)
    pointer = ROOT / 'current'
    meta = pointer.lstat()
    candidate = ROOT / 'releases' / PACKAGE['TAR_SHA']
    require(stat.S_ISLNK(meta.st_mode) and meta.st_uid == 0 and os.readlink(pointer) == str(candidate),
            'current_release_drift')
    return PACKAGE['verify_tree'](candidate, check=check_deadline)


def acceptance(before, enabled=False):
    check_deadline()
    for name in SERVICES[:2]:
        if show(name, 'MainPID') not in {'', '0'} or show(name, 'ControlPID') not in {'', '0'}:
            raise WindowWait('monitor_poll_in_progress:' + name)
    release = assert_release()
    assert_unit_files()
    state = state_readback()
    require('reader-unavailable' not in state[str(STATE)]['active'], 'reader_unavailable')
    snapshot = INSPECT['inspect']()
    require(protected(before) == protected(snapshot), 'protected_producer_or_sender_changed')
    reports = {}
    for name in SERVICES[:2]:
        values = snapshot['units'][name]
        require(values.get('Result') == 'success' and values.get('ExecMainStatus') in {'0', '2'}
                and values.get('ExecMainStartTimestamp') and values.get('ExecMainExitTimestamp'), 'service_did_not_complete:' + name)
        output = run('journalctl', '--unit=' + name, '--no-pager', '-o', 'cat', '-n', '24')
        rows, isolation = [], []
        for line in output.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get('status') == 'checked':
                rows.append(row)
            if row.get('status') == 'sender-isolated':
                isolation.append(row)
        require(rows and rows[-1].get('sender') == 'disabled', 'disabled_report_missing')
        require(isolation and isolation[-1].get('runTmpfsReadonly') is True
                and isolation[-1].get('senderPathAbsent') is True, 'namespace_proof_missing')
        reports[name] = {'poll': rows[-1], 'namespace': isolation[-1]}
    if enabled:
        for name in TIMERS:
            values = snapshot['units'][name]
            require(values.get('UnitFileState') == 'enabled' and values.get('ActiveState') == 'active'
                    and values.get('NextElapseUSecRealtime') not in {None, '', '0', 'n/a'}, 'timer_not_scheduled:' + name)
    return {'status': 'RUNNING_SENDER_DISABLED' if enabled else 'POLL_CHECKED_SENDER_DISABLED',
            'at': datetime.now(timezone.utc).isoformat(), 'state': state, 'reports': reports,
            'units': {name: snapshot['units'][name] for name in UNITS},
            'producerAndSenderUnchanged': True, 'sender': 'disabled', 'release': release,
            'monitorRuntime': snapshot['monitorRuntime'], 'producerAcl': snapshot['producerAcl']}


def wait_reader(identities, timeout=15):
    deadline = time.monotonic() + timeout
    while True:
        require(show('jcv-imap-reader.service', 'ActiveState') in {'active', 'activating'}
                and show('jcv-imap-reader.service', 'MainPID') not in {'', '0'}, 'reader_failed_before_ready')
        socket = INSPECT['metadata']('/run/jcv-imap-reader/reader.sock')
        if socket.get('exists'):
            directory = INSPECT['metadata']('/run/jcv-imap-reader')
            require(socket.get('type') == 'socket' and socket.get('uid') == 0
                    and socket.get('gid') == identities['groups']['jcv-imap-readers']
                    and socket.get('mode') in {'0o770', '0o660'} and directory.get('type') == 'directory'
                    and directory.get('uid') == 0 and directory.get('mode') == '0o750'
                    and directory.get('gid') == identities['groups']['jcv-imap-readers'], 'reader_socket_identity')
            # listen() first creates 0770 under UMask=0007; the pinned reader then chmods 0660.
            if socket['mode'] == '0o660':
                return socket
        require(time.monotonic() < deadline, 'reader_readiness_timeout')
        time.sleep(0.1)


def verify(point):
    check_deadline()
    before = INSPECT['inspect']()
    baseline = load(point, 'activation-intent.json')['before']
    require(protected(before, stable=True) == protected(baseline, stable=True), 'protected_config_drift')
    return acceptance(before, enabled=True)


def activate(point):
    check_deadline()
    staged = load(point, 'staged.json')
    require(staged['assetHashes'] == {name: PACKAGE['sha'](data.encode()) for name, data in ASSETS.items()}, 'staged_asset_drift')
    candidate = ROOT / 'releases' / PACKAGE['TAR_SHA']
    require(staged['candidate'] == str(candidate), 'staged_candidate')
    PACKAGE['verify_tree'](candidate, check=check_deadline)
    if (point / 'activation-intent.json').exists() or (point / 'activation-intent.json').is_symlink():
        return resume_before_first_start(point, candidate)
    before = INSPECT['inspect']()
    check_deadline()
    no_previous_install(before)
    # A normal publication may update site current/status between stage and
    # activate. Keep the stable configuration gate, then let acceptance compare
    # all protected paths against this action's fresh snapshot.
    require(protected(before, stable=True) == protected(load(point, 'baseline.json'), stable=True),
            'baseline_changed_restage')
    save(point, 'activation-intent.json', {'before': before, 'units': UNITS, 'candidate': str(candidate)})
    identities = groups_and_user()
    save(point, 'identities.json', identities)
    for directory in [STATE, HEARTBEAT]:
        directory.mkdir(mode=0o700)
        os.chown(directory, identities['uid'], identities['gid'])
    for name in UNITS:
        check_deadline()
        atomic(SYSTEM / name, ASSETS[name].encode(), 0o644)
    temporary = ROOT / '.ops17-current'
    require(not temporary.exists() and not temporary.is_symlink(), 'temporary_pointer_exists')
    temporary.symlink_to(candidate)
    os.replace(temporary, ROOT / 'current')
    run('systemd-analyze', 'verify', *[str(SYSTEM / name) for name in UNITS])
    run('systemctl', 'daemon-reload')
    assert_unit_files()
    return finish_activation(point, before, identities)


def resume_before_first_start(point, candidate):
    """Resume only our complete installation that has never started a service."""
    check_deadline()
    intent = load(point, 'activation-intent.json')
    require(intent['units'] == UNITS and intent['candidate'] == str(candidate), 'resume_intent_scope')
    for name in ['first-poll.json', 'activated.json', 'rolled-back.json', 'resume-intent.json']:
        path = point / name
        require(not path.exists() and not path.is_symlink(), 'resume_phase_not_pristine:' + name)
    before = INSPECT['inspect']()
    assert_no_user_monitor(before)
    require(protected(before, stable=True) == protected(intent['before'], stable=True), 'resume_protected_config_drift')
    identities = load(point, 'identities.json')
    require(groups_and_user(create=False) == identities, 'resume_identity_drift')
    assert_release()
    assert_unit_files()
    for name in SERVICES:
        values = before['units'][name]
        require(values.get('ActiveState') == 'inactive' and values.get('MainPID') == '0'
                and values.get('ControlPID') == '0'
                and values.get('ExecMainStartTimestamp') in {None, '', 'n/a'}, 'resume_service_was_started:' + name)
    for name in TIMERS:
        values = before['units'][name]
        require(values.get('ActiveState') == 'inactive' and values.get('UnitFileState') == 'disabled',
                'resume_timer_was_enabled:' + name)
    require(not before['runtime'].get('/run/jcv-imap-reader', {}).get('exists'), 'resume_reader_runtime_exists')
    for path in [STATE, HEARTBEAT]:
        real_directory(path.parent)
        meta = path.lstat()
        require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == identities['uid']
                and meta.st_gid == identities['gid'] and stat.S_IMODE(meta.st_mode) == 0o700,
                'resume_state_identity')
        require(not any(path.iterdir()), 'resume_state_not_empty')
    check_deadline()
    save(point, 'resume-intent.json', {'before': before, 'candidate': str(candidate), 'phase': 'before-first-start'})
    return finish_activation(point, before, identities)


def finish_activation(point, before, identities):
    check_deadline()
    run('systemctl', 'start', 'jcv-imap-reader.service')
    wait_reader(identities)
    run('systemctl', 'start', 'jcv-imap-monitor.service')
    run('systemctl', 'start', 'jcv-imap-monitor-heartbeat.service')
    pre = acceptance(before)
    save(point, 'first-poll.json', pre)
    check_deadline()
    run('systemctl', 'enable', '--now', *TIMERS)
    result = acceptance(before, enabled=True)
    save(point, 'activated.json', result)
    return result


def rollback(point):
    # Never restore an old monitor executable over new-format private state.
    check_deadline()
    load(point, 'activation-intent.json')
    baseline = load(point, 'baseline.json')
    before = INSPECT['inspect']()
    require(protected(before, stable=True) == protected(baseline, stable=True), 'rollback_protected_config_drift')
    for name in TIMERS:
        check_deadline()
        if (SYSTEM / name).exists():
            require((SYSTEM / name).read_text() == ASSETS[name], 'rollback_foreign_timer')
            run('systemctl', 'disable', '--now', name)
    for name in SERVICES[:2]:
        require(show(name, 'MainPID') in {'', '0'} and show(name, 'ControlPID') in {'', '0'},
                'monitor_busy_retry_rollback_after_completion')
    for name in SERVICES:
        check_deadline()
        if (SYSTEM / name).exists():
            require((SYSTEM / name).read_text() == ASSETS[name], 'rollback_foreign_service')
            require(not Path(str(SYSTEM / name) + '.d').exists(), 'rollback_foreign_dropin')
            run('systemctl', 'stop', name)
    for name in UNITS:
        check_deadline()
        path = SYSTEM / name
        if path.exists():
            require(not path.is_symlink() and path.read_text() == ASSETS[name], 'rollback_unit_drift')
            path.unlink()
    pointer = ROOT / 'current'
    if pointer.is_symlink():
        require(os.readlink(pointer) == str(ROOT / 'releases' / PACKAGE['TAR_SHA']), 'rollback_pointer_drift')
        pointer.unlink()
    else:
        require(not pointer.exists(), 'rollback_foreign_pointer')
    run('systemctl', 'daemon-reload')
    after = INSPECT['inspect']()
    require(protected(before) == protected(after), 'rollback_protected_changed')
    result = {'status': 'ROLLED_BACK_MONITORS_STOPPED_STATE_RETAINED', 'at': datetime.now(timezone.utc).isoformat(),
              'retained': [str(STATE), str(HEARTBEAT), str(ROOT / 'releases'), str(point)],
              'units': {name: after['units'][name] for name in UNITS}, 'producerAndSenderUnchanged': True}
    save(point, 'rolled-back.json', result)
    return result


def main():
    global OPERATION_DEADLINE
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['stage', 'activate', 'verify', 'rollback'])
    parser.add_argument('--restore-point', required=True)
    args = parser.parse_args()
    monotonic_now = time.monotonic()
    now = datetime.now(timezone.utc)
    OPERATION_DEADLINE = operation_deadline(args.action, now, monotonic_now=monotonic_now)
    INSPECT['set_deadline'](OPERATION_DEADLINE)
    INSPECT['WindowWait'] = WindowWait
    point = point_path(args.restore_point, exists=args.action != 'stage')
    raw = read_stdin_limited(8_000_001) if args.action == 'stage' else b''
    check_deadline()
    at, fds = operational_guard(args.action)
    try:
        if args.action == 'stage':
            result = stage(point, raw)
        elif args.action == 'activate':
            result = activate(point)
        elif args.action == 'verify':
            result = verify(point)
        else:
            result = rollback(point)
        print(json.dumps({'windowAt': at, 'restorePoint': str(point), **result}, ensure_ascii=False, indent=2))
    finally:
        for fd in fds:
            os.close(fd)


if __name__ == '__main__':
    try:
        main()
    except (WindowWait, BlockingIOError) as error:
        print(json.dumps({'status': 'WAIT_WINDOW', 'reasonCode': str(error)}))
        raise SystemExit(75)
    except Exception as error:
        # No stderr from an arbitrary existing service/command is exposed.
        print(json.dumps({'status': 'STOP', 'reasonCode': str(error) if isinstance(error, RuntimeError) else type(error).__name__,
                          'note': 'Keep receipts and private state; inspect before retry or rollback'}))
        raise SystemExit(1)
