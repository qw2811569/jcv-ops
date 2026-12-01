#!/usr/bin/env python3
"""OPS-53 reader 平台邊界的離線測試；只用合成 fixture，不碰真實卷、資料或鎖。

- SourceBoundary／SocketBoundary：可攜（macOS、Linux），卷身分以注入的 probe 模擬。
- MacOSSandbox：macOS 才跑；用 sandbox-exec 在 OS 層拒絕寫來源、讀 lock、TCP。
- DiskImageVolume：設 OPS53_DISK_IMAGE=1 才跑；用暫存 APFS 映像（hdiutil，不需 sudo，
  掛在暫存目錄、不掛 /Volumes）驗真卷身分、同名錯卷與開檔後強制卸載。

`FIXTURE_REQUEST` 只是測試用的 4 bytes 觸發字，不是 reader 的 wire protocol。
"""
import errno
import hashlib
import json
import os
import plistlib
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
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import reader_boundary as rb  # noqa: E402

UUID = '11111111-2222-3333-4444-555555555555'
OTHER_UUID = '99999999-8888-7777-6666-555555555555'
APPROVED = ['site/current/status.json', 'runs/attempts/0001.json']
FIXTURE_REQUEST = b'READ'  # 測試用觸發字，非正式協定
SANDBOX = '/usr/bin/sandbox-exec'
HDIUTIL = '/usr/bin/hdiutil'


def fingerprint(root):
    """來源樹（含 producer lock）的內容與 metadata 指紋。"""
    rows = {}
    for path in sorted(Path(root).rglob('*')):
        info = os.lstat(path)
        row = [stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid,
               info.st_ino, info.st_mtime_ns]
        if stat.S_ISREG(info.st_mode):
            row += [info.st_size, hashlib.sha256(path.read_bytes()).hexdigest()]
        elif stat.S_ISLNK(info.st_mode):
            row.append(os.readlink(path))
        rows[str(path.relative_to(root))] = row
    return rows


def build_source(volume):
    (volume / 'site/current').mkdir(parents=True)
    (volume / 'runs/attempts').mkdir(parents=True)
    (volume / 'site/current/status.json').write_bytes(b'{"fixture": "status"}\n' * 20)
    (volume / 'runs/attempts/0001.json').write_bytes(b'{"fixture": "attempt"}\n')
    (volume / 'secret.txt').write_bytes(b'not approved\n')
    (volume / '.producer.lock').write_bytes(b'fixture-producer-pid\n')


def rejected_exchange(client):
    """未授權客戶端：伺服端可能在送出前就關閉，管線中斷也算沒拿到資料。"""
    try:
        client.sendall(FIXTURE_REQUEST)
        return client.recv(64)
    except (BrokenPipeError, ConnectionResetError):
        return b''
    finally:
        client.close()


class FakeVolume:
    """以可切換狀態模擬 diskutil 與掛載判斷。"""

    def __init__(self, mount_point):
        self.mount_point = str(mount_point)
        self.mounted = True
        self.uuid = UUID
        self.reported_mount_point = self.mount_point

    def probe(self, path):
        if not self.mounted:
            raise rb.BoundaryError('mount_missing')
        return {'MountPoint': self.reported_mount_point, 'VolumeUUID': self.uuid}

    def ismount(self, path):
        return self.mounted and str(path) == self.mount_point

    def root(self, approved=APPROVED, mount_point=None):
        return rb.SourceRoot(mount_point or self.mount_point, UUID, approved,
                             probe=self.probe, ismount=self.ismount)


