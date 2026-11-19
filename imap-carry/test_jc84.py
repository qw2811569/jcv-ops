"""Synthetic boundary checks; actual helper/candidate proof is offline-jc84.py."""
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent


def namespace(module='control.py'):
    value = {'__name__': 'ops25_test'}
    for name in ['common.py', 'baseline.py', 'package.py', module, 'jc84.py']:
        exec(compile((HERE / name).read_bytes(), str(HERE / name), 'exec'), value)
    return value


class JC84Tests(unittest.TestCase):
    def setUp(self):
        self.n = namespace()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_identity_preserves_policy_and_changes_only_pinned_release(self):
        self.assertEqual(self.n['OLD_FILES'], 1406)
        self.assertEqual(self.n['NEW_FILES'], 1415)
        self.assertEqual(len(self.n['EXTRA_PATH_SHA']), 27)
        self.assertEqual(len(self.n['NEW_PATHS']), 3)
        self.assertEqual(self.n['OLD'], '51b3d69ea3cf3517dde73c3c26a002d0d7cd2419f59831da8f05b3aadea486f2')
        self.assertEqual(self.n['PRESERVED_POLICY_SHA'], 'fdcff67986f2cb9cfe1f2d78e894b20421af586628cf7fc2f1be0fd47e662d64')

    def test_scope_and_missing_native_baseline_fail_before_dispatch(self):
        for action in ['install', 'assemble', 'probe']:
            with patch.object(sys, 'argv', ['native', action]), self.assertRaisesRegex(RuntimeError, 'action_outside_ops25_scope'):
                self.n['jc84_cli']()
        self.n['APPROVED_BEFORE'] = None
        self.n['identity'] = lambda: self.fail('must not reach production identity')
        with patch.object(sys, 'argv', ['native', 'backup']), self.assertRaisesRegex(RuntimeError, 'baseline_not_pinned'):
            self.n['jc84_cli']()

    def test_safe_starts_cross_midnight_and_avoid_publishers(self):
        for value in ['2026-11-19T09:14', '2026-11-19T09:44', '2026-11-19T14:56', '2026-11-19T18:14']:
            self.n['window'](datetime.fromisoformat(value).replace(tzinfo=ZoneInfo('Asia/Taipei')), 'stage')
        for value in ['2026-11-18T22:44', '2026-11-18T23:14', '2026-11-19T00:05', '2026-11-19T15:14',
                      '2026-11-19T16:44', '2026-11-19T18:26', '2026-11-20T09:14']:
            with self.subTest(value=value), self.assertRaises(self.n['WindowWait']):
                self.n['window'](datetime.fromisoformat(value).replace(tzinfo=ZoneInfo('Asia/Taipei')), 'stage')

    def test_policy_metadata_sha_and_bindings_all_required(self):
        raw = json.dumps(self.n['BINDINGS']).encode()
        info = {'type': 'file', 'uid': 998, 'gid': 998, 'mode': '0600', 'sha256': self.n['sha'](raw)}
        self.n.update(read=lambda _: raw, facts=lambda *a, **kw: info, PRESERVED_POLICY_SHA=self.n['sha'](raw))
        self.assertEqual(self.n['deployment_policy'](), info)
        for key, wrong in [('uid', 0), ('gid', 0), ('mode', '0644'), ('type', 'symlink'), ('sha256', '0' * 64)]:
            original = info[key]
            info[key] = wrong
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, 'preserved_policy_drift'):
                self.n['deployment_policy']()
            info[key] = original
        self.n['BINDINGS'] = {**self.n['BINDINGS'], 'implementationSha256': '0' * 64}
        with self.assertRaisesRegex(RuntimeError, 'preserved_policy_bindings'):
            self.n['deployment_policy']()

    def test_rollback_never_invokes_policy_removal_and_restores_current_release(self):
        root = self.root / 'runtime'
        root.mkdir()
        current = root / 'current'
        current.symlink_to(root / 'releases' / self.n['NEW'])
        policy = self.root / 'policy'
        policy.write_bytes(b'TEST-SYNTHETIC retained policy')
        calls = []
        def switch(target):
            calls.append(target)
            current.unlink()
            current.symlink_to(root / 'releases' / target)
        self.n.update(ROOT=root, POLICY=policy, desired=lambda *a: {}, assert_controls=lambda: None,
                      unchanged_data=lambda: {'stable': True}, recheck=lambda: None,
                      deployment_policy=lambda: calls.append('policy-checked'), switch=switch,
                      rollback_plan=lambda *a: {'removePolicySha256': None},
                      invoke=lambda *a, **kw: self.fail('policy command forbidden'))
        result = self.n['rollback'](self.root, {})
        self.assertEqual(result['status'], 'ROLLED_BACK_POLICY_PRESERVED')
        self.assertIn(self.n['OLD'], calls)
        self.assertEqual(policy.read_bytes(), b'TEST-SYNTHETIC retained policy')

    def test_next_full_slot_after_late_night_activation_is_next_weekday(self):
        n = namespace('readback.py')
        for at, expected in [('2026-11-18T23:14:00+08:00', '2026-11-19T10:30:00+00:00'),
                             ('2026-11-20T23:14:00+08:00', '2026-11-23T10:30:00+00:00')]:
            _, context = n['select_phase']([], datetime.fromisoformat(at), 'full')
            self.assertEqual(context['slotFrom'], expected)

    def helper(self):
        return b'''import hashlib,json,pathlib
def digest(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def bundle_path(name):
 return name == 'bundle-manifest.json'
def receive(kind):
 if True:
  for name in []:
   if not (judgment_path(name) if kind=='sync-judgment' else bundle_path(name)):raise ValueError('scope')
def verify_manifest(root):
 listed=set()
 for row in json.loads((root/'bundle-manifest.json').read_bytes())['files']:
  name=row['path'];p=root/name
  if digest(p)!=row['sha256']:raise ValueError('manifest')
  listed.add(name)
'''

    def test_native_gate_rejects_wrong_bytes_even_with_rehashed_manifest(self):
        raw = self.helper()
        self.n['BASELINE_CONTROLS'][str(self.n['ROOT'] / 'bin/imap-admin')]['sha256'] = self.n['sha'](raw)
        name = self.n['NEW_PATHS'][0]
        content = b'TEST-SYNTHETIC authorized bytes'
        self.n['EXTRA_PATH_SHA'] = {name: self.n['sha'](content)}
        gate = self.n['gate_namespace'](self.n['patch_gate'](raw))
        self.assertTrue(gate['bundle_path'](name))
        self.assertFalse(gate['bundle_path'](name + '.bak'))
        path = self.root / name
        path.parent.mkdir(parents=True)
        for data, accepted in [(content, True), (content + b'changed', False)]:
            path.write_bytes(data)
            (self.root / 'bundle-manifest.json').write_text(json.dumps({'files': [{'path': name, 'sha256': self.n['sha'](data)}]}))
            if accepted:
                gate['verify_manifest'](self.root)
            else:
                with self.assertRaisesRegex(ValueError, 'ops25 exact path sha'):
                    gate['verify_manifest'](self.root)


if __name__ == '__main__':
    unittest.main()
