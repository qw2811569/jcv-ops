"""Offline transport receipts: fake subprocess only; never SSH, Node or Herdr."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('ledger_transport', HERE / 'outer-operate.py')
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


class TransportBoundary(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=HERE.parent / '.tmp')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.code = self.root / 'imap-ledger'
        self.code.mkdir()
        self.manifest = self.root / 'controls.json'
        self.payload = self.root / 'code.tar'
        self.payload.write_bytes(b'synthetic tar')
        self.rows = []
        for name in client.CONTROL_NAMES + ['assets/' + n for n in client.ASSET_NAMES]:
            raw = b'# synthetic control\n' if not name.startswith('assets/') else b'synthetic asset\n'
            path=self.code / name;path.parent.mkdir(exist_ok=True);path.write_bytes(raw)
            self.rows.append({'path':name,'sha256':client.sha(raw)})
        self.write_manifest()
        self.addCleanup(patch.stopall)
        patch.object(client,'HERE',self.code).start()
        patch.object(client,'TAR',self.payload).start()
        patch.object(client,'CANDIDATE',client.sha(self.payload.read_bytes())).start()
        patch.object(client.os,'uname',return_value=SimpleNamespace(nodename='jcv-code-dev.example')).start()
        self.alert=patch.object(client,'alert').start()
        self.context=patch.object(client,'shared_check',return_value={'status':'PASS','revision':139}).start()
        self.subprocess=patch.object(client.subprocess,'run',side_effect=AssertionError('unexpected subprocess')).start()

    def write_manifest(self):
        raw=(json.dumps({'schema':'imap.ops11-ledger-control/v1','files':self.rows})+'\n').encode()
        self.manifest.write_bytes(raw);self.sha=client.sha(raw)

    def argv(self,action='activate'):
        values=[action,'--control-manifest',str(self.manifest),'--expected-control-sha',self.sha]
        if action!='backup':values+=['--restore-point','/opt/jcv-imap/backups/ops11-ledger-synthetic']
        if action!='rollback':values+=['--deployment-date','2026-11-17']
        return values

    def call(self,argv):
        output=io.StringIO()
        with contextlib.redirect_stdout(output):code=client.main(argv)
        directories=sorted((self.root/'.tmp/ops11-ledger-operation-receipts').iterdir())
        receipt=json.loads((directories[-1]/'transport.json').read_bytes())
        return code,receipt,directories[-1]

    def test_bad_args_have_local_receipt_without_dispatch(self):
        code,receipt,_=self.call(['bad-action'])
        self.assertEqual(code,2);self.assertEqual(receipt['status'],'STOP_NO_CHANGE')
        self.assertFalse(receipt['sshDispatched']);self.subprocess.assert_not_called()

    def test_wrong_host_and_shared_context_failure_never_connect(self):
        for why in ['host','context']:
            with self.subTest(why=why):
                with patch.object(client.os,'uname',return_value=SimpleNamespace(nodename='wrong' if why=='host' else 'jcv-code-dev')):
                    self.context.side_effect=RuntimeError('context_failure') if why=='context' else None
                    code,receipt,_=self.call(self.argv())
                self.assertEqual(code,2);self.assertFalse(receipt['sshDispatched'])
                self.subprocess.assert_not_called()

    def test_control_drift_is_rejected_before_context_or_ssh(self):
        (self.code/'control.py').write_bytes(b'drift')
        code,receipt,_=self.call(self.argv())
        self.assertEqual(code,2);self.assertFalse(receipt['mutationStarted'])
        self.context.assert_not_called();self.subprocess.assert_not_called()

    def test_incomplete_manifest_is_rejected(self):
        self.rows.pop();self.write_manifest()
        code,receipt,_=self.call(self.argv())
        self.assertEqual(code,2);self.assertEqual(receipt['reasonCode'],'control_manifest_paths')
        self.subprocess.assert_not_called()

    def test_stage_sends_only_exact_tar_and_preserves_native_wait(self):
        native={'status':'WAIT_WINDOW','mutationStarted':False,'withdrawalRequired':False}
        self.subprocess.side_effect=None
        self.subprocess.return_value=SimpleNamespace(returncode=75,stdout=json.dumps(native).encode(),stderr=b'')
        code,receipt,directory=self.call(self.argv('stage'))
        self.assertEqual(code,75);self.assertEqual(receipt['nativeStatus'],'WAIT_WINDOW')
        self.assertFalse(receipt['mutationStarted']);self.alert.assert_not_called()
        self.assertEqual(self.subprocess.call_args.kwargs['input'],self.payload.read_bytes())
        self.assertEqual(client.sha((directory/'stdout.txt').read_bytes()),receipt['stdoutSha256'])

    def test_success_new_control_result_is_bound_to_frozen_source(self):
        native={'status':'INSTALLED_ACCEPTANCE_PENDING','mutationStarted':True}
        self.subprocess.side_effect=None
        self.subprocess.return_value=SimpleNamespace(returncode=0,stdout=json.dumps(native).encode(),stderr=b'')
        code,receipt,_=self.call(self.argv())
        self.assertEqual(code,0);self.assertEqual(receipt['status'],'REMOTE_RESULT_RECORDED')
        self.assertEqual(receipt['sourceSha256'],client.sha((self.code/'control.py').read_bytes()))
        self.assertTrue(receipt['mutationStarted'])
        self.assertEqual(self.subprocess.call_args.kwargs['input'],b'')

    def test_ssh_timeout_and_non_json_are_uncertain_never_no_change(self):
        for response in ['timeout','garbage','ssh-error']:
            with self.subTest(response=response):
                self.subprocess.side_effect=subprocess.TimeoutExpired(['ssh'],300) if response=='timeout' else None
                stdout=b'not json' if response!='ssh-error' else b'{"mutationStarted":false}'
                self.subprocess.return_value=SimpleNamespace(returncode=255 if response=='ssh-error' else 0,stdout=stdout,stderr=b'')
                code,receipt,_=self.call(self.argv())
                self.assertEqual(code,2);self.assertEqual(receipt['status'],'REMOTE_RESULT_UNCERTAIN')
                self.assertIsNone(receipt['mutationStarted']);self.assertTrue(receipt['sshDispatched'])

    def test_receipt_failure_after_dispatch_does_not_claim_no_change(self):
        self.subprocess.side_effect=None
        self.subprocess.return_value=SimpleNamespace(returncode=0,stdout=b'{"mutationStarted":true}',stderr=b'')
        original=client.write
        def write(path,raw):
            if path.name=='stdout.txt':raise OSError('synthetic disk full')
            original(path,raw)
        with patch.object(client,'write',write):code,receipt,directory=self.call(self.argv())
        error=json.loads((directory/'client-error.json').read_bytes())
        self.assertEqual(code,2);self.assertEqual(error['status'],'REMOTE_RESULT_UNCERTAIN')
        self.assertIsNone(error['mutationStarted'])

    def test_backup_uses_same_transport_without_tar_or_restore_point(self):
        self.subprocess.side_effect=None
        self.subprocess.return_value=SimpleNamespace(returncode=0,stdout=b'{"mutationStarted":true,"runtimeChanged":false}',stderr=b'')
        code,receipt,_=self.call(self.argv('backup'))
        self.assertEqual(code,0);self.assertIsNone(receipt['restorePoint'])
        self.assertEqual(self.subprocess.call_args.kwargs['input'],b'')
        self.assertEqual(receipt['sourceSha256'],client.sha((self.code/'save-restore-point.py').read_bytes()))


if __name__ == '__main__':
    unittest.main(verbosity=2)
