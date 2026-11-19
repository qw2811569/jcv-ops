"""Read the first natural early/full slots; never execute a producer."""
import argparse
from datetime import timezone, timedelta
import re


def instant(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)


def scheduled_attempts(after):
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
    candidates.sort(key=lambda item: item[0])
    require(all(a[0] != b[0] for a, b in zip(candidates, candidates[1:])), 'scheduled_start_ambiguous')
    result = []
    for started, start_path, start_raw, start in candidates:
        finish_path = start_path.with_name(start['attemptId'] + '-finish.json')
        finish_raw = finish = None
        if finish_path.exists() or finish_path.is_symlink():
            finish_raw = read(finish_path)
            finish = json.loads(finish_raw)
            require(finish['schema'] == 'imap.attempt/v1' and finish['state'] == 'finished'
                    and finish['attemptId'] == start['attemptId'] and finish['startedAt'] == start['startedAt'], 'attempt_pair')
            require(instant(finish['finishedAt']) >= started, 'attempt_time')
        result.append({'started': started, 'startPath': start_path, 'startRaw': start_raw, 'start': start,
                       'finishPath': finish_path, 'finishRaw': finish_raw, 'finish': finish})
    return result


def first_attempt(after):
    values = scheduled_attempts(after)
    return values[0] if values else None


def attempt_summary(attempt):
    report = attempt['finish']['report'] if attempt['finish'] else {}
    return {'attemptId': attempt['start']['attemptId'], 'startedAt': attempt['start']['startedAt'],
            'finishPresent': attempt['finish'] is not None, 'status': report.get('status'),
            'scope': report.get('scope'), 'reasonCode': report.get('reasonCode'),
            'startPath': str(attempt['startPath']), 'startSha256': sha(attempt['startRaw']),
            'finishPath': str(attempt['finishPath']),
            'finishSha256': sha(attempt['finishRaw']) if attempt['finishRaw'] is not None else None}


def select_phase(values, installed_at, phase):
    require(phase in {'first', 'full'}, 'readback_phase')
    # OPS-23's unchanged timer: first 15:10; the candidate switches to full at 18:30.
    day = installed_at.astimezone(ZoneInfo('Asia/Taipei')).date().isoformat()
    lower, upper = ('15:10', '15:40') if phase == 'first' else ('18:30', '20:00')
    lower = instant(day + 'T' + lower + ':00+08:00')
    upper = instant(day + 'T' + upper + ':00+08:00')
    context = {'readbackPhase': phase, 'slotFrom': lower.isoformat(), 'slotThroughExclusive': upper.isoformat(),
               'firstNaturalAttempt': attempt_summary(values[0]) if values else None, 'precedingNaturalAttempts': []}
    for attempt in values:
        if attempt['started'] >= upper:
            break
        # Preserve any earlier unfinished start; never replace it with a later success.
        if attempt['finish'] is None or attempt['started'] >= lower:
            return attempt, context
        context['precedingNaturalAttempts'].append(attempt_summary(attempt))
    return None, context


def decoded_stream_reports(messages):
    decoder, buffer = json.JSONDecoder(), ''
    for message in messages:
        for line in message.split('\n'):
            # Root canonical JSON starts in column zero; nested objects must not reset it.
            if line.startswith('{'):
                buffer = line + '\n'
            elif buffer:
                buffer += line + '\n'
            else:
                continue
            try:
                value, end = decoder.raw_decode(buffer)
            except ValueError:
                continue
            if isinstance(value, dict) and not buffer[end:].strip():
                yield value, buffer
            buffer = ''


def journal_binding(rows, report):
    require(len(rows) < 10000, 'journal_truncated')
    streams = {}
    for row in rows:
        invocation, message = row.get('_SYSTEMD_INVOCATION_ID'), row.get('MESSAGE')
        if not isinstance(invocation, str) or not re.fullmatch('[a-f0-9]{32}', invocation) or not isinstance(message, str):
            continue
        streams.setdefault((invocation, row.get('_STREAM_ID')), []).append(message)
    matched = []
    for (invocation, stream), messages in streams.items():
        for value, raw in decoded_stream_reports(messages):
            if value.get('attemptId') != report['attemptId']:
                continue
            require(value == report, 'journal_report_disagrees_with_finish')
            matched.append({'invocationId': invocation, 'streamId': stream, 'reportSha256': sha(raw.encode()),
                            'status': value.get('status'), 'completeJson': True})
    ids = {row['invocationId'] for row in matched}
    require(len(ids) == 1, 'journal_invocation_unproven')
    return sorted(ids), matched


