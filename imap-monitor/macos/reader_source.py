#!/usr/bin/env python3
"""OPS-53 reader 續段：實際請求路徑上的 fd-relative 來源操作（沿用 #66 的防禦邊界）。

服務只在上游原碼（worker）實際發出某個檔案系統呼叫時，才做對應的一個操作；不預讀：
- `stat_entry`：上游的 `lstat`（只回類型與大小，不讀內容）；
- `open_file`：上游的 `open`＋`handle.stat()`（開檔並核身分，不讀內容），描述符留在請求內；
- `read_open`：上游的 `handle.readFile()`，從同一個已驗描述符讀，上限是開檔時的大小；
- `read_link`：上游的 `readlink`；
- `list_directory`：上游的 `readdir`（只回名稱與類型）；
- `open_directory`／`next_entry`：上游的 `opendir`，逐筆讀、上游拒絕即停止。

每個操作都：從 `/` 逐層 `O_NOFOLLOW` 開到掛載根並確認是同一掛載實例；從掛載根逐層以描述符開到
目標，每層同一裝置；操作前以手上 fd 驗信任前提，並取沿途目錄 key 當基準；操作後重走一次，
核基準未變、兩組 fd 的父子鏈（含目標本身）與信任前提；全程在共用絕對期限內，逾期即 poisoned。

卷身分：VolumeUUID 只在啟動時以 diskutil 取得；之後由 `held_probe` 以「launcher 交下的掛載根
描述符仍有效」＋同一 fsid 綁定同一掛載實例（卷被強制卸載時 macOS 撤銷該描述符）。
"""
import os
import stat
import sys
import threading
import time

import reader_boundary as rb

O_SYMLINK = getattr(os, 'O_SYMLINK', None)  # macOS：開啟 symlink 本身
MAX_LINK = 256
# 代表卷已失效或來源不可再用的代碼：服務遇到就停止（鎖存），不只拒絕單次請求。
STOP_CODES = frozenset({'volume_changed', 'mount_missing', 'mount_identity_mismatch', 'mount_point_symlink',
                        'source_timeout', 'source_poisoned'})

# ---- 已核准的 noowners 來源（HA 12/5 08:05，OPS-53／JO-4）---------------------------------------------------------
# 12/1 單帳號信任模型：同 UID 視為可信、本機沒有其他寫入帳號；reader 對來源唯讀。只有 JC-124 正式 producer 新根
# 這一個來源，可略過「來源卷不執行所有權」（ownership_not_enforced）這一項拒絕。四個位置與卷 UUID 寫死，不取自參數：
# 參數只能「選中」這組值，不能授權別的值。實際放行還要：fstatfs 確知是 apfs＋MNT_IGNORE_OWNERSHIP、掛載點正是核准
# 掛載點（無法查明就照舊拒絕）；VolumeUUID 由 launcher 綁在已開的掛載根描述符上；掛載根→runtime→imap-producer→data
# 每一層的 (dev, ino) 等於 launcher 啟動時開到的同一組目錄；操作目標在 data 之下（含 data 本身）。owner／mode／
# 延伸 ACL／hard link／同一裝置／唯讀與其他鎖約束照舊。其他卷、同卷其他目錄、recovery／snapshot 卷都照舊拒絕。
APPROVED_SOURCE_MOUNT = '/Volumes/JCV-Projects'
APPROVED_SOURCE_UUID = '88DFC98B-A54D-45E4-9099-9B069B9B843A'
APPROVED_SOURCE_ROOT = 'runtime/imap-producer/data'
APPROVED_SOURCE_SITE = APPROVED_SOURCE_ROOT + '/site'
APPROVED_SOURCE_LOCK = APPROVED_SOURCE_ROOT + '/state/run.lock'


def approved_noowners_source(mount, volume_uuid, root, site, locks):
    """參數是否恰好選中核准的 noowners 來源（逐字相等；不比前綴）。只有 macOS。"""
    return (sys.platform == 'darwin' and mount == APPROVED_SOURCE_MOUNT and volume_uuid == APPROVED_SOURCE_UUID
            and root == APPROVED_SOURCE_ROOT and site == APPROVED_SOURCE_SITE and list(locks) == [APPROVED_SOURCE_LOCK])


