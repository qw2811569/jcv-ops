#!/usr/bin/env python3
"""OPS-53 第一階段：reader 在 macOS 的平台邊界（只供離線驗證）。

本檔不是 reader，也不定義 reader 的 wire protocol。它只把兩件平台邊界寫成
可測的程式：

1. 來源固定在核准掛載點、卷身分（VolumeUUID）與核准相對路徑。掛載點從 `/`
   逐層以 `O_NOFOLLOW` 開啟，卷身分綁在「已開啟的掛載點描述符」上
   （`fstatfs` 取裝置 → `diskutil` 取 UUID → 再 `fstatfs` 確認未變）。讀完後在
   描述符仍開啟時複核卷，並從 `/` 重走一次路徑，確認核准路徑仍指向同一檔。
   缺卷、錯卷、同名普通目錄、讀取中換卷或換檔、symlink、hard link、越界一律
   拒絕，且不退回其他來源。
2. Unix socket 端點：可信祖先目錄、私有父目錄（以描述符操作）、端點型別與
   owner／group／mode、核准客戶端與伺服端的 kernel 憑證、以 lock 序列化的
   啟停（只回收自己建立的端點）、共用絕對期限。只用 AF_UNIX，不開 TCP。

`sandbox_profile()` 產生 macOS sandbox-exec 規則：全面禁寫（只留 socket 目錄）、
來源只開放核准檔與其上層目錄、producer lock 連讀都禁、網路只留 socket 目錄
的 Unix socket。正式安裝、launchd、帳號與 ACL 不在此。
"""
import ctypes
import errno
import fcntl
import os
import plistlib
import posixpath
import socket
import stat
import struct
import subprocess
import sys
import threading
import time

DISKUTIL = '/usr/sbin/diskutil'
SOCKET_DIR_MODE = 0o750
SOCKET_MODE = 0o660
MAX_RELATIVE_PARTS = 16
DEFAULT_TIMEOUT = 30.0
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0)


class BoundaryError(RuntimeError):
    """以固定代碼拒絕；呼叫端只看代碼，不看訊息內的路徑。"""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def require(condition, code):
    if not condition:
        raise BoundaryError(code)


def remaining(deadline, code):
    """距絕對期限（time.monotonic）的秒數；已過期即拒絕。"""
    left = deadline - time.monotonic()
    require(left > 0, code)
    return left


def canonical_absolute(path, code):
    path = str(path)
    require(path.startswith('/') and '\x00' not in path and os.path.normpath(path) == path
            and not path.startswith('//'), code)
    return path


def open_component(name, flags, directory, missing, symlink):
    try:
        return os.open(name, flags | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0), dir_fd=directory)
    except OSError as error:
        # 該層是 symlink 時 macOS 回 ELOOP（最後一層）或 ENOTDIR（配 O_DIRECTORY）。
        if error.errno in {errno.ELOOP, errno.EMLINK, errno.ENOTDIR}:
            raise BoundaryError(symlink)
        if error.errno == errno.ENOENT:
            raise BoundaryError(missing)
        raise BoundaryError(missing if flags & os.O_DIRECTORY else 'source_unreadable')


def walk_directories(path, missing, symlink, check=None, keep_all=False):
    """從 `/` 逐層 O_NOFOLLOW 開目錄；回傳（上一層 fd, 最後一層 fd）。check(fd) 套用到每一層。
    keep_all=True 時回傳從 `/` 起的全部 fd（呼叫端負責關閉），供讀後複核父子關係。"""
    path = canonical_absolute(path, symlink)
    parts = [part for part in path.split('/') if part]
    require(parts, symlink)
    descriptors = [os.open('/', DIRECTORY_FLAGS)]
    try:
        if check:
            check(descriptors[-1])
        for part in parts:
            descriptors.append(open_component(part, DIRECTORY_FLAGS, descriptors[-1], missing, symlink))
            if check:
                check(descriptors[-1])
        if keep_all:
            return descriptors
        for descriptor in descriptors[:-2]:
            os.close(descriptor)
        return descriptors[-2], descriptors[-1]
    except BaseException:
        for descriptor in descriptors:
            os.close(descriptor)
        raise


# ---- 卷身分：綁在已開啟的描述符 -------------------------------------------------

class _Statfs(ctypes.Structure):
    # macOS <sys/mount.h> 64-bit inode 版 struct statfs（2168 bytes）。
    _fields_ = [('f_bsize', ctypes.c_uint32), ('f_iosize', ctypes.c_int32),
                ('f_blocks', ctypes.c_uint64), ('f_bfree', ctypes.c_uint64), ('f_bavail', ctypes.c_uint64),
                ('f_files', ctypes.c_uint64), ('f_ffree', ctypes.c_uint64), ('f_fsid', ctypes.c_int32 * 2),
                ('f_owner', ctypes.c_uint32), ('f_type', ctypes.c_uint32), ('f_flags', ctypes.c_uint32),
                ('f_fssubtype', ctypes.c_uint32), ('f_fstypename', ctypes.c_char * 16),
                ('f_mntonname', ctypes.c_char * 1024), ('f_mntfromname', ctypes.c_char * 1024),
                ('f_flags_ext', ctypes.c_uint32), ('f_reserved', ctypes.c_uint32 * 7)]


