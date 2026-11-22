"""Offline retained payload checks. No metadata, SSH, systemd, Node or root."""
import importlib.util
import contextlib
import io
import tarfile
from datetime import date
from types import SimpleNamespace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('stage_candidate', HERE / 'stage-program.py')
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)


class RetainedCandidateBoundary(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for name in ['incoming', 'releases', 'accepted']:
            (self.root / name).mkdir()
        self.data = b'synthetic archive, not a real tar\n'
        self.files = {'bundle-manifest.json': b'{"files":[]}\n',
                      'nested/module.mjs': b'// synthetic\n'}
        self.links = {'nested/tool': 'module.mjs'}
        self.addCleanup(patch.stopall)
        patch.object(stage, 'ROOT', self.root).start()
        patch.object(stage, 'CANDIDATE', stage.sha(self.data)).start()
        self.candidate = self.root / 'releases' / stage.CANDIDATE
        self.accepted = self.root / 'accepted' / stage.CANDIDATE
        self.checked = []

    def verify(self, path):
        self.checked.append(path)
        self.assertEqual((path / 'bundle-manifest.json').read_bytes(), self.files['bundle-manifest.json'])

    def install(self, reuse=False):
        return stage.materialize_candidate(self.files, self.links, self.data, self.verify, reuse=reuse)

    def test_retained_payload_requires_flag_then_reuses_without_rewriting(self):
        self.assertFalse(self.install())
        tar = self.accepted / 'bundle.tar'
        before = (tar.stat().st_mtime_ns, (self.candidate / 'nested/module.mjs').stat().st_mtime_ns)
        with self.assertRaisesRegex(RuntimeError, 'explicit_reuse'):
            self.install()
        self.assertTrue(self.install(reuse=True))
        self.assertEqual(before, (tar.stat().st_mtime_ns, (self.candidate / 'nested/module.mjs').stat().st_mtime_ns))
        self.assertEqual(len(self.checked), 2)

    def test_changed_retained_tar_is_rejected_and_preserved(self):
        self.install()
        tar = self.accepted / 'bundle.tar'
        tar.write_bytes(b'changed')
        with self.assertRaisesRegex(RuntimeError, 'retained_archive_sha'):
            self.install(reuse=True)
        self.assertEqual(tar.read_bytes(), b'changed')

    def test_extra_payload_file_is_rejected_without_deletion(self):
        self.install()
        extra = self.candidate / 'unexpected'
        extra.write_bytes(b'extra')
        with self.assertRaisesRegex(RuntimeError, 'retained_payload'):
            self.install(reuse=True)
        self.assertTrue(extra.exists())

    def test_changed_payload_symlink_is_rejected(self):
        self.install()
        link = self.candidate / 'nested/tool'
        link.unlink()
        link.symlink_to('outside')
        with self.assertRaisesRegex(RuntimeError, 'retained_link'):
            self.install(reuse=True)
        self.assertEqual(os.readlink(link), 'outside')

    def test_fifo_payload_is_rejected_without_blocking(self):
        self.install()
        path = self.candidate / 'nested/module.mjs'
        path.unlink()
        os.mkfifo(path)
        with self.assertRaisesRegex(RuntimeError, 'retained_file'):
            self.install(reuse=True)

    def test_incomplete_retained_payload_is_rejected_before_writing(self):
        self.candidate.mkdir()
        self.candidate.chmod(0o755)
        with self.assertRaisesRegex(RuntimeError, 'retained_payload_closure'):
            self.install(reuse=True)
        self.assertFalse(self.accepted.exists())

    def test_reuse_requires_existing_artifacts(self):
        with self.assertRaisesRegex(RuntimeError, 'reuse_candidate_missing'):
            self.install(reuse=True)
        self.assertEqual(list((self.root / 'incoming').iterdir()), [])

    def test_accepted_write_failure_can_resume_without_replacing_payload(self):
        original_open = os.open
        tar = self.accepted / 'bundle.tar'
        def fail_once(path, flags, *args, **kwargs):
            if path == tar:
                raise OSError('synthetic accepted write failure')
            return original_open(path, flags, *args, **kwargs)
        with patch.object(stage.os,'open',fail_once):
            with self.assertRaisesRegex(OSError,'synthetic accepted'):
                self.install()
        self.assertTrue(self.candidate.exists())
        self.assertTrue(self.accepted.exists())
        inode=(self.candidate/'bundle-manifest.json').stat().st_ino
        self.assertTrue(self.install(reuse=True))
        self.assertEqual(tar.read_bytes(),self.data)
        self.assertEqual(inode,(self.candidate/'bundle-manifest.json').stat().st_ino)

    def test_retained_archive_only_is_verified_and_payload_completed(self):
        self.accepted.mkdir(mode=0o700)
        tar=self.accepted/'bundle.tar';tar.write_bytes(self.data);tar.chmod(0o600)
        inode=tar.stat().st_ino
        self.assertTrue(self.install(reuse=True))
        self.assertEqual(inode,tar.stat().st_ino)
        self.assertEqual((self.candidate/'nested/module.mjs').read_bytes(),self.files['nested/module.mjs'])

    def test_invalid_retained_archive_blocks_missing_payload_creation(self):
        self.accepted.mkdir(mode=0o700)
        tar=self.accepted/'bundle.tar';tar.write_bytes(b'wrong');tar.chmod(0o600)
        with self.assertRaisesRegex(RuntimeError,'retained_archive_sha'):
            self.install(reuse=True)
        self.assertFalse(self.candidate.exists())
        self.assertEqual(tar.read_bytes(),b'wrong')

    def test_synthetic_package_resumes_after_allowlist_write_failure(self):
        sha = stage.sha
        lineage = b'// synthetic retained lineage\n'
        ledger = stage.DOMAIN + 'ledger/daily.mjs'
        added = b'// synthetic daily entry\n'
        delta = json.dumps([{'path': ledger, 'beforeSha256': None, 'afterSha256': sha(added)}],
                           sort_keys=True, separators=(',', ':')).encode()
        # Only these two historical fingerprints are hard-coded inside perform_stage.
        synthetic_pins = {
            sha(lineage): 'ed25fd361294f1936d8a2786072419ff54d3f607a8d6afd3a71975cc16e24f5a',
            sha(delta): '1ae4f0f3c89c6f98d8600eb1327ecb7890e2b95062cc6e8a09830b8eab245317',
        }

        def digest(raw):
            value = sha(raw)
            return synthetic_pins.get(value, value)

        files = {f'fixture/{index}.txt': b'' for index in range(1392)}
        files[stage.DOMAIN + 'pipeline/market-lineage.mjs'] = lineage
        baseline, _ = archive_bytes(files, digest)
        final, manifest = archive_bytes({**files, ledger: added}, digest)
        helper = b"""def bundle_path(name):
 return name == 'bundle-manifest.json'

def verify_manifest(root):
 import json
 for row in json.loads((root / 'bundle-manifest.json').read_bytes())['files']:
  if row['path'].endswith('/ledger/daily.mjs'):
   assert bundle_path(row['path']) and (root / row['path']).is_file()

if __name__ == '__main__':
 raise AssertionError('the CLI must not run when importing the helper')
"""
        with patch.multiple(stage, BASE=sha(baseline), CANDIDATE=sha(final), MANIFEST=sha(manifest), sha=digest):
            assert_resume_after_allowlist_write_failure(self, baseline, final, helper)


def assert_resume_after_allowlist_write_failure(self, baseline, final, helper):
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        data = root / 'data'
        for name in ('incoming', 'releases', 'accepted', 'bin', 'backups', 'data/state'):
            (root / name).mkdir(parents=True)
        old = root / 'releases' / stage.BASE
        old.mkdir()
        with tarfile.open(fileobj=io.BytesIO(baseline), mode='r:') as archive:
            for member in archive.getmembers():
                target = old / member.name
                target.parent.mkdir(parents=True, exist_ok=True)
                if member.isfile():
                    target.write_bytes(archive.extractfile(member).read())
                elif member.issym():
                    target.symlink_to(member.linkname)
                else:
                    raise AssertionError('unexpected archive entry')
        current = root / 'current'
        current.symlink_to(old)
        point = root / 'backups/ops11-ledger-synthetic'
        point.mkdir()
        point.chmod(0o700)
        (point / 'program').mkdir()
        (point / 'program/bundle-manifest.json').write_bytes((old / 'bundle-manifest.json').read_bytes())
        (point / 'receipt.json').write_text(json.dumps({'previousBundleSha256': stage.BASE, 'runtimeChanged': False}))
        approved = (json.dumps({'schema': 'imap.approved-program/v1', 'bundleSha256': [stage.BASE]}) + '\n').encode()
        approved_path = root / 'approved-bundles.json'
        helper_path = root / 'bin/imap-admin'
        for relative, raw, mode in [('bin/imap-admin', helper, 0o755), ('approved-bundles.json', approved, 0o600)]:
            live = root / relative
            live.write_bytes(raw)
            live.chmod(mode)
            backup = point / 'files/opt/jcv-imap' / relative
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_bytes(raw)
        for name in ['finmind-calls.json', 'finmind-quota.json']:
            (data / 'state' / name).write_bytes(b'{}')

        def output(argv, **kwargs):
            if argv == [str(root / 'runtime/bin/node'), '--version']:
                return 'v24.13.1\n'
            if argv == ['systemd-analyze', '--version']:
                return 'systemd 252\n'
            if argv[-1] == '--property=NextElapseUSecRealtime':
                return 'Mon 2099-11-16 07:10:00 UTC'
            if argv[-1] == '--property=TimeoutStartUSec':
                return '30min'
            raise AssertionError('unexpected subprocess')

        original_stat = Path.stat

        def point_stat(path, *args, **kwargs):
            meta = original_stat(path, *args, **kwargs)
            return SimpleNamespace(st_uid=0, st_mode=meta.st_mode) if path == point else meta

        atomic = stage.atomic

        def fail_approved(path, raw, mode):
            if path == approved_path:
                raise OSError('synthetic allowlist failure')
            return atomic(path, raw, mode)

        args = SimpleNamespace(restore_point=point, reuse_staged=False)
        with patch.multiple(stage, ROOT=root, DATA=data, DEPLOYMENT_DATE=date(2026, 11, 17),
                            MUTATION_STARTED=False, GUARD_WRITERS=None), \
                patch.object(stage.os, 'chown'), patch.object(stage.subprocess, 'check_output', output), \
                patch.object(stage.shutil, 'disk_usage', return_value=SimpleNamespace(free=4 * 1024**3)), \
                patch.object(Path, 'stat', point_stat), contextlib.redirect_stdout(io.StringIO()):
            with patch.object(stage.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(final))), \
                    patch.object(stage, 'atomic', fail_approved):
                with self.assertRaisesRegex(OSError, 'synthetic allowlist'):
                    stage.perform_stage(args)
            self.assertEqual(approved_path.read_bytes(), approved)
            self.assertNotEqual(helper_path.read_bytes(), helper)
            tar = root / 'accepted' / stage.CANDIDATE / 'bundle.tar'
            manifest = root / 'releases' / stage.CANDIDATE / 'bundle-manifest.json'
            before = (tar.stat().st_ino, manifest.stat().st_ino)
            args.reuse_staged = True
            with patch.object(stage.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(final))):
                stage.perform_stage(args)
            self.assertEqual(before, (tar.stat().st_ino, manifest.stat().st_ino))
            result = json.loads((point / 'staged.json').read_bytes())
            self.assertEqual(result['status'], 'STAGED_PINNED_NOT_ACTIVATED')
            self.assertEqual(result['candidate'], stage.CANDIDATE)
            self.assertTrue(result['reusedCandidate'])
            self.assertEqual(current.resolve(), old)
            self.assertEqual(stage.sha(tar.read_bytes()), stage.CANDIDATE)


