#!/usr/bin/env python3
"""隔離測試：假 reader、假匯出目錄、本機 bare repo；不連 GitHub、不碰正式機。"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

HERE = Path(__file__).resolve().parent
GATE = '''import json,sys
from pathlib import Path
site = Path(sys.argv[0]).parent / 'site'
command = sys.stdin.readline().strip()
if command in ('status', 'latest'):
    sys.stdout.buffer.write((site / (command + '.json')).read_bytes())
else:
    kind, release = command.split(' ')
    sys.stdout.buffer.write((site / release / (kind + '.json')).read_bytes())
counter = site / 'race'
if command == 'release ' + json.loads((site / 'latest.json').read_bytes())['releaseId'] and counter.exists():
    left = int(counter.read_text())
    if left:
        counter.write_text(str(left - 1))
        (site / 'status.json').write_text(json.dumps({'status': 'normal', 'tick': left}))
'''


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def load():
    spec = importlib.util.spec_from_file_location('imap_backup', HERE / 'imap-backup.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MacExportRetry(unittest.TestCase):
    """只跑 macOS 的 run/child，所有子程序和排程時間都用替身。"""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        spec = importlib.util.spec_from_file_location('mac_backup', HERE / 'macos-backup.py')
        app = self.app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(app)
        self.config = {name: root / name for name in ('state', 'exports', 'spool', 'lock')}
        for name in ('state', 'exports', 'spool'):
            self.config[name].mkdir(mode=0o700)
        self.config.update(schema=app.SCHEMA_V2, exportRetryDelay=7)
        app.REQUIRE_DARWIN = False
        app.darwin = lambda: False
        app.trusted = lambda path: None
        app.taipei = lambda: True
        app.load_config = lambda path: self.config
        app.check_mounts = lambda *a, **kw: None
        app.VOLUMES_ROOT = root / 'Volumes'
        app.spawn = self.spawn
        self.clock = datetime.fromisoformat('2026-12-20T17:05:00+08:00').timestamp()
        app.time = mock.Mock(wraps=time)
        app.time.time.side_effect = lambda: self.clock
        app.time.sleep.side_effect = self.advance
        app.subprocess = mock.Mock(TimeoutExpired=subprocess.TimeoutExpired)
        app.subprocess.run.return_value.returncode = 1
        self.phases = []
        self.timeouts = ['export']
        self.leave_marker = False

    def advance(self, seconds):
        self.clock += seconds

    def spawn(self, argv, env, timeout, marker, info):
        phase, rid = info['phase'], info['runId']
        self.phases.append(phase)
        if self.timeouts and self.timeouts[0] == phase:
            self.timeouts.pop(0)
            self.advance(timeout)
            if self.leave_marker:
                marker.touch()
            return 124, '', '', True, 42
        record = dict(info, pendingAfter=0, status='EXPORTED')
        if phase == 'collect':
            sealed = self.config['spool'] / ('run-' + rid)
            sealed.mkdir()
            (sealed / 'collect.json').write_text(json.dumps(info))
        prefix = f'remote verified run {rid}\n' if phase == 'push' else ''
        return 0, prefix + json.dumps(record) + '\n', '', False, 42

    def result(self, expected_code):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = self.app.run(Path('unused'))
        self.assertEqual(code, expected_code)
        last = json.loads(output.getvalue().splitlines()[-1])
        saved = json.loads((self.config['state'] / 'last-run.json').read_text())
        self.assertEqual(set(saved), {'status', 'reasonCode', 'runId', 'finishedAt', 'exportAttempts'})
        for key in saved:
            self.assertEqual(saved[key], last.get(key))
        self.assertTrue(saved['runId'])
        self.assertIsNotNone(datetime.fromisoformat(saved['finishedAt']).tzinfo)
        return last

    def test_v1_success_line_unchanged_with_timestamp_in_state(self):
        self.config['schema'] = self.app.SCHEMA_V1
        del self.config['exportRetryDelay']
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(self.app.run(Path('unused')), 0)
        last = json.loads(output.getvalue().splitlines()[-1])
        saved = json.loads((self.config['state'] / 'last-run.json').read_text())
        self.assertEqual(self.phases, ['collect', 'push'])
        self.assertEqual(last, {'status': 'RUN_OK', 'runId': saved['runId']})
        self.assertIsNotNone(datetime.fromisoformat(saved['finishedAt']).tzinfo)

    def test_timeout_then_success(self):
        self.app.subprocess.run.return_value.returncode = 0
        last = self.result(0)
        self.assertEqual(self.phases, ['export', 'export', 'collect', 'push'])
        self.app.time.sleep.assert_called_once_with(7)
        self.assertEqual((last['status'], last['exportAttempts']), ('RUN_OK', 2))
        self.assertIn('node --test', last['retryContext']['busy'])
        self.assertIsInstance(last['retryContext']['freeGiB'], float)

    def test_timeout_twice_even_if_probes_fail(self):
        del self.config['exportRetryDelay']
        self.timeouts.append('export')
        self.app.subprocess.run.side_effect = OSError
        with mock.patch.object(self.app.shutil, 'disk_usage', side_effect=OSError):
            last = self.result(1)
        self.assertEqual(self.phases, ['export', 'export'])
        self.app.time.sleep.assert_called_once_with(self.app.EXPORT_RETRY_DELAY)
        self.assertEqual((last['status'], last['exportAttempts']), ('FAILED', 2))
        self.assertEqual(last['reasonCode'], 'export_failed:export_timeout_after_retry')
        self.assertIsNone(last['retryContext']['freeGiB'])
        self.assertTrue(last['retryContext']['busyIncomplete'])

    def test_non_timeout_not_retried(self):
        self.app.spawn = mock.Mock(return_value=(1, '{"reasonCode":"source_hash_mismatch"}', '', False, 42))
        last = self.result(1)
        self.assertEqual((last['exportAttempts'], last['reasonCode']), (1, 'export_failed:source_hash_mismatch'))
        self.app.spawn.assert_called_once()

    def test_late_slot_reserves_until_tomorrow(self):
        self.clock = datetime.fromisoformat('2026-12-20T23:20:00+08:00').timestamp()
        self.assertEqual(self.app.next_backup(self.clock) - self.clock, (17 * 60 + 45) * 60)
        self.assertEqual(self.result(0)['exportAttempts'], 2)

    def test_collect_timeout(self):
        self.timeouts = ['collect']
        self.assertEqual(self.result(1)['reasonCode'], 'collect_failed:collect_timeout')
        self.assertEqual(self.phases, ['export', 'collect'])

    def test_push_timeout(self):
        self.timeouts = ['push']
        self.assertEqual(self.result(1)['reasonCode'], 'push_failed:push_timeout')
        self.assertEqual(self.phases, ['export', 'collect', 'push'])

    def test_budget_reserves_collect_and_push(self):
        self.clock = datetime.fromisoformat('2026-12-20T22:00:00+08:00').timestamp()
        self.assertEqual(self.result(1)['exportAttempts'], 1)
        self.assertEqual(self.phases, ['export'])
        self.app.time.sleep.assert_not_called()

    def test_does_not_roll_deadline_forward_after_sleep(self):
        self.app.time.sleep.side_effect = lambda _: self.advance(7 * 3600)
        self.assertEqual(self.result(1)['reasonCode'], 'export_failed:export_timeout')
        self.assertEqual(self.phases, ['export'])

    def test_preflight_failure_replaces_old_reason(self):
        self.timeouts.append('export')
        old = self.result(1)
        self.app.active_path(self.config).write_text('{"pgid": null}')
        last = self.result(1)
        self.assertNotEqual(last['runId'], old['runId'])
        self.assertEqual(last['reasonCode'], 'previous_writer_unconfirmed')
        self.assertEqual(self.phases, ['export', 'export'])

    def test_success_with_state_write_error_does_not_leave_old_failure(self):
        self.timeouts.append('export')
        self.result(1)
        path = self.config['state'] / 'last-run.json'
        original = self.app.write_replace

        def fail_summary(target, raw):
            if target == path:
                raise OSError
            original(target, raw)

        self.app.write_replace = fail_summary
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(self.app.run(Path('unused')), 0)
        self.assertTrue(json.loads(output.getvalue().splitlines()[-1])['statusWriteFailed'])
        self.assertFalse(path.exists())

    def test_busy_flags_interpreted_commands_without_arguments_in_log(self):
        commands = ['/usr/bin/python3.9 -m pytest tests', 'python /venv/bin/pytest tests',
                    '/bin/node --import loader --test tests']
        for command in commands:
            with self.subTest(command=command):
                def probe(argv, **kwargs):
                    return mock.Mock(returncode=0 if re.search(argv[-1], command) else 1)

                self.app.subprocess.run.side_effect = probe
                context = self.app.retry_context(self.config['exports'])
                self.assertEqual(context['busy'], ['pytest'] if 'pytest' in command else ['node --test'])
                self.assertNotIn('tests', json.dumps(context))

    def test_uncleared_marker_blocks_retry(self):
        self.leave_marker = True
        self.assertEqual(self.result(1)['exportAttempts'], 1)
        self.assertEqual(self.phases, ['export'])
        self.app.time.sleep.assert_not_called()


class MacCollect(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        spec = importlib.util.spec_from_file_location('mac_backup', HERE / 'macos-backup.py')
        self.app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.app)
        self.app.require_gate = mock.Mock()
        self.exports, self.spool = root / 'exports', root / 'spool'
        self.exports.mkdir(mode=0o700)
        self.spool.mkdir(mode=0o700)
        self.config = {'exports': self.exports, 'spool': self.spool}
        self.number = 0
        self.batch = self.make_batch(1)

    def make_batch(self, number):
        path = self.exports / f'batch-20261221T060000+0800-{number:08x}'
        path.mkdir(mode=0o700)
        (path / 'events').mkdir(mode=0o700)
        (path / 'events/daily').mkdir(mode=0o700)
        raw = json.dumps({'n': number}).encode()
        event = 'daily/' + sha(raw) + '.json'
        row = {'path': event, 'sha256': sha(raw), 'bytes': len(raw)}
        manifest = json.dumps({'schema': 'imap.ledger-export/v1', 'date': '2026-12-21', 'files': [row]}).encode()
        receipt = {'manifestSha256': sha(manifest), 'eventCount': 1, 'bytes': len(raw), 'sourceStable': True}
        self.app.write_new(path / 'events' / event, raw)
        self.app.write_new(path / 'manifest.json', manifest)
        self.app.write_new(path / 'receipt.json', json.dumps(receipt).encode())
        return path

    def collect(self):
        self.number += 1
        run_id = f'20261221T060001+0800-{self.number:08x}'
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.app.collect(self.config, run_id), 0)
        self.app.require_gate.assert_called_with(self.config, run_id, 'collect')
        self.package, summary = self.app.load_package(self.config, run_id)
        self.sealed = json.loads(out.getvalue())
        self.assertEqual(self.sealed['status'], 'SEALED')
        for row in summary['ledger']:
            self.assertEqual(row['rows'], self.app.walk_batch(self.exports / row['batch'])[0])
        return summary['ledger']

    def test_new_and_unchanged_batches(self):
        self.assertEqual(self.app.TIMEOUT, {'export': 1800, 'collect': 2700, 'push': 1200})
        first, = self.collect()
        self.assertEqual(first['mode'], 'copy')
        self.assertEqual(self.sealed['copiedBytes'], first['bytes'])
        previous = self.package / 'ledger' / self.batch.name
        self.make_batch(2)
        with mock.patch.object(self.app, 'clone_batch', side_effect=shutil.copytree) as clone:
            old, new = self.collect()
        clone.assert_called_once()
        self.assertEqual(clone.call_args.args[0], previous)
        self.assertEqual((old['mode'], new['mode']), ('clone', 'copy'))
        self.assertEqual((self.sealed['clonedBatches'], self.sealed['copiedBatches']), (1, 1))
        self.assertEqual(self.sealed['copiedBytes'], new['bytes'])
        self.assertEqual(self.sealed['bytes'], old['bytes'] + new['bytes'])

    @unittest.skipUnless(sys.platform == 'darwin', 'APFS')
    def test_native_clone_and_retention(self):
        self.collect()
        original = self.package
        for _ in range(2):
            self.assertEqual(self.collect()[0]['mode'], 'clone')
            self.assertEqual(self.sealed['copiedBytes'], 0)
        self.assertFalse(original.exists())
        self.assertEqual(len(list(self.spool.iterdir())), self.app.KEEP_SEALED)

    def test_changed_source_same_size_and_mtime(self):
        first, = self.collect()
        receipt = self.batch / 'receipt.json'
        info = receipt.stat()
        # 同長度、相同語意的合法 JSON，只有 tree sha 會變。
        receipt.write_bytes(receipt.read_bytes().replace(b'": ', b'" :', 1))
        self.assertEqual(receipt.stat().st_size, info.st_size)
        os.utime(receipt, ns=(info.st_atime_ns, info.st_mtime_ns))
        with mock.patch.object(self.app, 'clone_batch') as clone:
            second, = self.collect()
            self.assertEqual(second['mode'], 'copy')
            self.assertNotEqual(first['treeSha256'], second['treeSha256'])
            os.utime(receipt, ns=(info.st_atime_ns, info.st_mtime_ns + 10**9))
            self.assertEqual(self.collect()[0]['mode'], 'copy')
            clone.assert_not_called()

    def test_corrupt_source_not_hidden_by_previous(self):
        self.collect()
        event = next((self.batch / 'events/daily').iterdir())
        info = event.stat()
        event.write_bytes(b'x' * info.st_size)
        os.utime(event, ns=(info.st_atime_ns, info.st_mtime_ns))
        with mock.patch.object(self.app, 'clone_batch') as clone:
            with self.assertRaisesRegex(RuntimeError, 'event_hash_or_bytes'):
                self.collect()
            clone.assert_not_called()
        self.assertEqual(list(self.spool.iterdir()), [self.package])

    def test_clone_failure_discards_partial_copy(self):
        self.collect()

        def fail(source, target):
            target.mkdir()
            (target / 'junk').touch()
            raise OSError('clone unavailable')

        with mock.patch.object(self.app, 'clone_batch', side_effect=fail):
            row, = self.collect()
        self.assertEqual(row['mode'], 'copy')
        self.assertEqual(self.sealed['cloneFallback'], 1)
        self.assertEqual(self.sealed['copiedBytes'], row['bytes'])

    def test_corrupt_latest_index_never_reuses_older_package(self):
        self.collect()
        with mock.patch.object(self.app, 'clone_batch', side_effect=shutil.copytree) as clone:
            self.collect()
            (self.package / 'collect.json').write_bytes(b'{')
            clone.reset_mock()
            self.assertEqual(self.collect()[0]['mode'], 'copy')
            clone.assert_not_called()

    def test_legacy_index_and_wrong_manifest_hash_are_not_candidates(self):
        self.collect()
        for key in ('sourceMetadataSha256', 'manifestSha256'):
            index = self.package / 'collect.json'
            summary = json.loads(index.read_bytes())
            if key == 'sourceMetadataSha256':
                del summary['ledger'][0][key]
            else:
                summary['ledger'][0][key] = '0' * 64
            index.write_text(json.dumps(summary))
            with mock.patch.object(self.app, 'clone_batch') as clone:
                self.assertEqual(self.collect()[0]['mode'], 'copy')
                clone.assert_not_called()

    def test_symlink_in_previous_is_not_followed(self):
        self.collect()
        receipt = self.package / 'ledger' / self.batch.name / 'receipt.json'
        receipt.unlink()
        receipt.symlink_to(self.batch / 'receipt.json')
        with mock.patch.object(self.app, 'clone_batch') as clone:
            self.assertEqual(self.collect()[0]['mode'], 'copy')
            clone.assert_not_called()

    def test_bad_previous_content_forces_full_copy(self):
        second = self.make_batch(2)
        self.collect()
        (self.package / 'ledger' / second.name / 'receipt.json').write_bytes(b'{}')
        with mock.patch.object(self.app, 'clone_batch', side_effect=shutil.copytree):
            self.assertEqual([r['mode'] for r in self.collect()], ['copy', 'copy'])
        self.assertEqual(self.sealed['clonedBatches'], 0)
        self.assertEqual(self.sealed['cloneFallback'], 1)

    def test_source_changed_during_clone_aborts(self):
        self.collect()

        def change(source, target):
            shutil.copytree(source, target)
            (self.batch / 'receipt.json').write_bytes(b'{}')

        with mock.patch.object(self.app, 'clone_batch', side_effect=change):
            with self.assertRaisesRegex(RuntimeError, 'source_changed'):
                self.collect()
        self.assertEqual(list(self.spool.iterdir()), [self.package])


class Case(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='p4-backup-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.app = load()
        self.app.STATE = self.root / 'state'
        self.app.STATE.mkdir(mode=0o700)
        self.app.GATE = self.root / 'gate.py'
        self.app.GATE.write_text(GATE)
        self.app.EXPORTS = self.root / 'exports'
        self.app.EXPORTS.mkdir(mode=0o700)
        self.site = self.root / 'site'
        self.remote = self.root / 'remote.git'
        self.app.REMOTES = {str(self.remote)}
        real_sleep = self.app.time.sleep
        self.addCleanup(setattr, self.app.time, 'sleep', real_sleep)
        self.app.time.sleep = lambda _: None
        self.old = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self.old)))
        os.environ.update({'IMAP_BACKUP_REMOTE': str(self.remote), 'CREDENTIALS_DIRECTORY': str(self.root)})
        seed = self.root / 'seed'
        self.git('init', '-q', '--bare', '-b', self.app.BRANCH, str(self.remote))
        self.git('init', '-q', '-b', self.app.BRANCH, str(seed))
        (seed / 'README.md').write_text('seed\n')
        self.git('add', 'README.md', cwd=seed)
        self.git('commit', '-q', '-m', 'seed', cwd=seed)
        self.git('push', '-q', str(self.remote), self.app.BRANCH, cwd=seed)
        self.release('2026-11-24', '20261124-2240-531138f3')

    def git(self, *args, cwd=None):
        return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'core.hooksPath=/dev/null', *args],
                              cwd=cwd, check=True, capture_output=True, text=True,
                              env={'PATH': os.environ['PATH'], 'HOME': str(self.root), 'GIT_CONFIG_NOSYSTEM': '1'}).stdout.strip()

    def release(self, day, name, body='{"a":1}\n'):
        folder = self.site / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'packet.json').write_text(body)
        (folder / 'release.json').write_text('{"r":1}\n')
        (self.site / 'status.json').write_text('{\n  "status": "normal"\n}\n')
        (self.site / 'latest.json').write_text(json.dumps({'releaseId': name, 'packetSha256': sha(body.encode()),
                                                           'marketTradeDate': day, 'status': 'normal'}) + '\n')

    def batch(self, stamp='20261125T001529', tail='494e4724', events=({'n': 1},)):
        path = self.app.EXPORTS / f'batch-{stamp}+0800-{tail}'
        (path / 'events').mkdir(parents=True, mode=0o700)
        rows = []
        for event in events:
            raw = json.dumps(event).encode()
            target = path / 'events/daily' / (sha(raw) + '.json')
            target.parent.mkdir(mode=0o700, exist_ok=True)
            target.write_bytes(raw)
            rows.append({'path': 'daily/' + target.name, 'sha256': sha(raw), 'bytes': len(raw)})
        manifest = json.dumps({'schema': 'imap.ledger-export/v1', 'date': '2026-11-25', 'files': rows}).encode()
        (path / 'manifest.json').write_bytes(manifest)
        (path / 'receipt.json').write_text(json.dumps({'manifestSha256': sha(manifest), 'eventCount': len(rows),
                                                       'bytes': sum(r['bytes'] for r in rows), 'sourceStable': True}))
        for item in [path, *path.rglob('*')]:
            item.chmod(0o700 if item.is_dir() else 0o600)
        return path

    def run_once(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.app.collect()
            code, problem = 0, ''
            try:
                self.app.push()
            except RuntimeError as error:
                code, problem = 1, str(error)
        return code, problem, out.getvalue()

    def log(self):
        return self.git('log', '--format=%s', self.app.BRANCH, cwd=self.remote).splitlines()

    def show(self, path):
        return subprocess.run(['git', 'show', f'{self.app.BRANCH}:{path}'], cwd=self.remote, check=True, capture_output=True).stdout


class Daily(Case):
    def test_layout_message_and_second_run_is_no_change(self):
        code, problem, out = self.run_once()
        self.assertEqual((code, problem), (0, ''))
        self.assertIn('backed up 2026-11-24 20261124-2240-531138f3', out)
        self.assertEqual(self.log()[0], 'data(imap): backup 2026-11-24 release 20261124-2240-531138f3')
        base = 'daily/2026-11-24/20261124-2240-531138f3/'
        names = self.git('ls-tree', '--name-only', self.app.BRANCH, base, cwd=self.remote).splitlines()
        self.assertEqual([n[len(base):] for n in names], ['SHA256SUMS', 'latest.json', 'packet.json', 'release.json', 'status.json'])
        lines = self.show(base + 'SHA256SUMS').decode().splitlines()
        self.assertEqual([l.split('  ')[1] for l in lines], ['status.json', 'latest.json', 'packet.json', 'release.json'])
        for line in lines:
            self.assertEqual(line.split('  ')[0], sha(self.show(base + line.split('  ')[1])))
        self.assertEqual(self.show(base + 'packet.json'), b'{"a":1}\n')
        before = self.log()
        code, _, out = self.run_once()
        self.assertEqual(code, 0)
        self.assertIn('no change (2026-11-24 20261124-2240-531138f3)', out)
        self.assertEqual(self.log(), before)

    def test_race_is_retried_then_consistent(self):
        (self.site / 'race').write_text('2')
        code, problem, _ = self.run_once()
        self.assertEqual((code, problem), (0, ''))
        self.assertEqual(json.loads(self.show('daily/2026-11-24/20261124-2240-531138f3/status.json')), {'status': 'normal', 'tick': 1})

    def test_endless_race_fails_but_ledger_still_pushed(self):
        (self.site / 'race').write_text('99')
        self.batch()
        code, problem, out = self.run_once()
        self.assertEqual((code, problem), (1, 'daily_snapshot_racing'))
        self.assertIn('ledger backed up 1', out)
        self.assertEqual(self.log()[0], 'data(imap): ledger 1 batch(es) through batch-20261125T001529+0800-494e4724')

    def test_bad_release_id_and_packet_hash_are_refused(self):
        (self.site / 'latest.json').write_text('{"releaseId":"../../etc","marketTradeDate":"2026-11-24"}')
        self.assertEqual(self.run_once()[1], 'daily_bad_release_id')
        self.release('2026-11-24', '20261124-2240-531138f3')
        (self.site / '20261124-2240-531138f3/packet.json').write_text('{"tampered":1}')
        self.assertEqual(self.run_once()[1], 'daily_packet_sha_mismatch')
        self.assertEqual(self.log(), ['seed'])


class Ledger(Case):
    def test_batches_keep_bytes_and_pending_is_skipped(self):
        path = self.batch()
        empty = self.batch('20261125T101500', 'aaaaaaaa', events=())
        (self.app.EXPORTS / '.pending-x').mkdir()
        code, problem, out = self.run_once()
        self.assertEqual((code, problem), (0, ''))
        self.assertIn('ledger backed up 2', out)
        for item in [p for root in (path, empty) for p in root.rglob('*') if p.is_file()]:
            self.assertEqual(self.show('ledger/' + item.relative_to(self.app.EXPORTS).as_posix()), item.read_bytes())
        self.assertIn('ledger no change (2 batches)', self.run_once()[2])

    def test_bad_batch_rejected_daily_and_good_batch_still_pushed(self):
        good = self.batch()
        bad = self.batch('20261125T101500', 'bbbbbbbb')
        next((bad / 'events/daily').iterdir()).write_bytes(b'{"n":2}')
        code, problem, out = self.run_once()
        self.assertEqual((code, problem), (1, 'ledger_rejected'))
        self.assertIn('event_hash_or_bytes', out)
        self.assertIn('backed up 2026-11-24', out)
        self.assertEqual(self.git('ls-tree', '--name-only', self.app.BRANCH, 'ledger/', cwd=self.remote), 'ledger/' + good.name)

    def test_symlink_mode_and_changed_bytes_are_refused(self):
        link = self.batch()
        target = next((link / 'events/daily').iterdir())
        raw = target.read_bytes()
        target.unlink()
        outside = self.root / 'secret.json'
        outside.write_bytes(raw)
        target.symlink_to(outside)
        self.assertEqual(self.run_once()[1], 'ledger_rejected')
        target.unlink()
        target.write_bytes(raw)
        target.chmod(0o644)
        self.assertIn('private_mode_required', self.run_once()[2])
        target.chmod(0o600)
        self.assertEqual(self.run_once()[0], 0)
        # 同名批次事後被改成另一份合法內容：拒收，不覆寫已備份的。
        shutil.rmtree(link)
        self.batch(events=({'n': 9},))
        code, problem, out = self.run_once()
        self.assertEqual((code, problem), (1, 'ledger_rejected'))
        self.assertIn('same_name_different_bytes', out)


class Push(Case):
    def test_offline_commit_is_kept_and_pushed_next_time(self):
        self.run_once()
        moved = self.root / 'offline.git'
        self.remote.rename(moved)
        self.release('2026-11-25', '20261125-1510-aaaaaaaa', '{"b":1}\n')
        code, problem, _ = self.run_once()
        self.assertEqual((code, problem), (1, 'git_fetch_failed'))
        moved.rename(self.remote)
        self.release('2026-11-25', '20261125-2240-bbbbbbbb', '{"c":1}\n')
        self.assertEqual(self.run_once()[0], 0)
        self.assertEqual(self.log()[:2], ['data(imap): backup 2026-11-25 release 20261125-2240-bbbbbbbb',
                                          'data(imap): backup 2026-11-25 release 20261125-1510-aaaaaaaa'])

    def other_writer(self, name):
        other = self.root / ('other-' + name)
        self.git('clone', '-q', '--branch', self.app.BRANCH, str(self.remote), str(other))
        (other / name).write_text('x\n')
        self.git('add', name, cwd=other)
        self.git('commit', '-q', '-m', name, cwd=other)
        self.git('push', '-q', 'origin', 'HEAD:' + self.app.BRANCH, cwd=other)

    def test_other_writer_commits_are_kept(self):
        self.run_once()
        self.other_writer('dev.txt')
        self.release('2026-11-25', '20261125-1510-aaaaaaaa', '{"b":1}\n')
        self.assertEqual(self.run_once()[0], 0)
        self.assertEqual(self.log()[:2], ['data(imap): backup 2026-11-25 release 20261125-1510-aaaaaaaa', 'dev.txt'])

    def test_push_race_rebases_and_retries(self):
        self.run_once()
        self.release('2026-11-25', '20261125-1510-aaaaaaaa', '{"b":1}\n')
        original, fired = self.app.integrate, []

        def racing(repo):
            original(repo)
            if not fired:
                fired.append(1)
                self.other_writer('late.txt')
        self.app.integrate = racing
        self.assertEqual(self.run_once()[0], 0)
        self.assertEqual(self.log()[:2], ['data(imap): backup 2026-11-25 release 20261125-1510-aaaaaaaa', 'late.txt'])

    def test_stale_collect_is_never_reused_and_remote_is_fixed(self):
        self.run_once()
        with self.assertRaises(FileNotFoundError):
            self.app.push()
        os.environ['IMAP_BACKUP_REMOTE'] = 'git@github.com:someone/else.git'
        with self.assertRaisesRegex(RuntimeError, 'remote_not_allowed'):
            self.app.push()

    def test_unpushed_commit_survives_the_other_machine_pushing_the_same_release(self):
        # 金鑰失效期間本機已 commit；另一台先推了同一版、但 status.json 不同。
        self.run_once()
        self.release('2026-11-25', '20261125-1510-aaaaaaaa', '{"b":1}\n')
        moved = self.root / 'offline.git'
        self.remote.rename(moved)
        self.assertEqual(self.run_once()[0], 1)
        moved.rename(self.remote)
        # 現役版已換下一版：不會再重寫那個資料夾，所以合併結果必須整檔是其中一份、跟 SHA256SUMS 對得上。
        self.release('2026-11-25', '20261125-2240-bbbbbbbb', '{"c":1}\n')
        other = self.root / 'dev'
        self.git('clone', '-q', '--branch', self.app.BRANCH, str(self.remote), str(other))
        folder = other / 'daily/2026-11-25/20261125-1510-aaaaaaaa'
        folder.mkdir(parents=True)
        for name in ['latest', 'packet', 'release', 'status']:
            # 多行 JSON 只改最前面一行：逐行合併會拼出兩邊都沒有的檔。
            (folder / (name + '.json')).write_text('{\n  "from": "dev",\n' + '  "k": 1,\n' * 30 + '  "z": 0\n}\n')
        (folder / 'SHA256SUMS').write_text('dev\n')
        self.git('add', 'daily', cwd=other)
        self.git('commit', '-q', '-m', 'dev backup', cwd=other)
        self.git('push', '-q', 'origin', 'HEAD:' + self.app.BRANCH, cwd=other)
        code, problem, out = self.run_once()
        self.assertEqual((code, problem), (0, ''))
        self.assertIn('pushed 2 commit(s)', out)
        self.assertEqual(self.log()[1:3], ['data(imap): backup 2026-11-25 release 20261125-1510-aaaaaaaa', 'dev backup'])
        base = 'daily/2026-11-25/20261125-1510-aaaaaaaa/'
        self.assertEqual(self.show(base + 'packet.json'), b'{"b":1}\n')
        for line in self.show(base + 'SHA256SUMS').decode().splitlines():
            self.assertEqual(line.split('  ')[0], sha(self.show(base + line.split('  ')[1])))

    def test_remote_ledger_batch_is_never_overwritten(self):
        self.batch()
        moved = self.root / 'offline.git'
        self.run_once()
        self.release('2026-11-25', '20261125-1510-aaaaaaaa', '{"b":1}\n')
        new = self.batch('20261126T001500', 'cccccccc')
        self.remote.rename(moved)
        self.assertEqual(self.run_once()[0], 1)
        moved.rename(self.remote)
        other = self.root / 'dev'
        self.git('clone', '-q', '--branch', self.app.BRANCH, str(self.remote), str(other))
        (other / 'ledger' / new.name).mkdir()
        (other / 'ledger' / new.name / 'manifest.json').write_text('foreign\n')
        self.git('add', 'ledger', cwd=other)
        self.git('commit', '-q', '-m', 'foreign batch', cwd=other)
        self.git('push', '-q', 'origin', 'HEAD:' + self.app.BRANCH, cwd=other)
        code, problem, _ = self.run_once()
        self.assertEqual((code, problem), (1, 'ledger_overwrite_refused'))
        self.assertEqual(self.show('ledger/' + new.name + '/manifest.json'), b'foreign\n')
        self.assertEqual(len(list(self.app.STATE.glob('repo.retired-*'))), 1)
        # 下一輪自己恢復：每日照推，只有那一批被拒收。
        code, problem, out = self.run_once()
        self.assertEqual((code, problem), (1, 'ledger_rejected'))
        self.assertIn('remote_batch_differs', out)
        self.assertEqual(self.log()[0], 'data(imap): backup 2026-11-25 release 20261125-1510-aaaaaaaa')
        self.assertEqual(self.show('ledger/' + new.name + '/manifest.json'), b'foreign\n')

    def test_label_follows_what_was_pushed_not_what_was_committed(self):
        self.assertIn('pushed 1 commit(s)', self.run_once()[2])
        self.assertIn('pushed 0 commit(s)', self.run_once()[2])

    def test_changed_destination_keeps_old_clone_and_starts_fresh(self):
        self.run_once()
        second = self.root / 'second.git'
        self.git('clone', '-q', '--bare', str(self.remote), str(second))
        self.app.REMOTES.add(str(second))
        os.environ['IMAP_BACKUP_REMOTE'] = str(second)
        self.release('2026-11-25', '20261125-1510-aaaaaaaa', '{"b":1}\n')
        self.assertEqual(self.run_once()[0], 0)
        self.assertEqual(len(list(self.app.STATE.glob('repo.retired-*'))), 1)
        self.assertIn('20261125-1510-aaaaaaaa', self.git('log', '-1', '--format=%s', self.app.BRANCH, cwd=second))

    def test_interrupted_rebase_is_recovered(self):
        self.run_once()
        repo = self.app.STATE / 'repo'
        self.git('checkout', '-q', '--detach', cwd=repo)
        (repo / '.git/rebase-merge').mkdir()
        (repo / '.git/rebase-merge/head-name').write_text('refs/heads/' + self.app.BRANCH)
        self.release('2026-11-25', '20261125-1510-aaaaaaaa', '{"b":1}\n')
        self.assertEqual(self.run_once()[0], 0)
        self.assertIn('20261125-1510-aaaaaaaa', self.log()[0])

    def test_corrupt_clone_is_retired_and_recloned(self):
        self.run_once()
        repo = self.app.STATE / 'repo'
        shutil.rmtree(repo / '.git/objects')
        self.release('2026-11-25', '20261125-1510-aaaaaaaa', '{"b":1}\n')
        self.assertEqual(self.run_once()[0], 0)
        self.assertEqual(len(list(self.app.STATE.glob('repo.retired-*'))), 1)

    def test_guard_failure_never_pushes(self):
        self.run_once()
        self.release('2026-11-25', '20261125-1510-aaaaaaaa', '{"b":1}\n')
        original = self.app.git
        self.app.git = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('git_lstree_failed')) if a[0] == 'ls-tree' else original(*a, **k)
        before = self.log()
        self.assertEqual(self.run_once()[1], 'git_lstree_failed')
        self.assertEqual(self.log(), before)

    def test_leftover_locks_do_not_block(self):
        self.run_once()
        (self.app.STATE / 'repo/.git/index.lock').write_text('')
        self.release('2026-11-25', '20261125-1510-aaaaaaaa', '{"b":1}\n')
        self.assertEqual(self.run_once()[0], 0)

    def test_half_written_worktree_is_repaired(self):
        self.run_once()
        repo = self.app.STATE / 'repo'
        (repo / 'daily/2026-11-24/20261124-2240-531138f3/packet.json').write_text('half')
        (repo / 'junk').write_text('x')
        code, _, out = self.run_once()
        self.assertEqual(code, 0)
        self.assertIn('no change', out)
        self.assertFalse((repo / 'junk').exists())

    def test_repository_symlink_is_refused(self):
        self.run_once()
        other = self.root / 'evil'
        self.git('clone', '-q', '--branch', self.app.BRANCH, str(self.remote), str(other))
        (other / 'ledger').symlink_to('/etc')
        self.git('add', 'ledger', cwd=other)
        self.git('commit', '-q', '-m', 'evil', cwd=other)
        self.git('push', '-q', 'origin', 'HEAD:' + self.app.BRANCH, cwd=other)
        self.batch()
        self.assertEqual(self.run_once()[1], 'repository_symlink')


class Units(unittest.TestCase):
    def test_boundaries(self):
        read = lambda name: (HERE / 'units' / name).read_text()
        collect, push, timer = (read('p4-imap-daily-backup' + s) for s in ['-collect.service', '.service', '.timer'])
        self.assertIn('PrivateNetwork=yes', collect)
        self.assertIn('CapabilityBoundingSet=CAP_DAC_READ_SEARCH\n', collect)
        self.assertNotIn('deploy_key', collect)
        self.assertIn('CapabilityBoundingSet=\n', push)
        self.assertNotIn('/srv/jcv-imap/site', push.split('InaccessiblePaths')[0])
        self.assertIn('LoadCredential=deploy_key:', push)
        for text in (collect, push):
            self.assertIn('UMask=0077', text)
            self.assertIn('User=jcv-imap-backup', text)
            self.assertIn('AssertHost=jcv-dev*', text)
        self.assertIn('OnCalendar=*-*-* 17:05:00 Asia/Taipei', timer)
        self.assertIn('OnCalendar=*-*-* 23:20:00 Asia/Taipei', timer)
        self.assertIn('Persistent=true', timer)


if __name__ == '__main__':
    unittest.main()
