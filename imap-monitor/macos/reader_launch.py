#!/usr/bin/env python3
"""OPS-53 reader 續段：macOS 啟動邊界（只供離線驗證；不安裝、不接 launchd）。

依序：
1. 核上游原碼釘選（`upstream/PIN.json`）：17 個原碼檔的 path、型別、SHA-256、大小，以及
   `npm ci` 裝出的 node_modules 與封存 manifest 逐檔相同。不符即拒絕啟動。
2. 卷查核：掛載點從 `/` 逐層 `O_NOFOLLOW` 開啟、確認是掛載根，以描述符取 VolumeUUID
   並比對核准值（沿用 `reader_boundary.volume_identity`）。缺卷、同名普通目錄、錯卷都拒絕。
3. 信任前提：`/` → 掛載根 → producer root／site 與上游固定讀取的目錄，逐層用
   `reader_boundary.require_trusted_chain` 驗（APFS 且執行所有權、owner 在信任集合、無 ACL、
   他人不可寫）。
4. socket 目錄：沿用 `reader_boundary.SocketEndpoint` 建立／核對（祖先可信、0750、group），
   並取得 `reader.sock.lock`；lock 描述符交給 reader 持有到結束，第二個啟動者即被拒絕。
5. 以 `sandbox-exec` 套上讀取範圍規則（`reader_profile`），`umask 0o007`（Linux unit 的
   `UMask=0007`），把已核過身分的掛載根描述符交給 `reader-macos.mjs`，exec 上游 reader。

協定、指令、讀取範圍與 socket 建立（已存在即拒絕、listen 後 chmod 0660）都由上游原碼決定，
本檔不重寫。正式帳號、信任集合、launchd 與實卷接入由 HA 安裝卡決定。
"""
import argparse
import hashlib
import json
import os
import re
import stat
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reader_boundary as rb  # noqa: E402

HERE = Path(__file__).resolve().parent
UPSTREAM = HERE / 'upstream'
ENTRY = HERE / 'reader-macos.mjs'
SANDBOX_EXEC = '/usr/bin/sandbox-exec'
SOCKET_NAME = 'reader.sock'  # 上游 READER_SOCKET 的檔名
READER_UMASK = 0o007         # 上游 jcv-imap-reader.service UMask=0007
SUN_PATH_MAX = 103           # macOS sockaddr_un.sun_path 104 bytes（含結尾 NUL）
# sandbox 的 regex 不支援 {n} 次數，逐字展開（與上游 validCommand 的樣式等價）。
ID = '[0-9]' * 8 + '-' + '[0-9]' * 4 + '-' + '[a-f0-9]' * 8
ATTEMPT = '[a-f0-9-]' * 36 + '-(start|finish|busy)[.]json'
# 上游 createLocalReader 會 lstat／opendir 的固定目錄（存在才驗；不存在時由上游於請求時拒絕）。
ROOT_DIRS = ('state', 'runs', 'runs/attempts', 'manifests')
SITE_DIRS = ('releases',)
SAFE_PATH = re.compile(r'^/[A-Za-z0-9._/ -]+$')


# ---- 上游釘選 -------------------------------------------------------------------

def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _read_regular(base, relative):
    """從 base 逐層 lstat，不跟 symlink；回傳一般檔內容。"""
    path = base
    parts = relative.split('/')
    for index, part in enumerate(parts):
        rb.require(part not in {'', '.', '..'}, 'upstream_drift')
        path = path / part
        try:
            info = os.lstat(path)
        except OSError:
            raise rb.BoundaryError('upstream_drift')
        last = index == len(parts) - 1
        rb.require(stat.S_ISREG(info.st_mode) if last else stat.S_ISDIR(info.st_mode), 'upstream_drift')
    return path.read_bytes()


def node_modules_digest(lines):
    return _sha(''.join(f'{path}\0{digest}\n' for path, digest in sorted(lines)).encode())


