#!/usr/bin/env python3
"""Owner-executed OPS-11 activation/acceptance/withdrawal, injected ASSETS only.

No FinMind call, npm, build, payload rebuild or site write. The actual daily
service is a production execution, not a destructive failure-injection test.
"""
import argparse
from datetime import date, datetime, timedelta
import fcntl
import grp
import hashlib
import json
import os
import pwd
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tempfile
import urllib.request
from zoneinfo import ZoneInfo

ROOT = Path('/opt/jcv-imap')
DATA = Path('/var/lib/jcv-imap')
DEPLOYMENT_DATE = None
MUTATION_STARTED = False
GUARD_WRITERS = None
GUARD_TIMERS = None
GUARD_TIMERS_REQUIRED = True
TIMER_RESERVE_SECONDS = 180
OPERATION_BUDGET_SECONDS = 300
SITE = Path('/srv/jcv-imap/site')
OLD = '52d0d66271f1abc453d31593c5f7df2980ac385cbb72f0ae5eea116c9c9f0ec7'
NEW = '07ae0af658019b68c1a71082d4f614be99e1356bc520128795545ace2e00d5d1'
MANIFEST = 'd95c8432cb0380ad955f0ae3b3753a7d94099db25cb9dda4adb1ee05821f0917'
FILES = {
 '/etc/jcv-imap-ledger.conf': ('ledger.conf', 0o600),
 '/etc/systemd/system/jcv-imap.service.d/40-ops11-ledger.conf': ('publisher.conf', 0o644),
 '/etc/systemd/system/jcv-imap-ledger.service': ('ledger.service', 0o644),
 '/etc/systemd/system/jcv-imap-ledger.timer': ('ledger.timer', 0o644),
 '/etc/systemd/system/jcv-imap-ledger.service.d/20-ops11.conf': ('ledger-hardening.conf', 0o644),
 '/etc/systemd/system/jcv-imap-ledger-export.service': ('export.service', 0o644),
 '/etc/systemd/system/jcv-imap-ledger-export.timer': ('export.timer', 0o644),
 '/opt/jcv-imap/bin/export-ledger-events.py': ('export-events.py', 0o755),
}


class WindowWait(RuntimeError):
    """No operation was dispatched; waiting is not a withdrawal failure."""


class NativeCommandError(RuntimeError):
    def __init__(self, error):
        super().__init__('native_command_failed')
        self.command = list(error.cmd)
        self.exit_code = error.returncode
        self.stdout = error.stdout or ''
        self.stderr_sha256 = hashlib.sha256((error.stderr or '').encode()).hexdigest()


def require(value, code):
    if not value:
        raise RuntimeError(code)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(*args):
    if args and args[0] == 'systemctl' and len(args) > 1 and args[1] in {'start', 'stop', 'enable', 'disable', 'daemon-reload', 'reset-failed'}:
        mark_mutation()
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=180, check=True).stdout
    except subprocess.CalledProcessError as error:
        raise NativeCommandError(error) from None


def show(unit, field):
    try:
        return run('systemctl', 'show', unit, '--value', '--property=' + field).strip()
    except NativeCommandError as error:
        if field == 'LoadState' and error.stdout.strip() == 'not-found':
            return 'not-found'
        raise


def atomic(path, data, mode):
    mark_mutation()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    fd, name = tempfile.mkstemp(prefix='.ops11-', dir=path.parent)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(name, mode)
    os.chown(name, 0, 0)
    os.replace(name, path)


def switch(target):
    target_path = Path(target)
    if not target_path.is_absolute():
        target_path = ROOT / target_path
    require(target_path.parent == ROOT / 'releases' and target_path.is_dir() and not target_path.is_symlink(), 'program_pointer')
    assert_guard_state()
    mark_mutation()
    temporary = ROOT / ('.ops11-current-' + str(os.getpid()))
    temporary.symlink_to(target)
    os.replace(temporary, ROOT / 'current')


def site_state():
    return {'current': os.readlink(SITE / 'current'), 'statusSha256': sha(data_bytes(SITE / 'status.json', root=SITE))}


def counter_state():
    return {name: sha(data_bytes(DATA / 'state' / name))
            for name in ['finmind-calls.json', 'finmind-quota.json']}


