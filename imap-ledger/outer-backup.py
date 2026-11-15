#!/usr/bin/env python3
"""Owner-executed client; writes a new task-local receipt and remote private backup."""
import datetime
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import uuid
from types import SimpleNamespace


def main():
    task = Path(__file__).resolve().parent.parent
    source = (task / 'imap-ledger/save-restore-point.py').read_bytes()
    directory = task / '.tmp' / 'ops11-backup-receipts' / (datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True, mode=0o700)
    # The shared page advanced from the earlier delegated revision 135 to 136.
    # Refresh the check outside the worker sandbox before any production connection.
    profile = Path('/home/chenkuichen/.config/jcv-development/AI_CONTEXT.md')
    pattern = r'revision (\d+)；state SHA256：([a-f0-9]{64})'
    before = re.search(pattern, profile.read_text()).groups()
    check = subprocess.run(['python3', '/home/chenkuichen/.config/jcv-development/shared-context.py', 'check'],
                           capture_output=True, timeout=60)
    for name, data in [('shared-check-stdout.txt', check.stdout), ('shared-check-stderr.txt', check.stderr)]:
        fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
    result_check = json.loads(check.stdout) if check.returncode == 0 else {}
    after = re.search(pattern, profile.read_text()).groups()
    if (check.returncode != 0 or result_check.get('status') != 'PASS' or before != after
            or (str(result_check.get('revision')), result_check.get('stateSha256')) != after):
        print(json.dumps({'status': 'STOP_SHARED_CONTEXT_CHECK', 'directory': str(directory)}))
        raise SystemExit(2)
    print(json.dumps({'sharedContextCheck': result_check, 'receiptDirectory': str(directory)}), flush=True)
    # This client is run by the owner outside the sandbox; the worker never calls it.
    try:
        subprocess.run(['/home/chenkuichen/.local/bin/herdr-task', 'status', 'OPS-11', '--folder',
                        '/home/chenkuichen/app/jcv-ops', '候選封包已備妥，保存正式回復點',
                        '--done', '30', '--left', '24h'], timeout=10, check=True, capture_output=True)
    except (subprocess.SubprocessError, OSError):
        print('Herdr status update unavailable; restore-point operation still has its own receipt', flush=True)
    argv = ['ssh', '-F', '/dev/null', '-i', '/home/chenkuichen/.ssh/google_compute_engine',
            '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'HostKeyAlias=compute.6713727124463636319',
            '-o', 'UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts',
            '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=15',
            '-o', 'ClearAllForwardings=yes', 'chenkuichen@34.80.207.76',
            'sudo -n /usr/bin/python3 -I -B -']
    try:
        result = subprocess.run(argv, input=source, capture_output=True, timeout=180)
    except subprocess.TimeoutExpired as error:
        result = SimpleNamespace(returncode=124, stdout=error.stdout or b'', stderr=error.stderr or b'')
    receipt = {'argv': argv, 'sourceSha256': hashlib.sha256(source).hexdigest(), 'sshExitCode': result.returncode,
               'stdoutSha256': hashlib.sha256(result.stdout).hexdigest(),
               'stderrSha256': hashlib.sha256(result.stderr).hexdigest(), 'directory': str(directory)}
    for name, data in [('stdout.txt', result.stdout), ('stderr.txt', result.stderr),
                       ('source.py', source), ('transport.json', (json.dumps(receipt, indent=2) + '\n').encode())]:
        fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    if result.stdout:
        print(result.stdout.decode())
    raise SystemExit(result.returncode)


if __name__ == '__main__':
    main()
