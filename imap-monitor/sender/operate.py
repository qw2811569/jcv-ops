#!/usr/bin/env python3
"""Seal locally or dispatch one fixed OPS-38 control action (Assistant only)."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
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
JC106_TAR = 'a9eb8d72f4e86b0e736f71a8eff06c431d543d7d4561d5a64917cd17ad36e7ae'
JC106_MANIFEST = '4c7b1fbd058536809be1adbd21751fb115f150d6c5b2eda0328db5a4262cb8e5'
JC106_MONITOR = 'f16f90420c5cd45a1c86206fa7375d849623878530b9688c2a706fdba6d040a0'
FILES = ('control.py', 'inspect.py', 'package.py', 'stop-history.py',
         'sender/operate.py', 'sender/native.py', 'sender/offline-check.py', 'sender/offline.test.mjs',
         'sender/test_control.py', 'sender/live-policy.mjs',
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
    wrapper += f"PACKAGE.update(TAR_SHA={JC106_TAR!r}, MANIFEST_SHA={JC106_MANIFEST!r})\n"
    for var, contents in [
        ('ASSETS', {unit: files[f'assets/{unit}'].decode() for unit in UNITS}),
        ('CANDIDATE', {unit: files[f'sender/{unit}.conf'].decode() for unit in MONITORS}),
    ]:
        wrapper += f'{var}=json.loads(base64.b64decode({quoted(json.dumps(contents).encode())}))\n'
    wrapper += f"POLICY=base64.b64decode({quoted(files['sender/live-policy.mjs'])})\n"
    wrapper += f"MONITOR_SHA={JC106_MONITOR!r}\n"
    wrapper += f'SEAL={expected!r}\n'
    wrapper += "controller={'__name__':'ops38_control','INSPECT':INSPECT,'PACKAGE':PACKAGE," \
               "'ASSETS':ASSETS,'CANDIDATE':{u:v.encode() for u,v in CANDIDATE.items()}," \
               "'POLICY':POLICY,'MONITOR_SHA':MONITOR_SHA,'SEAL':SEAL}\n"
    wrapper += inject(files['control.py'] + b'\n' + files['sender/native.py'], '<ops38-control>', 'controller')
    wrapper += f"controller['sender_main']({action!r})\n"
    return wrapper


def require_executor(host):
    # OS guard only. The actual deployment gate is the approved SSH identity
    # and pinned host key, not a mutable local hostname.
    if host.nodename.split('.')[0].lower().startswith('jcv-dev'):
        raise SystemExit('production_host_forbidden')
    if host.sysname != 'Darwin':
        raise SystemExit('mac_executor_required')


def ssh_command():
    ssh_dir = Path.home() / '.ssh'
    key = ssh_dir / 'google_compute_engine'
    known_hosts = ssh_dir / 'google_compute_known_hosts'
    for label, path in [('ssh_key_missing', key), ('ssh_known_hosts_missing', known_hosts)]:
        if not path.is_file():
            raise SystemExit(f'{label}: {path}')
    return ['ssh', '-F', '/dev/null', '-i', str(key),
            '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'HostKeyAlias=compute.6713727124463636319',
            '-o', f'UserKnownHostsFile={known_hosts}',
            '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=15',
            '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=4',
            '-o', 'ClearAllForwardings=yes', 'chenkuichen@34.80.207.76',
            'sudo -n /usr/bin/python3 -I -B -']


def dispatch(wrapper, action, expected):
    require_executor(os.uname())
    argv = ssh_command()
    payload = wrapper.encode()
    receipts = ROOT.parent / '.tmp/ops38-sender-receipts'
    directory = receipts / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True, mode=0o700)
    try:
        result = subprocess.run(argv, input=payload, capture_output=True, timeout=120)
    except subprocess.TimeoutExpired as error:
        result = SimpleNamespace(returncode=124, stdout=error.stdout or b'', stderr=error.stderr or b'')
    receipt = {'action': action, 'sshExitCode': result.returncode, 'directory': str(directory),
               'controlManifestSha256': expected, 'sourceSha256': sha(payload),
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
    parser.add_argument('--deployment-approved-new-events-only', action='store_true',
                        help='compatibility flag: only proven post-cutover incidents can send; no replay option')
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
