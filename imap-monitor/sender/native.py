"""Assistant-only sender change on the JC-106 monitor release."""
POINT = ROOT / 'backups/ops38-sender-jc106-v1'
SOCKET = '/run/jcv-imap-alert/sender.sock'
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


def dropin(unit):
    return SYSTEM / f'{unit}.d' / CANDIDATE_BASENAME


def current_snapshot():
    # P3 owns this unit. Neither its configuration bytes nor its loaded state
    # are a dependency of disabling OPS-38. Probe only the socket contract.
    discover = INSPECT['discover']

    def discover_without_broker(prefix=None):
        names, facts = discover(prefix)
        return (names - {BROKER_UNIT} if prefix is None else names), facts

    INSPECT['discover'] = discover_without_broker
    try:
        snapshot = INSPECT['inspect']()
    finally:
        INSPECT['discover'] = discover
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


def scope(snapshot, allow_applied=False, require_applied=False):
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
                    and config.read_bytes() == CANDIDATE[unit], 'foreign_sender_dropin')
        # A partial activation may have written the file before daemon-reload.
        allowed = [[], [str(config)]] if allow_applied and unit in MONITORS else [[]]
        require(effective in allowed, 'unexpected_effective_dropin')
        if unit in MONITORS:
            directory = config.parent
            if directory.exists() or directory.is_symlink():
                real_directory(directory, 0o755)
                require(set(directory.iterdir()) <= ({config} if allow_applied else set()), 'foreign_dropin_directory')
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


def install_candidate():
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
        atomic(config, CANDIDATE[unit], 0o644)
    snapshot = reload_and_readback('activation', effective_candidate)
    broker_check(snapshot)
    save(POINT, 'activated.json', {'controlSha256': SEAL, 'at': datetime.now(timezone.utc).isoformat(),
                                   'historicalNotReplayed': sum(count for _, count in queues.values())})
    return load(POINT, 'activated.json')


def effective_candidate(snapshot):
    scope(snapshot, allow_applied=True, require_applied=True)
    for unit in MONITORS:
        unit_data = snapshot['units'][unit]
        binds = set()
        for token in unit_data.get('BindReadOnlyPaths', '').split():
            bind = token.removeprefix('-').split(':')
            require(len(bind) == 1 or (len(bind) == 3 and bind[0] == bind[1] and bind[2] == 'rbind'),
                    'unexpected_bind_mapping')
            binds.add(bind[0])
        expected = {'/run/jcv-imap-alert'}
        if unit == MONITORS[0]:
            expected.add('/run/jcv-imap-reader')
        require(unit_data.get('liveFlagsPresent') is True and unit_data.get('ExecStartPreCount') == 1
                and not unit_data.get('senderPathPreflight') and not unit_data.get('namespacePreflight')
                and unit_data.get('TemporaryFileSystem') == '/run:ro'
                and unit_data.get('RestrictAddressFamilies') == 'AF_UNIX'
                and unit_data.get('DropInPaths') == str(dropin(unit))
                and binds == expected, 'sender_effective_scope')


def live_poll_readback(snapshot):
    record = load(POINT, 'activated.json')
    require(record['controlSha256'] == SEAL and not (POINT / 'rolled-back.json').exists(), 'activation_required')
    assert_timers(snapshot)
    pending = {}
    since_at = datetime.fromisoformat(record['at'])
    for name in MONITORS:
        unit = snapshot['units'][name]
        started, finished = unit.get('ExecMainStartTimestamp'), unit.get('ExecMainExitTimestamp')
        if not started or started == 'n/a' or not finished or finished == 'n/a':
            raise WindowWait('wait_for_natural_monitor_poll')
        start = int(run('date', '--date=' + started, '+%s').strip())
        if start <= int(since_at.timestamp()):
            raise WindowWait('wait_for_natural_monitor_poll')
        end = int(run('date', '--date=' + finished, '+%s').strip())
        output = run('journalctl', '--unit=' + name, f'--since=@{start}', f'--until=@{end + 1}',
                     '--no-pager', '-o', 'cat', '-n', '60')
        reports = []
        for line in output.splitlines():
            if line.startswith('{'):
                row = json.loads(line)
                if row.get('status') == 'checked':
                    reports.append(row)
        if not reports:
            raise WindowWait('wait_for_natural_monitor_poll')
        row = reports[-1]
        require(len(reports) == 1 and unit.get('Result') == 'success' and unit.get('ExecMainStatus') in {'0', '2'}
                and row.get('sender') == 'live' and 'reader-unavailable' not in row.get('active', []),
                'live_poll_failed')
        pending[name] = {'notificationPending': row['notificationPending'], 'unconfirmed': row['unconfirmed'],
                         'confirmedBrokerAcceptances': sum(item.get('status') == 'sent' for item in row['delivery'])}
    return pending


def verify_intent():
    intent = load(POINT, 'activation-intent.json')
    require(intent == {'controlSha256': SEAL, 'replayExistingOutbox': False,
                       'createdDropinDirs': [str(dropin(u).parent) for u in MONITORS]}, 'rollback_intent')
    require(not (POINT / 'rolled-back.json').exists() and not (POINT / 'rolled-back.json').is_symlink(),
            'already_rolled_back')


def restore_disabled(snapshot):
    verify_baseline(snapshot)
    scope(snapshot, allow_applied=True)
    verify_intent()
    # Rollback only changes future service invocations. It never changes
    # timer state and does not wait for polls that are already running.
    for unit in MONITORS:
        check_deadline()
        config = dropin(unit)
        if config.exists():
            config.unlink()
        if config.parent.exists():
            config.parent.rmdir()
    reload_and_readback('rollback', scope)
    save(POINT, 'rolled-back.json', {'controlSha256': SEAL})


def staged_record():
    return {'controlSha256': SEAL, 'dropinSha256': {u: INSPECT['sha'](raw) for u, raw in CANDIDATE.items()}}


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
    snapshot = current_snapshot()
    INSPECT['history_guard'](began, snapshot)
    if action in {'inspect', 'backup', 'stage', 'activate'}:
        scope(snapshot)
        assert_timers(snapshot)
        broker_check(snapshot)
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
        MUTATION_STARTED = True
        save(POINT, 'activation-intent.json', {'controlSha256': SEAL, 'replayExistingOutbox': False,
                                              'createdDropinDirs': [str(dropin(u).parent) for u in MONITORS]})
        CUTOVER_STARTED = True
        return 'SENDER_ENABLED_AWAIT_NATURAL_POLL', install_candidate()
    if action == 'verify':
        wait_monitor_idle()
        effective_candidate(snapshot)
        broker_check(snapshot)
        require(queue_backup_status() == 'complete_verified', 'outbox_backup_incomplete')
        return 'SENDER_LIVE_POLL_CONFIRMED', {'reports': live_poll_readback(snapshot)}
    verify_intent()
    scope(snapshot, allow_applied=True)
    backup = queue_backup_status()
    if action == 'rollback-check':
        status = ('SENDER_ROLLBACK_CHECKED_READ_ONLY' if backup == 'complete_verified'
                  else 'SENDER_INTERRUPTED_ACTIVATION_CHECKED_READ_ONLY')
        return status, {'backupStatus': backup}
    MUTATION_STARTED = True
    restore_disabled(snapshot)
    return 'SENDER_DISABLED_RESTORED', {'backupStatus': backup}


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
