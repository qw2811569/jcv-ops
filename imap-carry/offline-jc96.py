"""Check both JC-96 bundles against the last exported production dispatcher."""
import argparse
import base64
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ops = runpy.run_path(str(HERE / 'outer-operate-ops34.py'))
require, sha = ops['require'], ops['sha']
P4 = Path('/home/chenkuichen/app/jcv-courses')
P4_HELPER_SHA = 'ed7b800cc1a1286d1ad352ab881c3720985a75a0ae4cfbcbb1bd9287c02bdda1'
PREFLIGHT_SHA = '377012416f8fecc3d84c13088f6a84902f38efe769d6b4cb699a68e43a826995'
REJECTS_SHA = 'e950868752d474846dc7efea7f72a90074c7c988eac01bbd47e60fa950eb900c'
HISTORICAL_INSPECT_SHA = '3af9ba704a963a3c6049c442566e0fa9d42261b55f5eacb8840ca8e7abddf90b'


def inventory(helper, files, links):
    rows = []
    for name in sorted(files.keys() | links.keys(), key=str.encode):
        digest = sha(files[name]) if name in files else sha(links[name].encode())
        ancestor = helper['RUNTIME_ANCESTORS'].get(name)
        require(ancestor is None or ancestor == digest, 'p4_ancestor_sha')
        if not helper['bundle_path'](name) or ancestor is not None:
            rows.append((digest, 'scope' if not helper['bundle_path'](name) else 'pinned-ancestor', name))
    return ''.join('\t'.join(row) + '\n' for row in rows).encode()


def verify_release(native, dispatcher, raw, release, files, manifest, count, expected=None):
    native['materialize'](raw, release, owner=os.geteuid())
    dispatcher['verify_manifest'](release)
    if expected is not None:
        # Alter every affected file and update its manifest row so only the installed pin can reject it.
        path = release / 'bundle-manifest.json'
        for name in expected:
            altered = files[name] + b'changed'
            (release / name).write_bytes(altered)
            rows = json.loads(files['bundle-manifest.json'])
            next(row for row in rows['files'] if row['path'] == name).update(bytes=len(altered), sha256=sha(altered))
            path.write_text(json.dumps(rows))
            try:
                dispatcher['verify_manifest'](release)
            except ValueError as error:
                require(str(error) == 'ops25 exact path sha', 'wrong_exception_rejection')
            else:
                raise RuntimeError('native_accepted_changed_exception')
            (release / name).write_bytes(files[name])
        path.write_bytes(files['bundle-manifest.json'])
        dispatcher['verify_manifest'](release)
    native['tree'](release, manifest, count, owner=os.geteuid())


def check(source, t, pin):
    native = ops['native_profile'](t, source)
    candidates = ops['CANDIDATES']
    inspect = (candidates / 'ops28-handoff/receipts/inspect/stdout.txt').read_bytes()
    require(sha(inspect) == HISTORICAL_INSPECT_SHA, 'ops28_inspect_sha')
    historical = json.loads(inspect)
    helper = base64.b64decode(historical['rootHelperBase64'], validate=True)
    actual = native['gate_namespace'](native['patch_gate'](helper))
    require(sha(helper) == historical['rootHelperSha256'], 'ops28_helper_sha')
    new_tar = ops['TAR']
    new_root, old_root = new_tar.parent.parent, candidates / 'jc93-a08f985'
    rejects = (new_root / 'preflight/rejects.txt').read_bytes()
    receipt = (new_root / 'preflight/receipt.json').read_bytes()
    require(sha(receipt) == PREFLIGHT_SHA and sha(rejects) == REJECTS_SHA
            and (old_root / 'preflight/rejects.txt').read_bytes() == rejects, 'candidate_preflight_receipt')
    expected = {name: digest for digest, _, name in (line.split('\t') for line in rejects.decode().splitlines())}
    require(len(expected) == 27 and expected == actual['OPS25_EXACT_PATHS'] == native['EXISTING_EXCEPTIONS'],
            'production_exception_inventory')
    helper_p4 = subprocess.run(['git', '-C', str(P4), 'show', native['SOURCE_COMMIT'] + ':scripts/imap/imap-admin'],
                                capture_output=True, check=True, timeout=20).stdout
    require(sha(helper_p4) == P4_HELPER_SHA, 'p4_dispatcher_sha')
    p4 = native['gate_namespace'](helper_p4)
    old = ops['native_profile'](t, source)
    old.update(NEW=old['OLD'], MANIFEST=old['OLD_MANIFEST'], NEW_FILES=old['OLD_FILES'],
               SOURCE_COMMIT=old['OLD_SOURCE_COMMIT'])
    new_raw, old_raw = new_tar.read_bytes(), (old_root / 'mainline-ledger/code.tar').read_bytes()
    new_files, new_links, new_manifest = native['archive'](new_raw)
    old_files, old_links, old_manifest = old['archive'](old_raw)
    require(inventory(p4, new_files, new_links) == inventory(p4, old_files, old_links) == rejects, 'p4_scope_replay')
    native['candidate_gate'](helper, new_files, new_links)
    native['candidate_gate'](helper, old_files, old_links)
    before, after = ({row['path']: row['sha256'] for row in manifest['files']}
                     for manifest in (old_manifest, new_manifest))
    delta = [{'path': path, 'beforeSha256': before.get(path), 'afterSha256': after.get(path)}
             for path in sorted(before.keys() | after.keys()) if before.get(path) != after.get(path)]
    require(new_links == old_links and sha(json.dumps(delta, sort_keys=True, separators=(',', ':')).encode())
            == native['DELTA_SHA'], 'candidate_delta')
    with tempfile.TemporaryDirectory(prefix='ops34-offline-') as temporary:
        root = Path(temporary)
        verify_release(old, actual, old_raw, root / 'baseline', old_files, old['MANIFEST'], old['NEW_FILES'])
        verify_release(native, actual, new_raw, root / 'candidate', new_files, native['MANIFEST'],
                       native['NEW_FILES'], expected=expected)
    return {'status': 'OFFLINE_JC96_PASS_NOT_DEPLOYED', 'controlManifestSha256': pin, 'sshDispatched': False,
            'historicalInspectStdoutSha256': sha(inspect), 'helperSha256': sha(helper),
            'tarSha256': sha(new_raw), 'manifestSha256': sha(new_files['bundle-manifest.json']),
            'rollbackTarSha256': sha(old_raw), 'files': len(after), 'preflightSha256': sha(receipt),
            'p4RejectionsSha256': sha(rejects), 'p4RejectedOrPinned': len(expected), 'additionalExceptions': 0,
            'installedHelperRejections': 0, 'changedExceptionRejections': len(expected),
            'deltaSha256': native['DELTA_SHA'], 'diff': delta}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--control-manifest', type=Path, required=True)
    parser.add_argument('--expected-control-sha', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    pin = args.expected_control_sha
    source = ops['sources'](args.control_manifest, pin)
    t = ops['transport'](source)
    receipt = check(source, t, pin)
    t['record'](args.output, receipt)
    print(json.dumps({**receipt, 'receipt': str(args.output), 'receiptSha256': sha(args.output.read_bytes())}))


if __name__ == '__main__':
    main()
