"""Isolated C09 lifecycle and pinned real archive checks; no SSH or Node."""
from datetime import datetime
import fcntl
import io
import importlib.util
import contextlib
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo
from types import SimpleNamespace
import c09_control as control
import c09_package as package

spec = importlib.util.spec_from_file_location('ops11_outer_c09', Path(__file__).parent / 'outer-c09.py')
outer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(outer)


class ClientBoundary(unittest.TestCase):
    def test_ssh_uncertainty_and_receipt_failure_never_claim_no_change(self):
        import subprocess
        for failure in ['timeout', 'receipt']:
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / 'imap-ledger'
                root.mkdir()
                output = io.StringIO()
                original_write = outer.write
                def write(path, raw):
                    if failure == 'receipt' and path.name == 'stdout.txt':
                        raise OSError('synthetic receipt failure')
                    return original_write(path, raw)
                result = SimpleNamespace(returncode=0, stdout=json.dumps({'status': 'C09_READ_ONLY_STATUS', 'mutationStarted': False}).encode(), stderr=b'')
                effect = subprocess.TimeoutExpired('ssh', 300) if failure == 'timeout' else None
                with patch.object(outer, 'HERE', root), patch.object(outer, 'sources', return_value={name: b'' for name in outer.CONTROL_NAMES}), \
                     patch.object(outer.os, 'uname', return_value=SimpleNamespace(nodename='jcv-code-dev')), \
                     patch.object(outer, 'shared_check', return_value={'status': 'PASS'}), \
                     patch.object(outer.subprocess, 'run', side_effect=effect, return_value=result), \
                     patch.object(outer, 'write', write), patch.object(outer, 'alert'), \
                     patch('sys.argv', ['outer-c09.py', 'status', '--control-manifest', '/synthetic', '--expected-control-sha', 'synthetic']), \
                     contextlib.redirect_stdout(output):
                    self.assertEqual(outer.main(), 2)
                value = json.loads(output.getvalue())
                self.assertEqual(value['status'], 'REMOTE_RESULT_UNCERTAIN')
                self.assertTrue(value['sshDispatched'])
                self.assertIsNone(value['mutationStarted'])

    def test_all_local_preflight_failures_keep_receipt_without_ssh(self):
        for failure in ['host', 'arguments', 'source', 'archive']:
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / 'imap-ledger'
                root.mkdir()
                tar = Path(temporary) / 'corrupt.tar'
                tar.write_bytes(b'corrupt')
                action = 'stage' if failure == 'archive' else 'status'
                argv = ['outer-c09.py', action, '--control-manifest', '/synthetic', '--expected-control-sha', 'synthetic']
                if action == 'stage':
                    argv += ['--deployment-date', '2026-11-17']
                if failure == 'arguments':
                    argv += ['--unknown']
                output = io.StringIO()
                source_effect = ValueError('control_source_drift') if failure == 'source' else None
                with patch.object(outer, 'HERE', root), patch.object(outer, 'TAR', tar), \
                     patch.object(outer, 'sources', side_effect=source_effect, return_value={name: b'' for name in outer.CONTROL_NAMES}), \
                     patch.object(outer.os, 'uname', return_value=SimpleNamespace(nodename='wrong-host' if failure == 'host' else 'jcv-code-dev')), \
                     patch.object(outer.subprocess, 'run') as run, patch.object(outer, 'alert') as alert, \
                     patch('sys.argv', argv), contextlib.redirect_stdout(output):
                    self.assertEqual(outer.main(), 2)
                value = json.loads(output.getvalue())
                self.assertEqual(value['status'], 'STOP_NO_CHANGE')
                self.assertFalse(value['mutationStarted'])
                self.assertFalse(value['sshDispatched'])
                self.assertTrue((Path(value['directory']) / 'transport.json').is_file())
                run.assert_not_called()
                alert.assert_called_once()

    def test_manifest_source_drift_and_unknown_paths_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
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
        with tempfile.TemporaryDirectory() as temporary:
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
            self.assertEqual(value['status'], 'STOP_NO_CHANGE')
            self.assertFalse(value['mutationStarted'])
            self.assertFalse(value['sshDispatched'])
            self.assertTrue((Path(value['directory']) / 'transport.json').is_file())
            run.assert_not_called()
            alert.assert_called_once()


