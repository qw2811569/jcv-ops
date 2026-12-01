#!/usr/bin/env python3
"""OPS-53 reader 平台邊界的離線測試；只用合成 fixture，不碰真實卷、資料或鎖。

- SourceBoundary／SocketBoundary／ProfileBoundary：可攜（macOS、Linux）。來源的卷身分
  以注入的 probe 與掛載判斷模擬（只驗邏輯，不算實機證據）。
- MacOSSandbox：macOS 才跑；sandbox-exec 在 OS 層拒絕寫來源、讀未核准檔與 lock、網路。
- DiskImageVolume：設 OPS53_DISK_IMAGE=1 才跑；暫存 APFS 映像（hdiutil，不需 sudo，掛在
  暫存目錄、不掛 /Volumes），用真 fstatfs＋diskutil 驗卷身分、同名錯卷、強制卸載，並在
  sandbox 子行程內用真卷探測服務一次請求。

`FIXTURE_REQUEST` 只是測試用的 4 bytes 觸發字，不是 reader 的 wire protocol。
"""
import errno
import hashlib
import json
import os
import plistlib
import selectors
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
CHILD = '--sandbox-child'
# fixture 都建在本身分擁有的暫存目錄；信任集合 = root＋本身分（正式值由安裝卡決定）。
TRUSTED = (0, os.geteuid())


def fingerprint(root):
    """來源樹（含 producer lock）的內容與 metadata 指紋。"""
    rows = {}
    for path in sorted(Path(root).rglob('*')):
        info = os.lstat(path)
        row = [stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid,
               info.st_ino, info.st_mtime_ns, info.st_ctime_ns]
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
    """被拒的連線：對端可能在送出前就關閉，管線中斷也算沒拿到資料。"""
    try:
        client.sendall(FIXTURE_REQUEST)
        return client.recv(64)
    except OSError as error:
        if error.errno in {errno.EPIPE, errno.ECONNRESET, errno.ENOTCONN}:
            return b''
        raise
    finally:
        client.close()


def receive_all(client):
    data = b''
    while True:
        block = client.recv(65536)
        if not block:
            return data
        data += block


def fixed_umask(test):
    previous = os.umask(0o022)
    test.addCleanup(os.umask, previous)


class FakeVolume:
    """模擬描述符層級的卷探測與掛載判斷；記錄每次探測的描述符身分。"""

    def __init__(self, mount_point):
        self.mount_point = str(mount_point)
        self.mounted = True
        self.uuid = UUID
        self.reported_mount_point = self.mount_point
        self.calls = []

    def probe(self, mount_fd, mount_point, deadline):
        info = os.fstat(mount_fd)
        self.calls.append((info.st_dev, info.st_ino))
        if not self.mounted:
            raise rb.BoundaryError('mount_missing')
        return {'MountPoint': self.reported_mount_point, 'VolumeUUID': self.uuid, 'fsid': (1, 2)}

    def mount_root(self, mount_fd, parent_fd):
        return self.mounted

    def root(self, approved=APPROVED, mount_point=None, trusted_uids=TRUSTED):
        return rb.SourceRoot(mount_point or self.mount_point, UUID, approved,
                             probe=self.probe, mount_root=self.mount_root, trusted_uids=trusted_uids)


class Codes:
    def assertCode(self, code, call, *args, **kwargs):
        with self.assertRaises(rb.BoundaryError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)


