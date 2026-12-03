#!/usr/bin/env python3
"""OPS-53 reader 續段：唯一啟動入口。只用標準庫、不載入任何本地模組；驗完才把控制交給程式樹。

正式由 root 擁有的 launchd plist 以 `<核准 Python> -I -B reader_bootstrap.py <參數>` 啟動（安裝卡）。
依序驗，任一步不符即印 `READER_LAUNCH_REFUSED <代碼>`、結束碼 2：

1. 目前執行中的直譯器（kernel 回報的執行檔路徑）就是 `--python`；其 SHA-256 等於 `--python-sha256`。
2. `--python-prefix`（含直譯器本體、標準庫、extension）整棵樹每一層、每個項目都只能由信任身分
   修改，且摘要等於 `--python-prefix-digest`。
3. `--node` 路徑每層可信、SHA-256 等於 `--node-sha256`。
4. 本目錄整棵程式樹（launcher、服務、worker、PIN、上游原碼、node_modules、本檔）每一層、每個檔
   都只能由信任身分修改、沒有 symlink／hard link／特殊檔，摘要等於 `--program-digest`。
5. 直譯器以 `-I -B -S` 執行，實際載入範圍（sys.prefix 系列、sys.path、已載入模組）只在 runtime 前綴與
   程式樹內；程式樹沒有 bytecode 快取。
6. 以同一個直譯器 `-I -B -S` exec 同一棵樹裡的 `reader_launch.py`，參數原樣轉交。

信任前提：所在檔案系統執行所有權（macOS 只收 APFS 且未設 MNT_IGNORE_OWNERSHIP）、owner 在信任
集合、沒有延伸 ACL、group／other 不可寫（root 擁有的 sticky 目錄例外，不得是最後一層）。

唯一例外（HA 12/3 14:0x／15:0x 裁決）：**已核准的 SSD 程式樹**——實際路徑恰好是
`APPROVED_PROGRAM_PARENT/<40 位小寫十六進位 SHA>`，而且所在卷就是以 noowners 掛載在 `APPROVED_PROGRAM_VOLUME`
的 APFS。只對這種程式樹，owner 不當安全依據（noowners 卷回報的 owner 是合成值）；其餘規則照舊：從 `/` 逐層
`O_NOFOLLOW`，卷以上各層照信任前提驗，卷內每層與樹內每項都在同一個卷、無延伸 ACL、group／other 不可寫（無 sticky
例外）、沒有 symlink／hard link／特殊檔／bytecode 快取。完整性只靠整棵樹摘要等於外部釘選的 `--program-digest`
（root 保管的 plist；launcher 另核 root 核准設定與 HA 記錄）。不放寬 `trusted()`，也不放寬其他路徑或卷。
"""
import ctypes
import errno
import hashlib
import os
import stat
import sys

DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0)
UNKNOWN_UID = 99
MNT_IGNORE_OWNERSHIP = 0x00200000
LINUX_OWNERSHIP_TYPES = frozenset({0xEF53, 0x58465342, 0x9123683E, 0x01021994})
HERE = os.path.dirname(os.path.realpath(__file__))
# 已核准 SSD 程式樹的固定位置（HA 12/3 14:0x）：不取自參數或環境。
APPROVED_PROGRAM_VOLUME = '/Volumes/JCV-Projects'
APPROVED_PROGRAM_PARENT = '/Volumes/JCV-Projects/runtime/jcv-ops'
_HEX40 = frozenset('0123456789abcdef')


