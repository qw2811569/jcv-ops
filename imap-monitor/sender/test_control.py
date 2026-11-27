"""OPS-38 local control tests. Do not run the compiled remote wrapper."""
from datetime import datetime
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
OPERATE = {'__file__': str(HERE / 'operate.py'), '__name__': 'ops38_test_operate'}
exec(compile((HERE / 'operate.py').read_bytes(), 'operate.py', 'exec'), OPERATE)
FILES = OPERATE['source_bytes']()
INSPECT = {'__name__': 'ops38_test_inspect'}
exec(compile(FILES['inspect.py'] + b'\n' + FILES['stop-history.py'], 'inspect.py', 'exec'), INSPECT)
CONTROL = {'__name__': 'ops38_test_control', 'INSPECT': INSPECT, 'POLICY': FILES['sender/live-policy.mjs']}
exec(compile(FILES['control.py'] + b'\n' + FILES['sender/native.py'], 'native.py', 'exec'), CONTROL)


def timer_getall(last=0, calendar=0, monotonic=0):
    props = {name: {'type': 't', 'data': value} for name, value in
             (('LastTriggerUSec', last), ('NextElapseUSecRealtime', calendar),
              ('NextElapseUSecMonotonic', monotonic))}
    return [0, json.dumps({'type': 'a{sv}', 'data': [props]})]


TRIGGER = (19_100_000, 7_100_000)


def journal_row(unit, offset, *, job=None, report=None, **fields):
    wall, mono = TRIGGER
    row = {'__REALTIME_TIMESTAMP': str(wall + offset), '__MONOTONIC_TIMESTAMP': str(mono + offset)}
    if report is not None:
        row.update(_SYSTEMD_UNIT=unit, MESSAGE=json.dumps(report), _SYSTEMD_INVOCATION_ID='invocation')
    else:
        row.update(_PID='1', UNIT=unit, JOB_TYPE='start', JOB_ID=job, INVOCATION_ID='invocation')
    return {**row, **fields}


