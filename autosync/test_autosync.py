import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

HERE=Path(__file__).resolve().parent

def load(name, path):
    s=importlib.util.spec_from_file_location(name,path)
    m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m

receiver=load('receiver',HERE/'remote-apply.py')
sync=load('sync',HERE/'sync.py')

TOOL='''import hashlib,json,argparse
from pathlib import Path
def digest(raw):return hashlib.sha256(raw).hexdigest()
def checked(root):
 raw=(root/'state.json').read_bytes();s=json.loads(raw)
 if (root/'AI_CONTEXT.md').read_text()!=str(s['revision']):raise ValueError('page mismatch')
 if digest(Path(s['evidence']['path']).read_bytes())!=s['evidence']['sha256']:raise ValueError('receipt mismatch')
 return s,raw,str(s['revision'])
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--root',type=Path);p.add_argument('command');a=p.parse_args()
 s,r,t=checked(a.root);print(json.dumps({'status':'PASS','revision':s['revision'],'stateSha256':digest(r)}))
'''

class OperatorTransport(unittest.TestCase):
    def test_websocket_transport(self):
        cp=subprocess.run(['node','--test',str(HERE/'test_operator.mjs')],capture_output=True,text=True,timeout=30)
        self.assertEqual(cp.returncode,0,cp.stdout+cp.stderr)

