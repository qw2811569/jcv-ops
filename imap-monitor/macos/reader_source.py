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
    def __init__(self, mount_point, volume_uuid, trusted_uids, probe, mount_root=rb.is_mount_root):
        self.mount_point = rb.canonical_absolute(mount_point, 'mount_point_not_canonical')
        self.volume_uuid = volume_uuid
        self.trusted = frozenset(trusted_uids)
        rb.require(self.trusted and rb.UNKNOWN_UID not in self.trusted, 'trusted_uids_invalid')
        self.probe = probe
        self.mount_root = mount_root
        self.poisoned = False
        self.mount_names = [part for part in self.mount_point.split('/') if part]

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
        rb.require_trusted_chain(descriptors, self.trusted, codes)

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

    def _op(self, parts, deadline, action):
        """action(directories, opened) -> (value, leaf 或 None, leaf 是否要驗信任前提)。"""
        chain, ident = self._open_mount(deadline)
        opened = list(chain)
        try:
            directories = self._descend(chain[-1], parts, ident[2], opened)
            self._trusted(chain, directories)
            route = rb.directory_keys(directories)  # 操作前的基準
            value, leaf, trust_leaf = action(directories, opened)
            self._recheck(chain, directories, ident, parts, route, leaf, deadline, opened)
            if leaf is not None and trust_leaf:
                rb.require_trusted_chain([leaf[1]], self.trusted, ['source_untrusted'])
            rb.remaining(deadline, 'source_timeout')
            return value
        finally:
            for descriptor in reversed(opened):
                os.close(descriptor)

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
            after = os.stat(name, dir_fd=directories[-1], follow_symlinks=False)
            rb.require((after.st_dev, after.st_ino, after.st_ctime_ns) == (before.st_dev, before.st_ino, before.st_ctime_ns),
                       'source_changed_during_read')
            return (_kind(before), before.st_size), None, False
        return self._bounded(lambda: self._op(parents, deadline, action), deadline)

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
            size = self._bounded(lambda: self._op(parents, deadline, action), deadline)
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

        def precheck(directories, opened):
            # 第一個 pread 之前：目前的核准路徑仍指向這個描述符（leaf 父子鏈）、描述符本身仍符合信任前提
            # 與開檔時的 key；`_op` 會在這個 action 之後重走並核 leaf 與信任前提，通過才開始讀。
            try:
                rb.require(rb.file_key(os.fstat(handle.fd)) == handle.key, 'source_changed_during_read')
            except OSError:
                raise rb.BoundaryError('volume_changed')
            return None, (name, handle.fd), True

        def action(directories, opened):
            # 這次重開的目錄鏈（已驗信任前提）底下，名稱仍指向這個描述符，描述符仍可信，才讀。
            rb.require(rb.linked([directories[-1]], [], (name, handle.fd)), 'source_path_changed')
            rb.require_trusted_chain([handle.fd], self.trusted, ['source_untrusted'])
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

        def work():
            self._op(parents, deadline, precheck)
            return self._op(parents, deadline, action)
        return self._bounded(work, deadline)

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
            rb.require(stat.S_ISLNK(before.st_mode), 'source_not_symlink')
            rb.require(before.st_dev == os.fstat(holder).st_dev, 'path_outside_volume')
            leaf, trust_leaf = None, False
            if O_SYMLINK is not None:
                link = os.open(name, os.O_RDONLY | O_SYMLINK | getattr(os, 'O_CLOEXEC', 0), dir_fd=holder)
                opened.append(link)
                held = os.fstat(link)
                rb.require((held.st_dev, held.st_ino) == (before.st_dev, before.st_ino), 'source_path_changed')
                rb.require_trusted_chain([link], self.trusted, ['source_untrusted'])
                leaf, trust_leaf = (name, link), True
            else:  # Linux（只供離線測試）：symlink 權限無意義，只核 owner
                rb.require(before.st_uid in self.trusted, 'source_untrusted')
            target = os.readlink(name, dir_fd=holder)
            rb.require(len(os.fsencode(target)) <= MAX_LINK, 'source_too_large')
            after = os.stat(name, dir_fd=holder, follow_symlinks=False)
            rb.require((after.st_ino, after.st_ctime_ns, after.st_size) == (before.st_ino, before.st_ctime_ns, before.st_size),
                       'source_changed_during_read')
            return target, leaf, trust_leaf
        return self._bounded(lambda: self._op(parents, deadline, action), deadline)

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