def _darwin_statfs(descriptor, code):
    require(sys.platform == 'darwin', code)
    require(ctypes.sizeof(_Statfs) == 2168, code)
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        function = libc['fstatfs$INODE64']
    except AttributeError:
        function = libc.fstatfs
    function.argtypes = [ctypes.c_int, ctypes.POINTER(_Statfs)]
    function.restype = ctypes.c_int
    result = _Statfs()
    if function(descriptor, ctypes.byref(result)) != 0:
        raise BoundaryError(code)
    return result


def fstatfs(descriptor):
    """描述符所在掛載實例的掛載點、裝置與 fsid（macOS）。"""
    require(sys.platform == 'darwin', 'volume_probe_unsupported')
    result = _darwin_statfs(descriptor, 'volume_changed')
    return {'mountPoint': os.fsdecode(result.f_mntonname), 'device': os.fsdecode(result.f_mntfromname),
            'fsid': tuple(result.f_fsid), 'type': os.fsdecode(result.f_fstypename)}


# ---- 檔案系統的所有權語義 -----------------------------------------------------

MNT_IGNORE_OWNERSHIP = 0x00200000  # macOS <sys/mount.h>；同值 MNT_UNKNOWNPERMISSIONS
# 一期只收 APFS。HFS+ 即使啟用所有權，磁碟上存成 _unknown 的 owner 仍可能浮動（hdiutil(1)），
# 從 fd 無法可靠排除，所以 HFS+ 與其他類型一律拒絕。
DARWIN_OWNERSHIP_TYPES = frozenset({'apfs'})
UNKNOWN_UID = 99  # macOS _unknown；浮動 owner 的磁碟值，不得列入信任集合
# Linux f_type（<linux/magic.h>）：只收真正保存並執行 POSIX owner／mode 的本機檔案系統。
LINUX_OWNERSHIP_TYPES = frozenset({0xEF53, 0x58465342, 0x9123683E, 0x01021994})  # ext2-4、xfs、btrfs、tmpfs


def ownership_semantics(descriptor):
    """描述符所在檔案系統的（類型, 是否執行 owner／mode）。無法判定時回（None, False）。

    macOS：類型須為 apfs（HFS+ 與其他類型拒絕），且掛載旗標沒有 MNT_IGNORE_OWNERSHIP（忽略所有權時 st_uid
    是合成值，權限判斷不看 owner）。Linux 只供離線測試：類型須在白名單。其他平台不判定。
    """
    try:
        if sys.platform == 'darwin':
            result = _darwin_statfs(descriptor, 'ownership_not_enforced')
            kind = os.fsdecode(result.f_fstypename)
            return kind, kind in DARWIN_OWNERSHIP_TYPES and not result.f_flags & MNT_IGNORE_OWNERSHIP
        if sys.platform.startswith('linux'):
            libc = ctypes.CDLL(None, use_errno=True)
            buffer = ctypes.create_string_buffer(256)  # struct statfs 開頭是 f_type（long）
            libc.fstatfs.argtypes = [ctypes.c_int, ctypes.c_void_p]
            libc.fstatfs.restype = ctypes.c_int
            if libc.fstatfs(descriptor, buffer) != 0:
                return None, False
            kind = ctypes.c_long.from_buffer(buffer).value & 0xFFFFFFFF
            return hex(kind), kind in LINUX_OWNERSHIP_TYPES
    except (BoundaryError, OSError, AttributeError):
        return None, False
    return None, False


def require_ownership_enforced(descriptor, code='ownership_not_enforced'):
    require(ownership_semantics(descriptor)[1], code)


def diskutil_info(device, deadline):
    try:
        result = subprocess.run([DISKUTIL, 'info', '-plist', device], capture_output=True,
                                timeout=min(30.0, remaining(deadline, 'source_timeout')))
    except subprocess.TimeoutExpired:
        raise BoundaryError('source_timeout')
    except OSError:
        raise BoundaryError('mount_missing')
    require(result.returncode == 0, 'mount_missing')
    return plistlib.loads(result.stdout)


def volume_identity(mount_fd, mount_point, deadline):
    """UUID 取自描述符所在的掛載實例：fstatfs → diskutil（依裝置）→ 再 fstatfs 不變。"""
    first = fstatfs(mount_fd)
    require(first['mountPoint'] == mount_point, 'mount_missing')
    info = diskutil_info(first['device'], deadline)
    require(info.get('DeviceNode') == first['device'] and info.get('MountPoint') == mount_point, 'mount_missing')
    require(fstatfs(mount_fd) == first, 'volume_changed')
    return {'MountPoint': mount_point, 'VolumeUUID': info.get('VolumeUUID'), 'fsid': first['fsid'],
            'device': first['device']}