class CandidateArchiveBoundary(unittest.TestCase):
    """Run explicitly by name on the development host."""
    def test_final_c09_archive_and_all_four_differences(self):
        self.assertEqual(os.uname().nodename.split('.')[0], 'jcv-code-dev')
        candidate = Path('/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/c09/code.tar').read_bytes()
        baseline = Path('/home/chenkuichen/.local/share/jcv-imap-v351-20261029/pipeline-code-r2.tar').read_bytes()
        files, links, result = package.verify_pair(candidate, baseline)
        self.assertEqual(result['files'], 1368)
        self.assertEqual(len(result['delta']), 4)
        self.assertFalse(result['ledgerEnabled'])
        self.assertEqual(links, package.LINKS)
        self.assertNotIn(package.DOMAIN + 'ledger/daily.mjs', files)


class PackageBoundary(unittest.TestCase):
    def test_synthetic_c09_pair_accepts_only_the_four_expected_differences(self):
        run_live = package.DOMAIN + 'pipeline/run-live.mjs'
        lineage = package.DOMAIN + 'pipeline/market-lineage.mjs'
        source = 'source-metadata/candidate-source.json'
        baseline_entry = b"""import { validateMarket, admitOfficialMarket } from './market-ingest.mjs';
    let officialInputs = null; let admittedFilings = null;
      officialInputs = await admitOfficialMarket({
        baselineLineage: fullMarketLineage, root, fetchImpl: marketFetch });
    validateMarket({ baselineLineage: fullMarketLineage, root, token, fetchImpl: budget.fetch, officialInputs });
"""
        candidate_entry = b"""import { validateMarket, admitOfficialMarket } from './market-ingest.mjs';
import { admissionLineage } from './market-lineage.mjs';
    let officialInputs = null; let admittedFilings = null;
    let fullAdmissionLineage = fullMarketLineage;
      fullAdmissionLineage = admissionLineage({ baseline: fullMarketBaseline, lineage: fullMarketLineage, tradeDate: date, root, calendar });
      officialInputs = await admitOfficialMarket({
        baselineLineage: fullAdmissionLineage, root, fetchImpl: marketFetch });
    validateMarket({ baselineLineage: fullAdmissionLineage, root, token, fetchImpl: budget.fetch, officialInputs });
"""
        before = {f'fixture/{i}.txt': b'' for i in range(1363)}
        before.update({'node_modules/playwright/cli.js': b'', 'node_modules/playwright-core/cli.js': b'',
                       run_live: baseline_entry})
        after = {**before, run_live: candidate_entry, lineage: b'// synthetic lineage\n', source: b'{}\n'}

        def seal(files):
            manifest = json.dumps({'schema': 'imap.deployment-bundle/v1', 'sourceCommit': 'a' * 40,
                                   'files': [{'path': name, 'bytes': len(raw), 'sha256': package.sha(raw)}
                                             for name, raw in files.items()]}).encode()
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode='w') as archive:
                for name, raw in {**files, 'bundle-manifest.json': manifest}.items():
                    member = tarfile.TarInfo(name)
                    member.size = len(raw)
                    archive.addfile(member, io.BytesIO(raw))
                for name, target in package.LINKS.items():
                    member = tarfile.TarInfo(name)
                    member.type = tarfile.SYMTYPE
                    member.linkname = target
                    archive.addfile(member)
            return stream.getvalue(), package.sha(manifest)

        old, old_manifest = seal(before)
        for entry, expected_error in [(candidate_entry, None), (baseline_entry, 'c09_delta_scope'),
                                      (candidate_entry + b'// unintended change\n', 'five_hooks_not_exact')]:
            with self.subTest(expected_error=expected_error):
                new, new_manifest = seal({**after, run_live: entry})
                with patch.multiple(package, BASE=package.sha(old), BASE_MANIFEST=old_manifest,
                                    CANDIDATE=package.sha(new), MANIFEST=new_manifest, TAR_BYTES=len(new),
                                    MODULE_SHA=package.sha(after[lineage])):
                    if expected_error:
                        with self.assertRaisesRegex(RuntimeError, expected_error):
                            package.verify_pair(new, old)
                        continue
                    files, links, receipt = package.verify_pair(new, old)
                self.assertEqual(receipt['files'], 1368)
                self.assertEqual({row['path']: row['change'] for row in receipt['delta']},
                                 {'bundle-manifest.json': 'changed', run_live: 'changed',
                                  lineage: 'added', source: 'added'})
                self.assertEqual(len(receipt['delta']), 4)
                self.assertFalse(receipt['ledgerEnabled'])
                self.assertEqual(links, package.LINKS)
                self.assertNotIn(package.DOMAIN + 'ledger/daily.mjs', files)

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
                      datetime(2026, 11, 16, 17, 35, tzinfo=tz), datetime(2026, 11, 16, 18, 0, tzinfo=tz),
                      datetime(2026, 11, 17, 9, 7, tzinfo=tz)]:
            with self.subTest(value=value), self.assertRaises(control.WindowWait):
                control.window('2026-11-16', value)

    def test_wait_does_not_request_withdrawal(self):
        import contextlib
        output = io.StringIO()
        with patch.object(control, 'main', side_effect=control.WindowWait('timer_too_close')), contextlib.redirect_stdout(output):
            self.assertEqual(control.cli(), 75)
        self.assertFalse(json.loads(output.getvalue())['withdrawalRequired'])

    def test_read_failure_before_and_after_mutation_is_distinguished(self):
        import subprocess
        for changed in [False, True]:
            output = io.StringIO()
            def main():
                control.MUTATION_STARTED = changed
                raise subprocess.TimeoutExpired('synthetic command', 15)
            with patch.object(control, 'main', main), contextlib.redirect_stdout(output):
                self.assertEqual(control.cli(), 2)
            value = json.loads(output.getvalue())
            self.assertEqual(value['mutationStarted'], changed)
            self.assertEqual(value['withdrawalRequired'], changed)
            self.assertEqual(value['status'], 'STOP_NEEDS_WITHDRAWAL_RECEIPT' if changed else 'STOP_NO_CHANGE')

    def test_rollback_active_timer_requires_gap_but_inactive_timer_is_allowed(self):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 11, 16, 9, 0, tzinfo=tz)
        with patch.object(control, 'datetime', Clock):
            with self.assertRaisesRegex(control.WindowWait, 'timer_too_close'):
                control.timer_gap('synthetic', {'ActiveState': 'active', 'NextElapseUSecRealtime': 'Mon 2026-11-16 09:02:00 UTC'})
            control.timer_gap('synthetic', {'ActiveState': 'inactive', 'UnitFileState': 'disabled'})
            with self.assertRaisesRegex(RuntimeError, 'timer_next_unknown'):
                control.timer_gap('synthetic', {'ActiveState': 'active', 'NextElapseUSecRealtime': ''})


