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
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--control-manifest', type=Path, required=True)
    parser.add_argument('--expected-control-sha', required=True)
    args = parser.parse_args()
    task = Path(__file__).resolve().parent.parent
    if os.uname().nodename.split('.')[0] != 'jcv-code-dev':
        raise RuntimeError('development_host_required')
    directory = task / '.tmp/ops11-ledger-final-check-receipts' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True, mode=0o700)
    temporary = directory / 'tmp'; temporary.mkdir(mode=0o700)
    spec = importlib.util.spec_from_file_location('ledger_checked_transport', task / 'imap-ledger/outer-operate.py')
    client = importlib.util.module_from_spec(spec); spec.loader.exec_module(client)
    checked_sources = client.sources(args.control_manifest, args.expected_control_sha)
    control = json.loads(args.control_manifest.read_bytes())
    checks_script = task / 'scripts/check.py'
    if hashlib.sha256(checks_script.read_bytes()).hexdigest() != control['projectChecksSha256']:
        raise RuntimeError('project_checks_drift')
    work = task / '.tmp/ops11-ledger-final-3b0a86d'
    qa = work / 'qa'
    archive = Path('/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/final-3b0a86d/mainline-ledger/code.tar')
    sha = lambda raw: hashlib.sha256(raw).hexdigest()
    if sha(archive.read_bytes()) != client.CANDIDATE:
        raise RuntimeError('final_archive_drift')
    manifest_raw = (qa / 'bundle-manifest.json').read_bytes()
    if sha(manifest_raw) != 'd95c8432cb0380ad955f0ae3b3753a7d94099db25cb9dda4adb1ee05821f0917':
        raise RuntimeError('final_manifest_drift')
    manifest = json.loads(manifest_raw)
    source = '3b0a86db66401162299c3823e4683941f4f2048e'
    if manifest['sourceCommit'] != source or len(manifest['files']) != 1394:
        raise RuntimeError('final_source_or_file_count')
    audit_raw = (work / 'archive-audit.json').read_bytes()
    if sha(audit_raw) != control['qaAuditSha256']:
        raise RuntimeError('qa_audit_drift')
    audit = json.loads(audit_raw)
    def verify_qa():
        wanted = {'bundle-manifest.json'} | {row['path'] for row in manifest['files']} | {row['path'] for row in audit['qaAdditionalFiles']}
        files = {str(path.relative_to(qa)) for path in qa.rglob('*') if path.is_file() and not path.is_symlink()}
        if files != wanted:
            raise RuntimeError('qa_file_closure_drift')
        links = {str(path.relative_to(qa)): os.readlink(path) for path in qa.rglob('*') if path.is_symlink()}
        if links != {'node_modules/.bin/playwright':'../playwright/cli.js', 'node_modules/.bin/playwright-core':'../playwright-core/cli.js'}:
            raise RuntimeError('qa_link_closure_drift')
        for row in manifest['files'] + audit['qaAdditionalFiles']:
            path = qa / row['path']
            raw = path.read_bytes()
            if path.is_symlink() or not path.resolve().is_relative_to(qa) or sha(raw) != row['sha256']:
                raise RuntimeError('qa_runtime_or_fixture_drift')
        if (qa / 'bundle-manifest.json').read_bytes() != manifest_raw:
            raise RuntimeError('qa_manifest_changed')
    verify_qa()
    environment = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'TMPDIR': str(temporary),
                   'IMAP_FINMIND_ENV_FILE': str(temporary / 'no-credential.env'),
                   'OPS11_QA_ROOT': str(qa), 'OPS11_SOURCE_COMMIT': source}
    unit_directory = directory / 'units'; unit_directory.mkdir(mode=0o700)
    unit_paths = []
    for original, name in [('ledger.service','jcv-imap-ledger.service'), ('ledger.timer','jcv-imap-ledger.timer'),
                           ('export.service','jcv-imap-ledger-export.service'), ('export.timer','jcv-imap-ledger-export.timer')]:
        path = unit_directory / name; path.write_bytes(checked_sources['assets/' + original]); unit_paths.append(str(path))
    dropin = unit_directory / 'jcv-imap-ledger.service.d/20-ops11.conf'
    dropin.parent.mkdir(); dropin.write_bytes(checked_sources['assets/ledger-hardening.conf'])
    area = qa / 'lecture/新手投資講座/industry-map'
    commands = [('node-version',['node','--version']),
                ('unit-files',['systemd-analyze','verify',*unit_paths]),
                ('ledger-calendar',['systemd-analyze','calendar','*-*-* 00:05:00 Asia/Taipei']),
                ('export-calendar',['systemd-analyze','calendar','*-*-* 00:15:00 Asia/Taipei']),
                ('secret-policy',['node',str(prepare_policy_check(task,directory))]),
                ('actual-unit-and-absolute-cli',[sys.executable,'-B','imap-ledger/test_cli.py','UnitCliBoundary']),
                ('actual-stage-resume',[sys.executable,'-B','imap-ledger/test_stage.py','ActualStageBoundary']),
                ('is-main-module',['node','--test',str(area/'lib/is-main-module.test.mjs')]),
                ('c09-original-fixtures',['node','--test','--test-isolation=none',str(area/'pipeline/gdata03-prod.test.mjs')])]
    commands += [(name[:-9],['node','--test','--test-isolation=none',str(area/'ledger'/name)]) for name in
                 ['ledger.test.mjs','activation.test.mjs','projection.test.mjs','intake.test.mjs']]
    commands += [('ops-project',[sys.executable,'-B','scripts/check.py'])]
    rows = []; status = 'CHECK_COMMANDS_EXIT_ZERO_NEEDS_REPORT_READBACK'
    for name, argv in commands:
        started = datetime.now(timezone.utc).isoformat(); tick = time.monotonic()
        try:
            result = subprocess.run(argv,cwd=task,env=environment,capture_output=True,timeout=240)
            code, stdout, stderr = result.returncode,result.stdout,result.stderr
        except subprocess.TimeoutExpired as error:
            code,stdout,stderr = 124,error.stdout or b'',error.stderr or b''
        except OSError:
            code,stdout,stderr = 127,b'',b'command_unavailable'
        if name == 'node-version' and code == 0:
            try:
                if int(stdout.decode().strip().lstrip('v').split('.')[0]) < 22: code = 2
            except ValueError: code = 2
        for suffix, raw in [('stdout.txt',stdout),('stderr.txt',stderr)]: write_new(directory/(name+'-'+suffix),raw)
        row = {'name':name,'argv':argv,'cwd':str(task),'startedAt':started,'elapsedSeconds':round(time.monotonic()-tick,3),
               'exitCode':code,'stdoutSha256':sha(stdout),'stderrSha256':sha(stderr)}
        rows.append(row); write_new(directory/(name+'-receipt.json'),(json.dumps(row,indent=2)+'\n').encode())
        if code:
            status = 'STOP_CHECK_FAILED'; break
    verify_qa()
    if sha(checks_script.read_bytes()) != control['projectChecksSha256']:
        raise RuntimeError('project_checks_changed_during_tests')
    if checked_sources != client.sources(args.control_manifest,args.expected_control_sha):
        raise RuntimeError('control_sources_changed_during_checks')
    result = {'status':status,'directory':str(directory),'candidateSha256':client.CANDIDATE,
              'manifestSha256':sha(manifest_raw),'sourceCommit':source,'controlManifestSha256':args.expected_control_sha,
              'qaAuditSha256':sha(audit_raw),'qaRuntimeFiles':1394,'qaAdditionalFiles':len(audit['qaAdditionalFiles']),
              'commands':rows,'productionChanged':False,'nativeAcceptance':False}
    write_new(directory/'summary.json',(json.dumps(result,ensure_ascii=False,indent=2)+'\n').encode())
    print(json.dumps(result,ensure_ascii=False)); return 0 if status == 'CHECK_COMMANDS_EXIT_ZERO_NEEDS_REPORT_READBACK' else 2


if __name__ == '__main__':
    raise SystemExit(main())
