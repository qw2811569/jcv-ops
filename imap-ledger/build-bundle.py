#!/usr/bin/env python3
"""Build the OPS-11 candidate from exact accepted dependencies and pinned Git blobs.

Writes only --out. No network, npm, Node, production access or Git mutations.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile

BASE_SHA = '7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291'
BASE_MANIFEST = 'dd9852f1713cc4f44499971af98c3a7e0fd3b74e303829bb2c12cc083a033a78'
DOMAIN = 'lecture/新手投資講座/industry-map/'
LINKS = {'node_modules/.bin/playwright': '../playwright/cli.js',
         'node_modules/.bin/playwright-core': '../playwright-core/cli.js'}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def serialized(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--base', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        raise ValueError('output exists; preserve it and choose another --out')
    args.out.mkdir(parents=True, mode=0o700)
    git = lambda *argv: subprocess.check_output(['git', *argv], cwd=args.repo)
    commit = git('rev-parse', '4330349^{commit}').decode().strip()
    blob = lambda path: git('show', commit + ':' + path)
    base_bytes = args.base.read_bytes()
    if sha(base_bytes) != BASE_SHA:
        raise ValueError('base archive drift')
    files, links = {}, {}
    with tarfile.open(fileobj=io.BytesIO(base_bytes), mode='r:') as archive:
        seen = set()
        for member in archive.getmembers():
            name = member.name
            path = PurePosixPath(name)
            if name in seen or path.is_absolute() or '..' in path.parts:
                raise ValueError('unsafe or duplicate archive member')
            seen.add(name)
            if member.issym() and LINKS.get(name) == member.linkname:
                links[name] = member.linkname
            elif member.isfile():
                files[name] = archive.extractfile(member).read()
            elif not member.isdir():
                raise ValueError('unsupported archive member')
    if links != LINKS or sha(files['bundle-manifest.json']) != BASE_MANIFEST:
        raise ValueError('base links or manifest drift')
    original = json.loads(files.pop('bundle-manifest.json'))
    rows = original['files']
    if len(rows) != 1366 or len({row['path'] for row in rows}) != len(rows):
        raise ValueError('base manifest count/duplicates')
    if set(files) != {row['path'] for row in rows}:
        raise ValueError('base manifest closure')
    for row in rows:
        data = files[row['path']]
        if len(data) != row['bytes'] or sha(data) != row['sha256']:
            raise ValueError('base bytes mismatch')
    baseline = dict(files)
    replace = [DOMAIN + 'pipeline/run-live.mjs', DOMAIN + 'lib/snapshot-validation.mjs']
    tracked = git('ls-tree', '-r', '-z', '--name-only', commit).decode().split('\0')
    selected = []
    for name in tracked:
        if not name.startswith(DOMAIN + 'ledger/'):
            continue
        leaf = PurePosixPath(name).name
        if '.test.' in leaf or 'fixture' in leaf or 'proof' in leaf or leaf == 'deny-network.py':
            continue
        if leaf.endswith(('.mjs', '.json', '.service', '.timer')):
            selected.append(name)
    selected += [DOMAIN + 'schema/' + name + '-v1.schema.json'
                 for name in ['prediction', 'reconciliation', 'projection']]
    for name in replace + selected:
        files[name] = blob(name)
    # Calendar and all existing non-ledger behavior stay at the accepted runtime bytes.
    for name in ['pipeline/calendar.mjs', 'lib/core-data.mjs', 'lib/valuation-math.mjs']:
        if files[DOMAIN + name] != blob(DOMAIN + name):
            raise ValueError('ledger dependency requires a separately scoped change: ' + name)
    changed = sorted(name for name in baseline if files[name] != baseline[name])
    if changed != sorted(replace):
        raise ValueError('unexpected pre-existing file change')
    imports = 0
    for name, data in files.items():
        if name.startswith('node_modules/') or not name.endswith(('.mjs', '.js', '.cjs')):
            continue
        for dep in re.findall(r'(?:from\s+|import\s*\()\s*[\'\"]([^\'\"]+)[\'\"]', data.decode()):
            if dep.startswith('.'):
                import posixpath
                target = posixpath.normpath(posixpath.join(str(PurePosixPath(name).parent), dep))
                if target not in files:
                    raise ValueError('missing relative import: ' + name + ' -> ' + target)
                imports += 1
    new_paths = sorted(set(files) - set(baseline))
    if not selected or any(not (name.startswith(DOMAIN + 'ledger/') or name in selected) for name in new_paths):
        raise ValueError('unexpected added path')
    for name in replace + selected:
        data = files[name]
        if re.search(rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\b(?:ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|AKIA[A-Z0-9]{16})', data):
            raise ValueError('secret signature; contents withheld')
    manifest = dict(original)
    manifest.update(sourceCommit=commit, productionApplied=False)
    manifest['o1Extension'] = {
        'purpose': 'OPS-11 ledger only; candidate pending review and native installation',
        'baseProgramBundleSha256': BASE_SHA, 'sourceCommit': commit,
        'baseManifestSha256': BASE_MANIFEST,
        'replacedPaths': changed, 'addedPaths': new_paths,
        'preserved': 'all other base bytes, dependency versions, research, calendar, renderer and publisher',
    }
    manifest['files'] = [{'path': name, 'bytes': len(data), 'sha256': sha(data)}
                         for name, data in sorted(files.items())]
    files['bundle-manifest.json'] = serialized(manifest)
    payload = args.out / 'payload'
    payload.mkdir()
    for name, data in files.items():
        path = payload / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    for name, target in links.items():
        path = payload / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
    archive_path = args.out / 'program.tar'
    with tarfile.open(archive_path, 'w', format=tarfile.PAX_FORMAT) as archive:
        for name in sorted(set(files) | set(links)):
            member = tarfile.TarInfo(name)
            member.uid = member.gid = member.mtime = 0
            if name in links:
                member.type = tarfile.SYMTYPE
                member.linkname = links[name]
                member.mode = 0o777
                archive.addfile(member)
            else:
                member.size = len(files[name])
                member.mode = 0o644
                archive.addfile(member, io.BytesIO(files[name]))
    bundle_sha = sha(archive_path.read_bytes())
    receipt = {'status': 'BUILT_PYTHON_STATIC_VALIDATION_ONLY', 'sourceCommit': commit,
               'baseBundleSha256': BASE_SHA, 'baseManifestSha256': BASE_MANIFEST,
               'bundleSha256': bundle_sha, 'bundleBytes': archive_path.stat().st_size,
               'manifestSha256': sha(files['bundle-manifest.json']),
               'files': len(manifest['files']), 'replacedPaths': changed, 'addedPaths': new_paths,
               'relativeImportsVerified': imports, 'nodeExecuted': False, 'productionChanged': False,
               'pending': ['external Node checks and fixture negatives', 'secret scan and independent review',
                           'native restore point', 'root gate ledger scope and exact allowlist',
                           'native unit verification, installation and acceptance']}
    (args.out / 'build-receipt.json').write_bytes(serialized(receipt))
    (args.out / 'approved-bundles-entry.json').write_bytes(serialized({
        'schema': 'imap.approved-program/v1', 'bundleSha256': [BASE_SHA, bundle_sha],
        'basis': 'OPS-11 proposal only; preserve all existing entries when appending reviewed candidate SHA',
    }))
    (args.out / 'bundle-manifest.json').write_bytes(files['bundle-manifest.json'])
    # The isolated QA directory tests these exact mixed-closure bytes, not moving HEAD.
    qa = args.out / 'qa'
    shutil.copytree(payload, qa, symlinks=True)
    fixture_roots = tuple(DOMAIN + 'research/' + name + '/' for name in
                          ['approvals', 'decisions', 'judgment', 'proposals', 'reviews'])
    qa_added = []
    for name in tracked:
        ledger_support = name.startswith(DOMAIN + 'ledger/') and ('.test.mjs' in name or 'fixture' in name or 'proof' in name or name.endswith('deny-network.py'))
        # ledger/fixtures.mjs imports ../test/core-fixtures.mjs and reads its JSON fixtures.
        # coreFixture copies the approval graph into a synthetic repository. The live
        # bundle intentionally omits retired approvals, proposals and review evidence.
        # Add only missing research fixtures; never replace any candidate runtime byte.
        research_support = name.startswith(fixture_roots) and name not in files
        if ledger_support or name.startswith(DOMAIN + 'test/') or research_support:
            data = blob(name)
            if name in files:
                if data != files[name]:
                    raise ValueError('QA support would replace runtime bytes: ' + name)
                continue
            path = qa / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            qa_added.append({'path': name, 'sha256': sha(data), 'bytes': len(data)})
    review_fixture = 'docs/specs/imap/reviews/2026-10-09-p2-claude-review.md'
    (qa / review_fixture).parent.mkdir(parents=True, exist_ok=True)
    (qa / review_fixture).write_bytes(blob(review_fixture))
    qa_added.append({'path': review_fixture, 'sha256': sha(blob(review_fixture)),
                     'bytes': len(blob(review_fixture))})
    for row in manifest['files']:
        if sha((qa / row['path']).read_bytes()) != row['sha256']:
            raise ValueError('QA runtime drift after fixture preparation')
    (args.out / 'qa-support-receipt.json').write_bytes(serialized({
        'status': 'QA_SUPPORT_PREPARED_NOT_TESTED', 'sourceCommit': commit,
        'candidateSha256': bundle_sha, 'runtimeManifestFilesVerified': len(manifest['files']),
        'additionalFiles': qa_added, 'nodeExecuted': False, 'productionChanged': False,
    }))
    (args.out / 'qa-command.txt').write_text(
        'node --test --test-isolation=none ' + ' '.join('"' + str(qa / (DOMAIN + 'ledger/' + name)) + '"'
        for name in ['ledger.test.mjs', 'activation.test.mjs', 'projection.test.mjs']) + '\n')
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
