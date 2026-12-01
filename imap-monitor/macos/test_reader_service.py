#!/usr/bin/env python3
"""OPS-53 reader 續段：reader 服務的離線正反測（合成資料、真 Unix socket、真 Node worker）。

先在 `imap-monitor/macos/upstream` 跑 `npm ci --ignore-scripts`，再跑
`python3 -B imap-monitor/macos/test_reader_service.py`。macOS、Linux 都可跑。

證據等級：
- 卷身分與掛載根判斷在這裡是注入的 fake（mock；暫存目錄不是掛載根）。真卷在
  test_reader_launch.py 的 DiskImageReader。其餘都是真的：fd-relative 操作與信任前提、kernel
  peer UID、共用期限、worker（上游原碼，檔案系統呼叫經 IPC）。
- peer UID 的「未授權」以「核准集合不含本身分」與「requester 預期的 reader uid 不是本身分」
  模擬（同一 uid，不能建第二個帳號）。
"""
import base64
import errno
import hashlib
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import reader_bootstrap as boot  # noqa: E402
import reader_boundary as rb  # noqa: E402
import reader_client  # noqa: E402
import reader_protocol as rp  # noqa: E402
import reader_service as rs  # noqa: E402
import reader_source  # noqa: E402

FIXTURE = HERE / 'reader_port_fixture.mjs'
NODE = shutil.which('node')
NODE = os.path.realpath(NODE) if NODE else None
TRUSTED = (0, os.geteuid())
ME = os.geteuid()
LOGICAL = '/var/lib/jcv-imap'
RELEASE_ID = '20261022-1930-0a1b2c3d'
UUID = '11111111-2222-3333-4444-555555555555'
CLT_PYTHON = '/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/Resources/Python.app/Contents/MacOS/Python'


def ready():
    return NODE is not None and (HERE / 'upstream/node_modules').is_dir()


def fingerprint(root):
    rows = {}
    for path in sorted(Path(root).rglob('*')):
        info = os.lstat(path)
        row = [stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode), info.st_ino, info.st_mtime_ns, info.st_ctime_ns]
        if stat.S_ISREG(info.st_mode):
            row.append(hashlib.sha256(path.read_bytes()).hexdigest())
        elif stat.S_ISLNK(info.st_mode):
            row.append(os.readlink(path))
        rows[str(path.relative_to(root))] = row
    return rows


def fake_probe(fd, mount_point, deadline):
    """mock：暫存目錄不是掛載根，以固定身分代替 diskutil／fstatfs。"""
    rb.remaining(deadline, 'source_timeout')
    return {'MountPoint': mount_point, 'VolumeUUID': UUID, 'fsid': (1, 2)}


def raw_exchange(path, payload, timeout=10):
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(timeout)
    client.connect(str(path))
    data = b''
    try:
        client.sendall(payload)
        client.shutdown(socket.SHUT_WR)
        while True:
            block = client.recv(65536)
            if not block:
                break
            data += block
    except OSError as error:  # 伺服端已關閉：重置、管線中斷、未連線都算沒拿到資料
        if error.errno not in {errno.ECONNRESET, errno.EPIPE, errno.ENOTCONN}:
            raise
    finally:
        client.close()
    return data


class FakeWorker:
    """模擬異常 worker：依腳本送出 IPC 行（用來驗服務端的上限、拒絕與背壓）。
    stop_reading_after：送出第 n 行（從 0 起算）之後不再讀服務的回覆（模擬 worker 不消耗 pipe）。"""

    def __init__(self, test, lines, stop_reading_after=None):
        request_r, self.request_w = os.pipe()
        self.reply_r, reply_w = os.pipe()
        self.received = []

        def run():
            reader = os.fdopen(request_r, 'rb')
            writer = os.fdopen(reply_w, 'wb')
            reader.readline()  # request
            for index, line in enumerate(lines):
                writer.write(json.dumps(line).encode() + b'\n')
                writer.flush()
                if stop_reading_after is not None and index >= stop_reading_after:
                    continue
                if line.get('type') == 'op':
                    self.received.append(json.loads(reader.readline()))
            time.sleep(30)
        threading.Thread(target=run, daemon=True).start()
        test.addCleanup(lambda: [os.close(fd) for fd in (self.request_w, self.reply_r) if not _closed(fd)])
        self.worker = rs.Worker(self.request_w, self.reply_r)


def _closed(fd):
    try:
        os.fstat(fd)
        return False
    except OSError:
        return True


