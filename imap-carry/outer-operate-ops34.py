"""Seal and run the Assistant's fixed OPS-34 commands using OPS-28 transport."""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import uuid

REPO = Path(__file__).resolve().parent.parent
MAINLINE = Path('/home/chenkuichen/app/jcv-ops')
CANDIDATES = Path.home() / '.local/share/jcv-imap-candidates-20261116'
HANDOFF = CANDIDATES / 'ops34-handoff'
RECEIPTS = CANDIDATES / 'ops34-receipts'
TAR = CANDIDATES / 'jc96-bc52a60/mainline-ledger/code.tar'
TAR_SHA = 'a4e37f46602fff233f9ceae7db9175cb7179c275119b8eefeecf883b3b8acb4b'
POINT = r'/opt/jcv-imap/backups/ops34-[0-9]{8}T[0-9]{6}[+]0800-[a-f0-9]{8}'
ENTRY = 'imap-carry/outer-operate-ops34.py'
BASE = 'imap-carry/outer-operate-ops28.py'
SLOT = 'imap-carry/readback-slot-ops28.py'
SSH = 'imap-ledger/outer-probe-adoption-retry.py'
SOURCES = {SSH} | {'imap-carry/' + name for name in (
    'common.py', 'baseline.py', 'package.py', 'preflight.py', 'control.py', 'readback.py', 'jc84.py', 'jc93.py',
    'jc96.py', 'outer-operate-ops28.py', 'outer-operate-ops34.py', 'readback-slot-ops28.py', 'readback-jc96.py',
    'offline-jc96.py',
)}
ORDER = ('inspect', 'backup', 'stage', 'activate', 'verify', 'rollback-check')
SLOTS = ('18:30', '20:00', '22:40')
PUBLIC_COMMANDS = (*ORDER, 'readback', 'readbackSlot', 'ledger-readback', 'rollback')
SCHEMA = 'imap.ops34-control/v1'
CONTROL = REPO / 'imap-carry/ops34-control.manifest'


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def sources(path, pin, repo=REPO):
    raw = path.read_bytes()
    require(sha(raw) == pin, 'control_manifest_sha')
    value = json.loads(raw)
    rows = value['files']
    require(value['schema'] == SCHEMA and value['tarSha256'] == TAR_SHA
            and len(rows) == len(SOURCES) and {row['path'] for row in rows} == SOURCES, 'control_manifest_paths')
    result = {}
    for row in rows:
        path = repo / row['path']
        require(path.resolve(strict=True) == path, 'control_source_path')
        data = path.read_bytes()
        require(sha(data) == row['sha256'], 'control_source_drift:' + row['path'])
        result[row['path']] = data
    return result


def transport(source):
    legacy = {'__name__': 'ops34_transport', '__file__': str(REPO / BASE)}
    exec(compile(source[BASE], legacy['__file__'], 'exec'), legacy)
    legacy_native = legacy['native_source']

    def native_source(verified, action):
        data = legacy_native(verified, action) + b'\n' + verified['imap-carry/jc96.py']
        if action == 'readback':
            # This source remains pinned for OPS-28. Inject the JC-96 canary policy in its private payload.
            start = b"    if PRESERVED_POLICY_SHA and scope == 'full':\n"
            end = b"    require(os.readlink(SITE / 'current') == 'releases/' + rid and sha(read(path))"
            require(data.count(start) == data.count(end) == 1, 'readback_filing_hook')
            check_at = data.index(start)
            data = (data[:check_at] + start + b"        filing_canaries(stocks, html)\n"
                    + data[data.index(end, check_at):])
            data += (b'\n_jc93_main = main\n' + verified[SLOT] + b'\n' +
                     verified['imap-carry/readback-jc96.py'])
        return data

    # Use the verified bytes throughout execution. The legacy transport still owns SSH and result capture.
    legacy.update(TAR=TAR, TAR_SHA=TAR_SHA, POINT=POINT, native_source=native_source,
                  sources=lambda _path, _pin: source)
    return legacy


