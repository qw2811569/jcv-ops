#!/usr/bin/python3
"""P3 root supervisor: fixed operations, isolated scratch, no arbitrary commands."""
import datetime
import importlib.util
import hashlib
import json
import os
import pathlib
import pwd
import select
import shutil
import subprocess
import termios
import time

BASE = pathlib.Path('/opt/jcv-p3-ci')
JOB = pathlib.Path('/srv/jcv-p3-ci/job')
RUNNER = BASE / 'runner'
STATE = pathlib.Path('/var/lib/jcv-p3-ci')
SERVICE = 'jcv-p3-ci-runner.service'
ACCOUNT = pwd.getpwnam('jcvp3ci')
CONTROL_SHA = hashlib.sha256(pathlib.Path(__file__).read_bytes()).hexdigest()
VERSION = '2.338.0'
COMMIT = '197ca027b90de199464dee3bb9ff198a1db60967'


def call(args, **kwargs):
    return subprocess.run(args, capture_output=True, text=True, timeout=kwargs.pop('timeout', 20), **kwargs)


def active():
    # Include transitions: never clean a service that still owns processes.
    state = call(['systemctl', 'show', SERVICE, '-p', 'ActiveState', '--value']).stdout.strip()
    return state not in ('inactive', 'failed')



def resources():
    units = ['jcv-ci-runner.service', 'jcv-p2-ci-runner.service', 'jcv-p3-ci-runner.service', 'jcv-p4-ci-runner.service', 'jcvextras.slice']
    fields = ['ActiveState', 'MainPID', 'ControlGroup', 'CPUUsageNSec', 'MemoryCurrent', 'MemoryPeak', 'MemoryMax', 'AllowedCPUs', 'EffectiveCPUs', 'CPUWeight', 'CPUQuotaPerSecUSec']
    result = {}
    for unit in units:
        row = call(['systemctl', 'show', unit] + [arg for key in fields for arg in ['-p', key]])
        result[unit] = dict(line.split('=', 1) for line in row.stdout.splitlines() if '=' in line)
    result['meminfo'] = {line.split(':')[0]: line.split(':')[1].strip() for line in pathlib.Path('/proc/meminfo').read_text().splitlines() if line.split(':')[0] in ['MemTotal', 'MemAvailable', 'SwapTotal', 'SwapFree']}
    result['cpuTicks'] = pathlib.Path('/proc/stat').read_text().splitlines()[0]
    return result


def snapshot():
    fs = os.statvfs(STATE)
    recent = STATE / 'receipts.jsonl'
    rows = recent.read_text().splitlines()[-8:] if recent.exists() else []
    return {'at': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d(%a) %H:%M:%S UTC'), 'active': active(), 'freeBytes': fs.f_bavail * fs.f_frsize,
            'controlSha256': CONTROL_SHA, 'runnerVersion': VERSION, 'runnerCommit': COMMIT,
            'registerWrapperSha256': hashlib.sha256((BASE / 'p3-register.sh').read_bytes()).hexdigest(),
            'resources': resources(), 'recentReceipts': [json.loads(row) for row in rows]}


def receipt(event, **fields):
    with (STATE / 'receipts.jsonl').open('a') as stream:
        stream.write(json.dumps({'at': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d(%a) %H:%M:%S UTC'),
                                 'event': event, **fields}) + '\n')


def clean():
    result = call(['systemctl', 'stop', SERVICE], timeout=40)
    pid = call(['systemctl', 'show', SERVICE, '-p', 'MainPID', '--value']).stdout.strip()
    cg = call(['systemctl', 'show', SERVICE, '-p', 'ControlGroup', '--value']).stdout.strip()
    cgfile = pathlib.Path('/sys/fs/cgroup' + cg) / 'cgroup.procs' if cg else None
    if result.returncode or active() or pid != '0' or (cgfile and cgfile.exists() and cgfile.read_text().strip()):
        raise RuntimeError('cleanup lease absent')
    if JOB.is_symlink() or (JOB.exists() and JOB.stat().st_uid != 0):
        raise RuntimeError('scratch ownership differs')
    if JOB.exists():
        shutil.rmtree(JOB)
    JOB.mkdir(mode=0o750)
    os.chown(JOB, 0, ACCOUNT.pw_gid)
    for name in ('work', 'home', 'diag', 'tmp', 'toolcache', 'browsers'):
        part = JOB / name
        part.mkdir(mode=0o700)
        os.chown(part, ACCOUNT.pw_uid, ACCOUNT.pw_gid)
    for name in ('.runner', '.credentials', '.credentials_rsaparams', '.env', '.path'):
        (RUNNER / name).unlink(missing_ok=True)
    receipt('cleanup-after', mainPid=pid, credentialsRemoved=all(not (RUNNER / name).exists() for name in ('.runner', '.credentials', '.credentials_rsaparams', '.env', '.path')), scratchEmpty=all(not any((JOB / x).iterdir()) for x in ('work', 'home', 'diag', 'tmp', 'toolcache', 'browsers')))


