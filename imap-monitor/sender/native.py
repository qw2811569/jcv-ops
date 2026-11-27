"""Assistant-only sender change on the JC-106 monitor release."""
import base64

POINT = ROOT / 'backups/ops38-sender-jc106-v1'
SOCKET = '/run/jcv-imap-alert/sender.sock'
BROKER_DIR = '/run/jcv-imap-alert'
BROKER_UNIT = 'jcv-imap-alert-broker.service'
MONITORS = UNITS[1], UNITS[3]
OUTBOXES = STATE, HEARTBEAT
TERMINAL = {'sent', 'mock-sent', 'unconfirmed'}
PENDING = {'pending', 'disabled', 'retry', 'rate_limited', 'dispatching'}
WRITE_ACTIONS = {'backup', 'stage', 'activate', 'rollback'}
CANDIDATE_BASENAME = '90-ops38-sender.conf'
MUTATION_STARTED = False
CUTOVER_STARTED = False
OUTBOX_LIMIT = 16 * 1024 * 1024
WITHHELD = {'preactivation_not_replayed', 'preactivation_delivery_unconfirmed',
            'preactivation_incident_not_replayed', 'incident_time_unproven_not_sent',
            'not_single_stop_local_only'}
TIMER_JOB_HANDOFF_US = 30_000_000
JOURNAL_STDOUT_GRACE_US = 30_000_000


def dropin(unit):
    return SYSTEM / f'{unit}.d' / CANDIDATE_BASENAME


def applied_bytes(unit, cutoff):
    require(type(cutoff) is int and 0 < cutoff < 2**53, 'activation_cutoff')
    return (CANDIDATE[unit].replace(b'@POLICY@', base64.b64encode(POLICY))
            .replace(b'@CUTOFF@', str(cutoff).encode()).replace(b'@MONITOR_SHA@', MONITOR_SHA.encode()))


def current_snapshot():
    # P3 owns this unit. Neither its configuration bytes nor its loaded state
    # are a dependency of disabling OPS-38. Probe only the socket contract.
    discover, metadata = INSPECT['discover'], INSPECT['metadata']

    def discover_without_broker(prefix=None):
        names, facts = discover(prefix)
        return (names - {BROKER_UNIT} if prefix is None else names), facts

    INSPECT['discover'] = discover_without_broker
    # Don't enumerate a directory owned and replaced by P3. Probe the two
    # known paths via lstat after the normal snapshot, without following files.
    INSPECT['metadata'] = lambda path, *args, **kwargs: (
        {'exists': False} if str(path) == BROKER_DIR else metadata(path, *args, **kwargs))
    try:
        snapshot = INSPECT['inspect']()
    finally:
        INSPECT['discover'] = discover
        INSPECT['metadata'] = metadata
    for path in [BROKER_DIR, SOCKET]:
        snapshot['runtime'][path] = metadata(path, hash_regular=False)
    assert_no_user_monitor(snapshot)
    require(snapshot['producerAcl']['exitCode'] == 0 and snapshot['monitorRuntime']['trusted'], 'baseline_probe_failed')
    assert_release()
    return snapshot


