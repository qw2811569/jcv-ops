"""OPS-23 native operations. Injected common/package/baseline; never a publisher."""
import argparse
from datetime import timedelta
import fcntl
import pwd
import re
import shutil
import signal
import sys
import tempfile
import uuid

MUTATED = False
RUNTIME_CHANGED = False
POINT = None
GUARD_UNITS = None
EXTRA_PATH_SHA = {
    'docs/specs/imap/2026-11-17-filing-carry-activation.md': '5cb6f50921ff31cc1a52bc6527f90add55fbba7d99b1892ab778e0110f54ffac',
    'docs/specs/imap/proposals/2026-11-filing-season-carry-forward/README.md': 'bb2177828c688bb9cc9b2a941121201f92e60b1fe86f56c21b3753f921b0f165',
    'scripts/imap/filing-carry-policy-assemble.mjs': 'ed12be485d878219bfd4321f24f0a9f478222e312d18bcb61bed0411f49391d5',
    'lecture/新手投資講座/industry-map/ledger/recompute-2027.mjs': '336526a92946047751f6728c17842105338f5a397766ab802585dc97613d97c8',
}
EXTRA_PATHS = list(EXTRA_PATH_SHA)
DELTA_SHA = '75cdf1c784006dc6fddb989ffcef75399c5aa8fbe165a7c14740c7822d48a6e7'
MUTATING = {'backup', 'stage', 'activate', 'assemble', 'install', 'rollback'}


class WindowWait(RuntimeError):
    pass


def window(now, action):
    if action == 'rollback':
        # Withdrawal has no deployment-date cutoff, but still uses safe starts.
        pass
    elif not (DEPLOYMENT_FROM <= now.isoformat() < DEPLOYMENT_UNTIL):
        raise WindowWait('deployment_date_or_time')
    if not (14 <= now.minute <= 26 or 44 <= now.minute <= 56):
        raise WindowWait('start_window')
    minute = now.hour * 60 + now.minute
    publisher = ([15 * 60 + 10 + i * 30 for i in range(4)] + [18 * 60 + 30, 20 * 60, 22 * 60 + 40]
                 if now.weekday() < 5 else [10 * 60] if now.weekday() == 5 else [])
    if any(at - 10 <= minute <= at + 10 for at in publisher):
        raise WindowWait('publisher_window')


def mark(runtime=False):
    global MUTATED, RUNTIME_CHANGED
    check_deadline()
    MUTATED = True
    RUNTIME_CHANGED |= runtime


def private_json(path, value):
    mark()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write((json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode())
        stream.flush()
        os.fsync(stream.fileno())


def trusted(path, mode=None):
    for parent in Path(path).parents:
        meta = parent.lstat()
        require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == 0 and not meta.st_mode & 0o022,
                'root_parent_type_owner_mode')
    info = facts(path, content=True)
    require(info.get('type') == 'file' and info['uid'] == 0 and info['gid'] == 0
            and not int(info['mode'], 8) & 0o022 and (mode is None or info['mode'] == mode), 'root_file_type_owner_mode')
    return read(path)


def control_state():
    return {name: facts(Path(name), content=True) for name in BASELINE_CONTROLS}


def assert_controls(*, changed=None):
    expected = {name: dict(row) for name, row in BASELINE_CONTROLS.items()}
    for name, raw in (changed or {}).items():
        expected[str(name)].update(bytes=len(raw), sha256=sha(raw))
    require(control_state() == expected, 'root_control_drift')


def guard_units(values, *, gap=False):
    for name, expected in BASELINE_UNITS.items():
        row = values[name]
        require(all(row.get(key, '') == value for key, value in expected.items()), 'unit_configuration_drift')
    for name in SERVICES:
        row = values[name]
        jobs = row.get('Job', '').split()
        if not (row.get('MainPID') == '0' and row.get('ControlPID') == '0'
                and row.get('ActiveState') in {'inactive', 'failed'} and row.get('SubState') != 'auto-restart'
                and (not jobs or jobs[0] == '0')):
            raise WindowWait('writer_busy')
    require(not (DATA / 'prediction-ledger/.writer').exists()
            and not (DATA / 'prediction-ledger/.writer').is_symlink(), 'ledger_writer_marker')
    for name in TIMERS:
        row = values[name]
        require(row.get('ActiveState') == 'active' and row.get('UnitFileState') == 'enabled', 'timer_state_changed')
        if gap:
            at = datetime.strptime(row['NextElapseUSecRealtime'], '%a %Y-%m-%d %H:%M:%S UTC').replace(tzinfo=ZoneInfo('UTC'))
            if (at - datetime.now(ZoneInfo('UTC'))).total_seconds() < 360:
                raise WindowWait('timer_too_close')


def recheck():
    check_deadline()
    current = units()
    guard_units(current)
    fields = ['LoadState', 'ActiveState', 'UnitFileState', 'MainPID', 'ControlPID',
              'Job', 'InvocationID', 'NextElapseUSecRealtime']
    require({n: {k: r.get(k) for k in fields} for n, r in current.items()}
            == {n: {k: r.get(k) for k in fields} for n, r in GUARD_UNITS.items()}, 'unit_changed_during_operation')


