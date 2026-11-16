#!/usr/bin/env python3
"""Offline boundaries only; no production, cloud, socket or systemctl calls."""
import sys
from pathlib import Path
# The fixed remote readback is named inspect.py; keep stdlib inspect importable.
sys.path = [p for p in sys.path if Path(p).resolve() != Path(__file__).resolve().parent]
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent


def module(name):
    spec = importlib.util.spec_from_file_location('ops17_' + name, ROOT / (name + '.py'))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


control = module('control')
package = module('package')
outer = module('outer-deploy')
inspection = module('inspect')


class WindowTests(unittest.TestCase):
    def test_safe_window(self):
        control.window(datetime.fromisoformat('2026-11-16T16:20:00+08:00'))
        control.window(datetime.fromisoformat('2026-11-16T16:16:00+08:00'), reserve_seconds=480)
        with self.assertRaises(control.WindowWait):
            control.window(datetime.fromisoformat('2026-11-16T16:26:59+08:00'), reserve_seconds=480)

    def test_known_and_effective_triggers_stop(self):
        for text in ['2026-11-16T15:10:00+08:00', '2026-11-16T17:07:00+08:00',
                     '2026-11-16T17:37:00+08:00', '2026-11-16T16:35:00+08:00',
                     '2026-11-16T18:23:00+08:00']:
            with self.subTest(text=text), self.assertRaises(control.WindowWait):
                control.window(datetime.fromisoformat(text))
        with self.assertRaises(control.WindowWait):
            control.window(datetime.fromisoformat('2026-11-16T16:20:00+08:00'),
                           [datetime.fromisoformat('2026-11-16T16:24:00+08:00')])

    def test_restore_point_rejects_outside_scope(self):
        for name in ['/opt/jcv-imap/current', '/opt/jcv-imap-monitor/backups/ops17-../foreign',
                     '/tmp/ops17-test', '/opt/jcv-imap-monitor/backups/ops11-test']:
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                control.point_path(name, exists=False)


class PackageTests(unittest.TestCase):
    def test_path_traversal_and_noncanonical_paths(self):
        for name in ['../x', '/root/x', 'a/../b', 'a//b', './x', '']:
            self.assertFalse(package.valid_path(name), name)
        self.assertTrue(package.valid_path('scripts/imap/production-monitor.mjs'))

    def test_unapproved_archive_rejected_before_parsing(self):
        with self.assertRaisesRegex(RuntimeError, 'archive_sha'):
            package.verify_archive(b'unapproved bytes')

    def test_release_root_owner_must_be_root(self):
        foreign = SimpleNamespace(is_dir=lambda: True, is_symlink=lambda: False,
                                  stat=lambda: SimpleNamespace(st_mode=0o40555, st_uid=1000))
        with self.assertRaisesRegex(RuntimeError, 'release_root_owner'):
            package.verify_tree(foreign)