def broker_check(snapshot):
    facts = snapshot['runtime']
    path_info, parent = facts.get(SOCKET, {}), facts.get('/run/jcv-imap-alert', {})
    require(path_info.get('type') == 'socket', 'approved_broker_socket_unavailable:install_JP98_first')
    accounts = groups_and_user(create=False)
    gid = accounts['groups']['imap-alert-callers']
    caller = accounts['uid']
    require(path_info['gid'] == gid and path_info['mode'] == '0o660', 'approved_broker_socket_permissions')
    require(parent.get('type') == 'directory' and parent['gid'] == gid and parent['mode'] == '0o750',
            'approved_broker_directory')
    # Only the P3 configuration-only check RPC, with the monitor's credentials.
    # The peer receives no Send action, and the command never prints configuration.
    require(path_info['uid'] == parent['uid'] == pwd.getpwnam('chenkuichen').pw_uid
            and path_info['uid'] != caller, 'broker_socket_owner')
    quick_check = """import json, socket, struct, sys
with socket.socket(socket.AF_UNIX) as sock:
    sock.settimeout(3)
    sock.connect('/run/jcv-imap-alert/sender.sock')
    _, uid, _ = struct.unpack('3i', sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    assert uid == int(sys.argv[1])
    sock.sendall(b'{"action":"check"}\\n')
    with sock.makefile('rb') as reply:
        line = reply.readline(4097)
        assert len(line) < 4097 and line.endswith(b'\\n')
    r = json.loads(line)
    assert r.get('status') == 'ready' and r.get('available') is True
    assert r.get('semantics') == 'configuration_only_no_network'
"""
    try:
        # Use the heartbeat unit's narrower group set; it lacks the reader group.
        run('/usr/bin/setpriv', '--reuid', str(caller), '--regid', str(accounts['gid']),
            '--groups', str(gid), '--no-new-privs', '/usr/bin/python3', '-I', '-B', '-c',
            quick_check, str(path_info['uid']))
    except (RuntimeError, WindowWait):
        raise RuntimeError('approved_broker_check_not_ready') from None


def scoped_temps(directory, expected):
    result = []
    for path in sorted(directory.iterdir()):
        if path == directory / CANDIDATE_BASENAME:
            continue
        require(re.fullmatch(r'\.ops17-[a-z0-9_]{8}', path.name), 'foreign_dropin_directory')
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0 and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) in {0o600, 0o644} and info.st_size <= len(expected)
                and expected.startswith(path.read_bytes()), 'foreign_sender_temp')
        result.append(path)
    return result


def scope(snapshot, allow_applied=False, require_applied=False, cutoff=None):
    """Check the installed base units, effective drop-in set and task-owned bytes."""
    for unit in UNITS:
        path = SYSTEM / unit
        meta = path.lstat()
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == 0 and stat.S_IMODE(meta.st_mode) == 0o644
                and path.read_text() == ASSETS[unit], 'ops17_base_unit_drift:' + unit)
        values = snapshot['units'][unit]
        require(values['FragmentPath'] == str(path), 'effective_fragment_drift')
        effective = values.get('DropInPaths', '').split()
        config = dropin(unit)
        installed = config.exists() or config.is_symlink()
        if require_applied and unit in MONITORS:
            require(installed, 'sender_dropin_missing')
        if installed:
            require(allow_applied and unit in MONITORS, 'unexpected_sender_dropin')
            info = config.lstat()
            require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o644
                    and config.read_bytes() == applied_bytes(unit, cutoff), 'foreign_sender_dropin')
        # A partial activation may have written the file before daemon-reload.
        allowed = [[], [str(config)]] if allow_applied and unit in MONITORS else [[]]
        require(effective in allowed, 'unexpected_effective_dropin')
        if unit in MONITORS:
            directory = config.parent
            if directory.exists() or directory.is_symlink():
                real_directory(directory, 0o755)
                if allow_applied:
                    temps = scoped_temps(directory, applied_bytes(unit, cutoff))
                    require(not require_applied or not temps, 'sender_temp_unexpected')
                else:
                    require(not any(directory.iterdir()), 'foreign_dropin_directory')
    if not allow_applied:
        assert_unit_files()


def wait_monitor_idle():
    for unit in MONITORS:
        if (show(unit, 'ActiveState') in {'active', 'activating', 'deactivating'}
                or show(unit, 'MainPID') not in {'', '0'} or show(unit, 'ControlPID') not in {'', '0'}):
            raise WindowWait('monitor_poll_in_progress')


def assert_timers(snapshot):
    for name in TIMERS:
        row = snapshot['units'][name]
        require(row.get('UnitFileState') == 'enabled' and row.get('ActiveState') == 'active'
                and row.get('NextElapseUSecRealtime') not in {None, '', '0', 'n/a'}, 'monitor_timer_unscheduled')


def baseline(snapshot):
    # A P3 restart may replace its socket inode. Its current identity and the
    # configuration-only check are verified separately before opening sending.
    result = protected(snapshot, stable=True)
    result.pop('sender')
    result.pop('senderSocket')
    result['otherUnits'].pop(BROKER_UNIT, None)
    return result


