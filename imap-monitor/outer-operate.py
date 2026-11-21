#!/usr/bin/env python3
"""Assistant-only fixed SSH transport. A reviewed manifest pins every source byte."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
from types import SimpleNamespace
import uuid


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['inspect'])
    parser.add_argument('--expected-control-sha', required=True)
    parser.add_argument('--stop-history', action='store_true')
    args = parser.parse_args()
    task = Path(__file__).resolve().parent.parent
    root = task / 'imap-monitor'
    name = 'ops38-inspect-manifest.json' if args.stop_history else 'ops17-control-manifest.json'
    raw = (task / '.tmp' / name).read_bytes()
    if hashlib.sha256(raw).hexdigest() != args.expected_control_sha:
        raise ValueError('control_manifest_drift')
    rows = json.loads(raw)['files']
    expected = {'imap-monitor/inspect.py', 'imap-monitor/outer-operate.py'}
    if args.stop_history:
        expected.add('imap-monitor/stop-history.py')
    if len(rows) != len(expected) or {r['path'] for r in rows} != expected:
        raise ValueError('control_file_set')
    verified = {}
    for row in rows:
        path = task / row['path']
        data = path.read_bytes()
        if path.is_symlink() or not path.resolve().is_relative_to(root) or hashlib.sha256(data).hexdigest() != row['sha256']:
            raise ValueError('reviewed_source_drift')
        verified[row['path']] = data
    source = verified['imap-monitor/inspect.py']
    if args.stop_history:
        # Import the existing inspector without triggering its default CLI.
        source = (b"__name__ = 'ops38_inspector'\n" + source + b'\n' +
                  verified['imap-monitor/stop-history.py'] + b'\nhistory_main()\n')
    wrapper = ('import base64\nexec(compile(base64.b64decode(' +
               repr(base64.b64encode(source).decode()) + '),"<ops17-fixed-inspect>","exec"))\n')
    remote = 'sudo -n /usr/bin/python3 -I -B -c ' + shlex.quote(wrapper)
    argv = ['ssh', '-F', '/dev/null', '-i', '/home/chenkuichen/.ssh/google_compute_engine',
            '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'HostKeyAlias=compute.6713727124463636319',
            '-o', 'UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts',
            '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=15',
            '-o', 'ClearAllForwardings=yes', 'chenkuichen@34.80.207.76', remote]
    receipts = 'ops38-operation-receipts' if args.stop_history else 'ops17-operation-receipts'
    directory = task / '.tmp' / receipts / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True, mode=0o700)
    try:
        result = subprocess.run(argv, input=b'', capture_output=True, timeout=300)
    except subprocess.TimeoutExpired as error:
        result = SimpleNamespace(returncode=124, stdout=error.stdout or b'', stderr=error.stderr or b'')
    receipt = {'action': args.action, 'sshExitCode': result.returncode,
               'controlManifestSha256': args.expected_control_sha, 'directory': str(directory),
               'sourceSha256': hashlib.sha256(source).hexdigest(),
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