class SourceBoundary(Codes, unittest.TestCase):
    def setUp(self):
        fixed_umask(self)  # 信任前提要求 group／other 不可寫；不受執行環境 umask 影響
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-src-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.volume = self.base / 'Volumes' / 'PUB'
        build_source(self.volume)
        (self.base / 'outside.txt').write_bytes(b'outside source\n')
        self.fake = FakeVolume(self.volume)
        self.before = fingerprint(self.volume)

    def assertUnchanged(self):
        self.assertEqual(fingerprint(self.volume), self.before)

    def refuse_open(self):
        return mock.patch.object(rb.SourceRoot, '_open_file', side_effect=AssertionError('no file open after refusal'))

    def test_correct_volume_and_approved_path_read_without_changes(self):
        root = self.fake.root()
        self.assertEqual(root.read('site/current/status.json'), (self.volume / 'site/current/status.json').read_bytes())
        self.assertEqual(root.read('runs/attempts/0001.json'), b'{"fixture": "attempt"}\n')
        self.assertUnchanged()

    def test_identity_probe_is_bound_to_opened_mount_descriptor(self):
        self.fake.root().read('runs/attempts/0001.json')
        info = os.stat(self.volume)
        # 開檔前、讀後同一描述符複核、從 / 重走各一次，全是同一個掛載目錄。
        self.assertEqual(self.fake.calls, [(info.st_dev, info.st_ino)] * 3)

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
        with self.refuse_open():
            self.assertCode('mount_missing', self.fake.root().read, 'site/current/status.json')

    def test_same_name_plain_directory_rejected(self):
        # 卸載後留下同名普通目錄，內容也相同：仍拒絕，且不開任何檔。
        self.fake.mounted = False
        with self.refuse_open():
            self.assertCode('mount_missing', self.fake.root().read, 'site/current/status.json')
        self.assertUnchanged()

    def test_wrong_volume_identity_rejected(self):
        self.fake.uuid = OTHER_UUID
        with self.refuse_open():
            self.assertCode('mount_identity_mismatch', self.fake.root().read, 'site/current/status.json')
        self.fake.uuid = UUID
        self.fake.reported_mount_point = str(self.base / 'Volumes' / 'PUB 1')
        with self.refuse_open():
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

    def test_mount_path_replaced_during_read_rejected(self):
        done = []

        def replace_mount():
            if not done:
                done.append(True)
                os.rename(self.volume, self.base / 'Volumes' / 'PUB.old')
                build_source(self.volume)
        # 舊掛載根被改名，fd 上的 ctime 先變（source_path_changed）；重走也會因 inode 不同擋下。
        with self.assertRaises(rb.BoundaryError) as caught:
            self.fake.root().read('site/current/status.json', chunk=16, between_chunks=replace_mount)
        self.assertIn(caught.exception.code, {'source_path_changed', 'volume_changed'})

    def test_approved_path_replaced_during_read_rejected(self):
        target = self.volume / 'site/current/status.json'
        original = target.read_bytes()
        done = []

        def replace_file():
            if not done:
                done.append(True)
                os.rename(target, self.volume / 'site/current/status.json.old')
                target.write_bytes(original)
        # rename 會動到舊檔 ctime，可能先被 fd 複核擋下；兩種代碼都是拒絕。
        with self.assertRaises(rb.BoundaryError) as caught:
            self.fake.root().read('site/current/status.json', chunk=16, between_chunks=replace_file)
        self.assertIn(caught.exception.code, {'source_changed_during_read', 'source_path_changed'})
        done.clear()
        os.replace(self.volume / 'site/current/status.json.old', target)
        # 只換上層目錄時舊檔本身未變，必須靠從 / 重走才擋得下。

        def replace_parent():
            if not done:
                done.append(True)
                os.rename(self.volume / 'site/current', self.volume / 'site/old')
                (self.volume / 'site/current').mkdir()
                (self.volume / 'site/current/status.json').write_bytes(original)
        self.assertCode('source_path_changed', self.fake.root().read, 'site/current/status.json',
                        chunk=16, between_chunks=replace_parent)

    def test_directory_replaced_during_post_read_recheck_rejected(self):
        original = (self.volume / 'site/current/status.json').read_bytes()
        real_open = rb.open_component
        seen = []

        def swap_on_second_walk(name, flags, directory, missing, symlink):
            if name == 'status.json':
                seen.append(True)
                if len(seen) == 2:
                    # 重走已開到上層目錄、尚未開檔時，把該層整個換掉。
                    os.rename(self.volume / 'site/current', self.volume / 'site/old')
                    (self.volume / 'site/current').mkdir()
                    (self.volume / 'site/current/status.json').write_bytes(original)
            return real_open(name, flags, directory, missing, symlink)
        with mock.patch.object(rb, 'open_component', side_effect=swap_on_second_walk):
            self.assertCode('source_path_changed', self.fake.root().read, 'site/current/status.json')
        self.assertEqual(len(seen), 2)

    def no_data_read(self):
        return mock.patch.object(rb.os, 'read', side_effect=AssertionError('no data read when trust fails'))

    def restore_modes(self, *paths):
        for path in paths:
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.addCleanup(os.chmod, path, mode)

    def test_trust_requires_owner_in_trusted_set(self):
        # 真實所有權（fixture 由本身分擁有）；信任集合只有 root 時拒絕，且不讀任何資料。
        with self.no_data_read():
            self.assertCode('mount_ancestor_untrusted', self.fake.root(trusted_uids=(0,)).read,
                            'site/current/status.json')
        self.assertCode('trusted_uids_missing', rb.SourceRoot, str(self.volume), UUID, APPROVED, trusted_uids=())
        self.assertCode('trusted_uids_invalid', rb.SourceRoot, str(self.volume), UUID, APPROVED,
                        trusted_uids=(0, rb.UNKNOWN_UID))

    def test_mount_ancestor_modifiable_by_others_rejected(self):
        ancestor = self.base / 'Volumes'
        self.restore_modes(ancestor)
        for mode in [0o777, 0o775, 0o757, 0o1777]:  # 0o1777 但非 root 擁有：sticky 例外不適用
            os.chmod(ancestor, mode)
            with self.no_data_read():
                self.assertCode('mount_ancestor_untrusted', self.fake.root().read, 'site/current/status.json')
        os.chmod(ancestor, 0o755)
        self.assertTrue(self.fake.root().read('runs/attempts/0001.json'))

    def test_volume_path_modifiable_by_others_rejected(self):
        targets = [self.volume, self.volume / 'site', self.volume / 'site/current',
                   self.volume / 'site/current/status.json']
        self.restore_modes(*targets)
        for target in targets:
            original = stat.S_IMODE(os.stat(target).st_mode)
            os.chmod(target, original | 0o022)
            with self.no_data_read():
                self.assertCode('source_untrusted', self.fake.root().read, 'site/current/status.json')
            os.chmod(target, original)

    def test_extended_acl_on_path_rejected(self):
        # ACL 偵測以注入模擬（不改任何 ACL）；真偵測另見 TrustPrimitives。
        for target, code in [(self.base / 'Volumes', 'mount_ancestor_untrusted'),
                             (self.volume / 'site', 'source_untrusted')]:
            inode = os.stat(target).st_ino
            with mock.patch.object(rb, 'has_acl', side_effect=lambda fd: os.fstat(fd).st_ino == inode), \
                 self.no_data_read():
                self.assertCode(code, self.fake.root().read, 'site/current/status.json')

    def test_layer_without_enforced_ownership_rejected_before_read(self):
        # 檔案系統語義以注入模擬（真忽略所有權見 DiskImageVolume）；任一層不執行所有權都拒絕。
        for target in [self.base / 'Volumes', self.volume, self.volume / 'site/current',
                       self.volume / 'site/current/status.json']:
            inode = os.stat(target).st_ino
            real = rb.ownership_semantics

            def semantics(fd, inode=inode):
                return ('apfs', False) if os.fstat(fd).st_ino == inode else real(fd)
            with mock.patch.object(rb, 'ownership_semantics', side_effect=semantics), self.no_data_read():
                self.assertCode('ownership_not_enforced', self.fake.root().read, 'site/current/status.json')

    def test_trust_lost_during_final_verification_rejected(self):
        ancestor = self.base / 'Volumes'
        self.restore_modes(ancestor)
        real_linked = rb.linked

        def loosen_then_link(*args, **kwargs):
            os.chmod(ancestor, 0o777)  # 最終複核進行中，上層變成他人可改
            return real_linked(*args, **kwargs)
        with mock.patch.object(rb, 'linked', side_effect=loosen_then_link):
            self.assertCode('mount_ancestor_untrusted', self.fake.root().read, 'site/current/status.json')

    def test_mount_ancestor_replaced_during_post_read_recheck_rejected(self):
        real_open = rb.open_component
        seen = []

        def swap_ancestor_on_second_walk(name, flags, directory, missing, symlink):
            if name == 'status.json':
                seen.append(True)
                if len(seen) == 2:
                    # 重走已持有掛載點上層 fd 時，把卷外的上層整個換掉（卷內不動）。
                    os.rename(self.base / 'Volumes', self.base / 'Volumes.old')
                    build_source(self.base / 'Volumes' / 'PUB')
            return real_open(name, flags, directory, missing, symlink)
        with mock.patch.object(rb, 'open_component', side_effect=swap_ancestor_on_second_walk):
            self.assertCode('source_path_changed', self.fake.root().read, 'site/current/status.json')
        self.assertEqual(len(seen), 2)

    def test_directory_sampling_errors_become_source_refusals(self):
        descriptor = os.open(str(self.volume), rb.DIRECTORY_FLAGS)
        os.close(descriptor)
        self.assertCode('source_path_changed', rb.directory_keys, [descriptor])
        parent = os.open(str(self.volume.parent), rb.DIRECTORY_FLAGS)
        try:
            self.assertFalse(rb.linked([parent, descriptor], ['PUB']))
        finally:
            os.close(parent)

    def test_unexpected_worker_error_becomes_source_refusal(self):
        root = self.fake.root()
        with mock.patch.object(root, 'read', side_effect=OSError(errno.EIO, 'fixture')):
            self.assertCode('source_unreadable', root.read_bounded, 'site/current/status.json', time.monotonic() + 1)
        self.assertFalse(root._poisoned)

    def test_worker_result_after_deadline_is_not_used(self):
        root = self.fake.root()

        class LateThread:
            # worker 已結束（帶錯誤或成功結果），但完成時已過同一個期限。
            def __init__(self, target, daemon):
                self.target = target

            def start(self):
                self.target()
                time.sleep(0.15)

            def join(self, timeout):
                pass

            def is_alive(self):
                return False
        for outcome in [rb.BoundaryError('path_symlink'), None]:
            with mock.patch.object(rb.threading, 'Thread', LateThread), \
                 mock.patch.object(root, 'read', side_effect=outcome, return_value=b'late'):
                self.assertCode('source_timeout', root.read_bounded, 'site/current/status.json', time.monotonic() + 0.1)
        self.assertFalse(root._poisoned)

    def test_path_directory_change_during_read_fails_closed(self):
        # 沿途目錄有任何增刪（含 producer 寫入同層新檔）都拒絕，由呼叫端重試。
        done = []

        def add_sibling():
            if not done:
                done.append(True)
                time.sleep(0.01)
                (self.volume / 'site/current/sibling.json').write_bytes(b'new\n')
        self.assertCode('source_path_changed', self.fake.root().read, 'site/current/status.json',
                        chunk=16, between_chunks=add_sibling)
        self.assertEqual(self.fake.root().read('site/current/status.json'),
                         (self.volume / 'site/current/status.json').read_bytes())

    def test_source_rewritten_during_read_rejected(self):
        target = self.volume / 'site/current/status.json'

        def grow():
            with open(target, 'ab') as handle:
                handle.write(b'x')
        self.assertCode('source_changed_during_read', self.fake.root().read, 'site/current/status.json',
                        chunk=16, between_chunks=grow)
        done = []

        def rewrite_keep_mtime():
            # 同大小改寫並還原 mtime；ctime 仍會變。
            if not done:
                done.append(True)
                info = os.stat(target)
                time.sleep(0.01)
                with open(target, 'r+b') as handle:
                    handle.write(b'X')
                os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertCode('source_changed_during_read', self.fake.root().read, 'site/current/status.json',
                        chunk=16, between_chunks=rewrite_keep_mtime)

    def test_hard_linked_source_rejected(self):
        os.link(self.volume / 'runs/attempts/0001.json', self.volume / 'other-name.json')
        self.assertCode('source_hardlinked', self.fake.root().read, 'runs/attempts/0001.json')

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

    def test_symlinked_mount_point_or_ancestor_rejected(self):
        alias = self.base / 'Volumes' / 'ALIAS'
        alias.symlink_to(self.volume, target_is_directory=True)
        self.assertCode('mount_point_symlink', FakeVolume(alias).root().read, 'site/current/status.json')
        (self.base / 'link').symlink_to(self.base / 'Volumes', target_is_directory=True)
        self.assertCode('mount_point_symlink', FakeVolume(self.base / 'link' / 'PUB').root().read,
                        'site/current/status.json')
        self.assertCode('mount_point_not_canonical', rb.SourceRoot, 'Volumes/PUB', UUID, APPROVED)
        self.assertCode('mount_point_not_canonical', rb.SourceRoot, str(self.volume) + '/', UUID, APPROVED)

    def test_non_regular_or_oversized_source_rejected(self):
        os.unlink(self.volume / 'runs/attempts/0001.json')
        os.mkfifo(self.volume / 'runs/attempts/0001.json')
        self.assertCode('source_not_regular_file', self.fake.root().read, 'runs/attempts/0001.json')
        self.assertCode('source_too_large', self.fake.root().read, 'site/current/status.json', max_bytes=10)
        os.unlink(self.volume / 'runs/attempts/0001.json')
        self.assertCode('source_missing', self.fake.root().read, 'runs/attempts/0001.json')

    def test_deadline_bounds_source_read(self):
        root = self.fake.root()
        self.assertCode('source_timeout', root.read, 'site/current/status.json', deadline=time.monotonic() - 1)
        self.assertCode('source_timeout', root.read, 'site/current/status.json', chunk=16,
                        deadline=time.monotonic() + 0.2, between_chunks=lambda: time.sleep(0.05))

    def test_stuck_source_io_returns_by_deadline_and_poisons_source(self):
        release = threading.Event()
        self.addCleanup(release.set)
        root = self.fake.root()
        started = time.monotonic()
        # 模擬無法取消的 I/O：between_chunks 不看期限，一直卡住。
        self.assertCode('source_timeout', root.read_bounded, 'site/current/status.json',
                        time.monotonic() + 0.3, chunk=16, between_chunks=lambda: release.wait(10))
        self.assertLess(time.monotonic() - started, 0.5)  # 不超出同一個期限太多
        self.assertCode('source_poisoned', root.read, 'runs/attempts/0001.json')
        self.assertCode('source_poisoned', root.read_bounded, 'runs/attempts/0001.json', time.monotonic() + 1)


