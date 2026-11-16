#!/usr/bin/env python3
"""Development-only, private atomic inbox for OPS-11 export batches."""
import argparse
import base64
import ctypes
from datetime import date, datetime, timezone
import fcntl
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import signal
import stat
import subprocess
import sys
import uuid

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
INBOX = Path('/home/chenkuichen/.local/share/jcv-imap-ledger-inbox')
PROFILE = Path('/home/chenkuichen/.config/jcv-development')
spec = importlib.util.spec_from_file_location('ops19_reader', HERE / 'read-exports.py')
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)
require, sha, decode = reader.require, reader.sha, reader.decode
EVENT = re.compile(r'(?:[a-z][a-z0-9-]*/){1,3}[a-f0-9]{64}\.json')


class IncompleteBatch(RuntimeError):
    pass


def rename_new(source, destination):
    # Linux renameat2 prevents even a concurrent empty directory being replaced.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(destination), 1) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and info.st_mode & 0o777 == 0o700, 'private_directory_required')


def write(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def record(path, value):
    write(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode())


def shared_check(directory):
    pattern = r'revision (\d+)；state SHA256：([a-f0-9]{64})'
    before = re.search(pattern, (PROFILE / 'AI_CONTEXT.md').read_text()).groups()
    result = subprocess.run(['/usr/bin/python3', str(PROFILE / 'shared-context.py'), 'check'],
                            capture_output=True, timeout=60)
    write(directory / 'shared-check-stdout.txt', result.stdout)
    write(directory / 'shared-check-stderr.txt', result.stderr)
    value = decode(result.stdout) if result.returncode == 0 else {}
    after = re.search(pattern, (PROFILE / 'AI_CONTEXT.md').read_text()).groups()
    require(result.returncode == 0 and value.get('status') == 'PASS' and before == after
            and (str(value.get('revision')), value.get('stateSha256')) == after, 'shared_context_check_failed')
    return value


class Transport:
    def __init__(self, directory, receipt):
        self.directory, self.receipt = directory, receipt
        self.source = (HERE / 'read-exports.py').read_bytes()

    def __call__(self, action, batch=None, expected=None):
        args = [action] if action == 'list' else [action, batch, expected]
        wrapper = ('import base64,sys\nsys.argv=' + repr(['ops19-reader'] + args) + '\n'
                   'exec(compile(base64.b64decode(' + repr(base64.b64encode(self.source).decode())
                   + '),"<ops19-read-exports>","exec"))')
        argv = ['ssh', '-F', '/dev/null', '-i', '/home/chenkuichen/.ssh/google_compute_engine',
                '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
                '-o', 'HostKeyAlias=compute.6713727124463636319',
                '-o', 'UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts',
                '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=15',
                '-o', 'ClearAllForwardings=yes', 'chenkuichen@34.80.207.76',
                'sudo -n /usr/bin/python3 -I -B -c ' + shlex.quote(wrapper)]
        number = len(self.receipt['transport'])
        out, err = f'{number:04d}-stdout.txt', f'{number:04d}-stderr.txt'
        row = {'action': action, 'batch': batch, 'sourceSha256': sha(self.source),
               'stdoutFile': out, 'stderrFile': err, 'exitCode': None}
        self.receipt['transport'].append(row)
        # Files receive SSH output directly so an interrupted client retains evidence.
        with os.fdopen(os.open(self.directory / out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stdout, \
             os.fdopen(os.open(self.directory / err, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stderr:
            child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                     start_new_session=True)
            try:
                row['exitCode'] = child.wait(timeout=105)
            except BaseException:
                child.kill()
                child.wait()
                raise
            finally:
                stdout.flush()
                stderr.flush()
                row['stdoutSha256'] = sha((self.directory / out).read_bytes())
                row['stderrSha256'] = sha((self.directory / err).read_bytes())
        value = decode((self.directory / out).read_bytes())
        if (row['exitCode'] == 75 and action == 'read' and value.get('status') == 'STOP_READ_ONLY'
                and value.get('reasonCode') in {'batch_incomplete', 'source_changed'}):
            raise IncompleteBatch(value['reasonCode'])
        require(row['exitCode'] == 0, 'remote_read_failed')
        require(value.get('status') == 'READ_ONLY' and value.get('productionChanged') is False
                and value.get('identity') == reader.IDENTITY, 'remote_readback_invalid')
        row['productionChanged'] = False
        row['readbackScope'] = value.get('readbackScope')
        if action == 'read':
            require(value.get('batch') == batch and value.get('manifestSha256') == expected
                    and value.get('exportTreeBeforeSha256') == value.get('exportTreeAfterSha256')
                    and re.fullmatch('[a-f0-9]{64}', value.get('exportTreeBeforeSha256', '')),
                    'remote_snapshot_changed')
            row['exportTreeBeforeSha256'] = value['exportTreeBeforeSha256']
            row['exportTreeAfterSha256'] = value['exportTreeAfterSha256']
        return value


def validate(files, directories, expected):
    require({'manifest.json', 'receipt.json'} <= files.keys(), 'batch_incomplete')
    raw = files['manifest.json']
    require(sha(raw) == expected, 'manifest_sha_mismatch')
    manifest = decode(raw)
    require(manifest.get('schema') == 'imap.ledger-export/v1', 'manifest_schema')
    date.fromisoformat(manifest['date'])
    rows = manifest.get('files')
    require(isinstance(rows, list) and len(rows) <= reader.MAX_FILES, 'manifest_files')
    wanted, total = {'manifest.json', 'receipt.json'}, 0
    for row in rows:
        name, hashed, size = row.get('path'), row.get('sha256'), row.get('bytes')
        require(isinstance(name, str) and EVENT.fullmatch(name), 'manifest_path')
        require(re.fullmatch('[a-f0-9]{64}', hashed or '') and Path(name).stem == hashed, 'event_name_hash')
        require(type(size) is int and 0 <= size <= reader.MAX_FILE, 'manifest_bytes')
        path = 'events/' + name
        require(path not in wanted, 'manifest_duplicate_path')
        wanted.add(path)
        require(path in files and len(files[path]) == size and sha(files[path]) == hashed, 'event_hash_or_bytes')
        total += size
    require(set(files) == wanted, 'unexpected_files')
    required_dirs = {'events'}
    for name in wanted:
        required_dirs.update(str(p) for p in PurePosixPath(name).parents if str(p) != '.')
    require(set(directories) == required_dirs and len(directories) == len(required_dirs), 'unexpected_directories')
    receipt = decode(files['receipt.json'])
    require(receipt.get('manifestSha256') == expected and receipt.get('eventCount') == len(rows)
            and receipt.get('bytes') == total and receipt.get('sourceStable') is True, 'producer_receipt_mismatch')
    return {'eventCount': len(rows), 'bytes': total}


def receive(inbox, evidence, name, expected, payload):
    require(reader.BATCH.fullmatch(name) and re.fullmatch('[a-f0-9]{64}', expected), 'invalid_batch_record')
    partial, final = inbox / ('.partial-' + name), inbox / name
    # A prior SIGKILL/power loss leaves only an invisible candidate; preserve it.
    if partial.exists() or partial.is_symlink():
        require(partial.is_dir() and not partial.is_symlink(), 'partial_path_invalid')
        rename_new(partial, evidence / ('interrupted-' + name))
    partial.mkdir(mode=0o700)
    try:
        encoded = payload['files']
        require(isinstance(encoded, dict) and len(encoded) <= reader.MAX_FILES + 2, 'payload_files')
        total = 0
        for path, value in encoded.items():
            require(path in {'manifest.json', 'receipt.json'} or
                    (path.startswith('events/') and EVENT.fullmatch(path[len('events/'):])), 'unsafe_payload_path')
            require(isinstance(value, str) and len(value) <= (reader.MAX_FILE + 2) // 3 * 4, 'payload_size')
            raw = base64.b64decode(value, validate=True)
            total += len(raw)
            require(total <= reader.MAX_BYTES, 'batch_size_limit')
            target = partial / path
            for parent in reversed(target.parent.relative_to(partial).parents):
                if str(parent) != '.':
                    private_directory(partial / parent)
            private_directory(target.parent)
            write(target, raw)
        # Empty batches still contain their producer's empty events directory.
        private_directory(partial / 'events')
        files, versions = reader.snapshot(partial, content=True)
        facts = validate(files, payload['directories'], expected)
        if final.exists() or final.is_symlink():
            old, old_versions = reader.snapshot(final, content=True)
            _, old_after = reader.snapshot(final)
            require(old_versions == old_after, 'existing_batch_changed')
            same_dirs = {p for p, v in old_versions.items() if stat.S_ISDIR(v[2])}
            new_dirs = {p for p, v in versions.items() if stat.S_ISDIR(v[2])}
            record(evidence / ('existing-' + name + '.json'),
                   {p: {'sha256': sha(raw), 'bytes': len(raw)} for p, raw in old.items()})
            require(old == files and same_dirs == new_dirs, 'same_name_different_bytes')
            rename_new(partial, evidence / ('duplicate-' + name))
            return {'batch': name, 'manifestSha256': expected, 'reason': 'identical', **facts}, 'skipped'
        # All files are fsynced; sync nested directories before exposing the batch.
        for path in sorted((p for p in partial.rglob('*') if p.is_dir()), reverse=True):
            sync_directory(path)
        sync_directory(partial)
        rename_new(partial, final)
        sync_directory(inbox)
        return {'batch': name, 'manifestSha256': expected, **facts}, 'received'
    except BaseException:
        if partial.exists():
            rename_new(partial, evidence / ('rejected-' + name))
        raise


def pull(inbox, directory, transport, receipt, dry_run=False):
    listing = transport('list')
    rows = listing['batches']
    require(isinstance(rows, list) and len(rows) <= reader.MAX_FILES, 'batch_list_limit')
    seen = set()
    for row in rows:
        name, expected = row['batch'], row['manifestSha256']
        require(isinstance(name, str) and reader.BATCH.fullmatch(name) and name not in seen
                and re.fullmatch('[a-f0-9]{64}', expected or ''), 'invalid_batch_record')
        seen.add(name)
    receipt['listed'] = rows
    receipt['skipped'].extend(listing.get('skipped', []))
    if dry_run:
        return
    private_directory(inbox)
    fd = os.open(inbox / '.pull.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for row in rows:
            name, expected = row['batch'], row['manifestSha256']
            try:
                payload = transport('read', name, expected)
                facts, kind = receive(inbox, directory, name, expected, payload)
                receipt[kind].append(facts)
            except IncompleteBatch as error:
                receipt['skipped'].append({**row, 'reason': reason(error)})
            except Exception as error:
                receipt['rejected'].append({**row, 'reason': reason(error)})
        require(not receipt['rejected'], 'batches_rejected')
    finally:
        os.close(fd)


def reason(error):
    value = str(error)
    return value if isinstance(error, RuntimeError) and re.fullmatch('[a-z0-9_]{1,100}', value) else type(error).__name__


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true', help='list completed batches without downloading events')
    args = parser.parse_args(argv)
    os.umask(0o077)
    directory = REPO / '.tmp/ops-ledger-inbox-receipts' / (
        datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    private_directory(directory)
    receipt = {'schema': 'imap.ledger-inbox-receipt/v1', 'directory': str(directory),
               'dryRun': args.dry_run, 'transport': [], 'received': [], 'skipped': [], 'rejected': []}
    record(directory / 'started.json', {'status': 'STARTED', 'dryRun': args.dry_run})
    def interrupted(*_):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM, interrupted)
    code = 2
    try:
        require(os.uname().nodename.split('.')[0] == 'jcv-code-dev', 'development_host_required')
        receipt['sharedContext'] = shared_check(directory)
        pull(INBOX, directory, Transport(directory, receipt), receipt, args.dry_run)
        receipt['status'] = 'LISTED' if args.dry_run else 'VERIFIED'
        code = 0
    except (Exception, KeyboardInterrupt) as error:
        receipt.update(status='STOP', reasonCode=reason(error))
    finally:
        receipt['exitCode'] = code
        calls = receipt['transport']
        receipt['productionChanged'] = (False if calls and all(r.get('productionChanged') is False for r in calls) else None)
        record(directory / 'transport.json', receipt)
        print(json.dumps({'status': receipt.get('status'), 'exitCode': code, 'directory': str(directory),
                          'received': len(receipt['received']), 'skipped': len(receipt['skipped']),
                          'rejected': len(receipt['rejected']), 'productionChanged': receipt['productionChanged']}))
    return code


if __name__ == '__main__':
    sys.exit(main())
