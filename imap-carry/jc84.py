"""OPS-25 closed JC-84 profile, injected after the shared OPS-23 libraries.

Only receipt-backed receiving/deployment and readback are allowed. No policy writer.
"""
import base64

TASK = 'ops25'
OLD = '51b3d69ea3cf3517dde73c3c26a002d0d7cd2419f59831da8f05b3aadea486f2'
OLD_MANIFEST = '9c11f4812ead35d90a5835af96ec9fb3a0c5cf2572fee087a5fcbd8bef708d8b'
NEW = 'c6095094c303c293b3cbd0862ac691198bba1b1aa6b257c6a9dbcc85dbff801f'
MANIFEST = '304313f4da31e4115cc6204e36fff2178c18aa2a96bd4a7ebc8ed627544771ee'
SOURCE_COMMIT = '33a720c6124cfe6d0f8cf52d2e3b2c4e169e5366'
OLD_FILES, NEW_FILES = 1406, 1415
PRESERVED_POLICY_SHA = 'fdcff67986f2cb9cfe1f2d78e894b20421af586628cf7fc2f1be0fd47e662d64'
DELTA_SHA = 'a7bb348a240fdb51f24d3f71a28f5626eaae4eb134dd93dfbf2a3c1344543468'
DEPLOYMENT_FROM, DEPLOYMENT_UNTIL = '2026-11-19T09:14', '2026-11-19T18:20'
# OPS-25 native inspect 20261118T151401Z-b296c635; stdout SHA 48deba98….
APPROVED_BEFORE = {'bytes': 1249, 'sha256': '10b68f5bf55d5d7f1237da13d085ebc1130a3382d1e5d655ae857bc32b9c8e3e'}
BASELINE_CONTROLS[str(ROOT / 'bin/imap-admin')].update(
    bytes=14320, sha256='b4d52b693172049d36587c26f4cae0b10de7eb0fbc1795e5851ad97a6e6a9df9')
if APPROVED_BEFORE is not None:
    BASELINE_CONTROLS[str(ROOT / 'approved-bundles.json')].update(APPROVED_BEFORE)

# P4 next-deploy-candidate.md: complete native rejection inventory, each byte pinned.
EXTRA_PATH_SHA = {
    'docs/specs/imap/2026-11-17-filing-carry-activation.md': '5cb6f50921ff31cc1a52bc6527f90add55fbba7d99b1892ab778e0110f54ffac',
    'docs/specs/imap/proposals/2026-11-filing-season-carry-forward/README.md': 'bb2177828c688bb9cc9b2a941121201f92e60b1fe86f56c21b3753f921b0f165',
    'lecture/新手投資講座/industry-map/ledger/accepted-snapshot.mjs': 'c80448420f50ce090ceb3492e93e51b339cecdeac8ee932a5f93cb2762a96309',
    'lecture/新手投資講座/industry-map/ledger/adoption-retry-errors.mjs': '6809fdf0817be94264338ba6dcd48cf869ade3454c927f4705c26339a4e261dc',
    'lecture/新手投資講座/industry-map/ledger/config.json': '918e1511eab30d4c841c79969de6aa646a9722359d14e6426e6812646ff2c12e',
    'lecture/新手投資講座/industry-map/ledger/daily.mjs': 'e8d01aa5febb7460b79047e9912aa408527ec7db023b6dceae0ff76094334ee2',
    'lecture/新手投資講座/industry-map/ledger/intake-contracts.mjs': '361fbe993fcc00aa1b25f539c8d561e4c52ce19db41c4adb84e6a082d9c6071b',
    'lecture/新手投資講座/industry-map/ledger/intake-files.mjs': '2701da075d5dd39708097e67c95125022ed4db7bc2b0ab75efe54a73774b1328',
    'lecture/新手投資講座/industry-map/ledger/intake.mjs': '9b9362bbd1c8d59f3700c67444056bd1355753049c56aadc0715f485094642cb',
    'lecture/新手投資講座/industry-map/ledger/measurement-approval.json': 'bec4fd526d5677a2cbea92ba9b2f10806d1c836efb7d05a8419eda1aa38c4473',
    'lecture/新手投資講座/industry-map/ledger/projection-cli.mjs': '4bac16a8f15665f1e19107c5a2b06c7af4fda6a694c831f7a187ff080ba6bec9',
    'lecture/新手投資講座/industry-map/ledger/projection-files.mjs': '9c89aa02d626d55bb08c9d4066872a183e43425faf16f065d68724eff33f8927',
    'lecture/新手投資講座/industry-map/ledger/projection-security.mjs': '24d452ddb074e8c265e28d0dcc5e0ac408418e647445f779818f05ab75b2376b',
    'lecture/新手投資講座/industry-map/ledger/projection.mjs': '11c8030a30b93d21f4dc0966ba9a9494229cdf2ecfd1606529125a1af67526bc',
    'lecture/新手投資講座/industry-map/ledger/query.mjs': '78911f031eebded859b115de0d2c6afed5c091cf8738eb637dbd6e5f3a76b039',
    'lecture/新手投資講座/industry-map/ledger/ranking.mjs': '0c5f78165bb578230448937015a59d2634a56182d79a086cdd8c9f41745d132a',
    'lecture/新手投資講座/industry-map/ledger/readback.mjs': 'bae3dee0eb989429102b33aed4f07daf4ccdd54845404f9986006c5962d282f6',
    'lecture/新手投資講座/industry-map/ledger/recompute-2027.mjs': '336526a92946047751f6728c17842105338f5a397766ab802585dc97613d97c8',
    'lecture/新手投資講座/industry-map/ledger/recompute.mjs': '071502c29e3c67c118714ab8ef02f56e58c020368c577f87ac80e9e971a26265',
    'lecture/新手投資講座/industry-map/ledger/registration.mjs': '38d8c347f556b36fe0ba9ab2db9dd25698b8455e388b58f591f699a2d28f7179',
    'lecture/新手投資講座/industry-map/ledger/rules.mjs': 'af0ab42a1295c7b17640c27efdddd57533d06bc12f2efa80d50088bdff20b20f',
    'lecture/新手投資講座/industry-map/ledger/store.mjs': '8f45f39eaf1584011b6d30d0aa30c68a4ddd3996e2b6c01b3b0fefb03616bd69',
    'lecture/新手投資講座/industry-map/ledger/units/jcv-imap-ledger.service': 'd73cfb66bef99a2207d150dc89c7b1cfeab3d2816ee7d27156bb00cbd57d66b2',
    'lecture/新手投資講座/industry-map/ledger/units/jcv-imap-ledger.timer': 'b64441fd6fec8c688cf59e27758518ffec4ddb54b7a15c3665bed43f6f665a28',
    'lecture/新手投資講座/industry-map/research/legacy-929/pipeline/score-rubric.json': '66270785f1fb3064ab04a571e1e33461545995dc28875126d13039cb6803efef',
    'lecture/新手投資講座/industry-map/test/fixtures/legacy-929-assembled-input.json': '9bd643e023503f021b927fbdde22b43f59ca1c133c34ebb0cb401b8e5a5a2889',
    'scripts/imap/filing-carry-policy-assemble.mjs': 'ed12be485d878219bfd4321f24f0a9f478222e312d18bcb61bed0411f49391d5',
}
EXTRA_PATHS = list(EXTRA_PATH_SHA)
NEW_PATHS = [DOMAIN + 'ledger/adoption-retry-errors.mjs',
             DOMAIN + 'research/legacy-929/pipeline/score-rubric.json',
             DOMAIN + 'test/fixtures/legacy-929-assembled-input.json']


