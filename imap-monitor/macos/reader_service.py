#!/usr/bin/env python3
"""OPS-53 reader 續段：macOS reader 服務（由 reader_launch.py 在 sandbox 內 exec）。

wire format 沿用上游 `monitor-reader.mjs`（見 reader_protocol.py），沒有改。

一次請求：
1. `SocketEndpoint.serve_one` accept 後以 kernel peer UID 授權（未授權直接關閉、不回應），並從
   accept 起算共用絕對期限；watchdog 以同一期限（加短暫寬限）監督整個請求。
2. 期限內收一行、依上游判定解析。
3. 把指令交給 sandbox 內的 worker（上游原碼）。上游每發出一個檔案系統呼叫，worker 送來一個
   操作；服務只做那一個 fd-relative 操作（`reader_source.VerifiedSource`）並回傳結果。讀取順序
   與每一步驗證都由上游決定，被上游拒絕時後續檔案不會被開啟。來源內容只經有界 IPC，不落盤。
4. 不論成敗，最後在同一期限內做卷檢查。
5. 回應。

停止條件（鎖存；印 `MONITOR_READER_STOPPED <代碼>`、結束碼 1、只移除本次 bind 的 socket）：卷失效、
來源 I/O 逾期（poisoned）、worker 逾時／結束／協定錯誤、IPC 超量、整個請求超過期限（watchdog）。
"""
import base64
import json
import os
import select
import signal
import socket
import stat
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reader_boundary as rb  # noqa: E402
import reader_protocol as rp  # noqa: E402
import reader_source  # noqa: E402

SITE_VIRTUAL = '/ops53-reader-site'  # 上游 siteRoot 的虛擬根；只用來對應到核准的 site 相對路徑
MAX_ATTEMPT_FILES = 8192             # 上游 MAX_ATTEMPT_FILES
MAX_RELEASES = 1024                  # 上游 release-ids 上限
MAX_OPS = MAX_ATTEMPT_FILES + 64     # 單一指令的操作上限（attempt-files 逐筆列舉最多 8193 筆）
MAX_HANDLES = 4                      # 單一指令同時開著的描述符上限
MAX_IPC_LINE = 2 * rp.MAX_REPLY      # base64 後的單行上限
WATCHDOG_GRACE = 0.5


class ServiceStop(Exception):
    """服務必須停止（不再採用任何結果）。"""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _inside(path, base):
    return path == base or path.startswith(base + '/')


class Worker:
    """與 sandbox 內 Node worker 的 IPC。兩端都設為非阻塞，逐段收送；每一段都以同一個絕對期限
    計算剩餘時間，worker 不消耗或不回應時在期限到時停止，不會卡在單次 read／write。"""

    CHUNK = 1 << 16

    def __init__(self, request_fd, reply_fd):
        self.request_fd = request_fd
        self.reply_fd = reply_fd
        os.set_blocking(request_fd, False)
        os.set_blocking(reply_fd, False)
        self.buffer = b''

    def receive(self, deadline, limit=MAX_IPC_LINE):
        while b'\n' not in self.buffer:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([self.reply_fd], [], [], left)[0]:
                raise ServiceStop('worker_timeout')
            try:
                block = os.read(self.reply_fd, self.CHUNK)
            except BlockingIOError:
                continue
            if not block:
                raise ServiceStop('worker_exited')
            self.buffer += block
            if len(self.buffer) > limit:
                raise ServiceStop('worker_reply_too_large')
        line, self.buffer = self.buffer.split(b'\n', 1)
        try:
            message = json.loads(line)
        except ValueError:
            raise ServiceStop('worker_protocol')
        if not isinstance(message, dict):
            raise ServiceStop('worker_protocol')
        return message

    def send(self, message, deadline):
        view = memoryview(json.dumps(message, separators=(',', ':')).encode() + b'\n')
        while view:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([], [self.request_fd], [], left)[1]:
                raise ServiceStop('worker_timeout')
            try:
                view = view[os.write(self.request_fd, view[:self.CHUNK]):]
            except BlockingIOError:
                continue
            except BrokenPipeError:
                raise ServiceStop('worker_exited')

    def ready(self, deadline):
        return self.receive(deadline, 65536)


