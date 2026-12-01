#!/usr/bin/env python3
"""OPS-53 reader 續段：macOS 啟動邊界（只供離線驗證；不安裝、不接 launchd）。

依序驗，任何一步不符都回 `READER_LAUNCH_REFUSED <代碼>`（結束碼 2），不建 socket、不 exec：

1. 程式樹：本檔所在目錄（launcher、服務、worker、PIN、上游原碼、node_modules）從 `/` 起每一層、
   每個檔都只能由信任身分修改（APFS 執行所有權、owner 在信任集合、無 ACL、他人不可寫、
   沒有 symlink），整棵樹的摘要等於 `--program-digest`（由安裝卡記錄的外部值），上游 17 檔與
   node_modules 與 `upstream/PIN.json` 相同。驗證與執行都指向這同一棵樹。
2. runtime：`--node`、Python（目前直譯器）的路徑每層可信、檔案 SHA-256 等於核准值。
3. 可寫目錄（socket 目錄、工作目錄）不得與程式樹、runtime 前綴或來源卷重疊；至少一個 producer
   lock，且不得在讀取範圍內。
4. 卷：掛載點從 `/` 逐層 `O_NOFOLLOW`、是掛載根、VolumeUUID 相符（以描述符問 diskutil）；
   root／site 與固定目錄的信任前提。
5. socket 目錄（`SocketEndpoint`：祖先可信、0750、group）與 lock；已存在 socket 即拒絕、不刪
   （沿用上游）。工作目錄 0700。
6. sandbox 自我檢查：在服務規則內實際嘗試讀寫每個 producer lock 與寫程式樹，必須全部 EPERM。
7. 在 worker 規則內啟動 `reader_worker.mjs`，核對它回報的 Node 版本與 ajv 實際解析位置。
8. `SocketEndpoint.listen()`：0660 直接 bind、就緒前核端點；再於服務規則內 exec `reader_service.py`，
   交下掛載根、listener、socket 目錄、lock 與 worker pipe 的描述符。
"""
import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reader_boundary as rb  # noqa: E402
from reader_service import Worker, ServiceStop  # noqa: E402

HERE = Path(__file__).resolve().parent
UPSTREAM = HERE / 'upstream'
SERVICE = HERE / 'reader_service.py'
WORKER = HERE / 'reader_worker.mjs'
SANDBOX_EXEC = '/usr/bin/sandbox-exec'
SOCKET_NAME = 'reader.sock'  # 上游 READER_SOCKET 的檔名
SUN_PATH_MAX = 103           # macOS sockaddr_un.sun_path 104 bytes（含結尾 NUL）
SERVICE_TIMEOUT = 20.0       # 上游 socket／client 的 20 秒
# sandbox 的 regex 不支援 {n} 次數，逐字展開（與上游 validCommand 的樣式等價）。
ID = '[0-9]' * 8 + '-' + '[0-9]' * 4 + '-' + '[a-f0-9]' * 8
ATTEMPT = '[a-f0-9-]' * 36 + '-(start|finish|busy)[.]json'
ROOT_DIRS = ('state', 'runs', 'runs/attempts', 'manifests')
SITE_DIRS = ('releases',)
SAFE_PATH = re.compile(r'^/[A-Za-z0-9._/ -]+$')


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _inside(child, parent):
    return child == parent or child.startswith(parent.rstrip('/') + '/')


# ---- 上游釘選（PIN 與 node_modules）--------------------------------------------------

def _read_regular(base, relative):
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
            if relative == 'node_modules/.package-lock.json':  # npm 的安裝紀錄，不在封存內
                continue
            rb.require(stat.S_ISREG(os.lstat(path).st_mode), 'upstream_dependencies_drift')
            with open(path, 'rb') as handle:
                lines.append((relative, _sha(handle.read())))
    rb.require(len(lines) == pin['nodeModules']['files']
               and node_modules_digest(lines) == pin['nodeModules']['digest'], 'upstream_dependencies_drift')
    return {'manifestSha256': pin['source']['manifestSha256'], 'release': pin['source']['release'],
            'files': len(pin['files']), 'nodeModules': len(lines)}