def configure_deployment_date(value):
    global DEPLOYMENT_DATE
    require(isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', value), 'deployment_date_required')
    try:
        DEPLOYMENT_DATE = date.fromisoformat(value)
    except ValueError:
        raise RuntimeError('deployment_date_invalid') from None


def window_now():
    require(DEPLOYMENT_DATE is not None, 'deployment_date_required')
    now = datetime.now(ZoneInfo('Asia/Taipei'))
    if now.date() < DEPLOYMENT_DATE:
        raise WindowWait('deployment_not_started')
    if now.date() != DEPLOYMENT_DATE or now.hour >= 15:
        raise WindowWait('window_expired')
    if now.weekday() == 5 and (9, 50) <= (now.hour, now.minute) < (10, 35):
        raise WindowWait('saturday_publisher_window')
    if now.minute in {4, 5, 6, 34, 35, 36}:
        raise WindowWait('watchdog_window')
    return now


def data_permissions(include_children=False):
    rows = []
    roots = [DATA / 'prediction-ledger', DATA / 'runs/ledger-failures', DATA / 'ledger-exports']
    def visit(path, top=False, private_export=False):
        meta = path.lstat()
        directory = stat.S_ISDIR(meta.st_mode)
        require(directory or stat.S_ISREG(meta.st_mode), 'data_permission_type_mismatch')
        mode = stat.S_IMODE(meta.st_mode)
        allowed = {0o700} if top or (directory and private_export) else ({0o700, 0o750} if directory else {0o600})
        rows.append({'path': str(path), 'uid': meta.st_uid, 'gid': meta.st_gid,
                     'owner': pwd.getpwuid(meta.st_uid).pw_name, 'group': grp.getgrgid(meta.st_gid).gr_name,
                     'mode': format(mode, '04o'), 'type': 'directory' if directory else 'file'})
        require((not top or directory) and meta.st_uid == 998 and meta.st_gid == 998 and mode in allowed,
                'data_permission_mismatch')
        if directory and include_children:
            for child in sorted(path.iterdir()):
                visit(child, private_export=private_export)
    for root in roots:
        visit(root, top=True, private_export=root == roots[-1])
    return rows


def data_bytes(path, *, root=None):
    # Traverse runtime-owned paths relative to a fixed dirfd, never through symlinks.
    root = DATA if root is None else root
    require(root in {DATA, SITE}, 'data_root_invalid')
    relative = path.relative_to(root)
    require(relative.parts and '..' not in relative.parts, 'data_path_invalid')
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in relative.parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(relative.parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, 'rb') as stream:
            require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), 'data_file_not_regular')
            return stream.read()
    finally:
        os.close(directory)


def new_export_batch(requested_at, invocation):
    candidates = []
    kinds = {'adoption', 'adoption-intent', 'adoption-link', 'prediction', 'reconciliation',
             'coverage', 'daily', 'failure', 'snapshot', 'outbox-completed', 'measurement',
             'runs/ledger-adoptions', 'runs/ledger-failures', 'runs/ledger-module-failure'}
    for directory in sorted((DATA / 'ledger-exports').glob('batch-*')):
        require(stat.S_ISDIR(directory.lstat().st_mode), 'export_batch_not_directory')
        receipt = json.loads(data_bytes(directory / 'receipt.json'))
        at = datetime.fromisoformat(receipt['at'].replace('Z', '+00:00'))
        if at < requested_at or receipt.get('invocationID') != invocation:
            continue
        raw = data_bytes(directory / 'manifest.json')
        manifest = json.loads(raw)
        rows = manifest['files']
        require(manifest['schema'] == 'imap.ledger-export/v1' and isinstance(rows, list)
                and sha(raw) == receipt['manifestSha256'] and receipt['eventCount'] == len(rows)
                and receipt['status'] == 'EXPORTED_PENDING_P4_GITHUB_READBACK'
                and receipt['sourceStable'] is True and receipt['backupSuccessful'] is False
                and receipt['externalCalls'] == 0, 'new_export_manifest_mismatch')
        names = set()
        total = 0
        for row in rows:
            name = PurePosixPath(row['path'])
            require(not name.is_absolute() and '..' not in name.parts and str(name) == row['path']
                    and str(name.parent) in kinds and re.fullmatch('[a-f0-9]{64}', row['sha256'])
                    and name.name == row['sha256'] + '.json' and row['path'] not in names, 'export_event_path_invalid')
            names.add(row['path'])
            event = data_bytes(directory / 'events' / name)
            require(sha(event) == row['sha256'] and len(event) == row['bytes'], 'export_event_readback_mismatch')
            total += len(event)
        require(total == receipt['bytes'], 'export_byte_count_mismatch')
        candidates.append((at, {'directory': str(directory), 'at': receipt['at'],
                               'manifestSha256': sha(raw), 'eventCount': len(rows), 'bytes': total,
                               'invocationID': invocation}))
    require(bool(candidates), 'new_export_batch_missing')
    return max(candidates, key=lambda item: item[0])[1]



def mark_mutation():
    global MUTATION_STARTED
    MUTATION_STARTED = True


def writer_snapshot():
    values = {}
    for unit in ['jcv-imap.service', 'jcv-imap-watchdog.service']:
        row = {field: show(unit, field) for field in ['LoadState', 'MainPID', 'ControlPID', 'InvocationID']}
        require(row['LoadState'] == 'loaded' and row['MainPID'] != '' and row['ControlPID'] != '',
                'writer_state_unknown')
        if row['MainPID'] != '0' or row['ControlPID'] != '0':
            raise WindowWait('writer_running')
        values[unit] = row
    return values


