#!/usr/bin/env python3
"""Synthetic offline tests only. Never dispatch SSH or read production paths."""
from datetime import datetime, timedelta
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, HERE / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


probe = load('ops24_reader', 'probe-adoption-retry.py')
client = load('ops24_client', 'outer-probe-adoption-retry.py')


class ReaderBoundary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='TEST-SYNTHETIC-ops24-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_read_does_not_update_atime_and_rejects_symlink(self):
        path = self.root / 'source'
        path.write_bytes(b'TEST-SYNTHETIC private content')
        os.utime(path, ns=(1_000_000_000, 2_000_000_000))
        before = path.stat()
        self.assertEqual(probe.read(path), b'TEST-SYNTHETIC private content')
        self.assertEqual(path.stat().st_atime_ns, before.st_atime_ns)
        link = self.root / 'link'
        link.symlink_to(path)
        with self.assertRaises(OSError):
            probe.read(link)

    def test_missing_unreadable_and_hash_mismatch_are_distinct(self):
        with patch.object(probe, 'access', return_value=False):
            self.assertEqual(probe.facts(self.root / 'missing')['reasonCode'], 'ENOENT')
            path = self.root / 'file'
            path.write_bytes(b'TEST-SYNTHETIC')
            row = probe.facts(path, '0' * 64)
            self.assertTrue(row['exists'])
            self.assertFalse(row['schedulerReadable'])
            self.assertFalse(row['hashMatch'])
            self.assertNotIn('TEST-SYNTHETIC', json.dumps(row))

    def synthetic_pending(self, root):
        value = {'schema': 'imap.ledger-adoption-pending/v1', 'repositoryRoot': str(root),
                 'asOfDate': '2026-11-17', 'now': '2026-11-17T02:00:00+08:00',
                 'input': {'judgment': {}, 'judgmentBytes': '{}', 'rubric': {}, 'rubricBytes': '{}',
                           'evaluationDate': '2026-11-17', 'runDate': '2026-11-17'}}
        raw = json.dumps(value).encode()
        return raw + b' ' * (307825 - len(raw))

    def validate_synthetic(self, raw):
        real_sha = probe.sha
        def test_sha(data):
            return 'e044b42e' + '0' * 56 if data == raw else real_sha(data)
        with patch.object(probe, 'BASE', self.root), patch.object(probe, 'sha', side_effect=test_sha), \
                patch.object(probe, 'JUDGMENT', real_sha(b'{}')):
            return probe.pending(raw)

    def test_pending_drift_stops_before_json_and_never_prints_content(self):
        with self.assertRaisesRegex(RuntimeError, '^pending_source_changed$'):
            probe.pending(b'TEST-SYNTHETIC do not output')
        summary, _ = self.validate_synthetic(self.synthetic_pending(self.root))
        self.assertEqual(summary['judgment']['sha256'], probe.sha(b'{}'))
        self.assertNotIn('judgmentBytes', summary)
        self.assertNotIn('input', summary)

    def test_pending_object_mismatch_and_root_escape_stop(self):
        raw = self.synthetic_pending(self.root).replace(b'"judgment": {}', b'"judgment": []')
        with self.assertRaisesRegex(RuntimeError, 'pending_bytes_object_mismatch'):
            self.validate_synthetic(raw)
        with self.assertRaisesRegex(RuntimeError, 'path_outside_scope'):
            self.validate_synthetic(self.synthetic_pending(Path('/etc')))

    def test_windows_include_forward_budget_and_ops23_attestation(self):
        now = datetime(2026, 11, 18, 1, 0, tzinfo=ZoneInfo('Asia/Taipei'))
        probe.window((now + timedelta(seconds=200)).isoformat(), now)
        for hour, minute in [(1, 3), (1, 5), (1, 34), (15, 10), (16, 40), (18, 29), (20, 0), (22, 40), (0, 15)]:
            unsafe = now.replace(hour=hour, minute=minute)
            with self.assertRaisesRegex(RuntimeError, 'scheduled_window'):
                probe.window((unsafe + timedelta(seconds=200)).isoformat(), unsafe)
        with self.assertRaisesRegex(RuntimeError, 'quiet_window_required'):
            probe.window((now + timedelta(seconds=20)).isoformat(), now)

    def test_event_layouts_keys_and_no_content_export(self):
        key = 'a' * 64
        for layout, kind, value in [('', 'adoption', {'key': key}), ('events', 'adoption-intent', {'outboxKey': probe.KEY}),
                                     ('events', 'outbox-completed', {'adoptionKey': key, 'outboxKey': probe.KEY})]:
            directory = self.root / layout / kind
            directory.mkdir(parents=True)
            value['TEST-SYNTHETIC-PRIVATE'] = 'must not leave reader'
            raw = json.dumps(value).encode()
            (directory / (probe.sha(raw) + '.json')).write_bytes(raw)
        with patch.object(probe, 'access', return_value=True):
            rows = probe.events(self.root, key)
        self.assertEqual(sum(len(row['matches']) for row in rows), 3)
        self.assertNotIn('must not leave reader', json.dumps(rows))
        self.assertNotIn('TEST-SYNTHETIC-PRIVATE', json.dumps(rows))

    def test_other_outbox_with_same_adoption_key_is_not_target_completed(self):
        directory = self.root / 'outbox-completed'
        directory.mkdir()
        raw = json.dumps({'outboxKey': 'b' * 64, 'adoptionKey': 'a' * 64}).encode()
        (directory / (probe.sha(raw) + '.json')).write_bytes(raw)
        with patch.object(probe, 'access', return_value=True):
            rows = probe.events(self.root, 'a' * 64)
        self.assertEqual(sum(len(row['matches']) for row in rows), 0)

    def test_completed_priority_checks_survive_later_config_failure(self):
        data, base = self.root / 'data', self.root / 'releases'
        saved = base / 'old'
        saved.mkdir(parents=True)
        directory = data / 'runs/ledger-adoptions'
        directory.mkdir(parents=True)
        raw = self.synthetic_pending(saved)
        (directory / (probe.KEY + '.json')).write_bytes(raw)
        result = {}
        policy = {'files': {probe.FIXTURE: '0' * 64}, 'adoptionKey': 'b' * 64}
        with patch.object(probe, 'BASE', base), patch.object(probe, 'DATA', data), \
                patch.object(probe, 'access', return_value=True), \
                patch.object(probe, 'pending', return_value=({'repositoryRoot': str(saved)}, {})), \
                patch.object(probe, 'paths_from_units', side_effect=RuntimeError('TEST_SYNTHETIC_config_failure')):
            with self.assertRaises(RuntimeError):
                probe.collect(policy, {}, result)
        self.assertIn('repositoryRoot', result)
        self.assertFalse(result['terminal']['exists'])
        self.assertEqual(result['terminal']['reasonCode'], 'ENOENT')

    def test_active_writer_or_changed_identity_refused(self):
        values = {'LoadState': 'loaded', 'ActiveState': 'inactive', 'SubState': 'dead', 'MainPID': '0',
                  'ControlPID': '0', 'Job': '', 'User': 'jcv-imap', 'Group': 'jcv-imap',
                  'DynamicUser': 'no', 'SupplementaryGroups': ''}
        with patch.object(probe, 'show', return_value=values):
            self.assertEqual(len(probe.units()), len(probe.SERVICES))
        for changed in [{'ActiveState': 'active'}, {'MainPID': '42'}, {'Job': '25'}, {'User': 'root'}]:
            with patch.object(probe, 'show', return_value={**values, **changed}):
                with self.assertRaises(RuntimeError):
                    probe.units()

    def test_config_exports_only_paths_and_rejects_extra_files(self):
        config = b'IMAP_REPO_ROOT=/opt/jcv-imap/current\nIMAP_DATA_ROOT=/var/lib/jcv-imap\nIMAP_LEDGER_ROOT=/var/lib/jcv-imap/prediction-ledger\n'
        unit = {'Environment': 'SECRET=TEST-SYNTHETIC-NOT-EXPORTED IMAP_LEDGER_ROOT=/var/lib/jcv-imap/old',
                'EnvironmentFiles': '/etc/jcv-imap-ledger.conf (ignore_errors=yes)'}
        values = {name: unit for name in ['jcv-imap.service', 'jcv-imap-ledger.service']}
        policy = {'wrapperSha256': {}}
        with patch.object(probe, 'read', return_value=config):
            result = probe.paths_from_units(values, policy)
            self.assertNotIn('TEST-SYNTHETIC', json.dumps(result))
            self.assertEqual(result['jcv-imap.service']['effectivePaths']['IMAP_LEDGER_ROOT'], '/var/lib/jcv-imap/prediction-ledger')
            with self.assertRaisesRegex(RuntimeError, 'environment_file_chain_changed'):
                probe.paths_from_units({name: {**unit, 'EnvironmentFiles': '/other'} for name in values}, policy)

    def test_consumer_commands_determine_actual_ledger_or_unknown(self):
        config = b'IMAP_REPO_ROOT=/opt/jcv-imap/current\nIMAP_DATA_ROOT=/var/lib/jcv-imap\nIMAP_LEDGER_ROOT=/var/lib/jcv-imap/other-ledger\n'
        wrapper = b'TEST-SYNTHETIC wrapper'
        unit = {'Environment': '', 'EnvironmentFiles': '/etc/jcv-imap-ledger.conf (ignore_errors=yes)'}
        daily = '/bin/sh -c exec node "' + probe.IMAP + 'ledger/daily.mjs" --close-previous-day --root "$IMAP_DATA_ROOT" --ledger-root "$IMAP_LEDGER_ROOT"'
        values = {'jcv-imap.service': {**unit, 'ExecStart': '{ path=/opt/jcv-imap/bin/run-production.sh ; argv[]=/opt/jcv-imap/bin/run-production.sh live ; ignore_errors=no ; }'},
                  'jcv-imap-ledger.service': {**unit, 'ExecStart': '{ path=/bin/sh ; argv[]=' + daily + ' ; ignore_errors=no ; }',
                                               'WorkingDirectory': '/opt/jcv-imap/current'}}
        def read_config(path, *args):
            return config if str(path) == '/etc/jcv-imap-ledger.conf' else wrapper
        with patch.object(probe, 'read', side_effect=read_config):
            legacy = probe.paths_from_units(values, {'wrapperSha256': {probe.sha(wrapper): 'runtime-default'}})
            self.assertFalse(legacy['commandEvidence']['sameLedger'])
            explicit = probe.paths_from_units(values, {'wrapperSha256': {probe.sha(wrapper): 'explicit-ledger-root'}})
            self.assertTrue(explicit['commandEvidence']['sameLedger'])
            bash = {key: dict(value) for key, value in values.items()}
            bash['jcv-imap.service']['ExecStart'] = bash['jcv-imap.service']['ExecStart'].replace('argv[]=', 'argv[]=/usr/bin/bash ')
            same = probe.paths_from_units(bash, {'wrapperSha256': {probe.sha(wrapper): 'explicit-ledger-root'}})
            self.assertTrue(same['commandEvidence']['sameLedger'])
            extra = {key: dict(value) for key, value in values.items()}
            extra['jcv-imap.service']['ExecStart'] = extra['jcv-imap.service']['ExecStart'].replace(' live ;', ' live --execution-slot full ;')
            same = probe.paths_from_units(extra, {'wrapperSha256': {probe.sha(wrapper): 'explicit-ledger-root'}})
            self.assertTrue(same['commandEvidence']['sameLedger'])
            extra['jcv-imap.service']['ExecStart'] = extra['jcv-imap.service']['ExecStart'].replace('--execution-slot full', '--ledger-root /var/lib/jcv-imap/override')
            unknown = probe.paths_from_units(extra, {'wrapperSha256': {probe.sha(wrapper): 'explicit-ledger-root'}})
            self.assertIsNone(unknown['commandEvidence']['sameLedger'])
            unknown = probe.paths_from_units(values, {'wrapperSha256': {}})
            self.assertIsNone(unknown['commandEvidence']['sameLedger'])
            altered = {key: dict(value) for key, value in values.items()}
            altered['jcv-imap-ledger.service']['ExecStart'] = altered['jcv-imap-ledger.service']['ExecStart'].replace('$IMAP_LEDGER_ROOT', '/var/lib/jcv-imap/override')
            unknown = probe.paths_from_units(altered, {'wrapperSha256': {probe.sha(wrapper): 'explicit-ledger-root'}})
            self.assertIsNone(unknown['commandEvidence']['sameLedger'])

    def test_transport_is_fixed_and_in_memory_only(self):
        command = client.ssh_command(b'# TEST-SYNTHETIC', b'{}', '2026-11-18T01:03:00+08:00')
        self.assertIn('StrictHostKeyChecking=yes', command)
        self.assertIn('HostKeyAlias=compute.6713727124463636319', command)
        self.assertEqual(command[-2], 'chenkuichen@34.80.207.76')
        self.assertTrue(command[-1].startswith('sudo -n /usr/bin/python3 -I -B -c '))
        self.assertNotIn('scp', command)

    def test_collect_keeps_saved_root_and_prioritizes_missing_terminal(self):
        data, base = self.root / 'data', self.root / 'releases'
        saved, current = base / 'old', base / 'new'
        for path in [saved, current, data / 'prediction-ledger', data / 'runs/ledger-adoptions']:
            path.mkdir(parents=True)
        (base / 'current').symlink_to(current)
        reference = 'docs/TEST-SYNTHETIC-reference.md'
        (saved / reference).parent.mkdir()
        (saved / reference).write_bytes(b'TEST-SYNTHETIC private research')
        raw = self.synthetic_pending(saved)
        pending_path = data / 'runs/ledger-adoptions' / (probe.KEY + '.json')
        pending_path.write_bytes(raw)
        summary = {'repositoryRoot': str(saved)}
        paths = {name: {'effectivePaths': {'IMAP_LEDGER_ROOT': str(data / 'prediction-ledger')}}
                 for name in ['jcv-imap.service', 'jcv-imap-ledger.service']}
        paths['commandEvidence'] = {'dailyLedgerRoot': str(data / 'prediction-ledger'), 'sameLedger': True}
        policy = {'files': {probe.FIXTURE: '0' * 64, reference: probe.sha((saved / reference).read_bytes())},
                  'sourceCommit': 'a' * 40, 'adoptionKey': 'b' * 64}
        with patch.object(probe, 'BASE', base), patch.object(probe, 'DATA', data), \
                patch.object(probe, 'access', return_value=True), \
                patch.object(probe, 'pending', return_value=(summary, {})), \
                patch.object(probe, 'paths_from_units', return_value=paths):
            result = probe.collect(policy, {})
        self.assertFalse(result['terminal']['exists'])
        self.assertFalse(result['repositoryRoot']['isCurrentDestination'])
        self.assertEqual(result['repositoryRoot']['resolvedPath'], str(saved))
        self.assertFalse(result['referenceHashesChecked'])
        self.assertTrue(result['references'][0]['exists'])
        self.assertIsNone(result['references'][0]['sha256'])
        self.assertEqual(pending_path.read_bytes(), raw)
        self.assertFalse((data / 'prediction-ledger/.writer').exists())

    def test_source_manifest_binds_all_four_ancestors_and_c_approval(self):
        policy = json.loads((HERE / 'ops24-references.json.in').read_bytes())
        self.assertEqual(policy['sourceCommit'], '3b0a86db66401162299c3823e4683941f4f2048e')
        self.assertEqual(policy['files'][probe.FIXTURE], '9bd643e023503f021b927fbdde22b43f59ca1c133c34ebb0cb401b8e5a5a2889')
        self.assertEqual(policy['files'][probe.IMAP + 'research/judgment/2026-10-09-c.json'], probe.JUDGMENT)
        for name in ['2026-10-09-b', '2026-10-09-a', '2026-10-08-legacy929']:
            self.assertIn(probe.IMAP + 'research/judgment/' + name + '.json', policy['files'])

    def test_remote_exception_never_prints_message_or_stack(self):
        import contextlib
        import io
        output = io.StringIO()
        with patch.object(probe, 'identity', side_effect=ValueError('TEST-SYNTHETIC sensitive stack')):
            with contextlib.redirect_stdout(output):
                self.assertEqual(probe.main({}, ''), 2)
        value = json.loads(output.getvalue())
        self.assertEqual(value['reasonCode'], 'ValueError')
        self.assertNotIn('TEST-SYNTHETIC', output.getvalue())


if __name__ == '__main__':
    unittest.main(verbosity=2)
