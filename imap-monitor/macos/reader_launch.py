#!/usr/bin/env python3
"""OPS-53 reader 續段：macOS 啟動邊界（只供離線驗證；不安裝、不接 launchd）。

正式入口鏈：`/usr/bin/perl reader_entry.pl service …`（直譯器啟動前先驗 Python 本體、整棵 runtime、
bootstrap）→ `reader_bootstrap.py`（只用標準庫，驗直譯器、runtime、node、整棵程式樹）→ 本檔。本檔再依序驗，任何一步不符都回 `READER_LAUNCH_REFUSED <代碼>`
（結束碼 2），不建 socket、不 exec：

1. 參數與配置：路徑正規化；socket 目錄不得與程式樹、node／Python 前綴、來源卷互相包含（先比字串，
   再以可信 fd 鏈的檔案系統身分 (dev, ino) 核對）；至少一個 producer lock，在卷內、不在讀取範圍、
   而且確實存在。
2. 程式樹摘要、上游釘選、runtime（與 bootstrap 同一套實作，重核一次）。
3. 卷：掛載點從 `/` 逐層 `O_NOFOLLOW`、是掛載根、VolumeUUID 相符；root／site 與固定目錄的信任前提。
4. socket 目錄（`SocketEndpoint`：祖先可信、0750、group）與 lock；已存在 socket 即拒絕、不刪。
5. sandbox 自我檢查：在服務規則內實際讀寫每個 producer lock 與寫程式樹，必須全部 EPERM。
6. 在 worker 規則內啟動 `reader_worker.mjs`，核 Node 版本、ajv 實際解析位置，以及上游確實拿到
   檔案系統替身（shim 自我測試）。
7. 以 0660 直接 bind（`umask 0o117`），取樣並核端點型別、owner、group、mode；**不 listen**。
   本檔留下當監督程序：在服務規則內啟動 `reader_service.py` 子行程並交下描述符；服務 listen、確認
   端點仍符合取樣的身分後，經狀態 pipe 回報 READY。READY 前後由本檔以單一期限收尾：回收服務與 worker、
   逐一釋放描述符、寫收尾紀錄；服務與監督程序不刪 socket 端點（殘留只經 `--reclaim` 持鎖回收），回傳服務的結束碼。
"""
import argparse
import errno
import fcntl
import hashlib
import json
import os
import plistlib
import pwd
import re
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reader_bootstrap as boot  # noqa: E402
import reader_boundary as rb  # noqa: E402
from reader_service import SITE_VIRTUAL, Worker, ServiceStop  # noqa: E402

HERE = Path(__file__).resolve().parent
UPSTREAM = HERE / 'upstream'
SERVICE = HERE / 'reader_service.py'
WORKER = HERE / 'reader_worker.mjs'
SANDBOX_EXEC = '/usr/bin/sandbox-exec'
ENTRY_INTERPRETER = '/usr/bin/perl'
# 核准的執行入口：launchd 先執行系統卷上的 /usr/bin/env -i，清空 launchd 帶來的所有環境（含 launchctl setenv 的
# 全域變數、PERL5OPT／PERL5LIB／DYLD_* 等），只留下固定的 PATH 與 LANG，才 exec perl 入口。入口在執行任何檢查前
# 先核對自己的環境恰好是這兩個值（否則拒絕），所以入口前生效的環境由核准參數決定，而不是取樣。
ENTRY_ENVIRONMENT = ['PATH=/usr/bin:/bin', 'LANG=C']


def entry_prefix(program_root):
    return ['/usr/bin/env', '-i', *ENTRY_ENVIRONMENT, ENTRY_INTERPRETER, str(Path(program_root) / 'reader_entry.pl'),
            'service']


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


# ---- 程式樹與 runtime（與 bootstrap 同一套實作）-----------------------------------------

def program_digest(root, trusted):
    try:
        return boot.program_digest(str(root), trusted)
    except boot.Refused as error:
        raise rb.BoundaryError(error.code)


def runtime_digest(prefix, trusted):
    try:
        return boot.runtime_digest(prefix, trusted)
    except boot.Refused as error:
        raise rb.BoundaryError(error.code)


def verify_executable(path, expected_sha, trusted):
    try:
        return boot.verify_executable(path, expected_sha, trusted)
    except boot.Refused as error:
        raise rb.BoundaryError(error.code)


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


def check_layout(mount, root, site, locks, socket_dir, protected):
    """字串層：socket 目錄與程式樹／runtime／來源卷互不包含；lock 必填、在卷內、不在讀取範圍。"""
    for path in [mount, root, site, *locks, socket_dir]:  # 會寫進 sandbox 規則的路徑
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
    for other in [mount, *protected]:
        rb.require(not _inside(socket_dir, other) and not _inside(other, socket_dir), 'writable_overlap')


def _chain_identities(path):
    """從 `/` 以 O_NOFOLLOW 逐層開到 path，回傳每一層的 (dev, ino)；path 不存在時回 None。"""
    try:
        chain = rb.walk_directories(path, 'missing', 'missing', keep_all=True)
    except rb.BoundaryError:
        return None
    try:
        return [(info.st_dev, info.st_ino) for info in map(os.fstat, chain)]
    finally:
        for descriptor in chain:
            os.close(descriptor)


def check_isolation(socket_dir, protected, optional=()):
    """檔案系統身分層（大小寫不敏感、別名路徑也成立）：socket 目錄不在任何受保護樹之內，
    受保護樹也不在 socket 目錄之內。socket 目錄尚不存在時，以其上層鏈核前者。"""
    target = _chain_identities(socket_dir)
    above = target if target is not None else _chain_identities(os.path.dirname(socket_dir))
    rb.require(above is not None, 'socket_parent_untrusted')
    for path in [*protected, *optional]:
        chain = _chain_identities(path)
        if chain is None and path in optional:
            continue  # 例如尚未掛載的來源卷：之後 open_mount 會以 mount_missing 拒絕
        rb.require(chain is not None, 'protected_path_missing')
        rb.require(chain[-1] not in above, 'writable_overlap')
        if target is not None:
            rb.require(target[-1] not in chain, 'writable_overlap')


def _mount_rules(mount, root, site, locks):
    q = rb._quoted
    literals, regexes = read_scope(root, site)
    parents = sorted(set(_ancestors(root, mount) + _ancestors(site, mount)))
    lines = [f'(deny file-read* (subpath {q(mount)}))']
    lines += [f'(allow file-read* (literal {q(path)}))' for path in parents + literals]
    lines += [f'(allow file-read* (regex #"{pattern}"))' for pattern in regexes]
    lines += [f'(deny file-read* file-write* (literal {q(lock)}))' for lock in locks]
    return lines


def service_profile(socket_dir, mount, root, site, locks, python):
    """服務：只寫 socket 目錄；網路只收 socket 目錄內的 Unix 連線；不 fork／不再 exec；
    卷內只讀上游固定範圍；producer lock 讀寫皆禁。"""
    q = rb._quoted
    return '\n'.join([
        '(version 1)', '(allow default)',
        '(deny file-write*)',
        f'(allow file-write* (subpath {q(socket_dir)}))',
        '(deny network*)',
        f'(allow network-inbound (local unix-socket (subpath {q(socket_dir)})))',
        '(deny process-fork)', '(deny process-exec*)',
        f'(allow process-exec (literal {q(python)}))',
        *_mount_rules(mount, root, site, locks),
    ]) + '\n'


def worker_profile(socket_dir, mount, locks, node):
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
    result = subprocess.run([SANDBOX_EXEC, '-p', profile, python, '-I', '-B', '-S', '-c', SELF_CHECK, json.dumps(locks), probe],
                            capture_output=True, timeout=timeout, env={'PATH': '/usr/bin:/bin', 'LANG': 'C'})
    try:
        results = json.loads(result.stdout)
    except ValueError:
        raise rb.BoundaryError('sandbox_self_check_failed')
    # lock 已確認存在（producer_lock_missing），所以讀寫都必須真的被 sandbox 擋下。
    rb.require(result.returncode == 0 and len(results) == 2 * len(locks) + 1
               and all(value == 'EPERM' for value in results.values()), 'sandbox_self_check_failed')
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


def check_locks_exist(chain, locks_rel):
    """每個 producer lock 都要是卷內的一般檔（fd-relative、不跟 symlink）；不存在即拒絕。"""
    device = os.fstat(chain[-1]).st_dev
    for relative in locks_rel:
        parts = rb.validate_relative(relative)
        opened = []
        try:
            current = chain[-1]
            for part in parts[:-1]:
                current = rb.open_component(part, rb.DIRECTORY_FLAGS, current, 'producer_lock_missing',
                                            'producer_lock_missing')
                opened.append(current)
            try:
                info = os.stat(parts[-1], dir_fd=current, follow_symlinks=False)
            except OSError:
                raise rb.BoundaryError('producer_lock_missing')
            rb.require(stat.S_ISREG(info.st_mode) and info.st_dev == device, 'producer_lock_missing')
        finally:
            for descriptor in opened:
                os.close(descriptor)


