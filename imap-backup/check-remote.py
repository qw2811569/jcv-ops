#!/usr/bin/env python3
"""開發機唯讀驗收：從 GitHub 重新取回備份分支，核最新一筆的格式與指紋、帳本批次與開發機收件匣逐檔相同。

只 clone 到暫存目錄，不寫任何既有 repo。用開發機既有 gh 登入讀私有 repo。
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

INBOX = Path('/home/chenkuichen/.local/share/jcv-imap-ledger-inbox')
REPOS = {'courses': 'https://github.com/qw2811569/jcv-courses.git', 'dedicated': 'https://github.com/qw2811569/jcv-imap-backup.git'}
EXPECTED = ['SHA256SUMS', 'latest.json', 'packet.json', 'release.json', 'status.json']


def git(*args, cwd=None):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def tree(path):
    return {p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in path.rglob('*') if p.is_file()}


def check(url, inbox):
    with tempfile.TemporaryDirectory(prefix='p4-backup-check-') as temporary:
        repo = Path(temporary) / 'repo'
        git('clone', '--quiet', '--single-branch', '--branch', 'data/imap-daily', url, str(repo))
        problems = []
        row = next((l for l in git('log', '--format=%H\t%an\t%cI\t%s', cwd=repo).splitlines()
                    if l.split('\t')[1] == 'jcv-imap-backup' and l.split('\t')[3].startswith('data(imap): backup ')), None)
        newest = sorted(p for p in (repo / 'daily').glob('*/*') if p.is_dir())[-1]
        names = sorted(p.name for p in newest.iterdir())
        sums = dict(reversed(l.split('  ')) for l in (newest / 'SHA256SUMS').read_text().splitlines())
        if names != EXPECTED or sums != {n: h for n, h in tree(newest).items() if n != 'SHA256SUMS'}:
            problems.append('newest_daily_format')
        latest = json.loads((newest / 'latest.json').read_bytes())
        if (latest['marketTradeDate'], latest['releaseId']) != (newest.parent.name, newest.name):
            problems.append('newest_daily_identity')
        remote = {p.name for p in (repo / 'ledger').glob('batch-*')}
        missing, differs = [], []
        for batch in sorted(inbox.glob('batch-*')):
            if batch.name not in remote:
                missing.append(batch.name)
            elif tree(batch) != tree(repo / 'ledger' / batch.name):
                differs.append(batch.name)
        if missing or differs:
            problems.append('ledger')
        return {'status': 'PASS' if not problems else 'FAIL', 'problems': problems, 'head': git('rev-parse', 'HEAD', cwd=repo).strip(),
                'newestDaily': newest.relative_to(repo).as_posix(), 'productionCommit': row.split('\t') if row else None,
                'ledgerBatches': len(remote), 'newestBatch': max(remote, default=None),
                'inboxBatchesMissing': missing, 'inboxBatchesDiffer': differs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', choices=sorted(REPOS), required=True)
    args = parser.parse_args()
    result = check(REPOS[args.target], INBOX)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['status'] == 'PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
