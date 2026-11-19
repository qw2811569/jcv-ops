"""OPS-26 native reader. The fixed transport prepends common.py."""
import base64
from datetime import date, timedelta, timezone
import io
import re
import shutil
import sys
import tarfile
import tempfile

PROBE_ACTION = 'probe-universe-removal'
PROBE_SCRIPT = 'scripts/imap/probe-universe-removal.mjs'
PROBE_COMMIT = '968123e648c455639fadaecc30a411d4dbf00726'
PROBE_ARCHIVE_SHA = '889f01c5bb1ba547c64eaeabba506ecb39fb57a4fef1b9655667fad790b06622'
PROBE_ARCHIVE_BYTES = 2375680
PROBE_P4 = Path('/home/chenkuichen/app/jcv-courses')
PROBE_DAY = '2026-11-19'
PROBE_CODE = '1589'
PROBE_RECORDED = 'READONLY_UNIVERSE_REMOVAL_RECORDED'
TWSE_DELISTING = 'https://openapi.twse.com.tw/v1/company/suspendListingCsvAndHtml'
TAIPEI = ZoneInfo('Asia/Taipei')
ATTEMPT = r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}'
RELEASE = r'[0-9]{8}-[0-9]{4}-[a-f0-9]{8}'


class ProbeWait(RuntimeError):
    pass


def probe_args(day, code, baseline_release_id=None):
    require(re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', day) and
            date.fromisoformat(day).isoformat() == day, 'probe_date')
    require(re.fullmatch(r'[0-9]{4}', code), 'probe_stock_code')
    require(baseline_release_id is None or re.fullmatch(RELEASE, baseline_release_id), 'probe_baseline_release_id')


def wait_reason(now):
    # The minute ranges leave the watchdog's :05 and :35 +/- 8 minutes free.
    if not (14 <= now.minute <= 26 or 44 <= now.minute <= 56):
        return 'start_window'
    minute = now.hour * 60 + now.minute
    # Same publisher buffer as the existing IMAP control; also allow for Saturday.
    slots = [15 * 60 + 10 + 30 * i for i in range(4)] + [18 * 60 + 30, 20 * 60, 22 * 60 + 40]
    if now.weekday() == 5:
        slots.append(10 * 60)
    if any(abs(minute - slot) <= 10 for slot in slots):
        return 'publisher_window'
    return None


def taipei_now():
    return datetime.now(TAIPEI)


def probe_window(now):
    reason = wait_reason(now)
    if reason:
        raise ProbeWait(reason)


def probe_window_end(now):
    probe_window(now)
    next_minute = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    while not wait_reason(next_minute):
        next_minute += timedelta(minutes=1)
    return next_minute


def probe_budget(now):
    return min(90, (probe_window_end(now) - now).total_seconds())


def archive_checked(payload):
    require(len(payload) == PROBE_ARCHIVE_BYTES and sha(payload) == PROBE_ARCHIVE_SHA, 'probe_archive_sha')
    return payload


def build_probe_archive():
    result = subprocess.run(['git', '-C', str(PROBE_P4), 'archive', '--format=tar', '--prefix=',
                             PROBE_COMMIT, PROBE_SCRIPT, DOMAIN + 'lib', DOMAIN + 'pipeline'],
                            capture_output=True, timeout=30)
    require(result.returncode == 0, 'probe_git_archive_failed')
    return archive_checked(result.stdout)


