"""Fixed OPS-38 projection appended to the OPS-17 inspector. No socket calls."""
from datetime import timedelta
import pwd
from zoneinfo import ZoneInfo

TAIPEI = ZoneInfo('Asia/Taipei')
HISTORY_FROM = datetime(2026, 11, 19, tzinfo=TAIPEI)
HISTORY_END = datetime(2026, 11, 22, tzinfo=TAIPEI)
ATTEMPT_DIR = Path('/var/lib/jcv-imap/runs/attempts')
HISTORY_STATE = Path('/var/lib/jcv-imap-monitor')
ATTEMPT_NAME = re.compile(r'([a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12})-(start|finish|busy)\.json')
EVENT_ID = re.compile(r'imap-s3:[a-f0-9]{32}:\d+')
TOKENS = re.compile(r'[A-Z][A-Z0-9_-]{1,99}')
SAFE_SECONDS = 100


class HistoryWait(RuntimeError):
    pass


def history_window(now, seconds=SAFE_SECONDS, actual_triggers=()):
    now = now.astimezone(TAIPEI)
    if now.minute not in {*range(14, 27), *range(44, 57)}:
        raise HistoryWait('start_outside_window')
    points = [*actual_triggers]
    points += [now.replace(minute=m, second=0, microsecond=0) + timedelta(hours=h)
              for m in (5, 35) for h in (-1, 0, 1)]
    # The brief lists 10:00 for weekends. Keep the evening times guarded daily.
    schedule = [(18, 30), (20, 0), (22, 40)]
    schedule += [(10, 0)] if now.weekday() >= 5 else [(15, 10), (15, 40), (16, 10), (16, 40)]
    points.extend(now.replace(hour=h, minute=m, second=0, microsecond=0) for h, m in schedule)
    if any(-480 <= (point - now).total_seconds() <= 480 + seconds for point in points):
        raise HistoryWait('producer_window')