class TrustPrimitives(Codes, unittest.TestCase):
    def test_fresh_private_directory_has_no_acl(self):
        base = os.path.realpath(tempfile.mkdtemp(prefix='ops53-acl-'))
        self.addCleanup(shutil.rmtree, base, True)
        descriptor = os.open(base, rb.DIRECTORY_FLAGS)
        try:
            self.assertFalse(rb.has_acl(descriptor))
        finally:
            os.close(descriptor)

    @unittest.skipUnless(sys.platform == 'darwin' and ' 0: ' in subprocess.run(
        ['/bin/ls', '-lde', os.path.expanduser('~')], capture_output=True, text=True).stdout,
        'macOS home directory without an existing ACL')
    def test_existing_acl_is_detected(self):
        # 只讀偵測家目錄既有的 ACL，不新增或修改任何 ACL。
        descriptor = os.open(os.path.expanduser('~'), rb.DIRECTORY_FLAGS)
        try:
            self.assertTrue(rb.has_acl(descriptor))
        finally:
            os.close(descriptor)

    def test_private_temporary_directory_enforces_ownership(self):
        base = os.path.realpath(tempfile.mkdtemp(prefix='ops53-own-'))
        self.addCleanup(shutil.rmtree, base, True)
        descriptor = os.open(base, rb.DIRECTORY_FLAGS)
        try:
            kind, enforced = rb.ownership_semantics(descriptor)
        finally:
            os.close(descriptor)
        self.assertTrue(enforced, kind)

    def test_undeterminable_ownership_fails_closed(self):
        descriptor = os.open(tempfile.gettempdir(), rb.DIRECTORY_FLAGS)
        os.close(descriptor)
        self.assertEqual(rb.ownership_semantics(descriptor), (None, False))
        self.assertCode('ownership_not_enforced', rb.require_ownership_enforced, descriptor)
        with mock.patch.object(rb.sys, 'platform', 'freebsd14'):
            self.assertEqual(rb.ownership_semantics(0), (None, False))

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS statfs flags')
    def test_darwin_ignore_ownership_flag_and_type_rules(self):
        # 白名單只有 apfs；HFS+ 即使旗標正常也拒絕（一期不支援，浮動 owner 無法從 fd 排除）。
        cases = [(b'apfs', 0, True), (b'apfs', 0x4909218, True), (b'hfs', 0, False),
                 (b'apfs', rb.MNT_IGNORE_OWNERSHIP, False), (b'apfs', 0x4b09218, False),
                 (b'hfs', rb.MNT_IGNORE_OWNERSHIP | 0x1, False), (b'msdos', 0, False), (b'exfat', 0, False),
                 (b'smbfs', 0, False), (b'', 0, False)]
        for kind, flags, expected in cases:
            fake = mock.Mock(f_fstypename=kind, f_flags=flags)
            with mock.patch.object(rb, '_darwin_statfs', return_value=fake):
                self.assertEqual(rb.ownership_semantics(0)[1], expected, (kind, flags))
        with mock.patch.object(rb, '_darwin_statfs', side_effect=rb.BoundaryError('ownership_not_enforced')):
            self.assertEqual(rb.ownership_semantics(0), (None, False))

    def test_sticky_exception_only_for_root_owned_non_final_directory(self):
        def run(rows):
            infos = [mock.Mock(st_uid=uid, st_mode=stat.S_IFDIR | mode) for uid, mode in rows]
            with mock.patch.object(rb.os, 'fstat', side_effect=lambda fd: infos[fd]), \
                 mock.patch.object(rb, 'has_acl', return_value=False), \
                 mock.patch.object(rb, 'ownership_semantics', return_value=('apfs', True)):
                rb.require_trusted_chain(list(range(len(infos))), {0, 501}, ['bad'] * len(infos))
        run([(0, 0o755), (0, 0o1777), (501, 0o700)])  # 類似 Linux /tmp
        for rows in [[(0, 0o755), (0, 0o1777)],            # sticky 不能是最後一層
                     [(0, 0o755), (501, 0o1777), (501, 0o700)],  # sticky 但非 root 擁有
                     [(0, 0o777), (501, 0o700)],           # 他人可寫、非 sticky
                     [(0, 0o755), (0, 0o1777), (777, 0o700)]]:  # sticky 底下的下一層非信任
            self.assertCode('bad', run, rows)


