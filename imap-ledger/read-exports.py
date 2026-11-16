#!/usr/bin/env python3
"""Fixed production reader, sent over SSH; never installed on production."""
import base64
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import urllib.request
from zoneinfo import ZoneInfo

ROOT = Path('/var/lib/jcv-imap/ledger-exports')
IDENTITY = {'instance/name': 'jcv-dev', 'project/project-id': 'jcv-dev-joyce-20260605',
            'instance/id': '6713727124463636319'}
BATCH = re.compile(r'batch-\d{8}T\d{6}\+0800-[a-f0-9]{8}')
MAX_BYTES = 128 * 1024 * 1024
MAX_FILE = 16 * 1024 * 1024
MAX_FILES = 10000


def require(value, code):
    if not value:
        raise RuntimeError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def decode(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, 'duplicate_json_key')
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique)


def identity():
    require(os.geteuid() == 0, 'root_required')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for suffix, expected in IDENTITY.items():
        request = urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/' + suffix,
                                         headers={'Metadata-Flavor': 'Google'})
        with opener.open(request, timeout=5) as response:
            require(response.read().decode() == expected, 'wrong_host')
    return IDENTITY


def window_budget(now=None):
    now = now or datetime.now(ZoneInfo('Asia/Taipei'))
    require(now.minute not in {4, 5, 6, 34, 35, 36}, 'watchdog_window')
    require(not (now.hour == 0 and 14 <= now.minute <= 17), 'export_window')
    # Stop before the next exclusion window, even for a large batch.
    seconds = now.hour * 3600 + now.minute * 60 + now.second + now.microsecond / 1e6
    starts = [h * 3600 + m * 60 for h in range(24) for m in [4, 34]] + [14 * 60]
    reserve = min((s - seconds) % 86400 for s in starts) - 5
    require(reserve >= 1, 'window_too_close')
    return int(min(80, reserve))


def guard(now=None):
    budget = window_budget(now)
    result = subprocess.run(['systemctl', 'show', 'jcv-imap-ledger-export.service', '--no-pager',
                             '--property=LoadState,ActiveState,SubState,MainPID,ControlPID,Job'],
                            capture_output=True, text=True, timeout=min(10, budget))
    values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    require(result.returncode == 0 and values.get('LoadState') == 'loaded', 'export_state_unknown')
    job = values.get('Job', '').split()
    require(values.get('ActiveState') in {'inactive', 'failed'}
            and values.get('SubState') != 'auto-restart'
            and values.get('MainPID') == '0' and values.get('ControlPID') == '0'
            and (not job or job[0] == '0'), 'export_active')
    # A slow state query must not authorize export reads using its earlier clock.
    return min(budget, window_budget(now))