def readback(point, phase='first'):
    identity_facts = identity()
    require(point.parent == ROOT / 'backups' and re.fullmatch(TASK + '-[A-Za-z0-9+_-]+', point.name), 'point_path')
    meta = point.lstat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == 0 and stat.S_IMODE(meta.st_mode) == 0o700, 'point_owner')
    installed = json.loads(read(point / ('activated.json' if PRESERVED_POLICY_SHA else 'installed.json')))
    expected_status = 'ACTIVATED_POLICY_PRESERVED' if PRESERVED_POLICY_SHA else 'POLICY_INSTALLED_NATURAL_PUBLISH_PENDING'
    require(installed['candidate'] == NEW and installed['status'] == expected_status, 'install_receipt')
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
    tree(ROOT / 'releases' / NEW, MANIFEST, NEW_FILES)
    require(sha(read(POLICY)) == installed['policySha256'], 'installed_policy_sha')
    installed_at = instant(installed['at'])
    attempt, phase_context = select_phase(scheduled_attempts(installed_at), installed_at, phase)
    if attempt is None:
        expired = datetime.now(timezone.utc) >= instant(phase_context['slotThroughExclusive'])
        return {'status': 'NATURAL_SLOT_START_MISSING' if expired else 'WAIT_NATURAL_PUBLISHER',
                **phase_context, 'mutationStarted': False, 'runtimeChanged': False,
                'identity': identity_facts, 'installedAt': installed['at'], 'units': unit_rows}
    started, start_path, start_raw, start = (attempt[k] for k in ['started', 'startPath', 'startRaw', 'start'])
    path, raw, finish = (attempt[k] for k in ['finishPath', 'finishRaw', 'finish'])
    if finish is None:
        return {'status': 'NATURAL_ATTEMPT_INCOMPLETE', 'reasonCode': 'first_scheduled_start_has_no_finish',
                **phase_context,
                'mutationStarted': False, 'runtimeChanged': False, 'identity': identity_facts,
                'attemptId': start['attemptId'], 'startedAt': start['startedAt'], 'scheduled': True,
                'startPath': str(start_path), 'startSha256': sha(start_raw), 'expectedFinishPath': str(path),
                'laterAttemptSelected': False, 'units': unit_rows}
    report = finish['report']
    aid = finish['attemptId']
    require(report['attemptId'] == aid, 'report_attempt_id')
    # Bind the immutable attempt to the systemd invocation by time and its journal JSON report.
    journal_from, journal_through = started - timedelta(seconds=5), datetime.now(timezone.utc) + timedelta(seconds=2)
    # The producer prints after its ledger sidecar; finish.json precedes that work.
    journal_raw = command(['journalctl', '-u', 'jcv-imap.service', '--since',
                           journal_from.strftime('%Y-%m-%d %H:%M:%S UTC'),
                           '--until', journal_through.strftime('%Y-%m-%d %H:%M:%S UTC'),
                           '--no-pager', '--output=json', '-n', '10000'], timeout=30)
    rows = [json.loads(line) for line in journal_raw.splitlines()]
    ids, matched = journal_binding(rows, report)
    summary = {key: report.get(key) for key in ['attemptId', 'status', 'scope', 'historicalReplay',
                                               'releaseId', 'runDate', 'date', 'reasonCode', 'gates']}
    detail = report.get('stopDetail', {})
    summary['stopDetail'] = {key: detail.get(key) for key in ['code', 'gate', 'step', 'affectedStockCodes', 'subcase', 'message']}
    summary['message'] = report.get('message')
    result = {'status': 'NATURAL_ATTEMPT_STOP_RECORDED' if report['status'] == 'STOP' else 'NATURAL_ATTEMPT_RECORDED',
              **phase_context, 'at': datetime.now(ZoneInfo('Asia/Taipei')).isoformat(), 'fullAcceptance': False,
              'identity': identity_facts, 'mutationStarted': False, 'runtimeChanged': False,
              'attempt': summary, 'finishPath': str(path), 'finishSha256': sha(raw),
              'startPath': str(start_path), 'startSha256': sha(start_raw), 'scheduled': start.get('scheduled'),
              'journalInvocation': sorted(ids), 'matchedJournalMessages': matched,
              'journalWindow': {'from': journal_from.isoformat(), 'through': journal_through.isoformat()},
              'siteCurrent': os.readlink(SITE / 'current'), 'units': unit_rows}
    if report['status'] != 'LOCAL_PUBLISHED':
        return result
    rid = report['releaseId']
    require(re.fullmatch('[0-9]{8}-[0-9]{4}-[a-f0-9]{8}', rid), 'release_id')
    scope = report.get('scope')
    require(scope in {'full', 'critical-early'} and (phase != 'full' or scope == 'full')
            and report.get('historicalReplay') is False
            and start.get('historicalReplay') is False and 'G-PUB-01' in report.get('gates', []), 'attempt_scope_replay_or_gate')
    manifest_raw = read(DATA / 'manifests' / (rid + '.json'))
    manifest = json.loads(manifest_raw)
    require(manifest['releaseId'] == rid and manifest['scope'] == scope and manifest['schema'] == 'imap.internal-release/v1', 'manifest_identity')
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
    require(packet['releaseId'] == rid and public['releaseId'] == rid and public['scope'] == scope, 'public_release_identity')
    input_raw = read(DATA / 'calculations' / rid / 'inputs.json')
    inputs = json.loads(input_raw)
    require(inputs['releaseId'] == rid and inputs['runDate'] == report['runDate'], 'input_identity')
    stocks = []
    for code in ['6781', '2327', '2883']:
        filing = next((row for row in inputs['filings']['stocks'] if row['code'] == code), None)
        direction = next((row for row in packet['directions'] if row['representative']['code'] == code), None)
        require(scope != 'full' or (filing is not None and direction is not None), 'full_stock_missing')
        stocks.append({'code': code, 'period': filing.get('period') if filing else None,
                       'periodEnd': filing.get('periodEnd') if filing else None,
                       'carryForward': filing.get('carryForward') if filing else None,
                       'publicInThisScope': direction is not None,
                       'filingStatus': direction.get('filingStatus') if direction else None})
    html = read(directory / 'index.html')
    if PRESERVED_POLICY_SHA and scope == 'full':
        for row in stocks:
            carried = row['code'] == '2883'
            require(row['period'] == ('2026Q2' if carried else '2026Q3'), 'jc84_stock_period')
            if carried:
                require(row['carryForward'] and row['filingStatus']
                        and row['filingStatus'].get('label') == '財報：上季（新季尚未公布）'
                        and row['filingStatus'].get('carryUntil') == '2026-12-03'
                        and '財報：上季（新季尚未公布）'.encode() in html, 'jc84_carry_label')
            else:
                require(not row['carryForward'] and not row['filingStatus'], 'jc84_unexpected_carry')
    require(os.readlink(SITE / 'current') == 'releases/' + rid and sha(read(path)) == sha(raw), 'readback_changed')
    result.update(status='NATURAL_PUBLICATION_VERIFIED' if scope == 'full' else 'NATURAL_EARLY_PUBLICATION_VERIFIED_FULL_PENDING',
                  fullAcceptance=scope == 'full',
                  readbackChecksStatus='PASS' if scope == 'full' else 'PASS_CRITICAL_EARLY_FULL_PENDING',
                  checksSource='immutable scheduled start/finish, required gates, manifest and exact public bytes',
                  manifestSha256=sha(manifest_raw), inputSha256=sha(input_raw), stocks=stocks,
                  htmlSha256=sha(html), publicRelease=public,
                  notProven=['Browser appearance is a separate check.', 'Expiry after 11/19 can restore whole-map STOP.',
                             'No manual publisher or rollback was executed.'])
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--restore-point', type=Path, required=True)
    parser.add_argument('--phase', choices=['first', 'full'], default='first')
    args = parser.parse_args()
    try:
        value = readback(args.restore_point, args.phase)
        emit(value)
        raise SystemExit(75 if value['status'] == 'WAIT_NATURAL_PUBLISHER'
                         else 2 if value['status'] in {'NATURAL_ATTEMPT_INCOMPLETE', 'NATURAL_SLOT_START_MISSING'} else 0)
    except Exception as error:
        emit({'status': 'READBACK_INCOMPLETE', 'reasonCode': str(error) if isinstance(error, RuntimeError)
              else type(error).__name__, 'mutationStarted': False, 'runtimeChanged': False})
        raise SystemExit(2)