# ---- 程式樹與 runtime ---------------------------------------------------------------

def _trusted_path(path, trusted, code):
    """從 `/` 逐層開到 path（目錄），每層信任前提；回傳最後一層 fd（呼叫端關閉）。"""
    chain = rb.walk_directories(path, code, code, keep_all=True)
    try:
        rb.require_trusted_chain(chain, trusted, [code] * len(chain))
    except BaseException:
        for descriptor in chain:
            os.close(descriptor)
        raise
    for descriptor in chain[:-1]:
        os.close(descriptor)
    return chain[-1]


def program_digest(root, trusted, code='program_untrusted'):
    """整棵程式樹（每層可信、無 symlink／特殊檔）的摘要：sha256(concat(相對路徑 NUL sha256 LF))。"""
    root = rb.canonical_absolute(str(root), code)
    top = _trusted_path(root, trusted, code)
    lines = []

    def walk(directory, prefix):
        with os.scandir(directory) as iterator:
            entries = sorted(iterator, key=lambda e: e.name)
        for entry in entries:
            relative = f'{prefix}{entry.name}'
            info = os.stat(entry.name, dir_fd=directory, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                child = rb.open_component(entry.name, rb.DIRECTORY_FLAGS, directory, code, 'program_tree_invalid')
                try:
                    rb.require_trusted_chain([child], trusted, [code])
                    walk(child, relative + '/')
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode):
                handle = rb.open_component(entry.name, os.O_RDONLY, directory, code, 'program_tree_invalid')
                try:
                    rb.require_trusted_chain([handle], trusted, [code])
                    rb.require(os.fstat(handle).st_nlink == 1, 'program_tree_invalid')
                    digest = hashlib.sha256()
                    while True:
                        block = os.read(handle, 1 << 20)
                        if not block:
                            break
                        digest.update(block)
                    lines.append(f'{relative}\0{digest.hexdigest()}\n')
                finally:
                    os.close(handle)
            else:
                raise rb.BoundaryError('program_tree_invalid')
    try:
        walk(top, '')
    finally:
        os.close(top)
    return _sha(''.join(lines).encode())


def verify_executable(path, expected_sha, trusted):
    path = rb.canonical_absolute(path, 'runtime_invalid')
    rb.require(os.path.realpath(path) == path, 'runtime_invalid')
    parent = _trusted_path(os.path.dirname(path), trusted, 'runtime_untrusted')
    try:
        handle = rb.open_component(os.path.basename(path), os.O_RDONLY, parent, 'runtime_invalid', 'runtime_invalid')
    finally:
        os.close(parent)
    try:
        info = os.fstat(handle)
        rb.require(stat.S_ISREG(info.st_mode) and info.st_mode & 0o111, 'runtime_invalid')
        rb.require_trusted_chain([handle], trusted, ['runtime_untrusted'])
        digest = hashlib.sha256()
        while True:
            block = os.read(handle, 1 << 20)
            if not block:
                break
            digest.update(block)
    finally:
        os.close(handle)
    rb.require(digest.hexdigest() == expected_sha, 'runtime_digest_mismatch')
    return path


# ---- 讀取範圍與 sandbox --------------------------------------------------------------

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
    out = [mount]
    for part in path[len(mount) + 1:].split('/')[:-1]:
        out.append(out[-1] + '/' + part)
    return out


