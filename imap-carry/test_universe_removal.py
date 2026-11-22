import argparse
import base64
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import gzip
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
DAY = '2026-11-19'
CODE = '1589'
STOCK = {'code': CODE, 'name': 'TEST-KY', 'officialName': 'TEST 能源有限公司', 'market': 'TWSE'}
ANNOUNCEMENT = {'Code': CODE, 'Company': STOCK['officialName'], 'DelistingDate': '1151118'}
FULL_ID = '11111111-1111-4111-8111-111111111111'
NEXT_ID = '22222222-2222-4222-8222-222222222222'
OTHER_ID = '33333333-3333-4333-8333-333333333333'
PINNED_P4 = False


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode()


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json_bytes(value))


def sample_tar(script, raw):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w') as archive:
        member = tarfile.TarInfo(script)
        member.size = len(raw)
        archive.addfile(member, io.BytesIO(raw))
    return stream.getvalue()


def load_outer():
    spec = importlib.util.spec_from_file_location('ops26_transport', HERE / 'outer-operate-ops26.py')
    outer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(outer)
    return outer


class UniverseRemovalTests(unittest.TestCase):
    def setUp(self):
        self.n = {'__name__': 'ops26_offline'}
        for name in ['common.py', 'universe_removal.py']:
            exec(compile((HERE / name).read_bytes(), str(HERE / name), 'exec'), self.n)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data = self.root / 'data'
        self.n['DATA'] = self.data
        self.site = self.root / 'physical-site'
        self.n['SITE'] = self.site
        self.n['taipei_now'] = lambda: self.at(18, 44)
        self.n['trusted_probe_node'] = lambda: self.root / 'synthetic-node'
        self.n['identity'] = lambda: {'instance/name': 'SYNTHETIC'}
        self.n['check_publishers_idle'] = lambda: None

    def at(self, hours, minutes, seconds=0, day=20):
        return datetime(2026, 11, day, hours, minutes, seconds, tzinfo=self.n['TAIPEI'])

    def attempt(self, aid=FULL_ID, day=DAY, clock='10:30', scope='full', scheduled=True,
                historical=False, finish=True):
        start = {'schema': 'imap.attempt/v1', 'attemptId': aid, 'startedAt': day + 'T' + clock + ':00.000Z'}
        directory = self.data / 'runs/attempts'
        put(directory / (aid + '-start.json'), {**start, 'state': 'started', 'scheduled': scheduled,
                                               'historicalReplay': historical, 'runDate': day})
        path = directory / (aid + '-finish.json')
        if finish:
            put(path, {**start, 'state': 'finished', 'finishedAt': day + 'T' + clock + ':40.000Z',
                       'report': {'status': 'STOP', 'scope': scope, 'attemptId': aid, 'date': day,
                                  'reasonCode': 'G-DATA-03', 'stopDetail': {'code': 'C05'}}})
        return path

    def cas(self, url, document, second):
        raw = json_bytes(document)
        digest = self.n['sha'](raw)
        target = self.data / 'raw' / (digest + '.json.gz')
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(gzip.compress(raw, mtime=0))
        index = json_bytes({'schema': 'imap.raw-index/v1', 'url': url, 'sha256': digest,
                            'bytes': len(raw), 'fetchedAt': DAY + f'T10:30:{second:02}.000Z'})
        (self.data / 'indices' / (self.n['sha'](index) + '.json')).write_bytes(index)

    def fixture(self):
        path = self.attempt()
        (self.data / 'indices').mkdir()
        release = '20261119-1510-12345678'
        market = {'schema': 'imap.market/v1', 'tradeDate': '2026-11-13', 'stocks': [STOCK]}
        put(self.data / 'manifests' / (release + '.json'),
            {'schema': 'imap.internal-release/v1', 'scope': 'critical-early', 'releaseId': release,
             'inputs': {'fullMarketSha256': self.n['sha'](json_bytes(market))}})
        put(self.data / 'calculations' / release / 'inputs.json',
            {'scope': 'critical-early', 'releaseId': release, 'fullMarket': market})
        at = DAY + 'T10:30:35.000Z'
        put(self.site / 'status.json', {'schema': 'imap.status/v1', 'status': 'stopped', 'scope': 'full',
                                       'reasonCode': 'G-DATA-03', 'activeReleaseId': release,
                                       'lastAttemptAt': at,
                                       'lastFailure': {'reasonCode': 'G-DATA-03', 'attemptedAt': at}})
        (self.data / 'site').symlink_to(self.site, target_is_directory=True)
        for url in ['https://openapi.twse.com.tw/v1/opendata/t187ap03_L',
                    'https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O']:
            self.cas(url, [{'公司代號': '9999', '公司簡稱': 'TEST', '產業別': 'TEST'}], 11)
        self.cas(self.n['TWSE_DELISTING'], [ANNOUNCEMENT], 12)
        self.cas(self.n['TWSE_DELISTING'], [], 13)
        return path

    def data_snapshot(self):
        return {path.relative_to(self.data): (path.stat().st_mode, path.stat().st_mtime_ns,
                                              path.read_bytes() if path.is_file() else None)
                for path in self.data.rglob('*')}

    def make_historical_receipt(self, path):
        outer = load_outer()
        status = 'NATURAL_ATTEMPT_STOP_RECORDED'
        directory = self.root / 'readback'
        raw = json_bytes({'status': status, 'attempt': {'attemptId': FULL_ID, 'scope': 'full', 'status': 'STOP'},
                          'readbackPhase': 'full', 'identity': outer.PRODUCTION_IDENTITY, 'scheduled': True,
                          'finishPath': str(path), 'finishSha256': self.n['sha'](path.read_bytes()),
                          'siteCurrent': 'releases/20261119-1510-12345678', 'at': DAY + 'T10:44:05.000Z',
                          'journalInvocation': ['1' * 32], 'mutationStarted': False, 'runtimeChanged': False})
        put(directory / 'transport.json', {'action': 'readback', 'status': 'REMOTE_RESULT_RECORDED',
                                           'nativeStatus': status, 'readbackPhase': 'full',
                                           'controlManifestSha256': outer.OPS25_CONTROL_SHA, 'stdoutSha256': outer.sha(raw),
                                           'sshDispatched': True, 'sshExitCode': 0, 'mutationStarted': False})
        (directory / 'stdout.txt').write_bytes(raw)
        return directory, outer.read_baseline_receipt(directory, self.data)

    def test_full_selector_uses_natural_taipei_slot_and_explicit_date(self):
        first = self.attempt()
        next_day = self.attempt(NEXT_ID, '2026-11-20')
        self.attempt(OTHER_ID, clock='12:00')
        self.attempt('44444444-4444-4444-8444-444444444444', clock='08:40', scope='critical-early')
        self.attempt('55555555-5555-4555-8555-555555555555', clock='10:32', scheduled=False)
        self.attempt('66666666-6666-4666-8666-666666666666', clock='10:32', historical=True)
        self.assertEqual(self.n['find_full_finish'](DAY), (first, self.n['sha'](first.read_bytes()), json.loads(first.read_bytes())))
        self.assertEqual(self.n['find_full_finish']('2026-11-20')[0], next_day)

    def test_selector_stops_on_absent_incomplete_ambiguous_or_mismatched_finish(self):
        first = self.attempt(scope='critical-early')
        with self.assertRaisesRegex(RuntimeError, 'probe_full_attempt_missing'):
            self.n['find_full_finish'](DAY)
        first = self.attempt()
        self.attempt(OTHER_ID, clock='10:35', finish=False)
        with self.assertRaisesRegex(RuntimeError, 'probe_natural_attempt_incomplete'):
            self.n['find_full_finish'](DAY)
        self.attempt(OTHER_ID, clock='10:35')
        with self.assertRaisesRegex(RuntimeError, 'probe_full_attempt_ambiguous'):
            self.n['find_full_finish'](DAY)
        finish = json.loads(first.read_bytes())
        finish['report']['attemptId'] = NEXT_ID
        put(first, finish)
        with self.assertRaisesRegex(RuntimeError, 'probe_attempt_pair'):
            self.n['find_full_finish'](DAY)

    def test_windows_reject_watchdog_and_publisher_with_boundary_budget(self):
        for hour, minute in [(12, 5), (12, 13), (12, 27), (12, 35), (12, 43), (12, 57),
                             (15, 14), (15, 44), (16, 14), (16, 44), (22, 44)]:
            with self.subTest(hour=hour, minute=minute):
                self.assertTrue(self.n['wait_reason'](self.at(hour, minute)))
        for hour, minute in [(12, 14), (12, 26), (12, 44), (12, 56), (15, 21), (16, 51), (18, 44)]:
            self.assertIsNone(self.n['wait_reason'](self.at(hour, minute)))
        self.assertIsNone(self.n['wait_reason'](self.at(10, 14, day=21)))
        self.assertEqual(self.n['probe_budget'](self.at(12, 26, 45)), 15)

    def test_native_window_and_archive_sha_stop_before_identity_or_temp(self):
        self.n['identity'] = lambda: self.fail('host identity or extraction reached')
        self.n['taipei_now'] = lambda: self.at(12, 5)
        with patch.object(sys, 'stdin', object()), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.n['main']({'date': DAY, 'stockCode': CODE}, None), 75)
        self.assertEqual(json.loads(output.getvalue())['status'], 'WAIT_WINDOW')
        self.n['taipei_now'] = lambda: self.at(18, 44)
        with self.assertRaisesRegex(RuntimeError, 'probe_archive_sha'):
            self.n['execute_probe'](b'I' * self.n['PROBE_ARCHIVE_BYTES'], DAY, CODE)

    def test_window_budget_exhaustion_returns_wait_window(self):
        self.n['execute_probe'] = lambda *args: self.n['require'](False, 'operation_deadline')
        with patch.object(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO())), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.n['main']({'date': DAY, 'stockCode': CODE}, None), 75)
        self.assertEqual(json.loads(output.getvalue())['status'], 'WAIT_WINDOW')

    def test_physical_site_status_cannot_supply_a_baseline_for_a_different_attempt(self):
        path = self.fixture()
        finish = json.loads(path.read_bytes())
        status_path = self.site / 'status.json'
        status = json.loads(status_path.read_bytes())
        expected = {'releaseId': status['activeReleaseId'], 'siteStatusSha256': self.n['sha'](status_path.read_bytes())}
        self.assertEqual(self.n['baseline_from_physical_site'](finish), expected)
        status['lastAttemptAt'] = status['lastFailure']['attemptedAt'] = DAY + 'T12:00:05Z'
        put(status_path, status)
        self.assertIsNone(self.n['baseline_from_physical_site'](finish))

    def test_current_pointer_only_supplies_a_baseline_if_it_predates_the_attempt(self):
        self.fixture()
        current = self.site / 'current'
        release = '20261119-1510-12345678'
        current.symlink_to('releases/' + release)
        info = current.lstat()
        site_link = (self.data / 'site').lstat()
        at = datetime.fromtimestamp(info.st_ctime, tz=timezone.utc)
        resolve = self.n['baseline_from_unchanged_current']
        self.assertEqual(resolve({'startedAt': (at + timedelta(seconds=1)).isoformat()}),
                         {'releaseId': release, 'source': 'unchanged-current-pointer',
                          'currentPointer': {'mtimeNs': info.st_mtime_ns, 'ctimeNs': info.st_ctime_ns},
                          'siteLink': {'mtimeNs': site_link.st_mtime_ns, 'ctimeNs': site_link.st_ctime_ns}})
        self.assertIsNone(resolve({'startedAt': (at - timedelta(seconds=1)).isoformat()}))
        current.unlink()
        current.symlink_to('../releases/' + release)
        self.assertIsNone(resolve({'startedAt': (at + timedelta(minutes=1)).isoformat()}))

    def test_historical_receipt_rejects_tampered_stdout_or_wrong_attempt(self):
        path = self.fixture()
        directory, historical = self.make_historical_receipt(path)
        finish_sha = self.n['sha'](path.read_bytes())
        finish = json.loads(path.read_bytes())
        wanted = {'releaseId': '20261119-1510-12345678', 'readbackEvidence': historical['readbackEvidence']}
        self.assertEqual(self.n['baseline_from_readback'](historical, path, finish_sha, finish), wanted)
        for key, wrong in [('attemptId', NEXT_ID), ('finishSha256', '0' * 64), ('readbackAt', DAY + 'T12:00:05Z')]:
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, 'probe_baseline_readback_attempt'):
                self.n['baseline_from_readback'](historical | {key: wrong}, path, finish_sha, finish)
        native = directory / 'stdout.txt'
        native.write_bytes(native.read_bytes() + b' ')
        with self.assertRaisesRegex(RuntimeError, 'probe_baseline_receipt_provenance'):
            load_outer().read_baseline_receipt(directory, self.data)

    def test_post_finish_readback_cannot_pick_release_after_rollback(self):
        path = self.fixture()
        _, historical = self.make_historical_receipt(path)
        current = self.site / 'current'
        current.symlink_to(historical['siteCurrent'])
        switched = datetime.fromisoformat(DAY + 'T10:43:00+00:00').timestamp()
        os.utime(current, (switched, switched), follow_symlinks=False)
        status_path = self.site / 'status.json'
        status = json.loads(status_path.read_bytes())
        status['lastAttemptAt'] = status['lastFailure']['attemptedAt'] = DAY + 'T10:43:00Z'
        put(status_path, status)

        content = b'probe fixture'
        self.n.update(PROBE_ARCHIVE_SHA=self.n['sha'](content), PROBE_ARCHIVE_BYTES=len(content),
                      extract_probe=lambda *args: None)
        output = json_bytes({'attempt': {'attemptId': FULL_ID}, 'code': CODE, 'baseline': {'releaseId': 'unknown'}})
        node_result = subprocess.CompletedProcess([], 0, output, b'')
        with patch.object(subprocess, 'run', return_value=node_result) as run:
            receipt = self.n['execute_probe'](content, DAY, CODE, historical)
        self.assertIsNone(receipt['baselineBinding'])
        self.assertEqual(run.call_args.args[0][-1], CODE)

    def test_exact_proof_excerpt_binds_the_same_attempt(self):
        outer = load_outer()
        path = self.fixture()
        finish_sha = self.n['sha'](path.read_bytes())
        directory = self.root / 'proof'
        projection = directory / 'ops25-proof-excerpt.json'
        put(projection, {'attemptId': FULL_ID, 'siteCurrent': 'releases/20261119-1510-12345678',
                         'finishSha256': finish_sha})
        with self.assertRaisesRegex(RuntimeError, 'probe_baseline_proof_sha'):
            outer.read_baseline_receipt(directory, self.data)
        digest = outer.sha(projection.read_bytes())
        with patch.object(outer, 'OPS25_PROOF_SHA', digest):
            historical = outer.read_baseline_receipt(directory, self.data)
        bound = self.n['baseline_from_readback'](historical, path, finish_sha, json.loads(path.read_bytes()))
        self.assertEqual(bound, {'releaseId': '20261119-1510-12345678',
                                 'readbackEvidence': {'source': 'OPS-25 proof v3 excerpt', 'sha256': digest}})

    def test_default_receipt_is_outside_checkout_and_manual_override_skips_it(self):
        path = self.fixture()
        directory, historical = self.make_historical_receipt(path)
        outer = load_outer()
        root = self.root / 'persistent'
        root.mkdir()
        (root / DAY).mkdir()
        args = argparse.Namespace(baseline_readback=None, baseline_release_id=None)
        with patch.object(outer, 'BASELINE_READBACK_ROOT', root):
            self.assertIsNone(outer.select_baseline_readback(args, DAY, self.data))
            directory.rename(root / DAY)
            self.assertEqual(outer.select_baseline_readback(args, DAY, self.data), historical)
            args.baseline_release_id = '20261119-1640-01234567'
            self.assertIsNone(outer.select_baseline_readback(args, DAY, self.data))

    def test_finish_recheck_crossing_the_window_cannot_return_success(self):
        path = self.fixture()
        content = b'probe fixture'
        self.n.update(PROBE_ARCHIVE_SHA=self.n['sha'](content), PROBE_ARCHIVE_BYTES=len(content),
                      extract_probe=lambda *args: None)
        read = self.n['read']
        ran_node = False

        def run(*args, **kwargs):
            nonlocal ran_node
            ran_node = True
            output = {'attempt': {'attemptId': FULL_ID}, 'code': CODE, 'baseline': {'releaseId': 'unknown'}}
            return subprocess.CompletedProcess([], 0, json_bytes(output), b'')

        def finish_crosses_window(file):
            if file == path and ran_node:
                self.n['taipei_now'] = lambda: self.at(18, 57)
            return read(file)

        self.n['read'] = finish_crosses_window
        with patch.object(subprocess, 'run', side_effect=run), \
                patch.object(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(content))), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.n['main']({'date': DAY, 'stockCode': CODE}, None), 75)
        self.assertTrue(ran_node)
        self.assertEqual(json.loads(output.getvalue())['status'], 'WAIT_WINDOW')

    def test_outer_response_at_window_end_is_wait_and_retains_probe(self):
        outer = load_outer()
        manifest = HERE / 'ops26-control.manifest'
        args = argparse.Namespace(control_manifest=manifest, expected_control_sha=outer.sha(manifest.read_bytes()),
                                  date=DAY, stock_code=CODE, baseline_readback=None, baseline_release_id=None,
                                  dry_run=False)
        probe_bytes = json_bytes({
            'attempt': {'tradeDate': DAY},
            'baseline': {'tradeDate': 'unknown', 'releaseId': 'unknown', 'row': 'unknown'},
            'profiles': {market: {'contains': False} for market in ['TWSE', 'TPEx']},
            'officialActions': [],
        })
        native_bytes = json_bytes({
            'status': self.n['PROBE_RECORDED'], 'mutationStarted': False, 'runtimeChanged': False,
            'archiveSha256': self.n['PROBE_ARCHIVE_SHA'], 'archiveCommit': self.n['PROBE_COMMIT'],
            'finishPath': 'synthetic', 'finishSha256': 'a' * 64, 'baselineBinding': None,
            'probeStdoutBase64': base64.b64encode(probe_bytes).decode('ascii'),
        })
        sources = {
            outer.NATIVE[-1]: self.n,
            outer.LEGACY: {'shared_check': lambda directory: {'status': 'PASS'}},
            outer.SSH: {'ssh_command': lambda *args: ['synthetic-ssh']},
        }
        self.n['build_probe_archive'] = lambda: b'synthetic'
        for received_at, expected in [(self.at(18, 56, 59), 0), (self.at(18, 57), 75)]:
            with self.subTest(received_at=received_at):
                directory = self.root / str(received_at.minute)
                directory.mkdir()
                receipt = {'sshDispatched': False}
                self.n['taipei_now'] = lambda: self.at(18, 56, 58)

                def run(*args, **kwargs):
                    self.n['taipei_now'] = lambda: received_at
                    return subprocess.CompletedProcess([], 0, native_bytes, b'')

                with patch.object(outer.os, 'uname', return_value=SimpleNamespace(nodename='jcv-code-dev')), \
                        patch.object(outer, 'BASELINE_READBACK_ROOT', self.root / 'missing'), \
                        patch.object(outer, 'load_verified', side_effect=lambda raw, name: sources[name]), \
                        patch.object(outer.subprocess, 'run', side_effect=run), redirect_stdout(io.StringIO()):
                    self.assertEqual(outer.perform(args, directory, receipt), expected)
                self.assertEqual(receipt['status'], 'WAIT_WINDOW' if expected else 'REMOTE_RESULT_RECORDED')
                self.assertEqual(receipt['nativeStatus'], self.n['PROBE_RECORDED'])
                self.assertEqual((directory / 'stdout.txt').read_bytes(), native_bytes)
                self.assertEqual((directory / 'probe.json').read_bytes(), probe_bytes)
                self.assertEqual(receipt['probeSha256'], outer.sha(probe_bytes))
                if expected:
                    self.assertEqual(receipt['reasonCode'], 'remote_response_outside_window')

    def test_outer_transport_receipt_crossing_window_is_wait(self):
        outer = load_outer()
        outer.REPO = self.root
        now = self.at(18, 56, 59)
        write = outer.write

        def write_delayed(path, raw):
            nonlocal now
            write(path, raw)
            if path.name == 'transport.json':
                now = self.at(18, 57)

        def perform(args, directory, receipt):
            receipt.update(sshDispatched=True, status='REMOTE_RESULT_RECORDED', nativeStatus=self.n['PROBE_RECORDED'],
                           windowEnd=self.at(18, 57).isoformat(), responseReceivedAt=now.isoformat())
            write(directory / 'probe.json', b'original probe')
            return 0

        argv = ['outer', outer.PROBE_ACTION, '--control-manifest', 'manifest', '--expected-control-sha', 'test']
        with patch.object(sys, 'argv', argv), patch.object(outer, 'perform', side_effect=perform), \
                patch.object(outer, 'write', side_effect=write_delayed), \
                patch.object(outer, 'datetime', wraps=datetime) as clock, redirect_stdout(io.StringIO()) as output:
            clock.now.side_effect = lambda tz: now.astimezone(tz)
            self.assertEqual(outer.main(), 75)
        receipt = json.loads(output.getvalue())
        self.assertEqual(receipt['status'], 'WAIT_WINDOW')
        self.assertEqual(receipt['nativeStatus'], self.n['PROBE_RECORDED'])
        directory = Path(receipt['directory'])
        self.assertEqual(json.loads((directory / 'transport.json').read_bytes()), receipt)
        self.assertEqual((directory / 'probe.json').read_bytes(), b'original probe')

    def test_fixed_ssh_wrapper_invokes_the_native_reader(self):
        outer = load_outer()
        manifest = HERE / 'ops26-control.manifest'
        source = outer.verified_sources(manifest, outer.sha(manifest.read_bytes()))
        native = b'\n'.join(source[name] for name in outer.NATIVE)
        native += b'\ndef taipei_now():\n    return datetime(2026, 11, 20, 12, 5, tzinfo=TAIPEI)\n'
        argv = outer.load_verified(source[outer.SSH], outer.SSH)['ssh_command'](
            native, json_bytes({'date': DAY, 'stockCode': CODE}), None)
        remote = shlex.split(argv[-1])
        self.assertEqual(remote[:6], ['sudo', '-n', '/usr/bin/python3', '-I', '-B', '-c'])
        with redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit) as exit_error:
            exec(compile(remote[-1], '<synthetic-fixed-ssh-wrapper>', 'exec'), {'__name__': '__main__'})
        self.assertEqual(exit_error.exception.code, 75)
        self.assertEqual(json.loads(output.getvalue())['status'], 'WAIT_WINDOW')

    def test_control_manifest_and_local_archive_sha_fail_before_ssh(self):
        outer = load_outer()
        host = patch.object(outer.os, 'uname', return_value=SimpleNamespace(nodename='jcv-code-dev'))
        host.start()
        self.addCleanup(host.stop)
        manifest = HERE / 'ops26-control.manifest'
        args = argparse.Namespace(action=outer.PROBE_ACTION, control_manifest=manifest, date=None,
                                  stock_code=None, baseline_readback=None, baseline_release_id=None,
                                  expected_control_sha='0' * 64, dry_run=True)
        receipt = {'sshDispatched': False}
        with patch.object(outer.subprocess, 'run', side_effect=AssertionError('unexpected process')):
            with self.assertRaisesRegex(RuntimeError, 'control_manifest_sha'):
                outer.perform(args, self.root, receipt)
        args.expected_control_sha = outer.sha(manifest.read_bytes())
        with patch.object(outer.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, b'bad', b'')) as git:
            with self.assertRaisesRegex(RuntimeError, 'probe_archive_sha'):
                outer.perform(args, self.root, receipt)
        self.assertEqual(git.call_count, 1)
        self.assertEqual(git.call_args.args[0][3], 'archive')
        self.assertFalse(receipt['sshDispatched'])
        args.baseline_release_id = '20261119-1640-01234567/../other'
        with patch.object(outer.subprocess, 'run', side_effect=AssertionError('unexpected process')):
            with self.assertRaisesRegex(RuntimeError, 'probe_baseline_release_id'):
                outer.perform(args, self.root, receipt)

    def test_synthetic_data_unchanged_and_temporary_archive_removed(self):
        node = shutil.which('node')
        if node is None:
            self.fail('Node.js 22 or newer must be on PATH for the real permission test')
        self.n['trusted_probe_node'] = lambda: Path(node).absolute()
        path = self.fixture()
        opening = {'releaseId': '20261119-1510-12345678', 'source': 'unchanged-current-pointer'}
        self.n['baseline_from_unchanged_current'] = lambda finish: opening.copy()
        if PINNED_P4:
            payload = self.n['build_probe_archive']()
        else:
            wanted = {'attempt': {'attemptId': FULL_ID, 'tradeDate': DAY},
                      'baseline': {'releaseId': '20261119-1510-12345678', 'tradeDate': '2026-11-13', 'row': STOCK},
                      'profiles': {market: {'contains': False} for market in ['TWSE', 'TPEx']},
                      'officialActions': [{'url': self.n['TWSE_DELISTING'], 'candidates': [
                          {'rawRows': [ANNOUNCEMENT], 'rawSha256': 'a' * 64, 'fetchedAt': 'synthetic',
                           'rows': [{'acceptedByCurrentMatches': True}]},
                          {'rawRows': [], 'rawSha256': 'b' * 64, 'fetchedAt': 'synthetic', 'rows': []},
                      ]}]}
            script = ("""import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
const [root, finish, code, release] = process.argv.slice(2);
assert.equal(release, '20261119-1510-12345678');
assert.equal(JSON.parse(readFileSync(finish)).report.attemptId, """ + json.dumps(FULL_ID) + """);
assert.throws(() => writeFileSync(root + '/forbidden', 'x'), { code: 'ERR_ACCESS_DENIED' });
console.log(JSON.stringify({ ...""" + json.dumps(wanted, ensure_ascii=False) + """, code }, null, 2));""")
            payload = sample_tar(self.n['PROBE_SCRIPT'], script.encode())
            self.n.update(PROBE_ARCHIVE_SHA=self.n['sha'](payload), PROBE_ARCHIVE_BYTES=len(payload))
        before = self.data_snapshot()
        before_status = (self.site / 'status.json').read_bytes()
        calls = []
        run = subprocess.run

        def observe(argv, **kwargs):
            calls.append(kwargs['cwd'])
            self.assertEqual(kwargs['cwd'].stat().st_mode & 0o777, 0o700)
            return run(argv, **kwargs)

        with patch.object(subprocess, 'run', side_effect=observe):
            receipt = self.n['execute_probe'](payload, DAY, CODE)
        self.assertEqual(receipt['status'], self.n['PROBE_RECORDED'])
        self.assertEqual(receipt['finishPath'], str(path))
        self.assertFalse(receipt['mutationStarted'])
        self.assertEqual(self.data_snapshot(), before)
        self.assertEqual((self.site / 'status.json').read_bytes(), before_status)
        self.assertEqual(receipt['baselineBinding'], opening | {'siteStatusSha256': self.n['sha'](before_status)})
        self.assertEqual(len(calls), 1)
        self.assertFalse(calls[0].exists())
        native = base64.b64decode(receipt['probeStdoutBase64'])
        self.assertTrue(native.endswith(b'\n'))
        with redirect_stdout(io.StringIO()) as output:
            retained = load_outer().record_probe(self.root, self.n, receipt)
        stored = self.root / 'probe.json'
        self.assertEqual(stored.read_bytes(), native)
        self.assertEqual(stored.stat().st_mode & 0o777, 0o600)
        self.assertEqual(retained['probeSha256'], self.n['sha'](native))
        summary = json.loads(output.getvalue())
        self.assertEqual(summary['attempt']['tradeDate'], DAY)
        self.assertEqual(summary['profiles'], {'TWSE': {'contains': False}, 'TPEx': {'contains': False}})
        self.assertEqual(summary['baseline'], {
            'releaseId': '20261119-1510-12345678', 'tradeDate': '2026-11-13', 'row': STOCK,
            'rowCodePoints': {
                'name': ['U+0054', 'U+0045', 'U+0053', 'U+0054', 'U+002D', 'U+004B', 'U+0059'],
                'officialName': ['U+0054', 'U+0045', 'U+0053', 'U+0054', 'U+0020', 'U+80FD',
                                 'U+6E90', 'U+6709', 'U+9650', 'U+516C', 'U+53F8'],
            },
        })
        self.assertEqual({tuple(row['acceptedByCurrentMatches']) for row in summary['twseDelistingCandidates']},
                         {(), (True,)})
        self.assertIn([ANNOUNCEMENT], [row['rawRows'] for row in summary['twseDelistingCandidates']])
        _, historical = self.make_historical_receipt(path)
        status_path = self.site / 'status.json'
        status = json.loads(status_path.read_bytes())
        status['lastAttemptAt'] = status['lastFailure']['attemptedAt'] = DAY + 'T12:00:05Z'
        put(status_path, status)
        rewritten_status = status_path.read_bytes()
        restored = self.n['execute_probe'](payload, DAY, CODE, historical)
        self.assertEqual(self.data_snapshot(), before)
        self.assertEqual(status_path.read_bytes(), rewritten_status)
        self.assertEqual(restored['baselineBinding'], opening | {'readbackEvidence': historical['readbackEvidence']})
        manual = self.n['execute_probe'](payload, DAY, CODE, baseline_release_id='20261119-1510-12345678')
        self.assertEqual(manual['baselineBinding'], {'releaseId': '20261119-1510-12345678',
                                                     'source': 'operator-selected'})
        self.assertEqual(manual['probeStdoutBase64'], restored['probeStdoutBase64'])
        if PINNED_P4:
            original = json.loads(native)
            fallback = json.loads(base64.b64decode(restored['probeStdoutBase64']))
            self.assertEqual(fallback['baseline'], original['baseline'])
            self.assertEqual(fallback['officialActions'], original['officialActions'])
            self.n['baseline_from_unchanged_current'] = lambda finish: None
            missing = self.n['execute_probe'](payload, DAY, CODE, historical)
            self.assertIsNone(missing['baselineBinding'])
            missing_summary = self.n['probe_summary'](json.loads(base64.b64decode(missing['probeStdoutBase64'])))
            self.assertEqual(missing_summary['baseline'],
                             dict.fromkeys(['releaseId', 'tradeDate', 'row', 'rowCodePoints'], 'unknown'))
        print('SYNTHETIC: data bytes/modes/mtime unchanged, temporary tree removed,'
              f' {"pinned P4 Node" if PINNED_P4 else "Node permission fixture"} returned the expected summary')
        print('SYNTHETIC: verified opening-pointer binding and manual release ID, with row code points')


if __name__ == '__main__':
    if '--pinned-p4' in sys.argv:
        sys.argv.remove('--pinned-p4')
        PINNED_P4 = True
    unittest.main(verbosity=2)