def unchanged_data():
    return {'siteCurrent': os.readlink(SITE / 'current'), 'siteStatusSha256': sha(read(SITE / 'status.json')),
            'counters': {name: sha(read(DATA / 'state' / name)) for name in ['finmind-calls.json', 'finmind-quota.json']}}


def absent_policy():
    require(not POLICY.exists() and not POLICY.is_symlink(), 'policy_already_exists')


def deployment_policy():
    if PRESERVED_POLICY_SHA is None:
        absent_policy()
        return None
    info = facts(POLICY, content=True)
    require(info.get('type') == 'file' and info.get('uid') == 998 and info.get('gid') == 998
            and info.get('mode') == '0600' and info.get('sha256') == PRESERVED_POLICY_SHA,
            'preserved_policy_drift')
    value = json.loads(read(POLICY))
    require(all(value.get(k) == v for k, v in BINDINGS.items()), 'preserved_policy_bindings')
    return info


def point_load(path):
    require(path is not None and path.parent == ROOT / 'backups'
            and re.fullmatch(TASK + r'-[A-Za-z0-9+_-]+', path.name), 'restore_point_path')
    meta = path.lstat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == 0 and stat.S_IMODE(meta.st_mode) == 0o700, 'restore_point_owner_mode')
    value = json.loads(trusted(path / 'backup.json', '0600'))
    require(value['schema'] == 'imap.' + TASK + '-backup/v1' and value['baseline'] == OLD
            and value['candidate'] == NEW and value['point'] == str(path), 'restore_point_identity')
    require(set(value['saved']) == set(BASELINE_CONTROLS), 'backup_control_set')
    for name, row in value['saved'].items():
        data = trusted(path / row['backup'], '0600')
        require(sha(data) == row['sha256'] and len(data) == row['bytes'], 'backup_control_sha')
    require(sha(trusted(path / 'previous-approved.tar', '0600')) == OLD, 'backup_tar_sha')
    tree(path / 'program', OLD_MANIFEST, OLD_FILES)
    if PRESERVED_POLICY_SHA:
        require(value['policyBefore'] == deployment_policy()
                and sha(trusted(path / 'policy-before.json', '0600')) == PRESERVED_POLICY_SHA,
                'backup_preserved_policy')
    return value


def save_file(path, raw, mode=0o600):
    mark()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def backup():
    global POINT
    policy_before = deployment_policy()
    assert_controls()
    require((ROOT / 'current').resolve() == ROOT / 'releases' / OLD, 'baseline_pointer')
    tree(ROOT / 'releases' / OLD, OLD_MANIFEST, OLD_FILES)
    old_tar = trusted(ROOT / 'accepted' / OLD / 'bundle.tar', '0600')
    require(sha(old_tar) == OLD, 'baseline_accepted_tar')
    require(shutil.disk_usage(ROOT).free >= 2 * 1024**3, 'disk_reserve')
    before = unchanged_data()
    parent = ROOT / 'backups'
    info = parent.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022, 'backup_parent')
    POINT = parent / (TASK + '-' + datetime.now(ZoneInfo('Asia/Taipei')).strftime('%Y%m%dT%H%M%S%z') + '-' + uuid.uuid4().hex[:8])
    mark()
    POINT.mkdir(mode=0o700)
    saved = {}
    for index, name in enumerate(sorted(BASELINE_CONTROLS)):
        raw = trusted(Path(name))
        filename = 'control-' + str(index)
        save_file(POINT / filename, raw)
        saved[name] = {'backup': filename, 'sha256': sha(raw), 'bytes': len(raw), 'mode': BASELINE_CONTROLS[name]['mode']}
    mark()
    shutil.copytree(ROOT / 'releases' / OLD, POINT / 'program', symlinks=True)
    save_file(POINT / 'previous-approved.tar', old_tar)
    tree(POINT / 'program', OLD_MANIFEST, OLD_FILES)
    if PRESERVED_POLICY_SHA:
        save_file(POINT / 'policy-before.json', read(POLICY))
    assert_controls()
    recheck()
    require(unchanged_data() == before, 'data_changed_during_backup')
    require(deployment_policy() == policy_before, 'policy_changed_during_backup')
    result = {'schema': 'imap.' + TASK + '-backup/v1', 'status': 'RESTORE_POINT_SAVED_RUNTIME_UNCHANGED',
              'point': str(POINT), 'baseline': OLD, 'candidate': NEW, 'policyAbsent': policy_before is None,
              'policyBefore': policy_before,
              'at': datetime.now(ZoneInfo('Asia/Taipei')).isoformat(), 'saved': saved,
              'units': GUARD_UNITS, 'data': before, 'mutationStarted': True, 'runtimeChanged': False}
    private_json(POINT / 'backup.json', result)
    return result


