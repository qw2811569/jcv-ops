"""Isolated checks for OPS-28's closed transport and unchanged helper."""
import datetime
from pathlib import Path
import runpy
import unittest
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent


class JC93Tests(unittest.TestCase):
    def load(self, action):
        transport = runpy.run_path(str(HERE / 'outer-operate-ops28.py'))
        source = {name: (HERE.parent / name).read_bytes() for name in transport['SOURCES']}
        raw = transport['native_source'](source, action)
        namespace = {}
        exec(compile(raw, '<ops28-test>', 'exec'), namespace)
        return transport, source, raw, namespace

    def test_sealed_actions_fit_and_are_closed(self):
        transport, source, _, _ = self.load('stage')
        ssh = {'__name__': 'test', '__file__': str(HERE.parent / transport['SSH'])}
        exec(compile(source[transport['SSH']], '<test-ssh>', 'exec'), ssh)
        for action in transport['SUCCESS']:
            with self.subTest(action=action):
                native = transport['native_source'](source, action)
                argv = ssh['ssh_command'](native, b'{}', None)
                self.assertLess(len(argv[-1].encode()), 120000)
        self.assertTrue({'assemble', 'install', 'probe'}.isdisjoint(transport['SUCCESS']))

    def test_helper_remains_in_place_and_drift_stops(self):
        _, _, _, native = self.load('stage')
        helper = b'isolated helper fixture'
        path = native['HELPER']
        native['BASELINE_CONTROLS'][str(path)]['sha256'] = native['sha'](helper)
        calls = []
        native['trusted'] = lambda file, mode: helper
        native['_shared_replace'] = lambda *args: calls.append(args)
        native['replace_control'](path, helper, '0755')
        native['replace_control'](native['APPROVED'], b'approved', '0644')
        self.assertEqual(calls, [(native['APPROVED'], b'approved', '0644')])
        self.assertEqual(native['EXTRA_PATHS'], [])
        self.assertEqual(len(native['EXISTING_EXCEPTIONS']), 27)
        with self.assertRaisesRegex(RuntimeError, 'ops28_helper_drift'):
            native['replace_control'](path, b'drift', '0755')

    def test_production_write_windows(self):
        _, _, _, native = self.load('stage')
        zone = ZoneInfo('Asia/Taipei')
        for time, allowed in [('11:13', False), ('11:14', True), ('11:35', False), ('11:44', True),
                              ('15:14', False), ('16:44', False), ('18:20', False)]:
            at = datetime.datetime.fromisoformat('2026-11-20T' + time).replace(tzinfo=zone)
            with self.subTest(time=time):
                if allowed:
                    native['window'](at, 'stage')
                else:
                    with self.assertRaises(native['WindowWait']):
                        native['window'](at, 'stage')


if __name__ == '__main__':
    unittest.main()
