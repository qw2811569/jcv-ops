#!/usr/bin/env python3
"""Assistant-only OPS-24 transport; writes private development receipts, production is read-only."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import uuid

HERE = Path(__file__).resolve().parent
PROFILE = Path('/home/chenkuichen/.config/jcv-development')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def require(ok, code):
    if not ok:
        raise RuntimeError(code)


def write(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)


def record(path, value):
    write(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode())


def shared_check(directory):
    pattern = r'revision (\d+)；state SHA256：([a-f0-9]{64})'
    before = re.search(pattern, (PROFILE / 'AI_CONTEXT.md').read_text()).groups()
    check = subprocess.run(['/usr/bin/python3', str(PROFILE / 'shared-context.py'), 'check'],
                           capture_output=True, timeout=60)
    write(directory / 'shared-check-stdout.txt', check.stdout)
    write(directory / 'shared-check-stderr.txt', check.stderr)
    value = json.loads(check.stdout) if check.returncode == 0 else {}
    after = re.search(pattern, (PROFILE / 'AI_CONTEXT.md').read_text()).groups()
    require(check.returncode == 0 and value.get('status') == 'PASS' and before == after
            and (str(value.get('revision')), value.get('stateSha256')) == after, 'shared_context_check_failed')
    return value


def ssh_command(source, policy, deadline):
    b64 = lambda raw: base64.b64encode(raw).decode()
    wrapper = ('import base64,hashlib,json\n'
               'source=base64.b64decode(' + repr(b64(source)) + ')\n'
               'assert hashlib.sha256(source).hexdigest()==' + repr(sha(source)) + '\n'
               'exec(compile(source,"<ops24-read-only>","exec"))\n'
               'raise SystemExit(main(json.loads(base64.b64decode(' + repr(b64(policy)) + ')),' + repr(deadline) + '))\n')
    remote = 'sudo -n /usr/bin/python3 -I -B -c ' + shlex.quote(wrapper)
    require(len(remote.encode()) < 120000, 'remote_command_size')
    return ['ssh', '-F', '/dev/null', '-i', '/home/chenkuichen/.ssh/google_compute_engine',
            '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'HostKeyAlias=compute.6713727124463636319',
            '-o', 'UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts',
            '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=15',
            '-o', 'ClearAllForwardings=yes', 'chenkuichen@34.80.207.76', remote]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-reader-sha', required=True)
    parser.add_argument('--expected-policy-sha', required=True)
    parser.add_argument('--expected-client-sha', required=True)
    parser.add_argument('--ops23-idle-until', required=True,
                        help='Assistant confirms OPS-23 idle until this ISO timestamp, 100–300 seconds ahead')
    args = parser.parse_args()
    directory = HERE.parent / '.tmp/ops24-native' / (
        datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(mode=0o700, parents=True)
    receipt = {'schema': 'imap.ops24-transport/v1', 'sshDispatched': False, 'productionChanged': False,
               'directory': str(directory), 'ops23IdleUntil': args.ops23_idle_until}
    code = 2
    try:
        require(os.uname().nodename.split('.')[0] == 'jcv-code-dev', 'development_host_required')
        source = (HERE / 'probe-adoption-retry.py').read_bytes()
        policy = (HERE / 'ops24-references.json.in').read_bytes()
        require(sha(source) == args.expected_reader_sha and sha(policy) == args.expected_policy_sha
                and sha(Path(__file__).read_bytes()) == args.expected_client_sha, 'reviewed_source_drift')
        receipt.update(readerSha256=sha(source), policySha256=sha(policy), clientSha256=args.expected_client_sha)
        # Compile in memory only; main() has no implicit entrypoint and is never run here.
        module = {}
        exec(compile(source, '<ops24-local-window>', 'exec'), module)
        module['window'](args.ops23_idle_until)
        receipt['sharedContext'] = shared_check(directory)
        module['window'](args.ops23_idle_until)
        argv = ssh_command(source, policy, args.ops23_idle_until)
        receipt['sshDispatched'] = True
        try:
            result = subprocess.run(argv, input=b'', capture_output=True, timeout=115)
            out, err, exit_code = result.stdout, result.stderr, result.returncode
        except subprocess.TimeoutExpired as error:
            out, err, exit_code = error.stdout or b'', error.stderr or b'', 124
        write(directory / 'stdout.txt', out)
        write(directory / 'stderr.txt', err)
        receipt.update(sshExitCode=exit_code, stdoutSha256=sha(out), stderrSha256=sha(err))
        native = json.loads(out)
        require(native.get('schema') == 'imap.ops24-adoption-probe/v1'
                and native.get('productionChanged') is False, 'remote_readback_invalid')
        require(native.get('identity') == module['IDENTITY'], 'remote_identity_not_proven')
        receipt['status'] = native.get('status')
        receipt['reasonCode'] = native.get('reasonCode')
        if exit_code == 0:
            require(native.get('status') == 'READ_ONLY', 'remote_status_invalid')
            receipt['terminalExists'] = native['terminal']['exists']
            receipt['terminalHashMatch'] = native['terminal']['hashMatch']
        code = exit_code if exit_code in {0, 2, 75} else 2
    except Exception as error:
        reason = str(error) if type(error) is RuntimeError else type(error).__name__
        receipt.update(status='STOP_READ_ONLY', reasonCode=reason if re.fullmatch('[a-z_]{1,80}', reason) else type(error).__name__)
    record(directory / 'transport.json', receipt)
    # Full pending SHA is only in private stdout.txt; no pending/research bytes are transported.
    print(json.dumps(receipt, ensure_ascii=False))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