def native_profile(t, source, action='stage'):
    native = {}
    exec(compile(t['native_source'](source, action), '<ops34-native>', 'exec'), native)
    return native


def private_directory(path, mode):
    info = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == mode, 'private_directory')


def inspect_pins(value, native):
    helper, approved = (str(native[key]) for key in ('HELPER', 'APPROVED'))
    controls = value['controls']
    require(value['expectedBaseline'] is True and value['runtimeChanged'] is False
            and value['manifestFiles'] == native['OLD_FILES'] and value['manifestSha256'] == native['OLD_MANIFEST']
            and value['sourceCommit'] == native['OLD_SOURCE_COMMIT'] and value['nodeVersion'] == 'v24.13.1'
            and value['policy']['sha256'] == native['PRESERVED_POLICY_SHA']
            and value['rootHelperSha256'] == controls[helper]['sha256']
            and all(name in native['BASELINE_CONTROLS'] and facts == native['BASELINE_CONTROLS'][name]
                    for name, facts in controls.items())
            and {helper, approved} <= controls.keys()
            and native['OLD'] in value['approvedBundles']['bundleSha256']
            and native['NEW'] not in value['approvedBundles']['bundleSha256'], 'jc93_inspect_baseline')


def step_pins(action, value, native, point):
    old, new = native['OLD'], native['NEW']
    manifest, policy, bindings = (native[key] for key in ('MANIFEST', 'PRESERVED_POLICY_SHA', 'BINDINGS'))
    if action == 'inspect':
        inspect_pins(value, native)
    elif action == 'backup':
        require(value['schema'] == 'imap.ops34-backup/v1' and re.fullmatch(POINT, value['point'])
                and value['baseline'] == old and value['candidate'] == new
                and value['policyBefore']['sha256'] == policy and value['runtimeChanged'] is False, 'backup_identity')
    elif action == 'stage':
        require(value['candidate'] == new and value['current'] == old and value['manifestSha256'] == manifest
                and value['deltaSha256'] == native['DELTA_SHA'] and value['bindings'] == bindings
                and value['rootGateAddedPaths'] == [] and value['rootGateAddedPathSha256'] == {}
                and value['controls'][str(native['HELPER'])] == native['BASELINE_CONTROLS'][str(native['HELPER'])]['sha256'],
                'stage_identity')
    elif action in {'activate', 'verify'}:
        require(value['candidate'] == new and value['manifestSha256'] == manifest
                and value['policySha256'] == policy and value['bindings'] == bindings, 'deployment_identity')
    elif action == 'rollback-check':
        require(value['target'] == value['previousTarSha256'] == old and value['point'] == point
                and value['removePolicySha256'] is None and value['preservePolicySha256'] == policy
                and value['mutationStarted'] is False, 'rollback_plan_identity')
    elif action == 'rollback':
        require(value['target'] == old and value['policySha256'] == policy and value['siteUnchanged'] is True,
                'rollback_identity')


def saved_step(t, source, pin, action, point):
    reference = RECEIPTS / (action + '.json')
    if not reference.exists():
        return None
    marker = json.loads(reference.read_bytes())
    directory = Path(marker['directory'])
    require(directory.parent == RECEIPTS and directory.resolve(strict=True) == directory, 'receipt_directory')
    row, value = t['receipt'](directory, source, pin, action)
    require(row['restorePoint'] == point and row['stdoutSha256'] == marker['stdoutSha256'], 'receipt_reference')
    return row, value


def restore_point_file():
    target = RECEIPTS / 'restore-point.json'
    require(os.readlink(HANDOFF / 'restore-point.json') == str(target), 'handoff_restore_point_link')
    return target