class ControllerTests(unittest.TestCase):
    def test_missing_readback_dependency_is_a_fact_not_a_crash(self):
        with patch.object(inspection.subprocess, 'run', side_effect=FileNotFoundError()):
            self.assertEqual(inspection.command(['/usr/bin/node', '--version']), (127, ''))

    def test_failing_command_remains_failure(self):
        class Failed:
            returncode = 2
            stdout = 'not proof'
        with patch.object(control.subprocess, 'run', return_value=Failed()), self.assertRaisesRegex(RuntimeError, 'command_failed'):
            control.run('systemctl', 'start', 'jcv-imap-monitor.service')

    def test_rollback_keeps_private_events_and_lock_inode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            system = root / 'units'; system.mkdir()
            program = root / 'program'; program.mkdir()
            state = root / 'private'; state.mkdir()
            journal = state / 'outbox.json'; journal.write_text('keep original event IDs')
            lock = state / 'monitor.flock'; lock.touch()
            inode = lock.stat().st_ino
            names = control.UNITS
            assets = {name: name + '\n' for name in names}
            for name, data in assets.items():
                (system / name).write_text(data)
            current = program / 'current'; current.symlink_to(program / 'releases' / package.TAR_SHA)
            calls, saved = [], []
            before = {'proof': 'unchanged', 'units': {name: {'LoadState': 'not-found'} for name in names}}
            with patch.multiple(control, create=True, SYSTEM=system, ROOT=program, ASSETS=assets,
                                INSPECT={'inspect': lambda: before}, PACKAGE=vars(package),
                                load=lambda *args: before, protected=lambda snap, **kw: snap,
                                show=lambda *args: '0', run=lambda *args: calls.append(args),
                                save=lambda *args: saved.append(args)):
                result = control.rollback(root)
            self.assertEqual(result['status'], 'ROLLED_BACK_MONITORS_STOPPED_STATE_RETAINED')
            self.assertEqual(journal.read_text(), 'keep original event IDs')
            self.assertEqual(lock.stat().st_ino, inode)
            self.assertFalse(current.is_symlink())
            self.assertFalse(any(system.iterdir()))
            self.assertEqual(calls[:2], [('systemctl', 'disable', '--now', n) for n in control.TIMERS])
            self.assertTrue(all('jcv-imap.service' not in call for call in calls))

    def test_rollback_rejects_foreign_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            system = Path(directory)
            (system / control.TIMERS[0]).write_text('foreign')
            with patch.multiple(control, create=True, SYSTEM=system, ASSETS={n: n for n in control.UNITS},
                                load=lambda *a: {}, INSPECT={'inspect': lambda: {}},
                                protected=lambda snap, **kw: snap), self.assertRaisesRegex(RuntimeError, 'foreign_timer'):
                control.rollback(system)

    def test_assets_keep_sender_closed_and_use_relative_entry(self):
        for name in control.UNITS:
            raw = (ROOT / 'assets' / name).read_text()
            self.assertNotIn('--enable-live-socket', raw)
            self.assertNotIn('--deployment-approved', raw)
            if name.endswith('.service'):
                self.assertIn('WorkingDirectory=/opt/jcv-imap-monitor/current', raw)
                self.assertIn('ExecStart=/usr/bin/node scripts/imap/', raw)
            if 'monitor' in name and name.endswith('.service'):
                self.assertIn('TemporaryFileSystem=/run:ro', raw)
                self.assertIn('ExecStartPre=/usr/bin/test ! -e /run/jcv-imap-alert', raw)
                self.assertNotIn('InaccessiblePaths=-/run/jcv-imap-alert', raw)
                self.assertIn('SuccessExitStatus=2', raw)
                self.assertEqual('BindReadOnlyPaths=/run/jcv-imap-reader' in raw, 'heartbeat' not in name)

    def test_discovery_failure_and_unloaded_user_install_stop(self):
        for snapshot, error in [
            ({'discovery': {'list-unit-files': 1, 'list-units': 0}}, 'system_discovery_failed'),
            ({'discovery': {'list-unit-files': 0, 'list-units': 0},
              'user': {'managerPresent': True, 'inventoryComplete': True,
                       'discovery': {'list-unit-files': 1, 'list-units': 1}, 'units': {}}}, 'user_discovery_failed'),
            ({'discovery': {'list-unit-files': 0, 'list-units': 0},
              'user': {'managerPresent': False, 'inventoryComplete': True,
                       'installedUnits': {'/home/example/jcv-imap-monitor.timer': {}}}}, 'existing_installed_user_monitor')]:
            with self.subTest(error=error), self.assertRaisesRegex(RuntimeError, error):
                control.no_previous_install(snapshot)

    def test_reader_waits_for_socket_and_fails_closed_on_identity(self):
        socket = {'exists': True, 'type': 'socket', 'uid': 0, 'gid': 987, 'mode': '0o660'}
        directory = {**socket, 'type': 'directory', 'mode': '0o750'}
        facts = iter([{'exists': False}, socket, directory])
        with patch.multiple(control, create=True, INSPECT={'metadata': lambda p: next(facts)},
                            show=lambda unit, prop: 'active' if prop == 'ActiveState' else '10'), patch.object(control.time, 'sleep') as sleep:
            self.assertEqual(control.wait_reader({'groups': {'jcv-imap-readers': 987}}), socket)
            sleep.assert_called_once()
        with patch.multiple(control, create=True, INSPECT={'metadata': lambda p: {**socket, 'uid': 1000}}), self.assertRaisesRegex(RuntimeError, 'reader_socket_identity'):
            control.wait_reader({'groups': {'jcv-imap-readers': 987}})

    def test_reader_readiness_timeout(self):
        with patch.multiple(control, create=True, INSPECT={'metadata': lambda p: {'exists': False}},
                            show=lambda unit, prop: 'active' if prop == 'ActiveState' else '10'), patch.object(control.time, 'monotonic', side_effect=[0, 1]), self.assertRaisesRegex(RuntimeError, 'reader_readiness_timeout'):
            control.wait_reader({'groups': {'jcv-imap-readers': 987}}, timeout=0)

    def test_verify_cannot_pass_without_release_verification(self):
        with patch.multiple(control, create=True, INSPECT={'inspect': lambda: {}},
                            load=lambda *a: {'before': {}}, protected=lambda snap, **kw: snap,
                            assert_release=lambda: (_ for _ in ()).throw(RuntimeError('release_drift'))), self.assertRaisesRegex(RuntimeError, 'release_drift'):
            control.verify(Path('/unused-fixture'))

    def test_later_verify_uses_operation_snapshot_for_mutable_site(self):
        baseline = {'at': 'old'}; current = {'at': 'current'}
        seen = []
        with patch.multiple(control, create=True, INSPECT={'inspect': lambda: current},
                            load=lambda *a: {'before': baseline}, protected=lambda snap, **kw: 'stable',
                            acceptance=lambda before, **kw: seen.append(before)):
            control.verify(Path('/unused-fixture'))
        self.assertEqual(seen, [current])

    def test_source_manifest_rejects_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            task = Path(directory); root = task / 'imap-monitor'; root.mkdir()
            (task / '.tmp').mkdir()
            names = ['outer-deploy.py', 'control.py', 'package.py', 'inspect.py'] + ['assets/' + n for n in control.UNITS]
            rows = []
            for name in names:
                p = root / name; p.parent.mkdir(exist_ok=True); p.write_text('reviewed')
                rows.append({'path': 'imap-monitor/' + name, 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()})
            raw = json.dumps({'files': rows}).encode()
            (task / '.tmp/ops17-deploy-control-manifest.json').write_bytes(raw)
            expected = hashlib.sha256(raw).hexdigest()
            original = Path.read_bytes
            reads = []
            def concurrent_edit(path):
                if path == root / 'control.py':
                    reads.append(path)
                    if len(reads) > 1:
                        return b'unreviewed second read'
                return original(path)
            with patch.object(Path, 'read_bytes', concurrent_edit):
                result = outer.pinned(root, expected)
            self.assertEqual(result['control.py'], b'reviewed')
            self.assertEqual(len(reads), 1)
            self.assertEqual(len(result), 9)
            (root / 'control.py').write_text('changed after review')
            with self.assertRaisesRegex(ValueError, 'reviewed_source_drift'):
                outer.pinned(root, expected)


if __name__ == '__main__':
    unittest.main(verbosity=2)
