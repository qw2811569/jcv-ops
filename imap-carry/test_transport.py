import argparse
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.module = load('ops23_transport', 'outer-operate.py')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def seal(self, rows=None):
        rows = rows if rows is not None else [
            {'path': name, 'sha256': self.module.sha((HERE / name).read_bytes())}
            for name in self.module.SOURCES]
        raw = json.dumps({'schema': 'imap.ops23-control/v1', 'files': rows}).encode()
        path = self.root / 'manifest.json'
        path.write_bytes(raw)
        return path, self.module.sha(raw)

    def test_exact_verified_bytes(self):
        path, digest = self.seal()
        actual = self.module.sources(path, digest)
        self.assertEqual(set(actual), set(self.module.SOURCES))
        for name, raw in actual.items():
            self.assertEqual(raw, (HERE / name).read_bytes())

    def test_manifest_sha_and_duplicate_paths_rejected(self):
        path, digest = self.seal()
        with self.assertRaisesRegex(RuntimeError, 'control_manifest_sha'):
            self.module.sources(path, '0' * 64)
        path, digest = self.seal([{'path': 'common.py', 'sha256': '0' * 64}] * len(self.module.SOURCES))
        with self.assertRaisesRegex(RuntimeError, 'control_manifest_paths'):
            self.module.sources(path, digest)

    def test_source_drift_rejected(self):
        path, digest = self.seal([{'path': name, 'sha256': '0' * 64} for name in self.module.SOURCES])
        with self.assertRaisesRegex(RuntimeError, 'control_source_drift'):
            self.module.sources(path, digest)

    def test_quarter_confirmation_cannot_be_used_for_other_actions(self):
        path, digest = self.seal()
        args = argparse.Namespace(action='verify', control_manifest=path, expected_control_sha=digest,
                                  dry_run=True, restore_point='/opt/jcv-imap/backups/ops23-OFFLINE',
                                  approve_new_quarter_rows=True)
        with patch.object(self.module.os, 'uname', return_value=SimpleNamespace(nodename='jcv-code-dev.example')), \
                self.assertRaisesRegex(RuntimeError, 'approval_flag_only_for_install'):
            self.module.perform(args, self.root, {'sent': False})

    def test_dry_run_never_dispatches_or_checks_outside_workspace(self):
        path, digest = self.seal()
        args = argparse.Namespace(action='inspect', control_manifest=path,
                                  expected_control_sha=digest, dry_run=True)
        dispatch = {'sent': False}
        with patch.object(self.module.os, 'uname', return_value=SimpleNamespace(nodename='jcv-code-dev.example')), \
                patch.object(self.module, 'shared_check', side_effect=AssertionError('unexpected check')), \
                patch.object(self.module.subprocess, 'run', side_effect=AssertionError('unexpected dispatch')):
            self.assertEqual(self.module.perform(args, self.root, dispatch), 0)
        self.assertFalse(dispatch['sent'])
        receipt = json.loads((self.root / 'transport.json').read_bytes())
        self.assertEqual(receipt['status'], 'PREPARED_NOT_DISPATCHED')

    def test_non_development_host_is_rejected_before_preparing_or_dispatching(self):
        args = argparse.Namespace(action='inspect', dry_run=True)
        dispatch = {'sent': False}
        with patch.object(self.module.os, 'uname', return_value=SimpleNamespace(nodename='mac-ci.example')), \
                patch.object(self.module, 'sources') as sources:
            with self.assertRaisesRegex(RuntimeError, 'development_host_required'):
                self.module.perform(args, self.root, dispatch)
        sources.assert_not_called()
        self.assertFalse(dispatch['sent'])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_data_reader_rejects_symlink_parent_and_final(self):
        common = load('ops23_common', 'common.py')
        real = self.root / 'real'
        real.mkdir()
        (real / 'file').write_bytes(b'evidence')
        (self.root / 'alias').symlink_to(real, target_is_directory=True)
        (real / 'link').symlink_to(real / 'file')
        self.assertEqual(common.read(real / 'file'), b'evidence')
        for path in [self.root / 'alias/file', real / 'link']:
            with self.assertRaises(OSError):
                common.read(path)

    def test_new_commands_reuse_only_known_backup_control_revision(self):
        commands = load('ops23_commands', 'commands.py')
        control, digest = self.seal()
        directory = self.root / 'backup'
        directory.mkdir()
        point = '/opt/jcv-imap/backups/ops23-20261118T124450+0800-55302c7d'
        native = {'status': 'RESTORE_POINT_SAVED_RUNTIME_UNCHANGED', 'baseline': commands.OLD,
                  'candidate': commands.NEW, 'point': point, 'policyAbsent': True, 'runtimeChanged': False}
        raw = json.dumps(native).encode()
        (directory / 'stdout.txt').write_bytes(raw)
        (directory / 'stderr.txt').write_bytes(b'')
        transport = {'status': 'REMOTE_RESULT_RECORDED', 'action': 'backup', 'sshExitCode': 0,
                     'stdoutSha256': commands.sha(raw), 'stderrSha256': commands.sha(b''),
                     'controlManifestSha256': commands.COMPATIBLE_BACKUP_CONTROL}
        argv = ['commands.py', '--backup-receipt-directory', str(directory),
                '--control-manifest', str(control), '--expected-control-sha', digest]
        for old_pin in [commands.COMPATIBLE_BACKUP_CONTROL, digest, '0' * 64]:
            transport['controlManifestSha256'] = old_pin
            (directory / 'transport.json').write_text(json.dumps(transport))
            with self.subTest(pin=old_pin), patch.object(sys, 'argv', argv), redirect_stdout(io.StringIO()) as output:
                if old_pin == '0' * 64:
                    with self.assertRaisesRegex(RuntimeError, 'backup_identity_or_control_sha'):
                        commands.main()
                else:
                    commands.main()
                    value = json.loads(output.getvalue())
                    self.assertEqual(value['point'], point)
                    self.assertEqual(value['backupControlManifestSha256'], old_pin)
                    self.assertIn(digest, value['commands']['stage'])


if __name__ == '__main__':
    unittest.main()