def is_mount_root(mount_fd, parent_fd):
    """描述符層級的掛載判斷：掛載根與上一層不在同一裝置。"""
    return os.fstat(mount_fd).st_dev != os.fstat(parent_fd).st_dev


# ---- 來源 ---------------------------------------------------------------------

def validate_relative(relative):
    """核准相對路徑只能是正規化的 POSIX 子路徑。"""
    require(isinstance(relative, str) and relative and '\x00' not in relative, 'path_outside_source')
    require(not relative.startswith('/') and posixpath.normpath(relative) == relative, 'path_outside_source')
    parts = relative.split('/')
    require(len(parts) <= MAX_RELATIVE_PARTS
            and all(part not in {'', '.', '..'} for part in parts), 'path_outside_source')
    return parts


def file_key(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)


def directory_keys(descriptors):
    """卷內沿途目錄（含掛載根）的身分與變更；rename、增刪項目都會動到 mtime／ctime。
    取樣失敗一律視為路徑已變。"""
    try:
        return [(info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)
                for info in map(os.fstat, descriptors)]
    except OSError:
        raise BoundaryError('source_path_changed')


def linked(descriptors, names, leaf=None):
    """以手上的 fd 核父子關係：每個父 fd 底下的名稱，現在仍指向下一層 fd 的同一 inode。
    祖先被換走時，舊父 fd 底下的名稱會指到別的 inode（或不存在）。leaf=(名稱, fd) 再核最後一檔。"""
    try:
        pairs = list(zip(descriptors[:-1], names, descriptors[1:]))
        if leaf is not None:
            pairs.append((descriptors[-1], leaf[0], leaf[1]))
        for parent, name, child in pairs:
            named = os.stat(name, dir_fd=parent, follow_symlinks=False)
            held = os.fstat(child)
            if (named.st_dev, named.st_ino) != (held.st_dev, held.st_ino):
                return False
        return True
    except OSError:
        return False


# ---- 信任前提：路徑只能由信任身分修改 ----------------------------------------

ACL_TYPE_EXTENDED = 0x00000100


def has_acl(descriptor):
    """物件是否帶延伸 ACL（可能把修改權授給 mode 以外的身分）。無法判定時回 True（fail closed）。"""
    if sys.platform == 'darwin':
        libc = ctypes.CDLL(None, use_errno=True)
        get = libc.acl_get_fd_np
        get.argtypes = [ctypes.c_int, ctypes.c_int]
        get.restype = ctypes.c_void_p
        ctypes.set_errno(0)
        acl = get(descriptor, ACL_TYPE_EXTENDED)
        if acl:
            libc.acl_free.argtypes = [ctypes.c_void_p]
            libc.acl_free(acl)
            return True
        return ctypes.get_errno() != errno.ENOENT
    if sys.platform.startswith('linux'):
        absent = {getattr(errno, 'ENODATA', errno.ENOENT), errno.ENOTSUP, getattr(errno, 'EOPNOTSUPP', errno.ENOTSUP)}
        for name in ('system.posix_acl_access', 'system.posix_acl_default'):
            try:
                os.getxattr(descriptor, name)
                return True
            except OSError as error:
                if error.errno not in absent:
                    return True
        return False
    return True


def path_has_acl(path):
    """以路徑（不跟 symlink）讀該名稱所指物件的延伸 ACL；Unix socket 的檔案系統物件不能 open，連線用的 socket fd 也不是
    那個 vnode，所以只能走路徑。無法判定時回 True（fail closed）。呼叫端自己要在讀前讀後核名稱身分（named_acl_absent）。"""
    if sys.platform == 'darwin':
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            get = libc.acl_get_link_np
            get.argtypes = [ctypes.c_char_p, ctypes.c_int]
            get.restype = ctypes.c_void_p
            ctypes.set_errno(0)
            acl = get(os.fsencode(path), ACL_TYPE_EXTENDED)
            if acl:
                libc.acl_free.argtypes = [ctypes.c_void_p]
                libc.acl_free(acl)
                return True
            return ctypes.get_errno() != errno.ENOENT
        except (OSError, AttributeError, ValueError):
            return True
    if sys.platform.startswith('linux'):
        absent = {getattr(errno, 'ENODATA', errno.ENOENT), errno.ENOTSUP, getattr(errno, 'EOPNOTSUPP', errno.ENOTSUP)}
        for name in ('system.posix_acl_access', 'system.posix_acl_default'):
            try:
                os.getxattr(path, name, follow_symlinks=False)
                return True
            except OSError as error:
                if error.errno not in absent:
                    return True
        return False
    return True


