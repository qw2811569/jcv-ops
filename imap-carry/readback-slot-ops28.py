"""Read one OPS-28 full publisher slot using the sealed read-only transport."""
import argparse
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import uuid

SLOT_SOURCE = 'imap-carry/readback-slot-ops28.py'
SLOT_THROUGH = {'18:30': '20:00', '20:00': '22:40', '22:40': '00:00'}
ATTEMPT_ID = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')
ATTEMPT_TIMESTAMP = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?'
                               r'(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)', re.ASCII)
REPORT_STATUSES = {'STOP', 'NO_EARLY_SESSION', 'EARLY_ALREADY_PUBLISHED',
                   'PREVIEW_GATES_PASS_NOT_PUBLISHED', 'LOCAL_PUBLISHED'}


def attempt_instant(value):
    require(isinstance(value, str) and ATTEMPT_TIMESTAMP.fullmatch(value), 'slot_attempt_timestamp')
    try:
        return instant(value)
    except (ValueError, OverflowError) as error:
        raise RuntimeError('slot_attempt_timestamp') from error


def slot_bounds(activated_at, slot):
    day = activated_at.astimezone(ZoneInfo('Asia/Taipei')).date()
    lower = instant(f'{day}T{slot}:00+08:00')
    until = SLOT_THROUGH[slot]
    if until == '00:00':
        day += timedelta(days=1)
    return lower, instant(f'{day}T{until}:00+08:00')


def journal_attempt_ids(rows):
    require(len(rows) < 10000, 'journal_truncated')
    streams = {}
    for row in rows:
        invocation, message = row.get('_SYSTEMD_INVOCATION_ID'), row.get('MESSAGE')
        if isinstance(invocation, str) and re.fullmatch('[a-f0-9]{32}', invocation) and isinstance(message, str):
            streams.setdefault((invocation, row.get('_STREAM_ID')), []).append(message)
    ids = set()
    for messages in streams.values():
        for value, _ in decoded_stream_reports(messages):
            if 'attemptId' in value:
                aid = value['attemptId']
                require(isinstance(aid, str) and ATTEMPT_ID.fullmatch(aid), 'slot_journal_attempt_id')
                ids.add(aid)
    return sorted(ids)


def read_attempt_pair(aid):
    directory = DATA / 'runs/attempts'
    start_path, finish_path = (directory / f'{aid}-{phase}.json' for phase in ('start', 'finish'))
    try:
        start_raw, finish_raw = read(start_path), read(finish_path)
        start, finish = json.loads(start_raw), json.loads(finish_raw)
    except FileNotFoundError as error:
        raise RuntimeError('slot_attempt_pair_missing') from error
    except ValueError as error:
        raise RuntimeError('slot_attempt_json') from error
    require(isinstance(start, dict) and start.get('schema') == 'imap.attempt/v1'
            and start.get('attemptId') == aid and start.get('state') == 'started'
            and isinstance(start.get('scheduled'), bool) and isinstance(start.get('historicalReplay'), bool),
            'slot_start_identity')
    require(isinstance(finish, dict) and finish.get('schema') == 'imap.attempt/v1'
            and finish.get('attemptId') == aid and finish.get('state') == 'finished', 'slot_finish_identity')
    report = finish.get('report')
    require(isinstance(report, dict) and report.get('attemptId') == aid
            and isinstance(report.get('status'), str) and report['status'] in REPORT_STATUSES, 'slot_report_identity')
    if report['status'] == 'STOP':
        require(isinstance(report.get('reasonCode'), str) and isinstance(report.get('stopDetail'), dict), 'slot_stop_detail')
    started = attempt_instant(start.get('startedAt'))
    finished = attempt_instant(finish.get('finishedAt'))
    require(start['startedAt'] == finish.get('startedAt') and started <= finished, 'slot_attempt_pair_time')
    return {'started': started, 'finished': finished, 'startPath': start_path, 'startRaw': start_raw, 'start': start,
            'finishPath': finish_path, 'finishRaw': finish_raw, 'finish': finish}


