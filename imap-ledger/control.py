#!/usr/bin/env python3
"""Owner-executed OPS-11 activation/acceptance/withdrawal, injected ASSETS only.

No FinMind call, npm, build, payload rebuild or site write. The actual daily
service is a production execution, not a destructive failure-injection test.
"""
import argparse
from datetime import datetime, timedelta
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
SITE = Path('/srv/jcv-imap/site')
OLD = '7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291'
NEW = '51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0'
MANIFEST = 'b3e8838425542c544a6f36751aa37ef8f57d7d5feb295c4c876b28c0f61df677'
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
    temporary = ROOT / ('.ops11-current-' + str(os.getpid()))
    temporary.symlink_to(target)
    os.replace(temporary, ROOT / 'current')


def site_state():
    return {'current': os.readlink(SITE / 'current'), 'statusSha256': sha(data_bytes(SITE / 'status.json', root=SITE))}


def counter_state():
    return {name: sha(data_bytes(DATA / 'state' / name))
            for name in ['finmind-calls.json', 'finmind-quota.json']}


def window_now():
    now = datetime.now(ZoneInfo('Asia/Taipei'))
    if now >= datetime(2026, 11, 16, 15, 0, tzinfo=ZoneInfo('Asia/Taipei')):
        raise WindowWait('window_expired')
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


def guard(point, allow_writer_marker=False):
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
    fds = []
    for path in [ROOT / '.deployment.lock', DATA / 'state/run.lock']:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        fds.append(fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    for unit in ['jcv-imap.service', 'jcv-imap-watchdog.service']:
        require(show(unit, 'MainPID') in {'0', ''} and show(unit, 'ControlPID') in {'0', ''}, 'writer_active')
    if not allow_writer_marker:
        require(not ((DATA / 'prediction-ledger/.writer').exists() or (DATA / 'prediction-ledger/.writer').is_symlink()), 'ledger_writer_exists_do_not_remove')
    return point, fds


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
        require(not directory.exists() and not directory.is_symlink(), 'new_data_path_already_exists')
    (point / 'activation-intent.json').write_text(json.dumps({'newPaths': list(FILES), 'siteBefore': before_site}, indent=2) + '\n')
    (point / 'activation-intent.json').chmod(0o600)
    # New runtime data directories are kept on withdrawal, even if a run fails.
    for directory in directories:
        directory.mkdir(mode=0o700)
        os.chown(directory, 998, 998)
    permissions = data_permissions()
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
            'dataPermissions': permissions,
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
        require(service_busy(service_state('jcv-imap-ledger.service')), 'stale_ledger_writer_no_takeover')
    # Each invocation advances or observes one persistent acceptance attempt.
    # A slow native job is pending, never a client timeout reported as failure.
    request = point / 'daily-attempt.json'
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


def stop_owned_units(point):
    units = []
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
            if show(unit, 'LoadState') == 'not-found':
                continue
            if kind == 'timer':
                run('systemctl', 'disable', '--now', unit)
            else:
                run('systemctl', 'stop', unit)
            # Withdrawal needs jobs stopped, not their failed counters reset.
            # PID1 can unload an inactive unit between stop and reset-failed.
            units.append(unit)
    for unit in [name for name in units if name.endswith('.service')]:
        require(show(unit, 'MainPID') in {'0', ''} and show(unit, 'ControlPID') in {'0', ''},
                'wait_for_ledger_or_export_to_finish')
    return units


def rollback(point):
    # Own jobs stop even if later checks discover a concurrent O1 control change.
    stopped = stop_owned_units(point)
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
            'retained': ['prediction-ledger including .writer', 'ledger-failures', 'ledger-exports', 'program releases', 'backup']}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['activate', 'daily', 'rollback'])
    parser.add_argument('--restore-point', type=Path, required=True)
    args = parser.parse_args()
    if args.action in {'activate', 'daily'}:
        window_now()  # A watchdog PID during its window is a wait, not withdrawal.
    point, fds = guard(args.restore_point, allow_writer_marker=args.action in {'rollback', 'daily'})
    try:
        result = {'activate': activate, 'daily': daily, 'rollback': rollback}[args.action](point)
        stamp = datetime.now(ZoneInfo('Asia/Taipei')).strftime('%Y%m%dT%H%M%S%f%z')
        path = point / (args.action + '-' + stamp + '.json')
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        path.chmod(0o600)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        for fd in reversed(fds):
            os.close(fd)


def cli():
    try:
        main()
    except WindowWait as error:
        print(json.dumps({'status': 'WAIT_WINDOW', 'reasonCode': str(error),
                          'retryable': str(error) == 'watchdog_window', 'withdrawalRequired': False}))
        return 75
    except NativeCommandError as error:
        print(json.dumps({'status': 'STOP_NEEDS_WITHDRAWAL_RECEIPT',
                          'reasonCode': 'native_command_failed', 'command': error.command,
                          'commandExitCode': error.exit_code, 'stderrSha256': error.stderr_sha256}))
        return 2
    except Exception as error:
        print(json.dumps({'status': 'STOP_NEEDS_WITHDRAWAL_RECEIPT',
                          'reasonCode': str(error) if isinstance(error, RuntimeError) else type(error).__name__}))
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(cli())