def named_acl_absent(dir_fd, directory, name, key, acl_code, changed_code):
    """directory/name（不跟 symlink）沒有延伸 ACL，而且讀 ACL 的前後：名稱 directory 仍是 dir_fd 那個目錄、
    名稱 name 仍是 key（(dev, ino)）那個物件且 ctime 未變（改 ACL 會改 ctime）。身分不符或讀不到以 changed_code、
    有 ACL 或無法判定以 acl_code 拒絕。回傳讀到的 stat。"""
    def sample():
        try:
            held = os.fstat(dir_fd)
            named_dir = os.stat(directory, follow_symlinks=False)
            entry = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        except OSError:
            raise BoundaryError(changed_code)
        require((named_dir.st_dev, named_dir.st_ino) == (held.st_dev, held.st_ino)
                and (entry.st_dev, entry.st_ino) == tuple(key), changed_code)
        return entry
    before = sample()
    present = path_has_acl(os.path.join(directory, name))
    after = sample()
    require(after.st_ctime_ns == before.st_ctime_ns, changed_code)
    require(not present, acl_code)
    return after


def require_trusted_chain(descriptors, trusted, codes):
    """信任前提：路徑上每一層只能由信任身分修改。

    每一層：所在檔案系統確實執行 owner／mode（macOS 不得忽略所有權；判定不了即拒絕，
    回 ownership_not_enforced）、owner 屬於 trusted、沒有延伸 ACL、group／other 不可寫。唯一例外是 root 擁有
    的 sticky 目錄（如 Linux /tmp）：他人可在其中建檔，但不能改名或刪除別人的項目，
    而下一層本身也必須由信任身分擁有（迴圈下一輪會檢查），且它不能是最後一層。
    codes[i] 是第 i 層不符時的拒絕碼。無法取樣即拒絕。
    """
    for index, descriptor in enumerate(descriptors):
        code = codes[index]
        try:
            info = os.fstat(descriptor)
        except OSError:
            raise BoundaryError(code)
        # owner／mode 只有在檔案系統真的執行所有權時才有意義，所以先驗。
        require_ownership_enforced(descriptor)
        require(info.st_uid in trusted, code)
        require(not has_acl(descriptor), code)
        if info.st_mode & 0o022:
            require(stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX and info.st_uid == 0
                    and index + 1 < len(descriptors), code)