def check_layout(mount, root, site, locks, writable, protected):
    """可寫目錄與程式樹／runtime／來源卷互不包含；lock 必填、在卷內、不在讀取範圍。"""
    for path in [mount, root, site, *locks, *writable]:  # 會寫進 sandbox 規則的路徑
        rb.canonical_absolute(path, 'sandbox_path_invalid')
        _escape(path)
    for path in protected:
        rb.canonical_absolute(path, 'sandbox_path_invalid')
    rb.require(_inside(root, mount) and root != mount and _inside(site, mount) and site != mount,
               'sandbox_scope_outside_mount')
    rb.require(locks, 'producer_lock_required')
    for lock in locks:
        rb.require(_inside(lock, mount) and lock != mount, 'sandbox_lock_outside_mount')
        rb.require(not in_scope(lock, root, site) and lock not in _ancestors(root, mount) + _ancestors(site, mount),
                   'sandbox_lock_approved')
    for index, area in enumerate(writable):
        for other in writable[index + 1:]:
            rb.require(not _inside(area, other) and not _inside(other, area), 'writable_overlap')
        for other in [mount, *protected]:
            rb.require(not _inside(area, other) and not _inside(other, area), 'writable_overlap')


def _mount_rules(mount, root, site, locks):
    q = rb._quoted
    literals, regexes = read_scope(root, site)
    parents = sorted(set(_ancestors(root, mount) + _ancestors(site, mount)))
    lines = [f'(deny file-read* (subpath {q(mount)}))']
    lines += [f'(allow file-read* (literal {q(path)}))' for path in parents + literals]
    lines += [f'(allow file-read* (regex #"{pattern}"))' for pattern in regexes]
    lines += [f'(deny file-read* file-write* (literal {q(lock)}))' for lock in locks]
    return lines


def service_profile(socket_dir, work_dir, mount, root, site, locks, python):
    """服務：只寫 socket 目錄與工作目錄；網路只收 socket 目錄內的 Unix 連線；不 fork／不再 exec；
    卷內只讀上游固定範圍；producer lock 讀寫皆禁。"""
    q = rb._quoted
    return '\n'.join([
        '(version 1)', '(allow default)',
        '(deny file-write*)',
        f'(allow file-write* (subpath {q(socket_dir)}))',
        f'(allow file-write* (subpath {q(work_dir)}))',
        '(deny network*)',
        f'(allow network-inbound (local unix-socket (subpath {q(socket_dir)})))',
        '(deny process-fork)', '(deny process-exec*)',
        f'(allow process-exec (literal {q(python)}))',
        *_mount_rules(mount, root, site, locks),
    ]) + '\n'


def worker_profile(socket_dir, work_dir, mount, locks, node):
    """worker：完全不寫、不開網路、不 fork／不再 exec；來源卷與 socket 目錄整棵禁讀。"""
    q = rb._quoted
    return '\n'.join([
        '(version 1)', '(allow default)',
        '(deny file-write*)', '(deny network*)',
        '(deny process-fork)', '(deny process-exec*)',
        f'(allow process-exec (literal {q(node)}))',
        f'(deny file-read* (subpath {q(mount)}))',
        f'(deny file-read* (subpath {q(socket_dir)}))',
        *[f'(deny file-read* file-write* (literal {q(lock)}))' for lock in locks],
    ]) + '\n'


SELF_CHECK = r'''
import json, sys
results = {}
def attempt(name, action):
    try:
        action(); results[name] = 'allowed'
    except PermissionError as error:
        results[name] = 'EPERM' if error.errno == 1 else 'EACCES'
    except OSError as error:
        results[name] = 'errno%d' % error.errno
for index, lock in enumerate(json.loads(sys.argv[1])):
    attempt('readLock%d' % index, lambda: open(lock, 'rb').close())
    attempt('writeLock%d' % index, lambda: open(lock, 'ab').close())
attempt('writeProgram', lambda: open(sys.argv[2], 'xb').close())
print(json.dumps(results))
'''


def sandbox_self_check(profile, python, locks, program_root, timeout=30):
    """在服務規則內實際嘗試讀寫 lock 與寫程式樹；全部必須 EPERM。"""
    probe = os.path.join(program_root, '.sandbox-self-check')
    result = subprocess.run([SANDBOX_EXEC, '-p', profile, python, '-I', '-B', '-c', SELF_CHECK, json.dumps(locks), probe],
                            capture_output=True, timeout=timeout, env={'PATH': '/usr/bin:/bin', 'LANG': 'C'})
    try:
        results = json.loads(result.stdout)
    except ValueError:
        raise rb.BoundaryError('sandbox_self_check_failed')
    # 不存在的 lock 讀取會先因查無檔案（ENOENT）失敗，到不了 sandbox；建立（寫）仍必須 EPERM。
    rb.require(result.returncode == 0 and len(results) == 2 * len(locks) + 1
               and all(value == 'EPERM' or (name.startswith('readLock') and value == 'errno2')
                       for name, value in results.items()), 'sandbox_self_check_failed')
    return results


