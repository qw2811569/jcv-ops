"""Validate both protected bundles with the helper exported by OPS-28 inspect."""
import argparse
import base64
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('ops28_transport', HERE / 'outer-operate-ops28.py')
transport = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)
P4 = Path('/home/chenkuichen/app/jcv-courses')
P4_COMMIT = '0127edf'
P4_HELPER_SHA = 'ed7b800cc1a1286d1ad352ab881c3720985a75a0ae4cfbcbb1bd9287c02bdda1'
PREFLIGHT_SHA = '97d2ed433d8fa462ed7af31ad5737ce87a4068959052eb3af2bac4afe6438565'
REJECTS_SHA = 'e950868752d474846dc7efea7f72a90074c7c988eac01bbd47e60fa950eb900c'
BASELINE_DIR = transport.CANDIDATES / 'jc84-33a720c'
require, sha = transport.require, transport.sha


def scope_inventory(helper, files, links):
    paths = sorted(files.keys() | links.keys(), key=str.encode)
    rows = []
    for name in paths:
        digest = sha(files[name]) if name in files else sha(links[name].encode())
        ancestor = helper['RUNTIME_ANCESTORS'].get(name)
        require(ancestor is None or ancestor == digest, 'p4_ancestor_sha')
        if not helper['bundle_path'](name):
            rows.append((digest, 'scope', name))
        elif ancestor is not None:
            rows.append((digest, 'pinned-ancestor', name))
    return ''.join('\t'.join(row) + '\n' for row in rows).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--control-manifest', type=Path, required=True)
    parser.add_argument('--expected-control-sha', required=True)
    parser.add_argument('--inspect-receipt-directory', type=Path, required=True)
    args = parser.parse_args()
    pin = args.expected_control_sha
    source = transport.sources(args.control_manifest, pin)
    directory = args.inspect_receipt_directory
    require(directory.parent == transport.RECEIPTS and directory.resolve(strict=True) == directory, 'inspect_receipt_location')
    row, inspect = transport.receipt(directory, source, pin, 'inspect')
    native = {'__name__': 'ops28_offline'}
    exec(compile(transport.native_source(source, 'stage'), '<ops28-offline>', 'exec'), native)
    helper = base64.b64decode(inspect['rootHelperBase64'], validate=True)
    path = str(native['HELPER'])
    controls = native['BASELINE_CONTROLS']
    require(inspect['expectedBaseline'] is True and inspect['mutationStarted'] is False
            and inspect['manifestFiles'] == native['OLD_FILES'] and inspect['nodeVersion'] == 'v24.13.1'
            and inspect['policy']['sha256'] == native['PRESERVED_POLICY_SHA']
            and sha(helper) == inspect['rootHelperSha256'] == controls[path]['sha256']
            and len(helper) == controls[path]['bytes']
            and all(controls.get(name) == facts for name, facts in inspect['controls'].items())
            and {path, str(native['APPROVED'])} <= inspect['controls'].keys()
            and native['OLD'] in inspect['approvedBundles']['bundleSha256']
            and native['NEW'] not in inspect['approvedBundles']['bundleSha256'], 'native_inspect_baseline')
    actual = native['gate_namespace'](helper)
    require(actual['OPS25_EXACT_PATHS'] == native['EXISTING_EXCEPTIONS'], 'existing_exception_inventory')

    candidate_dir = transport.TAR.parent.parent
    rejects = (candidate_dir / 'preflight/rejects.txt').read_bytes()
    p4 = (candidate_dir / 'preflight/receipt.json').read_bytes()
    repeat = candidate_dir / 'proof/preflight-repeat'
    require(sha(rejects) == REJECTS_SHA and sha(p4) == PREFLIGHT_SHA
            and (BASELINE_DIR / 'preflight/rejects.txt').read_bytes() == rejects
            and (repeat / 'receipt.json').read_bytes() == p4 and (repeat / 'rejects.txt').read_bytes() == rejects,
            'p4_receipt_drift')
    repo_helper = subprocess.run(['git', '-C', str(P4), 'show', P4_COMMIT + ':scripts/imap/imap-admin'],
                                 capture_output=True, check=True, timeout=20).stdout
    require(sha(repo_helper) == P4_HELPER_SHA, 'p4_gate_source_drift')
    repo_gate = native['gate_namespace'](repo_helper)
    expected = {name: digest for digest, _, name in (line.split('\t') for line in rejects.decode().splitlines())}
    require(expected == native['EXISTING_EXCEPTIONS'] and len(expected) == 27, 'p4_exception_inventory')

    raw = transport.TAR.read_bytes()
    files, links, manifest = native['archive'](raw)
    baseline = {'__name__': 'ops28_offline_baseline'}
    for name in [*transport.BASE, 'jc84.py']:
        exec(compile(source['imap-carry/' + name], name, 'exec'), baseline)
    before_raw = (BASELINE_DIR / 'mainline-ledger/code.tar').read_bytes()
    before_files, before_links, before_manifest = baseline['archive'](before_raw)
    require(scope_inventory(repo_gate, files, links) == scope_inventory(repo_gate, before_files, before_links) == rejects,
            'p4_scope_replay')
    previous = {r['path']: r['sha256'] for r in before_manifest['files']}
    current = {r['path']: r['sha256'] for r in manifest['files']}
    delta = [{'path': name, 'beforeSha256': previous[name], 'afterSha256': current[name]}
             for name in sorted(current) if previous.get(name) != current[name]]
    require(previous.keys() == current.keys() and before_links == links and len(delta) == 3
            and sha(json.dumps(delta, sort_keys=True, separators=(',', ':')).encode()) == native['DELTA_SHA'], 'candidate_delta')
    require(all(actual['bundle_path'](name) for name in files.keys() | links.keys()), 'native_scope_reject')
    with tempfile.TemporaryDirectory(prefix='ops28-offline-') as temporary:
        release = Path(temporary) / 'candidate'
        native['materialize'](raw, release, owner=os.geteuid())
        actual['verify_manifest'](release)
        manifest_path = release / 'bundle-manifest.json'
        for name in expected:
            altered = files[name] + b'changed'
            path = release / name
            path.write_bytes(altered)
            data = json.loads(files['bundle-manifest.json'])
            next(item for item in data['files'] if item['path'] == name).update(bytes=len(altered), sha256=sha(altered))
            manifest_path.write_text(json.dumps(data))
            try:
                actual['verify_manifest'](release)
            except ValueError as error:
                require(str(error) == 'ops25 exact path sha', 'native_exception_wrong_negative')
            else:
                raise RuntimeError('native_accepted_changed_exception')
            path.write_bytes(files[name])
        manifest_path.write_bytes(files['bundle-manifest.json'])
        actual['verify_manifest'](release)
        native['tree'](release, native['MANIFEST'], native['NEW_FILES'], owner=os.geteuid())

    proof = {'status': 'OFFLINE_JC93_PASS_NOT_DEPLOYED', 'controlManifestSha256': pin,
             'inspectStdoutSha256': row['stdoutSha256'], 'helperSha256': sha(helper),
             'tarSha256': sha(raw), 'manifestSha256': sha(files['bundle-manifest.json']),
             'rollbackTarSha256': sha(before_raw), 'files': len(manifest['files']), 'preflightSha256': sha(p4),
             'p4RejectionsSha256': sha(rejects), 'p4RejectedOrPinned': len(expected), 'additionalExceptions': 0,
             'installedHelperRejections': 0, 'changedExceptionRejections': len(expected),
             'changedFiles': ['bundle-manifest.json', *(row['path'] for row in delta)]}
    output = directory / 'offline-jc93.json'
    transport.record(output, proof)
    print(json.dumps({**proof, 'receipt': str(output), 'receiptSha256': sha(output.read_bytes())}, ensure_ascii=False))


if __name__ == '__main__':
    main()
