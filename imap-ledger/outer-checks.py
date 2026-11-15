#!/usr/bin/env python3
"""Owner-executed offline checks on the development VM; never connects to production."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid


def write_new(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)


def main():
    task = Path(__file__).resolve().parent.parent
    if os.uname().nodename.split('.')[0] != 'jcv-code-dev':
        raise RuntimeError('checks require the development VM')
    directory = task / '.tmp/ops11-check-receipts' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True, mode=0o700)
    temporary = directory / 'tmp'
    temporary.mkdir(mode=0o700)
    environment = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'TMPDIR': str(temporary),
                   'IMAP_FINMIND_ENV_FILE': str(temporary / 'no-credential.env')}
    qa = task / '.tmp/ops11-release-4330349/qa/lecture/新手投資講座/industry-map/ledger'
    archive = task / '.tmp/ops11-release-4330349/program.tar'
    expected = '51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0'
    if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        raise RuntimeError('candidate archive changed')
    # Bind every QA runtime/dependency byte to the candidate manifest. Fixtures are additional.
    payload = task / '.tmp/ops11-release-4330349/payload'
    manifest_raw = (payload / 'bundle-manifest.json').read_bytes()
    if hashlib.sha256(manifest_raw).hexdigest() != 'b3e8838425542c544a6f36751aa37ef8f57d7d5feb295c4c876b28c0f61df677':
        raise RuntimeError('candidate manifest changed')
    manifest = json.loads(manifest_raw)
    for row in manifest['files']:
        source = payload / row['path']
        tested = qa.parents[3] / row['path']
        if hashlib.sha256(source.read_bytes()).hexdigest() != row['sha256'] or hashlib.sha256(tested.read_bytes()).hexdigest() != row['sha256']:
            raise RuntimeError('QA/runtime bytes drift')
    try:
        subprocess.run(['/home/chenkuichen/.local/bin/herdr-task', 'status', 'OPS-11', '--folder',
                        '/home/chenkuichen/app/jcv-ops', '回復點已保存，執行離線驗收',
                        '--done', '38', '--left', '18h'], timeout=10, check=True, capture_output=True)
    except (subprocess.SubprocessError, OSError):
        print('Herdr status update unavailable; check receipts are still retained', flush=True)
    commands = [
        ('node-version', ['node', '--version']),
        ('ledger', ['node', '--test', '--test-isolation=none', *[str(qa / name) for name in
                    ['ledger.test.mjs', 'activation.test.mjs', 'projection.test.mjs']]]),
        ('ops-project', [sys.executable, '-B', 'scripts/check.py']),
    ]
    rows = []
    for name, argv in commands:
        started = datetime.now(timezone.utc).isoformat()
        tick = time.monotonic()
        try:
            result = subprocess.run(argv, cwd=task, env=environment, capture_output=True, timeout=240)
            code, stdout, stderr = result.returncode, result.stdout, result.stderr
        except subprocess.TimeoutExpired as error:
            code, stdout, stderr = 124, error.stdout or b'', error.stderr or b''
        except OSError:
            code, stdout, stderr = 127, b'', b'command_unavailable'
        write_new(directory / (name + '-stdout.txt'), stdout)
        write_new(directory / (name + '-stderr.txt'), stderr)
        row = {'name': name, 'argv': argv, 'cwd': str(task), 'startedAt': started,
               'elapsedSeconds': round(time.monotonic() - tick, 3), 'exitCode': code,
               'stdoutSha256': hashlib.sha256(stdout).hexdigest(), 'stderrSha256': hashlib.sha256(stderr).hexdigest()}
        rows.append(row)
        write_new(directory / (name + '-receipt.json'), (json.dumps(row, indent=2) + '\n').encode())
        if name == 'node-version' and code == 0:
            try:
                if int(stdout.decode().strip().lstrip('v').split('.')[0]) < 22:
                    code = 2
            except ValueError:
                code = 2
        if code != 0:
            print(json.dumps({'status': 'STOP_CHECK_FAILED', 'step': name, 'exitCode': code,
                              'directory': str(directory), 'commands': rows}, ensure_ascii=False, indent=2))
            raise SystemExit(code)
    result = {'status': 'CHECK_COMMANDS_EXIT_ZERO_NEEDS_REPORT_READBACK', 'directory': str(directory),
              'candidateSha256': expected, 'commands': rows, 'productionChanged': False,
              'credentialPath': str(temporary / 'no-credential.env')}
    write_new(directory / 'summary.json', (json.dumps(result, ensure_ascii=False, indent=2) + '\n').encode())
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