# ---- 卷與信任前提 ---------------------------------------------------------------------

def open_mount(mount, volume_uuid, deadline, probe=rb.volume_identity):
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


def prepare_work_dir(path):
    """私有工作目錄：祖先可信、本身分擁有、0700、無 ACL、空的。"""
    parent_path, base = os.path.split(rb.canonical_absolute(path, 'work_dir_invalid'))
    grand, parent = rb.walk_directories(parent_path, 'work_dir_untrusted', 'work_dir_untrusted', check=rb.trusted_ancestor)
    os.close(grand)
    try:
        try:
            os.mkdir(base, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
        directory = rb.open_component(base, rb.DIRECTORY_FLAGS, parent, 'work_dir_invalid', 'work_dir_invalid')
    finally:
        os.close(parent)
    try:
        info = os.fstat(directory)
        rb.require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700 and not rb.has_acl(directory),
                   'work_dir_invalid')
        rb.require_ownership_enforced(directory, 'work_dir_invalid')
        rb.require(not os.listdir(directory), 'work_dir_not_empty')
    finally:
        os.close(directory)


# ---- 啟動 ---------------------------------------------------------------------------

def direct_python():
    """目前直譯器可直接 exec 的本體。macOS framework 版的 bin/python3.x 只是轉呼叫
    Resources/Python.app/Contents/MacOS/Python 的 stub；sandbox 禁止再 exec，所以要用本體。"""
    candidate = os.path.join(os.path.realpath(sys.base_prefix), 'Resources/Python.app/Contents/MacOS/Python')
    return os.path.realpath(candidate) if os.path.isfile(candidate) else os.path.realpath(sys.executable)


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--mount', required=True, help='核准掛載點（實際路徑）')
    parser.add_argument('--volume-uuid', required=True, help='核准 VolumeUUID')
    parser.add_argument('--root', required=True, help='producer 實體讀取根，相對掛載點（上游 /var/lib/jcv-imap）')
    parser.add_argument('--site', required=True, help='physical site，相對掛載點（上游 /srv/jcv-imap/site）')
    parser.add_argument('--logical-root', required=True, help='producer 邏輯根（release-path 回傳值；上游 /var/lib/jcv-imap）')
    parser.add_argument('--socket-dir', required=True, help='socket 目錄（上游 /run/jcv-imap-reader）')
    parser.add_argument('--socket-group', required=True, type=int, help='reader 客戶端群組 gid')
    parser.add_argument('--allowed-uid', required=True, type=int, action='append', help='核准 requester uid，可多次')
    parser.add_argument('--work-dir', required=True, help='私有工作目錄（快照；0700）')
    parser.add_argument('--trusted-uid', required=True, type=int, action='append', help='信任身分，可多次')
    parser.add_argument('--producer-lock', required=True, action='append', help='producer lock，相對掛載點，至少一個')
    parser.add_argument('--node', required=True, help='node 執行檔（實際路徑，>=22）')
    parser.add_argument('--node-sha256', required=True)
    parser.add_argument('--python', required=True, help='Python 直譯器本體（實際路徑；macOS framework 版要用 Python.app 內的執行檔）')
    parser.add_argument('--python-sha256', required=True)
    parser.add_argument('--program-digest', required=True, help='本程式樹摘要（安裝卡記錄的外部值）')
    parser.add_argument('--check-only', action='store_true', help='只驗（含 sandbox 自我檢查與 worker 就緒），不啟動')
    return parser.parse_args(argv)


