"""Closed candidate verification; no generic tar extraction or live entrypoints."""
import io
import json
import os
from pathlib import Path, PurePosixPath
import stat
import tarfile

LINKS = {'node_modules/.bin/playwright': '../playwright/cli.js',
         'node_modules/.bin/playwright-core': '../playwright-core/cli.js'}


def safe_name(name):
    p = PurePosixPath(name)
    return bool(name) and not p.is_absolute() and str(p) == name and not set(p.parts) & {'', '.', '..'}


def archive(raw):
    require(len(raw) <= 128 * 1024**2 and sha(raw) == NEW, 'candidate_tar_sha')
    files, links, seen = {}, {}, set()
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as tar:
        members = tar.getmembers()
        require(len(members) == NEW_FILES + 3 and sum(m.size for m in members) < 256 * 1024**2, 'tar_limits')
        for member in members:
            require(safe_name(member.name) and member.name not in seen, 'tar_path')
            seen.add(member.name)
            if member.isfile():
                require(member.mode == 0o644, 'tar_file_mode')
                files[member.name] = tar.extractfile(member).read()
            else:
                require(member.issym() and LINKS.get(member.name) == member.linkname, 'tar_type')
                links[member.name] = member.linkname
    require(links == LINKS and sha(files['bundle-manifest.json']) == MANIFEST, 'tar_manifest_links')
    manifest = json.loads(files['bundle-manifest.json'])
    rows = manifest['files']
    require(manifest['schema'] == 'imap.deployment-bundle/v1'
            and manifest['sourceCommit'] == SOURCE_COMMIT and len(rows) == NEW_FILES, 'manifest_identity')
    names = set()
    for row in rows:
        name = row['path']
        require(safe_name(name) and name not in names and name != 'bundle-manifest.json', 'manifest_path')
        require(name in files and len(files[name]) == row['bytes'] and sha(files[name]) == row['sha256'], 'manifest_file')
        names.add(name)
    require(set(files) == names | {'bundle-manifest.json'}, 'tar_closure')
    return files, links, manifest


def tree(root, manifest_sha, count, *, owner=0):
    root = Path(root)
    meta = root.lstat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == owner
            and stat.S_IMODE(meta.st_mode) == 0o755, 'release_root')
    raw = read(root / 'bundle-manifest.json')
    require(sha(raw) == manifest_sha, 'release_manifest_sha')
    rows = json.loads(raw)['files']
    require(len(rows) == count and len({r['path'] for r in rows}) == count, 'release_manifest_count')
    wanted = {row['path']: row for row in rows}
    require(all(safe_name(name) for name in wanted) and 'bundle-manifest.json' not in wanted, 'release_manifest_path')
    directories = {str(p) for name in set(wanted) | set(LINKS) for p in PurePosixPath(name).parents if str(p) != '.'}
    found, actual_dirs, links = set(), set(), {}
    for path in root.rglob('*'):
        check_deadline()
        name = path.relative_to(root).as_posix()
        meta = path.lstat()
        require(meta.st_uid == owner, 'release_owner')
        if stat.S_ISDIR(meta.st_mode):
            require(stat.S_IMODE(meta.st_mode) == 0o755, 'release_directory_mode')
            actual_dirs.add(name)
        elif stat.S_ISLNK(meta.st_mode):
            require(LINKS.get(name) == os.readlink(path), 'release_link')
            links[name] = os.readlink(path)
        else:
            require(stat.S_ISREG(meta.st_mode) and stat.S_IMODE(meta.st_mode) == 0o644, 'release_file_mode')
            require(name in wanted or name == 'bundle-manifest.json', 'release_extra_file')
            data = read(path)
            if name in wanted:
                require(len(data) == wanted[name]['bytes'] and sha(data) == wanted[name]['sha256'], 'release_file_sha')
            found.add(name)
    require(found == set(wanted) | {'bundle-manifest.json'} and links == LINKS
            and actual_dirs == directories, 'release_closure')
    return json.loads(raw)


def materialize(raw, destination, *, owner=0):
    files, links, manifest = archive(raw)
    require(not destination.exists() and not destination.is_symlink(), 'candidate_exists')
    destination.mkdir(mode=0o755)
    for name, data in files.items():
        check_deadline()
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        with path.open('xb') as stream:
            stream.write(data)
        path.chmod(0o644)
    for name, target in links.items():
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        path.symlink_to(target)
    # Normalize only this new, closed tree; restrictive operator umasks are valid.
    for path in destination.rglob('*'):
        if path.is_dir() and not path.is_symlink():
            path.chmod(0o755)
    destination.chmod(0o755)
    tree(destination, MANIFEST, NEW_FILES, owner=owner)
    return manifest
