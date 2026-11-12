from pathlib import Path
import base64,copy,hashlib,importlib.util,json,urllib.request
from datetime import datetime,timezone
r=Path('/home/chenkuichen/.config/jcv-development');b=Path(__file__).resolve().parent;e=r/'evidence/shared-context-slim-20261029';e.mkdir(exist_ok=True)
spec=importlib.util.spec_from_file_location('sync',r/'autosync/sync.py');sync=importlib.util.module_from_spec(spec);spec.loader.exec_module(sync)
def put(name,raw):
 sync.nonsecret(raw)
 p=e/name
 if p.exists():
  assert p.read_bytes()==raw, 'immutable conflict: '+name
 else:p.write_bytes(raw);p.chmod(0o644)
 return {'path':str(p),'sha256':hashlib.sha256(raw).hexdigest()}
def dump(x):return (json.dumps(x,ensure_ascii=False,indent=2)+'\n').encode()
def meta(k):
 q=urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/'+k,headers={'Metadata-Flavor':'Google'});return urllib.request.urlopen(q,timeout=5).read().decode()
state_raw=(r/'state.json').read_bytes();state=json.loads(state_raw)
baseline=put('before-state.json',state_raw);baseline['revision']=state['revision']
put('before-AI_CONTEXT.md',(r/'AI_CONTEXT.md').read_bytes())
ci_raw=Path(state['dedicatedCi']['evidence']['path']).read_bytes();assert hashlib.sha256(ci_raw).hexdigest()==state['dedicatedCi']['evidence']['sha256'];ci=json.loads(ci_raw)
source=put('original-ci-native-snapshot.json',ci_raw)
rows=[]
for i,row in enumerate(ci['nativeEvidence']):
 raw=Path(row['path']).read_bytes();assert hashlib.sha256(raw).hexdigest()==row['sha256']
 rows.append(put(f'ci-source-{i:02d}.json',raw))
ci['nativeEvidence']=rows+[source]
ci_proof=put('ci-native-snapshot.json',dump(ci))
host={key:meta(path) for key,path in {'name':'instance/name','project':'project/project-id','instanceId':'instance/id'}.items()}
assert host=={'name':'jcv-code-dev','project':'serious-courage-498515-g0','instanceId':'8145180930410995598'}
receipt={'status':'PASS','scope':'SHARED_CONTEXT_LAYOUT_NATIVE','checkedAt':datetime.now(timezone.utc).isoformat(),'host':host,'baseline':baseline,'migratedCiReceipt':ci_proof,'vmSummaries':{
 'development':'一般開發／多 agent／build／test；直接操作，不 SSH 自己。P3 writer 在正式機，本機不得當 writer；/mnt/data 200 GiB 資料碟，容量與驗收原件見 HISTORY.md。',
 'staging':'共用整合驗收，測完關機、預設停止；各 repo 獨立 release／資料／設定，P3 停服。固定 IP 不代表持續上線。',
 'production':'正式服務與 P3 writer；禁止一般開發、安裝與測試，部署須另案授權驗收。runner21 停用／offline；不得把部署或 timer 狀態當內容、Notion 或通知完成。',
 'ci':'P1–P4 各 repo 隔離 ephemeral runner，P5 共用 P1；按需 wake／全機 Worker idle30。歷史綠燈不代本輪或正式驗收，各 lane 資源、當前限制與負件見 CI_ACCEPTANCE.md。'},'boundary':'Presentation and nonsecret receipt relocation only; VM/CI/service facts and acceptance unchanged; no new live cloud acceptance.'}
# A receipt is written once after code/tests are final; draft lives only in the maintenance area.
(b/'layout-receipt.draft.json').write_bytes(dump(receipt))
print(json.dumps({'baseline':baseline,'copiedNativeFiles':len(rows)+2,'draft':str(b/'layout-receipt.draft.json')},ensure_ascii=False))
