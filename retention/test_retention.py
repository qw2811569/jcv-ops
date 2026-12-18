#!/usr/bin/env python3
"""離線正負件：GitHub 為 fixture，所有檔案均為合成暫存資料。"""
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import classify
import seal
import transfer


NOW = datetime(2026, 11, 27, 2, tzinfo=timezone.utc)
APPROVAL = {
    'githubRepo': 'owner/repo', 'githubId': 10, 'releaseId': 20, 'tag': 'exercise',
    'freeze': {'enforced': True, 'owner': 'repo owner', 'evidenceSha256': 'd' * 64,
               'start': '2026-11-27T01:00:00Z', 'end': '2026-11-27T03:00:00Z',
               'orgId': 30, 'uploaderId': 40, 'auditorId': 50},
}
BASE_REPO = {'id': 10, 'full_name': 'owner/repo', 'private': True, 'visibility': 'private', 'archived': False,
             'owner': {'type': 'Organization', 'id': 30},
             'permissions': {'admin': False, 'maintain': False, 'push': True}}


class Upload:
    def __init__(self, github, source):
        self.github = github
        self.source = source
        self.returncode = None

    def wait(self, timeout=None):
        github = self.github
        name = self.source.name
        if github.advance and self.returncode is None:
            github.advance(timeout)
            raise subprocess.TimeoutExpired(name, timeout)
        if github.during is not None and self.returncode is None:
            github.live.update(github.during)
            raise subprocess.TimeoutExpired(name, timeout)
        if self.returncode is None:
            if github.accept_failure or name != github.failure:
                github.remote[name] = github.asset(name, transfer.fingerprint(self.source))
            self.returncode = int(name == github.failure)
            if github.after is not None:
                github.live.update(github.after)
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.github.killed.append(self.source.name)
        self.returncode = -9


class GitHubFixture(transfer.GitHub):
    def __init__(self):
        self.live = BASE_REPO.copy()
        self.release = {'id': 20, 'tag_name': 'exercise', 'draft': False}
        self.remote = {}
        self.uploads, self.killed, self.calls = [], [], []
        self.during = self.after = self.failure = None
        self.advance = None
        self.audit_events = []
        self.org = {'id': 30, 'members_can_change_repo_visibility': False,
                    'members_can_delete_repositories': False, 'default_repository_permission': 'none'}
        self.teams, self.deploy_keys, self.installations = [], [], []
        self.admins = [{'id': 50}]
        self.collaborators = [{'id': 40, 'permissions': BASE_REPO['permissions']}]
        self.actions = {'enabled': False}
        self.accept_failure = False

    def get(self, endpoint, paginate=False, audit=False, timeout=10):
        self.calls.append(endpoint)
        if endpoint == 'user':
            return {'id': 50 if audit else 40}
        if endpoint == 'orgs/owner':
            assert audit
            return self.org
        if endpoint.startswith('orgs/owner/audit-log?'):
            assert audit and paginate
            return [self.audit_events]
        for pattern, records in (('/members?', self.admins), ('/collaborators?', self.collaborators),
                                 ('/teams?', self.teams), ('/keys?', self.deploy_keys)):
            if pattern in endpoint:
                assert audit and paginate
                return [records]
        if '/installations?' in endpoint:
            return [{'installations': self.installations}]
        if endpoint.endswith('/actions/permissions'):
            return self.actions
        if endpoint.endswith('/assets?per_page=100'):
            assert paginate
            return [list(self.remote.values())]
        return self.release if endpoint.endswith('/releases/20') else self.live

    def start_upload(self, approved, source, payload_fd, lock_fd):
        self.uploads.append(source.name)
        return Upload(self, source)

    @staticmethod
    def asset(name, expected):
        return {'id': 42, 'name': name, 'state': 'uploaded', 'size': expected['size'],
                'digest': 'sha256:' + expected['sha256']}