def original(point, backup, path):
    return trusted(point / backup['saved'][str(path)]['backup'], '0600')


def patch_gate(raw, extra_paths=None):
    require(sha(raw) == BASELINE_CONTROLS[str(ROOT / 'bin/imap-admin')]['sha256'], 'backup_helper_sha')
    anchor = b'def bundle_path(name):\n'
    require(raw.count(anchor) == 1, 'gate_shape')
    names = EXTRA_PATHS if extra_paths is None else extra_paths
    return raw.replace(anchor, anchor + (' if name in ' + repr(tuple(names)) + ': return True\n').encode(), 1)


def gate_namespace(patched):
    namespace = {'__name__': 'ops23_existing_gate', '__file__': str(ROOT / 'bin/imap-admin')}
    exec(compile(patched, '<ops23-gate>', 'exec'), namespace)
    return namespace


def candidate_gate(patched, files, links):
    for name, expected in EXTRA_PATH_SHA.items():
        require(name in files and sha(files[name]) == expected, 'extra_path_sha')
    namespace = gate_namespace(patched)
    require(all(namespace['bundle_path'](name) for name in set(files) | set(links)), 'candidate_gate_paths')
    return namespace


def desired(point, saved, *, extra_paths=None):
    helper = ROOT / 'bin/imap-admin'
    patched = patch_gate(original(point, saved, helper), extra_paths)
    approved = json.loads(original(point, saved, ROOT / 'approved-bundles.json'))
    require(approved['schema'] == 'imap.approved-program/v1' and OLD in approved['bundleSha256']
            and NEW not in approved['bundleSha256'], 'approved_baseline')
    approved['bundleSha256'].append(NEW)
    return {helper: patched, ROOT / 'approved-bundles.json': (json.dumps(approved, ensure_ascii=False, indent=2) + '\n').encode()}


def stage_intent(point, saved, changes):
    expected = {str(path): sha(raw) for path, raw in changes.items()}
    previous = point / 'stage-intent.json'
    if previous.exists() or previous.is_symlink():
        raw = trusted(previous, '0600')
        legacy = ({str(path): sha(data) for path, data in desired(point, saved, extra_paths=EXTRA_PATHS[:3]).items()}
                  if TASK == 'ops23' else None)
        require(json.loads(raw) in ([expected, legacy] if TASK == 'ops23' else [expected]), 'stage_intent_drift')
    else:
        private_json(previous, expected)
        raw = trusted(previous, '0600')
    # A failed stage's intent and incoming tree are evidence, never overwritten or deleted.
    attempt = point / ('stage-attempt-' + uuid.uuid4().hex[:12])
    mark()
    attempt.mkdir(mode=0o700)
    private_json(attempt / 'intent.json', {'controls': expected, 'firstIntentSha256': sha(raw)})
    return attempt


def replace_control(path, raw, mode):
    recheck()
    mark(runtime=True)
    fd, temporary = tempfile.mkstemp(prefix='.ops23-', dir=path.parent)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, int(mode, 8))
    os.replace(temporary, path)


def bindings(program):
    code = ("import {filingPolicyBindings} from './" + DOMAIN + "pipeline/filing-carry-policy.mjs';"
            "console.log(JSON.stringify(filingPolicyBindings()));")
    result = subprocess.run([str(ROOT / 'runtime/bin/node'), '--input-type=module', '-e', code],
                            cwd=program, capture_output=True, text=True, timeout=20,
                            env={'PATH': '/usr/bin:/bin'})
    require(result.returncode == 0, 'bindings_command')
    value = json.loads(result.stdout)
    require(value == BINDINGS, 'implementation_bindings_mismatch')
    return value