class Harness:
    """合成來源、真 worker、真 SocketEndpoint，服務在背景執行緒。"""

    def make(self, logical=LOGICAL, allowed=(ME,), timeout=3.0, volume_check=None, worker=None, probe=None):
        os.umask(0o022)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53s-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.mount = self.base / 'vol'
        out = subprocess.run([NODE, str(FIXTURE), 'write', str(self.mount / 'producer'), str(self.mount / 'site'),
                              logical or str(self.mount / 'producer')], check=True, capture_output=True, timeout=60)
        result = json.loads(out.stdout)
        self.expected = {k: base64.b64decode(v) for k, v in result['expected'].items()}
        self.outside = result['outside']
        self.source = reader_source.VerifiedSource(str(self.mount), UUID, TRUSTED, probe or fake_probe,
                                                   mount_root=lambda fd, parent: True)
        if worker is None:
            process = subprocess.Popen([NODE, str(HERE / 'reader_worker.mjs')], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, cwd='/')
            self.addCleanup(lambda: (process.kill(), process.wait()))
            worker = rs.Worker(process.stdin.fileno(), process.stdout.fileno())
            hello = worker.ready(time.monotonic() + 30)
            self.assertEqual((hello['type'], hello['shim']), ('ready', True))
        self.requests = []
        real_run = rs.Service.run_command

        def counted(service, command, deadline):
            self.requests.append(command)
            return real_run(service, command, deadline)
        self.service = rs.Service(self.source, volume_check or (lambda: None), worker, 'producer', 'site',
                                  logical or str(self.mount / 'producer'))
        self.service.run_command = lambda command, deadline: counted(self.service, command, deadline)
        self.endpoint = rb.SocketEndpoint(str(self.base / 'r'), os.getegid(), allowed, timeout=timeout)
        self.endpoint.listen()
        self.socket = self.base / 'r' / 'reader.sock'
        self.results, self.stopped, self.halt = [], [], threading.Event()

        def loop():
            while not self.halt.is_set():
                try:
                    code = self.endpoint.serve_one(self.service.handle)
                except rs.ServiceStop as error:
                    self.stopped.append(error.code)
                    self.endpoint.close()
                    return
                if code != 'accept_timeout':
                    self.results.append(code)
            self.endpoint.close()
        thread = threading.Thread(target=loop, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.halt.set(), thread.join(timeout + 5)))
        self.thread = thread

    def ask(self, command):
        try:
            return reader_client.request(str(self.socket), command, ME, timeout=10)
        except reader_client.ReaderError as error:
            return error.code

    def wait_stopped(self, timeout=15):
        self.thread.join(timeout)
        self.assertFalse(self.thread.is_alive())

    def kinds(self):
        return [op for op, _ in self.service.operations]


@unittest.skipUnless(ready(), 'run npm ci --ignore-scripts in imap-monitor/macos/upstream first')
class Protocol(Harness, unittest.TestCase):
    def test_every_fixed_command_returns_upstream_bytes_through_peer_checked_client(self):
        self.make()
        self.assertEqual(len(self.expected), 14)
        for command, data in self.expected.items():
            self.assertEqual(self.ask(command), data, command)
        self.assertEqual(json.loads(self.ask(f'release-path {RELEASE_ID}'))['path'], f'{LOGICAL}/site/releases/{RELEASE_ID}')
        self.assertEqual(stat.S_IMODE(os.lstat(self.socket).st_mode), 0o660)

    def test_upstream_original_client_is_wire_compatible(self):
        self.make()
        for command in ['status', 'latest', 'attempt-files', f'packet {RELEASE_ID}']:
            out = subprocess.run([NODE, str(FIXTURE), 'request', str(self.socket), command], check=True,
                                 capture_output=True, timeout=30)
            self.assertEqual(base64.b64decode(json.loads(out.stdout)['data']), self.expected[command], command)

    def test_raw_replies_match_the_upstream_server_byte_for_byte(self):
        # 對照組：上游原 startReader 讀同一棵合成目錄（邏輯根＝實體根，與上游相同）。
        self.make(logical=None)
        upstream_socket = self.base / 'up.sock'
        upstream = subprocess.Popen([NODE, str(FIXTURE), 'serve-upstream', str(upstream_socket),
                                     str(self.mount / 'producer'), str(self.mount / 'site')],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: (upstream.kill(), upstream.wait()))
        self.assertEqual(upstream.stdout.readline().strip(), b'READY')
        corpus = [json.dumps({'command': c}).encode() + b'\n' for c in self.expected]
        corpus += [b'not json\n', b'{"command":"status","extra":1}\n', b'{"command":"cat /etc/passwd"}\n',
                   b'{"command":"attempt ../../secret.json"}\n', b'{"command":"status"}\njunk', b'NaN\n', b'"command"\n',
                   b'{"command":"status","command":"calls"}\n', b' {"command" : "status"} \n', b'\xff\xfe\n',
                   b'{"command":"' + b'x' * 300 + b'"}\n', b'{"command":7}\n', b'[]\n',
                   json.dumps({'command': f'manifest {RELEASE_ID[:-1]}z'}).encode() + b'\n',
                   json.dumps({'command': 'manifest ２０２６１０２２-1930-0a1b2c3d'}).encode() + b'\n',
                   json.dumps({'command': 'attempt 00000000-0000-0000-0000-000000000000-start.json'}).encode() + b'\n']
        for payload in corpus:
            self.assertEqual(raw_exchange(self.socket, payload), raw_exchange(upstream_socket, payload), payload[:60])

    def test_command_whitelist_matches_upstream_validCommand_including_non_ascii_digits(self):
        self.make()
        corpus = list(self.expected) + ['', 'status ', ' status', 'Status', 'latest\n', 'attempt x-start.json',
                                        'attempt ' + 'a' * 36 + '-start.json', 'attempt ' + 'g' * 36 + '-start.json',
                                        f'manifest {RELEASE_ID}x', f'packet {RELEASE_ID.upper()}', 'release-ids ',
                                        'manifest 20261322-9999-0a1b2c3d', 'manifest ٢٠٢٦١٠٢٢-١٩٣٠-0a1b2c3d',
                                        'packet ２０２６１０２２-1930-0a1b2c3d', 'release-path 2026102２-1930-0a1b2c3d']
        out = subprocess.run([NODE, str(FIXTURE), 'valid', json.dumps(corpus)], check=True, capture_output=True, timeout=30)
        self.assertEqual([rp.valid_command(c) for c in corpus], json.loads(out.stdout))


