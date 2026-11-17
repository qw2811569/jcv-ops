#!/usr/bin/env python3
"""OPS-24 remote reader. No product imports, writes, locks or writer execution."""
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import signal
import stat
import subprocess
import sys
import urllib.request
from zoneinfo import ZoneInfo

IDENTITY = {'instance/name': 'jcv-dev', 'project/project-id': 'jcv-dev-joyce-20260605',
            'instance/id': '6713727124463636319'}
BASE = Path('/opt/jcv-imap')
DATA = Path('/var/lib/jcv-imap')
KEY = '09bdde42227931eefdc706311d49099fe1333ee94fc003c22ed58229c1b2ab76'
IMAP = 'lecture/新手投資講座/industry-map/'
FIXTURE = IMAP + 'test/fixtures/legacy-929-assembled-input.json'
JUDGMENT = '52f78cfe2105177691e7e1c4b1fed60dd1893e2ed7bcca95fd253ca0ef6c4c9c'
PROPERTIES = ['LoadState', 'ActiveState', 'SubState', 'MainPID', 'ControlPID', 'Job',
              'User', 'Group', 'SupplementaryGroups', 'DynamicUser', 'Environment', 'EnvironmentFiles',
              'ExecStart', 'WorkingDirectory']
SERVICES = ['jcv-imap.service', 'jcv-imap-watchdog.service', 'jcv-imap-rollback.service',
            'jcv-imap-ledger.service', 'jcv-imap-ledger-export.service']
PATH_KEYS = {'IMAP_REPO_ROOT', 'IMAP_DATA_ROOT', 'IMAP_LEDGER_ROOT'}


def require(ok, code):
    if not ok:
        raise RuntimeError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def decode(raw):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            require(key not in value, 'duplicate_json_key')
            value[key] = item
        return value
    return json.loads(raw, object_pairs_hook=unique)


def stamp(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def read(path, limit=8 * 1024 * 1024):
    # Root can use O_NOATIME on files owned by the scheduler; no fallback changes atime.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_size <= limit, 'file_type_or_size')
        raw = stream.read(limit + 1)
        require(len(raw) <= limit and stamp(before) == stamp(os.fstat(stream.fileno())), 'source_changed')
    return raw


def names(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NOATIME)
    try:
        before = stamp(os.fstat(fd))
        result = sorted(os.listdir(fd))
        require(len(result) <= 10000 and before == stamp(os.fstat(fd)), 'directory_changed_or_large')
        return result
    finally:
        os.close(fd)


def identity():
    require(os.geteuid() == 0, 'root_required')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for suffix, expected in IDENTITY.items():
        request = urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/' + suffix,
                                         headers={'Metadata-Flavor': 'Google'})
        with opener.open(request, timeout=5) as response:
            require(response.read(200).decode() == expected, 'wrong_host')


def allowed(now):
    minute = now.hour * 60 + now.minute
    return (now.minute not in {4, 5, 6, 34, 35, 36}
            and not (now.hour == 0 and now.minute < 20)
            and not (now.weekday() < 5 and 15 * 60 <= minute < 16 * 60 + 45)
            and not (now.weekday() == 5 and 9 * 60 + 50 <= minute < 10 * 60 + 35)
            and not any(abs(minute - slot) <= 2 for slot in [18 * 60 + 30, 20 * 60, 22 * 60 + 40]))


def window(deadline, now=None):
    now = now or datetime.now(ZoneInfo('Asia/Taipei'))
    end = datetime.fromisoformat(deadline)
    require(end.tzinfo is not None and 100 <= (end - now).total_seconds() <= 300, 'quiet_window_required')
    require(all(allowed(now + timedelta(seconds=i)) for i in range(100)), 'scheduled_window')


def show(unit):
    result = subprocess.run(['/usr/bin/systemctl', 'show', unit, '--no-pager',
                             '--property=' + ','.join(PROPERTIES)], capture_output=True, timeout=8)
    require(result.returncode == 0, 'unit_read_failed')
    return dict(line.split('=', 1) for line in result.stdout.decode().splitlines() if '=' in line)