def history_actual_triggers(snapshot):
    triggers = []
    for name in PRODUCER_UNITS:
        if not name.endswith('.timer'):
            continue
        unit = snapshot['units'][name]
        if unit['LoadState'] == 'not-found':
            continue
        if unit['LoadState'] != 'loaded':
            raise RuntimeError('history_timer_load_state')
        # One D-Bus GetAll samples LastTrigger and both next timers together.
        # busctl get-property with multiple names issues separate requests.
        escaped = re.sub(r'[^A-Za-z0-9]', lambda m: f'_{ord(m[0]):02x}', name)
        code, stdout = command(['/usr/bin/busctl', '--system', '--json=short', 'call',
                                'org.freedesktop.systemd1', '/org/freedesktop/systemd1/unit/' + escaped,
                                'org.freedesktop.DBus.Properties', 'GetAll', 's', 'org.freedesktop.systemd1.Timer'])
        if code != 0:
            raise RuntimeError('history_actual_trigger')
        response = json.loads(stdout)
        if response['type'] != 'a{sv}' or len(response['data']) != 1:
            raise RuntimeError('history_actual_trigger')
        props = response['data'][0]
        rows = [props[key] for key in ('LastTriggerUSec', 'NextElapseUSecRealtime', 'NextElapseUSecMonotonic')]
        if any(prop['type'] != 't' or type(prop['data']) is not int
               or not 0 <= prop['data'] < 1 << 64 for prop in rows):
            raise RuntimeError('history_actual_trigger')
        last, calendar, monotonic = (prop['data'] for prop in rows)
        omit = {0, (1 << 64) - 1}
        for realtime in (last, calendar):
            if realtime not in omit:
                triggers.append(datetime.fromtimestamp(realtime / 1_000_000, timezone.utc))
        if monotonic not in omit:
            wall = datetime.now(timezone.utc)
            clocks = {time.monotonic_ns() // 1000, time.clock_gettime_ns(time.CLOCK_BOOTTIME) // 1000}
            for clock_us in clocks:
                triggers.append(wall + timedelta(microseconds=monotonic - clock_us))
    return triggers


def history_guard(began, snapshot):
    history_window(began, actual_triggers=history_actual_triggers(snapshot))
    # The initial inspection only supplies timer inventory. A producer can
    # start while timer properties are inspected, so read its state again.
    services = units(name for name in PRODUCER_UNITS if name.endswith('.service'))
    for service in services.values():
        if (service.get('ActiveState') not in {'inactive', 'failed'}
                or service.get('MainPID') not in {'', '0', None}
                or service.get('ControlPID') not in {'', '0', None}):
            raise HistoryWait('producer_busy')


def history_time(text):
    if not isinstance(text, str) or not re.fullmatch(
            r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+08:00)', text):
        raise RuntimeError('history_timestamp')
    return datetime.fromisoformat(text.replace('Z', '+00:00'))


def history_json(path, maximum, private_uid=None):
    check_deadline()
    # Check each ancestor to avoid following a substituted producer/state link.
    if any(not stat.S_ISDIR(parent.lstat().st_mode) for parent in path.parents):
        raise RuntimeError('history_directory')
    if private_uid is not None:
        parent = path.parent.lstat()
        if parent.st_uid != private_uid or stat.S_IMODE(parent.st_mode) != 0o700:
            raise RuntimeError('history_private_directory')
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise RuntimeError('history_file')
        if private_uid is not None and (info.st_uid != private_uid or stat.S_IMODE(info.st_mode) != 0o600):
            raise RuntimeError('history_private_file')
        raw = stream.read(maximum + 1)
    if len(raw) > maximum:
        raise RuntimeError('history_size')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise RuntimeError('history_object')
    return value, sha(raw)


def full_slot(local):
    for start, end in [('10:00', '10:30'), ('18:30', '20:00'), ('20:00', '22:40'), ('22:40', '24:00')]:
        if start == '10:00' and local.weekday() < 5:
            continue
        if start <= local.strftime('%H:%M') < end:
            return start
    return None


def project_attempts():
    names = sorted(p.name for p in ATTEMPT_DIR.iterdir())
    if len(names) > 8192 or any(not ATTEMPT_NAME.fullmatch(name) for name in names):
        raise RuntimeError('history_attempt_inventory')
    name_set = set(names)
    results = []
    for name in names:
        aid, phase = ATTEMPT_NAME.fullmatch(name).groups()
        if phase != 'start':
            if phase == 'finish' and f'{aid}-start.json' not in name_set:
                raise RuntimeError('history_orphan_finish')
            continue
        start, start_sha = history_json(ATTEMPT_DIR / name, 4096)
        time = history_time(start.get('startedAt'))
        if (start.get('schema'), start.get('attemptId'), start.get('state')) != ('imap.attempt/v1', aid, 'started'):
            raise RuntimeError('history_attempt_start')
        if type(start.get('scheduled')) is not bool or type(start.get('historicalReplay')) is not bool:
            raise RuntimeError('history_attempt_flags')
        scheduled = start['scheduled'] and not start['historicalReplay']
        finish_sha = None
        report = {'status': 'unfinished'}
        finished_at = None
        filename = f'{aid}-finish.json'
        if filename in name_set:
            finish, finish_sha = history_json(ATTEMPT_DIR / filename, 256 * 1024)
            if ((finish.get('schema'), finish.get('attemptId'), finish.get('state'), finish.get('startedAt')) !=
                    ('imap.attempt/v1', aid, 'finished', start['startedAt'])):
                raise RuntimeError('history_attempt_finish')
            finished_at = finish.get('finishedAt')
            if history_time(finished_at) < time:
                raise RuntimeError('history_attempt_time_order')
            report = finish['report']
            if report.get('attemptId') != aid or report.get('status') not in {
                'STOP', 'NO_EARLY_SESSION', 'EARLY_ALREADY_PUBLISHED', 'PREVIEW_GATES_PASS_NOT_PUBLISHED', 'LOCAL_PUBLISHED'
            }:
                raise RuntimeError('history_report')
        if not scheduled and report['status'] != 'LOCAL_PUBLISHED' and not HISTORY_FROM <= time < HISTORY_END:
            continue
        local = time.astimezone(TAIPEI)
        reason = report.get('reasonCode')
        results.append({'attemptId': aid, 'startedAt': time.isoformat(), 'finishedAt': finished_at,
                        'slot': full_slot(local) if scheduled else None,
                        'scheduled': scheduled, 'status': report['status'],
                        'reasonCode': reason if isinstance(reason, str) and TOKENS.fullmatch(reason) else None,
                        'startSha256': start_sha, 'finishSha256': finish_sha})
    if names != sorted(p.name for p in ATTEMPT_DIR.iterdir()):
        raise HistoryWait('attempt_inventory_changed')
    return sorted(results, key=lambda row: (row['startedAt'], row['attemptId']))


def project_outbox():
    uid = pwd.getpwnam('jcv-imap-monitor').pw_uid
    state, digest = history_json(HISTORY_STATE / 'outbox.json', 16 * 1024 * 1024, uid)
    if state.get('schema') != 'imap.monitor/v1' or not isinstance(state.get('outbox'), list):
        raise RuntimeError('history_outbox_schema')
    events = []
    for event in state['outbox']:
        if event.get('type') not in {'consecutive-stops', 'single-failure', 'attempt-unfinished'}:
            continue
        if not EVENT_ID.fullmatch(event['id']):
            raise RuntimeError('history_event_id')
        row = {key: event[key] for key in ('id', 'type')}
        row['createdAt'] = history_time(event['createdAt']).isoformat()
        for key in ('firstAttemptId', 'attemptId'):
            value = event.get(key)
            if isinstance(value, str) and ATTEMPT_NAME.fullmatch(value + '-start.json'):
                row[key] = value
        text = event.get('text', '')
        reason = re.search(r'^停止 reasonCode：([A-Z][A-Z0-9_-]{1,99}|未記錄)$', text, re.M)
        count = re.search(r'^連續 STOP：([0-9]{1,5}) 次$', text, re.M)
        row.update(reasonCode=reason[1] if reason else None, stopCount=int(count[1]) if count else None)
        events.append(row)
    return {'checkedAt': history_time(state['checkedAt']).isoformat(), 'sha256': digest, 'events': events}


def history_main():
    try:
        began = datetime.now(timezone.utc)
        history_window(began)
        set_deadline(time.monotonic() + SAFE_SECONDS)
        snapshot = inspect()
        history_guard(began, snapshot)
        projected = project_attempts()
        monitor = project_outbox()
        print(json.dumps({'status': 'OPS38_STOP_HISTORY_READ_ONLY', 'at': snapshot['at'],
                          'identity': snapshot['identity'], 'windowFrom': HISTORY_FROM.isoformat(),
                          'windowThroughExclusive': HISTORY_END.isoformat(), 'attempts': projected,
                          'monitor': monitor, 'brokerSocket': snapshot['runtime'].get('/run/jcv-imap-alert/sender.sock'),
                          'monitorSenderFlags': snapshot['units']['jcv-imap-monitor.service']['liveFlagsPresent'],
                          'mutationStarted': False}, ensure_ascii=False, separators=(',', ':')))
    except (HistoryWait, RuntimeError) as error:
        if not isinstance(error, HistoryWait) and str(error) != 'operation_deadline':
            print(json.dumps({'status': 'OPS38_STOP_HISTORY_INCOMPLETE', 'error': type(error).__name__}))
            raise SystemExit(2)
        print(json.dumps({'status': 'WAIT_WINDOW', 'reason': str(error)}))
        raise SystemExit(75)
    except (KeyError, OSError, ValueError, TypeError, AttributeError) as error:
        print(json.dumps({'status': 'OPS38_STOP_HISTORY_INCOMPLETE', 'error': type(error).__name__}))
        raise SystemExit(2)