def archive_bytes(files, digest):
    manifest = json.dumps({'sourceCommit': '3b0a86db66401162299c3823e4683941f4f2048e',
                           'files': [{'path': name, 'sha256': digest(raw), 'bytes': len(raw)}
                                     for name, raw in files.items()]}).encode()
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w') as archive:
        for name, raw in {**files, 'bundle-manifest.json': manifest}.items():
            member = tarfile.TarInfo(name)
            member.size = len(raw)
            archive.addfile(member, io.BytesIO(raw))
    return stream.getvalue(), manifest


class ActualStageBoundary(unittest.TestCase):
    """Run explicitly by name on the development host."""
    def test_exact_final_package_resumes_after_allowlist_write_failure(self):
        self.assertEqual(os.uname().nodename.split('.')[0], 'jcv-code-dev')
        source = Path('/home/chenkuichen/.local/share/jcv-imap-candidates-20261116')
        baseline = (source / 'c09/code.tar').read_bytes()
        final = (source / 'final-3b0a86d/mainline-ledger/code.tar').read_bytes()
        self.assertEqual(stage.sha(baseline), stage.BASE)
        self.assertEqual(stage.sha(final), stage.CANDIDATE)
        helper = Path('/home/chenkuichen/.local/share/jcv-imap-r031-20261029/continue1/imap-admin-before.py').read_bytes()
        self.assertEqual(stage.sha(helper), '0e6de078e2b4a06ebdc16d4e970f7eba922b6af947d240517591f343ec89c577')
        assert_resume_after_allowlist_write_failure(self, baseline, final, helper)

def load_tests(loader, tests, pattern):
    # Unittest loads explicitly named classes directly (also used by outer-checks.py).
    return loader.loadTestsFromTestCase(RetainedCandidateBoundary)


if __name__ == '__main__':
    unittest.main(verbosity=2)