def register(token):
    if active():
        raise RuntimeError('P3 runner already active')
    if not isinstance(token, str) or not 10 < len(token) < 256 or not token.isalnum():
        raise RuntimeError('invalid registration input')
    clean()
    if snapshot()['freeBytes'] < 30 * 1024**3:
        raise RuntimeError('low-water; 30GiB required')
    # stdin -> config environment, never argv, file, log, or response.
    result = call(['/bin/bash', str(BASE / 'p3-register.sh')], cwd=RUNNER, input=token + '\n', timeout=120)
    if result.returncode:
        raise RuntimeError('P3 registration failed rc=' + str(result.returncode))
    for path in (JOB / 'diag').iterdir():
        if path.is_file() and not path.is_symlink():
            os.chown(path, ACCOUNT.pw_uid, ACCOUNT.pw_gid)
    for name in ('.runner', '.credentials', '.credentials_rsaparams', '.env', '.path'):
        path = RUNNER / name
        if path.exists():
            os.chown(path, 0, ACCOUNT.pw_gid)
            path.chmod(0o640)
    if call(['systemctl', 'start', SERVICE]).returncode or not active():
        raise RuntimeError('P3 service start failed')
    receipt('registered', name='jcv-ci-1-p3', labels=['self-hosted', 'jcv-ci-1', 'jcv-podcast'])


def audit():
    if active():
        raise RuntimeError('audit requires inactive P3 lease')
    # Use the actual service sandbox, including mount/proc isolation.
    probe = '''
import pathlib,json,socket,os
checks={}
for path in ['/srv/jcv-ci/job', '/srv/jcv-ci/git-cache', '/opt/jcv-ci/runner', '/var/lib/jcv-ci', '/srv/jcv-p2-ci/job', '/var/lib/jcv-p2-ci', '/opt/jcv-p2-ci/runner', '/srv/jcv-p4-ci/job', '/var/lib/jcv-p4-ci', '/opt/jcv-p4-ci/runner', '/home', '/run/user', '/dev/mqueue']:
    try:list(pathlib.Path(path).iterdir());checks[path]=False
    except (PermissionError,FileNotFoundError):checks[path]=True
for host,port in [('169.254.169.254',80),('10.42.0.2',80),('10.43.0.2',8443),('10.140.0.2',80)]:
    try:socket.create_connection((host,port),timeout=2).close();checks[host]=False
    except OSError:checks[host]=True
p=pathlib.Path('/srv/jcv-p3-ci/job/work/audit-probe');p.write_text('probe');checks['ownScratchWritable']=p.read_text()=='probe'
checks['freshShmMount']=not pathlib.Path('/dev/shm/p3-job-isolation-probe').exists()
pathlib.Path('/dev/shm/p3-job-isolation-probe').write_text('probe')
try:socket.socket(socket.AF_INET6,socket.SOCK_STREAM).close();checks['ipv6Denied']=False
except OSError:checks['ipv6Denied']=True
checks['noP1CacheEnvironment']='GIT_ALTERNATE_OBJECT_DIRECTORIES' not in os.environ
checks['noSecretsEnvironment']=not any(x in os.environ for x in ['GH_TOKEN','GITHUB_TOKEN','GOOGLE_APPLICATION_CREDENTIALS'])
print(json.dumps(checks));raise SystemExit(0 if all(checks.values()) else 2)
'''
    # Read the runner's actual sandbox properties; audit must not drift from the unit.
    properties = {'User', 'Group', 'NoNewPrivileges', 'ProtectSystem', 'ProtectHome', 'PrivateTmp',
                  'PrivateDevices', 'PrivateIPC', 'TemporaryFileSystem', 'ProtectProc', 'ProcSubset',
                  'RestrictAddressFamilies', 'InaccessiblePaths', 'ReadWritePaths', 'UMask',
                  'MemoryHigh', 'MemoryMax', 'AllowedCPUs', 'TasksMax', 'UnsetEnvironment', 'Slice', 'CPUQuota', 'CPUWeight'}
    args = ['systemd-run', '--quiet', '--wait', '--collect', '--pipe', '--unit=jcv-p3-ci-audit']
    for line in (BASE / 'jcv-p3-ci-runner.service').read_text().splitlines():
        key, separator, value = line.partition('=')
        if separator and key in properties:
            args.append('--property=' + line)
        elif separator and key == 'Environment':
            args.append('--setenv=' + value)
    args += ['/usr/bin/python3', '-I', '-c', probe]
    result = call(args, timeout=45)
    if result.returncode:
        raise RuntimeError('P3 sandbox audit failed')
    checks = json.loads(result.stdout)
    checks['shmDidNotEscapeToHost'] = not pathlib.Path('/dev/shm/p3-job-isolation-probe').exists()
    second = args.copy()
    second[second.index('--unit=jcv-p3-ci-audit')] = '--unit=jcv-p3-ci-audit-next'
    second[-1] = "import pathlib;raise SystemExit(2 if pathlib.Path('/dev/shm/p3-job-isolation-probe').exists() else 0)"
    checks['nextJobCannotSeePreviousShm'] = call(second, timeout=30).returncode == 0
    if not all(checks.values()):
        raise RuntimeError('P3 shared-memory audit failed')
    clean()
    receipt('sandbox-audit', checks=checks)
    return checks


