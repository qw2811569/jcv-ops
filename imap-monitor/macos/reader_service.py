#!/usr/bin/env python3
"""OPS-53 reader 續段：macOS reader 服務（由 reader_launch.py 在 sandbox 內 exec）。

wire format 沿用上游 `monitor-reader.mjs`，沒有改：
- 客戶端送一行 JSON `{"command": <指令>}`；超過 256 bytes 即斷線、不回應；
- 成功回 `{"data":<base64>}\\n`，失敗回 `{"error":"READER_UNAVAILABLE"}\\n`；回應上限 12 MiB。

加上 #66 的防禦邊界：
- socket 端點由 launcher 以 `SocketEndpoint.listen()` 建立（0660 直接 bind、就緒前核端點），
  本服務只移除本次 bind 的 inode；
- 每個連線先以 kernel peer UID 授權（未授權直接關閉、不回應）；
- 從 accept 起算的共用絕對期限涵蓋接收、來源讀取、worker 執行與回應；
- 來源只經 `VerifiedSource`（fd-relative、逐層信任、讀後複核）；
- 每個請求不論成敗，最後都做卷檢查；卷失效、來源 poisoned、worker 逾時或異常即停止服務。

指令的語義（讀哪些檔、怎麼驗、回什麼）由上游原碼決定：本服務只把該指令會讀到的來源
內容放進私有快照，交給 `reader_worker.mjs` 以上游 `createLocalReader` 執行。
"""
import base64
import json
import os
import re
import select
import shutil
import signal
import socket
import stat
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reader_boundary as rb  # noqa: E402
import reader_source  # noqa: E402

MAX_REQUEST = 256                 # 上游：Buffer.byteLength(input) > 256 即斷線
MAX_REPLY = 12 * 1024 * 1024      # 上游 MAX_REPLY
MAX_FILE = 8 * 1024 * 1024        # 上游 localBytes 預設上限
MAX_ATTEMPT_FILES = 8192          # 上游 MAX_ATTEMPT_FILES
MAX_RELEASES = 1024               # 上游 release-ids 上限
UNAVAILABLE = b'{"error":"READER_UNAVAILABLE"}\n'
ID = r'\d{8}-\d{4}-[a-f0-9]{8}'
# 與上游 validCommand 相同的樣式（test_reader_service 以上游函式逐例比對）。
COMMAND = re.compile(r'^(?:latest|status|calls|quota|run|attempt-files|release-ids|attempt [a-f0-9-]{36}-(?:start|finish|busy)\.json'
                     r'|(?:manifest|release|packet|release-path) ' + ID + r')$')
FIXED_FILES = {'status': ('site', 'status.json'), 'calls': ('root', 'state/finmind-calls.json'),
               'quota': ('root', 'state/finmind-quota.json'), 'run': ('root', 'runs/latest.json')}


class ServiceStop(Exception):
    """服務必須停止（不再採用任何結果）。"""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def valid_command(command):
    return isinstance(command, str) and COMMAND.fullmatch(command) is not None and '\n' not in command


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


# ---- 快照：只放該指令會讀到的來源內容 ---------------------------------------------

class Snapshot:
    """在私有工作目錄（launcher 已核：本身分 0700、祖先可信、與程式／來源／socket 不重疊）建快照。"""

    def __init__(self, work_dir):
        self.work_dir = work_dir
        self.path = os.path.join(work_dir, 'snapshot')
        self.recorded = []  # (kind, side, relative, value) 供 latest 讀後複核

    def __enter__(self):
        rb.require(not os.path.lexists(self.path), 'snapshot_not_clean')
        os.mkdir(self.path, 0o700)
        for side in ('root', 'site'):
            os.mkdir(os.path.join(self.path, side), 0o700)
        return self

    def __exit__(self, *exc):
        try:
            shutil.rmtree(self.path)
        except OSError:
            raise ServiceStop('snapshot_cleanup_failed')
        return False

    def _target(self, side, relative):
        parts = rb.validate_relative(relative)
        directory = os.path.join(self.path, side, *parts[:-1])
        os.makedirs(directory, 0o700, exist_ok=True)
        return os.path.join(directory, parts[-1])

    def file(self, side, relative, data):
        target = self._target(side, relative)
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(data)
        self.recorded.append(('file', side, relative, data))

    def link(self, side, relative, target):
        os.symlink(target, self._target(side, relative))
        self.recorded.append(('link', side, relative, target))

    def listing(self, side, relative, entries):
        directory = os.path.join(self.path, side, *rb.validate_relative(relative))
        os.makedirs(directory, 0o700, exist_ok=True)
        for name, kind in entries:
            rb.require('/' not in name and name not in {'', '.', '..'}, 'listing_name_invalid')
            target = os.path.join(directory, name)
            if kind == 'file':
                os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
            elif kind == 'dir':
                os.mkdir(target, 0o700)
            else:  # symlink 與其他類型：上游 isFile()／isDirectory() 都是 false
                os.symlink('.', target)