class SourceRoot:
    """綁定單一掛載點與 VolumeUUID 的唯讀來源；沒有替代來源參數。

    信任前提（見 README「信任模型」）：從 `/` 到核准檔的每一層只能由 trusted_uids 修改。
    驗不過就拒絕；保證只在這個前提下成立。逐層取樣只用來偵測信任身分自己的並行變動，
    不是原子保證。

    hard link 條件：核准檔必須 st_nlink == 1。同卷的其他名稱可能指向同一 inode，
    這裡不信任；若原 reader 需要 hard link，要等原碼與契約再議。
    """

    def __init__(self, mount_point, volume_uuid, approved, probe=volume_identity, mount_root=is_mount_root,
                 trusted_uids=(0,)):
        self.mount_point = canonical_absolute(mount_point, 'mount_point_not_canonical')
        self.trusted_uids = frozenset(trusted_uids)
        require(self.trusted_uids, 'trusted_uids_missing')
        require(UNKNOWN_UID not in self.trusted_uids, 'trusted_uids_invalid')
        require(isinstance(volume_uuid, str) and volume_uuid, 'volume_uuid_missing')
        self.volume_uuid = volume_uuid
        self.approved = frozenset(approved)
        for relative in self.approved:
            validate_relative(relative)
        self._probe = probe
        self._mount_root = mount_root
        self._poisoned = False

    def _open_mount(self, deadline):
        """回傳（從 `/` 到掛載根的全部 fd, 卷身分）；fd 由呼叫端關閉。"""
        chain = walk_directories(self.mount_point, 'mount_missing', 'mount_point_symlink', keep_all=True)
        parent, mount = chain[-2], chain[-1]
        try:
            # 卸載後留在原處的同名普通目錄不是掛載根。
            require(self._mount_root(mount, parent), 'mount_missing')
            facts = self._probe(mount, self.mount_point, deadline)
            require(facts.get('MountPoint') == self.mount_point, 'mount_missing')
            require(facts.get('VolumeUUID') == self.volume_uuid, 'mount_identity_mismatch')
            info = os.fstat(mount)
            return chain, (facts['VolumeUUID'], facts.get('fsid'), info.st_dev, info.st_ino)
        except BaseException:
            for descriptor in chain:
                os.close(descriptor)
            raise

    def _open_file(self, mount, parts, device, opened, max_bytes):
        """回傳（檔 fd, 檔 stat, 沿途目錄 fd 清單；第一個是掛載根）。"""
        current = mount
        directories = [mount]
        for part in parts[:-1]:
            current = open_component(part, DIRECTORY_FLAGS, current, 'source_missing', 'path_symlink')
            opened.append(current)
            directories.append(current)
            require(os.fstat(current).st_dev == device, 'path_outside_volume')
        handle = open_component(parts[-1], os.O_RDONLY | os.O_NONBLOCK, current, 'source_missing', 'path_symlink')
        opened.append(handle)
        info = os.fstat(handle)
        require(stat.S_ISREG(info.st_mode), 'source_not_regular_file')
        require(info.st_dev == device, 'path_outside_volume')
        require(info.st_nlink == 1, 'source_hardlinked')
        require(info.st_size <= max_bytes, 'source_too_large')
        return handle, info, directories

    def _require_trusted(self, chain, directories, handle):
        """chain：`/`…掛載根；directories：掛載根…核准檔上層；handle：核准檔。"""
        descriptors = chain[:-1] + directories + [handle]
        ancestors = len(chain) - 1
        codes = ['mount_ancestor_untrusted'] * ancestors + ['source_untrusted'] * (len(descriptors) - ancestors)
        require_trusted_chain(descriptors, self.trusted_uids, codes)

    def identity(self, deadline=None):
        """供呼叫端單獨檢查卷；回傳綁在描述符上的身分。"""
        chain, ident = self._open_mount(deadline or time.monotonic() + DEFAULT_TIMEOUT)
        for descriptor in chain:
            os.close(descriptor)
        return ident

    def read(self, relative, deadline=None, max_bytes=16 * 1024 * 1024, chunk=65536, between_chunks=None):
        require(not self._poisoned, 'source_poisoned')
        parts = validate_relative(relative)
        require(relative in self.approved, 'path_not_approved')
        deadline = deadline or time.monotonic() + DEFAULT_TIMEOUT
        remaining(deadline, 'source_timeout')
        first_chain, ident = self._open_mount(deadline)
        mount = first_chain[-1]
        opened = list(first_chain)
        mount_names = [part for part in self.mount_point.split('/') if part]
        names = mount_names + parts[:-1]
        try:
            handle, before, first_dirs = self._open_file(mount, parts, ident[2], opened, max_bytes)
            self._require_trusted(first_chain, first_dirs, handle)
            route = directory_keys(first_dirs)
            data = bytearray()
            while True:
                remaining(deadline, 'source_timeout')
                try:
                    block = os.read(handle, chunk)
                except OSError:
                    # 開檔後卸載（含強制卸載）會讓 read 失敗；不改讀其他來源。
                    raise BoundaryError('volume_changed')
                if not block:
                    break
                data.extend(block)
                # 讀到超過開檔時的大小即表示被改寫；不跟著無限增長。
                require(len(data) <= before.st_size, 'source_changed_during_read')
                if between_chunks is not None:
                    between_chunks()
            try:
                after = os.fstat(handle)
            except OSError:
                raise BoundaryError('volume_changed')
            require(len(data) == before.st_size and file_key(after) == file_key(before),
                    'source_changed_during_read')
            require(directory_keys(first_dirs) == route, 'source_path_changed')
            # 描述符仍開啟時複核卷：同一掛載實例、同一 UUID／fsid。
            try:
                facts = self._probe(mount, self.mount_point, deadline)
                info = os.fstat(mount)
            except BoundaryError as error:
                if error.code == 'source_timeout':
                    raise
                raise BoundaryError('volume_changed') from error
            except OSError:
                raise BoundaryError('volume_changed')
            require((facts.get('VolumeUUID'), facts.get('fsid'), info.st_dev, info.st_ino) == ident
                    and facts.get('MountPoint') == self.mount_point, 'volume_changed')
            # 從 `/` 重走：核准路徑必須仍指向同一卷、同一檔。
            try:
                second_chain, ident_again = self._open_mount(deadline)
            except BoundaryError as error:
                if error.code == 'source_timeout':
                    raise
                raise BoundaryError('volume_changed') from error
            opened.extend(second_chain)
            again = second_chain[-1]
            require(ident_again == ident, 'volume_changed')
            try:
                again_file, now, second_dirs = self._open_file(again, parts, ident[2], opened, max_bytes)
            except BoundaryError as error:
                raise BoundaryError('source_path_changed') from error
            require(file_key(now) == file_key(before), 'source_path_changed')
            # 重走的每一層與第一次相同，且在重走「結束後」兩組 fd 都未被改名或改內容：
            # 複核途中換掉某層，舊 fd 的 ctime 會變。
            require(directory_keys(second_dirs) == route and directory_keys(first_dirs) == route,
                    'source_path_changed')
            # 最後以兩組手上的 fd 核整條父子鏈：`/` → 掛載根 → 卷內各層 → 核准檔。
            # 掛載點上層（卷外）的目錄常有無關增刪，只核父子 inode，不核時間戳。
            require([key[:2] for key in directory_keys(second_chain[:-1])]
                    == [key[:2] for key in directory_keys(first_chain[:-1])], 'source_path_changed')
            require(linked(first_chain[:-1] + first_dirs, names, (parts[-1], handle))
                    and linked(second_chain[:-1] + second_dirs, names, (parts[-1], again_file)),
                    'source_path_changed')
            # 信任前提在最後再核一次（兩組 fd）：讀取期間任何一層變成非信任身分可改，就拒絕。
            self._require_trusted(second_chain, second_dirs, again_file)
            self._require_trusted(first_chain, first_dirs, handle)
            remaining(deadline, 'source_timeout')
            return bytes(data)
        finally:
            for descriptor in reversed(opened):
                os.close(descriptor)

    def read_bounded(self, relative, deadline, **options):
        """期限內一定回來。單一 read() 卡在 I/O 時無法取消：此時回 source_timeout，
        並把本來源標成 poisoned，之後全部拒絕，交由上層結束行程回收。"""
        require(not self._poisoned, 'source_poisoned')
        result = {}

        def work():
            try:
                result['data'] = self.read(relative, deadline=deadline, **options)
            except BoundaryError as error:
                result['error'] = error
            except Exception:  # noqa: BLE001 — 非預期錯誤一律轉成來源拒絕碼
                result['error'] = BoundaryError('source_unreadable')
        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        worker.join(max(0.0, deadline - time.monotonic()))
        if worker.is_alive():
            self._poisoned = True
            raise BoundaryError('source_timeout')
        # 不論成功或失敗，結果都要在同一個絕對期限內取得才採用。
        remaining(deadline, 'source_timeout')
        if 'error' in result:
            raise result['error']
        require('data' in result, 'source_unreadable')
        return result['data']


