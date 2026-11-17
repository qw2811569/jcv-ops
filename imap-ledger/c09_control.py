"""Root O1 C09 program-only installation. Never invokes a business CLI or writer."""
import argparse
import ast
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
import uuid
from zoneinfo import ZoneInfo
from c09_package import BASE, BASE_MANIFEST, CANDIDATE, MANIFEST, LINKS, require, sha, unpack, verify_pair

ROOT = Path('/opt/jcv-imap')
DATA = Path('/var/lib/jcv-imap')
SITE = Path('/srv/jcv-imap/site')
SYSTEM = Path('/etc/systemd/system')
WRAPPER_SHA = '468947ede9902894537b2d50e0b78031f6f4cb97282ecf4cf6ae8a9d72def17f'
HELPER_SHA = '0e6de078e2b4a06ebdc16d4e970f7eba922b6af947d240517591f343ec89c577'
APPROVED_SHA = '21b7ea36bbacca5a87141b381c29de32468ca3a59f8114f182b7f1f60e2cacf9'
SERVICES = ['jcv-imap.service', 'jcv-imap-watchdog.service', 'jcv-imap-rollback.service']
TIMERS = ['jcv-imap.timer', 'jcv-imap-watchdog.timer']
LEDGER = ['jcv-imap-ledger' + suffix for suffix in ['.service', '.timer', '-export.service', '-export.timer']]
POINT = None
MUTATION_STARTED = False


class WindowWait(RuntimeError):
    pass


def read(path, root=None):
    """No-follow traversal of data paths; root-controlled paths are checked separately."""
    if root is not None:
        require(root in {DATA, SITE}, 'data_root_invalid')
        relative = path.relative_to(root)
        require(relative.parts and '..' not in relative.parts, 'data_path_invalid')
        parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in relative.parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                os.close(parent)
                parent = child
            fd = os.open(relative.parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        finally:
            os.close(parent)
    else:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        meta = os.fstat(stream.fileno())
        require(stat.S_ISREG(meta.st_mode) and meta.st_size <= 128 * 1024**2, 'file_not_regular_or_too_large')
        return stream.read(128 * 1024**2 + 1)


def directory(path):
    meta = path.lstat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == 0 and not stat.S_IMODE(meta.st_mode) & 0o022,
            'root_directory_owner_or_mode')


def atomic(path, raw, mode=0o600, uid=0, gid=0):
    fd, temporary = tempfile.mkstemp(prefix='.ops11-c09-', dir=path.parent)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, mode)
    os.chown(temporary, uid, gid)
    os.replace(temporary, path)


def save_json(path, value):
    atomic(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode())


def show(unit):
    fields = ['LoadState', 'MainPID', 'ControlPID', 'ActiveState', 'UnitFileState',
              'NextElapseUSecRealtime', 'ExecMainStartTimestamp', 'ExecMainExitTimestamp',
              'ExecMainStatus', 'Result', 'InvocationID']
    result = subprocess.run(['systemctl', 'show', unit, '--no-pager', '--property=' + ','.join(fields)],
                            capture_output=True, text=True, timeout=15)
    values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    require(result.returncode == 0 or values.get('LoadState') == 'not-found', 'unit_readback_failed')
    return values


