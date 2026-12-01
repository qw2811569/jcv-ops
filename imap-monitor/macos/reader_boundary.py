#!/usr/bin/env python3
"""OPS-53 第一階段：reader 在 macOS 的平台邊界（只供離線驗證）。

本檔不是 reader，也不定義 reader 的 wire protocol。它只把兩件平台邊界寫成
可測的程式：

1. 來源固定在核准掛載點、卷身分（VolumeUUID）與核准相對路徑；缺卷、錯卷、
   同名普通目錄、讀取中換卷、symlink 或路徑越界一律拒絕，且不退回其他來源。
2. Unix socket 端點：私有父目錄、端點型別、owner／group／mode、核准客戶端
   （kernel 回報的 peer uid）與有限逾時。只用 AF_UNIX，不開 TCP。

`sandbox_profile()` 產生 macOS sandbox-exec 規則，讓測試以 OS 層拒絕寫入來源、
讀取 producer lock 和非 Unix socket 網路。正式安裝、launchd、帳號與 ACL 不在此。
"""
import errno
import os
import plistlib
import posixpath
import select
import socket
import stat
import struct
import subprocess
import sys
import time

DISKUTIL = '/usr/sbin/diskutil'
SOCKET_DIR_MODE = 0o750
SOCKET_MODE = 0o660
MAX_RELATIVE_PARTS = 16


class BoundaryError(RuntimeError):
    """以固定代碼拒絕；呼叫端只看代碼，不看訊息內的路徑。"""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def require(condition, code):
    if not condition:
        raise BoundaryError(code)


# ---- 來源：掛載點、卷身分、相對路徑 ------------------------------------------

