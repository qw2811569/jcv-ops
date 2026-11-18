"""Assistant host-only candidate receipts; all extraction/CLI proof stays in scratch."""
from datetime import datetime, timezone
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ns = {'__name__': 'ops23_offline', '__file__': str(HERE / 'control.py')}
for name in ['common.py', 'baseline.py', 'package.py', 'control.py']:
    exec(compile((HERE / name).read_bytes(), str(HERE / name), 'exec'), ns)


def root_gate_evidence(helper_path, backup_directory, files, links):
    transport = json.loads((backup_directory / 'transport.json').read_bytes())
    for name, key in [('stdout.txt', 'stdoutSha256'), ('stderr.txt', 'stderrSha256')]:
        ns['require'](ns['sha']((backup_directory / name).read_bytes()) == transport[key], 'backup_transport_drift')
    backup = json.loads((backup_directory / 'stdout.txt').read_bytes())
    ns['require'](transport['action'] == 'backup' and transport['sshExitCode'] == 0
                  and transport['nativeStatus'] == 'RESTORE_POINT_SAVED_RUNTIME_UNCHANGED'
                  and backup['baseline'] == ns['OLD'] and backup['candidate'] == ns['NEW']
                  and backup['runtimeChanged'] is False, 'backup_gate_source')
    helper = ns['read'](helper_path.absolute())
    row = backup['saved']['/opt/jcv-imap/bin/imap-admin']
    ns['require'](row['backup'] == 'control-15' and row['bytes'] == len(helper)
                  and row['sha256'] == ns['sha'](helper)
                  == ns['BASELINE_CONTROLS']['/opt/jcv-imap/bin/imap-admin']['sha256'], 'exported_helper_sha')
    names = sorted(set(files) | set(links))
    def rejected(raw):
        gate = ns['gate_namespace'](raw)
        return [name for name in names if not gate['bundle_path'](name)]
    # Preserve the exact same failing input and old three-path patch as the native first failure.
    original_rejected = rejected(helper)
    legacy_rejected = rejected(ns['patch_gate'](helper, ns['EXTRA_PATHS'][:3]))
    patched = ns['patch_gate'](helper)
    evidence = {'backupPoint': backup['point'], 'backupFile': row['backup'],
                'backupTransportSha256': ns['sha']((backup_directory / 'transport.json').read_bytes()),
                'helperSha256': ns['sha'](helper), 'helperBytes': len(helper),
                'patchedHelperSha256': ns['sha'](patched), 'originalRejected': original_rejected,
                'firstStageRejected': legacy_rejected, 'fixedStageRejected': rejected(patched),
                'checkedPaths': len(names), 'extraPathSha256': ns['EXTRA_PATH_SHA']}
    parent = HERE.parent / '.tmp'
    parent.mkdir(exist_ok=True)
    path = parent / ('ops23-root-gate-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.json')
    with path.open('x') as stream:
        json.dump(evidence, stream, ensure_ascii=False, indent=2)
    print(json.dumps({'rootGateReadback': str(path), **evidence}, ensure_ascii=False), flush=True)
    ns['require'](set(original_rejected) == set(ns['EXTRA_PATHS'])
                  and legacy_rejected == [ns['DOMAIN'] + 'ledger/recompute-2027.mjs']
                  and not evidence['fixedStageRejected'], 'root_gate_rejections_need_assistant_review')
    namespace = ns['candidate_gate'](patched, files, links)
    return namespace, evidence


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root-helper', type=Path, required=True)
    parser.add_argument('--backup-receipt-directory', type=Path, required=True)
    args = parser.parse_args()
    candidate = Path('/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/final-22c2821/mainline-ledger/code.tar')
    raw = candidate.read_bytes()
    files, links, _ = ns['archive'](raw)
    gate, gate_evidence = root_gate_evidence(args.root_helper, args.backup_receipt_directory, files, links)
    results = []
    node = shutil.which('node')
    with tempfile.TemporaryDirectory(prefix='ops23-offline-') as directory:
        scratch = Path(directory)
        release = scratch / 'release'
        previous_umask = os.umask(0o077)
        try:
            ns['materialize'](raw, release, owner=os.geteuid())
        finally:
            os.umask(previous_umask)
        gate['verify_manifest'](release)
        (scratch / 'current').symlink_to(release)
        outside = scratch / 'unrelated-cwd'
        outside.mkdir()
        cases = [('scripts/imap/filing-carry-policy-assemble.mjs', ['--help']),
                 (ns['DOMAIN'] + 'ledger/daily.mjs', []), (ns['DOMAIN'] + 'pipeline/run-live.mjs', [])]
        for name, args in cases:
            result = subprocess.run([node, str(scratch / 'current' / name), *args], cwd=outside,
                                    capture_output=True, text=True, timeout=30,
                                    env={'PATH': str(Path(node).parent) + ':/usr/bin:/bin', 'LANG': 'C.UTF-8'})
            if args:
                ns['require'](result.returncode == 0 and 'Offline only:' in result.stdout
                              and '--decided-at ISO_TIME' in result.stdout, 'help_entry_noop')
            elif 'daily' in name:
                ns['require'](result.returncode != 0 and '--root required' in result.stderr, 'daily_entry_noop')
            else:
                value = json.loads(result.stdout)
                ns['require'](result.returncode == 2 and value['status'] == 'STOP', 'live_negative_entry_noop')
            results.append({'entry': name, 'args': args, 'exitCode': result.returncode,
                            'stdout': result.stdout, 'stderr': result.stderr})
        code = "import {filingPolicyBindings} from './" + ns['DOMAIN'] + "pipeline/filing-carry-policy.mjs';console.log(JSON.stringify(filingPolicyBindings()));"
        result = subprocess.run([node, '--input-type=module', '-e', code], cwd=release,
                                capture_output=True, text=True, check=True, timeout=20,
                                env={'PATH': '/usr/bin:/bin'})
        bindings = json.loads(result.stdout)
        binding_receipt = {'status': 'MATCH' if bindings == ns['BINDINGS'] else 'MISMATCH',
                           'source': 'actual filingPolicyBindings() from the exact extracted candidate',
                           'sourceCommit': ns['SOURCE_COMMIT'], 'tarSha256': ns['sha'](raw),
                           'manifestSha256': ns['MANIFEST'], 'actual': bindings, 'expected': ns['BINDINGS']}
        receipt_parent = HERE.parent / '.tmp'
        receipt_parent.mkdir(exist_ok=True)
        binding_path = receipt_parent / ('ops23-binding-api-readback-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.json')
        with binding_path.open('x') as stream:
            json.dump(binding_receipt, stream, ensure_ascii=False, indent=2)
        print(json.dumps({'bindingReadback': str(binding_path), 'status': binding_receipt['status'],
                          'actual': bindings, 'expected': ns['BINDINGS']}), flush=True)
        ns['require'](bindings == ns['BINDINGS'], 'offline_binding_sha')
        ns['tree'](release, ns['MANIFEST'], 1406, owner=os.geteuid())
    receipt = {'status': 'OFFLINE_CANDIDATE_PASS_NOT_DEPLOYED',
               'at': datetime.now(timezone.utc).isoformat(), 'tarSha256': ns['sha'](raw),
               'manifestSha256': ns['MANIFEST'], 'files': 1406, 'bindings': bindings,
               'extractionUmask': '0077',
               'rootGate': gate_evidence, 'nativeVerifyManifest': 'PASS',
               'bindingReadbackPath': str(binding_path), 'bindingReadbackSha256': ns['sha'](binding_path.read_bytes()),
               'entrypoints': results, 'publisherExecuted': False, 'credentialsLoaded': False}
    parent = HERE.parent / '.tmp'
    parent.mkdir(exist_ok=True)
    path = parent / ('ops23-offline-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '.json')
    with path.open('x') as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2)
    print(json.dumps({'status': receipt['status'], 'receipt': str(path), 'receiptSha256': ns['sha'](path.read_bytes())}))


if __name__ == '__main__':
    main()
