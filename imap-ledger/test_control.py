"""Offline lifecycle failure checks. Fake systemd/Node; no production execution."""
import importlib.util
import contextlib
import grp
import io
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('ops11_control', HERE / 'control.py')
control = importlib.util.module_from_spec(spec)
spec.loader.exec_module(control)
stage_spec = importlib.util.spec_from_file_location('ops11_stage', HERE / 'stage-program.py')
stage = importlib.util.module_from_spec(stage_spec)
stage_spec.loader.exec_module(stage)
DEPLOY_FILES = dict(control.FILES)


class WindowBoundary(unittest.TestCase):
    def setUp(self):
        for module in [control, stage]:
            context = patch.object(module, 'DEPLOYMENT_DATE', datetime(2026, 11, 16).date())
            context.start()
            self.addCleanup(context.stop)

    def test_configured_day_cannot_run_early_or_after_its_cutoff(self):
        for module in [control, stage]:
            module.configure_deployment_date('2026-11-17')
            for day, hour, minute, reason in [(16, 9, 7, 'deployment_not_started'), (17, 15, 0, 'window_expired'), (18, 9, 7, 'window_expired')]:
                class Clock(datetime):
                    @classmethod
                    def now(cls, tz=None):
                        return cls(2026, 11, day, hour, minute, tzinfo=tz)
                with self.subTest(module=module.__name__, day=day), patch.object(module, 'datetime', Clock):
                    with self.assertRaisesRegex(module.WindowWait, reason):
                        module.window_now()
            class OpenClock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return cls(2026, 11, 17, 9, 7, tzinfo=tz)
            with patch.object(module, 'datetime', OpenClock):
                self.assertEqual(module.window_now().day, 17)

    def test_missing_or_invalid_deployment_date_is_rejected(self):
        for module in [control, stage]:
            for value in [None, '', '20261117', '2026-02-30']:
                with self.subTest(module=module.__name__, value=value):
                    with self.assertRaisesRegex(RuntimeError, 'deployment_date_'):
                        module.configure_deployment_date(value)

    def test_readback_does_not_query_properties_of_removed_units(self):
        def show(unit, field):
            absent = unit.startswith('jcv-imap-ledger')
            if field == 'LoadState':
                return 'not-found' if absent else 'loaded'
            if absent:
                raise AssertionError('removed unit property queried')
            return ''
        with patch.object(control, 'show', show):
            units = control.readback()
        for name, values in units.items():
            if name.startswith('jcv-imap-ledger'):
                self.assertEqual(values, {'LoadState': 'not-found'})

    def test_failed_native_command_identifies_argv_without_printing_stderr(self):
        error = subprocess.CalledProcessError(1, ['systemctl', 'stop', 'jcv-imap-ledger.timer'],
                                            stderr='synthetic diagnostic')
        with patch.object(control.subprocess, 'run', side_effect=error):
            with self.assertRaises(control.NativeCommandError) as captured:
                control.run('systemctl', 'stop', 'jcv-imap-ledger.timer')
        output = io.StringIO()
        with patch.object(control, 'main', side_effect=captured.exception), contextlib.redirect_stdout(output):
            self.assertEqual(control.cli(), 2)
        value = json.loads(output.getvalue())
        self.assertEqual(value['command'], error.cmd)
        self.assertEqual(value['commandExitCode'], 1)
        self.assertEqual(value['stderrSha256'], control.sha(b'synthetic diagnostic'))
        self.assertNotIn('synthetic diagnostic', output.getvalue())

    def test_window_is_checked_before_guard_can_report_watchdog_busy(self):
        output = io.StringIO()
        with patch('sys.argv', ['ops11.py', 'daily', '--restore-point', '/synthetic', '--deployment-date', '2026-11-16']), \
             patch.object(control, 'window_now', side_effect=control.WindowWait('watchdog_window')), \
             patch.object(control, 'guard') as guard, contextlib.redirect_stdout(output):
            self.assertEqual(control.cli(), 75)
        guard.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())['status'], 'WAIT_WINDOW')

    def test_window_rejection_is_wait_without_withdrawal(self):
        for module in [control, stage]:
            for reason in ['watchdog_window', 'window_expired']:
                with self.subTest(module=module.__name__, reason=reason):
                    output = io.StringIO()
                    with patch.object(module, 'main', side_effect=module.WindowWait(reason)), contextlib.redirect_stdout(output):
                        self.assertEqual(module.cli(), 75)
                    self.assertEqual(json.loads(output.getvalue()), {'status': 'WAIT_WINDOW',
                        'reasonCode': reason, 'retryable': reason == 'watchdog_window', 'withdrawalRequired': False, 'mutationStarted': False})

    def test_preflight_failure_has_no_withdrawal_and_exit_two(self):
        output = io.StringIO()
        with patch.object(control, 'main', side_effect=RuntimeError('synthetic_failure')), contextlib.redirect_stdout(output):
            self.assertEqual(control.cli(), 2)
        self.assertEqual(json.loads(output.getvalue())['status'], 'STOP_NO_CHANGE')

    def test_both_operations_use_dedicated_window_exception(self):
        for module in [control, stage]:
            for hour, minute, reason in [(15, 0, 'window_expired'), (2, 4, 'watchdog_window'), (2, 35, 'watchdog_window')]:
                class Clock(datetime):
                    @classmethod
                    def now(cls, tz=None):
                        return cls(2026, 11, 16, hour, minute, tzinfo=tz)
                with self.subTest(module=module.__name__, hour=hour, minute=minute), patch.object(module, 'datetime', Clock):
                    with self.assertRaisesRegex(module.WindowWait, reason):
                        module.window_now()