def window(day, now=None):
    now = now or datetime.now(ZoneInfo('Asia/Taipei'))
    require(isinstance(day, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', day), 'deployment_date_required')
    chosen = datetime.strptime(day, '%Y-%m-%d').date()
    minute = now.hour * 60 + now.minute
    if now.date() != chosen or minute >= 18 * 60:
        raise WindowWait('deployment_date_or_deadline')
    if now.minute in {4, 5, 6, 34, 35, 36}:
        raise WindowWait('watchdog_window')
    if ((now.weekday() < 5 and 15 * 60 <= minute < 16 * 60 + 45)
            or (now.weekday() == 5 and 9 * 60 + 50 <= minute < 10 * 60 + 35)):
        raise WindowWait('publisher_window')
    return now


def identity():
    require(os.geteuid() == 0, 'root_required')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for suffix, expected in [('instance/name', 'jcv-dev'), ('project/project-id', 'jcv-dev-joyce-20260605'),
                             ('instance/id', '6713727124463636319')]:
        request = urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/' + suffix,
                                         headers={'Metadata-Flavor': 'Google'})
        require(opener.open(request, timeout=5).read().decode() == expected, 'wrong_host')


def controls():
    names = [ROOT / 'bin' / name for name in ['imap-admin', 'imap-deploy-gate', 'run-production.sh',
             'production-maintenance.mjs', 'site-permissions.py']]
    names += [ROOT / 'approved-bundles.json', ROOT / 'active-judgment-id']
    names += [SYSTEM / name for name in SERVICES + TIMERS]
    for name in SERVICES + TIMERS:
        folder = SYSTEM / (name + '.d')
        if folder.exists() or folder.is_symlink():
            directory(folder)
            names += sorted(folder.iterdir())
    result = {}
    for path in names:
        meta = path.lstat()
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == 0 and not stat.S_IMODE(meta.st_mode) & 0o022,
                'control_owner_or_mode')
        raw = read(path)
        require(not re.search(rb'(?im)^\s*(?:Environment=.*)?(?:FINMIND_TOKEN|PASSWORD|HOST_TOKEN|SECRET|API_KEY)=\S{8,}', raw),
                'inline_secret_withheld')
        result[str(path)] = {'sha256': sha(raw), 'mode': stat.S_IMODE(meta.st_mode), 'uid': meta.st_uid, 'gid': meta.st_gid}
    require(result[str(ROOT / 'bin/run-production.sh')]['sha256'] == WRAPPER_SHA, 'wrapper_changed')
    require(result[str(ROOT / 'bin/imap-admin')]['sha256'] == HELPER_SHA, 'native_helper_changed')
    return result


def state():
    current = ROOT / 'current'
    require(current.is_symlink() and current.lstat().st_uid == 0, 'current_pointer_type')
    return {'programCurrent': os.readlink(current), 'programResolved': str(current.resolve(strict=True)),
            'site': {'current': os.readlink(SITE / 'current'), 'statusSha256': sha(read(SITE / 'status.json', SITE))},
            'counterHashes': {name: sha(read(DATA / 'state' / name, DATA))
                              for name in ['finmind-calls.json', 'finmind-quota.json']},
            'controls': controls(), 'units': {name: show(name) for name in SERVICES + TIMERS}}


def writer_snapshot():
    return {name: {key: show_values.get(key) for key in ['InvocationID', 'MainPID', 'ControlPID']}
            for name in SERVICES for show_values in [show(name)]}


def writers_unchanged(before, after):
    for name in SERVICES:
        first, last = before[name], after[name]
        require(first.get('MainPID') == last.get('MainPID') == '0'
                and first.get('ControlPID') == last.get('ControlPID') == '0'
                and first.get('InvocationID') == last.get('InvocationID'), 'writer_changed_during_c09')


def timer_gap(name, values):
    # An inactive timer has no future job; a disabled but active timer still does.
    if values.get('ActiveState') == 'inactive':
        return
    require(values.get('ActiveState') == 'active', 'timer_state_unknown')
    try:
        next_at = datetime.strptime(values['NextElapseUSecRealtime'], '%a %Y-%m-%d %H:%M:%S UTC').replace(tzinfo=ZoneInfo('UTC'))
    except (KeyError, ValueError):
        raise RuntimeError('timer_next_unknown') from None
    if (next_at - datetime.now(ZoneInfo('UTC'))).total_seconds() < 180:
        raise WindowWait('timer_too_close')