def timer_snapshot():
    return {unit: {field: show(unit, field) for field in
                  ['LoadState', 'ActiveState', 'UnitFileState', 'NextElapseUSecRealtime']}
            for unit in ['jcv-imap.timer', 'jcv-imap-watchdog.timer']}


def timer_gap(values, *, required=True):
    for row in values.values():
        require(row.get('LoadState') == 'loaded', 'timer_state_unknown')
        if required:
            require(row.get('ActiveState') == 'active' and row.get('UnitFileState') == 'enabled',
                    'timer_state_changed')
        if row.get('ActiveState') == 'inactive':
            continue
        require(row.get('ActiveState') == 'active', 'timer_state_unknown')
        try:
            next_at = datetime.strptime(row['NextElapseUSecRealtime'], '%a %Y-%m-%d %H:%M:%S UTC').replace(tzinfo=ZoneInfo('UTC'))
        except (KeyError, ValueError):
            raise RuntimeError('timer_next_unknown') from None
        if (next_at - datetime.now(ZoneInfo('UTC'))).total_seconds() < TIMER_RESERVE_SECONDS + OPERATION_BUDGET_SECONDS:
            raise WindowWait('timer_too_close')


def assert_guard_state():
    # CLI always sets these while holding both locks; direct offline unit calls do not.
    if GUARD_WRITERS is None:
        return
    require(writer_snapshot() == GUARD_WRITERS, 'writer_changed_during_ledger_operation')
    timers = timer_snapshot()
    # Reserve the operation budget once at entry. Elapsed time alone is not drift.
    state_fields = ['LoadState', 'ActiveState', 'UnitFileState']
    require({name: tuple(row.get(field) for field in state_fields) for name, row in timers.items()}
            == {name: tuple(row.get(field) for field in state_fields) for name, row in GUARD_TIMERS.items()},
            'timer_state_changed')
    require({name: row.get('NextElapseUSecRealtime') for name, row in timers.items()}
            == {name: row.get('NextElapseUSecRealtime') for name, row in GUARD_TIMERS.items()},
            'timer_next_changed_during_operation')


def guard(point, allow_writer_marker=False, action='activate'):
    require(os.geteuid() == 0, 'root_required')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for suffix, expected in [('instance/name', 'jcv-dev'), ('project/project-id', 'jcv-dev-joyce-20260605'),
                             ('instance/id', '6713727124463636319')]:
        req = urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/' + suffix,
                                     headers={'Metadata-Flavor': 'Google'})
        require(opener.open(req, timeout=5).read().decode() == expected, 'wrong_host')
    point = point.resolve(strict=True)
    require(point.parent == ROOT / 'backups' and point.name.startswith('ops11-') and point.stat().st_uid == 0
            and stat.S_IMODE(point.stat().st_mode) == 0o700, 'restore_point')
    global GUARD_WRITERS, GUARD_TIMERS, GUARD_TIMERS_REQUIRED
    fds = []
    try:
        for path in [ROOT / '.deployment.lock', DATA / 'state/run.lock']:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            fds.append(fd)
            require(stat.S_ISREG(os.fstat(fd).st_mode), 'lock_not_regular')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise WindowWait('writer_lock_busy') from None
        GUARD_WRITERS = writer_snapshot()
        GUARD_TIMERS = timer_snapshot()
        GUARD_TIMERS_REQUIRED = action != 'rollback'
        timer_gap(GUARD_TIMERS, required=GUARD_TIMERS_REQUIRED)
        if not allow_writer_marker:
            require(not ((DATA / 'prediction-ledger/.writer').exists() or (DATA / 'prediction-ledger/.writer').is_symlink()),
                    'ledger_writer_exists_do_not_remove')
        return point, fds
    except BaseException:
        for fd in reversed(fds):
            os.close(fd)
        raise


def readback():
    names = ['jcv-imap.service', 'jcv-imap.timer', 'jcv-imap-ledger.service', 'jcv-imap-ledger.timer',
             'jcv-imap-ledger-export.service', 'jcv-imap-ledger-export.timer']
    props = ['User', 'Group', 'LoadState', 'ActiveState', 'UnitFileState', 'MainPID', 'Result',
             'ExecMainStatus', 'PrivateNetwork', 'NoNewPrivileges', 'ProtectHome', 'ProtectSystem',
             'ReadWritePaths', 'InaccessiblePaths', 'TimeoutStartUSec', 'NextElapseUSecRealtime',
             'WorkingDirectory', 'UMask', 'ExecStart', 'ExecMainStartTimestamp', 'ExecMainExitTimestamp',
             'CPUUsageNSec', 'MemoryPeak', 'EnvironmentFiles', 'StartLimitIntervalUSec',
             'StartLimitBurst', 'Restart', 'RestartUSec', 'MemoryMax']
    result = {}
    for unit in names:
        loaded = show(unit, 'LoadState')
        result[unit] = ({'LoadState': loaded} if loaded == 'not-found'
                        else {field: show(unit, field) for field in props})
    import shlex
    for unit in ['jcv-imap.service', 'jcv-imap-ledger.service', 'jcv-imap-ledger-export.service']:
        if result[unit].get('LoadState') == 'not-found':
            continue
        environment = show(unit, 'Environment')
        defaults = {key: value for entry in shlex.split(environment) if '=' in entry
                    for key, value in [entry.split('=', 1)]
                    if key in {'PATH', 'IMAP_REPO_ROOT', 'IMAP_DATA_ROOT', 'IMAP_LEDGER_ROOT'}}
        result[unit]['environmentDefaults'] = defaults
        result[unit]['PATH'] = defaults.get('PATH', '')
    return result


