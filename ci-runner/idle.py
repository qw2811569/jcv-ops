#!/usr/bin/python3
"""外層讀取五庫公開 runner metadata，stdout 可直接送進 manage 的 stdin。"""
import datetime as dt
import json
import subprocess
import sys
import manage
from receipt import pages


def collect():
    # 使用請求前的時間，避免慢請求把舊快照標成新快照。
    at = dt.datetime.now(dt.timezone.utc).isoformat()
    runners = []
    for repo in manage.REPOS:
        for runner in pages(f'repos/{manage.OWNER}/{repo}/actions/runners', 'runners'):
            if runner['name'] in {manage.name(i) for i in manage.INSTANCES
                                  if manage.repository(i) == repo}:
                runners.append({'repo': repo, **{key: runner[key]
                                for key in ('id', 'name', 'status', 'busy', 'labels')}})
    return {'at': at, 'runners': runners}


if __name__ == '__main__':
    try:
        print(json.dumps(collect()))
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
        print('FAIL: 無法取得完整 idle 快照；不輸出 API 內容。', file=sys.stderr)
        sys.exit(1)
