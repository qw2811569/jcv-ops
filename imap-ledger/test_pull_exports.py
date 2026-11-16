#!/usr/bin/env python3
"""Offline synthetic batches, real filesystem writes; no SSH or live inbox."""
import base64
from datetime import datetime, timedelta
import importlib.util
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

spec = importlib.util.spec_from_file_location('ops19_pull', Path(__file__).with_name('pull-exports.py'))
pull = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pull)
reader = pull.reader
NAME = 'batch-20261117T031804+0800-325a3ac4'


def batch(raw=b'{"schema":"synthetic-event/v1","value":1}\n'):
    digest = pull.sha(raw)
    path = 'daily/' + digest + '.json'
    manifest = (json.dumps({'schema': 'imap.ledger-export/v1', 'date': '2026-11-17',
                            'files': [{'path': path, 'sha256': digest, 'bytes': len(raw)}]}) + '\n').encode()
    hashed = pull.sha(manifest)
    files = {'manifest.json': manifest, 'receipt.json': json.dumps({
        'manifestSha256': hashed, 'eventCount': 1, 'bytes': len(raw), 'sourceStable': True}).encode(),
             'events/' + path: raw}
    return hashed, {'files': {p: base64.b64encode(data).decode() for p, data in files.items()},
                    'directories': ['events', 'events/daily']}


def state():
    return {'listed': [], 'received': [], 'skipped': [], 'rejected': [], 'transport': []}