def known_noowners(descriptor, mount_point):
    """描述符所在掛載確知是 noowners 的 apfs，且掛載點正是 mount_point。讀不到或認不得都回 False。"""
    try:
        raw = rb._darwin_statfs(descriptor, 'ownership_not_enforced')
    except (rb.BoundaryError, OSError, AttributeError, ValueError):
        return False
    return (os.fsdecode(raw.f_fstypename) == 'apfs' and bool(raw.f_flags & rb.MNT_IGNORE_OWNERSHIP)
            and os.fsdecode(raw.f_mntonname) == mount_point)


def approved_source_keys(mount_fd):
    """從已驗身分的掛載根逐層 O_NOFOLLOW 開到核准 root：回傳 [掛載根, runtime, imap-producer, data] 的 (dev, ino)。
    每層同一裝置、是目錄。"""
    device = os.fstat(mount_fd).st_dev
    keys = [rb.directory_keys([mount_fd])[0][:2]]
    current, opened = mount_fd, []
    try:
        for part in APPROVED_SOURCE_ROOT.split('/'):
            current = rb.open_component(part, rb.DIRECTORY_FLAGS, current, 'source_missing', 'path_symlink')
            opened.append(current)
            info = os.fstat(current)
            rb.require(info.st_dev == device and stat.S_ISDIR(info.st_mode), 'path_outside_volume')
            keys.append((info.st_dev, info.st_ino))
    finally:
        for descriptor in opened:
            os.close(descriptor)
    return keys


def _exempt(descriptors, index, mount_index, exemption, target):
    if exemption is None or index < mount_index or target is None:
        return False
    root_parts = APPROVED_SOURCE_ROOT.split('/')
    if list(target[:len(root_parts)]) != root_parts:
        return False  # 操作目標不在 data 之下：祖先、兄弟樹都不是核准的讀取根
    keys = exemption['keys']
    for position in range(mount_index, min(index, mount_index + len(keys) - 1) + 1):
        info = os.fstat(descriptors[position])
        if (info.st_dev, info.st_ino) != tuple(keys[position - mount_index]):
            return False
    return True


def require_source_chain(descriptors, trusted, codes, mount_index, exemption=None, target=None):
    """rb.require_trusted_chain 的同一組條件（owner、延伸 ACL、group／other 不可寫、root sticky 例外），只有「所有權
    生效」一項：核准來源（exemption＝{'keys': approved_source_keys(...)}）的掛載根以下各層，在 _exempt 成立且確知是
    核准掛載點的 noowners apfs 時放行。exemption 為 None 時與 rb.require_trusted_chain 相同。"""
    for index, descriptor in enumerate(descriptors):
        code = codes[index]
        try:
            info = os.fstat(descriptor)
        except OSError:
            raise rb.BoundaryError(code)
        if not rb.ownership_semantics(descriptor)[1]:
            rb.require(_exempt(descriptors, index, mount_index, exemption, target)
                       and known_noowners(descriptor, APPROVED_SOURCE_MOUNT), 'ownership_not_enforced')
        rb.require(info.st_uid in trusted, code)
        rb.require(not rb.has_acl(descriptor), code)
        if info.st_mode & 0o022:
            rb.require(stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX and info.st_uid == 0
                       and index + 1 < len(descriptors), code)


def held_probe(held_fd, mount_point, identity):
    """SourceRoot 可用的 probe：新開的掛載根與手上的掛載根都要是同一 fsid。"""
    def probe(mount_fd, mount, deadline):
        rb.remaining(deadline, 'source_timeout')
        rb.require(mount == mount_point, 'mount_missing')
        try:
            held = os.fstat(held_fd)
        except OSError:
            raise rb.BoundaryError('volume_changed')
        rb.require((held.st_dev, held.st_ino) == (identity['dev'], identity['ino']), 'volume_changed')
        for descriptor in (mount_fd, held_fd):
            facts = rb.fstatfs(descriptor)
            rb.require(facts['mountPoint'] == mount_point, 'volume_changed')
            rb.require(list(facts['fsid']) == list(identity['fsid']), 'volume_changed')
        return {'MountPoint': mount_point, 'VolumeUUID': identity['VolumeUUID'], 'fsid': tuple(identity['fsid'])}
    return probe


