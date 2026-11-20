"""Exercise OPS-34's transport assembly and natural-readback contracts without SSH."""
from argparse import Namespace
from contextlib import redirect_stdout
from datetime import datetime
import io
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
OPS = runpy.run_path(str(HERE / 'outer-operate-ops34.py'))
CONTROL = OPS['CONTROL']
PIN = OPS['sha'](CONTROL.read_bytes())
SOURCE = OPS['sources'](CONTROL, PIN)
POINT = '/opt/jcv-imap/backups/ops34-20261121T111400+0800-12345678'


class JC96Tests(unittest.TestCase):
    def setUp(self):
        self.transport = OPS['transport'](SOURCE)

    def profile(self, action='stage'):
        return OPS['native_profile'](self.transport, SOURCE, action)

    def test_remote_command_length_and_native_scope(self):
        ssh = {'__name__': 'test', '__file__': OPS['SSH']}
        exec(compile(SOURCE[OPS['SSH']], OPS['SSH'], 'exec'), ssh)
        for action in self.transport['SUCCESS']:
            with self.subTest(action=action):
                source = self.transport['native_source'](SOURCE, action)
                options = {'action': action, 'restore_point': POINT, 'phase': '18:30' if action == 'readback' else None}
                argv = ssh['ssh_command'](source, json.dumps(options).encode(), None)
                self.assertLess(len(argv[-1].encode()), 120000)
                native = self.profile(action)
                self.assertEqual(native['TASK'], 'ops34')
                self.assertEqual(native['NEW_FILES'], 1416)
                self.assertEqual(native['OLD_FILES'], 1415)
        self.assertEqual(set(self.transport['SUCCESS']), set(OPS['ORDER']) | {'ledger-readback', 'readback', 'rollback'})

    def test_weekend_start_and_rollback_windows(self):
        n = self.profile()
        zone = ZoneInfo('Asia/Taipei')
        for day, time, action, allowed in [
            ('21', '09:13', 'backup', False), ('21', '10:00', 'backup', False),
            ('21', '11:14', 'stage', True), ('22', '11:44', 'activate', True),
            ('22', '11:35', 'activate', False), ('23', '11:14', 'backup', False),
            ('23', '11:14', 'rollback', True), ('23', '11:35', 'rollback', False),
        ]:
            with self.subTest(day=day, time=time, action=action):
                at = datetime.fromisoformat(f'2026-11-{day}T{time}').replace(tzinfo=zone)
                if allowed:
                    n['window'](at, action)
                else:
                    with self.assertRaises(n['WindowWait']):
                        n['window'](at, action)

    def test_weekend_activation_selects_all_three_monday_slots(self):
        n = self.profile('readback')
        for activation in ('2026-11-21T11:19:00+08:00', '2026-11-22T11:19:00+08:00'):
            for slot, lower, upper in [('18:30', '10:30', '12:00'), ('20:00', '12:00', '14:40'),
                                       ('22:40', '14:40', '16:00')]:
                with self.subTest(activation=activation, slot=slot):
                    lo, hi = n['slot_bounds'](n['instant'](activation), slot)
                    self.assertEqual(lo.isoformat(), f'2026-11-23T{lower}:00+00:00')
                    self.assertEqual(hi.isoformat(), f'2026-11-23T{upper}:00+00:00')
        with self.assertRaisesRegex(RuntimeError, 'ops34_activation_outside_weekend'):
            n['slot_bounds'](n['instant']('2026-11-23T11:19:00+08:00'), '18:30')

    def test_stop_and_missing_site_evidence_preserve_attempt(self):
        for report, expected in [('STOP', 'NATURAL_ATTEMPT_STOP_RECORDED'),
                                 ('LOCAL_PUBLISHED', 'NATURAL_ATTEMPT_RECORDED')]:
            n = self.profile('readback')
            def slot_reader(point, slot, context):
                context['attempt'] = {'status': report, 'reasonCode': 'G-DATA-05',
                                      'stopDetail': {'code': 'example', 'subcase': 'S4', 'message': 'fixture'}}
                return expected, None, 0

            n['slot_readback'] = slot_reader
            n['publication_for_slot'] = Mock(side_effect=RuntimeError('site_pointer_different_attempt'))
            stream = io.StringIO()
            with redirect_stdout(stream):
                self.assertEqual(n['main']({'action': 'readback', 'phase': '20:00', 'restore_point': POINT}, None), 0)
            value = json.loads(stream.getvalue())
            self.assertEqual(value['status'], expected)
            self.assertEqual(value['attempt']['stopDetail']['subcase'], 'S4')
            self.assertFalse(value['fullAcceptance'])
            if report == 'STOP':
                n['publication_for_slot'].assert_not_called()
            else:
                self.assertEqual(value['publicationReasonCode'], 'site_pointer_different_attempt')

    def test_backup_binding_and_follow_up_use_exact_bytes(self):
        namespace = OPS['bind_backup'].__globals__
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            handoff, receipts = parent / 'handoff', parent / 'receipts'
            handoff.mkdir(mode=0o500)
            receipts.mkdir(mode=0o700)
            directory = receipts / 'backup-receipt'
            directory.mkdir()
            value = {'point': POINT}
            raw = json.dumps(value).encode()
            (directory / 'stdout.txt').write_bytes(raw)
            (receipts / 'backup.json').write_text(json.dumps({'stdoutSha256': OPS['sha'](raw)}))
            with patch.dict(namespace, HANDOFF=handoff, RECEIPTS=receipts, saved_step=lambda *_: value):
                OPS['bind_backup'](self.transport, value, directory)
                self.assertEqual(OPS['point_for'](self.transport, SOURCE, PIN), POINT)
                bound = handoff / 'restore-point.json'
                self.assertEqual(bound.stat().st_mode & 0o777, 0o400)
                self.assertEqual(handoff.stat().st_mode & 0o777, 0o500)
                bound.chmod(0o600)
                bound.write_bytes(raw + b'\n')
                bound.chmod(0o400)
                with self.assertRaisesRegex(RuntimeError, 'ops34_restore_point_drift'):
                    OPS['point_for'](self.transport, SOURCE, PIN)

    def test_rollback_check_can_inspect_partial_deployment_without_verify(self):
        namespace = OPS['dispatch'].__globals__
        args = Namespace(action='rollback-check', expected_control_sha=PIN, readback_phase=None,
                         restore_point=None, dry_run=False, rollback_recovery=False)
        self.transport['perform'] = Mock(return_value=75)
        with patch.dict(namespace, point_for=lambda *_: POINT, saved_step=lambda *_: None):
            with self.assertRaisesRegex(RuntimeError, 'required_preceding_step:verify'):
                OPS['dispatch'](args, self.transport, SOURCE, None, {})
            self.transport['perform'].assert_not_called()
            args.restore_point, args.rollback_recovery = None, True
            self.assertEqual(OPS['dispatch'](args, self.transport, SOURCE, None, {}), 75)
            self.assertEqual(args.restore_point, POINT)
            self.transport['perform'].assert_called_once()


if __name__ == '__main__':
    unittest.main()
