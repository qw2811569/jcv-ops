#!/usr/bin/env python3
"""OPS-53 reader 續段：reader 服務的離線正反測（合成資料、真 Unix socket、真 Node worker）。

先在 `imap-monitor/macos/upstream` 跑 `npm ci --ignore-scripts`，再跑
`python3 -B imap-monitor/macos/test_reader_service.py`。macOS、Linux 都可跑。

證據等級：
- 卷身分與掛載根判斷在這裡是注入的 fake（mock；暫存目錄不是掛載根）。真卷在
  test_reader_launch.py 的 DiskImageReader。其餘都是真的：fd-relative 讀取與信任前提、kernel
  peer UID、共用期限、worker（上游原碼）、快照清理。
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


def fake_probe(mount):
    """mock：暫存目錄不是掛載根，以固定身分代替 diskutil／fstatfs。"""
    def probe(fd, mount_point, deadline):
        rb.remaining(deadline, 'source_timeout')
        return {'MountPoint': mount_point, 'VolumeUUID': UUID, 'fsid': (1, 2)}
    return probe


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


class Harness:
    """建合成來源、真 worker、真 SocketEndpoint，服務在背景執行緒。"""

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
        self.work = self.base / 'w'
        self.work.mkdir(mode=0o700)
        self.source = reader_source.VerifiedSource(str(self.mount), UUID, TRUSTED, probe or fake_probe(self.mount),
                                                   mount_root=lambda fd, parent: True)
        if worker is None:
            process = subprocess.Popen([NODE, str(HERE / 'reader_worker.mjs')], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, cwd='/')
            self.addCleanup(lambda: (process.kill(), process.wait()))
            worker = rs.Worker(process.stdin.fileno(), process.stdout.fileno())
            hello = worker.ready(time.monotonic() + 30)
            self.assertEqual(hello['ajv'], str(HERE / 'upstream/node_modules/ajv/dist/2020.js'))
        self.calls = []
        real_call = worker.call

        def counted(*args):
            self.calls.append(args[1])
            return real_call(*args)
        worker.call = counted
        self.service = rs.Service(self.source, volume_check or (lambda: None), worker, str(self.work),
                                  'producer', 'site', logical or str(self.mount / 'producer'), timeout=timeout)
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


@unittest.skipUnless(ready(), 'run npm ci --ignore-scripts in imap-monitor/macos/upstream first')
class Protocol(Harness, unittest.TestCase):
    def test_every_fixed_command_returns_upstream_bytes_through_peer_checked_client(self):
        self.make()
        self.assertEqual(len(self.expected), 14)
        for command, data in self.expected.items():
            self.assertEqual(self.ask(command), data, command)
        self.assertEqual(json.loads(self.ask(f'release-path {RELEASE_ID}'))['path'], f'{LOGICAL}/site/releases/{RELEASE_ID}')
        self.assertEqual(os.listdir(self.work), [])  # 每次請求後快照都清掉
        info = os.lstat(self.socket)
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o660)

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
                   json.dumps({'command': f'manifest {RELEASE_ID[:-1]}z'}).encode() + b'\n']
        for payload in corpus:
            self.assertEqual(raw_exchange(self.socket, payload), raw_exchange(upstream_socket, payload), payload[:60])

    def test_command_whitelist_matches_upstream_validCommand(self):
        self.make()
        corpus = list(self.expected) + ['', 'status ', ' status', 'Status', 'latest\n', 'attempt x-start.json',
                                        'attempt ' + 'a' * 36 + '-start.json', 'attempt ' + 'g' * 36 + '-start.json',
                                        f'manifest {RELEASE_ID}x', f'release-path {RELEASE_ID}', f'packet {RELEASE_ID.upper()}',
                                        'release-ids ', 'manifest 20261322-9999-0a1b2c3d']
        out = subprocess.run([NODE, str(FIXTURE), 'valid', json.dumps(corpus)], check=True, capture_output=True, timeout=30)
        self.assertEqual([rs.valid_command(c) for c in corpus], json.loads(out.stdout))


@unittest.skipUnless(ready(), 'run npm ci --ignore-scripts in imap-monitor/macos/upstream first')
class PeerIdentity(Harness, unittest.TestCase):
    def test_unauthorized_requester_gets_no_bytes_and_no_read(self):
        self.make(allowed=(ME + 4242,))
        self.assertEqual(raw_exchange(self.socket, b'{"command":"status"}\n'), b'')
        self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
        time.sleep(0.2)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.results[:2], ['unauthorized', 'unauthorized'])

    def test_requester_refuses_a_reader_with_an_unexpected_uid_before_sending(self):
        self.make()
        with self.assertRaises(reader_client.ReaderError) as caught:
            reader_client.request(str(self.socket), 'status', ME + 4242, timeout=5)
        self.assertEqual(caught.exception.code, 'MONITOR_READER_UNAVAILABLE')
        time.sleep(0.2)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.results, ['short_read'])  # 伺服端連一個 byte 都沒收到

    def test_client_rejects_invalid_commands_without_connecting(self):
        with self.assertRaises(reader_client.ReaderError) as caught:
            reader_client.request('/nonexistent/reader.sock', 'cat /etc/passwd', ME)
        self.assertEqual(caught.exception.code, 'MONITOR_READER_INVALID')

    def test_node_requester_wrapper_checks_reader_uid(self):
        self.make()
        script = ("import { createVerifiedReaderClient } from %s;"
                  "const ok = createVerifiedReaderClient({ socketFile: %s, serverUid: %d, python: %s });"
                  "const bad = createVerifiedReaderClient({ socketFile: %s, serverUid: %d, python: %s });"
                  "const out = { status: (await ok('status')).toString('base64') };"
                  "try { await bad('status'); out.bad = 'accepted'; } catch (e) { out.bad = e.message; }"
                  "try { await ok('secret'); } catch (e) { out.invalid = e.message; }"
                  "console.log(JSON.stringify(out));") % (
            json.dumps((HERE / 'reader_client.mjs').as_uri()), json.dumps(str(self.socket)), ME, json.dumps(sys.executable),
            json.dumps(str(self.socket)), ME + 4242, json.dumps(sys.executable))
        out = json.loads(subprocess.run([NODE, '--input-type=module', '-e', script], check=True, capture_output=True,
                                        timeout=60).stdout)
        self.assertEqual(base64.b64decode(out['status']), self.expected['status'])
        self.assertEqual((out['bad'], out['invalid']), ('MONITOR_READER_UNAVAILABLE', 'MONITOR_READER_INVALID'))


@unittest.skipUnless(ready(), 'run npm ci --ignore-scripts in imap-monitor/macos/upstream first')
class SourceBoundary(Harness, unittest.TestCase):
    def test_full_sweep_is_read_only_and_leaves_no_snapshot(self):
        self.make()
        before = fingerprint(self.mount)
        for _ in range(2):
            for command in self.expected:
                self.ask(command)
        self.assertEqual(fingerprint(self.mount), before)
        self.assertEqual(os.listdir(self.work), [])

    def test_symlink_hard_link_untrusted_mode_and_missing_files_are_refused_without_stopping(self):
        self.make()
        producer = self.mount / 'producer'
        os.rename(producer / 'state', producer / 'state-real')
        os.symlink('state-real', producer / 'state')
        self.assertEqual(self.ask('calls'), 'MONITOR_READER_UNAVAILABLE')
        os.link(producer / f'manifests/{RELEASE_ID}.json', self.base / 'extra-link')
        self.assertEqual(self.ask(f'manifest {RELEASE_ID}'), 'MONITOR_READER_UNAVAILABLE')
        os.chmod(producer / 'runs', 0o777)
        self.assertEqual(self.ask('run'), 'MONITOR_READER_UNAVAILABLE')
        os.chmod(producer / 'runs', 0o755)
        os.unlink(producer / 'runs/latest.json')
        self.assertEqual(self.ask('run'), 'MONITOR_READER_UNAVAILABLE')
        self.assertEqual(self.ask('status'), self.expected['status'])  # 拒絕不影響其他請求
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
        status = self.mount / 'site/status.json'
        status.write_bytes(b' ' * (rs.MAX_FILE + 1))
        self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')

    def test_latest_is_reverified_on_the_source_after_the_worker(self):
        self.make()
        real_call = self.service.worker.call
        status = self.mount / 'site/status.json'

        def racing(*args):
            data = real_call(*args)
            if args[1] == 'latest':
                content = status.read_bytes()
                status.write_bytes(content.replace(b'"OK"', b'"OX"'))  # 同長度、不同內容
            return data
        self.service.worker.call = racing
        self.assertEqual(self.ask('latest'), 'MONITOR_READER_UNAVAILABLE')

    def test_verified_directory_and_symlink_reads(self):
        self.make()
        deadline = time.monotonic() + 10
        self.assertEqual(self.source.read_link('site/current', deadline), f'releases/{RELEASE_ID}')
        with self.assertRaises(rb.BoundaryError) as caught:
            self.source.read_link('site/status.json', deadline)
        self.assertEqual(caught.exception.code, 'source_not_symlink')
        os.symlink('/etc', self.mount / 'site/releases/20261023-1930-0a1b2c3d')
        entries = dict(self.source.list_directory('site/releases', 10, deadline))
        self.assertEqual(entries['20261023-1930-0a1b2c3d'], 'other')
        os.rename(self.mount / 'site', self.mount / 'site-real')
        os.symlink('site-real', self.mount / 'site')
        with self.assertRaises(rb.BoundaryError) as caught:
            self.source.require_directory('site', deadline)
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
        self.assertFalse(self.socket.exists())  # 只移除本次 bind 的端點
        self.assertEqual(os.listdir(self.work), [])

    def test_hung_source_io_poisons_and_stops_within_the_deadline(self):
        def slow_probe(fd, mount_point, deadline):
            time.sleep(4)
            return {'MountPoint': mount_point, 'VolumeUUID': UUID, 'fsid': (1, 2)}
        self.make(timeout=1.5, probe=slow_probe)
        started = time.monotonic()
        self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
        self.wait_stopped()
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual(self.stopped, ['source_timeout'])

    def test_silent_and_exited_workers_stop_the_service(self):
        for code, close_reply in [('worker_timeout', False), ('worker_exited', True)]:
            with self.subTest(code=code):
                request_r, request_w = os.pipe()
                reply_r, reply_w = os.pipe()
                self.addCleanup(lambda fds=(request_r, request_w, reply_r): [os.close(fd) for fd in fds])
                if close_reply:
                    os.close(reply_w)
                else:
                    self.addCleanup(os.close, reply_w)
                self.make(timeout=1.5, worker=rs.Worker(request_w, reply_r))
                self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
                self.wait_stopped()
                self.assertEqual(self.stopped, [code])
                self.assertEqual(os.listdir(self.work), [])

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
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