def bind_endpoint(endpoint):
    """#66 SocketEndpoint.listen() 的前半：lock 已持有、清舊端點（只接受不存在）、0660 直接 bind、
    chown、核端點身分；不 listen（服務接手後才 listen）。"""
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    endpoint.listener = listener
    previous = os.umask(0o117)
    try:
        listener.bind(endpoint.path)
    except OSError:
        raise rb.BoundaryError('socket_bind_failed')
    finally:
        os.umask(previous)
    # bind 之後立刻取樣端點身分（停止訊號只記錄請求，不會插在 bind 與取樣之間）。取樣失敗時關閉 listener、
    # 標成未登記再拒絕。監督程序與服務不依名稱刪除端點（只有 `--reclaim` 在持鎖下回收）。
    endpoint.unregistered = True  # 先標記：取樣完成前的任何失敗，都由共同收尾以「未確認」回報並關閉 listener
    try:
        info = endpoint._entry()
        rb.require(info is not None and stat.S_ISSOCK(info.st_mode), 'socket_registration_failed')
    except BaseException:
        raise rb.BoundaryError('socket_registration_failed')
    endpoint.unregistered = False
    # 以下記錄的是「bind 後觀察到的」身分，只用於就緒檢查與回報；無法證明它就是 listener 建立的 inode。
    endpoint._bound = (info.st_dev, info.st_ino)
    # 群組在建立時就確定：macOS 新檔案繼承所在目錄的群組（socket 目錄建立時已以 fchown 設為 reader 群組），
    # 所以不在 bind 後依名稱 chown（那會改到名稱當下指向的任何項目）。
    endpoint.directory_identity()
    identity = endpoint.socket_identity()
    rb.require(identity.get('exists') and identity.get('mode') == oct(rb.SOCKET_MODE), 'reader_socket_identity')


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
    parser.add_argument('--trusted-uid', required=True, type=int, action='append', help='信任身分，可多次')
    parser.add_argument('--producer-lock', required=True, action='append', help='producer lock，相對掛載點，至少一個')
    parser.add_argument('--node', required=True, help='node 執行檔（實際路徑，>=22）')
    parser.add_argument('--node-sha256', required=True)
    parser.add_argument('--python', required=True, help='Python 直譯器本體（實際路徑；macOS framework 版要用 Python.app 內的執行檔）')
    parser.add_argument('--python-sha256', required=True)
    parser.add_argument('--python-prefix', required=True, help='Python runtime 前綴（含標準庫與 extension；實際路徑）')
    parser.add_argument('--python-prefix-digest', required=True)
    parser.add_argument('--program-digest', required=True, help='本程式樹摘要（安裝卡記錄的外部值）')
    parser.add_argument('--check-only', action='store_true', help='只驗（含 sandbox 自我檢查與 worker 就緒），不啟動')
    parser.add_argument('--reclaim', action='store_true',
                        help='維護入口：持同一把 reader lock 回收殘留端點（仍可連線、身分不符都拒絕），不啟動')
    args = parser.parse_args(argv)
    args.invocation = list(argv)  # 實際收到的完整參數（入口已去掉 --bootstrap-sha256）；與核准設定逐字比對
    return args


# ---- 核准設定（HA 12/1 單帳號裁決；獨立、由 root 保管）-------------------------------------------
# 正式入口只在讀到「固定路徑、root 保管」的核准設定，且實際啟動與它逐字相符時，才可能送 GO。核准設定的位置與
# 保管者寫死在程式裡（不取自參數，也不用 --trusted-uid）：從 `/` 起每一層目錄與檔案本身都必須由 root 擁有、
# 他人不可寫、無延伸 ACL、所有權生效。設定綁定：核准帳號、完整 LaunchAgent plist（root 保管、摘要固定、
# 鍵集合受限、ProgramArguments 逐字）、實際收到的參數、端點、共同鎖、程式摘要，以及核准的維護呼叫方式
# （持鎖回收的完整 argv）。缺證、不符或無法驗證一律拒絕；本程式與測試都不產生正式設定。
APPROVED_CONFIG = '/Library/Application Support/jcv-ops/ops53-reader-approved.json'
APPROVED_OWNERS = frozenset({0})
LAUNCH_AGENTS_DIR = '/Library/LaunchAgents'
APPROVED_SCHEMA = 'ops53-reader-approved/1'
APPROVED_KEYS = frozenset({'schema', 'account', 'launchAgent', 'socketDir', 'endpoint', 'lock', 'programDigest',
                           'maintenance', 'acceptance', 'acceptedBy', 'acceptedAt'})
ACCEPTANCE_ITEMS = frozenset({'account', 'socketDirectory', 'endpointCreator', 'sharedLock', 'maintenanceEntries',
                              'manualReclaim'})
PLIST_KEYS = frozenset({'Label', 'ProgramArguments', 'RunAtLoad', 'KeepAlive', 'ProcessType', 'StandardOutPath',
                        'StandardErrorPath', 'ThrottleInterval', 'LimitLoadToSessionType'})
# 維護（持鎖回收）的 LaunchAgent 只能手動 kickstart：不可 RunAtLoad／KeepAlive（不是排程）
RECLAIM_PLIST_KEYS = frozenset({'Label', 'ProgramArguments', 'ProcessType', 'StandardOutPath', 'StandardErrorPath',
                                'LimitLoadToSessionType'})
APPROVED_MAX = 64 * 1024
APPROVED_ACCOUNT = 'chenkuichen'  # HA 12/1 裁決：單帳號 LaunchAgent 的唯一核准帳號（寫死，不取自設定或參數）
LAUNCHCTL = '/bin/launchctl'
LAUNCHCTL_TIMEOUT = 10.0
RECLAIM_ENTRY = 'reader-reclaim'
LABEL_PATTERN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9.-]{0,127}$')
SHA_PATTERN = re.compile(r'^[0-9a-f]{64}$')


def read_root_held(path, code, expected_sha=None, mismatch=None):
    """讀一個 root 保管的小檔：固定的實際路徑；從 `/` 起每層目錄與檔案都由 APPROVED_OWNERS 擁有、他人不可寫、
    無延伸 ACL、所有權生效；一般檔、單一連結、不超過上限、讀到的長度等於檔案大小。回傳 (內容, (dev, ino))。"""
    owners = APPROVED_OWNERS
    rb.require(isinstance(path, str) and path.startswith('/') and os.path.realpath(path) == path, code)
    try:
        parent = boot.open_trusted_directory(os.path.dirname(path), owners, code)
    except boot.Refused as error:
        raise rb.BoundaryError(error.code)
    try:
        try:
            handle = os.open(os.path.basename(path), os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
                             dir_fd=parent)
        except OSError:
            raise rb.BoundaryError(code)
        try:
            parent_info = boot.trusted(parent, owners, code)
        except boot.Refused as error:
            os.close(handle)
            raise rb.BoundaryError(error.code)
        rb.require(not parent_info.st_mode & 0o022, code)  # 直屬目錄也不可由他人寫（不接受 sticky 例外）
    finally:
        os.close(parent)
    try:
        try:
            info = boot.trusted(handle, owners, code)
        except boot.Refused as error:
            raise rb.BoundaryError(error.code)
        rb.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= APPROVED_MAX
                   and not info.st_mode & 0o022, code)
        data = b''
        while len(data) <= APPROVED_MAX:
            block = os.read(handle, APPROVED_MAX + 1 - len(data))
            if not block:
                break
            data += block
        rb.require(len(data) == info.st_size, code)
    finally:
        os.close(handle)
    if expected_sha is not None:
        rb.require(_sha(data) == expected_sha, mismatch or code)
    return data, (info.st_dev, info.st_ino)


def _strip_bootstrap_pin(arguments):
    """入口只把 --bootstrap-sha256 留給自己；其餘參數原樣交給 launcher。"""
    out, skip = [], False
    for item in arguments:
        if skip:
            skip = False
            continue
        if item == '--bootstrap-sha256':
            skip = True
            continue
        out.append(item)
    return out


def process_identity():
    return os.getpid(), os.getppid()


def query_launch_job(label, uid):
    """向 launchd 查詢 gui/<uid>/<label> 工作的現況（唯讀）。stdout 與 stderr 分開收、有期限；結束碼不是 0、stderr
    有內容、逾時、輸出最後一行不完整都拒絕。"""
    try:
        result = subprocess.run([LAUNCHCTL, 'print', f'gui/{uid}/{label}'], capture_output=True,
                                timeout=LAUNCHCTL_TIMEOUT, env={'PATH': '/usr/bin:/bin', 'LANG': 'C'}, cwd='/')
    except (OSError, subprocess.TimeoutExpired):
        raise rb.BoundaryError('launch_source_unverifiable')
    rb.require(result.returncode == 0 and result.stderr == b'' and result.stdout.endswith(b'\n'),
               'launch_source_unverifiable')
    try:
        return result.stdout.decode('utf-8')
    except UnicodeDecodeError:
        raise rb.BoundaryError('launch_source_unverifiable')


def parse_launch_job(text, label, uid):
    """嚴格解析 `launchctl print` 的頂層欄位：path、type、state、program、pid、domain 各恰好一次，arguments 區塊
    恰好一個（每行一個參數）。巢狀區塊依括號深度略過；結構不符（標頭、括號、重複欄位）就拒絕。"""
    lines = text.split('\n')[:-1]
    rb.require(lines and lines[0] == f'gui/{uid}/{label} = {{' and lines[-1] == '}', 'launch_source_unverifiable')
    fields, arguments, depth, in_arguments = {}, None, 0, False
    for line in lines[1:-1]:
        if in_arguments:
            if line == '\t}':
                in_arguments = False
                continue
            rb.require(line.startswith('\t\t') and line[2:] and not line[2:].startswith('\t'), 'launch_source_unverifiable')
            arguments.append(line[2:])
            continue
        stripped = line.strip('\t')
        if depth == 0 and line.startswith('\t') and not line.startswith('\t\t'):
            if stripped == 'arguments = {':
                rb.require(arguments is None, 'launch_source_unverifiable')
                arguments, in_arguments = [], True
                continue
            if stripped.endswith('= {'):
                depth = 1
                continue
            key, sep, value = stripped.partition(' = ')
            if sep and key in ('path', 'type', 'state', 'program', 'pid', 'domain', 'working directory'):
                rb.require(key not in fields, 'launch_source_unverifiable')
                fields[key] = value
            continue
        if depth > 0:
            if stripped.endswith('= {') or stripped == '{':
                depth += 1
            elif stripped == '}':
                depth -= 1
            continue
        rb.require(line == '', 'launch_source_unverifiable')
    rb.require(depth == 0 and not in_arguments and arguments is not None
               and set(fields) - {'working directory'} == {'path', 'type', 'state', 'program', 'pid', 'domain'},
               'launch_source_unverifiable')
    return fields, arguments


def effective_configuration_proven(label, program, uid):
    """launchd 已載入（生效中）的完整設定是否可靠地證明等於核准內容（含觸發條件、環境、執行入口）。
    macOS 沒有公開 API 能讀出已載入工作的完整生效設定；`launchctl print` 的輸出依 launchctl(1) 明文不是 API，
    磁碟上的 plist 只證明磁碟內容。所以這裡一律回傳 False：正式入口在 HA 裁決驗收方式或替代設計之前，
    **一定拒絕送 GO 與持鎖回收**。這不是參數或旗標，沒有略過的方法；測試只在本測試行程內替換它來驗其餘判定。"""
    return False