def main():
    fd = os.open('/dev/ttyS3', os.O_RDWR | os.O_NOCTTY)
    attrs = termios.tcgetattr(fd)
    attrs[3] &= ~(termios.ECHO | termios.ECHONL)
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    p2 = None
    if pathlib.Path('/opt/jcv-p2-ci/p2-guest.py').exists():
        spec = importlib.util.spec_from_file_location('fixed_p2_guest', '/opt/jcv-p2-ci/p2-guest.py')
        p2 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(p2)
        p2.clean()
        if p2.call([str(p2.RUNNER / 'bin/Runner.Listener'), '--version']).stdout.strip() != VERSION:
            raise RuntimeError('P2 runner version differs')
        if p2.call([str(p2.RUNNER / 'bin/Runner.Listener'), '--commit']).stdout.strip() != COMMIT:
            raise RuntimeError('P2 runner commit differs')
    p2_was_active = False
    clean()
    # Validate binary before any low-privilege listener shares diagnostic files.
    if call([str(RUNNER / 'bin/Runner.Listener'), '--version']).stdout.strip() != VERSION:
        raise RuntimeError('P3 runner version differs')
    if call([str(RUNNER / 'bin/Runner.Listener'), '--commit']).stdout.strip() != COMMIT:
        raise RuntimeError('P3 runner commit differs')
    buffer = b''
    was_active = False
    while True:
        if p2 is not None:
            p2_active = p2.active()
            if p2_was_active and not p2_active:
                p2.receipt('runner-ended')
                p2.clean()
            if p2_active and p2.snapshot()['freeBytes'] < 15 * 1024**3:
                p2.receipt('low-water-stop')
                p2.clean()
                p2_active = False
            p2_was_active = p2_active
        now_active = active()
        if was_active and not now_active:
            receipt('runner-ended')
            clean()
        if now_active and snapshot()['freeBytes'] < 15 * 1024**3:
            receipt('low-water-stop')
            clean()
            now_active = False
        was_active = now_active
        # P1's existing supervisor owns VM idle30 poweroff and observes all Workers.
        if not select.select([fd], [], [], 5)[0]:
            continue
        buffer += os.read(fd, 4096)
        if len(buffer) > 8192:
            buffer = b''
        while b'\n' in buffer:
            raw, buffer = buffer.split(b'\n', 1)
            request = None
            try:
                request = json.loads(raw)
                lane = request.get('lane', 'p3')
                if lane not in ('p3', 'p2') or (lane == 'p2' and p2 is None):
                    raise RuntimeError('unsupported lane')
                target = p2 if lane == 'p2' else None
                if target is not None:
                    op = request.get('op')
                    checks = None
                    if op == 'register':
                        target.register(request.get('token'))
                        p2_was_active = True
                    elif op == 'audit':
                        checks = target.audit()
                    elif op != 'status':
                        raise RuntimeError('unsupported P2 operation')
                    response = {'ok': True, **target.snapshot(), 'transportSha256': CONTROL_SHA}
                    if checks is not None:
                        response['checks'] = checks
                    request = raw = None
                    os.write(fd, ('JCV_P2_RESPONSE=' + json.dumps(response) + '\n').encode())
                    continue
                op = request.get('op')
                checks = None
                if op == 'register':
                    register(request.get('token'))
                    was_active = True
                elif op == 'audit':
                    checks = audit()
                elif op != 'status':
                    raise RuntimeError('unsupported operation')
                response = {'ok': True, **snapshot()}
                if checks is not None:
                    response['checks'] = checks
            except Exception as error:
                # No raw input/subprocess output enters the serial response.
                response = {'ok': False, 'error': str(error) if isinstance(error, RuntimeError) else type(error).__name__}
            prefix = 'JCV_P2_RESPONSE=' if isinstance(request, dict) and request.get('lane') == 'p2' else 'JCV_P3_RESPONSE='
            request = raw = None
            os.write(fd, (prefix + json.dumps(response) + '\n').encode())


if __name__ == '__main__':
    main()
