#!/usr/bin/env python3
"""甲案用：把 jcv-courses 的 data/imap-daily 歷史帶進專用 repo。可重跑；不 force、不改 jcv-courses。

新 repo 還沒有這個分支就原封推過去（commit 編號不變）；已經有（例如回退後重來）就合併，同名檔以新 repo 為準。
"""
import json
from pathlib import Path
import subprocess
import tempfile

BRANCH = 'data/imap-daily'
OLD = 'https://github.com/qw2811569/jcv-courses.git'
NEW = 'https://github.com/qw2811569/jcv-imap-backup.git'


def git(*args, cwd=None):
    result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'user.name=jcv-imap-history',
                             '-c', 'user.email=jcv-imap-history@jcv-code-dev.invalid', *args],
                            cwd=cwd, check=True, capture_output=True, text=True)
    return result.stdout.strip()


def sync(old, new):
    with tempfile.TemporaryDirectory(prefix='p4-history-') as temporary:
        repo = Path(temporary) / 'repo'
        git('clone', '--quiet', '--single-branch', '--branch', BRANCH, old, str(repo))
        source = git('rev-parse', 'HEAD', cwd=repo)
        existing = git('ls-remote', new, 'refs/heads/' + BRANCH, cwd=repo).split()
        if not existing:
            status = 'PUSHED_NEW'
        else:
            git('fetch', '--quiet', new, BRANCH, cwd=repo)
            (repo / '.git/info').mkdir(exist_ok=True)
            (repo / '.git/info/attributes').write_text('* -merge\n')
            git('checkout', '--quiet', '-B', BRANCH, 'FETCH_HEAD', cwd=repo)
            before = git('rev-parse', 'HEAD', cwd=repo)
            git('merge', '--quiet', '--no-edit', '-X', 'ours', '-m', 'data(imap): bring history from jcv-courses', source, cwd=repo)
            status = 'ALREADY' if git('rev-parse', 'HEAD', cwd=repo) == before else 'MERGED'
        if status != 'ALREADY':
            git('push', '--quiet', new, 'HEAD:refs/heads/' + BRANCH, cwd=repo)
        head = git('rev-parse', 'HEAD', cwd=repo)
        remote = git('ls-remote', new, 'refs/heads/' + BRANCH, cwd=repo).split()[0]
        return {'status': status if remote == head else 'READBACK_MISMATCH', 'source': source, 'remote': remote}


if __name__ == '__main__':
    outcome = sync(OLD, NEW)
    print(json.dumps(outcome))
    raise SystemExit(0 if outcome['status'] != 'READBACK_MISMATCH' else 1)