class Refused(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def require(condition, code):
    if not condition:
        raise Refused(code)


# ---- 信任前提（與 reader_boundary 同一套規則；這裡獨立實作，避免驗證前載入本地模組）--------------

class _Statfs(ctypes.Structure):
    _fields_ = [('f_bsize', ctypes.c_uint32), ('f_iosize', ctypes.c_int32), ('f_blocks', ctypes.c_uint64),
                ('f_bfree', ctypes.c_uint64), ('f_bavail', ctypes.c_uint64), ('f_files', ctypes.c_uint64),
                ('f_ffree', ctypes.c_uint64), ('f_fsid', ctypes.c_int32 * 2), ('f_owner', ctypes.c_uint32),
                ('f_type', ctypes.c_uint32), ('f_flags', ctypes.c_uint32), ('f_fssubtype', ctypes.c_uint32),
                ('f_fstypename', ctypes.c_char * 16), ('f_mntonname', ctypes.c_char * 1024),
                ('f_mntfromname', ctypes.c_char * 1024), ('f_flags_ext', ctypes.c_uint32),
                ('f_reserved', ctypes.c_uint32 * 7)]


def _darwin_statfs(descriptor):
    """macOS 的 fstatfs；查不到回 None（呼叫端一律當作無法證明）。"""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if ctypes.sizeof(_Statfs) != 2168:
            return None
        try:
            function = libc['fstatfs$INODE64']
        except AttributeError:
            function = libc.fstatfs
        function.argtypes = [ctypes.c_int, ctypes.POINTER(_Statfs)]
        result = _Statfs()
        if function(descriptor, ctypes.byref(result)) != 0:
            return None
        return result
    except (OSError, AttributeError):
        return None


def ownership_enforced(descriptor):
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if sys.platform == 'darwin':
            result = _darwin_statfs(descriptor)
            if result is None:
                return False
            return os.fsdecode(result.f_fstypename) == 'apfs' and not result.f_flags & MNT_IGNORE_OWNERSHIP
        if sys.platform.startswith('linux'):
            buffer = ctypes.create_string_buffer(256)
            libc.fstatfs.argtypes = [ctypes.c_int, ctypes.c_void_p]
            if libc.fstatfs(descriptor, buffer) != 0:
                return False
            return ctypes.c_long.from_buffer(buffer).value & 0xFFFFFFFF in LINUX_OWNERSHIP_TYPES
    except (OSError, AttributeError):
        return False
    return False


def has_acl(descriptor):
    if sys.platform == 'darwin':
        libc = ctypes.CDLL(None, use_errno=True)
        get = libc.acl_get_fd_np
        get.argtypes = [ctypes.c_int, ctypes.c_int]
        get.restype = ctypes.c_void_p
        ctypes.set_errno(0)
        acl = get(descriptor, 0x00000100)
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


def trusted(descriptor, uids, code, last=True):
    try:
        info = os.fstat(descriptor)
    except OSError:
        raise Refused(code)
    require(ownership_enforced(descriptor), code)
    require(info.st_uid in uids and not has_acl(descriptor), code)
    if info.st_mode & 0o022:
        require(stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX and info.st_uid == 0 and not last, code)
    return info


def open_trusted_directory(path, uids, code):
    """從 `/` 逐層 O_NOFOLLOW 開到 path，每層驗信任前提；回傳最後一層 fd。"""
    require(path.startswith('/') and os.path.normpath(path) == path and '\0' not in path, code)
    current = os.open('/', DIRECTORY_FLAGS)
    try:
        parts = [part for part in path.split('/') if part]
        trusted(current, uids, code, last=not parts)
        for index, part in enumerate(parts):
            try:
                child = os.open(part, DIRECTORY_FLAGS, dir_fd=current)
            except OSError:
                raise Refused(code)
            os.close(current)
            current = child
            trusted(current, uids, code, last=index == len(parts) - 1)
        return current
    except BaseException:
        os.close(current)
        raise


def _hash_fd(descriptor):
    digest = hashlib.sha256()
    while True:
        block = os.read(descriptor, 1 << 20)
        if not block:
            return digest.hexdigest()
        digest.update(block)


def _inside(path, root):
    return path == root or path.startswith(root + '/')


def walk_within(root, base, relative, depth):
    """從 base（已在樹內）逐段走 relative；每一段都在樹內且存在，途中的 symlink 同樣解析。"""
    for part in relative.split('/'):
        if part in ('', '.'):
            continue
        if part == '..':
            base = os.path.dirname(base)
            require(_inside(base, root), 'runtime_symlink_outside')
            continue
        candidate = base + '/' + part
        require(_inside(candidate, root), 'runtime_symlink_outside')
        if os.path.islink(candidate):
            base = resolve_within(root, candidate, depth + 1)
        else:
            require(os.path.exists(candidate), 'runtime_symlink_outside')
            base = candidate
    return base


def resolve_within(root, link, depth):
    """symlink 的目標：絕對目標須以樹根開頭、再從樹根逐段走；相對目標從 symlink 所在目錄逐段走（最多 16 層）。
    與 reader_entry.pl 的 resolve_within 同一規則。"""
    require(depth <= 16, 'runtime_symlink_outside')
    target = os.readlink(link)
    if target.startswith('/'):
        require(target.startswith(root + '/'), 'runtime_symlink_outside')
        return walk_within(root, root, target[len(root) + 1:], depth)
    return walk_within(root, os.path.dirname(link), target, depth)


# ---- 已核准的 SSD 程式樹（noowners 卷；HA 12/3 裁決）--------------------------------------------

def approved_program_location(root):
    """字串層：root 恰好是 APPROVED_PROGRAM_PARENT/<40 位小寫十六進位>。"""
    if not (isinstance(root, str) and root.startswith('/') and os.path.normpath(root) == root):
        return False
    name = os.path.basename(root)
    return os.path.dirname(root) == APPROVED_PROGRAM_PARENT and len(name) == 40 and set(name) <= _HEX40


def _on_approved_volume(descriptor):
    """fd 所在檔案系統就是以 noowners 掛載在 APPROVED_PROGRAM_VOLUME 的 APFS。"""
    if sys.platform != 'darwin':
        return False
    result = _darwin_statfs(descriptor)
    return (result is not None and os.fsdecode(result.f_fstypename) == 'apfs'
            and bool(result.f_flags & MNT_IGNORE_OWNERSHIP)
            and os.fsdecode(result.f_mntonname) == APPROVED_PROGRAM_VOLUME)


def approved_program_tree(root):
    """root 是否為「已核准 SSD 程式樹」：位置相符，且實際所在卷是 noowners 掛載的核准卷。只決定用哪一套驗證；
    兩套都會從 `/` 逐層重驗。位置相符但卷有執行所有權時照一般規則（owner 仍是依據）。"""
    if not approved_program_location(root):
        return False
    try:
        descriptor = os.open(root, DIRECTORY_FLAGS)
    except OSError:
        return False
    try:
        return _on_approved_volume(descriptor)
    finally:
        os.close(descriptor)


def _approved_level(descriptor, volume_dev, code):
    """核准卷內的一層或一項：同一個卷、無延伸 ACL、group／other 不可寫（不接受 sticky 例外）。owner 不看。"""
    try:
        info = os.fstat(descriptor)
    except OSError:
        raise Refused(code)
    require(_on_approved_volume(descriptor) and info.st_dev == volume_dev, code)
    require(not has_acl(descriptor) and not info.st_mode & 0o022, code)
    return info


def open_approved_program_root(root, uids, code):
    """從 `/` 逐層 O_NOFOLLOW 開到已核准的程式樹根：核准卷以上各層照信任前提（owner、所有權、ACL、權限），
    核准卷的掛載點與其下各層照 _approved_level。回傳（樹根 fd, 核對單項的函式）。"""
    require(approved_program_location(root), code)
    current = os.open('/', DIRECTORY_FLAGS)
    volume_dev = None
    try:
        path = ''
        parts = [part for part in root.split('/') if part]
        trusted(current, uids, code, last=False)
        for part in parts:
            try:
                child = os.open(part, DIRECTORY_FLAGS, dir_fd=current)
            except OSError:
                raise Refused(code)
            os.close(current)
            current = child
            path += '/' + part
            if path == APPROVED_PROGRAM_VOLUME:
                require(_on_approved_volume(current), code)
                volume_dev = os.fstat(current).st_dev
            if volume_dev is None:
                trusted(current, uids, code, last=False)
            else:
                _approved_level(current, volume_dev, code)
        require(volume_dev is not None, code)
    except BaseException:
        os.close(current)
        raise
    return current, lambda descriptor, last: _approved_level(descriptor, volume_dev, code)


def tree_digest(root, uids, code, allow_symlinks=False, approved=False):
    """整棵樹的摘要：sha256(concat(相對路徑 NUL 內容 sha256（symlink 為 'link:'＋目標） LF))，依名稱排序。
    每個目錄與檔都驗信任前提；symlink 只在 allow_symlinks 時接受：核 owner，且實際目標存在、在樹內。
    approved=True（只供已核准的 SSD 程式樹，不與 allow_symlinks 併用）：改以 _approved_level 驗每一項，摘要演算法不變。
    （reader_entry.pl 以同一演算法在直譯器啟動前先算一次。）"""
    if approved:
        require(not allow_symlinks, code)
        top, check = open_approved_program_root(root, uids, code)
    else:
        top = open_trusted_directory(root, uids, code)

        def check(descriptor, last):
            return trusted(descriptor, uids, code, last=last)
    lines = []

    def walk(directory, prefix):
        for name in sorted(os.listdir(directory)):
            relative = prefix + name
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                require(allow_symlinks or name != '__pycache__', 'program_tree_invalid')
                child = os.open(name, DIRECTORY_FLAGS, dir_fd=directory)
                try:
                    check(child, False)
                    walk(child, relative + '/')
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode):
                # 程式樹不得有 bytecode 快取：直譯器只執行已驗的來源（runtime 前綴內的 .pyc 由摘要釘選）。
                require(allow_symlinks or not name.endswith(('.pyc', '.pyo')), 'program_tree_invalid')
                handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0), dir_fd=directory)
                try:
                    held = check(handle, True)
                    require(stat.S_ISREG(held.st_mode), code)  # 開啟後的實體仍是一般檔（不是換上來的別種項目）
                    require(held.st_nlink == 1 or allow_symlinks, 'program_tree_invalid')
                    lines.append(f'{relative}\0{_hash_fd(handle)}\n')
                finally:
                    os.close(handle)
            elif stat.S_ISLNK(info.st_mode) and allow_symlinks:
                require(info.st_uid in uids, code)
                target = os.readlink(name, dir_fd=directory)
                # 逐段解析：每一段（含中途經過的 symlink 與 `..`）都必須在樹內且存在，不只看終點。
                resolve_within(root, os.path.join(root, relative), 0)
                lines.append(f'{relative}\0link:{target}\n')
            else:
                raise Refused('program_tree_invalid' if not allow_symlinks else code)
    try:
        walk(top, '')
    except OSError:
        raise Refused(code)  # 讀不到（權限、消失）就無法證明：拒絕
    finally:
        os.close(top)
    return hashlib.sha256(''.join(lines).encode()).hexdigest()


