#!/usr/bin/env python3
"""Seal locally or dispatch one fixed OPS-38 control action (Assistant only)."""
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
import zlib

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / 'sender/ops38-control.manifest'
ACTIONS = ('inspect', 'backup', 'stage', 'activate', 'verify', 'rollback-check', 'rollback')
UNITS = ('jcv-imap-reader.service', 'jcv-imap-monitor.service', 'jcv-imap-monitor.timer',
         'jcv-imap-monitor-heartbeat.service', 'jcv-imap-monitor-heartbeat.timer')
MONITORS = (UNITS[1], UNITS[3])
FILES = ('control.py', 'inspect.py', 'package.py', 'stop-history.py',
         'sender/operate.py', 'sender/native.py', 'sender/offline-check.py', 'sender/offline.test.mjs',
         *(f'assets/{unit}' for unit in UNITS), *(f'sender/{unit}.conf' for unit in MONITORS))


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def source_bytes():
    result = {}
    for name in sorted(FILES):
        path = ROOT / name
        if path.resolve() != path:
            raise ValueError('source_symlink')
        result[name] = path.read_bytes()
    return result


def manifest_bytes(files):
    return (json.dumps({'schema': 'imap.ops38-sender-control/v1',
                        'files': {name: sha(raw) for name, raw in files.items()}},
                       sort_keys=True, indent=2) + '\n').encode()


def pinned(expected):
    data = MANIFEST.read_bytes()
    files = source_bytes()
    if MANIFEST.is_symlink() or sha(data) != expected or manifest_bytes(files) != data:
        raise ValueError('control_manifest_or_sources_drift')
    return files


def native_wrapper(files, action, expected):
    def quoted(raw):
        return repr(base64.b64encode(raw).decode())

    def inject(raw, name, dictionary):
        compressed = quoted(zlib.compress(raw))
        return f'exec(compile(zlib.decompress(base64.b64decode({compressed})), {name!r}, "exec"), {dictionary})\n'

    wrapper = "import base64,json,zlib\nINSPECT={'__name__':'ops38_inspect'}\nPACKAGE={'__name__':'ops38_package'}\n"
    wrapper += inject(files['inspect.py'] + b'\n' + files['stop-history.py'], '<ops38-inspect>', 'INSPECT')
    wrapper += inject(files['package.py'], '<ops38-package>', 'PACKAGE')
    for var, contents in [
        ('ASSETS', {unit: files[f'assets/{unit}'].decode() for unit in UNITS}),
        ('CANDIDATE', {unit: files[f'sender/{unit}.conf'].decode() for unit in MONITORS}),
    ]:
        wrapper += f'{var}=json.loads(base64.b64decode({quoted(json.dumps(contents).encode())}))\n'
    wrapper += f'SEAL={expected!r}\n'
    wrapper += "controller={'__name__':'ops38_control','INSPECT':INSPECT,'PACKAGE':PACKAGE," \
               "'ASSETS':ASSETS,'CANDIDATE':{u:v.encode() for u,v in CANDIDATE.items()},'SEAL':SEAL}\n"
    wrapper += inject(files['control.py'] + b'\n' + files['sender/native.py'], '<ops38-control>', 'controller')
    wrapper += f"controller['sender_main']({action!r})\n"
    return wrapper


def dispatch(wrapper, action, expected):
    if os.uname().nodename.split('.')[0] != 'jcv-code-dev':
        raise ValueError('development_host_required')
    remote = 'sudo -n /usr/bin/python3 -I -B -c ' + shlex.quote(wrapper)
    if len(remote.encode()) > 120000:
        raise ValueError('remote_command_too_large')
    argv = ['ssh', '-F', '/dev/null', '-i', '/home/chenkuichen/.ssh/google_compute_engine',
            '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'HostKeyAlias=compute.6713727124463636319',
            '-o', 'UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts',
            '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=15',
            '-o', 'ClearAllForwardings=yes', 'chenkuichen@34.80.207.76', remote]
    receipts = ROOT.parent / '.tmp/ops38-sender-receipts'
    directory = receipts / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True, mode=0o700)
    try:
        result = subprocess.run(argv, input=b'', capture_output=True, timeout=120)
    except subprocess.TimeoutExpired as error:
        result = SimpleNamespace(returncode=124, stdout=error.stdout or b'', stderr=error.stderr or b'')
    receipt = {'action': action, 'sshExitCode': result.returncode, 'directory': str(directory),
               'controlManifestSha256': expected, 'sourceSha256': sha(wrapper.encode()),
               'stdoutSha256': sha(result.stdout), 'stderrSha256': sha(result.stderr)}
    for name, data in [('stdout.txt', result.stdout), ('stderr.txt', result.stderr),
                       ('transport.json', (json.dumps(receipt, indent=2) + '\n').encode())]:
        fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as file:
            file.write(data)
    print(json.dumps(receipt, ensure_ascii=False))
    if result.stdout:
        print(result.stdout.decode().rstrip())
    raise SystemExit(result.returncode)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('seal', *ACTIONS))
    parser.add_argument('--expected-control-sha')
    parser.add_argument('--deployment-approved-new-events-only', action='store_true')
    parser.add_argument('--offline-validate', action='store_true')
    args = parser.parse_args()
    if args.action == 'seal':
        if args.expected_control_sha or args.deployment_approved_new_events_only or args.offline_validate:
            parser.error('seal takes no flags')
        data = manifest_bytes(source_bytes())
        print(data.decode(), end='')
        return
    if not args.expected_control_sha:
        parser.error('reviewed control manifest SHA is required')
    if not args.offline_validate and not args.deployment_approved_new_events_only:
        parser.error('Assistant must have deployment approval for new events only')
    files = pinned(args.expected_control_sha)
    wrapper = native_wrapper(files, args.action, args.expected_control_sha)
    if args.offline_validate:
        compile(wrapper, '<ops38-wrapper>', 'exec')
        # Compile the decoded sources too, without running even a native preflight.
        compile(files['control.py'] + b'\n' + files['sender/native.py'], '<ops38-control>', 'exec')
        compile(files['inspect.py'] + b'\n' + files['stop-history.py'], '<ops38-inspect>', 'exec')
        print(json.dumps({'status': 'SENDER_CONTROL_VALIDATED_OFFLINE', 'action': args.action,
                          'controlManifestSha256': args.expected_control_sha, 'sourceSha256': sha(wrapper.encode()),
                          'sshDispatched': False}))
        return
    dispatch(wrapper, args.action, args.expected_control_sha)


if __name__ == '__main__':
    main()
