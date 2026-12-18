#!/usr/bin/env python3
"""用暫存 Git repo 測試 PR 祖先檢查，不連 GitHub。"""
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().with_name('check-up-to-date.sh')


def git(repo, *args):
    return subprocess.check_output(
        ['git', '-C', str(repo), '-c', 'core.hooksPath=/dev/null',
         '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
         '-c', 'commit.gpgsign=false', *args],
        text=True, stderr=subprocess.PIPE).strip()


class CheckUpToDate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.origin = root / 'origin'
        self.checkout = root / 'checkout'
        git(root, 'init', '-q', '-b', 'main', str(self.origin))
        self.old_base = self.commit(self.origin, 'old base')
        git(root, 'clone', '-q', str(self.origin), str(self.checkout))
        git(self.checkout, 'checkout', '-qb', 'pr')
        self.pr = self.commit(self.checkout, 'PR commit')
        self.latest_base = self.commit(self.origin, 'advanced base')

    def commit(self, repo, message):
        git(repo, 'commit', '-q', '--allow-empty', '-m', message)
        return git(repo, 'rev-parse', 'HEAD')

    def check(self, head_sha):
        return subprocess.run(['bash', str(SCRIPT), 'main', head_sha],
                              cwd=self.checkout, capture_output=True, text=True)

    def merge_latest_base(self):
        git(self.checkout, 'fetch', 'origin', 'main')
        git(self.checkout, 'merge', '--no-edit', 'origin/main')
        return git(self.checkout, 'rev-parse', 'HEAD')

    def test_pr_includes_latest_base(self):
        self.merge_latest_base()
        pr_head = self.commit(self.checkout, 'another PR commit')
        result = self.check(pr_head)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_stale_pr_fails_even_with_stale_origin_main(self):
        self.assertEqual(git(self.checkout, 'rev-parse', 'origin/main'), self.old_base)
        result = self.check(self.pr)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('PR 沒跟上 main，請先 gh pr update-branch', result.stderr)
        self.assertEqual(git(self.checkout, 'rev-parse', 'origin/main'), self.latest_base)

    def test_synthetic_merge_checkout_does_not_hide_stale_pr(self):
        self.merge_latest_base()
        result = self.check(self.pr)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('PR 沒跟上 main', result.stderr)

    def test_head_equals_latest_base(self):
        result = self.check(self.latest_base)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_head_sha_fails(self):
        result = self.check('')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('PR head SHA 缺漏', result.stderr)


if __name__ == '__main__':
    unittest.main(verbosity=2)
