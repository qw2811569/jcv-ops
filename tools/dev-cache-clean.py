#!/usr/bin/env python3
"""Expire explicitly listed development download caches; never traverse projects."""
import argparse
import datetime
import fcntl
import json
import os
import re
from pathlib import Path
import stat
import shutil
import subprocess
import sys
import time

BASE = Path(__file__).resolve().parent.parent
GIB = 1024 ** 3


def snapshot():
    result = {}
    for name in ("/", "/mnt/data"):
        s = os.statvfs(name)
        result[name] = {"availableBytes": s.f_bavail * s.f_frsize,
                        "totalBytes": s.f_blocks * s.f_frsize}
    return result


def open_files():
    """Include mmap'd files and working directories as well as open descriptors."""
    if os.geteuid() != 0:
        result = subprocess.run(
            ['sudo', '-n', '/usr/bin/python3', '-I', '-B', str(Path(__file__).resolve()),
             '--scan-open-files'], check=True, capture_output=True, text=True, timeout=30)
        value = json.loads(result.stdout)
        return {tuple(pair) for pair in value['inodes']}, set(value['paths'])
    inodes, paths = set(), set()
    uid = 1001
    for entry in Path('/proc').iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
            refs = [entry / x for x in ('cwd', 'root', 'exe')]
            refs.extend((entry / 'fd').iterdir())
            for ref in refs:
                try:
                    s = ref.stat()
                    inodes.add((s.st_dev, s.st_ino))
                    paths.add(os.readlink(ref).removesuffix(' (deleted)'))
                except FileNotFoundError:
                    pass
            for line in (entry / 'maps').read_text().splitlines():
                fields = line.split(maxsplit=5)
                if len(fields) == 6 and fields[5].startswith('/'):
                    paths.add(fields[5].removesuffix(' (deleted)'))
        except (FileNotFoundError, ProcessLookupError):
            continue
    return inodes, paths


def no_symlink_path(path):
    for item in (path, *path.parents):
        if item.is_symlink():
            raise ValueError(f'symlink cache path refused: {item}')


def expire(root, days, apply, active, now):
    root = Path(root)
    row = {'root': str(root), 'days': days, 'eligibleFiles': 0,
           'eligibleAllocatedBytes': 0, 'removedFiles': 0,
           'unlinkedAllocatedBytes': 0, 'skippedActive': 0}
    if not root.exists():
        return row
    no_symlink_path(root)
    inodes, paths = active
    # A running cache producer may open more files after the snapshot: leave its
    # entire cache intact for this run, even if some entries are old.
    if any(p == str(root) or p.startswith(str(root) + '/') for p in paths):
        row['skippedActive'] = 1
        return row
    cutoff = now - days * 86400
    root_dev = root.stat().st_dev
    for directory, children, files in os.walk(root, followlinks=False):
        children[:] = [n for n in children
                       if not (Path(directory) / n).is_symlink()
                       and (Path(directory) / n).stat().st_dev == root_dev]
        for name in files:
            path = Path(directory) / name
            try:
                s = path.lstat()
                if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid()
                        or s.st_dev != root_dev or s.st_nlink != 1
                        or max(s.st_atime, s.st_mtime, s.st_ctime) > cutoff):
                    continue
                if (s.st_dev, s.st_ino) in inodes or str(path) in paths:
                    row['skippedActive'] += 1
                    continue
                row['eligibleFiles'] += 1
                row['eligibleAllocatedBytes'] += s.st_blocks * 512
                if apply:
                    no_symlink_path(path.parent)
                    current = path.lstat()
                    if current != s:
                        continue
                    path.unlink()
                    row['removedFiles'] += 1
                    row['unlinkedAllocatedBytes'] += s.st_blocks * 512
            except FileNotFoundError:
                continue
    return row


def expire_nuget(root, days, apply, active, now):
    """An expanded package is one cache entry; never remove just some DLLs."""
    root = Path(root)
    result = {'root': str(root), 'days': days, 'eligiblePackages': 0,
              'removedPackages': 0, 'unlinkedAllocatedBytes': 0, 'versions': []}
    if not root.exists():
        return result
    no_symlink_path(root)
    inodes, paths = active
    if any(p == str(root) or p.startswith(str(root) + '/') for p in paths):
        result['skippedActive'] = True
        return result
    cutoff = now - days * 86400
    for package in root.iterdir():
        if package.is_symlink() or not package.is_dir():
            continue
        for version in package.iterdir():
            if version.is_symlink() or not version.is_dir():
                continue
            marker = version / '.nupkg.metadata'
            if not marker.is_file() or marker.is_symlink():
                continue
            size, eligible = 0, True
            for directory, dirs, files in os.walk(version, followlinks=False):
                for path in [Path(directory), *(Path(directory) / n for n in dirs + files)]:
                    s = path.lstat()
                    latest = max(s.st_mtime, s.st_ctime)
                    if stat.S_ISREG(s.st_mode):
                        latest = max(latest, s.st_atime)
                    if (stat.S_ISLNK(s.st_mode) or s.st_uid != os.getuid()
                            or latest > cutoff
                            or (s.st_dev, s.st_ino) in inodes or str(path) in paths
                            or (stat.S_ISREG(s.st_mode) and s.st_nlink != 1)):
                        eligible = False
                    if stat.S_ISREG(s.st_mode):
                        size += s.st_blocks * 512
                if not eligible:
                    break
            if not eligible:
                continue
            result['eligiblePackages'] += 1
            if apply:
                no_symlink_path(version)
                # Invalidate the completeness marker first, so interruption
                # makes the next restore reinstall instead of using a partial cache.
                marker.unlink()
                shutil.rmtree(version)
                result['removedPackages'] += 1
                result['unlinkedAllocatedBytes'] += size
                result['versions'].append(str(version.relative_to(root)))
    return result


