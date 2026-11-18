"""Exact JC-84 candidate vs the helper exported by this task's native inspect.

Assistant host-only. All CLI execution/extraction remains in private scratch.
"""
import argparse
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ns = {'__name__': 'ops25_offline', '__file__': str(HERE / 'jc84.py')}
for name in ['common.py', 'baseline.py', 'package.py', 'control.py', 'jc84.py']:
    exec(compile((HERE / name).read_bytes(), str(HERE / name), 'exec'), ns)
CANDIDATES = Path('/home/chenkuichen/.local/share/jcv-imap-candidates-20261116')


def exported_helper(directory):
    transport = json.loads((directory / 'transport.json').read_bytes())
    for name, key in [('stdout.txt', 'stdoutSha256'), ('stderr.txt', 'stderrSha256')]:
        ns['require'](ns['sha']((directory / name).read_bytes()) == transport[key], 'inspect_transport_drift')
    value = json.loads((directory / 'stdout.txt').read_bytes())
    ns['require'](transport['action'] == 'inspect' and transport['sshExitCode'] == 0
                  and transport['status'] == 'REMOTE_RESULT_RECORDED'
                  and value['status'] == 'PREFLIGHT_RECORDED_NOT_DEPLOYED'
                  and value['expectedBaseline'] is True and value['mutationStarted'] is False,
                  'inspect_identity')
    raw = base64.b64decode(value['rootHelperBase64'], validate=True)
    ns['require'](ns['sha'](raw) == value['rootHelperSha256']
                  == ns['BASELINE_CONTROLS']['/opt/jcv-imap/bin/imap-admin']['sha256'], 'exported_helper_sha')
    ns['require'](value['policy']['sha256'] == ns['PRESERVED_POLICY_SHA'], 'inspect_policy_sha')
    return raw, transport