def units():
    values = {unit: show(unit) for unit in SERVICES}
    for unit, value in values.items():
        if unit == 'jcv-imap-rollback.service' and value.get('LoadState') == 'not-found':
            continue
        require(value.get('LoadState') == 'loaded', 'unit_unknown')
        require(value.get('ActiveState') in {'inactive', 'failed'} and value.get('SubState') != 'auto-restart'
                and value.get('MainPID') == value.get('ControlPID') == '0'
                and value.get('Job', '').split(' ', 1)[0] in {'', '0'}, 'writer_or_watchdog_active')
    for unit in ['jcv-imap.service', 'jcv-imap-ledger.service']:
        require(values[unit].get('User') == values[unit].get('Group') == 'jcv-imap'
                and values[unit].get('DynamicUser') == 'no'
                and not values[unit].get('SupplementaryGroups'), 'scheduler_identity_changed')
    return values


def access(path, mode):
    # Ask the kernel using the real scheduler UID, GID and login groups, including ACLs.
    # No file is opened in this child, so the permission check cannot update atime.
    child = os.fork()
    if child == 0:
        try:
            account = pwd.getpwnam('jcv-imap')
            os.initgroups(account.pw_name, account.pw_gid)
            os.setgid(account.pw_gid)
            os.setuid(account.pw_uid)
            os._exit(0 if os.access(path, mode) else 1)
        except BaseException:
            os._exit(2)
    _, status = os.waitpid(child, 0)
    code = os.waitstatus_to_exitcode(status)
    require(code in {0, 1}, 'scheduler_access_check_failed')
    return code == 0


def safe_path(value, base):
    require(isinstance(value, str) and len(value) <= 500 and '\n' not in value
            and re.fullmatch(r'/[A-Za-z0-9_./-]+', value) is not None, 'unexpected_path')
    path = Path(value)
    require('..' not in path.parts and path.is_relative_to(base), 'path_outside_scope')
    return path


def facts(path, expected=None, hashed=True):
    row = {'exists': False, 'schedulerReadable': False, 'sha256': None, 'hashMatch': None}
    try:
        info = path.lstat()
        row.update(exists=True, mode=oct(stat.S_IMODE(info.st_mode)), uid=info.st_uid, gid=info.st_gid)
        require(stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode), 'symlink_or_special_file')
        row['schedulerReadable'] = access(path, os.R_OK | (os.X_OK if stat.S_ISDIR(info.st_mode) else 0))
        if hashed and stat.S_ISREG(info.st_mode):
            row['sha256'] = sha(read(path))
            row['hashMatch'] = row['sha256'] == expected if expected else None
    except FileNotFoundError:
        row['reasonCode'] = 'ENOENT'
    except PermissionError:
        row['reasonCode'] = 'EACCES'
    return row


