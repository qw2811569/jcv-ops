import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent


def namespace(module='control.py'):
    value = {'__name__': 'ops23_test', '__file__': str(HERE / module)}
    for name in ['common.py', 'baseline.py', 'package.py', module]:
        exec(compile((HERE / name).read_bytes(), str(HERE / name), 'exec'), value)
    return value


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.n = namespace()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_deployment_starts_only_in_authorized_date_and_windows(self):
        for at in ['2026-11-18T09:14', '2026-11-18T09:26', '2026-11-18T09:44', '2026-11-18T14:56']:
            self.n['window'](datetime.fromisoformat(at).replace(tzinfo=ZoneInfo('Asia/Taipei')), 'stage')
        for at in ['2026-11-17T22:14', '2026-11-18T09:13', '2026-11-18T09:27', '2026-11-18T15:14', '2026-11-19T09:14']:
            with self.subTest(at=at), self.assertRaises(self.n['WindowWait']):
                self.n['window'](datetime.fromisoformat(at).replace(tzinfo=ZoneInfo('Asia/Taipei')), 'stage')

    def test_command_time_output_satisfies_real_timer_parser_utc_contract(self):
        raw = self.n['command']([sys.executable, '-I', '-B', '-c',
                                "import time;print(time.strftime('%a %Y-%m-%d %H:%M:%S %Z', time.localtime(time.time()+900)))"])
        parsed = datetime.strptime(raw.strip(), '%a %Y-%m-%d %H:%M:%S UTC').replace(tzinfo=ZoneInfo('UTC'))
        self.assertGreater((parsed - datetime.now(ZoneInfo('UTC'))).total_seconds(), 890)

    def test_rollback_still_avoids_natural_publisher(self):
        for at in ['2026-11-18T15:14', '2026-11-18T18:26', '2026-11-18T19:56', '2026-11-18T22:44']:
            with self.assertRaises(self.n['WindowWait']):
                self.n['window'](datetime.fromisoformat(at).replace(tzinfo=ZoneInfo('Asia/Taipei')), 'rollback')

    def policy(self):
        policy = {**self.n['BINDINGS'], 'decidedAt': self.n['DECIDED_AT'], 'ownerWords': '可以',
                  'decision': {'graceDays': 3}, 'status': 'approved', 'role': 'owner'}
        raw = json.dumps(policy).encode()
        receipt = {'status': 'PASS', 'dryRun': {'policyAccepted': True, 'filingsAccepted': True,
                    'stocks': [{'code': code, 'carried': True, 'period': '2026Q2',
                                'carryUntil': '2026-12-03' if code == '2883' else '2026-11-19'} for code in ['6781', '2327', '2883']]},
                   'policySha256': self.n['sha'](raw), 'calendarFile': {'sha256': self.n['CALENDAR_SHA']},
                   'programRoot': str(self.n['ROOT'] / 'releases' / self.n['NEW']),
                   'dataRoot': str(self.n['DATA']), 'hashes': dict(self.n['BINDINGS'])}
        return raw, receipt

    def test_exact_owner_calendar_binding_and_three_carries_accepted(self):
        raw, receipt = self.policy()
        self.n['check_assembly'](raw, receipt)

    def test_source_now_contains_new_quarter_requires_operator_review(self):
        raw, receipt = self.policy()
        receipt['dryRun']['stocks'][0].update(carried=False, period='2026Q3')
        with self.assertRaisesRegex(RuntimeError, 'stock_changed_requires_assistant_review'):
            self.n['check_assembly'](raw, receipt)

    def test_rejected_or_wrong_bindings_never_install(self):
        for field in ['status', 'binding', 'calendar', 'deadline']:
            raw, receipt = self.policy()
            if field == 'status': receipt['status'] = 'REJECTED'
            if field == 'binding': receipt['hashes']['implementationSha256'] = '0' * 64
            if field == 'calendar': receipt['calendarFile']['sha256'] = '0' * 64
            if field == 'deadline': receipt['dryRun']['stocks'][0]['carryUntil'] = '2026-11-20'
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                self.n['check_assembly'](raw, receipt)

    def fixture_install(self, raw):
        code = self.n['INSTALL_CODE'].replace('/var/lib/jcv-imap', str(self.root))
        return subprocess.run([sys.executable, '-I', '-B', '-c', code, hashlib.sha256(raw).hexdigest()],
                              input=raw, capture_output=True)

    def test_exclusive_installer_preserves_existing_policy_and_mode(self):
        raw = b'{"sample":"offline fixture"}'
        result = self.fixture_install(raw)
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.root / 'policies/filing-season-carry-forward.json'
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        again = self.fixture_install(b'{"different":"must not overwrite"}')
        self.assertNotEqual(again.returncode, 0)
        self.assertEqual(path.read_bytes(), raw)

    def test_installer_refuses_symlink_policy_directory(self):
        target = self.root / 'outside'
        target.mkdir()
        (self.root / 'policies').symlink_to(target)
        self.assertNotEqual(self.fixture_install(b'fixture').returncode, 0)
        self.assertEqual(list(target.iterdir()), [])

    def test_withdrawal_refuses_foreign_policy_bytes(self):
        raw = b'owned offline fixture'
        self.assertEqual(self.fixture_install(raw).returncode, 0)
        path = self.root / 'policies/filing-season-carry-forward.json'
        code = self.n['REMOVE_CODE'].replace('/var/lib/jcv-imap', str(self.root))
        result = subprocess.run([sys.executable, '-I', '-B', '-c', code, '0' * 64], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_bytes(), raw)
        result = subprocess.run([sys.executable, '-I', '-B', '-c', code, hashlib.sha256(raw).hexdigest()], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(path.exists())

    def test_queued_job_and_writer_marker_fail_closed(self):
        self.n['DATA'] = self.root
        (self.root / 'prediction-ledger').mkdir()
        rows = {name: {**values, 'MainPID': '0', 'ControlPID': '0', 'ActiveState': 'inactive', 'Job': '', 'SubState': 'dead'}
                for name, values in self.n['BASELINE_UNITS'].items()}
        for name in self.n['TIMERS']: rows[name].update(ActiveState='active', UnitFileState='enabled')
        self.n['guard_units'](rows)
        rows['jcv-imap.service']['Job'] = '123 /org/freedesktop/systemd1/job/123'
        with self.assertRaises(self.n['WindowWait']): self.n['guard_units'](rows)
        rows['jcv-imap.service']['Job'] = ''
        (self.root / 'prediction-ledger/.writer').write_text('fixture writer')
        with self.assertRaisesRegex(RuntimeError, 'ledger_writer_marker'): self.n['guard_units'](rows)


class ReadbackTests(unittest.TestCase):
    def test_select_first_scheduled_not_latest_or_manual(self):
        n = namespace('readback.py')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            attempts = root / 'runs/attempts'
            attempts.mkdir(parents=True)
            n['DATA'] = root
            for number, (at, scheduled) in enumerate([('15:10', True), ('15:40', True), ('15:09', False)]):
                aid = '00000000-0000-0000-0000-' + str(number).zfill(12)
                started = '2026-11-18T' + at + ':00+08:00'
                start = {'schema': 'imap.attempt/v1', 'state': 'started', 'attemptId': aid,
                         'startedAt': started, 'scheduled': scheduled}
                finish = {**start, 'schema': 'imap.attempt/v1', 'state': 'finished', 'finishedAt': started}
                (attempts / (aid + '-start.json')).write_text(json.dumps(start))
                (attempts / (aid + '-finish.json')).write_text(json.dumps(finish))
            result = n['first_attempt'](n['instant']('2026-11-18T09:30:00+08:00'))
            self.assertEqual(result['start']['attemptId'], '00000000-0000-0000-0000-000000000000')

    def test_first_start_without_finish_is_not_replaced_by_later_success(self):
        n = namespace('readback.py')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            attempts = root / 'runs/attempts'
            attempts.mkdir(parents=True)
            n['DATA'] = root
            for number, at in enumerate(['15:10', '15:40']):
                aid = '00000000-0000-0000-0000-' + str(number).zfill(12)
                start = {'schema': 'imap.attempt/v1', 'state': 'started', 'attemptId': aid,
                         'startedAt': '2026-11-18T' + at + ':00+08:00', 'scheduled': True}
                (attempts / (aid + '-start.json')).write_text(json.dumps(start))
                if number == 1:
                    finish = {**start, 'state': 'finished', 'finishedAt': start['startedAt'],
                              'report': {'status': 'LOCAL_PUBLISHED'}}
                    (attempts / (aid + '-finish.json')).write_text(json.dumps(finish))
            result = n['first_attempt'](n['instant']('2026-11-18T09:30:00+08:00'))
            self.assertEqual(result['start']['attemptId'], '00000000-0000-0000-0000-000000000000')
            self.assertIsNone(result['finish'])
            self.assertIsNone(result['finishRaw'])


if __name__ == '__main__':
    unittest.main()