def held_volume_check(held_fd, mount_point, identity):
    """每個請求（成功或失敗）結束時的卷檢查；由服務放在共用期限內執行，不符即停止。"""
    def check():
        try:
            held = os.fstat(held_fd)
            named = os.lstat(mount_point)
            parent = os.lstat(os.path.dirname(mount_point))
            facts = rb.fstatfs(held_fd)
        except (OSError, rb.BoundaryError):
            raise rb.BoundaryError('volume_changed')
        rb.require(stat.S_ISDIR(named.st_mode) and (held.st_dev, held.st_ino) == (identity['dev'], identity['ino'])
                   and (named.st_dev, named.st_ino) == (identity['dev'], identity['ino'])
                   and parent.st_dev != identity['dev'] and list(facts['fsid']) == list(identity['fsid'])
                   and facts['mountPoint'] == mount_point, 'volume_changed')
    return check


def bounded(work, deadline, on_timeout=None):
    """在另一執行緒執行 work，期限內一定回來；逾期回 source_timeout（呼叫端據此停止服務）。"""
    result = {}

    def run():
        try:
            result['value'] = work()
        except rb.BoundaryError as error:
            result['error'] = error
        except Exception:  # noqa: BLE001 — 非預期錯誤一律轉成來源拒絕碼
            result['error'] = rb.BoundaryError('source_unreadable')
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(max(0.0, deadline - time.monotonic()))
    if worker.is_alive():
        if on_timeout:
            on_timeout()
        raise rb.BoundaryError('source_timeout')
    rb.remaining(deadline, 'source_timeout')
    if 'error' in result:
        raise result['error']
    return result.get('value')


def _kind(info):
    if stat.S_ISLNK(info.st_mode):
        return 'symlink'
    if stat.S_ISREG(info.st_mode):
        return 'file'
    if stat.S_ISDIR(info.st_mode):
        return 'dir'
    return 'other'


