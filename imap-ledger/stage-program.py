#!/usr/bin/env python3
"""Owner-only staging: stdin is the exact candidate tar; no publisher execution."""
import argparse
import ast
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import fcntl
import subprocess
import urllib.request
from datetime import date, datetime
from zoneinfo import ZoneInfo

CANDIDATE = '07ae0af658019b68c1a71082d4f614be99e1356bc520128795545ace2e00d5d1'
MANIFEST = 'd95c8432cb0380ad955f0ae3b3753a7d94099db25cb9dda4adb1ee05821f0917'
BASE = '52d0d66271f1abc453d31593c5f7df2980ac385cbb72f0ae5eea116c9c9f0ec7'
DOMAIN = 'lecture/新手投資講座/industry-map/'
ROOT = Path('/opt/jcv-imap')
DATA = Path('/var/lib/jcv-imap')
DEPLOYMENT_DATE = None
MUTATION_STARTED = False
GUARD_WRITERS = None
GUARD_TIMERS = None
GUARD_TIMERS_REQUIRED = True
TIMER_RESERVE_SECONDS = 180
OPERATION_BUDGET_SECONDS = 300


class WindowWait(RuntimeError):
    """No staging writes occurred; wait instead of withdrawing."""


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


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


def data_bytes(path):
    relative = path.relative_to(DATA)
    require(relative.parts and '..' not in relative.parts, 'data_path_invalid')
    directory = os.open(DATA, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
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


def counter_state():
    return {name: sha(data_bytes(DATA / 'state' / name))
            for name in ['finmind-calls.json', 'finmind-quota.json']}


def atomic(path, data, mode):
    mark_mutation()
    fd, name = tempfile.mkstemp(prefix='.ops11-', dir=path.parent)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(name, mode)
    os.chown(name, 0, 0)
    os.replace(name, path)


def owned_directory(path, mode):
    meta = path.lstat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.geteuid()
            and stat.S_IMODE(meta.st_mode) == mode, 'retained_directory_mismatch')


def owned_file(path, mode):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        meta = os.fstat(stream.fileno())
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.geteuid()
                and stat.S_IMODE(meta.st_mode) == mode and meta.st_size <= 128 * 1024**2,
                'retained_file_mismatch')
        return stream.read(128 * 1024**2 + 1)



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


def show(unit, field):
    return subprocess.check_output(['systemctl', 'show', unit, '--value', '--property=' + field], text=True, timeout=15).strip()


def materialize_candidate(files, links, data, verify_manifest, *, reuse=False):
    candidate = ROOT / 'releases' / CANDIDATE
    accepted = ROOT / 'accepted' / CANDIDATE
    candidate_exists = candidate.exists() or candidate.is_symlink()
    accepted_exists = accepted.exists() or accepted.is_symlink()
    if candidate_exists or accepted_exists:
        require(reuse, 'retained_candidate_requires_explicit_reuse')
    else:
        require(not reuse, 'reuse_candidate_missing')
    # Validate everything retained before filling any missing part. Never replace it.
    if candidate_exists:
        owned_directory(candidate, 0o755)
        wanted_directories = set()
        for name in set(files) | set(links):
            wanted_directories.update(str(parent) for parent in PurePosixPath(name).parents if str(parent) != '.')
        actual_files, actual_directories = set(), set()
        for path in candidate.rglob('*'):
            name = path.relative_to(candidate).as_posix()
            meta = path.lstat()
            if stat.S_ISDIR(meta.st_mode):
                owned_directory(path, 0o755)
                actual_directories.add(name)
            elif name in links:
                require(stat.S_ISLNK(meta.st_mode) and meta.st_uid == os.geteuid()
                        and os.readlink(path) == links[name], 'retained_link_mismatch')
                actual_files.add(name)
            else:
                require(name in files and owned_file(path, 0o644) == files[name], 'retained_payload_mismatch')
                actual_files.add(name)
        require(actual_files == set(files) | set(links) and actual_directories == wanted_directories,
                'retained_payload_closure_mismatch')
        verify_manifest(candidate)
    archive_exists = False
    if accepted_exists:
        owned_directory(accepted, 0o700)
        require({path.name for path in accepted.iterdir()} <= {'bundle.tar'}, 'accepted_closure_mismatch')
        archive_exists = (accepted / 'bundle.tar').exists() or (accepted / 'bundle.tar').is_symlink()
        if archive_exists:
            archive = owned_file(accepted / 'bundle.tar', 0o600)
            require(archive == data and sha(archive) == CANDIDATE, 'retained_archive_sha_mismatch')
    if not candidate_exists:
        mark_mutation()
        incoming = Path(tempfile.mkdtemp(prefix='ops11-', dir=ROOT / 'incoming'))
        try:
            for name, contents in files.items():
                target = incoming / name
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
                target.write_bytes(contents)
                target.chmod(0o644)
            for name, target in links.items():
                path = incoming / name
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
                path.symlink_to(target)
            for path in incoming.rglob('*'):
                if path.is_dir() and not path.is_symlink():
                    path.chmod(0o755)
            incoming.chmod(0o755)
            verify_manifest(incoming)
            assert_guard_state()
            os.replace(incoming, candidate)
        finally:
            if incoming.exists():
                shutil.rmtree(incoming)
    if not accepted_exists:
        mark_mutation()
        accepted.mkdir(mode=0o700, exist_ok=False)
    if not archive_exists:
        mark_mutation()
        fd = os.open(accepted / 'bundle.tar', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    return candidate_exists or accepted_exists


def main():
    import sys
    parser = argparse.ArgumentParser()
    parser.add_argument('--restore-point', type=Path, required=True)
    parser.add_argument('--deployment-date')
    parser.add_argument('--reuse-staged', action='store_true')
    args = parser.parse_args()
    configure_deployment_date(args.deployment_date)
    require(os.geteuid() == 0, 'root_required')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for suffix, expected in [('instance/name', 'jcv-dev'), ('project/project-id', 'jcv-dev-joyce-20260605'),
                             ('instance/id', '6713727124463636319')]:
        req = urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/' + suffix,
                                     headers={'Metadata-Flavor': 'Google'})
        require(opener.open(req, timeout=5).read().decode() == expected, 'wrong_host')
    window_now()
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
        global GUARD_WRITERS, GUARD_TIMERS
        GUARD_WRITERS, GUARD_TIMERS = writer_snapshot(), timer_snapshot()
        timer_gap(GUARD_TIMERS)
        perform_stage(args)
    finally:
        for fd in reversed(locks):
            os.close(fd)