def verify_launch_source(label, program, uid):
    """證明目前行程就是 launchd 依核准的 LaunchAgent 啟動的工作：launchd 記錄的工作（gui/<uid>/<label>）是
    LaunchAgent、正在執行、plist 位置是核准的 root 保管路徑、program 與完整 arguments 與核准的
    ProgramArguments 逐字相同，而且它的 pid 就是本行程（入口 → bootstrap → launcher 全程 exec、同一個 pid），
    父行程是 launchd（pid 1）。任一項無法證明就拒絕。"""
    # 先要求完整生效設定的可靠證據；目前沒有可靠來源，所以正式入口在這裡一定拒絕（下面的部分欄位核對只是
    # 額外的拒絕條件，不構成放行的證據）。
    rb.require(effective_configuration_proven(label, program, uid), 'effective_configuration_unverifiable')
    pid, ppid = process_identity()
    rb.require(ppid == 1, 'launch_source_mismatch')
    fields, arguments = parse_launch_job(query_launch_job(label, uid), label, uid)
    rb.require(fields['type'] == 'LaunchAgent' and fields['state'] == 'running'
               and fields['path'] == f'{LAUNCH_AGENTS_DIR}/{label}.plist'
               and fields['domain'].split(' ')[0] == f'gui/{uid}'
               and fields['program'] == program[0] and arguments == program
               and fields['pid'] == str(pid) and 'working directory' not in fields, 'launch_source_mismatch')


def _verify_agent(agent, allowed_keys, mismatch, untrusted):
    """核對一個核准的 LaunchAgent：root 保管的 /Library/LaunchAgents/<label>.plist、整份摘要固定、鍵集合受限、
    Label 與 ProgramArguments 逐字。回傳 (plist 摘要, 身分)。"""
    rb.require(isinstance(agent, dict) and set(agent) == {'label', 'plistSha256', 'programArguments'}
               and isinstance(agent['label'], str) and LABEL_PATTERN.match(agent['label']) is not None
               and isinstance(agent['plistSha256'], str) and SHA_PATTERN.match(agent['plistSha256']) is not None
               and isinstance(agent['programArguments'], list)
               and all(isinstance(item, str) for item in agent['programArguments']), mismatch)
    data, identity = read_root_held(f"{LAUNCH_AGENTS_DIR}/{agent['label']}.plist", untrusted, agent['plistSha256'],
                                    mismatch)
    try:
        plist = plistlib.loads(data)
    except Exception:  # noqa: BLE001
        raise rb.BoundaryError(mismatch)
    rb.require(isinstance(plist, dict) and set(plist) <= allowed_keys and plist.get('Label') == agent['label']
               and plist.get('ProgramArguments') == agent['programArguments'], mismatch)
    return _sha(data), identity


def verify_acceptance(args, program_root):
    """核對 root 保管的核准設定與實際啟動；任一不符拋 BoundaryError。回傳不可變的核對摘要。"""
    data, identity = read_root_held(APPROVED_CONFIG, 'approved_config_untrusted')
    try:
        record = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        raise rb.BoundaryError('approved_config_invalid')
    rb.require(isinstance(record, dict) and set(record) == APPROVED_KEYS and record['schema'] == APPROVED_SCHEMA,
               'approved_config_invalid')
    # 實際帳號：執行身分（real 與 effective 都要）就是核准帳號
    euid = os.geteuid()
    try:
        name = pwd.getpwuid(euid).pw_name
    except KeyError:
        raise rb.BoundaryError('approved_account_mismatch')
    rb.require(name == APPROVED_ACCOUNT and record['account'] == {'uid': euid, 'name': APPROVED_ACCOUNT}
               and os.getuid() == euid, 'approved_account_mismatch')
    # 端點、共同鎖、程式摘要
    socket_dir = rb.canonical_absolute(args.socket_dir, 'socket_dir_not_canonical')
    rb.require(record['socketDir'] == socket_dir and record['endpoint'] == f'{socket_dir}/{SOCKET_NAME}'
               and record['lock'] == f'{socket_dir}/{SOCKET_NAME}.lock', 'approved_endpoint_mismatch')
    rb.require(record['programDigest'] == args.program_digest, 'approved_program_mismatch')
    # 完整 LaunchAgent 設定：root 保管、摘要固定、鍵集合受限、執行入口（含入口前環境）與參數逐字
    prefix = entry_prefix(program_root)
    agent = record['launchAgent']
    plist_digest, plist_identity = _verify_agent(agent, PLIST_KEYS, 'approved_launch_agent_mismatch',
                                                 'approved_launch_agent_untrusted')
    program = agent['programArguments']
    rb.require(program[:len(prefix)] == prefix and '--reclaim' not in program and '--check-only' not in program,
               'approved_launch_agent_mismatch')
    # 核准的維護呼叫方式：只有持鎖回收；它有自己的 root 保管、只能手動 kickstart 的 LaunchAgent，argv 必須是
    # 同一條入口鏈（含入口前環境與 bootstrap 釘選）加 --reclaim
    maintenance = record['maintenance']
    rb.require(isinstance(maintenance, list) and len(maintenance) == 1 and isinstance(maintenance[0], dict)
               and set(maintenance[0]) == {'name', 'label', 'plistSha256', 'programArguments'}
               and maintenance[0]['name'] == RECLAIM_ENTRY and maintenance[0]['label'] != agent['label']
               and maintenance[0]['programArguments'] == program + ['--reclaim'], 'approved_maintenance_mismatch')
    reclaim_agent = {key: maintenance[0][key] for key in ('label', 'plistSha256', 'programArguments')}
    reclaim_digest, reclaim_identity = _verify_agent(reclaim_agent, RECLAIM_PLIST_KEYS, 'approved_maintenance_mismatch',
                                                     'approved_maintenance_untrusted')
    # 實際收到的參數：必須與核准的 LaunchAgent（或核准的維護呼叫）逐字相同
    launched = _strip_bootstrap_pin(program[len(prefix):])
    invocation = getattr(args, 'invocation', None)
    # 另外接受核准的持鎖回收呼叫（＋--reclaim）與只驗不啟動的檢查（＋--check-only，不 bind、不送 GO、不動端點）
    rb.require(invocation is not None
               and invocation in (launched, launched + ['--reclaim'], launched + ['--check-only']),
               'approved_invocation_mismatch')
    # 實際啟動來源（launchd 生效中的工作紀錄）：會送 GO 的呼叫與會動端點的回收呼叫，都必須正是 launchd 依核准
    # 設定啟動的那個工作（同一個 pid、完整入口與釘選逐字）
    if invocation == launched:
        verify_launch_source(agent['label'], program, euid)
    elif invocation == launched + ['--reclaim']:
        verify_launch_source(reclaim_agent['label'], reclaim_agent['programArguments'], euid)
    rb.require(isinstance(record['acceptance'], dict) and set(record['acceptance']) == ACCEPTANCE_ITEMS
               and all(value == 'pass' for value in record['acceptance'].values())
               and all(isinstance(record[key], str) and record[key].strip() for key in ('acceptedBy', 'acceptedAt')),
               'acceptance_incomplete')
    return (_sha(data), identity, plist_digest, plist_identity, reclaim_digest, reclaim_identity, agent['label'])


def prepare(args, probe=rb.volume_identity, timeout=60.0, program_root=HERE, state=None):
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
    rb.require(logical_root != '/' and not _inside(logical_root, SITE_VIRTUAL) and not _inside(SITE_VIRTUAL, logical_root),
               'logical_root_invalid')
    root, site = f'{mount}/{args.root}', f'{mount}/{args.site}'
    locks_rel = ['/'.join(rb.validate_relative(lock)) for lock in args.producer_lock]
    locks = [f'{mount}/{lock}' for lock in locks_rel]
    socket_dir = rb.canonical_absolute(args.socket_dir, 'socket_dir_not_canonical')
    rb.require(len(os.fsencode(f'{socket_dir}/{SOCKET_NAME}')) <= SUN_PATH_MAX, 'socket_path_too_long')
    node = rb.canonical_absolute(args.node, 'runtime_invalid')
    python = rb.canonical_absolute(args.python, 'runtime_invalid')
    prefix = rb.canonical_absolute(args.python_prefix, 'runtime_invalid')
    rb.require(_inside(python, prefix) and python != prefix, 'runtime_invalid')
    program_root = str(program_root)
    protected = [program_root, os.path.dirname(os.path.dirname(node)), prefix]
    check_layout(mount, root, site, locks, socket_dir, protected)
    check_isolation(socket_dir, protected, [mount])

    checkpoint()
    rb.require(program_digest(program_root, trusted) == args.program_digest, 'program_digest_mismatch')
    acceptance = verify_acceptance(args, program_root)  # 核准設定缺失或不符：在碰卷與端點之前就拒絕
    pin = verify_upstream(Path(program_root) / 'upstream')
    verify_executable(node, args.node_sha256, trusted)
    verify_executable(python, args.python_sha256, trusted)
    rb.require(runtime_digest(prefix, trusted) == args.python_prefix_digest, 'runtime_digest_mismatch')

    checkpoint()
    state = {} if state is None else state
    state.update(worker=None, endpoint=None, mountFd=None, ancestors=[], acceptance=acceptance,
                 acceptanceCheck=(args, program_root))
    chain, ident = open_mount(mount, args.volume_uuid, deadline, probe)
    state['ancestors'], state['mountFd'] = list(chain[:-1]), chain[-1]  # 取得當下就登記，任何失敗都由收尾釋放
    try:
        relatives = [(args.root, True), (args.site, True)]
        relatives += [(f'{args.root}/{d}', False) for d in ROOT_DIRS] + [(f'{args.site}/{d}', False) for d in SITE_DIRS]
        checked = check_trusted_tree(chain, relatives, trusted)
        check_locks_exist(chain, [f'{lock}' for lock in locks_rel])
        kind, enforced = rb.ownership_semantics(chain[-1])
        endpoint = ReaderEndpoint(socket_dir, args.socket_group, args.allowed_uid, name=SOCKET_NAME,
                                  timeout=SERVICE_TIMEOUT)
        state['endpoint'] = endpoint
        endpoint.open_directory()
        check_isolation(socket_dir, protected, [mount])  # 建立後以實際目錄身分再核一次
        endpoint.acquire()
        rb.require(endpoint._entry() is None, 'socket_exists')  # 沿用上游：殘留端點拒絕啟動、不刪
        service_rules = service_profile(socket_dir, mount, root, site, locks, python)
        worker_rules = worker_profile(socket_dir, mount, locks, node)
        self_check = sandbox_self_check(service_rules, python, locks, program_root)
        checkpoint()
        worker = subprocess.Popen([SANDBOX_EXEC, '-p', worker_rules, node, str(Path(program_root) / 'reader_worker.mjs')],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd='/',
                                  env={'PATH': '/usr/bin:/bin', 'LANG': 'C'})
        state['worker'] = worker
        try:
            ready = Worker(worker.stdin.fileno(), worker.stdout.fileno()).ready(min(deadline, time.monotonic() + 30))
        except ServiceStop:
            raise rb.BoundaryError('worker_not_ready')
        expected_ajv = str(Path(program_root) / 'upstream/node_modules/ajv/dist/2020.js')
        rb.require(ready.get('type') == 'ready' and ready.get('shim') is True, 'worker_shim_not_active')
        rb.require(ready.get('ajv') == expected_ajv, 'worker_dependency_resolution')
        rb.require(int(str(ready.get('node', 'v0')).lstrip('v').split('.')[0]) >= 22, 'runtime_unsupported')
        rb.remaining(deadline, 'source_timeout')
        checkpoint()
        mount_fd = chain[-1]
        close_registered(state, 'ancestors')
        receipt = {'upstream': pin, 'programDigest': args.program_digest, 'pythonPrefixDigest': args.python_prefix_digest,
                   'volume': {**ident, 'type': kind, 'ownershipEnforced': enforced},
                   'trustedUids': sorted(trusted), 'allowedUids': sorted(set(args.allowed_uid)),
                   'trustedDirectories': checked, 'socket': f'{socket_dir}/{SOCKET_NAME}',
                   'socketDirectory': endpoint.directory_identity(), 'logicalRoot': logical_root,
                   'worker': {'node': ready['node'], 'ajv': ready['ajv'], 'shim': ready['shim']},
                   'sandboxSelfCheck': self_check,
                   'serviceProfileSha256': _sha(service_rules.encode()), 'workerProfileSha256': _sha(worker_rules.encode())}
        config = {'mount': mount, 'volume': ident, 'trustedUids': sorted(trusted), 'socketDir': socket_dir,
                  'socketGroup': args.socket_group, 'allowedUids': sorted(set(args.allowed_uid)),
                  'root': args.root, 'site': args.site, 'logicalRoot': logical_root, 'timeout': SERVICE_TIMEOUT,
                  'fds': {'mount': mount_fd}}
        state.update(receipt=receipt, config=config, serviceRules=service_rules, python=python, programRoot=program_root)
        return state
    except BaseException:
        finish(state, None)
        raise