class Service:
    def __init__(self, source, volume_check, worker, root_rel, site_rel, logical_root):
        self.source = source
        self.volume_check = volume_check
        self.worker = worker
        self.root_rel = root_rel
        self.site_rel = site_rel
        self.logical_root = rb.canonical_absolute(logical_root, 'logical_root_invalid')
        rb.require(not _inside(self.logical_root, SITE_VIRTUAL) and not _inside(SITE_VIRTUAL, self.logical_root),
                   'logical_root_invalid')
        self.stopped = None          # 鎖存的停止代碼
        self.operations = []         # 最近一次請求實際執行的操作（op, 相對路徑），供測試核對讀取順序

    # ---- 上游呼叫 → fd-relative 操作 -------------------------------------------------------
    def _relative(self, path):
        """上游路徑 → 掛載點下的相對路徑；不在邏輯根／虛擬 site 根之下即拒絕。"""
        if not isinstance(path, str) or rb.canonical_absolute(path, 'path_outside_source') != path:
            raise rb.BoundaryError('path_outside_source')
        for base, relative in ((self.logical_root, self.root_rel), (SITE_VIRTUAL, self.site_rel)):
            if _inside(path, base):
                rest = path[len(base) + 1:]
                return relative + ('/' + '/'.join(rb.validate_relative(rest)) if rest else '')
        raise rb.BoundaryError('path_outside_source')

    def _list_limit(self, relative):
        if relative == f'{self.root_rel}/runs/attempts':
            return MAX_ATTEMPT_FILES + 1  # 讓上游看到第 8193 項並依原碼拒絕；再多即在此拒絕
        if relative == f'{self.site_rel}/releases':
            return MAX_RELEASES + 1
        raise rb.BoundaryError('path_not_approved')

    def _handle(self, handles, message, kind):
        token = message.get('handle')
        entry = handles.get(token) if isinstance(token, int) else None
        rb.require(entry is not None and isinstance(entry, kind) and not entry.closed, 'handle_invalid')
        return token, entry

    def perform(self, message, handles, deadline):
        op = message.get('op')
        if op in {'read', 'close'}:
            token, handle = self._handle(handles, message, reader_source.OpenFile)
            self.operations.append((op, handle.relative))
            if op == 'close':
                handle.close()
                return {'value': {}}
            rb.require(message.get('size') == handle.size, 'read_size_mismatch')
            return {'data': base64.b64encode(self.source.read_open(handle, deadline)).decode()}
        if op in {'next', 'closedir'}:
            token, stream = self._handle(handles, message, reader_source.DirectoryStream)
            self.operations.append((op, stream.relative))
            if op == 'closedir':
                stream.close()
                return {'value': {}}
            entry = self.source.next_entry(stream, deadline)
            return {'value': {'entry': list(entry) if entry else None}}
        relative = self._relative(message.get('path'))
        self.operations.append((op, relative))
        if op == 'lstat':
            kind, size = self.source.stat_entry(relative, deadline)
            return {'value': {'kind': kind, 'size': size}}
        if op in {'open', 'opendir'}:
            rb.require(sum(not h.closed for h in handles.values()) < MAX_HANDLES, 'too_many_handles')
            if op == 'open':
                handle = self.source.open_file(relative, deadline)
            else:
                handle = self.source.open_directory(relative, self._list_limit(relative), deadline)
            token = len(handles) + 1
            handles[token] = handle
            return {'value': {'handle': token, **({'size': handle.size} if op == 'open' else {})}}
        if op == 'readlink':
            return {'value': {'target': self.source.read_link(relative, deadline)}}
        if op == 'list':
            return {'value': {'entries': self.source.list_directory(relative, self._list_limit(relative), deadline)}}
        raise rb.BoundaryError('operation_not_allowed')

    def run_command(self, command, deadline):
        """回傳上游產生的 bytes；上游拒絕時回 None。停止條件拋 ServiceStop。請求結束時釋放所有描述符。"""
        self.operations = []
        handles = {}
        try:
            self.worker.send({'type': 'request', 'command': command, 'root': self.logical_root, 'site': SITE_VIRTUAL},
                             deadline)
            for _ in range(MAX_OPS + 1):
                message = self.worker.receive(deadline)
                if message.get('type') == 'done':
                    if 'data' in message and isinstance(message['data'], str) and len(message) == 2:
                        return base64.b64decode(message['data'], validate=True)
                    if 'error' in message and len(message) == 2:
                        return None
                    raise ServiceStop('worker_protocol')
                if message.get('type') != 'op':
                    raise ServiceStop('worker_protocol')
                try:
                    result = {'type': 'result', 'ok': True, **self.perform(message, handles, deadline)}
                except rb.BoundaryError as error:
                    if error.code in reader_source.STOP_CODES or self.source.poisoned:
                        raise ServiceStop(error.code)
                    result = {'type': 'result', 'ok': False}
                self.worker.send(result, deadline)
            raise ServiceStop('worker_too_many_operations')
        finally:
            if not self.source.poisoned:  # poisoned 時可能仍有執行緒卡在該描述符上，交由行程結束回收
                for handle in handles.values():
                    handle.close()

    def answer(self, command, deadline):
        """回傳要送出的整行回應；停止條件拋 ServiceStop（鎖存）。"""
        if self.stopped:
            raise ServiceStop(self.stopped)
        data = None
        try:
            data = self.run_command(command, deadline)
        except ServiceStop as stop:
            self.stopped = stop.code  # 已要停止：不再做任何來源或卷操作
        if not self.stopped:
            # 不論上游成敗，都在同一期限內確認卷仍是同一個；否則停止，不再服務。
            try:
                reader_source.bounded(self.volume_check, deadline)
            except rb.BoundaryError as error:
                self.stopped = 'source_timeout' if error.code == 'source_timeout' else 'volume_changed'
        if self.stopped:
            raise ServiceStop(self.stopped)
        if data is None:
            return rp.UNAVAILABLE
        line = b'{"data":"' + base64.b64encode(data) + b'"}\n'
        return line if len(line) <= rp.MAX_REPLY else rp.UNAVAILABLE

    def handle(self, connection, deadline):
        """SocketEndpoint.serve_one 的 handler：peer UID 已核，期限從 accept 起算。"""
        raw = b''
        while b'\n' not in raw:
            connection.settimeout(rb.remaining(deadline, 'request_timeout'))
            try:
                block = connection.recv(rp.MAX_REQUEST + 1)
            except socket.timeout:
                raise rb.BoundaryError('request_timeout')
            rb.require(block, 'short_read')
            raw += block
            if rp.request_too_large(raw):
                raise rb.BoundaryError('request_too_large')  # 上游：直接斷線、不回應
        command = rp.parse_request(raw)
        reply = rp.UNAVAILABLE if command is None else self.answer(command, deadline)
        rb.send_all(connection, reply, deadline)
        try:
            connection.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class Watchdog:
    """整個請求的最後防線：超過期限＋寬限仍未結束（例如卡在不可中斷的 I/O）就緊急停止。"""

    def __init__(self, emergency):
        self.emergency = emergency
        self.timer = None

    def arm(self, deadline):
        self.disarm()
        self.timer = threading.Timer(max(0.0, deadline - time.monotonic()) + WATCHDOG_GRACE, self.emergency)
        self.timer.daemon = True
        self.timer.start()

    def disarm(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None


class InheritedEndpoint(rb.SocketEndpoint):
    """launcher 已 bind（尚未 listen）的端點；沿用 SocketEndpoint 的授權、期限與只移除本次 inode 的清理。"""

    def __init__(self, directory, group, allowed_uids, listener_fd, dir_fd, lock_fd, bound, timeout):
        super().__init__(directory, group, allowed_uids, name='reader.sock', timeout=timeout)
        self.listener = socket.socket(fileno=listener_fd)
        self._dir_fd = dir_fd
        self._lock_fd = lock_fd
        self._bound = tuple(bound)


def _log(message):
    """日誌放在可能阻塞的 I/O 之後，而且最多等 0.2 秒：stderr 卡住也不影響停止。"""
    worker = threading.Thread(target=lambda: os.write(2, message.encode()), daemon=True)
    worker.start()
    worker.join(0.2)


def emergency_cleanup(fds, bound, code):
    """不經 Python 物件、只用描述符：先關 listener、移除本次 inode，再（有界地）寫日誌，然後立即結束。"""
    try:
        os.close(fds['listener'])
    except OSError:
        pass
    try:
        info = os.stat('reader.sock', dir_fd=fds['socketDir'], follow_symlinks=False)
        if stat.S_ISSOCK(info.st_mode) and (info.st_dev, info.st_ino) == tuple(bound):
            os.unlink('reader.sock', dir_fd=fds['socketDir'])
    except OSError:
        pass
    try:
        _log(f'MONITOR_READER_STOPPED {code}\n')
    finally:
        os._exit(1)


class _Terminate(Exception):
    pass


def run(config):
    """回傳結束碼：0 收到 SIGTERM／SIGINT；1 停止條件成立或啟動失敗。
    就緒條件：listen 之後端點仍是本次 bind 的 inode，才經 ready pipe 告知監督程序；在那之前
    socket 的清理責任仍在監督程序。"""
    fds, bound = config['fds'], config['bound']
    try:
        identity = config['volume']
        endpoint = InheritedEndpoint(config['socketDir'], config['socketGroup'], config['allowedUids'],
                                     fds['listener'], fds['socketDir'], fds['lock'], bound, config['timeout'])
    except Exception:  # noqa: BLE001 — 接手失敗：仍由本行程回收本次端點
        emergency_cleanup(fds, bound, 'service_start_failed')
    code, reason = 0, None
    try:
        source = reader_source.VerifiedSource(
            config['mount'], identity['VolumeUUID'], config['trustedUids'],
            reader_source.held_probe(fds['mount'], config['mount'], identity))
        check = reader_source.held_volume_check(fds['mount'], config['mount'], identity)
        service = Service(source, check, Worker(fds['workerIn'], fds['workerOut']), config['root'], config['site'],
                          config['logicalRoot'])
        watchdog = Watchdog(lambda: emergency_cleanup(fds, bound, 'deadline_exceeded'))

        def handler(connection, deadline):
            watchdog.arm(deadline)
            try:
                service.handle(connection, deadline)
            finally:
                watchdog.disarm()

        def terminate(*_):
            raise _Terminate()
        signal.signal(signal.SIGTERM, terminate)
        signal.signal(signal.SIGINT, terminate)
        endpoint.listener.listen(4)  # 服務接手完成才開始接受連線
        identity_now = endpoint.socket_identity()
        rb.require(identity_now.get('exists') is True, 'reader_socket_identity')
        os.write(fds['ready'], b'READY\n')
        os.close(fds['ready'])
        while True:
            try:
                endpoint.serve_one(handler)
            except ServiceStop as error:
                code, reason = 1, error.code
                break
    except _Terminate:
        code = 0
    except Exception as error:  # noqa: BLE001
        code, reason = 1, getattr(error, 'code', 'service_failed')
    finally:
        try:
            endpoint.close()  # 先關 listener、移除本次 inode
        except Exception:  # noqa: BLE001
            code = code or 1
    if reason:
        _log(f'MONITOR_READER_STOPPED {reason}\n')
    return code


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('usage: reader_service.py <config-json>')
    try:
        configuration = json.loads(sys.argv[1])
    except ValueError:
        sys.exit(1)
    sys.exit(run(configuration))