def perform_stage(args):
    point = args.restore_point.resolve(strict=True)
    require(point.parent == ROOT / 'backups' and point.name.startswith('ops11-')
            and point.stat().st_uid == 0 and stat.S_IMODE(point.stat().st_mode) == 0o700, 'restore_point')
    receipt = json.loads((point / 'receipt.json').read_bytes())
    require(receipt['previousBundleSha256'] == BASE and not receipt['runtimeChanged'], 'restore_point_baseline')
    require((ROOT / 'current').resolve() == ROOT / 'releases' / BASE, 'current_changed')
    baseline_manifest_raw = (point / 'program/bundle-manifest.json').read_bytes()
    require((ROOT / 'current/bundle-manifest.json').read_bytes() == baseline_manifest_raw, 'current_manifest_changed')
    for row in json.loads(baseline_manifest_raw)['files']:
        require(sha((ROOT / 'current' / row['path']).read_bytes()) == row['sha256'], 'current_program_inplace_drift')
    node_version = subprocess.check_output([str(ROOT / 'runtime/bin/node'), '--version'], text=True, timeout=15).strip()
    require(re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+', node_version)
            and int(node_version[1:].split('.')[0]) >= 22, 'native_node_version')
    systemd_version = subprocess.check_output(['systemd-analyze', '--version'], text=True, timeout=15).splitlines()[0]
    counters = counter_state()
    native = {'nodeVersion': node_version, 'systemdVersion': systemd_version,
              'finmindEnvironmentPathExists': Path('/etc/jcv-imap.env').exists(),
              'counterHashesBeforeStage': counters, 'freeBytes': shutil.disk_usage(ROOT).free,
              'publisherTimerNext': subprocess.check_output(['systemctl', 'show', 'jcv-imap.timer', '--value',
                                      '--property=NextElapseUSecRealtime'], text=True, timeout=15).strip(),
              'publisherTimeout': subprocess.check_output(['systemctl', 'show', 'jcv-imap.service', '--value',
                                      '--property=TimeoutStartUSec'], text=True, timeout=15).strip()}
    require(native['freeBytes'] >= 2 * 1024**3, 'disk_reserve')
    data = sys.stdin.buffer.read(128 * 1024**2 + 1)
    require(len(data) <= 128 * 1024**2 and sha(data) == CANDIDATE, 'archive_sha_or_size')
    files, links, seen = {}, {}, set()
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as archive:
        members = archive.getmembers()
        require(len(members) <= 10000 and sum(member.size for member in members) <= 256 * 1024**2, 'archive_limits')
        for member in members:
            name = member.name
            require(name not in seen and not PurePosixPath(name).is_absolute()
                    and '..' not in PurePosixPath(name).parts, 'archive_path')
            seen.add(name)
            if member.isfile():
                files[name] = archive.extractfile(member).read()
            elif member.issym() and (name, member.linkname) in {
                ('node_modules/.bin/playwright', '../playwright/cli.js'),
                ('node_modules/.bin/playwright-core', '../playwright-core/cli.js')}:
                links[name] = member.linkname
            else:
                raise RuntimeError('archive_type')
    require(sha(files['bundle-manifest.json']) == MANIFEST, 'manifest_sha')
    manifest = json.loads(files['bundle-manifest.json'])
    require(manifest['sourceCommit'] == '3b0a86db66401162299c3823e4683941f4f2048e'
            and len(manifest['files']) == 1394, 'source_or_count')
    rows = manifest['files']
    require(len({row['path'] for row in rows}) == len(rows)
            and set(files) == {row['path'] for row in rows} | {'bundle-manifest.json'}, 'closure')
    for row in rows:
        require(len(files[row['path']]) == row['bytes'] and sha(files[row['path']]) == row['sha256'], 'file_hash')
    old_manifest = json.loads((point / 'program/bundle-manifest.json').read_bytes())
    before = {row['path']: row['sha256'] for row in old_manifest['files']}
    after = {row['path']: row['sha256'] for row in manifest['files']}
    delta = [{'path': name, 'beforeSha256': before.get(name), 'afterSha256': after.get(name)}
             for name in sorted(set(before) | set(after)) if before.get(name) != after.get(name)]
    require(sha(json.dumps(delta, sort_keys=True, separators=(',', ':')).encode()) == '1ae4f0f3c89c6f98d8600eb1327ecb7890e2b95062cc6e8a09830b8eab245317',
            'c09_to_ledger_delta_changed')
    require(sha(files[DOMAIN + 'pipeline/market-lineage.mjs']) ==
            'ed25fd361294f1936d8a2786072419ff54d3f607a8d6afd3a71975cc16e24f5a', 'c09_module_not_retained')
    # Preserve the actual helper bytes; add only exact ledger paths, not a directory-wide capability.
    helper = ROOT / 'bin/imap-admin'
    original_helper = (point / 'files/opt/jcv-imap/bin/imap-admin').read_bytes()
    approved_path = ROOT / 'approved-bundles.json'
    original_approved = (point / 'files/opt/jcv-imap/approved-bundles.json').read_bytes()
    names = sorted(row['path'] for row in rows if row['path'].startswith(DOMAIN + 'ledger/'))
    anchor = b'def bundle_path(name):\n'
    require(original_helper.count(anchor) == 1, 'root_gate_shape_needs_review')
    # Sort spelling for reproducible patch bytes.
    addition = (' if name in ' + repr(tuple(names)) + ': return True\n').encode()
    patched = original_helper.replace(anchor, anchor + addition, 1)
    tree = ast.parse(patched)
    require(any(isinstance(node, ast.FunctionDef) and node.name == 'verify_manifest' for node in tree.body),
            'native_root_gate_api_needs_review')
    require(any(isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
                and isinstance(node.test.left, ast.Name) and node.test.left.id == '__name__'
                and len(node.test.ops) == 1 and isinstance(node.test.ops[0], ast.Eq)
                and len(node.test.comparators) == 1 and isinstance(node.test.comparators[0], ast.Constant)
                and node.test.comparators[0].value == '__main__' for node in tree.body)
            and not any(isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) for node in tree.body),
            'native_root_gate_import_shape_needs_review')
    approved = json.loads(original_approved)
    require(approved['schema'] == 'imap.approved-program/v1' and BASE in approved['bundleSha256'], 'approved_shape')
    require(CANDIDATE not in approved['bundleSha256'], 'backup_already_has_candidate')
    approved['bundleSha256'].append(CANDIDATE)
    approved_bytes = (json.dumps(approved, ensure_ascii=False, indent=2) + '\n').encode()
    permitted_helpers = [original_helper, patched] if args.reuse_staged else [original_helper]
    permitted_approved = [original_approved, approved_bytes] if args.reuse_staged else [original_approved]
    require(helper.read_bytes() in permitted_helpers and approved_path.read_bytes() in permitted_approved, 'root_control_drift')
    assert_guard_state()
    # Retained payload is reused only with an explicit flag and exact validation.
    namespace = {'__name__': 'ops11_existing_root_gate', '__file__': str(helper)}
    exec(compile(patched, str(helper), 'exec'), namespace)
    require('verify_manifest' in namespace, 'native_root_gate_api_needs_review')
    reused = materialize_candidate(files, links, data, namespace['verify_manifest'], reuse=args.reuse_staged)
    if helper.read_bytes() != patched:
        atomic(helper, patched, stat.S_IMODE(helper.stat().st_mode))
    if approved_path.read_bytes() != approved_bytes:
        atomic(approved_path, approved_bytes, stat.S_IMODE(approved_path.stat().st_mode))
    assert_guard_state()
    require(counter_state() == counters, 'finmind_counters_changed')
    require((ROOT / 'current').resolve() == ROOT / 'releases' / BASE, 'current_changed')
    result = {'status': 'STAGED_PINNED_NOT_ACTIVATED', 'candidate': CANDIDATE,
              'manifestSha256': MANIFEST, 'helperSha256': sha(patched),
              'approvedSha256': sha(approved_bytes), 'currentUnchanged': os.readlink(ROOT / 'current'),
              'rootGateAddedPaths': names, 'nativeReadback': native, 'deploymentDate': DEPLOYMENT_DATE.isoformat(), 'reusedCandidate': reused}
    mark_mutation()
    result['mutationStarted'] = MUTATION_STARTED
    (point / 'staged.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    (point / 'staged.json').chmod(0o600)
    print(json.dumps(result, ensure_ascii=False, indent=2))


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
            result['retryable'] = str(error) in {'watchdog_window', 'saturday_publisher_window', 'timer_too_close', 'writer_lock_busy', 'writer_running'}
        print(json.dumps(result))
        return 75 if waiting else 2
    return 0


if __name__ == '__main__':
    raise SystemExit(cli())