@unittest.skipUnless(ready(), 'run npm ci --ignore-scripts in imap-monitor/macos/upstream first')
class ReadOrder(Harness, unittest.TestCase):
    """服務只在上游發出呼叫時操作；上游拒絕的那一步之後不再開檔。"""

    def test_rejected_attempt_name_opens_nothing(self):
        self.make()
        self.assertEqual(self.ask('attempt 00000000-0000-0000-0000-000000000000-start.json'), 'MONITOR_READER_UNAVAILABLE')
        self.assertEqual(self.service.operations, [('lstat', 'producer')])

    def test_invalid_status_stops_latest_before_any_release_file(self):
        self.make()
        (self.mount / 'site/status.json').write_text(json.dumps({'schema': 'imap.status/v1', 'status': 'bogus'}))
        self.assertEqual(self.ask('latest'), 'MONITOR_READER_UNAVAILABLE')
        touched = [path for _, path in self.service.operations]
        self.assertIn('site/status.json', touched)
        self.assertFalse([path for path in touched if 'manifests' in path or path.endswith(('release.json', 'packet.json'))],
                         self.service.operations)

    def test_latest_keeps_upstream_final_order_status_then_current(self):
        self.make()
        self.assertEqual(self.ask('latest'), self.expected['latest'])
        operations = self.service.operations
        reads = [index for index, (op, _) in enumerate(operations) if op == 'read']
        self.assertEqual(operations[reads[-1]], ('read', 'site/status.json'))
        self.assertEqual(operations[-1], ('readlink', 'site/current'))
        self.assertLess(reads[-1], len(operations) - 1)

    def test_release_switch_during_latest_is_refused_by_upstream_reread(self):
        self.make()
        real_read = self.source.read_open
        count = {'status': 0}

        def racing(handle, deadline):
            data = real_read(handle, deadline)
            if handle.relative == 'site/status.json':
                count['status'] += 1
                if count['status'] == 1:  # 上游第一次讀 status 之後，producer 改了 status
                    path = self.mount / 'site/status.json'
                    path.write_bytes(path.read_bytes().replace(b'"OK"', b'"OX"'))
            return data
        self.source.read_open = racing
        self.assertEqual(self.ask('latest'), 'MONITOR_READER_UNAVAILABLE')
        self.assertEqual(count['status'], 2)  # 上游第二次讀 status 時發現不同

    def test_paths_outside_the_roots_and_reads_without_open_are_refused_without_touching_the_source(self):
        fake = FakeWorker(self, [{'type': 'op', 'op': 'lstat', 'path': '/etc'},
                                 {'type': 'op', 'op': 'read', 'handle': 99, 'size': 10},
                                 {'type': 'op', 'op': 'close', 'handle': 'x'},
                                 {'type': 'op', 'op': 'next', 'handle': 1},
                                 {'type': 'op', 'op': 'lstat', 'path': f'{LOGICAL}/../etc'},
                                 {'type': 'op', 'op': 'unlink', 'path': f'{LOGICAL}/runs/latest.json'},
                                 {'type': 'done', 'error': 'MONITOR_INPUT_INVALID'}])
        self.make(worker=fake.worker)
        before = fingerprint(self.mount)
        self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
        self.assertEqual([message['ok'] for message in fake.received], [False] * 6)
        self.assertEqual(self.service.operations, [('unlink', 'producer/runs/latest.json')])
        self.assertEqual(fingerprint(self.mount), before)

    def test_every_read_follows_an_open_and_a_close_on_the_same_handle(self):
        self.make()
        self.assertEqual(self.ask('latest'), self.expected['latest'])
        operations = self.service.operations
        for index, (op, path) in enumerate(operations):
            if op == 'open':
                self.assertEqual(operations[index + 1:index + 3], [('read', path), ('close', path)])
        self.assertEqual(sum(op == 'read' for op, _ in operations), sum(op == 'open' for op, _ in operations))

    def test_opendir_reads_one_entry_and_stops_when_upstream_rejects_it(self):
        self.make()
        attempts = self.mount / 'producer/runs/attempts'
        for path in attempts.iterdir():
            path.unlink()
        for index in range(20):
            (attempts / f'not-an-attempt-{index}.json').write_text('{}')
        self.assertEqual(self.ask('attempt-files'), 'MONITOR_READER_UNAVAILABLE')
        kinds = self.kinds()
        self.assertEqual(kinds.count('next'), 1)
        self.assertEqual(kinds[-2:], ['next', 'closedir'])