class GuardBoundary(unittest.TestCase):
    def test_preflight_and_mutating_failures_are_distinct_in_both_entrypoints(self):
        for module in [control, stage]:
            for changed in [False, True]:
                def fail():
                    if changed:
                        module.mark_mutation()
                    raise RuntimeError('synthetic_failure')
                output = io.StringIO()
                with self.subTest(module=module.__name__, changed=changed), patch.object(module, 'main', fail), contextlib.redirect_stdout(output):
                    self.assertEqual(module.cli(), 2)
                result = json.loads(output.getvalue())
                self.assertEqual(result['mutationStarted'], changed)
                self.assertEqual(result['withdrawalRequired'], changed)
                self.assertEqual(result['status'], 'STOP_NEEDS_WITHDRAWAL_RECEIPT' if changed else 'STOP_NO_CHANGE')

    def test_elapsed_window_after_mutation_requires_withdrawal(self):
        for module in [control, stage]:
            def fail():
                module.mark_mutation()
                raise module.WindowWait('timer_too_close')
            output = io.StringIO()
            with patch.object(module, 'main', fail), contextlib.redirect_stdout(output):
                self.assertEqual(module.cli(), 2)
            self.assertTrue(json.loads(output.getvalue())['withdrawalRequired'])

    def test_unknown_writer_pid_and_unloaded_service_are_rejected(self):
        for module in [control, stage]:
            for field, value in [('LoadState', 'not-found'), ('MainPID', ''), ('ControlPID', '')]:
                def show(unit, name):
                    return value if name == field else {'LoadState':'loaded','MainPID':'0','ControlPID':'0','InvocationID':'abc'}[name]
                with self.subTest(module=module.__name__, field=field), patch.object(module, 'show', show):
                    with self.assertRaisesRegex(RuntimeError, 'writer_state_unknown'):
                        module.writer_snapshot()

    def test_running_writer_waits_without_forcing_it_to_stop(self):
        for module in [control, stage]:
            def show(unit, name):
                return {'LoadState':'loaded','MainPID':'123','ControlPID':'0','InvocationID':'abc'}[name]
            with patch.object(module, 'show', show):
                with self.assertRaisesRegex(module.WindowWait, 'writer_running'):
                    module.writer_snapshot()

    def test_timer_gap_is_required_even_for_rollback_with_an_active_timer(self):
        for module in [control, stage]:
            now = datetime.now(module.ZoneInfo('UTC'))
            row={'LoadState':'loaded','ActiveState':'active','UnitFileState':'enabled',
                 'NextElapseUSecRealtime':(now+timedelta(seconds=60)).strftime('%a %Y-%m-%d %H:%M:%S UTC')}
            with self.assertRaisesRegex(module.WindowWait,'timer_too_close'):
                module.timer_gap({'timer':row},required=False)
            row['NextElapseUSecRealtime']=''
            with self.assertRaisesRegex(RuntimeError,'timer_next_unknown'):
                module.timer_gap({'timer':row},required=False)
            row.update(ActiveState='inactive',UnitFileState='disabled')
            module.timer_gap({'timer':row},required=False)
            with self.assertRaisesRegex(RuntimeError,'timer_state_changed'):
                module.timer_gap({'timer':row})

    def test_entry_reserves_operation_budget_and_postcheck_ignores_elapsed_clock(self):
        class Clock(datetime):
            value = (2026, 11, 17, 1, 31, 55)
            @classmethod
            def now(cls, tz=None): return cls(*cls.value, tzinfo=tz)
        timers = {'watchdog': {'LoadState': 'loaded', 'ActiveState': 'active', 'UnitFileState': 'enabled',
                  'NextElapseUSecRealtime': 'Tue 2026-11-17 01:35:00 UTC'}}
        writers = {'publisher': {'MainPID': '0', 'ControlPID': '0', 'InvocationID': 'a'}}
        for module in [control, stage]:
            with patch.object(module, 'datetime', Clock), patch.object(module, 'GUARD_TIMERS', timers), \
                 patch.object(module, 'GUARD_WRITERS', writers), patch.object(module, 'writer_snapshot', return_value=writers), \
                 patch.object(module, 'timer_snapshot', return_value=timers):
                Clock.value = (2026, 11, 17, 1, 31, 55)
                with self.assertRaisesRegex(module.WindowWait, 'timer_too_close'): module.timer_gap(timers)
                Clock.value = (2026, 11, 17, 1, 27, 0)  # Exactly 180 + 300 seconds.
                module.timer_gap(timers)
                Clock.value = (2026, 11, 17, 1, 32, 1)  # Same schedule, now only 179 seconds.
                module.assert_guard_state()

    def test_postcheck_rejects_retiming_even_with_an_unchanged_writer(self):
        timers = {'watchdog': {'LoadState': 'loaded', 'ActiveState': 'active', 'UnitFileState': 'enabled',
                  'NextElapseUSecRealtime': 'Tue 2026-11-17 01:35:00 UTC'}}
        changed = {'watchdog': {**timers['watchdog'], 'NextElapseUSecRealtime': 'Tue 2026-11-17 02:05:00 UTC'}}
        writers = {'publisher': {'MainPID': '0', 'ControlPID': '0', 'InvocationID': 'a'}}
        for module in [control, stage]:
            with patch.object(module, 'GUARD_TIMERS', timers), patch.object(module, 'GUARD_WRITERS', writers), \
                 patch.object(module, 'writer_snapshot', return_value=writers), patch.object(module, 'timer_snapshot', return_value=changed):
                with self.assertRaisesRegex(RuntimeError, 'timer_next_changed_during_operation'): module.assert_guard_state()

    def test_same_pid_with_a_new_invocation_is_rejected(self):
        for module in [control, stage]:
            before={'publisher':{'MainPID':'0','ControlPID':'0','InvocationID':'a'}}
            after={'publisher':{'MainPID':'0','ControlPID':'0','InvocationID':'b'}}
            with patch.object(module,'GUARD_WRITERS',before), patch.object(module,'writer_snapshot',return_value=after):
                with self.assertRaisesRegex(RuntimeError,'writer_changed_during_ledger_operation'):
                    module.assert_guard_state()

    def test_guard_failure_closes_existing_lock_fds_without_removing_them(self):
        for module in [control,stage]:
            with tempfile.TemporaryDirectory(dir=HERE.parent/'.tmp') as temp:
                root=Path(temp);data=root/'data';point=root/'backups/ops11-synthetic'
                point.mkdir(parents=True);point.chmod(0o700);(data/'state').mkdir(parents=True)
                paths=[root/'.deployment.lock',data/'state/run.lock']
                for path in paths:path.touch()
                opened=[];original_open=os.open;original_stat=Path.stat
                def opened_file(path,*args,**kwargs):
                    fd=original_open(path,*args,**kwargs)
                    if path in paths:opened.append(fd)
                    return fd
                def stat_point(path,*args,**kwargs):
                    meta=original_stat(path,*args,**kwargs)
                    return SimpleNamespace(st_uid=0,st_mode=meta.st_mode) if path==point else meta
                replies=[SimpleNamespace(read=lambda value=value:value.encode()) for value in
                         ['jcv-dev','jcv-dev-joyce-20260605','6713727124463636319']]
                with patch.object(module,'ROOT',root),patch.object(module,'DATA',data), \
                     patch.object(module.os,'geteuid',return_value=0),patch.object(Path,'stat',stat_point), \
                     patch.object(module.os,'open',opened_file),patch.object(module.urllib.request,'build_opener') as opener, \
                     patch.object(module,'writer_snapshot',side_effect=RuntimeError('writer_state_unknown')):
                    opener.return_value.open.side_effect=replies
                    with self.assertRaisesRegex(RuntimeError,'writer_state_unknown'):
                        if module is control:module.guard(point)
                        else:
                            with patch('sys.argv',['ops11.py','--restore-point',str(point),'--deployment-date','2026-11-17']),patch.object(stage,'window_now'):
                                stage.main()
                self.assertEqual(len(opened),2)
                for fd in opened:
                    with self.assertRaises(OSError):os.fstat(fd)
                for path in paths:self.assertTrue(path.is_file())

    def test_saturday_publisher_slot_is_wait(self):
        class Clock(datetime):
            @classmethod
            def now(cls,tz=None):
                return cls(2026,11,21,10,7,tzinfo=tz)
        for module in [control,stage]:
            with patch.object(module,'DEPLOYMENT_DATE',datetime(2026,11,21).date()), patch.object(module,'datetime',Clock):
                with self.assertRaisesRegex(module.WindowWait,'saturday_publisher_window'):
                    module.window_now()


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 11, 16, 2, 20, tzinfo=tz)


