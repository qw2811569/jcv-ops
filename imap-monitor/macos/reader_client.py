#!/usr/bin/env python3
"""OPS-53 reader 續段：requester 端（monitor 用）。wire format 與上游 createReaderClient 相同。

與上游 client 的差別只在收送前多一步：連上後先以 kernel 回報的 peer UID 核對 reader 身分
（`reader_boundary.connect`），不符即斷線、一個 byte 都不送。

錯誤碼沿用上游：指令不在白名單回 `MONITOR_READER_INVALID`（不連線）；其他失敗一律
`MONITOR_READER_UNAVAILABLE`。

CLI：`reader_client.py --socket <路徑> --server-uid <uid> [--timeout 秒] <指令>`
     stdout 一行 `{"data":<base64>}` 或 `{"error":<代碼>}`。
"""
import argparse
import base64
import binascii
import json
import os
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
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
