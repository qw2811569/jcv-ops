"""Read the first natural attempt after policy install; never execute a producer."""
import argparse
from datetime import timezone, timedelta
import re


def instant(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)


def first_attempt(after):
    candidates = []
    for path in sorted((DATA / 'runs/attempts').glob('*-start.json')):
        require(re.fullmatch('[a-f0-9-]{36}-start[.]json', path.name), 'attempt_filename')
        raw = read(path)
        start = json.loads(raw)
        if instant(start['startedAt']) < after:
            continue
        aid = path.name.removesuffix('-start.json')
        require(start['attemptId'] == aid and start['schema'] == 'imap.attempt/v1'
                and start['state'] == 'started', 'start_identity')
        if start.get('scheduled') is not True:
            continue
        candidates.append((instant(start['startedAt']), path, raw, start))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    require(len(candidates) == 1 or candidates[0][0] != candidates[1][0], 'first_start_ambiguous')
    started, start_path, start_raw, start = candidates[0]
    finish_path = start_path.with_name(start['attemptId'] + '-finish.json')
    finish_raw = finish = None
    if finish_path.exists() or finish_path.is_symlink():
        finish_raw = read(finish_path)
        finish = json.loads(finish_raw)
        require(finish['schema'] == 'imap.attempt/v1' and finish['state'] == 'finished'
                and finish['attemptId'] == start['attemptId'] and finish['startedAt'] == start['startedAt'], 'attempt_pair')
        require(instant(finish['finishedAt']) >= started, 'attempt_time')
    return {'started': started, 'startPath': start_path, 'startRaw': start_raw, 'start': start,
            'finishPath': finish_path, 'finishRaw': finish_raw, 'finish': finish}