def guard(action, day):
    identity()
    if action != 'rollback':
        window(day)
    for folder in [ROOT, ROOT / 'bin', ROOT / 'backups', ROOT / 'releases', ROOT / 'accepted', ROOT / 'incoming', SYSTEM]:
        directory(folder)
    locks = []
    try:
        for path in [ROOT / '.deployment.lock', DATA / 'state/run.lock']:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            locks.append(fd)
            require(stat.S_ISREG(os.fstat(fd).st_mode), 'lock_not_regular')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise WindowWait('writer_lock_busy') from None
        for name in SERVICES:
            values = show(name)
            require(values.get('LoadState') == 'loaded' and values.get('MainPID') is not None
                    and values.get('ControlPID') is not None, 'writer_state_unknown')
            if values['MainPID'] != '0' or values['ControlPID'] != '0':
                raise WindowWait('writer_running')
        for name in LEDGER:
            require(show(name).get('LoadState') == 'not-found', 'ledger_present_do_not_touch')
        marker = DATA / 'prediction-ledger/.writer'
        require(not marker.exists() and not marker.is_symlink(), 'ledger_writer_present')
        require(shutil.disk_usage(ROOT).free >= 2 * 1024**3, 'disk_reserve')
        for name in TIMERS:
            values = show(name)
            if action != 'rollback':
                require(values.get('ActiveState') == 'active' and values.get('UnitFileState') == 'enabled', 'timer_state_changed')
            timer_gap(name, values)
        return locks
    except BaseException:
        for fd in reversed(locks):
            os.close(fd)
        raise


def verify_tree(path, files, links):
    directory(path)
    actual_files, actual_links = set(), {}
    for entry in path.rglob('*'):
        name = str(entry.relative_to(path))
        meta = entry.lstat()
        require(meta.st_uid == 0, 'program_owner')
        if stat.S_ISLNK(meta.st_mode):
            actual_links[name] = os.readlink(entry)
        elif stat.S_ISDIR(meta.st_mode):
            require(not stat.S_IMODE(meta.st_mode) & 0o022, 'program_directory_mode')
        else:
            require(stat.S_ISREG(meta.st_mode) and not stat.S_IMODE(meta.st_mode) & 0o022, 'program_file_type_or_mode')
            require(name in files and read(entry) == files[name], 'program_file_drift')
            actual_files.add(name)
    require(actual_files == set(files) and actual_links == links, 'program_closure_drift')


def verify_native(path, helper=None):
    helper = helper if helper is not None else ROOT / 'bin/imap-admin'
    raw = read(helper)
    require(sha(raw) == HELPER_SHA, 'native_helper_changed')
    tree = ast.parse(raw)
    require(any(isinstance(node, ast.FunctionDef) and node.name == 'verify_manifest' for node in tree.body)
            and not any(isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) for node in tree.body),
            'native_helper_import_shape')
    namespace = {'__name__': 'ops11_c09_existing_gate', '__file__': str(helper)}
    exec(compile(raw, str(helper), 'exec'), namespace)
    return namespace['verify_manifest'](path)


def approved_after(raw):
    value = json.loads(raw)
    require(value.get('schema') == 'imap.approved-program/v1' and isinstance(value.get('bundleSha256'), list)
            and BASE in value['bundleSha256'] and CANDIDATE not in value['bundleSha256'], 'approved_baseline')
    value['bundleSha256'].append(CANDIDATE)
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()


def matching_controls(original, actual, approved=None):
    expected = json.loads(json.dumps(original))
    if approved is not None:
        expected[str(ROOT / 'approved-bundles.json')]['sha256'] = sha(approved)
    require(expected == actual, 'foreign_control_change')


def unchanged(before, after, *, approved=None, timers_required=True):
    require(before['site'] == after['site'], 'site_changed_during_c09')
    require(before['counterHashes'] == after['counterHashes'], 'counter_changed_during_c09')
    matching_controls(before['controls'], after['controls'], approved)
    writers_unchanged(before['units'], after['units'])
    for name in TIMERS:
        fields = ['ActiveState', 'UnitFileState']
        require({key: before['units'][name].get(key) for key in fields}
                == {key: after['units'][name].get(key) for key in fields}, 'timer_state_changed')
        if timers_required:
            require(after['units'][name].get('ActiveState') == 'active'
                    and after['units'][name].get('UnitFileState') == 'enabled', 'timer_state_changed')


