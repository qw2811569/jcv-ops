#!/usr/bin/env python3
"""只用暫存 Git repo、設定與入口驗證切換／還原；不讀現役設定。"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).with_name('install-workflow-source.py')
spec = importlib.util.spec_from_file_location('workflow_source', SCRIPT)
source = importlib.util.module_from_spec(spec)
spec.loader.exec_module(source)


class WorkflowSource(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='ops13-source-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        for name in source.EXPORTS:
            dest = self.repo / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((source.ROOT / name).read_bytes())
        self.git('init', '-q')
        self.git('add', '--', *source.EXPORTS)
        self.git('commit', '-qm', 'fixture sources')
        self.config = self.root / 'config/installation.json'
        self.config.parent.mkdir()
        self.original = source.encoded({'sourceRoot': str(self.root / 'old-P2'),
                                        'ruleSha256': 'old-sha', 'keep': 'unchanged'})
        self.config.write_bytes(self.original)
        common = (self.repo / 'workflow/AGENTS.shared.md').read_text().rstrip()
        sha = source.digest(common.encode())
        self.entry = self.root / 'AGENTS.md'
        self.entry.write_text('before\n<!-- jcv-work-order:begin -->\n'
                              '<!-- generated from qw2811569/jcv-agent-bridge:workflow/AGENTS.shared.md; '
                              f'sha256={sha} -->\n{common}\n<!-- jcv-work-order:end -->\nafter\n')
        self.host = patch.object(source.socket, 'gethostname', return_value='jcv-code-dev.example')
        self.host.start()
        self.addCleanup(self.host.stop)

    def git(self, *args):
        return subprocess.check_output(
            ['git', '-c', 'core.hooksPath=/dev/null', '-C', str(self.repo), *args],
            env={**os.environ, 'GIT_AUTHOR_NAME': 'fixture', 'GIT_COMMITTER_NAME': 'fixture',
                 'GIT_AUTHOR_EMAIL': 'fixture@example.invalid', 'GIT_COMMITTER_EMAIL': 'fixture@example.invalid'},
            stderr=subprocess.PIPE)

    def install(self, apply=False, **kwargs):
        kwargs.setdefault('expected_config_sha', source.digest(self.config.read_bytes()))
        return source.install(self.repo, self.config, apply=apply, entries=[self.entry], **kwargs)

    def test_dry_run_does_not_create_release_backup_or_lock(self):
        with patch.object(source.socket, 'gethostname', return_value='mac-ci.example'):
            result = self.install()
        self.assertTrue(result['pass_'])
        self.assertFalse(result['applied'])
        self.assertEqual(list(self.config.parent.iterdir()), [self.config])
        self.assertEqual(self.config.read_bytes(), self.original)

    def test_switch_exports_committed_bytes_preserves_entries_and_works_without_worktree(self):
        before_entry = self.entry.read_bytes()
        result = self.install(apply=True)
        release = Path(result['sourceRoot'])
        self.assertEqual(json.loads(self.config.read_bytes())['keep'], 'unchanged')
        for name in source.EXPORTS:
            self.assertEqual((release / name).read_bytes(), (self.repo / name).read_bytes())
        receipt = json.loads(Path(result['receipt']).read_bytes())
        self.assertEqual(receipt['state'], 'installed')
        self.assertEqual(receipt['auditBefore']['entries'], receipt['auditAfter']['entries'])
        self.repo.rename(self.root / 'unavailable-worktree')
        self.assertTrue(source.audit(release, [self.entry], self.config)['pass'])
        self.assertEqual(self.entry.read_bytes(), before_entry)
        self.assertEqual(source.restore(result['receipt'])['restored'], False)
        self.assertTrue(source.restore(result['receipt'], apply=True)['restored'])
        self.assertEqual(self.config.read_bytes(), self.original)
        with self.assertRaisesRegex(ValueError, 'restore_concurrent_edit'):
            source.restore(result['receipt'], apply=True)

    def test_expected_sha_mismatch_refuses_before_any_install_write(self):
        with self.assertRaisesRegex(ValueError, 'expected_config_sha_mismatch'):
            self.install(apply=True, expected_config_sha='wrong')
        self.assertEqual(self.config.read_bytes(), self.original)
        self.assertFalse((self.config.parent / 'sources').exists())

    def test_uncommitted_source_and_changed_consumer_refuse(self):
        policy = self.repo / 'workflow/review-policy.md'
        policy.write_bytes(policy.read_bytes() + b'changed')
        with self.assertRaisesRegex(ValueError, 'uncommitted_source'):
            self.install(apply=True)
        policy.write_bytes((source.ROOT / 'workflow/review-policy.md').read_bytes())
        original_entry = self.entry.read_bytes()
        changed_entry = original_entry.replace('Codex 只讀審查'.encode(), b'changed')
        self.assertNotEqual(changed_entry, original_entry)
        self.entry.write_bytes(changed_entry)
        with self.assertRaisesRegex(ValueError, 'rule_audit_failed'):
            self.install(apply=True)
        self.assertEqual(self.config.read_bytes(), self.original)

    def test_existing_export_drift_refuses_to_overwrite(self):
        result = self.install(apply=True)
        source.restore(result['receipt'], apply=True)
        policy = Path(result['sourceRoot']) / 'workflow/review-policy.md'
        policy.write_bytes(b'drift')
        with self.assertRaisesRegex(ValueError, 'existing_release_drift'):
            self.install(apply=True)
        self.assertEqual(policy.read_bytes(), b'drift')
        self.assertEqual(self.config.read_bytes(), self.original)

    def test_restore_rejects_config_and_backup_drift(self):
        result = self.install(apply=True)
        installed = self.config.read_bytes()
        self.config.write_bytes(b'concurrent')
        with self.assertRaisesRegex(ValueError, 'restore_concurrent_edit'):
            source.restore(result['receipt'], apply=True)
        self.config.write_bytes(installed)
        backup = Path(json.loads(Path(result['receipt']).read_bytes())['backup'])
        backup.write_bytes(b'drift')
        with self.assertRaisesRegex(ValueError, 'backup_drift'):
            source.restore(result['receipt'], apply=True)
        self.assertEqual(self.config.read_bytes(), installed)

    def test_non_development_host_and_symlink_refuse(self):
        for hostname in ('jcv-dev', 'mac-ci.example'):
            with self.subTest(hostname=hostname), patch.object(source.socket, 'gethostname', return_value=hostname):
                with self.assertRaisesRegex(ValueError, 'development_host_required'):
                    self.install(apply=True)
                self.assertEqual(list(self.config.parent.iterdir()), [self.config])
        linked = self.root / 'linked.json'
        linked.symlink_to(self.config)
        with self.assertRaises(ValueError) as refused:
            source.install(self.repo, linked, apply=True, entries=[self.entry])
        self.assertEqual(str(refused.exception), f'symlink_refused:{linked}')
        self.assertEqual(self.config.read_bytes(), self.original)

    def test_post_switch_failure_rolls_back_and_keeps_failed_receipt(self):
        original_audit = source.audit

        def fail_readback(root, entries=None, installation=None):
            if installation is not None:
                raise ValueError('injected_readback_failure')
            return original_audit(root, entries, installation)

        with patch.object(source, 'audit', side_effect=fail_readback):
            with self.assertRaisesRegex(ValueError, 'injected_readback_failure'):
                self.install(apply=True)
        self.assertEqual(self.config.read_bytes(), self.original)
        receipts = list((self.config.parent / 'backups').glob('*/switch.json'))
        self.assertEqual(len(receipts), 1)
        self.assertEqual(json.loads(receipts[0].read_bytes())['state'], 'rolled_back')


if __name__ == '__main__':
    unittest.main(verbosity=2)
