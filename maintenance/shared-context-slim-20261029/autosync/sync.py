#!/usr/bin/env python3
"""Development-only retrying mirror. No model, service, or cloud mutation calls."""
from contextlib import contextmanager
from datetime import datetime, timezone
import argparse
import base64
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.request
import uuid
import zlib

ROOT = Path('/home/chenkuichen/.config/jcv-development')
HERE = Path(__file__).resolve().parent
COORD = Path('/home/chenkuichen/app/test/.tmp/session-coordination.md')
EXTERNAL = [Path('/home/chenkuichen/app/test/.tmp/ci-vm-git-cache'), Path('/home/chenkuichen/app/test/.tmp/runner21-stop')]
CORE = ['state.json', 'AI_CONTEXT.md', 'shared-context.py']


def stamp():
    return datetime.now().astimezone().strftime('%Y-%m-%d(%a) %H:%M:%S %z')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def meta(key):
    req=urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/'+key,headers={'Metadata-Flavor':'Google'})
    return urllib.request.urlopen(req,timeout=5).read().decode()


def module(root):
    spec=importlib.util.spec_from_file_location('shared_context',root/'shared-context.py')
    m=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def dependencies(state):
    # Exactly the receipts consumed by validate_state/validate_dedicated_ci.
    rows=[state['evidence']]
    ci=state['acceptance'].get('stagingCiBootstrap')
    if ci:
        rows.append(ci['nativeProof'])
        rows.extend(json.loads(Path(ci['nativeProof']['path']).read_bytes())['nativeEvidence'])
    rows.extend(state['acceptance'].get('stagingRecovery',{}).get('proofFiles',[]))
    ci=state.get('dedicatedCi')
    if ci:
        rows.append(ci['evidence'])
        rows.extend(json.loads(Path(ci['evidence']['path']).read_bytes())['nativeEvidence'])
    if 'contextLayout' in state:
        rows.append(state['contextLayout']['receipt'])
        layout = json.loads(Path(state['contextLayout']['receipt']['path']).read_bytes())
        rows.extend([layout['baseline'], layout['previousPage']])
    return rows


def nonsecret(raw):
    # Fail closed on actual credential material; variable names and boolean audit flags are allowed.
    text=raw.decode('utf-8')
    if re.search(r'-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----|\b(?:gh[pousr]_|sk-ant-|AIza)[A-Za-z0-9_-]{20,}|\beyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}',text):
        raise ValueError('credential material refused')
    try:
        value=json.loads(text)
    except ValueError:
        return
    def visit(v):
        if isinstance(v,dict):
            for k,x in v.items():
                if re.search(r'(?:^|_)(?:token|password|secret|cookie|private_key|pin)$',k,re.I) and isinstance(x,str) and x and not re.fullmatch(r'(?:\[.*\]|REDACTED|<.*>|none)',x,re.I):
                    raise ValueError('credential field refused')
                visit(x)
        elif isinstance(v,list):
            for x in v:visit(x)
    visit(value)


def bundle(root=ROOT):
    m=module(root)
    with m.locked(root):
        state,raw,page=m.checked(root)
        paths={root/name:None for name in CORE}
        paths.update({root/name: value for name, value in state.get('contextLayout', {}).get('files', {}).items()})
        for row in dependencies(state):
            p=Path(row['path'])
            if not p.is_absolute() or not (p.is_relative_to(root/'evidence') or (p.suffix=='.json' and any(p.is_relative_to(x) for x in EXTERNAL))):
                raise ValueError('dependency outside nonsecret allowlist')
            if p in paths and paths[p] not in (None,row['sha256']):
                raise ValueError('conflicting dependency hashes')
            paths[p]=row['sha256']
        files=[]
        for p,expected in sorted(paths.items()):
            if any(x.is_symlink() for x in [p,*p.parents]) or not p.is_file():
                raise ValueError('nonregular source')
            b=p.read_bytes()
            if expected is not None and sha(b)!=expected:
                raise ValueError('source dependency changed')
            nonsecret(b)
            files.append({'path':str(p),'sha256':sha(b),'mode':p.stat().st_mode & 0o777,'data':base64.b64encode(b).decode()})
        payload={'revision':state['revision'],'stateSha256':sha(raw),'files':files}
        # Tool changes also trigger synchronization even when revision has not advanced yet.
        fingerprint=sha(json.dumps([(r['path'],r['sha256']) for r in files]).encode())
        return payload,fingerprint


def announce(message):
    COORD.parent.mkdir(parents=True,exist_ok=True)
    with COORD.open('a') as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        f.write('\n- '+stamp()+' AUTOSYNC '+message+'\n')
        f.flush()
        os.fsync(f.fileno())


def status_write(path,status):
    temp=path.with_suffix('.tmp')
    with temp.open('w') as f:
        json.dump(status,f,ensure_ascii=False,indent=2)
        f.write('\n');f.flush();os.fsync(f.fileno())
    temp.replace(path)