def assert_units(units, timers_enabled=False):
    # Required sandbox values must fail closed, including unknown/blank readback.
    for unit in ['jcv-imap-ledger.service', 'jcv-imap-ledger-export.service']:
        values = units[unit]
        expected = {'LoadState': 'loaded', 'User': 'jcv-imap', 'Group': 'jcv-imap',
                    'PrivateNetwork': 'yes', 'ProtectSystem': 'strict', 'ProtectHome': 'yes',
                    'NoNewPrivileges': 'yes', 'UMask': '0077', 'WorkingDirectory': str(ROOT / 'current')}
        expected['PATH'] = ('/opt/jcv-imap/runtime/bin:/usr/bin:/bin'
                            if unit == 'jcv-imap-ledger.service' else '/usr/bin:/bin')
        for prop, value in expected.items():
            require(values.get(prop) == value, 'merged_unit_mismatch:' + unit + ':' + prop)
        writable = ({str(DATA / 'prediction-ledger'), str(DATA / 'runs/ledger-failures')}
                    if unit == 'jcv-imap-ledger.service' else {str(DATA / 'ledger-exports')})
        require(set(values.get('ReadWritePaths', '').split()) == writable,
                'merged_unit_mismatch:' + unit + ':ReadWritePaths')
        inaccessible = {path.lstrip('-') for path in values.get('InaccessiblePaths', '').split()}
        require({'/etc/jcv-imap.env', '/etc/nginx'} <= inaccessible,
                'merged_unit_mismatch:' + unit + ':InaccessiblePaths')
    ledger = units['jcv-imap-ledger.service']
    require(ledger.get('TimeoutStartUSec') == '30min', 'ledger_timeout_not_bounded')
    require(re.search(r'exec node [\"\']?lecture/新手投資講座/industry-map/ledger/daily\.mjs(?:[\"\']|\s)',
                      ledger.get('ExecStart', '')), 'ledger_cli_not_relative')
    publisher = units['jcv-imap.service']
    require(publisher.get('environmentDefaults', {}).get('IMAP_LEDGER_ROOT') == str(DATA / 'prediction-ledger'),
            'publisher_ledger_default_missing')
    require('/etc/jcv-imap-ledger.conf (ignore_errors=yes)' in publisher.get('EnvironmentFiles', ''),
            'publisher_environment_file_not_optional')
    exporter = units['jcv-imap-ledger-export.service']
    require(exporter.get('StartLimitIntervalUSec') == '10min' and exporter.get('StartLimitBurst') == '5'
            and exporter.get('Restart') == 'on-failure' and exporter.get('RestartUSec') == '1min',
            'export_retry_not_bounded')
    require(exporter.get('MemoryMax') == '1073741824', 'export_memory_not_bounded')
    if timers_enabled:
        for unit in ['jcv-imap-ledger.timer', 'jcv-imap-ledger-export.timer']:
            require(units[unit].get('ActiveState') == 'active' and units[unit].get('UnitFileState') == 'enabled'
                    and units[unit].get('NextElapseUSecRealtime') not in {None, '', '0', 'n/a'},
                    'timer_not_enabled_or_scheduled:' + unit)