def _close_once(name, close):
    try:
        close()
        return 'released'
    except BaseException as error:  # noqa: BLE001  任何例外都只記在這一項，不中斷其他項
        return f'release-failed:{type(error).__name__}; state unknown'


def close_registered(state, which='all'):
    """逐一關閉 state 登記的描述符，每一個各自 try（任一個失敗不影響其他），結果累積在 state['released']：
    'released'，或 'release-failed:<錯誤>'（關閉失敗時該描述符的狀態未知，不再重試以免關到重用的號碼）。
    **socket 端點不移除**（見 README：無法證明刪除的就是本次 inode）。"""
    results = state.setdefault('released', {})
    closers = []
    if which in ('all', 'ancestors'):
        for index, descriptor in enumerate(state.get('ancestors') or []):
            closers.append((f'mount-ancestor-{index}', lambda d=descriptor: os.close(d)))
        state['ancestors'] = []
    if which in ('all', 'handover'):
        endpoint = state.get('endpoint')
        if endpoint is not None and endpoint.listener is not None:
            closers.append(('listener', endpoint.listener.close))
            endpoint.listener = None
        if state.get('mountFd') is not None:
            closers.append(('mount-root', lambda d=state['mountFd']: os.close(d)))
            state['mountFd'] = None
        worker = state.get('worker')
        if worker is not None:
            for name, attribute in (('worker-in', 'stdin'), ('worker-out', 'stdout')):
                stream = getattr(worker, attribute)
                if stream is not None and not stream.closed:
                    closers.append((name, stream.close))
    if which == 'all':
        endpoint = state.get('endpoint')
        if endpoint is not None:
            for name, attribute in (('lock', '_lock_fd'), ('socket-dir', '_dir_fd')):
                descriptor = getattr(endpoint, attribute)
                if descriptor is not None:
                    closers.append((name, lambda d=descriptor: os.close(d)))
                    setattr(endpoint, attribute, None)
        for name, descriptor in sorted((state.get('extraFds') or {}).items()):
            closers.append((name, lambda d=descriptor: os.close(d)))
        state['extraFds'] = {}
    deadline = state.get('deadline')
    if deadline is None:
        for name, close in closers:
            results[name] = _close_once(name, close)
        return dict(results)
    pending = start_closes(closers, deadline, results, state.setdefault('retained', {}))
    settle_closes(pending, deadline, results)
    return dict(results)


def start_closes(closers, deadline, results, retained):
    """每個關閉各自一個執行緒、全部在期限前啟動：一個卡住不拖住其他，主執行緒不做任何可能卡住的 close。
    逐項各自隔離：期限已過的不啟動（NOT_ATTEMPTED）；執行緒建立失敗的也不在主執行緒改做同步 close（可能無界卡住），
    記為 THREAD_NOT_STARTED、把關閉責任留在 retained（名稱 → closer，狀態未知、之後由呼叫端記錄），然後**繼續**處理
    其餘項目。回傳已啟動的 (name, thread, box)，由 settle_closes 在同一期限內收結果。"""
    pending = []
    for name, close in closers:
        if time.monotonic() >= deadline:
            results[name] = NOT_ATTEMPTED
            retained[name] = close
            continue
        box = {}
        try:
            worker = threading.Thread(target=_timed_close, args=(name, close, deadline, box), daemon=True)
            worker.start()
        except BaseException as error:  # noqa: BLE001  例如 RuntimeError: can't start new thread
            results[name] = f'{THREAD_NOT_STARTED}:{type(error).__name__}; state unknown'
            retained[name] = close
            continue
        pending.append((name, worker, box))
    return pending


def settle_closes(pending, deadline, results):
    """只以期限的剩餘時間等已啟動的關閉；結果在期限當下取快照固定，之後才完成的只寫各自的私有格子、不改寫結果。
    執行緒裡在真正 close 之前再核一次期限；結果依完成時間判定，期限後才完成的一律記成未確認。"""
    for name, worker, box in pending:
        worker.join(max(0.0, deadline - time.monotonic()))
    for name, worker, box in pending:
        snapshot = dict(box)  # 期限當下的快照；之後執行緒再寫入也不影響
        if snapshot.get('attempted') is False:
            results[name] = NOT_ATTEMPTED
        elif 'outcome' in snapshot and snapshot['finished'] <= deadline:
            results[name] = snapshot['outcome']
        else:
            results[name] = NOT_CONFIRMED


THREAD_NOT_STARTED = 'cleanup thread not started'
NOT_ATTEMPTED = 'not attempted before cleanup deadline; state unknown'
NOT_CONFIRMED = 'not confirmed before cleanup deadline; state unknown'


def _timed_close(name, close, deadline, box):
    if time.monotonic() >= deadline:
        box['attempted'] = False
        return
    box['attempted'] = True
    outcome = _close_once(name, close)
    box['finished'] = time.monotonic()
    box['outcome'] = outcome


CLEANUP_TIMEOUT = 5.0
SERVING_TIMEOUT = 5.0
STOP_GRACE = 20.0


class Interrupted(BaseException):
    """收到停止請求：在安全點拋出，走與失敗相同的收尾。"""


CONTROL = {'child': None, 'ready': False, 'requested': None}
STOP_SIGNALS = {signal.SIGTERM, signal.SIGINT}


def on_signal(signum, _frame=None):
    """只記錄停止請求，不在任意位置拋例外：資源取得、bind 與身分取樣等步驟不會被切在中間。
    啟動各步驟之間（`checkpoint()`）與等候迴圈會檢查這個請求。"""
    if CONTROL['requested'] is None:
        CONTROL['requested'] = signum


def install_signal_handlers():
    CONTROL.update(child=None, ready=False, requested=None)
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)


def checkpoint():
    """READY 之前的安全點：有停止請求就中斷（由呼叫端共用的收尾回收已取得的資源）。"""
    if CONTROL['requested'] is not None and not CONTROL['ready']:
        raise Interrupted(CONTROL['requested'])


def commit_go(control_fd, deadline):
    """單一放行提交點。停止訊號先擋下，最後檢查一次停止請求、再寫 GO：檢查與寫入之間不會插入訊號處理。
    提交前已記錄的停止請求優先（不寫 GO）；提交之後才送達的訊號在解除遮罩時記錄，屬於提交後的停止，
    由監督迴圈轉送給服務。GO 帶著共同的絕對期限（系統共用的 monotonic 時鐘），服務以它裁決 READY 的提交。"""
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        checkpoint()
        os.write(control_fd, f'GO {deadline:.6f}\n'.encode())
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


# ---- 端點信任模型（HA 12/1 裁決：單帳號 LaunchAgent）---------------------------------------
# 同 UID 的程序與 root 視為可信；reader lock（flock）只約束合作程序，本程式不宣稱能偵測非合作程序。
# 「本案 LaunchAgent 與所有核准維護入口都走同一把鎖」列為安裝驗收（程式無法驗）。程式可驗、而且每次放行前
# 都必須通過的條件由 verify_endpoint_premise 檢查；任一不符就不送 GO、不宣告 READY。這裡沒有旗標可以略過。
READER_DIR_MODE = 0o700