def backup(before, baseline_raw):
    global POINT, MUTATION_STARTED
    now = datetime.now(ZoneInfo('Asia/Taipei'))
    point = ROOT / 'backups' / ('ops11-c09-' + now.strftime('%Y%m%dT%H%M%S%z') + '-' + uuid.uuid4().hex[:8])
    POINT = str(point)
    MUTATION_STARTED = True
    point.mkdir(mode=0o700)
    for name, meta in before['controls'].items():
        raw = read(Path(name))
        require(sha(raw) == meta['sha256'], 'control_changed_before_backup')
        destination = point / 'files' / Path(name).relative_to('/')
        destination.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        atomic(destination, raw)
    atomic(point / 'previous-approved.tar', baseline_raw)
    receipt = {'schema': 'imap.ops11-c09-restore/v1', 'at': now.isoformat(), 'previousBundleSha256': BASE,
               'candidateSha256': CANDIDATE, 'programManifestSha256': BASE_MANIFEST, 'before': before,
               'runtimeChanged': False}
    save_json(point / 'receipt.json', receipt)
    return point


def stage(raw, point=None):
    global POINT, MUTATION_STARTED
    before = state()
    require(before['programResolved'] == str(ROOT / 'releases' / BASE), 'current_changed')
    baseline_raw = read(ROOT / 'accepted' / BASE / 'bundle.tar')
    files, links, audit = verify_pair(raw, baseline_raw)
    old_files, old_links, _ = unpack(baseline_raw, BASE, BASE_MANIFEST, 1366)
    verify_tree(ROOT / 'releases' / BASE, old_files, old_links)
    target, accepted = ROOT / 'releases' / CANDIDATE, ROOT / 'accepted' / CANDIDATE
    current_approved = read(ROOT / 'approved-bundles.json')
    if point is not None:
        saved, original, updated = restore_inputs(point)
        require(current_approved in {original, updated}, 'foreign_allowlist_do_not_overwrite')
        matching_controls(saved['before']['controls'], before['controls'], current_approved)
        POINT = str(point)
    else:
        require(sha(current_approved) == APPROVED_SHA, 'stage_restore_point_required_or_allowlist_changed')
        original = current_approved
    updated = approved_after(original)
    # Retained artifacts must match every byte, link and owner before any new write.
    target_exists = target.exists() or target.is_symlink()
    accepted_exists = accepted.exists() or accepted.is_symlink()
    if target_exists:
        verify_tree(target, files, links)
        verify_native(target)
    if accepted_exists:
        directory(accepted)
        require(stat.S_IMODE(accepted.stat().st_mode) == 0o700, 'accepted_mode')
        require({entry.name for entry in accepted.iterdir()} <= {'bundle.tar'}, 'accepted_closure')
        if (accepted / 'bundle.tar').exists() or (accepted / 'bundle.tar').is_symlink():
            meta = (accepted / 'bundle.tar').lstat()
            require(stat.S_ISREG(meta.st_mode) and meta.st_uid == 0 and stat.S_IMODE(meta.st_mode) == 0o600,
                    'accepted_archive_owner_or_mode')
            require(read(accepted / 'bundle.tar') == raw, 'accepted_archive_drift')
    if point is None:
        point = backup(before, baseline_raw)
    else:
        MUTATION_STARTED = True
    save_json(point / 'stage-intent.json', {'candidateSha256': CANDIDATE, 'approvedAfterSha256': sha(updated)})
    incoming = None
    if not target_exists:
        incoming = Path(tempfile.mkdtemp(prefix='ops11-c09-', dir=ROOT / 'incoming'))
        for name, contents in files.items():
            path = incoming / name
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            path.write_bytes(contents)
            path.chmod(0o644)
        for name, destination in links.items():
            path = incoming / name
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            path.symlink_to(destination)
        incoming.chmod(0o755)
        verify_tree(incoming, files, links)
        verify_native(incoming)
    unchanged(before, state())
    if incoming is not None:
        os.replace(incoming, target)
    if not accepted_exists:
        accepted.mkdir(mode=0o700)
    if not (accepted / 'bundle.tar').exists():
        atomic(accepted / 'bundle.tar', raw)
    meta = before['controls'][str(ROOT / 'approved-bundles.json')]
    atomic(ROOT / 'approved-bundles.json', updated, meta['mode'], meta['uid'], meta['gid'])
    after = state()
    unchanged(before, after, approved=updated)
    require(after['programResolved'] == before['programResolved'], 'stage_changed_current')
    result = {'status': 'C09_STAGED_PINNED_NOT_ACTIVATED', 'restorePoint': str(point), 'audit': audit,
              'readback': after, 'runtimeChanged': False, 'mutationStarted': MUTATION_STARTED}
    save_json(point / 'staged.json', result)
    return result