# ---- Unix socket 端點 ---------------------------------------------------------

def mode_text(mode):
    return oct(stat.S_IMODE(mode))


def peer_uid(connection):
    """回傳 kernel 記錄的對端 uid；不信任對端自報身分。"""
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
    """在絕對期限內收滿 size bytes；短讀或逾時都拒絕。不規定內容格式。"""
    data = bytearray()
    while len(data) < size:
        connection.settimeout(remaining(deadline, 'request_timeout'))
        try:
            block = connection.recv(size - len(data))
        except socket.timeout:
            raise BoundaryError('request_timeout')
        require(block, 'short_read')
        data.extend(block)
    return bytes(data)


def send_all(connection, data, deadline):
    """在同一個絕對期限內送完；對端不收即逾時。"""
    view = memoryview(data)
    while view:
        connection.settimeout(remaining(deadline, 'response_timeout'))
        try:
            sent = connection.send(view)
        except socket.timeout:
            raise BoundaryError('response_timeout')
        except (BrokenPipeError, ConnectionResetError):
            raise BoundaryError('peer_closed')
        view = view[sent:]


def trusted_ancestor(descriptor):
    """祖先目錄只能由 root 或本身分擁有，沒有延伸 ACL，且他人不可寫（root 擁有的 sticky 目錄除外）。"""
    info = os.fstat(descriptor)
    require_ownership_enforced(descriptor, 'socket_parent_untrusted')
    require(stat.S_ISDIR(info.st_mode) and info.st_uid in {0, os.geteuid()}, 'socket_parent_untrusted')
    require(not has_acl(descriptor), 'socket_parent_untrusted')
    require(not info.st_mode & 0o022 or (info.st_mode & stat.S_ISVTX and info.st_uid == 0),
            'socket_parent_untrusted')