def stage(point, saved):
    policy_before = deployment_policy()
    assert_controls()
    require((ROOT / 'current').resolve() == ROOT / 'releases' / OLD, 'baseline_pointer')
    tree(ROOT / 'releases' / OLD, OLD_MANIFEST, OLD_FILES)
    raw = sys.stdin.buffer.read(128 * 1024**2 + 1)
    files, links, manifest = archive(raw)
    before_rows = {r['path']: r['sha256'] for r in json.loads(read(point / 'program/bundle-manifest.json'))['files']}
    after_rows = {r['path']: r['sha256'] for r in manifest['files']}
    delta = [{'path': n, 'beforeSha256': before_rows.get(n), 'afterSha256': after_rows.get(n)}
             for n in sorted(set(before_rows) | set(after_rows)) if before_rows.get(n) != after_rows.get(n)]
    require(sha(json.dumps(delta, sort_keys=True, separators=(',', ':')).encode()) == DELTA_SHA, 'candidate_delta')
    changes = desired(point, saved)
    # Check the actual root dispatcher before creating any new stage evidence or incoming tree.
    namespace = candidate_gate(changes[ROOT / 'bin/imap-admin'], files, links)
    destination, accepted = ROOT / 'releases' / NEW, ROOT / 'accepted' / NEW
    require(not destination.exists() and not destination.is_symlink()
            and not accepted.exists() and not accepted.is_symlink(), 'retained_candidate_stop')
    require(shutil.disk_usage(ROOT).free >= 2 * 1024**3, 'disk_reserve')
    before = unchanged_data()
    attempt = stage_intent(point, saved, changes)
    incoming_parent = ROOT / 'incoming'
    meta = incoming_parent.lstat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == 0 and not meta.st_mode & 0o022, 'incoming_parent')
    mark()
    incoming = Path(tempfile.mkdtemp(prefix='ops23-', dir=incoming_parent)) / 'program'
    private_json(attempt / 'incoming.json', {'program': str(incoming)})
    materialize(raw, incoming)
    namespace['verify_manifest'](incoming)
    recheck()
    mark()
    os.rename(incoming, destination)
    accepted.mkdir(mode=0o700)
    save_file(accepted / 'bundle.tar', raw)
    for path, data in changes.items():
        replace_control(path, data, saved['saved'][str(path)]['mode'])
    assert_controls(changed=changes)
    recheck()
    require(unchanged_data() == before and (ROOT / 'current').resolve() == ROOT / 'releases' / OLD, 'stage_changed_data_or_pointer')
    require(deployment_policy() == policy_before, 'policy_changed_during_stage')
    value = {'status': 'STAGED_PINNED_NOT_ACTIVATED', 'at': datetime.now(ZoneInfo('Asia/Taipei')).isoformat(),
             'candidate': NEW, 'manifestSha256': MANIFEST, 'deltaSha256': DELTA_SHA,
             'rootGateAddedPaths': EXTRA_PATHS, 'controls': {str(p): sha(data) for p, data in changes.items()},
             'rootGateAddedPathSha256': EXTRA_PATH_SHA, 'stageAttempt': str(attempt),
             'bindings': bindings(destination), 'current': OLD, 'mutationStarted': True, 'runtimeChanged': True}
    private_json(point / 'staged.json', value)
    return value


def switch(target):
    recheck()
    mark(runtime=True)
    temp = ROOT / ('.ops23-current-' + uuid.uuid4().hex)
    temp.symlink_to(ROOT / 'releases' / target)
    os.replace(temp, ROOT / 'current')


def activate(point, saved):
    policy_before = deployment_policy()
    staged = json.loads(trusted(point / 'staged.json', '0600'))
    require(staged['candidate'] == NEW, 'staged_identity')
    assert_controls(changed=desired(point, saved))
    require((ROOT / 'current').resolve() == ROOT / 'releases' / OLD, 'baseline_pointer')
    tree(ROOT / 'releases' / OLD, OLD_MANIFEST, OLD_FILES)
    tree(ROOT / 'releases' / NEW, MANIFEST, NEW_FILES)
    require(sha(trusted(ROOT / 'accepted' / NEW / 'bundle.tar', '0600')) == NEW, 'accepted_candidate_sha')
    before = unchanged_data()
    current = point / 'current'
    mark()
    current.symlink_to(ROOT / 'releases' / NEW)
    help_text = command([str(ROOT / 'runtime/bin/node'), str(current / 'scripts/imap/filing-carry-policy-assemble.mjs'), '--help'])
    require('Offline only:' in help_text and '--decided-at ISO_TIME' in help_text, 'symlink_help_noop')
    actual_bindings = bindings(ROOT / 'releases' / NEW)
    switch(NEW)
    require((ROOT / 'current').resolve() == ROOT / 'releases' / NEW, 'activation_pointer')
    assert_controls(changed=desired(point, saved))
    recheck()
    require(unchanged_data() == before, 'activate_changed_data')
    require(deployment_policy() == policy_before, 'policy_changed_during_activate')
    value = {'status': 'ACTIVATED_POLICY_PRESERVED' if PRESERVED_POLICY_SHA else 'ACTIVATED_POLICY_NOT_INSTALLED',
             'candidate': NEW, 'manifestSha256': MANIFEST, 'policySha256': PRESERVED_POLICY_SHA,
             'at': datetime.now(ZoneInfo('Asia/Taipei')).isoformat(), 'bindings': actual_bindings,
             'symlinkHelp': help_text, 'dataUnchanged': True, 'mutationStarted': True, 'runtimeChanged': True}
    private_json(point / 'activated.json', value)
    return value