def activate(point):
    now = window_now()
    require((ROOT / 'current').resolve() == ROOT / 'releases' / OLD, 'current_changed')
    baseline_manifest_raw = (point / 'program/bundle-manifest.json').read_bytes()
    require((ROOT / 'current/bundle-manifest.json').read_bytes() == baseline_manifest_raw, 'current_manifest_changed')
    for row in json.loads(baseline_manifest_raw)['files']:
        require(sha((ROOT / 'current' / row['path']).read_bytes()) == row['sha256'], 'current_program_inplace_drift')
    account = pwd.getpwnam('jcv-imap')
    require(account.pw_uid == 998 and account.pw_gid == 998, 'runtime_identity_changed')
    staged = json.loads((point / 'staged.json').read_bytes())
    require(staged['candidate'] == NEW, 'staged_candidate')
    require(staged.get('deploymentDate') == DEPLOYMENT_DATE.isoformat(), 'staged_deployment_date_mismatch')
    require(sha((ROOT / 'bin/imap-admin').read_bytes()) == staged['helperSha256']
            and sha((ROOT / 'approved-bundles.json').read_bytes()) == staged['approvedSha256'], 'root_control_drift')
    candidate = ROOT / 'releases' / NEW
    require(sha((candidate / 'bundle-manifest.json').read_bytes()) == MANIFEST, 'candidate_manifest')
    for row in json.loads((candidate / 'bundle-manifest.json').read_bytes())['files']:
        require(sha((candidate / row['path']).read_bytes()) == row['sha256'], 'candidate_file_drift')
    before_site = site_state()
    for name in FILES:
        require(not Path(name).exists() and not Path(name).is_symlink(), 'new_control_path_already_exists')
    require(set(ASSETS) == {asset for asset, _ in FILES.values()} | {'wrapper'}, 'asset_set')
    receipt = json.loads((point / 'receipt.json').read_bytes())
    require(sha((ROOT / 'bin/run-production.sh').read_bytes()) == next(row['sha256'] for row in receipt['files']
            if row['path'] == str(ROOT / 'bin/run-production.sh')), 'wrapper_drift')
    directories = [DATA / 'prediction-ledger', DATA / 'runs/ledger-failures', DATA / 'ledger-exports']
    for directory in directories:
        if directory.exists() or directory.is_symlink():
            meta = directory.lstat()
            require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == 998 and meta.st_gid == 998
                    and stat.S_IMODE(meta.st_mode) == 0o700, 'existing_data_directory_mismatch')
    import uuid
    acceptance = 'daily-attempt-' + DEPLOYMENT_DATE.isoformat() + '-' + uuid.uuid4().hex + '.json'
    require(not (point / acceptance).exists() and not (point / acceptance).is_symlink(), 'acceptance_path_exists')
    assert_guard_state()
    mark_mutation()
    (point / 'activation-intent.json').write_text(json.dumps({'newPaths': list(FILES), 'siteBefore': before_site,
        'deploymentDate': DEPLOYMENT_DATE.isoformat(), 'acceptanceFile': acceptance}, indent=2) + '\n')
    (point / 'activation-intent.json').chmod(0o600)
    # New runtime data directories are kept on withdrawal, even if a run fails.
    for directory in directories:
        if not directory.exists():
            directory.mkdir(mode=0o700)
            os.chown(directory, 998, 998)
    permissions = data_permissions(include_children=True)
    for name, (asset, mode) in FILES.items():
        atomic(Path(name), ASSETS[asset].encode(), mode)
    verify = run('systemd-analyze', 'verify', '/etc/systemd/system/jcv-imap-ledger.service',
                 '/etc/systemd/system/jcv-imap-ledger.timer', '/etc/systemd/system/jcv-imap-ledger-export.service',
                 '/etc/systemd/system/jcv-imap-ledger-export.timer')
    calendar = {time: run('systemd-analyze', 'calendar', '*-*-* ' + time + ' Asia/Taipei') for time in ['00:05:00', '00:15:00']}
    run('systemctl', 'daemon-reload')
    assert_units(readback())
    switch(str(candidate))
    # The old wrapper remains usable until PID1 has loaded and verified defaults.
    atomic(ROOT / 'bin/run-production.sh', ASSETS['wrapper'].encode(), 0o755)
    run('systemctl', 'enable', '--now', 'jcv-imap-ledger.timer', 'jcv-imap-ledger-export.timer')
    require(before_site == site_state(), 'site_changed_unexpectedly_stop_and_withdraw')
    units = readback()
    assert_units(units, timers_enabled=True)
    return {'status': 'INSTALLED_ACCEPTANCE_PENDING', 'at': now.isoformat(), 'program': str(candidate),
            'unitVerifyStdout': verify, 'calendar': calendar, 'site': before_site, 'units': units,
            'dataPermissions': permissions, 'deploymentDate': DEPLOYMENT_DATE.isoformat(), 'acceptanceFile': acceptance,
            'note': 'No publisher start; no site, quota or market-data write by this controller'}


def service_state(unit):
    values = {field: show(unit, field) for field in ['ActiveState', 'SubState', 'MainPID', 'ControlPID',
              'Job', 'Result', 'ExecMainStatus', 'ExecMainStartTimestampMonotonic', 'InvocationID']}
    require(all(values[field].isdigit() for field in ['MainPID', 'ControlPID', 'ExecMainStartTimestampMonotonic'])
            and values['ActiveState'] in {'active', 'activating', 'deactivating', 'reloading', 'inactive', 'failed'},
            'native_service_readback_unknown:' + unit)
    return values


def service_busy(values):
    job = values.get('Job', '').split()
    return (values['MainPID'] not in {'0', ''} or values['ControlPID'] not in {'0', ''}
            or values['ActiveState'] in {'active', 'activating', 'deactivating', 'reloading'}
            or values['SubState'] == 'auto-restart' or bool(job and job[0] != '0'))