def cold_move():
    if (not os.path.ismount('/mnt/data')
            or os.stat('/mnt/data').st_dev == os.stat('/').st_dev):
        print('REFUSED: /mnt/data is not a separate mounted filesystem', flush=True)
        return 75
    reserve = 20 * GIB
    available = snapshot()['/mnt/data']['availableBytes']
    if available < reserve:
        print(json.dumps({'status': 'REFUSED_LOW_DESTINATION_SPACE',
                          'availableBytes': available, 'reserveBytes': reserve}), flush=True)
        return 75
    script = '/home/chenkuichen/app/test/.tmp/tools/cold-move.sh'
    plan = subprocess.run(['bash', script, '--scan-p1-tmp'],
                          check=True, capture_output=True, text=True, timeout=180)
    blocked = False
    for line in plan.stdout.splitlines():
        if not line.startswith('WOULD-MOVE '):
            continue
        match = re.fullmatch(r'WOULD-MOVE [0-9]+h (/home/chenkuichen/app/test/\.tmp/[^\n]+) -> (.+)', line)
        if not match or match[2] != '/mnt/data/cold' + match[1]:
            raise ValueError('unrecognized cold move plan; no copy attempted')
        source = match[1]
        size = subprocess.run(['du', '-sx', '-B', '1', '--apparent-size', source],
                              check=True, capture_output=True, text=True)
        # Whole-source size is conservative when a partial destination exists.
        required = int(size.stdout.split()[0]) + 16 * 1024 ** 2
        available = snapshot()['/mnt/data']['availableBytes']
        if available - required < reserve:
            print(json.dumps({'status': 'REFUSED_INSUFFICIENT_COPY_HEADROOM',
                              'source': source, 'requiredBytes': required,
                              'availableBytes': available, 'reserveBytes': reserve}), flush=True)
            blocked = True
            continue
        with subprocess.Popen(['bash', script, '--apply', source], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True) as child:
            failed = False
            for output in child.stdout:
                print(output, end='', flush=True)
                if output.startswith('FAIL ') or 'No space left on device' in output:
                    failed = True
            status = child.wait()
        if status or failed:
            return status or 1
    return 75 if blocked else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--cold-move', action='store_true')
    parser.add_argument('--scan-open-files', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.scan_open_files:
        if os.geteuid() != 0:
            parser.error('open-file inspection requires root')
        inodes, paths = open_files()
        print(json.dumps({'inodes': sorted(inodes), 'paths': sorted(paths)}))
        return 0
    state = BASE / 'evidence/dev-cache-clean'
    state.mkdir(parents=True, exist_ok=True)
    with (state / 'run.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('SKIP: another cache cleanup or cold move is running')
            return 0
        if args.cold_move:
            return cold_move()
        policy = json.loads((BASE / 'dev-cache-policy.json').read_text())
        before = snapshot()
        report = {'at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                  'mode': 'apply' if args.apply else 'dry-run', 'before': before}
        active = open_files()
        report['caches'] = [expire(p['root'], p['days'], args.apply, active, time.time())
                            for p in policy['caches']]
        report['packageCaches'] = [expire_nuget(p['root'], p['days'], args.apply, active, time.time())
                                   for p in policy.get('nugetPackageCaches', [])]
        report['after'] = snapshot()
        report['availableDeltaBytes'] = {
            p: report['after'][p]['availableBytes'] - before[p]['availableBytes']
            for p in before}
        report['capacityAlerts'] = [
            p for p in before
            if report['after'][p]['availableBytes'] < policy['reserveGiB'][p] * GIB]
        target = state / ('latest-apply.json' if args.apply else 'latest-dry-run.json')
        temporary = target.with_suffix('.new')
        temporary.write_text(json.dumps(report, indent=2) + '\n')
        os.replace(temporary, target)
        summary = dict(report)
        summary['packageCaches'] = [{k: v for k, v in row.items() if k != 'versions'}
                                    for row in report['packageCaches']]
        print(json.dumps(summary), flush=True)
        # Non-zero is visible in systemctl --failed, rather than a silent green
        # timer when the data disk cannot accept the next cold-data move.
        return 2 if report['capacityAlerts'] else 0


if __name__ == '__main__':
    sys.exit(main())
