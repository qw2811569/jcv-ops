import base64,copy,hashlib,importlib.util,json,os,re,shutil,subprocess,tempfile,unittest
from pathlib import Path
B=Path(__file__).resolve().parent
R=Path('/home/chenkuichen/.config/jcv-development')
RECEIPT=R/'evidence/shared-context-slim-20261029/layout-native-receipt-v2.json'
def module(name,path):
 s=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
m=module('candidate_shared',B/'shared-context.py')
sync=module('candidate_sync',B/'autosync/sync.py')
receiver=module('candidate_receiver',B/'autosync/remote-apply.py')
class Slim(unittest.TestCase):
 def setUp(self):
  self.t=tempfile.TemporaryDirectory();self.root=Path(self.t.name)/'profile';self.root.mkdir()
  for n in ['state.json','AI_CONTEXT.md']:(self.root/n).write_bytes((B/n).read_bytes())
  (self.root/'shared-context.py').write_bytes((B/'shared-context.py').read_bytes())
 def tearDown(self):self.t.cleanup()
 def cli(self,*args,ok=True,opt=False):
  cp=subprocess.run(['python3']+(['-O'] if opt else [])+['-B',str(self.root/'shared-context.py'),'--root',str(self.root),*args],capture_output=True,text=True)
  if ok:self.assertEqual(cp.returncode,0,cp.stderr)
  else:self.assertNotEqual(cp.returncode,0)
  return cp
 def migrate(self):self.cli('refresh-layout','--receipt',str(RECEIPT));return json.loads((self.root/'state.json').read_bytes())
 def test_legacy_render_bytes_unchanged(self):
  self.cli('check');self.cli('render');self.assertEqual((self.root/'AI_CONTEXT.md').read_bytes(),(B/'AI_CONTEXT.md').read_bytes())
 def test_lossless_reconstruction_and_current_facts_retained(self):
  state=self.migrate();old=json.loads((B/'state.json').read_bytes())
  history=json.loads((self.root/'HISTORY.md').read_text().split('```json\n')[1].split('\n```')[0]);ci=json.loads((self.root/'CI_ACCEPTANCE.md').read_text().split('```json\n')[1].split('\n```')[0])
  rebuilt={**history,'dedicatedCi':ci};rebuilt.pop('contextLayout');rebuilt['revision']=old['revision'];rebuilt['dedicatedCi']['evidence']=old['dedicatedCi']['evidence']
  self.assertEqual(rebuilt,old)
  native=json.loads(RECEIPT.read_bytes());self.assertEqual(Path(native['baseline']['path']).read_bytes(),(B/'state.json').read_bytes())
  page=(self.root/'AI_CONTEXT.md').read_text();self.assertLessEqual(len(page),20000)
  for vm in old['vms']+[old['dedicatedCi']['vm']]:
   for k in ['name','project','machineType','externalIp','internalIp','status']:self.assertIn(str(vm[k]),page)
  for repo in old['repos']:
   for k in ['path','alias','purpose']:self.assertIn(repo[k],page)
  self.assertIn(old['accounts']['projectManager'],page);self.assertIn(old['billing']['manager'],page)
  self.assertIn('P4 IMAP 封存資料重播已驗收',page);self.assertNotIn('CI runner 註冊、',page)
 def test_render_determinism_and_state_hash_binding(self):
  state=self.migrate();names=['state.json','AI_CONTEXT.md',*m.DETAIL_FILES];before={n:(self.root/n).read_bytes() for n in names}
  self.cli('render');self.cli('render');self.cli('check',opt=True)
  self.assertEqual(before,{n:(self.root/n).read_bytes() for n in names})
  for n in m.DETAIL_FILES:self.assertEqual(state['contextLayout']['files'][n],hashlib.sha256(before[n]).hexdigest())
 def test_detail_tamper_missing_and_symlink_fail_closed(self):
  self.migrate()
  for n in m.DETAIL_FILES:
   p=self.root/n;raw=p.read_bytes();p.write_bytes(raw+b'bad');self.cli('check',ok=False);self.cli('check',ok=False,opt=True)
   self.cli('render');self.assertEqual(p.read_bytes(),raw);p.unlink();self.cli('check',ok=False)
   outside=self.root/(n+'.outside');outside.write_bytes(raw);p.symlink_to(outside);self.cli('check',ok=False);p.unlink();p.write_bytes(raw)
 def test_manifest_tamper_without_revision_refused(self):
  state=self.migrate();state['contextLayout']['files']['HISTORY.md']='0'*64;(self.root/'state.json').write_text(json.dumps(state))
  self.cli('check',ok=False);self.cli('render',ok=False)
 def test_manual_render_revision_and_refreshes_keep_details_current(self):
  state=self.migrate();state['revision']+=1;state['handoff']=state['handoff']+' # fixture';(self.root/'state.json').write_text(json.dumps(state))
  self.cli('render');self.cli('check');state=json.loads((self.root/'state.json').read_bytes())
  self.cli('refresh-ci','--receipt',state['dedicatedCi']['evidence']['path']);self.cli('refresh','--receipt',state['evidence']['path']);self.cli('check')
 def test_layout_replay_refused_without_writes(self):
  self.migrate();before=(self.root/'state.json').read_bytes();self.cli('refresh-layout','--receipt',str(RECEIPT),ok=False);self.assertEqual(before,(self.root/'state.json').read_bytes())
 def test_layout_cannot_change_ci_acceptance(self):
  native=json.loads(RECEIPT.read_bytes());ci=json.loads(Path(native['migratedCiReceipt']['path']).read_bytes());ci['acceptance']['injected']='changed'
  fake=self.root/'fake-ci.json';fake.write_text(json.dumps(ci));native['migratedCiReceipt']={'path':str(fake),'sha256':hashlib.sha256(fake.read_bytes()).hexdigest()};p=self.root/'fake-layout.json';p.write_text(json.dumps(native))
  before=(self.root/'state.json').read_bytes();self.cli('refresh-layout','--receipt',str(p),ok=False);self.assertEqual(before,(self.root/'state.json').read_bytes())
 def test_oversize_page_rejected_before_writes(self):
  self.migrate();state=json.loads((self.root/'state.json').read_bytes());state['revision']+=1;state['architecture']='x'*21000;raw=json.dumps(state).encode();(self.root/'state.json').write_bytes(raw)
  self.cli('render',ok=False);self.assertEqual((self.root/'state.json').read_bytes(),raw)
 def test_dependencies_include_layout_sources_without_p3_temp_paths(self):
  state=self.migrate();rows=sync.dependencies(state);files={v['path']:v for v in rows}
  self.assertIn(str(RECEIPT),files)
  self.assertIn(json.loads(RECEIPT.read_bytes())['baseline']['path'],files)
  self.assertFalse(any('/app/jcv-podcast/.tmp/' in p for p in files))
  for v in files.values():
   raw=Path(v['path']).read_bytes();self.assertEqual(hashlib.sha256(raw).hexdigest(),v['sha256']);sync.nonsecret(raw)
 def real_mirror_payload(self):
  state=self.migrate();target=Path(self.t.name)/'remote';target.mkdir()
  for n in ['state.json','AI_CONTEXT.md']:(target/n).write_bytes((B/n).read_bytes())
  (target/'shared-context.py').write_bytes((B/'before/shared-context.py').read_bytes())
  values={target/n:(self.root/n).read_bytes() for n in ['state.json','AI_CONTEXT.md','shared-context.py',*m.DETAIL_FILES]}
  payload={'revision':state['revision'],'stateSha256':hashlib.sha256(values[target/'state.json']).hexdigest(),'files':[{'path':str(p),'sha256':hashlib.sha256(raw).hexdigest(),'data':base64.b64encode(raw).decode(),'mode':0o644} for p,raw in values.items()]}
  return target,payload
 def test_real_receiver_checks_both_new_sidecars(self):
  target,payload=self.real_mirror_payload();result=receiver.apply(payload,target,[])
  self.assertEqual(result['cliCheck']['status'],'PASS')
  for n in m.DETAIL_FILES:self.assertEqual((target/n).read_bytes(),(self.root/n).read_bytes())
 def test_real_receiver_rejects_missing_sidecar_without_promoting(self):
  target,payload=self.real_mirror_payload();before=(target/'state.json').read_bytes();payload['files']=[v for v in payload['files'] if not v['path'].endswith('HISTORY.md')]
  with self.assertRaisesRegex(ValueError,'candidate check failed'):receiver.apply(payload,target,[])
  self.assertEqual(before,(target/'state.json').read_bytes());self.assertFalse((target/'HISTORY.md').exists())
 def test_real_receiver_rejects_corrupt_sidecar_even_with_transport_rehash(self):
  target,payload=self.real_mirror_payload();before=(target/'state.json').read_bytes();row=next(v for v in payload['files'] if v['path'].endswith('CI_ACCEPTANCE.md'));row['data']=base64.b64encode(b'corrupt-but-rehashed').decode();row['sha256']=hashlib.sha256(b'corrupt-but-rehashed').hexdigest()
  with self.assertRaisesRegex(ValueError,'candidate check failed'):receiver.apply(payload,target,[])
  self.assertEqual(before,(target/'state.json').read_bytes())
 def test_composed_brief_includes_slim_page_not_detail_json(self):
  self.migrate();p=self.root/'preamble';p.write_text('TEST PREAMBLE')
  cp=subprocess.run(['python3','-B',str(self.root/'shared-context.py'),'--root',str(self.root),'compose','--preamble',str(p)],input='task body',capture_output=True,text=True)
  self.assertEqual(cp.returncode,0,cp.stderr);self.assertLess(len(cp.stdout),21000);self.assertIn('task body',cp.stdout);self.assertNotIn('"p3ParallelNative20261029"',cp.stdout)
if __name__=='__main__':unittest.main(verbosity=2)