def program_digest(root, uids):
    """程式樹摘要。一般程式樹照信任前提（含 owner）；已核准的 SSD 程式樹（noowners 核准卷上的固定位置）改用
    approved 規則。摘要演算法與輸出兩者相同；是否可放行仍由呼叫端與外部釘選逐字比對決定。"""
    return tree_digest(root, uids, 'program_untrusted', approved=approved_program_tree(root))


def runtime_digest(prefix, uids):
    """runtime 前綴（例如 Python framework 的版本目錄）：允許樹內 symlink（不跟隨）。"""
    return tree_digest(prefix, uids, 'runtime_untrusted', allow_symlinks=True)


def verify_executable(path, expected_sha, uids):
    require(path.startswith('/') and os.path.realpath(path) == path, 'runtime_invalid')
    parent = open_trusted_directory(os.path.dirname(path), uids, 'runtime_untrusted')
    try:
        try:
            handle = os.open(os.path.basename(path), os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
                             dir_fd=parent)
        except OSError:
            raise Refused('runtime_invalid')
    finally:
        os.close(parent)
    try:
        info = trusted(handle, uids, 'runtime_untrusted')
        require(stat.S_ISREG(info.st_mode) and info.st_mode & 0o111, 'runtime_invalid')
        require(_hash_fd(handle) == expected_sha, 'runtime_digest_mismatch')
    finally:
        os.close(handle)
    return path


