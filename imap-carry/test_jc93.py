"""Isolated checks for OPS-28's closed transport and unchanged helper."""
from contextlib import redirect_stdout
import datetime
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent


def load_native(action):
    transport = runpy.run_path(str(HERE / 'outer-operate-ops28.py'))
    source = {name: (HERE.parent / name).read_bytes() for name in transport['SOURCES']}
    raw = transport['native_source'](source, action)
    namespace = {}
    exec(compile(raw, '<ops28-test>', 'exec'), namespace)
    return transport, source, raw, namespace


class JC93Tests(unittest.TestCase):
    def test_sealed_actions_fit_and_are_closed(self):
        transport, source, _, _ = load_native('stage')
        ssh = {'__name__': 'test', '__file__': str(HERE.parent / transport['SSH'])}
        exec(compile(source[transport['SSH']], '<test-ssh>', 'exec'), ssh)
        for action in transport['SUCCESS']:
            with self.subTest(action=action):
                native = transport['native_source'](source, action)
                argv = ssh['ssh_command'](native, b'{}', None)
                self.assertLess(len(argv[-1].encode()), 120000)
        self.assertTrue({'assemble', 'install', 'probe'}.isdisjoint(transport['SUCCESS']))

    def test_helper_remains_in_place_and_drift_stops(self):
        _, _, _, native = load_native('stage')
        helper = b'isolated helper fixture'
        path = native['HELPER']
        native['BASELINE_CONTROLS'][str(path)]['sha256'] = native['sha'](helper)
        calls = []
        native['trusted'] = lambda file, mode: helper
        native['_shared_replace'] = lambda *args: calls.append(args)
        native['replace_control'](path, helper, '0755')
        native['replace_control'](native['APPROVED'], b'approved', '0644')
        self.assertEqual(calls, [(native['APPROVED'], b'approved', '0644')])
        self.assertEqual(native['EXTRA_PATHS'], [])
        self.assertEqual(len(native['EXISTING_EXCEPTIONS']), 27)
        with self.assertRaisesRegex(RuntimeError, 'ops28_helper_drift'):
            native['replace_control'](path, b'drift', '0755')

    def test_production_write_windows(self):
        _, _, _, native = load_native('stage')
        zone = ZoneInfo('Asia/Taipei')
        for time, allowed in [('11:13', False), ('11:14', True), ('11:35', False), ('11:44', True),
                              ('15:14', False), ('16:44', False), ('18:20', False)]:
            at = datetime.datetime.fromisoformat('2026-11-20T' + time).replace(tzinfo=zone)
            with self.subTest(time=time):
                if allowed:
                    native['window'](at, 'stage')
                else:
                    with self.assertRaises(native['WindowWait']):
                        native['window'](at, 'stage')

    def test_full_acceptance_requires_published_market_code_hashes(self):
        _, _, _, native = load_native('readback')
        manifest = {'codeClosure': native['MARKET_CODE'], 'inputs': {'marketSha256': 'market'}}
        raw = lambda: json.dumps(manifest).encode()
        native['read'] = lambda path: raw()
        native['_shared_readback'] = lambda *args: {'status': 'NATURAL_PUBLICATION_VERIFIED',
            'fullAcceptance': True, 'manifestSha256': native['sha'](raw()), 'inputSha256': 'inputs',
            'attempt': {'releaseId': '20261120-1830-1234abcd'}}
        events = [{'code': '1589', 'kind': 'delisting', 'date': '2026-11-18'}]
        native['subprocess'] = SimpleNamespace(run=lambda *args, **kwargs: SimpleNamespace(returncode=0,
            stdout=json.dumps({'inputSha256': 'inputs', 'marketSha256': 'market', 'rows': events})))
        self.assertTrue(native['readback'](None, 'full')['fullAcceptance'])
        manifest['codeClosure'] = {path: '0' * 64 for path in native['MARKET_CODE']}
        result = native['readback'](None, 'full')
        self.assertEqual(result['status'], 'NATURAL_PUBLICATION_PROGRAM_UNCONFIRMED')
        self.assertFalse(result['fullAcceptance'])
        stopped = {'status': 'NATURAL_ATTEMPT_STOP_RECORDED', 'attempt': {'reasonCode': 'G-DATA-03',
                   'stopDetail': {'code': 'C05', 'message': 'fixture'}}}
        native['_shared_readback'] = lambda *args: dict(stopped)
        self.assertEqual(native['readback'](None, 'full'), dict(stopped, candidateProgramConfirmed=None))

    def test_overall_ledger_failure_leaves_retry_unknown(self):
        _, _, _, native = load_native('ledger-readback')
        native['units'] = lambda: {}
        native['first_ledger_fallback'] = lambda activated_at: None
        def report(failed):
            return {'status': 'LEDGER_DAILY_RECORDED', 'reportStatus': 'ledger_failed',
                    'adoptionRetryFailed': failed, 'issues': [{'code': 'ledger_failed'}], 'reportSha256': 'original',
                    'activatedAt': '2026-11-20T11:49:39+08:00'}
        native['_shared_ledger_readback'] = lambda point: report(False)
        result = native['ledger_readback'](None)
        self.assertEqual(result['status'], 'LEDGER_ADOPTION_RETRY_UNCONFIRMED')
        self.assertIsNone(result['adoptionRetryFailed'])
        self.assertEqual(result['reportSha256'], 'original')
        native['_shared_ledger_readback'] = lambda point: report(True)
        self.assertTrue(native['ledger_readback'](None)['adoptionRetryFailed'])

    def test_earliest_fallback_is_preserved_even_with_a_later_success(self):
        _, _, _, native = load_native('ledger-readback')
        native['units'] = lambda: {}
        activation = '2026-11-20T11:49:39+08:00'
        fallback = {'schema': 'imap.ledger-failure/v1', 'code': 'ledger_failed', 'asOfDate': '2026-11-20',
                    'generatedAt': '2026-11-20T15:10:54+08:00'}
        primary = {'status': 'WAIT_NATURAL_LEDGER', 'activatedAt': activation}
        native['_shared_ledger_readback'] = lambda point: dict(primary)
        with tempfile.TemporaryDirectory(prefix='ops28-ledger-') as temporary:
            native['DATA'] = Path(temporary).resolve()
            directory = native['DATA'] / 'runs/ledger-failures'
            directory.mkdir(parents=True)
            def save(value):
                raw = json.dumps(value).encode()
                path = directory / (native['sha'](raw) + '.json')
                path.write_bytes(raw)
                return path
            marker = save(fallback)
            self.assertEqual(native['ledger_readback'](None)['reportSha256'], marker.stem)
            full = {**fallback, 'schema': 'imap.daily-blindspot/v1', 'reportStatus': 'ledger_failed'}
            report = save(full)
            primary.update(status='LEDGER_DAILY_RECORDED', generatedAt='2026-11-20T18:31:00+08:00', adoptionRetryFailed=False)
            result = native['ledger_readback'](None)
            self.assertEqual(result['status'], 'LEDGER_ADOPTION_RETRY_UNCONFIRMED')
            self.assertEqual(result['evidenceSchema'], 'imap.daily-blindspot/v1')
            self.assertEqual(result['reportSha256'], report.stem)
            self.assertIsNone(result['adoptionRetryFailed'])
            primary.update(generatedAt=full['generatedAt'], reportSha256=report.stem, reportStatus='ledger_failed',
                           reportPath='primary-copy')
            self.assertEqual(native['ledger_readback'](None)['reportPath'], 'primary-copy')
            report.write_bytes(b'corrupt fallback')
            with self.assertRaisesRegex(RuntimeError, 'ledger_fallback_file_sha'):
                native['ledger_readback'](None)

    def test_busy_publisher_waits_without_running_reader(self):
        _, _, _, native = load_native('readback')
        native['identity'] = lambda: None
        inactive = {'ActiveState': 'inactive', 'MainPID': '0', 'ControlPID': '0'}
        busy = {**inactive, 'ActiveState': 'active', 'MainPID': '42'}
        native['units'] = lambda: {'jcv-imap.service': busy, 'jcv-imap-watchdog.service': inactive}
        result = []
        native['emit'] = result.append
        native['jc84_cli'] = lambda: self.fail('busy publisher reached native readback')
        original = native['sys'].argv
        try:
            self.assertEqual(native['main']({'action': 'readback'}, None), 75)
        finally:
            native['sys'].argv = original
        self.assertEqual(result[0]['reasonCode'], 'readback_service_busy')
        self.assertIs(result[0]['mutationStarted'], False)

    def test_prepare_lists_only_normal_continuation(self):
        m = runpy.run_path(str(HERE / 'commands-jc93.py'))
        prepared = m['commands']('/opt/jcv-imap/backups/example', Path('/tmp/control'), 'pin', HERE.parent, m['CONTINUATION'])
        self.assertEqual(list(prepared), ['stage', 'activate', 'verify', 'rollback-check'])


class SlotReadbackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ops32-fixture-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.point = self.root / 'backups/ops28-20261120T114640+0800-58ad7a1f'
        self.point.mkdir(mode=0o700, parents=True)
        self.attempts = self.root / 'runs/attempts'
        self.attempts.mkdir(parents=True)
        self.reads, self.journal, self.queries = [], [], []

    def reader(self, selected):
        transport, source, raw, native = load_native('readback')
        if selected:
            name = 'imap-carry/readback-slot-ops28.py'
            source[name] = (HERE.parent / name).read_bytes()
            outer = runpy.run_path(str(HERE.parent / name))
            raw = outer['slot_source'](SimpleNamespace(native_source=transport['native_source']), source)
            exec(compile(raw, '<ops32-test>', 'exec'), native)
        inactive = {'ActiveState': 'inactive', 'MainPID': '0', 'ControlPID': '0'}
        # The fixture simulates root-owned activation evidence without running as root.
        path_lstat = Path.lstat
        patcher = patch.object(Path, 'lstat', lambda path: (SimpleNamespace(st_mode=0o40700, st_uid=0)
                                                            if path == self.point else path_lstat(path)))
        patcher.start()
        self.addCleanup(patcher.stop)
        staged = {'controls': {str(self.root / path): '' for path in ['bin/imap-admin', 'approved-bundles.json']}}
        policy = b'fixture policy'
        (self.point / 'activated.json').write_text(json.dumps({'candidate': native['NEW'],
            'status': 'ACTIVATED_POLICY_PRESERVED', 'at': '2026-11-20T11:49:39+08:00', 'policySha256': native['sha'](policy)}))
        (self.point / 'staged.json').write_text(json.dumps(staged))
        (self.root / 'policy.json').write_bytes(policy)
        if not (self.root / 'current').is_symlink():
            (self.root / 'current').symlink_to('releases/' + native['NEW'])
        native.update(ROOT=self.root, DATA=self.root, SITE=self.root, POLICY=self.root / 'policy.json',
                      BASELINE_CONTROLS={}, BASELINE_UNITS={}, command=self.journalctl,
                      identity=lambda: {'instance/name': 'fixture'}, tree=lambda *args: None,
                      units=lambda: {'jcv-imap.service': inactive, 'jcv-imap-watchdog.service': inactive},
                      read=self.read)
        clock = datetime.datetime(2026, 11, 21, 10, 0, tzinfo=datetime.timezone.utc)
        native['datetime'] = SimpleNamespace(fromisoformat=datetime.datetime.fromisoformat,
                                             now=lambda tz: clock.astimezone(tz))
        return native

    def read(self, path):
        self.reads.append(path.name)
        return path.read_bytes()

    def journalctl(self, argv, timeout):
        self.assertEqual(argv[:3], ['journalctl', '-u', 'jcv-imap.service'])
        lower = datetime.datetime.fromisoformat(argv[argv.index('--since') + 1].replace(' UTC', '+00:00'))
        upper = datetime.datetime.fromisoformat(argv[argv.index('--until') + 1].replace(' UTC', '+00:00'))
        self.queries.append((lower.isoformat(), upper.isoformat()))
        return '\n'.join(json.dumps(row) for at, row in self.journal if lower <= at <= upper)

    def attempt(self, index, start, finish=None, *, scheduled=True):
        aid = f'00000000-0000-0000-0000-{index:012d}'
        original = {'schema': 'imap.attempt/v1', 'attemptId': aid, 'startedAt': start}
        (self.attempts / (aid + '-start.json')).write_text(json.dumps(
            dict(original, state='started', scheduled=scheduled, historicalReplay=False)))
        if finish:
            report = {'attemptId': aid, 'status': 'STOP', 'scope': 'full', 'reasonCode': 'G-CAL-01',
                      'stopDetail': {'code': 'C05', 'step': 'S3', 'message': f'dailyQuotes fixture {index}'}}
            (self.attempts / (aid + '-finish.json')).write_text(json.dumps(
                dict(original, state='finished', finishedAt=finish, report=report)))
            row = {'_SYSTEMD_INVOCATION_ID': f'{index:032x}', 'MESSAGE': json.dumps(report)}
            self.journal.append((datetime.datetime.fromisoformat(finish.replace('Z', '+00:00')), row))
        return aid

    def run_native(self, native, slot=None):
        options = {'action': 'readback', 'phase': 'full', 'restore_point': str(self.point)}
        if slot is not None:
            options['slotLocal'] = slot
        original = sys.argv
        out = io.StringIO()
        try:
            with redirect_stdout(out):
                code = native['main'](options, None)
        finally:
            sys.argv = original
        return code, out.getvalue().encode()

    def test_default_wrapper_uses_original_argv_and_fixed_stdout(self):
        slot = self.attempt(1, '2026-11-20T10:30:00+00:00', '2026-11-20T10:40:00+00:00')
        self.attempt(2, '2026-11-20T12:00:00+00:00', '2026-11-20T12:08:00+00:00')
        native = self.reader(False)
        before = self.run_native(native)
        intercept = self.root / 'sh'
        intercept.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        intercept.chmod(0o700)
        forwarded = subprocess.run(['/bin/sh', str(HERE / 'readbackSlot.sh')], env={'PATH': str(self.root)},
                                   capture_output=True, check=True, text=True)
        self.assertEqual(forwarded.stdout.splitlines(), [
            '/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops28-handoff/readbackFull.sh'])
        self.assertEqual(before[0], 0)
        self.assertEqual(json.loads(before[1])['attempt']['attemptId'], slot)
        self.assertEqual(before, self.run_native(self.reader(False)))

    def test_slots_keep_other_starts_finishes_and_invocations_out(self):
        self.attempt(1, '2026-11-20T10:30:00+00:00')
        middle = self.attempt(2, '2026-11-20T12:00:00.000Z', '2026-11-20T12:08:00.000Z')
        late = self.attempt(3, '2026-11-20T14:40:00+00:00', '2026-11-20T14:51:00+00:00')
        self.attempt(4, '2026-11-20T16:00:00+00:00')
        self.attempt(5, '2026-11-20T12:01:00+00:00', scheduled=False)
        # A duplicate of the selected report at the next slot boundary must stay outside the query.
        self.journal.append((datetime.datetime.fromisoformat('2026-11-20T14:40:00+00:00'),
                             dict(self.journal[0][1], _SYSTEMD_INVOCATION_ID='a' * 32)))
        native = self.reader(True)
        for local, lower, upper, aid, index in [('20:00', '12:00', '14:40', middle, 2),
                                               ('22:40', '14:40', '16:00', late, 3)]:
            with self.subTest(slot=local):
                self.reads.clear()
                code, raw = self.run_native(native, local)
                row = json.loads(raw)
                self.assertEqual((code, row['status']), (0, 'NATURAL_ATTEMPT_STOP_RECORDED'))
                self.assertEqual(row['slotLocal'], local)
                self.assertEqual((row['slotFrom'], row['slotThroughExclusive']),
                                 (f'2026-11-20T{lower}:00+00:00', f'2026-11-20T{upper}:00+00:00'))
                self.assertEqual(row['journalInvocation'], [f'{index:032x}'])
                self.assertEqual(row['attempt']['attemptId'], aid)
                self.assertEqual(row['attempt']['stopDetail']['message'], f'dailyQuotes fixture {index}')
                self.assertIs(row['mutationStarted'], False)
                self.assertEqual([name for name in self.reads if name.endswith('-finish.json')], [aid + '-finish.json'])
                # The synthetic duplicate only tests the previous slot's exclusive upper bound.
                if local == '20:00':
                    self.journal.pop()
        self.assertEqual(self.queries[0], ('2026-11-20T12:00:00+00:00', '2026-11-20T14:39:59.999999+00:00'))
        code, raw = self.run_native(native, '18:30')
        self.assertEqual((code, json.loads(raw)['reasonCode']), (2, 'slot_journal_attempt_unproven'))

    def test_absent_or_ambiguous_slot_does_not_read_a_neighbor(self):
        self.attempt(1, '2026-11-20T10:30:00+00:00')
        self.attempt(2, '2026-11-20T14:40:00+00:00')
        native = self.reader(True)
        code, raw = self.run_native(native, '20:00')
        self.assertEqual((code, json.loads(raw)['reasonCode']), (2, 'slot_journal_attempt_unproven'))
        self.assertEqual(self.reads, ['activated.json'])
        self.attempt(3, '2026-11-20T12:00:00+00:00', '2026-11-20T12:08:00+00:00')
        self.attempt(4, '2026-11-20T12:15:00+00:00', '2026-11-20T12:22:00+00:00')
        code, raw = self.run_native(native, '20:00')
        self.assertEqual((code, json.loads(raw)['reasonCode']), (2, 'slot_scheduled_attempts_ambiguous'))

    def test_reads_only_journal_named_pairs_and_rejects_incomplete_records(self):
        middle = self.attempt(2, '2026-11-20T12:00:00+00:00', '2026-11-20T12:08:00+00:00')
        late = self.attempt(3, '2026-11-20T14:40:00+00:00', '2026-11-20T14:51:00+00:00')
        start = self.attempts / (late + '-start.json')
        finish = self.attempts / (late + '-finish.json')
        start_raw, finish_raw = start.read_bytes(), finish.read_bytes()
        start.write_text('{"attemptId":')
        finish.unlink()
        native = self.reader(True)
        code, raw = self.run_native(native, '20:00')
        self.assertEqual((code, json.loads(raw)['status']), (0, 'NATURAL_ATTEMPT_STOP_RECORDED'))
        self.assertEqual(json.loads(raw)['attempt']['attemptId'], middle)
        self.assertEqual(self.reads, ['activated.json', middle + '-start.json', middle + '-finish.json'])

        code, raw = self.run_native(native, '22:40')
        self.assertEqual((code, json.loads(raw)['reasonCode']), (2, 'slot_attempt_pair_missing'))
        finish.write_bytes(finish_raw)
        code, raw = self.run_native(native, '22:40')
        self.assertEqual((code, json.loads(raw)['reasonCode']), (2, 'slot_attempt_json'))

        complete = json.loads(finish_raw)
        for started, ended in [('2026-11-20', '2026-11-21'),
                               ('2026-11-20T14:40:00', '2026-11-20T14:51:00'),
                               (complete['startedAt'], '2026-11-20T14:51:00')]:
            with self.subTest(started=started, ended=ended):
                start.write_text(json.dumps(dict(json.loads(start_raw), startedAt=started)))
                finish.write_text(json.dumps(dict(complete, startedAt=started, finishedAt=ended)))
                code, raw = self.run_native(native, '22:40')
                self.assertEqual((code, json.loads(raw)['reasonCode']), (2, 'slot_attempt_timestamp'))

    def test_invalid_slots_fail_at_cli_and_native_boundary(self):
        script = HERE / 'readback-slot-ops28.py'
        native = self.reader(True)
        for value in ('20:00Z', '8:30', '15:10', '24:00'):
            with self.subTest(value=value):
                result = subprocess.run([sys.executable, '-B', str(script), '--slot-local', value,
                                         '--control-manifest', '/fixture/control', '--expected-control-sha', 'pin',
                                         '--restore-point', str(self.point), '--dry-run'], capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn('invalid choice', result.stderr)
                self.assertEqual(result.stdout, '')
                code, raw = self.run_native(native, value)
                self.assertEqual((code, json.loads(raw)['reasonCode']), (2, 'readback_slot_scope'))
        self.assertEqual(self.reads, [])

        result = subprocess.run([sys.executable, '-B', str(script), '--control-manifest', '/fixture/control',
                                 '--expected-control-sha', 'pin', '--restore-point', str(self.point), '--dry-run'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn('required: --slot-local', result.stderr)

    def test_record_state_and_report_status_required_before_exclusion(self):
        early = self.attempt(1, '2026-11-20T10:30:00+00:00', '2026-11-20T12:01:00+00:00')
        middle = self.attempt(2, '2026-11-20T12:00:00+00:00', '2026-11-20T12:08:00+00:00')
        native = self.reader(True)
        code, raw = self.run_native(native, '20:00')
        self.assertEqual((code, json.loads(raw)['attempt']['attemptId']), (0, middle))

        start = self.attempts / (middle + '-start.json')
        start_raw = start.read_bytes()
        start.write_text(json.dumps(dict(json.loads(start_raw), state='finished', startedAt='2026-11-20T10:30:00Z')))
        code, raw = self.run_native(native, '20:00')
        self.assertEqual((code, json.loads(raw)['reasonCode']), (2, 'slot_start_identity'))
        start.write_bytes(start_raw)

        finish = self.attempts / (early + '-finish.json')
        broken = json.loads(finish.read_bytes())
        del broken['report']['status']
        finish.write_text(json.dumps(broken))
        code, raw = self.run_native(native, '20:00')
        self.assertEqual((code, json.loads(raw)['reasonCode']), (2, 'slot_report_identity'))

    def test_fixed_slot_command_pins_verified_sources(self):
        transport = runpy.run_path(str(HERE / 'commands-jc93.py'))['t']
        slot = runpy.run_path(str(HERE / 'readback-slot-ops28.py'))
        transport.SOURCES |= {slot['SLOT_SOURCE']}
        manifest = HERE / 'ops32-readback-control.manifest'
        wrapper = (HERE / 'readbackSlot.sh').read_text()
        pin = transport.sha(manifest.read_bytes())
        self.assertIn(f'--expected-control-sha {pin}', wrapper)
        source = transport.sources(manifest, pin)
        native = slot['slot_source'](transport, source)
        ssh = {'__name__': 'test', '__file__': str(HERE.parent / transport.SSH)}
        exec(compile(source[transport.SSH], '<test-ssh>', 'exec'), ssh)
        options = {'action': 'readback', 'phase': 'full', 'slotLocal': '22:40',
                   'restore_point': '/opt/jcv-imap/backups/ops28-20261120T114640+0800-58ad7a1f'}
        ssh['ssh_command'](native, json.dumps(options).encode(), None)


if __name__ == '__main__':
    unittest.main()
