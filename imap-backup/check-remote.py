#!/usr/bin/env python3
"""唯讀驗收：從 GitHub 重新取回備份分支，核最新一筆的格式與指紋、帳本批次與指定收件匣逐檔相同。

只 clone 到暫存目錄，不寫任何既有 repo。用執行機既有 GitHub 認證讀私有 repo。
"""
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

INBOX = Path('/home/chenkuichen/.local/share/jcv-imap-ledger-inbox')
REPOS = {'courses': 'https://github.com/qw2811569/jcv-courses.git', 'dedicated': 'https://github.com/qw2811569/jcv-imap-backup.git'}
BRANCH = 'data/imap-daily'
EXPECTED = ['SHA256SUMS', 'latest.json', 'packet.json', 'release.json', 'status.json']


def git(*args, cwd=None):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def tree(path):
    return {p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in path.rglob('*') if p.is_file()}


def daily_problems(folder):
    if not folder.is_dir():
        return ['daily_missing']
    problems = []
    sums = dict(reversed(l.split('  ')) for l in (folder / 'SHA256SUMS').read_text().splitlines())
    if sorted(p.name for p in folder.iterdir()) != EXPECTED or sums != {n: h for n, h in tree(folder).items() if n != 'SHA256SUMS'}:
        problems.append('daily_format')
    latest = json.loads((folder / 'latest.json').read_bytes())
    if (latest['marketTradeDate'], latest['releaseId']) != (folder.parent.name, folder.name):
        problems.append('daily_identity')
    return problems


def check(url, inbox, previous=None):
    with tempfile.TemporaryDirectory(prefix='p4-backup-check-') as temporary:
        repo = Path(temporary) / 'repo'
        git('clone', '--quiet', '--single-branch', '--branch', BRANCH, url, str(repo))
        problems = []
        newest = sorted(p for p in (repo / 'daily').glob('*/*') if p.is_dir())[-1]
        problems += daily_problems(newest)
        # 驗收要看到「正式機自己做的」每日 commit：作者不同，所以分得出來。
        produced = [l.split('\t') for l in git('log', '--format=%H\t%an\t%cI\t%s', cwd=repo).splitlines()]
        produced = [row for row in produced if row[1] == 'jcv-imap-backup' and row[3].startswith('data(imap): backup ')]
        if produced:
            day, release = re.fullmatch(r'data\(imap\): backup (\S+) release (\S+)', produced[0][3]).groups()
            problems += daily_problems(repo / 'daily' / day / release)
        remote = {p.name for p in (repo / 'ledger').glob('batch-*')}
        # 收件匣 00:40 就拿到新批次，正式機 17:05 才備份：比正式機最後一次 commit 還新的批次只算待備份。
        last = next((datetime.fromisoformat(l.split('\t')[1]) for l in git('log', '--format=%an\t%cI', cwd=repo).splitlines()
                     if l.split('\t')[0] == 'jcv-imap-backup'), None)
        missing, differs, pending = [], [], []
        for batch in sorted(inbox.glob('batch-*')):
            if batch.name not in remote:
                stamp = re.match(r'batch-(\d{8}T\d{6}\+0800)-', batch.name)
                newer = last and stamp and datetime.strptime(stamp.group(1), '%Y%m%dT%H%M%S%z') > last
                (pending if newer else missing).append(batch.name)
            elif tree(batch) != tree(repo / 'ledger' / batch.name):
                differs.append(batch.name)
        if missing or differs:
            problems.append('ledger')
        history = []
        if previous:
            # 專用 repo：舊分支備份過的每個檔都要在。
            git('fetch', '--quiet', previous, BRANCH, cwd=repo)
            paths = lambda ref: set(git('ls-tree', '-r', '--name-only', ref, 'daily/', cwd=repo).splitlines())
            history = sorted(paths('FETCH_HEAD') - paths('HEAD'))
            if history:
                problems.append('history')
        status = 'FAIL' if problems else 'PASS' if produced else 'WAIT_PRODUCTION_DAILY'
        return {'status': status, 'problems': sorted(set(problems)), 'head': git('rev-parse', 'HEAD', cwd=repo).strip(),
                'newestDaily': newest.relative_to(repo).as_posix(), 'productionCommit': produced[0] if produced else None,
                'ledgerBatches': len(remote), 'newestBatch': max(remote, default=None),
                'inboxBatchesMissing': missing, 'inboxBatchesDiffer': differs, 'inboxBatchesPending': pending,
                'historyMissing': history[:10]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', choices=sorted(REPOS), required=True)
    parser.add_argument('--inbox', type=Path, default=INBOX, help='ledger inbox directory (or its backup copy)')
    args = parser.parse_args(argv)
    if not args.inbox.is_dir():
        parser.error(f'inbox directory not found: {args.inbox}')
    result = check(REPOS[args.target], args.inbox, REPOS['courses'] if args.target == 'dedicated' else None)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return {'PASS': 0, 'WAIT_PRODUCTION_DAILY': 2}.get(result['status'], 1)


if __name__ == '__main__':
    raise SystemExit(main())