class StreamHashTests(unittest.TestCase):
    def test_sha256_stream_matches_file_contents(self):
        for data in (b'', b'abc', bytes(range(256)) * 4096 + b'tail'):
            with self.subTest(size=len(data)), tempfile.TemporaryFile() as stream:
                stream.write(data)
                stream.seek(0)
                actual = transfer.sha256_stream(stream)
                self.assertEqual(actual, hashlib.sha256(data).hexdigest())
                if hasattr(hashlib, 'file_digest'):
                    stream.seek(0)
                    self.assertEqual(actual, hashlib.file_digest(stream, 'sha256').hexdigest())


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pack = self.root / 'pack'
        self.pack.mkdir()
        self.dest = self.root / 'destination'
        self.dest.mkdir()
        self.github = GitHubFixture()
        for name in transfer.FILES:
            (self.pack / name).write_text('fixture: ' + name)
        self.manifest = {'files': {name: transfer.fingerprint(self.pack / name) for name in transfer.FILES}}

    def deliver(self, approved=APPROVAL, now=lambda: NOW, **kwargs):
        with patch('sys.stdout', new=io.StringIO()):
            return transfer.deliver(self.pack, approved, self.manifest, self.github,
                                    destination_for=lambda _: self.dest, now=now, **kwargs)

    def test_repo_change_between_checks_aborts_before_first_upload(self):
        original = self.github.assets
        def change_after_assets(approved, **kwargs):
            assets = original(approved, **kwargs)
            self.github.live['id'] = 11
            return assets
        with patch.object(self.github, 'assets', change_after_assets):
            with self.assertRaisesRegex(transfer.Refused, 'repo ID'):
                self.deliver()
        self.assertEqual(self.github.uploads, [])
        self.assertTrue((self.pack / 'delivery.hold.json').exists())

    def test_public_while_uploading_kills_child_and_latches_hold(self):
        self.github.during = {'private': False, 'visibility': 'public'}
        with self.assertRaisesRegex(transfer.Refused, '私有狀態'):
            self.deliver()
        self.assertEqual(self.github.uploads, ['A.tar'])
        self.assertEqual(self.github.killed, ['A.tar'])
        self.github.live = BASE_REPO.copy()
        self.github.during = None
        with self.assertRaisesRegex(transfer.Refused, '禁止重傳'):
            self.deliver()
        self.assertEqual(self.github.uploads, ['A.tar'])

    def test_archive_change_after_upload_stops_later_uploads_and_latches_hold(self):
        self.github.after = {'archived': True}
        with self.assertRaisesRegex(transfer.Refused, '封存'):
            self.deliver()
        self.assertIn('A.tar', self.github.remote)
        self.assertEqual(self.github.uploads, ['A.tar'])
        self.assertTrue((self.pack / 'delivery.hold.json').is_file())

    def test_expired_freeze_and_different_release_refuse_writes(self):
        for github, approved in (
            (GitHubFixture(), {**APPROVAL, 'freeze': {**APPROVAL['freeze'], 'end': '2026-11-27T02:00:00Z'}}),
            (GitHubFixture(), APPROVAL),
        ):
            with self.subTest(approved=approved):
                self.github = github
                self.github.release['id'] = 99
                with self.assertRaisesRegex(transfer.Refused, 'Release|凍結'):
                    self.deliver(approved)
                self.assertEqual(self.github.uploads, [])
                self.assertEqual(list(self.dest.iterdir()), [])
                (self.pack / 'delivery.hold.json').unlink()

    def test_interrupted_after_remote_acceptance_only_sends_missing_assets(self):
        self.github.failure = 'A.SHA256SUMS'
        self.github.accept_failure = True
        with self.assertRaisesRegex(transfer.Refused, '續跑'):
            self.deliver()
        self.assertEqual(self.github.uploads, ['A.tar', 'A.SHA256SUMS'])
        inode = (self.dest / 'B.tar.age').stat().st_ino
        self.github.failure = None
        self.deliver()
        self.deliver()
        self.assertEqual(self.github.uploads, list(transfer.A_FILES))
        self.assertEqual((self.dest / 'B.tar.age').stat().st_ino, inode)

    def test_interrupted_before_ciphertext_commit_only_completes_missing_name(self):
        self.deliver()
        saved = self.dest / 'B.transport.sha256'
        inode = saved.stat().st_ino
        (self.dest / 'B.tar.age').unlink()
        (self.dest / '.B.tar.age.partial-fixture').write_bytes(b'incomplete')
        self.deliver()
        self.assertEqual(saved.stat().st_ino, inode)
        self.assertEqual(self.github.uploads, list(transfer.A_FILES))
        self.assertEqual(transfer.fingerprint(self.dest / 'B.tar.age'), self.manifest['files']['B.tar.age'])

    def test_same_name_bad_size_digest_and_starter_stop_before_any_write(self):
        for field, value in [('size', 1), ('digest', None), ('state', 'starter')]:
            with self.subTest(field=field):
                name = 'A.tar'
                self.github.remote[name] = self.github.asset(name, self.manifest['files'][name])
                self.github.remote[name][field] = value
                with self.assertRaisesRegex(transfer.Refused, '附件 A.tar'):
                    self.deliver()
        self.assertEqual(self.github.uploads, [])
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_wrong_existing_ciphertext_stops_without_writes(self):
        target = self.dest / 'B.tar.age'
        target.write_bytes(b'other bytes')
        with self.assertRaisesRegex(transfer.Refused, 'B.tar.age'):
            self.deliver()
        self.assertEqual(target.read_bytes(), b'other bytes')
        self.assertEqual(self.github.uploads, [])

    def test_gh_preflight_is_read_only_and_post_is_bound_to_release_id(self):
        with patch.object(transfer, 'run_bytes', return_value=b'[]') as native:
            transfer.GitHub().assets(APPROVAL)
        self.assertIn('GET', native.call_args.args[0])
        self.assertIn('repos/owner/repo/releases/20/assets?per_page=100', native.call_args.args[0])
        with patch.object(transfer.subprocess, 'Popen') as child:
            transfer.GitHub().start_upload(APPROVAL, Path('A.tar'), 12, 13)
        self.assertIn('https://uploads.github.com/repos/owner/repo/releases/20/assets?name=A.tar',
                      child.call_args.args[0])
        self.assertIn('/proc/self/fd/12', child.call_args.args[0])
        self.assertEqual(child.call_args.kwargs['pass_fds'], (12, 13))

    def test_freeze_evidence_is_bound_to_owner_window_and_destination(self):
        freeze = APPROVAL['freeze']
        evidence = {**{key: APPROVAL[key] for key in ('githubRepo', 'githubId', 'releaseId', 'tag')},
                    **{key: freeze[key] for key in ('owner', 'start', 'end', 'orgId', 'uploaderId', 'auditorId')},
                    'ownerFreezeThroughReadback': True, 'soleReleaseWriter': 40}
        raw = json.dumps(evidence).encode()
        (self.pack / 'destination-freeze.json').write_bytes(raw)
        checked = {**APPROVAL, 'freeze': {**freeze, 'evidenceSha256': transfer.sha(raw)}}
        transfer.verify_freeze_evidence(self.pack, checked)
        with self.assertRaisesRegex(transfer.Refused, 'Release'):
            transfer.verify_freeze_evidence(self.pack, {**checked, 'releaseId': 99})

    def test_native_policy_and_non_admin_sender_required(self):
        self.github.org['members_can_change_repo_visibility'] = True
        with self.assertRaisesRegex(transfer.Refused, '組織'):
            self.deliver()
        self.assertEqual(self.github.uploads, [])
        (self.pack / 'delivery.hold.json').unlink()
        self.github.org['members_can_change_repo_visibility'] = False
        self.github.live['permissions'] = {'admin': True, 'maintain': True, 'push': True}
        with self.assertRaisesRegex(transfer.Refused, '沒有 repo 管理權'):
            self.deliver()
        self.assertEqual(self.github.uploads, [])

    def test_other_native_writers_are_refused(self):
        cases = (
            ('org', {'id': 30, 'members_can_change_repo_visibility': False,
                     'members_can_delete_repositories': False, 'default_repository_permission': 'write'}),
            ('admins', [{'id': 50}, {'id': 99}]),
            ('collaborators', [{'id': 40, 'permissions': BASE_REPO['permissions']},
                               {'id': 99, 'permissions': BASE_REPO['permissions']}]),
            ('teams', [{'permission': 'push'}]),
            ('deploy_keys', [{'read_only': False}]),
            ('installations', [{'permissions': {'contents': 'write'}}]),
            ('actions', {'enabled': True}),
        )
        for key, value in cases:
            with self.subTest(key=key):
                self.github = GitHubFixture()
                setattr(self.github, key, value)
                with self.assertRaises(transfer.Refused):
                    self.deliver()
                self.assertEqual(self.github.uploads, [])
                (self.pack / 'delivery.hold.json').unlink()
        self.github = GitHubFixture()
        self.github.audit_events = [{'action': 'team.add_repository', 'repo_id': 10,
                                     '@timestamp': int(NOW.timestamp() * 1000)}]
        with self.assertRaisesRegex(transfer.Refused, '稽核'):
            self.deliver()
        self.assertEqual(self.github.uploads, [])

    def test_visibility_change_and_revert_latches_hold_from_audit(self):
        get = self.github.get
        def after_first_post(endpoint, **kwargs):
            if self.github.uploads and '/audit-log?' in endpoint:
                self.github.audit_events = [{'action': 'repo.access', 'repo_id': 10,
                                             '@timestamp': int(NOW.timestamp() * 1000)}]
            return get(endpoint, **kwargs)
        with patch.object(self.github, 'get', after_first_post):
            with self.assertRaisesRegex(transfer.Refused, '稽核發現'):
                self.deliver()
        self.assertEqual(self.github.live['visibility'], 'private')
        self.assertEqual(self.github.uploads, ['A.tar'])
        self.assertTrue((self.pack / 'delivery.hold.json').exists())

    def test_does_not_start_late_and_kills_inflight_before_freeze_expires(self):
        end = datetime(2026, 11, 27, 3, tzinfo=timezone.utc)
        cutoff = end - timedelta(seconds=transfer.CLOSEOUT_SECONDS)
        with self.assertRaisesRegex(transfer.Refused, '窗口'):
            self.deliver(now=lambda: cutoff)
        self.assertEqual(self.github.uploads, [])
        (self.pack / 'delivery.hold.json').unlink()
        seen = [cutoff - timedelta(milliseconds=100)]
        self.github.advance = lambda seconds: seen.__setitem__(0, seen[0] + timedelta(seconds=seconds))
        with self.assertRaisesRegex(transfer.Refused, '窗口'):
            self.deliver(now=lambda: seen[0])
        self.assertEqual(self.github.killed, ['A.tar'])
        self.assertLess(seen[0], end)
        hold = json.loads((self.pack / 'delivery.hold.json').read_bytes())
        self.assertEqual(hold['closeout']['status'], 'READ_ONLY')
        self.assertEqual(set(hold['closeout']['ciphertextFiles']), set(transfer.B_FILES))
        recovered = self.deliver(now=lambda: seen[0], verify_only=True)
        self.assertEqual(recovered['status'], 'READ_ONLY')
        with self.assertRaisesRegex(transfer.Refused, '禁止重傳'):
            self.deliver(now=lambda: seen[0])

    def test_cutoff_receipt_records_unknown_when_readback_unavailable(self):
        cutoff = datetime(2026, 11, 27, 2, 59, 30, tzinfo=timezone.utc)
        seen = [cutoff - timedelta(milliseconds=100)]
        self.github.advance = lambda seconds: seen.__setitem__(0, seen[0] + timedelta(seconds=seconds))
        get = self.github.get
        def fail_closeout(endpoint, **kwargs):
            if seen[0] >= cutoff:
                raise transfer.ObservationUnavailable('GET timeout')
            return get(endpoint, **kwargs)
        with patch.object(self.github, 'get', fail_closeout):
            with self.assertRaises(transfer.UploadCutoff):
                self.deliver(now=lambda: seen[0])
        hold = json.loads((self.pack / 'delivery.hold.json').read_bytes())
        self.assertEqual(hold['closeout'], {'status': 'UNKNOWN', 'reason': 'GET timeout'})
        self.assertEqual(self.github.killed, ['A.tar'])

    def test_preflight_get_outage_can_resume_and_inflight_outage_requires_audit(self):
        with patch.object(self.github, 'verify_identities', side_effect=transfer.ObservationUnavailable('GET timeout')):
            with self.assertRaisesRegex(transfer.Refused, 'timeout'):
                self.deliver()
        self.assertTrue(list(self.pack.glob('delivery.pause-*.json')))
        self.assertFalse((self.pack / 'delivery.hold.json').exists())
        self.github.during = {}
        snapshot = self.github.snapshot
        def unavailable(approved, budget):
            if self.github.uploads:
                raise transfer.ObservationUnavailable('GET timeout')
            return snapshot(approved, budget)
        with patch.object(self.github, 'snapshot', unavailable):
            with self.assertRaisesRegex(transfer.Refused, 'timeout'):
                self.deliver()
        self.github.during = None
        verify = self.deliver(verify_only=True, now=lambda: NOW + timedelta(seconds=1))
        pin = verify['unsettledUploadSha256']
        self.assertTrue(pin)
        self.assertEqual(verify['status'], 'READ_ONLY')
        self.assertEqual(set(verify['ciphertextFiles']), set(transfer.B_FILES))
        with self.assertRaisesRegex(transfer.Refused, '續跑核准'):
            self.deliver()
        readback_pin = transfer.write_receipt(self.pack / 'resume-readback.json', verify)
        evidence = {'inflightSha256': pin, 'owner': APPROVAL['freeze']['owner'], 'inFlightRequests': 0,
                    'auditThrough': '2026-11-27T02:00:02Z', 'controlsStayedInForce': True}
        evidence_pin = transfer.write_receipt(self.pack / 'resume-audit.json', evidence)
        resume = {**evidence, 'auditEvidenceSha256': evidence_pin,
                  'readbackSha256': readback_pin,
                  'freezeEvidenceSha256': APPROVAL['freeze']['evidenceSha256']}
        after = lambda: NOW + timedelta(seconds=3)
        for invalid_date in ('2026-11-27T02:00:00Z', '2026-11-28T02:00:00Z'):
            with self.assertRaisesRegex(transfer.Refused, '獨立讀回'):
                self.deliver(resume={**resume, 'auditThrough': invalid_date}, now=after)
        self.deliver(resume=resume, now=after)
        self.assertEqual(self.github.uploads, ['A.tar', *transfer.A_FILES])
        self.assertTrue(list(self.pack.glob('delivery.reconciled-*.json')))

    def test_failed_post_with_missing_asset_keeps_inflight_and_requires_resolution(self):
        self.github.failure = 'A.tar'
        with self.assertRaisesRegex(transfer.ObservationUnavailable, '尚未確認'):
            self.deliver()
        self.assertTrue((self.pack / 'delivery.inflight.json').is_file())
        self.github.failure = None
        with self.assertRaisesRegex(transfer.Refused, '續跑核准'):
            self.deliver()
        self.assertEqual(self.github.uploads, ['A.tar'])


