#!/usr/bin/env python3
"""隔離測試：固定入口、控制器判斷、JC-106 切換順序。不連線、不啟停服務。"""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent


def load(path, name, **injected):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    vars(module).update(injected)
    spec.loader.exec_module(module)
    return module


class Transport(unittest.TestCase):
    def setUp(self):
        self.outer = load(HERE / 'outer-operate.py', 'ops41_outer')
        self.run_ssh = Mock(side_effect=AssertionError('must not call ssh'))
        self.outer.subprocess = SimpleNamespace(run=self.run_ssh)
        self.outer.os = SimpleNamespace(uname=lambda: SimpleNamespace(nodename='macbook.local', sysname='Darwin'))
        root = tempfile.TemporaryDirectory(prefix='ops41-transport-')
        self.addCleanup(root.cleanup)
        self.home = Path(root.name)
        self.ssh_dir = self.home / '.ssh'
        self.ssh_dir.mkdir()
        home_patch = patch.object(Path, 'home', return_value=self.home)
        home_patch.start()
        self.addCleanup(home_patch.stop)
        self.key = self.ssh_dir / 'google_compute_engine'
        self.known_hosts = self.ssh_dir / 'google_compute_known_hosts'
        self.key.touch()
        self.known_hosts.touch()

    def operate(self, *argv):
        _, sha = self.outer.pinned()
        return self.outer.main([*argv, '--expected-control-sha', sha])

    def test_every_action_payload_compiles_and_carries_only_pinned_bytes(self):
        files, _ = self.outer.pinned()
        (self.home / 'program.tar').write_bytes(b'tar')
        self.outer.TAR_SHA = self.outer.hashlib.sha256(b'tar').hexdigest()
        for scope, actions in self.outer.ACTIONS.items():
            for action in actions:
                compile(self.outer.program(scope, action, 'courses', 'jc106-v1', files, self.home), scope + action, 'exec')

    def test_cli_refuses_wrong_candidate_sha_before_ssh(self):
        candidate = self.home / 'candidate copy'
        candidate.mkdir()
        (candidate / 'program.tar').write_bytes(b'wrong archive')
        with self.assertRaisesRegex(ValueError, 'candidate_archive_drift'):
            self.operate('jc106', 'stage', '--candidate-dir', str(candidate))
        self.run_ssh.assert_not_called()

    def test_only_development_and_non_production_mac_are_allowed(self):
        for name, os_name in [('macbook.local', 'Darwin'), ('jcv-code-dev.example', 'Linux')]:
            with self.subTest(name=name, os_name=os_name):
                self.outer.require_executor(SimpleNamespace(nodename=name, sysname=os_name))
        for name, os_name, reason in [('jcv-dev', 'Linux', 'production_host_forbidden'),
                                      ('JCV-DEV-replica.local', 'Darwin', 'production_host_forbidden'),
                                      ('unrelated.local', 'Linux', 'development_or_mac_host_required')]:
            with self.subTest(name=name, os_name=os_name):
                self.outer.os.uname = lambda: SimpleNamespace(nodename=name, sysname=os_name)
                with self.assertRaisesRegex(SystemExit, reason):
                    self.operate('backup', 'inspect', '--target', 'courses')
        self.run_ssh.assert_not_called()

    def test_missing_ssh_files_refuse_before_ssh(self):
        for path, reason in [(self.key, 'ssh_key_missing'), (self.known_hosts, 'ssh_known_hosts_missing')]:
            with self.subTest(path=path.name):
                path.unlink()
                with self.assertRaisesRegex(SystemExit, reason + ': ' + str(path)):
                    self.operate('backup', 'inspect', '--target', 'courses')
                path.touch()
        self.run_ssh.assert_not_called()

    def test_wrong_sha_never_connects(self):
        for argv in (['backup', 'inspect', '--target', 'courses'], ['jc106', 'switch', '--expected-control-sha', '0' * 64]):
            with self.assertRaisesRegex(SystemExit, 'control_sha_drift'):
                self.outer.main(argv)
        self.run_ssh.assert_not_called()

    def test_destination_is_fixed(self):
        self.assertEqual(self.outer.ssh_command(), [
            'ssh', '-F', '/dev/null', '-i', str(self.key),
            '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'HostKeyAlias=compute.6713727124463636319',
            '-o', f'UserKnownHostsFile={self.known_hosts}',
            '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=15',
            '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=4',
            '-o', 'ClearAllForwardings=yes', 'chenkuichen@34.80.207.76', 'sudo -n /usr/bin/python3 -I -B -'])


