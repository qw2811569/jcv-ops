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

停止條件（鎖存）：卷失效、來源 I/O 逾期（poisoned）、worker 逾時／結束／協定錯誤、IPC 超量、整個請求超過
期限（watchdog）。停止時只經非阻塞的狀態 pipe 送出 `STOP <代碼>`，立即結束行程（結束碼 1）；listener 與
連線由核心關閉；收尾紀錄與 `MONITOR_READER_STOPPED <代碼>` 日誌由監督程序負責，socket 端點一律保留。
"""
import base64
import json
import os
import re
import select
import signal
import socket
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
        if time.monotonic() >= deadline:  # 緩衝區已有完整一行時，也不在期限後解析或派發
            raise ServiceStop('worker_timeout')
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
        if time.monotonic() >= deadline:
            raise ServiceStop('worker_timeout')
        try:
            message = json.loads(line)
        except ValueError:
            raise ServiceStop('worker_protocol')
        if not isinstance(message, dict):
            raise ServiceStop('worker_protocol')
        if time.monotonic() >= deadline:  # 解析完、交給呼叫端派發之前再核一次
            raise ServiceStop('worker_timeout')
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
                if time.monotonic() >= deadline:  # 派發任何來源操作之前
                    raise ServiceStop('worker_timeout')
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
    """launcher 已 bind（尚未 listen）的端點；沿用 SocketEndpoint 的授權與期限。服務從不呼叫 close()（不刪端點）。"""

    def __init__(self, directory, group, allowed_uids, listener_fd, dir_fd, lock_fd, bound, timeout):
        super().__init__(directory, group, allowed_uids, name='reader.sock', timeout=timeout)
        self.listener = socket.socket(fileno=listener_fd)
        self._dir_fd = dir_fd
        self._lock_fd = lock_fd
        self._bound = tuple(bound)

    def socket_identity(self):
        """#66 的身分檢查之外，端點名稱所指的檔案系統物件（不是 listener 的 socket fd）不得有延伸 ACL：以路徑讀 ACL，
        讀前讀後名稱都指向 launcher 取樣的 inode、ctime 不變（OPS-53／JO-4）。"""
        identity = super().socket_identity()
        if identity.get('exists'):
            rb.named_acl_absent(self._dir_fd, self.directory, self.name, self._bound, 'reader_socket_acl',
                                'socket_path_changed')
        return identity


def report(fds, text):
    """經狀態 pipe 告訴監督程序（READY／STOP <代碼>）。pipe 為非阻塞、訊息小於 PIPE_BUF：寫不進去就放棄，
    絕不因此延後退出。"""
    try:
        os.write(fds['status'], text.encode())
    except OSError:
        pass


def emergency_stop(fds, code, exit_code=1):
    """停止服務：只做一次非阻塞的狀態通知，立即結束行程。listener 與已接受的連線由核心隨行程結束關閉；
    收尾紀錄與日誌由監督程序（同一期限內）負責；socket 端點一律保留。"""
    report(fds, f'STOP {code}\n')
    os._exit(exit_code)


class _Terminate(Exception):
    pass


GO_TIMEOUT = 30.0


GO_PATTERN = re.compile(rb'^GO ([0-9]{1,20})\n$')  # 共同期限：monotonic 整數奈秒（兩端同一整數比較，不取整）
STOP_SIGNALS = {signal.SIGTERM, signal.SIGINT}


def wait_for_go(fd, timeout):
    """等監督程序送來一行 `GO <共同期限>`；回傳期限（`time.monotonic_ns()` 時基的整數奈秒），逾時、EOF、其他內容都回
    None。讀到第一個換行就判定：換行後還有資料（例如監督程序的停止位元組）也算內容不符，立即回 None。"""
    deadline = time.monotonic() + timeout
    data = b''
    while b'\n' not in data:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]:
            return None
        block = os.read(fd, 32)
        if not block:
            return None
        data += block
        if len(data) > 32:
            return None
    match = GO_PATTERN.match(data)
    return int(match.group(1)) if match else None


COMMIT = b'COMMIT\n'
ACK = b'ACK\n'
ACCEPTED = b'ACCEPTED'
NOT_ACCEPTED, ACCEPTED_DISPATCH, ACCEPTED_UNREPORTED = 'not-accepted', 'accepted', 'accepted-unreported'


def accepted_line(proven_ns):
    """`ACCEPTED <t2>`：t2 是 `ACK` 寫完之後才讀的 monotonic 整數奈秒，證明 `ACK` 在 t2 之前已入列。"""
    return ACCEPTED + b' %d\n' % proven_ns


def _write_all_or_nothing(fd, line):
    try:
        return os.write(fd, line) == len(line)
    except OSError:
        return False


def accept_commit(fds, deadline_ns):
    """ARMED 之後的提交接受（服務端；只有服務能接受）。共同期限 deadline_ns 是 monotonic 整數奈秒，沒有寬限。

    控制 pipe 是監督程序與服務共用的排序點：監督程序只寫 `COMMIT`；它收到的停止訊號在送達當下由 C 層 wakeup fd
    寫一個位元組進同一條 pipe；它結束時 pipe 會 EOF。檢查（全部在擋下本身停止訊號的區間內）：
    1. 期限內讀到恰好 `COMMIT\\n`（前面或同一次讀到多的位元組＝停止已先到 → 不接受）；
    2. 接受點：不等待的 select 確認控制 pipe 上沒有後續資料、沒有 EOF（之前寫進 pipe 的停止都會被看到）；
    3. 之後本身沒有待處理的停止訊號、時鐘仍早於期限。
    這些都只是**檢查**，還不是接受。

    **有效接受（不可逆）**：服務把 `ACK` 寫進狀態 pipe（可觀測、核心排序、全有或全無），**寫完之後**才讀
    `t2 = monotonic_ns()`；`t2 < deadline_ns`（整數比較）就證明 `ACK` 在期限前已入列——接受在此成立，之後不再改判。
    `t2 >= deadline_ns`：無法證明 `ACK` 在期限前入列 → 不接受（NOT_ACCEPTED），不派發。
    接受成立後寫證據 `ACCEPTED <t2>`；寫入成功才派發（ACCEPTED_DISPATCH）。證據寫不出去（ACCEPTED_UNREPORTED）：
    接受已發生但監督程序看不到，服務不派發、停止（監督程序記為證據不足，不宣告 READY）。
    監督程序只憑 `ACK` 之後、`t2 < 期限` 的 `ACCEPTED <t2>` 宣告 READY，讀到的早晚不影響；見
    reader_launch.await_armed_and_commit。遮罩期間到達的停止訊號在解除遮罩後照常處理（屬接受後的停止）。"""
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        control = fds['control']
        data = b''
        while len(data) < len(COMMIT):
            left = (deadline_ns - time.monotonic_ns()) / 1e9
            if left <= 0 or not select.select([control], [], [], left)[0]:
                return NOT_ACCEPTED
            block = os.read(control, 64)
            if not block:
                return NOT_ACCEPTED
            data += block
            if data != COMMIT[:len(data)]:  # 多讀到或內容不符（含停止位元組）：不接受
                return NOT_ACCEPTED
        if select.select([control], [], [], 0)[0]:  # 接受點：之後若有任何資料或 EOF，就是停止已先到
            return NOT_ACCEPTED
        if signal.sigpending() & STOP_SIGNALS or time.monotonic_ns() >= deadline_ns:
            return NOT_ACCEPTED
        if not _write_all_or_nothing(fds['status'], ACK):
            return NOT_ACCEPTED
        proven_ns = time.monotonic_ns()  # ACK 寫完之後才讀：ACK 入列時間的上界
        if proven_ns >= deadline_ns:
            return NOT_ACCEPTED          # 無法證明在期限前入列：不接受
        # ---- 接受在此成立（不可逆）；以下只是回報與派發的前提 ----
        if not _write_all_or_nothing(fds['status'], accepted_line(proven_ns)):
            return ACCEPTED_UNREPORTED
        return ACCEPTED_DISPATCH
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def run(config):
    """不返回：以 os._exit 結束（0：SIGTERM／SIGINT；1：停止條件或啟動失敗）。
    就緒條件：listen 之後端點仍符合 bind 後取樣的身分，才經狀態 pipe 回報 READY；收尾責任
    始終在監督程序。"""
    fds = config['fds']
    try:
        os.set_blocking(fds['status'], False)
    except OSError:
        os._exit(1)
    try:
        identity = config['volume']
        endpoint = InheritedEndpoint(config['socketDir'], config['socketGroup'], config['allowedUids'],
                                     fds['listener'], fds['socketDir'], fds['lock'], config['bound'], config['timeout'])
        exemption = config.get('sourceNoowners')
        if exemption is not None:  # 只有 launcher 判定為核准 noowners 來源時才有；這裡再核寫死的四個位置
            rb.require(reader_source.approved_noowners_source(config['mount'], identity['VolumeUUID'], config['root'],
                                                              config['site'], [reader_source.APPROVED_SOURCE_LOCK]),
                       'source_exception_invalid')
        source = reader_source.VerifiedSource(
            config['mount'], identity['VolumeUUID'], config['trustedUids'],
            reader_source.held_probe(fds['mount'], config['mount'], identity), noowners=exemption)
        check = reader_source.held_volume_check(fds['mount'], config['mount'], identity)
        service = Service(source, check, Worker(fds['workerIn'], fds['workerOut']), config['root'], config['site'],
                          config['logicalRoot'])
        watchdog = Watchdog(lambda: emergency_stop(fds, 'deadline_exceeded'))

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
        report(fds, 'READY\n')
        # 監督程序證明端點身分、確認沒有停止請求後才送 GO；之前不派發任何請求（連線只在 backlog 等候）。
        go_deadline = wait_for_go(fds['control'], GO_TIMEOUT)
        if go_deadline is None:
            emergency_stop(fds, 'endpoint_not_confirmed')
        # 就緒只經狀態 pipe（單一有界通道）回報一行 ARMED，由監督程序依共同期限與停止／退出狀態裁決；
        # 收到 COMMIT 才派發，收不到就停止
        report(fds, 'ARMED\n')
        outcome = accept_commit(fds, go_deadline)  # 同一個絕對期限、停止優先；只有接受且證據已寫出才派發
        if outcome == NOT_ACCEPTED:
            emergency_stop(fds, 'ready_not_committed')
        if outcome != ACCEPTED_DISPATCH:
            emergency_stop(fds, 'accepted_report_failed')
        while True:
            try:
                endpoint.serve_one(handler)
            except ServiceStop as error:
                emergency_stop(fds, error.code)
    except _Terminate:
        emergency_stop(fds, 'terminated', 0)
    except BaseException as error:  # noqa: BLE001
        emergency_stop(fds, getattr(error, 'code', 'service_failed'))


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('usage: reader_service.py <config-json>')
    try:
        configuration = json.loads(sys.argv[1])
    except ValueError:
        sys.exit(1)
    run(configuration)