class RendererTests(unittest.TestCase):
    def test_mac_verifier_rejects_each_individual_pin_and_uses_exact_git_bytes(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        repo = root / 'repository'
        repo.mkdir()
        git = ['git', '-C', str(repo)]
        subprocess.run([*git, 'init', '-q'], check=True)
        source = repo / transfer.RENDERER
        source.parent.mkdir()
        renderer = (b'import sys\nfrom pathlib import Path\n'
                    b'if __name__ == "__main__":\n    print(Path(sys.argv[2], "state.json").read_text())\n')
        source.write_bytes(renderer)
        subprocess.run([*git, 'add', transfer.RENDERER], check=True)
        subprocess.run([*git, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.org',
                        '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture'], check=True)
        commit = subprocess.check_output([*git, 'rev-parse', 'HEAD'], text=True).strip()
        state, restored = root / 'state.json', root / 'renderer.py'
        state.write_bytes(b'{"revision":1}')
        restored.write_bytes(renderer)
        receipt = transfer.renderer_receipt(repo, commit, state, transfer.sha(state.read_bytes()), restored)
        self.assertEqual(receipt['rendererSha256'], transfer.sha(renderer))
        path = root / 'renderer.json'
        path.write_bytes(json.dumps(receipt).encode())
        pin = transfer.sha(path.read_bytes())
        source.write_bytes(b'changed checkout')
        transfer.verify_renderer(repo, path, pin, state, restored, commit)
        with patch('sys.stdout', new=io.StringIO()) as output:
            transfer.check_restored(repo, path, pin, root, restored, commit)
        self.assertEqual(output.getvalue().strip(), '{"revision":1}')
        with self.assertRaisesRegex(transfer.Refused, 'commit'):
            transfer.verify_renderer(repo, path, pin, state, restored, 'b' * 40)
        state.write_bytes(b'changed state')
        with self.assertRaisesRegex(transfer.Refused, 'state SHA'):
            transfer.verify_renderer(repo, path, pin, state, restored, commit)
        with self.assertRaisesRegex(transfer.Refused, 'state SHA'):
            transfer.check_restored(repo, path, pin, root, restored, commit)
        state.write_bytes(b'{"revision":1}')
        restored.write_bytes(b'wrong renderer')
        with self.assertRaisesRegex(transfer.Refused, 'renderer.*SHA'):
            transfer.verify_renderer(repo, path, pin, state, restored, commit)
        with self.assertRaisesRegex(transfer.Refused, '收據 SHA'):
            transfer.verify_renderer(repo, path, 'a' * 64, state, restored, commit)


class ClassificationTests(unittest.TestCase):
    def test_approved_candidate_can_reach_pack_gate_without_promoting_other_rows(self):
        source_hash = transfer.sha(b'synthetic original')
        a = {'home/fixture/plain': 'a' * 64}
        b = {'home/fixture/proposed': source_hash, 'receipts/inventory.json': 'b' * 64}
        selected = {'files': {'home/fixture/proposed': source_hash}}
        catalogs = {'receipts/inventory.json'}
        base = {'kind': 'file', 'unique_file': True, 'group': 'app-tmp', 'size': 18,
                'bytes': 18, 'mtime': '2026-11-15T12:00:00+08:00', 'mode': '0o600'}
        candidate = {**base, 'path': '/home/fixture/proposed', 'category': 'W'}
        sensitive = {**base, 'path': '/home/fixture/sensitive', 'category': 'S'}
        inventory = {'entries': [{**base, 'path': '/home/fixture/plain', 'category': 'A', 'sha256': 'a' * 64},
                                 candidate, sensitive]}
        proposal = {**candidate, 'proposed': 'B', 'expectedSha256': source_hash}
        with self.assertRaisesRegex(transfer.Refused, '類別'):
            seal.validate_approved_selection(inventory, a, b, catalogs)
        sealed = seal.promote(inventory, [proposal], selected)
        seal.validate_approved_selection(sealed, a, b, catalogs)
        self.assertEqual(sealed['entries'][2], sensitive)
        for changes in ({'mtime': 'changed'}, {'proposed': 'C'}, {'expectedSha256': 'c' * 64}):
            with self.assertRaises(transfer.Refused):
                seal.promote(inventory, [{**proposal, **changes}], selected)
        with self.assertRaises(transfer.Refused):
            seal.promote(inventory, [proposal], {'files': {'home/fixture/sensitive': source_hash}})

    def test_manifest_mirror_requires_exact_pins_and_keeps_sensitive_metadata_only(self):
        home = '/home/fixture'
        prefix = f'{home}/{classify.ROLLBACK}/files{home}'
        def row(path, category='W', **extras):
            return dict(path=path, kind='file', category=category, group='app-tmp', bytes=5,
                        allocated=8, mode='0o600', mtime='2026-11-15T12:00:00+08:00',
                        unique_file=True, **extras)

        primary = '/.agents/skills/a/tool.py'
        mirror = '/.claude/skills/a/tool.py'
        other = '/.claude/skills/a/secrets/token.txt'
        rows = [row(prefix + part) for part in (primary, mirror, other)]
        rows.append(row(home + '/.credential', 'S', sha256='unused', extra='not metadata'))
        manifest = {'at_utc': '2026-11-16T19:52:24+00:00',
                    'entries': [{'path': home + part, 'exists': True, 'symlink': None, 'sha256': 'a' * 64}
                                for part in (primary, mirror, other)]}
        selected, sensitive, _ = classify.make_catalog({'entries': rows}, manifest, home)
        self.assertEqual([r['proposed'] for r in selected], ['B', 'C', 'W'])
        self.assertEqual(selected[1]['restoreFrom'], selected[0]['path'])
        self.assertNotIn('expectedSha256', selected[2])
        self.assertNotIn('sha256', sensitive[0])
        self.assertNotIn('extra', sensitive[0])
        manifest['entries'][1]['sha256'] = 'b' * 64
        selected, _, _ = classify.make_catalog({'entries': rows}, manifest, home)
        self.assertEqual(selected[1]['proposed'], 'B')


if __name__ == '__main__':
    unittest.main(verbosity=2)
