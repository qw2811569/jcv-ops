#!/usr/bin/python3
"""由 manage 以 ghrunner 與 systemd 限制執行；不讀憑證、不跟隨 symlink。"""
import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import time

PROTECTED = {'_control', '.runner'}


def protected(name):
    return name in PROTECTED or name.startswith('.credentials')


def scan(path, device):
    """不更新目錄 atime；relatime 下超過一天的真存取仍會留下時間。"""
    info = path.lstat()
    if info.st_dev != device or protected(path.name):
        raise ValueError('保留含跨磁碟或保護名稱的項目')
    latest = max(info.st_atime, info.st_mtime, info.st_ctime)
    size = info.st_blocks * 512
    if stat.S_ISDIR(info.st_mode):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NOATIME)
        try:
            with os.scandir(fd) as entries:
                names = [entry.name for entry in entries]
            for name in names:
                child_size, child_latest = scan(path / name, device)
                size += child_size
                latest = max(latest, child_latest)
        finally:
            os.close(fd)
    elif not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
              or stat.S_ISSOCK(info.st_mode) or stat.S_ISFIFO(info.st_mode)):
        raise ValueError('保留非 regular file／directory')
    return size, latest


def real_directory(path, anchor):
    # 停服務後沒有 job 可競爭換目錄；仍逐層拒絕 symlink，含 HOME 及 _work。
    relative = path.relative_to(anchor)
    current = anchor
    for part in (None, *relative.parts):
        if part is not None:
            current = current / part
        if current.is_symlink():
            return False
        if not current.is_dir() or current.stat().st_dev != anchor.stat().st_dev:
            return False
    return True


def children(path, anchor):
    if not real_directory(path, anchor):
        return []
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NOATIME)
    try:
        with os.scandir(fd) as entries:
            return sorted((path / entry.name for entry in entries), key=str)
    finally:
        os.close(fd)


def candidates(root, repo, job_tmp=None):
    work = root / '_work'
    result = [(p, False) for p in children(work / '_temp', root)]
    if real_directory(work, root):
        # 固定 checkout 是已結束 job 的可重建資料；不掃 _work 的未知目錄。
        result.append((work / repo, False))
    for cache in (work / '_tool', work / '_actions'):
        for tool in children(cache, root):
            result.extend((version, True) for version in children(tool, root))
    result.extend((root / path, True) for path in
                  ('home/.npm', 'home/.cache/pip', 'home/.cache/ms-playwright'))
    if job_tmp is not None:
        result.extend((path, False) for path in children(job_tmp, job_tmp.parent))
    return result


def clean(root, repo, days, cache_atime, delete, now=None, job_tmp=None):
    now = time.time() if now is None else now
    cutoff = now - days * 86400
    records = []
    for path, cache in candidates(root, repo, job_tmp):
        if not path.exists() and not path.is_symlink():
            continue
        in_tmp = job_tmp is not None and path.is_relative_to(job_tmp)
        anchor = job_tmp.parent if in_tmp else root
        item = {'path': str(path) if in_tmp else str(path.relative_to(root)),
                'kind': 'cache' if cache else 'finished-job-tmp' if in_tmp else 'finished-job'}
        deleting = False
        try:
            if path.is_symlink():
                raise ValueError('保留候選根目錄 symlink')
            if not real_directory(path.parent, anchor):
                raise ValueError('保留 parent symlink／跨磁碟')
            size, latest = scan(path, root.stat().st_dev)
            item.update(bytes=size, lastActivity=latest)
            eligible = not cache or (cache_atime and latest < cutoff)
            item['action'] = ('delete' if delete else 'would-delete') if eligible else 'keep'
            preserve_root = path in {root / p for p in
                                     ('home/.npm', 'home/.cache/pip', 'home/.cache/ms-playwright')}
            if eligible and preserve_root:
                item['action'] += '-contents'
            if eligible and delete:
                if not shutil.rmtree.avoids_symlink_attacks:
                    raise ValueError('平台沒有 fd-safe rmtree')
                deleting = True
                # HOME cache 根是 systemd 可寫掛載點，必須保留；只刪其合格內容。
                for target in children(path, anchor) if preserve_root else [path]:
                    if target.is_symlink() or not target.is_dir():
                        target.unlink()
                    else:
                        shutil.rmtree(target)
        except (ValueError, OSError):
            item['action'] = 'delete-failed-may-be-partial' if deleting else 'keep-unsafe-or-unreadable'
        records.append(item)
    return records


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('repo')
    parser.add_argument('--days', type=int, required=True)
    parser.add_argument('--cache-atime', action='store_true')
    parser.add_argument('--delete', action='store_true')
    parser.add_argument('--job-tmp', type=Path)
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('清理程式不得用 root 執行')
    records = clean(args.root, args.repo, args.days, args.cache_atime, args.delete, job_tmp=args.job_tmp)
    print(json.dumps({'instance': args.root.name, 'items': records}))
    if any(item['action'] == 'delete-failed-may-be-partial' for item in records):
        sys.exit(1)
