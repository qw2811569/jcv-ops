#!/usr/bin/python3
"""隔離契約及失敗路徑；不使用 sudo、網路、GitHub 或現役服務。"""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import types
import unittest
from unittest.mock import patch
import receipt

SPEC = importlib.util.spec_from_file_location('runner_manage', Path(__file__).with_name('manage.py'))
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)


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

    def test_labels_never_claim_production(self):
        for repo in m.REPOS:
            self.assertNotIn('jcv-dev', m.labels(repo))
            self.assertIn('jcv-code-dev-ci', m.labels(repo))
        self.assertEqual(m.labels('portfolio-dashboard'), ['self-hosted', 'linux', 'x64', 'jcv-code-dev-ci'])
        self.assertEqual(m.labels('jcv-podcast')[-2:], ['jcv-ci-1', 'jcv-podcast'])
        self.assertEqual(m.labels('jcv-courses')[-2:], ['jcv-ci-1', 'p4'])

    def test_budget_is_shared_and_home_hidden(self):
        self.assertIn('CPUQuota=400%', m.slice_text())
        self.assertIn('MemoryMax=8G', m.slice_text())
        for repo in m.REPOS:
            text = m.service_text(repo)
            for expected in ['Slice=' + m.SLICE, 'Nice=10', 'User=ghrunner', 'ProtectHome=yes',
                             'NoNewPrivileges=yes', 'KillMode=control-group', 'ProtectSystem=strict']:
                self.assertIn(expected, text)
            self.assertIn('ReadWritePaths=' + str(self.base / repo), text)
            self.assertNotIn('/home/chenkuichen', text)

    def test_dry_run_never_reads_token_or_runs_host_commands(self):
        with patch.object(m, 'host_gate', side_effect=AssertionError), patch.object(m, 'read_token', side_effect=AssertionError):
            with patch.object(m.sys, 'argv', ['manage.py', 'install', 'jcv-ops']), contextlib.redirect_stdout(io.StringIO()) as out:
                m.main()
        data = json.loads(out.getvalue())
        self.assertEqual(data['mode'], 'dry-run; no writes, no token read')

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
        mounts = next(arg for arg in argv if arg.startswith('--property=BindReadOnlyPaths='))
        self.assertIn(str(trusted / 'config.sh'), mounts)
        self.assertIn(str(trusted / 'bin'), mounts)
        clean.assert_called_once()

    def test_bad_cached_hash_stops_before_extraction(self):
        (self.control / m.ARCHIVE).write_bytes(b'not-an-official-archive')
        with self.assertRaisesRegex(RuntimeError, 'SHA256'):
            m.archive()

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
                contextlib.redirect_stdout(io.StringIO()) as output:
            m.inspect()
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
        self.assertEqual(events[:3], ['disable', 'stopped', 'unregister'])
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


if __name__ == '__main__':
    unittest.main(verbosity=2)