@unittest.skipUnless(ready(), 'run npm ci --ignore-scripts in imap-monitor/macos/upstream first')
class PeerIdentity(Harness, unittest.TestCase):
    def test_unauthorized_requester_gets_no_bytes_and_no_read(self):
        self.make(allowed=(ME + 4242,))
        self.assertEqual(raw_exchange(self.socket, b'{"command":"status"}\n'), b'')
        self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
        time.sleep(0.2)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.results[:2], ['unauthorized', 'unauthorized'])

    def test_requester_refuses_a_reader_with_an_unexpected_uid_before_sending(self):
        self.make()
        with self.assertRaises(reader_client.ReaderError) as caught:
            reader_client.request(str(self.socket), 'status', ME + 4242, timeout=5)
        self.assertEqual(caught.exception.code, 'MONITOR_READER_UNAVAILABLE')
        time.sleep(0.2)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.results, ['short_read'])  # 伺服端連一個 byte 都沒收到

    def test_client_rejects_invalid_commands_without_connecting(self):
        for command in ['cat /etc/passwd', 'manifest ２０２６１０２２-1930-0a1b2c3d']:
            with self.assertRaises(reader_client.ReaderError) as caught:
                reader_client.request('/nonexistent/reader.sock', command, ME)
            self.assertEqual(caught.exception.code, 'MONITOR_READER_INVALID')

    def _node_client(self, overrides):
        options = dict(self.client_options)
        options.update(overrides)
        script = ("import { createVerifiedReaderClient } from %s;"
                  "const client = createVerifiedReaderClient(%s);"
                  "try { console.log(JSON.stringify({ data: (await client('status')).toString('base64') })); }"
                  "catch (e) { console.log(JSON.stringify({ error: e.message })); }") % (
            json.dumps((self.program / 'reader_client.mjs').as_uri()), json.dumps(options))
        return json.loads(subprocess.run([NODE, '--input-type=module', '-e', script], check=True, capture_output=True,
                                         timeout=120).stdout)

    @unittest.skipUnless(os.path.isfile(CLT_PYTHON) and os.path.exists('/usr/bin/perl'),
                         '需要 root 擁有、可整棵驗證的 Python runtime（macOS Command Line Tools）')
    def test_node_requester_runs_its_helper_through_the_same_trust_chain(self):
        # helper 與入口要放在只有信任身分可改的位置：把程式樹複製到 umask 022 的暫存目錄。
        python = os.path.realpath(CLT_PYTHON)
        prefix = os.path.realpath(os.path.join(python, '../../../../..'))  # …/Versions/3.9（Resources/Python.app/Contents/MacOS/Python 往上五層）
        self.make()
        self.program = self.base / 'prog'
        shutil.copytree(HERE, self.program, symlinks=True, ignore=shutil.ignore_patterns('__pycache__', '.tmp'))
        helper = hashlib.sha256(''.join(
            f'{name}\0{hashlib.sha256((self.program / name).read_bytes()).hexdigest()}\n'
            for name in ['reader_client.py', 'reader_protocol.py', 'reader_boundary.py']).encode()).hexdigest()
        self.client_options = {
            'socketFile': str(self.socket), 'serverUid': ME, 'trustedUids': list(TRUSTED),
            'entrySha256': hashlib.sha256((self.program / 'reader_entry.pl').read_bytes()).hexdigest(),
            'python': python, 'pythonSha256': hashlib.sha256(Path(python).read_bytes()).hexdigest(),
            'pythonPrefix': prefix, 'pythonPrefixDigest': boot.runtime_digest(prefix, TRUSTED), 'helperDigest': helper}
        ok = self._node_client({})
        # helper 目錄出現 bytecode 快取：入口拒絕（直譯器只執行剛驗過的來源）。
        (self.program / '__pycache__').mkdir()
        self.assertEqual(self._node_client({}), {'error': 'MONITOR_READER_UNAVAILABLE'})
        os.rmdir(self.program / '__pycache__')
        self.assertEqual(base64.b64decode(ok['data']), self.expected['status'], ok)
        seen = len(self.results)
        unavailable = {'error': 'MONITOR_READER_UNAVAILABLE'}
        self.assertEqual(self._node_client({'serverUid': ME + 4242}), unavailable)
        for change in [{'helperDigest': '0' * 64}, {'entrySha256': '0' * 64}, {'pythonSha256': '0' * 64},
                       {'pythonPrefixDigest': '0' * 64}, {'pythonPrefix': os.path.dirname(prefix)}]:
            self.assertEqual(self._node_client(change), unavailable, change)
        os.chmod(self.program, 0o775)  # helper／入口所在目錄群組可寫：不信任
        self.assertEqual(self._node_client({}), unavailable)
        os.chmod(self.program, 0o755)
        time.sleep(0.2)
        # 只有 reader uid 不符的那一次連上了（伺服端收不到任何 byte）；其餘都在連線前就拒絕。
        self.assertEqual(self.results[seen:], ['short_read'])