def restore_inputs(point):
    require(point.parent == ROOT / 'backups' and re.fullmatch(r'ops11-c09-[A-Za-z0-9+_-]+', point.name), 'restore_point_path')
    directory(point)
    require(stat.S_IMODE(point.stat().st_mode) == 0o700, 'restore_point_mode')
    value = json.loads(read(point / 'receipt.json'))
    require(value['schema'] == 'imap.ops11-c09-restore/v1' and value['previousBundleSha256'] == BASE
            and value['candidateSha256'] == CANDIDATE, 'restore_point_baseline')
    for name, meta in value['before']['controls'].items():
        require(sha(read(point / 'files' / Path(name).relative_to('/'))) == meta['sha256'], 'restore_control_hash')
    old_raw = read(point / 'previous-approved.tar')
    old_files, old_links, _ = unpack(old_raw, BASE, BASE_MANIFEST, 1366)
    verify_tree(ROOT / 'releases' / BASE, old_files, old_links)
    original = read(point / 'files' / (ROOT / 'approved-bundles.json').relative_to('/'))
    return value, original, approved_after(original)


def switch(sha256):
    require(sha256 in {BASE, CANDIDATE}, 'switch_target')
    temporary = ROOT / ('.ops11-c09-current-' + uuid.uuid4().hex)
    temporary.symlink_to(ROOT / 'releases' / sha256)
    os.replace(temporary, ROOT / 'current')


def transition(action, point):
    global MUTATION_STARTED
    saved, original, updated = restore_inputs(point)
    before = state()
    require(before['programResolved'] in {str(ROOT / 'releases' / BASE), str(ROOT / 'releases' / CANDIDATE)},
            'foreign_current_do_not_overwrite')
    current_approved = read(ROOT / 'approved-bundles.json')
    require(current_approved in {original, updated}, 'foreign_allowlist_do_not_overwrite')
    matching_controls(saved['before']['controls'], before['controls'], current_approved)
    if action == 'activate':
        require(current_approved == updated and (point / 'staged.json').is_file(), 'stage_not_complete')
        files, links, _ = verify_pair(read(ROOT / 'accepted' / CANDIDATE / 'bundle.tar'), read(point / 'previous-approved.tar'))
        verify_tree(ROOT / 'releases' / CANDIDATE, files, links)
        verify_native(ROOT / 'releases' / CANDIDATE)
        writers_unchanged(before['units'], writer_snapshot())
        MUTATION_STARTED = True
        save_json(point / 'activation-intent.json', {'candidateSha256': CANDIDATE})
        switch(CANDIDATE)
    else:
        # Restore code before removing its allowlist entry; never touch another writer's files.
        writers_unchanged(before['units'], writer_snapshot())
        MUTATION_STARTED = True
        switch(BASE)
        meta = saved['before']['controls'][str(ROOT / 'approved-bundles.json')]
        atomic(ROOT / 'approved-bundles.json', original, meta['mode'], meta['uid'], meta['gid'])
    after = state()
    unchanged(before, after, approved=updated if action == 'activate' else original, timers_required=action != 'rollback')
    require(after['programResolved'] == str(ROOT / 'releases' / (CANDIDATE if action == 'activate' else BASE)), 'current_switch_readback')
    result = {'status': 'C09_INSTALLED_WAITING_NATURAL_TIMER' if action == 'activate' else 'C09_WITHDRAWN_EVENTS_RETAINED',
              'restorePoint': str(point), 'readback': after, 'businessCliExecuted': False,
              'mutationStarted': MUTATION_STARTED,
              'retained': ['all events', 'all program releases', 'accepted bundles', 'restore points']}
    save_json(point / (action + '-' + uuid.uuid4().hex + '.json'), result)
    return result