def bind_backup(t, value, directory):
    # The handoff's link stays sealed. Publish a complete, read-only receipt at its target.
    output = restore_point_file()
    raw = (directory / 'stdout.txt').read_bytes()
    require(json.loads(raw) == value, 'backup_stdout_changed')
    if os.path.lexists(output):
        require(not output.is_symlink() and output.read_bytes() == raw
                and stat.S_IMODE(output.stat().st_mode) == 0o400, 'handoff_restore_point_drift')
        return
    copy = directory / ('restore-point-' + uuid.uuid4().hex[:12] + '.json')
    t['write'](copy, raw)
    copy.chmod(0o400)
    os.link(copy, output, follow_symlinks=False)


def record_step_reference(t, action, row, directory):
    reference = RECEIPTS / (action + '.json')
    temporary = directory / ('reference-' + uuid.uuid4().hex[:12] + '.json')
    t['record'](temporary, {'directory': str(directory), 'stdoutSha256': row['stdoutSha256']})
    temporary.chmod(0o400)
    os.link(temporary, reference, follow_symlinks=False)


def finalize_step(t, action, row, value, directory):
    if action == 'backup':
        bind_backup(t, value, directory)
    record_step_reference(t, action, row, directory)


def recovered_output(action, row, value):
    output = {**row, 'reusedStepReceipt': True}
    if action == 'backup':
        output.update(newRestorePoint=value['point'], reusedBackupReceipt=True)
    return output


def recover_step(t, source, pin, action, point):
    """Reuse a confirmed response or stop if a previous dispatch is uncertain."""
    saved = saved_step(t, source, pin, action, point)
    if saved is not None:
        row, value = saved
        step_pins(action, value, native_profile(t, source), point)
        if action == 'backup':
            require(verified_restore_point(row, value) == value['point'], 'backup_reuse_identity')
        return recovered_output(action, row, value)

    completed = []
    for intent in sorted(RECEIPTS.glob('*/' + action + '-intent.json')):
        directory = intent.parent
        require(directory.resolve(strict=True) == directory
                and json.loads(intent.read_bytes()) == {'controlManifestSha256': pin, 'restorePoint': point},
                'step_intent_identity')
        record = directory / 'transport.json'
        require(record.is_file(), 'step_dispatch_unconfirmed')
        row = json.loads(record.read_bytes())
        if row.get('nativeStatus') in t['SUCCESS'][action]:
            verified, value = t['receipt'](directory, source, pin, action)
            require(verified['restorePoint'] == point, 'step_restore_point_drift')
            step_pins(action, value, native_profile(t, source), point)
            completed.append((verified, value, directory))
        else:
            require(row['action'] == action and row['mutationStarted'] is False and (
                row['status'] == 'STOP_NO_CHANGE' and row['sshDispatched'] is False or
                row['status'] == 'REMOTE_RESULT_RECORDED' and row['nativeStatus'] in {'WAIT_WINDOW', 'STOP_NO_CHANGE'}
            ), 'step_dispatch_unconfirmed')
    require(len(completed) <= 1, 'step_receipts_ambiguous')
    if completed:
        row, value, directory = completed[0]
        finalize_step(t, action, row, value, directory)
        return recovered_output(action, row, value)
    if action == 'backup':
        require(not os.path.lexists(restore_point_file()), 'backup_without_verified_receipt')
    return None


def verified_restore_point(row, value):
    saved = restore_point_file()
    require(not saved.is_symlink() and stat.S_IMODE(saved.stat().st_mode) == 0o400
            and sha(saved.read_bytes()) == row['stdoutSha256'] and re.fullmatch(POINT, value['point']),
            'ops34_restore_point_drift')
    return value['point']


def point_for(t, source, pin):
    verified = saved_step(t, source, pin, 'backup', None)
    require(verified is not None, 'ops34_backup_required')
    return verified_restore_point(*verified)