@unittest.skipUnless(ready(), 'run npm ci --ignore-scripts in imap-monitor/macos/upstream first')
class SourceBoundary(Harness, unittest.TestCase):
    def test_full_sweep_is_read_only(self):
        self.make()
        before = fingerprint(self.mount)
        for _ in range(2):
            for command in self.expected:
                self.ask(command)
        self.assertEqual(fingerprint(self.mount), before)

    def test_symlink_hard_link_untrusted_mode_and_missing_files_are_refused_without_stopping(self):
        self.make()
        producer = self.mount / 'producer'
        os.rename(producer / 'state', producer / 'state-real')
        os.symlink('state-real', producer / 'state')
        self.assertEqual(self.ask('calls'), 'MONITOR_READER_UNAVAILABLE')
        os.link(producer / f'manifests/{RELEASE_ID}.json', self.base / 'extra-link')
        self.assertEqual(self.ask(f'manifest {RELEASE_ID}'), 'MONITOR_READER_UNAVAILABLE')
        self.assertNotIn('read', self.kinds())  # hard link 在 open 階段就拒絕，不讀內容
        os.chmod(producer / 'runs', 0o777)
        self.assertEqual(self.ask('run'), 'MONITOR_READER_UNAVAILABLE')
        os.chmod(producer / 'runs', 0o755)
        os.unlink(producer / 'runs/latest.json')
        self.assertEqual(self.ask('run'), 'MONITOR_READER_UNAVAILABLE')
        self.assertEqual(self.ask('status'), self.expected['status'])
        self.assertEqual(self.stopped, [])

    def test_listing_and_file_sizes_are_bounded(self):
        self.make()
        releases = self.mount / 'site/releases'
        for index in range(rs.MAX_RELEASES):
            (releases / f'20261001-{index // 60:02d}{index % 60:02d}-0000{index:04x}').mkdir(exist_ok=True)
        self.assertEqual(self.ask('release-ids'), 'MONITOR_READER_UNAVAILABLE')
        with self.assertRaises(rb.BoundaryError) as caught:
            self.source.list_directory('site/releases', 3, time.monotonic() + 10)
        self.assertEqual(caught.exception.code, 'listing_too_large')
        (self.mount / 'site/status.json').write_bytes(b' ' * (8 * 1024 * 1024 + 1))
        self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
        self.assertNotIn('read', self.kinds())  # 上游依 open 回報的大小拒絕，不讀內容

    def test_read_uses_the_descriptor_that_was_verified_at_open(self):
        self.make()
        deadline = time.monotonic() + 10
        status = self.mount / 'site/status.json'
        original = status.read_bytes()
        handle = self.source.open_file('site/status.json', deadline)
        self.addCleanup(handle.close)
        replacement = self.mount / 'site/status.new'
        replacement.write_bytes(original.replace(b'"OK"', b'"OX"'))  # 同長度的新 inode 換上同一路徑
        os.rename(replacement, status)
        with self.assertRaises(rb.BoundaryError) as caught:
            self.source.read_open(handle, deadline)
        # 舊 inode 被換掉（nlink 歸零）或路徑改指新 inode：都拒絕，不會讀到另一版內容。
        self.assertIn(caught.exception.code, {'source_changed_during_read', 'source_path_changed'})
        handle.close()
        handle = self.source.open_file('site/status.json', deadline)
        self.addCleanup(handle.close)
        with open(status, 'ab') as writer:  # 同一 inode 就地改寫（附加；Linux 的粗粒度時間戳可能看不出同長度改寫）
            writer.write(b' ')
        with self.assertRaises(rb.BoundaryError) as caught:
            self.source.read_open(handle, deadline)
        self.assertEqual(caught.exception.code, 'source_changed_during_read')
        handle.close()
        handle = self.source.open_file('site/status.json', deadline)
        self.assertEqual(self.source.read_open(handle, deadline), status.read_bytes())
        handle.close()
        with self.assertRaises(rb.BoundaryError):
            self.source.read_open(handle, deadline)

    def test_parent_swap_after_open_is_refused_before_the_first_pread(self):
        from unittest import mock
        self.make()
        deadline = time.monotonic() + 10
        handle = self.source.open_file('site/status.json', deadline)
        self.addCleanup(handle.close)
        # 上層目錄整個換掉（檔案 key 不變：舊 inode 仍在被換走的目錄裡）。
        os.rename(self.mount / 'site', self.mount / 'site-old')
        shutil.copytree(self.mount / 'site-old', self.mount / 'site', symlinks=True)
        reads = []
        real = os.pread
        with mock.patch.object(reader_source.os, 'pread', side_effect=lambda *a: reads.append(a) or real(*a)):
            with self.assertRaises(rb.BoundaryError) as caught:
                self.source.read_open(handle, deadline)
        self.assertEqual(caught.exception.code, 'source_path_changed')
        self.assertEqual(reads, [])  # 一個 byte 都沒讀

    def test_verified_directory_and_symlink_operations(self):
        self.make()
        deadline = time.monotonic() + 10
        self.assertEqual(self.source.read_link('site/current', deadline), f'releases/{RELEASE_ID}')
        with self.assertRaises(rb.BoundaryError) as caught:
            self.source.read_link('site/status.json', deadline)
        self.assertEqual(caught.exception.code, 'source_not_symlink')
        self.assertEqual(self.source.stat_entry('site/current', deadline), ('symlink', len(f'releases/{RELEASE_ID}')))
        self.assertEqual(self.source.stat_file('site/status.json', deadline), len(self.expected['status']))
        os.symlink('/etc', self.mount / 'site/releases/20261023-1930-0a1b2c3d')
        self.assertEqual(dict(self.source.list_directory('site/releases', 10, deadline))['20261023-1930-0a1b2c3d'], 'symlink')
        os.rename(self.mount / 'site', self.mount / 'site-real')
        os.symlink('site-real', self.mount / 'site')
        with self.assertRaises(rb.BoundaryError) as caught:
            self.source.stat_file('site/status.json', deadline)
        self.assertEqual(caught.exception.code, 'path_symlink')


