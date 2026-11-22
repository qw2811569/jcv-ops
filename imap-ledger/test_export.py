"""Offline boundary checks; temporary data only, no production/Node/network."""
import importlib.util
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import tracemalloc
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('ops11_export', Path(__file__).with_name('export-events.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ExportBoundary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / 'data'
        self.ledger = self.data / 'prediction-ledger'
        self.directory = self.ledger / 'failure'
        self.directory.mkdir(parents=True)
        (self.data / 'runs').mkdir()
        self.output = Path(self.tmp.name) / 'exports'

    def record(self, value):
        raw = (json.dumps(value) + '\n').encode()
        path = self.directory / (module.sha(raw) + '.json')
        path.write_bytes(raw)
        return path, raw

    def test_original_bytes_incremental_dedup_and_auxiliary_source_path(self):
        path, raw = self.record({'code': 'ledger_failed', 'asOfDate': '2026-11-15'})
        auxiliary = self.data / 'runs/ledger-adoptions'
        auxiliary.mkdir()
        aux_raw = b'{ "schema": "synthetic-adoption" }\n'
        (auxiliary / ('a' * 64 + '.json')).write_bytes(aux_raw)
        first = module.export(self.ledger, self.data, self.output)
        self.assertEqual(first['eventCount'], 2)
        manifest = json.loads((Path(first['directory']) / 'manifest.json').read_bytes())
        for row in manifest['files']:
            exported = (Path(first['directory']) / 'events' / row['path']).read_bytes()
            self.assertEqual(module.sha(exported), row['sha256'])
        self.assertEqual((Path(first['directory']) / 'events/failure' / path.name).read_bytes(), raw)
        self.assertEqual([row['sourcePath'] for row in manifest['files'] if row['path'].startswith('runs/')],
                         ['runs/ledger-adoptions/' + 'a' * 64 + '.json'])
        second = module.export(self.ledger, self.data, self.output)
        self.assertEqual(second['eventCount'], 0)
        self.assertFalse(second['backupSuccessful'])
        self.assertEqual(path.read_bytes(), raw)

    def test_live_or_dangling_writer_is_rejected_without_removal(self):
        marker = self.ledger / '.writer'
        marker.symlink_to('missing')
        with self.assertRaisesRegex(RuntimeError, 'ledger_busy'):
            module.export(self.ledger, self.data, self.output)
        self.assertTrue(marker.is_symlink())
        self.assertEqual(list(self.output.glob('batch-*')), [])

    def test_hash_tamper_and_symlink_are_rejected(self):
        path, _ = self.record({'code': 'ledger_failed'})
        path.write_text('{}')
        with self.assertRaisesRegex(RuntimeError, 'source_hash_mismatch'):
            module.export(self.ledger, self.data, self.output)
        path.unlink()
        path.symlink_to(self.data / 'missing')
        with self.assertRaisesRegex(RuntimeError, 'source_not_regular'):
            module.export(self.ledger, self.data, self.output)
        self.assertTrue(path.is_symlink())

    def test_encoded_secret_is_rejected_without_echo(self):
        self.record({'\u0074oken': 'CANARY_SECRET_NOT_REAL'})
        with self.assertRaisesRegex(RuntimeError, '^secret_pattern$'):
            module.export(self.ledger, self.data, self.output)
        self.assertEqual(list(self.output.glob('batch-*')), [])

    def test_full_p4_path_policy_rejects_plain_and_encoded_references(self):
        for reference in ['/synthetic/.ssh/id_rsa', '/synthetic/.aws/config',
                          '/synthetic/.config/gcloud/config', '/synthetic/signing.pem',
                          r'C:\synthetic\.ssh\id_rsa', '%2Fsynthetic%2F.ssh%2Fid_rsa']:
            with self.subTest(reference=reference):
                raw = json.dumps({'reference': reference}).encode()
                with self.assertRaisesRegex(RuntimeError, '^secret_pattern$'):
                    module.assert_nonsecret(raw)

    def test_chinese_adjacent_patterns_and_unicode_whitespace_are_rejected(self):
        references = ['說明sk-' + 'x' * 16, '中文.env中文', '授權Bearer synthetic',
                      '備註ghp_' + 'x' * 16, '代碼AKIA' + 'A' * 16,
                      'Bearer\u00a0synthetic', 'Bearer\u202fsynthetic',
                      '授權Bearer\u00a0synthetic', '授權Bearer\ufeffsynthetic']
        for index, reference in enumerate(references):
            for escaped in [False, True]:
                with self.subTest(index=index, escaped=escaped):
                    raw = json.dumps({'reference': reference}, ensure_ascii=escaped).encode()
                    with self.assertRaisesRegex(RuntimeError, '^secret_pattern$'):
                        module.assert_nonsecret(raw)

    def test_escaped_marker_after_backslash_newline_cannot_be_exported(self):
        prefix = '"a' + '\\' + '\n' + 'b" "'
        for hidden in [r'\u0074oken', r'\u0073k-' + 'x' * 16]:
            path, _ = self.record({'note': prefix + hidden + '"'})
            with self.assertRaisesRegex(RuntimeError, '^secret_pattern$'):
                module.export(self.ledger, self.data, self.output)
            path.unlink()
        self.assertEqual(list(self.output.glob('batch-*')), [])

    def test_python_union_keeps_pre_dotall_newline_rejections(self):
        # Python intentionally rejects more than P4: no parity fixture for this.
        prefix = '"a' + '\\' + '\n' + '"'
        for hidden in [r'\u0074oken', r'\u0073k-' + 'x' * 16]:
            path, _ = self.record({'note': prefix + hidden + '"'})
            with self.assertRaisesRegex(RuntimeError, '^secret_pattern$'):
                module.export(self.ledger, self.data, self.output)
            path.unlink()
        self.assertEqual(list(self.output.glob('batch-*')), [])

    def test_writer_between_passes_cannot_publish_batch(self):
        self.record({'code': 'ledger_failed'})
        original = module.collect
        calls = 0
        def changing(*args):
            nonlocal calls
            calls += 1
            rows = original(*args)
            if calls == 1:
                marker = self.ledger / '.writer'
                previous = self.ledger.stat()
                marker.mkdir()
                marker.rmdir()
                # Both writes can land in one filesystem timestamp tick.
                os.utime(self.ledger, ns=(previous.st_atime_ns, previous.st_mtime_ns - 1_000_000_000))
            return rows
        with patch.object(module, 'collect', changing):
            with self.assertRaisesRegex(RuntimeError, 'source_changed_retry_after_writer'):
                module.export(self.ledger, self.data, self.output)
        self.assertEqual(list(self.output.glob('batch-*')), [])
        self.assertEqual(list(self.output.glob('.pending-*')), [])

    def test_mutable_module_failure_keeps_each_exported_version(self):
        module_path = self.data / 'runs/ledger-module-failure.json'
        old = b'{ "reportStatus": "ledger_failed", "asOfDate": "2026-11-14" }\n'
        new = b'{ "reportStatus": "ledger_failed", "asOfDate": "2026-11-15" }\n'
        module_path.write_bytes(old)
        first = module.export(self.ledger, self.data, self.output)
        module_path.write_bytes(new)
        second = module.export(self.ledger, self.data, self.output)
        module_path.unlink()
        third = module.export(self.ledger, self.data, self.output)
        self.assertEqual([first['eventCount'], second['eventCount'], third['eventCount']], [1, 1, 0])
        for result, raw in [(first, old), (second, new)]:
            batch = Path(result['directory'])
            row, = json.loads((batch / 'manifest.json').read_bytes())['files']
            self.assertEqual(row['sourcePath'], 'runs/ledger-module-failure.json')
            self.assertEqual((batch / 'events' / row['path']).read_bytes(), raw)
            self.assertEqual(row['sha256'], module.sha(raw))

    def test_disappearing_immutable_event_still_blocks_export(self):
        path, _ = self.record({'code': 'ledger_failed'})
        module.export(self.ledger, self.data, self.output)
        path.unlink()
        with self.assertRaisesRegex(RuntimeError, 'source_event_disappeared'):
            module.export(self.ledger, self.data, self.output)
        self.assertEqual(len(list(self.output.glob('batch-*'))), 1)

    def test_old_mutable_copy_is_hash_checked_after_source_changes(self):
        module_path = self.data / 'runs/ledger-module-failure.json'
        old = b'{"reportStatus":"ledger_failed","asOfDate":"2026-11-14"}\n'
        module_path.write_bytes(old)
        first = module.export(self.ledger, self.data, self.output)
        batch = Path(first['directory'])
        row, = json.loads((batch / 'manifest.json').read_bytes())['files']
        (batch / 'events' / row['path']).write_bytes(b'{}\n')
        module_path.write_bytes(b'{"reportStatus":"ledger_failed","asOfDate":"2026-11-15"}\n')
        with self.assertRaisesRegex(RuntimeError, 'previous_export_drift'):
            module.export(self.ledger, self.data, self.output)

    def test_inventory_does_not_retain_all_source_bytes(self):
        total = 0
        for index in range(16):
            _, raw = self.record({'code': 'ledger_failed', 'index': index, 'detail': 'x' * 65536})
            total += len(raw)
        del raw
        tracemalloc.start()
        try:
            inventory = module.collect(self.ledger, self.data)
            retained, _ = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertEqual(len(inventory), 16)
        self.assertLess(retained, total // 2, 'inventory must retain metadata rather than the history payload')

    def test_persistent_prior_day_report_is_ready_after_reboot(self):
        directory = self.ledger / 'daily'
        directory.mkdir()
        now = datetime.fromisoformat('2026-11-16T08:00:00+08:00')
        self.assertFalse(module.daily_ready(self.ledger, now))
        raw = b'{"schema":"imap.daily-blindspot/v1","asOfDate":"2026-11-15"}\n'
        (directory / (module.sha(raw) + '.json')).write_bytes(raw)
        self.assertTrue(module.daily_ready(self.ledger, now))
        self.assertFalse(module.daily_ready(self.ledger, datetime.fromisoformat('2026-11-17T08:00:00+08:00')))


if __name__ == '__main__':
    unittest.main(verbosity=2)