def daily(point):
    window_now()
    require((ROOT / 'current').resolve() == ROOT / 'releases' / NEW, 'wrong_program')
    assert_units(readback(), timers_enabled=True)
    marker = DATA / 'prediction-ledger/.writer'
    if marker.exists() or marker.is_symlink():
        busy = service_busy(service_state('jcv-imap-ledger.service'))
        require(busy or not (marker.exists() or marker.is_symlink()), 'stale_ledger_writer_no_takeover')
    # Each invocation advances or observes one persistent acceptance attempt.
    # A slow native job is pending, never a client timeout reported as failure.
    intent_path = point / 'activation-intent.json'
    require(not intent_path.is_symlink() and intent_path.stat().st_uid == 0
            and stat.S_IMODE(intent_path.stat().st_mode) == 0o600, 'activation_intent_metadata')
    intent = json.loads(intent_path.read_bytes())
    require(intent.get('deploymentDate') == DEPLOYMENT_DATE.isoformat(), 'acceptance_deployment_date_mismatch')
    filename = intent.get('acceptanceFile', '')
    require(re.fullmatch(r'daily-attempt(?:-[0-9A-Za-z_-]+)?\.json', filename), 'acceptance_request_path')
    request = point / filename
    if request.exists():
        require(not request.is_symlink() and request.stat().st_uid == 0
                and stat.S_IMODE(request.stat().st_mode) == 0o600, 'acceptance_request_metadata')
        state = json.loads(request.read_bytes())
    else:
        state = {'schema': 'imap.ops11-acceptance/v2', 'phase': 'ledger', 'requested': False,
                 'startedAt': datetime.now(ZoneInfo('Asia/Taipei')).isoformat(), 'before': counter_state()}
    require(state.get('schema') == 'imap.ops11-acceptance/v2', 'acceptance_request_schema_mismatch')
    def save():
        atomic(request, (json.dumps(state, ensure_ascii=False, indent=2) + '\n').encode(), 0o600)
    if state['phase'] == 'complete':
        return {**state['result'], 'reusedAcceptanceReceipt': True}
    started = datetime.fromisoformat(state['startedAt'])
    before = state['before']
    unit = 'jcv-imap-ledger.service' if state['phase'] == 'ledger' else 'jcv-imap-ledger-export.service'
    native = service_state(unit)
    if not state['requested'] and not service_busy(native):
        if state['phase'] == 'export':
            run('systemctl', 'reset-failed', unit)
            native = service_state(unit)
            if service_busy(native):
                return {'status': 'NATIVE_SERVICE_PENDING', 'unit': unit, 'phase': state['phase'], 'native': native}
        state['priorInvocation'] = native['InvocationID']
        state['requestedAt'] = datetime.now(ZoneInfo('Asia/Taipei')).isoformat()
        save()
        run('systemctl', 'start', '--no-block', unit)
        state['requested'] = True
        save()
        return {'status': 'NATIVE_SERVICE_PENDING', 'unit': unit, 'phase': state['phase'],
                'startedAt': state['startedAt'], 'note': 'Repeat this daily action to read back; do not start a second attempt'}
    if service_busy(native) or not state['requested']:
        return {'status': 'NATIVE_SERVICE_PENDING', 'unit': unit, 'phase': state['phase'], 'native': native}
    invocation = native['InvocationID']
    if not re.fullmatch('[a-f0-9]{32}', invocation) or invocation == '0' * 32 or invocation == state['priorInvocation']:
        return {'status': 'NATIVE_SERVICE_PENDING', 'unit': unit, 'phase': state['phase'],
                'native': native, 'note': 'New execution not yet observed'}
    require(native['ActiveState'] != 'failed' and native['Result'] == 'success' and native['ExecMainStatus'] == '0',
            'native_service_failed:' + unit)
    after = counter_state()
    require(before == after, 'finmind_counters_changed')
    if state['phase'] == 'export':
        batch = new_export_batch(datetime.fromisoformat(state['requestedAt']), invocation)
        permissions = data_permissions(include_children=True)
        result = {'status': 'DAILY_AND_EXPORT_EXECUTED', 'reportPath': state['reportPath'], 'report': state['report'],
                  'counterHashesBefore': before, 'counterHashesAfter': after,
                  'du': run('du', '-sb', str(DATA / 'prediction-ledger'), str(DATA / 'ledger-exports')),
                  'units': readback(), 'githubBackupSuccessful': False,
                  'exportBatch': batch, 'dataPermissions': permissions,
                  'nextNaturalPublisher': 'pending; pre-existing G-DATA-03 is outside OPS-11'}
        state.update(phase='complete', result=result)
        save()
        return result
    date = (started.date() - timedelta(days=1)).isoformat()
    found = []
    for path in (DATA / 'prediction-ledger/daily').glob('*.json'):
        raw = data_bytes(path)
        require(sha(raw) == path.stem, 'report_hash')
        report = json.loads(raw)
        if report['asOfDate'] == date and datetime.fromisoformat(report['generatedAt'].replace('Z', '+00:00')) >= started:
            found.append((report['generatedAt'], path, report))
    require(bool(found), 'new_dated_daily_report_missing')
    _, path, report = max(found, key=lambda item: item[0])
    state.update(phase='export', requested=False, reportPath=str(path),
                 report={key: report.get(key) for key in ['asOfDate', 'generatedAt', 'reportStatus', 'independentSamples', 'externalCalls']})
    save()
    return {'status': 'NATIVE_SERVICE_PENDING', 'phase': 'export', 'reportPath': str(path),
            'note': 'Ledger completed; repeat daily action to request the export'}


