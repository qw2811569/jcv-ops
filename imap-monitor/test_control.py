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

ROOT = Path(__file__).resolve().parent


def module(name):
    spec = importlib.util.spec_from_file_location('ops17_' + name, ROOT / (name + '.py'))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


control = module('control')
package = module('package')
outer = module('outer-deploy')


class WindowTests(unittest.TestCase):
    def test_safe_window(self):
        control.window(datetime.fromisoformat('2026-11-16T16:20:00+08:00'))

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


class ControllerTests(unittest.TestCase):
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
                                load=lambda *args: before, protected=lambda snap: snap,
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
            with patch.multiple(control, create=True, SYSTEM=system, ASSETS={n: n for n in control.UNITS}, load=lambda *a: {}), self.assertRaisesRegex(RuntimeError, 'foreign_timer'):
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
                self.assertIn('InaccessiblePaths=-/run/jcv-imap-alert', raw)
                self.assertIn('SuccessExitStatus=2', raw)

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
            self.assertEqual(len(outer.pinned(root, expected)), 9)
            (root / 'control.py').write_text('changed after review')
            with self.assertRaisesRegex(ValueError, 'reviewed_source_drift'):
                outer.pinned(root, expected)


if __name__ == '__main__':
    unittest.main(verbosity=2)