def check_assembly(policy_raw, receipt, *, approve_new_quarter_rows=False):
    policy = json.loads(policy_raw)
    require(receipt['status'] == 'PASS' and receipt['dryRun']['policyAccepted'] is True
            and receipt['dryRun']['filingsAccepted'] is True, 'assembly_rejected')
    require(receipt['policySha256'] == sha(policy_raw) and receipt['calendarFile']['sha256'] == CALENDAR_SHA
            and receipt['programRoot'] == str(ROOT / 'releases' / NEW) and receipt['dataRoot'] == str(DATA), 'assembly_binding')
    require(all(receipt['hashes'][key] == value and policy[key] == value for key, value in BINDINGS.items()), 'assembly_implementation_sha')
    require(policy['decidedAt'] == DECIDED_AT and policy['ownerWords'] == '可以'
            and policy['decision']['graceDays'] == 3 and policy['role'] == 'owner'
            and policy['status'] == 'approved', 'assembly_owner_ruling')
    stocks = receipt['dryRun']['stocks']
    require(len(stocks) == 3 and {r['code'] for r in stocks} == {'6781', '2327', '2883'}, 'assembly_stock_set')
    for row in stocks:
        require(row['carryUntil'] == ('2026-12-03' if row['code'] == '2883' else '2026-11-19'), 'assembly_carry_deadline')
        if approve_new_quarter_rows:
            new_quarter = row['code'] in {'6781', '2327'}
            require(row['carried'] is (not new_quarter) and row['period'] == ('2026Q3' if new_quarter else '2026Q2'),
                    'reviewed_new_quarter_profile')
        else:
            require(row['carried'] is True and row['period'] == '2026Q2', 'stock_changed_requires_assistant_review')
    return policy


def assembly_evidence_stamp():
    names = sorted(path.name for path in (DATA / 'indices').iterdir()
                   if re.fullmatch('[a-f0-9]{64}[.]json', path.name))
    return {'indicesNamesSha256': sha('\n'.join(names).encode()),
            'inputManifestSha256': sha(read(DATA / 'runs/input-manifest.json')),
            'siteCurrent': os.readlink(SITE / 'current')}


def assembly_source_bytes(receipt):
    names = set()
    for index in receipt['latestFetches']:
        require(re.fullmatch('indices/[a-f0-9]{64}[.]json', index['indexPath'])
                and re.fullmatch('[a-f0-9]{64}', index['sha256']), 'assembly_source_path')
        names.update([index['indexPath'], 'raw/' + index['sha256'] + '.json.gz'])
    prior = receipt['priorSelection']['prior']
    require(re.fullmatch('runs/attempts/[a-f0-9-]{36}-finish[.]json', prior['receiptPath'])
            and re.fullmatch('[0-9]{8}-[0-9]{4}-[a-f0-9]{8}', prior['releaseId']), 'assembly_prior_path')
    names.update([prior['receiptPath'], 'calculations/' + prior['releaseId'] + '/inputs.json',
                  'manifests/' + prior['releaseId'] + '.json'])
    return {name: sha(read(DATA / name)) for name in sorted(names)}


def assemble(point, saved):
    absent_policy()
    require((ROOT / 'current').resolve() == ROOT / 'releases' / NEW, 'candidate_pointer')
    trusted(point / 'activated.json', '0600')
    assert_controls(changed=desired(point, saved))
    tree(ROOT / 'releases' / NEW, MANIFEST, NEW_FILES)
    actual_bindings = bindings(ROOT / 'releases' / NEW)
    require(sha(CALENDAR_BYTES) == CALENDAR_SHA, 'calendar_sha')
    before = unchanged_data()
    stamp = assembly_evidence_stamp()
    scratch = point / ('assembly-' + uuid.uuid4().hex[:12])
    mark()
    scratch.mkdir(mode=0o700)
    save_file(scratch / 'office-calendar.json', CALENDAR_BYTES)
    out = scratch / 'filing-season-carry-forward.json'
    argv = [str(ROOT / 'runtime/bin/node'), str(ROOT / 'releases' / NEW / 'scripts/imap/filing-carry-policy-assemble.mjs'),
            '--data-root', str(DATA), '--program-root', str(ROOT / 'releases' / NEW), '--out', str(out),
            '--owner-words', '可以', '--decided-at', DECIDED_AT,
            '--owner-ruling', '本人已簽方案 A：缺件沿用上季，法定期限順延後寬限 3 曆日；一般與第一上市至 11/19，金控至 12/3',
            '--grace-days', '3', '--calendar-file', str(scratch / 'office-calendar.json')]
    result = invoke(argv, timeout=90)
    save_file(scratch / 'stdout.txt', result.stdout.encode())
    save_file(scratch / 'stderr.txt', result.stderr.encode())
    absent_policy()
    recheck()
    assert_controls(changed=desired(point, saved))
    require(unchanged_data() == before and assembly_evidence_stamp() == stamp, 'assembly_changed_data')
    record = {'status': 'ASSEMBLY_REVIEW_REQUIRED', 'scratch': str(scratch), 'exitCode': result.returncode,
              'bindings': actual_bindings, 'policyInstalled': False, 'dataUnchanged': True,
              'evidenceStamp': stamp, 'assemblyId': scratch.name.removeprefix('assembly-'),
              'at': datetime.now(ZoneInfo('Asia/Taipei')).isoformat()}
    if out.exists():
        policy_raw = trusted(out, '0600')
        receipt_raw = trusted(Path(str(out) + '.receipt.json'), '0600')
        record.update(policySha256=sha(policy_raw), receiptSha256=sha(receipt_raw),
                      assemblyReceipt=json.loads(receipt_raw), summary=trusted(Path(str(out) + '.summary.md'), '0600').decode())
        record['sourceByteHashes'] = assembly_source_bytes(record['assemblyReceipt'])
        try:
            require(result.returncode == 0, 'assembly_nonzero')
            check_assembly(policy_raw, record['assemblyReceipt'])
            record['status'] = 'ASSEMBLED_PASS_NOT_INSTALLED'
        except RuntimeError as error:
            record['reasonCode'] = str(error)
    else:
        record['reasonCode'] = 'assembly_produced_no_policy'
    private_json(scratch / 'operator-receipt.json', record)
    record['mutationStarted'], record['runtimeChanged'] = True, False
    return record


