#!/usr/bin/python3
"""Root serial protocol. No arbitrary commands and no secret output."""
import datetime, hashlib, glob, grp, json, os, pathlib, pwd, select, shutil, subprocess, termios, time
BASE = pathlib.Path('/var/lib/jcv-ci')
RUNNER = pathlib.Path('/opt/jcv-ci/runner')
JOB = pathlib.Path('/srv/jcv-ci/job')
uid = pwd.getpwnam('jcvci').pw_uid
gid = grp.getgrnam('jcvci').gr_gid
started = idle = time.monotonic()
CONTROL_SHA = hashlib.sha256(pathlib.Path(__file__).read_bytes()).hexdigest()
min_free = os.statvfs(BASE).f_bavail * os.statvfs(BASE).f_frsize
memory_peak = 0
job_receipts = []
RUNNER_VERSION = RUNNER_COMMIT = ''

def call(args, **kw):
    return subprocess.run(args, capture_output=True, text=True, **kw)

def active():
    return call(['systemctl', 'is-active', 'jcv-ci-runner.service']).returncode == 0

def durable_receipts():
    p = BASE/'receipts.jsonl'
    if not p.exists(): return []
    return [json.loads(row) for row in p.read_text().splitlines()[-12:]]

def audit():
    if active() or call(['pgrep', '-x', 'Runner.Worker']).returncode == 0:
        raise RuntimeError('audit requires inactive runner lease')
    # Fixed low-privilege probes only. No request-supplied paths or commands.
    code = """
import socket, pathlib, json, urllib.request
checks = {}
for name, host, port in [('metadata', '169.254.169.254', 80), ('staging', '10.43.0.2', 8443), ('development', '10.42.0.2', 80), ('production', '10.140.0.2', 80)]:
    try:
        with socket.create_connection((host, port), timeout=2): pass
        checks[name+'Denied'] = False
    except OSError: checks[name+'Denied'] = True
try:
    pathlib.Path('/opt/jcv-ci/audit-denied').write_text('probe')
    checks['rootInstallWriteDenied'] = False
except PermissionError: checks['rootInstallWriteDenied'] = True
try:
    with urllib.request.urlopen('https://api.github.com', timeout=10) as r:
        checks['publicHttpsReachable'] = r.status == 200
except Exception: checks['publicHttpsReachable'] = False
p=pathlib.Path('/srv/jcv-ci/job/work/audit-probe');p.write_bytes(b'x'*1048576)
checks['workerScratchWritable'] = p.stat().st_size == 1048576
print(json.dumps(checks))
"""
    r = call(['/usr/bin/setpriv', '--reuid='+str(uid), '--regid='+str(gid), '--clear-groups', '/usr/bin/python3', '-I', '-c', code], timeout=25)
    if r.returncode: raise RuntimeError('fixed worker audit failed rc='+str(r.returncode))
    checks = json.loads(r.stdout)
    version_low = ['/usr/bin/setpriv', '--reuid='+str(uid), '--regid='+str(gid), '--clear-groups', str(RUNNER/'bin/Runner.Listener'), '--version']
    collision = False
    for attempt in range(10):
        root = call([str(RUNNER/'bin/Runner.Listener'), '--version'])
        user = call(version_low)
        if root.returncode == 0 and user.returncode != 0:
            collision = True
            break
    for p in (JOB/'diag').iterdir():
        if p.is_file() and not p.is_symlink():os.chown(p, uid, gid)
    checks['actualBinaryTwoUidTraceCollisionObserved'] = collision
    checks['actualBinaryAfterOwnershipRepairPasses'] = call(version_low).returncode == 0
    low = ['/usr/bin/setpriv', '--reuid='+str(uid), '--regid='+str(gid), '--clear-groups', '/opt/jcv-ci/sudo-deps-check.py']
    checks['preinstalledDependencyAccepted'] = call(low+['--', 'sh', '-c', 'apt-get update && apt-get install -y --no-install-recommends fonts-freefont-ttf']).returncode == 0
    checks['arbitrarySudoDenied'] = call(low+['rm', '-rf', '/']).returncode != 0
    checks['unapprovedDependencyDenied'] = call(low+['--', 'sh', '-c', 'apt-get update && apt-get install -y --no-install-recommends unapproved-ci-package']).returncode != 0
    # Real filesystem allocation, root-controlled and outside rebuildable scratch.
    # The fake value cannot reach config: admission must reject it before spawn.
    fill = BASE/'audit-low-water.fill'
    if fill.exists(): raise RuntimeError('prior low-water probe requires root recovery')
    with fill.open('xb') as stream: os.fchmod(stream.fileno(), 0o600)
    try:
        allocation = snapshot()['freeBytes'] - 20*1024**3
        r = call(['/usr/bin/fallocate', '-l', str(allocation), str(fill)])
        if r.returncode: raise RuntimeError('low-water allocation failed')
        before = snapshot()['freeBytes']
        rejected = False
        try:
            register('NATIVEGUARDPROBEONLY')
        except RuntimeError as error:
            rejected = str(error).startswith('low-water;')
        checks['nativeBelow30GiB'] = before < 30*1024**3
        checks['nativeLowWaterRejectsBeforeConfig'] = rejected
    finally:
        fill.unlink()
    probe = """
import pathlib,tempfile,os,errno,sys,json
mode=sys.argv[1];p=pathlib.Path('/srv/jcv-ci/job/work/sandbox-probe-'+mode);q=pathlib.Path(tempfile.gettempdir())/('sandbox-probe-'+mode)
p.write_text('fixture');result=None
try:
    os.link(p,q);result='linked'
except OSError as error:result=error.errno
finally:
    p.unlink(missing_ok=True);q.unlink(missing_ok=True)
print(json.dumps({'tmpdir':tempfile.gettempdir(),'result':result}))
sys.exit(0 if (mode=='negative' and result==errno.EXDEV) or (mode=='positive' and result=='linked') else 2)
"""
    # Real systemd mounts/protection, identical to the runner's filesystem policy.
    for mode,tmpdir in [('negative','/tmp'),('positive',str(JOB/'tmp'))]:
        args=['systemd-run','--quiet','--wait','--collect','--pipe','--unit=jcv-ci-tmp-probe-'+str(os.getpid())+'-'+mode,
              '--property=User=jcvci','--property=Group=jcvci','--property=ProtectSystem=strict','--property=ProtectHome=yes',
              '--property=PrivateTmp=yes','--property=PrivateDevices=yes','--property=NoNewPrivileges=yes',
              '--property=ReadWritePaths='+str(JOB),'--setenv=TMPDIR='+tmpdir,'/usr/bin/python3','-I','-c',probe,mode]
        result=call(args,timeout=40)
        checks['sandboxCrossMountExdevObserved' if mode=='negative' else 'sandboxScratchTmpHardlinkPasses']=result.returncode==0
    checks['nativeSpaceRecoveryAbove30GiB'] = snapshot()['freeBytes'] >= 30*1024**3
    receipt({'event': 'native-low-water-probe', 'beforeFreeBytes': before, 'afterFreeBytes': snapshot()['freeBytes'], 'fakeInputNeverDispatched': rejected, **snapshot()})
    clean()
    checks['scratchProbeRemovedAfterRootCleanup'] = not (JOB/'work/audit-probe').exists()
    checks['postCleanupAbove30GiB'] = snapshot()['freeBytes'] >= 30*1024**3
    receipt({'event': 'fixed-worker-audit', 'checks': checks, **snapshot()})
    if not all(checks.values()): raise RuntimeError('fixed worker audit negative control differs')