def pending(raw):
    summary = {'bytes': len(raw), 'sha256': sha(raw)}
    require(len(raw) == 307825 and summary['sha256'].startswith('e044b42e'), 'pending_source_changed')
    value = decode(raw)
    require(isinstance(value, dict) and value.get('schema') == 'imap.ledger-adoption-pending/v1', 'pending_schema')
    require(all(re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,80}', key) for key in value), 'pending_fields')
    root = safe_path(value.get('repositoryRoot'), BASE)
    dates = {key: value.get(key) for key in ['asOfDate', 'now']}
    inp = value.get('input')
    require(isinstance(inp, dict), 'pending_input')
    dates.update({key: inp.get(key) for key in ['evaluationDate', 'runDate']})
    require(all(isinstance(v, str) and re.fullmatch(r'[0-9T:.+Z-]{10,40}', v) for v in dates.values()), 'pending_dates')
    summary.update(schema=value['schema'], fields=sorted(value), repositoryRoot=str(root), dates=dates)
    for key in ['judgment', 'rubric']:
        data = inp.get(key + 'Bytes')
        require(isinstance(data, str), 'pending_bytes_type')
        parsed = decode(data)
        summary[key] = {'sha256': sha(data.encode()), 'validJson': True, 'objectMatches': parsed == inp.get(key)}
        require(summary[key]['objectMatches'], 'pending_bytes_object_mismatch')
    require(summary['judgment']['sha256'] == JUDGMENT, 'judgment_source_changed')
    return summary, value


def command_argv(value):
    # systemctl show prints the argv as one field; retain no command text in the receipt.
    value = re.sub(r'(?:\\x[0-9a-fA-F]{2})+',
                   lambda match: bytes.fromhex(match.group().replace('\\x', '')).decode(), value)
    matches = re.findall(r'argv\[\]=(.*?)\s+;\s*ignore_errors=', value)
    return shlex.split(matches[0]) if len(matches) == 1 else []


def paths_from_units(values, policy):
    # Read only the known nonsecret configuration; never emit full Environment/ExecStart.
    config = {}
    for line in read(Path('/etc/jcv-imap-ledger.conf'), 8192).decode().splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, separator, value = line.partition('=')
        require(separator and key in PATH_KEYS, 'nonsecret_config_shape_changed')
        config[key] = str(safe_path(value, BASE if key == 'IMAP_REPO_ROOT' else DATA))
    require(config.keys() == PATH_KEYS, 'nonsecret_config_missing_path')
    result = {}
    for unit in ['jcv-imap.service', 'jcv-imap-ledger.service']:
        item = values[unit]
        require(item.get('EnvironmentFiles') in {
            '/etc/jcv-imap-ledger.conf (ignore_errors=yes)',
            '/etc/jcv-imap-ledger.conf (ignore_errors=no)'}, 'environment_file_chain_changed')
        defaults = {}
        for entry in shlex.split(item.get('Environment', '')):
            key, separator, value = entry.partition('=')
            if separator and key in PATH_KEYS:
                defaults[key] = str(safe_path(value, BASE if key == 'IMAP_REPO_ROOT' else DATA))
        result[unit] = {'defaults': defaults, 'effectivePaths': {**defaults, **config}}
    wrapper = read(BASE / 'bin/run-production.sh')
    wrapper_sha = sha(wrapper)
    publisher = command_argv(values['jcv-imap.service'].get('ExecStart', ''))
    daily = command_argv(values['jcv-imap-ledger.service'].get('ExecStart', ''))
    expected_daily = shlex.split('/bin/sh -c exec node "' + IMAP + 'ledger/daily.mjs" '
                                 '--close-previous-day --root "$IMAP_DATA_ROOT" --ledger-root "$IMAP_LEDGER_ROOT"')
    publisher_call = publisher[1:] if publisher[:1] in [['/bin/bash'], ['/usr/bin/bash']] else publisher
    pipeline_known = (publisher_call[:2] == ['/opt/jcv-imap/bin/run-production.sh', 'live']
                      and not any(arg in {'--root', '--ledger-root'} for arg in publisher_call[2:])
                      and wrapper_sha in policy['wrapperSha256'])
    daily_known = (daily == expected_daily
                   and values['jcv-imap-ledger.service'].get('WorkingDirectory') == '/opt/jcv-imap/current')
    pipeline_path = None
    if pipeline_known:
        # OPS-11 wrapper passes --ledger-root. The original 3b0a86d wrapper uses the runtime default.
        pipeline_path = (result['jcv-imap.service']['effectivePaths']['IMAP_LEDGER_ROOT']
                         if policy['wrapperSha256'][wrapper_sha] == 'explicit-ledger-root'
                         else str(DATA / 'prediction-ledger'))
    daily_path = config['IMAP_LEDGER_ROOT'] if daily_known else None
    # When an entrypoint changes, expose only known literal tokens, never arbitrary argv values.
    safe_tokens = {'/bin/bash', '/usr/bin/bash', '/bin/sh', '/usr/bin/flock', '/usr/bin/timeout',
                   '/opt/jcv-imap/bin/run-production.sh', '/var/lib/jcv-imap/state/run.lock',
                   'live', '-n', '-x', '--root', '--ledger-root', '--execution-slot', 'early', 'full',
                   '/var/lib/jcv-imap', '/var/lib/jcv-imap/prediction-ledger'}
    shape = [token if token in safe_tokens else '<withheld>' for token in publisher]
    result['commandEvidence'] = {'wrapperSha256': wrapper_sha, 'pipelineCommandVerified': pipeline_known,
                                 'pipelineCommandShape': shape,
                                 'pipelineHasExtraArguments': len(publisher) > 2,
                                 'dailyCommandVerified': daily_known, 'pipelineLedgerRoot': pipeline_path,
                                 'dailyLedgerRoot': daily_path,
                                 'sameLedger': pipeline_path == daily_path if pipeline_path and daily_path else None}
    return result


def events(root, adoption_key):
    result = []
    for layout in ['', 'events']:
        for kind in ['adoption', 'adoption-intent', 'outbox-completed']:
            directory = root / layout / kind
            row = {'layout': layout or 'flat', 'kind': kind, 'matches': [], 'errors': [], 'scanComplete': False}
            try:
                entries = names(directory)
            except FileNotFoundError:
                row.update(directoryExists=False, scanComplete=True)
                result.append(row)
                continue
            row['directoryExists'] = True
            try:
                row['schedulerReadable'] = access(directory, os.R_OK | os.X_OK)
                for name in entries:
                    if not re.fullmatch(r'[a-f0-9]{64}\.json', name):
                        continue
                    raw = read(directory / name)
                    value = decode(raw)
                    require(isinstance(value, dict), 'event_shape')
                    matches = (value.get('key') == adoption_key if kind == 'adoption'
                               else value.get('outboxKey') == KEY)
                    if matches:
                        row['matches'].append({'sha256': sha(raw), 'filenameHashMatch': sha(raw) == name[:-5],
                                               'schedulerReadable': access(directory / name, os.R_OK)})
                    if sha(raw) != name[:-5]:
                        row['errors'].append('event_hash_mismatch')
                require(names(directory) == entries, 'event_directory_changed')
                row['scanComplete'] = not row['errors']
            except (FileNotFoundError, PermissionError):
                row['errors'].append('event_unavailable')
            result.append(row)
    return result


def collect(policy, unit_values, result=None):
    result = result if result is not None else {}
    result['stage'] = 'pending'
    path = DATA / 'runs/ledger-adoptions' / (KEY + '.json')
    if result is not None:
        result['pending'] = facts(path, hashed=False)
    first = read(path)
    if result is not None:
        result['pending'] = {'bytes': len(first), 'sha256': sha(first)}
    summary, value = pending(first)
    result['pending'] = {**summary, 'schedulerReadable': access(path, os.R_OK)}
    result['stage'] = 'saved-root'
    root = Path(summary['repositoryRoot'])  # Keep the saved path, never substitute current.
    resolved = root.resolve()
    require(resolved.is_relative_to(BASE), 'resolved_root_outside_scope')
    root_row = facts(root, hashed=False) if not root.is_symlink() else {
        'exists': root.exists(), 'schedulerReadable': access(root, os.R_OK | os.X_OK), 'isSymlink': True}
    root_row.update(savedPath=str(root), resolvedPath=str(resolved),
                    currentResolvedPath=str((BASE / 'current').resolve()),
                    isCurrentDestination=resolved == (BASE / 'current').resolve())
    result['repositoryRoot'] = root_row
    result['stage'] = 'terminal'
    require((root / FIXTURE).resolve().is_relative_to(resolved), 'terminal_outside_saved_root')
    terminal = facts(root / FIXTURE, policy['files'][FIXTURE])  # Highest priority after identity/root.
    result['terminal'] = {'path': FIXTURE, **terminal}
    result['stage'] = 'references'
    references = []
    result['references'] = references
    # When the terminal is missing, only inventory other dependencies; no further source bytes needed.
    complete = terminal['exists'] and terminal['schedulerReadable'] and terminal['hashMatch'] is True
    result['referenceHashesChecked'] = complete
    for relative, expected in policy['files'].items():
        if relative == FIXTURE:
            continue
        target = root / relative
        require(target.resolve().is_relative_to(resolved), 'reference_outside_saved_root')
        references.append({'path': relative, **facts(target, expected, hashed=complete)})
    manifest = facts(root / 'bundle-manifest.json')
    result['savedRootManifest'] = manifest
    if manifest['exists']:
        data = decode(read(root / 'bundle-manifest.json'))
        commit = data.get('sourceCommit')
        require(isinstance(commit, str) and re.fullmatch('[a-f0-9]{40}', commit), 'manifest_source')
        manifest.update(sourceCommit=commit, isOriginalSource=commit == policy['sourceCommit'],
                        fixtureListed=any(row.get('path') == FIXTURE for row in data['files']))
    result['stage'] = 'runtime-paths'
    paths = paths_from_units(unit_values, policy)
    result['paths'] = paths
    result['pipelineAndTimerSameLedger'] = paths['commandEvidence']['sameLedger']
    # If command shape drifted, inventory only the configured candidate and mark actual routing unknown.
    ledger = Path(paths['commandEvidence']['dailyLedgerRoot']
                  or paths['jcv-imap-ledger.service']['effectivePaths']['IMAP_LEDGER_ROOT'])
    result['stage'] = 'ledger'
    require(ledger.resolve().is_relative_to(DATA), 'ledger_outside_runtime')
    permissions = facts(ledger, hashed=False)
    result['ledger'] = {'path': str(ledger), **permissions}
    fs = os.statvfs(ledger)
    result['stage'] = 'events'
    event_rows = events(ledger, policy['adoptionKey'])
    require(read(path) == first and root.resolve() == resolved, 'source_changed_during_probe')
    return {'pending': {**summary, 'schedulerReadable': access(path, os.R_OK)}, 'repositoryRoot': root_row,
            'terminal': {'path': FIXTURE, **terminal}, 'references': references,
            'referenceHashesChecked': complete, 'savedRootManifest': manifest,
            'paths': paths, 'pipelineAndTimerSameLedger': paths['commandEvidence']['sameLedger'],
            'ledger': {'path': str(ledger), **permissions, 'availableBytes': fs.f_bavail * fs.f_frsize,
                       'availableInodes': fs.f_favail, 'writer': facts(ledger / '.writer', hashed=False)},
            'events': event_rows,
            'stage': 'complete',
            'permissionScope': 'kernel UID/GID/groups/ACL access; systemd namespace not reenacted'}


def main(policy, deadline):
    result = {'schema': 'imap.ops24-adoption-probe/v1', 'productionChanged': False,
              'startedAt': datetime.now(ZoneInfo('Asia/Taipei')).isoformat()}
    try:
        identity()
        result['identity'] = IDENTITY
        window(deadline)
        signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(RuntimeError('probe_deadline')))
        signal.alarm(85)
        before = units()
        result.update(collect(policy, before, result))
        after = units()
        require(before == after, 'unit_configuration_changed')
        require(allowed(datetime.now(ZoneInfo('Asia/Taipei'))), 'scheduled_window')
        result['status'] = 'READ_ONLY'
        code = 0
    except Exception as error:
        reason = str(error) if type(error) is RuntimeError else type(error).__name__
        result.update(status='STOP_READ_ONLY', reasonCode=reason if re.fullmatch('[a-z_]{1,80}', reason) else type(error).__name__)
        code = 75 if result['reasonCode'] in {'scheduled_window', 'quiet_window_required', 'writer_or_watchdog_active'} else 2
    finally:
        signal.alarm(0)
    result['finishedAt'] = datetime.now(ZoneInfo('Asia/Taipei')).isoformat()
    print(json.dumps(result, ensure_ascii=False))
    return code