class SocketBoundary(Codes, unittest.TestCase):
    def setUp(self):
        # AF_UNIX 路徑上限約 104 bytes；用系統暫存目錄的 realpath（祖先皆 root 或本身分擁有）。
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.directory = self.base / 'run'
        self.gid = os.getegid()
        self.uid = os.geteuid()

    def endpoint(self, allowed=None, timeout=2.0, group=None, directory=None):
        endpoint = rb.SocketEndpoint(str(directory or self.directory), self.gid if group is None else group,
                                     {self.uid} if allowed is None else allowed, timeout=timeout)
        self.addCleanup(endpoint.close)
        return endpoint

    def serve(self, endpoint, handler):
        result = {}
        thread = threading.Thread(target=lambda: result.setdefault('code', endpoint.serve_one(handler)))
        thread.start()
        self.addCleanup(thread.join, 10)
        return thread, result

    def raw_socket(self, path, mode=0o660, listen=False):
        raw = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        raw.bind(str(path))
        os.chmod(path, mode)
        os.chown(path, -1, self.gid)
        if listen:
            raw.listen(1)
        self.addCleanup(raw.close)
        return raw

    @staticmethod
    def fixture_handler(connection, deadline):
        request = rb.recv_exact(connection, len(FIXTURE_REQUEST), deadline)
        rb.require(request == FIXTURE_REQUEST, 'fixture_request_rejected')
        rb.send_all(connection, b'fixture-reply', deadline)

    def exchange(self, endpoint):
        thread, result = self.serve(endpoint, self.fixture_handler)
        client = rb.connect(endpoint.path, 2, server_uid=self.uid)
        client.sendall(FIXTURE_REQUEST)
        reply = receive_all(client)
        client.close()
        thread.join(5)
        return reply, result['code']

    def test_listen_sets_private_directory_and_socket_identity(self):
        endpoint = self.endpoint()
        facts = endpoint.listen()
        self.assertEqual(facts, {'exists': True, 'type': 'socket', 'uid': self.uid, 'gid': self.gid, 'mode': '0o660'})
        self.assertEqual(endpoint.directory_identity(),
                         {'type': 'directory', 'uid': self.uid, 'gid': self.gid, 'mode': '0o750'})

    def test_authorized_client_is_served_after_server_identity_check(self):
        endpoint = self.endpoint()
        endpoint.listen()
        self.assertEqual(self.exchange(endpoint), (b'fixture-reply', 'served'))

    def test_client_rejects_unexpected_server_identity(self):
        endpoint = self.endpoint()
        endpoint.listen()
        thread, result = self.serve(endpoint, self.fixture_handler)
        self.assertCode('server_identity', rb.connect, endpoint.path, 2, server_uid=self.uid + 4242)
        thread.join(5)
        self.assertIn(result['code'], {'short_read', 'request_timeout'})

    def test_unauthorized_peer_uid_rejected_before_handler(self):
        endpoint = self.endpoint(allowed={self.uid + 4242})
        endpoint.listen()
        handler = mock.Mock(side_effect=AssertionError('handler must not run'))
        thread, result = self.serve(endpoint, handler)
        self.assertEqual(rejected_exchange(rb.connect(endpoint.path, 2, server_uid=self.uid)), b'')
        thread.join(5)
        self.assertEqual(result['code'], 'unauthorized')
        handler.assert_not_called()

    def test_fake_socket_paths_rejected_and_left_untouched(self):
        self.endpoint().open_directory()
        fake = self.directory / 'reader.sock'
        fake.write_bytes(b'not a socket')
        self.assertCode('socket_path_not_socket', self.endpoint().listen)
        self.assertEqual(fake.read_bytes(), b'not a socket')
        fake.unlink()
        decoy = self.base / 'decoy.sock'
        self.raw_socket(decoy, listen=True)
        fake.symlink_to(decoy)
        self.assertCode('socket_path_not_socket', self.endpoint().listen)
        self.assertTrue(fake.is_symlink())

    def test_live_endpoint_conflict_rejected_and_live_endpoint_kept(self):
        first = self.endpoint()
        first.listen()
        self.assertCode('socket_endpoint_live', self.endpoint().listen)
        self.assertEqual(self.exchange(first), (b'fixture-reply', 'served'))

    def test_non_cooperating_live_socket_rejected_and_kept(self):
        self.endpoint().open_directory()
        path = self.directory / 'reader.sock'
        self.raw_socket(path, listen=True)
        self.assertCode('socket_endpoint_live', self.endpoint().listen)
        self.assertTrue(stat.S_ISSOCK(os.lstat(path).st_mode))

    def test_bound_but_not_listening_endpoint_of_lock_holder_kept(self):
        holder = self.endpoint()
        holder.open_directory()
        holder.acquire()
        path = self.directory / 'reader.sock'
        self.raw_socket(path)  # 持鎖者 bind 後、listen 前
        before = os.lstat(path)
        self.assertCode('socket_endpoint_live', self.endpoint().listen)
        after = os.lstat(path)
        self.assertEqual((after.st_dev, after.st_ino), (before.st_dev, before.st_ino))

    def test_stale_socket_removed_only_with_matching_identity(self):
        self.endpoint().open_directory()
        path = self.directory / 'reader.sock'
        stale = self.raw_socket(path, mode=0o666)
        stale.close()
        self.assertCode('stale_socket_identity', self.endpoint().listen)
        self.assertTrue(stat.S_ISSOCK(os.lstat(path).st_mode))
        os.chmod(path, 0o660)
        endpoint = self.endpoint()
        endpoint.open_directory()
        endpoint.acquire()
        self.assertEqual(endpoint.clear_stale(), 'stale_removed')
        self.assertTrue(endpoint.listen()['exists'])

    def test_clear_stale_requires_lock(self):
        endpoint = self.endpoint()
        endpoint.open_directory()
        self.assertCode('socket_lock_not_held', endpoint.clear_stale)

    def test_close_removes_only_own_endpoint(self):
        endpoint = self.endpoint()
        endpoint.listen()
        path = self.directory / 'reader.sock'
        os.unlink(path)
        self.raw_socket(path)
        replacement = os.lstat(path)
        endpoint.close()
        after = os.lstat(path)
        self.assertEqual((after.st_dev, after.st_ino), (replacement.st_dev, replacement.st_ino))

    def test_failed_initialization_cleans_up_own_endpoint_and_lock(self):
        with mock.patch.object(rb.os, 'chown', side_effect=PermissionError(errno.EPERM, 'fixture')):
            with self.assertRaises(PermissionError):
                self.endpoint().listen()
        self.assertFalse(os.path.lexists(self.directory / 'reader.sock'))
        self.assertTrue(self.endpoint().listen()['exists'])

    @staticmethod
    def open_descriptors():
        return len(os.listdir('/dev/fd'))

    def test_close_releases_lock_and_directory_even_if_unlink_fails(self):
        endpoint = self.endpoint()
        endpoint.listen()
        baseline = None
        with mock.patch.object(rb.os, 'unlink', side_effect=OSError(errno.EIO, 'fixture')):
            with self.assertRaises(OSError):
                endpoint.close()
        self.assertIsNone(endpoint._lock_fd)
        self.assertIsNone(endpoint._dir_fd)
        self.assertIsNone(endpoint.listener)
        baseline = self.open_descriptors()
        # 同一行程內可立即重建；留下的舊 socket 走清舊流程。
        again = self.endpoint()
        self.assertTrue(again.listen()['exists'])
        again.close()
        self.assertEqual(self.open_descriptors(), baseline)

    def test_failed_initialization_keeps_original_error_when_cleanup_also_fails(self):
        baseline = self.open_descriptors()
        endpoint = rb.SocketEndpoint(str(self.directory), self.gid, {self.uid})
        with mock.patch.object(rb.os, 'chown', side_effect=PermissionError(errno.EPERM, 'init')), \
             mock.patch.object(rb.os, 'unlink', side_effect=OSError(errno.EIO, 'cleanup')):
            with self.assertRaises(PermissionError):
                endpoint.listen()
        self.assertIsNone(endpoint._lock_fd)
        self.assertIsNone(endpoint._dir_fd)
        self.assertEqual(self.open_descriptors(), baseline)
        self.assertTrue(self.endpoint().listen()['exists'])

    def test_socket_directory_identity_enforced(self):
        self.directory.mkdir(mode=0o755)
        os.chmod(self.directory, 0o755)
        self.assertCode('socket_dir_identity', self.endpoint().listen)
        os.chmod(self.directory, 0o750)
        other_gid = next((g for g in range(60000, 60100) if g not in os.getgroups()), 60099)
        self.assertCode('socket_dir_identity', self.endpoint(group=other_gid).listen)
        os.rmdir(self.directory)
        real = self.base / 'real-run'
        real.mkdir(mode=0o750)
        os.chmod(real, 0o750)
        self.directory.symlink_to(real, target_is_directory=True)
        self.assertCode('socket_dir_symlink', self.endpoint().listen)
        self.assertEqual(list(real.iterdir()), [])

    def test_untrusted_ancestor_rejected(self):
        shared = self.base / 'shared'
        shared.mkdir()
        os.chmod(shared, 0o777)  # 他人可寫、非 sticky
        self.assertCode('socket_parent_untrusted', self.endpoint(directory=shared / 'run').listen)
        self.assertEqual(list(shared.iterdir()), [])
        real = self.base / 'real'
        real.mkdir(mode=0o700)
        (self.base / 'alias').symlink_to(real, target_is_directory=True)
        self.assertCode('socket_parent_untrusted', self.endpoint(directory=self.base / 'alias' / 'run').listen)
        self.assertEqual(list(real.iterdir()), [])

    def test_acl_on_socket_ancestor_or_directory_rejected(self):
        self.directory.mkdir(mode=0o750)
        os.chmod(self.directory, 0o750)
        for target, code in [(self.base, 'socket_parent_untrusted'), (self.directory, 'socket_dir_identity')]:
            inode = os.stat(target).st_ino
            with mock.patch.object(rb, 'has_acl', side_effect=lambda fd: os.fstat(fd).st_ino == inode):
                self.assertCode(code, self.endpoint().listen)
        self.assertEqual([p.name for p in self.directory.iterdir()], [])

    def test_socket_path_without_enforced_ownership_rejected(self):
        self.directory.mkdir(mode=0o750)
        os.chmod(self.directory, 0o750)
        real = rb.ownership_semantics
        for target, code in [(self.base, 'socket_parent_untrusted'), (self.directory, 'socket_dir_identity')]:
            inode = os.stat(target).st_ino

            def semantics(fd, inode=inode):
                return ('apfs', False) if os.fstat(fd).st_ino == inode else real(fd)
            with mock.patch.object(rb, 'ownership_semantics', side_effect=semantics):
                self.assertCode(code, self.endpoint().listen)
        self.assertEqual([p.name for p in self.directory.iterdir()], [])

    def test_wrong_socket_mode_rejected(self):
        endpoint = self.endpoint()
        endpoint.listen()
        os.chmod(endpoint.path, 0o666)
        self.assertCode('reader_socket_identity', endpoint.socket_identity)

    def test_bounded_accept_request_and_short_read(self):
        endpoint = self.endpoint(timeout=0.3)
        endpoint.listen()
        started = time.monotonic()
        self.assertEqual(endpoint.serve_one(self.fixture_handler), 'accept_timeout')
        thread, result = self.serve(endpoint, self.fixture_handler)
        silent = rb.connect(endpoint.path, 2, server_uid=self.uid)
        thread.join(5)
        silent.close()
        self.assertEqual(result['code'], 'request_timeout')
        thread, result = self.serve(endpoint, self.fixture_handler)
        partial = rb.connect(endpoint.path, 2, server_uid=self.uid)
        partial.sendall(FIXTURE_REQUEST[:2])
        partial.close()
        thread.join(5)
        self.assertEqual(result['code'], 'short_read')
        self.assertLess(time.monotonic() - started, 3)

    def test_response_and_handler_share_one_deadline(self):
        endpoint = self.endpoint(timeout=0.4)
        endpoint.listen()
        started = time.monotonic()

        def flood(connection, deadline):
            rb.recv_exact(connection, len(FIXTURE_REQUEST), deadline)
            rb.send_all(connection, b'x' * (8 * 1024 * 1024), deadline)
        thread, result = self.serve(endpoint, flood)
        reluctant = rb.connect(endpoint.path, 2, server_uid=self.uid)
        reluctant.sendall(FIXTURE_REQUEST)  # 送完請求但不收回應
        thread.join(5)
        reluctant.close()
        self.assertEqual(result['code'], 'response_timeout')

        def slow(connection, deadline):
            rb.recv_exact(connection, len(FIXTURE_REQUEST), deadline)
            time.sleep(max(0.0, deadline - time.monotonic()) + 0.05)
        thread, result = self.serve(endpoint, slow)
        client = rb.connect(endpoint.path, 2, server_uid=self.uid)
        client.sendall(FIXTURE_REQUEST)
        thread.join(5)
        client.close()
        self.assertEqual(result['code'], 'deadline_exceeded')
        self.assertLess(time.monotonic() - started, 3)

    def test_client_fails_closed_without_endpoint(self):
        self.assertCode('reader_unavailable', rb.connect, self.directory / 'reader.sock', 0.5, server_uid=self.uid)

    def test_only_unix_sockets_are_created(self):
        families = []
        real = socket.socket

        def record(family=socket.AF_INET, *args, **kwargs):
            families.append(family)
            return real(family, *args, **kwargs)
        with mock.patch.object(rb.socket, 'socket', side_effect=record):
            endpoint = self.endpoint()
            endpoint.listen()
            self.exchange(endpoint)
            endpoint.close()
            raw = real(socket.AF_UNIX, socket.SOCK_STREAM)
            raw.bind(str(self.directory / 'reader.sock'))
            os.chmod(self.directory / 'reader.sock', 0o660)
            raw.close()
            # 走過 clear_stale 的探測連線路徑。
            self.assertTrue(self.endpoint().listen()['exists'])
        self.assertTrue(families)
        self.assertEqual(set(families), {socket.AF_UNIX})
        source = (HERE / 'reader_boundary.py').read_text()
        for forbidden in ['AF_INET', 'AF_INET6', 'SOCK_DGRAM', 'create_connection', 'create_server']:
            self.assertNotIn(forbidden, source)