def stamp(info):
    return [info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def snapshot(path, *, content=False, owner=None):
    """No symlink traversal or atime writes, including when enumerating directories."""
    files, versions = {}, {}
    total = 0
    def walk(parent, name, relative):
        nonlocal total
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOATIME
        fd = os.open(name, flags, dir_fd=parent)
        try:
            info = os.fstat(fd)
            directory = stat.S_ISDIR(info.st_mode)
            require(directory or stat.S_ISREG(info.st_mode), 'unexpected_file_type')
            require(stat.S_IMODE(info.st_mode) == (0o700 if directory else 0o600), 'private_mode_required')
            if owner is not None:
                require((info.st_uid, info.st_gid) == owner, 'export_owner_mismatch')
            versions[relative] = stamp(info)
            require(len(versions) <= MAX_FILES * 4, 'batch_entry_limit')
            if directory:
                for child in sorted(os.listdir(fd)):
                    require(re.fullmatch(r'[A-Za-z0-9_.+-]{1,200}', child), 'unsafe_filename')
                    walk(fd, child, relative + '/' + child if relative else child)
            else:
                require(info.st_size <= MAX_FILE, 'file_size_limit')
                total += info.st_size
                require(total <= MAX_BYTES, 'batch_size_limit')
                if content is True or (content and relative in content):
                    with os.fdopen(fd, 'rb', closefd=False) as stream:
                        raw = stream.read(MAX_FILE + 1)
                    require(len(raw) == info.st_size, 'source_changed')
                    files[relative] = raw
            require(stamp(os.fstat(fd)) == versions[relative], 'source_changed')
        finally:
            os.close(fd)
    walk(None, str(path), '')
    return files, versions


def root_names():
    fd = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NOATIME)
    try:
        info = os.fstat(fd)
        require((info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (998, 998, 0o700),
                'export_root_permissions')
        return sorted(os.listdir(fd))
    finally:
        os.close(fd)


def complete(versions):
    return ('manifest.json' in versions and 'receipt.json' in versions
            and not any(part.startswith('.') or part.endswith(('.tmp', '.partial', '~'))
                        for name in versions for part in name.split('/') if part))


def read_one(name, expected):
    require(BATCH.fullmatch(name), 'invalid_batch_name')
    files, before = snapshot(ROOT / name, content=True, owner=(998, 998))
    require(complete(before), 'batch_incomplete')
    require(sha(files['manifest.json']) == expected, 'manifest_changed')
    _, after = snapshot(ROOT / name, owner=(998, 998))
    require(before == after, 'source_changed')
    return {'batch': name, 'manifestSha256': expected,
            'files': {p: base64.b64encode(raw).decode() for p, raw in files.items()},
            'directories': [p for p, v in before.items() if p and stat.S_ISDIR(v[2])],
            'exportTreeBeforeSha256': sha(json.dumps(before, sort_keys=True).encode()),
            'exportTreeAfterSha256': sha(json.dumps(after, sort_keys=True).encode())}


def listing():
    rows, skipped = [], []
    for name in root_names():
        if name.startswith(('.pending-', '.partial-')):
            skipped.append({'batch': name, 'reason': 'batch_incomplete'})
            continue
        if not name.startswith('batch-'):
            continue
        require(BATCH.fullmatch(name), 'invalid_batch_name')
        try:
            files, before = snapshot(ROOT / name, content={'manifest.json', 'receipt.json'}, owner=(998, 998))
            if not complete(before):
                skipped.append({'batch': name, 'reason': 'batch_incomplete'})
                continue
            _, after = snapshot(ROOT / name, owner=(998, 998))
            if before != after:
                skipped.append({'batch': name, 'reason': 'source_changed'})
                continue
            rows.append({'batch': name, 'manifestSha256': sha(files['manifest.json'])})
        except FileNotFoundError:
            skipped.append({'batch': name, 'reason': 'source_changed'})
        except RuntimeError as error:
            if str(error) != 'source_changed':
                raise
            skipped.append({'batch': name, 'reason': 'source_changed'})
    return {'batches': rows, 'skipped': skipped}


def main():
    # Bound identity, enumeration, reading and JSON serialization together.
    signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(RuntimeError('read_deadline')))
    signal.alarm(90)
    host = identity()
    # Arm before systemctl, and never extend this deadline after that query.
    signal.alarm(window_budget())
    guard()
    root_names()
    require(len(sys.argv) in {2, 4}, 'invalid_arguments')
    if sys.argv[1:] == ['list']:
        data = listing()
    else:
        require(len(sys.argv) == 4 and sys.argv[1] == 'read', 'invalid_arguments')
        data = read_one(sys.argv[2], sys.argv[3])
    guard()
    print(json.dumps({'status': 'READ_ONLY', 'identity': host, 'productionChanged': False,
                      'readbackScope': 'export tree inode/mode/owner/size/mtime/ctime; O_NOATIME reads',
                      **data}))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        reason = str(error) if isinstance(error, RuntimeError) else type(error).__name__
        print(json.dumps({'status': 'STOP_READ_ONLY', 'productionChanged': False, 'reasonCode': reason}))
        raise SystemExit(75 if reason in {'watchdog_window', 'export_window', 'window_too_close',
                                         'export_active', 'batch_incomplete', 'source_changed', 'read_deadline'} else 2)