def dispatch(args, t, source, directory, row):
    action, pin = args.action, args.expected_control_sha
    require(not args.rollback_recovery or action == 'rollback-check', 'rollback_recovery_scope')
    if action == 'readback':
        args.readback_phase = args.readback_phase or SLOTS[0]
    else:
        require(args.readback_phase is None, 'readback_phase_scope')
    if args.dry_run:
        require(args.restore_point is None or action not in {'inspect', 'backup'}, 'restore_point_scope')
        return t['perform'](args, directory, row)
    require(args.restore_point is None, 'restore_point_is_bound_by_backup')
    point = None if action in {'inspect', 'backup'} else point_for(t, source, pin)
    args.restore_point = point
    if action in ORDER and not args.rollback_recovery:
        index = ORDER.index(action)
        if index:
            previous = ORDER[index - 1]
            require(saved_step(t, source, pin, previous, None if previous in {'inspect', 'backup'} else point) is not None,
                    'required_preceding_step:' + previous)
        recovered = recover_step(t, source, pin, action, point)
        if recovered is not None:
            row.update(recovered)
            return 0
        if action == 'backup':
            local = json.loads((RECEIPTS / 'offline-jc96.json').read_bytes())
            require(local['status'] == 'OFFLINE_JC96_PASS_NOT_DEPLOYED' and local['controlManifestSha256'] == pin
                    and local['p4RejectedOrPinned'] == 27 and local['additionalExceptions'] == 0
                    and local['installedHelperRejections'] == 0, 'offline_receipt_required')
        t['record'](directory / (action + '-intent.json'),
                    {'controlManifestSha256': pin, 'restorePoint': point})
    code = t['perform'](args, directory, row)
    if code == 0 and action in {*ORDER, 'rollback'}:
        value = json.loads((directory / 'stdout.txt').read_bytes())
        step_pins(action, value, native_profile(t, source), point)
        if action == 'backup':
            row['newRestorePoint'] = value['point']
    if action == 'readback' and row.get('status') == 'REMOTE_RESULT_RECORDED':
        value = json.loads((directory / 'stdout.txt').read_bytes())
        require(value.get('slotLocal') == args.readback_phase and value.get('readbackPhase') == 'full'
                and value['mutationStarted'] is False and value['runtimeChanged'] is False, 'readback_slot_result')
        row.update(slotLocal=value['slotLocal'], fullAcceptance=value['fullAcceptance'])
    return code


