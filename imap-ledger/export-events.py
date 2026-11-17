#!/usr/bin/env python3
"""Offline, append-only incremental IMAP event export. No source writes or GitHub."""
from datetime import datetime, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import uuid
from zoneinfo import ZoneInfo

KINDS = ('adoption', 'adoption-intent', 'adoption-link', 'prediction', 'reconciliation',
         'coverage', 'daily', 'failure', 'snapshot', 'outbox-completed', 'measurement')
NAME = re.compile(r'^[a-f0-9]{64}\.json$')
# P4 e1f016b2eb1a3e830e5443cdd2edcf2604825849:lecture/新手投資講座/industry-map/ledger/intake-contracts.mjs
POLICY_SOURCE_SHA256 = 'ced6e991d9d19880717db296b0ebf1ef310ddcd28b5458c9af7401ad520de276'
POLICY_PATTERN_SHA256 = '900cb5726cdeb5519c29bf1dce6d4011aed2a7030cf52edacb0f0af69beb1387'
UNSAFE = re.compile(r'''(?:api[_-]?key|(?:access[_-]?|refresh[_-]?|finmind[_-]?|host[_-]?)?token|private[_-]?key|credential|secret|password|passwd|authorization|cookie|金鑰|密碼|權杖|presenter[_-]?invite)|\.env(?:\b|\.)|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]+|AKIA[A-Z0-9]{16})|\bBearer\s+[A-Za-z0-9._-]+|(?:^|[\/\\])(?:\.ssh|\.aws|\.config\/gcloud)(?:[\/\\]|$)|(?:\/etc\/[^\s"']*(?:\.env|credential|secret)|\/[^\s"']*\.(?:pem|key|p12|pfx))|[A-Za-z]:\\[^\n]*(?:credential|\.ssh|\.env)''', re.I)
# JS word boundaries are ASCII, while its whitespace includes Unicode. Keep
# both Python modes so neither boundary nor whitespace becomes more permissive.
UNSAFE_ASCII = re.compile(UNSAFE.pattern, re.I | re.A)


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
                # Cover ASCII word boundaries combined with Unicode whitespace,
                # including JS's BOM whitespace. Only the scan copy is changed.
                spaced = re.sub(r'[\s\ufeff]', ' ', value)
                require(not UNSAFE.search(value) and not UNSAFE_ASCII.search(value)
                        and not UNSAFE_ASCII.search(spaced), 'secret_pattern')
                pattern = r'"(?:[^"\\]|\\.)*"'
                for token in dict.fromkeys(re.findall(pattern, value) + re.findall(pattern, value, re.S)):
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
    try:
        visit(text)
        visit(json.loads(text))
    finally:
        # The recursive closure can await cyclic GC; do not retain its large strings.
        seen.clear()


def version(path):
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return None
    require(stat.S_ISDIR(meta.st_mode), 'source_directory_type')
    return (meta.st_dev, meta.st_ino, meta.st_mtime_ns, meta.st_ctime_ns)


def file_version(path):
    meta = path.lstat()
    require(stat.S_ISREG(meta.st_mode), 'source_not_regular')
    return (meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns)


def daily_ready(ledger, now):
    previous = (now.date() - timedelta(days=1)).isoformat()
    for path in (ledger / 'daily').glob('*.json'):
        raw = regular_bytes(path)
        require(NAME.fullmatch(path.name) and path.stem == sha(raw), 'source_hash_mismatch')
        report = json.loads(raw)
        if report.get('schema') == 'imap.daily-blindspot/v1' and report.get('asOfDate') == previous:
            return True
    return False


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
            stamp = file_version(path)
            raw = regular_bytes(path)
            require(file_version(path) == stamp, 'source_changed_retry_after_writer')
            hashed = sha(raw)
            if not auxiliary or prefix == 'runs/ledger-failures':
                require(path.stem == hashed, 'source_hash_mismatch')
            assert_nonsecret(raw)
            target = prefix + '/' + hashed + '.json'
            row = {'path': target, 'sha256': hashed, 'bytes': len(raw)}
            if auxiliary:
                row['sourcePath'] = prefix + '/' + path.name
            if target in records:
                require(records[target][0]['sha256'] == hashed, 'source_collision')
            # Retain metadata, not every event's bytes, across the two scans.
            records[target] = (row, path, stamp)
    module = data / 'runs/ledger-module-failure.json'
    if module.exists() or module.is_symlink():
        stamp = file_version(module)
        raw = regular_bytes(module)
        require(file_version(module) == stamp, 'source_changed_retry_after_writer')
        assert_nonsecret(raw)
        hashed = sha(raw)
        target = 'runs/ledger-module-failure/' + hashed + '.json'
        records[target] = ({'path': target, 'sha256': hashed, 'bytes': len(raw),
                            'sourcePath': 'runs/ledger-module-failure.json'}, module, stamp)
    require(not ((ledger / '.writer').exists() or (ledger / '.writer').is_symlink()), 'ledger_busy')
    return records