def running_executable():
    """kernel 回報的目前行程執行檔（不信任 sys.executable 或環境變數）。"""
    if sys.platform == 'darwin':
        libproc = ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True)
        buffer = ctypes.create_string_buffer(4096)
        libproc.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        length = libproc.proc_pidpath(os.getpid(), buffer, ctypes.sizeof(buffer))
        require(length > 0, 'runtime_invalid')
        return os.path.realpath(os.fsdecode(buffer.value))
    return os.path.realpath(os.readlink('/proc/self/exe'))


# ---- 入口 ------------------------------------------------------------------------------

def _values(argv, name):
    out = []
    for index, value in enumerate(argv[:-1]):
        if value == name:
            out.append(argv[index + 1])
    return out


def _single(argv, name):
    values = _values(argv, name)
    require(len(values) == 1, 'arguments_invalid')
    return values[0]


def loaded_runtime_problem(prefix, roots):
    """直譯器實際的載入範圍只在已驗的 runtime 前綴內（sys.prefix 系列、sys.path、已載入模組的檔案），
    以 `-I -B -S` 啟動（不載入 site、不讀環境、不寫 bytecode）。"""
    if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):
        return 'runtime_flags'
    if any(os.path.realpath(p) != prefix for p in (sys.prefix, sys.exec_prefix, sys.base_prefix, sys.base_exec_prefix)):
        return 'runtime_prefix'
    if any(entry and not (os.path.realpath(entry) + '/').startswith(prefix + '/') for entry in sys.path):
        return 'runtime_path'
    allowed = tuple(root.rstrip('/') + '/' for root in (prefix, *roots))
    for module in list(sys.modules.values()):
        path = getattr(module, '__file__', None)
        if path and not os.path.realpath(path).startswith(allowed):
            return 'runtime_module'
    return None