class Service:
    def __init__(self, source, volume_check, worker, work_dir, root_rel, site_rel, logical_root, timeout=20.0):
        self.source = source
        self.volume_check = volume_check
        self.worker = worker
        self.work_dir = work_dir
        self.root_rel = root_rel
        self.site_rel = site_rel
        self.logical_root = rb.canonical_absolute(logical_root, 'logical_root_invalid')
        self.timeout = timeout

    def _rel(self, side, relative):
        return f'{self.root_rel if side == "root" else self.site_rel}/{relative}'

    def _read(self, snap, side, relative, max_bytes, deadline):
        snap.file(side, relative, self.source.read(self._rel(side, relative), max_bytes, deadline))

    def build(self, snap, command, deadline):
        """上游 createLocalReader 對這個指令會碰到的來源，逐一經 VerifiedSource 讀進快照。
        少放的東西會讓上游在快照上失敗（fail closed），不會改讀別處。"""
        self.source.require_directory(self.root_rel, deadline)  # 上游每個指令先 directory(root)
        if command in FIXED_FILES:
            side, relative = FIXED_FILES[command]
            if side == 'site':
                self.source.require_directory(self.site_rel, deadline)
            self._read(snap, side, relative, MAX_FILE, deadline)
        elif command == 'attempt-files':
            snap.listing('root', 'runs/attempts',
                         self.source.list_directory(self._rel('root', 'runs/attempts'), MAX_ATTEMPT_FILES, deadline))
        elif command.startswith('attempt '):
            name = command[len('attempt '):]
            self._read(snap, 'root', f'runs/attempts/{name}', 256 * 1024 if name.endswith('-finish.json') else 4096,
                       deadline)
        elif command == 'release-ids':
            self.source.require_directory(self.site_rel, deadline)
            snap.listing('site', 'releases', self.source.list_directory(self._rel('site', 'releases'), MAX_RELEASES, deadline))
        elif command == 'latest':
            self.source.require_directory(self.site_rel, deadline)
            target = self.source.read_link(self._rel('site', 'current'), deadline)
            snap.link('site', 'current', target)
            self._read(snap, 'site', 'status.json', MAX_FILE, deadline)
            match = re.fullmatch(r'releases/(' + ID + ')', target)
            if match:  # 指標格式不對時只放指標與 status，由上游拒絕
                release = match.group(1)
                self._read(snap, 'root', f'manifests/{release}.json', MAX_FILE, deadline)
                self._read(snap, 'site', f'releases/{release}/release.json', MAX_FILE, deadline)
                self._read(snap, 'site', f'releases/{release}/packet.json', MAX_FILE, deadline)
        else:
            kind, release = command.split(' ', 1)
            if kind == 'manifest':
                self._read(snap, 'root', f'manifests/{release}.json', MAX_FILE, deadline)
            elif kind in {'release', 'packet'}:
                self._read(snap, 'site', f'releases/{release}/{kind}.json', MAX_FILE, deadline)
            # release-path 不讀檔（上游只回邏輯路徑）

    def reverify(self, snap, deadline):
        """latest：上游在同一次指令內重讀並比對；快照上這一步必然相同，所以在來源上重做一次。"""
        for kind, side, relative, value in snap.recorded:
            if kind == 'file':
                again = self.source.read(self._rel(side, relative), max(len(value), 1), deadline)
            else:
                again = self.source.read_link(self._rel(side, relative), deadline)
            rb.require(again == value, 'snapshot_racing')

    def answer(self, command, deadline):
        """回傳要送出的整行回應（bytes）。來源或 worker 失效時拋 ServiceStop。"""
        try:
            with Snapshot(self.work_dir) as snap:
                self.build(snap, command, deadline)
                data = self.worker.call(snap.path, command, self.logical_root, deadline)
                if data is not None and command == 'latest':
                    self.reverify(snap, deadline)
        except rb.BoundaryError as error:
            if error.code in {'source_timeout', 'source_poisoned'} or self.source.poisoned:
                raise ServiceStop(error.code)
            data = None
        except OSError:
            raise ServiceStop('snapshot_failed')
        finally:
            # 不論成功或失敗，都確認卷仍是同一個；否則停止，不再服務。
            try:
                self.volume_check()
            except rb.BoundaryError as error:
                raise ServiceStop(error.code)
        if data is None:
            return UNAVAILABLE
        line = b'{"data":"' + base64.b64encode(data) + b'"}\n'
        return line if len(line) <= MAX_REPLY else UNAVAILABLE

    def handle(self, connection, deadline):
        """SocketEndpoint.serve_one 的 handler：peer UID 已核。期限從 accept 起算。"""
        raw = b''
        while b'\n' not in raw:
            connection.settimeout(rb.remaining(deadline, 'request_timeout'))
            try:
                block = connection.recv(MAX_REQUEST + 1)
            except socket.timeout:
                raise rb.BoundaryError('request_timeout')
            rb.require(block, 'short_read')
            raw += block
            if len(raw.decode('utf-8', errors='replace').encode()) > MAX_REQUEST:
                raise rb.BoundaryError('request_too_large')  # 上游：直接斷線、不回應
        command = parse_request(raw)
        reply = UNAVAILABLE if command is None else self.answer(command, deadline)
        rb.send_all(connection, reply, deadline)
        try:
            connection.shutdown(socket.SHUT_WR)
        except OSError:
            pass