def export(ledger, data, output):
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(stat.S_IMODE(output.stat().st_mode) == 0o700 and not output.is_symlink(), 'export_root_permissions')
    fd = os.open(output / '.export.lock', os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    pending = None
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
                # The producer atomically replaces this diagnostic at one fixed path.
                # Its old exported bytes remain authoritative even after replacement
                # or removal; all append-only event sources must still be present.
                mutable = (row.get('sourcePath') == 'runs/ledger-module-failure.json'
                           and row['path'].startswith('runs/ledger-module-failure/'))
                require(mutable or row['path'] in first, 'source_event_disappeared')
                require(sha(regular_bytes(batch / 'events' / row['path'])) == row['sha256'], 'previous_export_drift')
                done.add(row['path'])
        now = datetime.now(ZoneInfo('Asia/Taipei'))
        pending_path = output / ('.pending-' + uuid.uuid4().hex)
        pending_path.mkdir(mode=0o700)
        pending = pending_path
        rows = []
        for name, (row, source, stamp) in sorted(first.items()):
            if name in done:
                continue
            raw = regular_bytes(source)
            require(file_version(source) == stamp and sha(raw) == row['sha256'] and len(raw) == row['bytes'],
                    'source_changed_retry_after_writer')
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
                   'invocationID': os.environ.get('INVOCATION_ID'),
                   'eventCount': len(rows), 'bytes': sum(row['bytes'] for row in rows),
                   'manifestSha256': sha(manifest_raw), 'sourceStable': True,
                   'backupSuccessful': False, 'externalCalls': 0}
        (pending / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
        for name in ['manifest.json', 'receipt.json']:
            (pending / name).chmod(0o600)
        final = output / ('batch-' + now.strftime('%Y%m%dT%H%M%S%z') + '-' + uuid.uuid4().hex[:8])
        os.replace(pending, final)
        pending = None
        return {**receipt, 'directory': str(final)}
    finally:
        try:
            if pending is not None:
                shutil.rmtree(pending)
        finally:
            os.close(fd)


def main():
    # Persistent daily reports survive boot; completion is not tied to this boot's PID1 history.
    for unit in ['jcv-imap.service', 'jcv-imap-ledger.service']:
        for field in ['MainPID', 'ControlPID']:
            pid = subprocess.check_output(['systemctl', 'show', unit, '--value', '--property=' + field], text=True).strip()
            require(pid in {'', '0'}, 'writer_active')
    require(daily_ready(Path('/var/lib/jcv-imap/prediction-ledger'), datetime.now(ZoneInfo('Asia/Taipei'))),
            'daily_report_not_ready')
    print(json.dumps(export(Path('/var/lib/jcv-imap/prediction-ledger'), Path('/var/lib/jcv-imap'),
                            Path('/var/lib/jcv-imap/ledger-exports')), ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(json.dumps({'status': 'STOP', 'reasonCode': str(error) if isinstance(error, RuntimeError) else 'export_io_or_parse_error'}))
        retry = {'writer_active', 'ledger_busy', 'source_changed_retry_after_writer', 'daily_report_not_ready'}
        raise SystemExit(75 if isinstance(error, RuntimeError) and str(error) in retry else 1)
