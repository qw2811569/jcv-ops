"""Pinned JC-57 C09 bytes. No Node, network, extraction, or deployment here."""
import hashlib
import io
import json
from pathlib import PurePosixPath
import re
import tarfile

BASE = '7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291'
BASE_MANIFEST = 'dd9852f1713cc4f44499971af98c3a7e0fd3b74e303829bb2c12cc083a033a78'
CANDIDATE = '52d0d66271f1abc453d31593c5f7df2980ac385cbb72f0ae5eea116c9c9f0ec7'
MANIFEST = '34775f0857c1f77c99f2a99b1e7a17453a4533b0fe2946a2caac17502247a601'
DOMAIN = 'lecture/新手投資講座/industry-map/'
LINKS = {'node_modules/.bin/playwright': '../playwright/cli.js',
         'node_modules/.bin/playwright-core': '../playwright-core/cli.js'}
TAR_BYTES = 21299200
MODULE_SHA = 'ed25fd361294f1936d8a2786072419ff54d3f607a8d6afd3a71975cc16e24f5a'


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def path_name(name):
    path = PurePosixPath(name)
    require(isinstance(name, str) and str(path) == name and bool(path.parts)
            and not path.is_absolute() and '..' not in path.parts, 'archive_path')
    return name


def unpack(raw, expected, manifest_sha, count):
    require(len(raw) <= 128 * 1024**2 and sha(raw) == expected, 'archive_sha_or_size')
    files, links, seen = {}, {}, set()
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as archive:
        members = archive.getmembers()
        require(len(members) <= 10000 and sum(m.size for m in members) <= 256 * 1024**2, 'archive_limits')
        for member in members:
            name = path_name(member.name)
            require(name not in seen, 'archive_duplicate')
            seen.add(name)
            if member.isfile():
                files[name] = archive.extractfile(member).read()
            elif member.issym() and LINKS.get(name) == member.linkname:
                links[name] = member.linkname
            else:
                raise RuntimeError('archive_type')
    require(links == LINKS and sha(files.get('bundle-manifest.json', b'')) == manifest_sha, 'manifest_or_links')
    manifest = json.loads(files['bundle-manifest.json'])
    require(manifest['schema'] == 'imap.deployment-bundle/v1' and len(manifest['files']) == count
            and re.fullmatch('[a-f0-9]{40}', manifest['sourceCommit']), 'manifest_schema')
    rows = manifest['files']
    names = [path_name(row['path']) for row in rows]
    require(len(set(names)) == len(names) and set(files) == set(names) | {'bundle-manifest.json'}, 'manifest_closure')
    for row in rows:
        require(len(files[row['path']]) == row['bytes'] and sha(files[row['path']]) == row['sha256'], 'manifest_file_hash')
    return files, links, manifest


def wired_run_live(raw):
    text = raw.decode()
    hooks = [
        ("import { validateMarket, admitOfficialMarket } from './market-ingest.mjs';\n",
         "import { validateMarket, admitOfficialMarket } from './market-ingest.mjs';\nimport { admissionLineage } from './market-lineage.mjs';\n"),
        ('    let officialInputs = null; let admittedFilings = null;\n',
         '    let officialInputs = null; let admittedFilings = null;\n    let fullAdmissionLineage = fullMarketLineage;\n'),
        ('      officialInputs = await admitOfficialMarket(',
         '      fullAdmissionLineage = admissionLineage({ baseline: fullMarketBaseline, lineage: fullMarketLineage, tradeDate: date, root, calendar });\n      officialInputs = await admitOfficialMarket('),
        ('baselineLineage: fullMarketLineage, root, fetchImpl: marketFetch',
         'baselineLineage: fullAdmissionLineage, root, fetchImpl: marketFetch'),
        ('baselineLineage: fullMarketLineage, root, token, fetchImpl: budget.fetch, officialInputs',
         'baselineLineage: fullAdmissionLineage, root, token, fetchImpl: budget.fetch, officialInputs'),
    ]
    for before, after in hooks:
        require(text.count(before) == 1, 'five_hook_shape')
        text = text.replace(before, after, 1)
    return text.encode()


def verify_pair(candidate_raw, baseline_raw):
    require(len(candidate_raw) == TAR_BYTES, 'candidate_size')
    old, old_links, baseline = unpack(baseline_raw, BASE, BASE_MANIFEST, 1366)
    files, links, manifest = unpack(candidate_raw, CANDIDATE, MANIFEST, 1368)
    added = set(files) - set(old)
    removed = set(old) - set(files)
    changed = {name for name in old.keys() & files.keys() if old[name] != files[name]}
    require(added == {DOMAIN + 'pipeline/market-lineage.mjs', 'source-metadata/candidate-source.json'}
            and not removed and changed == {'bundle-manifest.json', DOMAIN + 'pipeline/run-live.mjs'}
            and links == old_links, 'c09_delta_scope')
    require(files[DOMAIN + 'pipeline/run-live.mjs'] == wired_run_live(old[DOMAIN + 'pipeline/run-live.mjs']),
            'five_hooks_not_exact')
    require(sha(files[DOMAIN + 'pipeline/market-lineage.mjs']) == MODULE_SHA, 'market_lineage_hash')
    for name, raw in files.items():
        if not name.startswith('node_modules/'):
            require(not re.search(rb'captureAdoption|ledgerSidecar|prediction-ledger', raw)
                    and not name.startswith(DOMAIN + 'ledger/'), 'ledger_in_c09')
    rows = [{'path': name, 'change': 'added' if name in added else 'changed',
             'beforeSha256': sha(old[name]) if name in old else None, 'afterSha256': sha(files[name])}
            for name in sorted(added | changed)]
    return files, links, {'status': 'C09_EXACT_BYTES_AND_FIVE_HOOKS_PASS', 'candidateSha256': CANDIDATE,
                         'manifestSha256': MANIFEST, 'baselineSha256': BASE, 'files': len(manifest['files']),
                         'bytes': len(candidate_raw), 'delta': rows, 'ledgerEnabled': False}
