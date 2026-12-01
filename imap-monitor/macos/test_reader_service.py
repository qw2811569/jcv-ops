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
    """模擬異常 worker：依腳本送出 IPC 行（用來驗服務端的上限與拒絕）。"""

    def __init__(self, test, lines):
        request_r, self.request_w = os.pipe()
        self.reply_r, reply_w = os.pipe()
        self.received = []

        def run():
            reader = os.fdopen(request_r, 'rb')
            writer = os.fdopen(reply_w, 'wb')
            reader.readline()  # request
            for line in lines:
                writer.write(json.dumps(line).encode() + b'\n')
                writer.flush()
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
        real_read = self.source.read
        count = {'status': 0}

        def racing(relative, max_bytes, deadline):
            data = real_read(relative, max_bytes, deadline)
            if relative == 'site/status.json':
                count['status'] += 1
                if count['status'] == 1:  # 上游第一次讀 status 之後，producer 改了 status
                    path = self.mount / 'site/status.json'
                    path.write_bytes(path.read_bytes().replace(b'"OK"', b'"OX"'))
            return data
        self.source.read = racing
        self.assertEqual(self.ask('latest'), 'MONITOR_READER_UNAVAILABLE')

    def test_paths_outside_the_roots_and_reads_without_open_are_refused_without_touching_the_source(self):
        fake = FakeWorker(self, [{'type': 'op', 'op': 'lstat', 'path': '/etc'},
                                 {'type': 'op', 'op': 'read', 'path': f'{LOGICAL}/runs/latest.json', 'size': 10},
                                 {'type': 'op', 'op': 'lstat', 'path': f'{LOGICAL}/../etc'},
                                 {'type': 'op', 'op': 'unlink', 'path': f'{LOGICAL}/runs/latest.json'},
                                 {'type': 'done', 'error': 'MONITOR_INPUT_INVALID'}])
        self.make(worker=fake.worker)
        before = fingerprint(self.mount)
        self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
        self.assertEqual([message['ok'] for message in fake.received], [False, False, False, False])
        self.assertEqual(self.service.operations, [('read', 'producer/runs/latest.json'), ('unlink', 'producer/runs/latest.json')])
        self.assertEqual(fingerprint(self.mount), before)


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

    def _node_client(self, python, overrides):
        program = self.program
        pins = {name: hashlib.sha256((program / name).read_bytes()).hexdigest()
                for name in ['reader_client.py', 'reader_protocol.py', 'reader_boundary.py']}
        options = {'socketFile': str(self.socket), 'serverUid': ME, 'python': python,
                   'pythonSha256': hashlib.sha256(Path(python).read_bytes()).hexdigest(), 'helperSha256': pins,
                   'trustedUids': list(TRUSTED)}
        options.update(overrides)
        script = ("import { createVerifiedReaderClient } from %s;"
                  "const client = createVerifiedReaderClient(%s);"
                  "try { console.log(JSON.stringify({ data: (await client('status')).toString('base64') })); }"
                  "catch (e) { console.log(JSON.stringify({ error: e.message })); }") % (
            json.dumps((program / 'reader_client.mjs').as_uri()), json.dumps(options))
        return json.loads(subprocess.run([NODE, '--input-type=module', '-e', script], check=True, capture_output=True,
                                         timeout=60).stdout)

    def test_node_requester_pins_its_helper_and_checks_reader_uid(self):
        # helper 要放在只有信任身分可改的位置：把程式樹複製到 umask 022 的暫存目錄（worktree 或
        # VM 同步目錄可能群組可寫，會被正確拒絕）。
        python = os.path.realpath(CLT_PYTHON if os.path.isfile(CLT_PYTHON) else sys.executable)
        self.make()
        self.program = self.base / 'prog'
        shutil.copytree(HERE, self.program, symlinks=True, ignore=shutil.ignore_patterns('__pycache__', '.tmp'))
        sys.stderr.write(f'\n[node requester] python={python}\n')
        ok = self._node_client(python, {})
        if ok.get('error') == 'MONITOR_READER_UNAVAILABLE' and not os.path.isfile(CLT_PYTHON):
            self.skipTest(f'本機 Python（{python}）所在路徑不只由信任身分可改（helper 信任檢查正確拒絕）')
        self.assertEqual(base64.b64decode(ok['data']), self.expected['status'])
        seen = len(self.results)
        self.assertEqual(self._node_client(python, {'serverUid': ME + 4242}), {'error': 'MONITOR_READER_UNAVAILABLE'})
        bad_pin = {'helperSha256': {'reader_client.py': '0' * 64, 'reader_protocol.py': '0' * 64, 'reader_boundary.py': '0' * 64}}
        self.assertEqual(self._node_client(python, bad_pin), {'error': 'MONITOR_READER_UNAVAILABLE'})
        self.assertEqual(self._node_client(python, {'pythonSha256': '0' * 64}), {'error': 'MONITOR_READER_UNAVAILABLE'})
        os.chmod(self.program, 0o775)  # helper 所在目錄群組可寫：不信任
        self.assertEqual(self._node_client(python, {}), {'error': 'MONITOR_READER_UNAVAILABLE'})
        os.chmod(self.program, 0o755)
        time.sleep(0.2)
        # 釘選或路徑不符的三次連線都沒有發生；uid 不符的一次伺服端收不到任何 byte。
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
        for code, lines in [('worker_timeout', []), ('worker_too_many_operations',
                                                     [{'type': 'op', 'op': 'lstat', 'path': LOGICAL}] * (rs.MAX_OPS + 1)),
                            ('worker_protocol', [{'type': 'bogus'}])]:
            with self.subTest(code=code):
                fake = FakeWorker(self, lines)
                self.make(timeout=1.5, worker=fake.worker)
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
        time.sleep(rs.WATCHDOG_GRACE + 0.5)
        self.assertEqual(len(fired), 1)
        self.assertGreaterEqual(fired[0] - started, rs.WATCHDOG_GRACE)

    def test_emergency_cleanup_removes_only_this_inode_and_exits(self):
        base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53w-')))
        self.addCleanup(shutil.rmtree, base, True)
        script = (
            'import os, socket, sys, json; sys.path.insert(0, %r); import reader_service as rs\n'
            'd = %r; s = socket.socket(socket.AF_UNIX); s.bind(d + "/reader.sock")\n'
            'info = os.stat(d + "/reader.sock"); fd = os.open(d, os.O_RDONLY)\n'
            'rs.emergency_cleanup({"listener": s.fileno(), "socketDir": fd}, [info.st_dev, info.st_ino], "deadline_exceeded")\n'
        ) % (str(HERE), str(base))
        result = subprocess.run([sys.executable, '-B', '-c', script], capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b'MONITOR_READER_STOPPED deadline_exceeded', result.stderr)
        self.assertFalse((base / 'reader.sock').exists())
        # 換成別的 inode：不刪。
        other = socket.socket(socket.AF_UNIX)
        other.bind(str(base / 'reader.sock'))
        self.addCleanup(other.close)
        script = (
            'import os, socket, sys; sys.path.insert(0, %r); import reader_service as rs\n'
            'fd = os.open(%r, os.O_RDONLY); s = socket.socket(socket.AF_UNIX)\n'
            'rs.emergency_cleanup({"listener": s.fileno(), "socketDir": fd}, [0, 0], "deadline_exceeded")\n'
        ) % (str(HERE), str(base))
        self.assertEqual(subprocess.run([sys.executable, '-B', '-c', script], capture_output=True, timeout=30).returncode, 1)
        self.assertTrue((base / 'reader.sock').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
