#!/usr/bin/env python3
"""Owner-executed OPS-11 activation/acceptance/withdrawal, injected ASSETS only.

No FinMind call, npm, build, payload rebuild or site write. The actual daily
service is a production execution, not a destructive failure-injection test.
"""
import argparse
from datetime import datetime, timedelta
import fcntl
import hashlib
import json
import os
import pwd
from pathlib import Path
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


def require(value, code):
    if not value:
        raise RuntimeError(code)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(*args):
    return subprocess.run(args, capture_output=True, text=True, timeout=180, check=True).stdout


def show(unit, field):
    return run('systemctl', 'show', unit, '--value', '--property=' + field).strip()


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
    return {'current': os.readlink(SITE / 'current'), 'statusSha256': sha((SITE / 'status.json').read_bytes())}


def counter_state():
    return {name: sha((DATA / 'state' / name).read_bytes())
            for name in ['finmind-calls.json', 'finmind-quota.json']}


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
             'CPUUsageNSec', 'MemoryPeak']
    result = {unit: {field: show(unit, field) for field in props} for unit in names}
    import shlex
    for unit in ['jcv-imap.service', 'jcv-imap-ledger.service', 'jcv-imap-ledger-export.service']:
        environment = show(unit, 'Environment')
        result[unit]['PATH'] = next((entry.split('=', 1)[1] for entry in shlex.split(environment) if entry.startswith('PATH=')), '')
    return result


def activate(point):
    now = datetime.now(ZoneInfo('Asia/Taipei'))
    require(now < datetime(2026, 11, 16, 15, 0, tzinfo=ZoneInfo('Asia/Taipei')), 'window_expired')
    require(now.minute not in {4, 5, 6, 34, 35, 36}, 'watchdog_window')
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
            if row['path'] == '/opt/jcv-imap/bin/run-production.sh'), 'wrapper_drift')
    (point / 'activation-intent.json').write_text(json.dumps({'newPaths': list(FILES), 'siteBefore': before_site}, indent=2) + '\n')
    (point / 'activation-intent.json').chmod(0o600)
    # New runtime data directories are kept on withdrawal, even if a run fails.
    for directory in [DATA / 'prediction-ledger', DATA / 'runs/ledger-failures', DATA / 'ledger-exports']:
        require(not directory.exists() and not directory.is_symlink(), 'new_data_path_already_exists')
        directory.mkdir(mode=0o700)
        os.chown(directory, 998, 998)
    for name, (asset, mode) in FILES.items():
        atomic(Path(name), ASSETS[asset].encode(), mode)
    atomic(ROOT / 'bin/run-production.sh', ASSETS['wrapper'].encode(), 0o755)
    verify = run('systemd-analyze', 'verify', '/etc/systemd/system/jcv-imap-ledger.service',
                 '/etc/systemd/system/jcv-imap-ledger.timer', '/etc/systemd/system/jcv-imap-ledger-export.service',
                 '/etc/systemd/system/jcv-imap-ledger-export.timer')
    calendar = {time: run('systemd-analyze', 'calendar', '*-*-* ' + time + ' Asia/Taipei') for time in ['00:05:00', '00:15:00']}
    switch(str(candidate))
    run('systemctl', 'daemon-reload')
    run('systemctl', 'enable', '--now', 'jcv-imap-ledger.timer', 'jcv-imap-ledger-export.timer')
    require(before_site == site_state(), 'site_changed_unexpectedly_stop_and_withdraw')
    units = readback()
    for unit in ['jcv-imap-ledger.service', 'jcv-imap-ledger-export.service']:
        for prop, expected in {'User': 'jcv-imap', 'Group': 'jcv-imap', 'PrivateNetwork': 'yes',
                               'ProtectSystem': 'strict', 'ProtectHome': 'yes', 'NoNewPrivileges': 'yes'}.items():
            require(units[unit][prop] == expected, 'merged_unit_mismatch')
    return {'status': 'INSTALLED_ACCEPTANCE_PENDING', 'at': now.isoformat(), 'program': str(candidate),
            'unitVerifyStdout': verify, 'calendar': calendar, 'site': before_site, 'units': units,
            'note': 'No publisher start; no site, quota or market-data write by this controller'}


