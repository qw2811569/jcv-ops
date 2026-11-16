#!/usr/bin/env python3
"""Fixed, non-secret production readback. Does not contact either broker socket."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import urllib.request

MONITOR_UNITS = ['jcv-imap-reader.service', 'jcv-imap-monitor.service',
                 'jcv-imap-monitor.timer', 'jcv-imap-monitor-heartbeat.service',
                 'jcv-imap-monitor-heartbeat.timer']
PRODUCER_UNITS = ['jcv-imap.service', 'jcv-imap.timer', 'jcv-imap-watchdog.service',
                  'jcv-imap-watchdog.timer', 'jcv-imap-ledger.service',
                  'jcv-imap-ledger.timer', 'jcv-imap-ledger-export.service',
                  'jcv-imap-ledger-export.timer']
PROPS = ['LoadState', 'ActiveState', 'SubState', 'UnitFileState', 'MainPID', 'ControlPID',
         'User', 'Group', 'SupplementaryGroups', 'WorkingDirectory', 'Result',
         'ExecMainCode', 'ExecMainStatus', 'ExecMainStartTimestamp', 'ExecMainExitTimestamp',
         'NextElapseUSecRealtime', 'NextElapseUSecMonotonic', 'LastTriggerUSec',
         'TimersCalendar', 'Triggers', 'FragmentPath', 'DropInPaths', 'PrivateNetwork',
         'ProtectSystem', 'ProtectHome', 'NoNewPrivileges', 'UMask', 'ReadOnlyPaths',
         'ReadWritePaths', 'InaccessiblePaths', 'RestrictAddressFamilies', 'IPAddressDeny',
         'CapabilityBoundingSet', 'TimeoutStartUSec', 'SuccessExitStatus',
         'TemporaryFileSystem', 'BindReadOnlyPaths', 'ExecStartPre']


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def command(argv):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=45)
    except OSError:
        return 127, ''
    except subprocess.TimeoutExpired:
        return 124, ''
    return result.returncode, result.stdout


def identity():
    if os.geteuid() != 0:
        raise RuntimeError('root_required')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    facts = {}
    for suffix, expected in [('instance/name', 'jcv-dev'),
                             ('project/project-id', 'jcv-dev-joyce-20260605'),
                             ('instance/id', '6713727124463636319')]:
        request = urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/' + suffix,
                                         headers={'Metadata-Flavor': 'Google'})
        value = opener.open(request, timeout=5).read().decode()
        if value != expected:
            raise RuntimeError('wrong_host')
        facts[suffix] = value
    return facts


def metadata(path, hash_regular=True):
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {'exists': False}
    result = {'exists': True, 'uid': info.st_uid, 'gid': info.st_gid,
              'mode': oct(stat.S_IMODE(info.st_mode)), 'inode': info.st_ino,
              'type': ('symlink' if stat.S_ISLNK(info.st_mode) else 'socket' if stat.S_ISSOCK(info.st_mode)
                       else 'directory' if stat.S_ISDIR(info.st_mode) else 'file')}
    if stat.S_ISLNK(info.st_mode):
        result['target'] = os.readlink(path)
    elif stat.S_ISREG(info.st_mode) and hash_regular:
        result['sha256'] = sha(path.read_bytes())
    return result


def units(names, prefix=None):
    prefix = prefix or ['systemctl']
    result = {}
    for name in sorted(set(names)):
        _, output = command(prefix + ['show', name, '--no-pager'] + ['--property=' + p for p in PROPS + ['ExecStart']])
        values = dict(line.split('=', 1) for line in output.splitlines() if '=' in line)
        entry = values.pop('ExecStart', '')
        pre = values.pop('ExecStartPre', '')
        values['ExecStartSha256'] = sha(entry.encode())
        values['ExecStartPreSha256'] = sha(pre.encode())
        values['senderPathPreflight'] = '/usr/bin/test ! -e /run/jcv-imap-alert' in pre
        values['namespacePreflight'] = 'sender-isolated' in pre
        values['liveFlagsPresent'] = any(flag in entry for flag in ['--enable-live-socket', '--deployment-approved'])
        # Only known package entrypoints can be displayed; arbitrary existing argv may contain secrets.
        values['packageEntry'] = next((p for p in ['run-monitor-isolated.mjs', 'run-monitor-heartbeat.mjs',
                                                  'monitor-reader.mjs'] if p in entry), None)
        values['unitFiles'] = {p: metadata(p) for p in [values.get('FragmentPath', '')] +
                              values.get('DropInPaths', '').split() if p}
        result[name] = values
    return result


def discover(prefix=None):
    prefix = prefix or ['systemctl']
    names = set()
    results = {}
    for verb in ['list-unit-files', 'list-units']:
        code, output = command(prefix + [verb, '--all', '--no-pager', '--no-legend'])
        results[verb] = code
        for line in output.splitlines():
            fields = line.split()
            if fields and fields[0] == '●':
                fields = fields[1:]
            if fields and re.fullmatch(r'[A-Za-z0-9_.@:-]+\.(?:service|timer|socket)', fields[0]):
                name = fields[0]
                if re.search(r'imap|alert|sender', name, re.I):
                    names.add(name)
    return names, results


def user_inventory():
    """Find installed units even if the known user's manager is not running."""
    result = {}
    roots = ['/etc/systemd/user', '/usr/lib/systemd/user', '/usr/local/lib/systemd/user',
             '/home/chenkuichen/.config/systemd/user', '/home/chenkuichen/.local/share/systemd/user']
    for name in roots:
        root = Path(name)
        if not root.exists():
            continue
        for path in root.iterdir():
            candidates = [path]
            if path.is_dir() and not path.is_symlink() and path.name.endswith(('.wants', '.requires')):
                candidates.extend(path.iterdir())
            for item in candidates:
                if not re.search(r'imap|alert|sender', item.name, re.I):
                    continue
                result[str(item)] = metadata(item)
                if item.is_dir() and not item.is_symlink() and item.name.endswith('.d'):
                    result.update({str(child): metadata(child) for child in item.iterdir()})
    return result


