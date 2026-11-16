"""Isolated C09 lifecycle and pinned real archive checks; no SSH or Node."""
from datetime import datetime
import fcntl
import io
import importlib.util
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo
import c09_control as control
import c09_package as package

spec = importlib.util.spec_from_file_location('ops11_outer_c09', Path(__file__).parent / 'outer-c09.py')
outer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(outer)


class ClientBoundary(unittest.TestCase):
    def test_manifest_source_drift_and_unknown_paths_are_rejected(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent.parent / '.tmp') as temporary:
            root = Path(temporary)
            rows = []
            for name in outer.CONTROL_NAMES:
                (root / name).write_bytes(b'synthetic source')
                rows.append({'path': name, 'sha256': package.sha(b'synthetic source')})
            raw = json.dumps({'schema': 'imap.ops11-c09-control/v1', 'files': rows}).encode()
            path = root / 'manifest.json'
            path.write_bytes(raw)
            with patch.object(outer, 'HERE', root):
                self.assertEqual(len(outer.sources(path, package.sha(raw))), 5)
                (root / 'c09_control.py').write_bytes(b'changed')
                with self.assertRaisesRegex(ValueError, 'control_source_drift'):
                    outer.sources(path, package.sha(raw))
                rows[0]['path'] = '../outside'
                raw = json.dumps({'schema': 'imap.ops11-c09-control/v1', 'files': rows}).encode()
                path.write_bytes(raw)
                with self.assertRaisesRegex(ValueError, 'control_manifest_paths'):
                    outer.sources(path, package.sha(raw))

    def test_failed_environment_check_has_receipt_without_dispatch(self):
        import contextlib
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent.parent / '.tmp') as temporary:
            root = Path(temporary) / 'imap-ledger'
            root.mkdir()
            output = io.StringIO()
            with patch.object(outer, 'HERE', root), patch.object(outer, 'sources', return_value={name: b'' for name in outer.CONTROL_NAMES}), \
                 patch.object(outer, 'shared_check', side_effect=RuntimeError('synthetic unavailable')), \
                 patch.object(outer.os, 'uname', return_value=SimpleNamespace(nodename='jcv-code-dev')), \
                 patch.object(outer, 'alert') as alert, patch.object(outer.subprocess, 'run') as run, \
                 patch('sys.argv', ['outer-c09.py', 'rollback', '--control-manifest', '/synthetic', '--expected-control-sha', 'synthetic',
                                    '--restore-point', '/opt/jcv-imap/backups/ops11-c09-synthetic']), contextlib.redirect_stdout(output):
                self.assertEqual(outer.main(), 2)
            value = json.loads(output.getvalue())
            self.assertEqual(value['status'], 'STOP_SHARED_CONTEXT_CHECK')
            self.assertFalse(value['sshDispatched'])
            self.assertTrue((Path(value['directory']) / 'transport.json').is_file())
            run.assert_not_called()
            alert.assert_called_once()


class CandidateArchiveBoundary(unittest.TestCase):
    def test_final_c09_archive_and_all_four_differences(self):
        candidate = Path('/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/c09/code.tar').read_bytes()
        baseline = Path('/home/chenkuichen/.local/share/jcv-imap-v351-20261029/pipeline-code-r2.tar').read_bytes()
        files, links, result = package.verify_pair(candidate, baseline)
        self.assertEqual(result['files'], 1368)
        self.assertEqual(len(result['delta']), 4)
        self.assertFalse(result['ledgerEnabled'])
        self.assertEqual(links, package.LINKS)
        self.assertNotIn(package.DOMAIN + 'ledger/daily.mjs', files)


class PackageBoundary(unittest.TestCase):
    def test_corrupt_candidate_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, 'archive_sha_or_size'):
            package.unpack(b'corrupt', package.CANDIDATE, package.MANIFEST, 1368)

    def test_archive_traversal_duplicate_and_special_members_are_rejected(self):
        for name, kind, duplicate in [('../escape', tarfile.REGTYPE, False), ('/escape', tarfile.REGTYPE, False),
                                      ('file', tarfile.FIFOTYPE, False), ('file', tarfile.LNKTYPE, False),
                                      ('file', tarfile.SYMTYPE, False), ('file', tarfile.REGTYPE, True)]:
            with self.subTest(name=name, kind=kind, duplicate=duplicate):
                stream = io.BytesIO()
                with tarfile.open(fileobj=stream, mode='w:') as archive:
                    member = tarfile.TarInfo(name)
                    member.type = kind
                    archive.addfile(member, io.BytesIO())
                    if duplicate:
                        archive.addfile(member, io.BytesIO())
                raw = stream.getvalue()
                with self.assertRaises(RuntimeError):
                    package.unpack(raw, package.sha(raw), package.MANIFEST, 1368)