def prepare_handoff(t, manifest, pin):
    require(manifest.resolve(strict=True) == CONTROL and not os.path.lexists(HANDOFF), 'handoff_destination_exists')
    require(CANDIDATES.resolve(strict=True) == CANDIDATES, 'handoff_parent')
    destination = CANDIDATES / ('.ops34-handoff-' + uuid.uuid4().hex[:12])
    destination.mkdir(mode=0o700)
    files = {'control-manifest.json': manifest.read_bytes()}
    prefix = ['python3', '-B', str(MAINLINE / ENTRY)]
    common = ['--control-manifest', str(HANDOFF / 'control-manifest.json'), '--expected-control-sha', pin]
    for name in (*PUBLIC_COMMANDS, 'verify-mainline'):
        action = 'readback' if name == 'readbackSlot' else name
        command = shlex.join([*prefix, action, *common])
        shell = '#!/bin/sh\nset -eu\n'
        if name == 'readbackSlot':
            shell += ('case "$#" in\n'
                      '    0) ;;\n'
                      '    1) set -- "--slot-local=$1" ;;\n'
                      '    *) exit 2 ;;\n'
                      'esac\n')
            command += ' "$@"'
        if name == 'rollback-check':
            shell += ('case "$#" in\n'
                      '    0) ;;\n'
                      '    1) [ "$1" = recovery ] || exit 2; set -- --rollback-recovery ;;\n'
                      '    *) exit 2 ;;\n'
                      'esac\n')
            command += ' "$@"'
        files[name + '.sh'] = (shell + 'exec ' + command + '\n').encode()
    files['README.md'] = (
        '# OPS-34 JC-96\n\n'
        '操作順序、預期末行、台北時間與停止條件見 jcv-ops 主線 docs/deploy/ops34-jc96.md。\n'
        'backup 通過後才新增唯讀 restore-point.json。原始操作收據存於相鄰 ops34-receipts/。\n'
    ).encode()
    target = RECEIPTS / 'restore-point.json'
    files['handoff-manifest.json'] = (json.dumps({'restorePointTarget': str(target),
                                                 'files': {name: sha(raw) for name, raw in files.items()}},
                                                indent=2) + '\n').encode()
    for name, raw in files.items():
        path = destination / name
        t['write'](path, raw)
        path.chmod(0o400)
    (destination / 'restore-point.json').symlink_to(target)
    destination.chmod(0o500)
    require(not os.path.lexists(HANDOFF), 'handoff_destination_exists')
    destination.rename(HANDOFF)
    print(json.dumps({'status': 'PERSISTENT_HANDOFF_SAVED_READ_ONLY', 'path': str(HANDOFF),
                      'controlManifestSha256': pin, 'restorePoint': None}))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('action', choices=(*ORDER, 'rollback', 'readback', 'ledger-readback',
                                          'seal', 'verify-mainline', 'prepare-handoff'))
    parser.add_argument('--control-manifest', type=Path, default=CONTROL)
    parser.add_argument('--expected-control-sha')
    parser.add_argument('--restore-point', help='Only for a local dry run')
    parser.add_argument('--slot-local', choices=SLOTS, dest='readback_phase')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--rollback-recovery', action='store_true')
    args = parser.parse_args()
    if args.action == 'seal':
        rows = [{'path': name, 'sha256': sha((REPO / name).read_bytes())} for name in sorted(SOURCES)]
        raw = (json.dumps({'schema': SCHEMA, 'tarSha256': TAR_SHA, 'files': rows}, indent=2) + '\n').encode()
        with args.control_manifest.open('xb') as stream:
            stream.write(raw)
        print(json.dumps({'status': 'SEALED_NOT_DISPATCHED', 'sha256': sha(raw)}))
        return 0
    source = sources(args.control_manifest, args.expected_control_sha)
    if args.action == 'verify-mainline':
        require(REPO == MAINLINE, 'mainline_checkout_required')
        print('CONTROL_SOURCES_SHA_PASS')
        return 0
    t = transport(source)
    if args.action == 'prepare-handoff':
        prepare_handoff(t, args.control_manifest, args.expected_control_sha)
        return 0
    if not args.dry_run:
        require(REPO == MAINLINE and args.control_manifest == HANDOFF / 'control-manifest.json',
                'mainline_handoff_required')
        private_directory(HANDOFF, 0o500)
    parent = REPO / '.tmp/ops34-dry-runs' if args.dry_run else RECEIPTS
    parent.mkdir(mode=0o700, parents=args.dry_run, exist_ok=True)
    private_directory(parent, 0o700)
    fd = os.open(parent / '.operation.lock', os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    with os.fdopen(fd, 'rb') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        directory = parent / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
        directory.mkdir(mode=0o700)
        row = {'action': args.action, 'directory': str(directory), 'sshDispatched': False, 'mutationStarted': False}
        try:
            code = dispatch(args, t, source, directory, row)
        except Exception as error:
            row.update(status='REMOTE_RESULT_UNCERTAIN' if row['sshDispatched'] else 'STOP_NO_CHANGE',
                       reasonCode=str(error) if isinstance(error, RuntimeError) else type(error).__name__)
            code = 2
        t['record'](directory / 'transport.json', row)
        if (code == 0 and not args.dry_run and args.action in ORDER
                and not args.rollback_recovery and not row.get('reusedStepReceipt')):
            try:
                value = json.loads((directory / 'stdout.txt').read_bytes())
                finalize_step(t, args.action, row, value, directory)
            except Exception as error:
                row.update(status='HANDOFF_FINALIZATION_PENDING',
                           reasonCode=str(error) if isinstance(error, RuntimeError) else type(error).__name__)
                code = 2
        print(json.dumps(row, ensure_ascii=False))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
