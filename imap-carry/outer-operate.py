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
SOURCES = ['common.py', 'preflight.py', 'outer-operate.py']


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
    if (manifest.get('schema') != 'imap.ops23-control/v1' or len(rows) != len(SOURCES)
            or {row['path'] for row in rows} != set(SOURCES)):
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
            or (str(value.get('revision')), value.get('stateSha256')) != after):
        raise RuntimeError('shared_context_check_failed')
    return value


def perform(args, directory, dispatch):
    if os.uname().nodename.split('.')[0] != 'jcv-code-dev':
        raise RuntimeError('development_host_required')
    source = sources(args.control_manifest, args.expected_control_sha)
    native = source['common.py'] + b'\n' + source['preflight.py']
    wrapper = ('import base64\nexec(compile(base64.b64decode(' +
               repr(base64.b64encode(native).decode()) + '),"<ops23-fixed-inspect>","exec"))\n')
    remote = 'sudo -n /usr/bin/python3 -I -B -c ' + shlex.quote(wrapper)
    argv = ['ssh', '-F', '/dev/null', '-i', '/home/chenkuichen/.ssh/google_compute_engine',
            '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'HostKeyAlias=compute.6713727124463636319',
            '-o', 'UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts',
            '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=15',
            '-o', 'ClearAllForwardings=yes', 'chenkuichen@34.80.207.76', remote]
    if args.dry_run:
        result = {'status': 'PREPARED_NOT_DISPATCHED', 'action': args.action,
                  'sourceSha256': sha(native), 'controlManifestSha256': args.expected_control_sha,
                  'sshDispatched': False, 'mutationStarted': False,
                  'target': {'instance': 'jcv-dev', 'project': 'jcv-dev-joyce-20260605',
                             'id': '6713727124463636319'}}
        print(json.dumps(result))
        write(directory / 'transport.json', (json.dumps(result, indent=2) + '\n').encode())
        return 0
    context = shared_check(directory)
    dispatch['sent'] = True
    try:
        result = subprocess.run(argv, input=b'', capture_output=True, timeout=180)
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
               'sharedContext': context, 'controlManifestSha256': args.expected_control_sha,
               'sourceSha256': sha(native), 'stdoutSha256': sha(result.stdout),
               'stderrSha256': sha(result.stderr), 'sshDispatched': True,
               'nativeStatus': value.get('status') if known else None,
               'mutationStarted': value.get('mutationStarted') if known else None}
    write(directory / 'transport.json', (json.dumps(receipt, indent=2) + '\n').encode())
    print(json.dumps(receipt, ensure_ascii=False))
    return result.returncode if known else 2


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['inspect'])
    parser.add_argument('--control-manifest', type=Path, required=True)
    parser.add_argument('--expected-control-sha', required=True)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    directory = HERE.parent / '.tmp/ops23-operation-receipts' / (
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