class SocketEndpoint:
    """單一 Unix socket 端點；父目錄 0750、socket 0660、owner/group 固定。

    啟停以同目錄的 `<name>.lock`（flock）序列化：持鎖者才清舊端點、bind、關閉；
    關閉或失敗時只移除本次 bind 的那個 inode。lock 檔不刪，避免換檔競態。
    """

    def __init__(self, directory, group, allowed_uids, name='reader.sock', owner=None, timeout=5.0):
        self.directory = canonical_absolute(directory, 'socket_dir_not_canonical')
        require('/' not in name and name not in {'', '.', '..'}, 'socket_name_invalid')
        require(0 < timeout <= 60, 'timeout_invalid')
        self.name = name
        self.lock_name = name + '.lock'
        self.path = os.path.join(self.directory, name)
        self.group = group
        self.owner = os.geteuid() if owner is None else owner
        self.allowed_uids = frozenset(allowed_uids)
        self.timeout = timeout
        self.listener = None
        self._dir_fd = None
        self._lock_fd = None
        self._bound = None

    # 目錄 ---------------------------------------------------------------
    def open_directory(self):
        if self._dir_fd is not None:
            return self.directory_identity()
        parent_path, base = os.path.split(self.directory)
        if parent_path == '/':
            parent = os.open('/', DIRECTORY_FLAGS)
            try:
                trusted_ancestor(parent)
            except BaseException:
                os.close(parent)
                raise
        else:
            grand, parent = walk_directories(parent_path, 'socket_parent_untrusted', 'socket_parent_untrusted',
                                             check=trusted_ancestor)
            os.close(grand)
        try:
            created = False
            try:
                os.mkdir(base, SOCKET_DIR_MODE, dir_fd=parent)
                created = True
            except FileExistsError:
                pass
            directory = open_component(base, DIRECTORY_FLAGS, parent, 'socket_dir_missing', 'socket_dir_symlink')
            try:
                if created:
                    os.fchown(directory, -1, self.group)
                    os.fchmod(directory, SOCKET_DIR_MODE)
                self._dir_fd = directory
                return self.directory_identity()
            except BaseException:
                self._dir_fd = None
                os.close(directory)
                raise
        finally:
            os.close(parent)

    def directory_identity(self):
        require(self._dir_fd is not None, 'socket_dir_missing')
        info = os.fstat(self._dir_fd)
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == self.owner and info.st_gid == self.group
                and stat.S_IMODE(info.st_mode) == SOCKET_DIR_MODE, 'socket_dir_identity')
        require(not has_acl(self._dir_fd), 'socket_dir_identity')
        require_ownership_enforced(self._dir_fd, 'socket_dir_identity')
        try:
            named = os.stat(self.directory, follow_symlinks=False)
        except FileNotFoundError:
            raise BoundaryError('socket_dir_changed')
        require((named.st_dev, named.st_ino) == (info.st_dev, info.st_ino), 'socket_dir_changed')
        return {'type': 'directory', 'uid': info.st_uid, 'gid': info.st_gid, 'mode': mode_text(info.st_mode)}

    def _entry(self):
        try:
            return os.stat(self.name, dir_fd=self._dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def socket_identity(self):
        info = self._entry()
        if info is None:
            return {'exists': False}
        require(stat.S_ISSOCK(info.st_mode), 'socket_path_not_socket')
        require(info.st_uid == self.owner and info.st_gid == self.group
                and stat.S_IMODE(info.st_mode) == SOCKET_MODE, 'reader_socket_identity')
        if self._bound is not None:
            require((info.st_dev, info.st_ino) == self._bound, 'socket_path_changed')
        return {'exists': True, 'type': 'socket', 'uid': info.st_uid, 'gid': info.st_gid,
                'mode': mode_text(info.st_mode)}

    # 生命週期 -------------------------------------------------------------
    def acquire(self):
        require(self._dir_fd is not None, 'socket_dir_missing')
        if self._lock_fd is not None:
            return
        try:
            descriptor = os.open(self.lock_name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
                                 0o600, dir_fd=self._dir_fd)
        except OSError:
            raise BoundaryError('socket_lock_identity')
        try:
            info = os.fstat(descriptor)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == self.owner and info.st_nlink == 1,
                    'socket_lock_identity')
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BoundaryError('socket_endpoint_live')
        except BaseException:
            os.close(descriptor)
            raise
        self._lock_fd = descriptor

    def clear_stale(self):
        """持鎖才可清：非 socket、身分不符、仍可連線都拒絕；拒連且身分相符的才移除。"""
        require(self._lock_fd is not None, 'socket_lock_not_held')
        info = self._entry()
        if info is None:
            return 'absent'
        require(stat.S_ISSOCK(info.st_mode), 'socket_path_not_socket')
        require(info.st_uid == self.owner and info.st_gid == self.group
                and stat.S_IMODE(info.st_mode) == SOCKET_MODE, 'stale_socket_identity')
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
        again = self._entry()
        require(again is not None and (again.st_dev, again.st_ino) == (info.st_dev, info.st_ino), 'socket_path_changed')
        os.unlink(self.name, dir_fd=self._dir_fd)
        return 'stale_removed'

    def listen(self, backlog=4):
        try:
            self.open_directory()
            self.acquire()
            self.clear_stale()
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.listener = listener
            previous = os.umask(0o117)  # bind 直接建立 0660，不留 chmod 前的空窗
            try:
                listener.bind(self.path)
            except OSError:
                raise BoundaryError('socket_bind_failed')
            finally:
                os.umask(previous)
            info = self._entry()
            require(info is not None and stat.S_ISSOCK(info.st_mode), 'socket_path_changed')
            self._bound = (info.st_dev, info.st_ino)
            os.chown(self.name, -1, self.group, dir_fd=self._dir_fd, follow_symlinks=False)
            listener.listen(backlog)
            self.directory_identity()
            return self.socket_identity()
        except BaseException:
            # 清理失敗也不得蓋掉原本的初始化錯誤；close() 自己保證釋放 lock 與目錄 fd。
            try:
                self.close()
            except Exception:  # noqa: BLE001
                pass
            raise

    def close(self):
        """只移除本次 bind 的 inode；無論移除成功與否，都釋放 listener、lock 與目錄描述符。
        移除失敗時在釋放後再拋出。"""
        try:
            try:
                if self.listener is not None:
                    self.listener.close()
            finally:
                self.listener = None
            if self._bound is not None and self._dir_fd is not None:
                info = self._entry()
                if info is not None and stat.S_ISSOCK(info.st_mode) and (info.st_dev, info.st_ino) == self._bound:
                    os.unlink(self.name, dir_fd=self._dir_fd)
        finally:
            self._bound = None
            lock, self._lock_fd = self._lock_fd, None
            directory, self._dir_fd = self._dir_fd, None
            try:
                if lock is not None:
                    os.close(lock)
            finally:
                if directory is not None:
                    os.close(directory)

    # 服務 -----------------------------------------------------------------
    def serve_one(self, handler):
        """接一個連線（accept 有界）；未授權 uid 直接關閉。handler(conn, deadline) 與
        本函式共用同一個絕對期限。回傳結果代碼，不拋給呼叫端。"""
        require(self.listener is not None, 'not_listening')
        self.listener.settimeout(self.timeout)
        try:
            connection, _ = self.listener.accept()
        except socket.timeout:
            return 'accept_timeout'
        deadline = time.monotonic() + self.timeout
        try:
            try:
                uid = peer_uid(connection)
            except OSError:
                return 'peer_closed'
            if uid not in self.allowed_uids:
                return 'unauthorized'
            try:
                handler(connection, deadline)
            except BoundaryError as error:
                return error.code
            return 'served' if time.monotonic() <= deadline else 'deadline_exceeded'
        finally:
            connection.close()


