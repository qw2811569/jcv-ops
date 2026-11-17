"""Assistant host-only candidate receipts; all extraction/CLI proof stays in scratch."""
from datetime import datetime, timezone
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


def main():
    candidate = Path('/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/final-22c2821/mainline-ledger/code.tar')
    raw = candidate.read_bytes()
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
