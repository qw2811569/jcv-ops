"""Assistant-only fixed transport; worker uses --dry-run without SSH."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
from types import SimpleNamespace
import uuid

HERE = Path(__file__).resolve().parent
SOURCES = ['common.py', 'baseline.py', 'package.py', 'preflight.py', 'control.py', 'readback.py', 'probe.py', 'outer-operate.py']
JC84_SOURCES = SOURCES + ['jc84.py']
OPS26_SOURCES = ['common.py', 'universe_removal.py', 'outer-operate.py']
PROBE_ACTION = 'probe-universe-removal'
TAR = Path('/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/final-22c2821/mainline-ledger/code.tar')
TAR_SHA = '51b3d69ea3cf3517dde73c3c26a002d0d7cd2419f59831da8f05b3aadea486f2'
CALENDAR = HERE.parent / 'docs/calendars/gov-office-days-2026-11-14_2026-12-03.json'
CALENDAR_SHA = '02d74876b8c3eb28fecb410b26e571c6707266e7e270ed11917323b5e6e76277'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)


def sources(path, expected):
    raw = path.read_bytes()
    if sha(raw) != expected:
        raise RuntimeError('control_manifest_sha')
    manifest = json.loads(raw)
    rows = manifest['files']
    wanted = {'imap.ops23-control/v1': SOURCES, 'imap.ops25-control/v1': JC84_SOURCES,
              'imap.ops26-control/v1': OPS26_SOURCES}.get(manifest.get('schema'))
    if (wanted is None or len(rows) != len(wanted)
            or {row['path'] for row in rows} != set(wanted)):
        raise RuntimeError('control_manifest_paths')
    result = {}
    for row in rows:
        path = HERE / row['path']
        if path.is_symlink() or not path.resolve().is_relative_to(HERE):
            raise RuntimeError('control_source_path')
        raw = path.read_bytes()
        if sha(raw) != row['sha256']:
            raise RuntimeError('control_source_drift')
        result[row['path']] = raw
    return result


def shared_check(directory):
    profile = Path('/home/chenkuichen/.config/jcv-development/AI_CONTEXT.md')
    pattern = r'revision (\d+)；state SHA256：([a-f0-9]{64})'
    before = re.search(pattern, profile.read_text()).groups()
    result = subprocess.run(['python3', '/home/chenkuichen/.config/jcv-development/shared-context.py', 'check'],
                            capture_output=True, timeout=60)
    write(directory / 'shared-check-stdout.txt', result.stdout)
    write(directory / 'shared-check-stderr.txt', result.stderr)
    value = json.loads(result.stdout) if result.returncode == 0 else {}
    after = re.search(pattern, profile.read_text()).groups()
    if (result.returncode != 0 or value.get('status') != 'PASS' or before != after
            or (str(value.get('revision')), value.get('stateSha256')) != after
            or after != ('139', 'bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba')):
        raise RuntimeError('shared_context_check_failed')
    return value


def perform(args, directory, dispatch):
    if os.uname().nodename.split('.')[0] != 'jcv-code-dev':
        raise RuntimeError('development_host_required')
    source = sources(args.control_manifest, args.expected_control_sha)
    ops26 = 'universe_removal.py' in source
    if ops26 != (args.action == PROBE_ACTION):
        raise RuntimeError('probe_requires_ops26_control_and_action')
    if not ops26 and (getattr(args, 'date', None) is not None or getattr(args, 'stock_code', None) is not None):
        raise RuntimeError('probe_arguments_only_for_universe_removal')
    jc84 = 'jc84.py' in source
    task = 'ops25' if jc84 else 'ops23'
    if jc84 and args.action in {'assemble', 'install', 'probe'}:
        raise RuntimeError('action_outside_ops25_scope')
    restore_point = getattr(args, 'restore_point', None)
    if args.action not in {'backup', 'inspect', PROBE_ACTION} and not re.fullmatch('/opt/jcv-imap/backups/' + task + r'-[A-Za-z0-9+_-]+', restore_point or ''):
        raise RuntimeError('restore_point_required')
    if args.action == 'install' and (not re.fullmatch('[a-f0-9]{64}', getattr(args, 'approved_policy_sha', None) or '')
                                     or not re.fullmatch('[a-f0-9]{12}', getattr(args, 'assembly_id', None) or '')):
        raise RuntimeError('reviewed_policy_sha_and_assembly_id_required')
    if getattr(args, 'approve_new_quarter_rows', False) and args.action != 'install':
        raise RuntimeError('approval_flag_only_for_install')
    if args.action == 'ledger-readback' and not jc84:
        raise RuntimeError('ledger_readback_requires_ops25')
    if ops26 and any(getattr(args, name, None) is not None for name in
                     ['restore_point', 'approved_policy_sha', 'assembly_id', 'readback_phase']):
        raise RuntimeError('unsupported_probe_arguments')
    if ops26:
        native = b'\n'.join(source[name] for name in ['common.py', 'universe_removal.py'])
        probe = {'__name__': 'ops26_verified_control'}
        exec(compile(native, '<ops26-verified-control>', 'exec'), probe)
        day = probe['PROBE_DAY'] if args.date is None else args.date
        code = probe['PROBE_CODE'] if args.stock_code is None else args.stock_code
        probe['probe_args'](day, code)
        native_args = ['ops26-native', '--date', day, '--stock-code', code]
    else:
        module = {'inspect': 'preflight.py', 'readback': 'readback.py', 'ledger-readback': 'readback.py',
                  'probe': 'probe.py'}.get(args.action, 'control.py')
        names = ['common.py'] + ([] if args.action in {'inspect', 'probe'} else ['baseline.py', 'package.py']) + [module]
        native = b'\n'.join(source[name] for name in names)
        native_args = ['ops23-native', *([] if args.action in {'inspect', 'readback', 'probe'} else [args.action])]
        if jc84:
            # Suppress library CLI guards; the closed profile dispatches explicitly last.
            names = ['common.py', 'baseline.py', 'package.py', module, 'jc84.py']
            native = b"__name__='ops25_native'\n" + b'\n'.join(source[name] for name in names)
            native += b'\nraise SystemExit(jc84_cli())\n'
            native_args = ['ops25-native', args.action]
    for key in ['restore_point', 'approved_policy_sha', 'assembly_id']:
        value = getattr(args, key, None)
        if value:
            native_args += ['--' + key.replace('_', '-'), value]
    if getattr(args, 'approve_new_quarter_rows', False):
        native_args += ['--approve-new-quarter-rows']
    if getattr(args, 'readback_phase', None):
        if args.action != 'readback':
            raise RuntimeError('readback_phase_only_for_readback')
        native_args += ['--phase', args.readback_phase]
    calendar = b'' if ops26 else CALENDAR.read_bytes()
    if not ops26 and sha(calendar) != CALENDAR_SHA:
        raise RuntimeError('calendar_drift')
    tar = Path('/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/jc84-33a720c/mainline-ledger/code.tar') if jc84 else TAR
    tar_sha = 'c6095094c303c293b3cbd0862ac691198bba1b1aa6b257c6a9dbcc85dbff801f' if jc84 else TAR_SHA
    payload = tar.read_bytes() if args.action == 'stage' else b''
    if args.action == 'stage' and sha(payload) != tar_sha:
        raise RuntimeError('candidate_tar_drift')
    b64 = lambda raw: base64.b64encode(raw).decode()
    wrapper = ('import base64,sys\nsys.argv=' + repr(native_args) + '\nCALENDAR_BYTES=base64.b64decode(' +
               repr(b64(calendar)) + ')\nexec(compile(base64.b64decode(' + repr(b64(native)) +
               '),"<ops23-fixed-operation>","exec"))\n')
    remote = 'sudo -n /usr/bin/python3 -I -B -c ' + shlex.quote(wrapper)
    if len(remote.encode()) > 120000:
        raise RuntimeError('remote_command_size')
    argv = ['ssh', '-F', '/dev/null', '-i', '/home/chenkuichen/.ssh/google_compute_engine',
            '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'HostKeyAlias=compute.6713727124463636319',
            '-o', 'UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts',
            '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=15',
            '-o', 'ClearAllForwardings=yes', 'chenkuichen@34.80.207.76', remote]
    if ops26:
        if not args.dry_run:
            reason = probe['wait_reason'](probe['taipei_now']())
            if reason:
                return probe_wait(directory, reason)
        payload = probe['build_probe_archive']()
    if args.dry_run:
        result = {'status': 'PREPARED_NOT_DISPATCHED', 'action': args.action,
                  'sourceSha256': sha(native), 'controlManifestSha256': args.expected_control_sha,
                  'restorePoint': restore_point, 'payloadBytes': len(payload),
                  'readbackPhase': (getattr(args, 'readback_phase', None) or 'first') if args.action == 'readback' else None,
                  'calendarSha256': sha(calendar) if not ops26 else None, 'directory': str(directory),
                  'sshDispatched': False, 'mutationStarted': False,
                  'approveNewQuarterRows': getattr(args, 'approve_new_quarter_rows', False),
                  'target': {'instance': 'jcv-dev', 'project': 'jcv-dev-joyce-20260605',
                             'id': '6713727124463636319'}}
        if ops26:
            result.update(date=day, scope='full', stockCode=code, payloadSha256=sha(payload),
                          sourceCommit=probe['PROBE_COMMIT'])
        print(json.dumps(result))
        write(directory / 'transport.json', (json.dumps(result, indent=2) + '\n').encode())
        return 0
    context = shared_check(directory)
    if ops26:
        reason = probe['wait_reason'](probe['taipei_now']())
        if reason:
            return probe_wait(directory, reason)
    dispatch['sent'] = True
    try:
        result = subprocess.run(argv, input=payload, capture_output=True, timeout=240)
    except subprocess.TimeoutExpired as error:
        result = SimpleNamespace(returncode=124, stdout=error.stdout or b'', stderr=error.stderr or b'')
    write(directory / 'stdout.txt', result.stdout)
    write(directory / 'stderr.txt', result.stderr)
    try:
        value = json.loads(result.stdout)
        known = result.returncode in {0, 2, 75} and isinstance(value.get('mutationStarted'), bool)
    except (ValueError, AttributeError):
        value, known = {}, False
    receipt = {'status': 'REMOTE_RESULT_RECORDED' if known else 'REMOTE_RESULT_UNCERTAIN',
               'action': args.action, 'directory': str(directory), 'sshExitCode': result.returncode,
               'restorePoint': restore_point, 'payloadSha256': sha(payload) if payload else None,
               'readbackPhase': (getattr(args, 'readback_phase', None) or 'first') if args.action == 'readback' else None,
               'sharedContext': context, 'controlManifestSha256': args.expected_control_sha,
               'sourceSha256': sha(native), 'stdoutSha256': sha(result.stdout),
               'stderrSha256': sha(result.stderr), 'sshDispatched': True,
               'nativeStatus': value.get('status') if known else None,
               'approveNewQuarterRows': getattr(args, 'approve_new_quarter_rows', False),
               'mutationStarted': value.get('mutationStarted') if known else None}
    if ops26:
        receipt.update(date=day, scope='full', stockCode=code, sourceCommit=probe['PROBE_COMMIT'])
        expected_status = {0: probe['PROBE_RECORDED'], 2: 'STOP_NO_CHANGE', 75: 'WAIT_WINDOW'}.get(result.returncode)
        if known and (value['status'] != expected_status or value['mutationStarted'] is not False
                      or value.get('runtimeChanged') is not False):
            raise RuntimeError('probe_native_status')
        if known:
            receipt['reasonCode'] = value.get('reasonCode')
        if known and result.returncode == 0:
            receipt.update(record_probe(directory, probe, value))
    write(directory / 'transport.json', (json.dumps(receipt, indent=2) + '\n').encode())
    print(json.dumps(receipt, ensure_ascii=False))
    return result.returncode if known else 2


def record_probe(directory, probe, value):
    if value['archiveSha256'] != probe['PROBE_ARCHIVE_SHA'] or value['archiveCommit'] != probe['PROBE_COMMIT']:
        raise RuntimeError('probe_native_archive_binding')
    raw = base64.b64decode(value['probeStdoutBase64'], validate=True)
    summary = probe['probe_summary'](json.loads(raw))
    write(directory / 'probe.json', raw)
    print(json.dumps(summary, ensure_ascii=False))
    return {'probeSha256': sha(raw), 'finishPath': value['finishPath'], 'finishSha256': value['finishSha256']}


def probe_wait(directory, reason):
    receipt = {'status': 'WAIT_WINDOW', 'nativeStatus': None,
               'reasonCode': reason,
               'sshDispatched': False, 'mutationStarted': False, 'directory': str(directory)}
    write(directory / 'transport.json', (json.dumps(receipt, indent=2) + '\n').encode())
    print(json.dumps(receipt))
    return 75


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['inspect', 'backup', 'stage', 'activate', 'assemble', 'install',
                                         'verify', 'rollback-check', 'rollback', 'readback', 'ledger-readback', 'probe', PROBE_ACTION])
    parser.add_argument('--control-manifest', type=Path, required=True)
    parser.add_argument('--expected-control-sha', required=True)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--restore-point')
    parser.add_argument('--approved-policy-sha')
    parser.add_argument('--assembly-id')
    parser.add_argument('--approve-new-quarter-rows', action='store_true')
    parser.add_argument('--readback-phase', choices=['first', 'full'])
    parser.add_argument('--date')
    parser.add_argument('--stock-code')
    args = parser.parse_args()
    task = ('ops26' if args.action == PROBE_ACTION else
            'ops25' if json.loads(args.control_manifest.read_bytes()).get('schema') == 'imap.ops25-control/v1' else 'ops23')
    directory = HERE.parent / ('.tmp/' + task + '-operation-receipts') / (
        datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True, mode=0o700)
    dispatch = {'sent': False}
    try:
        return perform(args, directory, dispatch)
    except Exception as error:
        receipt = {'status': 'REMOTE_RESULT_UNCERTAIN' if dispatch['sent'] else 'STOP_NO_CHANGE',
                   'directory': str(directory), 'exceptionType': type(error).__name__,
                   'reasonCode': str(error) if isinstance(error, RuntimeError) else type(error).__name__,
                   'sshDispatched': dispatch['sent'], 'mutationStarted': None if dispatch['sent'] else False}
        write(directory / 'client-error.json', (json.dumps(receipt, indent=2) + '\n').encode())
        print(json.dumps(receipt))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