def run_attempt(build,send,status_path,force=False):
    try:
        previous=json.loads(status_path.read_text()) if status_path.exists() else {}
    except (ValueError,OSError):
        previous={}
    try:
        payload,fingerprint=build()
        if not force and previous.get('status')=='PASS' and previous.get('fingerprint')==fingerprint:
            return previous
        result=send(payload)
        if result.get('status')!='PASS' or result.get('revision')!=payload['revision'] or result.get('stateSha256')!=payload['stateSha256']:
            raise ValueError('final remote revision/SHA mismatch')
        # If authority advanced during transfer, retain pending and retry newest next minute.
        _,latest=build()
        if latest!=fingerprint:
            raise ValueError('authority advanced during transfer')
        current={'status':'PASS','at':stamp(),'fingerprint':fingerprint,'revision':payload['revision'],'stateSha256':payload['stateSha256'],'result':result,'attempts':previous.get('attempts',0)+1}
        status_write(status_path,current)
        announce('PASS／告警解除（如有）：正式 revision '+str(payload['revision'])+'／SHA '+payload['stateSha256']+'；兩端 check 相符。詳細 '+str(status_path))
        return current
    except Exception as error:
        # Deliberately do not put provider responses or credentials in coordination/logs.
        current={'status':'PENDING_RETRY','at':stamp(),'errorType':type(error).__name__,'reason':str(error) if isinstance(error,ValueError) else 'operator/source unavailable; inspect private attempt receipt','attempts':previous.get('attempts',0)+1,'lastSuccess':previous.get('lastSuccess') or (previous if previous.get('status')=='PASS' else None)}
        status_write(status_path,current)
        if previous.get('status')!='PENDING_RETRY' or previous.get('reason')!=current['reason']:
            announce('WARNING／待重試：'+current['reason']+'；開發 refresh 結果不變，正式只允許完整世代，尚未證明兩端一致；每分鐘重試，不需新 revision。詳細 '+str(status_path))
        return current


def remote_prefix(target):
    return '''import os,json,pathlib,pwd,urllib.request
H=pathlib.Path('/home/chenkuichen')
def meta(k):
 q=urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/'+k,headers={'Metadata-Flavor':'Google'})
 return urllib.request.urlopen(q,timeout=5).read().decode()
identity={k:meta(v) for k,v in {'name':'instance/name','project':'project/project-id','instanceId':'instance/id'}.items()}
if identity != '''+repr(target)+''':raise ValueError('native identity mismatch')
u=pwd.getpwnam('chenkuichen')
if os.getuid()==0:os.initgroups(u.pw_name,u.pw_gid);os.setgid(u.pw_gid);os.setuid(u.pw_uid)
if os.getuid()!=1001:raise ValueError('uid mismatch')
os.environ['HOME']=str(H)
os.chdir(H)
'''


def send(payload):
    state=json.loads(base64.b64decode(next(x['data'] for x in payload['files'] if x['path']==str(ROOT/'state.json'))))
    vm=next(x for x in state['vms'] if x['role']=='production')
    target={'name':vm['name'],'project':vm['project'],'instanceId':str(vm['instanceId'])}
    prefix=remote_prefix(target)
    attempt=HERE/'attempts'/uuid.uuid4().hex
    attempt.mkdir(parents=True,mode=0o700)
    remote=Path('/home/chenkuichen/.cache/jcv-shared-context-autosync')/attempt.name
    packed=base64.b64encode(zlib.compress(json.dumps(payload).encode(),9)).decode()
    pieces=[packed[i:i+16000] for i in range(0,len(packed),16000)]
    sources=[]
    for i,chunk in enumerate(pieces):
        sources.append(prefix+f"W=pathlib.Path({str(remote)!r});W.mkdir(parents=True,exist_ok=True,mode=0o700)\np=W/{str(i)!r}\nwith p.open('x') as f:f.write({chunk!r})\nprint(json.dumps({{'part':{i},'status':'PASS'}}))\n")
    receiver=(HERE/'remote-apply.py').read_text()
    source=prefix+receiver+f"\nimport zlib\nW=Path({str(remote)!r})\npayload=json.loads(zlib.decompress(base64.b64decode(''.join((W/str(i)).read_text() for i in range({len(pieces)})))))\nresult=apply(payload,Path({str(ROOT)!r}),[Path(x) for x in {list(map(str,EXTERNAL))!r}])\nresult['identity']=identity\nprint(json.dumps(result))\n"
    sources.append(source)
    task={'targetIp':vm['externalIp'],'sources':sources,'output':str(attempt/'transport.json')}
    status_write(attempt/'task.json',task)
    node=Path('/home/chenkuichen/.local/share/node-v24.13.1-linux-x64/bin/node')
    cp=subprocess.run([str(node),str(HERE/'operator.mjs'),str(attempt/'task.json')],capture_output=True,text=True,timeout=150)
    (attempt/'operator.log').write_text(cp.stdout+cp.stderr)
    if cp.returncode:
        receipt_path=attempt/'transport.json'
        if receipt_path.exists():
            transcript=json.loads(receipt_path.read_text())
            last=transcript.get('receipts',[])[-1:]
            if last and 'RECEIPT_CONFLICT: ' in last[0].get('output',''):
                conflict=last[0]['output'].split('RECEIPT_CONFLICT: ',1)[1].splitlines()[0]
                raise ValueError('RECEIPT_CONFLICT: '+conflict+'; existing receipt preserved; private attempt '+str(attempt))
        raise ValueError('existing operator sync failed; private attempt '+str(attempt))
    transport=json.loads((attempt/'transport.json').read_text())
    result=json.loads(transport['receipts'][-1]['output'])
    result['transportReceipt']=str(attempt/'transport.json')
    # Public CLI readback is part of remote apply; verify every receipt has a closed/exit0 witness.
    if not all(x['closedObserved'] and x['exitCode']==0 for x in transport['receipts']):
        raise ValueError('operator completion incomplete')
    return result


def main():
    p=argparse.ArgumentParser();p.add_argument('--force',action='store_true');args=p.parse_args()
    os.umask(0o077)
    def authority_bundle():
        if meta('instance/name')!='jcv-code-dev' or meta('project/project-id')!='serious-courage-498515-g0':
            raise ValueError('autosync only runs on authority development host')
        return bundle()
    with (HERE/'sync.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        result=run_attempt(authority_bundle,send,HERE/'status.json',args.force)
        print(json.dumps({k:result[k] for k in ['status','at']},ensure_ascii=False))
        if result['status']!='PASS':sys.exit(1)


if __name__=='__main__':
    main()