INSTALL_CODE = '''import hashlib,json,os,stat,sys
raw=sys.stdin.buffer.read(2*1024*1024+1)
assert len(raw)<=2*1024*1024 and hashlib.sha256(raw).hexdigest()==sys.argv[1]
root=os.open('/var/lib/jcv-imap',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 try:os.mkdir('policies',0o700,dir_fd=root)
 except FileExistsError:pass
 parent=os.open('policies',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=root)
 try:
  info=os.fstat(parent)
  assert info.st_uid==os.geteuid() and info.st_gid==os.getegid() and stat.S_IMODE(info.st_mode)==0o700
  fd=os.open('filing-season-carry-forward.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=parent)
  with os.fdopen(fd,'wb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
  os.fsync(parent)
 finally:os.close(parent)
finally:os.close(root)
'''


def installed_evidence(point, assembly_id=None, *, approve_new_quarter_rows=False):
    info = facts(POLICY, content=True)
    if assembly_id is None:
        intent = json.loads(trusted(point / 'install-intent.json', '0600'))
        assembly_id = intent['assemblyId']
        approve_new_quarter_rows = intent.get('approveNewQuarterRows') is True
    require(isinstance(assembly_id, str) and re.fullmatch('[a-f0-9]{12}', assembly_id), 'assembly_id')
    scratch = point / ('assembly-' + assembly_id)
    record = json.loads(trusted(scratch / 'operator-receipt.json', '0600'))
    if approve_new_quarter_rows:
        require(record['status'] == 'ASSEMBLY_REVIEW_REQUIRED'
                and record.get('reasonCode') == 'stock_changed_requires_assistant_review'
                and {key: record.get(key) for key in REVIEWED_NEW_QUARTER} == REVIEWED_NEW_QUARTER,
                'reviewed_assembly_identity')
    else:
        require(record['status'] == 'ASSEMBLED_PASS_NOT_INSTALLED', 'assembly_not_approved')
    require(record['exitCode'] == 0, 'assembly_nonzero')
    require(record['scratch'] == str(scratch), 'scratch_path')
    raw = trusted(scratch / 'filing-season-carry-forward.json', '0600')
    receipt_raw = trusted(scratch / 'filing-season-carry-forward.json.receipt.json', '0600')
    require(sha(raw) == record['policySha256'] and sha(receipt_raw) == record['receiptSha256'], 'assembly_receipt_drift')
    check_assembly(raw, json.loads(receipt_raw), approve_new_quarter_rows=approve_new_quarter_rows)
    return record, raw, info


def install(point, saved, approved_sha, assembly_id, *, approve_new_quarter_rows=False):
    absent_policy()
    assert_controls(changed=desired(point, saved))
    require((ROOT / 'current').resolve() == ROOT / 'releases' / NEW, 'candidate_pointer')
    tree(ROOT / 'releases' / NEW, MANIFEST, NEW_FILES)
    bindings(ROOT / 'releases' / NEW)
    record, raw, info = installed_evidence(point, assembly_id, approve_new_quarter_rows=approve_new_quarter_rows)
    require(approved_sha == record['policySha256'], 'operator_policy_sha_required')
    require(record['assemblyReceipt']['dryRun']['observedOn'] == datetime.now(ZoneInfo('Asia/Taipei')).date().isoformat(), 'assembly_date_stale')
    require(assembly_evidence_stamp() == record['evidenceStamp'], 'assembly_evidence_changed_reassemble')
    require(assembly_source_bytes(record['assemblyReceipt']) == record['sourceByteHashes'], 'assembly_source_bytes_changed_reassemble')
    before = unchanged_data()
    private_json(point / 'install-intent.json', {'policySha256': sha(raw), 'approvedPolicySha256': approved_sha,
                                               'assemblyId': assembly_id, 'approveNewQuarterRows': approve_new_quarter_rows})
    recheck()
    mark(runtime=True)
    result = invoke(['/usr/sbin/runuser', '-u', 'jcv-imap', '--', '/usr/bin/python3', '-I', '-B', '-c', INSTALL_CODE, sha(raw)],
                    input=raw.decode())
    require(result.returncode == 0, 'policy_exclusive_install_failed')
    require(read(POLICY) == raw, 'policy_cmp')
    require(facts(POLICY, content=True) == {'exists': True, 'type': 'file', 'uid': 998, 'gid': 998,
                                         'mode': '0600', 'bytes': len(raw), 'sha256': sha(raw)}, 'policy_owner_mode_sha')
    recheck()
    assert_controls(changed=desired(point, saved))
    require(unchanged_data() == before, 'install_changed_other_data')
    value = {'status': 'POLICY_INSTALLED_NATURAL_PUBLISH_PENDING', 'policySha256': sha(raw), 'cmpEqual': True,
             'approveNewQuarterRows': approve_new_quarter_rows,
             'candidate': NEW, 'bindings': BINDINGS, 'at': datetime.now(ZoneInfo('Asia/Taipei')).isoformat(),
             'mutationStarted': True, 'runtimeChanged': True}
    private_json(point / 'installed.json', value)
    return value