class ReaderEndpoint(rb.SocketEndpoint):
    """socket 目錄改為 0700、owner 是本身分（單帳號模型）；其餘沿用 #66 SocketEndpoint。"""

    def open_directory(self):
        if self._dir_fd is not None:
            return self.directory_identity()
        parent_path, base = os.path.split(self.directory)
        if parent_path == '/':
            parent = os.open('/', rb.DIRECTORY_FLAGS)
            try:
                rb.trusted_ancestor(parent)
            except BaseException:
                os.close(parent)
                raise
        else:
            grand, parent = rb.walk_directories(parent_path, 'socket_parent_untrusted', 'socket_parent_untrusted',
                                                check=rb.trusted_ancestor)
            os.close(grand)
        try:
            created = False
            try:
                os.mkdir(base, READER_DIR_MODE, dir_fd=parent)
                created = True
            except FileExistsError:
                pass
            directory = rb.open_component(base, rb.DIRECTORY_FLAGS, parent, 'socket_dir_missing', 'socket_dir_symlink')
            try:
                if created:
                    os.fchown(directory, -1, self.group)
                    os.fchmod(directory, READER_DIR_MODE)
                self._dir_fd = directory
                return self.directory_identity()
            except BaseException:
                self._dir_fd = None
                os.close(directory)
                raise
        finally:
            os.close(parent)

    def directory_identity(self):
        rb.require(self._dir_fd is not None, 'socket_dir_missing')
        info = os.fstat(self._dir_fd)
        rb.require(stat.S_ISDIR(info.st_mode) and info.st_uid == self.owner == os.geteuid() and info.st_gid == self.group
                   and stat.S_IMODE(info.st_mode) == READER_DIR_MODE, 'socket_dir_identity')
        rb.require(not rb.has_acl(self._dir_fd), 'socket_dir_identity')
        rb.require_ownership_enforced(self._dir_fd, 'socket_dir_identity')
        try:
            named = os.stat(self.directory, follow_symlinks=False)
        except FileNotFoundError:
            raise rb.BoundaryError('socket_dir_changed')
        rb.require((named.st_dev, named.st_ino) == (info.st_dev, info.st_ino), 'socket_dir_changed')
        return {'type': 'directory', 'uid': info.st_uid, 'gid': info.st_gid, 'mode': rb.mode_text(info.st_mode)}


def lock_is_held(endpoint):
    """reader lock 由本程序持有：持有的描述符仍指向目錄裡那個 lock 檔（owner 是本身分、一般檔、單一連結），
    而且另開一個描述符以 LOCK_NB 取鎖會失敗（flock 對不同的開檔描述會互斥）。"""
    if endpoint._lock_fd is None or endpoint._dir_fd is None:
        return False
    try:
        held = os.fstat(endpoint._lock_fd)
        named = os.stat(endpoint.lock_name, dir_fd=endpoint._dir_fd, follow_symlinks=False)
        if not (stat.S_ISREG(held.st_mode) and held.st_uid == os.geteuid() and held.st_nlink == 1
                and (held.st_dev, held.st_ino) == (named.st_dev, named.st_ino)):
            return False
        probe = os.open(endpoint.lock_name, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
                        dir_fd=endpoint._dir_fd)
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        else:
            fcntl.flock(probe, fcntl.LOCK_UN)
            return False
        finally:
            os.close(probe)
    except OSError:
        return False


def verify_endpoint_premise(state, endpoint_expected):
    """單帳號模型下程式可驗的放行條件，任一不符就拋 BoundaryError（呼叫端因此不送 GO、不宣告 READY）：
    - socket 目錄：owner 是本身分、0700、無 ACL、所有權生效、路徑仍指向同一目錄；
    - reader lock：由本程序持有；
    - 端點（endpoint_expected 為真時）：名稱上是本次取樣的 socket，owner 是本身分、mode 0660；
      沒有端點時（bind 之前）名稱上不得有任何殘留項目。
    另外每次都重新核對 root 保管的核准設定（同一份、內容與 plist 仍相符）；沒有或不符就拒絕。
    端點身分（LOCAL_PEERPID）另由 confirm_endpoint 證明。"""
    check = state.get('acceptanceCheck')
    rb.require(check is not None and state.get('acceptance') is not None, 'approved_config_missing')
    again = verify_acceptance(*check)
    rb.require(again == state['acceptance'], 'approved_config_changed')
    endpoint = state['endpoint']
    try:
        endpoint.directory_identity()
    except rb.BoundaryError:
        raise rb.BoundaryError('endpoint_premise_directory')
    if not lock_is_held(endpoint):
        raise rb.BoundaryError('endpoint_premise_lock')
    entry = endpoint._entry()
    if not endpoint_expected:
        rb.require(entry is None, 'socket_exists')
        return
    rb.require(entry is not None and stat.S_ISSOCK(entry.st_mode) and entry.st_uid == os.geteuid()
               and stat.S_IMODE(entry.st_mode) == rb.SOCKET_MODE
               and (entry.st_dev, entry.st_ino) == tuple(endpoint._bound or ()), 'endpoint_premise_endpoint')


RECORD_FD = None   # 紀錄通道的寫入端（非阻塞 pipe）；由 start_record_relay() 建立
RECORD_ACK = None  # 中繼回報送達的讀取端（非阻塞 pipe）：每寫完一行回一個 '.'，寫入失敗回 'E' 後結束
RELAY = None
RECORD_COUNTERS = {'sent': 0, 'acked': 0, 'failed': False, 'unconfirmed': 0, 'late': 0}
RELAY_PROGRAM = """
import os, sys
ack = int(sys.argv[1])
pending = b''
while True:
    try:
        block = os.read(0, 65536)
    except OSError:
        os._exit(3)
    if not block:
        break
    pending += block
    while b'\\n' in pending:
        line, pending = pending.split(b'\\n', 1)
        view = memoryview(line + b'\\n')
        try:
            while view:
                view = view[os.write(2, view):]
        except OSError:
            os.write(ack, b'E')
            os._exit(4)
        os.write(ack, b'.')
os._exit(0)
"""


RELAY_INIT_CLEANUP = {}  # 中繼初始化失敗時的逐項處置結果（測試與診斷用）


