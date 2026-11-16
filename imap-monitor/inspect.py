#!/usr/bin/env python3
"""Fixed, non-secret production readback. Does not contact either broker socket."""
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
import urllib.request

MONITOR_NODE = '/opt/jcv-imap/runtime/bin/node'
DEADLINE = None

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


def set_deadline(deadline):
    global DEADLINE
    DEADLINE = deadline


def deadline_failure():
    error = globals().get('WindowWait')
    if error is not None:
        raise error('operation_deadline')
    raise RuntimeError('operation_deadline')


def check_deadline():
    if DEADLINE is not None and time.monotonic() >= DEADLINE:
        deadline_failure()


def command(argv):
    remaining = None if DEADLINE is None else DEADLINE - time.monotonic()
    if remaining is not None and remaining <= 0:
        deadline_failure()
    limited_by_deadline = remaining is not None and remaining <= 45
    timeout = 45 if remaining is None else min(45, remaining)
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except OSError:
        return [127, '']
    except subprocess.TimeoutExpired:
        if limited_by_deadline:
            deadline_failure()
        return [124, '']
    return [result.returncode, result.stdout]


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
        remaining = None if DEADLINE is None else DEADLINE - time.monotonic()
        if remaining is not None and remaining <= 0:
            deadline_failure()
        timeout = 5 if remaining is None else min(5, remaining)
        try:
            value = opener.open(request, timeout=timeout).read().decode()
        except TimeoutError:
            if remaining is not None and remaining <= 5:
                deadline_failure()
            raise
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
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            while True:
                check_deadline()
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
        result['sha256'] = digest.hexdigest()
    return result


def runtime_info():
    """Inspect only the existing IMAP runtime, never install or switch it."""
    executable = Path(MONITOR_NODE)
    result = {'entry': MONITOR_NODE, 'trusted': False}
    try:
        resolved = executable.resolve(strict=True)
        runtime_root = Path('/opt/jcv-imap/runtime').resolve(strict=True)
        if not resolved.is_relative_to(runtime_root):
            raise RuntimeError('runtime_target_outside_root')
        entries = set(executable.parents) | set(resolved.parents) | {executable, resolved}
        components = {}
        for path in sorted(entries):
            info = path.lstat()
            if info.st_uid != 0 or (not stat.S_ISLNK(info.st_mode) and info.st_mode & 0o022):
                raise RuntimeError('runtime_owner_or_mode')
            if stat.S_ISDIR(info.st_mode) and not info.st_mode & 0o001:
                raise RuntimeError('runtime_directory_not_traversable')
            components[str(path)] = metadata(path, hash_regular=False)
        info = resolved.lstat()
        if not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o001:
            raise RuntimeError('runtime_not_executable')
        result.update({'resolved': str(resolved), 'components': components,
                       'binary': metadata(resolved), 'version': command([MONITOR_NODE, '--version']),
                       'trusted': True})
    except (OSError, RuntimeError) as error:
        result['reason'] = str(error) if isinstance(error, RuntimeError) else type(error).__name__
    return result


def producer_acl():
    """Read the kernel's exact ACL bytes; getfacl is optional presentation only."""
    rows = {}
    try:
        for name in ['/var/lib/jcv-imap', '/srv/jcv-imap/site']:
            path = Path(name)
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode):
                raise RuntimeError('producer_acl_root_type')
            row = {'uid': info.st_uid, 'gid': info.st_gid, 'mode': oct(stat.S_IMODE(info.st_mode)), 'xattrs': {}}
            for attribute in ['system.posix_acl_access', 'system.posix_acl_default']:
                try:
                    raw = os.getxattr(path, attribute, follow_symlinks=False)
                    row['xattrs'][attribute] = {'present': True, 'bytes': len(raw), 'sha256': sha(raw)}
                except OSError as error:
                    if error.errno != errno.ENODATA:
                        raise
                    row['xattrs'][attribute] = {'present': False}
            rows[name] = row
        return {'exitCode': 0, 'method': 'linux-posix-acl-xattr/v1', 'paths': rows}
    except (OSError, RuntimeError) as error:
        return {'exitCode': 1, 'method': 'linux-posix-acl-xattr/v1', 'paths': rows,
                'reason': str(error) if isinstance(error, RuntimeError) else type(error).__name__}


def exec_fingerprint(entry):
    # PID1 appends invocation results to ExecStart/ExecStartPre; these are not config.
    stable = re.sub(r'(?<=; )(start_time|stop_time)=\[[^]]*\]', r'\1=[]', entry)
    stable = re.sub(r'(?<=; )(pid|code|status)=[^;}\s]+', r'\1=runtime', stable)
    return sha(stable.encode())