class AtomicMirror(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory();self.home=Path(self.t.name)
        self.root=self.home/'profile';self.root.mkdir();self.external=self.home/'receipts';self.external.mkdir()
        self.dep=self.root/'evidence'/'old.json';self.dep.parent.mkdir();self.dep.write_bytes(b'old')
        self.old={'revision':1,'evidence':{'path':str(self.dep),'sha256':sync.sha(b'old')}}
        (self.root/'state.json').write_text(json.dumps(self.old));(self.root/'AI_CONTEXT.md').write_text('1')
        (self.root/'shared-context.py').write_text(TOOL)
        (self.root/'host-private.env').write_text('host-only-marker')
        self.initial={p.name:p.read_bytes() for p in self.root.iterdir() if p.is_file()}
        self.newdep=self.root/'evidence'/'new.json'
        self.new={**self.old,'revision':2,'evidence':{'path':str(self.newdep),'sha256':sync.sha(b'new')}}
        values={self.root/'state.json':json.dumps(self.new).encode(),self.root/'AI_CONTEXT.md':b'2',self.root/'shared-context.py':TOOL.encode(),self.newdep:b'new',self.external/'native.json':b'{}'}
        self.payload={'revision':2,'stateSha256':sync.sha(values[self.root/'state.json']),'files':[{'path':str(p),'sha256':sync.sha(b),'data':base64.b64encode(b).decode(),'mode':0o644} for p,b in values.items()]}
    def tearDown(self):self.t.cleanup()
    def apply(self,fault=None):return receiver.apply(self.payload,self.root,[self.external],fault)
    def unchanged(self):
        for name,raw in self.initial.items():self.assertEqual((self.root/name).read_bytes(),raw)
    def test_success_and_idempotence(self):
        a=self.apply();self.assertEqual(a['cliCheck']['revision'],2)
        self.assertEqual((self.root/'host-private.env').read_text(),'host-only-marker')
        inode=(self.root/'.shared-context.lock').stat().st_ino
        b=self.apply();self.assertEqual(b['createdReceipts'],[])
        self.assertEqual((self.root/'.shared-context.lock').stat().st_ino,inode)
    def test_receipt_conflict_preflight_has_no_partial_writes(self):
        (self.external/'native.json').write_bytes(b'conflict')
        with self.assertRaisesRegex(ValueError,'RECEIPT_CONFLICT'):self.apply()
        self.unchanged();self.assertFalse(self.newdep.exists());self.assertEqual((self.external/'native.json').read_bytes(),b'conflict')
    def test_failure_before_exchange_keeps_old_profile_and_retry_works(self):
        with self.assertRaises(RuntimeError):self.apply('before-exchange')
        self.unchanged();self.assertEqual(self.apply()['status'],'PASS')
    def test_failure_after_exchange_rolls_back(self):
        with self.assertRaises(RuntimeError):self.apply('after-exchange')
        self.unchanged();self.assertEqual(self.apply()['status'],'PASS')
    def test_invalid_candidate_never_promoted(self):
        for row in self.payload['files']:
            if row['path'].endswith('AI_CONTEXT.md'):
                row['data']=base64.b64encode(b'wrong').decode();row['sha256']=sync.sha(b'wrong')
        with self.assertRaisesRegex(ValueError,'candidate check failed'):self.apply()
        self.unchanged()
    def test_payload_corruption(self):
        self.payload['files'][0]['data']=base64.b64encode(b'bad').decode()
        with self.assertRaisesRegex(ValueError,'checksum'):self.apply()
        self.unchanged()
    def test_symlink_refused(self):
        (self.external/'native.json').symlink_to(self.dep)
        with self.assertRaisesRegex(ValueError,'symlink'):self.apply()
        self.unchanged()
    def test_no_tracked_or_secret_destination(self):
        self.payload['files'][-1]['path']=str(self.home/'repo'/'tracked.json')
        with self.assertRaisesRegex(ValueError,'not allowed'):self.apply()
        self.unchanged()
    def test_downgrade_and_same_revision_conflict(self):
        self.payload['revision']=0
        with self.assertRaisesRegex(ValueError,'downgrade'):self.apply()
        self.payload['revision']=1
        with self.assertRaisesRegex(ValueError,'same revision'):self.apply()
        self.unchanged()
    def test_kill_after_atomic_exchange_leaves_complete_new_profile(self):
        child=os.fork()
        if child==0:
            orig=receiver.exchange
            def die(a,b):orig(a,b);os._exit(77)
            receiver.exchange=die
            self.apply();os._exit(99)
        _,status=os.waitpid(child,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        ns={};exec(TOOL.split("if __name__")[0],ns)
        self.assertEqual(ns['checked'](self.root)[0]['revision'],2)
        self.assertEqual(self.apply()['status'],'PASS')
    def test_atomic_dependency_publish_uses_exclusive_link(self):
        orig=os.link
        def conflict(a,b,*args,**kwargs):
            if Path(b)==self.newdep:raise FileExistsError('race')
            return orig(a,b,*args,**kwargs)
        with patch.object(receiver.os,'link',side_effect=conflict):
            with self.assertRaises(FileExistsError):self.apply()
        self.unchanged();self.assertFalse(self.newdep.exists())
        self.assertEqual(list(self.newdep.parent.glob('.autosync-receipt-*')),[])

class RetryAndRefresh(unittest.TestCase):
    def test_failure_warning_retry_without_new_revision_then_clear(self):
        with tempfile.TemporaryDirectory() as d:
            status=Path(d)/'status.json';events=[]
            build=lambda:({'revision':42,'stateSha256':'x'},'fingerprint')
            def failed(p):raise ValueError('SIMULATED transport unavailable')
            with patch.object(sync,'announce',events.append):
                for _ in range(2):self.assertEqual(sync.run_attempt(build,failed,status)['status'],'PENDING_RETRY')
                self.assertEqual(len(events),1)
                good=lambda p:{'status':'PASS',**p}
                self.assertEqual(sync.run_attempt(build,good,status)['status'],'PASS')
                self.assertEqual(len(events),2)
                self.assertEqual(sync.run_attempt(build,failed,status)['status'],'PASS')
    def test_authority_advances_during_transfer_retries_newest(self):
        with tempfile.TemporaryDirectory() as d:
            n=[0]
            def build():n[0]+=1;return {'revision':n[0],'stateSha256':str(n[0])},str(n[0])
            with patch.object(sync,'announce',lambda m:None):
                r=sync.run_attempt(build,lambda p:{'status':'PASS',**p},Path(d)/'status')
            self.assertEqual(r['status'],'PENDING_RETRY')
    def test_real_refresh_succeeds_when_sync_fails(self):
        root=sync.ROOT
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            for name in sync.CORE:(p/name).write_bytes((root/name).read_bytes())
            old=json.loads((p/'state.json').read_bytes())
            cp=subprocess.run(['python3','-B',str(p/'shared-context.py'),'--root',str(p),'refresh','--receipt',old['evidence']['path']],capture_output=True,text=True)
            self.assertEqual(cp.returncode,0,cp.stderr)
            new=json.loads((p/'state.json').read_bytes());self.assertEqual(new['revision'],old['revision']+1)
            def failure(x):raise ValueError('SIMULATED offline')
            with patch.object(sync,'announce',lambda m:None):
                r=sync.run_attempt(lambda:({'revision':new['revision'],'stateSha256':sync.sha((p/'state.json').read_bytes())},'new'),failure,p/'status')
            self.assertEqual(r['status'],'PENDING_RETRY')
            check=subprocess.run(['python3','-B',str(p/'shared-context.py'),'--root',str(p),'check'],capture_output=True,text=True)
            self.assertEqual(check.returncode,0,check.stderr)
    def test_secret_values_refused_and_boolean_audit_flags_allowed(self):
        for b in [b'{"token":"secret-value"}',b'-----BEGIN PRIVATE KEY-----']:
            with self.assertRaises(ValueError):sync.nonsecret(b)
        sync.nonsecret(b'{"tokenPrinted":false,"token":false}')

if __name__=='__main__':unittest.main(verbosity=2)