class ProfileBoundary(Codes, unittest.TestCase):
    def test_profile_scopes_source_reads_and_rejects_overlap(self):
        profile = rb.sandbox_profile('/r/run', '/v/PUB', APPROVED, ['/v/PUB/.producer.lock'])
        self.assertIn('(deny file-read* (subpath "/v/PUB"))', profile)
        for literal in ['/v/PUB', '/v/PUB/site', '/v/PUB/site/current', '/v/PUB/runs', '/v/PUB/runs/attempts',
                        '/v/PUB/site/current/status.json', '/v/PUB/runs/attempts/0001.json']:
            self.assertIn(f'(allow file-read* (literal "{literal}"))', profile)
        self.assertNotIn('secret', profile)
        self.assertTrue(profile.rstrip().endswith('(deny file-read* file-write* (literal "/v/PUB/.producer.lock"))'))
        self.assertCode('sandbox_scope_overlap', rb.sandbox_profile, '/v/PUB/run', '/v/PUB', APPROVED, [])
        self.assertCode('sandbox_scope_overlap', rb.sandbox_profile, '/v', '/v/PUB', APPROVED, [])
        self.assertCode('sandbox_lock_approved', rb.sandbox_profile, '/r/run', '/v/PUB', APPROVED,
                        ['/v/PUB/runs/attempts/0001.json'])
        self.assertCode('sandbox_path_invalid', rb.sandbox_profile, '/r/run"x', '/v/PUB', APPROVED, [])


