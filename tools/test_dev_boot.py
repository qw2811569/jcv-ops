#!/usr/bin/env python3
"""硬體／排程／Assistant 未恢復時，開機自檢不能誤報成功。"""
import copy
import importlib.util
from pathlib import Path
import unittest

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


if __name__ == '__main__':
    unittest.main()
