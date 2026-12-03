#!/usr/bin/env python3
"""比對 Ops 路由範本與固定版 P4 outer-routes.json（逐 path＋method＋access＋上游）。

用法：compare_p4_routes.py <ops routes.json(.example)> <p4 outer-routes snapshot>
相同 exit 0；有差異印出每一筆並 exit 1。MCP 路由不在 P4 表內，比對時排除。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import public_router  # noqa: E402


def expand(data):
    table = public_router.load_routes(data)
    return {(path, method): (route.access, route.upstream_name) for (path, method), route in table['exact'].items()}


def compare(ops_path, p4_path):
    ops = json.loads(Path(ops_path).read_text(encoding='utf-8'))
    p4 = json.loads(Path(p4_path).read_text(encoding='utf-8'))
    # P4 表只有 routes；用 Ops 的入口／上游設定載入，確保同一套守門規則也接受 P4 表。
    p4_data = dict(ops, routes=[r for r in ops['routes'] if r.get('mcp_endpoint')] + p4['routes'])
    left, right = expand(ops), expand(p4_data)
    diffs = []
    for key in sorted(set(left) | set(right), key=lambda k: (k[0], k[1])):
        if left.get(key) != right.get(key):
            diffs.append((key[1], key[0], left.get(key, (None,))[0], right.get(key, (None,))[0]))
    return diffs, len(left), len(right)


def main(argv):
    diffs, n_ops, n_p4 = compare(argv[1], argv[2])
    print(f'ops pairs={n_ops} p4 pairs={n_p4} diffs={len(diffs)}')
    for method, path, ops_access, p4_access in diffs:
        print(f'  {method} {path} ops={ops_access} p4={p4_access}')
    return 1 if diffs else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