def status():
    identity()
    directory(ROOT / 'backups')
    points = []
    for point in sorted((ROOT / 'backups').glob('ops11-c09-*')):
        meta = point.lstat()
        row = {'path': str(point), 'rootOwnedDirectory': stat.S_ISDIR(meta.st_mode) and meta.st_uid == 0
               and stat.S_IMODE(meta.st_mode) == 0o700}
        if row['rootOwnedDirectory']:
            receipt = point / 'receipt.json'
            if receipt.exists() and not receipt.is_symlink():
                value = json.loads(read(receipt))
                row.update(schema=value.get('schema'), at=value.get('at'),
                           previousBundleSha256=value.get('previousBundleSha256'), candidateSha256=value.get('candidateSha256'),
                           receiptSha256=sha(read(receipt)), staged=(point / 'staged.json').is_file())
        points.append(row)
    approved = read(ROOT / 'approved-bundles.json')
    value = json.loads(approved)
    require(value.get('schema') == 'imap.approved-program/v1'
            and all(isinstance(item, str) and re.fullmatch('[a-f0-9]{64}', item) for item in value['bundleSha256']), 'approved_schema')
    site = json.loads(read(SITE / 'status.json', SITE))
    summary = {}
    patterns = {'status': r'(?:stale|fresh|ok|failed|error|pending|published|ready|STOP)',
                'reasonCode': r'(?:IMAP_[A-Z0-9_]+|G-[A-Z0-9-]+)',
                'watchdogAt': r'\d{4}-\d{2}-\d{2}T[0-9:.+-]+Z?',
                'nextExpectedAt': r'\d{4}-\d{2}-\d{2}T[0-9:.+-]+Z?',
                'activeReleaseId': r'\d{8}-[0-9a-z-]{1,50}-[a-f0-9]{8}'}
    for key in ['status', 'reasonCode', 'watchdogAt', 'nextExpectedAt', 'activeReleaseId']:
        item = site.get(key)
        if item is None:
            summary[key] = None
        elif isinstance(item, str) and re.fullmatch(patterns[key], item):
            summary[key] = item
    pointer = os.readlink(ROOT / 'current')
    target = Path(pointer) if Path(pointer).is_absolute() else ROOT / pointer
    return {'status': 'C09_READ_ONLY_STATUS', 'programCurrent': pointer,
            'programResolved': str(target.resolve()), 'restorePoints': points,
            'approvedSha256': sha(approved), 'approvedBundles': value['bundleSha256'],
            'watchdog': {name: show(name) for name in ['jcv-imap-watchdog.service', 'jcv-imap-watchdog.timer']},
            'siteStatus': summary, 'mutationStarted': False}


def main():
    global POINT
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['stage', 'activate', 'rollback', 'status'])
    parser.add_argument('--deployment-date')
    parser.add_argument('--restore-point', type=Path)
    args = parser.parse_args()
    if args.action == 'status':
        print(json.dumps(status(), ensure_ascii=False))
        return
    require(args.action == 'stage' or args.restore_point is not None, 'restore_point_required')
    POINT = str(args.restore_point) if args.restore_point else None
    locks = guard(args.action, args.deployment_date)
    try:
        result = stage(sys.stdin.buffer.read(128 * 1024**2 + 1), args.restore_point) if args.action == 'stage' else transition(args.action, args.restore_point)
        print(json.dumps(result, ensure_ascii=False))
    finally:
        for fd in reversed(locks):
            os.close(fd)


def cli():
    global MUTATION_STARTED, POINT
    MUTATION_STARTED = False
    POINT = None
    try:
        main()
        return 0
    except WindowWait as error:
        print(json.dumps({'status': 'STOP_NEEDS_WITHDRAWAL_RECEIPT' if MUTATION_STARTED else 'WAIT_WINDOW',
                          'reasonCode': str(error), 'withdrawalRequired': MUTATION_STARTED,
                          'mutationStarted': MUTATION_STARTED, 'restorePoint': POINT}))
        return 2 if MUTATION_STARTED else 75
    except Exception as error:
        print(json.dumps({'status': 'STOP_NEEDS_WITHDRAWAL_RECEIPT' if MUTATION_STARTED else 'STOP_NO_CHANGE',
                          'mutationStarted': MUTATION_STARTED, 'withdrawalRequired': MUTATION_STARTED, 'restorePoint': POINT,
                          'reasonCode': str(error) if isinstance(error, RuntimeError) else type(error).__name__}))
        return 2


if __name__ == '__main__':
    raise SystemExit(cli())