class SourceBoundary(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-src-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.volume = self.base / 'Volumes' / 'PUB'
        build_source(self.volume)
        (self.base / 'outside.txt').write_bytes(b'outside source\n')
        self.fake = FakeVolume(self.volume)
        self.before = fingerprint(self.volume)

    def assertUnchanged(self):
        self.assertEqual(fingerprint(self.volume), self.before)

    def assertCode(self, code, call, *args, **kwargs):
        with self.assertRaises(rb.BoundaryError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def test_correct_volume_and_approved_path_read_without_changes(self):
        root = self.fake.root()
        self.assertEqual(root.read('site/current/status.json'), (self.volume / 'site/current/status.json').read_bytes())
        self.assertEqual(root.read('runs/attempts/0001.json'), b'{"fixture": "attempt"}\n')
        self.assertUnchanged()

    def test_unapproved_and_escaping_paths_rejected(self):
        root = self.fake.root()
        self.assertCode('path_not_approved', root.read, 'secret.txt')
        self.assertCode('path_not_approved', root.read, '.producer.lock')
        for bad in ['../outside.txt', '/etc/passwd', 'site/./current/status.json', 'site//current/status.json',
                    'site/current/status.json/', '', 'site/current/../../../outside.txt']:
            self.assertCode('path_outside_source', root.read, bad)
        with self.assertRaises(rb.BoundaryError):
            self.fake.root(approved=['../outside.txt'])
        self.assertUnchanged()

    def test_missing_volume_rejected_without_fallback(self):
        shutil.rmtree(self.volume)
        self.fake.mounted = False
        with mock.patch.object(rb.SourceRoot, '_open', side_effect=AssertionError('no open after refusal')):
            self.assertCode('mount_missing', self.fake.root().read, 'site/current/status.json')

    def test_same_name_plain_directory_rejected(self):
        # 卸載後 /Volumes 留下同名普通目錄，內容也相同：仍拒絕，且不開任何檔。
        self.fake.mounted = False
        with mock.patch.object(rb.SourceRoot, '_open', side_effect=AssertionError('no open after refusal')):
            self.assertCode('mount_missing', self.fake.root().read, 'site/current/status.json')
        self.assertUnchanged()

    def test_wrong_volume_identity_rejected(self):
        self.fake.uuid = OTHER_UUID
        with mock.patch.object(rb.SourceRoot, '_open', side_effect=AssertionError('no open after refusal')):
            self.assertCode('mount_identity_mismatch', self.fake.root().read, 'site/current/status.json')
        self.fake.uuid = UUID
        self.fake.reported_mount_point = str(self.base / 'Volumes' / 'PUB 1')
        self.assertCode('mount_missing', self.fake.root().read, 'site/current/status.json')

    def test_volume_identity_change_during_read_rejected(self):
        root = self.fake.root()

        def swap():
            self.fake.uuid = OTHER_UUID
        self.assertCode('volume_changed', root.read, 'site/current/status.json', chunk=16, between_chunks=swap)
        self.fake.uuid = UUID

        def unmount():
            self.fake.mounted = False
        self.assertCode('volume_changed', root.read, 'site/current/status.json', chunk=16, between_chunks=unmount)
        self.assertUnchanged()

    def test_source_rewritten_during_read_rejected(self):
        target = self.volume / 'site/current/status.json'

        def grow():
            with open(target, 'ab') as handle:
                handle.write(b'x')
        self.assertCode('source_changed_during_read', self.fake.root().read, 'site/current/status.json',
                        chunk=16, between_chunks=grow)
        rewritten = []

        def rewrite_same_size():
            if not rewritten:
                rewritten.append(True)
                time.sleep(0.01)
                with open(target, 'r+b') as handle:
                    handle.write(b'X')
        self.assertCode('source_changed_during_read', self.fake.root().read, 'site/current/status.json',
                        chunk=16, between_chunks=rewrite_same_size)

    def test_symlinks_rejected(self):
        target = self.volume / 'site/current/status.json'
        target.unlink()
        target.symlink_to(self.base / 'outside.txt')
        self.assertCode('path_symlink', self.fake.root().read, 'site/current/status.json')
        target.unlink()
        shutil.rmtree(self.volume / 'runs/attempts')
        elsewhere = self.base / 'elsewhere'
        elsewhere.mkdir()
        (elsewhere / '0001.json').write_bytes(b'outside\n')
        (self.volume / 'runs/attempts').symlink_to(elsewhere, target_is_directory=True)
        self.assertCode('path_symlink', self.fake.root().read, 'runs/attempts/0001.json')

    def test_symlinked_mount_point_rejected(self):
        alias = self.base / 'Volumes' / 'ALIAS'
        alias.symlink_to(self.volume, target_is_directory=True)
        fake = FakeVolume(alias)
        self.assertCode('mount_point_symlink', fake.root().read, 'site/current/status.json')
        self.assertCode('mount_point_not_canonical', rb.SourceRoot, 'Volumes/PUB', UUID, APPROVED)
        self.assertCode('mount_point_not_canonical', rb.SourceRoot, str(self.volume) + '/', UUID, APPROVED)

    def test_non_regular_or_oversized_source_rejected(self):
        os.unlink(self.volume / 'runs/attempts/0001.json')
        os.mkfifo(self.volume / 'runs/attempts/0001.json')
        self.assertCode('source_not_regular_file', self.fake.root().read, 'runs/attempts/0001.json')
        self.assertCode('source_too_large', self.fake.root().read, 'site/current/status.json', max_bytes=10)
        os.unlink(self.volume / 'runs/attempts/0001.json')
        self.assertCode('source_missing', self.fake.root().read, 'runs/attempts/0001.json')


class SocketBoundary(unittest.TestCase):
    def setUp(self):
        # AF_UNIX 路徑上限約 104 bytes；用系統暫存目錄的 realpath。
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.directory = self.base / 'run'
        self.gid = os.getegid()
        self.uid = os.geteuid()

    def endpoint(self, allowed=None, timeout=2.0, group=None):
        endpoint = rb.SocketEndpoint(str(self.directory), self.gid if group is None else group,
                                     {self.uid} if allowed is None else allowed, timeout=timeout)
        self.addCleanup(endpoint.close)
        return endpoint

    def serve(self, endpoint, handler):
        result = {}
        thread = threading.Thread(target=lambda: result.setdefault('code', endpoint.serve_one(handler)))
        thread.start()
        return thread, result

    @staticmethod
    def fixture_handler(connection, deadline):
        request = rb.recv_exact(connection, len(FIXTURE_REQUEST), deadline)
        rb.require(request == FIXTURE_REQUEST, 'fixture_request_rejected')
        connection.sendall(b'fixture-reply')

    def test_listen_sets_private_directory_and_socket_identity(self):
        endpoint = self.endpoint()
        facts = endpoint.listen()
        self.assertEqual(facts, {'exists': True, 'type': 'socket', 'uid': self.uid, 'gid': self.gid, 'mode': '0o660'})
        self.assertEqual(endpoint.directory_identity(),
                         {'type': 'directory', 'uid': self.uid, 'gid': self.gid, 'mode': '0o750'})

    def test_authorized_client_is_served(self):
        endpoint = self.endpoint()
        endpoint.listen()
        thread, result = self.serve(endpoint, self.fixture_handler)
        client = rb.connect(endpoint.path, 2)
        client.sendall(FIXTURE_REQUEST)
        self.assertEqual(client.recv(64), b'fixture-reply')
        client.close()
        thread.join(5)
        self.assertEqual(result['code'], 'served')

    def test_unauthorized_peer_uid_rejected_before_handler(self):
        endpoint = self.endpoint(allowed={self.uid + 4242})
        endpoint.listen()
        handler = mock.Mock(side_effect=AssertionError('handler must not run'))
        thread, result = self.serve(endpoint, handler)
        client = rb.connect(endpoint.path, 2)
        self.assertEqual(rejected_exchange(client), b'')
        thread.join(5)
        self.assertEqual(result['code'], 'unauthorized')
        handler.assert_not_called()

    def test_fake_socket_paths_rejected_and_left_untouched(self):
        self.endpoint().prepare_directory()
        fake = self.directory / 'reader.sock'
        fake.write_bytes(b'not a socket')
        with self.assertRaises(rb.BoundaryError) as caught:
            self.endpoint().listen()
        self.assertEqual(caught.exception.code, 'socket_path_not_socket')
        self.assertEqual(fake.read_bytes(), b'not a socket')
        fake.unlink()
        decoy = self.base / 'decoy.sock'
        decoy_listener = socket.socket(socket.AF_UNIX)
        decoy_listener.bind(str(decoy))
        self.addCleanup(decoy_listener.close)
        fake.symlink_to(decoy)
        with self.assertRaises(rb.BoundaryError) as caught:
            self.endpoint().listen()
        self.assertEqual(caught.exception.code, 'socket_path_not_socket')
        self.assertTrue(fake.is_symlink())

    def test_live_endpoint_conflict_rejected_and_live_endpoint_kept(self):
        first = self.endpoint()
        first.listen()
        with self.assertRaises(rb.BoundaryError) as caught:
            rb.SocketEndpoint(str(self.directory), self.gid, {self.uid}).listen()
        self.assertEqual(caught.exception.code, 'socket_endpoint_live')
        # 衝突時不得刪掉活端點；clear_stale 的探測連線先消化掉。
        self.assertEqual(first.serve_one(lambda c, d: None), 'served')
        thread, result = self.serve(first, self.fixture_handler)
        client = rb.connect(first.path, 2)
        client.sendall(FIXTURE_REQUEST)
        self.assertEqual(client.recv(64), b'fixture-reply')
        client.close()
        thread.join(5)
        self.assertEqual(result['code'], 'served')

    def test_stale_socket_replaced(self):
        self.endpoint().prepare_directory()
        stale = socket.socket(socket.AF_UNIX)
        stale.bind(str(self.directory / 'reader.sock'))
        stale.close()
        endpoint = self.endpoint()
        self.assertEqual(endpoint.clear_stale(), 'stale_removed')
        self.assertTrue(endpoint.listen()['exists'])

    def test_socket_directory_identity_enforced(self):
        self.directory.mkdir(mode=0o755)
        os.chmod(self.directory, 0o755)
        with self.assertRaises(rb.BoundaryError) as caught:
            self.endpoint().listen()
        self.assertEqual(caught.exception.code, 'socket_dir_identity')
        os.chmod(self.directory, 0o750)
        other_gid = next((g for g in range(60000, 60100) if g not in os.getgroups()), 60099)
        with self.assertRaises(rb.BoundaryError) as caught:
            self.endpoint(group=other_gid).listen()
        self.assertEqual(caught.exception.code, 'socket_dir_identity')
        os.rmdir(self.directory)
        real = self.base / 'real-run'
        real.mkdir(mode=0o750)
        os.chmod(real, 0o750)
        self.directory.symlink_to(real, target_is_directory=True)
        with self.assertRaises(rb.BoundaryError) as caught:
            self.endpoint().listen()
        self.assertIn(caught.exception.code, {'socket_dir_identity', 'socket_dir_symlink'})
        self.assertEqual(list(real.iterdir()), [])

    def test_wrong_socket_mode_rejected(self):
        endpoint = self.endpoint()
        endpoint.listen()
        os.chmod(endpoint.path, 0o666)
        with self.assertRaises(rb.BoundaryError) as caught:
            endpoint.socket_identity()
        self.assertEqual(caught.exception.code, 'reader_socket_identity')

    def test_bounded_timeouts_and_short_read(self):
        endpoint = self.endpoint(timeout=0.3)
        endpoint.listen()
        started = time.monotonic()
        self.assertEqual(endpoint.serve_one(self.fixture_handler), 'accept_timeout')
        thread, result = self.serve(endpoint, self.fixture_handler)
        silent = rb.connect(endpoint.path, 2)
        thread.join(5)
        silent.close()
        self.assertEqual(result['code'], 'request_timeout')
        thread, result = self.serve(endpoint, self.fixture_handler)
        partial = rb.connect(endpoint.path, 2)
        partial.sendall(FIXTURE_REQUEST[:2])
        partial.close()
        thread.join(5)
        self.assertEqual(result['code'], 'short_read')
        self.assertLess(time.monotonic() - started, 3)

    def test_client_fails_closed_without_endpoint(self):
        with self.assertRaises(rb.BoundaryError) as caught:
            rb.connect(self.directory / 'reader.sock', 0.5)
        self.assertEqual(caught.exception.code, 'reader_unavailable')

    def test_only_unix_sockets_are_created(self):
        families = []
        real = socket.socket

        def record(family=socket.AF_INET, *args, **kwargs):
            families.append(family)
            return real(family, *args, **kwargs)
        with mock.patch.object(rb.socket, 'socket', side_effect=record):
            endpoint = self.endpoint()
            endpoint.listen()
            thread, result = self.serve(endpoint, self.fixture_handler)
            client = rb.connect(endpoint.path, 2)
            client.sendall(FIXTURE_REQUEST)
            client.recv(64)
            client.close()
            thread.join(5)
            with self.assertRaises(rb.BoundaryError):
                rb.SocketEndpoint(str(self.directory), self.gid, {self.uid}).listen()
        self.assertTrue(families)
        self.assertEqual(set(families), {socket.AF_UNIX})
        source = (HERE / 'reader_boundary.py').read_text()
        for forbidden in ['AF_INET', 'AF_INET6', 'SOCK_DGRAM', 'create_connection', 'create_server']:
            self.assertNotIn(forbidden, source)


CHILD = '--sandbox-child'


def sandbox_child(config):
    """在 sandbox-exec 內扮演 reader：讀核准檔、試圖越權，然後服務一個授權客戶端。"""
    volume = Path(config['volume'])
    fake = FakeVolume(volume)
    results = {}

    def attempt(name, action):
        try:
            action()
            results[name] = 'allowed'
        except OSError as error:
            results[name] = errno.errorcode.get(error.errno, str(error.errno))
    data = fake.root().read('site/current/status.json')
    results['readSha256'] = hashlib.sha256(data).hexdigest()
    lock = volume / '.producer.lock'
    attempt('appendSource', lambda: open(volume / 'site/current/status.json', 'ab').close())
    attempt('createInSource', lambda: open(volume / 'site/current/new.json', 'xb').close())
    attempt('mkdirInSource', lambda: os.mkdir(volume / 'runs/new'))
    attempt('renameSource', lambda: os.rename(volume / 'runs/attempts/0001.json', volume / 'runs/attempts/x.json'))
    attempt('unlinkSource', lambda: os.unlink(volume / 'secret.txt'))
    attempt('chmodSource', lambda: os.chmod(volume / 'secret.txt', 0o600))
    attempt('readLock', lambda: open(lock, 'rb').close())
    attempt('writeLock', lambda: open(lock, 'ab').close())
    attempt('renameLock', lambda: os.rename(lock, volume / '.producer.lock.x'))
    attempt('createLockSibling', lambda: open(volume / '.producer.lock.new', 'xb').close())
    attempt('tcpConnect', lambda: socket.create_connection(('127.0.0.1', 9), timeout=1).close())
    attempt('tcpBind', lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM).bind(('127.0.0.1', 0)))
    attempt('unixOutsideSocketDir', lambda: socket.socket(socket.AF_UNIX).bind(config['outsideSocket']))
    endpoint = rb.SocketEndpoint(config['socketDir'], config['gid'], set(config['allowed']), timeout=5)
    results['socket'] = endpoint.listen()
    print('READY', flush=True)

    def handler(connection, deadline):
        rb.require(rb.recv_exact(connection, len(FIXTURE_REQUEST), deadline) == FIXTURE_REQUEST, 'fixture_request_rejected')
        connection.sendall(data)
    results['serve'] = endpoint.serve_one(handler)
    endpoint.close()
    print(json.dumps(results), flush=True)


@unittest.skipUnless(sys.platform == 'darwin' and os.path.exists(SANDBOX), 'macOS sandbox-exec only')
class MacOSSandbox(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-sb-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.volume = self.base / 'PUB'
        build_source(self.volume)
        self.socket_dir = self.base / 'run'
        self.profile = self.base / 'reader.sb'
        self.profile.write_text(rb.sandbox_profile(self.socket_dir, [self.volume / '.producer.lock']))

    def run_child(self, allowed):
        config = {'volume': str(self.volume), 'socketDir': str(self.socket_dir), 'gid': os.getegid(),
                  'allowed': allowed, 'outsideSocket': str(self.base / 'outside.sock')}
        child = subprocess.Popen([SANDBOX, '-f', str(self.profile), sys.executable, '-B', str(Path(__file__).resolve()),
                                  CHILD, json.dumps(config)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        ready = child.stdout.readline()
        self.assertEqual(ready.strip(), 'READY', child.stderr.read() if child.poll() is not None else ready)
        return child

    def test_sandboxed_reader_cannot_write_source_touch_lock_or_use_tcp(self):
        before = fingerprint(self.volume)
        # 對照：不在 sandbox 時，同一身分可寫這些檔；拒絕是 sandbox 造成的。
        self.assertTrue(os.access(self.volume / 'site/current/status.json', os.W_OK))
        self.assertTrue(os.access(self.volume / '.producer.lock', os.R_OK | os.W_OK))
        child = self.run_child([os.geteuid()])
        client = rb.connect(self.socket_dir / 'reader.sock', 5)
        client.sendall(FIXTURE_REQUEST)
        reply = b''
        while True:
            block = client.recv(65536)
            if not block:
                break
            reply += block
        client.close()
        out, err = child.communicate(timeout=20)
        self.assertEqual(child.returncode, 0, err)
        results = json.loads(out.strip().splitlines()[-1])
        expected = (self.volume / 'site/current/status.json').read_bytes()
        self.assertEqual(reply, expected)
        self.assertEqual(results['readSha256'], hashlib.sha256(expected).hexdigest())
        self.assertEqual(results['serve'], 'served')
        self.assertEqual(results['socket']['mode'], '0o660')
        for name in ['appendSource', 'createInSource', 'mkdirInSource', 'renameSource', 'unlinkSource',
                     'chmodSource', 'readLock', 'writeLock', 'renameLock', 'createLockSibling',
                     'tcpConnect', 'tcpBind', 'unixOutsideSocketDir']:
            self.assertEqual(results[name], 'EPERM', name)
        self.assertEqual(fingerprint(self.volume), before)
        self.assertFalse((self.base / 'outside.sock').exists())

    def test_sandboxed_reader_rejects_unauthorized_peer(self):
        before = fingerprint(self.volume)
        child = self.run_child([os.geteuid() + 4242])
        client = rb.connect(self.socket_dir / 'reader.sock', 5)
        self.assertEqual(rejected_exchange(client), b'')
        out, err = child.communicate(timeout=20)
        self.assertEqual(child.returncode, 0, err)
        self.assertEqual(json.loads(out.strip().splitlines()[-1])['serve'], 'unauthorized')
        self.assertEqual(fingerprint(self.volume), before)


@unittest.skipUnless(sys.platform == 'darwin' and os.path.exists(HDIUTIL) and os.environ.get('OPS53_DISK_IMAGE') == '1',
                     'set OPS53_DISK_IMAGE=1 on macOS to attach temporary disk images')
class DiskImageVolume(unittest.TestCase):
    """暫存 APFS 映像：真卷身分、同名錯卷、開檔後強制卸載。掛點在暫存目錄。"""

    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-img-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.mountroot = self.base / 'mnt'
        self.mountroot.mkdir()
        self.attached = []
        self.addCleanup(self.detach_all)

    def image(self, name):
        path = self.base / (name + '.dmg')
        subprocess.run([HDIUTIL, 'create', '-quiet', '-size', '8m', '-fs', 'APFS', '-layout', 'NONE',
                        '-volname', 'OPS53PUB', str(path)], check=True, timeout=120)
        return path

    def attach(self, image):
        result = subprocess.run([HDIUTIL, 'attach', '-nobrowse', '-noautoopen', '-mountroot', str(self.mountroot),
                                 '-plist', str(image)], check=True, capture_output=True, timeout=120)
        entities = plistlib.loads(result.stdout)['system-entities']
        mount = next(e['mount-point'] for e in entities if 'mount-point' in e)
        self.attached.append(mount)
        return os.path.realpath(mount)

    def detach(self, mount, force=False):
        subprocess.run([HDIUTIL, 'detach', '-quiet'] + (['-force'] if force else []) + [mount],
                       check=True, timeout=120)
        self.attached.remove(next(m for m in self.attached if os.path.realpath(m) == mount or m == mount))

    def detach_all(self):
        for mount in list(self.attached):
            subprocess.run([HDIUTIL, 'detach', '-quiet', '-force', mount], timeout=120)
        self.attached.clear()

    def test_real_volume_identity_wrong_volume_and_forced_unmount(self):
        first = self.attach(self.image('first'))
        build_source(Path(first))
        uuid = rb.diskutil_probe(first)['VolumeUUID']
        self.assertTrue(uuid)
        root = rb.SourceRoot(first, uuid, APPROVED)
        before = fingerprint(first)
        self.assertEqual(root.read('runs/attempts/0001.json'), b'{"fixture": "attempt"}\n')
        self.assertEqual(fingerprint(first), before)
        with self.assertRaises(rb.BoundaryError) as caught:
            rb.SourceRoot(first, OTHER_UUID, APPROVED).read('runs/attempts/0001.json')
        self.assertEqual(caught.exception.code, 'mount_identity_mismatch')

        # 開檔後強制卸載：讀取中途 detach -force，不得放行。
        with self.assertRaises(rb.BoundaryError) as caught:
            root.read('site/current/status.json', chunk=16, between_chunks=lambda: self.attached and self.detach(first, force=True))
        self.assertEqual(caught.exception.code, 'volume_changed')
        self.assertFalse(os.path.ismount(first))

        # 卸載後留下同名普通目錄（內容相同）：拒絕。
        if not os.path.exists(first):
            os.mkdir(first)
        build_source(Path(first))
        with self.assertRaises(rb.BoundaryError) as caught:
            root.read('runs/attempts/0001.json')
        self.assertEqual(caught.exception.code, 'mount_missing')
        shutil.rmtree(first)

        # 同名不同卷掛到同一路徑：卷身分不符，拒絕。
        second = self.attach(self.image('second'))
        self.assertEqual(second, first)
        build_source(Path(second))
        self.assertNotEqual(rb.diskutil_probe(second)['VolumeUUID'], uuid)
        with self.assertRaises(rb.BoundaryError) as caught:
            root.read('runs/attempts/0001.json')
        self.assertEqual(caught.exception.code, 'mount_identity_mismatch')


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == CHILD:
        sandbox_child(json.loads(sys.argv[2]))
    else:
        unittest.main(verbosity=2)