class WrapperBoundary(unittest.TestCase):
    def test_live_without_loaded_ledger_environment_keeps_original_flags(self):
        with tempfile.TemporaryDirectory(dir=HERE.parent / '.tmp') as directory:
            home = Path(directory)
            program = home / 'opt/current'
            program.mkdir(parents=True)
            (home / 'opt/runtime/bin').mkdir(parents=True)
            (home / 'opt/bin').mkdir()
            (home / 'opt/bin/site-permissions.py').write_text('# synthetic permissions helper\n')
            (home / 'opt/active-judgment-id').write_text('2026-10-09-c-negval-period\n')
            binary = home / 'opt/runtime/bin/node'
            # This executable is Python, not Node; it records only synthetic argv.
            binary.write_text('#!/usr/bin/python3\nimport json,sys\nfrom pathlib import Path\n'
                              'Path(' + repr(str(home / 'argv.json')) + ').write_text(json.dumps(sys.argv[1:]))\n')
            binary.chmod(0o700)
            (home / 'bin').mkdir()
            hostname = home / 'bin/hostname'
            hostname.write_text('#!/bin/sh\nprintf "%s\\n" jcv-dev\n')
            hostname.chmod(0o700)
            script = (HERE / 'assets/wrapper').read_text().replace('/opt/jcv-imap', str(home / 'opt')).replace('/var/lib/jcv-imap', str(home / 'data'))
            wrapper = home / 'wrapper'
            wrapper.write_text(script)
            environment = {**os.environ, 'PATH': str(home / 'bin') + ':/usr/bin:/bin'}
            environment.pop('IMAP_LEDGER_ROOT', None)
            result = subprocess.run(['bash', str(wrapper), 'live', '--synthetic-only'],
                                    env=environment, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, 'wrapper must survive an absent ledger EnvironmentFile/default')
            argv = json.loads((home / 'argv.json').read_bytes())
            self.assertIn('--scheduled', argv)
            self.assertEqual(argv[argv.index('--root') + 1], str(home / 'data'))
            self.assertEqual(argv[argv.index('--ledger-root') + 1], str(home / 'data/prediction-ledger'))
            self.assertEqual(argv[argv.index('--judgment-bundle-id') + 1], '2026-10-09-c-negval-period')
            self.assertEqual(argv[-1], '--synthetic-only')


