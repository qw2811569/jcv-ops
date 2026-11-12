#!/usr/bin/python3
import importlib.util
import datetime, fcntl, hashlib, json, os, pathlib, select, subprocess, sys, time
BASE = pathlib.Path('/home/chenkuichen/.local/share/jcv-ci-control')
ACCOUNT = 'joyce.lee@cctech-support.com'
PROJECT = 'jcv-code-dev-20261005'
VM = 'jcv-ci-1'
REPO = 'qw2811569/portfolio-dashboard'
HOLD = BASE/'wake-stop.json'
WITNESS = BASE/'witness-until.json'
CONFIG = pathlib.Path('/home/chenkuichen/app/test/.tmp/gcp-spend/config.json')
GCLOUD = ['gcloud', '--account='+ACCOUNT, '--project='+PROJECT, '--format=json']
SOURCE = pathlib.Path('/home/chenkuichen/.local/share/jcv-ci-control/per-repo-20261017-g1')
lanes = {}
for lane in ('p3', 'p4', 'p2'):
    spec = importlib.util.spec_from_file_location(lane + '_wake', SOURCE / (lane + '-wake.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    lanes[lane] = module

def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if r.returncode:
        if cmd[0]=='gcloud' and 'quota' in r.stderr.lower():
            raise RuntimeError('STOP cloud quota insufficient')
        if cmd[0]=='gcloud' and 'permission_denied' in r.stderr.lower():
            raise RuntimeError('STOP cloud IAM permission missing; no IAM mutation')
        raise RuntimeError('command failed: ' + cmd[0] + ' rc=' + str(r.returncode))
    return json.loads(r.stdout) if r.stdout.strip() else None

def log(row):
    row['at'] = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d(%a) %H:%M:%S UTC')
    with (BASE/'controller-receipts.jsonl').open('a') as f:
        f.write(json.dumps(row) + '\n')

def serial(op, token=None):
    cmd = ['ssh', '-T', '-i', str(BASE/'control-key'), '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile='+str(BASE/'serial-known-hosts'), '-o', 'ConnectTimeout=15', '-o', 'EscapeChar=none', '-p', '9600', PROJECT+'.asia-east1-b.'+VM+'.jcvcicontrol.port=2.replay-lines=0@asia-east1-ssh-serialport.googleapis.com']
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    buffer = b''
    def request(req, timeout):
        nonlocal buffer
        p.stdin.write((json.dumps(req)+'\n').encode()); p.stdin.flush()
        deadline = time.monotonic()+timeout
        while time.monotonic()<deadline:
            if select.select([p.stdout], [], [], min(5, deadline-time.monotonic()))[0]:
                b=os.read(p.stdout.fileno(),65536)
                if not b: raise RuntimeError('serial transport closed')
                buffer+=b
                while b'\n' in buffer:
                    line,buffer=buffer.split(b'\n',1)
                    if b'JCV_RESPONSE=' in line:
                        result=json.loads(line.split(b'JCV_RESPONSE=',1)[1])
                        if not result.get('ok'):raise RuntimeError(result.get('error','serial response failed'))
                        return result
        raise RuntimeError('serial response timeout')
    try:
        state=request({'op':'status'},30)
        # First response proves root protocol is running with terminal echo off;
        # token is sent only over this established authenticated stdin stream.
        if op=='audit': state=request({'op':'audit'},60)
        if op=='witness-warm': state=request({'op':'witness-warm'},30)
        if op=='register':
            expected=hashlib.sha256((BASE/'guest-control.py').read_bytes()).hexdigest()
            if state.get('registerWrapperSha256') != hashlib.sha256((BASE/'register-runner.sh').read_bytes()).hexdigest() or state.get('controlSha256') != expected or state.get('runnerVersion')!='2.338.0' or state.get('runnerCommit')!='197ca027b90de199464dee3bb9ff198a1db60967':
                raise RuntimeError('STOP control/version differs before token delivery')
            state=request({'op':'register','token':token},150)
        return state
    finally:
        p.terminate()
        try:p.wait(timeout=5)
        except subprocess.TimeoutExpired:p.kill();p.wait()

def demand():
    found=[]
    # Run status is only discovery; only a queued, matching job needs a runner.
    for state in ['queued','in_progress','pending','waiting','requested']:
        page=1
        while True:
            runs=run(['gh','api',f'repos/{REPO}/actions/runs?status={state}&per_page=100&page={page}'])['workflow_runs']
            for r in runs:
                jpage=1
                while True:
                    jobs=run(['gh','api',f'repos/{REPO}/actions/runs/{r["id"]}/jobs?filter=latest&per_page=100&page={jpage}'])['jobs']
                    for j in jobs:
                        labels={s.lower() for s in j.get('labels',[])}
                        if j['status']=='queued' and labels.intersection({'jcv-dev','jcv-ci-1'}) and labels <= {'self-hosted','linux','x64','jcv-dev','jcv-ci-1','linux-x64'}:
                            found.append({'runId':r['id'],'jobId':j['id'],'head':r['head_sha'],'event':r['event'],'labels':j['labels']})
                    if len(jobs)<100:break
                    jpage+=1
            if len(runs)<100:break
            page+=1
    return found

def spend(vm, now=None):
    original=CONFIG.read_bytes()
    cfg=json.loads(original)
    item=next(v for v in cfg['vms'] if v.get('instanceName')==VM)
    windows=item['running']
    if vm['status']=='TERMINATED' and windows and windows[-1][1] is None:
        stop=vm.get('lastStopTimestamp')
        if not stop:raise RuntimeError('native lastStopTimestamp absent')
        windows[-1][1]=stop
    if vm['status']=='RUNNING' and (not windows or windows[-1][1] is not None):
        start=vm.get('lastStartTimestamp')
        if not start:raise RuntimeError('native lastStartTimestamp absent')
        windows.append([start,None])
    now=now or datetime.datetime.now(datetime.timezone.utc)
    this_month=now.replace(day=1,hour=0,minute=0,second=0,microsecond=0)
    hours=0
    for a,b in windows:
        a=max(datetime.datetime.fromisoformat(a),this_month)
        b=datetime.datetime.fromisoformat(b) if b else now
        hours+=max(0,(b-a).total_seconds())/3600
    item['status']=vm['status']
    item['runningSource']=str(BASE/'controller-receipts.jsonl')
    if CONFIG.read_bytes()!=original:raise RuntimeError('spend config changed concurrently; retry later')
    tmp=CONFIG.with_suffix('.wake.tmp');tmp.write_text(json.dumps(cfg,ensure_ascii=False,indent=2)+'\n');tmp.replace(CONFIG)
    return hours

def monthly_spend_warning(hours, sampled_at=None):
    # Best effort only: accounting/notification failures must never deny CI.
    if hours < 236.5:
        return
    try:
        now = sampled_at or datetime.datetime.now(datetime.timezone.utc)
        month = now.strftime('%Y-%m')
        state_path = BASE/'monthly-spend-warning.json'
        try:
            state = json.loads(state_path.read_text()) if state_path.exists() else {}
        except (ValueError, UnicodeError, OSError):
            state = {}
        if not isinstance(state, dict):
            state = {}
        if not isinstance(state.get(month), list):
            state[month] = []
        delivered = state[month]
        marker = 'gcp-spend ⚠ CI 本月時數超過 236.5 UTC-month=' + month
        line = marker + ' hours=' + str(hours) + ' at=' + now.strftime('%Y-%m-%d(%a) %H:%M:%S UTC') + '\n'
        for name in ('session-coordination.md', 'test-3d-inbox.md'):
            if name in delivered:
                continue
            try:
                path = pathlib.Path('/home/chenkuichen/app/test/.tmp')/name
                # Recover append-before-state crash without duplicating the line.
                contents = path.read_text(errors='replace') if path.exists() else ''
                found = False
                for row in contents.splitlines(keepends=True):
                    if not row.startswith(marker + ' hours=') or not row.endswith('\n'):
                        continue
                    try:
                        value, timestamp = row[len(marker + ' hours='):].rstrip('\n').split(' at=', 1)
                        parsed = datetime.datetime.strptime(timestamp, '%Y-%m-%d(%a) %H:%M:%S UTC')
                        found = float(value) >= 236.5 and parsed.strftime('%Y-%m') == month
                    except (ValueError, OverflowError):
                        continue
                    if found:
                        break
                if not found:
                    with path.open('a') as stream:
                        stream.write(('' if not contents or contents.endswith('\n') else '\n') + line)
                        stream.flush()
                        os.fsync(stream.fileno())
                delivered.append(name)
            except Exception as error:
                try:
                    log({'event':'monthly-spend-warning-failed', 'utcMonth':month, 'target':name, 'error':type(error).__name__})
                except Exception:
                    pass
                continue
        tmp = state_path.with_suffix('.tmp')
        with tmp.open('w') as stream:
            json.dump(state, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, state_path)
    except Exception as error:
        try:
            log({'event':'monthly-spend-warning-state-failed', 'error':type(error).__name__})
        except Exception:
            pass


def retire_budget_hold():
    if not HOLD.exists():
        return
    original = HOLD.read_bytes()
    try:
        row = json.loads(original)
    except (ValueError, UnicodeError):
        return
    if not isinstance(row, dict) or row.get('reason') != 'STOP monthly CI admission budget exhausted':
        return
    # Receipt precedes removal; keep all unrelated/changed HOLDs intact.
    log({'event':'retire-obsolete-budget-hold', 'sha256':hashlib.sha256(original).hexdigest(),
         'reason':row['reason']})
    if HOLD.read_bytes() == original:
        HOLD.unlink()
        log({'event':'obsolete-budget-hold-removed', 'sha256':hashlib.sha256(original).hexdigest()})

def main():
    lock=(BASE/'wake.lock').open('a')
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:return
    vm=run(GCLOUD+['compute','instances','describe',VM,'--zone=asia-east1-b'])
    if str(vm['id'])!='955611109486997079' or vm.get('serviceAccounts') or vm['machineType'].split('/')[-1]!='t2d-standard-8':
        raise RuntimeError('STOP VM identity/profile differs')
    sampled_at=datetime.datetime.now(datetime.timezone.utc)
    hours=spend(vm, sampled_at)
    monthly_spend_warning(hours, sampled_at)
    if '--status' in sys.argv:
        log({'event':'status','vmStatus':vm['status'],'hours':hours,'guest':serial('status') if vm['status']=='RUNNING' else None});return
    retire_budget_hold()
    if HOLD.exists():
        log({'event':'held','vmStatus':vm['status'],'hours':hours});return
    p1_jobs=demand()
    extra_jobs = {lane: module.guarded_demand(sys.modules[__name__]) for lane, module in lanes.items()}
    jobs = p1_jobs + [job for rows in extra_jobs.values() for job in rows]
    witness = False
    if WITNESS.exists():
        deadline=datetime.datetime.fromisoformat(json.loads(WITNESS.read_text())['until'])
        now=datetime.datetime.now(datetime.timezone.utc)
        if deadline.tzinfo is None or deadline > now+datetime.timedelta(hours=2):raise RuntimeError('STOP witness window exceeds two hours')
        witness = now<deadline
    if not jobs and '--register' not in sys.argv and not witness:
        log({'event':'no-demand','vmStatus':vm['status'],'hours':hours});return
    if vm['status']=='TERMINATED':
        op=run(GCLOUD+['compute','instances','start',VM,'--zone=asia-east1-b'])
        current=run(GCLOUD+['compute','instances','describe',VM,'--zone=asia-east1-b'])
        hours=spend(current)
        log({'event':'start','operation':op,'demand':jobs,'hours':hours});return
    if vm['status']!='RUNNING':
        log({'event':'wait-lifecycle','vmStatus':vm['status'],'demand':jobs});return
    boot_age=(datetime.datetime.now(datetime.timezone.utc)-datetime.datetime.fromisoformat(vm['lastStartTimestamp'])).total_seconds()
    if boot_age<90:
        log({'event':'wait-bootstrap','bootAgeSeconds':int(boot_age)});return
    runners=run(['gh','api',f'repos/{REPO}/actions/runners?per_page=100'])['runners']
    own=[r for r in runners if r['name']==VM]
    status=serial('status')
    expected=hashlib.sha256((BASE/'guest-control.py').read_bytes()).hexdigest()
    if status.get('registerWrapperSha256') != hashlib.sha256((BASE/'register-runner.sh').read_bytes()).hexdigest() or status.get('controlSha256') != expected or status.get('runnerVersion')!='2.338.0' or status.get('runnerCommit')!='197ca027b90de199464dee3bb9ff198a1db60967':
        raise RuntimeError('STOP control/version differs before token mint')
    audit_flag=BASE/'audit-next-boot'
    if audit_flag.exists() and not status['active']:
        audit_result=serial('audit')
        log({'event':'fixed-worker-audit','guest':audit_result})
        audit_flag.unlink()
    if own and own[0]['status']=='offline' and not own[0]['busy'] and not status['active']:
        if own[0]['id']==21:raise RuntimeError('STOP runner identity differs')
        run(['gh','api','--method','DELETE',f'repos/{REPO}/actions/runners/{own[0]["id"]}'])
        log({'event':'remove-own-offline','runnerId':own[0]['id']});own=[]
    def admit_extras():
        for lane, module in lanes.items():
            module.admit(sys.modules[__name__], extra_jobs[lane], hours)
    if not p1_jobs and '--register' not in sys.argv and not witness:
        admit_extras()
        log({'event':'extra-repos-admitted','demand':extra_jobs});return
    if own:
        if witness:serial('witness-warm')
        log({'event':'runner-present','runnerId':own[0]['id'],'status':own[0]['status'],'busy':own[0]['busy'],'demand':jobs});admit_extras();return
    if status['active']:
        # GitHub removes the ephemeral registration before the listener/cgroup exits.
        # Never mint a successor token in that gap; let root cleanup finish.
        log({'event':'wait-ephemeral-cleanup','guestActive':True});admit_extras();return
    # Minted value lives only in memory and the SSH/guest config stdin stream.
    token=run(['gh','api','--method','POST',f'repos/{REPO}/actions/runners/registration-token'])['token']
    result=serial('register',token)
    del token
    log({'event':'registered','guest':result,'demand':jobs,'hours':hours})
    admit_extras()

if __name__=='__main__':
    try:main()
    except Exception as e:
        # No raw subprocess output or input values enter persistent logs.
        reason=str(e) if isinstance(e,RuntimeError) else type(e).__name__
        log({'event':'error','error':reason})
        if reason.startswith('STOP') or 'registration failed' in reason:
            HOLD.write_text(json.dumps({'reason':reason,'at':datetime.datetime.now(datetime.timezone.utc).isoformat()}))
        print('controller: '+reason,file=sys.stderr)
        sys.exit(2)