def verify_upstream(base=UPSTREAM):
    """回傳釘選摘要；原碼或依賴與 PIN 不同即拒絕。"""
    pin = json.loads(_read_regular(base, 'PIN.json'))
    rb.require(pin.get('schema') == 'ops53.reader-upstream-pin/v1', 'upstream_drift')
    for relative, expected in pin['files'].items():
        data = _read_regular(base, relative)
        rb.require(len(data) == expected['bytes'] and _sha(data) == expected['sha256'], 'upstream_drift')
    modules = base / 'node_modules'
    try:
        rb.require(stat.S_ISDIR(os.lstat(modules).st_mode), 'upstream_dependencies_missing')
    except OSError:
        raise rb.BoundaryError('upstream_dependencies_missing')
    lines = []
    for directory, subdirectories, names in os.walk(modules, followlinks=False):
        for name in subdirectories:
            rb.require(not os.path.islink(os.path.join(directory, name)), 'upstream_dependencies_drift')
        for name in names:
            path = os.path.join(directory, name)
            relative = os.path.relpath(path, base)
            if relative == 'node_modules/.package-lock.json':  # npm 自己的安裝紀錄，不在封存內
                continue
            rb.require(stat.S_ISREG(os.lstat(path).st_mode), 'upstream_dependencies_drift')
            with open(path, 'rb') as handle:
                lines.append((relative, _sha(handle.read())))
    rb.require(len(lines) == pin['nodeModules']['files']
               and node_modules_digest(lines) == pin['nodeModules']['digest'], 'upstream_dependencies_drift')
    return {'manifestSha256': pin['source']['manifestSha256'], 'release': pin['source']['release'],
            'files': len(pin['files']), 'nodeModules': len(lines)}


# ---- 讀取範圍與 sandbox --------------------------------------------------------

def _escape(path):
    rb.require(SAFE_PATH.match(path) is not None, 'sandbox_path_invalid')
    return path.replace('.', '[.]')


def read_scope(root, site):
    """上游 createLocalReader 的固定讀取範圍（絕對路徑）。回傳（literal 清單, regex 清單）。"""
    literals = [root, site,
                f'{root}/state', f'{root}/state/finmind-calls.json', f'{root}/state/finmind-quota.json',
                f'{root}/runs', f'{root}/runs/latest.json', f'{root}/runs/attempts', f'{root}/manifests',
                f'{site}/status.json', f'{site}/current', f'{site}/releases']
    regexes = [f'^{_escape(root)}/runs/attempts/{ATTEMPT}$',
               f'^{_escape(root)}/manifests/{ID}[.]json$',
               f'^{_escape(site)}/releases/{ID}$',
               f'^{_escape(site)}/releases/{ID}/(release|packet)[.]json$']
    return literals, regexes


def in_scope(path, root, site):
    literals, regexes = read_scope(root, site)
    return path in literals or any(re.match(pattern, path) for pattern in regexes)


def _ancestors(path, mount):
    """mount（含）到 path（不含）之間的各層目錄。"""
    out = [mount]
    for part in path[len(mount) + 1:].split('/')[:-1]:
        out.append(out[-1] + '/' + part)
    return out


def reader_profile(socket_dir, mount, root, site, locks, node):
    """reader 行程的 sandbox 規則（路徑須為實際路徑）。

    全面禁寫，只留 socket 目錄；網路全禁，只留 socket 目錄內 Unix socket 的 bind／inbound；
    不得再 fork／exec（只允許 sandbox-exec 啟動 node 本身）；掛載卷整棵禁讀，只開放上游固定
    讀取範圍與其上層目錄；producer lock 讀寫皆禁，且不得落在讀取範圍內。
    """
    for path in (socket_dir, mount, root, site, node, *locks):
        rb.canonical_absolute(path, 'sandbox_path_invalid')
        _escape(path)
    rb.require(rb._inside(root, mount) and root != mount and rb._inside(site, mount) and site != mount,
               'sandbox_scope_outside_mount')
    rb.require(not rb._inside(socket_dir, mount) and not rb._inside(mount, socket_dir), 'sandbox_scope_overlap')
    for lock in locks:
        rb.require(rb._inside(lock, mount), 'sandbox_lock_outside_mount')
        rb.require(not in_scope(lock, root, site) and lock not in _ancestors(root, mount) + _ancestors(site, mount),
                   'sandbox_lock_approved')
    literals, regexes = read_scope(root, site)
    parents = sorted(set(_ancestors(root, mount) + _ancestors(site, mount)))
    q = rb._quoted
    lines = [
        '(version 1)',
        '(allow default)',
        '(deny file-write*)',
        f'(allow file-write* (subpath {q(socket_dir)}))',
        '(deny network*)',
        f'(allow network-bind (local unix-socket (subpath {q(socket_dir)})))',
        f'(allow network-inbound (local unix-socket (subpath {q(socket_dir)})))',
        '(deny process-fork)',
        '(deny process-exec*)',
        f'(allow process-exec (literal {q(node)}))',
        f'(deny file-read* (subpath {q(mount)}))',
    ]
    for path in parents + literals:
        lines.append(f'(allow file-read* (literal {q(path)}))')
    for pattern in regexes:
        lines.append(f'(allow file-read* (regex #"{pattern}"))')
    for lock in locks:
        lines.append(f'(deny file-read* file-write* (literal {q(lock)}))')
    return '\n'.join(lines) + '\n'


