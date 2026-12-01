#!/usr/bin/env python3
"""OPS-53 reader 續段：requester 端（monitor 用）。wire format 與上游 createReaderClient 相同。

與上游 client 的差別只在收送前多一步：連上後先以 kernel 回報的 peer UID 核對 reader 身分
（`reader_boundary.connect`），不符即斷線、一個 byte 都不送。

錯誤碼沿用上游：指令不在白名單回 `MONITOR_READER_INVALID`（不連線）；其他失敗一律
`MONITOR_READER_UNAVAILABLE`。

CLI（只經 reader_entry.pl client 啟動）：`reader_client.py --runtime-prefix <前綴> --socket <路徑>
     --server-uid <uid> [--timeout 秒] <指令>`；stdout 一行 `{"data":<base64>}` 或 `{"error":<代碼>}`。
"""
import argparse
import base64
import binascii
import json
import os
import socket
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))


def runtime_problem(prefix, roots):
    """CLI 由 reader_entry.pl 以 `-I -B -S` 啟動：核對直譯器實際的載入範圍只在已驗的 runtime 前綴內
    （sys.prefix 系列、sys.path、已載入模組的檔案），而且沒有載入 site。只用標準庫，在匯入本地模組前執行。"""
    if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):
        return 'runtime_flags'
    if any(os.path.realpath(p) != prefix for p in (sys.prefix, sys.exec_prefix, sys.base_prefix, sys.base_exec_prefix)):
        return 'runtime_prefix'
    if any(entry and not (os.path.realpath(entry) + '/').startswith(prefix + '/') for entry in sys.path):
        return 'runtime_path'
    allowed = tuple(root.rstrip('/') + '/' for root in (prefix, *roots))
    for module in list(sys.modules.values()):
        path = getattr(module, '__file__', None)
        if path and not os.path.realpath(path).startswith(allowed):
            return 'runtime_module'
    return None


if __name__ == '__main__':
    if len(sys.argv) < 3 or sys.argv[1] != '--runtime-prefix':
        sys.stderr.write('READER_RUNTIME_REFUSED runtime_prefix_missing\n')
        print(json.dumps({'error': 'MONITOR_READER_UNAVAILABLE'}))
        sys.exit(0)
    PROBLEM = runtime_problem(os.path.realpath(sys.argv[2]), [HERE])
    if PROBLEM:
        sys.stderr.write(f'READER_RUNTIME_REFUSED {PROBLEM}\n')
        print(json.dumps({'error': 'MONITOR_READER_UNAVAILABLE'}))
        sys.exit(0)
    del sys.argv[1:3]

if HERE not in sys.path:
    sys.path.append(HERE)  # 放在最後：標準庫的名稱不會被本目錄的檔案遮蔽
import reader_boundary as rb  # noqa: E402
from reader_protocol import MAX_REPLY, valid_command  # noqa: E402


class ReaderError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def request(socket_path, command, server_uid, timeout=20.0):
    if not valid_command(command):
        raise ReaderError('MONITOR_READER_INVALID')
    deadline = time.monotonic() + timeout
    try:
        client = rb.connect(socket_path, timeout, server_uid)
    except rb.BoundaryError:
        raise ReaderError('MONITOR_READER_UNAVAILABLE')
    try:
        rb.send_all(client, json.dumps({'command': command}, separators=(',', ':')).encode() + b'\n', deadline)
        client.shutdown(socket.SHUT_WR)  # 上游 socket.end(...)
        data = b''
        while b'\n' not in data:
            client.settimeout(rb.remaining(deadline, 'response_timeout'))
            block = client.recv(65536)
            if not block:
                raise ReaderError('MONITOR_READER_UNAVAILABLE')
            data += block
            if len(data) > MAX_REPLY:
                raise ReaderError('MONITOR_READER_UNAVAILABLE')
        reply = json.loads(data.decode('utf-8'))
        if not isinstance(reply, dict) or list(reply) != ['data'] or not isinstance(reply['data'], str):
            raise ReaderError('MONITOR_READER_UNAVAILABLE')
        return base64.b64decode(reply['data'], validate=True)
    except (rb.BoundaryError, OSError, ValueError, binascii.Error):
        raise ReaderError('MONITOR_READER_UNAVAILABLE')
    finally:
        client.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--socket', required=True)
    parser.add_argument('--server-uid', required=True, type=int)
    parser.add_argument('--timeout', type=float, default=20.0)
    parser.add_argument('command')
    args = parser.parse_args(argv)
    try:
        data = request(args.socket, args.command, args.server_uid, args.timeout)
        print(json.dumps({'data': base64.b64encode(data).decode()}))
    except ReaderError as error:
        print(json.dumps({'error': error.code}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