def readback(point):
    identity_facts = identity()
    require(point.parent == ROOT / 'backups' and re.fullmatch('ops23-[A-Za-z0-9+_-]+', point.name), 'point_path')
    meta = point.lstat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == 0 and stat.S_IMODE(meta.st_mode) == 0o700, 'point_owner')
    installed = json.loads(read(point / 'installed.json'))
    require(installed['candidate'] == NEW and installed['status'] == 'POLICY_INSTALLED_NATURAL_PUBLISH_PENDING', 'install_receipt')
    staged = json.loads(read(point / 'staged.json'))
    require(set(staged['controls']) == {str(ROOT / 'bin/imap-admin'), str(ROOT / 'approved-bundles.json')}, 'staged_control_set')
    for name, expected in BASELINE_CONTROLS.items():
        actual = facts(Path(name), content=True)
        wanted = dict(expected)
        if name in staged['controls']:
            wanted.update(sha256=staged['controls'][name], bytes=actual.get('bytes'))
        require(actual == wanted, 'readback_control_drift')
    unit_rows = units()
    for name, expected in BASELINE_UNITS.items():
        require(all(unit_rows[name].get(key, '') == value for key, value in expected.items()), 'readback_unit_drift')
    require((ROOT / 'current').resolve() == ROOT / 'releases' / NEW, 'program_pointer')
    tree(ROOT / 'releases' / NEW, MANIFEST, 1406)
    require(sha(read(POLICY)) == installed['policySha256'], 'installed_policy_sha')
    attempt = first_attempt(instant(installed['at']))
    if attempt is None:
        return {'status': 'WAIT_NATURAL_PUBLISHER', 'mutationStarted': False, 'runtimeChanged': False,
                'identity': identity_facts, 'installedAt': installed['at'], 'units': units()}
    started, start_path, start_raw, start = (attempt[k] for k in ['started', 'startPath', 'startRaw', 'start'])
    path, raw, finish = (attempt[k] for k in ['finishPath', 'finishRaw', 'finish'])
    if finish is None:
        return {'status': 'NATURAL_ATTEMPT_INCOMPLETE', 'reasonCode': 'first_scheduled_start_has_no_finish',
                'mutationStarted': False, 'runtimeChanged': False, 'identity': identity_facts,
                'attemptId': start['attemptId'], 'startedAt': start['startedAt'], 'scheduled': True,
                'startPath': str(start_path), 'startSha256': sha(start_raw), 'expectedFinishPath': str(path),
                'laterAttemptSelected': False, 'units': unit_rows}
    report = finish['report']
    aid = finish['attemptId']
    require(report['attemptId'] == aid, 'report_attempt_id')
    # Bind the immutable attempt to the systemd invocation by time and its journal JSON report.
    journal_raw = command(['journalctl', '-u', 'jcv-imap.service', '--since',
                           (started - timedelta(seconds=5)).strftime('%Y-%m-%d %H:%M:%S UTC'),
                           '--until', (instant(finish['finishedAt']) + timedelta(seconds=120)).strftime('%Y-%m-%d %H:%M:%S UTC'),
                           '--no-pager', '--output=json', '-n', '2000'], timeout=30)
    rows = [json.loads(line) for line in journal_raw.splitlines()]
    matched = []
    for row in rows:
        message = row.get('MESSAGE')
        try:
            value = json.loads(message) if isinstance(message, str) else None
        except ValueError:
            continue
        if isinstance(value, dict) and value.get('attemptId') == aid:
            matched.append({'invocationId': row.get('_SYSTEMD_INVOCATION_ID'),
                            'messageSha256': sha(message.encode()), 'status': value.get('status')})
    ids = {row['invocationId'] for row in matched if row['invocationId']}
    require(len(rows) < 2000 and len(ids) == 1, 'journal_invocation_unproven')
    summary = {key: report.get(key) for key in ['attemptId', 'status', 'scope', 'historicalReplay',
                                               'releaseId', 'runDate', 'date', 'reasonCode', 'gates']}
    detail = report.get('stopDetail', {})
    summary['stopDetail'] = {key: detail.get(key) for key in ['code', 'gate', 'step', 'affectedStockCodes']}
    result = {'status': 'NATURAL_ATTEMPT_STOP_RECORDED', 'at': datetime.now(ZoneInfo('Asia/Taipei')).isoformat(),
              'identity': identity_facts, 'mutationStarted': False, 'runtimeChanged': False,
              'attempt': summary, 'finishPath': str(path), 'finishSha256': sha(raw),
              'startPath': str(start_path), 'startSha256': sha(start_raw), 'scheduled': start.get('scheduled'),
              'journalInvocation': sorted(ids), 'matchedJournalMessages': matched,
              'siteCurrent': os.readlink(SITE / 'current'), 'units': unit_rows}
    if report['status'] != 'LOCAL_PUBLISHED':
        return result
    rid = report['releaseId']
    require(re.fullmatch('[0-9]{8}-[0-9]{4}-[a-f0-9]{8}', rid), 'release_id')
    require(report.get('scope') == 'full' and report.get('historicalReplay') is False
            and start.get('historicalReplay') is False and 'G-PUB-01' in report.get('gates', []), 'attempt_scope_replay_or_gate')
    manifest_raw = read(DATA / 'manifests' / (rid + '.json'))
    manifest = json.loads(manifest_raw)
    require(manifest['releaseId'] == rid and manifest['scope'] == 'full' and manifest['schema'] == 'imap.internal-release/v1', 'manifest_identity')
    required = {'G-CAL-01', 'G-DATA-01', 'G-DATA-02', 'G-DATA-03', 'G-ENG-01', 'G-ENG-02', 'G-DET-01'}
    require(required <= set(report['gates']) and required <= set(manifest['gates']), 'published_gates_missing')
    require(os.readlink(SITE / 'current') == 'releases/' + rid, 'site_pointer_different_attempt')
    directory = SITE / 'releases' / rid
    for name, evidence in manifest['files'].items():
        require(safe_name(name), 'site_file_path')
        data = read(directory / name)
        require(len(data) == evidence['bytes'] and sha(data) == evidence['sha256'], 'site_manifest_file_sha')
    packet = json.loads(read(directory / 'packet.json'))
    public = json.loads(read(directory / 'release.json'))
    require(packet['releaseId'] == rid and public['releaseId'] == rid and public['scope'] == 'full', 'public_release_identity')
    input_raw = read(DATA / 'calculations' / rid / 'inputs.json')
    inputs = json.loads(input_raw)
    require(inputs['releaseId'] == rid and inputs['runDate'] == report['runDate'], 'input_identity')
    stocks = []
    for code in ['6781', '2327', '2883']:
        filing = next(row for row in inputs['filings']['stocks'] if row['code'] == code)
        direction = next(row for row in packet['directions'] if row['representative']['code'] == code)
        stocks.append({'code': code, 'period': filing['period'], 'periodEnd': filing['periodEnd'],
                       'carryForward': filing.get('carryForward'), 'filingStatus': direction.get('filingStatus')})
    html = read(directory / 'index.html')
    require(os.readlink(SITE / 'current') == 'releases/' + rid and sha(read(path)) == sha(raw), 'readback_changed')
    result.update(status='NATURAL_PUBLICATION_VERIFIED', readbackChecksStatus='PASS',
                  checksSource='immutable scheduled start/finish, required gates, manifest and exact public bytes',
                  manifestSha256=sha(manifest_raw), inputSha256=sha(input_raw), stocks=stocks,
                  htmlSha256=sha(html), publicRelease=public,
                  notProven=['Browser appearance is a separate check.', 'Expiry after 11/19 can restore whole-map STOP.',
                             'No manual publisher or rollback was executed.'])
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--restore-point', type=Path, required=True)
    args = parser.parse_args()
    try:
        value = readback(args.restore_point)
        emit(value)
        raise SystemExit(75 if value['status'] == 'WAIT_NATURAL_PUBLISHER'
                         else 2 if value['status'] == 'NATURAL_ATTEMPT_INCOMPLETE' else 0)
    except Exception as error:
        emit({'status': 'READBACK_INCOMPLETE', 'reasonCode': str(error) if isinstance(error, RuntimeError)
              else type(error).__name__, 'mutationStarted': False, 'runtimeChanged': False})
        raise SystemExit(2)
