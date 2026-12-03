#!/usr/bin/env python3
"""OPS-53 reader 續段：上游 monitor-reader.mjs 的 wire format 常數與判定（服務與 requester 共用）。

只用標準庫，不載入其他本地模組。樣式一律 ASCII（上游 JavaScript 的 `\\d` 只收 ASCII 數字）。
"""
import json
import re

MAX_REQUEST = 256                 # 上游：Buffer.byteLength(input) > 256 即斷線
MAX_REPLY = 12 * 1024 * 1024      # 上游 MAX_REPLY
UNAVAILABLE = b'{"error":"READER_UNAVAILABLE"}\n'
COMMAND = re.compile(
    r'^(?:latest|status|calls|quota|run|attempt-files|release-ids|attempt [a-f0-9-]{36}-(?:start|finish|busy)\.json'
    r'|(?:manifest|release|packet|release-path) [0-9]{8}-[0-9]{4}-[a-f0-9]{8})$', re.ASCII)


def valid_command(command):
    """與上游 validCommand 相同（JavaScript 的 `$` 不吃結尾換行，所以另外排除 `\\n`）。"""
    return isinstance(command, str) and '\n' not in command and COMMAND.fullmatch(command) is not None


def parse_request(raw):
    """上游 server 的解析：UTF-8（無效位元以替代字元）→ JSON → 只有 command 一個鍵。"""
    text = raw.decode('utf-8', errors='replace')
    try:
        request = json.loads(text)
    except ValueError:
        return None
    if not isinstance(request, dict) or list(request) != ['command'] or not valid_command(request['command']):
        return None
    return request['command']


def request_too_large(raw):
    return len(raw.decode('utf-8', errors='replace').encode()) > MAX_REQUEST