def probe_instant(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    require(result.tzinfo is not None, 'probe_timestamp_offset')
    return result


def find_full_finish(day):
    """Match a natural full attempt in the first full slot, as in readback."""
    lower = datetime.fromisoformat(day + 'T18:30:00').replace(tzinfo=TAIPEI)
    upper = lower + timedelta(minutes=90)
    directory = DATA / 'runs/attempts'
    require(directory.resolve(strict=True) == directory and directory.is_dir(), 'probe_attempts_path')
    matches = []
    for start_path in sorted(directory.glob('*-start.json')):
        check_deadline()
        start = json.loads(read(start_path))
        started = probe_instant(start['startedAt'])
        if not lower <= started < upper or start.get('scheduled') is not True or start.get('historicalReplay') is not False:
            continue
        aid = start_path.name.removesuffix('-start.json')
        require(re.fullmatch(ATTEMPT, aid) and start['attemptId'] == aid and
                start['schema'] == 'imap.attempt/v1' and start['state'] == 'started', 'probe_start_identity')
        path = start_path.with_name(aid + '-finish.json')
        try:
            raw = read(path)
        except FileNotFoundError:
            raise RuntimeError('probe_natural_attempt_incomplete') from None
        finish = json.loads(raw)
        report = finish['report']
        require(finish['schema'] == 'imap.attempt/v1' and finish['state'] == 'finished' and
                finish['attemptId'] == report['attemptId'] == aid and
                finish['startedAt'] == start['startedAt'] and
                probe_instant(finish['finishedAt']) >= started, 'probe_attempt_pair')
        if report.get('scope') == 'full':
            matches.append((path, sha(raw), finish))
    require(len(matches) == 1, 'probe_full_attempt_missing' if not matches else 'probe_full_attempt_ambiguous')
    return matches[0]


def baseline_from_physical_site(finish):
    """The P4 probe cannot open the production data root's site symlink."""
    report = finish['report']
    if report.get('status') != 'STOP':
        return None
    try:
        if (DATA / 'site').resolve(strict=True) != SITE:
            return None
        raw = read(SITE / 'status.json')
        status = json.loads(raw)
        at = status['lastAttemptAt']
        failure = status['lastFailure']
        release = status['activeReleaseId']
        if (status['schema'] == 'imap.status/v1' and status['status'] == 'stopped' and status['scope'] == 'full'
                and status['reasonCode'] == failure['reasonCode'] == report['reasonCode']
                and at == failure['attemptedAt'] and re.fullmatch(RELEASE, release)
                and probe_instant(finish['startedAt']) <= probe_instant(at) <= probe_instant(finish['finishedAt'])):
            return {'releaseId': release, 'siteStatusSha256': sha(raw)}
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        pass
    return None


def baseline_from_readback(readback, path, finish_sha, finish):
    current = re.fullmatch('releases/(' + RELEASE + ')', readback['siteCurrent'])
    slot_end = probe_instant(finish['startedAt']).astimezone(TAIPEI).replace(hour=20, minute=0, second=0, microsecond=0)
    observed_at = probe_instant(readback.get('readbackAt') or readback['captureStartedAt'])
    require(current and readback['attemptId'] == finish['attemptId'] and readback['finishPath'] == str(path)
            and readback['finishSha256'] == finish_sha and finish['report']['status'] == 'STOP'
            and probe_instant(finish['finishedAt']) <= observed_at < slot_end,
            'probe_baseline_readback_attempt')
    return {'releaseId': current[1], 'readbackEvidence': readback['readbackEvidence']}


def baseline_from_unchanged_current(finish):
    """Switching current atomically replaces the symlink and changes its inode timestamps."""
    def stamp(path):
        info = path.lstat()
        require(stat.S_ISLNK(info.st_mode), 'probe_current_pointer_type')
        return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)

    site_link = DATA / 'site'
    pointer = SITE / 'current'
    try:
        site_before = stamp(site_link)
        if SITE.resolve(strict=True) != SITE or site_link.resolve(strict=True) != SITE:
            return None
        before = stamp(pointer)
        target = re.fullmatch('releases/(' + RELEASE + ')', os.readlink(pointer))
        if not target or before != stamp(pointer) or site_before != stamp(site_link):
            return None
    except (OSError, RuntimeError):
        return None
    started = probe_instant(finish['startedAt']) - datetime(1970, 1, 1, tzinfo=timezone.utc)
    start_ns = ((started.days * 86400 + started.seconds) * 1_000_000 + started.microseconds) * 1000
    _, _, mtime, ctime = before
    _, _, site_mtime, site_ctime = site_before
    if max(mtime, ctime, site_mtime, site_ctime) < start_ns:
        return {'releaseId': target[1], 'source': 'unchanged-current-pointer',
                'currentPointer': {'mtimeNs': mtime, 'ctimeNs': ctime},
                'siteLink': {'mtimeNs': site_mtime, 'ctimeNs': site_ctime}}
    return None


def check_probe_deadline():
    probe_window(taipei_now())
    check_deadline()


def check_publishers_idle():
    argv = ['/usr/bin/systemctl', 'show', '--no-pager']
    props = ['LoadState', 'ActiveState', 'SubState', 'MainPID', 'ControlPID', 'Job']
    for service in ['jcv-imap.service', 'jcv-imap-watchdog.service']:
        raw = command(argv + ['--property=' + ','.join(props), service])
        row = dict(line.split('=', 1) for line in raw.splitlines() if '=' in line)
        require(row.get('LoadState') == 'loaded' and set(props) <= row.keys(), 'probe_service_state_unknown')
        if (row['ActiveState'] not in {'inactive', 'failed'} or row['SubState'] == 'auto-restart'
                or row['MainPID'] != '0' or row['ControlPID'] != '0' or row['Job'].split()[:1] not in ([], ['0'])):
            raise ProbeWait('publisher_or_watchdog_busy')


def extract_probe(payload, directory):
    with tarfile.open(fileobj=io.BytesIO(payload), mode='r:') as archive:
        for member in archive:
            check_deadline()
            name = Path(member.name)
            require(not name.is_absolute() and '..' not in name.parts, 'probe_archive_member_path')
            require(member.isdir() or member.isfile(), 'probe_archive_member_type')
            destination = directory / name
            if member.isdir():
                destination.mkdir(parents=True, exist_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source, destination.open('xb') as target:
                    shutil.copyfileobj(source, target)


def trusted_probe_node():
    runtime = ROOT / 'runtime'
    executable = runtime / 'bin/node'
    resolved = executable.resolve(strict=True)
    require(resolved.is_relative_to(runtime.resolve(strict=True)), 'probe_node_outside_runtime')
    for path in {*executable.parents, *resolved.parents, executable, resolved}:
        info = path.lstat()
        require(info.st_uid == 0 and (stat.S_ISLNK(info.st_mode) or not info.st_mode & 0o022),
                'probe_node_owner_or_mode')
    info = resolved.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_mode & stat.S_IXUSR, 'probe_node_not_executable')
    return resolved