class Backup(unittest.TestCase):
    def setUp(self):
        files = {n: (HERE / n).read_bytes() for n in ['imap-backup.py', 'known_hosts.github']}
        files.update({'units/' + p.name: p.read_bytes() for p in (HERE / 'units').iterdir()})
        self.control = load(HERE / 'control.py', 'ops41_control', FILES=files, ACTION='inspect', TARGET='courses')

    def test_targets_match_the_program_allowlist(self):
        program = load(HERE / 'imap-backup.py', 'ops41_program')
        self.assertEqual(set(self.control.TARGETS.values()), program.REMOTES)

    def test_run_reports_failure_even_if_old_lines_say_verified(self):
        c = self.control
        c.installed_target, c.drift, c.key_ready = lambda: 'courses', lambda _: [], lambda: True
        c.run = lambda *a, **k: type('R', (), {'returncode': 1 if a[1] == 'start' else 0, 'stdout': 'remote verified abc\n'})
        self.assertEqual(c.execute('courses')['status'], 'RUN_FAILED')

    def test_enable_requires_a_verified_push(self):
        c = self.control
        c.installed_target, c.drift, c.last_verified = lambda: 'courses', lambda _: [], lambda: None
        c.run = lambda *a, **k: self.fail('must not touch systemd')
        with self.assertRaisesRegex(RuntimeError, 'run_before_enable'):
            c.enable('courses')

    def test_rollback_refuses_foreign_unit(self):
        c = self.control
        with tempfile.TemporaryDirectory() as temporary:
            c.SYSTEM = Path(temporary)
            (c.SYSTEM / c.SERVICE).write_text('[Unit]\nDescription=someone else\n')
            (c.SYSTEM / c.TIMER).write_text('[Unit]\nDescription=P4 IMAP daily backup after early and full runs\n')
            c.run = lambda *a, **k: self.fail('must not touch systemd before checking every unit')
            c.show = lambda *a: {'ActiveState': 'inactive'}
            with self.assertRaisesRegex(RuntimeError, 'foreign_unit'):
                c.rollback('courses')
            self.assertTrue((c.SYSTEM / c.SERVICE).exists() and (c.SYSTEM / c.TIMER).exists())