# ---- 卷與信任前提 --------------------------------------------------------------

def open_mount(mount, volume_uuid, deadline, probe=rb.volume_identity):
    """回傳（`/` 到掛載根的 fd 清單, 身分）。fd 由呼叫端關閉。"""
    chain = rb.walk_directories(mount, 'mount_missing', 'mount_point_symlink', keep_all=True)
    try:
        rb.require(rb.is_mount_root(chain[-1], chain[-2]), 'mount_missing')
        facts = probe(chain[-1], mount, deadline)
        rb.require(facts.get('MountPoint') == mount, 'mount_missing')
        rb.require(facts.get('VolumeUUID') == volume_uuid, 'mount_identity_mismatch')
        info = os.fstat(chain[-1])
        return chain, {'VolumeUUID': facts['VolumeUUID'], 'fsid': list(facts.get('fsid') or ()),
                       'dev': info.st_dev, 'ino': info.st_ino}
    except BaseException:
        for descriptor in chain:
            os.close(descriptor)
        raise


def check_trusted_tree(chain, relatives, trusted):
    """從掛載根逐層 O_NOFOLLOW 開到各核准目錄，整條鏈驗信任前提。回傳已驗的相對路徑。"""
    mount = chain[-1]
    device = os.fstat(mount).st_dev
    checked = []
    for relative, required in relatives:
        parts = rb.validate_relative(relative)
        opened = []
        try:
            current = mount
            missing = False
            for part in parts:
                try:
                    current = rb.open_component(part, rb.DIRECTORY_FLAGS, current, 'source_missing', 'path_symlink')
                except rb.BoundaryError as error:
                    if error.code == 'source_missing' and not required:
                        missing = True
                        break
                    raise
                opened.append(current)
                rb.require(os.fstat(current).st_dev == device, 'path_outside_volume')
            if missing:
                continue
            descriptors = chain[:-1] + [mount] + opened
            ancestors = len(chain) - 1
            codes = ['mount_ancestor_untrusted'] * ancestors + ['source_untrusted'] * (len(descriptors) - ancestors)
            rb.require_trusted_chain(descriptors, trusted, codes)
            checked.append(relative)
        finally:
            for descriptor in opened:
                os.close(descriptor)
    return checked


# ---- 啟動 ----------------------------------------------------------------------

def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--mount', required=True, help='核准掛載點（實際路徑）')
    parser.add_argument('--volume-uuid', required=True, help='核准 VolumeUUID')
    parser.add_argument('--root', required=True, help='producer root，相對掛載點（上游 /var/lib/jcv-imap）')
    parser.add_argument('--site', required=True, help='physical site，相對掛載點（上游 /srv/jcv-imap/site）')
    parser.add_argument('--socket-dir', required=True, help='socket 目錄（上游 /run/jcv-imap-reader）')
    parser.add_argument('--socket-group', required=True, type=int, help='reader 客戶端群組 gid')
    parser.add_argument('--trusted-uid', required=True, type=int, action='append', help='信任身分，可多次')
    parser.add_argument('--producer-lock', default=[], action='append', help='producer lock，相對掛載點，可多次')
    parser.add_argument('--node', required=True, help='node 執行檔（實際路徑，>=22）')
    parser.add_argument('--check-only', action='store_true', help='只驗，不啟動；印出收據')
    return parser.parse_args(argv)