class SenderControl(unittest.TestCase):
    def test_seal_validates_every_action_without_ssh(self):
        pin = OPERATE['sha'](OPERATE['MANIFEST'].read_bytes())
        files = OPERATE['pinned'](pin)
        for action in OPERATE['ACTIONS']:
            with self.subTest(action=action):
                wrapper = OPERATE['native_wrapper'](files, action, pin)
                compile(wrapper, 'ssh-wrapper', 'exec')
                self.assertIn(f"controller['sender_main']({action!r})", wrapper)
                self.assertIn(OPERATE['JC106_TAR'], wrapper)
        with tempfile.TemporaryDirectory() as root:
            manifest = Path(root) / 'drifted.manifest'
            manifest.write_bytes(OPERATE['MANIFEST'].read_bytes() + b' ')
            with patch.dict(OPERATE, MANIFEST=manifest):
                with self.assertRaisesRegex(ValueError, 'control_manifest_or_sources_drift'):
                    OPERATE['pinned'](pin)

    def test_mac_executor_and_ssh_paths(self):
        require_executor = OPERATE['require_executor']
        require_executor(SimpleNamespace(nodename='macbook.local', sysname='Darwin'))
        for name, system, message in [('JCV-DEV.local', 'Darwin', 'production_host_forbidden'),
                                      ('jcv-code-dev', 'Linux', 'mac_executor_required')]:
            with self.subTest(name=name), self.assertRaisesRegex(SystemExit, message):
                require_executor(SimpleNamespace(nodename=name, sysname=system))
        home = Path('/fixture/a home')
        with patch.object(Path, 'home', return_value=home), patch.object(Path, 'is_file', return_value=True):
            args = OPERATE['ssh_command']()
            self.assertIn(str(home / '.ssh/google_compute_engine'), args)
            self.assertIn(f'UserKnownHostsFile={home}/.ssh/google_compute_known_hosts', args)
            self.assertIn('StrictHostKeyChecking=yes', args)
            self.assertEqual(args[-1], 'sudo -n /usr/bin/python3 -I -B -')
        with patch.object(Path, 'is_file', return_value=False):
            with self.assertRaisesRegex(SystemExit, 'ssh_key_missing'):
                OPERATE['ssh_command']()

    def test_partial_stage_reuses_only_checked_bytes_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            point = Path(directory)
            candidate = {'a.service': b'a', 'b.service': b'b'}
            writes = []

            def atomic(path, raw):
                writes.append(path.name)
                if writes == ['a.service.conf', 'b.service.conf']:
                    raise OSError('interrupted write')
                path.write_bytes(raw)
                path.chmod(0o600)

            def root_stat(path):
                return SimpleNamespace(st_uid=0, st_mode=lstat(path).st_mode)

            lstat = Path.lstat
            with patch.dict(CONTROL, POINT=point, CANDIDATE=candidate, SEAL='test', atomic=atomic,
                            OPERATION_DEADLINE=None), patch.object(Path, 'lstat', root_stat):
                with self.assertRaisesRegex(OSError, 'interrupted write'):
                    CONTROL['stage_candidate']()
                self.assertFalse((point / 'staged.json').exists())
                staged = point / 'a.service.conf'
                with staged.open('wb') as stream:
                    stream.write(b'foreign')
                with self.assertRaisesRegex(RuntimeError, 'staged_candidate_drift'):
                    CONTROL['stage_candidate']()
                staged.write_bytes(b'a')
                CONTROL['stage_candidate']()
                CONTROL['stage_candidate']()
                self.assertEqual(writes, ['a.service.conf', 'b.service.conf', 'b.service.conf', 'staged.json'])
                staged.unlink()
                with self.assertRaisesRegex(RuntimeError, 'staged_receipt_drift'):
                    CONTROL['stage_candidate']()

    def test_second_queue_lock_contention_releases_first(self):
        with tempfile.TemporaryDirectory() as directory:
            roots = [Path(directory) / name for name in ['main', 'heartbeat']]
            for root in roots:
                root.mkdir()
                (root / 'monitor.flock').touch(mode=0o600)
            flock = CONTROL['fcntl'].flock
            with (roots[1] / 'monitor.flock').open('rb') as held:
                flock(held, CONTROL['fcntl'].LOCK_EX | CONTROL['fcntl'].LOCK_NB)
                with patch.dict(CONTROL, OUTBOXES=roots), \
                        patch.object(CONTROL['pwd'], 'getpwnam', return_value=SimpleNamespace(pw_uid=os.getuid())):
                    with self.assertRaisesRegex(CONTROL['WindowWait'], 'monitor_outbox_busy:heartbeat'):
                        CONTROL['lock_outboxes']()
                    with (roots[0] / 'monitor.flock').open('rb') as available:
                        flock(available, CONTROL['fcntl'].LOCK_EX | CONTROL['fcntl'].LOCK_NB)

    def test_broker_drift_ignored_but_other_units_remain_protected(self):
        broker = CONTROL['BROKER_UNIT']
        protected = {'sender': {'inode': 1}, 'senderSocket': {}, 'otherUnits': {
            broker: {'ExecStartSha256': 'p3-a'}, 'jcv-imap-unrelated.service': {'ExecStartSha256': 'a'}}}
        with patch.dict(CONTROL, protected=lambda snap, stable: {**snap, 'otherUnits': dict(snap['otherUnits'])}):
            baseline = CONTROL['baseline'](protected)
            protected['sender'] = {'inode': 2}
            protected['otherUnits'][broker]['ExecStartSha256'] = 'p3-b'
            self.assertEqual(CONTROL['baseline'](protected), baseline)
            protected['otherUnits']['jcv-imap-unrelated.service'] = {'ExecStartSha256': 'b'}
            self.assertNotEqual(CONTROL['baseline'](protected), baseline)

    def test_no_broker_socket_reports_jp98_prerequisite(self):
        with self.assertRaisesRegex(RuntimeError, 'approved_broker_socket_unavailable:install_JP98_first'):
            CONTROL['broker_check']({'runtime': {}})

    def test_rollback_paths_dont_enumerate_disappearing_broker_directory(self):
        broker_dir, socket = CONTROL['BROKER_DIR'], CONTROL['SOCKET']
        read = CONTROL['current_snapshot']
        with tempfile.TemporaryDirectory() as directory:
            # Model inspect's real lstat/iterdir sequence. The path vanishes
            # after the parent stat, before the socket lstat.
            point = Path(directory)
            probes = []

            def metadata(path, **_kwargs):
                probes.append(str(path))
                return {'type': 'directory'} if str(path) == broker_dir else {'exists': False}

            def inspect():
                summary = INSPECT['metadata'](broker_dir, hash_regular=False)
                if summary.get('type') == 'directory':
                    raise FileNotFoundError('would enumerate disappearing broker directory')
                return {'producerAcl': {'exitCode': 0}, 'monitorRuntime': {'trusted': True}, 'runtime': {}}

            restored = []
            with patch.dict(INSPECT, metadata=metadata, inspect=inspect, history_guard=lambda *_: None), \
                    patch.dict(CONTROL, POINT=point, assert_no_user_monitor=lambda _: None,
                               assert_release=lambda: None, real_directory=lambda *_: None,
                               verify_baseline=lambda _: None, verify_intent=lambda: 1, scope=lambda *a, **kw: None,
                               queue_backup_status=lambda: 'complete_verified',
                               restore_disabled=lambda snap: restored.append(snap)):
                self.assertEqual(read()['runtime'][socket], {'exists': False})
                for action, expected in [('rollback-check', 'SENDER_ROLLBACK_CHECKED_READ_ONLY'),
                                         ('rollback', 'SENDER_DISABLED_RESTORED')]:
                    self.assertEqual(CONTROL['apply'](action, datetime.now(), [])[0], expected)
            self.assertEqual(probes, [broker_dir, socket] * 3)
            self.assertEqual(len(restored), 1)

    def test_verify_distinguishes_historical_holds_from_current_and_prior_failures(self):
        start, end = 'fixture-start', 'fixture-end'
        cutoff = 10_000
        events = [
            {'createdAt': '1970-01-01T00:00:09Z', 'state': 'unconfirmed'},
            {'createdAt': '1970-01-01T00:00:11Z', 'state': 'unconfirmed',
             'ops38DeliveryDisposition': 'preactivation_incident_not_replayed'},
            {'createdAt': '1970-01-01T00:00:11Z', 'state': 'unconfirmed',
             'ops38DeliveryDisposition': 'incident_time_unproven_not_sent'},
            {'createdAt': '1970-01-01T00:00:11Z', 'state': 'unconfirmed',
             'ops38DeliveryDisposition': 'not_single_stop_local_only'},
        ]
        delivery = []
        poll = '12345678-1234-4234-8234-123456789abc'
        row = {'status': 'checked', 'sender': 'live', 'active': [], 'delivery': delivery, 'ops49PollId': poll}
        units = {u: {'ExecMainStartTimestamp': start, 'ExecMainExitTimestamp': end,
                     'Result': 'success', 'ExecMainStatus': '2'} for u in CONTROL['MONITORS']}

        def run(*argv):
            if argv[0] != 'journalctl':
                return '20'
            unit = argv[1].split('=', 1)[1]
            self.assertIn('-b', argv)
            self.assertIn('--since=@19', argv)
            return '\n'.join(map(json.dumps, [journal_row(unit, 500, job='1'),
                                             journal_row(unit, 1_000_000, report=row),
                                             journal_row(unit, 1_500_000, job='1', JOB_RESULT='done')]))

        def read(*a, **kw):
            return json.dumps({'schema': 'imap.monitor/v1', 'outbox': events, 'ops49PollId': poll}).encode(), {}

        record = {'controlSha256': 'test', 'incidentCutoffUnixMs': cutoff, 'at': '1970-01-01T00:00:11+00:00'}
        with patch.dict(CONTROL, SEAL='test', load=lambda *_: record, assert_timers=lambda _: None, run=run,
                        read_outbox_file=read), patch.object(CONTROL['pwd'], 'getpwnam',
                                                            return_value=SimpleNamespace(pw_uid=1, pw_gid=1)):
            triggers = dict.fromkeys(CONTROL['TIMERS'], TRIGGER)
            reports = lambda: CONTROL['live_poll_readback']({'units': units}, cutoff, triggers)
            status = CONTROL['verification_status']
            self.assertEqual(status(reports(), True), 'SENDER_LIVE_POLL_CONFIRMED')
            self.assertEqual(next(iter(reports().values()))['historicalHeld'], 2)
            self.assertEqual(next(iter(reports().values()))['timeUnprovenHeld'], 1)
            self.assertEqual(next(iter(reports().values()))['outOfScopeHeld'], 1)
            self.assertEqual(status(reports(), False), 'SENDER_NEW_DELIVERY_PENDING')
            events.append({'createdAt': '1970-01-01T00:00:12Z', 'state': 'retry'})
            self.assertEqual(status(reports(), True), 'SENDER_NEW_DELIVERY_PENDING')
            events[-1]['state'] = 'unconfirmed'
            self.assertEqual(status(reports(), True), 'SENDER_NEW_DELIVERY_UNCONFIRMED')
            self.assertEqual(next(iter(reports().values()))['newUnconfirmed'], 1)
            events.pop()
            delivery.append({'status': 'unconfirmed'})
            self.assertEqual(status(reports(), True), 'SENDER_NEW_DELIVERY_UNCONFIRMED')
            row['ops49PollId'] = '87654321-1234-4234-8234-123456789abc'
            with self.assertRaisesRegex(RuntimeError, 'journal_outbox_poll_mismatch'):
                reports()

    def test_timer_dbus_reads_both_clock_properties(self):
        seen = []

        def run(*argv):
            self.assertEqual(argv[:5], ('/usr/bin/busctl', '--system', '--json=short', 'call', 'org.freedesktop.systemd1'))
            self.assertEqual(argv[6:], ('org.freedesktop.DBus.Properties', 'GetAll', 's', 'org.freedesktop.systemd1.Timer'))
            seen.append(argv[5])
            fields = dict(zip(('LastTriggerUSec', 'LastTriggerUSecMonotonic'), TRIGGER))
            return json.dumps({'type': 'a{sv}', 'data': [{key: {'type': 't', 'data': n} for key, n in fields.items()}]})

        with patch.dict(CONTROL, run=run):
            self.assertEqual(CONTROL['timer_triggers'](), dict.fromkeys(CONTROL['TIMERS'], TRIGGER))
        self.assertEqual(len(set(seen)), 2)
        self.assertTrue(all(path.endswith('_2etimer') for path in seen))

    def test_latest_timer_dependency_failure_does_not_reuse_previous_success(self):
        first = CONTROL['MONITORS'][0]
        units = {name: {'ActiveState': 'inactive', 'MainPID': '0', 'ControlPID': '0', 'Result': 'success',
                        'ExecMainStatus': '0', 'ExecMainStartTimestamp': 'old-start',
                        'ExecMainExitTimestamp': 'old-end'} for name in CONTROL['MONITORS']}
        record = {'controlSha256': 'test', 'incidentCutoffUnixMs': 1, 'at': '1970-01-01T00:00:11+00:00'}
        report = {'status': 'checked', 'sender': 'live', 'active': [], 'delivery': [],
                  'ops49PollId': '12345678-1234-4234-8234-123456789abc'}
        old = [journal_row(first, -70_000, job='1'), journal_row(first, -50_000, report=report),
               journal_row(first, -30_000, job='1', JOB_RESULT='done')]
        failure = journal_row(first, 500, job='2', JOB_RESULT='dependency')
        later = [journal_row(first, 800, job='3'), journal_row(first, 1_000, report=report),
                 journal_row(first, 1_500, job='3', JOB_RESULT='done')]

        for current in ([], [failure], [failure, *later]):
            with self.subTest(current=current):
                def run(*argv):
                    if argv[0] == 'date':
                        return '19'
                    self.assertEqual(argv[1], '--unit=' + first)
                    self.assertIn('--since=@19', argv)
                    return '\n'.join(map(json.dumps, old + current))

                with patch.dict(INSPECT, history_guard=lambda *_: None), \
                        patch.dict(CONTROL, SEAL='test', load=lambda *_: record, run=run,
                                   current_snapshot=lambda: {'units': units}, wait_monitor_idle=lambda: None,
                                   lock_outboxes=lambda: [23, 24], real_directory=lambda *_: None,
                                   verify_baseline=lambda _: None, verify_intent=lambda: 1, effective_candidate=lambda *_: None,
                                   assert_timers=lambda _: None, queue_backup_status=lambda: 'complete_verified',
                                   timer_triggers=lambda: dict.fromkeys(CONTROL['TIMERS'], TRIGGER),
                                   queue_delivery=lambda *_: self.fail('unproved job must not reuse an earlier outbox')):
                    if current:
                        with self.assertRaisesRegex(RuntimeError, 'scheduled_monitor_job_failed:' + first):
                            CONTROL['verify_live'](datetime.now(), [])
                    else:
                        with self.assertRaisesRegex(CONTROL['WindowWait'], 'wait_for_scheduled_monitor_job'):
                            CONTROL['verify_live'](datetime.now(), [])

    def test_verify_samples_after_locks_and_rejects_latest_exit_code_failure(self):
        from copy import deepcopy

        actions = []
        units = {name: {'ActiveState': 'inactive', 'MainPID': '0', 'ControlPID': '0', 'Result': 'success',
                        'ExecMainStatus': '0', 'ExecMainStartTimestamp': 'prior-start',
                        'ExecMainExitTimestamp': 'prior-end'} for name in CONTROL['MONITORS']}
        main = CONTROL['MONITORS'][0]
        fds = []

        def wait_idle():
            actions.append('idle')
            # Simulate a newer invocation completing while acquiring the locks.
            units[main].update(ActiveState='failed', Result='exit-code', ExecMainStatus='1',
                               ExecMainStartTimestamp='latest-start', ExecMainExitTimestamp='latest-end')

        def lock():
            self.assertEqual(actions, ['identity', 'idle'])
            actions.append('locks')
            return [23, 24]

        def snapshot():
            self.assertEqual(fds, [23, 24])
            self.assertEqual(actions, ['identity', 'idle', 'locks'])
            actions.append('snapshot')
            return {'units': deepcopy(units)}

        def run(*argv):
            self.assertEqual(argv, ('date', '--date=latest-start', '+%s'))
            actions.append('latest')
            return '20'

        record = {'controlSha256': 'test', 'incidentCutoffUnixMs': 1, 'at': '1970-01-01T00:00:11+00:00'}
        with patch.dict(INSPECT, identity=lambda: actions.append('identity'), history_guard=lambda *_: None), \
                patch.dict(CONTROL, SEAL='test', load=lambda *_: record, run=run, current_snapshot=snapshot,
                           wait_monitor_idle=wait_idle, lock_outboxes=lock, real_directory=lambda *_: None,
                           timer_triggers=lambda: dict.fromkeys(CONTROL['TIMERS'], TRIGGER),
                           assert_timers=lambda _: None, verify_baseline=lambda _: None, verify_intent=lambda: 1,
                           effective_candidate=lambda *_: None, queue_backup_status=lambda: 'complete_verified'):
            with self.assertRaisesRegex(RuntimeError, 'live_poll_failed:' + main):
                CONTROL['apply']('verify', datetime.now(), fds)
        self.assertEqual(actions, ['identity', 'idle', 'locks', 'snapshot', 'latest'])

    def test_verify_rechecks_unit_after_journal_even_while_outboxes_locked(self):
        names = CONTROL['MONITORS']
        units = {name: {'ActiveState': 'inactive', 'MainPID': '0', 'ControlPID': '0',
                        'Result': 'success', 'ExecMainStartTimestamp': 'sampled'} for name in names}
        fds = []

        def live_poll_snapshot(snapshot, _, _triggers):
            self.assertEqual(fds, [23, 24])
            self.assertEqual(CONTROL['poll_identity'](snapshot['units']), CONTROL['poll_identity'](units))
            # A new service can fail before acquiring flock.
            units[names[0]] = {**units[names[0]], 'ActiveState': 'failed', 'Result': 'exit-code',
                               'ExecMainStartTimestamp': 'later'}
            return {}

        with patch.dict(INSPECT, history_guard=lambda *_: None, units=lambda _: units), \
                patch.dict(CONTROL, current_snapshot=lambda: {'units': dict(units)}, wait_monitor_idle=lambda: None,
                           lock_outboxes=lambda: [23, 24], real_directory=lambda *_: None,
                           verify_baseline=lambda _: None, verify_intent=lambda: 1, effective_candidate=lambda *_: None,
                           timer_triggers=lambda: dict.fromkeys(CONTROL['TIMERS'], TRIGGER),
                           queue_backup_status=lambda: 'complete_verified', broker_check=lambda _: None,
                           live_poll_readback=live_poll_snapshot):
            with self.assertRaisesRegex(CONTROL['WindowWait'], 'monitor_poll_changed_during_verify'):
                CONTROL['verify_live'](datetime.now(), fds)

    def test_cutoff_does_not_rewrite_ids_text_or_already_closed_results(self):
        state = {'schema': 'imap.monitor/v1', 'outbox': [
            {'state': 'disabled', 'id': 'old', 'text': 'old text', 'attempts': 4},
            {'state': 'dispatching', 'id': 'uncertain', 'text': 'in flight'},
            {'state': 'sent', 'id': 'done', 'text': 'confirmed'},
        ], 'namespace': 'unchanged'}
        self.assertEqual(CONTROL['preserve_queue'](state), 2)
        self.assertEqual(CONTROL['preserve_queue'](state), 0)
        self.assertEqual(state['unconfirmed'], 2)
        self.assertEqual(state['namespace'], 'unchanged')
        self.assertEqual(state['outbox'], [
            {'state': 'unconfirmed', 'id': 'old', 'text': 'old text', 'attempts': 4,
             'ops38DeliveryDisposition': 'preactivation_not_replayed'},
            {'state': 'unconfirmed', 'id': 'uncertain', 'text': 'in flight',
             'ops38DeliveryDisposition': 'preactivation_delivery_unconfirmed'},
            {'state': 'sent', 'id': 'done', 'text': 'confirmed'},
        ])

    def test_no_stage_or_activate_when_broker_check_fails(self):
        def offline(_):
            raise RuntimeError('approved_broker_socket_unavailable')

        snapshot = {'units': {name: {'LoadState': 'not-found'} for name in INSPECT['PRODUCER_UNITS']}}
        with patch.dict(CONTROL, current_snapshot=lambda: snapshot, scope=lambda _: None,
                        assert_timers=lambda _: None, broker_check=offline,
                        save=lambda *args: self.fail('no writes without broker')):
            for action in ['inspect', 'backup', 'stage', 'activate']:
                with self.subTest(action=action):
                    with self.assertRaisesRegex(RuntimeError, 'approved_broker_socket_unavailable'):
                        with patch.dict(INSPECT, units=lambda names: {name: {'ActiveState': 'inactive'}
                                                                    for name in names}):
                            CONTROL['apply'](action, datetime.fromisoformat('2026-11-22T01:14:00+08:00'), [])

    def test_live_scope_cannot_accept_extra_bind_or_missing_reader(self):
        fields = {'liveFlagsPresent': True, 'ExecStartPreCount': 0, 'TemporaryFileSystem': '/run:ro',
                  'RestrictAddressFamilies': 'AF_UNIX'}
        main, heartbeat = CONTROL['MONITORS']
        units = {
            main: {**fields, 'DropInPaths': str(CONTROL['dropin'](main)),
                   'BindReadOnlyPaths': '/run/jcv-imap-reader:/run/jcv-imap-reader:rbind -/run/jcv-imap-alert'},
            heartbeat: {**fields, 'DropInPaths': str(CONTROL['dropin'](heartbeat)),
                        'BindReadOnlyPaths': '-/run/jcv-imap-alert:/run/jcv-imap-alert:rbind'},
        }
        with patch.dict(CONTROL, scope=lambda *_args, **_kwargs: None):
            CONTROL['effective_candidate']({'units': units}, 1)
            for binds in ['-/run/jcv-imap-alert', '/run/jcv-imap-reader /run/jcv-imap-alert',
                          '/run/jcv-imap-reader -/run/jcv-imap-alert /run/anything-else']:
                units[main]['BindReadOnlyPaths'] = binds
                with self.assertRaisesRegex(RuntimeError, 'sender_effective_scope'):
                    CONTROL['effective_candidate']({'units': units}, 1)

    def test_history_windows_cover_weekend_and_evening_publishers(self):
        for when in ('2026-11-22T01:14:00+08:00', '2026-11-23T18:44:00+08:00'):
            INSPECT['history_window'](datetime.fromisoformat(when))
        for when in ('2026-11-22T10:05:00+08:00', '2026-11-23T18:24:00+08:00',
                     '2026-11-22T01:26:45+08:00', '2026-11-23T15:44:00+08:00'):
            with self.subTest(when=when), self.assertRaises(INSPECT['HistoryWait']):
                INSPECT['history_window'](datetime.fromisoformat(when))
        started = datetime.fromisoformat('2026-11-23T15:21:00+08:00')
        actual = datetime.fromisoformat('2026-11-23T15:16:00+08:00')
        INSPECT['history_window'](started)
        rows = {name: {'LoadState': 'not-found'} for name in INSPECT['PRODUCER_UNITS']}
        rows['jcv-imap.timer'] = {'LoadState': 'loaded'}
        with patch.dict(INSPECT, command=lambda argv: timer_getall(last=int(actual.timestamp()) * 1_000_000)):
            effective = INSPECT['history_actual_triggers']({'units': rows})
        self.assertEqual(effective, [actual])
        with self.assertRaises(INSPECT['HistoryWait']):
            INSPECT['history_window'](started, actual_triggers=effective)
        started = datetime.fromisoformat('2026-11-22T01:14:00+08:00')
        rows['jcv-imap.timer'] = {'LoadState': 'not-found'}
        rows['jcv-imap-ledger-export.timer'] = {'LoadState': 'loaded'}

        def timers(argv):
            self.assertTrue(argv[5].endswith('jcv_2dimap_2dledger_2dexport_2etimer'))
            self.assertEqual(argv[6:], ['org.freedesktop.DBus.Properties', 'GetAll', 's',
                                        'org.freedesktop.systemd1.Timer'])
            return timer_getall(monotonic=720_000_000)

        counters = SimpleNamespace(monotonic_ns=lambda: 600_000_000_000,
                                   clock_gettime_ns=lambda clock: 600_000_000_000, CLOCK_BOOTTIME=7)
        sample = SimpleNamespace(now=lambda tz: started.astimezone(tz))
        with patch.dict(INSPECT, command=timers, time=counters, datetime=sample):
            effective = INSPECT['history_actual_triggers']({'units': rows})
        self.assertEqual(effective[0].timestamp() - started.timestamp(), 120)
        with self.assertRaises(INSPECT['HistoryWait']):
            INSPECT['history_window'](started, actual_triggers=effective)

    def test_history_checks_fresh_service_state_after_timer_snapshot(self):
        started = datetime.fromisoformat('2026-11-22T01:14:00+08:00')
        rows = {name: {'LoadState': 'not-found', 'ActiveState': 'inactive'} for name in INSPECT['PRODUCER_UNITS']}
        rows['jcv-imap-ledger-export.timer']['LoadState'] = 'loaded'
        calls = []

        def timer(argv):
            self.assertIn('GetAll', argv)
            calls.append('timer')
            return timer_getall()

        def services(names):
            calls.append('services')
            return {name: {'ActiveState': 'activating' if name == 'jcv-imap-ledger-export.service' else 'inactive'}
                    for name in names}

        with patch.dict(INSPECT, command=timer, units=services):
            with self.assertRaisesRegex(INSPECT['HistoryWait'], 'producer_busy'):
                INSPECT['history_guard'](started, {'units': rows})
        self.assertEqual(calls, ['timer', 'services'])

    def test_preflight_and_partial_rollback_use_the_actual_injected_unit_bytes(self):
        wrapper = OPERATE['native_wrapper'](FILES, 'activate', 'test-seal')
        namespace = {}
        exec(wrapper.rsplit("controller['sender_main']", 1)[0], namespace)
        ctl, inspected = namespace['controller'], namespace['INSPECT']
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            point = root / 'point'
            point.mkdir()
            for name, asset in namespace['ASSETS'].items():
                (root / name).write_text(asset)
                (root / name).chmod(0o644)
            clock = datetime.fromisoformat('2026-11-22T01:14:00+08:00')
            producers = {name: {'LoadState': 'not-found', 'ActiveState': 'inactive'}
                         for name in inspected['PRODUCER_UNITS']}
            calls = []
            active_timers = set(ctl['TIMERS'])
            failure = None

            def systemctl(*args):
                if args[0] == inspected['MONITOR_NODE']:
                    return ''
                calls.append(args)
                if args[:2] == ('systemctl', 'stop'):
                    active_timers.difference_update(args[2:])
                elif args[:2] == ('systemctl', 'start'):
                    active_timers.update(args[2:])
                elif args == ('systemctl', 'daemon-reload') and failure == 'reload':
                    raise ctl['WindowWait']('operation_deadline')

            def monitor_status(name):
                heartbeat = 'heartbeat' in name
                service = {
                    'FragmentPath': str(root / name), 'DropInPaths': '',
                    'liveFlagsPresent': False, 'WorkingDirectory': str(ctl['ROOT'] / 'current'),
                    'ProtectSystem': 'strict', 'ProtectHome': 'yes', 'NoNewPrivileges': 'yes',
                    'TemporaryFileSystem': '/run:ro', 'senderPathPreflight': True, 'namespacePreflight': True,
                    'BindReadOnlyPaths': '' if heartbeat else '/run/jcv-imap-reader',
                    'User': 'jcv-imap-monitor', 'Group': 'jcv-imap-monitor',
                    'ReadWritePaths': str(ctl['HEARTBEAT'] if heartbeat else ctl['STATE']),
                    'InaccessiblePaths': '/var/lib/jcv-imap /srv/jcv-imap/site',
                    'UnitFileState': 'enabled', 'ActiveState': 'active' if name in active_timers else 'inactive',
                    'NextElapseUSecRealtime': 'fixture next trigger' if name in active_timers else 'n/a',
                }
                if name == 'jcv-imap-reader.service':
                    service.update(User='root', Group='jcv-imap-readers', ReadWritePaths='/run/jcv-imap-reader')
                path = ctl['dropin'](name)
                if path.exists():
                    service.update(DropInPaths=str(path), liveFlagsPresent=True, ExecStartPreCount=0,
                                   senderPathPreflight=False, namespacePreflight=False,
                                   RestrictAddressFamilies='AF_UNIX',
                                   BindReadOnlyPaths=(service['BindReadOnlyPaths'] + ' -/run/jcv-imap-alert').strip())
                return service

            def snapshot():
                if failure == 'readback' and ('systemctl', 'daemon-reload') in calls:
                    raise ctl['WindowWait']('operation_deadline')
                return {'units': {**producers, **{unit: monitor_status(unit) for unit in ctl['UNITS']}}}

            def directory(path, *_args, create=False):
                if create:
                    path.mkdir()

            def write_config(path, raw, mode):
                path.write_bytes(raw)
                path.chmod(mode)

            lstat = Path.lstat

            def modeled_root_owner(path):
                actual = lstat(path)
                return SimpleNamespace(st_mode=actual.st_mode, st_uid=0, st_gid=0,
                                       st_nlink=actual.st_nlink, st_size=actual.st_size)

            intent = {'controlSha256': 'test-seal', 'replayExistingOutbox': False, 'incidentCutoffUnixMs': 1}
            staged = ctl['staged_record']()
            receipts = []

            def save(_, name, data):
                receipts.append(name)
                if name == 'activation-intent.json':
                    intent.update(data)

            def lock_outboxes():
                receipts.append('outbox-locks')
                return []

            for name, raw in ctl['CANDIDATE'].items():
                write_config(point / (name + '.conf'), raw, 0o600)
            with patch.dict(ctl, SYSTEM=root, POINT=point, current_snapshot=snapshot,
                            broker_check=lambda _: None, verify_baseline=lambda _: None,
                            wait_monitor_idle=lambda: None, lock_outboxes=lock_outboxes,
                            preactivation_queues=lambda: (None, {}), real_directory=directory, atomic=write_config,
                            run=systemctl, save=save,
                            load=lambda _, name: staged if name == 'staged.json' else intent,
                            queue_backup_status=lambda: 'complete_verified'), \
                    patch.object(Path, 'lstat', modeled_root_owner), \
                    patch.dict(inspected, units=lambda names: {
                        name: monitor_status(name) if name in ctl['UNITS'] else producers[name] for name in names}):
                intent['createdDropinDirs'] = [str(ctl['dropin'](name).parent) for name in ctl['MONITORS']]
                self.assertEqual(ctl['apply']('inspect', clock, [])[0], 'SENDER_PREFLIGHT_READ_ONLY')

                def held_by_poll():
                    raise BlockingIOError('outbox_busy')

                with patch.dict(ctl, lock_outboxes=held_by_poll):
                    with self.assertRaisesRegex(BlockingIOError, 'outbox_busy'):
                        ctl['apply']('activate', clock, [])
                self.assertEqual(calls, [])
                self.assertEqual(receipts, [])
                self.assertEqual(ctl['apply']('activate', clock, [])[0], 'SENDER_ENABLED_AWAIT_NATURAL_POLL')
                self.assertEqual(receipts, ['outbox-locks', 'activation-intent.json', 'activated.json'])
                self.assertEqual(calls, [('systemctl', 'daemon-reload')])
                self.assertEqual(active_timers, set(ctl['TIMERS']))

                def busy():
                    raise ctl['WindowWait']('monitor_poll_in_progress')

                calls.clear()
                with patch.dict(ctl, wait_monitor_idle=busy):
                    partial = ctl['dropin'](ctl['MONITORS'][0])
                    leftover = partial.parent / '.ops17-a0bc_123'
                    alien = partial.parent / '.ops17-deadbeef'
                    write_config(leftover, partial.read_bytes()[:40], 0o600)
                    write_config(alien, b'foreign', 0o600)
                    with self.assertRaisesRegex(RuntimeError, 'foreign_sender_temp'):
                        ctl['apply']('rollback-check', clock, [])
                    alien.unlink()
                    self.assertEqual(ctl['apply']('rollback-check', clock, [])[0], 'SENDER_ROLLBACK_CHECKED_READ_ONLY')
                    self.assertTrue(leftover.exists())
                    ctl['restore_disabled'](snapshot())
                    self.assertFalse(leftover.exists())
                    self.assertEqual(calls, [('systemctl', 'daemon-reload')])
                    self.assertEqual(active_timers, set(ctl['TIMERS']))

                    for phase in ['reload', 'readback']:
                        with self.subTest(phase=phase):
                            calls.clear()
                            partial = ctl['dropin'](ctl['MONITORS'][0])
                            partial.parent.mkdir()
                            write_config(partial, ctl['applied_bytes'](ctl['MONITORS'][0], intent['incidentCutoffUnixMs']), 0o644)
                            failure = phase
                            with self.assertRaisesRegex(RuntimeError, f'rollback_{phase}_timeout'):
                                ctl['restore_disabled'](snapshot())
                            self.assertFalse(partial.parent.exists())
                            self.assertEqual(active_timers, set(ctl['TIMERS']))
                            self.assertEqual(calls, [('systemctl', 'daemon-reload')])
                            # The next attempt must reload even if both files and
                            # the stale effective live settings are already gone.
                            failure = None
                            ctl['restore_disabled'](snapshot())
                            self.assertEqual(calls, [('systemctl', 'daemon-reload')] * 2)

    def test_cutover_failure_holds_outbox_fds_until_after_recovery(self):
        with tempfile.TemporaryFile() as lock:
            fd = os.dup(lock.fileno())
            calls = []

            def break_after_cutover(_action, _began, fds):
                fds.append(fd)
                CONTROL.update(MUTATION_STARTED=True, CUTOVER_STARTED=True)
                calls.append('cutover-attempted')
                raise CONTROL['WindowWait']('operation_deadline')

            def restore(_snapshot):
                os.fstat(fd)
                calls.append('recovery-attempted')

            output = io.StringIO()
            with patch.dict(CONTROL, operational_guard=lambda _: ('', []), apply=break_after_cutover,
                            current_snapshot=dict, restore_disabled=restore), \
                    patch.dict(INSPECT, history_window=lambda _: None), redirect_stdout(output):
                with self.assertRaises(SystemExit) as raised:
                    CONTROL['sender_main']('activate')
            with self.assertRaises(OSError):
                os.fstat(fd)
            self.assertEqual(raised.exception.code, 2)
            self.assertEqual(calls, ['cutover-attempted', 'recovery-attempted'])
            self.assertEqual(json.loads(output.getvalue()), {'status': 'STOP', 'reason': 'operation_deadline',
                                                            'mutationStarted': True,
                                                            'recovery': 'disabled_monitor_restored'})

    def test_rollback_check_distinguishes_incomplete_or_drifted_raw_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            point = Path(directory)
            with patch.dict(CONTROL, POINT=point, SYSTEM=point):
                self.assertEqual(CONTROL['queue_backup_status'](), 'interrupted_before_outbox_replacement')
                marker = point / 'queues-backed-up.json'
                marker.touch()
                names = {root.name for root in CONTROL['OUTBOXES']}
                expected = {name: {'sha256': 'original', 'size': 42} for name in names}
                with patch.dict(CONTROL, load=lambda *_: expected,
                                read_outbox_file=lambda *_args, **_kwargs: (b'', {'sha256': 'different', 'size': 42})):
                    with self.assertRaisesRegex(RuntimeError, 'outbox_backup_drift'):
                        CONTROL['queue_backup_status']()
                with patch.dict(CONTROL, load=lambda *_: expected,
                                read_outbox_file=lambda *_args, **_kwargs: (b'', {'sha256': 'original', 'size': 42})):
                    self.assertEqual(CONTROL['queue_backup_status'](), 'complete_verified')
                raw = b'{ "schema" : "imap.monitor/v1" }\n'
                outbox = point / 'outbox.json'
                outbox.write_bytes(raw)
                outbox.chmod(0o600)
                with patch.dict(CONTROL, OPERATION_DEADLINE=None):
                    actual, meta = CONTROL['read_outbox_file'](outbox, uid=os.getuid(), gid=os.getgid())
                self.assertEqual(actual, raw)
                self.assertEqual(meta['sha256'], INSPECT['sha'](raw))
                self.assertEqual(meta['mode'], '0600')


if __name__ == '__main__':
    unittest.main(verbosity=2)