def verify_baseline(snapshot):
    record = load(POINT, 'backup.json')
    require(record == {'controlSha256': SEAL, 'protected': baseline(snapshot)}, 'backup_baseline_drift')


def preserve_queue(state):
    require(state.get('schema') == 'imap.monitor/v1' and isinstance(state.get('outbox'), list), 'outbox_schema')
    count = 0
    for event in state['outbox']:
        status = event['state']
        require(status in TERMINAL | PENDING, 'unknown_delivery_state')
        if status in PENDING:
            event['state'] = 'unconfirmed'
            event['ops38DeliveryDisposition'] = ('preactivation_delivery_unconfirmed' if status == 'dispatching'
                                                 else 'preactivation_not_replayed')
            count += 1
    state['unconfirmed'] = sum(e['state'] == 'unconfirmed' for e in state['outbox'])
    state['deliveryFault'] = state['unconfirmed'] > 0
    return count


def lock_outboxes():
    fds = []
    try:
        for root in OUTBOXES:
            path = root / 'monitor.flock'
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            fds.append(fd)
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == pwd.getpwnam('jcv-imap-monitor').pw_uid
                    and stat.S_IMODE(info.st_mode) == 0o600, 'monitor_lock_identity')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise WindowWait('monitor_outbox_busy:' + root.name) from None
        return fds
    except BaseException:
        for fd in fds:
            os.close(fd)
        raise


def atomic_state(path, state, uid, gid):
    """Preserve the monitor UID/GID before the replacement becomes visible."""
    raw = (json.dumps(state, ensure_ascii=False, separators=(',', ':')) + '\n').encode()
    require(len(raw) <= OUTBOX_LIMIT, 'outbox_limit')
    fd, target = tempfile.mkstemp(prefix='.ops38-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            os.fchown(stream.fileno(), uid, gid)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        check_deadline()
        os.replace(target, path)
        dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(target):
            os.unlink(target)


def read_outbox_file(path, *, uid, gid):
    check_deadline()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NOATIME', 0) | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_gid == gid
                and stat.S_IMODE(info.st_mode) == 0o600 and info.st_size <= OUTBOX_LIMIT, 'outbox_file_identity')
        raw = stream.read(OUTBOX_LIMIT + 1)
    require(len(raw) == info.st_size <= OUTBOX_LIMIT, 'outbox_size')
    check_deadline()
    return raw, {'uid': info.st_uid, 'gid': info.st_gid, 'mode': '0600',
                 'inode': info.st_ino, 'size': len(raw), 'sha256': INSPECT['sha'](raw)}


def queue_backup_status():
    marker = POINT / 'queues-backed-up.json'
    if not marker.exists() and not marker.is_symlink():
        require(not (POINT / 'activated.json').exists()
                and all(not dropin(u).exists() and not dropin(u).is_symlink() for u in MONITORS),
                'backup_missing_after_cutover')
        return 'interrupted_before_outbox_replacement'
    rows = load(POINT, marker.name)
    require(set(rows) == {root.name for root in OUTBOXES}, 'outbox_backup_set')
    for key, expected in rows.items():
        _, saved = read_outbox_file(POINT / (key + '-outbox.original'), uid=0, gid=0)
        require(all(saved[field] == expected[field] for field in ['size', 'sha256']), 'outbox_backup_drift')
    return 'complete_verified'


def preactivation_queues():
    account = pwd.getpwnam('jcv-imap-monitor')
    queues, rows = {}, {}
    for root in OUTBOXES:
        directory = root.lstat()
        require(stat.S_ISDIR(directory.st_mode) and directory.st_uid == account.pw_uid
                and directory.st_gid == account.pw_gid and stat.S_IMODE(directory.st_mode) == 0o700,
                'outbox_directory_identity')
        path = root / 'outbox.json'
        raw, rows[root.name] = read_outbox_file(path, uid=account.pw_uid, gid=account.pw_gid)
        backup = POINT / (root.name + '-outbox.original')
        require(not backup.exists() and not backup.is_symlink(), 'outbox_backup_exists')
        atomic(backup, raw)
        state = json.loads(raw)
        queues[path] = (state, preserve_queue(state))
    save(POINT, 'queues-backed-up.json', rows)
    require(queue_backup_status() == 'complete_verified', 'outbox_backup_incomplete')
    return account, queues


