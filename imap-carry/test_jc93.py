"""Isolated checks for OPS-28's closed transport and unchanged helper."""
import datetime
import json
from pathlib import Path
import runpy
import tempfile
from types import SimpleNamespace
import unittest
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent


class JC93Tests(unittest.TestCase):
    def load(self, action):
        transport = runpy.run_path(str(HERE / 'outer-operate-ops28.py'))
        source = {name: (HERE.parent / name).read_bytes() for name in transport['SOURCES']}
        raw = transport['native_source'](source, action)
        namespace = {}
        exec(compile(raw, '<ops28-test>', 'exec'), namespace)
        return transport, source, raw, namespace

    def test_sealed_actions_fit_and_are_closed(self):
        transport, source, _, _ = self.load('stage')
        ssh = {'__name__': 'test', '__file__': str(HERE.parent / transport['SSH'])}
        exec(compile(source[transport['SSH']], '<test-ssh>', 'exec'), ssh)
        for action in transport['SUCCESS']:
            with self.subTest(action=action):
                native = transport['native_source'](source, action)
                argv = ssh['ssh_command'](native, b'{}', None)
                self.assertLess(len(argv[-1].encode()), 120000)
        self.assertTrue({'assemble', 'install', 'probe'}.isdisjoint(transport['SUCCESS']))

    def test_helper_remains_in_place_and_drift_stops(self):
        _, _, _, native = self.load('stage')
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
        _, _, _, native = self.load('stage')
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
        _, _, _, native = self.load('readback')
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
        _, _, _, native = self.load('ledger-readback')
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
        _, _, _, native = self.load('ledger-readback')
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
        _, _, _, native = self.load('readback')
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


if __name__ == '__main__':
    unittest.main()