class VerifiedSource:
    def __init__(self, mount_point, volume_uuid, trusted_uids, probe, mount_root=rb.is_mount_root, noowners=None):
        self.mount_point = rb.canonical_absolute(mount_point, 'mount_point_not_canonical')
        self.volume_uuid = volume_uuid
        # 核准 noowners 來源的例外：launcher 交下的目錄身分；只有掛載點與 UUID 正是寫死的核准值才採用
        self.exemption = None
        if noowners is not None:
            rb.require(self.mount_point == APPROVED_SOURCE_MOUNT and volume_uuid == APPROVED_SOURCE_UUID
                       and isinstance(noowners, dict) and len(noowners.get('keys') or ()) == 4,
                       'source_exception_invalid')
            self.exemption = {'keys': [tuple(key) for key in noowners['keys']]}
        self._target = None
        self.trusted = frozenset(trusted_uids)
        rb.require(self.trusted and rb.UNKNOWN_UID not in self.trusted, 'trusted_uids_invalid')
        self.probe = probe
        self.mount_root = mount_root
        self.poisoned = False
        self.mount_names = [part for part in self.mount_point.split('/') if part]
        self._chain = None

    def _poison(self):
        self.poisoned = True

    def _bounded(self, work, deadline):
        rb.require(not self.poisoned, 'source_poisoned')
        return bounded(work, deadline, self._poison)

    # ---- 掛載根與目錄鏈 -----------------------------------------------------------------
    def _open_mount(self, deadline):
        chain = rb.walk_directories(self.mount_point, 'mount_missing', 'mount_point_symlink', keep_all=True)
        try:
            rb.require(self.mount_root(chain[-1], chain[-2]), 'mount_missing')
            facts = self.probe(chain[-1], self.mount_point, deadline)
            rb.require(facts.get('MountPoint') == self.mount_point, 'mount_missing')
            rb.require(facts.get('VolumeUUID') == self.volume_uuid, 'mount_identity_mismatch')
            info = os.fstat(chain[-1])
            return chain, (facts['VolumeUUID'], tuple(facts.get('fsid') or ()), info.st_dev, info.st_ino)
        except BaseException:
            for descriptor in chain:
                os.close(descriptor)
            raise

    def _descend(self, mount, parts, device, opened):
        directories = [mount]
        current = mount
        for part in parts:
            current = rb.open_component(part, rb.DIRECTORY_FLAGS, current, 'source_missing', 'path_symlink')
            opened.append(current)
            directories.append(current)
            rb.require(os.fstat(current).st_dev == device, 'path_outside_volume')
        return directories

    def _trusted(self, chain, directories, extra=()):
        descriptors = chain[:-1] + directories + list(extra)
        ancestors = len(chain) - 1
        codes = ['mount_ancestor_untrusted'] * ancestors + ['source_untrusted'] * (len(descriptors) - ancestors)
        require_source_chain(descriptors, self.trusted, codes, ancestors, self.exemption, self._target)

    def _recheck(self, first_chain, first_dirs, ident, parts, route, leaf, deadline, opened):
        """操作後：卷仍同一、重走同一路徑、沿途目錄 key 等於操作前基準、兩組 fd 的父子鏈
        （含 leaf＝(名稱, fd) 本身）一致、信任前提仍成立。"""
        try:
            facts = self.probe(first_chain[-1], self.mount_point, deadline)
            info = os.fstat(first_chain[-1])
        except rb.BoundaryError as error:
            if error.code == 'source_timeout':
                raise
            raise rb.BoundaryError('volume_changed') from error
        except OSError:
            raise rb.BoundaryError('volume_changed')
        rb.require((facts.get('VolumeUUID'), tuple(facts.get('fsid') or ()), info.st_dev, info.st_ino) == ident,
                   'volume_changed')
        try:
            second_chain, again = self._open_mount(deadline)
        except rb.BoundaryError as error:
            if error.code == 'source_timeout':
                raise
            raise rb.BoundaryError('volume_changed') from error
        opened.extend(second_chain)
        rb.require(again == ident, 'volume_changed')
        try:
            second_dirs = self._descend(second_chain[-1], parts, ident[2], opened)
        except rb.BoundaryError as error:
            raise rb.BoundaryError('source_path_changed') from error
        rb.require(rb.directory_keys(second_dirs) == route and rb.directory_keys(first_dirs) == route,
                   'source_path_changed')
        rb.require([key[:2] for key in rb.directory_keys(second_chain[:-1])]
                   == [key[:2] for key in rb.directory_keys(first_chain[:-1])], 'source_path_changed')
        names = self.mount_names + parts
        rb.require(rb.linked(first_chain[:-1] + first_dirs, names, leaf)
                   and rb.linked(second_chain[:-1] + second_dirs, names, leaf), 'source_path_changed')
        self._trusted(second_chain, second_dirs)
        self._trusted(first_chain, first_dirs)

    def _op(self, parts, deadline, action, target=None):
        """action(directories, opened) -> (value, leaf 或 None, leaf 是否要驗信任前提)。target：操作目標的完整相對路徑
        （預設就是 parts）；只用來判定核准 noowners 來源的例外。"""
        self._target = list(parts) if target is None else list(target)
        chain, ident = self._open_mount(deadline)
        opened = list(chain)
        try:
            directories = self._descend(chain[-1], parts, ident[2], opened)
            self._trusted(chain, directories)
            route = rb.directory_keys(directories)  # 操作前的基準
            self._chain = chain  # 讓 action 能在同一組描述符上核整條父子鏈（同一執行緒內使用）
            value, leaf, trust_leaf = action(directories, opened)
            self._recheck(chain, directories, ident, parts, route, leaf, deadline, opened)
            if leaf is not None and trust_leaf:
                self._trusted(chain, directories, [leaf[1]])  # leaf 連同整條鏈（例外只認同一組目錄身分）
            rb.remaining(deadline, 'source_timeout')
            return value
        finally:
            for descriptor in reversed(opened):
                os.close(descriptor)

    def _require_root_identity(self, parents, name, info):
        """核准 noowners 來源（HA 12/5 09:0x）：操作目標正是核准實體根 `data` 本身、而它是以「名稱」取樣（不是沿途
        的目錄描述符）時，名稱所指的物件必須就是 launcher 啟動時開到並交下的那個目錄（同一 (dev, ino)）。只核父目錄
        或字串不夠。不符或取不到：source_root_changed，不回成功結果。"""
        if self.exemption is not None and list(parents) + [name] == APPROVED_SOURCE_ROOT.split('/'):
            rb.require(info is not None and stat.S_ISDIR(info.st_mode)
                       and (info.st_dev, info.st_ino) == tuple(self.exemption['keys'][-1]), 'source_root_changed')

    @staticmethod
    def _split(relative):
        parts = rb.validate_relative(relative)
        return parts[:-1], parts[-1]

    # ---- 上游呼叫對應的操作 ---------------------------------------------------------------
    def stat_entry(self, relative, deadline):
        """上游 lstat：回（類型, 大小）。只看 metadata；操作前後同一 inode、同一 ctime。"""
        parents, name = self._split(relative)

        def action(directories, opened):
            before = os.stat(name, dir_fd=directories[-1], follow_symlinks=False)
            rb.require(before.st_dev == os.fstat(directories[0]).st_dev, 'path_outside_volume')
            self._require_root_identity(parents, name, before)
            after = os.stat(name, dir_fd=directories[-1], follow_symlinks=False)
            rb.require((after.st_dev, after.st_ino, after.st_ctime_ns) == (before.st_dev, before.st_ino, before.st_ctime_ns),
                       'source_changed_during_read')
            self._require_root_identity(parents, name, after)
            return (_kind(before), before.st_size), None, False
        return self._bounded(lambda: self._op(parents, deadline, action, parents + [name]), deadline)

    def open_file(self, relative, deadline):
        """上游 open＋handle.stat()：開檔並核身分（一般檔、同卷、st_nlink == 1、信任前提），不讀內容。
        回傳 OpenFile；之後的 read_open 一律用這個已驗的描述符（等同上游在同一 handle 上 stat 再 readFile）。"""
        parents, name = self._split(relative)
        held = {}

        def action(directories, opened):
            handle = rb.open_component(name, os.O_RDONLY | os.O_NONBLOCK, directories[-1], 'source_missing',
                                       'path_symlink')
            held['fd'] = handle
            info = os.fstat(handle)
            rb.require(stat.S_ISREG(info.st_mode), 'source_not_regular_file')
            rb.require(info.st_dev == os.fstat(directories[0]).st_dev, 'path_outside_volume')
            rb.require(info.st_nlink == 1, 'source_hardlinked')
            held['key'] = rb.file_key(info)
            return info.st_size, (name, handle), True
        try:
            size = self._bounded(lambda: self._op(parents, deadline, action, parents + [name]), deadline)
        except BaseException:
            if 'fd' in held and not self.poisoned:
                os.close(held['fd'])
            raise
        return OpenFile(relative, held['fd'], size, held['key'])

    def read_open(self, handle, deadline):
        """上游 handle.readFile()：從已驗的描述符讀，最多讀到開檔時的大小；讀前讀後 key 不變，
        讀後再核路徑仍指向這個描述符（父子鏈、目錄基準與信任前提）。"""
        rb.require(not handle.closed, 'handle_closed')
        parents, name = self._split(handle.relative)

        def action(directories, opened):
            # 第一個 pread 之前，在這次實際使用的同一組描述符上核：`/` → 掛載根 → 卷內各層 → 這個檔案描述符
            # 的完整父子鏈、整條鏈（含檔案）的信任前提、檔案 key 與開檔時相同。通過才讀；讀後 `_op` 再複核。
            chain = self._chain
            rb.require(rb.linked(chain[:-1] + directories, self.mount_names + parents, (name, handle.fd)),
                       'source_path_changed')
            self._trusted(chain, directories, [handle.fd])
            try:
                rb.require(rb.file_key(os.fstat(handle.fd)) == handle.key, 'source_changed_during_read')
                data = bytearray()
                while len(data) <= handle.size:
                    rb.remaining(deadline, 'source_timeout')
                    block = os.pread(handle.fd, min(1 << 16, handle.size + 1 - len(data)), len(data))
                    if not block:
                        break
                    data.extend(block)
                rb.require(len(data) == handle.size, 'source_changed_during_read')
                rb.require(rb.file_key(os.fstat(handle.fd)) == handle.key, 'source_changed_during_read')
            except OSError:
                raise rb.BoundaryError('volume_changed')  # 已驗的描述符讀不到：卷被撤銷
            return bytes(data), (name, handle.fd), True

        return self._bounded(lambda: self._op(parents, deadline, action, parents + [name]), deadline)

    def read(self, relative, max_bytes, deadline):
        """按路徑一次讀完（#66 SourceRoot.read）；服務的請求路徑改用 open_file＋read_open。"""
        root = rb.SourceRoot(self.mount_point, self.volume_uuid, [relative], probe=self.probe,
                             mount_root=self.mount_root, trusted_uids=self.trusted)
        return self._bounded(lambda: root.read(relative, deadline=deadline, max_bytes=max_bytes), deadline)

    def stat_file(self, relative, deadline):
        handle = self.open_file(relative, deadline)
        handle.close()
        return handle.size

    def read_link(self, relative, deadline):
        """上游 readlink：symlink 本身也要由信任身分擁有，且最終父子鏈包含它。"""
        parents, name = self._split(relative)

        def action(directories, opened):
            holder = directories[-1]
            before = os.stat(name, dir_fd=holder, follow_symlinks=False)
            self._require_root_identity(parents, name, before)  # 核准根本身不會是 symlink：被換成 symlink 也拒絕
            rb.require(stat.S_ISLNK(before.st_mode), 'source_not_symlink')
            rb.require(before.st_dev == os.fstat(holder).st_dev, 'path_outside_volume')
            leaf, trust_leaf = None, False
            if O_SYMLINK is not None:
                link = os.open(name, os.O_RDONLY | O_SYMLINK | getattr(os, 'O_CLOEXEC', 0), dir_fd=holder)
                opened.append(link)
                held = os.fstat(link)
                rb.require((held.st_dev, held.st_ino) == (before.st_dev, before.st_ino), 'source_path_changed')
                self._trusted(self._chain, directories, [link])
                leaf, trust_leaf = (name, link), True
            else:  # Linux（只供離線測試）：symlink 權限無意義，只核 owner
                rb.require(before.st_uid in self.trusted, 'source_untrusted')
            target = os.readlink(name, dir_fd=holder)
            rb.require(len(os.fsencode(target)) <= MAX_LINK, 'source_too_large')
            after = os.stat(name, dir_fd=holder, follow_symlinks=False)
            rb.require((after.st_ino, after.st_ctime_ns, after.st_size) == (before.st_ino, before.st_ctime_ns, before.st_size),
                       'source_changed_during_read')
            return target, leaf, trust_leaf
        return self._bounded(lambda: self._op(parents, deadline, action, parents + [name]), deadline)

    def list_directory(self, relative, limit, deadline):
        """上游 readdir（收完整清單後才驗）：排序後的（名稱, 類型）。超過 limit 項立即拒絕。"""
        parts = rb.validate_relative(relative)

        def action(directories, opened):
            entries = []
            with os.scandir(directories[-1]) as iterator:
                for entry in iterator:
                    rb.require(len(entries) < limit, 'listing_too_large')
                    info = entry.stat(follow_symlinks=False)
                    entries.append((entry.name, _kind(info)))
            return sorted(entries), None, False
        return self._bounded(lambda: self._op(parts, deadline, action), deadline)

    def open_directory(self, relative, limit, deadline):
        """上游 opendir（逐筆驗、第一筆不合格即停止）：只開目錄並核鏈，不先列任何項目。"""
        parts = rb.validate_relative(relative)
        held = {}

        def action(directories, opened):
            held['fd'] = os.dup(directories[-1])
            held['key'] = rb.directory_keys([held['fd']])[0]
            return None, None, False
        try:
            self._bounded(lambda: self._op(parts, deadline, action), deadline)
        except BaseException:
            if 'fd' in held and not self.poisoned:
                os.close(held['fd'])
            raise
        return DirectoryStream(relative, held['fd'], held['key'], limit)

    def next_entry(self, stream, deadline):
        """回下一個（名稱, 類型），每次只讀一筆；列完時核目錄未變、路徑仍指向同一目錄，回 None。"""
        rb.require(not stream.closed, 'handle_closed')
        parts = rb.validate_relative(stream.relative)

        def step():
            if stream.iterator is None:
                stream.iterator = os.scandir(stream.fd)
            entry = next(stream.iterator, None)
            if entry is not None:
                stream.count += 1
                rb.require(stream.count <= stream.limit, 'listing_too_large')
                return entry.name, _kind(entry.stat(follow_symlinks=False))

            def final(directories, opened):
                rb.require(rb.directory_keys([stream.fd])[0] == stream.key, 'source_path_changed')
                rb.require(rb.directory_keys([directories[-1]])[0][:2] == stream.key[:2], 'source_path_changed')
                return None, None, False
            self._op(parts, deadline, final)
            return None
        return self._bounded(step, deadline)


class OpenFile:
    """請求內的已驗檔案描述符（上游的 FileHandle）。"""

    def __init__(self, relative, fd, size, key):
        self.relative, self.fd, self.size, self.key, self.closed = relative, fd, size, key, False

    def close(self):
        if not self.closed:
            self.closed = True
            os.close(self.fd)


class DirectoryStream:
    """請求內的已驗目錄描述符（上游的 opendir 迭代器）。"""

    def __init__(self, relative, fd, key, limit):
        self.relative, self.fd, self.key, self.limit = relative, fd, key, limit
        self.iterator, self.count, self.closed = None, 0, False

    def close(self):
        if not self.closed:
            self.closed = True
            if self.iterator is not None:
                self.iterator.close()
            os.close(self.fd)


if __name__ == '__main__':
    sys.exit('library only')
