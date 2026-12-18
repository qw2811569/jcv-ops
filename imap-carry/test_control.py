import hashlib
import io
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
        self.root = Path(self.temp.name).resolve()

    def test_deployment_starts_only_in_authorized_date_and_windows(self):
        for at in ['2026-11-18T09:14', '2026-11-18T09:26', '2026-11-18T09:44', '2026-11-18T14:56',
                   '2026-11-18T16:56', '2026-11-18T17:14', '2026-11-18T17:44', '2026-11-18T18:14']:
            self.n['window'](datetime.fromisoformat(at).replace(tzinfo=ZoneInfo('Asia/Taipei')), 'stage')
        for at in ['2026-11-17T22:14', '2026-11-18T09:13', '2026-11-18T09:27', '2026-11-18T15:14',
                   '2026-11-18T16:44', '2026-11-18T18:20', '2026-11-18T18:26', '2026-11-19T09:14']:
            with self.subTest(at=at), self.assertRaises(self.n['WindowWait']):
                self.n['window'](datetime.fromisoformat(at).replace(tzinfo=ZoneInfo('Asia/Taipei')), 'stage')

    def test_command_time_output_satisfies_real_timer_parser_utc_contract(self):
        at = datetime(2026, 11, 18, 9, tzinfo=ZoneInfo('UTC'))
        with patch.dict(os.environ, {'TZ': 'Asia/Taipei'}):
            raw = self.n['command']([sys.executable, '-I', '-B', '-c',
                                    "import sys, time; print(time.strftime('%a %Y-%m-%d %H:%M:%S %Z', "
                                    "time.localtime(int(sys.argv[1]) + 900)))", str(int(at.timestamp()))])
        parsed = datetime.strptime(raw.strip(), '%a %Y-%m-%d %H:%M:%S UTC').replace(tzinfo=ZoneInfo('UTC'))
        self.assertEqual((parsed - at).total_seconds(), 900)

    def test_rollback_still_avoids_natural_publisher(self):
        for at in ['2026-11-18T15:14', '2026-11-18T18:26', '2026-11-18T19:56', '2026-11-18T22:44']:
            with self.assertRaises(self.n['WindowWait']):
                self.n['window'](datetime.fromisoformat(at).replace(tzinfo=ZoneInfo('Asia/Taipei')), 'rollback')

    def gate_fixture(self):
        helper = b"def bundle_path(name):\n return name == 'bundle-manifest.json'\n"
        self.n['BASELINE_CONTROLS'][str(self.n['ROOT'] / 'bin/imap-admin')]['sha256'] = self.n['sha'](helper)
        files = {name: ('fixture:' + name).encode() for name in self.n['EXTRA_PATHS']}
        self.n['EXTRA_PATH_SHA'] = {name: self.n['sha'](raw) for name, raw in files.items()}
        files['bundle-manifest.json'] = b'{}'
        return helper, files

    def test_exact_gate_paths_accept_candidate_and_reject_neighbor_or_changed_bytes(self):
        helper, files = self.gate_fixture()
        patched = self.n['patch_gate'](helper)
        gate = self.n['candidate_gate'](patched, files, {})
        self.assertFalse(gate['bundle_path'](self.n['DOMAIN'] + 'ledger/not-approved.mjs'))
        for name in self.n['EXTRA_PATHS']:
            changed = {**files, name: files[name] + b'changed'}
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, 'extra_path_sha'):
                self.n['candidate_gate'](patched, changed, {})
        with self.assertRaisesRegex(RuntimeError, 'backup_helper_sha'):
            self.n['patch_gate'](helper + b'\n')

    def test_legacy_three_paths_reproduce_gate_failure(self):
        helper, files = self.gate_fixture()
        with self.assertRaisesRegex(RuntimeError, 'candidate_gate_paths'):
            self.n['candidate_gate'](self.n['patch_gate'](helper, self.n['EXTRA_PATHS'][:3]), files, {})

    def test_stage_checks_gate_before_intent_or_incoming_mutation(self):
        helper, files = self.gate_fixture()
        root, point = self.root / 'program', self.root / 'point'
        root.mkdir()
        point.mkdir()
        (point / 'program').mkdir()
        (point / 'program/bundle-manifest.json').write_text('{"files":[]}')
        (root / 'current').symlink_to(root / 'releases' / self.n['OLD'])
        manifest = {'files': [{'path': name, 'sha256': self.n['sha'](raw)} for name, raw in files.items()]}
        delta = [{'path': row['path'], 'beforeSha256': None, 'afterSha256': row['sha256']}
                 for row in sorted(manifest['files'], key=lambda row: row['path'])]
        changes = {root / 'bin/imap-admin': self.n['patch_gate'](helper, self.n['EXTRA_PATHS'][:3])}
        self.n.update(ROOT=root, absent_policy=lambda: None, assert_controls=lambda: None,
                      tree=lambda *_: None, archive=lambda _: (files, {}, manifest),
                      desired=lambda *_: changes,
                      DELTA_SHA=self.n['sha'](json.dumps(delta, sort_keys=True, separators=(',', ':')).encode()))
        fake_stdin = type('Input', (), {'buffer': io.BytesIO(b'closed fixture archive')})()
        with patch.object(sys, 'stdin', fake_stdin), \
                self.assertRaisesRegex(RuntimeError, 'candidate_gate_paths'):
            self.n['stage'](point, {})
        self.assertFalse(self.n['MUTATED'])
        self.assertFalse((point / 'stage-intent.json').exists())
        self.assertFalse((root / 'incoming').exists())

    def test_retry_keeps_first_stage_intent_and_records_distinct_attempt(self):
        point = self.root / 'point'
        point.mkdir()
        path = self.root / 'imap-admin'
        legacy, current = {path: b'old precise gate'}, {path: b'new precise gate'}
        raw = json.dumps({str(path): self.n['sha'](legacy[path])}).encode()
        (point / 'stage-intent.json').write_bytes(raw)
        self.n.update(trusted=lambda path, mode: path.read_bytes(),
                      desired=lambda *args, **kwargs: legacy)
        first = self.n['stage_intent'](point, {}, current)
        second = self.n['stage_intent'](point, {}, current)
        self.assertNotEqual(first, second)
        self.assertEqual((point / 'stage-intent.json').read_bytes(), raw)
        self.assertEqual(json.loads((first / 'intent.json').read_bytes())['controls'],
                         {str(path): self.n['sha'](current[path])})
        (point / 'stage-intent.json').write_text('{"foreign":"preserve"}')
        with self.assertRaisesRegex(RuntimeError, 'stage_intent_drift'):
            self.n['stage_intent'](point, {}, current)
        self.assertEqual(len(list(point.glob('stage-attempt-*'))), 2)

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

    def reviewed_quarter_fixture(self):
        raw, receipt = self.policy()
        for row in receipt['dryRun']['stocks']:
            if row['code'] in {'6781', '2327'}:
                row.update(carried=False, period='2026Q3')
        return raw, receipt

    def test_explicit_quarter_confirmation_only_accepts_reviewed_profile(self):
        raw, receipt = self.reviewed_quarter_fixture()
        self.n['check_assembly'](raw, receipt, approve_new_quarter_rows=True)
        for field in ['status', 'acceptance', 'period', 'carry', 'deadline']:
            changed = json.loads(json.dumps(receipt))
            if field == 'status': changed['status'] = 'REJECTED'
            if field == 'acceptance': changed['dryRun']['filingsAccepted'] = False
            if field == 'period': changed['dryRun']['stocks'][0]['period'] = '2026Q2'
            if field == 'carry': changed['dryRun']['stocks'][2]['carried'] = False
            if field == 'deadline': changed['dryRun']['stocks'][2]['carryUntil'] = '2026-12-04'
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                self.n['check_assembly'](raw, changed, approve_new_quarter_rows=True)

    def test_review_receipt_stays_immutable_and_verify_uses_persisted_confirmation(self):
        raw, receipt = self.reviewed_quarter_fixture()
        assembly_id = '012345abcdef'
        scratch = self.root / ('assembly-' + assembly_id)
        scratch.mkdir()
        receipt_raw = json.dumps(receipt).encode()
        pins = {'assemblyId': assembly_id, 'policySha256': self.n['sha'](raw),
                'receiptSha256': self.n['sha'](receipt_raw)}
        self.n.update(REVIEWED_NEW_QUARTER=pins, POLICY=self.root / 'policy.json',
                      trusted=lambda path, mode: path.read_bytes())
        record = {**pins, 'scratch': str(scratch), 'status': 'ASSEMBLY_REVIEW_REQUIRED',
                  'reasonCode': 'stock_changed_requires_assistant_review', 'exitCode': 0}
        record_path = scratch / 'operator-receipt.json'
        record_path.write_text(json.dumps(record))
        before = record_path.read_bytes()
        (scratch / 'filing-season-carry-forward.json').write_bytes(raw)
        (scratch / 'filing-season-carry-forward.json.receipt.json').write_bytes(receipt_raw)
        with self.assertRaisesRegex(RuntimeError, 'assembly_not_approved'):
            self.n['installed_evidence'](self.root, assembly_id)
        self.assertEqual(self.n['installed_evidence'](self.root, assembly_id, approve_new_quarter_rows=True)[1], raw)
        (self.root / 'install-intent.json').write_text(json.dumps({'assemblyId': assembly_id, 'approveNewQuarterRows': True}))
        self.assertEqual(self.n['installed_evidence'](self.root)[1], raw)
        self.assertEqual(record_path.read_bytes(), before)
        for field in ['exitCode', 'reasonCode', 'policySha256', 'receiptSha256']:
            changed = {**record, field: 1 if field == 'exitCode' else 'unapproved'}
            record_path.write_text(json.dumps(changed))
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                self.n['installed_evidence'](self.root, assembly_id, approve_new_quarter_rows=True)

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
    def write_attempt(self, n, root, number, at, *, scope='critical-early', status='LOCAL_PUBLISHED', finished=True):
        directory = root / 'runs/attempts'
        directory.mkdir(parents=True, exist_ok=True)
        n['DATA'] = root
        aid = '00000000-0000-0000-0000-' + str(number).zfill(12)
        start = {'schema': 'imap.attempt/v1', 'state': 'started', 'attemptId': aid,
                 'startedAt': '2026-11-18T' + at + ':00+08:00', 'scheduled': True, 'historicalReplay': False}
        (directory / (aid + '-start.json')).write_text(json.dumps(start))
        report = {'attemptId': aid, 'status': status, 'scope': scope, 'historicalReplay': False,
                  'stopDetail': {'code': 'C11'} if status == 'STOP' else {}}
        if finished:
            finish = {**start, 'state': 'finished', 'finishedAt': start['startedAt'], 'report': report}
            (directory / (aid + '-finish.json')).write_text(json.dumps(finish))
        return report

    def test_split_journal_json_reassembles_nested_report_and_isolates_stderr(self):
        n = namespace('readback.py')
        report = {'attemptId': '00000000-0000-0000-0000-000000000001', 'status': 'LOCAL_PUBLISHED',
                  'directions': [{'scores': {'total': '42'}}], 'scope': 'full'}
        rows = []
        for line in json.dumps(report, indent=2, sort_keys=True).split('\n'):
            rows.append({'_SYSTEMD_INVOCATION_ID': 'a' * 32, '_STREAM_ID': 'stdout', 'MESSAGE': line})
            rows.append({'_SYSTEMD_INVOCATION_ID': 'a' * 32, '_STREAM_ID': 'stderr', 'MESSAGE': 'offline fixture warning'})
        ids, matched = n['journal_binding'](rows, report)
        self.assertEqual(ids, ['a' * 32])
        self.assertEqual(len(matched), 1)
        self.assertTrue(matched[0]['completeJson'])

    def test_partial_disagreeing_or_multiple_invocations_do_not_prove_report(self):
        n = namespace('readback.py')
        report = {'attemptId': '00000000-0000-0000-0000-000000000001', 'status': 'LOCAL_PUBLISHED'}
        lines = json.dumps(report, indent=2).split('\n')
        cases = [
            [{'_SYSTEMD_INVOCATION_ID': 'a' * 32, 'MESSAGE': line} for line in lines[:-1]],
            [{'_SYSTEMD_INVOCATION_ID': 'a' * 32, 'MESSAGE': json.dumps({**report, 'status': 'STOP'})}],
            [{'_SYSTEMD_INVOCATION_ID': ident * 32, 'MESSAGE': json.dumps(report)} for ident in ['a', 'b']],
        ]
        for rows in cases:
            with self.assertRaises(RuntimeError): n['journal_binding'](rows, report)

    def test_early_and_full_slots_are_distinct_and_early_stop_is_retained(self):
        n = namespace('readback.py')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            early = self.write_attempt(n, root, 0, '15:10', status='STOP')
            self.write_attempt(n, root, 1, '15:40', status='EARLY_ALREADY_PUBLISHED')
            full = self.write_attempt(n, root, 2, '18:30', scope='full')
            after = n['instant']('2026-11-18T09:30:00+08:00')
            values = n['scheduled_attempts'](after)
            first, _ = n['select_phase'](values, after, 'first')
            selected, context = n['select_phase'](values, after, 'full')
            self.assertEqual(first['start']['attemptId'], early['attemptId'])
            self.assertEqual(selected['start']['attemptId'], full['attemptId'])
            self.assertEqual(context['firstNaturalAttempt']['status'], 'STOP')
            self.assertEqual(context['precedingNaturalAttempts'][0]['status'], 'STOP')

    def test_missing_1830_finish_or_start_cannot_be_replaced_by_2000_success(self):
        for started in [True, False]:
            n = namespace('readback.py')
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                self.write_attempt(n, root, 0, '15:10')
                if started: self.write_attempt(n, root, 1, '18:30', scope='full', finished=False)
                self.write_attempt(n, root, 2, '20:00', scope='full')
                after = n['instant']('2026-11-18T09:30:00+08:00')
                selected, _ = n['select_phase'](n['scheduled_attempts'](after), after, 'full')
                if started:
                    self.assertEqual(selected['start']['startedAt'], '2026-11-18T18:30:00+08:00')
                    self.assertIsNone(selected['finish'])
                else:
                    self.assertIsNone(selected)

    def test_earliest_unfinished_start_still_blocks_full_phase(self):
        n = namespace('readback.py')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            early = self.write_attempt(n, root, 0, '15:10', finished=False)
            self.write_attempt(n, root, 1, '18:30', scope='full')
            after = n['instant']('2026-11-18T09:30:00+08:00')
            selected, _ = n['select_phase'](n['scheduled_attempts'](after), after, 'full')
            self.assertEqual(selected['start']['attemptId'], early['attemptId'])
            self.assertIsNone(selected['finish'])

    def test_consumer_accepts_realistic_early_public_bytes_without_claiming_full(self):
        from types import SimpleNamespace
        n = namespace('readback.py')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            program, data, site = root / 'program', root / 'data', root / 'site'
            release = program / 'releases' / n['NEW']
            release.mkdir(parents=True)
            (program / 'current').symlink_to(release)
            point_path = program / 'backups/ops23-fixture'
            point_path.mkdir(parents=True)
            class Point:
                parent, name = point_path.parent, point_path.name
                def lstat(self): return SimpleNamespace(st_mode=0o40700, st_uid=0)
                def __truediv__(self, name): return point_path / name
            n.update(ROOT=program, DATA=data, SITE=site, POLICY=data / 'policy.json',
                     BASELINE_CONTROLS={}, BASELINE_UNITS={}, identity=lambda: {'fixture': True},
                     units=lambda: {}, tree=lambda *args: None)
            data.mkdir()
            n['POLICY'].write_bytes(b'{}')
            installed = {'candidate': n['NEW'], 'status': 'POLICY_INSTALLED_NATURAL_PUBLISH_PENDING',
                         'at': '2026-11-18T09:30:00+08:00', 'policySha256': n['sha'](b'{}')}
            (point_path / 'installed.json').write_text(json.dumps(installed))
            (point_path / 'staged.json').write_text(json.dumps({'controls': {str(program / 'bin/imap-admin'): 'fixture',
                                                                                   str(program / 'approved-bundles.json'): 'fixture'}}))
            report = self.write_attempt(n, data, 0, '15:10')
            rid = '20261118-1510-12345678'
            gates = ['G-CAL-01', 'G-DATA-01', 'G-DATA-02', 'G-DATA-03', 'G-ENG-01', 'G-ENG-02', 'G-DET-01', 'G-PUB-01']
            report.update(releaseId=rid, runDate='2026-11-18', date='2026-11-18', gates=gates)
            finish_path = data / 'runs/attempts' / (report['attemptId'] + '-finish.json')
            finish = json.loads(finish_path.read_bytes()); finish['report'] = report
            finish_path.write_text(json.dumps(finish))
            folder = site / 'releases' / rid
            folder.mkdir(parents=True)
            files = {'index.html': b'<html>OFFLINE EARLY FIXTURE</html>',
                     'packet.json': json.dumps({'releaseId': rid, 'directions': [{'representative': {'code': '2330'}}]}).encode(),
                     'release.json': json.dumps({'releaseId': rid, 'scope': 'critical-early'}).encode()}
            for name, raw in files.items(): (folder / name).write_bytes(raw)
            (site / 'current').symlink_to('releases/' + rid)
            manifest = {'schema': 'imap.internal-release/v1', 'scope': 'critical-early', 'releaseId': rid, 'gates': gates,
                        'files': {name: {'sha256': n['sha'](raw), 'bytes': len(raw)} for name, raw in files.items()}}
            (data / 'manifests').mkdir(); (data / 'manifests' / (rid + '.json')).write_text(json.dumps(manifest))
            inputs = data / 'calculations' / rid
            inputs.mkdir(parents=True)
            (inputs / 'inputs.json').write_text(json.dumps({'releaseId': rid, 'runDate': '2026-11-18',
                'filings': {'stocks': [{'code': code, 'period': '2026Q2', 'periodEnd': '2026-06-30'} for code in ['6781', '2327', '2883']]}}))
            rows = [{'_SYSTEMD_INVOCATION_ID': 'a' * 32, '_STREAM_ID': 'stdout', 'MESSAGE': line}
                    for line in json.dumps(report, indent=2).split('\n')]
            n['command'] = lambda *args, **kwargs: '\n'.join(json.dumps(row) for row in rows)
            result = n['readback'](Point(), 'first')
            self.assertEqual(result['status'], 'NATURAL_EARLY_PUBLICATION_VERIFIED_FULL_PENDING')
            self.assertFalse(result['fullAcceptance'])
            self.assertEqual(result['readbackChecksStatus'], 'PASS_CRITICAL_EARLY_FULL_PENDING')
            self.assertTrue(all(not stock['publicInThisScope'] for stock in result['stocks']))
            full = self.write_attempt(n, data, 1, '18:30', scope='full')
            full_rid = '20261118-1830-87654321'
            full.update(releaseId=full_rid, runDate='2026-11-18', date='2026-11-18', gates=gates)
            full_finish = data / 'runs/attempts' / (full['attemptId'] + '-finish.json')
            finish = json.loads(full_finish.read_bytes()); finish['report'] = full
            full_finish.write_text(json.dumps(finish))
            full_folder = site / 'releases' / full_rid
            full_folder.mkdir()
            files = {'index.html': b'<html>OFFLINE FULL FIXTURE</html>',
                     'packet.json': json.dumps({'releaseId': full_rid, 'directions': [
                         {'representative': {'code': code}} for code in ['6781', '2327', '2883']]}).encode(),
                     'release.json': json.dumps({'releaseId': full_rid, 'scope': 'full'}).encode()}
            for name, raw in files.items(): (full_folder / name).write_bytes(raw)
            (site / 'current').unlink()
            (site / 'current').symlink_to('releases/' + full_rid)
            manifest.update(releaseId=full_rid, scope='full',
                            files={name: {'sha256': n['sha'](raw), 'bytes': len(raw)} for name, raw in files.items()})
            (data / 'manifests' / (full_rid + '.json')).write_text(json.dumps(manifest))
            full_inputs = data / 'calculations' / full_rid
            full_inputs.mkdir()
            saved = json.loads((inputs / 'inputs.json').read_bytes()); saved['releaseId'] = full_rid
            (full_inputs / 'inputs.json').write_text(json.dumps(saved))
            rows = [{'_SYSTEMD_INVOCATION_ID': 'b' * 32, '_STREAM_ID': 'stdout', 'MESSAGE': line}
                    for line in json.dumps(full, indent=2).split('\n')]
            n['command'] = lambda *args, **kwargs: '\n'.join(json.dumps(row) for row in rows)
            result = n['readback'](Point(), 'full')
            self.assertEqual(result['status'], 'NATURAL_PUBLICATION_VERIFIED')
            self.assertTrue(result['fullAcceptance'])
            self.assertEqual(result['firstNaturalAttempt']['attemptId'], report['attemptId'])
            self.assertEqual(result['attempt']['attemptId'], full['attemptId'])

    def test_select_first_scheduled_not_latest_or_manual(self):
        n = namespace('readback.py')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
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
            root = Path(directory).resolve()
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
