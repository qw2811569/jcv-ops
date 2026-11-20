"""OPS-34 pins, loaded after the sealed JC-93 profile."""
TASK = 'ops34'
OLD, OLD_MANIFEST, OLD_FILES, OLD_SOURCE_COMMIT = NEW, MANIFEST, NEW_FILES, SOURCE_COMMIT
NEW = 'a4e37f46602fff233f9ceae7db9175cb7179c275119b8eefeecf883b3b8acb4b'
MANIFEST = '9160071283636671b78c2807c12986011c4f9ac8a8832d3ad5289abfa3b51bc9'
SOURCE_COMMIT = 'bc52a60090878faab23e60632e8a429f38e628d4'
NEW_FILES = 1416
DELTA_SHA = '9ebb6479b6fb99382519e16b1e7d97d66dd9d7c17f87c405515277e5bd676575'
DEPLOYMENT_FROM, DEPLOYMENT_UNTIL = '2026-11-21T00:00', '2026-11-23T00:00'
ACCEPTANCE_DATE = '2026-11-23'
APPROVED_BEFORE = {'bytes': 1393, 'sha256': 'b2fea7d452d86a6233aca3a6d05578d25b4f86e7899d69fb418cd8d04c95f7cc'}
BASELINE_CONTROLS[str(APPROVED)].update(APPROVED_BEFORE)
MARKET_CODE.update({DOMAIN + 'pipeline/' + name + '.mjs': digest for name, digest in {
    'early-market': 'bb5138839034cc475f24fc545866d6a211f6cf80c92bc13c50a90630251f44c9',
    'ex-rights': '423aae165e8e90b2df0bfc8e9424672d01f0d8b737fb2125a2e5f7bd669b9935',
    'market-ingest': '6fd7f92ff882d9032b95dbe9260c66ebb5fd5c0434f33d96b6e9a37c6b3419f8',
    'run-lock': '2c88d00c2940cba171ba47baf56b74472c8f9636ca55aae12c38ea3d1cfccea1',
    'stop-checks': '2bd38b1f1313962c45474d6cc99ac6bbfcbf60a451d55a90e5d2b88addb0be7d',
}.items()})


if 'window' in globals():
    _ops28_window = window

    def window(now, action):
        if now.date().isoformat() == '2026-11-21' and '07:00' <= now.strftime('%H:%M') < '09:30':
            raise WindowWait('jp58_reserved_window')
        return _ops28_window(now, action)