class LifecycleBoundary(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / 'opt'
        self.data = Path(self.temporary.name) / 'data'
        self.site = Path(self.temporary.name) / 'site'
        self.root.mkdir()
        self.data.mkdir()
        self.site.mkdir()
        self.unit_overrides = {}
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
        for name, value in [('MUTATION_STARTED', False), ('POINT', None)]:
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
                'units': {name: {**{'ActiveState': 'active', 'UnitFileState': 'enabled', 'MainPID': '0',
                                  'ControlPID': '0', 'InvocationID': 'synthetic-' + name},
                                 **self.unit_overrides.get(name, {})} for name in control.TIMERS + control.SERVICES}}

    def invoke(self, action):
        with patch.object(control, 'restore_inputs', return_value=(self.saved, self.original, self.updated)), \
             patch.object(control, 'state', side_effect=self.state), \
             patch.object(control, 'verify_pair', return_value=({}, {}, {})), \
             patch.object(control, 'verify_tree'), patch.object(control, 'verify_native') as native, \
             patch.object(control, 'writer_snapshot', side_effect=lambda: self.state()['units']), \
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

    @contextlib.contextmanager
    def stage_scope(self):
        # Simulate root ownership only; file bytes, modes, types and atomic writes are real.
        self.root.chmod(0o755)
        for folder in self.root.rglob('*'):
            if folder.is_dir() and not folder.is_symlink() and folder != self.point:
                folder.chmod(0o755)
        original_lstat = Path.lstat
        def owned(path, *args, **kwargs):
            meta = original_lstat(path, *args, **kwargs)
            if path.is_relative_to(self.root):
                fields = list(meta)
                fields[4] = 0
                return os.stat_result(fields)
            return meta
        with patch.object(Path, 'lstat', owned), patch.object(control, 'state', side_effect=self.state), \
             patch.object(control, 'verify_pair', return_value=({'bundle-manifest.json': b'{}'}, {}, {})), \
             patch.object(control, 'unpack', return_value=({}, {}, {})), patch.object(control, 'verify_native'), \
             patch.object(control.os, 'chown'), patch.object(control, 'APPROVED_SHA', package.sha(self.original)), \
             patch.object(control, 'writer_snapshot', side_effect=lambda: self.state()['units']):
            yield

    def test_stage_late_failure_can_resume_then_rollback_and_reinstall_same_bytes(self):
        raw = self.prepare_stage()
        original_atomic = control.atomic
        fail = True
        def atomic(path, *args, **kwargs):
            if fail and path == self.root / 'accepted' / package.CANDIDATE / 'bundle.tar':
                raise OSError('synthetic accepted write failure')
            return original_atomic(path, *args, **kwargs)
        with self.stage_scope(), patch.object(control, 'atomic', atomic):
            with self.assertRaises(OSError):
                control.stage(raw)
            point = Path(control.POINT)
            self.assertTrue(control.MUTATION_STARTED)
            self.assertTrue(self.new.exists())
            self.assertEqual(self.allowlist.read_bytes(), self.original)
            fail = False
            control.stage(raw, point)
            tar = self.root / 'accepted' / package.CANDIDATE / 'bundle.tar'
            identity = (tar.stat().st_ino, (self.new / 'bundle-manifest.json').stat().st_ino)
            control.transition('activate', point)
            control.transition('rollback', point)
            self.assertEqual((self.root / 'current').resolve(), self.old)
            control.stage(raw, point)
            result = control.transition('activate', point)
            self.assertEqual(result['status'], 'C09_INSTALLED_WAITING_NATURAL_TIMER')
            self.assertEqual(identity, (tar.stat().st_ino, (self.new / 'bundle-manifest.json').stat().st_ino))

    def test_retained_corrupt_release_is_rejected_before_new_mutation(self):
        raw = self.prepare_stage()
        with self.stage_scope():
            result = control.stage(raw)
            path = self.new / 'bundle-manifest.json'
            path.write_bytes(b'foreign')
            control.MUTATION_STARTED = False
            with self.assertRaisesRegex(RuntimeError, 'program_file_drift'):
                control.stage(raw, Path(result['restorePoint']))
            self.assertFalse(control.MUTATION_STARTED)
            self.assertEqual(path.read_bytes(), b'foreign')

    def test_read_only_status_lists_restore_points_and_watchdog_without_writes(self):
        (self.site / 'status.json').write_text(json.dumps({'status': 'stale', 'reasonCode': 'IMAP_DEADLINE_MISSED',
            'watchdogAt': '2026-11-16T09:35:01Z', 'activeReleaseId': 'retained-release'}))
        before = sorted(str(path) for path in self.root.rglob('*'))
        with patch.object(control, 'identity'), patch.object(control, 'directory'), \
             patch.object(control, 'show', return_value={'InvocationID': 'watchdog-next', 'Result': 'success', 'ExecMainStatus': '0'}):
            result = control.status()
        self.assertEqual(result['status'], 'C09_READ_ONLY_STATUS')
        self.assertFalse(result['mutationStarted'])
        self.assertEqual(result['siteStatus']['status'], 'stale')
        self.assertEqual(result['watchdog']['jcv-imap-watchdog.service']['InvocationID'], 'watchdog-next')
        self.assertEqual(len(result['restorePoints']), 1)
        self.assertEqual(before, sorted(str(path) for path in self.root.rglob('*')))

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

    def test_rollback_preserves_disabled_inactive_timer(self):
        self.unit_overrides[control.TIMERS[0]] = {'ActiveState': 'inactive', 'UnitFileState': 'disabled'}
        control.switch(package.CANDIDATE)
        result, _ = self.invoke('rollback')
        self.assertEqual(result['readback']['units'][control.TIMERS[0]]['ActiveState'], 'inactive')
        self.assertEqual(result['readback']['units'][control.TIMERS[0]]['UnitFileState'], 'disabled')

    def test_writer_invocation_change_is_rejected(self):
        before = self.state()
        self.unit_overrides[control.SERVICES[0]] = {'InvocationID': 'different'}
        with self.assertRaisesRegex(RuntimeError, 'writer_changed_during_c09'):
            control.unchanged(before, self.state())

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

def load_tests(loader, tests, pattern):
    # Unittest loads explicitly named classes directly (also used by c09_checks.py).
    return unittest.TestSuite(loader.loadTestsFromTestCase(case) for case in
                              (ClientBoundary, PackageBoundary, WindowBoundary, LifecycleBoundary))


if __name__ == '__main__':
    unittest.main(verbosity=2)