@unittest.skipUnless(ready(), 'run npm ci --ignore-scripts in imap-monitor/macos/upstream first')
class StopConditions(Harness, unittest.TestCase):
    def test_volume_check_runs_on_error_paths_and_stops_the_service(self):
        healthy = {'value': True}

        def check():
            if not healthy['value']:
                raise rb.BoundaryError('volume_changed')
        self.make(volume_check=check)
        os.unlink(self.mount / 'producer/runs/latest.json')
        self.assertEqual(self.ask('run'), 'MONITOR_READER_UNAVAILABLE')  # 讀取失敗、卷正常：照常服務
        healthy['value'] = False
        self.assertEqual(self.ask('run'), 'MONITOR_READER_UNAVAILABLE')  # 讀取失敗、卷失效：停止
        self.wait_stopped()
        self.assertEqual(self.stopped, ['volume_changed'])
        self.assertFalse(self.socket.exists())

    def test_hung_final_volume_check_stops_within_the_deadline(self):
        self.make(timeout=1.5, volume_check=lambda: time.sleep(10))
        started = time.monotonic()
        self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
        self.wait_stopped()
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual(self.stopped, ['source_timeout'])

    def test_hung_source_io_poisons_and_stops_within_the_deadline(self):
        def slow_probe(fd, mount_point, deadline):
            time.sleep(10)
            return fake_probe(fd, mount_point, deadline)
        self.make(timeout=1.5, probe=slow_probe)
        started = time.monotonic()
        self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
        self.wait_stopped()
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual(self.stopped, ['source_timeout'])

    def test_volume_change_reported_by_a_source_operation_is_latched(self):
        calls = {'n': 0}

        def flaky(fd, mount_point, deadline):
            calls['n'] += 1
            if calls['n'] > 3:
                raise rb.BoundaryError('volume_changed')
            return fake_probe(fd, mount_point, deadline)
        self.make(probe=flaky)
        self.assertEqual(self.ask('latest'), 'MONITOR_READER_UNAVAILABLE')
        self.wait_stopped()
        self.assertEqual(self.stopped, ['volume_changed'])

    def test_silent_exited_and_runaway_workers_stop_the_service(self):
        # 操作過多用無效 handle 的 close（不碰來源、立即拒絕），才不會先撞到期限。
        for code, lines, timeout in [('worker_timeout', [], 1.5),
                                     ('worker_too_many_operations', [{'type': 'op', 'op': 'close', 'handle': 0}] * (rs.MAX_OPS + 1), 30),
                                     ('worker_protocol', [{'type': 'bogus'}], 1.5)]:
            with self.subTest(code=code):
                fake = FakeWorker(self, lines)
                self.make(timeout=timeout, worker=fake.worker)
                self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
                self.wait_stopped()
                self.assertEqual(self.stopped, [code])
        request_r, request_w = os.pipe()
        reply_r, reply_w = os.pipe()
        os.close(reply_w)
        self.addCleanup(lambda: [os.close(fd) for fd in (request_r, request_w, reply_r)])
        self.make(timeout=1.5, worker=rs.Worker(request_w, reply_r))
        self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
        self.wait_stopped()
        self.assertEqual(self.stopped, ['worker_exited'])

    def test_worker_that_stops_consuming_the_pipe_cannot_block_past_the_deadline(self):
        # 4 MiB 的檔讀進來後以 base64 回給 worker；worker 不再讀 pipe，服務必須在期限內停止。
        self.make()
        self.halt.set()
        self.thread.join(5)
        big = self.mount / 'producer/runs/latest.json'
        big.write_bytes(b'x' * (4 * 1024 * 1024))
        fake = FakeWorker(self, [{'type': 'op', 'op': 'open', 'path': f'{LOGICAL}/runs/latest.json'},
                                 {'type': 'op', 'op': 'read', 'handle': 1, 'size': 4 * 1024 * 1024}],
                          stop_reading_after=1)
        service = rs.Service(self.source, lambda: None, fake.worker, 'producer', 'site', LOGICAL)
        started = time.monotonic()
        with self.assertRaises(rs.ServiceStop) as caught:
            service.answer('run', started + 1.5)
        self.assertEqual(caught.exception.code, 'worker_timeout')
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertEqual(service.stopped, 'worker_timeout')

    def test_slow_requester_is_cut_off_at_the_shared_deadline(self):
        self.make(timeout=1.0)
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.connect(str(self.socket))
        client.sendall(b'{"command":')
        client.settimeout(5)
        started = time.monotonic()
        self.assertEqual(client.recv(10), b'')
        self.assertLess(time.monotonic() - started, 3)
        client.close()
        time.sleep(0.1)
        self.assertEqual(self.results, ['request_timeout'])
        self.assertEqual(self.requests, [])


