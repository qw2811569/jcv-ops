#!/usr/bin/env python3
"""Offline boundaries only; no production, cloud, socket or systemctl calls."""
import sys
from pathlib import Path
# The fixed remote readback is named inspect.py; keep stdlib inspect importable.
sys.path = [p for p in sys.path if Path(p).resolve() != Path(__file__).resolve().parent]
from datetime import datetime, timezone
import copy
import errno
import hashlib
import importlib.util
import json
import tempfile
import time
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
        control.window(datetime.fromisoformat('2026-11-16T14:20:00+08:00'))
        control.window(datetime.fromisoformat('2026-11-16T17:16:00+08:00'), reserve_seconds=480)
        with self.assertRaises(control.WindowWait):
            control.window(datetime.fromisoformat('2026-11-16T17:26:59+08:00'), reserve_seconds=480)

    def test_known_and_effective_triggers_stop(self):
        for text in ['2026-11-16T15:10:00+08:00', '2026-11-16T17:07:00+08:00',
                     '2026-11-16T17:37:00+08:00', '2026-11-16T16:35:00+08:00',
                     '2026-11-16T16:20:00+08:00', '2026-11-16T16:47:00+08:00',
                     '2026-11-16T18:23:00+08:00']:
            with self.subTest(text=text), self.assertRaises(control.WindowWait):
                control.window(datetime.fromisoformat(text))
        with self.assertRaises(control.WindowWait):
            control.window(datetime.fromisoformat('2026-11-16T16:20:00+08:00'),
                           [datetime.fromisoformat('2026-11-16T16:24:00+08:00')])

    def test_operation_deadline_ends_before_next_watchdog_margin(self):
        now = datetime.fromisoformat('2026-11-16T17:24:59+08:00')
        before = time.monotonic()
        deadline = control.operation_deadline('stage', now)
        remaining = deadline - before
        self.assertGreater(remaining, 119)
        self.assertLessEqual(remaining, 120.02)
        watchdog_boundary = datetime.fromisoformat('2026-11-16T17:27:00+08:00').timestamp()
        self.assertLessEqual(remaining, watchdog_boundary - now.timestamp())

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
    def test_subprocess_timeout_is_bounded_by_operation_deadline(self):
        deadline = time.monotonic() + 3
        with patch.object(control, 'OPERATION_DEADLINE', deadline), \
             patch.object(control.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='ok')) as run:
            control.run('systemctl', 'show', 'unit')
        self.assertLessEqual(run.call_args.kwargs['timeout'], 3)

    def test_subprocess_hitting_operation_deadline_returns_wait_window(self):
        with patch.object(control, 'OPERATION_DEADLINE', 2), \
             patch.object(control.time, 'monotonic', side_effect=[0, 3]), \
             patch.object(control.subprocess, 'run', side_effect=control.subprocess.TimeoutExpired('systemctl', 2)), \
             self.assertRaisesRegex(control.WindowWait, 'operation_deadline'):
            control.run('systemctl', 'show', 'unit')

    def test_inspection_subprocess_uses_remaining_deadline_and_stops_on_expiry(self):
        deadline = time.monotonic() + 3
        with patch.object(inspection, 'DEADLINE', deadline), \
             patch.object(inspection.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='ok')) as run:
            inspection.command(['systemctl', 'show'])
        self.assertLessEqual(run.call_args.kwargs['timeout'], 3)
        with patch.object(inspection, 'DEADLINE', 2), patch.object(inspection, 'WindowWait', control.WindowWait, create=True), \
             patch.object(inspection.time, 'monotonic', return_value=0), \
             patch.object(inspection.subprocess, 'run', side_effect=inspection.subprocess.TimeoutExpired('systemctl', 2)), \
             self.assertRaisesRegex(control.WindowWait, 'operation_deadline'):
            inspection.command(['systemctl', 'show'])

    def test_foreign_account_cannot_reuse_monitor_uid(self):
        account = SimpleNamespace(pw_name='jcv-imap-monitor', pw_uid=950)
        foreign = SimpleNamespace(pw_name='foreign-service', pw_uid=950)
        with self.assertRaisesRegex(RuntimeError, 'foreign_dedicated_uid_membership'):
            control.validate_unique_uid(account, [account, foreign])
        control.validate_unique_uid(account, [account])

    def test_action_failure_releases_producer_locks(self):
        with patch.object(control.sys, 'argv', ['control.py', 'verify', '--restore-point', '/opt/jcv-imap-monitor/backups/ops17-test']), \
             patch.object(control, 'INSPECT', {'set_deadline': lambda deadline: None}, create=True), \
             patch.object(control, 'point_path', return_value=Path('/unused-fixture')), \
             patch.object(control, 'operational_guard', return_value=('time', [42])), \
             patch.object(control.os, 'close') as close, \
             patch.object(control, 'verify', side_effect=RuntimeError('discovery_failed')), \
             self.assertRaisesRegex(RuntimeError, 'discovery_failed'):
            control.main()
        close.assert_called_once_with(42)

    def test_exec_config_fingerprint_ignores_pid1_invocation_results(self):
        first = '{ path=/fixed/node ; argv[]=/fixed/node scripts/entry.mjs ; ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }'
        later = first.replace('[n/a]', '[Mon 2026-11-16 08:00:00 UTC]').replace('pid=0', 'pid=123').replace('code=(null)', 'code=exited').replace('status=0/0', 'status=1/FAILURE')
        self.assertEqual(inspection.exec_fingerprint(first), inspection.exec_fingerprint(later))
        self.assertNotEqual(inspection.exec_fingerprint(first), inspection.exec_fingerprint(later.replace('scripts/entry.mjs', 'scripts/foreign.mjs')))

    def test_preflight_readback_keeps_all_repeated_properties(self):
        first = '{ path=/usr/bin/test ; argv[]=/usr/bin/test ! -e /run/jcv-imap-alert ; pid=0 }'
        second = '{ path=/fixed/node ; argv[]=/fixed/node namespace sender-isolated ; pid=0 }'
        output = 'ExecStartPre=' + first + '\nExecStartPre=' + second + '\n'
        with patch.object(inspection, 'command', return_value=[0, output]):
            values = inspection.units(['jcv-imap-monitor.service'])['jcv-imap-monitor.service']
        self.assertTrue(values['senderPathPreflight'])
        self.assertTrue(values['namespacePreflight'])
        self.assertEqual(values['ExecStartPreCount'], 2)
        self.assertEqual(values['ExecStartPreSha256'], inspection.exec_fingerprint(second))
        for row, missing in [(first, 'namespacePreflight'), (second, 'senderPathPreflight')]:
            with patch.object(inspection, 'command', return_value=[0, 'ExecStartPre=' + row + '\n']):
                self.assertFalse(inspection.units(['jcv-imap-monitor.service'])['jcv-imap-monitor.service'][missing])

    def test_native_bind_serialization_preserves_exact_scope(self):
        main = 'jcv-imap-monitor.service'
        heartbeat = 'jcv-imap-monitor-heartbeat.service'
        for value in ['/run/jcv-imap-reader', '/run/jcv-imap-reader:/run/jcv-imap-reader',
                      '/run/jcv-imap-reader:/run/jcv-imap-reader:rbind']:
            self.assertTrue(control.runtime_bind_allowed(main, value))
            self.assertFalse(control.runtime_bind_allowed(heartbeat, value))
        for value in ['', '/run/jcv-imap-alert', '/run/jcv-imap-reader:/run/foreign:rbind',
                      '/run/foreign:/run/jcv-imap-reader:rbind',
                      '/run/jcv-imap-reader:/run/jcv-imap-reader:rbind /run/extra']:
            self.assertFalse(control.runtime_bind_allowed(main, value))
        self.assertTrue(control.runtime_bind_allowed(heartbeat, ''))

    def test_resume_identity_checks_never_create_accounts_or_groups(self):
        with patch.object(control.grp, 'getgrnam', side_effect=KeyError), \
             patch.object(control, 'run') as run, \
             self.assertRaisesRegex(RuntimeError, 'activation_group_missing'):
            control.groups_and_user(create=False)
        run.assert_not_called()
        with patch.object(control.grp, 'getgrnam', return_value=SimpleNamespace(gr_gid=950)), \
             patch.object(control.pwd, 'getpwnam', side_effect=KeyError), \
             patch.object(control, 'run') as run, \
             self.assertRaisesRegex(RuntimeError, 'activation_account_missing'):
            control.groups_and_user(create=False)
        run.assert_not_called()

    def _resume_fixture(self, changed=None, expected_error=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            point = root / 'point'; point.mkdir()
            state = root / 'state'; state.mkdir(mode=0o700)
            heartbeat = root / 'heartbeat'; heartbeat.mkdir(mode=0o700)
            before = self._activation_snapshot()
            for name in control.UNITS:
                before['units'][name] = {'ActiveState': 'inactive', 'MainPID': '0', 'ControlPID': '0',
                                         'ExecMainStartTimestamp': 'n/a', 'UnitFileState': 'disabled'}
            candidate = Path('/fixed/release')
            identities = {'uid': state.stat().st_uid, 'gid': state.stat().st_gid, 'groups': {}}
            receipts = {'activation-intent.json': {'before': copy.deepcopy(before), 'units': control.UNITS,
                                                   'candidate': str(candidate)}, 'identities.json': copy.deepcopy(identities)}
            if changed:
                changed(before, state, point, receipts)
            with patch.multiple(control, create=True, STATE=state, HEARTBEAT=heartbeat,
                                INSPECT={'inspect': lambda: before, 'PRODUCER_UNITS': ['jcv-imap.service']}), \
                 patch.object(control, 'OPERATION_DEADLINE', None), \
                 patch.object(control, 'load', side_effect=lambda p, name: receipts[name]), \
                 patch.object(control, 'groups_and_user', return_value=identities) as accounts, \
                 patch.object(control, 'assert_release'), patch.object(control, 'assert_unit_files'), \
                 patch.object(control, 'real_directory'), patch.object(control, 'save') as save, \
                 patch.object(control, 'run') as run, patch.object(control, 'wait_reader') as wait, \
                 patch.object(control, 'acceptance', side_effect=[{'status': 'pre'}, {'status': 'final'}]), \
                 patch.object(control, 'finish_activation', wraps=control.finish_activation) as finish:
                if changed:
                    expected = self.assertRaisesRegex(RuntimeError, expected_error) if expected_error else self.assertRaises(RuntimeError)
                    with expected:
                        control.resume_before_first_start(point, candidate)
                    save.assert_not_called()
                    finish.assert_not_called()
                    run.assert_not_called()
                else:
                    self.assertEqual(control.resume_before_first_start(point, candidate), {'status': 'final'})
                    accounts.assert_called_once_with(create=False)
                    self.assertEqual([c.args[1] for c in save.call_args_list],
                                     ['resume-intent.json', 'first-poll.json', 'activated.json'])
                    finish.assert_called_once_with(point, before, identities)
                    wait.assert_called_once_with(identities)
                    self.assertEqual([c.args for c in run.call_args_list],
                                     [('systemctl', 'start', name) for name in
                                      ['jcv-imap-reader.service', 'jcv-imap-monitor.service', 'jcv-imap-monitor-heartbeat.service']]
                                     + [('systemctl', 'enable', '--now', *control.TIMERS)])

    def test_resume_accepts_only_complete_never_started_empty_install(self):
        self._resume_fixture()

    def test_resume_rejects_user_monitors_and_incomplete_discovery(self):
        changes = [
            (lambda b, s, p, r: b['user']['installedUnits'].update({'/home/user/jcv-imap-monitor.timer': {}}),
             'existing_installed_user_monitor'),
            (lambda b, s, p, r: b['user'].update(managerPresent=True,
                discovery={'list-unit-files': 0, 'list-units': 0}, units={'jcv-imap-reader.service': {}}), 'existing_user_monitor'),
            (lambda b, s, p, r: b['user'].update(inventoryComplete=False), 'user_inventory_incomplete'),
            (lambda b, s, p, r: b['user'].update(managerPresent=True,
                discovery={'list-unit-files': 0, 'list-units': 1}), 'user_discovery_failed'),
            (lambda b, s, p, r: b['discovery'].update({'list-unit-files': 1}), 'system_discovery_failed')]
        for index, (change, error) in enumerate(changes):
            with self.subTest(index=index):
                self._resume_fixture(change, error)

    def test_fresh_activation_runs_real_finish_sequence_with_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            program = root / 'program'; program.mkdir()
            point = root / 'point'; point.mkdir()
            assets = {name: 'fixture ' + name for name in control.UNITS}
            identities = {'uid': root.stat().st_uid, 'gid': root.stat().st_gid,
                          'groups': {'jcv-imap-readers': 987}}
            before = self._activation_snapshot()
            staged = {'assetHashes': {n: package.sha(raw.encode()) for n, raw in assets.items()},
                      'candidate': str(program / 'releases' / package.TAR_SHA)}
            with patch.multiple(control, create=True, ROOT=program, STATE=root / 'state', HEARTBEAT=root / 'heartbeat',
                                SYSTEM=root / 'units', ASSETS=assets, PACKAGE={'TAR_SHA': package.TAR_SHA,
                                'sha': package.sha, 'verify_tree': lambda *a, **kw: None},
                                INSPECT={'inspect': lambda: before, 'PRODUCER_UNITS': ['jcv-imap.service']}), \
                 patch.object(control, 'OPERATION_DEADLINE', None), \
                 patch.object(control, 'load', side_effect=lambda p, n: staged if n == 'staged.json' else before), \
                 patch.object(control, 'no_previous_install'), \
                 patch.object(control, 'groups_and_user', return_value=identities), \
                 patch.object(control.os, 'chown'), patch.object(control, 'atomic'), \
                 patch.object(control, 'assert_unit_files'), patch.object(control, 'save') as save, \
                 patch.object(control, 'run') as run, patch.object(control, 'wait_reader') as wait, \
                 patch.object(control, 'acceptance', side_effect=[{'status': 'pre'}, {'status': 'final'}]):
                self.assertEqual(control.activate(point), {'status': 'final'})
                wait.assert_called_once_with(identities)
                self.assertEqual([c.args[1] for c in save.call_args_list],
                                 ['activation-intent.json', 'identities.json', 'first-poll.json', 'activated.json'])
                self.assertEqual([c.args for c in run.call_args_list][-4:],
                                 [('systemctl', 'start', name) for name in
                                  ['jcv-imap-reader.service', 'jcv-imap-monitor.service', 'jcv-imap-monitor-heartbeat.service']]
                                 + [('systemctl', 'enable', '--now', *control.TIMERS)])

    def test_resume_rejects_used_or_foreign_install_before_write(self):
        changes = [lambda b, s, p, r: b['units'][control.SERVICES[0]].update(MainPID='123'),
                   lambda b, s, p, r: b['units'][control.SERVICES[0]].update(ExecMainStartTimestamp='already ran'),
                   lambda b, s, p, r: b['units'][control.TIMERS[0]].update(UnitFileState='enabled'),
                   lambda b, s, p, r: b['runtime'].update({'/run/jcv-imap-reader': {'exists': True}}),
                   lambda b, s, p, r: (s / 'outbox.json').write_text('retain these events'),
                   lambda b, s, p, r: (p / 'first-poll.json').write_text('previous phase'),
                   lambda b, s, p, r: s.chmod(0o755),
                   lambda b, s, p, r: r['identities.json'].update(uid=-1),
                   lambda b, s, p, r: r['activation-intent.json'].update(candidate='/foreign/release'),
                   lambda b, s, p, r: b['producerAcl'].update(sha256='foreign ACL')]
        for index, change in enumerate(changes):
            with self.subTest(index=index):
                self._resume_fixture(change)

    def test_missing_readback_dependency_is_a_fact_not_a_crash(self):
        with patch.object(inspection.subprocess, 'run', side_effect=FileNotFoundError()):
            self.assertEqual(inspection.command(['/usr/bin/node', '--version']), [127, ''])

    def test_runtime_command_result_survives_receipt_json_roundtrip(self):
        with patch.object(inspection.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='v22.0.0\n')):
            value = inspection.command(['/fixed-fixture/node', '--version'])
        self.assertEqual(value, json.loads(json.dumps(value)))

    def test_kernel_acl_readback_preserves_actual_bytes_without_getfacl(self):
        directory = SimpleNamespace(st_mode=0o40700, st_uid=998, st_gid=998)
        with patch.object(Path, 'lstat', return_value=directory), patch.object(
                inspection.os, 'getxattr', create=True, return_value=b'kernel ACL bytes'):
            result = inspection.producer_acl()
        self.assertEqual(result['exitCode'], 0)
        self.assertEqual(result['paths']['/var/lib/jcv-imap']['xattrs']['system.posix_acl_access']['sha256'],
                         hashlib.sha256(b'kernel ACL bytes').hexdigest())
        with patch.object(Path, 'lstat', return_value=directory), patch.object(
                inspection.os, 'getxattr', create=True, side_effect=OSError(errno.ENODATA, 'absent')):
            result = inspection.producer_acl()
        self.assertEqual(result['exitCode'], 0)
        self.assertFalse(result['paths']['/var/lib/jcv-imap']['xattrs']['system.posix_acl_access']['present'])

    def test_kernel_acl_read_error_stops(self):
        directory = SimpleNamespace(st_mode=0o40700, st_uid=998, st_gid=998)
        with patch.object(Path, 'lstat', return_value=directory), patch.object(
                inspection.os, 'getxattr', create=True, side_effect=PermissionError(errno.EPERM, 'denied')):
            self.assertEqual(inspection.producer_acl()['exitCode'], 1)

    def test_stage_rejects_node20_without_falling_back(self):
        snapshot = {'producerAcl': {'exitCode': 0, 'method': 'linux-posix-acl-xattr/v1'},
                    'monitorRuntime': {'entry': '/opt/jcv-imap/runtime/bin/node', 'trusted': True, 'version': [0, 'v20.20.2\n']}}
        with patch.multiple(control, create=True, INSPECT={'inspect': lambda: snapshot},
                            no_previous_install=lambda snap: None), self.assertRaisesRegex(RuntimeError, 'node_version'):
            control.stage(Path('/unused-fixture'), b'')

    def test_protected_keeps_runtime_acl_and_normal_site_updates_distinct(self):
        baseline = {'units': {}, 'paths': {p: {'sha': 'before'} for p in control.PROTECTED_PATHS},
                    'producerAcl': {'kernelSha': 'ACL'}, 'monitorRuntime': {'sha': 'node'}, 'runtime': {}}
        after = copy.deepcopy(baseline)
        after['paths']['/srv/jcv-imap/site/status.json']['sha'] = 'natural watchdog update'
        with patch.object(control, 'INSPECT', {'PRODUCER_UNITS': []}, create=True):
            self.assertNotEqual(control.protected(baseline), control.protected(after))
            self.assertEqual(control.protected(baseline, stable=True), control.protected(after, stable=True))
            after['monitorRuntime']['sha'] = 'foreign runtime'
            self.assertNotEqual(control.protected(baseline, stable=True), control.protected(after, stable=True))

    def _activation_snapshot(self):
        paths = {p: {'exists': True, 'sha256': 'before'} for p in control.PROTECTED_PATHS}
        paths['/srv/jcv-imap/site/current'] = {'exists': True, 'type': 'symlink', 'target': 'before'}
        return {'units': {'jcv-imap.service': {'LoadState': 'loaded', 'UnitFileState': 'static',
                                             'unitFiles': {'/fixed/unit': {'sha256': 'unit'}},
                                             'ExecMainStartTimestamp': 'before'}},
                'paths': paths, 'producerAcl': {'sha256': 'acl'},
                'monitorRuntime': {'sha256': 'node'}, 'runtime': {},
                'discovery': {'list-unit-files': 0, 'list-units': 0},
                'user': {'managerPresent': False, 'inventoryComplete': True, 'installedUnits': {}}}

    def _check_activation_baseline_gate(self, baseline, current, allowed):
        class FirstWriteReached(Exception):
            pass
        staged = {'assetHashes': {}, 'candidate': str(control.ROOT / 'releases' / package.TAR_SHA)}
        def receipt(point, name):
            return staged if name == 'staged.json' else baseline
        with patch.multiple(control, create=True,
                            ASSETS={}, PACKAGE={'TAR_SHA': package.TAR_SHA, 'verify_tree': lambda *a, **kw: None},
                            INSPECT={'inspect': lambda: current, 'PRODUCER_UNITS': ['jcv-imap.service']}), \
             patch.object(control, 'OPERATION_DEADLINE', None), \
             patch.object(control, 'load', side_effect=receipt), \
             patch.object(control, 'no_previous_install'), \
             patch.object(control, 'save', side_effect=FirstWriteReached) as save, \
             patch.object(control, 'groups_and_user') as accounts, \
             patch.object(control, 'atomic', side_effect=AssertionError('no unit writes in fixture')):
            if allowed:
                with self.assertRaises(FirstWriteReached):
                    control.activate(Path('/unused-fixture'))
                self.assertEqual(save.call_args.args[1], 'activation-intent.json')
                self.assertEqual(save.call_args.args[2]['before'], current)
            else:
                with self.assertRaisesRegex(RuntimeError, 'baseline_changed_restage'):
                    control.activate(Path('/unused-fixture'))
                save.assert_not_called()
            accounts.assert_not_called()

    def test_activate_allows_normal_publication_since_stage(self):
        baseline = self._activation_snapshot()
        current = copy.deepcopy(baseline)
        current['paths']['/srv/jcv-imap/site/current']['target'] = 'new release'
        current['paths']['/srv/jcv-imap/site/status.json']['sha256'] = 'normal publisher update'
        current['units']['jcv-imap.service']['ExecMainStartTimestamp'] = 'new invocation'
        self._check_activation_baseline_gate(baseline, current, allowed=True)

    def test_activate_still_rejects_stable_drift_before_first_write(self):
        baseline = self._activation_snapshot()
        changes = [lambda s: s['paths']['/opt/jcv-imap/current'].update(sha256='changed program'),
                   lambda s: s['paths']['/opt/jcv-imap/bin/run-production.sh'].update(sha256='changed wrapper'),
                   lambda s: s['units']['jcv-imap.service']['unitFiles']['/fixed/unit'].update(sha256='changed unit'),
                   lambda s: s['producerAcl'].update(sha256='changed ACL'),
                   lambda s: s['monitorRuntime'].update(sha256='changed runtime'),
                   lambda s: s['runtime'].update({'/run/jcv-imap-alert': {'exists': True}})]
        for index, change in enumerate(changes):
            current = copy.deepcopy(baseline)
            change(current)
            with self.subTest(index=index):
                self._check_activation_baseline_gate(baseline, current, allowed=False)

    def test_acceptance_rejects_site_change_during_action(self):
        before = self._activation_snapshot()
        after = copy.deepcopy(before)
        after['paths']['/srv/jcv-imap/site/status.json']['sha256'] = 'changed during action'
        with patch.multiple(control, create=True,
                            INSPECT={'inspect': lambda: after, 'PRODUCER_UNITS': ['jcv-imap.service']},
                            show=lambda *a: '0', assert_release=lambda: {}, assert_unit_files=lambda: None,
                            state_readback=lambda: {str(control.STATE): {'active': []}}), \
             patch.object(control, 'OPERATION_DEADLINE', None), \
             patch.object(control, 'run', side_effect=AssertionError('no service command in fixture')), \
             self.assertRaisesRegex(RuntimeError, 'protected_producer_or_sender_changed'):
            control.acceptance(before)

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
                self.assertIn('ExecStart=/opt/jcv-imap/runtime/bin/node scripts/imap/', raw)
                self.assertNotIn('/usr/bin/node', raw)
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

    def test_unit_discovery_stops_at_first_failed_subprocess(self):
        calls = []
        def fail(argv):
            calls.append(argv)
            return [1, '']
        with patch.object(inspection, 'DEADLINE', None), patch.object(inspection, 'command', side_effect=fail), \
             self.assertRaisesRegex(RuntimeError, 'discovery_failed:list-unit-files'):
            inspection.discover()
        self.assertEqual(len(calls), 1)

    def test_template_unit_inventory_skips_impossible_show_and_hashes_files(self):
        with tempfile.TemporaryDirectory() as root:
            unit = Path(root) / 'jcv-unit-failure-alert@.service'
            unit.write_text('[Service]\nExecStart=/usr/bin/true\n')
            dropins = Path(str(unit) + '.d')
            dropins.mkdir()
            dropin = dropins / 'local.conf'
            dropin.write_text('[Service]\nRestart=no\n')
            with patch.object(inspection, 'DEADLINE', None), \
                 patch.object(inspection, 'Path', side_effect=lambda value: Path(root) if str(value) == '/etc/systemd/system' else Path(root) / Path(value).name if str(value).startswith('/etc/systemd/system/') else Path(value)), \
                 patch.object(inspection, 'command', side_effect=AssertionError('template must not use systemctl show')):
                values = inspection.units(['jcv-unit-failure-alert@.service'])['jcv-unit-failure-alert@.service']
            self.assertEqual(values['ActiveState'], 'not-applicable')
            self.assertEqual(values['SubState'], 'template')
            self.assertEqual(len(values['unitFiles']), 2)

    def test_linked_template_target_change_is_protected(self):
        with tempfile.TemporaryDirectory() as root:
            system = Path(root) / 'system'
            system.mkdir()
            target = Path(root) / 'outside.service'
            target.write_text('[Service]\nExecStart=/usr/bin/true\n')
            link = system / 'jcv-unit-failure-alert@.service'
            link.symlink_to(target)
            def inventory_path(value):
                return system if str(value) == '/etc/systemd/system' else Path(value)
            with patch.object(inspection, 'DEADLINE', None), \
                 patch.object(inspection, 'Path', side_effect=inventory_path), \
                 patch.object(inspection, 'command', side_effect=AssertionError('template must not use show')):
                before = inspection.units([link.name])
                target.write_text('[Service]\nExecStart=/usr/bin/false\n')
                after = inspection.units([link.name])
            def snapshot(units):
                return {'units': units, 'paths': {p: {} for p in control.PROTECTED_PATHS},
                        'producerAcl': {}, 'monitorRuntime': {}, 'runtime': {}}
            with patch.object(control, 'INSPECT', {'PRODUCER_UNITS': []}, create=True):
                self.assertNotEqual(control.protected(snapshot(before)), control.protected(snapshot(after)))

    def test_broken_template_link_stops_without_querying_systemd(self):
        with tempfile.TemporaryDirectory() as root:
            link = Path(root) / 'jcv-unit-failure-alert@.service'
            link.symlink_to(Path(root) / 'absent.service')
            def inventory_path(value):
                return Path(root) if str(value) == '/etc/systemd/system' else Path(value)
            with patch.object(inspection, 'DEADLINE', None), \
                 patch.object(inspection, 'Path', side_effect=inventory_path), \
                 patch.object(inspection, 'command', side_effect=AssertionError('template must not use show')), \
                 self.assertRaises((OSError, RuntimeError)):
                inspection.units([link.name])

    def test_linked_template_dropin_target_change_is_detected(self):
        with tempfile.TemporaryDirectory() as root:
            system = Path(root) / 'system'
            system.mkdir()
            unit = system / 'jcv-unit-failure-alert@.service'
            unit.write_text('[Service]\nExecStart=/usr/bin/true\n')
            outside = Path(root) / 'outside-dropins'
            outside.mkdir()
            target = Path(root) / 'outside.conf'
            target.write_text('[Service]\nRestart=no\n')
            (outside / 'local.conf').symlink_to(target)
            Path(str(unit) + '.d').symlink_to(outside, target_is_directory=True)
            def inventory_path(value):
                return system if str(value) == '/etc/systemd/system' else Path(value)
            with patch.object(inspection, 'DEADLINE', None), \
                 patch.object(inspection, 'Path', side_effect=inventory_path), \
                 patch.object(inspection, 'command', side_effect=AssertionError('template must not use show')):
                before = inspection.units([unit.name])
                target.write_text('[Service]\nRestart=always\n')
                after = inspection.units([unit.name])
            self.assertNotEqual(before, after)

    def test_masked_template_keeps_dev_null_identity(self):
        with tempfile.TemporaryDirectory() as root:
            link = Path(root) / 'jcv-unit-failure-alert@.service'
            link.symlink_to('/dev/null')
            with patch.object(inspection, 'DEADLINE', None):
                facts = inspection.unit_file_metadata(link)
            self.assertEqual(facts['resolvedPath'], '/dev/null')
            self.assertTrue(facts['resolvedMetadata']['masked'])

    def test_reader_waits_for_socket_and_fails_closed_on_identity(self):
        socket = {'exists': True, 'type': 'socket', 'uid': 0, 'gid': 987, 'mode': '0o660'}
        directory = {**socket, 'type': 'directory', 'mode': '0o750'}
        facts = iter([{'exists': False}, socket, directory])
        with patch.multiple(control, create=True, INSPECT={'metadata': lambda p: next(facts)},
                            show=lambda unit, prop: 'active' if prop == 'ActiveState' else '10'), patch.object(control.time, 'sleep') as sleep:
            self.assertEqual(control.wait_reader({'groups': {'jcv-imap-readers': 987}}), socket)
            sleep.assert_called_once()
        with patch.multiple(control, create=True, INSPECT={'metadata': lambda p: {**socket, 'uid': 1000}},
                            show=lambda unit, prop: 'active' if prop == 'ActiveState' else '10'), self.assertRaisesRegex(RuntimeError, 'reader_socket_identity'):
            control.wait_reader({'groups': {'jcv-imap-readers': 987}})

    def test_reader_waits_for_0770_initialization_and_checks_liveness(self):
        socket = {'exists': True, 'type': 'socket', 'uid': 0, 'gid': 987, 'mode': '0o660'}
        directory = {**socket, 'type': 'directory', 'mode': '0o750'}
        facts = iter([{**socket, 'mode': '0o770'}, directory, socket, directory])
        with patch.multiple(control, create=True, INSPECT={'metadata': lambda p: next(facts)},
                            show=lambda unit, prop: 'active' if prop == 'ActiveState' else '10'), patch.object(control.time, 'sleep') as sleep:
            self.assertEqual(control.wait_reader({'groups': {'jcv-imap-readers': 987}}), socket)
            sleep.assert_called_once()
        with patch.multiple(control, create=True, INSPECT={'metadata': lambda p: socket},
                            show=lambda *a: '0'), self.assertRaisesRegex(RuntimeError, 'reader_failed_before_ready'):
            control.wait_reader({'groups': {'jcv-imap-readers': 987}})

    def test_reader_readiness_timeout(self):
        with patch.multiple(control, create=True, INSPECT={'metadata': lambda p: {'exists': False}},
                            show=lambda unit, prop: 'active' if prop == 'ActiveState' else '10'), patch.object(control.time, 'monotonic', side_effect=[0, 1]), self.assertRaisesRegex(RuntimeError, 'reader_readiness_timeout'):
            control.wait_reader({'groups': {'jcv-imap-readers': 987}}, timeout=0)

    def test_verify_cannot_pass_without_release_verification(self):
        with patch.multiple(control, create=True, INSPECT={'inspect': lambda: {}},
                            load=lambda *a: {'before': {}}, protected=lambda snap, **kw: snap,
                            show=lambda *a: '0',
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
            task = Path(directory).resolve(); root = task / 'imap-monitor'; root.mkdir()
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
