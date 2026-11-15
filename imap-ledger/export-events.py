#!/usr/bin/env python3
"""Offline, append-only incremental IMAP event export. No source writes or GitHub."""
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import uuid
from zoneinfo import ZoneInfo

KINDS = ('adoption', 'adoption-intent', 'adoption-link', 'prediction', 'reconciliation',
         'coverage', 'daily', 'failure', 'snapshot', 'outbox-completed', 'measurement')
NAME = re.compile(r'^[a-f0-9]{64}\.json$')
UNSAFE = re.compile(r'(?:api[_-]?key|(?:access[_-]?|refresh[_-]?|finmind[_-]?|host[_-]?)?token|private[_-]?key|credential|secret|password|passwd|authorization|cookie|金鑰|密碼|權杖|presenter[_-]?invite)|\.env(?:\b|\.)|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]+|AKIA[A-Z0-9]{16})|\bBearer\s+[A-Za-z0-9._-]+', re.I)


def require(condition, code):
    if not condition:
        raise RuntimeError(code)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def regular_bytes(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        require(stat.S_ISREG(os.fstat(fd).st_mode), 'source_not_regular')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            return stream.read()
    finally:
        os.close(fd)


def assert_nonsecret(raw):
    from urllib.parse import unquote
    text = raw.decode('utf-8')
    seen = set()
    def visit(value):
        if isinstance(value, str):
            if value in seen:
                return
            seen.add(value)
            for _ in range(4):
                require(not UNSAFE.search(value), 'secret_pattern')
                for token in re.findall(r'"(?:[^"\\]|\\.)*"', value):
                    try:
                        decoded = json.loads(token)
                    except ValueError:
                        continue
                    visit(decoded)
                decoded = unquote(value)
                if decoded == value:
                    break
                value = decoded
        elif isinstance(value, dict):
            for key, child in value.items():
                visit(key)
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(text)
    visit(json.loads(text))


def version(path):
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return None
    require(stat.S_ISDIR(meta.st_mode), 'source_directory_type')
    return (meta.st_dev, meta.st_ino, meta.st_mtime_ns, meta.st_ctime_ns)


def collect(ledger, data):
    require(not ((ledger / '.writer').exists() or (ledger / '.writer').is_symlink()), 'ledger_busy')
    records = {}
    groups = [(ledger / kind, kind, False) for kind in KINDS]
    groups += [(data / 'runs/ledger-adoptions', 'runs/ledger-adoptions', True),
               (data / 'runs/ledger-failures', 'runs/ledger-failures', True)]
    for directory, prefix, auxiliary in groups:
        require(not directory.is_symlink(), 'source_directory_type')
        if not directory.exists():
            continue
        version(directory)
        for path in sorted(directory.iterdir()):
            require(not path.name.startswith('.env'), 'secret_filename')
            if path.name.startswith('.'):
                continue
            require(NAME.fullmatch(path.name), 'unexpected_source_name')
            raw = regular_bytes(path)
            hashed = sha(raw)
            if not auxiliary or prefix == 'runs/ledger-failures':
                require(path.stem == hashed, 'source_hash_mismatch')
            assert_nonsecret(raw)
            target = prefix + '/' + hashed + '.json'
            row = {'path': target, 'sha256': hashed, 'bytes': len(raw)}
            if auxiliary:
                row['sourcePath'] = prefix + '/' + path.name
            if target in records:
                require(records[target][1] == raw, 'source_collision')
            records[target] = (row, raw)
    module = data / 'runs/ledger-module-failure.json'
    if module.exists() or module.is_symlink():
        raw = regular_bytes(module)
        assert_nonsecret(raw)
        hashed = sha(raw)
        target = 'runs/ledger-module-failure/' + hashed + '.json'
        records[target] = ({'path': target, 'sha256': hashed, 'bytes': len(raw),
                            'sourcePath': 'runs/ledger-module-failure.json'}, raw)
    require(not ((ledger / '.writer').exists() or (ledger / '.writer').is_symlink()), 'ledger_busy')
    return records


def export(ledger, data, output):
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(stat.S_IMODE(output.stat().st_mode) == 0o700 and not output.is_symlink(), 'export_root_permissions')
    fd = os.open(output / '.export.lock', os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        watched = [ledger, data / 'runs', data / 'runs/ledger-adoptions', data / 'runs/ledger-failures']
        before = [version(path) for path in watched]
        first = collect(ledger, data)
        done = set()
        for batch in sorted(output.glob('batch-*')):
            require(batch.is_dir() and not batch.is_symlink(), 'previous_batch_type')
            manifest_raw = regular_bytes(batch / 'manifest.json')
            receipt = json.loads(regular_bytes(batch / 'receipt.json'))
            require(sha(manifest_raw) == receipt['manifestSha256'], 'previous_manifest_drift')
            for row in json.loads(manifest_raw)['files']:
                require(row['path'] in first, 'source_event_disappeared')
                require(sha(regular_bytes(batch / 'events' / row['path'])) == row['sha256'], 'previous_export_drift')
                done.add(row['path'])
        now = datetime.now(ZoneInfo('Asia/Taipei'))
        pending = output / ('.pending-' + uuid.uuid4().hex)
        pending.mkdir(mode=0o700)
        rows = []
        for name, (row, raw) in sorted(first.items()):
            if name in done:
                continue
            target = pending / 'events' / name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with target.open('xb') as stream:
                stream.write(raw)
            target.chmod(0o600)
            require(sha(regular_bytes(target)) == row['sha256'], 'copy_hash')
            rows.append(row)
        (pending / 'events').mkdir(mode=0o700, exist_ok=True)
        second = collect(ledger, data)
        require(first == second and before == [version(path) for path in watched], 'source_changed_retry_after_writer')
        manifest_raw = (json.dumps({'schema': 'imap.ledger-export/v1', 'date': now.date().isoformat(), 'files': rows},
                                   ensure_ascii=False, indent=2) + '\n').encode()
        (pending / 'manifest.json').write_bytes(manifest_raw)
        receipt = {'status': 'EXPORTED_PENDING_P4_GITHUB_READBACK', 'at': now.isoformat(),
                   'eventCount': len(rows), 'bytes': sum(row['bytes'] for row in rows),
                   'manifestSha256': sha(manifest_raw), 'sourceStable': True,
                   'backupSuccessful': False, 'externalCalls': 0}
        (pending / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
        for name in ['manifest.json', 'receipt.json']:
            (pending / name).chmod(0o600)
        final = output / ('batch-' + now.strftime('%Y%m%dT%H%M%S%z') + '-' + uuid.uuid4().hex[:8])
        os.replace(pending, final)
        return {**receipt, 'directory': str(final)}
    finally:
        os.close(fd)


def main():
    # On boot or an overlapping invocation, let systemd retry after the daily job finishes.
    for unit in ['jcv-imap.service', 'jcv-imap-ledger.service']:
        pid = subprocess.check_output(['systemctl', 'show', unit, '--value', '--property=MainPID'], text=True).strip()
        require(pid in {'', '0'}, 'writer_active')
    finished = subprocess.check_output(['systemctl', 'show', 'jcv-imap-ledger.service', '--value',
                                        '--property=ExecMainExitTimestampMonotonic'], text=True).strip()
    require(finished.isdigit() and int(finished) > 0, 'daily_not_finished_this_boot')
    print(json.dumps(export(Path('/var/lib/jcv-imap/prediction-ledger'), Path('/var/lib/jcv-imap'),
                            Path('/var/lib/jcv-imap/ledger-exports')), ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(json.dumps({'status': 'STOP', 'reasonCode': str(error) if isinstance(error, RuntimeError) else 'export_io_or_parse_error'}))
        retry = {'writer_active', 'ledger_busy', 'source_changed_retry_after_writer', 'daily_not_finished_this_boot'}
        raise SystemExit(75 if isinstance(error, RuntimeError) and str(error) in retry else 1)
