#!/usr/bin/env python3
"""公開前的 lane 邊界測試；所有雲端、GitHub、serial 都是隔離替身。"""
import datetime
import hashlib
import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
import warnings
from unittest import mock

from test_ci_control import functions

ROOT = pathlib.Path(os.environ.get('CI_CONTROL_TEST_ROOT', pathlib.Path(__file__).resolve().parent))
DISABLED = [ROOT / 'p4-wake.py', ROOT / 'per-repo-20261017-g1/p3-wake.py',
            ROOT / 'per-repo-20261017-g1/p4-wake.py']
WRAPPERS = [ROOT / 'p4-register.sh', ROOT / 'per-repo-20261017-g1/p3-register.sh',
            ROOT / 'per-repo-20261017-g1/p4-register.sh']


def load(path):
    spec = importlib.util.spec_from_file_location('isolated_' + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DisabledLanes(unittest.TestCase):
    def test_all_events_and_labels_cannot_create_demand(self):
        for path in DISABLED:
            module = load(path)
            for event in ('push', 'pull_request', 'pull_request_target', 'workflow_run', 'workflow_dispatch'):
                for state in ('queued', 'in_progress', 'pending', 'waiting', 'requested'):
                    with self.subTest(path=str(path), event=event, state=state):
                        # Fork 身分、事件、ref、P1 標籤即使偽造也不能打開 lane。
                        job = {'id': 200, 'status': 'queued', 'labels': list(module.LABELS)}
                        api = mock.Mock(side_effect=lambda args: {'jobs': [job]} if '/jobs?' in args[-1]
                            else {'workflow_runs': [{'id': 100, 'head_sha': 'fork-head', 'event': event,
                                'status': state, 'head_repository': {'fork': True},
                                'head_branch': 'main', 'actor': {'login': 'qw2811569'}}]})
                        self.assertEqual(module.demand(api), [])
                        api.assert_not_called()
                        self.assertFalse(module.matches(job))
                        self.assertFalse(module.matches({**job, 'labels': ['self-hosted', 'jcv-dev']}))

    def test_direct_admission_and_serial_cannot_mint_or_register(self):
        for path in DISABLED:
            with self.subTest(path=str(path)), tempfile.TemporaryDirectory() as directory:
                module = load(path)
                module.BASE = pathlib.Path(directory)
                wake = types.SimpleNamespace(run=mock.Mock(), serial=mock.Mock(), log=mock.Mock())
                jobs = [{'repo': module.REPO, 'event': 'pull_request', 'head_repository': {'fork': True}}]
                with mock.patch.object(module, 'serial', return_value={'active': False}) as serial:
                    if path == ROOT / 'p4-wake.py':
                        self.assertFalse(module.admit(wake, jobs, [], False, False, 1))
                        self.assertFalse(module.guarded_admit(wake, jobs, [], False, False, 1))
                    else:
                        self.assertIsNone(module.admit(wake, jobs, 1))
                    self.assertEqual(module.guarded_demand(wake), [])
                    serial.assert_not_called()
                    wake.run.assert_not_called()
                    wake.serial.assert_not_called()
                with mock.patch('subprocess.Popen') as transport:
                    with self.assertRaisesRegex(RuntimeError, 'disabled'):
                        module.serial(wake, 'register', 'synthetic-test-input')
                    transport.assert_not_called()
                self.assertEqual(list(pathlib.Path(directory).iterdir()), [])

    def test_host_wrapper_copies_refuse_before_reading_stdin_or_running_config(self):
        for path in WRAPPERS:
            with self.subTest(path=str(path)):
                # 只測 host 副本，不是 guest 部署。stdin 不關閉，若讀 token 就 timeout。
                process = subprocess.Popen(['bash', str(path)], stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                try:
                    process.wait(timeout=2)
                    self.assertEqual(process.returncode, 2)
                    self.assertIn(b'disabled', process.stderr.read())
                    self.assertEqual(process.stdout.read(), b'')
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
                    process.stdin.close()
                    process.stdout.close()
                    process.stderr.close()


class ControllerBoundary(unittest.TestCase):
    def exercise(self, p1, vm_status):
        with tempfile.TemporaryDirectory() as directory:
            base = pathlib.Path(directory)
            for name in ('guest-control.py', 'register-runner.sh'):
                (base / name).write_text('synthetic fixture')
            digest = hashlib.sha256(b'synthetic fixture').hexdigest()
            calls, rows, serial_calls = [], [], []
            lanes = {name: load(ROOT / 'per-repo-20261017-g1' / (name + '-wake.py'))
                     for name in ('p3', 'p4')}
            for module in lanes.values():
                module.BASE = base
                # 若舊碼呼叫 serial，隔離替身不會碰任何 VM。
                module.serial = mock.Mock(return_value={'active': False})
            lanes['p2'] = types.SimpleNamespace(guarded_demand=lambda wake: [], admit=lambda *args: None)

            def run(args):
                calls.append(args)
                endpoint = args[-1]
                if args[0] == 'gcloud':
                    if 'start' in args:
                        return {'name': 'fake-start'}
                    return {'id': '955611109486997079', 'status': vm_status,
                            'machineType': 'zones/test/machineTypes/t2d-standard-8',
                            'lastStartTimestamp': '2020-01-01T00:00:00+00:00'}
                if 'registration-token' in endpoint:
                    return {'token': 'synthetic-test-input'}
                if '/actions/runners?' in endpoint:
                    return {'runners': []}
                if '/jobs?' in endpoint:
                    return {'jobs': [{'id': 200, 'status': 'queued',
                        'labels': ['self-hosted', 'jcv-ci-1', 'jcv-podcast' if 'jcv-podcast' in endpoint else 'p4']}]}
                return {'workflow_runs': [{'id': 100, 'head_sha': 'fork-head', 'event': 'pull_request',
                                          'head_repository': {'fork': True}}]}

            def serial(op, token=None):
                serial_calls.append(op)
                return {'active': False, 'controlSha256': digest, 'registerWrapperSha256': digest,
                        'runnerVersion': '2.338.0', 'runnerCommit': '197ca027b90de199464dee3bb9ff198a1db60967'}

            name = '_ops8_controller_fixture'
            ns = functions(ROOT / 'wake.py', {'main'}, __name__=name, BASE=base, lanes=lanes,
                HOLD=base/'hold', WITNESS=base/'witness', run=run, log=rows.append,
                GCLOUD=['gcloud'], VM='jcv-ci-1', REPO='qw2811569/portfolio-dashboard',
                spend=lambda *args: 1, monthly_spend_warning=lambda *args: None,
                retire_budget_hold=lambda: None, demand=lambda: [{'jobId': 1}] if p1 else [],
                serial=serial, datetime=datetime, hashlib=hashlib, sys=sys, fcntl=__import__('fcntl'))
            with mock.patch.dict(sys.modules, {name: types.SimpleNamespace(**ns)}), \
                    mock.patch.object(sys, 'argv', ['wake.py']), warnings.catch_warnings():
                warnings.simplefilter('ignore', ResourceWarning)
                ns['main']()
            for module in (lanes['p3'], lanes['p4']):
                module.serial.assert_not_called()
            self.assertFalse(any('jcv-podcast' in ' '.join(cmd) or 'jcv-courses' in ' '.join(cmd) for cmd in calls))
            return calls, rows, serial_calls

    def test_fork_jobs_cannot_wake_stopped_vm_or_register_on_running_vm(self):
        for state in ('TERMINATED', 'RUNNING'):
            with self.subTest(state=state):
                calls, rows, serial = self.exercise(False, state)
                self.assertFalse(any('start' in cmd or '--method' in cmd for cmd in calls))
                self.assertEqual(serial, [])
                self.assertEqual(rows[-1]['event'], 'no-demand')

    def test_p1_still_wakes_and_registers(self):
        calls, rows, serial = self.exercise(True, 'TERMINATED')
        self.assertTrue(any('start' in cmd for cmd in calls))
        self.assertEqual(rows[-1]['event'], 'start')
        calls, rows, serial = self.exercise(True, 'RUNNING')
        self.assertTrue(any('POST' in cmd and 'portfolio-dashboard/actions/runners/registration-token' in cmd[-1]
                            for cmd in calls))
        self.assertEqual(serial, ['status', 'register'])
        self.assertEqual(rows[-1]['event'], 'registered')


if __name__ == '__main__':
    unittest.main(verbosity=2)
