#!/usr/bin/env python3
"""OPS-53 reader 續段：實際請求路徑上的 fd-relative 來源讀取（沿用 #66 的防禦邊界）。

每個操作（讀檔、列目錄、讀 symlink、確認目錄）都：
- 從 `/` 逐層 `O_NOFOLLOW` 開到掛載根，確認仍是掛載根、仍是啟動時核過的同一掛載實例；
- 從掛載根逐層以描述符開到目標，每層同一裝置；
- 讀前以手上的 fd 驗信任前提（APFS 且執行所有權、owner 在信任集合、無 ACL、他人不可寫）；
- 讀後重走一次並核父子鏈、沿途目錄 key 與信任前提；
- 在共用絕對期限內完成。單一 I/O 卡住時回 `source_timeout` 並把來源標成 poisoned，
  由服務停止（不再採用任何結果）。

讀檔直接用 `reader_boundary.SourceRoot.read`（含 `st_nlink == 1`、大小上限、讀中變更偵測）。
列目錄與讀 symlink 是本檔補上的同等邊界。卷身分：VolumeUUID 只在啟動時以 diskutil 取得；
之後由 `held_probe` 以「launcher 交下的掛載根描述符仍有效」＋同一 fsid 綁定同一掛載實例
（卷被強制卸載時 macOS 撤銷該描述符）。
"""
import os
import stat
import sys
import threading
import time

import reader_boundary as rb

O_SYMLINK = getattr(os, 'O_SYMLINK', None)  # macOS：開啟 symlink 本身
MAX_LINK = 256


def held_probe(held_fd, mount_point, identity):
    """回傳 SourceRoot 可用的 probe：新開的掛載根與手上的掛載根都要是同一 fsid。"""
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
    """每個請求（成功或失敗）結束時的卷檢查；不符即服務停止。"""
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

    # ---- 共用期限 -----------------------------------------------------------------
    def _bounded(self, work, deadline):
        """期限內一定回來；逾期即 poisoned（之後全部拒絕，由服務停止）。"""
        rb.require(not self.poisoned, 'source_poisoned')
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
            self.poisoned = True
            raise rb.BoundaryError('source_timeout')
        rb.remaining(deadline, 'source_timeout')
        if 'error' in result:
            raise result['error']
        return result['value']

    # ---- 讀檔：直接用 #66 SourceRoot ---------------------------------------------------
    def read(self, relative, max_bytes, deadline):
        root = rb.SourceRoot(self.mount_point, self.volume_uuid, [relative], probe=self.probe,
                             mount_root=self.mount_root, trusted_uids=self.trusted)
        return self._bounded(lambda: root.read(relative, deadline=deadline, max_bytes=max_bytes), deadline)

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

    def _recheck(self, first_chain, first_dirs, ident, parts, deadline, opened):
        """讀後：卷仍同一、重走同一路徑、兩組 fd 的父子鏈與目錄 key 未變、信任前提仍成立。"""
        route = rb.directory_keys(first_dirs)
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
        rb.require(rb.linked(first_chain[:-1] + first_dirs, names)
                   and rb.linked(second_chain[:-1] + second_dirs, names), 'source_path_changed')
        self._trusted(second_chain, second_dirs)
        self._trusted(first_chain, first_dirs)
        return second_chain, second_dirs

    def _directory_op(self, relative, deadline, action):
        parts = rb.validate_relative(relative)
        chain, ident = self._open_mount(deadline)
        opened = list(chain)
        try:
            directories = self._descend(chain[-1], parts, ident[2], opened)
            self._trusted(chain, directories)
            value = action(directories, opened)
            self._recheck(chain, directories, ident, parts, deadline, opened)
            rb.remaining(deadline, 'source_timeout')
            return value
        finally:
            for descriptor in reversed(opened):
                os.close(descriptor)

    def require_directory(self, relative, deadline):
        """目錄存在且整條鏈可信（上游每個指令開頭的 directory(root)）。"""
        return self._bounded(lambda: self._directory_op(relative, deadline, lambda d, o: True), deadline)

    def list_directory(self, relative, limit, deadline):
        """回傳排序後的（名稱, 類型）；類型 file／dir／other（symlink 與其他都算 other）。
        超過 limit 項立即拒絕，不先收完整清單。"""
        def action(directories, opened):
            entries = []
            with os.scandir(directories[-1]) as iterator:
                for entry in iterator:
                    rb.require(len(entries) < limit, 'listing_too_large')
                    rb.remaining(deadline, 'source_timeout')
                    if entry.is_symlink():
                        kind = 'other'
                    elif entry.is_file(follow_symlinks=False):
                        kind = 'file'
                    elif entry.is_dir(follow_symlinks=False):
                        kind = 'dir'
                    else:
                        kind = 'other'
                    entries.append((entry.name, kind))
            return sorted(entries)
        return self._bounded(lambda: self._directory_op(relative, deadline, action), deadline)

    def read_link(self, relative, deadline):
        """讀 symlink 本身的目標字串（不跟隨）；symlink 本身也要由信任身分擁有。"""
        parts = rb.validate_relative(relative)
        parent, name = '/'.join(parts[:-1]), parts[-1]

        def action(directories, opened):
            holder = directories[-1]
            before = os.stat(name, dir_fd=holder, follow_symlinks=False)
            rb.require(stat.S_ISLNK(before.st_mode), 'source_not_symlink')
            rb.require(before.st_dev == os.fstat(holder).st_dev, 'path_outside_volume')
            if O_SYMLINK is not None:
                link = os.open(name, os.O_RDONLY | O_SYMLINK | getattr(os, 'O_CLOEXEC', 0), dir_fd=holder)
                opened.append(link)
                held = os.fstat(link)
                rb.require((held.st_dev, held.st_ino) == (before.st_dev, before.st_ino), 'source_path_changed')
                rb.require_trusted_chain([link], self.trusted, ['source_untrusted'])
            else:  # Linux（只供離線測試）：symlink 權限無意義，只核 owner
                rb.require(before.st_uid in self.trusted, 'source_untrusted')
            target = os.readlink(name, dir_fd=holder)
            rb.require(len(os.fsencode(target)) <= MAX_LINK, 'source_too_large')
            after = os.stat(name, dir_fd=holder, follow_symlinks=False)
            rb.require((after.st_ino, after.st_ctime_ns, after.st_size) == (before.st_ino, before.st_ctime_ns, before.st_size),
                       'source_changed_during_read')
            return target
        rb.require(parent, 'path_outside_source')
        return self._bounded(lambda: self._directory_op(parent, deadline, action), deadline)


if __name__ == '__main__':
    sys.exit('library only')