class LifecycleBoundary(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=HERE.parent / '.tmp')
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.root = self.home / 'opt'
        self.data = self.home / 'data'
        self.site = self.home / 'site'
        self.point = self.home / 'point'
        for path in [self.root / 'bin', self.data / 'runs', self.site, self.point / 'program']:
            path.mkdir(parents=True)
        self.old = self.root / 'releases' / control.OLD
        self.new = self.root / 'releases' / control.NEW
        self.old.mkdir(parents=True)
        self.new.mkdir()
        (self.old / 'runtime.txt').write_bytes(b'old runtime\n')
        manifest = {'files': [{'path': 'runtime.txt', 'sha256': control.sha(b'old runtime\n')}]}
        raw = json.dumps(manifest).encode()
        (self.old / 'bundle-manifest.json').write_bytes(raw)
        (self.point / 'program/bundle-manifest.json').write_bytes(raw)
        new_raw = b'{"files": []}\n'
        (self.new / 'bundle-manifest.json').write_bytes(new_raw)
        (self.root / 'current').symlink_to(self.new)
        (self.site / 'current').symlink_to('releases/unchanged')
        (self.site / 'status.json').write_bytes(b'{}\n')
        self.originals = {
            str(self.root / 'bin/imap-admin'): b'def bundle_path(name):\n return False\n',
            str(self.root / 'approved-bundles.json'): (json.dumps({'schema': 'imap.approved-program/v1', 'bundleSha256': [control.OLD]}, indent=2) + '\n').encode(),
            str(self.root / 'bin/run-production.sh'): b'original wrapper\n',
        }
        rows = []
        for index, (name, content) in enumerate(self.originals.items()):
            backup = 'backup-' + str(index)
            (self.point / backup).write_bytes(content)
            Path(name).write_bytes(content)
            rows.append({'path': name, 'backup': backup, 'sha256': control.sha(content),
                         'mode': 0o755, 'uid': os.getuid(), 'gid': os.getgid()})
        approved = json.loads(self.originals[str(self.root / 'approved-bundles.json')])
        approved['bundleSha256'].append(control.NEW)
        (self.root / 'approved-bundles.json').write_text(json.dumps(approved, indent=2) + '\n')
        (self.root / 'bin/run-production.sh').write_bytes(b'new wrapper\n')
        self.config = self.home / 'etc/jcv-imap-ledger.conf'
        self.config.parent.mkdir()
        self.config.write_bytes(b'config\n')
        self.files = {str(self.config): ('ledger.conf', 0o600)}
        self.assets = {'wrapper': 'new wrapper\n', 'ledger.conf': 'config\n'}
        (self.point / 'receipt.json').write_text(json.dumps({'previousBundleSha256': control.OLD,
            'programCurrent': str(self.old), 'files': rows}))
        self.addCleanup(patch.stopall)
        for name, value in [('ROOT', self.root), ('DATA', self.data), ('SITE', self.site),
                            ('DEPLOYMENT_DATE', datetime(2026, 11, 16).date()),
                            ('FILES', self.files), ('ASSETS', self.assets), ('MANIFEST', control.sha(new_raw))]:
            patch.object(control, name, value, create=True).start()
        patch.object(control, 'show', lambda unit, field: 'not-found' if field == 'LoadState' else '0').start()
        patch.object(control, 'run', lambda *args: '').start()
        patch.object(control.os, 'chown', lambda *args: None).start()
        self.root_owned = {self.config, self.point / 'daily-attempt.json', self.point / 'activation-intent.json'}
        original_stat = Path.stat
        original_lstat = Path.lstat
        def owned(meta, path):
            fields = list(meta)
            if path in self.root_owned:
                fields[4] = 0
            elif path.is_relative_to(self.data):
                fields[4] = fields[5] = 998
            return os.stat_result(fields)
        def owned_stat(path, *args, **kwargs):
            return owned(original_stat(path, *args, **kwargs), path)
        patch.object(Path, 'stat', owned_stat).start()
        patch.object(Path, 'lstat', lambda path, *args, **kwargs: owned(original_lstat(path, *args, **kwargs), path)).start()
        getpwuid, getgrgid = control.pwd.getpwuid, grp.getgrgid
        patch.object(control.pwd, 'getpwuid', lambda uid: SimpleNamespace(pw_name='jcv-imap') if uid == 998 else getpwuid(uid)).start()
        patch.object(grp, 'getgrgid', lambda gid: SimpleNamespace(gr_name='jcv-imap') if gid == 998 else getgrgid(gid)).start()

    def test_corrupt_restore_runtime_is_rejected_before_any_control_change(self):
        (self.old / 'runtime.txt').write_bytes(b'corrupt\n')
        before = {p: Path(p).read_bytes() for p in [*self.originals, str(self.config)]}
        with self.assertRaisesRegex(RuntimeError, 'old_program_drift'):
            control.rollback(self.point)
        self.assertEqual({p: Path(p).read_bytes() for p in before}, before)
        self.assertEqual((self.root / 'current').resolve(), self.new)

    def test_withdrawal_restores_wrapper_before_removing_config(self):
        unlink = Path.unlink
        wrapper = self.root / 'bin/run-production.sh'
        def checked(path, *args, **kwargs):
            if path == self.config:
                self.assertEqual(wrapper.read_bytes(), self.originals[str(wrapper)])
            return unlink(path, *args, **kwargs)
        with patch.object(Path, 'unlink', checked):
            result = control.rollback(self.point)
        self.assertEqual(result['status'], 'WITHDRAWN_EVENTS_RETAINED')
        self.assertEqual((self.root / 'current').resolve(), self.old)

    def test_rollback_cli_does_not_require_deployment_date(self):
        output = io.StringIO()
        with patch.object(control, 'DEPLOYMENT_DATE', None), \
             patch('sys.argv', ['ops11.py', 'rollback', '--restore-point', str(self.point)]), \
             patch.object(control, 'guard', return_value=(self.point, [])), \
             patch.object(control, 'window_now', side_effect=AssertionError('rollback must not check deployment window')), \
             contextlib.redirect_stdout(output):
            self.assertEqual(control.cli(), 0)
        self.assertEqual(json.loads(output.getvalue())['status'], 'WITHDRAWN_EVENTS_RETAINED')
        self.assertEqual((self.root / 'current').resolve(), self.old)

    def test_foreign_wrapper_is_preserved_with_all_other_controls(self):
        wrapper = self.root / 'bin/run-production.sh'
        wrapper.write_bytes(b'# concurrent wrapper change\n')
        before = {name: Path(name).read_bytes() for name in [*self.originals, str(self.config)]}
        with self.assertRaisesRegex(RuntimeError, 'foreign_wrapper_do_not_overwrite'):
            control.rollback(self.point)
        self.assertEqual({name: Path(name).read_bytes() for name in before}, before)
        self.assertEqual((self.root / 'current').resolve(), self.new)

    def prepare_activation(self):
        (self.root / 'current').unlink()
        (self.root / 'current').symlink_to(self.old)
        (self.root / 'bin/run-production.sh').write_bytes(self.originals[str(self.root / 'bin/run-production.sh')])
        self.config.unlink()
        (self.point / 'staged.json').write_text(json.dumps({'candidate': control.NEW, 'deploymentDate': '2026-11-16',
            'helperSha256': control.sha((self.root / 'bin/imap-admin').read_bytes()),
            'approvedSha256': control.sha((self.root / 'approved-bundles.json').read_bytes())}))
        receipt_path = self.point / 'receipt.json'
        receipt = json.loads(receipt_path.read_bytes())
        receipt['files'].append({**receipt['files'][-1], 'path': '/opt/jcv-imap/bin/run-production.sh'})
        receipt_path.write_text(json.dumps(receipt))

    def test_activation_existing_later_data_path_is_rejected_before_mutation(self):
        self.prepare_activation()
        failures = self.data / 'runs/ledger-failures'
        failures.mkdir()
        # Deliberately invalid mode, independent of the runner's inherited umask.
        failures.chmod(0o755)
        class FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 11, 16, 2, 20, tzinfo=tz)
        with patch.object(control, 'datetime', FixedDatetime), patch.object(control.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=998, pw_gid=998)):
            with self.assertRaisesRegex(RuntimeError, 'existing_data_directory_mismatch'):
                control.activate(self.point)
        self.assertFalse((self.data / 'prediction-ledger').exists())
        self.assertFalse((self.point / 'activation-intent.json').exists())

    def _assert_activation_success(self):
        self.prepare_activation()
        self.files.clear()
        self.assets.clear()
        for name, (asset, mode) in DEPLOY_FILES.items():
            path = self.root / name.removeprefix('/opt/jcv-imap/') if name.startswith('/opt/jcv-imap/') else self.home / name.lstrip('/')
            self.files[str(path)] = (asset, mode)
            self.root_owned.add(path)
            source = HERE / ('export-events.py' if asset == 'export-events.py' else 'assets/' + asset)
            self.assets[asset] = source.read_text()
        self.assets['wrapper'] = (HERE / 'assets/wrapper').read_text()
        native = MergedUnitBoundary.readback(self)
        trace = []
        original_atomic, original_switch, original_assert = control.atomic, control.switch, control.assert_units
        def atomic(path, *args):
            trace.append(('write', str(path)))
            return original_atomic(path, *args)
        def switch(target):
            trace.append(('switch', target))
            return original_switch(target)
        def assertion(values, timers_enabled=False):
            trace.append(('assert', timers_enabled))
            return original_assert(values, timers_enabled)
        with patch.object(control, 'datetime', FixedDatetime), patch.object(control.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=998, pw_gid=998)), patch.object(control, 'readback', return_value=native), patch.object(control, 'run', side_effect=lambda *args: trace.append(args) or ''), patch.object(control, 'atomic', atomic), patch.object(control, 'switch', switch), patch.object(control, 'assert_units', assertion):
            result = control.activate(self.point)
        self.assertEqual(result['status'], 'INSTALLED_ACCEPTANCE_PENDING')
        self.assertEqual((self.root / 'current').resolve(), self.new)
        publisher = next(name for name, (asset, _) in self.files.items() if asset == 'publisher.conf')
        verify = next(i for i, item in enumerate(trace) if item[:2] == ('systemd-analyze', 'verify'))
        order = [trace.index(('write', publisher)), verify, trace.index(('systemctl', 'daemon-reload')),
                 trace.index(('assert', False)), trace.index(('switch', str(self.new))),
                 trace.index(('write', str(self.root / 'bin/run-production.sh'))),
                 trace.index(('systemctl', 'enable', '--now', 'jcv-imap-ledger.timer', 'jcv-imap-ledger-export.timer')),
                 trace.index(('assert', True))]
        self.assertEqual(order, sorted(order))
        roots = {str(self.data / name) for name in ['prediction-ledger', 'runs/ledger-failures', 'ledger-exports']}
        self.assertEqual([row['mode'] for row in result['dataPermissions'] if row['path'] in roots], ['0700'] * 3)
        self.assertFalse(any(item[:2] == ('systemctl', 'start') for item in trace))
        self.assertRegex(result['acceptanceFile'], r'^daily-attempt-2026-11-16-[a-f0-9]{32}\.json$')
        return result

    def test_activation_success_keeps_verified_install_order(self):
        self._assert_activation_success()

    def test_activation_reuses_owned_data_without_changing_events_or_old_attempt(self):
        for name in ['prediction-ledger', 'runs/ledger-failures', 'ledger-exports']:
            (self.data / name).mkdir(mode=0o700)
        event = self.data / 'prediction-ledger/preserved.json'
        event.write_bytes(b'{"synthetic":"preserved"}\n')
        event.chmod(0o600)
        old = self.point / 'daily-attempt.json'
        old.write_bytes(b'{"phase":"ledger","synthetic":true}\n')
        old.chmod(0o600)
        result = self._assert_activation_success()
        self.assertEqual(event.read_bytes(), b'{"synthetic":"preserved"}\n')
        self.assertEqual(old.read_bytes(), b'{"phase":"ledger","synthetic":true}\n')
        self.assertNotEqual(result['acceptanceFile'], old.name)


    @staticmethod
    def _idle_own_show(unit, field):
        return {'LoadState': 'loaded', 'MainPID': '0', 'ControlPID': '0', 'ActiveState': 'inactive',
                'SubState': 'dead', 'Job': '0'}.get(field, '0')

    def _owned_units(self):
        for kind in ['timer', 'service']:
            for prefix in ['jcv-imap-ledger', 'jcv-imap-ledger-export']:
                unit = prefix + '.' + kind
                path = self.config.parent / unit
                path.write_text('synthetic owned unit\n')
                self.root_owned.add(path)
                self.files[str(path)] = (unit, 0o644)
                self.assets[unit] = 'synthetic owned unit\n'

    def test_rollback_waits_for_running_catchup_without_stopping_or_removing_writer(self):
        self._owned_units()
        marker = self.data / 'prediction-ledger/.writer'
        marker.mkdir(parents=True)
        calls = []
        def show(unit, field):
            if unit.endswith('.service') and field == 'MainPID': return '123'
            return self._idle_own_show(unit, field)
        with patch.object(control, 'show', show), patch.object(control, 'run', lambda *args: calls.append(args) or ''):
            with self.assertRaisesRegex(control.WindowWait, 'wait_for_ledger_or_export_to_finish'):
                control.rollback(self.point)
        self.assertEqual(calls, [])
        self.assertTrue(marker.is_dir())
        self.assertEqual((self.root / 'current').resolve(), self.new)

    def test_queued_catchup_after_timer_disable_is_waited_for_without_service_stop(self):
        self._owned_units()
        calls = []
        def command(*args): calls.append(args); control.mark_mutation(); return ''
        def show(unit, field):
            if calls and unit.endswith('.service') and field == 'ActiveState': return 'activating'
            return self._idle_own_show(unit, field)
        with patch.object(control, 'show', show), patch.object(control, 'run', command):
            with self.assertRaisesRegex(control.WindowWait, 'wait_for_ledger_or_export_to_finish'):
                control.rollback(self.point)
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(row[:3] == ('systemctl', 'disable', '--now') for row in calls))
        self.assertFalse(any(row[:2] == ('systemctl', 'stop') for row in calls))
        self.assertEqual((self.root / 'current').resolve(), self.new)

    def test_zero_pid_with_a_queued_service_job_is_still_waited_for(self):
        self._owned_units()
        def show(unit, field):
            if unit.endswith('.service') and field == 'Job': return '123 start'
            return self._idle_own_show(unit, field)
        with patch.object(control, 'show', show):
            with self.assertRaisesRegex(control.WindowWait, 'wait_for_ledger_or_export_to_finish'):
                control.stop_owned_units(self.point)

    def test_owned_timers_disable_without_service_stop_before_foreign_drift(self):
        calls = []
        for kind in ['timer', 'service']:
            for prefix in ['jcv-imap-ledger', 'jcv-imap-ledger-export']:
                unit = prefix + '.' + kind
                path = self.config.parent / unit
                path.write_text('synthetic owned unit\n')
                self.root_owned.add(path)
                self.files[str(path)] = (unit, 0o644)
                self.assets[unit] = 'synthetic owned unit\n'
        helper = self.root / 'bin/imap-admin'
        helper.write_bytes(b'# concurrent owner change\n')
        with patch.object(control, 'show', self._idle_own_show), patch.object(control, 'run', lambda *args: calls.append(args) or ''):
            with self.assertRaisesRegex(RuntimeError, 'foreign_helper_do_not_overwrite'):
                control.rollback(self.point)
        for prefix in ['jcv-imap-ledger', 'jcv-imap-ledger-export']:
            self.assertIn(('systemctl', 'disable', '--now', prefix + '.timer'), calls)
            self.assertNotIn(('systemctl', 'stop', prefix + '.service'), calls)
            self.assertNotIn(('systemctl', 'reset-failed', prefix + '.service'), calls)
        self.assertEqual(helper.read_bytes(), b'# concurrent owner change\n')
        self.assertEqual((self.root / 'current').resolve(), self.new)

    def test_rollback_survives_unit_unload_and_can_be_repeated(self):
        for kind in ['timer', 'service']:
            for prefix in ['jcv-imap-ledger', 'jcv-imap-ledger-export']:
                unit = prefix + '.' + kind
                path = self.home / 'etc' / unit
                path.write_bytes(b'synthetic owned unit\n')
                self.root_owned.add(path)
                self.files[str(path)] = (unit, 0o644)
                self.assets[unit] = 'synthetic owned unit\n'
        (self.point / 'activation-intent.json').write_text('{}\n')
        calls = []
        def command(*args):
            calls.append(args)
            if args[:2] == ('systemctl', 'reset-failed'):
                raise subprocess.CalledProcessError(1, args, stderr='Unit not loaded')
            return ''
        def show(unit, field):
            if field == 'LoadState':
                path = self.home / 'etc' / unit
                return 'loaded' if path.exists() else 'not-found'
            return self._idle_own_show(unit, field)
        with patch.object(control, 'run', command), patch.object(control, 'show', show):
            first = control.rollback(self.point)
            second = control.rollback(self.point)
        self.assertEqual(first['status'], 'WITHDRAWN_EVENTS_RETAINED')
        self.assertEqual(second['status'], 'WITHDRAWN_EVENTS_RETAINED')
        self.assertEqual((self.root / 'current').resolve(), self.old)
        for prefix in ['jcv-imap-ledger', 'jcv-imap-ledger-export']:
            self.assertIn(('systemctl', 'disable', '--now', prefix + '.timer'), calls)
            self.assertNotIn(('systemctl', 'stop', prefix + '.service'), calls)
        self.assertFalse(any(args[:2] == ('systemctl', 'reset-failed') for args in calls))

    def prepare_daily(self):
        intent = self.point / 'activation-intent.json'
        intent.write_text(json.dumps({'deploymentDate': '2026-11-16', 'acceptanceFile': 'daily-attempt.json'}))
        intent.chmod(0o600)
        patch.object(control, 'datetime', FixedDatetime).start()
        (self.data / 'state').mkdir()
        for name in ['finmind-calls.json', 'finmind-quota.json']:
            (self.data / 'state' / name).write_bytes(b'{}\n')
        (self.data / 'prediction-ledger').mkdir(mode=0o700)
        daily = self.data / 'prediction-ledger/daily'
        daily.mkdir()
        daily.chmod(0o750)
        (self.data / 'runs/ledger-failures').mkdir(mode=0o700)
        (self.data / 'ledger-exports').mkdir(mode=0o700)
        default = {'ActiveState': 'inactive', 'SubState': 'dead', 'MainPID': '0', 'ControlPID': '0',
                   'Job': '0', 'Result': 'success', 'ExecMainStatus': '0', 'ExecMainStartTimestampMonotonic': '10', 'InvocationID': '1' * 32}
        self.native = {unit: dict(default) for unit in ['jcv-imap-ledger.service', 'jcv-imap-ledger-export.service']}
        self.calls = []
        patch.object(control, 'show', lambda unit, field: self.native[unit][field]).start()
        patch.object(control, 'readback', lambda: {}).start()
        patch.object(control, 'assert_units', lambda *args, **kwargs: None).start()
        patch.object(control, 'run', lambda *args: self.calls.append(args) or 'synthetic-only').start()

    def export_phase(self, requested=True):
        now = FixedDatetime.now(control.ZoneInfo('Asia/Taipei'))
        state = {'schema': 'imap.ops11-acceptance/v2', 'phase': 'export', 'requested': requested,
                 'startedAt': now.isoformat(), 'requestedAt': now.isoformat(), 'before': control.counter_state(),
                 'priorStart': '9000', 'priorInvocation': '1' * 32, 'reportPath': 'synthetic-report', 'report': {}}
        path = self.point / 'daily-attempt.json'
        path.write_text(json.dumps(state))
        path.chmod(0o600)
        return state

    def batch(self, at):
        directory = self.data / 'ledger-exports/batch-synthetic'
        directory.mkdir(mode=0o700)
        (directory / 'events').mkdir(mode=0o700)
        raw = json.dumps({'schema': 'imap.ledger-export/v1', 'date': at[:10], 'files': []}).encode()
        (directory / 'manifest.json').write_bytes(raw)
        receipt = {'at': at, 'manifestSha256': control.sha(raw), 'eventCount': 0, 'bytes': 0,
                   'invocationID': self.native['jcv-imap-ledger-export.service']['InvocationID'],
                   'sourceStable': True, 'backupSuccessful': False, 'externalCalls': 0,
                   'status': 'EXPORTED_PENDING_P4_GITHUB_READBACK'}
        (directory / 'receipt.json').write_text(json.dumps(receipt))
        for path in [directory / 'manifest.json', directory / 'receipt.json']:
            path.chmod(0o600)
        return directory

    def test_slow_native_jobs_are_polled_without_restarting_or_false_failure(self):
        self.prepare_daily()
        ledger = 'jcv-imap-ledger.service'
        exporter = 'jcv-imap-ledger-export.service'
        self.assertEqual(control.daily(self.point)['status'], 'NATIVE_SERVICE_PENDING')
        self.native[ledger].update(ActiveState='activating', SubState='start', MainPID='42', ExecMainStartTimestampMonotonic='11', InvocationID='2' * 32)
        self.assertEqual(control.daily(self.point)['status'], 'NATIVE_SERVICE_PENDING')
        self.native[ledger].update(ActiveState='inactive', SubState='dead', MainPID='0')
        started = datetime.fromisoformat(json.loads((self.point / 'daily-attempt.json').read_bytes())['startedAt'])
        report = {'asOfDate': (started.date() - timedelta(days=1)).isoformat(), 'generatedAt': started.isoformat(),
                  'reportStatus': 'interrupted', 'externalCalls': {'finmind': 0}}
        raw = json.dumps(report).encode()
        path = self.data / 'prediction-ledger/daily' / (control.sha(raw) + '.json')
        path.write_bytes(raw)
        path.chmod(0o600)
        self.assertEqual(control.daily(self.point)['phase'], 'export')
        self.assertEqual(control.daily(self.point)['status'], 'NATIVE_SERVICE_PENDING')
        self.native[exporter].update(ActiveState='activating', SubState='auto-restart', ExecMainStatus='75')
        self.assertEqual(control.daily(self.point)['status'], 'NATIVE_SERVICE_PENDING')
        self.native[exporter].update(ActiveState='inactive', SubState='dead', ExecMainStatus='0', ExecMainStartTimestampMonotonic='12', InvocationID='3' * 32)
        requested = json.loads((self.point / 'daily-attempt.json').read_bytes())['requestedAt']
        batch = self.batch(requested)
        result = control.daily(self.point)
        self.assertEqual(result['status'], 'DAILY_AND_EXPORT_EXECUTED')
        self.assertEqual(result['counterHashesBefore'], result['counterHashesAfter'])
        self.assertTrue(control.daily(self.point)['reusedAcceptanceReceipt'])
        self.assertEqual(result['exportBatch']['directory'], str(batch))
        self.assertEqual(result['exportBatch']['eventCount'], 0)
        self.assertTrue(any(row['mode'] == '0750' for row in result['dataPermissions']))
        self.assertEqual([args for args in self.calls if args[0] == 'systemctl'],
                         [('systemctl', 'start', '--no-block', ledger), ('systemctl', 'reset-failed', exporter), ('systemctl', 'start', '--no-block', exporter)])

    def test_reboot_cannot_turn_unobserved_export_into_success(self):
        self.prepare_daily()
        self.export_phase()
        self.native['jcv-imap-ledger-export.service'].update(ExecMainStartTimestampMonotonic='0', InvocationID='')
        self.assertEqual(control.daily(self.point)['status'], 'NATIVE_SERVICE_PENDING')

    def test_new_export_execution_without_new_batch_is_rejected(self):
        self.prepare_daily()
        self.export_phase()
        self.native['jcv-imap-ledger-export.service'].update(ExecMainStartTimestampMonotonic='12', InvocationID='2' * 32)
        with self.assertRaisesRegex(RuntimeError, 'new_export_batch_missing'):
            control.daily(self.point)

    def test_old_or_other_invocation_batch_cannot_prove_export(self):
        self.prepare_daily()
        state = self.export_phase()
        self.batch(state['requestedAt'])  # Still belongs to the old invocation.
        self.native['jcv-imap-ledger-export.service'].update(ExecMainStartTimestampMonotonic='12', InvocationID='2' * 32)
        with self.assertRaisesRegex(RuntimeError, 'new_export_batch_missing'):
            control.daily(self.point)

    def test_new_batch_event_bytes_and_hashes_are_read_back(self):
        self.prepare_daily()
        state = self.export_phase()
        self.native['jcv-imap-ledger-export.service'].update(ExecMainStartTimestampMonotonic='12', InvocationID='2' * 32)
        directory = self.batch(state['requestedAt'])
        raw = b'{"schema":"synthetic-failure","code":"ledger_failed"}\n'
        event = directory / 'events/failure' / (control.sha(raw) + '.json')
        event.parent.mkdir(mode=0o700)
        event.write_bytes(raw)
        event.chmod(0o600)
        manifest = {'schema': 'imap.ledger-export/v1', 'date': state['requestedAt'][:10],
                    'files': [{'path': 'failure/' + event.name, 'sha256': control.sha(raw), 'bytes': len(raw)}]}
        manifest_raw = json.dumps(manifest).encode()
        (directory / 'manifest.json').write_bytes(manifest_raw)
        receipt = json.loads((directory / 'receipt.json').read_bytes())
        receipt.update(manifestSha256=control.sha(manifest_raw), eventCount=1, bytes=len(raw))
        (directory / 'receipt.json').write_text(json.dumps(receipt))
        result = control.daily(self.point)
        self.assertEqual(result['exportBatch']['eventCount'], 1)
        self.assertEqual(result['exportBatch']['manifestSha256'], control.sha(manifest_raw))
        self.export_phase()
        event.write_bytes(b'changed\n')
        with self.assertRaisesRegex(RuntimeError, 'export_event_readback_mismatch'):
            control.daily(self.point)

    def test_permission_readback_accepts_publisher_0750_and_rejects_group_readable_event(self):
        self.prepare_daily()
        path = self.data / 'prediction-ledger/daily' / ('a' * 64 + '.json')
        path.write_bytes(b'{}\n')
        path.chmod(0o600)
        rows = control.data_permissions(include_children=True)
        self.assertTrue(any(row['mode'] == '0750' for row in rows))
        path.chmod(0o640)
        with self.assertRaisesRegex(RuntimeError, 'data_permission_mismatch'):
            control.data_permissions(include_children=True)

    def test_artifact_reader_never_follows_runtime_owned_directory_symlink(self):
        self.prepare_daily()
        outside = self.home / 'outside'
        outside.mkdir()
        (outside / 'receipt.json').write_bytes(b'{}\n')
        link = self.data / 'ledger-exports/batch-link'
        link.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            control.data_bytes(link / 'receipt.json')

    def test_artifact_reader_rejects_unapproved_root_before_open(self):
        outside = self.home / 'unapproved-root'
        outside.mkdir()
        path = outside / 'synthetic.json'
        path.write_bytes(b'{}\n')
        with patch.object(control.os, 'open') as opened:
            with self.assertRaisesRegex(RuntimeError, '^data_root_invalid$'):
                control.data_bytes(path, root=outside)
        opened.assert_not_called()

    def test_counter_reader_rejects_symlink_and_fifo(self):
        self.prepare_daily()
        path = self.data / 'state/finmind-calls.json'
        outside = self.home / 'synthetic-outside-counter'
        outside.write_bytes(b'{}\n')
        for kind in ['symlink', 'fifo']:
            with self.subTest(kind=kind):
                path.unlink()
                path.symlink_to(outside) if kind == 'symlink' else os.mkfifo(path)
                with self.assertRaises((OSError, RuntimeError)):
                    control.counter_state()

    def test_site_reader_rejects_symlink_and_fifo(self):
        self.assertEqual(control.site_state()['statusSha256'], control.sha(b'{}\n'))
        path = self.site / 'status.json'
        outside = self.home / 'synthetic-outside-site'
        outside.write_bytes(b'{}\n')
        for kind in ['symlink', 'fifo']:
            with self.subTest(kind=kind):
                path.unlink()
                path.symlink_to(outside) if kind == 'symlink' else os.mkfifo(path)
                with self.assertRaises((OSError, RuntimeError)):
                    control.site_state()

    def test_stage_counters_reject_symlink_and_fifo_without_precheck(self):
        self.prepare_daily()
        with patch.object(stage, 'DATA', self.data, create=True):
            self.assertEqual(stage.counter_state(), control.counter_state())
            path = self.data / 'state/finmind-calls.json'
            outside = self.home / 'synthetic-outside-stage-counter'
            outside.write_bytes(b'{}\n')
            for kind in ['symlink', 'fifo']:
                with self.subTest(kind=kind):
                    path.unlink()
                    path.symlink_to(outside) if kind == 'symlink' else os.mkfifo(path)
                    with self.assertRaises((OSError, RuntimeError)):
                        stage.counter_state()

    def test_daily_report_reader_rejects_symlink_and_fifo(self):
        self.prepare_daily()
        control.daily(self.point)
        self.native['jcv-imap-ledger.service'].update(InvocationID='2' * 32)
        outside = self.home / 'synthetic-outside-report'
        raw = json.dumps({'asOfDate': '2026-11-15',
                          'generatedAt': FixedDatetime.now(control.ZoneInfo('Asia/Taipei')).isoformat()}).encode()
        outside.write_bytes(raw)
        path = self.data / 'prediction-ledger/daily' / (control.sha(raw) + '.json')
        for kind in ['symlink', 'fifo']:
            with self.subTest(kind=kind):
                if path.exists() or path.is_symlink():
                    path.unlink()
                path.symlink_to(outside) if kind == 'symlink' else os.mkfifo(path)
                with self.assertRaises((OSError, RuntimeError)):
                    control.daily(self.point)

    def test_new_activation_attempt_does_not_reuse_old_complete_acceptance(self):
        self.prepare_daily()
        old = self.point / 'daily-attempt.json'
        raw = b'{"schema":"imap.ops11-acceptance/v2","phase":"complete","result":{"status":"old"}}\n'
        old.write_bytes(raw)
        old.chmod(0o600)
        new = self.point / 'daily-attempt-new-window.json'
        self.root_owned.add(new)
        intent = self.point / 'activation-intent.json'
        intent.write_text(json.dumps({'deploymentDate': '2026-11-16', 'acceptanceFile': new.name}))
        result = control.daily(self.point)
        self.assertEqual(result['status'], 'NATIVE_SERVICE_PENDING')
        self.assertTrue(new.exists())
        self.assertEqual(old.read_bytes(), raw)
        self.assertEqual(len(self.calls), 1)

    def test_export_resets_start_limit_before_dispatch(self):
        self.prepare_daily()
        self.export_phase(requested=False)
        self.native['jcv-imap-ledger-export.service'].update(ActiveState='failed', Result='start-limit-hit', ExecMainStatus='75')
        self.assertEqual(control.daily(self.point)['status'], 'NATIVE_SERVICE_PENDING')
        self.assertEqual(self.calls, [('systemctl', 'reset-failed', 'jcv-imap-ledger-export.service'),
                                     ('systemctl', 'start', '--no-block', 'jcv-imap-ledger-export.service')])

    def test_daily_rejects_deadline_and_watchdog_windows_before_dispatch(self):
        self.prepare_daily()
        for hour, minute, reason in [(15, 0, 'window_expired'), (2, 4, 'watchdog_window'), (2, 35, 'watchdog_window')]:
            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return cls(2026, 11, 16, hour, minute, tzinfo=tz)
            with self.subTest(hour=hour, minute=minute), patch.object(control, 'datetime', Clock):
                with self.assertRaisesRegex(RuntimeError, reason):
                    control.daily(self.point)
        self.assertEqual(self.calls, [])

    def test_previous_success_cannot_be_mistaken_for_new_execution(self):
        self.prepare_daily()
        control.daily(self.point)
        self.assertEqual(control.daily(self.point)['status'], 'NATIVE_SERVICE_PENDING')
        self.assertEqual(len(self.calls), 1)

    def test_existing_timer_writer_is_observed_but_stale_marker_is_not_taken_over(self):
        self.prepare_daily()
        marker = self.data / 'prediction-ledger/.writer'
        marker.mkdir()
        self.native['jcv-imap-ledger.service'].update(ActiveState='activating', MainPID='42')
        self.assertEqual(control.daily(self.point)['status'], 'NATIVE_SERVICE_PENDING')
        self.assertEqual(self.calls, [])
        self.native['jcv-imap-ledger.service'].update(ActiveState='inactive', MainPID='0')
        with self.assertRaisesRegex(RuntimeError, 'stale_ledger_writer_no_takeover'):
            control.daily(self.point)
        self.assertTrue(marker.is_dir())

    def test_timer_writer_finishing_during_readback_is_not_a_stale_lock(self):
        self.prepare_daily()
        marker = self.data / 'prediction-ledger/.writer'
        marker.mkdir()
        original = control.service_state
        def finished(unit):
            if marker.exists():
                marker.rmdir()
            return original(unit)
        with patch.object(control, 'service_state', finished):
            result = control.daily(self.point)
        self.assertEqual(result['status'], 'NATIVE_SERVICE_PENDING')
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(marker.exists())

    def test_native_failure_is_reported_without_starting_export(self):
        self.prepare_daily()
        control.daily(self.point)
        self.native['jcv-imap-ledger.service'].update(ActiveState='failed', Result='exit-code', ExecMainStatus='1', ExecMainStartTimestampMonotonic='11', InvocationID='2' * 32)
        with self.assertRaisesRegex(RuntimeError, 'native_service_failed'):
            control.daily(self.point)
        self.assertEqual(len(self.calls), 1)