class GuardJobTests(unittest.TestCase):
    def guard_with_job(self, job_line):
        output = ('LoadState=loaded\nActiveState=inactive\nSubState=dead\n'
                  'MainPID=0\nControlPID=0\n' + job_line)
        idle = subprocess.CompletedProcess([], 0, output, '')
        with patch.object(reader.subprocess, 'run', return_value=idle):
            return reader.guard(datetime(2026, 11, 17, 0, 40, tzinfo=ZoneInfo('Asia/Taipei')))

    def test_empty_job_allows_idle_export(self):
        self.assertGreater(self.guard_with_job('Job=\n'), 0)

    def test_zero_job_allows_idle_export(self):
        self.assertGreater(self.guard_with_job('Job=0\n'), 0)

    def test_queued_job_blocks_export(self):
        with self.assertRaisesRegex(RuntimeError, '^export_active$'):
            self.guard_with_job('Job=123 start\n')

    def test_missing_job_allows_idle_export(self):
        self.assertGreater(self.guard_with_job(''), 0)


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.inbox, self.evidence = self.root / 'inbox', self.root / 'evidence'
        self.evidence.mkdir(mode=0o700)
        self.expected, self.payload = batch()
        self.calls = []

    def transport(self, action, name=None, expected=None):
        self.calls.append(action)
        return {'batches': [{'batch': NAME, 'manifestSha256': self.expected}], 'skipped': []} if action == 'list' else self.payload

    def run_pull(self, dry=False):
        receipt = state()
        pull.pull(self.inbox, self.evidence, self.transport, receipt, dry)
        return receipt

    def test_receive_checks_actual_bytes_permissions_and_preserves_names(self):
        receipt = self.run_pull()
        self.assertEqual([r['batch'] for r in receipt['received']], [NAME])
        self.assertFalse(list(self.inbox.glob('.partial-*')))
        for entry in [self.inbox, *self.inbox.rglob('*')]:
            self.assertEqual(stat.S_IMODE(entry.stat().st_mode), 0o700 if entry.is_dir() else 0o600)
        files, _ = reader.snapshot(self.inbox / NAME, content=True)
        self.assertEqual(pull.validate(files, self.payload['directories'], self.expected)['eventCount'], 1)

    def test_duplicate_is_skipped_without_replacing_original_inode(self):
        self.run_pull()
        inode = (self.inbox / NAME / 'manifest.json').stat().st_ino
        self.evidence = self.root / 'evidence2'
        self.evidence.mkdir(mode=0o700)
        receipt = self.run_pull()
        self.assertEqual(receipt['skipped'][0]['reason'], 'identical')
        self.assertEqual((self.inbox / NAME / 'manifest.json').stat().st_ino, inode)

    def test_same_name_different_bytes_is_rejected_and_both_copies_survive(self):
        self.run_pull()
        before, _ = reader.snapshot(self.inbox / NAME, content=True)
        self.expected, self.payload = batch(b'{"schema":"synthetic-event/v1","value":2}\n')
        receipt = state()
        with self.assertRaisesRegex(RuntimeError, 'batches_rejected'):
            pull.pull(self.inbox, self.evidence, self.transport, receipt)
        self.assertEqual(receipt['rejected'][0]['reason'], 'same_name_different_bytes')
        after, _ = reader.snapshot(self.inbox / NAME, content=True)
        self.assertEqual(before, after)
        self.assertTrue((self.evidence / ('rejected-' + NAME) / 'manifest.json').exists())

    def test_event_sha_and_bytes_mismatch_rejected(self):
        for kind in ['sha', 'bytes']:
            with self.subTest(kind=kind):
                self.evidence = self.root / kind
                self.evidence.mkdir(mode=0o700)
                self.expected, self.payload = batch()
                path = next(p for p in self.payload['files'] if p.startswith('events/'))
                original = base64.b64decode(self.payload['files'][path])
                bad = original.replace(b'1', b'2') if kind == 'sha' else original + b' '
                self.payload['files'][path] = base64.b64encode(bad).decode()
                with self.assertRaisesRegex(RuntimeError, 'batches_rejected'):
                    self.run_pull()
                self.assertFalse((self.inbox / NAME).exists())
                self.assertFalse(list(self.inbox.glob('.partial-*')))

    def test_manifest_sha_mismatch_rejected(self):
        self.expected = '0' * 64
        with self.assertRaisesRegex(RuntimeError, 'batches_rejected'):
            self.run_pull()
        self.assertFalse((self.inbox / NAME).exists())

    def test_write_interruption_has_no_visible_half_batch_and_retains_evidence(self):
        original = pull.write
        count = 0
        def interrupt(path, raw):
            nonlocal count
            count += 1
            original(path, raw)
            if count == 2:
                raise KeyboardInterrupt()
        with patch.object(pull, 'write', side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_pull()
        self.assertFalse((self.inbox / NAME).exists())
        self.assertFalse(list(self.inbox.glob('.partial-*')))
        self.assertTrue((self.evidence / ('rejected-' + NAME)).exists())

    def test_sigkill_partial_survives_in_evidence_and_retry_succeeds(self):
        pull.private_directory(self.inbox)
        script = ('import os,signal,time; from pathlib import Path; '
                  'p=Path(' + repr(str(self.inbox / ('.partial-' + NAME))) + '); '
                  'p.mkdir(mode=0o700); (p/"half").write_bytes(b"interrupted fixture"); '
                  'os.kill(os.getpid(),signal.SIGKILL)')
        result = subprocess.run([sys.executable, '-B', '-c', script], capture_output=True)
        self.assertEqual(result.returncode, -signal.SIGKILL)
        self.assertFalse((self.inbox / NAME).exists())
        receipt = self.run_pull()
        self.assertEqual(len(receipt['received']), 1)
        self.assertEqual((self.evidence / ('interrupted-' + NAME) / 'half').read_bytes(), b'interrupted fixture')

    def test_dry_run_lists_only_and_does_not_create_inbox(self):
        receipt = self.run_pull(True)
        self.assertEqual(self.calls, ['list'])
        self.assertEqual(len(receipt['listed']), 1)
        self.assertFalse(self.inbox.exists())

    def test_destination_created_during_commit_is_never_overwritten(self):
        original = pull.rename_new
        def race(source, destination):
            if destination == self.inbox / NAME:
                destination.mkdir(mode=0o700)
            return original(source, destination)
        with patch.object(pull, 'rename_new', side_effect=race):
            with self.assertRaisesRegex(RuntimeError, 'batches_rejected'):
                self.run_pull()
        self.assertEqual(list((self.inbox / NAME).iterdir()), [])
        self.assertTrue((self.evidence / ('rejected-' + NAME) / 'manifest.json').exists())

    def test_batch_becoming_incomplete_is_skipped_without_half_batch(self):
        def transport(action, *args):
            if action == 'list':
                return self.transport(action)
            raise pull.IncompleteBatch('batch_incomplete')
        receipt = state()
        pull.pull(self.inbox, self.evidence, transport, receipt)
        self.assertEqual(receipt['skipped'][0]['reason'], 'batch_incomplete')
        self.assertFalse((self.inbox / NAME).exists())

    def test_path_traversal_and_symlinks_are_rejected(self):
        self.payload['files']['../outside'] = base64.b64encode(b'synthetic').decode()
        with self.assertRaisesRegex(RuntimeError, 'batches_rejected'):
            self.run_pull()
        self.assertFalse((self.root / 'outside').exists())
        self.evidence = self.root / 'evidence2'
        self.evidence.mkdir(mode=0o700)
        self.expected, self.payload = batch()
        (self.inbox / NAME).symlink_to(self.evidence, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, 'batches_rejected'):
            self.run_pull()
        self.assertTrue((self.inbox / NAME).is_symlink())

    def test_lock_prevents_parallel_writers(self):
        pull.private_directory(self.inbox)
        import fcntl
        with (self.inbox / '.pull.lock').open('wb') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                self.run_pull()
        self.assertFalse((self.inbox / NAME).exists())

    def test_main_records_failed_check_without_ssh_and_hides_error_text(self):
        import io
        from contextlib import redirect_stdout
        with patch.object(pull, 'REPO', self.root), \
             patch.object(pull.os, 'uname', return_value=SimpleNamespace(nodename='jcv-code-dev')), \
             patch.object(pull, 'shared_check', side_effect=RuntimeError('untrusted diagnostic text')), \
             patch.object(pull, 'Transport') as transport, redirect_stdout(io.StringIO()) as output:
            code = pull.main(['--dry-run'])
        self.assertEqual(code, 2)
        transport.assert_not_called()
        result = json.loads(output.getvalue())
        receipt = json.loads((Path(result['directory']) / 'transport.json').read_bytes())
        self.assertEqual(receipt['reasonCode'], 'RuntimeError')
        self.assertIsNone(receipt['productionChanged'])
        self.assertNotIn('untrusted diagnostic', output.getvalue())


    def test_reader_listing_does_not_read_events_and_skips_incomplete(self):
        self.run_pull()
        (self.inbox / 'batch-20261117T031546+0800-00000000').mkdir(mode=0o700)
        (self.inbox / '.pending-synthetic').mkdir(mode=0o700)
        with patch.object(reader, 'ROOT', self.inbox), patch.object(reader, 'root_names', return_value=sorted(p.name for p in self.inbox.iterdir())):
            original = os.fdopen
            opened = []
            def observe(fd, *args, **kwargs):
                opened.append(os.readlink('/proc/self/fd/' + str(fd)))
                return original(fd, *args, **kwargs)
            original_snapshot = reader.snapshot
            def local(path, **kwargs):
                kwargs['owner'] = (os.getuid(), os.getgid())
                return original_snapshot(path, **kwargs)
            with patch.object(reader, 'snapshot', side_effect=local), \
                 patch.object(reader.os, 'fdopen', side_effect=observe):
                listing = reader.listing()
            self.assertEqual([r['batch'] for r in listing['batches']], [NAME])
            self.assertEqual(len(listing['skipped']), 2)
            self.assertTrue(all('/events/' not in path for path in opened))

    def test_read_one_preserves_content_and_has_equal_before_after_stamps(self):
        self.run_pull()
        original = reader.snapshot
        def local(path, **kwargs):
            kwargs['owner'] = (os.getuid(), os.getgid())
            return original(path, **kwargs)
        with patch.object(reader, 'ROOT', self.inbox), patch.object(reader, 'snapshot', side_effect=local):
            result = reader.read_one(NAME, self.expected)
        self.assertEqual(result['files'], self.payload['files'])
        self.assertEqual(result['exportTreeBeforeSha256'], result['exportTreeAfterSha256'])
        self.assertEqual(set(result['directories']), set(self.payload['directories']))

    def test_empty_batch_keeps_empty_events_directory(self):
        files = {'manifest.json': json.dumps({'schema': 'imap.ledger-export/v1', 'date': '2026-11-17', 'files': []}).encode()}
        self.expected = pull.sha(files['manifest.json'])
        files['receipt.json'] = json.dumps({'manifestSha256': self.expected, 'eventCount': 0, 'bytes': 0, 'sourceStable': True}).encode()
        self.payload = {'files': {p: base64.b64encode(raw).decode() for p, raw in files.items()}, 'directories': ['events']}
        receipt = self.run_pull()
        self.assertEqual(receipt['received'][0]['eventCount'], 0)
        self.assertTrue((self.inbox / NAME / 'events').is_dir())

    def test_transport_saves_real_child_stdout_stderr_and_hashes(self):
        receipt = state()
        transport = pull.Transport(self.evidence, receipt)
        real_popen = subprocess.Popen
        def fixture(argv, **kwargs):
            self.assertIn('HostKeyAlias=compute.6713727124463636319', argv)
            self.assertEqual(argv[-2], 'chenkuichen@34.80.207.76')
            response = {'status': 'READ_ONLY', 'identity': reader.IDENTITY, 'productionChanged': False,
                        'batches': [], 'skipped': []}
            script = 'import sys;sys.stdout.write(' + repr(json.dumps(response)) + ');sys.stderr.write("synthetic diagnostic")'
            return real_popen([sys.executable, '-B', '-c', script], **kwargs)
        with patch.object(pull.subprocess, 'Popen', side_effect=fixture):
            transport('list')
        for suffix in ['stdout', 'stderr']:
            row = receipt['transport'][0]
            raw = (self.evidence / row[suffix + 'File']).read_bytes()
            self.assertEqual(row[suffix + 'Sha256'], pull.sha(raw))
        self.assertEqual(receipt['transport'][0]['exitCode'], 0)

    def test_guard_blocks_watchdog_export_and_active_export(self):
        idle = subprocess.CompletedProcess([], 0, 'LoadState=loaded\nActiveState=inactive\nSubState=dead\nMainPID=0\nControlPID=0\nJob=0\n', '')
        with patch.object(reader.subprocess, 'run', return_value=idle):
            self.assertGreater(reader.guard(datetime(2026, 11, 17, 0, 40, tzinfo=ZoneInfo('Asia/Taipei'))), 0)
            for hour, minute in [(1, 4), (1, 5), (1, 6), (1, 34), (1, 35), (1, 36), (0, 15)]:
                with self.assertRaises(RuntimeError):
                    reader.guard(datetime(2026, 11, 17, hour, minute, tzinfo=ZoneInfo('Asia/Taipei')))
        active = subprocess.CompletedProcess([], 0, idle.stdout.replace('inactive', 'active'), '')
        with patch.object(reader.subprocess, 'run', return_value=active):
            with self.assertRaisesRegex(RuntimeError, 'export_active'):
                reader.guard(datetime(2026, 11, 17, 0, 40, tzinfo=ZoneInfo('Asia/Taipei')))

    def test_slow_unit_query_rechecks_time_before_export_reads(self):
        start = datetime(2026, 11, 17, 1, 3, 54, tzinfo=ZoneInfo('Asia/Taipei'))
        idle = subprocess.CompletedProcess([], 0, 'LoadState=loaded\nActiveState=inactive\nSubState=dead\nMainPID=0\nControlPID=0\nJob=0\n', '')
        with patch.object(reader, 'datetime') as clock, patch.object(reader.subprocess, 'run', return_value=idle):
            clock.now.side_effect = [start, start + timedelta(seconds=9)]
            with self.assertRaisesRegex(RuntimeError, 'watchdog_window'):
                reader.guard()

    def test_listing_skips_source_changed_exception_and_reaches_next_batch(self):
        changing = 'batch-20261117T031546+0800-00000000'
        stable = NAME
        complete = {'manifest.json': [0], 'receipt.json': [0]}
        def snapshot(path, **kwargs):
            if path.name == changing:
                raise RuntimeError('source_changed')
            return {'manifest.json': b'synthetic manifest'}, complete
        with patch.object(reader, 'root_names', return_value=[changing, stable]), \
             patch.object(reader, 'snapshot', side_effect=snapshot):
            result = reader.listing()
        self.assertEqual([r['batch'] for r in result['batches']], [stable])
        self.assertEqual(result['skipped'], [{'batch': changing, 'reason': 'source_changed'}])

    def test_remote_deadline_is_armed_before_state_query_and_never_extended(self):
        events = []
        with patch.object(reader, 'identity', return_value=reader.IDENTITY), \
             patch.object(reader, 'window_budget', return_value=7), \
             patch.object(reader, 'guard', side_effect=lambda: events.append('guard')), \
             patch.object(reader, 'root_names', return_value=[]), \
             patch.object(reader, 'listing', return_value={'batches': [], 'skipped': []}), \
             patch.object(reader.signal, 'signal'), \
             patch.object(reader.signal, 'alarm', side_effect=lambda n: events.append(('alarm', n))), \
             patch.object(reader.sys, 'argv', ['ops19-reader', 'list']), \
             patch('builtins.print'):
            reader.main()
        self.assertEqual(events, [('alarm', 90), ('alarm', 7), 'guard', 'guard'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
