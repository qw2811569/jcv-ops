#!/usr/bin/env python3
"""Owner-only staging: stdin is the exact candidate tar; no publisher execution."""
import argparse
import ast
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tarfile
import tempfile
import fcntl
import subprocess
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

CANDIDATE = '51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0'
MANIFEST = 'b3e8838425542c544a6f36751aa37ef8f57d7d5feb295c4c876b28c0f61df677'
BASE = '7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291'
DOMAIN = 'lecture/新手投資講座/industry-map/'
ROOT = Path('/opt/jcv-imap')
DATA = Path('/var/lib/jcv-imap')


class WindowWait(RuntimeError):
    """No staging writes occurred; wait instead of withdrawing."""


def window_now():
    now = datetime.now(ZoneInfo('Asia/Taipei'))
    if now >= datetime(2026, 11, 16, 15, 0, tzinfo=ZoneInfo('Asia/Taipei')):
        raise WindowWait('window_expired')
    if now.minute in {4, 5, 6, 34, 35, 36}:
        raise WindowWait('watchdog_window')
    return now


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


def data_bytes(path):
    relative = path.relative_to(DATA)
    require(relative.parts and '..' not in relative.parts, 'data_path_invalid')
    directory = os.open(DATA, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in relative.parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(relative.parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, 'rb') as stream:
            require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), 'data_file_not_regular')
            return stream.read()
    finally:
        os.close(directory)


def counter_state():
    return {name: sha(data_bytes(DATA / 'state' / name))
            for name in ['finmind-calls.json', 'finmind-quota.json']}


def atomic(path, data, mode):
    fd, name = tempfile.mkstemp(prefix='.ops11-', dir=path.parent)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(name, mode)
    os.chown(name, 0, 0)
    os.replace(name, path)