def slot_readback(point, slot, context):
    context['identity'] = identity()
    if not readback_services_idle(units(), 'readback'):
        return 'WAIT_WINDOW', 'readback_service_busy', 75
    require(point.parent == ROOT / 'backups' and re.fullmatch(TASK + '-[A-Za-z0-9+_-]+', point.name), 'point_path')
    meta = point.lstat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == 0 and stat.S_IMODE(meta.st_mode) == 0o700, 'point_owner')
    activated = json.loads(read(point / 'activated.json'))
    require(activated['candidate'] == NEW and activated['status'] == 'ACTIVATED_POLICY_PRESERVED', 'install_receipt')
    activated_at = attempt_instant(activated['at'])
    lower, upper = slot_bounds(activated_at, slot)
    context.update(slotFrom=lower.isoformat(), slotThroughExclusive=upper.isoformat(), installedAt=activated['at'])
    if datetime.now(timezone.utc) < lower:
        return 'WAIT_NATURAL_PUBLISHER', None, 75

    # journalctl's --until is inclusive. Keep the next slot out even at its first microsecond.
    through = upper - timedelta(microseconds=1)
    time_format = '%Y-%m-%d %H:%M:%S.%f UTC'
    journal = command(['journalctl', '-u', 'jcv-imap.service', '--since', lower.strftime(time_format),
                       '--until', through.strftime(time_format), '--no-pager', '--output=json', '-n', '10000'], timeout=30)
    context['journalWindow'] = {'from': lower.isoformat(), 'through': through.isoformat()}
    rows = [json.loads(line) for line in journal.splitlines()]
    selected = None
    # Use the bounded journal as the index. A file from another slot has no influence without a report here.
    for aid in journal_attempt_ids(rows):
        context['evidenceAttemptId'] = aid
        attempt = read_attempt_pair(aid)
        report = attempt['finish']['report']
        ids, matches = journal_binding(rows, report)
        if not max(lower, activated_at) <= attempt['started'] < upper or not attempt['start']['scheduled']:
            continue
        require(attempt['finished'] < upper and attempt['start']['historicalReplay'] is False, 'slot_attempt_scope')
        require(selected is None, 'slot_scheduled_attempts_ambiguous')
        selected = attempt, report, ids, matches
    context.pop('evidenceAttemptId', None)
    if selected is None:
        return 'READBACK_INCOMPLETE', 'slot_journal_attempt_unproven', 2
    attempt, report, ids, matches = selected
    detail = report.get('stopDetail') or {}
    context.update(attempt={**attempt_summary(attempt), 'releaseId': report.get('releaseId'),
                            'message': report.get('message'),
                            'stopDetail': {key: detail.get(key) for key in
                                           ['code', 'gate', 'step', 'affectedStockCodes', 'subcase', 'message']}},
                   scheduled=True, journalInvocation=ids, matchedJournalMessages=matches)
    status = 'NATURAL_ATTEMPT_STOP_RECORDED' if report['status'] == 'STOP' else 'NATURAL_ATTEMPT_RECORDED'
    return status, None, 0


def main(options, _deadline):
    slot = options.get('slotLocal')
    context = {'readbackPhase': 'full', 'slotLocal': slot, 'mutationStarted': False, 'runtimeChanged': False}
    try:
        require(options.get('action') == 'readback' and options.get('phase') == 'full'
                and isinstance(slot, str) and slot in SLOT_THROUGH, 'readback_slot_scope')
        status, reason, code = slot_readback(Path(options['restore_point']), slot, context)
    except Exception as error:
        status, reason, code = 'READBACK_INCOMPLETE', str(error) if isinstance(error, RuntimeError) else type(error).__name__, 2
    emit({'status': status, **context, 'reasonCode': reason})
    return code


def slot_source(transport, source):
    return transport.native_source(source, 'readback') + b'\n' + source[SLOT_SOURCE]