def own_services_idle(units):
    states = {}
    for unit in units:
        loaded = show(unit, 'LoadState')
        if loaded == 'not-found':
            states[unit] = {'LoadState': loaded}
            continue
        require(loaded == 'loaded', 'own_service_readback_unknown:' + unit)
        values = {field: show(unit, field) for field in ['MainPID', 'ControlPID', 'ActiveState', 'SubState', 'Job']}
        require(values['MainPID'].isdigit() and values['ControlPID'].isdigit()
                and values['ActiveState'] in {'active', 'activating', 'deactivating', 'reloading', 'inactive', 'failed'},
                'own_service_readback_unknown:' + unit)
        if service_busy(values):
            raise WindowWait('wait_for_ledger_or_export_to_finish')
        states[unit] = {'LoadState': loaded, **values}
    return states


def stop_owned_units(point):
    owned = []
    # Validate ownership of all known units before disabling any timer.
    for kind in ['timer', 'service']:
        for prefix in ['jcv-imap-ledger', 'jcv-imap-ledger-export']:
            unit = prefix + '.' + kind
            name = next((name for name in FILES if Path(name).name == unit), None)
            if name is None:
                continue
            path = Path(name)
            if path.exists() or path.is_symlink():
                require(not path.is_symlink() and path.stat().st_uid == 0
                        and path.read_bytes() == ASSETS[FILES[name][0]].encode(), 'foreign_ledger_unit_do_not_stop')
            elif not (point / 'activation-intent.json').is_file():
                continue
            loaded = show(unit, 'LoadState')
            require(loaded in {'loaded', 'not-found'}, 'own_unit_readback_unknown:' + unit)
            if loaded == 'loaded':
                owned.append(unit)
    services = [unit for unit in owned if unit.endswith('.service')]
    own_services_idle(services)  # Busy catch-up exits before mutation; never SIGTERM a writer.
    stopped = []
    for unit in [unit for unit in owned if unit.endswith('.timer')]:
        run('systemctl', 'disable', '--now', unit)
        stopped.append(unit)
    # A job already queued before timer disable may have started in between.
    # Wait for it naturally and retry rollback; never stop a service or remove .writer.
    idle = own_services_idle(services)
    return stopped, idle