class Watchdog(unittest.TestCase):
    def test_watchdog_fires_only_after_deadline_plus_grace_and_can_be_disarmed(self):
        fired = []
        dog = rs.Watchdog(lambda: fired.append(time.monotonic()))
        dog.arm(time.monotonic() + 0.1)
        dog.disarm()
        time.sleep(rs.WATCHDOG_GRACE + 0.3)
        self.assertEqual(fired, [])
        started = time.monotonic()
        dog.arm(started + 0.1)
        time.sleep(rs.WATCHDOG_GRACE + 0.6)
        self.assertEqual(len(fired), 1)
        self.assertGreaterEqual(fired[0] - started, rs.WATCHDOG_GRACE)

    def test_emergency_stop_reports_and_exits_without_touching_the_socket(self):
        # 緊急停止只送一次非阻塞狀態並立即結束；socket inode 留給監督程序清（只清本次 inode）。
        base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53w-')))
        self.addCleanup(shutil.rmtree, base, True)
        script = (
            'import os, socket, sys; sys.path.insert(0, %r); import reader_service as rs\n'
            's = socket.socket(socket.AF_UNIX); s.bind(%r); s.listen(1)\n'
            'r, w = os.pipe(); os.set_blocking(w, False)\n'
            'os.write(w, b"x" * 65536 if False else b"")\n'
            'pid = os.fork()\n'
            'if pid == 0:\n'
            '    os.close(r); rs.emergency_stop({"status": w}, "deadline_exceeded")\n'
            'os.close(w); _, status = os.waitpid(pid, 0)\n'
            'print(os.read(r, 100).decode().strip(), os.waitstatus_to_exitcode(status) if hasattr(os, "waitstatus_to_exitcode") else status >> 8)\n'
        ) % (str(HERE), str(base / 'reader.sock'))
        result = subprocess.run([sys.executable, '-B', '-c', script], capture_output=True, timeout=30)
        self.assertEqual(result.stdout.decode().split(), ['STOP', 'deadline_exceeded', '1'], result.stderr)
        self.assertTrue(stat.S_ISSOCK(os.lstat(base / 'reader.sock').st_mode))

    def test_emergency_stop_does_not_wait_when_the_status_pipe_is_full(self):
        script = (
            'import os, sys, time; sys.path.insert(0, %r); import reader_service as rs\n'
            'r, w = os.pipe(); os.set_blocking(w, False)\n'
            'try:\n'
            '    while True: os.write(w, b"x" * 4096)\n'
            'except BlockingIOError: pass\n'
            'start = time.monotonic(); pid = os.fork()\n'
            'if pid == 0: rs.emergency_stop({"status": w}, "deadline_exceeded")\n'
            'os.waitpid(pid, 0); print(round(time.monotonic() - start, 3))\n'
        ) % str(HERE)
        result = subprocess.run([sys.executable, '-B', '-c', script], capture_output=True, timeout=30)
        self.assertLess(float(result.stdout.decode()), 1.0, result.stderr)