def verify(argv, program_root=HERE):
    """回傳（python, 轉交給 launcher 的參數）。"""
    try:
        uids = frozenset(int(value) for value in _values(argv, '--trusted-uid'))
    except ValueError:
        raise Refused('arguments_invalid')
    require(uids and UNKNOWN_UID not in uids, 'trusted_uids_invalid')
    python = _single(argv, '--python')
    prefix = _single(argv, '--python-prefix')
    require(running_executable() == python, 'runtime_not_running_python')
    problem = loaded_runtime_problem(prefix, [program_root])
    require(problem is None, problem or 'runtime_flags')
    verify_executable(python, _single(argv, '--python-sha256'), uids)
    require(prefix.startswith('/') and os.path.realpath(prefix) == prefix and python.startswith(prefix + '/'),
            'runtime_invalid')
    require(runtime_digest(prefix, uids) == _single(argv, '--python-prefix-digest'), 'runtime_digest_mismatch')
    verify_executable(_single(argv, '--node'), _single(argv, '--node-sha256'), uids)
    require(program_digest(program_root, uids) == _single(argv, '--program-digest'), 'program_digest_mismatch')
    return python


def main(argv=None, execve=os.execve):
    argv = sys.argv[1:] if argv is None else argv
    try:
        python = verify(argv)
    except Refused as error:
        print(f'READER_LAUNCH_REFUSED {error.code}', file=sys.stderr)
        return 2
    command = [python, '-I', '-B', '-S', os.path.join(HERE, 'reader_launch.py'), *argv]
    execve(python, command, {'PATH': '/usr/bin:/bin', 'LANG': 'C'})
    return 1


if __name__ == '__main__':
    sys.exit(main())