def jc84_patch_gate(raw, extra_paths=None):
    require(sha(raw) == BASELINE_CONTROLS[str(ROOT / 'bin/imap-admin')]['sha256'], 'backup_helper_sha')
    require(extra_paths is None or extra_paths == EXTRA_PATHS, 'ops25_no_legacy_gate_patch')
    anchor = b'def bundle_path(name):\n'
    receive_anchor = b"   if not (judgment_path(name) if kind=='sync-judgment' else bundle_path(name)):raise ValueError('scope')\n"
    verify_anchor = b'  listed.add(name)\n'
    for item in [anchor, receive_anchor, verify_anchor]:
        require(raw.count(item) == 1, 'ops25_gate_shape')
    # Keep existing exact exceptions. Only these three paths are newly admitted.
    patched = raw.replace(anchor, ('OPS25_EXACT_PATHS=' + repr(EXTRA_PATH_SHA) + '\n').encode()
                          + anchor + (' if name in ' + repr(tuple(NEW_PATHS)) + ': return True\n').encode(), 1)
    patched = patched.replace(receive_anchor, receive_anchor +
        b"   if kind=='deploy-bundle' and name in OPS25_EXACT_PATHS and hashlib.sha256(t.extractfile(m).read()).hexdigest()!=OPS25_EXACT_PATHS[name]:raise ValueError('ops25 exact path sha')\n", 1)
    patched = patched.replace(verify_anchor,
        b"  if name in OPS25_EXACT_PATHS and digest(p)!=OPS25_EXACT_PATHS[name]:raise ValueError('ops25 exact path sha')\n" + verify_anchor, 1)
    compile(patched, '<ops25-exact-gate>', 'exec')
    return patched


patch_gate = jc84_patch_gate


if 'select_phase' in globals():
    _same_day_select_phase = select_phase

    def select_phase(values, installed_at, phase):
        # Select the first configured weekday slot that starts after activation.
        local = installed_at.astimezone(ZoneInfo('Asia/Taipei'))
        hour, minute = (15, 10) if phase == 'first' else (18, 30)
        slot = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        while slot <= local or slot.weekday() >= 5:
            slot += timedelta(days=1)
        return _same_day_select_phase(values, slot, phase)


