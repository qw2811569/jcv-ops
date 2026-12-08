#!/usr/bin/env python3
"""硬體／排程／Assistant 未恢復時，開機自檢不能誤報成功。"""
import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

spec = importlib.util.spec_from_file_location('dev_boot', Path(__file__).with_name('dev-boot.py'))
boot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boot)


class BootChecks(unittest.TestCase):
    def setUp(self):
        self.before = {'bootId': 'before', 'terminals': [{'address': 't2d', 'role': 'coordinator'}]}
        self.current = {'bootId': 'after', 'cpus': 16, 'memoryGiB': 23.4,
                        'instanceId': '8145180930410995598', 'machineType': 'e2-custom-16-24576',
                        'serviceAccount': boot.SA, 'linger': 'yes', 'context': {'status': 'PASS'},
                        'enabledUnits': {'jcv-ci-wake.timer': 'enabled'},
                        'activeTimers': {'jcv-ci-wake.timer': 'active'}, 'schedulerRunning': True,
                        'terminals': [{'address': 't2d', 'role': 'coordinator', 'state': 'live',
                                       'resumeLogExists': True, 'agentRunning': True}]}

    def fails(self, value):
        self.assertTrue(any(not row['pass'] for row in boot.evaluate(self.before, value)))

    def test_expected_native_state_passes(self):
        self.assertTrue(all(row['pass'] for row in boot.evaluate(self.before, self.current)))

    def test_old_boot_or_hardware_or_wrong_sa_cannot_pass(self):
        for key, value in [('bootId', 'before'), ('cpus', 12), ('memoryGiB', 31.3),
                           ('instanceId', 'other-vm'), ('machineType', 'e2-custom-12-32768'),
                           ('serviceAccount', ''), ('linger', 'no')]:
            with self.subTest(key=key):
                current = copy.deepcopy(self.current)
                current[key] = value
                self.fails(current)

    def test_disabled_or_lost_timer_cannot_pass(self):
        for key, value in [('enabledUnits', 'disabled'), ('activeTimers', 'inactive')]:
            current = copy.deepcopy(self.current)
            current[key]['jcv-ci-wake.timer'] = value
            self.fails(current)

    def test_shell_only_or_lost_assistant_cannot_pass(self):
        for change in ('shell', 'missing', 'scheduler'):
            current = copy.deepcopy(self.current)
            if change == 'shell':
                current['terminals'][0]['agentRunning'] = False
            elif change == 'missing':
                current['terminals'] = []
            else:
                current['schedulerRunning'] = False
            self.fails(current)

    def test_metadata_404_is_information_and_keeps_other_checks(self):
        error = urllib.error.HTTPError('http://metadata/identity', 404, 'Not Found', {}, None)
        with mock.patch.object(boot, 'metadata', side_effect=error):
            self.assertIsNone(boot.service_account())
        current = copy.deepcopy(self.current)
        current.update(cpus=12, memoryGiB=31.3, machineType='e2-custom-12-32768', serviceAccount=None)
        rows = boot.evaluate(self.before, current)
        account = next(row for row in rows if row['name'] == 'metadata 帳號')
        self.assertEqual(account['status'], 'INFO')
        status = boot.result_status(rows, current)
        self.assertEqual(status, {'status': 'RECOVERED_TARGET_PENDING', 'recoveryStatus': 'PASS',
                                  'resizeStatus': 'NOT_APPLIED'})

    def test_metadata_failures_other_than_404_still_fail(self):
        error = urllib.error.HTTPError('http://metadata/identity', 403, 'Forbidden', {}, None)
        with mock.patch.object(boot, 'metadata', side_effect=error):
            with self.assertRaises(urllib.error.HTTPError):
                boot.service_account()

    def test_missing_sa_never_means_target_applied(self):
        current = copy.deepcopy(self.current)
        current['serviceAccount'] = None
        self.assertEqual(boot.result_status(boot.evaluate(self.before, current), current)['resizeStatus'], 'NOT_APPLIED')

    def test_deprecated_cli_refuses_by_default(self):
        self.assertTrue(boot.DEPRECATED)
        with tempfile.TemporaryDirectory() as directory:
            missing_root = Path(directory) / 'should-not-create'
            result = subprocess.run(
                [sys.executable, '-B', str(Path(__file__).with_name('dev-boot.py')),
                 'check', '--root', str(missing_root)],
                capture_output=True, text=True, check=False, timeout=10,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn('DEPRECATED', result.stderr)
            self.assertFalse(missing_root.exists())


class QuotaPreflight(unittest.TestCase):
    def check_quota(self, global_limit, regional_limit, global_usage=12):
        source = (Path(__file__).resolve().parents[1] / 'maintenance/app26-cloudshell.sh').read_text()
        marker = 'python3 - "$APP26_DIR/global-quota.json" "$APP26_DIR/region-quota.json" <<\'PY\'\n'
        code = source.split(marker, 1)[1].split('\nPY\n', 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for name, metric, limit, usage in [('global', 'CPUS_ALL_REGIONS', global_limit, global_usage),
                                              ('region', 'CPUS', regional_limit, 12)]:
                path = Path(directory) / (name + '.json')
                rows = [] if limit is None else [{'metric': metric, 'limit': limit, 'usage': usage}]
                path.write_text(json.dumps({'quotas': rows}))
                paths.append(str(path))
            return subprocess.run([sys.executable, '-c', code, *paths], capture_output=True, text=True)

    def test_both_limits_and_concurrent_usage_are_required(self):
        for global_limit, region_limit, usage, expected in [(24, 32, 12, 0), (12, 32, 12, 1),
                                                           (24, 12, 12, 1), (32, 32, 30, 1),
                                                           (None, 32, 12, 1)]:
            with self.subTest(global_limit=global_limit, region_limit=region_limit, usage=usage):
                self.assertEqual(self.check_quota(global_limit, region_limit, usage).returncode, expected)

    def test_deadline_must_be_explicit_future_and_with_timezone(self):
        script = Path(__file__).resolve().parents[1] / 'maintenance/app26-cloudshell.sh'
        for args in [[], ['--deadline', '2000-01-01T00:00:00+08:00'], ['--deadline', '2099-01-01T00:00:00']]:
            with self.subTest(args=args):
                result = subprocess.run(['bash', str(script), *args, '--preflight-only'],
                                        capture_output=True, text=True, timeout=5)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('--deadline', result.stderr)


class RescueFailure(unittest.TestCase):
    source = (Path(__file__).resolve().parents[1] / 'maintenance/app26-cloudshell.sh').read_text()

    def test_rescue_must_not_hide_failed_start_or_wait(self):
        body = self.source.split('rescue() (', 1)[1].split('\n)\nexport -f', 1)[0]
        for failure in ('start', 'wait', 'state', 'none'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                prefix = r'''
set -uo pipefail
APP26_VM=fixture APP26_OLD=fixture FAKE_STATE=TERMINATED
flock() { return 0; }
state() { echo "$FAKE_STATE"; }
cloud() {
    case "$*" in
        *' start '*)
            [[ "$FAILURE" != start ]] || return 1
            [[ "$FAILURE" == state ]] || FAKE_STATE=RUNNING;;
    esac
    return 0
}
wait_state() { [[ "$FAILURE" != wait ]]; }
'''
                env = dict(os.environ, APP26_DIR=directory, FAILURE=failure)
                result = subprocess.run(['bash', '-c', prefix + '\nrescue() (' + body + '\n)\nrescue'],
                                        env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0 if failure == 'none' else 1, result.stdout + result.stderr)

    def test_finish_keeps_watchdog_when_recovery_fails(self):
        body = self.source.split('finish() {', 1)[1].split('\n}\ntrap finish', 1)[0]
        prefix = r'''
APP26_DIR=/fixture APP26_WATCHDOG=fixture
rescue() { return 1; }
state() { echo TERMINATED; }
touch() { echo BAD_COMPLETE; }
kill() { echo BAD_KILL; }
'''
        result = subprocess.run(['bash', '-c', prefix + '\nfinish() {' + body + '\n}\ntrap finish EXIT\nexit 7'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 7)
        self.assertNotIn('BAD_COMPLETE', result.stdout)
        self.assertNotIn('BAD_KILL', result.stdout)

    def test_watchdog_retries_failed_recovery(self):
        body = self.source.split("nohup bash -c '", 1)[1].split('\n    </dev/null', 1)[0].rsplit("'", 1)[0]
        prefix = r'''
APP26_DIR=/fixture COUNT=0
sleep() { echo SLEEP:$1; }
rescue() { COUNT=$((COUNT+1)); echo RESCUE:$COUNT; [[ $COUNT -ge 2 ]]; }
touch() { echo COMPLETE; }
'''
        result = subprocess.run(['bash', '-c', prefix + '\n' + body], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('RESCUE:2', result.stdout)
        self.assertIn('SLEEP:60', result.stdout)


if __name__ == '__main__':
    unittest.main()
