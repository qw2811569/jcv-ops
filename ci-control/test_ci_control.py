#!/usr/bin/env python3
"""離線執行原始函式；不匯入會載現役路徑或開 serial 的維運入口。"""
import ast
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import types
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

ROOT = pathlib.Path(__file__).resolve().parent
WAKES = [ROOT / 'wake.py', ROOT / 'p4-wake.py'] + sorted(
    (ROOT / 'per-repo-20261017-g1').glob('*-wake.py'))
GUESTS = [ROOT / 'guest-control.py', ROOT / 'p4-guest.py'] + sorted(
    (ROOT / 'per-repo-20261017-g1').glob('*-guest.py'))
STATES = ('queued', 'in_progress', 'waiting', 'pending', 'requested')


def functions(path, names, **namespace):
    """只編譯指定函式及測試用常數，避免任何模組層的現役副作用。"""
    tree = ast.parse(path.read_text(), filename=str(path))
    selected = ast.Module(body=[node for node in tree.body
                               if isinstance(node, ast.FunctionDef) and node.name in names],
                          type_ignores=[])
    exec(compile(selected, str(path), 'exec'), namespace)
    return namespace


def labels_for(path):
    if path.name == 'wake.py':
        return ['self-hosted', 'jcv-dev', 'jcv-ci-1', 'linux-x64']
    return ['self-hosted', 'jcv-ci-1',
            'jcv-podcast' if path.name == 'p3-wake.py' else path.name[:2]]


class Demand(unittest.TestCase):
    def demand(self, path, api):
        ns = functions(path, {'demand', 'matches'}, run=api, REPO='test/repo',
                       LABELS=set(labels_for(path)) | {'linux', 'x64'})
        return ns['demand']() if path.name == 'wake.py' else ns['demand'](api)

    def test_queued_job_found_under_every_unfinished_run_status(self):
        for path in WAKES:
            for state in STATES:
                with self.subTest(path=str(path.relative_to(ROOT)), status=state):
                    def api(args):
                        url = urlsplit(args[-1])
                        query = parse_qs(url.query)
                        if url.path.endswith('/jobs'):
                            return {'jobs': [{'id': 200, 'status': 'queued',
                                              'labels': labels_for(path)}]}
                        return {'workflow_runs': [{'id': 100, 'head_sha': 'fixture',
                                                  'event': 'pull_request'}]
                                if query['status'] == [state] else []}
                    self.assertEqual([job['jobId'] for job in self.demand(path, api)], [200])

    def test_only_queued_jobs_with_matching_labels_wake(self):
        for path in WAKES:
            with self.subTest(path=str(path.relative_to(ROOT))):
                jobs = [{'id': i, 'status': state, 'labels': labels_for(path)}
                        for i, state in enumerate((*STATES, 'completed'), 1)]
                jobs += [{'id': 50, 'status': 'queued', 'labels': ['ubuntu-latest']},
                         {'id': 51, 'status': 'queued', 'labels': labels_for(path) + ['foreign']},
                         {'id': 52, 'status': 'queued', 'labels': []}]
                def api(args):
                    if '/jobs?' in args[-1]:
                        return {'jobs': jobs}
                    state = parse_qs(urlsplit(args[-1]).query)['status'][0]
                    return {'workflow_runs': [{'id': 100, 'head_sha': 'fixture', 'event': 'push'}]
                            if state == 'waiting' else []}
                self.assertEqual([job['jobId'] for job in self.demand(path, api)], [1])

    def test_run_and_job_pagination_preserved(self):
        for path in WAKES:
            with self.subTest(path=str(path.relative_to(ROOT))):
                calls = []
                def api(args):
                    url = urlsplit(args[-1])
                    query = parse_qs(url.query)
                    calls.append(args[-1])
                    page = int(query['page'][0])
                    if url.path.endswith('/runs'):
                        if query['status'] != ['pending']:
                            return {'workflow_runs': []}
                        ids = range(100) if page == 1 else [100]
                        return {'workflow_runs': [{'id': i, 'head_sha': 'fixture', 'event': 'push'}
                                                  for i in ids]}
                    if url.path.endswith('/100/jobs'):
                        if page == 1:
                            return {'jobs': [{'id': i, 'status': 'completed', 'labels': []}
                                             for i in range(100)]}
                        return {'jobs': [{'id': 200, 'status': 'queued', 'labels': labels_for(path)}]}
                    return {'jobs': []}
                self.assertEqual([job['jobId'] for job in self.demand(path, api)], [200])
                self.assertTrue(any('status=pending&per_page=100&page=2' in url for url in calls))
                self.assertTrue(any('/100/jobs?filter=latest&per_page=100&page=2' in url for url in calls))