class Jc106(unittest.TestCase):
    def setUp(self):
        self.jc = load(HERE.parent / 'imap-monitor/jc106.py', 'ops41_jc106', INSPECT={}, OLD={}, NEW={}, ASSETS={},
                       ARCHIVE=b'', ACTION='inspect', POINT='jc106-v1')
        self.calls = []
        self.jc.run = lambda *a, **k: self.calls.append(a[1:]) or ''
        self.jc.time = type('T', (), {'monotonic': staticmethod(iter(range(0, 10000, 100)).__next__), 'sleep': staticmethod(lambda _: None)})

    def test_any_quiesce_failure_puts_timers_back(self):
        def run(*a, **k):
            self.calls.append(a[1:])
            if a[1] == 'stop':
                raise RuntimeError('command_failed')
        self.jc.run = run
        with self.assertRaisesRegex(RuntimeError, 'command_failed'):
            self.jc.quiesce()
        self.assertEqual(self.calls[-1], ('start', *self.jc.TIMERS))

    def test_busy_poll_puts_timers_back(self):
        self.jc.show = lambda unit, prop: '42'
        with self.assertRaises(self.jc.Busy):
            self.jc.quiesce()
        self.assertEqual([c[0] for c in self.calls], ['stop', 'start'])
        self.assertEqual(self.calls[1][1:], tuple(self.jc.TIMERS))

    def test_running_publisher_means_retry_before_anything_stops(self):
        self.jc.check_units, self.jc.tree, self.jc.pointer = lambda: None, lambda _: None, lambda: 'old'
        self.jc.timer_facts = lambda: {t: {'ActiveState': 'active', 'UnitFileState': 'enabled'} for t in self.jc.TIMERS}
        self.jc.compat = lambda *_: None
        self.jc.show = lambda unit, prop: '7' if (unit, prop) == ('jcv-imap.service', 'MainPID') else '0'
        with tempfile.TemporaryDirectory() as temporary:
            self.jc.ROOT = Path(temporary)
            with self.assertRaisesRegex(self.jc.Busy, 'producer_running:jcv-imap.service'):
                self.jc.switch()
        self.assertEqual(self.calls, [])

    def failing_reader(self, current):
        self.jc.pointer = lambda: current
        self.jc.show = lambda unit, prop: 'failed' if prop == 'ActiveState' else '0'
        with tempfile.TemporaryDirectory() as temporary:
            self.jc.ROOT, self.jc.SOCKET = Path(temporary), Path(temporary) / 'sock'
            with self.assertRaisesRegex(RuntimeError, 'reader_not_ready'):
                self.jc.move(current)

    def test_reader_failure_on_current_release_restores_reader_and_timers(self):
        self.failing_reader('old')
        self.assertEqual(self.calls[-2:], [('start', self.jc.READER), ('start', *self.jc.TIMERS)])

    def test_reader_failure_on_new_release_stays_for_rollback(self):
        self.failing_reader('new')
        self.assertNotIn(('start', *self.jc.TIMERS), self.calls)

    def test_transient_reader_unavailable_is_polled_again(self):
        stamp = '2099-01-01T00:00:00.000Z'
        states = iter([['reader-unavailable'], ['reader-unavailable'], [], []])
        self.jc.state_report = lambda: {str(self.jc.STATE): {'active': next(states)}, 'heartbeat': {'checkedAt': stamp}}
        self.assertFalse(self.jc.poll_once('new')['readerUnavailable'])
        self.jc.state_report = lambda: {str(self.jc.STATE): {'active': ['reader-unavailable']}, 'heartbeat': {'checkedAt': stamp}}
        with self.assertRaisesRegex(RuntimeError, 'reader_unavailable'):
            self.jc.poll_once('new')
        self.assertTrue(self.jc.poll_once('old')['readerUnavailable'])

    def test_symlinked_state_file_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary) / 's'
            base.mkdir(mode=0o700)
            self.jc.pwd = type('P', (), {'getpwnam': staticmethod(lambda _: type('U', (), {'pw_uid': os.geteuid()}))})
            secret = Path(temporary) / 'secret'
            secret.write_text('{}')
            (base / 'outbox.json').symlink_to(secret)
            with self.assertRaises(OSError):
                self.jc.outbox(base)

    def test_rollback_checks_compatibility_before_touching_services(self):
        self.jc.check_units, self.jc.pointer, self.jc.tree = lambda: None, lambda: 'new', lambda _: None

        def refuse(*_):
            raise RuntimeError('compat_failed')
        self.jc.compat = refuse
        with self.assertRaisesRegex(RuntimeError, 'compat_failed'):
            self.jc.rollback()
        self.assertEqual(self.calls, [])

    def test_switch_needs_old_pointer_and_running_timers(self):
        self.jc.check_units, self.jc.tree, self.jc.pointer = lambda: None, lambda _: None, lambda: 'new'
        with self.assertRaisesRegex(RuntimeError, 'current_is_not_f22e38ab'):
            self.jc.switch()
        self.jc.pointer = lambda: 'old'
        self.jc.timer_facts = lambda: {t: {'ActiveState': 'inactive', 'UnitFileState': 'enabled'} for t in self.jc.TIMERS}
        with self.assertRaisesRegex(RuntimeError, 'timers_not_running_before'):
            self.jc.switch()
        self.assertEqual(self.calls, [])

    def test_lost_or_rewritten_event_is_detected(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            self.jc.STATE, self.jc.HEARTBEAT, point = base / 'a', base / 'b', base / 'p'
            for d in (self.jc.STATE, self.jc.HEARTBEAT, point):
                d.mkdir(mode=0o700)
            self.jc.outbox = lambda d: ((d / 'outbox.json').read_bytes(), json.loads((d / 'outbox.json').read_bytes()))
            event = {'id': '1', 'type': 'consecutive-stops', 'text': '原文', 'createdAt': 't', 'firstAttemptId': 'x', 'state': 'disabled'}
            for d in (self.jc.STATE, self.jc.HEARTBEAT):
                (d / 'outbox.json').write_text(json.dumps({'outbox': [{**event, 'stopObservation': {}}]}))
                (point / (d.name + '.outbox.json')).write_text(json.dumps({'outbox': [event]}))
            self.assertTrue(self.jc.retained(point))
            (self.jc.STATE / 'outbox.json').write_text(json.dumps({'outbox': [{**event, 'text': '改寫'}]}))
            with self.assertRaisesRegex(RuntimeError, 'event_lost_or_rewritten'):
                self.jc.retained(point)


class Remote(unittest.TestCase):
    def test_cli_refuses_missing_inbox_before_git(self):
        check = load(HERE / 'check-remote.py', 'ops41_check')
        with tempfile.TemporaryDirectory() as temporary, patch.object(check, 'git') as git:
            output = io.StringIO()
            with contextlib.redirect_stderr(output), self.assertRaises(SystemExit) as error:
                check.main(['--target', 'courses', '--inbox', str(Path(temporary) / 'missing')])
            self.assertEqual(error.exception.code, 2)
            self.assertIn('inbox directory not found', output.getvalue())
            git.assert_not_called()

    def test_check_remote_passes_and_detects_difference(self):
        check = load(HERE / 'check-remote.py', 'ops41_check')
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo, inbox = base / 'repo', base / 'inbox'
            day = repo / 'daily/2026-11-24/20261124-2240-531138f3'
            day.mkdir(parents=True)
            rows = {'status': {}, 'packet': {}, 'release': {}, 'latest': {'marketTradeDate': '2026-11-24', 'releaseId': day.name}}
            for name, value in rows.items():
                (day / (name + '.json')).write_text(json.dumps(value))
            (day / 'SHA256SUMS').write_text(''.join(f'{h}  {n}\n' for n, h in check.tree(day).items()))
            for root in (repo / 'ledger', inbox):
                (root / 'batch-x').mkdir(parents=True)
                (root / 'batch-x/manifest.json').write_text('{}')
            env = {**os.environ, 'GIT_CONFIG_GLOBAL': '/dev/null'}

            def commit(author):
                subprocess.run(['git', '-c', 'user.name=' + author, '-c', 'user.email=a@b', 'commit', '-q', '--allow-empty', '-m',
                                'data(imap): backup 2026-11-24 release ' + day.name], cwd=repo, check=True, env=env)
            for argv in (['init', '-q', '-b', 'data/imap-daily'], ['add', '-A']):
                subprocess.run(['git', *argv], cwd=repo, check=True, env=env)
            commit('qw2811569')
            # 只有開發機做過的備份：不能當成正式機驗收過。
            self.assertEqual(check.check('file://' + str(repo), inbox)['status'], 'WAIT_PRODUCTION_DAILY')
            subprocess.run(['git', 'clone', '-q', '--bare', str(repo), str(base / 'previous')], check=True, env=env)
            commit('jcv-imap-backup')
            self.assertEqual(check.check('file://' + str(repo), inbox, 'file://' + str(base / 'previous'))['status'], 'PASS')

            def check_cli():
                output = io.StringIO()
                with patch.dict(check.REPOS, courses=repo.as_uri()), contextlib.redirect_stdout(output):
                    code = check.main(['--target', 'courses', '--inbox', str(inbox)])
                return code, json.loads(output.getvalue())

            code, result = check_cli()
            self.assertEqual((code, result['status'], result['ledgerBatches']), (0, 'PASS', 1))
            (repo / 'daily/2026-11-25').mkdir()
            (repo / 'daily/2026-11-25/lost.json').write_text('{}')
            subprocess.run(['git', 'clone', '-q', str(repo), str(base / 'ahead')], check=True, env=env)
            (base / 'ahead/daily/2026-11-25').mkdir()
            (base / 'ahead/daily/2026-11-25/only-old.json').write_text('{}')
            subprocess.run(['git', 'add', '-A'], cwd=base / 'ahead', check=True, env=env)
            subprocess.run(['git', '-c', 'user.name=x', '-c', 'user.email=a@b', 'commit', '-q', '-m', 'dev'], cwd=base / 'ahead', check=True, env=env)
            shutil.rmtree(repo / 'daily/2026-11-25')
            lost = check.check('file://' + str(repo), inbox, 'file://' + str(base / 'ahead'))
            self.assertEqual((lost['problems'], lost['historyMissing']), (['history'], ['daily/2026-11-25/only-old.json']))
            # 正式機最後一次 commit 之後才出現的批次只算待備份；之前的漏了才算失敗。
            (inbox / 'batch-20990101T001500+0800-aaaaaaaa').mkdir()
            result = check.check('file://' + str(repo), inbox)
            self.assertEqual((result['status'], result['inboxBatchesPending']), ('PASS', ['batch-20990101T001500+0800-aaaaaaaa']))
            (inbox / 'batch-20200101T001500+0800-aaaaaaaa').mkdir()
            self.assertEqual(check.check('file://' + str(repo), inbox)['inboxBatchesMissing'], ['batch-20200101T001500+0800-aaaaaaaa'])
            (inbox / 'batch-20200101T001500+0800-aaaaaaaa').rmdir()
            (inbox / 'batch-x/manifest.json').write_text('{"changed":1}')
            (inbox / 'batch-y').mkdir()
            code, result = check_cli()
            self.assertEqual((code, result['status'], result['inboxBatchesDiffer'], result['inboxBatchesMissing']),
                             (1, 'FAIL', ['batch-x'], ['batch-y']))


class History(unittest.TestCase):
    def test_new_then_rerun_then_merge_after_rollback(self):
        history = load(HERE / 'sync-history.py', 'ops41_history')
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            env = {**os.environ, 'GIT_CONFIG_GLOBAL': '/dev/null'}

            def git(*argv, cwd=None):
                return subprocess.run(['git', '-c', 'user.name=x', '-c', 'user.email=a@b', *argv], cwd=cwd, check=True,
                                      capture_output=True, text=True, env=env).stdout.strip()

            def commit(url, path, content):
                work = base / 'work'
                git('clone', '-q', '--branch', history.BRANCH, url, str(work))
                (work / path).parent.mkdir(parents=True, exist_ok=True)
                (work / path).write_text(content)
                git('add', '-A', cwd=work)
                git('commit', '-q', '-m', path, cwd=work)
                git('push', '-q', 'origin', 'HEAD:' + history.BRANCH, cwd=work)
                shutil.rmtree(work)
            seed, old, new = base / 'seed', 'file://' + str(base / 'old.git'), 'file://' + str(base / 'new.git')
            git('init', '-q', '-b', history.BRANCH, str(seed))
            (seed / 'a').write_text('a')
            git('add', '-A', cwd=seed)
            git('commit', '-q', '-m', 'seed', cwd=seed)
            git('clone', '-q', '--bare', str(seed), str(base / 'old.git'))
            git('init', '-q', '--bare', '-b', history.BRANCH, str(base / 'new.git'))
            first = history.sync(old, new)
            self.assertEqual((first['status'], first['source']), ('PUSHED_NEW', first['remote']))
            self.assertEqual(history.sync(old, new)['status'], 'ALREADY')
            # 回退後重來：兩邊各有對方沒有的 commit，同名檔以新 repo 為準。
            lines = ['l%d' % i for i in range(40)]
            commit(new, 'daily/same.json', '\n'.join(['new'] + lines))
            commit(new, 'ledger/batch', 'prod')
            commit(old, 'daily/same.json', '\n'.join(lines + ['old']))
            commit(old, 'daily/only-old.json', 'dev')
            self.assertEqual(history.sync(old, new)['status'], 'MERGED')
            show = lambda path: git('show', history.BRANCH + ':' + path, cwd=base / 'new.git')
            self.assertEqual((show('daily/only-old.json'), show('ledger/batch')), ('dev', 'prod'))
            self.assertEqual(show('daily/same.json'), '\n'.join(['new'] + lines))
            self.assertEqual(history.sync(old, new)['status'], 'ALREADY')


if __name__ == '__main__':
    unittest.main()
