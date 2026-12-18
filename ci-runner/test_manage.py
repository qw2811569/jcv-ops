#!/usr/bin/python3
"""隔離契約及失敗路徑；不使用 sudo、網路、GitHub 或現役服務。"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from unittest.mock import call, patch
import receipt

SPEC = importlib.util.spec_from_file_location('runner_manage', Path(__file__).with_name('manage.py'))
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)

requires_tar_filter = unittest.skipIf(
    sys.platform == 'darwin',
    "macOS 系統 Python 3.9.6 沒有 tarfile 的 data filter，runner 只在新版 Linux Python 解壓",
)


class StreamHashTests(unittest.TestCase):
    def test_sha256_stream_matches_file_contents(self):
        for data in (b'', b'abc', bytes(range(256)) * 4096 + b'tail'):
            with self.subTest(size=len(data)), tempfile.TemporaryFile() as stream:
                stream.write(data)
                stream.seek(0)
                actual = m.sha256_stream(stream)
                self.assertEqual(actual, hashlib.sha256(data).hexdigest())
                if hasattr(hashlib, 'file_digest'):
                    stream.seek(0)
                    self.assertEqual(actual, hashlib.file_digest(stream, 'sha256').hexdigest())


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.base = self.root / 'gh-runner'
        self.control = self.base / '_control'
        self.units = self.root / 'units'
        self.control.mkdir(parents=True)
        self.units.mkdir()
        (self.control / 'owner').write_text(m.MARKER + '\n')
        self.record = types.SimpleNamespace(pw_uid=999, pw_gid=999)
        for key, value in [('BASE', self.base), ('CONTROL', self.control), ('UNITS', self.units)]:
            p = patch.object(m, key, value)
            p.start()
            self.addCleanup(p.stop)
        # 既有案例只驗原契約；真實短目錄與生命週期另由 TmpdirTests 覆蓋。
        p = patch.object(m, 'managed_job_tmp', side_effect=lambda repo, create=False, **kwargs: m.job_tmp(repo) if create else None)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(m, 'stopped_service')
        p.start()
        self.addCleanup(p.stop)

    def test_labels_never_claim_production(self):
        for repo in m.REPOS:
            self.assertNotIn('jcv-dev', m.labels(repo))
            self.assertIn('jcv-code-dev-ci', m.labels(repo))
        self.assertEqual(m.labels('portfolio-dashboard'), ['self-hosted', 'linux', 'x64', 'jcv-code-dev-ci'])
        self.assertEqual(m.labels('jcv-podcast')[-2:], ['jcv-ci-1', 'jcv-podcast'])
        self.assertEqual(m.labels('jcv-courses')[-2:], ['jcv-ci-1', 'p4'])

    def test_budget_is_shared_and_home_hidden(self):
        self.assertIn('CPUQuota=400%', m.slice_text())
        self.assertIn('AllowedCPUs=8-11', m.slice_text())
        self.assertIn('MemoryMax=12G', m.slice_text())
        for repo in m.INSTANCES:
            text = m.service_text(repo)
            for expected in ['Slice=' + m.SLICE, 'Nice=10', 'User=ghrunner', 'ProtectHome=yes',
                             'NoNewPrivileges=yes', 'KillMode=control-group', 'ProtectSystem=strict']:
                self.assertIn(expected, text)
            self.assertIn('ReadWritePaths=' + str(self.base / repo), text)
            self.assertNotIn('/home/chenkuichen', text)
            self.assertIn('"TMPDIR=/tmp"', text)
            self.assertNotIn(str(m.job_tmp(repo)), text)
            self.assertIn('PrivateTmp=yes', text)

    def test_only_p1_services_limit_vitest_workers_from_one_constant(self):
        for instance in m.INSTANCES:
            text = m.service_text(instance)
            if m.repository(instance) == 'portfolio-dashboard':
                self.assertIn(f'Environment="VITEST_MAX_WORKERS={m.VITEST_MAX_WORKERS}"', text)
            else:
                self.assertNotIn('VITEST_MAX_WORKERS', text)
        for workers in (2, 3):
            with self.subTest(workers=workers), patch.object(m, 'VITEST_MAX_WORKERS', workers):
                for instance in ('portfolio-dashboard', 'portfolio-dashboard-2'):
                    self.assertIn(f'Environment="VITEST_MAX_WORKERS={workers}"', m.service_text(instance))
                    self.assertNotIn('VITEST_MAX_WORKERS', m.service_text(instance, previous=True))
                    self.assertNotIn('VITEST_MAX_WORKERS', m.service_text(instance, legacy=True))

    def test_dry_run_never_reads_token_or_runs_host_commands(self):
        with patch.object(m, 'host_gate', side_effect=AssertionError), patch.object(m, 'read_token', side_effect=AssertionError):
            with patch.object(m.sys, 'argv', ['manage.py', 'install', 'jcv-ops']), contextlib.redirect_stdout(io.StringIO()) as out:
                m.main()
        data = json.loads(out.getvalue())
        self.assertEqual(data['mode'], 'dry-run; no writes, no token read')
        self.assertEqual(data['tmpdir'], '/tmp')
        self.assertTrue(data['privateTmp'])
        self.assertFalse(data['symlinkTmpdirSupported'])
        self.assertTrue(all(i['tmpdir'] == '/tmp' for i in data['instances']))

    def test_host_guard_rejects_formal_before_metadata(self):
        with patch.object(m.os, 'geteuid', return_value=0), patch.object(m.platform, 'system', return_value='Linux'), \
                patch.object(m.platform, 'machine', return_value='x86_64'), \
                patch.object(m.socket, 'gethostname', return_value='jcv-dev'), \
                patch.object(m, 'metadata', side_effect=AssertionError):
            with self.assertRaisesRegex(RuntimeError, 'hostname'):
                m.host_gate()

    def test_metadata_project_mismatch_rejected(self):
        with patch.object(m.os, 'geteuid', return_value=0), patch.object(m.platform, 'system', return_value='Linux'), \
                patch.object(m.platform, 'machine', return_value='x86_64'), \
                patch.object(m.socket, 'gethostname', return_value='jcv-code-dev'), \
                patch.object(m, 'metadata', side_effect=['jcv-code-dev', 'wrong-project']):
            with self.assertRaisesRegex(RuntimeError, 'project'):
                m.host_gate()

    def test_existing_file_never_overwritten(self):
        target = self.units / m.SLICE
        target.write_text('unrelated')
        with self.assertRaisesRegex(RuntimeError, '拒絕覆寫'):
            m.safe_write(target, m.slice_text())
        self.assertEqual(target.read_text(), 'unrelated')

    def test_token_only_in_stdin_and_config_uses_protected_mounts(self):
        token = 'SYNTHETIC_TEST_TOKEN_ONLY'
        result = types.SimpleNamespace(returncode=0)
        trusted = self.root / 'trusted'
        trusted.mkdir()
        (trusted / 'config.sh').touch()
        (trusted / 'bin').mkdir()
        with patch.object(m, 'runtime', return_value=trusted), patch.object(m, 'run', return_value='/test.slice'), \
                patch.object(m, 'empty_cgroup') as clean, patch.object(m.subprocess, 'run', return_value=result) as call, \
                contextlib.redirect_stdout(io.StringIO()):
            m.as_config('jcv-ops', self.base / 'jcv-ops', ['--unattended'], token)
        argv = call.call_args.args[0]
        args = call.call_args.kwargs
        self.assertNotIn(token, ' '.join(argv))
        self.assertEqual(args['input'], token+'\n')
        self.assertNotIn('ACTIONS_RUNNER_INPUT_TOKEN', args['env'])
        self.assertNotIn('GH_TOKEN', args['env'])
        self.assertEqual(args['stdout'], subprocess.DEVNULL)
        self.assertEqual(args['stderr'], subprocess.DEVNULL)
        self.assertIn('--property=Slice='+m.SLICE, argv)
        self.assertIn('--property=ProtectHome=yes', argv)
        self.assertIn('--property=KillMode=control-group', argv)
        self.assertIn('--property=ReadWritePaths='+str(self.base/'jcv-ops'), argv)
        self.assertIn('--setenv=TMPDIR=/tmp', argv)
        self.assertNotIn(str(m.job_tmp('jcv-ops')), ' '.join(argv))
        mounts = next(arg for arg in argv if arg.startswith('--property=BindReadOnlyPaths='))
        self.assertIn(str(trusted / 'config.sh'), mounts)
        self.assertIn(str(trusted / 'bin'), mounts)
        clean.assert_called_once()

    def test_bad_cached_hash_stops_before_extraction(self):
        (self.control / m.ARCHIVE).write_bytes(b'not-an-official-archive')
        with self.assertRaisesRegex(RuntimeError, 'SHA256'):
            m.archive()

    @requires_tar_filter
    def test_tar_escape_rejected(self):
        archive = self.root / 'bad.tar'
        with tarfile.open(archive, 'w') as package:
            item = tarfile.TarInfo('../../escape')
            item.size = 1
            package.addfile(item, io.BytesIO(b'x'))
        with tarfile.open(archive) as package:
            with self.assertRaises(tarfile.FilterError):
                package.extractall(self.base, filter='data')

    def instance(self):
        repo = 'jcv-ops'
        root = self.base / repo
        root.mkdir()
        (root / '.runner').write_text('fixture; no credential')
        (self.control / (repo + '.json')).write_text(json.dumps({'marker': m.MARKER}))
        (self.units / m.unit(repo)).write_text(m.service_text(repo))
        backup = self.control / 'registered' / repo
        backup.mkdir(parents=True)
        (backup / 'complete').write_text(m.MARKER)
        (backup / '.runner').write_text('synthetic settings')
        (backup / '.credentials').write_text('synthetic settings; not a credential')
        return repo, root

    def test_failed_unregister_keeps_data(self):
        repo, root = self.instance()
        with patch.object(m, 'owned'), patch.object(m, 'account', return_value=self.record), patch.object(m, 'safe_write'), \
                patch.object(m, 'run'), patch.object(m, 'stopped'), patch.object(m, 'read_token', return_value='SAMPLE'), \
                patch.object(m.os, 'chown'), patch.object(m, 'as_config', side_effect=RuntimeError('rejected')):
            with self.assertRaisesRegex(RuntimeError, 'rejected'):
                m.remove(repo)
        self.assertTrue(root.exists())
        self.assertTrue((self.control / (repo + '.json')).exists())

    def test_missing_snapshot_never_executes_job_code_or_deletes_original(self):
        repo, root = self.instance()
        (self.control / 'registered' / repo / 'complete').unlink()
        (root / '.runner').unlink()
        with patch.object(m, 'owned'), patch.object(m, 'account'), patch.object(m, 'safe_write'), \
                patch.object(m, 'run'), patch.object(m, 'stopped'), \
                patch.object(m, 'read_token', side_effect=AssertionError), patch.object(m, 'as_config', side_effect=AssertionError):
            with self.assertRaisesRegex(RuntimeError, '未執行 unregister'):
                m.remove(repo)
        self.assertTrue(root.exists())
        self.assertTrue((self.control / (repo + '.json')).exists())

    def test_failed_config_copy_blocks_purge_before_deletion(self):
        repo, root = self.instance()
        removal = self.base / '_removal' / repo
        removal.mkdir(parents=True)
        (removal / 'failure-original').touch()
        with patch.object(m, 'owned'), patch.object(m, 'account'), patch.object(m, 'stopped'):
            with self.assertRaisesRegex(RuntimeError, '失敗卸載'):
                m.purge(repo, True)
        self.assertTrue(root.exists())
        self.assertTrue((self.units / m.unit(repo)).exists())

    def test_live_cgroup_blocks_cleanup(self):
        group = self.root / 'group'
        group.mkdir()
        (group / 'cgroup.procs').write_text('42\n')
        with self.assertRaisesRegex(RuntimeError, '還有程序'):
            m.empty_cgroup(group)

    def test_registration_snapshot_keeps_initial_identity(self):
        repo = 'jcv-ops'
        root = self.base / repo
        root.mkdir()
        initial = {'agentId': 7, 'agentName': m.name(repo)}
        (root / '.runner').write_text(json.dumps(initial))
        (root / '.credentials').write_text('SYNTHETIC NOT A CREDENTIAL')
        m.save_registration(repo)
        (root / '.runner').write_text(json.dumps({'agentId': 999, 'agentName': 'modified-by-job'}))
        self.assertEqual(json.loads((self.control / 'registered' / repo / '.runner').read_text()), initial)
        self.assertEqual(json.loads((self.control / (repo + '.json')).read_text())['runnerId'], 7)
        compile(m.CONFIG_ENTRY, '<trusted config entry>', 'exec')

    def test_bom_registration_snapshot_preserves_bytes_and_completes(self):
        repo = 'jcv-ops'
        root = self.base / repo
        root.mkdir()
        payload = b'\xef\xbb\xbf' + json.dumps({'agentId': 7, 'agentName': m.name(repo)}).encode()
        (root / '.runner').write_bytes(payload)
        (root / '.credentials').write_text('SYNTHETIC NOT A CREDENTIAL')
        m.save_registration(repo)
        backup = self.control / 'registered' / repo
        self.assertEqual((backup / '.runner').read_bytes(), payload)
        self.assertTrue((backup / 'complete').exists())
        self.assertEqual(m.read_json(self.control / (repo + '.json'))['runnerId'], 7)

    def test_bom_invalid_identity_does_not_complete_or_replace_state(self):
        invalid = [{'agentId': 7, 'agentName': 'another-runner'},
                   *[{'agentId': value, 'agentName': m.name('jcv-ops')}
                     for value in (None, 0, -1, '7', True)]]
        for i, registration in enumerate(invalid):
            with self.subTest(registration=registration):
                base = self.root / ('invalid-' + str(i))
                control = base / '_control'
                control.mkdir(parents=True)
                root = base / 'jcv-ops'
                root.mkdir()
                (root / '.runner').write_text(json.dumps(registration), encoding='utf-8-sig')
                (root / '.credentials').write_text('SYNTHETIC NOT A CREDENTIAL')
                state = control / 'jcv-ops.json'
                state.write_text(json.dumps({'marker': m.MARKER}))
                before = state.read_bytes()
                with patch.object(m, 'BASE', base), patch.object(m, 'CONTROL', control):
                    with self.assertRaisesRegex(RuntimeError, '身份不符'):
                        m.save_registration('jcv-ops')
                self.assertFalse((control / 'registered/jcv-ops/complete').exists())
                self.assertEqual(state.read_bytes(), before)

    def test_bom_malformed_or_nonobject_json_still_rejected(self):
        target = self.root / 'bad-runner'
        for payload in (b'\xef\xbb\xbf{invalid', b'\xef\xbb\xbf\xff', b'\xef\xbb\xbf[]'):
            with self.subTest(payload=payload):
                target.write_bytes(payload)
                with self.assertRaises((ValueError, RuntimeError)):
                    m.read_json(target)

    def test_bom_state_supports_remove_and_purge_without_skipping_confirmation(self):
        repo, root = self.instance()
        state = self.control / (repo + '.json')
        state.write_text(json.dumps({'marker': m.MARKER, 'runnerId': 7}), encoding='utf-8-sig')
        def unregister(repo, removal, argv, token):
            (removal / '.runner').unlink()
        with patch.object(m, 'owned'), patch.object(m, 'account', return_value=self.record), \
                patch.object(m, 'safe_write'), patch.object(m, 'run'), patch.object(m, 'stopped'), \
                patch.object(m.os, 'chown'), patch.object(m, 'read_token', return_value='SYNTHETIC'), \
                patch.object(m, 'as_config', side_effect=unregister), contextlib.redirect_stdout(io.StringIO()):
            m.remove(repo)
            self.assertTrue(root.exists())
            with self.assertRaisesRegex(RuntimeError, 'GitHub'):
                m.purge(repo, False)
            self.assertTrue(state.exists())
            m.purge(repo, True)
        self.assertFalse(root.exists())
        self.assertFalse(state.exists())

    def test_bom_state_identity_is_readable_by_inspect(self):
        (self.control / 'jcv-ops.json').write_text(
            json.dumps({'name': m.name('jcv-ops'), 'runnerId': 7, 'version': m.VERSION}),
            encoding='utf-8-sig')
        with patch.object(m, 'owned'), patch.object(m, 'account', return_value=self.record), \
                patch.object(m, 'run', return_value='SYNTHETIC probe output'), \
                patch.object(m.subprocess, 'run', return_value=types.SimpleNamespace(returncode=1)), \
                patch.object(m.os, 'getgrouplist', return_value=[self.record.pw_gid]), \
                patch.object(m.shutil, 'disk_usage', side_effect=[types.SimpleNamespace(free=30 * 1024**3),
                                                                 types.SimpleNamespace(free=20 * 1024**3)]) as usage, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            m.inspect()
        self.assertEqual(usage.call_args_list, [call('/'), call('/mnt/data')])
        identity = next(line.removeprefix('runner_identity=') for line in output.getvalue().splitlines()
                        if line.startswith('runner_identity='))
        self.assertEqual(json.loads(identity)['runnerId'], 7)

    def test_remove_keeps_original_until_remote_confirmation(self):
        repo, root = self.instance()
        events = []
        def unregister(*args):
            self.assertTrue(root.exists())
            events.append('unregister')
            (args[1] / '.runner').unlink()
        with patch.object(m, 'owned'), patch.object(m, 'account', return_value=self.record), patch.object(m, 'safe_write'), \
                patch.object(m, 'run', side_effect=lambda argv: events.append(argv[1]) or ''), \
                patch.object(m, 'stopped', side_effect=lambda repo: events.append('stopped')), \
                patch.object(m.os, 'chown'), patch.object(m, 'read_token', return_value='SAMPLE'), \
                patch.object(m, 'as_config', side_effect=unregister), \
                contextlib.redirect_stdout(io.StringIO()):
            m.remove(repo)
        self.assertEqual(events[:4], ['stopped', 'disable', 'stopped', 'unregister'])
        self.assertTrue(root.exists())
        self.assertTrue((root / '.runner').exists())
        with patch.object(m, 'owned'), patch.object(m, 'account'), patch.object(m, 'stopped'), \
                patch.object(m, 'safe_write'), patch.object(m, 'run'), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, 'GitHub'):
                m.purge(repo, False)
            self.assertTrue(root.exists())
            m.purge(repo, True)
        self.assertFalse(root.exists())

    def test_destroy_requires_remote_readback_and_no_instances(self):
        with patch.object(m, 'owned'), patch.object(m, 'account'), patch.object(m, 'run', side_effect=AssertionError):
            with self.assertRaisesRegex(RuntimeError, 'GitHub'):
                m.destroy(False)
            (self.control / 'jcv-ops.json').write_text('{}')
            with self.assertRaisesRegex(RuntimeError, '未 remove'):
                m.destroy(True)

    def test_install_existing_instance_stops_before_token_or_download(self):
        (self.base / 'jcv-ops').mkdir()
        with patch.object(m, 'owned'), patch.object(m, 'account'), \
                patch.object(m, 'archive', side_effect=AssertionError), patch.object(m, 'read_token', side_effect=AssertionError):
            with self.assertRaisesRegex(RuntimeError, '已存在'):
                m.install('jcv-ops')

    @requires_tar_filter
    def test_install_happy_path_never_runs_runner_as_root(self):
        cached = self.root / 'runner.tar'
        with tarfile.open(cached, 'w') as package:
            for filename in ('run.sh', 'config.sh'):
                item = tarfile.TarInfo(filename)
                item.size = 0
                package.addfile(item, io.BytesIO())
        calls = []
        with patch.object(m, 'owned'), patch.object(m, 'account', return_value=self.record), \
                patch.object(m.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=20*1024**3)), \
                patch.object(m, 'archive', return_value=cached), patch.object(m.os, 'chown'), \
                patch.object(m, 'read_token', return_value='SYNTHETIC'), patch.object(m, 'safe_write'), \
                patch.object(m, 'save_registration'), patch.object(m, 'as_config') as runner, \
                patch.object(m, 'run', side_effect=lambda argv: calls.append(argv)), \
                contextlib.redirect_stdout(io.StringIO()):
            m.install('jcv-ops')
        self.assertEqual(runner.call_args.args[0], 'jcv-ops')
        self.assertNotIn('SYNTHETIC', runner.call_args.args[2])
        self.assertTrue((self.base / 'jcv-ops/_work/_tool').is_dir())
        self.assertEqual(calls[-1], ['systemctl', 'enable', '--now', m.unit('jcv-ops')])

    def test_second_instance_install_targets_same_repo_with_separate_storage(self):
        instance = 'portfolio-dashboard-2'
        with patch.object(m, 'owned'), patch.object(m, 'account', return_value=self.record), \
                patch.object(m.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=20*1024**3)), \
                patch.object(m, 'archive') as archive, patch.object(m.tarfile, 'open') as package, \
                patch.object(m.os, 'chown'), patch.object(m, 'read_token', return_value='SYNTHETIC'), \
                patch.object(m, 'save_registration'), patch.object(m, 'safe_write'), patch.object(m, 'run'), \
                patch.object(m, 'as_config') as config, contextlib.redirect_stdout(io.StringIO()):
            m.install(instance)
        args = config.call_args.args
        self.assertEqual(args[1], self.base / instance)
        self.assertIn('https://github.com/qw2811569/portfolio-dashboard', args[2])
        self.assertIn('jcv-code-dev-ci-portfolio-dashboard-2', args[2])
        self.assertEqual(m.labels(instance), m.labels('portfolio-dashboard'))
        self.assertEqual(m.unit(instance), 'jcv-code-dev-ci@portfolio-dashboard-2.service')
        self.assertTrue((self.control / (instance + '.json')).exists())

    def test_second_instance_purge_keeps_first_instance(self):
        first = self.base / 'portfolio-dashboard'
        second = self.base / 'portfolio-dashboard-2'
        first.mkdir()
        second.mkdir()
        state = self.control / 'portfolio-dashboard-2.json'
        state.write_text(json.dumps({'marker':m.MARKER}))
        with patch.object(m, 'owned'), patch.object(m, 'account'), patch.object(m, 'stopped'), \
                patch.object(m, 'run'), contextlib.redirect_stdout(io.StringIO()):
            m.purge('portfolio-dashboard-2', True)
        self.assertTrue(first.exists())
        self.assertFalse(second.exists())

    def test_destroy_checks_second_instance_even_without_state(self):
        (self.units / m.unit('portfolio-dashboard-2')).touch()
        with patch.object(m, 'owned'), patch.object(m, 'account'), patch.object(m, 'stopped'), \
                patch.object(m, 'run', side_effect=AssertionError):
            with self.assertRaisesRegex(RuntimeError, '服務檔'):
                m.destroy(True)

    def idle_input(self, busy=False, seconds=0):
        at = m.dt.datetime.now(m.dt.timezone.utc) - m.dt.timedelta(seconds=seconds)
        return io.StringIO(json.dumps({'at':at.isoformat(), 'runners':[
            {'repo':'portfolio-dashboard','id':8,'name':m.name('portfolio-dashboard-2'),
             'status':'offline','busy':busy,'labels':[{'name':l} for l in m.labels('portfolio-dashboard-2')]}]}))

    def test_busy_stale_and_wrong_identity_block_idle_gate(self):
        instance = ('portfolio-dashboard-2', {'runnerId':8})
        for busy, age in ((True,0),(False,61),(False,-10)):
            with patch.object(m.sys,'stdin',self.idle_input(busy,age)):
                with self.assertRaises(RuntimeError):
                    m.idle_gate([instance])
        with patch.object(m.sys,'stdin',self.idle_input()):
            m.idle_gate([instance])
        with patch.object(m.sys,'stdin',self.idle_input()):
            with self.assertRaises(RuntimeError):
                m.idle_gate([('portfolio-dashboard-2', {'runnerId':9})])

    def test_upgrade_accepts_exact_legacy_and_keeps_services_stopped(self):
        instance = 'portfolio-dashboard'
        slice_file = self.units / m.SLICE
        service = self.units / m.unit(instance)
        slice_file.write_text(m.slice_text(legacy=True))
        service.write_text(m.service_text(instance, legacy=True))
        slice_file.chmod(0o644)
        service.chmod(0o644)
        calls = []
        def run(args):
            calls.append(args)
            if 'FragmentPath' in args:
                return 'FragmentPath=' + str(self.units / args[2]) + '\nDropInPaths='
            return ''
        # 測試檔的 uid 是測試使用者；只替換 owner preflight，不替換內容驗證。
        original_stat = Path.stat
        def stat_root(path, *args, **kwargs):
            value = original_stat(path,*args,**kwargs)
            if path in (slice_file,service):
                return types.SimpleNamespace(st_uid=0,st_mode=value.st_mode)
            return value
        with patch.object(m,'quiescent',return_value=[(instance,{})]), \
                patch.object(Path,'stat',stat_root), patch.object(m,'safe_write'), \
                patch.object(m,'run',side_effect=run), \
                contextlib.redirect_stdout(io.StringIO()):
            m.upgrade()
        self.assertEqual(service.read_text(),m.service_text(instance))
        self.assertEqual(slice_file.read_text(),m.slice_text())
        self.assertIn(['systemctl','stop',m.SLICE],calls)
        self.assertFalse(any(args[:2] == ['systemctl','start'] and m.unit(instance) in args for args in calls))

    def test_upgrade_from_ops22_v1_preserves_first_backup_and_saves_each_source(self):
        instance = 'portfolio-dashboard-2'
        slice_file = self.units / m.SLICE
        service = self.units / m.unit(instance)
        before = {slice_file: m.slice_text(previous=True),
                  service: m.service_text(instance, previous=True)}
        backup = self.control / 'ops22-unit-backup'
        backup.mkdir()
        first = backup / m.SLICE
        first.write_text(m.slice_text(legacy=True))
        for path, text in before.items():
            path.write_text(text)
            path.chmod(0o644)
        calls = []
        def run(args):
            calls.append(args)
            if 'FragmentPath' in args:
                return f'FragmentPath={self.units / args[2]}\nDropInPaths='
            return ''
        original_stat = Path.stat
        def stat_root(path, *args, **kwargs):
            value = original_stat(path, *args, **kwargs)
            return types.SimpleNamespace(st_uid=0, st_mode=value.st_mode) if path in before else value
        # 只替換 root ownership；第一次備份已存在，不能覆蓋它。
        with patch.object(m, 'quiescent', return_value=[(instance, {})]), \
                patch.object(Path, 'stat', stat_root), patch.object(m, 'run', side_effect=run), \
                contextlib.redirect_stdout(io.StringIO()):
            m.upgrade()
        self.assertEqual(first.read_text(), m.slice_text(legacy=True))
        for path, text in before.items():
            digest = m.hashlib.sha256(text.encode()).hexdigest()
            self.assertEqual((backup / digest / path.name).read_text(), text)
        self.assertEqual(slice_file.read_text(), m.slice_text())
        self.assertEqual(service.read_text(), m.service_text(instance))
        self.assertIn(['systemctl', 'stop', m.SLICE], calls)
        self.assertFalse(any(args[:2] == ['systemctl', 'start'] and m.unit(instance) in args for args in calls))

    def test_worker_tuning_accepts_known_bytes_and_rejects_unknown_worker_count(self):
        instance = 'portfolio-dashboard'
        path = self.units / m.unit(instance)
        root_stat = types.SimpleNamespace(st_uid=0, st_mode=0o100644)
        original_stat = Path.stat
        def stat_root(target, *args, **kwargs):
            return root_stat if target == path else original_stat(target, *args, **kwargs)
        with patch.object(m, 'VITEST_MAX_WORKERS', 3), patch.object(Path, 'stat', new=stat_root), \
                patch.object(m, 'run', return_value=f'FragmentPath={path}\nDropInPaths='):
            for workers in (2, 3, 4):
                path.write_text(m.service_text(instance, workers=2).replace(
                    'VITEST_MAX_WORKERS=2', f'VITEST_MAX_WORKERS={workers}'))
                allowed = (m.service_text(instance), m.service_text(instance, workers=2),
                           m.service_text(instance, workers=3))
                if workers == 4:
                    with self.assertRaisesRegex(RuntimeError, '不是已知'):
                        m.managed_unit(path, *allowed)
                else:
                    m.managed_unit(path, *allowed)

    def test_unknown_unit_or_dropin_blocks_upgrade_without_writes(self):
        path = self.units / m.SLICE
        path.write_text('foreign')
        with self.assertRaises(RuntimeError):
            m.managed_unit(path,m.slice_text(),m.slice_text(legacy=True))
        self.assertEqual(path.read_text(),'foreign')

    def test_effective_template_and_runtime_dropins_are_rejected(self):
        path = self.units / m.SLICE
        path.write_text(m.slice_text())
        original_stat = Path.stat
        def stat_root(target, *args, **kwargs):
            value = original_stat(target, *args, **kwargs)
            if target == path:
                return types.SimpleNamespace(st_uid=0, st_mode=0o100644)
            return value
        for source in ('/etc/systemd/system/jcv-code-dev-ci@.service.d/override.conf',
                       '/run/systemd/system/jcv-code-dev-.slice.d/override.conf'):
            with patch.object(Path, 'stat', stat_root), patch.object(m, 'run', return_value=
                    f'FragmentPath={path}\nDropInPaths={source}'):
                with self.assertRaisesRegex(RuntimeError, '有效 unit'):
                    m.managed_unit(path, m.slice_text(), m.slice_text(legacy=True))

    def test_quiescent_idle_gate_requires_custom_labels_already_removed(self):
        entry=('portfolio-dashboard-2',{'runnerId':8})
        with patch.object(m.sys,'stdin',self.idle_input()):
            with self.assertRaisesRegex(RuntimeError,'busy 或身份'):
                m.idle_gate([entry],drained=True)
        data=json.loads(self.idle_input().getvalue())
        data['runners'][0]['labels']=[{'name':l} for l in ('self-hosted','linux','x64')]
        with patch.object(m.sys,'stdin',io.StringIO(json.dumps(data))):
            m.idle_gate([entry],drained=True)

    def test_delete_keeps_runners_stopped_if_root_capacity_is_still_low(self):
        (self.base / 'jcv-ops').mkdir()
        def usage(path):
            return types.SimpleNamespace(free=(14 if str(path)=='/' else 30)*1024**3)
        with patch.object(m,'quiescent',return_value=[('jcv-ops',{})]), \
                patch.object(m.shutil,'disk_usage',side_effect=usage), \
                patch.object(m,'run',return_value='rw,relatime'),patch.object(m,'safe_write'), \
                patch.object(m,'stopped'),contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaisesRegex(RuntimeError, '保持 runner 停止'):
                m.cleanup(14,20,True)
        self.assertIn('"resumeAllowed": false',output.getvalue())

    def test_trigger_cannot_be_lower_than_fixed_data_capacity_floor(self):
        with patch.object(m,'quiescent',return_value=[('jcv-ops',{})]), \
                patch.object(m.shutil,'disk_usage',return_value=types.SimpleNamespace(free=15*1024**3)), \
                patch.object(m,'run',side_effect=AssertionError):
            with self.assertRaisesRegex(RuntimeError,'20..100'):
                m.cleanup(14,10,True)

    def test_partial_cleanup_failure_blocks_resume_even_when_disk_recovers(self):
        (self.base / 'jcv-ops').mkdir()
        data_calls=[0]
        def usage(path):
            if str(path)=='/':
                return types.SimpleNamespace(free=30*1024**3)
            data_calls[0]+=1
            return types.SimpleNamespace(free=(19 if data_calls[0]==1 else 25)*1024**3)
        report=json.dumps({'items':[{'action':'delete-failed-may-be-partial'}]})
        def run(args,**kwargs):
            if args[0]=='findmnt':
                return 'rw,relatime'
            raise subprocess.CalledProcessError(1,args,output=report)
        with patch.object(m,'quiescent',return_value=[('jcv-ops',{})]), \
                patch.object(m.shutil,'disk_usage',side_effect=usage),patch.object(m,'run',side_effect=run), \
                patch.object(m,'safe_write'),patch.object(m,'stopped'), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaisesRegex(RuntimeError,'清理失敗'):
                m.cleanup(14,20,True)
        self.assertIn(report,output.getvalue())
        self.assertIn('"cleanupFailed": true',output.getvalue())
        self.assertIn('"resumeAllowed": false',output.getvalue())

    def test_cleanup_requires_all_stopped_before_running_cleaner(self):
        with patch.object(m,'owned'),patch.object(m,'account'), \
                patch.object(m,'installed',return_value=[('jcv-ops',{})]),patch.object(m,'idle_gate'), \
                patch.object(m,'stopped',side_effect=RuntimeError('服務尚未停止')), \
                patch.object(m,'safe_write',side_effect=AssertionError):
            with self.assertRaisesRegex(RuntimeError,'尚未停止'):
                m.cleanup(14,20,True)

    def test_cleanup_threshold_uses_root_or_data_and_runs_unprivileged(self):
        (self.base / 'jcv-ops').mkdir()
        for root_free,data_free,expected in ((30,30,False),(14,30,True),(30,19,True)):
            calls=[]
            def run(args,**kwargs):
                calls.append(args)
                return 'rw,relatime' if args[0]=='findmnt' else '{}'
            def usage(path):
                return types.SimpleNamespace(free=(root_free if str(path)=='/' else data_free)*1024**3)
            with self.subTest(root=root_free,data=data_free), \
                    patch.object(m,'quiescent',return_value=[('jcv-ops',{})]), \
                    patch.object(m.shutil,'disk_usage',side_effect=usage),patch.object(m,'run',side_effect=run), \
                    patch.object(m,'safe_write'),patch.object(m,'stopped'), \
                    contextlib.redirect_stdout(io.StringIO()):
                m.cleanup(14,20,False)
            actual=[a for a in calls if a[0]=='systemd-run']
            self.assertEqual(bool(actual),expected)
            if expected:
                self.assertIn('--property=User=ghrunner',actual[0])
                self.assertIn('--property=ProtectSystem=strict',actual[0])
                self.assertNotIn('--delete',actual[0])
                self.assertFalse(any(str(a).startswith('--property=ReadWritePaths=') for a in actual[0]))

    def test_sample_records_root_data_and_memory_events(self):
        with patch.object(m,'run',return_value=''),patch.object(m.os,'getloadavg',return_value=(0,0,0)), \
                patch.object(m.shutil,'disk_usage',return_value=types.SimpleNamespace(free=123)), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            m.sample(0)
        value=json.loads(out.getvalue())
        self.assertEqual(value['rootFreeBytes'],123)
        self.assertEqual(value['dataFreeBytes'],123)
        self.assertIn('memoryEvents',value)

    def test_sample_reads_effective_cpuset_from_live_cgroup(self):
        def run(args):
            return '/test.slice' if '--value' in args else 'AllowedCPUs=8-11\nEffectiveCPUs=8-11'
        with patch.object(m, 'run', side_effect=run), patch.object(m.os, 'getloadavg', return_value=(0,0,0)), \
                patch.object(m.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=123)), \
                patch.object(Path, 'exists', return_value=True), \
                patch.object(Path, 'read_text', new=lambda path: '8-11\n' if path.name == 'cpuset.cpus.effective' else 'max 0\n'), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            m.sample(0)
        value = json.loads(out.getvalue())
        self.assertEqual(value['effectiveCpus'], '8-11')
        self.assertIn('EffectiveCPUs=8-11', value['slice'])


class TmpdirTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='g', dir='/tmp')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for key, value in [('BASE', self.root/'r'), ('CONTROL', self.root/'r/_control'),
                           ('TMP_BASE', self.root/'t'), ('UNITS', self.root/'units')]:
            p = patch.object(m, key, value)
            p.start()
            self.addCleanup(p.stop)
        m.CONTROL.mkdir(parents=True, mode=0o700)
        m.BASE.chmod(0o755)
        m.UNITS.mkdir()
        (m.CONTROL/'owner').write_text(m.MARKER+'\n')
        (m.CONTROL/'owner').chmod(0o644)
        # macOS 新目錄繼承 /tmp 的群組，可能與程序的群組不同。
        self.record = types.SimpleNamespace(pw_uid=os.getuid(), pw_gid=self.root.stat().st_gid)
        self.calls = []
        original_stat = Path.stat
        original_lstat = Path.lstat
        def fixture_owner(path, result, *, root_alias=False):
            if path in (m.BASE, m.TMP_BASE) or path.is_relative_to(m.CONTROL) or path.is_relative_to(m.UNITS) or root_alias:
                values = list(result)
                values[4:6] = [0, 0]
                return os.stat_result(values)
            return result
        def root_stat(path, *args, **kwargs):
            return fixture_owner(path, original_stat(path, *args, **kwargs))
        # Path.lstat() 在部分 Python 版本不經過 Path.stat()。
        def root_lstat(path):
            return fixture_owner(path, original_lstat(path), root_alias=path in aliases)
        aliases = {m.job_tmp(i) for i in m.INSTANCES}
        for p in (patch.object(Path, 'stat', new=root_stat), patch.object(Path, 'lstat', new=root_lstat),
                  patch.object(m, 'account', return_value=self.record),
                  patch.object(m.os, 'chown'), patch.object(m, 'stopped'),
                  patch.object(m, 'stopped_service'),
                  patch.object(m, 'run', side_effect=self.fake_run)):
            p.start()
            self.addCleanup(p.stop)

    def fake_run(self, args):
        self.calls.append(args)
        if 'FragmentPath' in args:
            return f'FragmentPath={m.UNITS/args[2]}\nDropInPaths='
        return ''

    def instance(self, repo):
        (m.BASE/repo/'_work').mkdir(parents=True)
        (m.CONTROL/(repo+'.json')).write_text(json.dumps({'marker':m.MARKER,'name':m.name(repo),'runnerId':1}))

    def test_v2_units_use_private_tmp_and_v3_is_only_historical_input(self):
        paths = [m.job_tmp(i) for i in m.INSTANCES]
        self.assertEqual(len(set(paths)), 6)
        self.assertTrue(all(len(os.fsencode(p)) <= 20 for p in paths))
        for i in m.INSTANCES:
            text = m.service_text(i)
            self.assertIn('TMPDIR=/tmp', text)
            self.assertIn('# OPS-22-v2', text)
            self.assertNotIn(str(m.job_tmp(i)), text)
            self.assertIn(f'TMPDIR={m.job_tmp(i)}', m.service_text(i, before_data_tmp=False))
            self.assertIn(f'ReadWritePaths={m.BASE/i}\n', text)
            self.assertEqual([line for line in text.splitlines() if line.startswith('ReadWritePaths=')],
                             [f'ReadWritePaths={m.BASE/i}'])
            self.assertTrue(m.job_tmp_target(i).is_relative_to(m.BASE/i))
            self.assertIn('PrivateTmp=yes', text)
            self.assertIn('NoNewPrivileges=yes', text)
            self.assertEqual(m.user_env(i)['TMPDIR'], '/tmp')

    def test_managed_creation_is_private_and_retries_without_changing_contents(self):
        self.instance('portfolio-dashboard')
        p = m.managed_job_tmp('portfolio-dashboard', create=True)
        (p/'keep').write_text('job fixture')
        self.assertEqual(m.managed_job_tmp('portfolio-dashboard', create=True), p)
        self.assertEqual((p/'keep').read_text(), 'job fixture')
        self.assertEqual(p.stat().st_mode & 0o7777, 0o700)
        self.assertEqual(p.stat().st_dev, (m.BASE/'portfolio-dashboard/_work').stat().st_dev)

    def test_unowned_namespace_and_unrecorded_instance_are_never_adopted(self):
        self.instance('jcv-ops')
        self.instance('portfolio-dashboard-2')
        m.TMP_BASE.mkdir()
        (m.TMP_BASE/'valuable').write_text('keep')
        with self.assertRaisesRegex(RuntimeError, '無 ownership'):
            m.managed_job_tmp('jcv-ops', create=True)
        self.assertEqual((m.TMP_BASE/'valuable').read_text(), 'keep')
        (m.TMP_BASE/'valuable').unlink()
        m.TMP_BASE.rmdir()
        m.managed_job_tmp('jcv-ops', create=True)
        foreign = m.job_tmp('portfolio-dashboard-2')
        foreign.mkdir(mode=0o700)
        (foreign/'valuable').write_text('keep')
        with self.assertRaisesRegex(RuntimeError, '無實例 ownership'):
            m.managed_job_tmp('portfolio-dashboard-2', create=True)
        self.assertEqual((foreign/'valuable').read_text(), 'keep')

    def test_symlink_and_mode_drift_are_refused_without_touching_target(self):
        self.instance('jcv-ops')
        p = m.managed_job_tmp('jcv-ops', create=True)
        p.chmod(0o755)
        with self.assertRaisesRegex(RuntimeError, 'owner／mode'):
            m.managed_job_tmp('jcv-ops', create=True)
        self.assertEqual(p.stat().st_mode & 0o7777, 0o755)
        p.unlink()
        m.job_tmp_target('jcv-ops').rmdir()
        outside = self.root/'outside'
        outside.mkdir()
        (outside/'valuable').write_text('keep')
        p.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, 'symlink'):
            m.managed_job_tmp('jcv-ops', create=True)
        self.assertEqual((outside/'valuable').read_text(), 'keep')

    def test_different_work_device_is_rejected(self):
        self.instance('jcv-ops')
        original_stat = Path.stat
        def different_device(path, *args, **kwargs):
            result = original_stat(path, *args, **kwargs)
            if path == m.BASE/'jcv-ops/_work':
                values = list(result)
                values[2] += 1
                return os.stat_result(values)
            return result
        with patch.object(Path, 'stat', new=different_device):
            with self.assertRaisesRegex(RuntimeError, '同一檔案系統'):
                m.managed_job_tmp('jcv-ops', create=True)

    def test_actual_hardlink_stays_on_the_work_filesystem(self):
        self.instance('portfolio-dashboard')
        p = m.managed_job_tmp('portfolio-dashboard', create=True)
        source = m.BASE/'portfolio-dashboard/_work/package-lock.fixture'
        source.write_text('fixture')
        target = p/'portfolio-vitest/release/package-lock.fixture'
        target.parent.mkdir(parents=True)
        os.link(source, target)
        self.assertEqual(source.stat().st_ino, target.stat().st_ino)

    def test_actual_unix_socket_fits_the_short_tree(self):
        self.instance('portfolio-dashboard')
        p = m.managed_job_tmp('portfolio-dashboard', create=True)
        suffix = Path('a'*24)/('b'*24)/('c'*24)
        short = p/suffix
        short.parent.mkdir(parents=True)
        old = m.BASE/'portfolio-dashboard/tmp'/suffix
        old.parent.mkdir(parents=True)
        self.assertGreaterEqual(len(os.fsencode(old)), 108)
        self.assertLess(len(os.fsencode(short)), 108)
        with socket.socket(socket.AF_UNIX) as probe:
            with self.assertRaisesRegex(OSError, 'AF_UNIX path too long'):
                probe.bind(str(old))
        with socket.socket(socket.AF_UNIX) as probe:
            probe.bind(str(short))

    def test_v2_upgrade_is_noop_even_with_legacy_aliases_retained(self):
        entries = [(i, {}) for i in m.INSTANCES]
        for i in m.INSTANCES:
            self.instance(i)
            (m.UNITS/m.unit(i)).write_text(m.service_text(i, before_data_tmp=True))
            (m.UNITS/m.unit(i)).chmod(0o644)
        (m.UNITS/m.SLICE).write_text(m.slice_text())
        (m.UNITS/m.SLICE).chmod(0o644)
        for retained in (False, True):
            with self.subTest(retained=retained):
                if retained:
                    for i in m.INSTANCES:
                        m.managed_job_tmp(i, create=True)  # Historical v3 fixture only.
                before = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                          for p in self.root.rglob('*') if p.is_file()}
                self.calls.clear()
                with patch.object(m, 'quiescent', return_value=entries), \
                        patch.object(m, 'managed_job_tmp', side_effect=AssertionError('no alias access on v2 no-op')), \
                        contextlib.redirect_stdout(io.StringIO()) as out:
                    m.upgrade()
                self.assertIn('already at revision OPS-22-v2', out.getvalue())
                self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns)
                                         for p in self.root.rglob('*') if p.is_file()})
                self.assertFalse((m.CONTROL/'ops22-unit-backup').exists())
                self.assertEqual(m.TMP_BASE.exists(), retained)
                self.assertFalse(any(a[:2] in (['systemctl','stop'], ['systemctl','start'],
                                               ['systemctl','daemon-reload']) for a in self.calls))

    def test_v3_upgrade_returns_to_v2_without_removing_aliases_then_purge_is_scoped(self):
        entries = [(i, {}) for i in m.INSTANCES]
        for i in m.INSTANCES:
            self.instance(i)
            (m.UNITS/m.unit(i)).write_text(m.service_text(i, before_data_tmp=False))
            (m.UNITS/m.unit(i)).chmod(0o644)
            m.managed_job_tmp(i, create=True)  # Existing v3 artifacts are preserved by upgrade.
        (m.UNITS/m.SLICE).write_text(m.slice_text())
        (m.UNITS/m.SLICE).chmod(0o644)
        with patch.object(m, 'quiescent', return_value=entries), contextlib.redirect_stdout(io.StringIO()):
            m.upgrade()
        for i in m.INSTANCES:
            self.assertEqual((m.UNITS/m.unit(i)).read_text(), m.service_text(i))
            self.assertEqual(m.managed_job_tmp(i), m.job_tmp(i))
            old = m.service_text(i, before_data_tmp=False)
            digest = m.hashlib.sha256(old.encode()).hexdigest()
            self.assertEqual((m.CONTROL/'ops22-unit-backup'/digest/m.unit(i)).read_text(), old)
        self.assertFalse(any(a[:2] == ['systemctl','start'] and a[-1] != m.SLICE for a in self.calls))
        with contextlib.redirect_stdout(io.StringIO()):
            m.purge('portfolio-dashboard-2', True)
        self.assertFalse(m.job_tmp('portfolio-dashboard-2').exists())
        self.assertTrue(m.job_tmp('portfolio-dashboard').exists())
        self.assertTrue((m.BASE/'portfolio-dashboard').exists())
        for i in m.REPOS:
            with contextlib.redirect_stdout(io.StringIO()):
                m.purge(i, True)
        with contextlib.redirect_stdout(io.StringIO()):
            m.destroy(True)
        self.assertFalse(m.TMP_BASE.exists())
        self.assertFalse(m.BASE.exists())

    def test_destroy_refuses_unknown_namespace_contents_before_removing_account(self):
        self.instance('jcv-ops')
        m.managed_job_tmp('jcv-ops', create=True)
        with contextlib.redirect_stdout(io.StringIO()):
            m.purge('jcv-ops', True)
        unknown = m.TMP_BASE/'unknown'
        unknown.write_text('keep')
        self.calls.clear()
        with self.assertRaisesRegex(RuntimeError, '未知資料'):
            m.destroy(True)
        self.assertEqual(unknown.read_text(), 'keep')
        self.assertFalse(any(a[0] == 'userdel' for a in self.calls))

    def test_active_config_blocks_purge_before_any_data_deletion(self):
        self.instance('jcv-ops')
        p = m.managed_job_tmp('jcv-ops', create=True)
        (p/'valuable').write_text('keep')
        with patch.object(m, 'stopped_service', side_effect=RuntimeError('config active')):
            with self.assertRaisesRegex(RuntimeError, 'config active'):
                m.purge('jcv-ops', True)
        self.assertEqual((p/'valuable').read_text(), 'keep')
        self.assertTrue((m.BASE/'jcv-ops').is_dir())

    def test_destroy_can_resume_after_empty_namespace_was_already_removed(self):
        self.instance('jcv-ops')
        m.managed_job_tmp('jcv-ops', create=True)
        with contextlib.redirect_stdout(io.StringIO()):
            m.purge('jcv-ops', True)
        (m.UNITS/m.SLICE).write_text(m.slice_text())
        (m.UNITS/m.SLICE).chmod(0o644)
        m.TMP_BASE.rmdir()
        with contextlib.redirect_stdout(io.StringIO()):
            m.destroy(True)
        self.assertFalse(m.BASE.exists())

    def test_purge_resumes_if_alias_or_target_was_already_removed(self):
        for repo, part in [('portfolio-dashboard','alias'),('portfolio-dashboard-2','target')]:
            self.instance(repo)
            p = m.managed_job_tmp(repo, create=True)
            if part == 'alias':
                p.unlink()
            else:
                m.job_tmp_target(repo).rmdir()
            with contextlib.redirect_stdout(io.StringIO()):
                m.purge(repo, True)
            self.assertFalse(p.exists() or p.is_symlink())
            self.assertFalse(m.job_tmp_target(repo).exists())
            self.assertFalse((m.CONTROL/'short-tmp'/repo).exists())


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.sha = 'a'*40
        self.runner = {'id': 7, 'name': m.name('jcv-ops'), 'status': 'online', 'busy': False,
                       'labels': [{'name': label} for label in m.labels('jcv-ops')]}
        self.workflow = {'head_sha': self.sha, 'status': 'completed', 'conclusion': 'success',
                         'html_url': 'https://github.com/example/actions/runs/1', 'run_attempt': 2,
                         'path': '.github/workflows/check.yml'}
        self.job = {'name': 'check', 'status': 'completed', 'conclusion': 'success',
                    'runner_id': 7, 'runner_name': m.name('jcv-ops'),
                    'html_url': 'https://github.com/example/actions/runs/1/job/2',
                    'started_at': '2026-11-17T00:00:00Z', 'completed_at': '2026-11-17T00:00:12Z'}

    def collect(self):
        with patch.object(receipt, 'pages', side_effect=[[self.runner], [self.job]]), \
                patch.object(receipt, 'api', return_value=self.workflow):
            return receipt.collect('jcv-ops', 1, self.sha)

    def test_exact_head_actual_runner_success(self):
        result = self.collect()
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(result['jobs'][0]['seconds'], 12)
        self.assertEqual(result['runAttempt'], 2)

    def test_hosted_success_does_not_count(self):
        self.job['runner_name'] = 'GitHub Actions 1'
        self.job['runner_id'] = 999
        self.assertEqual(self.collect()['status'], 'FAIL')

    def test_other_sha_rejected(self):
        self.workflow['head_sha'] = 'b'*40
        self.assertEqual(self.collect()['status'], 'FAIL')

    def test_skipped_only_not_green(self):
        self.job['conclusion'] = 'skipped'
        self.assertEqual(self.collect()['status'], 'FAIL')

    def test_extra_production_label_rejected(self):
        self.runner['labels'].append({'name': 'jcv-dev'})
        self.assertEqual(self.collect()['status'], 'FAIL')

    def test_missing_timing_rejected(self):
        self.job['started_at'] = None
        self.assertEqual(self.collect()['status'], 'FAIL')

    def test_success_plus_skipped_required_job_rejected(self):
        self.workflow['path'] = '.github/workflows/p4-ci.yml'
        runner = {**self.runner, 'name': m.name('jcv-courses'),
                  'labels': [{'name': value} for value in m.labels('jcv-courses')]}
        quick = {**self.job, 'name': 'quick-checks', 'runner_name': m.name('jcv-courses')}
        skipped = {**quick, 'name': 'imap-tests', 'conclusion': 'skipped'}
        with patch.object(receipt, 'pages', side_effect=[[runner], [quick, skipped]]), \
                patch.object(receipt, 'api', return_value=self.workflow):
            result = receipt.collect('jcv-courses', 1, self.sha)
        self.assertEqual(result['status'], 'FAIL')
        self.assertTrue(any('skipped' in error for error in result['errors']))

    def test_missing_required_job_rejected(self):
        self.job['name'] = 'other-job'
        self.assertTrue(any('缺少必要' in error for error in self.collect()['errors']))

    def test_second_p1_instance_accepted_but_not_other_repo_runner(self):
        second = m.name('portfolio-dashboard-2')
        runner = {**self.runner,'name':second,'labels':[{'name':l} for l in m.labels('portfolio-dashboard')]}
        job = {**self.job,'name':'verify-local','runner_name':second}
        with patch.object(receipt,'pages',side_effect=[[runner],[job]]), \
                patch.object(receipt,'api',return_value=self.workflow):
            self.assertEqual(receipt.collect('portfolio-dashboard',1,self.sha)['status'],'PASS')
        with patch.object(receipt,'pages',side_effect=[[runner],[job]]), \
                patch.object(receipt,'api',return_value=self.workflow):
            self.assertEqual(receipt.collect('jcv-ops',1,self.sha)['status'],'FAIL')


if __name__ == '__main__':
    unittest.main(verbosity=2)
