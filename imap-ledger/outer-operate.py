#!/usr/bin/env python3
"""Owner-only O1 client. Explicit action; never runs automatically in the worker."""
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
import uuid
from types import SimpleNamespace


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['stage', 'activate', 'daily', 'rollback'])
    parser.add_argument('--restore-point', required=True)
    parser.add_argument('--expected-control-sha', required=True)
    args = parser.parse_args()
    task = Path(__file__).resolve().parent.parent
    root = task / 'imap-ledger'
    manifest_raw = (task / '.tmp/ops11-control-manifest.json').read_bytes()
    if hashlib.sha256(manifest_raw).hexdigest() != args.expected_control_sha:
        raise ValueError('control manifest drift')
    for row in json.loads(manifest_raw)['files']:
        path = task / row['path']
        if path.is_symlink() or not path.resolve().is_relative_to(root) or hashlib.sha256(path.read_bytes()).hexdigest() != row['sha256']:
            raise ValueError('reviewed control source drift')
    if not re.fullmatch(r'/opt/jcv-imap/backups/ops11-[A-Za-z0-9+_-]+', args.restore_point):
        raise ValueError('restore point path')
    assets = {path.name: path.read_text() for path in (root / 'assets').iterdir() if path.is_file()}
    assets['export-events.py'] = (root / 'export-events.py').read_text()
    source = (root / ('stage-program.py' if args.action == 'stage' else 'control.py')).read_bytes()
    remote_argv = ['ops11.py'] + ([] if args.action == 'stage' else [args.action]) + ['--restore-point', args.restore_point]
    b64 = lambda data: base64.b64encode(data).decode()
    wrapper = ('import base64,json,sys\n'
               'ASSETS=json.loads(base64.b64decode(' + repr(b64(json.dumps(assets).encode())) + '))\n'
               'sys.argv=' + repr(remote_argv) + '\n'
               'exec(compile(base64.b64decode(' + repr(b64(source)) + '),"<ops11-reviewed-control>","exec"))\n')
    remote = 'sudo -n /usr/bin/python3 -I -B -c ' + shlex.quote(wrapper)
    if len(remote.encode()) > 120000:
        raise ValueError('remote command too large')
    payload = b''
    if args.action == 'stage':
        payload = (task / '.tmp/ops11-release-4330349/program.tar').read_bytes()
        if hashlib.sha256(payload).hexdigest() != '51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0':
            raise ValueError('candidate archive drift')
    argv = ['ssh', '-F', '/dev/null', '-i', '/home/chenkuichen/.ssh/google_compute_engine',
            '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'HostKeyAlias=compute.6713727124463636319',
            '-o', 'UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts',
            '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=15',
            '-o', 'ClearAllForwardings=yes', 'chenkuichen@34.80.207.76', remote]
    directory = task / '.tmp/ops11-operation-receipts' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True, mode=0o700)
    try:
        result = subprocess.run(argv, input=payload, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired as error:
        result = SimpleNamespace(returncode=124, stdout=error.stdout or b'', stderr=error.stderr or b'')
    receipt = {'action': args.action, 'restorePoint': args.restore_point, 'sshExitCode': result.returncode,
               'controlManifestSha256': args.expected_control_sha,
               'sourceSha256': hashlib.sha256(source).hexdigest(), 'directory': str(directory),
               'stdoutSha256': hashlib.sha256(result.stdout).hexdigest(),
               'stderrSha256': hashlib.sha256(result.stderr).hexdigest()}
    for name, data in [('stdout.txt', result.stdout), ('stderr.txt', result.stderr),
                       ('transport.json', (json.dumps(receipt, indent=2) + '\n').encode())]:
        fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    if result.stdout:
        print(result.stdout.decode())
    raise SystemExit(result.returncode)


if __name__ == '__main__':
    main()