def outer_perform(transport, args, directory, row):
    transport.require(os.uname().nodename.split('.')[0] == 'jcv-code-dev', 'development_host_required')
    transport.require(re.fullmatch(transport.POINT, args.restore_point), 'restore_point_scope')
    transport.SOURCES |= {SLOT_SOURCE}
    source = transport.sources(args.control_manifest, args.expected_control_sha)
    native = slot_source(transport, source)
    ssh = {'__name__': 'ops28_verified_ssh', '__file__': str(transport.REPO / transport.SSH)}
    exec(compile(source[transport.SSH], ssh['__file__'], 'exec'), ssh)
    options = {'action': 'readback', 'restore_point': args.restore_point, 'phase': 'full', 'slotLocal': args.slot_local}
    argv = ssh['ssh_command'](native, json.dumps(options).encode(), None)
    row.update(restorePoint=args.restore_point, controlManifestSha256=args.expected_control_sha,
               sourceSha256=transport.sha(native))
    if args.dry_run:
        row.update(status='PREPARED_NOT_DISPATCHED', payloadBytes=0)
        return 0
    row['sharedContext'] = ssh['shared_check'](directory)
    row.update(sshDispatched=True, mutationStarted=None)
    try:
        result = subprocess.run(argv, input=b'', capture_output=True, timeout=240)
        out, err, code = result.stdout, result.stderr, result.returncode
    except subprocess.TimeoutExpired as error:
        out, err, code = error.stdout or b'', error.stderr or b'', 124
    transport.write(directory / 'stdout.txt', out)
    transport.write(directory / 'stderr.txt', err)
    row.update(sshExitCode=code, stdoutSha256=transport.sha(out), stderrSha256=transport.sha(err))
    value = json.loads(out)
    expected = {0: {'NATURAL_ATTEMPT_STOP_RECORDED', 'NATURAL_ATTEMPT_RECORDED'},
                75: {'WAIT_WINDOW', 'WAIT_NATURAL_PUBLISHER'},
                2: {'READBACK_INCOMPLETE'}}
    transport.require(value.get('mutationStarted') is False and value.get('runtimeChanged') is False
                      and value.get('slotLocal') == args.slot_local and value.get('readbackPhase') == 'full'
                      and value['status'] in expected.get(code, set()), 'native_result_uncertain')
    row.update(status='REMOTE_RESULT_RECORDED', nativeStatus=value['status'],
               mutationStarted=False, reasonCode=value.get('reasonCode'))
    return code


def outer_main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--slot-local', choices=SLOT_THROUGH, required=True,
                        help='Asia/Taipei time on the OPS-28 activation date')
    parser.add_argument('--control-manifest', type=Path, required=True)
    parser.add_argument('--expected-control-sha', required=True)
    parser.add_argument('--restore-point', required=True)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    legacy = Path(__file__).resolve().with_name('outer-operate-ops28.py')
    spec = importlib.util.spec_from_file_location('ops28_transport', legacy)
    transport = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(transport)
    parent = transport.REPO / '.tmp/ops28-dry-runs' if args.dry_run else transport.RECEIPTS
    parent.mkdir(mode=0o700, parents=args.dry_run, exist_ok=True)
    transport.require(parent.resolve(strict=True) == parent and parent.stat().st_uid == os.geteuid()
                      and parent.stat().st_mode & 0o777 == 0o700, 'private_receipt_root')
    directory = parent / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(mode=0o700)
    row = {'action': 'readback', 'readbackPhase': 'full', 'slotLocal': args.slot_local, 'directory': str(directory),
           'sshDispatched': False, 'mutationStarted': False}
    try:
        code = outer_perform(transport, args, directory, row)
    except Exception as error:
        row.update(status='REMOTE_RESULT_UNCERTAIN' if row['sshDispatched'] else 'STOP_NO_CHANGE',
                   reasonCode=str(error) if isinstance(error, RuntimeError) else type(error).__name__)
        code = 2
    transport.record(directory / 'transport.json', row)
    print(json.dumps(row, ensure_ascii=False))
    return code


if __name__ == '__main__':
    raise SystemExit(outer_main())