def gate_proof(raw, files, links):
    original = ns['gate_namespace'](raw)
    names = sorted(set(files) | set(links))
    before = [name for name in names if not original['bundle_path'](name)]
    patched = ns['patch_gate'](raw)
    gate = ns['candidate_gate'](patched, files, links)
    after = [name for name in names if not gate['bundle_path'](name)]
    ns['require'](set(before) == set(ns['NEW_PATHS']) and after == [], 'unexpected_rejections')
    for name in ns['NEW_PATHS']:
        for neighbor in [name + '.bak', name.replace('.mjs', '-renamed.mjs') if name.endswith('.mjs') else name + '.json']:
            ns['require'](not gate['bundle_path'](neighbor), 'neighbor_scope_leak')
    for name in ns['EXTRA_PATHS']:
        changed = {**files, name: files[name] + b'changed'}
        try:
            ns['candidate_gate'](patched, changed, links)
        except RuntimeError as error:
            ns['require'](str(error) == 'extra_path_sha', 'wrong_negative_failure')
        else:
            raise RuntimeError('changed_exact_path_accepted')
    return gate, {'actualHelperSha256': ns['sha'](raw), 'patchedHelperSha256': ns['sha'](patched),
                  'checkedPaths': len(names), 'beforeRejected': before, 'afterRejected': after,
                  'pinnedExceptions': ns['EXTRA_PATH_SHA'], 'changedBytesRejected': len(ns['EXTRA_PATHS'])}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--inspect-receipt-directory', type=Path, required=True)
    args = parser.parse_args()
    helper, transport = exported_helper(args.inspect_receipt_directory)
    raw = (CANDIDATES / 'jc84-33a720c/mainline-ledger/code.tar').read_bytes()
    files, links, manifest = ns['archive'](raw)
    gate, gate_receipt = gate_proof(helper, files, links)
    old = json.loads((CANDIDATES / 'final-22c2821/mainline-ledger/bundle-manifest.json').read_bytes())
    ns['require'](ns['sha']((CANDIDATES / 'final-22c2821/mainline-ledger/bundle-manifest.json').read_bytes())
                  == ns['OLD_MANIFEST'], 'baseline_manifest_sha')
    a = {row['path']: row['sha256'] for row in old['files']}
    b = {row['path']: row['sha256'] for row in manifest['files']}
    delta = [{'path': n, 'beforeSha256': a.get(n), 'afterSha256': b.get(n)}
             for n in sorted(set(a) | set(b)) if a.get(n) != b.get(n)]
    ns['require'](ns['sha'](json.dumps(delta, sort_keys=True, separators=(',', ':')).encode()) == ns['DELTA_SHA'], 'delta_sha')
    node = shutil.which('node')
    entries = []
    with tempfile.TemporaryDirectory(prefix='ops25-offline-') as directory:
        scratch = Path(directory)
        release = scratch / 'release'
        previous_umask = os.umask(0o077)
        try:
            ns['materialize'](raw, release, owner=os.geteuid())
        finally:
            os.umask(previous_umask)
        gate['verify_manifest'](release)
        # Rehash the altered file in the manifest: native verification must still reject it.
        manifest_path = release / 'bundle-manifest.json'
        manifest_raw = manifest_path.read_bytes()
        for name in ns['EXTRA_PATHS']:
            path = release / name
            prior = path.read_bytes()
            altered = prior + b'changed'
            path.write_bytes(altered)
            value = json.loads(manifest_raw)
            row = next(row for row in value['files'] if row['path'] == name)
            row.update(bytes=len(altered), sha256=ns['sha'](altered))
            manifest_path.write_text(json.dumps(value))
            try:
                gate['verify_manifest'](release)
            except ValueError as error:
                ns['require'](str(error) == 'ops25 exact path sha', 'native_pin_failure')
            else:
                raise RuntimeError('native_gate_accepted_changed_exception')
            path.write_bytes(prior)
            manifest_path.write_bytes(manifest_raw)
        gate['verify_manifest'](release)
        (scratch / 'current').symlink_to(release)
        outside = scratch / 'unrelated-cwd'
        outside.mkdir()
        for name, argv in [('scripts/imap/filing-carry-policy-assemble.mjs', ['--help']),
                           (ns['DOMAIN'] + 'ledger/daily.mjs', [])]:
            result = subprocess.run([node, str(scratch / 'current' / name), *argv], cwd=outside,
                                    capture_output=True, text=True, timeout=30,
                                    env={'PATH': str(Path(node).parent) + ':/usr/bin:/bin', 'LANG': 'C.UTF-8'})
            ns['require']((result.returncode == 0 and 'Offline only:' in result.stdout) if argv else
                          (result.returncode != 0 and '--root required' in result.stderr), 'offline_cli_entry')
            entries.append({'entry': name, 'args': argv, 'exitCode': result.returncode,
                            'stdout': result.stdout, 'stderr': result.stderr})
        code = "import {filingPolicyBindings} from './" + ns['DOMAIN'] + "pipeline/filing-carry-policy.mjs';console.log(JSON.stringify(filingPolicyBindings()));"
        result = subprocess.run([node, '--input-type=module', '-e', code], cwd=release,
                                capture_output=True, text=True, check=True, timeout=20)
        bindings = json.loads(result.stdout)
        ns['require'](bindings == ns['BINDINGS'], 'offline_binding_sha')
        ns['tree'](release, ns['MANIFEST'], ns['NEW_FILES'], owner=os.geteuid())
    receipt = {'status': 'OFFLINE_JC84_PASS_NOT_DEPLOYED', 'at': datetime.now(timezone.utc).isoformat(),
               'tarSha256': ns['sha'](raw), 'manifestSha256': ns['MANIFEST'], 'files': ns['NEW_FILES'],
               'deltaSha256': ns['DELTA_SHA'], 'bindings': bindings, 'rootGate': gate_receipt,
               'inspectControlSha256': transport['controlManifestSha256'], 'entrypoints': entries,
               'nativeVerifyManifest': 'PASS', 'nativeChangedExceptionRejections': len(ns['EXTRA_PATHS']),
               'publisherExecuted': False, 'credentialsLoaded': False}
    parent = HERE.parent / '.tmp'
    parent.mkdir(exist_ok=True)
    path = parent / ('ops25-offline-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.json')
    with path.open('x') as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2)
    print(json.dumps({'status': receipt['status'], 'receipt': str(path), 'receiptSha256': ns['sha'](path.read_bytes())}))


if __name__ == '__main__':
    main()