class WindowBoundary(unittest.TestCase):
    def test_explicit_day_and_safe_evening_window(self):
        tz = ZoneInfo('Asia/Taipei')
        self.assertEqual(control.window('2026-11-16', datetime(2026, 11, 16, 17, 7, tzinfo=tz)).hour, 17)
        for value in [datetime(2026, 11, 16, 15, 10, tzinfo=tz), datetime(2026, 11, 16, 16, 40, tzinfo=tz),
                      datetime(2026, 11, 16, 17, 35, tzinfo=tz), datetime(2026, 11, 16, 18, 15, tzinfo=tz),
                      datetime(2026, 11, 17, 9, 7, tzinfo=tz)]:
            with self.subTest(value=value), self.assertRaises(control.WindowWait):
                control.window('2026-11-16', value)

    def test_wait_does_not_request_withdrawal(self):
        import contextlib
        output = io.StringIO()
        with patch.object(control, 'main', side_effect=control.WindowWait('timer_too_close')), contextlib.redirect_stdout(output):
            self.assertEqual(control.cli(), 75)
        self.assertFalse(json.loads(output.getvalue())['withdrawalRequired'])


class LifecycleBoundary(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent.parent / '.tmp')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / 'opt'
        self.data = Path(self.temporary.name) / 'data'
        self.site = Path(self.temporary.name) / 'site'
        self.root.mkdir()
        self.data.mkdir()
        self.site.mkdir()
        for folder in ['releases/' + package.BASE, 'releases/' + package.CANDIDATE, 'backups', 'bin', 'accepted', 'incoming']:
            (self.root / folder).mkdir(parents=True, exist_ok=True)
        self.point = self.root / 'backups/ops11-c09-synthetic'
        self.point.mkdir(mode=0o700)
        self.old, self.new = self.root / 'releases' / package.BASE, self.root / 'releases' / package.CANDIDATE
        (self.root / 'current').symlink_to(self.old)
        self.original = (json.dumps({'schema': 'imap.approved-program/v1', 'bundleSha256': [package.BASE]}) + '\n').encode()
        self.updated = control.approved_after(self.original)
        self.allowlist = self.root / 'approved-bundles.json'
        self.allowlist.write_bytes(self.updated)
        (self.root / 'bin/run-production.sh').write_bytes(b'synthetic original wrapper')
        (self.point / 'staged.json').write_bytes(b'{}')
        (self.root / 'accepted' / package.CANDIDATE).mkdir()
        (self.root / 'accepted' / package.CANDIDATE / 'bundle.tar').write_bytes(b'synthetic candidate')
        (self.point / 'previous-approved.tar').write_bytes(b'synthetic baseline')
        for name, value in [('ROOT', self.root), ('DATA', self.data), ('SITE', self.site)]:
            patcher = patch.object(control, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.before = self.state()
        self.before['controls'][str(self.allowlist)]['sha256'] = package.sha(self.original)
        self.saved = {'before': self.before}

    def state(self):
        paths = [self.allowlist, self.root / 'bin/run-production.sh']
        return {'programCurrent': os.readlink(self.root / 'current'),
                'programResolved': str((self.root / 'current').resolve()),
                'site': {'current': 'retained-release', 'statusSha256': 'unchanged'},
                'counterHashes': {'calls': 'unchanged'},
                'controls': {str(path): {'sha256': package.sha(path.read_bytes()), 'mode': 0o644, 'uid': 0, 'gid': 0} for path in paths},
                'units': {name: {'ActiveState': 'active', 'UnitFileState': 'enabled'} for name in control.TIMERS}}

    def invoke(self, action):
        with patch.object(control, 'restore_inputs', return_value=(self.saved, self.original, self.updated)), \
             patch.object(control, 'state', side_effect=self.state), \
             patch.object(control, 'verify_pair', return_value=({}, {}, {})), \
             patch.object(control, 'verify_tree'), patch.object(control, 'verify_native') as native, \
             patch.object(control, 'read', side_effect=lambda path, root=None: path.read_bytes()), \
             patch.object(control.os, 'chown'), patch.object(control.subprocess, 'run') as run:
            result = control.transition(action, self.point)
        run.assert_not_called()
        return result, native

    def test_activate_only_switches_program_and_waits_for_natural_timer(self):
        result, native = self.invoke('activate')
        self.assertEqual(result['status'], 'C09_INSTALLED_WAITING_NATURAL_TIMER')
        self.assertEqual((self.root / 'current').resolve(), self.new)
        self.assertEqual(self.allowlist.read_bytes(), self.updated)
        self.assertTrue((self.point / 'activation-intent.json').is_file())
        self.assertFalse(result['businessCliExecuted'])
        native.assert_called_once_with(self.new)

    def prepare_stage(self):
        self.new.rmdir()
        accepted = self.root / 'accepted' / package.CANDIDATE
        (accepted / 'bundle.tar').unlink()
        accepted.rmdir()
        baseline = self.root / 'accepted' / package.BASE
        baseline.mkdir()
        (baseline / 'bundle.tar').write_bytes(b'synthetic baseline')
        self.allowlist.write_bytes(self.original)
        return b'synthetic candidate'

    def test_stage_saves_new_restore_point_before_pinning_without_switching(self):
        raw = self.prepare_stage()
        def native(path):
            points = list((self.root / 'backups').glob('ops11-c09-*/receipt.json'))
            self.assertEqual(len(points), 1)
            self.assertEqual(self.allowlist.read_bytes(), self.original)
        with patch.object(control, 'state', side_effect=self.state), patch.object(control, 'verify_tree'), \
             patch.object(control, 'verify_pair', return_value=({'bundle-manifest.json': b'{}'}, {}, {})), \
             patch.object(control, 'unpack', return_value=({}, {}, {})), \
             patch.object(control, 'verify_native', side_effect=native), patch.object(control.os, 'chown'), \
             patch.object(control, 'APPROVED_SHA', package.sha(self.original)), patch.object(control.subprocess, 'run') as run:
            result = control.stage(raw)
        run.assert_not_called()
        self.assertEqual(result['status'], 'C09_STAGED_PINNED_NOT_ACTIVATED')
        point = Path(result['restorePoint'])
        self.assertNotEqual(point, self.point)
        self.assertEqual((point / 'previous-approved.tar').read_bytes(), b'synthetic baseline')
        self.assertTrue((point / 'staged.json').exists())
        self.assertEqual((self.root / 'current').resolve(), self.old)
        self.assertEqual(self.allowlist.read_bytes(), self.updated)

    def test_failed_native_gate_retains_backup_and_leaves_current_allowlist(self):
        raw = self.prepare_stage()
        with patch.object(control, 'state', side_effect=self.state), patch.object(control, 'verify_tree'), \
             patch.object(control, 'verify_pair', return_value=({'bundle-manifest.json': b'{}'}, {}, {})), \
             patch.object(control, 'unpack', return_value=({}, {}, {})), \
             patch.object(control, 'verify_native', side_effect=RuntimeError('synthetic native gate failure')), \
             patch.object(control.os, 'chown'), patch.object(control, 'APPROVED_SHA', package.sha(self.original)):
            with self.assertRaisesRegex(RuntimeError, 'synthetic native gate failure'):
                control.stage(raw)
        self.assertEqual((self.root / 'current').resolve(), self.old)
        self.assertEqual(self.allowlist.read_bytes(), self.original)
        self.assertFalse(self.new.exists())
        self.assertEqual(len(list((self.root / 'backups').glob('ops11-c09-*/receipt.json'))), 1)

    def test_rollback_is_repeatable_and_retains_programs_and_events(self):
        control.switch(package.CANDIDATE)
        event = self.data / 'retained-event'
        event.write_bytes(b'real test bytes')
        for _ in range(2):
            result, _ = self.invoke('rollback')
            self.assertEqual(result['status'], 'C09_WITHDRAWN_EVENTS_RETAINED')
        self.assertEqual((self.root / 'current').resolve(), self.old)
        self.assertEqual(self.allowlist.read_bytes(), self.original)
        self.assertTrue(self.new.is_dir())
        self.assertEqual(event.read_bytes(), b'real test bytes')

    def test_partial_rollback_after_pointer_switch_can_resume(self):
        control.switch(package.CANDIDATE)
        with patch.object(control, 'atomic', side_effect=OSError('synthetic write failure')):
            with self.assertRaises(OSError):
                self.invoke('rollback')
        self.assertEqual((self.root / 'current').resolve(), self.old)
        self.assertEqual(self.allowlist.read_bytes(), self.updated)
        self.invoke('rollback')
        self.assertEqual(self.allowlist.read_bytes(), self.original)

    def test_foreign_current_is_never_overwritten(self):
        other = self.root / 'releases/foreign'
        other.mkdir()
        (self.root / 'current').unlink()
        (self.root / 'current').symlink_to(other)
        with self.assertRaisesRegex(RuntimeError, 'foreign_current'):
            self.invoke('rollback')
        self.assertEqual((self.root / 'current').resolve(), other)

    def test_foreign_allowlist_is_never_overwritten(self):
        self.allowlist.write_bytes(b'foreign')
        with self.assertRaisesRegex(RuntimeError, 'foreign_allowlist'):
            self.invoke('rollback')
        self.assertEqual(self.allowlist.read_bytes(), b'foreign')

    def test_foreign_wrapper_stops_before_switch(self):
        control.switch(package.CANDIDATE)
        wrapper = self.root / 'bin/run-production.sh'
        wrapper.write_bytes(b'foreign')
        with self.assertRaisesRegex(RuntimeError, 'foreign_control_change'):
            self.invoke('rollback')
        self.assertEqual((self.root / 'current').resolve(), self.new)
        self.assertEqual(wrapper.read_bytes(), b'foreign')

    def test_incomplete_stage_cannot_activate(self):
        (self.point / 'staged.json').unlink()
        with self.assertRaisesRegex(RuntimeError, 'stage_not_complete'):
            self.invoke('activate')
        self.assertEqual((self.root / 'current').resolve(), self.old)

    def test_backup_control_corruption_stops_before_mutation(self):
        receipt = {'schema': 'imap.ops11-c09-restore/v1', 'previousBundleSha256': package.BASE,
                   'candidateSha256': package.CANDIDATE, 'before': self.before}
        (self.point / 'receipt.json').write_text(json.dumps(receipt))
        for name in self.before['controls']:
            path = self.point / 'files' / Path(name).relative_to('/')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'corrupt')
        with patch.object(control, 'directory'), self.assertRaisesRegex(RuntimeError, 'restore_control_hash'):
            control.restore_inputs(self.point)

    def test_data_reader_rejects_symlink_fifo_and_directory_symlink(self):
        outside = self.site / 'outside'
        outside.write_bytes(b'synthetic')
        link = self.data / 'link'
        link.symlink_to(outside)
        fifo = self.data / 'fifo'
        os.mkfifo(fifo)
        (self.data / 'parent').symlink_to(self.site, target_is_directory=True)
        for path in [link, fifo, self.data / 'parent/outside']:
            with self.subTest(path=path), self.assertRaises((OSError, RuntimeError)):
                control.read(path, self.data)

    def test_guard_holds_both_existing_locks_without_unlinking(self):
        (self.root / '.deployment.lock').touch()
        (self.data / 'state').mkdir()
        (self.data / 'state/run.lock').touch()
        def show(name):
            if name in control.LEDGER:
                return {'LoadState': 'not-found'}
            return {'LoadState': 'loaded', 'MainPID': '0', 'ControlPID': '0', 'ActiveState': 'active',
                    'UnitFileState': 'enabled', 'NextElapseUSecRealtime': 'Mon 2099-11-16 07:10:00 UTC'}
        with patch.object(control, 'identity'), patch.object(control, 'window'), patch.object(control, 'directory'), \
             patch.object(control, 'show', side_effect=show):
            descriptors = control.guard('activate', '2026-11-16')
        try:
            for path in [self.root / '.deployment.lock', self.data / 'state/run.lock']:
                with path.open('rb') as stream, self.assertRaises(BlockingIOError):
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            for fd in descriptors:
                os.close(fd)
        self.assertTrue((self.root / '.deployment.lock').exists())
        self.assertTrue((self.data / 'state/run.lock').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