def reload_and_readback(phase, check_config):
    # A timed-out client does not cancel PID1's reload. Always treat it as an
    # uncertain write; rollback reloads again after removing candidate files.
    try:
        run('systemctl', 'daemon-reload')
    except WindowWait:
        raise RuntimeError(phase + '_reload_timeout') from None
    try:
        snapshot = current_snapshot()
        check_config(snapshot)
        verify_baseline(snapshot)
        assert_timers(snapshot)
    except WindowWait:
        raise RuntimeError(phase + '_readback_timeout') from None
    return snapshot


def install_candidate(cutoff):
    # The caller holds both monitor.flock files through cutover and recovery.
    # A conflicting poll skips its turn; both timers stay scheduled.
    account, queues = preactivation_queues()
    for path, (state, count) in queues.items():
        if count:
            atomic_state(path, state, account.pw_uid, account.pw_gid)
    for unit in MONITORS:
        config = dropin(unit)
        real_directory(config.parent, 0o755, create=True)
        require(not config.exists() and not config.is_symlink(), 'sender_dropin_exists')
        atomic(config, applied_bytes(unit, cutoff), 0o644)
    snapshot = reload_and_readback('activation', lambda snap: effective_candidate(snap, cutoff))
    broker_check(snapshot)
    save(POINT, 'activated.json', {'controlSha256': SEAL, 'at': datetime.now(timezone.utc).isoformat(),
                                   'incidentCutoffUnixMs': cutoff,
                                   'historicalNotReplayed': sum(count for _, count in queues.values())})
    return load(POINT, 'activated.json')


def effective_candidate(snapshot, cutoff):
    scope(snapshot, allow_applied=True, require_applied=True, cutoff=cutoff)
    for unit in MONITORS:
        unit_data = snapshot['units'][unit]
        binds = set()
        for token in unit_data.get('BindReadOnlyPaths', '').split():
            flag = '-' if token.startswith('-') else ''
            bind = token.removeprefix('-').split(':')
            require(len(bind) == 1 or (len(bind) == 3 and bind[0] == bind[1] and bind[2] == 'rbind'),
                    'unexpected_bind_mapping')
            binds.add(flag + bind[0])
        expected = {'-' + BROKER_DIR}
        if unit == MONITORS[0]:
            expected.add('/run/jcv-imap-reader')
        empty_preflight = (unit_data.get('ExecStartPreCount') == 0 or
                           unit_data.get('ExecStartPreCount') == 1
                           and unit_data.get('ExecStartPreAllSha256') == INSPECT['sha'](b''))
        require(unit_data.get('liveFlagsPresent') is True and empty_preflight
                and not unit_data.get('senderPathPreflight') and not unit_data.get('namespacePreflight')
                and unit_data.get('TemporaryFileSystem') == '/run:ro'
                and unit_data.get('RestrictAddressFamilies') == 'AF_UNIX'
                and unit_data.get('DropInPaths') == str(dropin(unit))
                and binds == expected, 'sender_effective_scope')


def queue_delivery(root, cutoff, poll_id):
    account = pwd.getpwnam('jcv-imap-monitor')
    raw, _ = read_outbox_file(root / 'outbox.json', uid=account.pw_uid, gid=account.pw_gid)
    state = json.loads(raw)
    require(state.get('schema') == 'imap.monitor/v1' and isinstance(state.get('outbox'), list), 'outbox_schema')
    require(state.get('ops49PollId') == poll_id, 'journal_outbox_poll_mismatch')
    counts = {'historicalHeld': 0, 'timeUnprovenHeld': 0, 'outOfScopeHeld': 0, 'newUnconfirmed': 0,
              'newPending': 0, 'newSent': 0}
    for event in state['outbox']:
        status, mark = event['state'], event.get('ops38DeliveryDisposition')
        require(status in PENDING | TERMINAL and (mark is None or mark in WITHHELD), 'unknown_delivery_state')
        if mark is not None:
            require(status == 'unconfirmed', 'withheld_state_drift')
        created = datetime.fromisoformat(event['createdAt'].replace('Z', '+00:00'))
        require(created.tzinfo is not None, 'outbox_created_time')
        if created.timestamp() * 1000 <= cutoff or (mark and mark.startswith('preactivation_')):
            counts['historicalHeld'] += status == 'unconfirmed'
        elif mark == 'incident_time_unproven_not_sent':
            counts['timeUnprovenHeld'] += 1
        elif mark == 'not_single_stop_local_only':
            counts['outOfScopeHeld'] += 1
        elif status == 'unconfirmed' or status == 'dispatching':
            counts['newUnconfirmed'] += 1
        elif status == 'sent':
            counts['newSent'] += 1
        else:
            counts['newPending'] += 1
    return counts


