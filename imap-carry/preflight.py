"""OPS-23 preflight; no locks created, no program or data writes."""
import json
import os
import shutil


def inspect():
    host = identity()
    program = (ROOT / 'current').resolve(strict=True)
    require(program.parent == ROOT / 'releases' and not program.is_symlink(), 'program_path')
    manifest_raw = read(program / 'bundle-manifest.json')
    manifest = json.loads(manifest_raw)
    unit_rows = units()
    controls = [ROOT / 'bin' / name for name in ['imap-admin', 'imap-deploy-gate', 'run-production.sh',
                'production-maintenance.mjs', 'site-permissions.py']]
    controls += [ROOT / 'approved-bundles.json', ROOT / 'active-judgment-id']
    for row in unit_rows.values():
        controls += [Path(value) for value in [row.get('FragmentPath', ''),
                     *row.get('DropInPaths', '').split()] if value]
    path_rows = {str(path): facts(path) for path in [ROOT, ROOT / 'current', DATA, DATA / 'site',
                 SITE, SITE / 'current', DATA / 'policies', POLICY, DATA / 'state/run.lock',
                 ROOT / '.deployment.lock', DATA / 'prediction-ledger',
                 DATA / 'prediction-ledger/.writer', DATA / 'prediction-ledger/events']}
    result = {'status': 'PREFLIGHT_RECORDED_NOT_DEPLOYED', 'at': datetime.now(ZoneInfo('Asia/Taipei')).isoformat(),
              'identity': host, 'mutationStarted': False, 'runtimeChanged': False,
              'program': str(program), 'manifestSha256': sha(manifest_raw),
              'sourceCommit': manifest.get('sourceCommit'), 'manifestFiles': len(manifest.get('files', [])),
              'expectedBaseline': program.name == OLD and sha(manifest_raw) == OLD_MANIFEST,
              'policyAbsent': not POLICY.exists() and not POLICY.is_symlink(),
              'paths': path_rows, 'units': unit_rows,
              'controls': {str(path): facts(path, content=True) for path in sorted(set(controls))},
              'approvedBundles': json.loads(read(ROOT / 'approved-bundles.json')),
              'disk': {str(path): dict(zip(['total', 'used', 'free'], shutil.disk_usage(path)))
                       for path in [ROOT, DATA, SITE]},
              'nodeVersion': command([str(ROOT / 'runtime/bin/node'), '--version']).strip(),
              'siteStatus': json.loads(read(SITE / 'status.json')),
              'latestAttempt': json.loads(read(DATA / 'runs/latest.json'))}
    emit(result)
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(inspect())
    except Exception as error:
        emit({'status': 'STOP_NO_CHANGE', 'reasonCode': str(error) if isinstance(error, RuntimeError)
              else type(error).__name__, 'mutationStarted': False, 'runtimeChanged': False})
        raise SystemExit(2)