def connect(path, timeout, server_uid):
    """客戶端：只用 AF_UNIX；連上後先核 kernel 回報的伺服端 uid，再交易。"""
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
    try:
        try:
            uid = peer_uid(client)
        except OSError:
            raise BoundaryError('reader_unavailable')
        require(uid == server_uid, 'server_identity')
    except BaseException:
        client.close()
        raise
    return client


# ---- macOS sandbox 規則 -------------------------------------------------------

def _quoted(path):
    path = canonical_absolute(path, 'sandbox_path_invalid')
    require('"' not in path and '\\' not in path, 'sandbox_path_invalid')
    return '"' + path + '"'


def _inside(child, parent):
    return child == parent or child.startswith(parent.rstrip('/') + '/')


def sandbox_profile(socket_dir, source_mount, approved, locks):
    """reader 子行程規則。路徑須為 realpath（sandbox 依實際路徑比對）。

    - 全面禁寫，只留 socket 目錄；socket 目錄與來源樹不得互相包含。
    - 來源整棵禁讀，只開放核准檔與其上層目錄（上層目錄可列名稱，不可讀其他檔）。
    - producer lock 讀寫皆禁，且不得在核准清單內。
    - 網路全禁，只留 socket 目錄內的 Unix socket。
    來源樹以外的讀取不在本規則限制內（runtime 需要），由安裝卡的專用身分處理。
    """
    socket_dir = canonical_absolute(socket_dir, 'sandbox_path_invalid')
    source_mount = canonical_absolute(source_mount, 'sandbox_path_invalid')
    require(not _inside(socket_dir, source_mount) and not _inside(source_mount, socket_dir), 'sandbox_scope_overlap')
    readable = {source_mount}
    files = []
    for relative in sorted(approved):
        parts = validate_relative(relative)
        for index in range(1, len(parts)):
            readable.add(posixpath.join(source_mount, *parts[:index]))
        files.append(posixpath.join(source_mount, relative))
    lock_paths = [canonical_absolute(lock, 'sandbox_path_invalid') for lock in locks]
    require(not set(lock_paths) & (set(files) | readable), 'sandbox_lock_approved')
    s = _quoted(socket_dir)
    lines = [
        '(version 1)',
        '(allow default)',
        '(deny file-write*)',
        f'(allow file-write* (subpath {s}))',
        '(deny network*)',
        f'(allow network-bind (local unix-socket (subpath {s})))',
        f'(allow network-inbound (local unix-socket (subpath {s})))',
        f'(allow network-outbound (remote unix-socket (subpath {s})))',
        f'(deny file-read* (subpath {_quoted(source_mount)}))',
    ]
    for path in sorted(readable) + files:
        lines.append(f'(allow file-read* (literal {_quoted(path)}))')
    for lock in lock_paths:
        lines.append(f'(deny file-read* file-write* (literal {_quoted(lock)}))')
    return '\n'.join(lines) + '\n'
