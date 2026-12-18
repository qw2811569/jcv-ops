import gzip
import json
from pathlib import Path
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.n = {'__name__': 'ops23_probe_test', '__file__': str(HERE / 'probe.py')}
        for name in ['common.py', 'probe.py']:
            exec(compile((HERE / name).read_bytes(), str(HERE / name), 'exec'), self.n)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_error_projection_preserves_only_requested_fields(self):
        value = {'research': 'PRIVATE_RESEARCH_SENTINEL', 'report': {'message': 'original message',
                 'cause': {'message': 'original cause'}, 'stopDetail': {'code': 'C11', 'subcase': 'exact subcase'},
                 'research': 'PRIVATE_RESEARCH_SENTINEL'}}
        rows = self.n['errors'](value)
        row = next(item for item in rows if item['location'] == 'report')
        self.assertEqual(row['message']['value'], 'original message')
        self.assertEqual(row['cause.message']['value'], 'original cause')
        self.assertFalse(rows[0]['message']['present'])
        self.assertNotIn('PRIVATE_RESEARCH_SENTINEL', json.dumps(rows))
        secret = self.n['field']({'message': 'Bearer DO_NOT_EXPORT_SENTINEL'}, 'message')
        self.assertIsNone(secret['value'])
        self.assertNotIn('DO_NOT_EXPORT_SENTINEL', json.dumps(secret))

    def test_critical_set_uses_only_adopted_nonfixed_pb_peers(self):
        rows = [{'representative': {'code': '2883'}, 'valuation': {'method': 'pb', 'pb': {'mode': 'peer', 'peer': {'code': '2882'}}}},
                {'representative': {'code': '2330'}, 'valuation': {'method': 'pb', 'pb': {'mode': 'fixed'}}}]
        reps, peers, codes = self.n['critical_codes']({'directions': rows})
        self.assertEqual(reps, ['2330', '2883'])
        self.assertEqual(peers, ['2882'])
        self.assertEqual(codes, ['2330', '2882', '2883'])

    def test_native_close_cells_keep_html_x_and_absent_field_distinct(self):
        doc = {'tables': [{'fields': ['證券代號', '收盤價', '漲跌(+/-)', '漲跌價差'],
                           'data': [['2883', '10', 'X', '0.5'], ['2330', '20', '<p>+</p>', '1'],
                                    ['9999', '30', '-', '2']]}]}
        rows = self.n['close_rows'](doc, 'TWSE', ['2883', '2330'])
        self.assertEqual(rows[0]['漲跌(+/-)']['value'], 'X')
        self.assertEqual(rows[1]['漲跌(+/-)']['value'], '<p>+</p>')
        self.assertFalse(rows[0]['漲跌']['present'])
        missing = {'tables': [{'fields': ['證券代號', '收盤價'], 'data': [['2883', '10']]}]}
        row = self.n['close_rows'](missing, 'TWSE', ['2883'])[0]
        self.assertEqual(row['漲跌(+/-)'], {'present': False, 'value': None})

    def test_index_selection_never_substitutes_newest_unrelated_fetch(self):
        url = self.n['urls']('2026-11-18')['TWSE-close']
        attempt = {'start': {'startedAt': '2026-11-18T08:10:00Z'},
                   'finish': {'finishedAt': '2026-11-18T08:11:00Z', 'report': {'date': '2026-11-18', 'endpoints': None}}}
        rows = [{'url': url, 'sha256': 'a' * 64, 'fetchedAt': at}
                for at in ['2026-11-18T08:09:00Z', '2026-11-18T08:10:20Z', '2026-11-18T10:30:00Z']]
        chosen = self.n['selected_indices'](rows, attempt)
        self.assertEqual([row['fetchedAt'] for row in chosen], ['2026-11-18T08:10:20Z'])
        self.assertEqual(chosen[0]['association'], 'FETCH_TIME_WITHIN_ATTEMPT_NOT_DIRECT_BINDING')
        attempt['finish']['report']['endpoints'] = [{'url': url, 'rawSha256': 'b' * 64}]
        cached = {'url': url, 'sha256': 'b' * 64, 'fetchedAt': '2026-11-18T07:10:20Z'}
        self.assertEqual(self.n['selected_indices']([cached], attempt)[0]['association'], 'DIRECT_REPORT_ENDPOINT')

    def test_raw_cas_authenticates_decoded_and_compressed_bytes_readonly(self):
        self.n['DATA'] = self.root
        (self.root / 'raw').mkdir()
        raw = b'{"stat":"OK","marketStatus":"unknown"}'
        digest = self.n['sha'](raw)
        path = self.root / 'raw' / (digest + '.json.gz')
        compressed = gzip.compress(raw, mtime=0)
        path.write_bytes(compressed)
        row = {'sha256': digest, 'bytes': len(raw)}
        before = {p.name: p.read_bytes() for p in (self.root / 'raw').iterdir()}
        doc, actual = self.n['raw_document'](row)
        self.assertEqual(actual, self.n['sha'](compressed))
        self.assertEqual(doc['marketStatus'], 'unknown')
        self.assertEqual(before, {p.name: p.read_bytes() for p in (self.root / 'raw').iterdir()})
        with self.assertRaisesRegex(RuntimeError, 'probe_raw_content_sha'):
            self.n['raw_document']({**row, 'bytes': 1})
        with self.assertRaisesRegex(RuntimeError, 'probe_raw_sha_path'):
            self.n['raw_document']({'sha256': '../outside', 'bytes': 1})


if __name__ == '__main__':
    unittest.main()