def diskutil_probe(path):
    """回傳 diskutil 對掛載點的身分；失敗即缺卷。"""
    try:
        result = subprocess.run([DISKUTIL, 'info', '-plist', str(path)],
                                capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        raise BoundaryError('mount_missing')
    require(result.returncode == 0, 'mount_missing')
    info = plistlib.loads(result.stdout)
    return {'MountPoint': info.get('MountPoint'), 'VolumeUUID': info.get('VolumeUUID')}


def validate_relative(relative):
    """核准相對路徑只能是正規化的 POSIX 子路徑。"""
    require(isinstance(relative, str) and relative and '\x00' not in relative, 'path_outside_source')
    require(not relative.startswith('/') and posixpath.normpath(relative) == relative, 'path_outside_source')
    parts = relative.split('/')
    require(len(parts) <= MAX_RELATIVE_PARTS
            and all(part not in {'', '.', '..'} for part in parts), 'path_outside_source')
    return parts


class SourceRoot:
    """綁定單一掛載點與 VolumeUUID 的唯讀來源；沒有替代來源參數。"""

    def __init__(self, mount_point, volume_uuid, approved, probe=diskutil_probe, ismount=os.path.ismount):
        mount_point = str(mount_point)
        require(mount_point.startswith('/') and os.path.normpath(mount_point) == mount_point,
                'mount_point_not_canonical')
        require(isinstance(volume_uuid, str) and volume_uuid, 'volume_uuid_missing')
        self.mount_point = mount_point
        self.volume_uuid = volume_uuid
        self.approved = frozenset(approved)
        for relative in self.approved:
            validate_relative(relative)
        self._probe = probe
        self._ismount = ismount

    def identity(self):
        """確認掛載點存在、是真掛載、不經 symlink，且卷身分相符；回傳 st_dev。"""
        try:
            info = os.lstat(self.mount_point)
        except FileNotFoundError:
            raise BoundaryError('mount_missing')
        require(not stat.S_ISLNK(info.st_mode), 'mount_point_symlink')
        require(stat.S_ISDIR(info.st_mode), 'mount_missing')
        # realpath 不同表示路徑某一層是 symlink（例如 /Volumes/X -> 別處）。
        require(os.path.realpath(self.mount_point) == self.mount_point, 'mount_point_symlink')
        # 卸載後留在原處的同名普通目錄不是掛載點。
        require(self._ismount(self.mount_point), 'mount_missing')
        facts = self._probe(self.mount_point)
        require(facts.get('MountPoint') == self.mount_point, 'mount_missing')
        require(facts.get('VolumeUUID') == self.volume_uuid, 'mount_identity_mismatch')
        return info.st_dev

    def read(self, relative, max_bytes=16 * 1024 * 1024, chunk=65536, between_chunks=None):
        """只讀核准檔；逐層 O_NOFOLLOW 開啟，讀前讀後核對卷身分與檔案身分。"""
        parts = validate_relative(relative)
        require(relative in self.approved, 'path_not_approved')
        device = self.identity()
        opened = []
        try:
            current = self._open(self.mount_point, os.O_RDONLY | os.O_DIRECTORY, None, opened)
            require(os.fstat(current).st_dev == device, 'volume_changed')
            for part in parts[:-1]:
                current = self._open(part, os.O_RDONLY | os.O_DIRECTORY, current, opened)
                require(os.fstat(current).st_dev == device, 'path_outside_volume')
            handle = self._open(parts[-1], os.O_RDONLY | os.O_NONBLOCK, current, opened)
            before = os.fstat(handle)
            require(stat.S_ISREG(before.st_mode), 'source_not_regular_file')
            require(before.st_dev == device, 'path_outside_volume')
            require(before.st_size <= max_bytes, 'source_too_large')
            data = bytearray()
            while True:
                try:
                    block = os.read(handle, chunk)
                except OSError:
                    # 開檔後卸載（含強制卸載）會讓 read 失敗；不改讀其他來源。
                    raise BoundaryError('volume_changed')
                if not block:
                    break
                data.extend(block)
                # 讀到超過開檔時的大小即表示檔案被改寫；不跟著無限增長。
                require(len(data) <= before.st_size, 'source_changed_during_read')
                if between_chunks is not None:
                    between_chunks()
            try:
                after = os.fstat(handle)
            except OSError:
                raise BoundaryError('volume_changed')
            require(len(data) == before.st_size
                    and (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                    == (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns),
                    'source_changed_during_read')
        finally:
            for descriptor in reversed(opened):
                os.close(descriptor)
        # 讀完再核一次卷：途中被換卷或卸載都不放行。
        try:
            require(self.identity() == device, 'volume_changed')
        except BoundaryError as error:
            raise BoundaryError('volume_changed') from error
        return bytes(data)

    @staticmethod
    def _open(name, flags, directory, opened):
        try:
            descriptor = os.open(name, flags | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0), dir_fd=directory)
        except OSError as error:
            if error.errno in {errno.ELOOP, errno.EMLINK}:
                raise BoundaryError('path_symlink')
            if error.errno == errno.ENOTDIR:
                # 中間層若是 symlink，O_DIRECTORY|O_NOFOLLOW 在 macOS 回 ENOTDIR。
                raise BoundaryError('path_symlink')
            if error.errno == errno.ENOENT:
                raise BoundaryError('source_missing')
            raise BoundaryError('source_unreadable')
        opened.append(descriptor)
        return descriptor


# ---- Unix socket 端點 ---------------------------------------------------------

def mode_text(mode):
    return oct(stat.S_IMODE(mode))


def peer_uid(connection):
    """回傳 kernel 記錄的對端 uid；不信任客戶端自報身分。"""
    if sys.platform == 'darwin':
        # struct xucred { u_int cr_version; uid_t cr_uid; short cr_ngroups; gid_t cr_groups[16]; }
        raw = connection.getsockopt(0, socket.LOCAL_PEERCRED, struct.calcsize('IIh2x16I'))
        version, uid = struct.unpack_from('II', raw)
        require(version == 0, 'peer_credentials_unavailable')
        return uid
    if hasattr(socket, 'SO_PEERCRED'):
        raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
        return struct.unpack('3i', raw)[1]
    raise BoundaryError('peer_credentials_unavailable')


def recv_exact(connection, size, deadline):
    """在期限內收滿 size bytes；短讀或逾時都拒絕。不規定內容格式。"""
    data = bytearray()
    while len(data) < size:
        remaining = deadline - time.monotonic()
        require(remaining > 0, 'request_timeout')
        connection.settimeout(remaining)
        try:
            block = connection.recv(size - len(data))
        except socket.timeout:
            raise BoundaryError('request_timeout')
        require(block, 'short_read')
        data.extend(block)
    return bytes(data)


class SocketEndpoint:
    """單一 Unix socket 端點；父目錄 0750、socket 0660、owner/group 固定。"""

    def __init__(self, directory, group, allowed_uids, name='reader.sock', owner=None, timeout=5.0):
        directory = str(directory)
        require(directory.startswith('/') and os.path.normpath(directory) == directory, 'socket_dir_not_canonical')
        require('/' not in name and name not in {'', '.', '..'}, 'socket_name_invalid')
        require(0 < timeout <= 60, 'timeout_invalid')
        self.directory = directory
        self.path = os.path.join(directory, name)
        self.group = group
        self.owner = os.geteuid() if owner is None else owner
        self.allowed_uids = frozenset(allowed_uids)
        self.timeout = timeout
        self.listener = None

    def directory_identity(self):
        try:
            info = os.lstat(self.directory)
        except FileNotFoundError:
            raise BoundaryError('socket_dir_missing')
        require(stat.S_ISDIR(info.st_mode), 'socket_dir_identity')
        require(os.path.realpath(self.directory) == self.directory, 'socket_dir_symlink')
        require(info.st_uid == self.owner and info.st_gid == self.group
                and stat.S_IMODE(info.st_mode) == SOCKET_DIR_MODE, 'socket_dir_identity')
        return {'type': 'directory', 'uid': info.st_uid, 'gid': info.st_gid, 'mode': mode_text(info.st_mode)}

    def socket_identity(self):
        try:
            info = os.lstat(self.path)
        except FileNotFoundError:
            return {'exists': False}
        require(stat.S_ISSOCK(info.st_mode), 'socket_path_not_socket')
        require(info.st_uid == self.owner and info.st_gid == self.group
                and stat.S_IMODE(info.st_mode) == SOCKET_MODE, 'reader_socket_identity')
        return {'exists': True, 'type': 'socket', 'uid': info.st_uid, 'gid': info.st_gid,
                'mode': mode_text(info.st_mode)}

    def prepare_directory(self):
        parent = os.path.dirname(self.directory)
        require(os.path.isdir(parent) and not os.path.islink(parent)
                and os.path.realpath(parent) == parent, 'socket_parent_untrusted')
        try:
            os.mkdir(self.directory, SOCKET_DIR_MODE)
        except FileExistsError:
            pass
        else:
            os.chown(self.directory, -1, self.group)
            os.chmod(self.directory, SOCKET_DIR_MODE)
        return self.directory_identity()

    def clear_stale(self):
        """既有路徑：非 socket 拒絕；活端點拒絕且不動它；拒連的舊 socket 才移除。"""
        try:
            info = os.lstat(self.path)
        except FileNotFoundError:
            return 'absent'
        require(stat.S_ISSOCK(info.st_mode), 'socket_path_not_socket')
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(min(self.timeout, 1.0))
        try:
            probe.connect(self.path)
        except (ConnectionRefusedError, FileNotFoundError):
            pass
        except OSError:
            raise BoundaryError('socket_endpoint_unknown')
        else:
            raise BoundaryError('socket_endpoint_live')
        finally:
            probe.close()
        again = os.lstat(self.path)
        require((again.st_dev, again.st_ino) == (info.st_dev, info.st_ino), 'socket_path_changed')
        os.unlink(self.path)
        return 'stale_removed'

    def listen(self, backlog=4):
        self.prepare_directory()
        self.clear_stale()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        require(listener.family == socket.AF_UNIX, 'tcp_forbidden')
        previous = os.umask(0o177)
        try:
            listener.bind(self.path)
        except OSError:
            listener.close()
            raise BoundaryError('socket_bind_failed')
        finally:
            os.umask(previous)
        os.chown(self.path, -1, self.group)
        os.chmod(self.path, SOCKET_MODE)
        listener.listen(backlog)
        self.listener = listener
        self.directory_identity()
        return self.socket_identity()

    def serve_one(self, handler):
        """接一個連線；未授權 uid 直接關閉。回傳結果代碼，不拋給呼叫端。"""
        require(self.listener is not None, 'not_listening')
        ready, _, _ = select.select([self.listener], [], [], self.timeout)
        if not ready:
            return 'accept_timeout'
        connection, _ = self.listener.accept()
        try:
            uid = peer_uid(connection)
            if uid not in self.allowed_uids:
                return 'unauthorized'
            deadline = time.monotonic() + self.timeout
            try:
                handler(connection, deadline)
            except BoundaryError as error:
                return error.code
            return 'served'
        finally:
            connection.close()

    def close(self):
        if self.listener is not None:
            self.listener.close()
            self.listener = None
            try:
                info = os.lstat(self.path)
            except FileNotFoundError:
                return
            if stat.S_ISSOCK(info.st_mode):
                os.unlink(self.path)


def connect(path, timeout):
    """客戶端：只接受 AF_UNIX，連線與收發都有限逾時。"""
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(timeout)
    try:
        client.connect(str(path))
    except socket.timeout:
        client.close()
        raise BoundaryError('connect_timeout')
    except OSError:
        client.close()
        raise BoundaryError('reader_unavailable')
    return client


# ---- macOS sandbox 規則 -------------------------------------------------------

def _quoted(path):
    path = str(path)
    require(path.startswith('/') and '"' not in path and '\\' not in path, 'sandbox_path_invalid')
    return '"' + path + '"'


def sandbox_profile(socket_dir, locks):
    """reader 子行程規則：全面禁寫，只留 socket 目錄；禁網路，只留該目錄的 Unix socket；
    producer lock 連讀都禁止。路徑須為 realpath（sandbox 依實際路徑比對）。"""
    socket_dir = _quoted(socket_dir)
    lines = [
        '(version 1)',
        '(allow default)',
        '(deny file-write*)',
        f'(allow file-write* (subpath {socket_dir}))',
        '(deny network*)',
        f'(allow network-bind (local unix-socket (subpath {socket_dir})))',
        f'(allow network-inbound (local unix-socket (subpath {socket_dir})))',
        f'(allow network-outbound (remote unix-socket (subpath {socket_dir})))',
    ]
    for lock in locks:
        lines.append(f'(deny file-read* file-write* (literal {_quoted(lock)}))')
    return '\n'.join(lines) + '\n'
