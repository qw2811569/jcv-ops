"""Offline boundary checks; temporary data only, no production/Node/network."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('ops11_export', Path(__file__).with_name('export-events.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ExportBoundary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1] / '.tmp')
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
        with self.assertRaises(OSError):
            module.export(self.ledger, self.data, self.output)
        self.assertTrue(path.is_symlink())

    def test_encoded_secret_is_rejected_without_echo(self):
        self.record({'\u0074oken': 'CANARY_SECRET_NOT_REAL'})
        with self.assertRaisesRegex(RuntimeError, '^secret_pattern$'):
            module.export(self.ledger, self.data, self.output)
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
                marker.mkdir()
                marker.rmdir()
            return rows
        with patch.object(module, 'collect', changing):
            with self.assertRaisesRegex(RuntimeError, 'source_changed_retry_after_writer'):
                module.export(self.ledger, self.data, self.output)
        self.assertEqual(list(self.output.glob('batch-*')), [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
