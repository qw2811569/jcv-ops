"""Sealed JC-93 transport for the Assistant. Dry runs perform no SSH."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import uuid

REPO = Path(__file__).resolve().parent.parent
HERE = REPO / 'imap-carry'
CANDIDATES = Path.home() / '.local/share/jcv-imap-candidates-20261116'
RECEIPTS = CANDIDATES / 'ops28-receipts'
TAR = CANDIDATES / 'jc93-a08f985/mainline-ledger/code.tar'
TAR_SHA = '1185d3fdcc27581c97f7ac44b45ba51314a2a899f102d158137ef5d1fec61afa'
SSH = 'imap-ledger/outer-probe-adoption-retry.py'
BASE = ['common.py', 'baseline.py', 'package.py']
MODULES = {'inspect': 'preflight.py', 'readback': 'readback.py', 'ledger-readback': 'readback.py'}
PROFILE = ['jc84.py', 'jc93.py']
SOURCES = {SSH} | {'imap-carry/' + name for name in [*BASE, *MODULES.values(), *PROFILE,
           'control.py', 'outer-operate-ops28.py', 'offline-jc93.py', 'commands-jc93.py']}
SUCCESS = {
    'inspect': {'PREFLIGHT_RECORDED_NOT_DEPLOYED'},
    'backup': {'RESTORE_POINT_SAVED_RUNTIME_UNCHANGED'},
    'stage': {'STAGED_PINNED_NOT_ACTIVATED'},
    'activate': {'ACTIVATED_POLICY_PRESERVED'},
    'verify': {'DEPLOYMENT_VERIFIED_PUBLICATION_NOT_INFERRED'},
    'rollback-check': {'ROLLBACK_READY_NOT_EXECUTED'},
    'rollback': {'ROLLED_BACK_POLICY_PRESERVED'},
    'readback': {'NATURAL_PUBLICATION_VERIFIED', 'NATURAL_EARLY_PUBLICATION_VERIFIED_FULL_PENDING',
                 'NATURAL_ATTEMPT_STOP_RECORDED', 'NATURAL_ATTEMPT_RECORDED', 'NATURAL_FULL_1589_EVIDENCE_MISMATCH',
                 'NATURAL_PUBLICATION_PROGRAM_UNCONFIRMED'},
    'ledger-readback': {'LEDGER_DAILY_RECORDED', 'LEDGER_ADOPTION_RETRY_STILL_FAILED', 'LEDGER_ADOPTION_RETRY_UNCONFIRMED'},
}
POINT = r'/opt/jcv-imap/backups/ops28-[0-9]{8}T[0-9]{6}[+]0800-[a-f0-9]{8}'


def require(condition, code):
    if not condition:
        raise RuntimeError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)


def record(path, value):
    write(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode())


def sources(path, pin, repo=REPO, *, revision=None):
    raw = path.read_bytes()
    require(sha(raw) == pin, 'control_manifest_sha')
    value = json.loads(raw)
    rows = value['files']
    require(value['schema'] == 'imap.ops28-control/v1' and value['tarSha256'] == TAR_SHA
            and len(rows) == len(SOURCES) and {row['path'] for row in rows} == SOURCES, 'control_manifest_paths')
    result = {}
    for row in rows:
        source = repo / row['path']
        if revision is None:
            require(source.resolve(strict=True) == source, 'control_source_path')
            data = source.read_bytes()
        else:
            data = subprocess.run(['git', 'show', revision + ':' + row['path']], cwd=repo, check=True,
                                  capture_output=True, timeout=20).stdout
        require(sha(data) == row['sha256'], 'control_source_drift:' + row['path'])
        result[row['path']] = data
    return result


def native_source(source, action):
    files = [*BASE, MODULES.get(action, 'control.py'), *PROFILE]
    return b'\n'.join([b"__name__='ops28_native'", *(source['imap-carry/' + name] for name in files)])


def receipt(directory, source, pin, action, phase=None):
    row = json.loads((directory / 'transport.json').read_bytes())
    raw = (directory / 'stdout.txt').read_bytes()
    value = json.loads(raw)
    require(row['stdoutSha256'] == sha(raw) and row['stderrSha256'] == sha((directory / 'stderr.txt').read_bytes())
            and row['status'] == 'REMOTE_RESULT_RECORDED' and row['sshDispatched'] is True and row['sshExitCode'] == 0
            and row['controlManifestSha256'] == pin and row['sourceSha256'] == sha(native_source(source, action))
            and row['action'] == action and row['readbackPhase'] == phase
            and row['nativeStatus'] == value['status'] and value['status'] in SUCCESS[action]
            and row['mutationStarted'] is value['mutationStarted'], 'receipt_provenance')
    return row, value


def perform(args, directory, row):
    require(os.uname().nodename.split('.')[0] == 'jcv-code-dev', 'development_host_required')
    source = sources(args.control_manifest, args.expected_control_sha)
    action, point, phase = args.action, args.restore_point, args.readback_phase
    require((point is None) if action in {'inspect', 'backup'} else re.fullmatch(POINT, point or ''), 'restore_point_scope')
    require(phase is None or action == 'readback', 'readback_phase_scope')
    phase = (phase or 'first') if action == 'readback' else None
    native = native_source(source, action)
    payload = TAR.read_bytes() if action == 'stage' else b''
    require(action != 'stage' or sha(payload) == TAR_SHA, 'candidate_tar_drift')
    ssh = {'__name__': 'ops28_verified_ssh', '__file__': str(REPO / SSH)}
    exec(compile(source[SSH], str(REPO / SSH), 'exec'), ssh)
    argv = ssh['ssh_command'](native, json.dumps({'action': action, 'restore_point': point, 'phase': phase}).encode(), None)
    row.update(restorePoint=point, readbackPhase=phase, controlManifestSha256=args.expected_control_sha,
               sourceSha256=sha(native), payloadSha256=sha(payload) if payload else None)
    if args.dry_run:
        row.update(status='PREPARED_NOT_DISPATCHED', payloadBytes=len(payload))
        return 0
    row['sharedContext'] = ssh['shared_check'](directory)
    row['sshDispatched'] = True
    row['mutationStarted'] = None
    try:
        result = subprocess.run(argv, input=payload, capture_output=True, timeout=240)
        out, err, code = result.stdout, result.stderr, result.returncode
    except subprocess.TimeoutExpired as error:
        out, err, code = error.stdout or b'', error.stderr or b'', 124
    write(directory / 'stdout.txt', out)
    write(directory / 'stderr.txt', err)
    row.update(sshExitCode=code, stdoutSha256=sha(out), stderrSha256=sha(err))
    value = json.loads(out)
    require(isinstance(value.get('mutationStarted'), bool) and (
        (code == 0 and value['status'] in SUCCESS[action])
        or (code == 75 and value['status'] in {'WAIT_WINDOW', 'WAIT_NATURAL_PUBLISHER', 'WAIT_NATURAL_LEDGER'})
        or (code == 2 and value['status'] in {'STOP_NO_CHANGE', 'STOP_NEEDS_INSPECTION', 'READBACK_INCOMPLETE',
                                            'NATURAL_ATTEMPT_INCOMPLETE', 'NATURAL_SLOT_START_MISSING'})
    ), 'native_result_uncertain')
    row.update(status='REMOTE_RESULT_RECORDED', nativeStatus=value['status'],
               mutationStarted=value['mutationStarted'], reasonCode=value.get('reasonCode'))
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=SUCCESS)
    parser.add_argument('--control-manifest', type=Path, required=True)
    parser.add_argument('--expected-control-sha', required=True)
    parser.add_argument('--restore-point')
    parser.add_argument('--readback-phase', choices=['first', 'full'])
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    parent = REPO / '.tmp/ops28-dry-runs' if args.dry_run else RECEIPTS
    parent.mkdir(mode=0o700, parents=args.dry_run, exist_ok=True)
    require(parent.resolve(strict=True) == parent and parent.stat().st_uid == os.geteuid()
            and parent.stat().st_mode & 0o777 == 0o700, 'private_receipt_root')
    directory = parent / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(mode=0o700)
    row = {'action': args.action, 'directory': str(directory), 'sshDispatched': False, 'mutationStarted': False}
    try:
        code = perform(args, directory, row)
    except Exception as error:
        row.update(status='REMOTE_RESULT_UNCERTAIN' if row['sshDispatched'] else 'STOP_NO_CHANGE',
                   reasonCode=str(error) if isinstance(error, RuntimeError) else type(error).__name__)
        code = 2
    record(directory / 'transport.json', row)
    print(json.dumps(row, ensure_ascii=False))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