def inspect():
    host = identity()
    names, discovery = discover()
    system = units(names | set(MONITOR_UNITS + PRODUCER_UNITS))
    runtime = {}
    for root in ['/run/jcv-imap-alert', '/run/jcv-imap-reader']:
        runtime[root] = metadata(root, hash_regular=False)
        if runtime[root].get('type') == 'directory':
            for child in sorted(Path(root).iterdir()):
                runtime[str(child)] = metadata(child, hash_regular=False)
    paths = ['/opt/jcv-imap-monitor', '/opt/jcv-imap-monitor/current',
             '/var/lib/jcv-imap-monitor', '/var/lib/jcv-imap-monitor-heartbeat',
             '/opt/jcv-imap/current', '/opt/jcv-imap/bin/run-production.sh',
             '/srv/jcv-imap/site/current', '/srv/jcv-imap/site/status.json',
             '/var/lib/jcv-imap', '/srv/jcv-imap/site', '/var/lib/jcv-imap/state/run.lock']
    facts = {p: metadata(p) for p in paths}
    # Hash ACLs without returning any payload or credential file bytes.
    acl_code, acl = command(['getfacl', '-cp', '/var/lib/jcv-imap', '/srv/jcv-imap/site'])
    account = __import__('pwd').getpwnam('chenkuichen')
    user_socket = Path('/run/user') / str(account.pw_uid) / 'bus'
    user = {'managerPresent': user_socket.exists(), 'installedUnits': user_inventory(), 'inventoryComplete': True}
    if user_socket.exists():
        prefix = ['sudo', '-n', '-u', 'chenkuichen', 'env', 'XDG_RUNTIME_DIR=' + str(user_socket.parent), 'systemctl', '--user']
        user_names, user['discovery'] = discover(prefix)
        user['units'] = units(user_names, prefix)
    return {'status': 'READ_ONLY', 'at': datetime.now(timezone.utc).isoformat(), 'identity': host,
            'discovery': discovery, 'units': system, 'user': user, 'runtime': runtime,
            'paths': facts, 'producerAcl': {'exitCode': acl_code, 'sha256': sha(acl.encode())},
            'node': command(['/usr/bin/node', '--version']),
            'note': 'No socket request, service change, producer lock or payload read'}


if __name__ == '__main__':
    print(json.dumps(inspect(), ensure_ascii=False, indent=2))