def sandbox_child(config):
    """在 sandbox-exec 內扮演 reader：讀核准檔、試圖越權，然後服務一個授權客戶端。"""
    volume = Path(config['volume'])
    if config.get('uuid'):
        root = rb.SourceRoot(str(volume), config['uuid'], APPROVED, trusted_uids=TRUSTED)  # 真 fstatfs＋diskutil
    else:
        root = FakeVolume(volume).root()
    results = {}

    def attempt(name, action):
        try:
            action()
            results[name] = 'allowed'
        except OSError as error:
            results[name] = errno.errorcode.get(error.errno, str(error.errno))
    data = root.read('site/current/status.json')
    results['readSha256'] = hashlib.sha256(data).hexdigest()
    lock = volume / '.producer.lock'
    attempt('readUnapproved', lambda: open(volume / 'secret.txt', 'rb').close())
    attempt('statUnapproved', lambda: os.stat(volume / 'secret.txt'))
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
    attempt('tcp6Connect', lambda: socket.create_connection(('::1', 9), timeout=1).close())
    attempt('udpSend', lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b'x', ('127.0.0.1', 9)))
    attempt('unixOutsideSocketDir', lambda: socket.socket(socket.AF_UNIX).bind(config['outsideSocket']))
    endpoint = rb.SocketEndpoint(config['socketDir'], config['gid'], set(config['allowed']), timeout=5)
    results['socket'] = endpoint.listen()
    print('READY', flush=True)

    def handler(connection, deadline):
        rb.require(rb.recv_exact(connection, len(FIXTURE_REQUEST), deadline) == FIXTURE_REQUEST,
                   'fixture_request_rejected')
        rb.send_all(connection, root.read_bounded('site/current/status.json', deadline), deadline)
    results['serve'] = endpoint.serve_one(handler)
    endpoint.close()
    print(json.dumps(results), flush=True)


