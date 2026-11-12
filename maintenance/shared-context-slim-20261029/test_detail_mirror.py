import base64,importlib.util,json,unittest
from pathlib import Path
B=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('base_suite',B/'autosync/test_autosync.py');suite=importlib.util.module_from_spec(spec);spec.loader.exec_module(suite)
class DetailMirror(unittest.TestCase):
 def setUp(self):
  self.fixture=suite.AtomicMirror();self.fixture.setUp();self.f=self.fixture
  self.sides={'CI_ACCEPTANCE.md':b'ci-before','HISTORY.md':b'history-before'}
  for name,raw in self.sides.items():(self.f.root/name).write_bytes(raw)
  self.after={name:raw.replace(b'before',b'after') for name,raw in self.sides.items()}
  for name,raw in self.after.items():self.f.payload['files'].append({'path':str(self.f.root/name),'sha256':suite.sync.sha(raw),'data':base64.b64encode(raw).decode(),'mode':0o644})
 def tearDown(self):self.fixture.tearDown()
 def test_sidecars_replace_as_generation_and_keep_previous_bytes(self):
  result=self.f.apply()
  for name,raw in self.after.items():
   self.assertEqual((self.f.root/name).read_bytes(),raw)
   self.assertEqual((Path(result['backup'])/name).read_bytes(),self.sides[name])
  self.assertEqual(self.f.apply()['createdReceipts'],[])
 def test_sidecars_rollback_with_state_and_page(self):
  with self.assertRaises(RuntimeError):self.f.apply('after-exchange')
  self.f.unchanged()
  for name,raw in self.sides.items():self.assertEqual((self.f.root/name).read_bytes(),raw)
 def test_sidecar_corruption_never_promoted(self):
  self.f.payload['files'][-1]['data']=base64.b64encode(b'corrupt').decode()
  with self.assertRaisesRegex(ValueError,'checksum'):self.f.apply()
  self.f.unchanged()
 def test_extra_markdown_destination_is_not_allowed(self):
  self.f.payload['files'][-1]['path']=str(self.f.root/'OTHER.md')
  with self.assertRaisesRegex(ValueError,'not allowed'):self.f.apply()
  self.f.unchanged()
if __name__=='__main__':unittest.main(verbosity=2)
