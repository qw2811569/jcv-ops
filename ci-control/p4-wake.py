#!/usr/bin/python3
"""P4 extension loaded by wake.py under its existing wake.lock."""
import hashlib
import datetime
import json
import os
import pathlib
import select
import subprocess
import time

REPO = 'qw2811569/jcv-courses'
NAME = 'jcv-ci-1-p4'
LABELS = {'self-hosted', 'linux', 'x64', 'jcv-ci-1', 'p4'}
BASE = pathlib.Path(__file__).resolve().parent


def matches(job):
    labels = {label.lower() for label in job.get('labels', [])}
    return job['status'] == 'queued' and {'self-hosted', 'jcv-ci-1', 'p4'} <= labels <= LABELS


def demand(run):
    found = []
    # Run status is only discovery; matches() still requires a queued job.
    for state in ('queued', 'in_progress', 'pending', 'waiting', 'requested'):
        page = 1
        while True:
            runs = run(['gh', 'api', f'repos/{REPO}/actions/runs?status={state}&per_page=100&page={page}'])['workflow_runs']
            for workflow in runs:
                jpage = 1
                while True:
                    jobs = run(['gh', 'api', f'repos/{REPO}/actions/runs/{workflow["id"]}/jobs?filter=latest&per_page=100&page={jpage}'])['jobs']
                    found.extend({'repo': REPO, 'runId': workflow['id'], 'jobId': job['id'],
                                  'head': workflow['head_sha'], 'event': workflow['event'], 'labels': job['labels']}
                                 for job in jobs if matches(job))
                    if len(jobs) < 100:
                        break
                    jpage += 1
            if len(runs) < 100:
                break
            page += 1
    return found


def serial(wake, op, token=None):
    if op not in ('status', 'register', 'audit'):
        raise RuntimeError('unsupported P4 operation')
    cmd = ['ssh', '-T', '-i', str(wake.BASE / 'control-key'), '-o', 'IdentitiesOnly=yes',
           '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
           '-o', 'UserKnownHostsFile=' + str(wake.BASE / 'serial-known-hosts'),
           '-o', 'ConnectTimeout=15', '-o', 'EscapeChar=none', '-p', '9600',
           wake.PROJECT + '.asia-east1-b.' + wake.VM + '.jcvcicontrol.port=3.replay-lines=0@asia-east1-ssh-serialport.googleapis.com']
    process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    buffer = b''

    def request(payload, timeout):
        nonlocal buffer
        process.stdin.write((json.dumps(payload) + '\n').encode())
        process.stdin.flush()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if select.select([process.stdout], [], [], min(5, deadline - time.monotonic()))[0]:
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    raise RuntimeError('P4 serial closed')
                buffer += chunk
                while b'\n' in buffer:
                    line, buffer = buffer.split(b'\n', 1)
                    if b'JCV_P4_RESPONSE=' in line:
                        result = json.loads(line.split(b'JCV_P4_RESPONSE=', 1)[1])
                        if not result.get('ok'):
                            raise RuntimeError(result.get('error', 'P4 serial failed'))
                        return result
        raise RuntimeError('P4 serial timeout')

    try:
        state = request({'op': 'status'}, 30)
        # Prove echo off and pin the fixed guest before delivering secrets.
        if state.get('controlSha256') != hashlib.sha256((BASE / 'p4-guest.py').read_bytes()).hexdigest() or state.get('registerWrapperSha256') != hashlib.sha256((BASE / 'p4-register.sh').read_bytes()).hexdigest() or state.get('runnerVersion') != '2.338.0' or state.get('runnerCommit') != '197ca027b90de199464dee3bb9ff198a1db60967':
            raise RuntimeError('STOP P4 control/version differs before token delivery')
        if op != 'status':
            payload = {'op': op}
            if op == 'register':
                payload['token'] = token
            state = request(payload, 150 if op == 'register' else 60)
        return state
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def hold(reason):
    # P4 errors never write the original controller's global HOLD.
    (BASE / 'p4-hold.json').write_text(json.dumps({'reason': reason,
        'at': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d(%a) %H:%M:%S UTC')}))


def safe_for_p1(wake):
    try:
        return not serial(wake, 'status')['active']
    except Exception:
        # Guest unavailable: require both registration and job evidence before admitting P1.
        try:
            runners = wake.run(['gh', 'api', f'repos/{REPO}/actions/runners?per_page=100'])['runners']
            if any(r['name'] == NAME and (r['status'] == 'online' or r['busy']) for r in runners):
                return False
            page = 1
            while True:
                runs = wake.run(['gh', 'api', f'repos/{REPO}/actions/runs?status=in_progress&per_page=100&page={page}'])['workflow_runs']
                for workflow in runs:
                    jpage = 1
                    while True:
                        jobs = wake.run(['gh', 'api', f'repos/{REPO}/actions/runs/{workflow["id"]}/jobs?filter=latest&per_page=100&page={jpage}'])['jobs']
                        if any(j['status'] == 'in_progress' and j.get('runner_name') == NAME for j in jobs):
                            return False
                        if len(jobs) < 100:
                            break
                        jpage += 1
                if len(runs) < 100:
                    return True
                page += 1
        except Exception:
            # Neither control nor GitHub can prove inactivity; wait without a global HOLD.
            return False


def guarded_demand(wake):
    if (BASE / 'p4-hold.json').exists():
        return []
    try:
        return demand(wake.run)
    except Exception as error:
        hold(type(error).__name__)
        wake.log({'event': 'p4-demand-held', 'error': type(error).__name__})
        return []


def guarded_admit(wake, jobs, p1_jobs, p1_present, p1_active, hours):
    if (BASE / 'p4-hold.json').exists():
        return not safe_for_p1(wake)
    try:
        return admit(wake, jobs, p1_jobs, p1_present, p1_active, hours)
    except Exception as error:
        hold(type(error).__name__)
        wake.log({'event': 'p4-admission-held', 'error': type(error).__name__})
        return not safe_for_p1(wake)


def admit(wake, jobs, p1_jobs, p1_present, p1_active, hours):
    """True when P4 owns the lane; otherwise preserve the original P1 path."""
    state = serial(wake, 'status')
    if state['active']:
        wake.log({'event': 'p4-runner-active', 'demand': jobs})
        return True
    # P1 gets priority at admission; never interrupt a worker or cleanup gap.
    if p1_jobs or p1_present or p1_active or not jobs:
        return False
    runners = wake.run(['gh', 'api', f'repos/{REPO}/actions/runners?per_page=100'])['runners']
    own = [runner for runner in runners if runner['name'] == NAME]
    for runner in own:
        if runner['status'] != 'offline' or runner['busy']:
            wake.log({'event': 'p4-registration-present', 'runnerId': runner['id']})
            return True
        wake.run(['gh', 'api', '--method', 'DELETE', f'repos/{REPO}/actions/runners/{runner["id"]}'])
        wake.log({'event': 'p4-remove-offline', 'runnerId': runner['id']})
    wake.serial('witness-warm')
    token = wake.run(['gh', 'api', '--method', 'POST', f'repos/{REPO}/actions/runners/registration-token'])['token']
    result = serial(wake, 'register', token)
    del token
    wake.log({'event': 'p4-registered', 'guest': result, 'demand': jobs, 'hours': hours})
    return True
