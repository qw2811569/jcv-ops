#!/usr/bin/env python3
"""Owner-executed offline checks on the development VM; never connects to production."""
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid
from urllib.parse import quote


def write_new(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)


def prepare_policy_check(task, directory):
    # Only the development VM reads this pinned, nonsecret P4 source.
    source = subprocess.check_output(['git', '-C', '/home/chenkuichen/app/jcv-courses', 'show',
        'e1f016b2eb1a3e830e5443cdd2edcf2604825849:lecture/新手投資講座/industry-map/ledger/intake-contracts.mjs'],
        timeout=15)
    if hashlib.sha256(source).hexdigest() != 'ced6e991d9d19880717db296b0ebf1ef310ddcd28b5458c9af7401ad520de276':
        raise RuntimeError('P4 policy source drift')
    marker = 'export function assertNonSecret(value) {'
    text = source.decode()
    if text.count(marker) != 1:
        raise RuntimeError('P4 policy function shape')
    spec = importlib.util.spec_from_file_location('ops11_policy_check', task / 'imap-ledger/export-events.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    broken_line = '"a' + '\\' + '\n' + 'b" "'
    references = [(False, '說明sk-' + 'x' * 16), (False, '中文.env中文'),
                  (False, '授權Bearer synthetic'), (False, '備註ghp_' + 'x' * 16),
                  (False, '代碼AKIA' + 'A' * 16), (False, 'Bearer\u00a0synthetic'),
                  (False, 'Bearer\u202fsynthetic'), (False, '授權Bearer\u00a0synthetic'),
                  (False, '授權Bearer\ufeffsynthetic'),
                  (False, broken_line + r'\u0074oken' + '"'),
                  (False, broken_line + r'\u0073k-' + 'x' * 16 + '"'),
                  (True, '備註每日事件完成'), (True, 'ledger_failed')]
    cases = []
    for index, (allowed, value) in enumerate(references):
        for form, raw in [('plain', json.dumps(value, ensure_ascii=False)),
                          ('escaped', json.dumps(value)), ('percent', json.dumps(quote(value, safe='')))]:
            code = None
            try:
                module.assert_nonsecret(raw.encode())
            except RuntimeError as error:
                code = str(error)
            expected = None if allowed else 'secret_pattern'
            if code != expected:
                raise RuntimeError('Python policy fixture mismatch:' + str(index) + ':' + form)
            cases.append({'id': str(index) + ':' + form, 'raw': raw, 'expected': expected})
    # Preserve the actual pinned function, without importing its schema dependencies.
    script = 'function assertNonSecret(value) {' + text.split(marker, 1)[1]
    script += '\nconst cases = ' + json.dumps(cases, ensure_ascii=False) + ';\n'
    script += """for (const item of cases) {
  let code = null;
  try { assertNonSecret(item.raw); } catch (error) { code = error.message; }
  if (code !== item.expected) throw new Error('P4 policy fixture mismatch:' + item.id);
}
console.log(JSON.stringify({status: 'SECRET_POLICY_PARITY_PASS', cases: cases.length,
  uniqueInputs: new Set(cases.map(item => item.raw)).size,
  sourceSha256: 'ced6e991d9d19880717db296b0ebf1ef310ddcd28b5458c9af7401ad520de276'}));
"""
    path = directory / 'p4-secret-policy.mjs'
    write_new(path, script.encode())
    return path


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
    control_raw = (task / '.tmp/ops11-control-manifest.json').read_bytes()
    for row in json.loads(control_raw)['files']:
        path = task / row['path']
        if path.is_symlink() or not path.resolve().is_relative_to(task / 'imap-ledger') or hashlib.sha256(path.read_bytes()).hexdigest() != row['sha256']:
            raise RuntimeError('control source/manifest drift')
    unit_directory = directory / 'units'
    unit_directory.mkdir(mode=0o700)
    unit_paths = []
    for source, name in [('ledger.service', 'jcv-imap-ledger.service'), ('ledger.timer', 'jcv-imap-ledger.timer'),
                         ('export.service', 'jcv-imap-ledger-export.service'), ('export.timer', 'jcv-imap-ledger-export.timer')]:
        target = unit_directory / name
        target.write_bytes((task / 'imap-ledger/assets' / source).read_bytes())
        unit_paths.append(str(target))
    dropin = unit_directory / 'jcv-imap-ledger.service.d/20-ops11.conf'
    dropin.parent.mkdir()
    dropin.write_bytes((task / 'imap-ledger/assets/ledger-hardening.conf').read_bytes())
    try:
        subprocess.run(['/home/chenkuichen/.local/bin/herdr-task', 'status', 'OPS-11', '--folder',
                        '/home/chenkuichen/app/jcv-ops', '審查修正已完成，執行離線驗收',
                        '--done', '55', '--left', '11h'], timeout=10, check=True, capture_output=True)
    except (subprocess.SubprocessError, OSError):
        print('Herdr status update unavailable; check receipts are still retained', flush=True)
    commands = [
        ('node-version', ['node', '--version']),
        ('unit-files', ['systemd-analyze', 'verify', *unit_paths]),
        ('secret-policy', ['node', str(prepare_policy_check(task, directory))]),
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
              'controlManifestSha256': hashlib.sha256(control_raw).hexdigest(),
              'credentialPath': str(temporary / 'no-credential.env')}
    write_new(directory / 'summary.json', (json.dumps(result, ensure_ascii=False, indent=2) + '\n').encode())
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