def prepare(args, probe=rb.volume_identity, timeout=60.0, program_root=HERE):
    """驗完所有前提並啟動 worker。回傳 state（含 fd、worker、endpoint、設定）；失敗即拋 BoundaryError。"""
    deadline = time.monotonic() + timeout
    mount = rb.canonical_absolute(args.mount, 'mount_point_not_canonical')
    rb.require(mount != '/', 'mount_point_not_canonical')
    trusted = frozenset(args.trusted_uid)
    rb.require(trusted and rb.UNKNOWN_UID not in trusted, 'trusted_uids_invalid')
    rb.require(args.allowed_uid and all(uid >= 0 for uid in args.allowed_uid), 'allowed_uids_invalid')
    rb.require(isinstance(args.volume_uuid, str) and args.volume_uuid, 'volume_uuid_missing')
    rb.validate_relative(args.root)
    rb.validate_relative(args.site)
    logical_root = rb.canonical_absolute(args.logical_root, 'logical_root_invalid')
    rb.require(logical_root != '/', 'logical_root_invalid')
    root, site = f'{mount}/{args.root}', f'{mount}/{args.site}'
    locks = [f'{mount}/{"/".join(rb.validate_relative(lock))}' for lock in args.producer_lock]
    socket_dir = rb.canonical_absolute(args.socket_dir, 'socket_dir_not_canonical')
    rb.require(len(os.fsencode(f'{socket_dir}/{SOCKET_NAME}')) <= SUN_PATH_MAX, 'socket_path_too_long')
    work_dir = rb.canonical_absolute(args.work_dir, 'work_dir_invalid')
    node = rb.canonical_absolute(args.node, 'runtime_invalid')
    python = rb.canonical_absolute(args.python, 'runtime_invalid')
    program_root = str(program_root)
    protected = [program_root, os.path.dirname(os.path.dirname(node)), os.path.dirname(os.path.dirname(python)),
                 os.path.realpath(sys.base_prefix)]
    check_layout(mount, root, site, locks, [socket_dir, work_dir], protected)

    rb.require(program_digest(program_root, trusted) == args.program_digest, 'program_digest_mismatch')
    pin = verify_upstream(Path(program_root) / 'upstream')
    verify_executable(node, args.node_sha256, trusted)
    verify_executable(python, args.python_sha256, trusted)

    chain, ident = open_mount(mount, args.volume_uuid, deadline, probe)
    endpoint = worker = None
    try:
        relatives = [(args.root, True), (args.site, True)]
        relatives += [(f'{args.root}/{d}', False) for d in ROOT_DIRS] + [(f'{args.site}/{d}', False) for d in SITE_DIRS]
        checked = check_trusted_tree(chain, relatives, trusted)
        kind, enforced = rb.ownership_semantics(chain[-1])
        endpoint = rb.SocketEndpoint(socket_dir, args.socket_group, args.allowed_uid, name=SOCKET_NAME,
                                     timeout=SERVICE_TIMEOUT)
        endpoint.open_directory()
        endpoint.acquire()
        rb.require(endpoint._entry() is None, 'socket_exists')  # 沿用上游：殘留端點拒絕啟動、不刪
        prepare_work_dir(work_dir)
        service_rules = service_profile(socket_dir, work_dir, mount, root, site, locks, python)
        worker_rules = worker_profile(socket_dir, work_dir, mount, locks, node)
        self_check = sandbox_self_check(service_rules, python, locks, program_root)
        worker = subprocess.Popen([SANDBOX_EXEC, '-p', worker_rules, node, str(Path(program_root) / 'reader_worker.mjs')],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd='/',
                                  env={'PATH': '/usr/bin:/bin', 'LANG': 'C'})
        try:
            ready = Worker(worker.stdin.fileno(), worker.stdout.fileno()).ready(min(deadline, time.monotonic() + 30))
        except (ServiceStop, ValueError):
            raise rb.BoundaryError('worker_not_ready')
        expected_ajv = str(Path(program_root) / 'upstream/node_modules/ajv/dist/2020.js')
        rb.require(ready.get('ready') is True and ready.get('ajv') == expected_ajv, 'worker_dependency_resolution')
        rb.require(int(str(ready.get('node', 'v0')).lstrip('v').split('.')[0]) >= 22, 'runtime_unsupported')
        rb.remaining(deadline, 'source_timeout')
        mount_fd = chain[-1]
        for descriptor in chain[:-1]:
            os.close(descriptor)
        chain = []
        receipt = {'upstream': pin, 'programDigest': args.program_digest,
                   'volume': {**ident, 'type': kind, 'ownershipEnforced': enforced},
                   'trustedUids': sorted(trusted), 'allowedUids': sorted(set(args.allowed_uid)),
                   'trustedDirectories': checked, 'socket': f'{socket_dir}/{SOCKET_NAME}',
                   'socketDirectory': endpoint.directory_identity(), 'logicalRoot': logical_root,
                   'worker': {'node': ready['node'], 'ajv': ready['ajv']}, 'sandboxSelfCheck': self_check,
                   'serviceProfileSha256': _sha(service_rules.encode()), 'workerProfileSha256': _sha(worker_rules.encode())}
        config = {'mount': mount, 'volume': ident, 'trustedUids': sorted(trusted), 'socketDir': socket_dir,
                  'socketGroup': args.socket_group, 'allowedUids': sorted(set(args.allowed_uid)), 'workDir': work_dir,
                  'root': args.root, 'site': args.site, 'logicalRoot': logical_root, 'timeout': SERVICE_TIMEOUT,
                  'fds': {'mount': mount_fd}}
        return {'receipt': receipt, 'config': config, 'endpoint': endpoint, 'worker': worker,
                'serviceRules': service_rules, 'python': python, 'mountFd': mount_fd, 'programRoot': program_root}
    except BaseException:
        for descriptor in chain:
            os.close(descriptor)
        if worker is not None:
            worker.kill()
            worker.wait()
        if endpoint is not None:
            endpoint.close()
        raise