def execute_probe(payload, day, code, baseline_readback=None, baseline_release_id=None):
    global DEADLINE
    probe_args(day, code, baseline_release_id)
    probe_window(taipei_now())
    archive_checked(payload)
    host = identity()
    DEADLINE = time.monotonic() + probe_budget(taipei_now())
    check_publishers_idle()
    node = trusted_probe_node()
    path, finish_sha, finish = find_full_finish(day)
    if baseline_release_id is not None:
        baseline = {'releaseId': baseline_release_id, 'source': 'operator-selected'}
    else:
        baseline = baseline_from_unchanged_current(finish)
        historical = (baseline_from_readback(baseline_readback, path, finish_sha, finish)
                      if baseline_readback is not None else None)
        if baseline is not None:
            # Same-attempt status and post-finish readbacks can corroborate the opening pointer.
            for observation in (baseline_from_physical_site(finish), historical):
                if observation is not None:
                    require(baseline['releaseId'] == observation['releaseId'], 'probe_baseline_evidence_disagrees')
                    baseline.update(observation)
    with tempfile.TemporaryDirectory(prefix='ops26-universe-', dir='/tmp') as temporary:
        directory = Path(temporary)
        extract_probe(payload, directory)
        check_publishers_idle()
        remaining = min(probe_budget(taipei_now()), DEADLINE - time.monotonic())
        if remaining <= 0:
            raise ProbeWait('operation_deadline')
        argv = [str(node), '--permission', f'--allow-fs-read={directory}', f'--allow-fs-read={DATA}',
                str(directory / PROBE_SCRIPT), str(DATA), str(path), code]
        if baseline:
            argv.append(baseline['releaseId'])
        result = subprocess.run(argv,
                                cwd=directory, env={'LANG': 'C.UTF-8', 'TZ': 'UTC'},
                                capture_output=True, timeout=remaining)
        require(result.returncode == 0, 'probe_node_failed')
        value = json.loads(result.stdout)
        check_probe_deadline()
        require(value['attempt']['attemptId'] == finish['attemptId'] and value['code'] == code and
                sha(read(path)) == finish_sha, 'probe_finish_drift')
        require(value['baseline']['releaseId'] == (baseline['releaseId'] if baseline else 'unknown'),
                'probe_unverified_baseline_release')
    check_probe_deadline()
    return {'status': PROBE_RECORDED, 'mutationStarted': False, 'runtimeChanged': False,
            'identity': host, 'finishPath': str(path), 'finishSha256': finish_sha,
            'archiveSha256': PROBE_ARCHIVE_SHA, 'archiveCommit': PROBE_COMMIT,
            'baselineBinding': baseline,
            'probeStdoutBase64': base64.b64encode(result.stdout).decode('ascii')}


def probe_summary(value):
    baseline = {key: value['baseline'][key] for key in ['releaseId', 'tradeDate', 'row']}
    row = baseline['row']
    if isinstance(row, dict):
        baseline['rowCodePoints'] = {}
        for key in ['name', 'officialName']:
            name = row.get(key)
            baseline['rowCodePoints'][key] = (
                [f'U+{ord(character):04X}' for character in name]
                if isinstance(name, str) and name != 'unknown' else 'unknown')
    else:
        baseline['rowCodePoints'] = row
    return {
        'attempt': {'tradeDate': value['attempt']['tradeDate']},
        'baseline': baseline,
        'profiles': {market: {'contains': value['profiles'][market]['contains']} for market in ['TWSE', 'TPEx']},
        'twseDelistingCandidates': [
            {**{key: row[key] for key in ['rawSha256', 'fetchedAt', 'rawRows']},
             'acceptedByCurrentMatches': [item['acceptedByCurrentMatches'] for item in row['rows']]
             if isinstance(row['rows'], list) else 'unknown'}
            for action in value['officialActions'] if action['url'] == TWSE_DELISTING
            for row in action['candidates']
        ],
    }


def main(policy, _deadline):
    try:
        probe_window(taipei_now())
        emit(execute_probe(sys.stdin.buffer.read(PROBE_ARCHIVE_BYTES + 1), policy['date'], policy['stockCode'],
                           policy.get('baselineReadback'), policy.get('baselineReleaseId')))
        return 0
    except Exception as error:
        reason = str(error) if isinstance(error, RuntimeError) else type(error).__name__
        waiting = isinstance(error, (ProbeWait, subprocess.TimeoutExpired)) or reason == 'operation_deadline'
        emit({'status': 'WAIT_WINDOW' if waiting else 'STOP_NO_CHANGE', 'reasonCode': reason,
              'mutationStarted': False, 'runtimeChanged': False})
        return 75 if waiting else 2
