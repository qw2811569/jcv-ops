"""OPS-28 profile, loaded after the OPS-25 libraries by the sealed transport."""
import sys

TASK = 'ops28'
OLD, OLD_MANIFEST, OLD_FILES = NEW, MANIFEST, NEW_FILES
NEW = '1185d3fdcc27581c97f7ac44b45ba51314a2a899f102d158137ef5d1fec61afa'
MANIFEST = '985e99192c4ef0e360d4f66f9f31f44feb0fa2ff1380926ba9011ae2bfd9fbf0'
SOURCE_COMMIT = 'a08f985ecc0e6804f4fd360342c4299da32de6f1'
DELTA_SHA = 'd729d2c679cb72c035c995da2a00743e37dbe23b96636f0b1a72e899791e52ba'
DEPLOYMENT_FROM, DEPLOYMENT_UNTIL = '2026-11-20T11:14', '2026-11-20T18:20'

# OPS-25 stage receipt: these are the controls in use with the JC-84 release.
HELPER = ROOT / 'bin/imap-admin'
APPROVED = ROOT / 'approved-bundles.json'
APPROVED_BEFORE = {'bytes': 1321, 'sha256': '000c612f5a73d34299f4e61537495555fdda391a5e0b53aedf1e912086940c7c'}
BASELINE_CONTROLS[str(APPROVED)].update(APPROVED_BEFORE)
BASELINE_CONTROLS[str(HELPER)].update(
    bytes=18594, sha256='d1e7cd0b85c3223a18e23cf7c7ace27349958d8f97f95d7b0c23976925242859')
EXISTING_EXCEPTIONS = EXTRA_PATH_SHA
EXTRA_PATHS, EXTRA_PATH_SHA = [], {}


def patch_gate(raw, extra_paths=None):
    # The shared stage/readback references the helper as a control. Its bytes stay in place.
    require(extra_paths is None and sha(raw) == BASELINE_CONTROLS[str(HELPER)]['sha256'], 'ops28_helper_drift')
    return raw


if 'candidate_gate' in globals():
    _shared_gate, _shared_replace = candidate_gate, replace_control

    def candidate_gate(helper, files, links):
        for name, expected in EXISTING_EXCEPTIONS.items():
            require(name in files and sha(files[name]) == expected, 'ops28_existing_exception_sha')
        return _shared_gate(patch_gate(helper), files, links)

    def replace_control(path, raw, mode):
        if path == HELPER:
            require(trusted(path, mode) == patch_gate(raw), 'ops28_helper_drift')
            return
        require(path == APPROVED, 'ops28_control_outside_scope')
        _shared_replace(path, raw, mode)


if 'readback' in globals():
    _shared_readback = readback

    def readback(point, phase='first'):
        result = _shared_readback(point, phase)
        if result['status'] != 'NATURAL_PUBLICATION_VERIFIED':
            return result
        rid = result['attempt']['releaseId']
        root = ROOT / 'releases' / NEW
        path = DATA / 'calculations' / rid / 'inputs.json'
        manifest_raw = read(DATA / 'manifests' / (rid + '.json'))
        require(sha(manifest_raw) == result['manifestSha256'], 'readback_manifest_changed')
        manifest = json.loads(manifest_raw)
        # The market hash uses the producer's JavaScript canonical JSON rules.
        code = ("import {readFileSync} from 'node:fs';"
                "import {canonicalJson,sha256} from './" + DOMAIN + "lib/core-data.mjs';"
                "const raw = readFileSync(process.argv[1]); const {market}=JSON.parse(raw);"
                "console.log(JSON.stringify({inputSha256:sha256(raw),marketSha256:sha256(canonicalJson(market)),"
                "rows:market.universe.removed.filter(row=>row.code==='1589').map(({code,kind,date})=>({code,kind,date}))}));")
        run = subprocess.run([str(ROOT / 'runtime/bin/node'), '--input-type=module', '-e', code, str(path)],
                             cwd=root, capture_output=True, text=True, timeout=30, env={'PATH': '/usr/bin:/bin'})
        require(run.returncode == 0, 'ops28_market_evidence_reader')
        evidence = json.loads(run.stdout)
        require(evidence['inputSha256'] == result['inputSha256']
                and evidence['marketSha256'] == manifest['inputs']['marketSha256'], 'ops28_market_evidence_hash')
        result['universeRemoved1589'] = evidence['rows']
        if evidence['rows'] != [{'code': '1589', 'kind': 'delisting', 'date': '2026-11-18'}]:
            result.update(status='NATURAL_FULL_1589_EVIDENCE_MISMATCH', fullAcceptance=False,
                          readbackChecksStatus='FAIL_1589_DELISTING_EVIDENCE')
        return result


def main(options, _deadline):
    sys.argv = ['ops28-native', options['action']]
    for key in ('restore_point', 'phase'):
        if options.get(key):
            sys.argv += ['--' + key.replace('_', '-'), options[key]]
    if options['action'] == 'inspect':
        try:
            policy = facts(POLICY, content=True)
            require(all(policy.get(key) == value for key, value in {
                'type': 'file', 'uid': 998, 'gid': 998, 'mode': '0600', 'sha256': PRESERVED_POLICY_SHA,
            }.items()), 'ops28_policy')
            return jc84_cli()
        except Exception as error:
            emit({'status': 'STOP_NO_CHANGE', 'reasonCode': str(error) if isinstance(error, RuntimeError)
                  else type(error).__name__, 'mutationStarted': False, 'runtimeChanged': False})
            return 2
    return jc84_cli()