def main():
    import sys
    parser = argparse.ArgumentParser()
    parser.add_argument('--restore-point', type=Path, required=True)
    args = parser.parse_args()
    require(os.geteuid() == 0, 'root_required')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for suffix, expected in [('instance/name', 'jcv-dev'), ('project/project-id', 'jcv-dev-joyce-20260605'),
                             ('instance/id', '6713727124463636319')]:
        req = urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/' + suffix,
                                     headers={'Metadata-Flavor': 'Google'})
        require(opener.open(req, timeout=5).read().decode() == expected, 'wrong_host')
    window_now()
    # Both FDs remain held until this process exits; no lock path is removed/replaced.
    lock_fds = []
    for path in [ROOT / '.deployment.lock', Path('/var/lib/jcv-imap/state/run.lock')]:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        lock_fds.append(fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    for unit in ['jcv-imap.service', 'jcv-imap-watchdog.service']:
        for prop in ['MainPID', 'ControlPID']:
            result = subprocess.check_output(['systemctl', 'show', unit, '--value', '--property=' + prop], text=True).strip()
            require(result in {'', '0'}, 'writer_active')
    point = args.restore_point.resolve(strict=True)
    require(point.parent == ROOT / 'backups' and point.name.startswith('ops11-')
            and point.stat().st_uid == 0 and stat.S_IMODE(point.stat().st_mode) == 0o700, 'restore_point')
    receipt = json.loads((point / 'receipt.json').read_bytes())
    require(receipt['previousBundleSha256'] == BASE and not receipt['runtimeChanged'], 'restore_point_baseline')
    require((ROOT / 'current').resolve() == ROOT / 'releases' / BASE, 'current_changed')
    baseline_manifest_raw = (point / 'program/bundle-manifest.json').read_bytes()
    require((ROOT / 'current/bundle-manifest.json').read_bytes() == baseline_manifest_raw, 'current_manifest_changed')
    for row in json.loads(baseline_manifest_raw)['files']:
        require(sha((ROOT / 'current' / row['path']).read_bytes()) == row['sha256'], 'current_program_inplace_drift')
    node_version = subprocess.check_output([str(ROOT / 'runtime/bin/node'), '--version'], text=True, timeout=15).strip()
    require(re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+', node_version)
            and int(node_version[1:].split('.')[0]) >= 22, 'native_node_version')
    systemd_version = subprocess.check_output(['systemd-analyze', '--version'], text=True, timeout=15).splitlines()[0]
    counters = counter_state()
    native = {'nodeVersion': node_version, 'systemdVersion': systemd_version,
              'finmindEnvironmentPathExists': Path('/etc/jcv-imap.env').exists(),
              'counterHashesBeforeStage': counters, 'freeBytes': shutil.disk_usage(ROOT).free}
    require(native['freeBytes'] >= 2 * 1024**3, 'disk_reserve')
    data = sys.stdin.buffer.read(128 * 1024**2 + 1)
    require(len(data) <= 128 * 1024**2 and sha(data) == CANDIDATE, 'archive_sha_or_size')
    files, links, seen = {}, {}, set()
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as archive:
        members = archive.getmembers()
        require(len(members) <= 10000 and sum(member.size for member in members) <= 256 * 1024**2, 'archive_limits')
        for member in members:
            name = member.name
            require(name not in seen and not PurePosixPath(name).is_absolute()
                    and '..' not in PurePosixPath(name).parts, 'archive_path')
            seen.add(name)
            if member.isfile():
                files[name] = archive.extractfile(member).read()
            elif member.issym() and (name, member.linkname) in {
                ('node_modules/.bin/playwright', '../playwright/cli.js'),
                ('node_modules/.bin/playwright-core', '../playwright-core/cli.js')}:
                links[name] = member.linkname
            else:
                raise RuntimeError('archive_type')
    require(sha(files['bundle-manifest.json']) == MANIFEST, 'manifest_sha')
    manifest = json.loads(files['bundle-manifest.json'])
    require(manifest['sourceCommit'] == '43303490175a6f33727d6f8b886aea42bc1aef63'
            and len(manifest['files']) == 1385, 'source_or_count')
    rows = manifest['files']
    require(len({row['path'] for row in rows}) == len(rows)
            and set(files) == {row['path'] for row in rows} | {'bundle-manifest.json'}, 'closure')
    for row in rows:
        require(len(files[row['path']]) == row['bytes'] and sha(files[row['path']]) == row['sha256'], 'file_hash')
    old_manifest = json.loads((point / 'program/bundle-manifest.json').read_bytes())
    changed = {row['path'] for row in old_manifest['files'] if row['sha256'] != sha(files[row['path']])}
    require(changed == {DOMAIN + 'pipeline/run-live.mjs', DOMAIN + 'lib/snapshot-validation.mjs'}, 'unrelated_code_change')
    # Preserve the actual helper bytes; add only exact ledger paths, not a directory-wide capability.
    helper = ROOT / 'bin/imap-admin'
    original_helper = (point / 'files/opt/jcv-imap/bin/imap-admin').read_bytes()
    approved_path = ROOT / 'approved-bundles.json'
    original_approved = (point / 'files/opt/jcv-imap/approved-bundles.json').read_bytes()
    require(helper.read_bytes() == original_helper and approved_path.read_bytes() == original_approved, 'root_control_drift')
    names = sorted(row['path'] for row in rows if row['path'].startswith(DOMAIN + 'ledger/'))
    anchor = b'def bundle_path(name):\n'
    require(original_helper.count(anchor) == 1, 'root_gate_shape_needs_review')
    # Sort spelling for reproducible patch bytes.
    addition = (' if name in ' + repr(tuple(names)) + ': return True\n').encode()
    patched = original_helper.replace(anchor, anchor + addition, 1)
    tree = ast.parse(patched)
    require(any(isinstance(node, ast.FunctionDef) and node.name == 'verify_manifest' for node in tree.body),
            'native_root_gate_api_needs_review')
    require(any(isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
                and isinstance(node.test.left, ast.Name) and node.test.left.id == '__name__'
                and len(node.test.ops) == 1 and isinstance(node.test.ops[0], ast.Eq)
                and len(node.test.comparators) == 1 and isinstance(node.test.comparators[0], ast.Constant)
                and node.test.comparators[0].value == '__main__' for node in tree.body)
            and not any(isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) for node in tree.body),
            'native_root_gate_import_shape_needs_review')
    approved = json.loads(original_approved)
    require(approved['schema'] == 'imap.approved-program/v1' and BASE in approved['bundleSha256'], 'approved_shape')
    require(CANDIDATE not in approved['bundleSha256'], 'candidate_already_pinned_inspect_receipt')
    approved['bundleSha256'].append(CANDIDATE)
    approved_bytes = (json.dumps(approved, ensure_ascii=False, indent=2) + '\n').encode()
    # All validations above happen before any change to the root controls.
    candidate = ROOT / 'releases' / CANDIDATE
    accepted = ROOT / 'accepted' / CANDIDATE
    require(not candidate.exists() and not candidate.is_symlink(), 'candidate_exists_inspect_before_reusing')
    require(not accepted.exists() and not accepted.is_symlink(), 'accepted_exists_inspect_receipt')
    stage = Path(tempfile.mkdtemp(prefix='ops11-', dir=ROOT / 'incoming'))
    try:
        for name, contents in files.items():
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            target.write_bytes(contents)
            target.chmod(0o644)
        for name, target in links.items():
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            path.symlink_to(target)
        stage.chmod(0o755)
        namespace = {'__name__': 'ops11_existing_root_gate', '__file__': str(helper)}
        exec(compile(patched, str(helper), 'exec'), namespace)
        require('verify_manifest' in namespace, 'native_root_gate_api_needs_review')
        namespace['verify_manifest'](stage)
        os.replace(stage, candidate)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    accepted.mkdir(mode=0o700, exist_ok=False)
    (accepted / 'bundle.tar').write_bytes(data)
    (accepted / 'bundle.tar').chmod(0o600)
    atomic(helper, patched, stat.S_IMODE(helper.stat().st_mode))
    atomic(approved_path, approved_bytes, stat.S_IMODE(approved_path.stat().st_mode))
    result = {'status': 'STAGED_PINNED_NOT_ACTIVATED', 'candidate': CANDIDATE,
              'manifestSha256': MANIFEST, 'helperSha256': sha(patched),
              'approvedSha256': sha(approved_bytes), 'currentUnchanged': os.readlink(ROOT / 'current'),
              'rootGateAddedPaths': names, 'nativeReadback': native}
    (point / 'staged.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    (point / 'staged.json').chmod(0o600)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def cli():
    try:
        main()
    except WindowWait as error:
        print(json.dumps({'status': 'WAIT_WINDOW', 'reasonCode': str(error),
                          'retryable': str(error) == 'watchdog_window', 'withdrawalRequired': False}))
        return 75
    return 0


if __name__ == '__main__':
    raise SystemExit(cli())