def rollback(point):
    # Disable own timers after jobs finish; leave a busy writer running.
    stopped, idle_services = stop_owned_units(point)
    before_site = site_state()
    require((ROOT / 'current').resolve() in {ROOT / 'releases' / OLD, ROOT / 'releases' / NEW}, 'foreign_current_do_not_overwrite')
    receipt = json.loads((point / 'receipt.json').read_bytes())
    require(receipt['previousBundleSha256'] == OLD, 'wrong_baseline')
    originals = {row['path']: row for row in receipt['files']}
    # Validate every recovery input before altering the publisher or control files.
    contents = {}
    for name, row in originals.items():
        content = (point / row['backup']).read_bytes()
        require(sha(content) == row['sha256'], 'restore_file_hash')
        contents[name] = content
    baseline_manifest = (point / 'program/bundle-manifest.json').read_bytes()
    require((ROOT / 'releases' / OLD / 'bundle-manifest.json').read_bytes() == baseline_manifest,
            'old_manifest_drift')
    for row in json.loads(baseline_manifest)['files']:
        require(sha((ROOT / 'releases' / OLD / row['path']).read_bytes()) == row['sha256'], 'old_program_drift')
    # Do not overwrite a concurrent O1/JC-51 change while withdrawing this task.
    helper_before = (point / originals[str(ROOT / 'bin/imap-admin')]['backup']).read_bytes()
    manifest = json.loads((ROOT / 'releases' / NEW / 'bundle-manifest.json').read_bytes()) if (ROOT / 'releases' / NEW).exists() else None
    expected_helper = None
    if manifest:
        names = sorted(row['path'] for row in manifest['files'] if row['path'].startswith('lecture/新手投資講座/industry-map/ledger/'))
        expected_helper = helper_before.replace(b'def bundle_path(name):\n',
            b'def bundle_path(name):\n' + (' if name in ' + repr(tuple(names)) + ': return True\n').encode(), 1)
    approved_before = (point / originals[str(ROOT / 'approved-bundles.json')]['backup']).read_bytes()
    approved_after = json.loads(approved_before)
    if NEW not in approved_after['bundleSha256']:
        approved_after['bundleSha256'].append(NEW)
    approved_after = (json.dumps(approved_after, ensure_ascii=False, indent=2) + '\n').encode()
    require((ROOT / 'bin/imap-admin').read_bytes() in [helper_before, expected_helper], 'foreign_helper_do_not_overwrite')
    require((ROOT / 'approved-bundles.json').read_bytes() in [approved_before, approved_after], 'foreign_allowlist_do_not_overwrite')
    wrapper_before = (point / originals[str(ROOT / 'bin/run-production.sh')]['backup']).read_bytes()
    require((ROOT / 'bin/run-production.sh').read_bytes() in [wrapper_before, ASSETS['wrapper'].encode()], 'foreign_wrapper_do_not_overwrite')
    for name, (asset, _) in FILES.items():
        path = Path(name)
        if path.exists() or path.is_symlink():
            require(not path.is_symlink(), 'foreign_control_symlink')
            permitted = [ASSETS[asset].encode()]
            if name in originals:
                permitted.append((point / originals[name]['backup']).read_bytes())
            require(path.read_bytes() in permitted, 'foreign_control_do_not_overwrite')
            require(path.stat().st_uid == 0 or (name in originals and path.stat().st_uid == originals[name]['uid']),
                    'created_control_drift')
    allowed = {str(ROOT / 'bin/imap-admin'), str(ROOT / 'approved-bundles.json'), str(ROOT / 'bin/run-production.sh')}
    def restore_or_remove(name):
        path = Path(name)
        if name in originals:
            row = originals[name]
            atomic(path, contents[name], row['mode'])
            os.chown(path, row['uid'], row['gid'])
        elif path.exists() or path.is_symlink():
            path.unlink()  # Only the explicit OPS-11 control paths above; never events/locks/site.
    wrapper_name = str(ROOT / 'bin/run-production.sh')
    restore_or_remove(wrapper_name)
    switch(receipt['programCurrent'])
    config_names = {name for name, (asset, _) in FILES.items() if asset == 'ledger.conf'}
    for name in sorted((allowed | set(FILES)) - {wrapper_name} - config_names):
        restore_or_remove(name)
    run('systemctl', 'daemon-reload')
    # PID1 no longer refers to the optional file; the original wrapper is active.
    for name in sorted(config_names):
        restore_or_remove(name)
    require(site_state() == before_site, 'site_changed_during_withdrawal')
    return {'status': 'WITHDRAWN_EVENTS_RETAINED', 'programCurrent': os.readlink(ROOT / 'current'),
            'site': before_site, 'units': readback(), 'stoppedOwnUnits': stopped,
            'idleOwnServices': idle_services, 'serviceStopSent': False,
            'retained': ['prediction-ledger including .writer', 'ledger-failures', 'ledger-exports', 'program releases', 'backup']}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['activate', 'daily', 'rollback'])
    parser.add_argument('--restore-point', type=Path, required=True)
    parser.add_argument('--deployment-date')
    args = parser.parse_args()
    if args.action in {'activate', 'daily'}:
        configure_deployment_date(args.deployment_date)
        window_now()  # A watchdog PID during its window is a wait, not withdrawal.
    point, fds = guard(args.restore_point, allow_writer_marker=args.action in {'rollback', 'daily'}, action=args.action)
    try:
        result = {'activate': activate, 'daily': daily, 'rollback': rollback}[args.action](point)
        assert_guard_state()
        mark_mutation()
        result['mutationStarted'] = MUTATION_STARTED
        stamp = datetime.now(ZoneInfo('Asia/Taipei')).strftime('%Y%m%dT%H%M%S%f%z')
        path = point / (args.action + '-' + stamp + '.json')
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        path.chmod(0o600)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        for fd in reversed(fds):
            os.close(fd)


def cli():
    global MUTATION_STARTED, GUARD_WRITERS, GUARD_TIMERS
    MUTATION_STARTED = False
    GUARD_WRITERS = GUARD_TIMERS = None
    try:
        main()
    except Exception as error:
        changed = MUTATION_STARTED
        waiting = isinstance(error, WindowWait) and not changed
        result = {'status': 'WAIT_WINDOW' if waiting else ('STOP_NEEDS_WITHDRAWAL_RECEIPT' if changed else 'STOP_NO_CHANGE'),
                  'reasonCode': str(error) if isinstance(error, RuntimeError) else type(error).__name__,
                  'mutationStarted': changed, 'withdrawalRequired': changed}
        if waiting:
            result['retryable'] = str(error) in {'watchdog_window', 'saturday_publisher_window', 'timer_too_close', 'writer_lock_busy', 'writer_running', 'wait_for_ledger_or_export_to_finish'}
        if isinstance(error, NativeCommandError):
            result.update(reasonCode='native_command_failed', command=error.command,
                          commandExitCode=error.exit_code, stderrSha256=error.stderr_sha256)
        print(json.dumps(result))
        return 75 if waiting else 2
    return 0


if __name__ == '__main__':
    raise SystemExit(cli())