def prepare(args, probe=rb.volume_identity, timeout=rb.DEFAULT_TIMEOUT):
    """驗完所有前提，回傳（exec 參數, 環境, 交給 reader 的 fd, 收據, endpoint）。失敗即拋 BoundaryError。"""
    deadline = time.monotonic() + timeout
    mount = rb.canonical_absolute(args.mount, 'mount_point_not_canonical')
    rb.require(mount != '/', 'mount_point_not_canonical')
    trusted = frozenset(args.trusted_uid)
    rb.require(trusted and rb.UNKNOWN_UID not in trusted, 'trusted_uids_invalid')
    rb.require(isinstance(args.volume_uuid, str) and args.volume_uuid, 'volume_uuid_missing')
    rb.validate_relative(args.root)
    rb.validate_relative(args.site)
    root, site = f'{mount}/{args.root}', f'{mount}/{args.site}'
    locks = [f'{mount}/{"/".join(rb.validate_relative(lock))}' for lock in args.producer_lock]
    node = rb.canonical_absolute(args.node, 'node_invalid')
    rb.require(os.path.realpath(node) == node and os.path.isfile(node) and os.access(node, os.X_OK), 'node_invalid')
    socket_dir = rb.canonical_absolute(args.socket_dir, 'socket_dir_not_canonical')
    rb.require(len(os.fsencode(f'{socket_dir}/{SOCKET_NAME}')) <= SUN_PATH_MAX, 'socket_path_too_long')
    profile = reader_profile(socket_dir, mount, root, site, locks, node)
    pin = verify_upstream()
    chain, ident = open_mount(mount, args.volume_uuid, deadline, probe)
    endpoint = None
    try:
        relatives = [(args.root, True), (args.site, True)]
        relatives += [(f'{args.root}/{d}', False) for d in ROOT_DIRS] + [(f'{args.site}/{d}', False) for d in SITE_DIRS]
        checked = check_trusted_tree(chain, relatives, trusted)
        kind, enforced = rb.ownership_semantics(chain[-1])
        endpoint = rb.SocketEndpoint(socket_dir, args.socket_group, allowed_uids=(), name=SOCKET_NAME)
        endpoint.open_directory()
        endpoint.acquire()
        rb.remaining(deadline, 'source_timeout')
        mount_fd = chain[-1]
        for descriptor in chain[:-1]:
            os.close(descriptor)
        chain = []
        receipt = {'upstream': pin, 'volume': {**ident, 'type': kind, 'ownershipEnforced': enforced},
                   'trustedUids': sorted(trusted), 'trustedDirectories': checked,
                   'socket': f'{socket_dir}/{SOCKET_NAME}', 'socketDirectory': endpoint.directory_identity(),
                   'profileSha256': _sha(profile.encode())}
        argv = [SANDBOX_EXEC, '-p', profile, node, str(ENTRY),
                '--socket', f'{socket_dir}/{SOCKET_NAME}', '--mount', mount, '--root', root, '--site', site,
                '--mount-fd', str(mount_fd), '--mount-dev', str(ident['dev']), '--mount-ino', str(ident['ino'])]
        env = {'PATH': '/usr/bin:/bin', 'LANG': 'C'}
        return argv, env, (mount_fd, endpoint._lock_fd), receipt, endpoint
    except BaseException:
        for descriptor in chain:
            os.close(descriptor)
        if endpoint is not None:
            endpoint.close()
        raise


def main(argv=None, execve=os.execve):
    args = parse(sys.argv[1:] if argv is None else argv)
    if sys.platform != 'darwin':
        print('READER_LAUNCH_REFUSED platform_unsupported', file=sys.stderr)
        return 2
    try:
        command, env, keep, receipt, endpoint = prepare(args)
    except rb.BoundaryError as error:
        print(f'READER_LAUNCH_REFUSED {error.code}', file=sys.stderr)
        return 2
    if args.check_only:
        endpoint.close()
        os.close(keep[0])
        print(json.dumps(receipt, ensure_ascii=False, sort_keys=True))
        return 0
    for descriptor in keep:  # 掛載根與 socket lock 交給 reader 持有到結束
        os.set_inheritable(descriptor, True)
    os.umask(READER_UMASK)
    print(json.dumps(receipt, ensure_ascii=False, sort_keys=True), file=sys.stderr, flush=True)
    execve(command[0], command, env)
    return 1


if __name__ == '__main__':
    sys.exit(main())
