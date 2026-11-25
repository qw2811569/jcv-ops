#!/usr/bin/env python3
"""OPS-41 固定 SSH 入口：只連正式機、只跑受審 bytes，收據落開發機 .tmp/ops-p4-move/receipts/。

用法：outer-operate.py {backup|jc106} ACTION --expected-control-sha SHA [--target courses|dedicated]
     outer-operate.py control-sha        # 只印目前封包指紋，不連線
"""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import uuid

REPO = Path(__file__).resolve().parent.parent
UNITS = ['p4-imap-daily-backup-collect.service', 'p4-imap-daily-backup.service', 'p4-imap-daily-backup.timer']
MONITOR = ['jcv-imap-reader.service', 'jcv-imap-monitor.service', 'jcv-imap-monitor.timer',
           'jcv-imap-monitor-heartbeat.service', 'jcv-imap-monitor-heartbeat.timer']
BACKUP_FILES = ['imap-backup/imap-backup.py', 'imap-backup/known_hosts.github'] + ['imap-backup/units/' + n for n in UNITS]
JC106_FILES = ['imap-monitor/inspect.py', 'imap-monitor/package.py'] + ['imap-monitor/assets/' + n for n in MONITOR]
PINNED = sorted(['imap-backup/outer-operate.py', 'imap-backup/control.py', 'imap-backup/check-remote.py',
                 'imap-backup/sync-history.py', 'imap-monitor/jc106.py'] + BACKUP_FILES + JC106_FILES)
CANDIDATE = Path('/home/chenkuichen/.local/share/jcv-monitor-candidates-20261122/round-5/program.tar')
TAR_SHA = 'a9eb8d72f4e86b0e736f71a8eff06c431d543d7d4561d5a64917cd17ad36e7ae'
ACTIONS = {'backup': ['inspect', 'install', 'run', 'enable', 'verify', 'rollback'],
           'jc106': ['inspect', 'stage', 'switch', 'verify', 'rollback']}
SSH = ['ssh', '-F', '/dev/null', '-i', '/home/chenkuichen/.ssh/google_compute_engine',
       '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
       '-o', 'HostKeyAlias=compute.6713727124463636319',
       '-o', 'UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts',
       '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=15',
       '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=4',
       '-o', 'ClearAllForwardings=yes', 'chenkuichen@34.80.207.76', 'sudo -n /usr/bin/python3 -I -B -']


def pinned():
    files = {}
    for name in PINNED:
        path = REPO / name
        if path.is_symlink() or not path.resolve().is_relative_to(REPO):
            raise ValueError('control_symlink')
        files[name] = path.read_bytes()
    rows = ''.join(f'{hashlib.sha256(raw).hexdigest()}  {name}\n' for name, raw in sorted(files.items()))
    return files, hashlib.sha256(rows.encode()).hexdigest()


def literal(value):
    return 'base64.b64decode(' + repr(base64.b64encode(value).decode()) + ')'


def program(scope, action, target, point, files):
    """整段程式走 stdin，正式機不落檔；受審 bytes 在本機讀一次、驗一次、送同一份。"""
    lines = ['import base64']
    if scope == 'backup':
        lines.append('FILES={' + ','.join(repr(n.removeprefix('imap-backup/')) + ':' + literal(files[n]) for n in BACKUP_FILES) + '}')
        lines.append(f'ACTION,TARGET={action!r},{target!r}')
        source = files['imap-backup/control.py']
    else:
        for name, path in [('INSPECT', 'imap-monitor/inspect.py'), ('OLD', 'imap-monitor/package.py'), ('NEW', 'imap-monitor/package.py')]:
            lines.append(f"{name}={{'__name__':'ops41_injected'}}")
            lines.append('exec(compile(' + literal(files[path]) + f',"<ops41-{path}>","exec"),{name})')
        lines.append('ASSETS={' + ','.join(repr(n) + ':' + literal(files['imap-monitor/assets/' + n]) for n in MONITOR) + '}')
        archive = b''
        if action == 'stage':
            archive = CANDIDATE.read_bytes()
            if hashlib.sha256(archive).hexdigest() != TAR_SHA:
                raise ValueError('candidate_archive_drift')
        lines.append('ARCHIVE=' + literal(archive))
        lines.append(f'ACTION,POINT={action!r},{point!r}')
        source = files['imap-monitor/jc106.py']
    lines.append('exec(compile(' + literal(source) + ',"<ops41-reviewed-control>","exec"))')
    return ('\n'.join(lines) + '\n').encode()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scope', choices=['backup', 'jc106', 'control-sha'])
    parser.add_argument('action', nargs='?')
    parser.add_argument('--expected-control-sha')
    parser.add_argument('--target', choices=['courses', 'dedicated'])
    parser.add_argument('--point', default='jc106-v1')
    args = parser.parse_args(argv)
    files, actual = pinned()
    if args.scope == 'control-sha':
        print(actual)
        return 0
    if args.action not in ACTIONS[args.scope]:
        parser.error('action must be one of ' + ' '.join(ACTIONS[args.scope]))
    if args.scope == 'backup' and not args.target:
        parser.error('backup needs --target')
    if args.expected_control_sha != actual:
        raise SystemExit('control_sha_drift: actual ' + actual)
    if os.uname().nodename.split('.')[0] != 'jcv-code-dev':
        raise SystemExit('development_host_required')
    payload = program(args.scope, args.action, args.target, args.point, files)
    directory = REPO / '.tmp/ops-p4-move/receipts' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + args.scope
                                                      + '-' + args.action + '-' + uuid.uuid4().hex[:6])
    directory.mkdir(parents=True, mode=0o700)
    try:
        result = subprocess.run(SSH, input=payload, capture_output=True, timeout=1200)
    except subprocess.TimeoutExpired as error:
        result = SimpleNamespace(returncode=124, stdout=error.stdout or b'', stderr=error.stderr or b'')
    receipt = {'scope': args.scope, 'action': args.action, 'target': args.target, 'sshExitCode': result.returncode,
               'controlSha256': actual, 'payloadSha256': hashlib.sha256(payload).hexdigest(),
               'stdoutSha256': hashlib.sha256(result.stdout).hexdigest(), 'stderrSha256': hashlib.sha256(result.stderr).hexdigest()}
    for name, data in [('stdout.txt', result.stdout), ('stderr.txt', result.stderr),
                       ('transport.txt', (json.dumps(receipt, indent=2) + '\n').encode())]:
        fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
    print(result.stdout.decode(errors='replace'), end='')
    if result.stderr:
        print(result.stderr.decode(errors='replace')[-600:], file=sys.stderr)
    print('receipt: ' + str(directory))
    return result.returncode


if __name__ == '__main__':
    raise SystemExit(main())
