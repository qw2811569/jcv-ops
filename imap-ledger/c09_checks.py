"""Development-only frozen C09 controller, archive, QA and project checks."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid
from c09_package import CANDIDATE, MANIFEST, verify_pair, require, sha
from c09_control import verify_native, HELPER_SHA

HERE = Path(__file__).resolve().parent
TASK = HERE.parent
CANDIDATE_ROOT = Path('/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/c09')
CONTROL_NAMES = ['c09_package.py', 'c09_control.py', 'outer-c09.py', 'test_c09.py', 'c09_checks.py']


def main():
    require(os.uname().nodename.split('.')[0] == 'jcv-code-dev', 'development_host_required')
    directory = TASK / '.tmp/ops11-c09-check-receipts' / (
        datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True, mode=0o700)
    snapshot = lambda: [{'path': name, 'sha256': sha((HERE / name).read_bytes())} for name in CONTROL_NAMES]
    rows = snapshot()
    raw = (json.dumps({'schema': 'imap.ops11-c09-control/v1', 'candidateSha256': CANDIDATE,
                       'files': rows}, indent=2) + '\n').encode()
    control_sha = sha(raw)
    manifest_path = directory / ('control-' + control_sha + '.json')
    manifest_path.write_bytes(raw)
    candidate = (CANDIDATE_ROOT / 'code.tar').read_bytes()
    baseline = Path('/home/chenkuichen/.local/share/jcv-imap-v351-20261029/pipeline-code-r2.tar').read_bytes()
    files, links, audit = verify_pair(candidate, baseline)
    (directory / 'archive-audit.json').write_text(json.dumps(audit, ensure_ascii=False, indent=2) + '\n')
    payload = directory / 'native-gate-payload'
    payload.mkdir()
    for name, contents in files.items():
        path = payload / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
    for name, target in links.items():
        path = payload / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
    native_helper = Path('/home/chenkuichen/.local/share/jcv-imap-r031-20261029/continue1/imap-admin-before.py')
    native_manifest = verify_native(payload, native_helper)
    require(len(native_manifest['files']) == 1368, 'native_gate_manifest_count')
    gate_receipt = {'status': 'PINNED_NATIVE_VERIFY_MANIFEST_PASS', 'helperSha256': HELPER_SHA,
                    'manifestFiles': 1368, 'businessCliExecuted': False,
                    'notRun': ['native deploy supports_selector and runtime-user Node approval',
                               'native deploy normalization and accepted/receipt.json', 'native deploy-audit.jsonl', 'rebuild']}
    (directory / 'native-gate-verification.json').write_text(json.dumps(gate_receipt, indent=2) + '\n')
    qa = CANDIDATE_ROOT / 'qa'
    for name, contents in files.items():
        path = qa / name
        require(not path.is_symlink() and path.resolve().is_relative_to(qa)
                and path.read_bytes() == contents, 'qa_runtime_bytes_differ')
    for name, destination in links.items():
        require((qa / name).is_symlink() and os.readlink(qa / name) == destination, 'qa_links_differ')
    # Runtime bytes are all pinned; these additional fixture/test bytes are retained by hash as well.
    overlays = {str(path.relative_to(qa)): sha(path.read_bytes()) for path in qa.rglob('*')
                if path.is_file() and not path.is_symlink() and str(path.relative_to(qa)) not in files}
    (directory / 'qa-additional-files.json').write_text(json.dumps(overlays, ensure_ascii=False, indent=2) + '\n')
    temporary = directory / 'tmp'
    temporary.mkdir(mode=0o700)
    environment = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'TMPDIR': str(temporary),
                   'IMAP_FINMIND_ENV_FILE': str(temporary / 'no-credential.env')}
    commands = [
        ('candidate-archive', [sys.executable, '-B', 'imap-ledger/test_c09.py', 'CandidateArchiveBoundary']),
        ('c09-original-fixtures', ['node', '--test', '--test-isolation=none',
           str(qa / 'lecture/新手投資講座/industry-map/pipeline/gdata03-prod.test.mjs')]),
        ('ops-project', [sys.executable, '-B', 'scripts/check.py']),
    ]
    receipts = []
    status = 'C09_DEVELOPMENT_CHECKS_EXIT_ZERO_NEEDS_READBACK'
    for name, argv in commands:
        tick = time.monotonic()
        started = datetime.now(timezone.utc).isoformat()
        try:
            result = subprocess.run(argv, cwd=TASK, env=environment, capture_output=True, timeout=240)
            code, stdout, stderr = result.returncode, result.stdout, result.stderr
        except subprocess.TimeoutExpired as error:
            code, stdout, stderr = 124, error.stdout or b'', error.stderr or b''
        except OSError:
            code, stdout, stderr = 127, b'', b'command_unavailable'
        for stream, content in [('stdout', stdout), ('stderr', stderr)]:
            (directory / (name + '-' + stream + '.txt')).write_bytes(content)
        receipts.append({'name': name, 'argv': argv, 'startedAt': started, 'exitCode': code,
                         'elapsedSeconds': round(time.monotonic() - tick, 3),
                         'stdoutSha256': sha(stdout), 'stderrSha256': sha(stderr)})
        if code:
            status = 'STOP_C09_DEVELOPMENT_CHECK_FAILED'
            break
    require(snapshot() == rows, 'control_sources_changed_during_checks')
    for name, contents in files.items():
        require((qa / name).read_bytes() == contents, 'qa_runtime_changed_during_checks')
    require({str(path.relative_to(qa)): sha(path.read_bytes()) for path in qa.rglob('*')
             if path.is_file() and not path.is_symlink() and str(path.relative_to(qa)) not in files} == overlays,
            'qa_fixtures_changed_during_checks')
    result = {'status': status, 'directory': str(directory), 'controlManifest': str(manifest_path),
              'controlManifestSha256': control_sha, 'candidateSha256': CANDIDATE, 'manifestSha256': MANIFEST,
              'qaRuntimeFiles': len(files), 'qaAdditionalFiles': len(overlays), 'commands': receipts,
              'nativeGate': gate_receipt,
              'productionChanged': False, 'nativeAcceptance': False}
    raw = (json.dumps(result, ensure_ascii=False, indent=2) + '\n').encode()
    (directory / 'summary.json').write_bytes(raw)
    for path in directory.iterdir():
        if path.is_file():
            path.chmod(0o600)
    print(json.dumps({**result, 'summarySha256': sha(raw)}, ensure_ascii=False))
    return 0 if status == 'C09_DEVELOPMENT_CHECKS_EXIT_ZERO_NEEDS_READBACK' else 2


if __name__ == '__main__':
    raise SystemExit(main())