def ledger_readback(point):
    host = identity()
    require(point.parent == ROOT / 'backups' and re.fullmatch(TASK + '-[A-Za-z0-9+_-]+', point.name), 'point_path')
    meta = point.lstat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == 0 and stat.S_IMODE(meta.st_mode) == 0o700, 'point_owner')
    activated = json.loads(read(point / 'activated.json'))
    require(activated['candidate'] == NEW and activated['status'] == 'ACTIVATED_POLICY_PRESERVED', 'activation_receipt')
    require((ROOT / 'current').resolve() == ROOT / 'releases' / NEW, 'program_pointer')
    tree(ROOT / 'releases' / NEW, MANIFEST, NEW_FILES)
    require(sha(read(POLICY)) == PRESERVED_POLICY_SHA, 'preserved_policy_drift')
    before = units()
    for name, expected in BASELINE_UNITS.items():
        require(all(before[name].get(k, '') == v for k, v in expected.items()), 'readback_unit_drift')
    row = before['jcv-imap-ledger.service']
    require(row['MainPID'] == '0' and row['ControlPID'] == '0' and row['ActiveState'] in {'inactive', 'failed'}, 'ledger_busy')
    candidates = []
    for directory in [DATA / 'prediction-ledger/daily', DATA / 'prediction-ledger/events/daily']:
        if not directory.exists():
            continue
        require(not directory.is_symlink(), 'ledger_directory_symlink')
        paths = sorted(directory.glob('*.json'))
        require(len(paths) <= 5000, 'ledger_scan_limit')
        for path in paths:
            require(re.fullmatch('[a-f0-9]{64}[.]json', path.name), 'ledger_filename')
            raw = read(path)
            require(len(raw) <= 2 * 1024**2 and sha(raw) == path.stem, 'ledger_file_sha')
            report = json.loads(raw)
            require(report['schema'] == 'imap.daily-blindspot/v1', 'ledger_schema')
            if instant(report['generatedAt']) >= instant(activated['at']):
                candidates.append((instant(report['generatedAt']), path, raw, report))
    after = units()
    require(before == after, 'ledger_units_changed_during_readback')
    result = {'identity': host, 'activatedAt': activated['at'], 'candidate': NEW,
              'mutationStarted': False, 'runtimeChanged': False}
    if not candidates:
        return {**result, 'status': 'WAIT_NATURAL_LEDGER', 'notProven': ['Next natural daily report has not been found.']}
    candidates.sort(key=lambda row: (row[0], str(row[1])))
    _, path, raw, report = candidates[0]
    issues = [{k: item[k] for k in ['code', 'stage', 'reasonCode', 'exceptionClass'] if k in item}
              for item in report.get('issues', [])]
    failed = any(item.get('code') == 'ledger_failed' and item.get('stage') == 'adoption-retry' for item in issues)
    return {**result, 'status': 'LEDGER_ADOPTION_RETRY_STILL_FAILED' if failed else 'LEDGER_DAILY_RECORDED',
            'reportPath': str(path), 'reportSha256': sha(raw), 'asOfDate': report['asOfDate'],
            'generatedAt': report['generatedAt'], 'reportStatus': report['reportStatus'],
            'adoptionRetryFailed': failed, 'issues': issues,
            'notProven': ['No producer was run; absence of retry failures alone does not prove old pending adoption completed.']}


def jc84_cli():
    import sys
    action = sys.argv[1]
    require(action in {'inspect', 'backup', 'stage', 'activate', 'verify', 'rollback-check', 'rollback', 'readback', 'ledger-readback'},
            'action_outside_ops25_scope')
    if action == 'inspect':
        real_emit = emit
        def enriched(value):
            raw = read(ROOT / 'bin/imap-admin')
            value.update(rootHelperBase64=base64.b64encode(raw).decode(), rootHelperSha256=sha(raw),
                         policy=facts(POLICY, content=True), baselinePinsComplete=APPROVED_BEFORE is not None)
            real_emit(value)
        globals()['emit'] = enriched
        return inspect()
    require(APPROVED_BEFORE is not None, 'ops25_native_baseline_not_pinned')
    if action in {'readback', 'ledger-readback'}:
        parser = argparse.ArgumentParser()
        parser.add_argument('action', choices=['readback', 'ledger-readback'])
        parser.add_argument('--restore-point', type=Path, required=True)
        parser.add_argument('--phase', choices=['first', 'full'], default='first')
        args = parser.parse_args()
        try:
            value = ledger_readback(args.restore_point) if action == 'ledger-readback' else readback(args.restore_point, args.phase)
            emit(value)
            return 75 if value['status'] in {'WAIT_NATURAL_PUBLISHER', 'WAIT_NATURAL_LEDGER'} else 2 if value['status'] in {
                'NATURAL_ATTEMPT_INCOMPLETE', 'NATURAL_SLOT_START_MISSING'} else 0
        except Exception as error:
            emit({'status': 'READBACK_INCOMPLETE', 'reasonCode': str(error) if isinstance(error, RuntimeError)
                  else type(error).__name__, 'mutationStarted': False, 'runtimeChanged': False})
            return 2
    return cli()