def launch(state, execve=os.execve):
    """listen（0660 直接 bind、就緒前核端點），交下描述符，在服務規則內 exec。"""
    endpoint, worker, config = state['endpoint'], state['worker'], state['config']
    try:
        endpoint.listen()
        info = endpoint.socket_identity()
        rb.require(info.get('exists') and info.get('mode') == oct(rb.SOCKET_MODE), 'reader_socket_identity')
    except BaseException:
        worker.kill()
        worker.wait()
        endpoint.close()
        os.close(state['mountFd'])
        raise
    config['bound'] = list(endpoint._bound)
    config['fds'].update({'listener': endpoint.listener.fileno(), 'socketDir': endpoint._dir_fd,
                          'lock': endpoint._lock_fd, 'workerIn': worker.stdin.fileno(),
                          'workerOut': worker.stdout.fileno()})
    for descriptor in config['fds'].values():
        os.set_inheritable(descriptor, True)
    os.umask(0o077)
    command = [SANDBOX_EXEC, '-p', state['serviceRules'], state['python'], '-I', '-B',
               str(Path(state['programRoot']) / 'reader_service.py'), json.dumps(config)]
    execve(command[0], command, {'PATH': '/usr/bin:/bin', 'LANG': 'C'})
    return 1


def main(argv=None, execve=os.execve):
    args = parse(sys.argv[1:] if argv is None else argv)
    if sys.platform != 'darwin':
        print('READER_LAUNCH_REFUSED platform_unsupported', file=sys.stderr)
        return 2
    try:
        state = prepare(args)
    except rb.BoundaryError as error:
        print(f'READER_LAUNCH_REFUSED {error.code}', file=sys.stderr)
        return 2
    print(json.dumps(state['receipt'], ensure_ascii=False, sort_keys=True), file=sys.stderr if not args.check_only else sys.stdout,
          flush=True)
    if args.check_only:
        state['worker'].kill()
        state['worker'].wait()
        state['endpoint'].close()
        os.close(state['mountFd'])
        return 0
    try:
        return launch(state, execve)
    except rb.BoundaryError as error:
        print(f'READER_LAUNCH_REFUSED {error.code}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
