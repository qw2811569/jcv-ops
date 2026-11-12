#!/usr/bin/env python3
"""Export a nonsecret manual kit; never starts or contacts staging."""
import argparse
import base64
import json
from pathlib import Path
import sync

p=argparse.ArgumentParser();p.add_argument('--output',required=True,type=Path);args=p.parse_args()
if sync.meta('instance/name')!='jcv-code-dev' or sync.meta('project/project-id')!='serious-courage-498515-g0':
    raise SystemExit('export must run on authority')
payload,fingerprint=sync.bundle()
state=json.loads(base64.b64decode(next(r['data'] for r in payload['files'] if r['path']==str(sync.ROOT/'state.json'))))
vm=next(v for v in state['vms'] if v['role']=='staging')
args.output.mkdir(parents=True,mode=0o700,exist_ok=False)
sync.status_write(args.output/'bundle.json',payload)
source=sync.remote_prefix({'name':vm['name'],'project':vm['project'],'instanceId':str(vm['instanceId'])})
source+=(sync.HERE/'remote-apply.py').read_text()
source+='\npayload=json.loads((Path(__file__).resolve().parent/"bundle.json").read_bytes())\n'
source+=f'result=apply(payload,Path({str(sync.ROOT)!r}),[Path(p) for p in {list(map(str,sync.EXTERNAL))!r}])\nprint(json.dumps(result))\n'
(args.output/'apply-staging.py').write_text(source)
print(json.dumps({'status':'EXPORTED_NOT_APPLIED','revision':payload['revision'],'stateSha256':payload['stateSha256'],'kit':str(args.output),'target':vm['name'],'noStagingContact':True}))