REMOVE_CODE = '''import hashlib,os,stat,sys
root=os.open('/var/lib/jcv-imap',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 parent=os.open('policies',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=root)
 try:
  fd=os.open('filing-season-carry-forward.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=parent)
  with os.fdopen(fd,'rb') as f:
   info=os.fstat(f.fileno());raw=f.read()
  assert info.st_uid==os.geteuid() and stat.S_ISREG(info.st_mode) and hashlib.sha256(raw).hexdigest()==sys.argv[1]
  current=os.stat('filing-season-carry-forward.json',dir_fd=parent,follow_symlinks=False)
  assert (current.st_dev,current.st_ino)==(info.st_dev,info.st_ino)
  os.unlink('filing-season-carry-forward.json',dir_fd=parent);os.fsync(parent)
 finally:os.close(parent)
finally:os.close(root)
'''


def rollback_plan(point, saved):
    intended = desired(point, saved)
    current = (ROOT / 'current').resolve()
    require(current in {ROOT / 'releases' / OLD, ROOT / 'releases' / NEW}, 'rollback_foreign_pointer')
    tree(ROOT / 'releases' / OLD, OLD_MANIFEST, OLD_FILES)
    for name in BASELINE_CONTROLS:
        path = Path(name)
        actual = trusted(path, BASELINE_CONTROLS[name]['mode'])
        choices = [original(point, saved, path)]
        if path in intended:
            choices.append(intended[path])
        require(actual in choices, 'rollback_foreign_control')
    policy_sha = None
    if PRESERVED_POLICY_SHA:
        deployment_policy()
    elif POLICY.exists() or POLICY.is_symlink():
        intent = json.loads(trusted(point / 'install-intent.json', '0600'))
        policy_sha = intent['policySha256']
        require(facts(POLICY)['type'] == 'file' and sha(read(POLICY)) == policy_sha, 'rollback_foreign_policy')
    return {'status': 'ROLLBACK_READY_NOT_EXECUTED', 'target': OLD, 'point': str(point),
            'removePolicySha256': policy_sha, 'preservePolicySha256': PRESERVED_POLICY_SHA,
            'restoreControlPaths': [str(p) for p in intended],
            'previousTarSha256': sha(trusted(point / 'previous-approved.tar', '0600')),
            'mutationStarted': False, 'runtimeChanged': False}


def rollback(point, saved):
    plan = rollback_plan(point, saved)
    before = unchanged_data()
    if plan['removePolicySha256']:
        mark(runtime=True)
        result = invoke(['/usr/sbin/runuser', '-u', 'jcv-imap', '--', '/usr/bin/python3', '-I', '-B', '-c', REMOVE_CODE,
                         plan['removePolicySha256']])
        require(result.returncode == 0, 'policy_remove_failed')
    if (ROOT / 'current').resolve() != ROOT / 'releases' / OLD:
        switch(OLD)
    for path in desired(point, saved):
        raw = original(point, saved, path)
        if read(path) != raw:
            replace_control(path, raw, saved['saved'][str(path)]['mode'])
    assert_controls()
    deployment_policy()
    recheck()
    require(unchanged_data() == before, 'rollback_changed_site_or_counters')
    return {'status': 'ROLLED_BACK_POLICY_PRESERVED' if PRESERVED_POLICY_SHA else 'ROLLED_BACK_TO_07AE_HISTORY_RETAINED',
            'target': OLD, 'policyAbsent': PRESERVED_POLICY_SHA is None, 'policySha256': PRESERVED_POLICY_SHA,
            'siteUnchanged': True, 'timerChanged': False, 'serviceStartedOrStopped': False,
            'mutationStarted': MUTATED, 'runtimeChanged': RUNTIME_CHANGED}