# ---- worker（sandbox 內的上游 Node 程式）---------------------------------------------

class Worker:
    def __init__(self, request_fd, reply_fd):
        self.request_fd = request_fd
        self.reply_fd = reply_fd
        self.buffer = b''

    def _line(self, deadline, limit):
        while b'\n' not in self.buffer:
            left = deadline - time.monotonic()
            if left <= 0:
                raise ServiceStop('worker_timeout')
            ready, _, _ = select.select([self.reply_fd], [], [], left)
            if not ready:
                raise ServiceStop('worker_timeout')
            block = os.read(self.reply_fd, 65536)
            if not block:
                raise ServiceStop('worker_exited')
            self.buffer += block
            if len(self.buffer) > limit:
                raise ServiceStop('worker_reply_too_large')
        line, self.buffer = self.buffer.split(b'\n', 1)
        return line

    def ready(self, deadline):
        return json.loads(self._line(deadline, 65536))

    def call(self, snapshot, command, logical_root, deadline):
        request = json.dumps({'snapshot': snapshot, 'command': command, 'logicalRoot': logical_root}).encode() + b'\n'
        view = memoryview(request)
        while view:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([], [self.request_fd], [], left)[1]:
                raise ServiceStop('worker_timeout')
            try:
                view = view[os.write(self.request_fd, view):]
            except BrokenPipeError:
                raise ServiceStop('worker_exited')
        try:
            reply = json.loads(self._line(deadline, MAX_REPLY * 2))
        except ValueError:
            raise ServiceStop('worker_protocol')
        if not isinstance(reply, dict) or len(reply) != 1:
            raise ServiceStop('worker_protocol')
        if 'error' in reply:
            return None
        if not isinstance(reply.get('data'), str):
            raise ServiceStop('worker_protocol')
        return base64.b64decode(reply['data'], validate=True)


# ---- 服務主迴圈 ---------------------------------------------------------------------

class InheritedEndpoint(rb.SocketEndpoint):
    """launcher 已 listen 的端點；沿用 SocketEndpoint 的授權、期限與「只移除本次 inode」清理。"""

    def __init__(self, directory, group, allowed_uids, listener_fd, dir_fd, lock_fd, bound, timeout):
        super().__init__(directory, group, allowed_uids, name='reader.sock', timeout=timeout)
        self.listener = socket.socket(fileno=listener_fd)
        self._dir_fd = dir_fd
        self._lock_fd = lock_fd
        self._bound = tuple(bound)


class _Terminate(Exception):
    pass


def run(config):
    """回傳結束碼：0 收到 SIGTERM／SIGINT；1 停止條件成立。"""
    identity = config['volume']
    source = reader_source.VerifiedSource(
        config['mount'], identity['VolumeUUID'], config['trustedUids'],
        reader_source.held_probe(config['fds']['mount'], config['mount'], identity))
    check = reader_source.held_volume_check(config['fds']['mount'], config['mount'], identity)
    endpoint = InheritedEndpoint(config['socketDir'], config['socketGroup'], config['allowedUids'],
                                 config['fds']['listener'], config['fds']['socketDir'], config['fds']['lock'],
                                 config['bound'], config['timeout'])
    service = Service(source, check, Worker(config['fds']['workerIn'], config['fds']['workerOut']), config['workDir'],
                      config['root'], config['site'], config['logicalRoot'], timeout=config['timeout'])

    def terminate(*_):
        raise _Terminate()
    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    code = 0
    try:
        while True:
            try:
                endpoint.serve_one(service.handle)
            except ServiceStop as error:
                sys.stderr.write(f'MONITOR_READER_STOPPED {error.code}\n')
                code = 1
                break
    except _Terminate:
        code = 0
    finally:
        try:
            endpoint.close()
        except Exception:  # noqa: BLE001
            code = code or 1
    return code


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('usage: reader_service.py <config-json>')
    sys.exit(run(json.loads(sys.argv[1])))