class MergedUnitBoundary(unittest.TestCase):
    def readback(self):
        units = {}
        for name in ['jcv-imap-ledger.service', 'jcv-imap-ledger-export.service']:
            daily = name == 'jcv-imap-ledger.service'
            units[name] = {'LoadState': 'loaded', 'User': 'jcv-imap', 'Group': 'jcv-imap',
                'PrivateNetwork': 'yes', 'ProtectSystem': 'strict', 'ProtectHome': 'yes',
                'NoNewPrivileges': 'yes', 'UMask': '0077', 'WorkingDirectory': str(control.ROOT / 'current'),
                'PATH': '/opt/jcv-imap/runtime/bin:/usr/bin:/bin' if daily else '/usr/bin:/bin',
                'ReadWritePaths': (str(control.DATA / 'prediction-ledger') + ' ' + str(control.DATA / 'runs/ledger-failures')) if daily else str(control.DATA / 'ledger-exports'),
                'InaccessiblePaths': '-/etc/jcv-imap.env -/etc/nginx', 'CPUUsageNSec': '', 'MemoryPeak': ''}
        units['jcv-imap-ledger.service'].update(TimeoutStartUSec='30min',
            ExecStart='exec node "lecture/新手投資講座/industry-map/ledger/daily.mjs" --root /synthetic')
        units['jcv-imap-ledger-export.service'].update(StartLimitIntervalUSec='10min', StartLimitBurst='5',
                                                      Restart='on-failure', RestartUSec='1min', MemoryMax='1073741824')
        units['jcv-imap.service'] = {'environmentDefaults': {'IMAP_LEDGER_ROOT': str(control.DATA / 'prediction-ledger')},
                                    'EnvironmentFiles': '/etc/jcv-imap-ledger.conf (ignore_errors=yes)'}
        for name in ['jcv-imap-ledger.timer', 'jcv-imap-ledger-export.timer']:
            units[name] = {'ActiveState': 'active', 'UnitFileState': 'enabled',
                           'NextElapseUSecRealtime': 'Mon 2026-11-16 00:05:00 CST'}
        return units

    def test_unknown_optional_metrics_do_not_hide_required_security_mismatch(self):
        control.assert_units(self.readback(), timers_enabled=True)
        for field, bad in [('UMask', ''), ('PATH', ''), ('PrivateNetwork', 'no'),
                           ('ReadWritePaths', '/'), ('InaccessiblePaths', '')]:
            with self.subTest(field=field):
                values = self.readback()
                values['jcv-imap-ledger.service'][field] = bad
                with self.assertRaisesRegex(RuntimeError, 'merged_unit_mismatch'):
                    control.assert_units(values, timers_enabled=True)

    def test_infinite_ledger_timeout_and_absolute_entry_are_rejected(self):
        values = self.readback()
        values['jcv-imap-ledger.service']['TimeoutStartUSec'] = 'infinity'
        with self.assertRaisesRegex(RuntimeError, 'ledger_timeout_not_bounded'):
            control.assert_units(values)
        values = self.readback()
        values['jcv-imap-ledger.service']['ExecStart'] = 'exec node "$IMAP_REPO_ROOT/lecture/新手投資講座/industry-map/ledger/daily.mjs"'
        with self.assertRaisesRegex(RuntimeError, 'ledger_cli_not_relative'):
            control.assert_units(values)

    def test_unlimited_restarts_and_disabled_timer_are_rejected(self):
        values = self.readback()
        values['jcv-imap-ledger-export.service']['StartLimitIntervalUSec'] = '0'
        with self.assertRaisesRegex(RuntimeError, 'export_retry_not_bounded'):
            control.assert_units(values, timers_enabled=True)
        values = self.readback()
        values['jcv-imap-ledger-export.timer']['UnitFileState'] = 'disabled'
        with self.assertRaisesRegex(RuntimeError, 'timer_not_enabled_or_scheduled'):
            control.assert_units(values, timers_enabled=True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
