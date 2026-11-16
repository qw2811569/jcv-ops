"""Offline parameter contract tests. All package hashes below are synthetic."""
import unittest
from release_plan import LEGACY_BASE, PRE_ENTRY_FIX_SOURCE, RETIRED_LEDGER, allowed_actions, validate_profile


class OrderedReleasePlan(unittest.TestCase):
    def plan(self):
        return {'schema': 'imap.ops11-ordered-release-plan/v1',
                'c09': {'candidateSha256': 'c' * 64, 'manifestSha256': 'a' * 64,
                        'baselineSha256': LEGACY_BASE, 'rollbackSha256': LEGACY_BASE,
                        'restorePoint': '/opt/jcv-imap/backups/ops11-c09-before-synthetic',
                        'deploymentDate': '2026-11-17', 'ledgerEnabled': False},
                'ledger': {'candidateSha256': 'd' * 64, 'manifestSha256': 'b' * 64,
                           'baselineSha256': 'c' * 64, 'rollbackSha256': 'c' * 64,
                           'restorePoint': '/opt/jcv-imap/backups/ops11-ledger-after-c09-synthetic',
                           'deploymentDate': '2026-11-18', 'ledgerEnabled': True,
                           'lineageBaseCommit': PRE_ENTRY_FIX_SOURCE,
                           'sourceCommit': 'e' * 40, 'entrypointFixCommit': 'f' * 40}}

    def test_c09_does_not_wait_for_ledger_package(self):
        plan = self.plan()
        plan['ledger'] = {}
        self.assertFalse(validate_profile(plan, 'c09')['ledgerEnabled'])
        self.assertNotIn('daily', allowed_actions('c09'))

    def test_ledger_uses_c09_as_baseline_and_rollback(self):
        release = validate_profile(self.plan(), 'ledger')
        self.assertEqual(release['rollbackSha256'], 'c' * 64)
        self.assertIn('daily', allowed_actions('ledger'))

    def test_ledger_cannot_fall_back_to_legacy_base(self):
        for key in ['baselineSha256', 'rollbackSha256']:
            plan = self.plan()
            plan['ledger'][key] = LEGACY_BASE
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_profile(plan, 'ledger')

    def test_ledger_needs_fresh_post_c09_restore_point(self):
        plan = self.plan()
        plan['ledger']['restorePoint'] = plan['c09']['restorePoint']
        with self.assertRaisesRegex(ValueError, 'fresh_post_c09'):
            validate_profile(plan, 'ledger')

    def test_missing_package_sha_and_retired_bundle_are_rejected(self):
        for value in [None, '', '0' * 64, RETIRED_LEDGER]:
            plan = self.plan()
            plan['ledger']['candidateSha256'] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_profile(plan, 'ledger')

    def test_ledger_waits_for_jc58_commit(self):
        for key, value in [('entrypointFixCommit', None), ('sourceCommit', PRE_ENTRY_FIX_SOURCE)]:
            plan = self.plan()
            plan['ledger'][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_profile(plan, 'ledger')

    def test_c09_cannot_enable_ledger(self):
        plan = self.plan()
        plan['c09']['ledgerEnabled'] = True
        with self.assertRaisesRegex(ValueError, 'must_not_enable'):
            validate_profile(plan, 'c09')


if __name__ == '__main__':
    unittest.main(verbosity=2)
