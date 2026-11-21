"""OPS-38 local control tests. Do not run the compiled remote wrapper."""
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
OPERATE = {'__file__': str(HERE / 'operate.py'), '__name__': 'ops38_test_operate'}
exec(compile((HERE / 'operate.py').read_bytes(), 'operate.py', 'exec'), OPERATE)
FILES = OPERATE['source_bytes']()
INSPECT = {'__name__': 'ops38_test_inspect'}
exec(compile(FILES['inspect.py'] + b'\n' + FILES['stop-history.py'], 'inspect.py', 'exec'), INSPECT)
CONTROL = {'__name__': 'ops38_test_control', 'INSPECT': INSPECT}
exec(compile(FILES['control.py'] + b'\n' + FILES['sender/native.py'], 'native.py', 'exec'), CONTROL)


class SenderControl(unittest.TestCase):
    def test_seal_validates_every_action_without_ssh(self):
        pin = OPERATE['sha'](OPERATE['MANIFEST'].read_bytes())
        files = OPERATE['pinned'](pin)
        for action in OPERATE['ACTIONS']:
            with self.subTest(action=action):
                wrapper = OPERATE['native_wrapper'](files, action, pin)
                compile(wrapper, 'ssh-wrapper', 'exec')
                self.assertIn(f"controller['sender_main']({action!r})", wrapper)
                self.assertLess(len(wrapper.encode()), 120_000)
        with tempfile.TemporaryDirectory() as root:
            manifest = Path(root) / 'drifted.manifest'
            manifest.write_bytes(OPERATE['MANIFEST'].read_bytes() + b' ')
            with patch.dict(OPERATE, MANIFEST=manifest):
                with self.assertRaisesRegex(ValueError, 'control_manifest_or_sources_drift'):
                    OPERATE['pinned'](pin)

    def test_cutoff_does_not_rewrite_ids_text_or_already_closed_results(self):
        state = {'schema': 'imap.monitor/v1', 'outbox': [
            {'state': 'disabled', 'id': 'old', 'text': 'old text', 'attempts': 4},
            {'state': 'dispatching', 'id': 'uncertain', 'text': 'in flight'},
            {'state': 'sent', 'id': 'done', 'text': 'confirmed'},
        ], 'namespace': 'unchanged'}
        self.assertEqual(CONTROL['preserve_queue'](state), 2)
        self.assertEqual(CONTROL['preserve_queue'](state), 0)
        self.assertEqual(state['unconfirmed'], 2)
        self.assertEqual(state['namespace'], 'unchanged')
        self.assertEqual(state['outbox'], [
            {'state': 'unconfirmed', 'id': 'old', 'text': 'old text', 'attempts': 4,
             'ops38DeliveryDisposition': 'preactivation_not_replayed'},
            {'state': 'unconfirmed', 'id': 'uncertain', 'text': 'in flight',
             'ops38DeliveryDisposition': 'preactivation_delivery_unconfirmed'},
            {'state': 'sent', 'id': 'done', 'text': 'confirmed'},
        ])

    def test_no_stage_or_activate_when_broker_check_fails(self):
        def offline(_):
            raise RuntimeError('approved_broker_socket_unavailable')

        with patch.dict(CONTROL, current_snapshot=dict, scope=lambda _: None,
                        assert_timers=lambda _: None, broker_check=offline,
                        save=lambda *args: self.fail('no writes without broker')):
            for action in ['inspect', 'backup', 'stage', 'activate']:
                with self.subTest(action=action):
                    with self.assertRaisesRegex(RuntimeError, 'approved_broker_socket_unavailable'):
                        CONTROL['apply'](action)

    def test_live_scope_cannot_accept_extra_bind_or_missing_reader(self):
        fields = {'liveFlagsPresent': True, 'ExecStartPreCount': 0, 'TemporaryFileSystem': '/run:ro',
                  'RestrictAddressFamilies': 'AF_UNIX'}
        main, heartbeat = CONTROL['MONITORS']
        units = {
            main: {**fields, 'DropInPaths': str(CONTROL['dropin'](main)),
                   'BindReadOnlyPaths': '/run/jcv-imap-reader:/run/jcv-imap-reader:rbind /run/jcv-imap-alert'},
            heartbeat: {**fields, 'DropInPaths': str(CONTROL['dropin'](heartbeat)),
                        'BindReadOnlyPaths': '-/run/jcv-imap-alert:/run/jcv-imap-alert:rbind'},
        }
        with patch.dict(CONTROL, scope=lambda *_args, **_kwargs: None):
            CONTROL['effective_candidate']({'units': units})
            for binds in ['/run/jcv-imap-alert', '/run/jcv-imap-reader /run/jcv-imap-alert /run/anything-else']:
                units[main]['BindReadOnlyPaths'] = binds
                with self.assertRaisesRegex(RuntimeError, 'sender_effective_scope'):
                    CONTROL['effective_candidate']({'units': units})

    def test_history_windows_cover_weekend_and_evening_publishers(self):
        for when in ('2026-11-22T01:14:00+08:00', '2026-11-23T18:44:00+08:00'):
            INSPECT['history_window'](datetime.fromisoformat(when))
        for when in ('2026-11-22T10:05:00+08:00', '2026-11-23T18:24:00+08:00',
                     '2026-11-22T01:26:45+08:00', '2026-11-23T15:44:00+08:00'):
            with self.subTest(when=when), self.assertRaises(INSPECT['HistoryWait']):
                INSPECT['history_window'](datetime.fromisoformat(when))


if __name__ == '__main__':
    unittest.main(verbosity=2)