def cli():
    global DEADLINE, GUARD_UNITS, POINT
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=sorted(MUTATING | {'rollback-check', 'verify'}))
    parser.add_argument('--restore-point', type=Path)
    parser.add_argument('--approved-policy-sha')
    parser.add_argument('--assembly-id')
    parser.add_argument('--approve-new-quarter-rows', action='store_true')
    args = parser.parse_args()
    fds = []
    try:
        require(not PRESERVED_POLICY_SHA or args.action not in {'assemble', 'install'}, 'policy_mutation_forbidden')
        require(not args.approve_new_quarter_rows or args.action == 'install', 'approval_flag_only_for_install')
        identity()
        account = pwd.getpwnam('jcv-imap')
        require((account.pw_uid, account.pw_gid) == (998, 998), 'runtime_account_drift')
        require(facts(DATA).get('type') == 'directory' and facts(DATA)['uid'] == 998
                and facts(DATA)['gid'] == 998 and facts(DATA)['mode'] == '0700', 'data_root_owner_mode')
        require(facts(DATA / 'site').get('target') == str(SITE), 'data_site_alias_changed')
        for directory in [ROOT, ROOT / 'bin', ROOT / 'releases', ROOT / 'accepted', ROOT / 'incoming', ROOT / 'backups']:
            for parent in [directory, *directory.parents]:
                meta = parent.lstat()
                require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == 0 and not meta.st_mode & 0o022, 'root_directory_drift')
        node = ROOT / 'runtime/bin/node'
        resolved = node.resolve(strict=True)
        require(resolved.is_relative_to((ROOT / 'runtime').resolve(strict=True)), 'runtime_target_outside')
        for parent in set(node.parents) | set(resolved.parents) | {node, resolved}:
            meta = parent.lstat()
            require(meta.st_uid == 0 and (stat.S_ISLNK(meta.st_mode) or not meta.st_mode & 0o022), 'runtime_owner_mode')
        require(command([str(node), '--version']).strip() == 'v24.13.1', 'runtime_version_drift')
        if args.action in MUTATING:
            window(datetime.now(ZoneInfo('Asia/Taipei')), args.action)
        DEADLINE = time.monotonic() + 180
        signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(RuntimeError('operation_deadline')))
        signal.alarm(180)
        for path in [ROOT / '.deployment.lock', DATA / 'state/run.lock']:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            fds.append(fd)
            require(stat.S_ISREG(os.fstat(fd).st_mode), 'lock_not_regular')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise WindowWait('lock_busy') from None
        GUARD_UNITS = units()
        guard_units(GUARD_UNITS, gap=True)
        if args.action == 'backup':
            result = backup()
        else:
            POINT = args.restore_point
            saved = point_load(POINT)
            if args.action == 'stage': result = stage(POINT, saved)
            elif args.action == 'activate': result = activate(POINT, saved)
            elif args.action == 'assemble': result = assemble(POINT, saved)
            elif args.action == 'install': result = install(POINT, saved, args.approved_policy_sha, args.assembly_id,
                                                         approve_new_quarter_rows=args.approve_new_quarter_rows)
            elif args.action == 'rollback': result = rollback(POINT, saved)
            elif args.action == 'rollback-check': result = rollback_plan(POINT, saved)
            else:
                require((ROOT / 'current').resolve() == ROOT / 'releases' / NEW, 'candidate_pointer')
                tree(ROOT / 'releases' / NEW, MANIFEST, NEW_FILES)
                assert_controls(changed=desired(POINT, saved))
                policy_sha = None
                if PRESERVED_POLICY_SHA:
                    deployment_policy()
                    policy_sha = PRESERVED_POLICY_SHA
                elif (POINT / 'installed.json').exists():
                    record, raw, info = installed_evidence(POINT)
                    require(read(POLICY) == raw and info['uid'] == 998 and info['gid'] == 998 and info['mode'] == '0600', 'installed_policy_drift')
                    policy_sha = sha(raw)
                else:
                    absent_policy()
                result = {'status': 'DEPLOYMENT_VERIFIED_PUBLICATION_NOT_INFERRED' if policy_sha else 'RELEASE_VERIFIED_POLICY_NOT_INSTALLED',
                          'candidate': NEW, 'manifestSha256': MANIFEST,
                          'policySha256': policy_sha, 'bindings': bindings(ROOT / 'releases' / NEW),
                          'rollback': rollback_plan(POINT, saved), 'units': GUARD_UNITS,
                          'mutationStarted': False, 'runtimeChanged': False}
        emit(result)
        return 0 if result['status'] != 'ASSEMBLY_REVIEW_REQUIRED' else 2
    except Exception as error:
        waiting = isinstance(error, WindowWait) and not MUTATED
        emit({'status': 'WAIT_WINDOW' if waiting else 'STOP_NEEDS_INSPECTION' if MUTATED else 'STOP_NO_CHANGE',
              'reasonCode': str(error) if isinstance(error, RuntimeError) else type(error).__name__,
              'point': str(POINT) if POINT else None, 'mutationStarted': MUTATED,
              'runtimeChanged': RUNTIME_CHANGED, 'withdrawalRequired': RUNTIME_CHANGED})
        return 75 if waiting else 2
    finally:
        signal.alarm(0)
        for fd in reversed(fds):
            os.close(fd)


if __name__ == '__main__':
    raise SystemExit(cli())