DENIED = ['readUnapproved', 'statUnapproved', 'appendSource', 'createInSource', 'mkdirInSource', 'renameSource',
          'unlinkSource', 'chmodSource', 'readLock', 'writeLock', 'renameLock', 'createLockSibling',
          'tcpConnect', 'tcpBind', 'tcp6Connect', 'udpSend', 'unixOutsideSocketDir']


class SandboxRunner:
    def start_child(self, base, volume, allowed, uuid=None):
        socket_dir = base / 'run'
        profile = base / 'reader.sb'
        profile.write_text(rb.sandbox_profile(str(socket_dir), str(volume), APPROVED, [str(volume / '.producer.lock')]))
        config = {'volume': str(volume), 'socketDir': str(socket_dir), 'gid': os.getegid(), 'allowed': allowed,
                  'outsideSocket': str(base / 'outside.sock'), 'uuid': uuid}
        child = subprocess.Popen([SANDBOX, '-f', str(profile), sys.executable, '-B', str(Path(__file__).resolve()),
                                  CHILD, json.dumps(config)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.reap, child)
        # READY 有期限；失敗時 stderr 只從有界的 communicate() 取得。
        deadline = time.monotonic() + 15
        line = b''
        problem = None
        selector = selectors.DefaultSelector()
        try:
            selector.register(child.stdout, selectors.EVENT_READ)
            while not line.endswith(b'\n'):
                left = deadline - time.monotonic()
                if left <= 0 or not selector.select(left):
                    problem = 'sandbox child not ready'
                    break
                block = os.read(child.stdout.fileno(), 1)
                if not block:
                    problem = 'sandbox child exited'
                    break
                line += block
        finally:
            selector.close()
        if problem:
            self.fail(problem + ': ' + self.reap(child).decode(errors='replace'))
        self.assertEqual(line.strip(), b'READY')
        return child, socket_dir / 'reader.sock'

    @staticmethod
    def reap(child):
        """終止並回收子行程，回傳有界收集到的 stderr（收不到時為空）。"""
        if child.poll() is None:
            child.kill()
        try:
            _, err = child.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            return b'<stderr unavailable: reap timeout>'
        except ValueError:  # 已回收過，pipe 已關
            return b''
        return err or b''

    def finish(self, child):
        try:
            out, err = child.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            self.reap(child)
            self.fail('sandbox child did not finish')
        self.assertEqual(child.returncode, 0, err.decode(errors='replace'))
        return json.loads(out.decode().strip().splitlines()[-1])

    def authorized_round(self, base, volume, uuid=None):
        before = fingerprint(volume)
        child, path = self.start_child(base, volume, [os.geteuid()], uuid)
        client = rb.connect(path, 5, server_uid=os.geteuid())
        client.sendall(FIXTURE_REQUEST)
        reply = receive_all(client)
        client.close()
        results = self.finish(child)
        expected = (volume / 'site/current/status.json').read_bytes()
        self.assertEqual(reply, expected)
        self.assertEqual(results['readSha256'], hashlib.sha256(expected).hexdigest())
        self.assertEqual(results['serve'], 'served')
        self.assertEqual(results['socket']['mode'], '0o660')
        for name in DENIED:
            self.assertEqual(results[name], 'EPERM', name)
        self.assertEqual(fingerprint(volume), before)
        self.assertFalse((base / 'outside.sock').exists())


@unittest.skipUnless(sys.platform == 'darwin' and os.path.exists(SANDBOX), 'macOS sandbox-exec only')
class MacOSSandbox(SandboxRunner, unittest.TestCase):
    def setUp(self):
        fixed_umask(self)  # 信任前提要求 group／other 不可寫；不受執行環境 umask 影響
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-sb-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.volume = self.base / 'PUB'
        build_source(self.volume)

    def test_sandboxed_reader_is_confined_to_approved_reads_and_unix_socket(self):
        # 對照：不在 sandbox 時，同一身分可讀寫這些檔；拒絕是 sandbox 造成的。
        self.assertTrue(os.access(self.volume / 'site/current/status.json', os.W_OK))
        self.assertTrue(os.access(self.volume / 'secret.txt', os.R_OK))
        self.assertTrue(os.access(self.volume / '.producer.lock', os.R_OK | os.W_OK))
        self.authorized_round(self.base, self.volume)

    def test_sandboxed_reader_rejects_unauthorized_peer(self):
        before = fingerprint(self.volume)
        child, path = self.start_child(self.base, self.volume, [os.geteuid() + 4242])
        self.assertEqual(rejected_exchange(rb.connect(path, 5, server_uid=os.geteuid())), b'')
        self.assertEqual(self.finish(child)['serve'], 'unauthorized')
        self.assertEqual(fingerprint(self.volume), before)


@unittest.skipUnless(sys.platform == 'darwin' and os.path.exists(HDIUTIL) and os.environ.get('OPS53_DISK_IMAGE') == '1',
                     'set OPS53_DISK_IMAGE=1 on macOS to attach temporary disk images')
class DiskImageVolume(SandboxRunner, unittest.TestCase):
    """暫存 APFS 映像：真卷身分、同名錯卷、開檔後強制卸載、sandbox 內真卷探測。"""

    def setUp(self):
        fixed_umask(self)  # 信任前提要求 group／other 不可寫；不受執行環境 umask 影響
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

    def attach(self, image, owners='on'):
        # 所有權模式明確指定（hdiutil 對使用者掛的映像預設忽略所有權），並寫進測試輸出當收據。
        result = subprocess.run([HDIUTIL, 'attach', '-nobrowse', '-noautoopen', '-owners', owners,
                                 '-mountroot', str(self.mountroot), '-plist', str(image)],
                                check=True, capture_output=True, timeout=120)
        entities = plistlib.loads(result.stdout)['system-entities']
        mount = os.path.realpath(next(e['mount-point'] for e in entities if 'mount-point' in e))
        self.attached.append(mount)
        descriptor = os.open(mount, rb.DIRECTORY_FLAGS)
        try:
            raw = rb._darwin_statfs(descriptor, 'ownership_not_enforced')
            kind, enforced = rb.ownership_semantics(descriptor)
        finally:
            os.close(descriptor)
        sys.stderr.write(f'\n[APFS receipt] {image.name}: hdiutil -owners {owners}; f_fstypename={kind}; '
                         f'f_flags={raw.f_flags:#x}; MNT_IGNORE_OWNERSHIP='
                         f'{"set" if raw.f_flags & rb.MNT_IGNORE_OWNERSHIP else "clear"}; enforced={enforced}\n')
        self.assertEqual(enforced, owners == 'on')
        return mount

    def detach(self, mount, force=False):
        subprocess.run([HDIUTIL, 'detach', '-quiet'] + (['-force'] if force else []) + [mount],
                       check=True, timeout=120)
        self.attached.remove(mount)

    def detach_all(self):
        for mount in list(self.attached):
            subprocess.run([HDIUTIL, 'detach', '-quiet', '-force', mount], timeout=120)
        self.attached.clear()

    def test_real_volume_identity_wrong_volume_and_forced_unmount(self):
        first = self.attach(self.image('first'))
        build_source(Path(first))
        descriptor = os.open(first, rb.DIRECTORY_FLAGS)
        try:
            facts = rb.volume_identity(descriptor, first, time.monotonic() + 30)
        finally:
            os.close(descriptor)
        uuid = facts['VolumeUUID']
        self.assertTrue(uuid)
        root = rb.SourceRoot(first, uuid, APPROVED, trusted_uids=TRUSTED)
        before = fingerprint(first)
        self.assertEqual(root.read('runs/attempts/0001.json'), b'{"fixture": "attempt"}\n')
        self.assertEqual(fingerprint(first), before)
        with self.assertRaises(rb.BoundaryError) as caught:
            rb.SourceRoot(first, OTHER_UUID, APPROVED, trusted_uids=TRUSTED).read('runs/attempts/0001.json')
        self.assertEqual(caught.exception.code, 'mount_identity_mismatch')

        # 真卷探測＋sandbox 合併：子行程用真 fstatfs／diskutil 讀並服務一次。
        self.authorized_round(self.base, Path(first), uuid)

        # 開檔後強制卸載：讀取中途 detach -force，不得放行。
        with self.assertRaises(rb.BoundaryError) as caught:
            root.read('site/current/status.json', chunk=16,
                      between_chunks=lambda: first in self.attached and self.detach(first, force=True))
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
        with self.assertRaises(rb.BoundaryError) as caught:
            root.read('runs/attempts/0001.json')
        self.assertEqual(caught.exception.code, 'mount_identity_mismatch')

    def test_volume_ignoring_ownership_rejected_before_read(self):
        mount = self.attach(self.image('noowners'), owners='off')
        build_source(Path(mount))
        descriptor = os.open(mount, rb.DIRECTORY_FLAGS)
        try:
            uuid = rb.volume_identity(descriptor, mount, time.monotonic() + 30)['VolumeUUID']
        finally:
            os.close(descriptor)
        before = fingerprint(mount)
        real_read = os.read

        def refuse_file_reads(fd, size):
            # 只擋一般檔的讀取；diskutil 子行程的 pipe 照常。
            if stat.S_ISREG(os.fstat(fd).st_mode):
                raise AssertionError('no data read')
            return real_read(fd, size)
        with mock.patch.object(rb.os, 'read', side_effect=refuse_file_reads):
            with self.assertRaises(rb.BoundaryError) as caught:
                rb.SourceRoot(mount, uuid, APPROVED, trusted_uids=TRUSTED).read('runs/attempts/0001.json')
        self.assertEqual(caught.exception.code, 'ownership_not_enforced')
        self.assertEqual(fingerprint(mount), before)


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == CHILD:
        sandbox_child(json.loads(sys.argv[2]))
    else:
        unittest.main(verbosity=2)