def workspace_pack_bytes():
    p=JOB/'work/portfolio-dashboard/portfolio-dashboard/.git/objects/pack'
    total=0
    try:
        with os.scandir(p) as entries:
            for i,entry in enumerate(entries):
                if i>=4096:return -1
                if entry.name.endswith('.pack') and entry.is_file(follow_symlinks=False):total+=entry.stat(follow_symlinks=False).st_size
    except OSError:pass
    return total

def snapshot():
    s = os.statvfs(BASE)
    return {'at': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d(%a) %H:%M:%S UTC'), 'active': active(), 'freeBytes': s.f_bavail * s.f_frsize, 'idleSeconds': int(time.monotonic() - idle), 'runnerVersion': RUNNER_VERSION, 'runnerCommit': RUNNER_COMMIT, 'controlSha256': CONTROL_SHA, 'controlPid': os.getpid(), 'registerWrapperSha256': hashlib.sha256(pathlib.Path('/opt/jcv-ci/register-runner.sh').read_bytes()).hexdigest(), 'diskMinFreeBytes': min_free, 'sampledMemoryPeakBytes': memory_peak, 'recentReceipts': durable_receipts(), 'workspacePackBytes': workspace_pack_bytes(), 'memoryPeak': call(['systemctl', 'show', 'jcv-ci-runner.service', '-p', 'MemoryPeak', '--value']).stdout.strip()}

def receipt(row):
    row.pop('recentReceipts', None)
    job_receipts.append(row)
    del job_receipts[:-12]
    with (BASE / 'receipts.jsonl').open('a') as f:
        f.write(json.dumps(row) + '\n')

def clean(cache_refresh=False):
    global idle
    # Kill the full systemd cgroup before touching the dedicated scratch tree.
    result = call(['systemctl', 'stop', 'jcv-ci-runner.service'])
    pid = call(['systemctl', 'show', 'jcv-ci-runner.service', '-p', 'MainPID', '--value'])
    group = call(['systemctl', 'show', 'jcv-ci-runner.service', '-p', 'ControlGroup', '--value'])
    if result.returncode or pid.returncode or group.returncode or active() or pid.stdout.strip() != '0':
        raise RuntimeError('cleanup lease absent')
    cg = group.stdout.strip()
    cgfile = pathlib.Path('/sys/fs/cgroup' + cg) / 'cgroup.procs' if cg else None
    if cgfile and cgfile.exists() and cgfile.read_text().strip():
        raise RuntimeError('cleanup lease absent')
    if JOB.is_symlink() or (JOB.exists() and JOB.stat().st_uid != 0):
        raise RuntimeError('scratch ownership differs')
    if not cache_refresh:
        try:
            call(['/usr/bin/python3','-I','/opt/jcv-ci/git-cache.py','sweep'],timeout=30)
        except Exception:
            pass
    if cache_refresh:
        try:
            cache_result = call(['/usr/bin/python3', '-I', '/opt/jcv-ci/git-cache.py', 'refresh'], timeout=510)
            cache_note = {'returncode': cache_result.returncode, 'result': cache_result.stdout.strip()[:2048]}
        except Exception as error:
            cache_note = {'returncode': -1, 'error': type(error).__name__}
        receipt({'event': 'git-cache-refresh', **cache_note, **snapshot()})
    receipt({'event': 'cleanup-before', **snapshot()})
    if JOB.exists():
        shutil.rmtree(JOB)
    JOB.mkdir(mode=0o755)
    for part in ['work', 'home', 'diag', 'tmp']:
        p = JOB / part
        p.mkdir()
        os.chown(p, uid, gid)
    for p in RUNNER.glob('.*'):
        if p.name in ['.runner', '.credentials', '.credentials_rsaparams', '.env', '.path']:
            p.unlink()
    idle = time.monotonic()
    receipt({'event': 'cleanup-after', **snapshot()})

def register(token):
    global idle, min_free, memory_peak, was_active
    if active():
        raise RuntimeError('runner already active')
    if not isinstance(token, str) or not 10 < len(token) < 256 or not token.isalnum():
        raise RuntimeError('registration input invalid')
    clean()
    if snapshot()['freeBytes'] < 30 * 1024**3:
        raise RuntimeError('low-water; recover only after clean lease and 30GiB restored')
    cache_ready = False
    try:
        cache_result = call(['/usr/bin/python3', '-I', '/opt/jcv-ci/git-cache.py', 'prepare'], timeout=60)
        cache_ready = cache_result.returncode == 0
        receipt({'event': 'git-cache-prepare', 'returncode': cache_result.returncode, 'result': cache_result.stdout.strip()[:2048], **snapshot()})
    except Exception as error:
        receipt({'event': 'git-cache-prepare-failed', 'error': type(error).__name__, **snapshot()})
    if not cache_ready:
        # Cache is optional. Only failure to remove its injection blocks registration.
        dropin = pathlib.Path('/etc/systemd/system/jcv-ci-runner.service.d/20-git-cache.conf')
        dropin.parent.mkdir(parents=True, exist_ok=True)
        dropin.write_text('[Service]\nUnsetEnvironment=GIT_ALTERNATE_OBJECT_DIRECTORIES\n')
        if call(['systemctl', 'daemon-reload'], timeout=15).returncode:
            raise RuntimeError('STOP cannot remove failed cache injection')
    # stdin -> shell read -> native runner environment input; never token argv.
    r = call(['/bin/bash', '/opt/jcv-ci/register-runner.sh'], cwd=RUNNER, input=token+'\n', timeout=120)
    if r.returncode:
        # Never serialize raw config output; it may contain token prompts/errors.
        detail = (r.stdout + r.stderr).lower()
        category = next((word for word in ['must not run with sudo', 'dependencies is missing', 'permission denied', 'access to the path', 'already exists', 'not found', 'unauthorized', 'forbidden', 'connection', 'readkey'] if word in detail), 'unclassified')
        raise RuntimeError('registration failed rc=' + str(r.returncode) + ' category=' + category)
    # config and listener share second-granularity Runner_* diagnostics.
    # Retire root ownership before the unprivileged listener can append.
    for p in (JOB/'diag').iterdir():
        if p.is_file() and not p.is_symlink():os.chown(p, uid, gid)
    for p in RUNNER.glob('.*'):
        if p.is_file():
            os.chown(p, 0, gid)
            os.chmod(p, 0o640)
    r = call(['systemctl', 'start', 'jcv-ci-runner.service'])
    if r.returncode or not active():
        raise RuntimeError('runner service start differs')
    idle = time.monotonic()
    min_free = snapshot()['freeBytes']
    memory_peak = 0
    was_active = True
    receipt({'event': 'registered', **snapshot()})

fd = os.open('/dev/ttyS1', os.O_RDWR | os.O_NOCTTY)
attrs = termios.tcgetattr(fd)
attrs[3] &= ~(termios.ECHO | termios.ECHONL)
termios.tcsetattr(fd, termios.TCSANOW, attrs)
clean()
# Query once before any worker listener exists. Never launch a root Runner
# process from a status response while a same-second user listener starts.
RUNNER_VERSION = call([str(RUNNER/'bin/Runner.Listener'), '--version']).stdout.strip()
RUNNER_COMMIT = call([str(RUNNER/'bin/Runner.Listener'), '--commit']).stdout.strip()
for p in (JOB/'diag').iterdir():
    if p.is_file() and not p.is_symlink():os.chown(p, uid, gid)
buffer = b''
was_active = False
while True:
    now_active = active()
    sample = os.statvfs(BASE)
    min_free = min(min_free, sample.f_bavail * sample.f_frsize)
    peak = call(['systemctl', 'show', 'jcv-ci-runner.service', '-p', 'MemoryPeak', '--value']).stdout.strip()
    if peak.isdigit(): memory_peak = max(memory_peak, int(peak))
    workers = call(['pgrep', '-x', 'Runner.Worker']).returncode == 0
    if workers: idle = time.monotonic()
    if now_active and sample.f_bavail * sample.f_frsize < 15 * 1024**3:
        receipt({'event': 'low-water-stop', **snapshot()})
        clean()
        now_active = False
    if was_active and not now_active:
        receipt({'event': 'runner-ended', **snapshot()})
        clean(cache_refresh=True)
    was_active = now_active
    # No outstanding registration/worker: waiting 30min also covers listeners
    # waiting for GitHub assignment. First stop the listener, then power off.
    if time.monotonic() - idle >= 1800:
        workers = call(['pgrep', '-x', 'Runner.Worker']).returncode == 0
        if not workers:
            call(['systemctl', 'stop', 'jcv-ci-runner.service'])
            receipt({'event': 'idle-poweroff', **snapshot()})
            call(['systemctl', 'poweroff'])
            break
        idle = time.monotonic()
    if select.select([fd], [], [], 5)[0]:
        buffer += os.read(fd, 4096)
        if len(buffer) > 8192:
            buffer = b''
        if b'\n' not in buffer:
            continue
        raw, buffer = buffer.split(b'\n', 1)
        try:
            req = json.loads(raw)
            if req.get('op') == 'register':
                register(req.get('token'))
            elif req.get('op') == 'witness-warm':
                idle = time.monotonic()
            elif req.get('op') == 'audit':
                audit()
            elif req.get('op') == 'git-cache-status':
                p=pathlib.Path('/srv/jcv-ci/git-cache/receipts.jsonl')
                rows=[]
                if p.exists():
                    with p.open('rb') as stream:
                        size=p.stat().st_size;offset=max(0,size-1024*1024);stream.seek(offset)
                        if offset:stream.readline()
                        rows=stream.read(1024*1024).decode().splitlines()[-8:]
                os.write(fd, ('JCV_RESPONSE='+json.dumps({'ok':True,'cacheReceipts':[json.loads(x) for x in rows]})+'\n').encode())
                continue
            elif req.get('op') in ['git-cache-fault-probe','git-cache-compare']:
                if active():raise RuntimeError('cache probe requires inactive worker')
                mode='fault-probe' if req['op']=='git-cache-fault-probe' else 'compare'
                args=['/usr/bin/python3','-I','/opt/jcv-ci/git-cache.py',mode]
                if mode=='compare':
                    for field,length in [('head',40),('tree',40),('listSha256',64)]:
                        value=req.get(field,'')
                        if not isinstance(value,str) or len(value)!=length or any(c not in '0123456789abcdef' for c in value):raise ValueError('invalid expected digest')
                        args.append(value)
                r=call(args,timeout=510)
                os.write(fd,('JCV_RESPONSE='+json.dumps({'ok':True,'probe':json.loads(r.stdout)})+'\n').encode())
                continue
            elif req.get('op') == 'git-cache-inspect':
                if active():raise RuntimeError('inspection requires inactive worker')
                r=call(['/usr/bin/python3','-I','/opt/jcv-ci/git-cache.py','inspect'],timeout=510)
                os.write(fd,('JCV_RESPONSE='+json.dumps({'ok':True,'inspect':json.loads(r.stdout)})+'\n').encode())
                continue
            elif req.get('op') != 'status':
                raise RuntimeError('unsupported operation')
            response = {'ok': True, **snapshot()}
        except Exception as e:
            response = {'ok': False, 'error': type(e).__name__ + ': ' + str(e)}
        os.write(fd, ('JCV_RESPONSE=' + json.dumps(response) + '\n').encode())