def timer_triggers():
    result = {}
    for timer in TIMERS:
        escaped = re.sub(r'[^A-Za-z0-9]', lambda m: f'_{ord(m[0]):02x}', timer)
        row = json.loads(run('/usr/bin/busctl', '--system', '--json=short', 'call',
                             'org.freedesktop.systemd1', '/org/freedesktop/systemd1/unit/' + escaped,
                             'org.freedesktop.DBus.Properties', 'GetAll', 's', 'org.freedesktop.systemd1.Timer'))
        require(row['type'] == 'a{sv}' and len(row['data']) == 1, 'timer_trigger_unavailable')
        values = []
        for key in ('LastTriggerUSec', 'LastTriggerUSecMonotonic'):
            prop = row['data'][0][key]
            require(prop['type'] == 't' and type(prop['data']) is int and 0 <= prop['data'] < (1 << 64) - 1,
                    'timer_trigger_unavailable')
            values.append(prop['data'])
        result[timer] = tuple(values)
    return result


def scheduled_poll_report(unit, trigger, exec_start, exec_end):
    # OPS-42: v249 has no authoritative historical timer source. Restrict to
    # this boot and bind the first PID 1 start job after BOTH trigger clocks.
    wall, mono = trigger
    output = run('journalctl', '--unit=' + unit, '--no-pager', '-b', '-o', 'json',
                 '--since=@' + str(wall // 1_000_000))
    rows = [json.loads(line) for line in output.splitlines()]
    rows = [row for row in rows if int(row['__REALTIME_TIMESTAMP']) > wall
            and int(row['__MONOTONIC_TIMESTAMP']) > mono]
    manager = [row for row in rows if row.get('_PID') == '1' and row.get('UNIT') == unit]
    # A dependency failure can be a completion with no start and no ExecMain
    # update. Do not scan onward for a later (possibly manual) successful job.
    require(not any(row.get('JOB_RESULT') not in {None, 'done'}
                    or row.get('UNIT_RESULT') not in {None, 'success'} for row in manager),
            'scheduled_monitor_job_failed:' + unit)
    jobs = [row for row in manager if row.get('JOB_TYPE') == 'start' or row.get('JOB_RESULT') is not None]
    if len(jobs) < 2:
        raise WindowWait('wait_for_scheduled_monitor_job')
    begin, end = jobs[:2]
    require(len(jobs) == 2 and begin.get('JOB_TYPE') == end.get('JOB_TYPE') == 'start'
            and begin.get('JOB_ID') and end.get('JOB_ID') == begin['JOB_ID']
            and 'JOB_RESULT' not in begin and end.get('JOB_RESULT') == 'done'
            and int(begin['__MONOTONIC_TIMESTAMP']) - mono <= TIMER_JOB_HANDOFF_US,
            'scheduled_monitor_job_unproven:' + unit)
    lo, hi = (int(item['__MONOTONIC_TIMESTAMP']) for item in (begin, end))
    require(exec_start is not None and exec_end is not None and lo <= hi
            and int(begin['__REALTIME_TIMESTAMP']) // 1_000_000 <= exec_start <= exec_end
            <= int(end['__REALTIME_TIMESTAMP']) // 1_000_000,
            'scheduled_monitor_exec_mismatch:' + unit)
    invocation = end.get('INVOCATION_ID') or begin.get('INVOCATION_ID')
    reports = []
    for row in rows:
        if row.get('_SYSTEMD_UNIT') != unit or not isinstance(row.get('MESSAGE'), str):
            continue
        stamp = int(row['__MONOTONIC_TIMESTAMP'])
        source = row.get('_SYSTEMD_INVOCATION_ID')
        if (invocation and source and source != invocation
                or not (lo <= stamp <= hi or hi < stamp <= hi + JOURNAL_STDOUT_GRACE_US
                        and invocation and source == invocation)):
            continue
        if row['MESSAGE'].startswith('{'):
            report = json.loads(row['MESSAGE'])
            if report.get('status') == 'checked':
                reports.append(report)
    if not reports:
        raise WindowWait('wait_for_scheduled_monitor_journal')
    require(len(reports) == 1, 'scheduled_monitor_journal_ambiguous:' + unit)
    return reports[0]


def live_poll_readback(snapshot, cutoff, triggers):
    record = load(POINT, 'activated.json')
    require(record['controlSha256'] == SEAL and record['incidentCutoffUnixMs'] == cutoff, 'activation_required')
    assert_timers(snapshot)
    pending = {}
    since_at = datetime.fromisoformat(record['at'])
    for name, timer, root in zip(MONITORS, TIMERS, OUTBOXES):
        unit = snapshot['units'][name]
        trigger = triggers[timer]
        if not all(trigger) or trigger[0] <= int(since_at.timestamp() * 1_000_000):
            raise WindowWait('wait_for_natural_monitor_poll')
        started, finished = unit.get('ExecMainStartTimestamp'), unit.get('ExecMainExitTimestamp')
        start = int(run('date', '--date=' + started, '+%s').strip()) if started not in {None, '', 'n/a'} else None
        require(unit.get('Result') == 'success' and unit.get('ExecMainStatus') in {'0', '2'},
                'live_poll_failed:' + name)
        end = int(run('date', '--date=' + finished, '+%s').strip()) if finished not in {None, '', 'n/a'} else None
        row = scheduled_poll_report(name, trigger, start, end)
        poll_id = row.get('ops49PollId')
        require(row.get('sender') == 'live' and 'reader-unavailable' not in row.get('active', [])
                and isinstance(poll_id, str) and re.fullmatch(r'[0-9a-f-]{36}', poll_id),
                'live_poll_failed')
        pending[name] = queue_delivery(root, cutoff, poll_id)
        pending[name]['latestPollUnconfirmed'] = sum(item.get('status') == 'unconfirmed' for item in row['delivery'])
    return pending


def poll_identity(units):
    fields = ('ActiveState', 'SubState', 'MainPID', 'ControlPID', 'Result', 'ExecMainCode',
              'ExecMainStatus', 'ExecMainStartTimestamp', 'ExecMainExitTimestamp')
    identities = {}
    for name in MONITORS:
        unit = units[name]
        if (unit['ActiveState'] not in {'inactive', 'failed'}
                or any(unit[key] != '0' for key in ('MainPID', 'ControlPID'))):
            raise WindowWait('monitor_poll_in_progress')
        identities[name] = tuple(unit.get(key) for key in fields)
    return identities


def verify_live(began, fds):
    wait_monitor_idle()
    fds.extend(lock_outboxes())
    # Only use snapshots taken after both locks. systemd can still launch a
    # poll that fails before reaching flock, so confirm the readback did not
    # race an invocation while we inspected the journal and queue.
    triggers = timer_triggers()
    snapshot = current_snapshot()
    before = poll_identity(snapshot['units'])
    INSPECT['history_guard'](began, snapshot)
    real_directory(POINT, 0o700)
    verify_baseline(snapshot)
    cutoff = verify_intent()
    effective_candidate(snapshot, cutoff)
    require(queue_backup_status() == 'complete_verified', 'outbox_backup_incomplete')
    reports = live_poll_readback(snapshot, cutoff, triggers)
    try:
        broker_check(snapshot)
    except RuntimeError:
        ready = False
    else:
        ready = True
    if poll_identity(INSPECT['units'](MONITORS)) != before or timer_triggers() != triggers:
        raise WindowWait('monitor_poll_changed_during_verify')
    return verification_status(reports, ready), {'reports': reports, 'brokerReady': ready}


def verify_intent():
    intent = load(POINT, 'activation-intent.json')
    cutoff = intent.get('incidentCutoffUnixMs')
    require(intent == {'controlSha256': SEAL, 'replayExistingOutbox': False,
                       'incidentCutoffUnixMs': cutoff,
                       'createdDropinDirs': [str(dropin(u).parent) for u in MONITORS]}, 'rollback_intent')
    require(type(cutoff) is int and 0 < cutoff < 2**53, 'activation_cutoff')
    require(not (POINT / 'rolled-back.json').exists() and not (POINT / 'rolled-back.json').is_symlink(),
            'already_rolled_back')
    return cutoff


def restore_disabled(snapshot):
    verify_baseline(snapshot)
    cutoff = verify_intent()
    scope(snapshot, allow_applied=True, cutoff=cutoff)
    # Rollback only changes future service invocations. It never changes
    # timer state and does not wait for polls that are already running.
    for unit in MONITORS:
        check_deadline()
        config = dropin(unit)
        if config.exists():
            config.unlink()
        if config.parent.exists():
            for temporary in scoped_temps(config.parent, applied_bytes(unit, cutoff)):
                temporary.unlink()
            config.parent.rmdir()
    reload_and_readback('rollback', scope)
    save(POINT, 'rolled-back.json', {'controlSha256': SEAL})


def staged_record():
    return {'controlSha256': SEAL, 'policySha256': INSPECT['sha'](POLICY),
            'dropinTemplateSha256': {u: INSPECT['sha'](raw) for u, raw in CANDIDATE.items()}}


def candidate_missing():
    missing = []
    for unit, raw in CANDIDATE.items():
        path = POINT / (unit + '.conf')
        try:
            info = path.lstat()
        except FileNotFoundError:
            missing.append((path, raw))
            continue
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o600
                and path.read_bytes() == raw, 'staged_candidate_drift:' + unit)
    return missing


def stage_candidate():
    global MUTATION_STARTED
    missing = candidate_missing()
    marker = POINT / 'staged.json'
    if marker.exists() or marker.is_symlink():
        require(load(POINT, marker.name) == staged_record() and not missing, 'staged_receipt_drift')
        return
    for path, raw in missing:
        check_deadline()
        MUTATION_STARTED = True
        atomic(path, raw)
    check_deadline()
    MUTATION_STARTED = True
    save(POINT, marker.name, staged_record())


def apply(action, began, fds):
    global MUTATION_STARTED, CUTOVER_STARTED
    if action == 'verify':
        # Check host identity before opening the lock paths; don't read unit
        # status or journal for verdict until the locks are held.
        INSPECT['identity']()
        return verify_live(began, fds)
    snapshot = current_snapshot()
    INSPECT['history_guard'](began, snapshot)
    if action in {'inspect', 'backup', 'stage', 'activate'}:
        scope(snapshot)
        assert_timers(snapshot)
        broker_check(snapshot)
        require(run(INSPECT['MONITOR_NODE'], '--input-type=module', '-e',
                    "import {register} from 'node:module'; if(typeof register!=='function')process.exit(1);") == '',
                'monitor_node_loader_unavailable')
    if action == 'inspect':
        return 'SENDER_PREFLIGHT_READ_ONLY', {}
    if action == 'backup':
        real_directory(POINT.parent, 0o755)
        require(not POINT.exists() and not POINT.is_symlink(), 'sender_restore_point_exists')
        MUTATION_STARTED = True
        POINT.mkdir(mode=0o700)
        save(POINT, 'backup.json', {'controlSha256': SEAL, 'protected': baseline(snapshot)})
        return 'SENDER_BASELINE_BACKED_UP', {}
    real_directory(POINT, 0o700)
    verify_baseline(snapshot)
    if action == 'stage':
        stage_candidate()
        return 'SENDER_CANDIDATE_STAGED', {}
    if action == 'activate':
        require(load(POINT, 'staged.json') == staged_record() and not candidate_missing(),
                'stage_required')
        wait_monitor_idle()
        require(not (POINT / 'activation-intent.json').exists(), 'activation_intent_exists_recovery_required')
        # Lock both outboxes before recording intent. If a poll owns either
        # lock the mutation has not started and the Assistant can retry.
        fds.extend(lock_outboxes())
        cutoff = time.time_ns() // 1_000_000
        MUTATION_STARTED = True
        save(POINT, 'activation-intent.json', {'controlSha256': SEAL, 'replayExistingOutbox': False,
                                              'incidentCutoffUnixMs': cutoff,
                                              'createdDropinDirs': [str(dropin(u).parent) for u in MONITORS]})
        CUTOVER_STARTED = True
        return 'SENDER_ENABLED_AWAIT_NATURAL_POLL', install_candidate(cutoff)
    cutoff = verify_intent()
    scope(snapshot, allow_applied=True, cutoff=cutoff)
    backup = queue_backup_status()
    if action == 'rollback-check':
        status = ('SENDER_ROLLBACK_CHECKED_READ_ONLY' if backup == 'complete_verified'
                  else 'SENDER_INTERRUPTED_ACTIVATION_CHECKED_READ_ONLY')
        return status, {'backupStatus': backup}
    MUTATION_STARTED = True
    restore_disabled(snapshot)
    return 'SENDER_DISABLED_RESTORED', {'backupStatus': backup}


def verification_status(reports, broker_ready):
    if any(row['newUnconfirmed'] or row['latestPollUnconfirmed'] for row in reports.values()):
        return 'SENDER_NEW_DELIVERY_UNCONFIRMED'
    if not broker_ready or any(row['newPending'] for row in reports.values()):
        return 'SENDER_NEW_DELIVERY_PENDING'
    return 'SENDER_LIVE_POLL_CONFIRMED'


def sender_main(action):
    global OPERATION_DEADLINE, MUTATION_STARTED, CUTOVER_STARTED
    fds = []
    MUTATION_STARTED = CUTOVER_STARTED = False
    recovery = None
    try:
        began = datetime.now(timezone.utc)
        INSPECT['history_window'](began)
        OPERATION_DEADLINE = time.monotonic() + 95
        INSPECT['set_deadline'](OPERATION_DEADLINE)
        INSPECT['WindowWait'] = WindowWait
        if action in WRITE_ACTIONS:
            # Keep OPS-17's producer/timer/lock gate with the shorter OPS-38 bound.
            _, fds = operational_guard('stage')
        final_deadline = OPERATION_DEADLINE
        if action == 'activate':
            OPERATION_DEADLINE -= 25
            INSPECT['set_deadline'](OPERATION_DEADLINE)
        try:
            status, detail = apply(action, began, fds)
        except Exception:
            if CUTOVER_STARTED:
                OPERATION_DEADLINE = final_deadline
                INSPECT['set_deadline'](OPERATION_DEADLINE)
                try:
                    restore_disabled(current_snapshot())
                except Exception:
                    recovery = 'rollback_check_required'
                else:
                    recovery = 'disabled_monitor_restored'
            raise
        print(json.dumps({'status': status, 'restorePoint': str(POINT),
                          'mutationStarted': MUTATION_STARTED, **detail}, separators=(',', ':')))
        if status == 'SENDER_NEW_DELIVERY_UNCONFIRMED':
            raise SystemExit(2)
        if status == 'SENDER_NEW_DELIVERY_PENDING':
            raise SystemExit(3)
    except (INSPECT['HistoryWait'], WindowWait, BlockingIOError) as error:
        if not MUTATION_STARTED:
            print(json.dumps({'status': 'WAIT_WINDOW', 'reason': str(error), 'mutationStarted': False}))
            raise SystemExit(75)
        print(json.dumps({'status': 'STOP', 'reason': str(error), 'mutationStarted': True,
                          'recovery': recovery}))
        raise SystemExit(2)
    except Exception as error:
        print(json.dumps({'status': 'STOP', 'reason': str(error) if isinstance(error, RuntimeError) else type(error).__name__,
                          'mutationStarted': MUTATION_STARTED, 'recovery': recovery}))
        raise SystemExit(2)
    finally:
        for fd in fds:
            os.close(fd)