def _kill_relay(relay, deadline):
    """SIGKILL 中繼並只以期限的剩餘時間回收；回傳 'reaped'（期限內回收）或狀態未確認的描述。任何例外只記錄。"""
    try:
        if relay.returncode is None:  # 尚未回收：pid 仍屬於它（殭屍也不會被重用），直接送 SIGKILL，不經可能失敗的 poll
            os.kill(relay.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except BaseException as error:  # noqa: BLE001
        return f'kill-failed:{type(error).__name__}; state unknown'
    try:
        relay.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        return 'not reaped before cleanup deadline; state unknown'
    except BaseException as error:  # noqa: BLE001
        return f'reap-failed:{type(error).__name__}; state unknown'
    return 'reaped' if time.monotonic() <= deadline else 'reaped after cleanup deadline; not confirmed'


def start_record_relay(python=None, deadline=None):
    """建立紀錄通道：非阻塞 pipe 的讀取端交給短小的中繼行程，由它把每一行寫到 stderr（launchd 的一般檔案），
    寫完整行才經另一條 pipe 回報送達（'.'）；寫入失敗回 'E' 後結束。提交與收尾只寫通道、只等送達回報，兩者都
    受期限約束；一般檔案 I/O 只在中繼行程裡。任何一步失敗都把已建立的描述符與行程收掉，回傳 None。"""
    global RECORD_FD, RECORD_ACK, RELAY
    opened = []
    relay = None
    try:
        read_end, write_end = os.pipe()
        opened += [read_end, write_end]
        ack_read, ack_write = os.pipe()
        opened += [ack_read, ack_write]
        relay = subprocess.Popen([python or sys.executable, '-I', '-B', '-S', '-c', RELAY_PROGRAM, str(ack_write)],
                                 stdin=read_end, stdout=subprocess.DEVNULL, pass_fds=(ack_write,), cwd='/',
                                 env={'PATH': '/usr/bin:/bin', 'LANG': 'C'})
        os.close(read_end)
        os.close(ack_write)
        opened = [write_end, ack_read]
        os.set_blocking(write_end, False)
        os.set_blocking(ack_read, False)
    except BaseException as error:
        # 任何一步失敗（含非 OSError）：每項資源各自處置、互不影響。中繼已啟動就先 SIGKILL 並只以期限的剩餘時間
        # 回收（期限已用完只做一次不等待的回收）；描述符交給各自的關閉執行緒（主執行緒不做可能卡住的 close），
        # 同一期限內收結果。任何一項清理本身失敗都只記在 RELAY_INIT_CLEANUP，不跳過其他項。非 OSError 收完後照常往外拋。
        deadline = time.monotonic() + CLEANUP_TIMEOUT if deadline is None else deadline
        report = {}
        if relay is not None:
            report['relay'] = _kill_relay(relay, deadline)
        results, retained = {}, {}
        try:
            pending = start_closes([(f'relay-init-fd-{fd}', lambda d=fd: os.close(d)) for fd in opened],
                                   deadline, results, retained)
            settle_closes(pending, deadline, results)
        except BaseException as cleanup_error:  # noqa: BLE001
            results['relay-init-fds'] = f'cleanup-failed:{type(cleanup_error).__name__}; state unknown'
        report.update(results)
        RELAY_INIT_CLEANUP.clear()
        RELAY_INIT_CLEANUP.update(report, retained=sorted(retained))
        if not isinstance(error, OSError):
            raise
        return None
    RECORD_FD, RECORD_ACK, RELAY = write_end, ack_read, relay
    RECORD_COUNTERS.update(sent=0, acked=0, failed=False, unconfirmed=0, late=0)
    return relay


def _collect_acks(timeout, deadline=None):
    """讀取中繼的送達回報（最多等 timeout）。給了 deadline 時，讀取在期限之後才完成的回報不算送達確認
    （回報本身可能早已寫出，但期限內無法確認）。"""
    if RECORD_ACK is None:
        return
    try:
        if not select.select([RECORD_ACK], [], [], max(0.0, timeout))[0]:
            return
        data = os.read(RECORD_ACK, 4096)
    except BlockingIOError:
        return
    except (OSError, ValueError):
        RECORD_COUNTERS['failed'] = True
        return
    if b'E' in data:  # 中繼回報寫入失敗（EOF 本身不是失敗：未回報的紀錄仍算未送達）
        RECORD_COUNTERS['failed'] = True
    if deadline is not None and time.monotonic() > deadline:
        RECORD_COUNTERS['late'] = RECORD_COUNTERS.get('late', 0) + data.count(b'.')
        return
    RECORD_COUNTERS['acked'] += data.count(b'.')


RELAY_SHUTDOWN = {}  # 最近一次中繼收尾的逐項結果（測試與診斷用）


def shutdown_record_relay(deadline):
    """把中繼與它的兩個描述符納入共同期限的收尾，逐項各自處置、互不影響：
    1. 紀錄 pipe 的寫入端交給關閉執行緒（不在主執行緒同步 close；中繼在它關閉後讀到 EOF）；
    2. 主執行緒在期限前等中繼結束並收送達回報（期限後才讀到的回報不算）；快到期限仍未結束、或等待途中拋出任何
       例外，都 SIGKILL 並只以剩餘時間回收（期限已用完只做一次不等待的回收）；
    3. 回報 pipe 也交給關閉執行緒；兩個關閉只以剩餘時間等，結果依完成時間判定。
    每一步都有完成時間；任何一項在期限之後才完成、未完成或失敗，都算期限內無法確認（資源仍照樣處置）。
    回傳是否「所有入列的紀錄都在期限內確認送達、中繼在期限內正常結束並回收、兩個描述符都在期限內關閉」；
    逐項結果放在 RELAY_SHUTDOWN。本函式不往外拋例外。"""
    global RECORD_FD, RECORD_ACK, RELAY
    results, retained, pending = {}, {}, []
    record_fd, RECORD_FD = RECORD_FD, None
    relay, RELAY = RELAY, None
    try:
        if record_fd is not None:
            pending += start_closes([('record-pipe', lambda: os.close(record_fd))], deadline, results, retained)
    except BaseException as error:  # noqa: BLE001
        results['record-pipe'] = f'cleanup-failed:{type(error).__name__}; state unknown'
    if relay is not None:
        try:
            results['relay'] = _stop_relay(relay, deadline)
        except BaseException as error:  # noqa: BLE001  等候途中的任何例外：保底結束中繼
            results['relay'] = f'wait-failed:{type(error).__name__}; ' + _kill_relay(relay, deadline)
    ack_fd, RECORD_ACK = RECORD_ACK, None
    try:
        if ack_fd is not None:
            pending += start_closes([('ack-pipe', lambda: os.close(ack_fd))], deadline, results, retained)
        settle_closes(pending, deadline, results)
    except BaseException as error:  # noqa: BLE001
        results['ack-pipe'] = f'cleanup-failed:{type(error).__name__}; state unknown'
    RELAY_SHUTDOWN.clear()
    RELAY_SHUTDOWN.update(results, retained=sorted(retained))
    resources = all(status in ('released', 'exited 0') for name, status in results.items())
    return resources and not retained and records_confirmed()


def _stop_relay(relay, deadline):
    """等中繼自行結束（期限前 0.05 秒為止）並收送達回報；回傳 'exited 0' 或未確認的描述。"""
    kill_at = deadline - 0.05  # 留一點時間在期限內回收被結束的中繼
    while True:
        code = relay.poll()
        observed = time.monotonic()  # 結束是在這之前觀察到的
        if code is not None:
            _collect_acks(0, deadline)  # 期限後才讀到的回報不算送達
            if observed > deadline:
                return f'exit {code} observed after cleanup deadline; not confirmed'
            return 'exited 0' if code == 0 else f'exited {code}'
        if observed >= kill_at:
            break
        _collect_acks(min(0.05, kill_at - observed), deadline)
    _collect_acks(0, deadline)
    return 'killed: ' + _kill_relay(relay, deadline)


def records_confirmed():
    return (not RECORD_COUNTERS['failed'] and RECORD_COUNTERS['unconfirmed'] == 0
            and RECORD_COUNTERS['acked'] >= RECORD_COUNTERS['sent'])


def write_by(fd, data, deadline):
    """在 deadline 前把 data 整段寫進紀錄通道（非阻塞 pipe）：每次寫入前核期限、至多寫 PIPE_BUF 下限（512 bytes，
    pipe 上全有或全無）；寫不進去就以 select 等到期限；每次寫完再核完成時間。全部在期限內寫完才回傳 True。
    只接受 pipe：一般檔案的寫入無法以期限約束，所以不寫（回傳 False）。"""
    try:
        if not stat.S_ISFIFO(os.fstat(fd).st_mode) or os.get_blocking(fd):
            return False
    except (OSError, ValueError):
        return False
    written = 0
    while written < len(data):
        if time.monotonic() >= deadline:
            return False
        try:
            written += os.write(fd, data[written:written + 512])
        except BlockingIOError:
            try:
                select.select([], [fd], [], max(0.0, deadline - time.monotonic()))
            except (OSError, ValueError):
                return False
            continue
        except (OSError, ValueError):
            return False
        if time.monotonic() > deadline:
            return False
    return True


def log(message, deadline, fd=None):
    """紀錄（稽核用）：寫入紀錄通道（入列，有界）後，在同一個期限內等中繼回報這一行已寫完（送達）。只有期限內
    確認送達才回傳 True；入列失敗、中繼回報失敗、逾期都回傳 False，並記成未確認（呼叫端不得以成功結束）。
    指定 fd 時只做有界入列（測試與內部用）。"""
    line = (message + '\n').encode()
    if fd is not None:
        return write_by(fd, line, deadline)
    if RECORD_FD is None or RECORD_COUNTERS['failed']:
        RECORD_COUNTERS['unconfirmed'] += 1
        return False
    if not write_by(RECORD_FD, line, deadline):
        RECORD_COUNTERS['unconfirmed'] += 1
        return False
    RECORD_COUNTERS['sent'] += 1
    target = RECORD_COUNTERS['sent']
    while RECORD_COUNTERS['acked'] < target and not RECORD_COUNTERS['failed']:
        left = deadline - time.monotonic()
        if left <= 0:
            RECORD_COUNTERS['unconfirmed'] += 1
            return False
        _collect_acks(left)
    if RECORD_COUNTERS['failed'] or time.monotonic() > deadline:
        RECORD_COUNTERS['unconfirmed'] += 1
        return False
    return True


class StatusPipe:
    """服務 → 監督程序的狀態 pipe（READY、STOP <代碼>）。"""

    def __init__(self, fd):
        self.fd = fd
        self.buffer = b''
        os.set_blocking(fd, False)

    def poll(self, timeout):
        if select.select([self.fd], [], [], max(0.0, timeout))[0]:
            try:
                block = os.read(self.fd, 4096)
            except BlockingIOError:
                return True
            if not block:
                return False
            self.buffer = (self.buffer + block)[-4096:]
        return True

    def drain(self):
        """不等待，讀完目前已到的所有資料；回傳是否已 EOF。"""
        while select.select([self.fd], [], [], 0)[0]:
            try:
                block = os.read(self.fd, 4096)
            except BlockingIOError:
                return False
            if not block:
                return True
            self.buffer = (self.buffer + block)[-4096:]
        return False

    def lines(self):
        return self.buffer.decode(errors='replace').splitlines()

    def stop_code(self):
        codes = [line.split(' ', 1)[1] for line in self.lines() if line.startswith('STOP ')]
        return codes[-1] if codes else None


def finish(state, child, deadline=None, stop_code=None, extra=()):
    """READY 前後、成功與例外共用的收尾，所有步驟共用單一絕對期限（從呼叫端給的起點或呼叫當下起算）：
    1. 向仍在跑的服務子行程與 worker 送 SIGKILL（不等待）；
    2. 以剩餘時間回收兩者；
    3. 逐一關閉 state 登記的所有描述符（任一個失敗不影響其他）；socket 端點保留不動；
    4. 最後才以剩餘時間寫一行紀錄（含 STOP 代碼與 extra 訊息）；到期就放棄。
    紀錄逐項寫實際狀態：子行程已回收（交給它的描述符隨結束釋放）、未回收（交給它的描述符名單，目前是否仍持有
    未知），或狀態無法確認；每個描述符 released 或 release-failed（狀態未知）；端點保留位置與取樣身分。
    可重複呼叫（第二次起只回傳第一次的結果）。"""
    if state.get('finished'):
        return state.get('report', [])
    state['finished'] = True
    deadline = time.monotonic() + CLEANUP_TIMEOUT if deadline is None else deadline
    state['deadline'] = deadline  # 關閉描述符與日誌都受這個期限約束
    report = list(extra)
    processes = [(label, process) for label, process in (('service', child), ('worker', state.get('worker')))
                 if process is not None]
    for label, process in processes:
        try:
            if process.poll() is None:
                process.kill()
                state.setdefault('killed', set()).add(label)
        except OSError:
            pass
    passed = {'service': ','.join(state.get('passed', [])) or 'none',
              'worker': 'its own ends of the worker pipes'}
    processes_confirmed = True
    for label, process in processes:
        try:
            process.wait(timeout=max(0.0, deadline - time.monotonic()))
            if time.monotonic() <= deadline:
                report.append(f'{label} pid={process.pid} reaped; descriptors passed to it released by exit')
            else:  # 期限後才觀察到結束：不算期限內確認
                processes_confirmed = False
                report.append(f'{label} pid={process.pid} exit not confirmed before cleanup deadline; descriptors '
                              f'passed at spawn (holding at deadline unknown): {passed[label]}')
        except subprocess.TimeoutExpired:
            processes_confirmed = False
            report.append(f'{label} pid={process.pid} not reaped by deadline; descriptors passed at spawn '
                          f'(current holding unknown): {passed[label]}')
        except OSError as error:
            processes_confirmed = False
            report.append(f'{label} pid={process.pid} state unknown ({type(error).__name__}); '
                          f'descriptors passed at spawn: {passed[label]}')
    released = close_registered(state, 'all')
    if released:
        report.append('supervisor descriptors: ' + ','.join(f'{name}={status}' for name, status in released.items()))
    if state.get('retained'):
        report.append('descriptors not closed by this program (state unknown): ' + ','.join(sorted(state['retained'])))
    endpoint = state.get('endpoint')
    if endpoint is not None and (getattr(endpoint, '_bound', None) is not None or getattr(endpoint, 'unregistered', False)):
        confirmed = state.get('endpointConfirmed')
        identity = f'identity confirmed at {confirmed}' if confirmed else 'identity never confirmed'
        report.append(f'endpoint at {endpoint.path} not removed by this program ({identity}); '
                      'reclaim manually per install card')
    if stop_code:
        report.insert(0, f'stop={stop_code}')
    state['report'] = report
    if state.get('ready') == 'published-then-stopped':
        report.append('ready published, then the service stopped during publication')
    # 依結構化結果判定（不從已格式化的文字搜尋）：行程都在期限內確認回收、描述符都 released
    descriptors_confirmed = all(status == 'released' for status in released.values())
    incomplete = not (processes_confirmed and descriptors_confirmed)
    logged = log(('MONITOR_READER_CLEANUP_INCOMPLETE ' if incomplete else 'MONITOR_READER_CLEANUP ') + '; '.join(report),
                 deadline)
    # 資源收尾與紀錄送達都確認，才算收尾成功；否則呼叫端以非成功結束（期限耗盡、紀錄沒送出時這是唯一的訊號）
    state['cleanupConfirmed'] = logged and not incomplete
    return report


LOCAL_PEERPID = 0x002  # macOS <sys/un.h>，SOL_LOCAL（0）


def confirm_endpoint(endpoint, child, timeout=5.0):
    """證明路徑上的端點就是本次服務 listen 的那個：在 [取樣, 自連線, 取樣] 的區間內，名稱指向同一個 socket
    （型別、owner、group、mode 相符，(dev, ino) 不變），而且經由該名稱連上的對端，是核心記錄的服務子行程
    （LOCAL_PEERPID 等於服務 pid；listen() 由服務呼叫）。任一項不成立就回 False。"""
    try:
        before = endpoint._entry()
        if before is None or not stat.S_ISSOCK(before.st_mode):
            return False
        if (before.st_uid, before.st_gid, stat.S_IMODE(before.st_mode)) != (endpoint.owner, endpoint.group, rb.SOCKET_MODE):
            return False
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(timeout)
        try:
            probe.connect(endpoint.path)
            pid = struct.unpack('i', probe.getsockopt(0, LOCAL_PEERPID, 4))[0]
        finally:
            probe.close()
        after = endpoint._entry()
        return (after is not None and (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
                and (before.st_dev, before.st_ino) == tuple(endpoint._bound) and pid == child.pid)
    except (OSError, rb.BoundaryError, struct.error):
        return False


def _service_stopped(status, child):
    """不等待地讀完狀態 pipe，回傳停止的原因（STOP 行、EOF、子行程退出、停止請求），沒有則 None。"""
    eof = status.drain()
    if status.stop_code() is not None:
        return 'stop-reported'
    if eof:
        return 'status-closed'
    if child.poll() is not None:
        return 'service-exited'
    if CONTROL['requested'] is not None:
        return 'stop-requested'
    return None


def arm_stop_wakeup(control_fd):
    """把監督程序的停止接到控制 pipe：停止訊號一送達，CPython 的 C 層訊號處理就把一個位元組寫進控制 pipe
    （wakeup fd；不等 Python 層的 handler，也不經遮罩）。控制 pipe 因此是監督程序與服務共用的唯一排序點：
    停止位元組排在 `COMMIT` 之前或在服務的接受點之前到達，服務就不接受、不派發。回傳先前的 wakeup fd。
    裝不上（例如不在主執行緒）就無法保證接受前的停止會被看到：拒絕、不送 GO。"""
    try:
        return signal.set_wakeup_fd(control_fd, warn_on_full_buffer=False)
    except (ValueError, OSError):
        raise rb.BoundaryError('stop_channel_unavailable')


def disarm_stop_wakeup(previous):
    try:
        signal.set_wakeup_fd(previous)
    except (ValueError, OSError):
        signal.set_wakeup_fd(-1)


ACCEPTED_PATTERN = re.compile(r'^ACCEPTED ([0-9]{1,12}\.[0-9]{6})$')


def accepted_fact(lines, deadline):
    """讀到的狀態行裡，決定就緒的唯一事實（服務的 `ACCEPTED <接受點時鐘>`）：
    - 'accepted'：有 ACCEPTED、它之前沒有 STOP、格式正確、接受點時鐘早於共同期限；
    - 'invalid'：有 ACCEPTED 但前面有 STOP、格式不符或接受點不在期限內（不算就緒）；
    - None：還沒有 ACCEPTED。"""
    for index, line in enumerate(lines):
        if not line.startswith('ACCEPTED'):
            continue
        if any(earlier.startswith('STOP ') for earlier in lines[:index]):
            return 'invalid'
        match = ACCEPTED_PATTERN.match(line)
        return 'accepted' if match and float(match.group(1)) < deadline else 'invalid'
    return None


def await_armed_and_commit(status, child, control_fd, deadline, settle_deadline):
    """GO 之後的就緒提交。決定就緒的**唯一事實**是服務寫進狀態 pipe 的 `ACCEPTED <接受點時鐘>`
    （reader_service.accept_commit）：服務只在接受點（控制 pipe 上恰好一行 `COMMIT`、之後沒有資料或 EOF；監督程序的
    停止在送達當下經 wakeup fd 寫進同一條控制 pipe）通過、本身沒有待處理的停止、接受點時鐘早於共同期限之後才寫；
    寫入後服務**不再改判**、直接派發；沒寫就不派發。所以：pipe 裡有它 ⇔ 有效接受（期限內、接受前沒有可觀測的停止）。
    監督程序只憑這個事實宣告 READY，讀到的時間早晚不影響事實本身：
    1. 狀態已有 STOP、EOF 或退出（先記退出、再讀 pipe：退出的服務寫過的都已在 pipe 裡）而沒有事實 → 'stopped'；
       未提交前有停止請求 → 'stop-requested'；ARMED → 寫 `COMMIT`（非阻塞，不遮罩訊號：檢查與寫入之間到達的停止，
       位元組排在 `COMMIT` 前面，服務因此拒絕）。
    2. 讀到事實 → 'published'（之後的 STOP 是接受後的停止）。
    3. 讀取開始時已過期限仍沒有事實：服務還可能正要寫（接受點在期限內、寫入被延後）。先 SIGKILL 服務，在
       settle_deadline 前回收；回收後把狀態 pipe 讀完（服務已不在，它寫過的都在 pipe 裡）再裁決：有事實 →
       'published-killed'（有效接受，之後被監督程序結束；派發只可能發生在寫入之後、被結束之前）；沒有 →
       service_not_serving（服務從未接受，也從未派發）。回收不到 → service_acceptance_unknown（不宣告 READY）。
    事實格式不符、在 STOP 之後或接受點不在期限內 → service_acceptance_invalid（不宣告 READY）。"""
    committed = False
    while True:
        exited = child.poll() is not None  # 先記退出再讀：已退出的服務寫過的資料都已在 pipe 裡
        started = time.monotonic()           # 本輪判讀的起點：之後才讀狀態 pipe
        eof = status.drain()
        fact = accepted_fact(status.lines(), deadline) if committed else None
        if fact == 'accepted':
            return 'published'
        if fact == 'invalid':
            raise rb.BoundaryError('service_acceptance_invalid')
        if status.stop_code() is not None or eof or exited:
            return 'stopped'
        if not committed and CONTROL['requested'] is not None:
            return 'stop-requested'
        if started >= deadline:
            if not committed:
                raise rb.BoundaryError('service_not_serving')  # 沒寫 COMMIT：服務不可能接受
            return _settle_after_deadline(status, child, deadline, settle_deadline)
        if not committed and 'ARMED' in status.lines():
            try:
                written = os.write(control_fd, b'COMMIT\n')
            except OSError:
                raise rb.BoundaryError('service_not_serving')
            if written != len(b'COMMIT\n'):
                raise rb.BoundaryError('service_not_serving')
            committed = True
            continue
        select.select([status.fd], [], [], max(0.0, min(0.2, deadline - time.monotonic())))


def _settle_after_deadline(status, child, deadline, settle_deadline):
    try:
        child.kill()
    except OSError:
        pass
    try:
        child.wait(timeout=max(0.0, settle_deadline - time.monotonic()))
        reaped = time.monotonic() <= settle_deadline
    except subprocess.TimeoutExpired:
        reaped = False
    if not reaped:  # 服務可能仍會寫入：事實無法裁決，不宣告 READY
        raise rb.BoundaryError('service_acceptance_unknown')
    status.drain()
    fact = accepted_fact(status.lines(), deadline)
    if fact == 'accepted':
        return 'published-killed'
    if fact == 'invalid':
        raise rb.BoundaryError('service_acceptance_invalid')
    raise rb.BoundaryError('service_not_serving')


def supervise(state, spawn=subprocess.Popen, ready_timeout=30.0, stop_grace=STOP_GRACE):
    """監督程序：bind（0660、核端點、不 listen，bind 後立即取樣端點身分）→ 在服務規則內啟動服務子行程
    → 等 READY → 等服務結束。所有已取得的資源都由同一個 finally 收尾（`finish`）。停止請求：READY 前在
    安全點中斷；READY 後轉送 SIGTERM 給服務，超過 stop_grace 仍未結束就由收尾強制結束。"""
    endpoint, worker, config = state['endpoint'], state['worker'], state['config']
    child = status = None
    try:
        # 放行條件先在 bind 之前核一次（目錄、持鎖、沒有殘留端點）；不符就不建立端點、不啟動服務。
        verify_endpoint_premise(state, endpoint_expected=False)
        bind_endpoint(endpoint)
        checkpoint()
        extra = state.setdefault('extraFds', {})
        extra['status-read'], extra['status-write'] = os.pipe()    # 取得當下就登記
        extra['control-read'], extra['control-write'] = os.pipe()  # 監督程序 → 服務：確認後才放行
        os.set_blocking(extra['control-write'], False)  # 控制通道非阻塞：GO／COMMIT 的寫入不會等待
        config['bound'] = list(endpoint._bound)
        config['fds'].update({'listener': endpoint.listener.fileno(), 'socketDir': endpoint._dir_fd,
                              'lock': endpoint._lock_fd, 'workerIn': worker.stdin.fileno(),
                              'workerOut': worker.stdout.fileno(), 'status': extra['status-write'],
                              'control': extra['control-read']})
        command = [SANDBOX_EXEC, '-p', state['serviceRules'], state['python'], '-I', '-B', '-S',
                   str(Path(state['programRoot']) / 'reader_service.py'), json.dumps(config)]
        try:
            child = spawn(command, pass_fds=tuple(config['fds'].values()), env={'PATH': '/usr/bin:/bin', 'LANG': 'C'},
                          stderr=subprocess.DEVNULL,
                          cwd='/', umask=0o077)
        except OSError:
            raise rb.BoundaryError('service_spawn_failed')
        # spawn 成功的當下就登記交接，之後才逐一關閉本程序的副本（任一個失敗只記錄，不影響其他）。
        CONTROL['child'] = child
        state['handedOver'] = True
        state['passed'] = sorted(config['fds'])
        for name in ('status-write', 'control-read'):
            try:
                os.close(state['extraFds'].pop(name))
                state.setdefault('released', {})[name] = 'released'
            except OSError as error:
                state.setdefault('released', {})[name] = f'release-failed:{type(error).__name__}; state unknown'
        close_registered(state, 'handover')
        status = StatusPipe(state['extraFds']['status-read'])
        ready_deadline = time.monotonic() + ready_timeout
        while 'READY' not in status.lines():
            checkpoint()
            if time.monotonic() >= ready_deadline or not status.poll(min(0.2, ready_deadline - time.monotonic())) \
                    or (child.poll() is not None and not status.poll(0)):
                raise rb.BoundaryError('service_not_ready')
        # 服務已 listen，但在收到 GO 之前不派發任何請求。證明路徑上的端點就是它（LOCAL_PEERPID），
        # 而且確認期間沒有停止請求，才放行並對外宣告就緒；否則拒絕、保留名稱（服務收不到 GO 就自行停止）。
        if not confirm_endpoint(endpoint, child):
            raise rb.BoundaryError('endpoint_identity_unconfirmed')
        verify_endpoint_premise(state, endpoint_expected=True)  # 送 GO 前再核：仍持鎖、目錄與端點 owner／mode 相符
        state['endpointConfirmed'] = time.strftime('%Y-%m-%dT%H:%M:%S%z')
        serving_deadline = time.monotonic() + SERVING_TIMEOUT
        control_write = state['extraFds']['control-write']
        wakeup = arm_stop_wakeup(control_write)  # 從 GO 之前到裁決完成：停止一送達就進控制 pipe
        try:
            commit_go(control_write, serving_deadline)
            state['committed'] = time.strftime('%Y-%m-%dT%H:%M:%S%z')
            CONTROL['ready'] = True  # 已提交：之後的停止請求不再中斷啟動，而是轉送給服務
            verdict = await_armed_and_commit(status, child, control_write, serving_deadline,
                                             serving_deadline + SERVING_TIMEOUT)
            state['ready'] = 'published' if verdict.startswith('published') else verdict
            if verdict == 'published-killed':  # 有效接受、事實在期限後才讀到；服務已被監督程序結束
                state.setdefault('killed', set()).add('service')
                state['acceptedThenKilled'] = True
        finally:
            disarm_stop_wakeup(wakeup)  # 控制 pipe 由收尾關閉之前先解除，不讓訊號寫到已關閉或重用的描述符
        stop_deadline = None
        if state['ready'] == 'published' and CONTROL['requested'] is not None:
            # 停止在接受點之後才到（之前到的會讓服務拒絕）：立即轉送，不等 READY 紀錄
            child.send_signal(signal.SIGTERM)
            stop_deadline = time.monotonic() + stop_grace
        if state['ready'] == 'published':  # 收到服務的有效接受確認之後才記（稽核紀錄，不是就緒訊號）
            log('MONITOR_READER_READY', serving_deadline + SERVING_TIMEOUT)
        while child.poll() is None:
            if CONTROL['requested'] is not None and stop_deadline is None:
                child.send_signal(signal.SIGTERM)
                stop_deadline = time.monotonic() + stop_grace
            if stop_deadline is not None and time.monotonic() >= stop_deadline:
                break  # 寬限到期：收尾從這裡開始計單一期限，強制結束
            if not status.poll(0.2):
                break  # 狀態 pipe EOF：服務行程已結束或正在結束；收尾從這裡開始計單一期限
        status.poll(0)
        cleanup_deadline = time.monotonic() + CLEANUP_TIMEOUT
        if stop_deadline is None or time.monotonic() < stop_deadline:
            # EOF 代表服務正在結束：在同一期限內最多給它 0.5 秒自行結束（保留它的結束碼），之後收尾送 SIGKILL。
            try:
                child.wait(timeout=min(0.5, max(0.0, cleanup_deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                pass
        code = status.stop_code()
        stopped = [f'MONITOR_READER_STOPPED {code}'] if code and code != 'terminated' else []
        if state.get('acceptedThenKilled'):
            stopped.append('MONITOR_READER_STOPPED accepted_report_read_after_deadline_service_killed')
        finish(state, child, cleanup_deadline, code, stopped)  # 先終止與釋放，最後才在同一期限內寫紀錄
        if 'service' in state.get('killed', set()) or child.poll() is None or not state.get('cleanupConfirmed'):
            return 1
        return child.returncode
    finally:
        CONTROL['ready'] = False
        # 例外路徑：所有登記的描述符（含狀態 pipe）都由 finish 逐一釋放；已收尾時直接返回。
        finish(state, child, None, status.stop_code() if status is not None else None)


def reclaim(args, program_root=HERE, cleanup=None):
    """持鎖回收（核准設定裡的維護入口，只能由它專用的 LaunchAgent 手動 kickstart）：驗程式摘要、核准設定與實際
    啟動來源（launchd 工作、完整入口與釘選）→ 取得同一把 reader lock（有 reader 在跑就拒絕）→ 端點必須是 socket、
    owner／group／mode 相符、連線被拒，才在持鎖狀態下移除 → 釋放。任何不符都不動端點。
    結束碼：回收完成、描述符都確認釋放、紀錄在期限內送達才是 0；否則非 0。"""
    trusted = frozenset(args.trusted_uid)
    endpoint = None
    code, message = 2, None
    try:
        rb.require(trusted and rb.UNKNOWN_UID not in trusted, 'trusted_uids_invalid')
        rb.require(program_digest(str(program_root), trusted) == args.program_digest, 'program_digest_mismatch')
        rb.require(args.invocation and args.invocation[-1] == '--reclaim', 'approved_invocation_mismatch')
        verify_acceptance(args, str(program_root))
        endpoint = ReaderEndpoint(rb.canonical_absolute(args.socket_dir, 'socket_dir_not_canonical'), args.socket_group,
                                  args.allowed_uid, name=SOCKET_NAME, timeout=SERVICE_TIMEOUT)
        endpoint.open_directory()
        endpoint.acquire()
        outcome = endpoint.clear_stale()
        code, message = 0, f'MONITOR_READER_RECLAIM {outcome}'
    except rb.BoundaryError as error:
        code, message = 2, f'READER_RECLAIM_REFUSED {error.code}'
    except OSError as error:  # 預期的 I/O 失敗（例如持鎖後移除端點失敗）：同樣是有期限、結構化的拒絕與收尾
        code, message = 2, f'READER_RECLAIM_REFUSED reclaim_io_failed:{errno.errorcode.get(error.errno, "unknown")}'
    finally:
        # 收尾期限在這裡定一次，記在 cleanup 裡，呼叫端的中繼收尾沿用同一個期限（不延長、不另開）
        cleanup = {} if cleanup is None else cleanup
        deadline = cleanup.setdefault('deadline', time.monotonic() + CLEANUP_TIMEOUT)
        released = close_registered({'endpoint': endpoint, 'deadline': deadline}) if endpoint is not None else {}
        if message is None:  # 非預期的例外仍在傳遞：至少把描述符的釋放結果有期限地記下
            message = 'READER_RECLAIM_REFUSED reclaim_failed'
            code = 2
        if any(status != 'released' for status in released.values()):
            message += '; descriptors: ' + ','.join(f'{name}={status}' for name, status in released.items())
            code = code or 1
        if not log(message, deadline):
            code = code or 1
    return code


def emit_by(text, deadline, fd=1):
    """--check-only 的輸出：在收尾全部完成之後才寫，而且只在共同期限內等它寫完。寫入由背景執行緒做（stdout 可能是
    滿的 pipe、tty 或一般檔案，無法用非阻塞旗標約束而不影響共用它的其他程序）；期限內寫完才回傳 True。
    期限已過就不寫。"""
    if time.monotonic() >= deadline:
        return False
    box = {}

    def write():
        try:
            view = memoryview(text.encode())
            while view:
                view = view[os.write(fd, view):]
            box['finished'] = time.monotonic()
        except OSError:
            box['failed'] = True
    worker = threading.Thread(target=write, daemon=True)
    worker.start()
    worker.join(max(0.0, deadline - time.monotonic()))
    snapshot = dict(box)
    return 'finished' in snapshot and snapshot['finished'] <= deadline


def main(argv=None, spawn=subprocess.Popen):
    install_signal_handlers()  # 在建立 worker、bind 之前就接管停止訊號（只記錄請求）
    args = parse(sys.argv[1:] if argv is None else argv)
    if sys.platform != 'darwin':
        print('READER_LAUNCH_REFUSED platform_unsupported', file=sys.stderr)
        return 2
    if start_record_relay() is None:  # 沒有有界的紀錄通道：不能提交、也不能收尾紀錄，直接拒絕（已自行收乾淨）
        return 2
    state = {}
    outcome = receipt = None
    code = 1
    recorded = relayed = False
    cleanup_failed = False
    try:
        try:
            if args.reclaim:
                code = reclaim(args, cleanup=state)
            else:
                prepare(args, state=state)
                checkpoint()
                if args.check_only:
                    finish(state, None, extra=[])
                    receipt = json.dumps(state['receipt'], ensure_ascii=False, sort_keys=True) + '\n'  # 收尾後才輸出
                    code = 0
                else:
                    log(json.dumps(state['receipt'], ensure_ascii=False, sort_keys=True), time.monotonic() + 0.5)
                    code = supervise(state, spawn)
        except rb.BoundaryError as error:
            outcome = f'READER_LAUNCH_REFUSED {error.code}'
            code = 2
        except Interrupted:
            outcome = 'READER_LAUNCH_INTERRUPTED'
            code = 0
    finally:
        # 共同收尾期限：收尾開始時定一次（finish 或 reclaim 已定的就沿用），之後的拒絕訊息、紀錄送達確認、
        # 中繼與它的描述符收尾全部用這同一個期限，不延長、不另開時鐘。每一步各自隔離：前一步（含 finish、log）
        # 拋出任何例外，後面的中繼收尾仍然執行；拋例外的步驟記為未確認。未預期的例外收完後照常往外拋。
        if not args.reclaim and 'worker' in state:
            try:
                finish(state, None)  # 任何路徑都收尾（已收尾則不重做）
            except BaseException:  # noqa: BLE001
                cleanup_failed = True
        deadline = state.setdefault('deadline', time.monotonic() + CLEANUP_TIMEOUT)
        if outcome:
            try:
                recorded = log(outcome, deadline)
            except BaseException:  # noqa: BLE001
                recorded = False
        else:
            recorded = True
        try:
            relayed = shutdown_record_relay(deadline)
        except BaseException:  # noqa: BLE001
            relayed = False
    printed = receipt is None or emit_by(receipt, deadline)
    # 收尾、紀錄、中繼、輸出任一未在期限內確認：不可回報成功
    cleanup_ok = args.reclaim or 'worker' not in state or state.get('cleanupConfirmed')
    if code == 0 and (not cleanup_ok or cleanup_failed or not recorded or not relayed or not printed):
        code = 1
    return code


if __name__ == '__main__':
    sys.exit(main())