def daily(point):
    require((ROOT / 'current').resolve() == ROOT / 'releases' / NEW, 'wrong_program')
    before = counter_state()
    started = datetime.now(ZoneInfo('Asia/Taipei'))
    run('systemctl', 'start', 'jcv-imap-ledger.service')
    require(show('jcv-imap-ledger.service', 'ExecMainStatus') == '0', 'daily_failed_keep_receipts')
    after = counter_state()
    require(before == after, 'finmind_counters_changed')
    date = (started.date() - timedelta(days=1)).isoformat()
    found = []
    for path in (DATA / 'prediction-ledger/daily').glob('*.json'):
        raw = path.read_bytes()
        require(sha(raw) == path.stem, 'report_hash')
        report = json.loads(raw)
        if report['asOfDate'] == date and datetime.fromisoformat(report['generatedAt'].replace('Z', '+00:00')) >= started:
            found.append((report['generatedAt'], path, report))
    require(bool(found), 'new_dated_daily_report_missing')
    _, path, report = max(found, key=lambda item: item[0])
    run('systemctl', 'start', 'jcv-imap-ledger-export.service')
    require(show('jcv-imap-ledger-export.service', 'ExecMainStatus') == '0', 'export_failed_keep_receipts')
    return {'status': 'DAILY_AND_EXPORT_EXECUTED', 'reportPath': str(path),
            'report': {key: report.get(key) for key in ['asOfDate', 'generatedAt', 'reportStatus', 'independentSamples', 'externalCalls']},
            'counterHashesBefore': before, 'counterHashesAfter': after,
            'du': run('du', '-sb', str(DATA / 'prediction-ledger'), str(DATA / 'ledger-exports')),
            'units': readback(), 'githubBackupSuccessful': False,
            'nextNaturalPublisher': 'pending; pre-existing G-DATA-03 is outside OPS-11'}


def rollback(point):
    before_site = site_state()
    require((ROOT / 'current').resolve() in {ROOT / 'releases' / OLD, ROOT / 'releases' / NEW}, 'foreign_current_do_not_overwrite')
    receipt = json.loads((point / 'receipt.json').read_bytes())
    require(receipt['previousBundleSha256'] == OLD, 'wrong_baseline')
    originals = {row['path']: row for row in receipt['files']}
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
    for unit in ['jcv-imap-ledger.timer', 'jcv-imap-ledger-export.timer']:
        if show(unit, 'LoadState') != 'not-found':
            run('systemctl', 'disable', '--now', unit)
    for unit in ['jcv-imap-ledger.service', 'jcv-imap-ledger-export.service']:
        require(show(unit, 'MainPID') in {'0', ''}, 'wait_for_ledger_or_export_to_finish')
    allowed = {str(ROOT / 'bin/imap-admin'), str(ROOT / 'approved-bundles.json'), str(ROOT / 'bin/run-production.sh')}
    for name in sorted(allowed | set(FILES)):
        path = Path(name)
        if name in originals:
            row = originals[name]
            content = (point / row['backup']).read_bytes()
            require(sha(content) == row['sha256'], 'restore_file_hash')
            atomic(path, content, row['mode'])
            os.chown(path, row['uid'], row['gid'])
        elif path.exists() or path.is_symlink():
            require(not path.is_symlink() and path.stat().st_uid == 0, 'created_control_drift')
            path.unlink()  # Only the explicit OPS-11 control paths above; never events/locks/site.
    for row in json.loads((point / 'program/bundle-manifest.json').read_bytes())['files']:
        require(sha((ROOT / 'releases' / OLD / row['path']).read_bytes()) == row['sha256'], 'old_program_drift')
    switch(receipt['programCurrent'])
    run('systemctl', 'daemon-reload')
    require(site_state() == before_site, 'site_changed_during_withdrawal')
    return {'status': 'WITHDRAWN_EVENTS_RETAINED', 'programCurrent': os.readlink(ROOT / 'current'),
            'site': before_site, 'units': readback(),
            'retained': ['prediction-ledger including .writer', 'ledger-failures', 'ledger-exports', 'program releases', 'backup']}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['activate', 'daily', 'rollback'])
    parser.add_argument('--restore-point', type=Path, required=True)
    args = parser.parse_args()
    point, fds = guard(args.restore_point, allow_writer_marker=args.action == 'rollback')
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


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(json.dumps({'status': 'STOP_NEEDS_WITHDRAWAL_RECEIPT',
                          'reasonCode': str(error) if isinstance(error, RuntimeError) else type(error).__name__}))
        raise SystemExit(2)