def unit_file_metadata(path, allow_directory=False):
    """Keep linked configuration bytes in the same protected fingerprint."""
    check_deadline()
    path = Path(path)
    facts = metadata(path)
    target = facts
    resolved = path
    if facts.get('type') == 'symlink':
        resolved = path.resolve(strict=True)
        target = metadata(resolved)
        facts.update({'resolvedPath': str(resolved), 'resolvedMetadata': target})
    if target.get('exists') and target.get('type') == 'file' and target.get('sha256'):
        return facts
    if allow_directory and target.get('exists') and target.get('type') == 'directory':
        return facts
    # systemd supports masking a unit or drop-in by linking it to /dev/null.
    if facts.get('type') == 'symlink' and str(resolved) == '/dev/null' and stat.S_ISCHR(resolved.stat().st_mode):
        target['masked'] = True
        return facts
    raise RuntimeError('unit_configuration_unreadable:' + str(path))


def units(names, prefix=None):
    prefix = prefix or ['systemctl']
    result = {}
    for name in sorted(set(names)):
        # A template without an instance has no runtime state for systemctl show
        # to report. Preserve its installed files and drop-ins without probing
        # an impossible abstract instance; concrete instances remain inspected
        # through the normal path below.
        if re.search(r'@\.(?:service|timer|socket)$', name):
            roots = (['/etc/systemd/user', '/usr/lib/systemd/user', '/usr/local/lib/systemd/user',
                      '/home/chenkuichen/.config/systemd/user', '/home/chenkuichen/.local/share/systemd/user']
                     if '--user' in prefix else
                     ['/etc/systemd/system', '/run/systemd/system', '/usr/local/lib/systemd/system',
                      '/usr/lib/systemd/system', '/lib/systemd/system'])
            files = {}
            for root in roots:
                check_deadline()
                unit_path = Path(root) / name
                if unit_path.exists() or unit_path.is_symlink():
                    files[str(unit_path)] = unit_file_metadata(unit_path)
                dropins = Path(root) / (name + '.d')
                if dropins.exists() or dropins.is_symlink():
                    directory = unit_file_metadata(dropins, allow_directory=True)
                    if directory.get('resolvedMetadata', directory).get('type') != 'directory':
                        raise RuntimeError('template_dropin_directory_type:' + name)
                    if dropins.is_symlink():
                        files[str(dropins)] = directory
                    for child in sorted(dropins.iterdir()):
                        check_deadline()
                        files[str(child)] = unit_file_metadata(child, allow_directory=True)
            if not files:
                raise RuntimeError('template_unit_files_missing:' + name)
            result[name] = {'LoadState': 'template', 'ActiveState': 'not-applicable',
                            'SubState': 'template', 'UnitFileState': 'template-file',
                            'ExecStartSha256': sha(b''), 'ExecStartPreSha256': sha(b''),
                            'senderPathPreflight': False, 'namespacePreflight': False,
                            'liveFlagsPresent': False, 'packageEntry': None, 'unitFiles': files}
            continue
        code, output = command(prefix + ['show', name, '--no-pager'] + ['--property=' + p for p in PROPS + ['ExecStart']])
        if code == 75:
            deadline_failure()
        if code != 0:
            raise RuntimeError('unit_readback_failed:' + name)
        values = dict(line.split('=', 1) for line in output.splitlines() if '=' in line)
        entry = values.pop('ExecStart', '')
        pre = values.pop('ExecStartPre', '')
        # systemctl emits a separate property row for each pre-start command.
        # Preserve the legacy last-row fingerprint used by existing receipts;
        # unit/drop-in bytes already fingerprint the complete configuration.
        pre_rows = [line.split('=', 1)[1] for line in output.splitlines() if line.startswith('ExecStartPre=')]
        all_pre = '\n'.join(pre_rows)
        values['ExecStartSha256'] = exec_fingerprint(entry)
        values['ExecStartPreSha256'] = exec_fingerprint(pre)
        values['ExecStartPreAllSha256'] = exec_fingerprint(all_pre)
        values['ExecStartPreCount'] = len(pre_rows)
        values['senderPathPreflight'] = '/usr/bin/test ! -e /run/jcv-imap-alert' in all_pre
        values['namespacePreflight'] = 'sender-isolated' in all_pre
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
        if code == 75:
            deadline_failure()
        if code != 0:
            raise RuntimeError('discovery_failed:' + verb)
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
        check_deadline()
        root = Path(name)
        if not root.exists():
            continue
        for path in root.iterdir():
            check_deadline()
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
            'paths': facts, 'producerAcl': producer_acl(),
            'getfacl': {'exitCode': acl_code, 'sha256': sha(acl.encode())},
            'monitorRuntime': runtime_info(),
            'node': command(['/usr/bin/node', '--version']),
            'note': 'No socket request, service change, producer lock or payload read'}


if __name__ == '__main__':
    print(json.dumps(inspect(), ensure_ascii=False, indent=2))