class WorkerIPC(unittest.TestCase):
    def test_a_buffered_line_is_not_dispatched_after_the_deadline(self):
        request_r, request_w = os.pipe()
        reply_r, reply_w = os.pipe()
        self.addCleanup(lambda: [os.close(fd) for fd in (request_r, request_w, reply_r, reply_w)])
        os.write(reply_w, b'{"type":"op","op":"lstat","path":"/x"}\n{"type":"done","error":"X"}\n')
        worker = rs.Worker(request_w, reply_r)
        self.assertEqual(worker.receive(time.monotonic() + 5)['type'], 'op')  # 第二行留在緩衝區
        self.assertIn(b'"done"', worker.buffer)
        with self.assertRaises(rs.ServiceStop) as caught:
            worker.receive(time.monotonic() - 0.001)
        self.assertEqual(caught.exception.code, 'worker_timeout')


def entry_loader():
    """reader_entry.pl 內嵌的 Python loader 原文（直譯器啟動後執行的第一段程式碼）。"""
    text = (HERE / 'reader_entry.pl').read_text()
    return text.split("<<'PYTHON';\n", 1)[1].split('\nPYTHON', 1)[0]


class HelperLoader(unittest.TestCase):
    """loader 先核實際載入範圍，再從確切路徑讀入已驗檔案、核 SHA-256 才執行；不經名稱查找載入本地模組。"""

    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53l-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.root = self.base / 'prog'
        self.root.mkdir()
        for name in ['reader_client.py', 'reader_protocol.py', 'reader_boundary.py']:
            shutil.copy2(HERE / name, self.root / name)
        self.pins = {name[:-3]: hashlib.sha256((self.root / name).read_bytes()).hexdigest()
                     for name in ['reader_client.py', 'reader_protocol.py', 'reader_boundary.py']}

    def run_loader(self, flags=('-I', '-B', '-S'), prefix=None, pins=None):
        python = os.path.realpath(sys.executable)
        prefix = prefix or os.path.realpath(sys.base_prefix)
        result = subprocess.run([python, *flags, '-c', entry_loader(), 'client', str(self.root), prefix,
                                 json.dumps(pins or self.pins), '--socket', '/nonexistent.sock', '--server-uid', '0',
                                 'status'], capture_output=True, timeout=60, env={}, cwd=str(self.root))
        return json.loads(result.stdout or b'{}'), result.stderr.decode().strip()

    def test_verified_helpers_run_and_reach_the_request(self):
        self.assertEqual(self.run_loader(), ({'error': 'MONITOR_READER_UNAVAILABLE'}, ''))  # 通過所有檢查，連線失敗

    def test_flags_prefix_and_pins_are_enforced_before_any_helper_runs(self):
        out, err = self.run_loader(flags=('-I', '-B'))
        self.assertEqual(err, 'READER_LAUNCH_REFUSED runtime_flags')
        out, err = self.run_loader(prefix='/nonexistent')
        self.assertEqual(err, 'READER_LAUNCH_REFUSED runtime_prefix')
        for name in ['reader_client', 'reader_protocol', 'reader_boundary']:
            out, err = self.run_loader(pins={**self.pins, name: '0' * 64})
            self.assertEqual((out, err), ({'error': 'MONITOR_READER_UNAVAILABLE'}, 'READER_LAUNCH_REFUSED program_digest_mismatch'))

    def test_modules_planted_next_to_the_helpers_are_never_imported(self):
        # 名稱查找路徑上沒有 helper 目錄（-I，cwd 也不在 sys.path）：放在旁邊的同名或標準庫名稱檔案不會被載入。
        marker = self.base / 'imported'
        for name in ['json.py', 'socket.py', 'base64.py']:
            (self.root / name).write_text(f'open({str(marker)!r}, "w").write("x")\n')
        (self.root / 'reader_boundary').mkdir()
        (self.root / 'reader_boundary' / '__init__.py').write_text(f'open({str(marker)!r}, "w").write("x")\n')
        self.assertEqual(self.run_loader(), ({'error': 'MONITOR_READER_UNAVAILABLE'}, ''))
        self.assertFalse(marker.exists())

    def test_symlinked_helper_is_refused(self):
        real = self.base / 'elsewhere.py'
        shutil.move(self.root / 'reader_protocol.py', real)
        os.symlink(real, self.root / 'reader_protocol.py')
        out, err = self.run_loader()
        self.assertEqual(out, {})  # O_NOFOLLOW：開不了（例外結束，沒有任何輸出）
        self.assertIn('OSError', err)


if __name__ == '__main__':
    unittest.main(verbosity=2)
