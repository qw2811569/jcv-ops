#!/usr/bin/env python3
"""Verify the one approved immutable monitor archive; no tar extraction API."""
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import stat
import tarfile

TAR_SHA = 'f22e38ab7308a11ada603a58f006d8028a2d61992fb11af23e4ee782318e994f'
MANIFEST_SHA = 'bde444035e44aad56eeea9c9023ac1788b5a93a0155d492f0478641e88420c87'
COUNT = 564


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def valid_path(name):
    p = PurePosixPath(name)
    return bool(name) and not p.is_absolute() and p.as_posix() == name and all(x not in {'', '.', '..'} for x in p.parts)


def verify_archive(raw, check=None):
    require(len(raw) < 8_000_000 and sha(raw) == TAR_SHA, 'archive_sha')
    content, directories, members = {}, set(), set()
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as archive:
        for member in archive:
            if check:
                check()
            require(valid_path(member.name) and member.name not in members, 'archive_path')
            members.add(member.name)
            if member.isdir():
                require(member.mode == 0o555, 'archive_directory_mode')
                directories.add(member.name)
                continue
            require(member.isfile() and member.mode == 0o444, 'archive_type_mode')
            content[member.name] = archive.extractfile(member).read()
    require('manifest.json' in content and sha(content['manifest.json']) == MANIFEST_SHA, 'manifest_sha')
    manifest = json.loads(content['manifest.json'])
    require(manifest['schema'] == 'imap.monitor-package/v1' and len(manifest['files']) == COUNT, 'manifest_schema_count')
    seen = {'manifest.json'}
    for row in manifest['files']:
        if check:
            check()
        name = row['path']
        require(valid_path(name) and name not in seen and row['mode'] == '0444', 'manifest_path')
        seen.add(name)
        require(name in content and len(content[name]) == row['bytes'] and sha(content[name]) == row['sha256'], 'manifest_content')
    require(set(content) == seen, 'archive_closure')
    expected_directories = {str(p) for name in seen for p in PurePosixPath(name).parents if str(p) != '.'}
    require(directories == expected_directories, 'archive_directory_closure')
    return content


def verify_tree(root, check=None):
    if check:
        check()
    require(root.is_dir() and not root.is_symlink() and stat.S_IMODE(root.stat().st_mode) == 0o555, 'release_root')
    require(root.stat().st_uid == 0, 'release_root_owner')
    data = (root / 'manifest.json').read_bytes()
    require(sha(data) == MANIFEST_SHA, 'release_manifest')
    manifest = json.loads(data)
    expected = {r['path']: r for r in manifest['files']}
    require(len(expected) == COUNT and 'manifest.json' not in expected, 'release_count')
    found = set()
    for path in root.rglob('*'):
        if check:
            check()
        meta = path.lstat()
        require(meta.st_uid == 0 and not path.is_symlink(), 'release_owner_type')
        if path.is_dir():
            require(stat.S_IMODE(meta.st_mode) == 0o555, 'release_directory_mode')
            continue
        name = path.relative_to(root).as_posix()
        require(stat.S_ISREG(meta.st_mode) and stat.S_IMODE(meta.st_mode) == 0o444, 'release_file_mode')
        if name != 'manifest.json':
            require(name in expected, 'release_extra_file')
            row = expected[name]
            raw = path.read_bytes()
            require(len(raw) == row['bytes'] and sha(raw) == row['sha256'], 'release_file_sha')
        found.add(name)
    require(found == set(expected) | {'manifest.json'}, 'release_missing_file')
    return {'files': len(expected), 'manifestSha256': MANIFEST_SHA}


def unpack(raw, root, check=None):
    content = verify_archive(raw, check=check)
    require(not root.exists() and not root.is_symlink(), 'release_exists')
    root.mkdir(mode=0o755)
    for name, data in content.items():
        if check:
            check()
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        with path.open('xb') as stream:
            stream.write(data)
        path.chmod(0o444)
    for path in sorted(root.rglob('*'), reverse=True):
        if check:
            check()
        if path.is_dir():
            path.chmod(0o555)
    root.chmod(0o555)
    return verify_tree(root, check=check)
