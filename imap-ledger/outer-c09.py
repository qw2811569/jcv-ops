"""Assistant-executed C09 transport. Reviewed source only, no ledger assets."""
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
import sys
from types import SimpleNamespace
import uuid

HERE = Path(__file__).resolve().parent
TAR = Path('/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/c09/code.tar')
CANDIDATE = '52d0d66271f1abc453d31593c5f7df2980ac385cbb72f0ae5eea116c9c9f0ec7'
CONTROL_NAMES = ['c09_package.py', 'c09_control.py', 'outer-c09.py', 'test_c09.py', 'c09_checks.py']


class ClientParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError('invalid_arguments')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)


def alert():
    try:
        subprocess.run(['/home/chenkuichen/.local/bin/herdr-task', 'alert', 'OPS-11 C09 部署停止',
                        '--body', '步驟未通過，原件與收據保留；請 Assistant 讀回並依停點處理。'],
                       capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def sources(path, expected):
    raw = path.read_bytes()
    if sha(raw) != expected:
        raise ValueError('control_manifest_sha')
    manifest = json.loads(raw)
    if manifest.get('schema') != 'imap.ops11-c09-control/v1':
        raise ValueError('control_manifest_schema')
    rows = manifest['files']
    if len(rows) != len(CONTROL_NAMES) or {row['path'] for row in rows} != set(CONTROL_NAMES):
        raise ValueError('control_manifest_paths')
    result = {}
    for row in rows:
        source = HERE / row['path']
        if source.is_symlink() or source.resolve().parent != HERE:
            raise ValueError('control_source_path')
        data = source.read_bytes()
        if sha(data) != row['sha256']:
            raise ValueError('control_source_drift')
        result[row['path']] = data
    return result


def shared_check(directory):
    profile = Path('/home/chenkuichen/.config/jcv-development/AI_CONTEXT.md')
    pattern = r'revision (\d+)；state SHA256：([a-f0-9]{64})'
    before = re.search(pattern, profile.read_text()).groups()
    check = subprocess.run(['python3', '/home/chenkuichen/.config/jcv-development/shared-context.py', 'check'],
                           capture_output=True, timeout=60)
    for suffix in ['stdout', 'stderr']:
        write(directory / ('shared-check-' + suffix + '.txt'), getattr(check, suffix))
    value = json.loads(check.stdout) if check.returncode == 0 else {}
    after = re.search(pattern, profile.read_text()).groups()
    if (check.returncode != 0 or value.get('status') != 'PASS' or before != after
            or (str(value.get('revision')), value.get('stateSha256')) != after):
        raise RuntimeError('shared_context_check_failed')
    return value


def perform(directory, dispatch):
    parser = ClientParser()
    parser.add_argument('action', choices=['stage', 'activate', 'rollback', 'status'])
    parser.add_argument('--control-manifest', type=Path, required=True)
    parser.add_argument('--expected-control-sha', required=True)
    parser.add_argument('--deployment-date')
    parser.add_argument('--restore-point')
    args = parser.parse_args()
    if os.uname().nodename.split('.')[0] != 'jcv-code-dev':
        raise RuntimeError('development_host_required')
    if args.action in {'stage', 'activate'} and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', args.deployment_date or ''):
        raise ValueError('deployment_date_required')
    if args.action in {'activate', 'rollback'} and not args.restore_point:
        raise ValueError('restore_point_required')
    if args.restore_point and not re.fullmatch(r'/opt/jcv-imap/backups/ops11-c09-[A-Za-z0-9+_-]+', args.restore_point):
        raise ValueError('restore_point_path')
    source = sources(args.control_manifest, args.expected_control_sha)
    payload = TAR.read_bytes() if args.action == 'stage' else b''
    if args.action == 'stage' and sha(payload) != CANDIDATE:
        raise ValueError('candidate_archive_drift')
    native_args = ['ops11-c09.py', args.action]
    for key in ['deployment_date', 'restore_point']:
        value = getattr(args, key)
        if value:
            native_args += ['--' + key.replace('_', '-'), value]
    b64 = lambda raw: base64.b64encode(raw).decode()
    wrapper = ('import base64,sys,types\n'
               'm=types.ModuleType("c09_package");sys.modules[m.__name__]=m\n'
               'exec(compile(base64.b64decode(' + repr(b64(source['c09_package.py'])) + '),"<c09-package>","exec"),m.__dict__)\n'
               'sys.argv=' + repr(native_args) + '\n'
               'exec(compile(base64.b64decode(' + repr(b64(source['c09_control.py'])) + '),"<ops11-c09-control>","exec"))\n')
    remote = 'sudo -n /usr/bin/python3 -I -B -c ' + shlex.quote(wrapper)
    if len(remote.encode()) > 120000:
        raise ValueError('remote_command_size')
    context = shared_check(directory)
    argv = ['ssh', '-F', '/dev/null', '-i', '/home/chenkuichen/.ssh/google_compute_engine',
            '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'HostKeyAlias=compute.6713727124463636319',
            '-o', 'UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts',
            '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=15',
            '-o', 'ClearAllForwardings=yes', 'chenkuichen@34.80.207.76', remote]
    dispatch['sshDispatched'] = True
    try:
        result = subprocess.run(argv, input=payload, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired as error:
        result = SimpleNamespace(returncode=124, stdout=error.stdout or b'', stderr=error.stderr or b'')
    try:
        native = json.loads(result.stdout)
        known = isinstance(native, dict) and isinstance(native.get('mutationStarted'), bool)
    except (ValueError, UnicodeError):
        native, known = {}, False
    receipt = {'action': args.action, 'deploymentDate': args.deployment_date, 'restorePoint': args.restore_point,
               'sshExitCode': result.returncode, 'directory': str(directory), 'sharedContext': context,
               'controlManifestSha256': args.expected_control_sha, 'candidateSha256': CANDIDATE,
               'sourceSha256': sha(source['c09_control.py']), 'packageVerifierSha256': sha(source['c09_package.py']),
               'stdoutSha256': sha(result.stdout), 'stderrSha256': sha(result.stderr), 'sshDispatched': True,
               'status': 'REMOTE_RESULT_RECORDED' if known else 'REMOTE_RESULT_UNCERTAIN',
               'nativeStatus': native.get('status') if known else None,
               'mutationStarted': native.get('mutationStarted') if known else None,
               'withdrawalRequired': native.get('withdrawalRequired') if known else None}
    for name, raw in [('transport.json', (json.dumps(receipt, indent=2) + '\n').encode()),
                      ('stdout.txt', result.stdout), ('stderr.txt', result.stderr)]:
        write(directory / name, raw)
    print(json.dumps(receipt, ensure_ascii=False))
    if result.returncode not in {0, 75} or not known:
        alert()
    return result.returncode if known else 2


def main():
    directory = HERE.parent / '.tmp/ops11-c09-operation-receipts' / (
        datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True, mode=0o700)
    dispatch = {'sshDispatched': False}
    try:
        return perform(directory, dispatch)
    except SystemExit as error:
        if error.code == 0:
            receipt = {'status': 'LOCAL_HELP', 'directory': str(directory), 'sshDispatched': False, 'mutationStarted': False}
            write(directory / 'transport.json', (json.dumps(receipt, indent=2) + '\n').encode())
            return 0
        raise
    except Exception as error:
        code = str(error)
        sent = dispatch['sshDispatched']
        receipt = {'status': 'REMOTE_RESULT_UNCERTAIN' if sent else 'STOP_NO_CHANGE',
                   'directory': str(directory), 'exceptionType': type(error).__name__,
                   'reasonCode': code if re.fullmatch('[a-z0-9_]{1,100}', code) else type(error).__name__,
                   'sshDispatched': sent, 'mutationStarted': None if sent else False, 'withdrawalRequired': None if sent else False}
        path = directory / ('client-error.json' if (directory / 'transport.json').exists() else 'transport.json')
        try:
            write(path, (json.dumps(receipt, indent=2) + '\n').encode())
        except OSError:
            receipt['receiptWriteFailed'] = True
        print(json.dumps(receipt))
        alert()
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
