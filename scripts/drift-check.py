#!/usr/bin/env python3
"""唯讀核對收錄清單、repo 與現役檔；不安裝、不修復。"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import stat
import sys

ROOT = Path(__file__).resolve().parent.parent
STATUSES = ('一致', 'repo 已改', '現役已改', '兩邊都改',
            '現役檔不見', 'repo 檔不見', '讀取失敗')


def read_manifest(path):
    with path.open(encoding='utf-8', newline='') as stream:
        reader = csv.DictReader(stream, delimiter='\t')
        if reader.fieldnames != ['repo_path', 'installed_source', 'sha256']:
            raise ValueError('欄位必須是 repo_path、installed_source、sha256')
        rows = list(reader)
    for number, row in enumerate(rows, 2):
        if (set(row) != {'repo_path', 'installed_source', 'sha256'}
                or not row['repo_path'] or not row['installed_source']
                or not re.fullmatch(r'[0-9a-fA-F]{64}', row['sha256'] or '')):
            raise ValueError(f'第 {number} 列格式錯誤')
    return rows


def fingerprint(path):
    try:
        # 正常跟隨 symlink，但不讀目錄、FIFO 或裝置，避免阻塞或副作用。
        if not stat.S_ISREG(path.stat().st_mode):
            return None, '不是一般檔案'
        with path.open('rb') as stream:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
        return digest.hexdigest(), None
    except FileNotFoundError:
        return None, '檔案不見'
    except OSError:
        # 不輸出例外原文，避免洩漏與檔案狀態無關的內容。
        return None, '無法讀取'


def compare(row, repo_root):
    repo_hash, repo_error = fingerprint(repo_root / row['repo_path'])
    installed_hash, installed_error = fingerprint(Path(row['installed_source']))
    baseline = row['sha256'].lower()
    if repo_error == '檔案不見':
        status = 'repo 檔不見'
    elif installed_error == '檔案不見':
        status = '現役檔不見'
    elif repo_error or installed_error:
        status = '讀取失敗'
    elif repo_hash == baseline and installed_hash == baseline:
        status = '一致'
    elif repo_hash != baseline and installed_hash != baseline:
        status = '兩邊都改'
    elif repo_hash != baseline:
        status = 'repo 已改'
    else:
        status = '現役已改'
    return {**row, 'status': status, 'repo_sha256': repo_hash,
            'installed_sha256': installed_hash, 'repo_error': repo_error,
            'installed_error': installed_error}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true', help='輸出 JSON')
    parser.add_argument('--manifest', type=Path, default=ROOT / 'docs/source-files.tsv',
                        help='來源 TSV（預設 docs/source-files.tsv）')
    parser.add_argument('--repo-root', type=Path, default=ROOT, help='repo 根目錄')
    args = parser.parse_args(argv)
    try:
        rows = read_manifest(args.manifest)
    except (OSError, UnicodeError, csv.Error, ValueError):
        if args.json:
            print(json.dumps({'error': '表格讀不到或格式錯誤'}, ensure_ascii=False))
        else:
            print('表格讀不到或格式錯誤', file=sys.stderr)
        return 2
    results = [compare(row, args.repo_root) for row in rows]
    counts = {status: sum(row['status'] == status for row in results)
              for status in STATUSES}
    exit_code = int(any(row['status'] != '一致' for row in results))
    if args.json:
        print(json.dumps({'summary': counts, 'files': results, 'exit_code': exit_code},
                         ensure_ascii=False, indent=2))
    else:
        for row in results:
            print(f"{row['repo_path']}：{row['status']}")
        print('摘要：' + '，'.join(f'{status} {count}' for status, count in counts.items()))
    return exit_code


if __name__ == '__main__':
    sys.exit(main())