class Cleanup(unittest.TestCase):
    def exercise(self, path, *, procs='', active=False, pid='0', stop_rc=0,
                 show_rc=0, group='/test.service', missing=False, unreadable=False):
        with tempfile.TemporaryDirectory(prefix='ci-clean-test-') as directory:
            root = pathlib.Path(directory)
            job, runner, cgroup = root / 'job', root / 'runner', root / 'cgroup'
            job.mkdir()
            runner.mkdir()
            (job / 'keep').write_text('scratch fixture')
            # 只建立虛構測試檔，沒有讀取現役憑證。
            (runner / '.credentials').touch()
            procs_file = cgroup / 'test.service/cgroup.procs'
            procs_file.parent.mkdir(parents=True)
            if not missing:
                procs_file.write_text(procs)

            def fake_path(value):
                value = str(value)
                if value.startswith('/sys/fs/cgroup'):
                    return cgroup / value.removeprefix('/sys/fs/cgroup').lstrip('/')
                raise AssertionError('unexpected path: ' + value)

            def call(args, **kwargs):
                if args[:2] == ['systemctl', 'stop']:
                    return subprocess.CompletedProcess(args, stop_rc, '', '')
                if args[:2] == ['systemctl', 'show']:
                    field = args[args.index('-p') + 1]
                    return subprocess.CompletedProcess(args, show_rc,
                                                       {'MainPID': pid, 'ControlGroup': group}[field], '')
                # P1 的非必要 git-cache sweep 也只能走假呼叫。
                if args[-1] == 'sweep':
                    return subprocess.CompletedProcess(args, 0, '', '')
                raise AssertionError('unexpected command: ' + repr(args))

            ns = functions(path, {'clean'}, call=call, active=lambda: active,
                           pathlib=types.SimpleNamespace(Path=fake_path), JOB=job, RUNNER=runner,
                           SERVICE='fixture.service', os=types.SimpleNamespace(chown=mock.Mock()),
                           shutil=shutil, time=time, uid=123, gid=123,
                           ACCOUNT=types.SimpleNamespace(pw_uid=123, pw_gid=123),
                           receipt=mock.Mock(), snapshot=lambda: {})
            original_read = pathlib.Path.read_text
            original_stat = pathlib.Path.stat
            def stat(target, *args, **kwargs):
                result = original_stat(target, *args, **kwargs)
                if target == job:
                    fields = list(result)
                    fields[4] = 0
                    return os.stat_result(fields)
                return result

            def read_text(target, *args, **kwargs):
                if unreadable and target == procs_file:
                    raise PermissionError('fixture cgroup unreadable')
                return original_read(target, *args, **kwargs)

            with mock.patch.object(pathlib.Path, 'read_text', read_text), \
                    mock.patch.object(pathlib.Path, 'stat', stat):
                try:
                    ns['clean']()
                except (RuntimeError, OSError):
                    self.assertTrue((job / 'keep').exists())
                    self.assertTrue((runner / '.credentials').exists())
                    return False
            self.assertFalse((job / 'keep').exists())
            self.assertFalse((runner / '.credentials').exists())
            self.assertTrue((job / 'work').is_dir())
            return True

    def test_residual_cgroup_process_blocks_all_cleanup(self):
        for path in GUESTS:
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertFalse(self.exercise(path, procs='4321\n'))

    def test_empty_or_removed_cgroup_allows_cleanup(self):
        for path in GUESTS:
            for options in ({}, {'group': ''}, {'missing': True}):
                with self.subTest(path=str(path.relative_to(ROOT)), options=options):
                    self.assertTrue(self.exercise(path, **options))

    def test_active_or_main_pid_blocks_cleanup(self):
        for path in GUESTS:
            for options in ({'active': True}, {'pid': '4321'}):
                with self.subTest(path=str(path.relative_to(ROOT)), options=options):
                    self.assertFalse(self.exercise(path, **options))

    def test_unreadable_cgroup_blocks_cleanup(self):
        for path in GUESTS:
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertFalse(self.exercise(path, unreadable=True))

    def test_failed_stop_or_query_blocks_new_guards(self):
        for path in GUESTS[:2]:
            for options in ({'stop_rc': 1}, {'show_rc': 1}):
                with self.subTest(path=path.name, options=options):
                    self.assertFalse(self.exercise(path, **options))


if __name__ == '__main__':
    unittest.main(verbosity=2)
