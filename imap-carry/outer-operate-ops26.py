"""Fixed Assistant transport for OPS-26. Other sealed actions keep their original entry point."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import uuid

REPO = Path(__file__).resolve().parent.parent
LEGACY = 'imap-carry/outer-operate.py'
SSH = 'imap-ledger/outer-probe-adoption-retry.py'
NATIVE = ['imap-carry/common.py', 'imap-carry/universe_removal.py']
SOURCES = {*NATIVE, LEGACY, SSH, 'imap-carry/outer-operate-ops26.py'}
PROBE_ACTION = 'probe-universe-removal'
BASELINE_READBACK_ROOT = Path.home() / '.local/share/jcv-imap-candidates-20261116/ops26-baseline-readbacks'
OPS25_CONTROL_SHA = 'ed84ed52f5b70ef9c62d96f5f899a909d0dceb6f515f22fb2e6fdfd81b21002a'
OPS25_PROOF_SHA = 'b57594b5cc387329e171966ade9bd395ea11ecf32dc8026fd0942ad1e3c3770b'
# Outer receipt directory 20261119T104421Z-dbc22c0a records when the SSH readback began.
OPS25_CAPTURE_STARTED_AT = '2026-11-19T10:44:21+00:00'
PRODUCTION_IDENTITY = {'instance/name': 'jcv-dev', 'project/project-id': 'jcv-dev-joyce-20260605',
                       'instance/id': '6713727124463636319'}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)


def verified_sources(path, expected):
    raw = path.read_bytes()
    if sha(raw) != expected:
        raise RuntimeError('control_manifest_sha')
    manifest = json.loads(raw)
    rows = manifest['files']
    if (manifest['schema'] != 'imap.ops26-control/v1' or len(rows) != len(SOURCES)
            or {row['path'] for row in rows} != SOURCES):
        raise RuntimeError('control_manifest_paths')
    verified = {}
    for row in rows:
        path = REPO / row['path']
        if path.resolve(strict=True) != path:
            raise RuntimeError('control_source_path')
        raw = path.read_bytes()
        if sha(raw) != row['sha256']:
            raise RuntimeError('control_source_drift')
        verified[row['path']] = raw
    return verified


def load_verified(source, path):
    namespace = {'__name__': 'ops26_verified', '__file__': str(REPO / path)}
    exec(compile(source, namespace['__file__'], 'exec'), namespace)
    return namespace


def read_baseline_proof(path, data_root):
    if path.is_symlink() or not path.is_file():
        raise RuntimeError('probe_baseline_receipt_files')
    raw = path.read_bytes()
    if sha(raw) != OPS25_PROOF_SHA:
        raise RuntimeError('probe_baseline_proof_sha')
    proof = json.loads(raw)
    attempt = proof['attemptId']
    return {'attemptId': attempt, 'finishPath': str(data_root / 'runs/attempts' / (attempt + '-finish.json')),
            'finishSha256': proof['finishSha256'], 'siteCurrent': proof['siteCurrent'],
            'captureStartedAt': OPS25_CAPTURE_STARTED_AT,
            'readbackEvidence': {'source': 'OPS-25 proof v3 excerpt', 'sha256': OPS25_PROOF_SHA}}


def read_baseline_receipt(directory, data_root):
    if directory.resolve(strict=True) != directory:
        raise RuntimeError('probe_baseline_receipt_path')
    files = [directory / name for name in ['transport.json', 'stdout.txt']]
    if not any(path.exists() or path.is_symlink() for path in files):
        return read_baseline_proof(directory / 'ops25-proof-excerpt.json', data_root)
    if any(path.is_symlink() or not path.is_file() for path in files):
        raise RuntimeError('probe_baseline_receipt_files')
    transport_raw, native_raw = (path.read_bytes() for path in files)
    transport, native = json.loads(transport_raw), json.loads(native_raw)
    digest = sha(native_raw)
    status = 'NATURAL_ATTEMPT_STOP_RECORDED'
    if (transport.get('action') != 'readback' or transport.get('readbackPhase') != 'full'
            or transport.get('status') != 'REMOTE_RESULT_RECORDED' or transport.get('nativeStatus') != status
            or transport.get('controlManifestSha256') != OPS25_CONTROL_SHA or transport.get('stdoutSha256') != digest
            or transport.get('sshDispatched') is not True or transport.get('sshExitCode') != 0
            or transport.get('mutationStarted') is not False or native.get('mutationStarted') is not False
            or native.get('runtimeChanged') is not False or native.get('status') != status
            or native.get('readbackPhase') != 'full' or native.get('identity') != PRODUCTION_IDENTITY
            or native.get('scheduled') is not True or native['attempt']['scope'] != 'full'
            or native['attempt']['status'] != 'STOP' or len(native['journalInvocation']) != 1):
        raise RuntimeError('probe_baseline_receipt_provenance')
    return {'attemptId': native['attempt']['attemptId'], 'finishPath': native['finishPath'],
            'finishSha256': native['finishSha256'], 'siteCurrent': native['siteCurrent'],
            'readbackAt': native['at'], 'readbackEvidence': {'source': 'OPS-25 native readback stdout', 'sha256': digest}}


def select_baseline_readback(args, day, data_root):
    if args.baseline_release_id is not None:
        return None
    if args.baseline_readback is not None:
        return read_baseline_receipt(args.baseline_readback.absolute(), data_root)
    directory = BASELINE_READBACK_ROOT / day
    candidates = [directory / name for name in ('transport.json', 'stdout.txt', 'ops25-proof-excerpt.json')]
    if directory.is_symlink() or any(path.exists() or path.is_symlink() for path in candidates):
        return read_baseline_receipt(directory, data_root)
    return None


def record_probe(directory, probe, value):
    if value['archiveSha256'] != probe['PROBE_ARCHIVE_SHA'] or value['archiveCommit'] != probe['PROBE_COMMIT']:
        raise RuntimeError('probe_native_archive_binding')
    raw = base64.b64decode(value['probeStdoutBase64'], validate=True)
    summary = probe['probe_summary'](json.loads(raw))
    write(directory / 'probe.json', raw)
    print(json.dumps(summary, ensure_ascii=False))
    return {'probeSha256': sha(raw), 'finishPath': value['finishPath'], 'finishSha256': value['finishSha256'],
            'baselineBinding': value['baselineBinding']}


def perform(args, directory, receipt):
    if os.uname().nodename.split('.')[0] != 'jcv-code-dev':
        raise RuntimeError('development_host_required')
    source = verified_sources(args.control_manifest, args.expected_control_sha)
    native = b'\n'.join(source[name] for name in NATIVE)
    probe = load_verified(native, NATIVE[-1])
    day = probe['PROBE_DAY'] if args.date is None else args.date
    code = probe['PROBE_CODE'] if args.stock_code is None else args.stock_code
    probe['probe_args'](day, code, args.baseline_release_id)
    receipt.update(date=day, stockCode=code, scope='full', controlManifestSha256=args.expected_control_sha,
                   sourceSha256=sha(native), sourceCommit=probe['PROBE_COMMIT'],
                   requestedBaselineReleaseId=args.baseline_release_id)
    if not args.dry_run:
        reason = probe['wait_reason'](probe['taipei_now']())
        if reason:
            receipt.update(status='WAIT_WINDOW', reasonCode=reason)
            return 75
    payload = probe['build_probe_archive']()
    receipt.update(payloadBytes=len(payload), payloadSha256=sha(payload))
    baseline = select_baseline_readback(args, day, probe['DATA'])
    receipt['baselineReadbackEvidence'] = baseline['readbackEvidence'] if baseline else None
    if args.dry_run:
        receipt['status'] = 'PREPARED_NOT_DISPATCHED'
        return 0
    receipt['sharedContext'] = load_verified(source[LEGACY], LEGACY)['shared_check'](directory)
    policy = json.dumps({'date': day, 'stockCode': code, 'baselineReadback': baseline,
                         'baselineReleaseId': args.baseline_release_id}).encode()
    argv = load_verified(source[SSH], SSH)['ssh_command'](native, policy, None)
    dispatched_at = probe['taipei_now']()
    reason = probe['wait_reason'](dispatched_at)
    if reason:
        receipt.update(status='WAIT_WINDOW', reasonCode=reason)
        return 75
    window_end = probe['probe_window_end'](dispatched_at)
    receipt.update(sshDispatched=True, dispatchedAt=dispatched_at.isoformat(), windowEnd=window_end.isoformat())
    try:
        result = subprocess.run(argv, input=payload, capture_output=True, timeout=150)
        out, err, exit_code = result.stdout, result.stderr, result.returncode
    except subprocess.TimeoutExpired as error:
        out, err, exit_code = error.stdout or b'', error.stderr or b'', 124
    received_at = probe['taipei_now']()
    write(directory / 'stdout.txt', out)
    write(directory / 'stderr.txt', err)
    receipt.update(sshExitCode=exit_code, stdoutSha256=sha(out), stderrSha256=sha(err),
                   responseReceivedAt=received_at.isoformat())
    value = json.loads(out)
    expected_status = {0: probe['PROBE_RECORDED'], 2: 'STOP_NO_CHANGE', 75: 'WAIT_WINDOW'}.get(exit_code)
    if (expected_status is None or value['status'] != expected_status
            or value.get('mutationStarted') is not False or value.get('runtimeChanged') is not False):
        raise RuntimeError('probe_native_status')
    if exit_code == 0:
        receipt.update(record_probe(directory, probe, value))
        if not dispatched_at <= received_at < window_end:
            receipt.update(status='WAIT_WINDOW', nativeStatus=expected_status, reasonCode='remote_response_outside_window')
            return 75
        if not received_at <= probe['taipei_now']() < window_end:
            receipt.update(status='WAIT_WINDOW', nativeStatus=expected_status, reasonCode='local_recording_outside_window')
            return 75
    receipt.update(status='REMOTE_RESULT_RECORDED', nativeStatus=expected_status, reasonCode=value.get('reasonCode'))
    return exit_code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=[PROBE_ACTION])
    parser.add_argument('--control-manifest', type=Path, required=True)
    parser.add_argument('--expected-control-sha', required=True)
    parser.add_argument('--date')
    parser.add_argument('--stock-code')
    baseline = parser.add_mutually_exclusive_group()
    baseline.add_argument('--baseline-readback', type=Path)
    baseline.add_argument('--baseline-release-id')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    directory = REPO / '.tmp/ops26-operation-receipts' / (
        datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(mode=0o700, parents=True)
    receipt = {'action': args.action, 'directory': str(directory), 'sshDispatched': False, 'mutationStarted': False}
    try:
        code = perform(args, directory, receipt)
    except Exception as error:
        receipt.update(status='REMOTE_RESULT_UNCERTAIN' if receipt['sshDispatched'] else 'STOP_NO_CHANGE',
                       reasonCode=str(error) if type(error) is RuntimeError else type(error).__name__)
        code = 2
    transport = directory / 'transport.json'
    write(transport, (json.dumps(receipt, indent=2) + '\n').encode())
    if code == 0 and receipt['sshDispatched']:
        completed_at = datetime.now(timezone.utc)
        received_at = datetime.fromisoformat(receipt['responseReceivedAt'])
        window_end = datetime.fromisoformat(receipt['windowEnd'])
        if not received_at <= completed_at < window_end:
            receipt.update(status='WAIT_WINDOW', reasonCode='transport_recording_outside_window')
            correction = directory / 'transport-wait.json'
            write(correction, (json.dumps(receipt, indent=2) + '\n').encode())
            os.replace(correction, transport)
            code = 75
    print(json.dumps(receipt, ensure_ascii=False))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
