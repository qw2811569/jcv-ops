#!/usr/bin/env python3
"""Fixed OPS-17 stage/activate/verify/rollback transport; Assistant executes."""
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

UNITS = ['jcv-imap-reader.service', 'jcv-imap-monitor.service', 'jcv-imap-monitor.timer',
         'jcv-imap-monitor-heartbeat.service', 'jcv-imap-monitor-heartbeat.timer']
CANDIDATE = Path('/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/final-3b0a86d/monitor/program.tar')
TAR_SHA = 'f22e38ab7308a11ada603a58f006d8028a2d61992fb11af23e4ee782318e994f'


def pinned(root, expected):
    raw = (root.parent / '.tmp/ops17-deploy-control-manifest.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError('control_manifest_drift')
    rows = json.loads(raw)['files']
    names = ['outer-deploy.py', 'control.py', 'package.py', 'inspect.py'] + ['assets/' + name for name in UNITS]
    if len(rows) != len(names) or {r['path'] for r in rows} != {'imap-monitor/' + name for name in names}:
        raise ValueError('control_file_set')
    verified = {}
    for row in rows:
        path = root.parent / row['path']
        data = path.read_bytes()
        if path.is_symlink() or not path.resolve().is_relative_to(root) or hashlib.sha256(data).hexdigest() != row['sha256']:
            raise ValueError('reviewed_source_drift')
        verified[row['path']] = data
    return {name: verified['imap-monitor/' + name] for name in names}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['stage', 'activate', 'verify', 'rollback'])
    parser.add_argument('--restore-point', required=True)
    parser.add_argument('--expected-control-sha', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'/opt/jcv-imap-monitor/backups/ops17-[A-Za-z0-9_-]+', args.restore_point):
        raise ValueError('restore_point_path')
    root = Path(__file__).resolve().parent
    files = pinned(root, args.expected_control_sha)
    encoded = lambda raw: repr(base64.b64encode(raw).decode())
    wrapper = 'import base64,sys\n'
    for name, source in [('INSPECT', 'inspect.py'), ('PACKAGE', 'package.py')]:
        wrapper += name + "={'__name__':'ops17_injected'}\n"
        wrapper += 'exec(compile(base64.b64decode(' + encoded(files[source]) + '),"<ops17-' + source + '","exec"),' + name + ')\n'
    assets = {name: files['assets/' + name].decode() for name in UNITS}
    wrapper += 'import json\nASSETS=json.loads(base64.b64decode(' + encoded(json.dumps(assets).encode()) + '))\n'
    wrapper += 'sys.argv=' + repr(['ops17-control.py', args.action, '--restore-point', args.restore_point]) + '\n'
    wrapper += 'exec(compile(base64.b64decode(' + encoded(files['control.py']) + '),"<ops17-reviewed-control>","exec"))\n'
    remote = 'sudo -n /usr/bin/python3 -I -B -c ' + shlex.quote(wrapper)
    if len(remote.encode()) > 120000:
        raise ValueError('remote_command_too_large')
    payload = CANDIDATE.read_bytes() if args.action == 'stage' else b''
    if args.action == 'stage' and hashlib.sha256(payload).hexdigest() != TAR_SHA:
        raise ValueError('candidate_archive_drift')
    argv = ['ssh', '-F', '/dev/null', '-i', '/home/chenkuichen/.ssh/google_compute_engine',
            '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'HostKeyAlias=compute.6713727124463636319',
            '-o', 'UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts',
            '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=15',
            '-o', 'ClearAllForwardings=yes', 'chenkuichen@34.80.207.76', remote]
    directory = root.parent / '.tmp/ops17-operation-receipts' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True, mode=0o700)
    try:
        result = subprocess.run(argv, input=payload, capture_output=True, timeout=720)
    except subprocess.TimeoutExpired as error:
        result = SimpleNamespace(returncode=124, stdout=error.stdout or b'', stderr=error.stderr or b'')
    receipt = {'action': args.action, 'restorePoint': args.restore_point, 'sshExitCode': result.returncode,
               'controlManifestSha256': args.expected_control_sha, 'directory': str(directory),
               'sourceSha256': hashlib.sha256(files['control.py']).hexdigest(),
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
