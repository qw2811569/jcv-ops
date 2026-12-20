#!/usr/bin/env python3
"""OPS-51：IMAP 每日備份的 macOS 版（mac-mini）。Linux 現役版 imap-backup.py 不改、不經過本檔。

由一般帳號 chenkuichen 的 LaunchAgent 執行，不用 root、不用系統帳號；支援從
/Volumes/JCV-Projects/runtime/imap-backup/ 執行、讀取預設設定、雙卷 VolumeUUID 檢查與
check-config 唯讀預檢。同一把鎖從頭鎖到尾；各段都是同一個 UID。
- v1 一場 = run → collect → push（兩段）；v2 一場 = run → export → collect → push（三段，`exports` 必須在 `data` 之外，唯讀來源）。
- run：拒絕 root；核程式與設定只有本人可寫、時區、持鎖前先核鎖所在掛載卷、取鎖、核所有掛載卷
  VolumeUUID、發本輪 ID，再依序啟動各段。
- export（僅 v2）：sandbox-exec 禁網、只能寫 `exports`、讀不到金鑰／state／spool／data/state；
  只讀新增事件檔並核對 sha256 與憑證字樣，分批（64 MiB／20,000 檔）寫 `.pending-*` 後原子封成 `batch-*`。
- collect：sandbox-exec 禁網、只能寫 spool；全部驗過才把 .partial-<ID> 原子 no-clobber 封成 run-<ID>。
  任何一批失敗＝本輪收集失敗，不封、不推（跟 Linux「部分成功也推」不同）。
- push：原子領取本輪 ID 一次，只讀本輪封存包並重驗，核對 deploy_key 權限 0600 與 known_hosts 完整性，
  只推固定的 data/imap-daily（不 force），最後用遠端讀回的 commit 與每檔 blob 雜湊驗收，無變更也驗。
- audit：唯讀，核帳本 hash、既有匯出 manifest／receipt 與已匯出集合；v2 一併納入 `runs` 三項待匯出數；不寫游標、不匯出。
- check-config：唯讀預檢，檢查程式／設定權限、時區、雙卷 VolumeUUID、spool／state（v2 含 exports／data／ledger）、
  deploy_key 0600 與 known_hosts 完整性，不寫鎖也不觸發備份。

審查修正（OPS-51 R1 五項 major）：只推固定網址的唯一分支、不推 tag；每次推前核候選 commit 的 blob；
任何改寫前先保全未推提交與未提交內容（不行就停）；collect／push 只准由持鎖的當輪 run 觸發；
逾時停掉整個 process group，確認停了才放鎖，確認不了就標記並擋後續。
R2：clone 先過白名單可信檢查（全 scope 設定、無 replace／graft／shallow）才用，且 GIT_NO_REPLACE_OBJECTS；
工作樹差異由本程式逐檔算 blob 判斷（不靠 git status）；確認不了寫入者停止就持鎖等，標記先寫才送 go。

隔離界線：sandbox 只是同一 UID 底下的行程分段（防誤用、防意外連網），不是帳號級權限隔離；
同 UID 的任何行程仍能讀金鑰與來源。

單檔上限（OPS-51 裁決）：macOS 一律 64 MiB（低於 GitHub 100 MiB 硬上限），11/28 的 44,205,650 bytes
事件完整保留；批次總量 128 MiB、項目數 40000 與 Linux 相同。超界整輪失敗，不跳過、不截斷。
Linux imap-backup.py 仍是 16 MiB，不變。
"""
from datetime import date, datetime, timedelta
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
from urllib.parse import unquote
import uuid
from zoneinfo import ZoneInfo

BRANCH = 'data/imap-daily'
REMOTES = {'git@github.com:qw2811569/jcv-courses.git'}
FILES = ['status', 'latest', 'packet', 'release']
RELEASE = re.compile(r'202[0-9]{5}-[0-9]{4}-[a-f0-9]{8}')
BATCH = re.compile(r'batch-\d{8}T\d{6}\+0800-[a-f0-9]{8}')
EVENT = re.compile(r'(?:[a-z][a-z0-9-]*/){1,3}[a-f0-9]{64}\.json')
EVENT_FILE = re.compile(r'^[a-f0-9]{64}\.json$')
RUN = re.compile(r'\d{8}T\d{6}\+0800-[a-f0-9]{8}')
NAME = re.compile(r'[A-Za-z0-9_.+-]{1,200}')
# MAX_FILE 是 macOS 單檔上限（Linux 是 16 MiB）；collect 批次與項目數上限同 Linux。
MAX_FILE, MAX_BATCH, MAX_ENTRIES = 64 * 1024 * 1024, 128 * 1024 * 1024, 40000
EXPORT_BATCH_MAX_BYTES, EXPORT_BATCH_MAX_FILES = 64 * 1024 * 1024, 20000
EXPORT_MAX_BATCHES = 64
LARGE_FILE_THRESHOLD = 50_000_000
EXPORT_RETRY_LIMIT, EXPORT_RETRY_DELAY = 3, 60
LINUX_MAX_FILE = 16 * 1024 * 1024
CHUNK = 1024 * 1024
KEEP_SEALED = 2
PYTHON = '/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14'
GIT, SSH, SANDBOX, DISKUTIL = '/usr/bin/git', '/usr/bin/ssh', '/usr/bin/sandbox-exec', '/usr/sbin/diskutil'
SCHEMA, COLLECT_SCHEMA, RECEIPT_SCHEMA = ('jcv.imap-backup-macos/v1', 'jcv.imap-backup-macos-collect/v1',
                                          'jcv.imap-backup-macos-receipt/v1')
SCHEMA_V1 = SCHEMA
SCHEMA_V2 = 'jcv.imap-backup-macos/v2'
SCHEMAS = {SCHEMA_V1, SCHEMA_V2}
CONFIG_KEYS = {'schema', 'exports', 'data', 'ledger', 'mounts', 'spool', 'state', 'lock', 'key', 'knownHosts',
               'remote', 'dailyGate'}
V2_OPTIONAL_KEYS = {'exportRetryDelay'}
TIMEOUT = {'export': 30 * 60, 'collect': 45 * 60, 'push': 20 * 60}
KINDS = ('adoption', 'adoption-intent', 'adoption-link', 'prediction', 'reconciliation',
         'coverage', 'daily', 'failure', 'snapshot', 'outbox-completed', 'measurement')
AUXILIARY_DIRS = ('runs/ledger-adoptions', 'runs/ledger-failures')
MODULE_FAILURE_REL = 'runs/ledger-module-failure.json'
MODULE_FAILURE_PREFIX = 'runs/ledger-module-failure/'
# 與 imap-ledger/export-events.py 同一份 P4 憑證字樣規則（由 test_macos.py 釘住一致）。
POLICY_SOURCE_SHA256 = 'ced6e991d9d19880717db296b0ebf1ef310ddcd28b5458c9af7401ad520de276'
POLICY_PATTERN_SHA256 = '900cb5726cdeb5519c29bf1dce6d4011aed2a7030cf52edacb0f0af69beb1387'
UNSAFE = re.compile(r'''(?:api[_-]?key|(?:access[_-]?|refresh[_-]?|finmind[_-]?|host[_-]?)?token|private[_-]?key|credential|secret|password|passwd|authorization|cookie|金鑰|密碼|權杖|presenter[_-]?invite)|\.env(?:\b|\.)|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]+|AKIA[A-Z0-9]{16})|\bBearer\s+[A-Za-z0-9._-]+|(?:^|[\/\\])(?:\.ssh|\.aws|\.config\/gcloud)(?:[\/\\]|$)|(?:\/etc\/[^\s"']*(?:\.env|credential|secret)|\/[^\s"']*\.(?:pem|key|p12|pfx))|[A-Za-z]:\\[^\n]*(?:credential|\.ssh|\.env)''', re.I)
UNSAFE_ASCII = re.compile(UNSAFE.pattern, re.I | re.A)
QUOTED_STR = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"')
QUOTED_STR_S = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"', re.S)
WS_NORMALIZE = re.compile(r'[\s\ufeff]')
# 測試注入點；正式一律 True / 指向正式 runtime 目錄。
REQUIRE_DARWIN = True
DEFAULT_RUNTIME_DIR = Path('/Volumes/JCV-Projects/runtime/imap-backup')
DEFAULT_CONFIG = DEFAULT_RUNTIME_DIR / 'config.json'
VOLUMES_ROOT = Path('/Volumes')


def require(value, code):
    if not value:
        raise RuntimeError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def reason(error):
    text = str(error)
    return text if isinstance(error, RuntimeError) and re.fullmatch(r'[A-Za-z0-9_:.+/-]{1,200}', text) else type(error).__name__


def emit(value):
    print(json.dumps(value, ensure_ascii=False, sort_keys=True), flush=True)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'duplicate_json_key')
        result[key] = value
    return result


def darwin():
    return platform.system() == 'Darwin'


def rename_new(source, target):
    """同檔案系統原子改名，目標已存在就失敗（macOS renamex_np RENAME_EXCL；Linux renameat2 NOREPLACE）。"""
    libc = ctypes.CDLL(None, use_errno=True)
    if darwin():
        result = libc.renamex_np(os.fsencode(str(source)), os.fsencode(str(target)), 0x00000004)
    else:
        result = libc.renameat2(-100, os.fsencode(str(source)), -100, os.fsencode(str(target)), 1)
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(target))


def read_small(path, limit=MAX_FILE, dir_fd=None):
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode), 'not_regular_file')
        require(info.st_size <= limit, 'file_size_limit')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            raw = stream.read(limit + 1)
        require(len(raw) == info.st_size, 'source_changed')
        return raw
    finally:
        os.close(fd)


def write_new(path, raw):
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        view = memoryview(raw)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)


def write_replace(path, raw):
    temporary = path.with_name('.' + path.name + '.new')
    temporary.unlink(missing_ok=True)
    write_new(temporary, raw)
    os.replace(temporary, path)


def stream(fd, size, destination=None):
    """邊讀邊算 sha256，可同時寫到 destination；長度必須剛好等於 fstat 的 size。"""
    digest, count = hashlib.sha256(), 0
    out = None if destination is None else os.open(str(destination), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        while True:
            chunk = os.read(fd, CHUNK)
            if not chunk:
                break
            count += len(chunk)
            require(count <= size, 'source_changed')
            digest.update(chunk)
            if out is not None:
                view = memoryview(chunk)
                while view:
                    view = view[os.write(out, view):]
        require(count == size, 'source_changed')
        if out is not None:
            os.fsync(out)
    finally:
        if out is not None:
            os.close(out)
    return digest.hexdigest()


def file_sha(path):
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode), 'not_regular_file')
        return stream(fd, info.st_size), info.st_size
    finally:
        os.close(fd)


# ---- 設定 --------------------------------------------------------------------

# 路徑字元白名單：不含引號、反斜線、`%`、`~`、`,`、`#`、`=`，所以 shell 與 OpenSSH 的引號解析都不會改寫路徑。
PATH_CHARS = r'[A-Za-z0-9 ._/+@-]{2,400}'


def canonical(value, code):
    require(isinstance(value, str) and value.startswith('/') and os.path.normpath(value) == value
            and re.fullmatch(PATH_CHARS, value) and os.path.realpath(value) == value, code)
    return Path(value)


def ssh_file_option(name, path, code):
    """OPS-52：OpenSSH 會把 UserKnownHostsFile 的值依空白拆成多檔；包一層雙引號留給 OpenSSH，外層再由 shlex.quote 保護。"""
    path = str(path)
    require(path.startswith('/') and re.fullmatch(PATH_CHARS, path), code)
    return name + '="' + path + '"'


def inside(child, parent):
    return child == parent or parent in child.parents


def safe_token(text, limit=80):
    return re.sub(r'[^A-Za-z0-9_.-]', '_', str(text))[:limit] or 'invalid'


def is_v2(config):
    return config['schema'] == SCHEMA_V2


def load_config(path):
    config = json.loads(read_small(path, 64 * 1024), object_pairs_hook=unique)
    require(isinstance(config, dict) and config.get('schema') in SCHEMAS, 'config_schema')
    schema = config['schema']
    if schema == SCHEMA_V1:
        require(set(config) == CONFIG_KEYS, 'config_keys')
    else:
        require(CONFIG_KEYS <= set(config) <= (CONFIG_KEYS | V2_OPTIONAL_KEYS), 'config_keys')
        if 'exportRetryDelay' in config:
            delay = config['exportRetryDelay']
            require(type(delay) in (int, float) and 0 <= delay <= 300, 'config_export_retry_delay')
    for key in ['exports', 'data', 'ledger', 'spool', 'state', 'lock', 'key', 'knownHosts']:
        config[key] = canonical(config[key], 'config_path_' + key)
    require(config['dailyGate'] is None, 'daily_gate_not_supported_yet')
    require(config['remote'] in REMOTES, 'remote_not_allowed')
    require(isinstance(config['mounts'], list) and 1 <= len(config['mounts']) <= 4, 'config_mounts')
    for mount in config['mounts']:
        require(isinstance(mount, dict) and set(mount) == {'path', 'volumeUUID'}
                and re.fullmatch(r'[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}', str(mount['volumeUUID'])),
                'config_mounts')
        mount['path'] = canonical(mount['path'], 'config_path_mount')
    mount_paths = [m['path'] for m in config['mounts']]
    require(len(set(mount_paths)) == len(mount_paths), 'config_mounts')
    exports, data, ledger, spool, state = config['exports'], config['data'], config['ledger'], config['spool'], config['state']
    if schema == SCHEMA_V1:
        require(inside(exports, data) and inside(ledger, data), 'config_sources_outside_data')
    else:
        require(inside(ledger, data) and ledger != data, 'config_sources_outside_data')
        require(not inside(exports, data) and not inside(data, exports), 'config_exports_inside_data')
    pairs = [(spool, data), (state, data), (spool, state),
             (config['key'], data), (config['key'], spool), (config['key'], state),
             (config['knownHosts'], data), (config['knownHosts'], spool), (config['knownHosts'], state),
             (config['key'], config['knownHosts']),
             (config['lock'], data), (config['lock'], spool), (config['lock'], state),
             (config['lock'], config['key']), (config['lock'], config['knownHosts'])]
    if schema == SCHEMA_V2:
        pairs.extend([(exports, spool), (exports, state), (exports, config['key']),
                      (exports, config['knownHosts']), (exports, config['lock'])])
    for one, other in pairs:
        require(not inside(one, other) and not inside(other, one), 'config_paths_overlap')
    return config


# ---- 批次：串流快照與契約驗證 ----------------------------------------------

def stamp(info):
    return [info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def walk_batch(path, owner=None, destination=None, read=True):
    """不跟隨符號連結逐層開檔。回傳 rows{相對路徑: (sha, bytes)}、manifest/receipt 原文、目錄集合、版本章。

    owner 給定時核 0700/0600 與擁有者（來源批次）；destination 給定時同時串流複製。
    """
    rows, raws, directories, versions, total = {}, {}, set(), {}, 0

    def visit(parent, name, relative):
        nonlocal total
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            info = os.fstat(fd)
            directory = stat.S_ISDIR(info.st_mode)
            require(directory or stat.S_ISREG(info.st_mode), 'unexpected_file_type')
            if owner is not None:
                require(stat.S_IMODE(info.st_mode) == (0o700 if directory else 0o600), 'private_mode_required')
                require((info.st_uid, info.st_gid) == owner, 'export_owner_mismatch')
            versions[relative] = stamp(info)
            require(len(versions) <= MAX_ENTRIES, 'batch_entry_limit')
            if directory:
                if relative:
                    directories.add(relative)
                    if destination is not None and read:
                        os.mkdir(destination / relative, 0o700)
                for child in sorted(os.listdir(fd)):
                    require(NAME.fullmatch(child), 'unsafe_filename')
                    visit(fd, child, relative + '/' + child if relative else child)
                return
            total += info.st_size
            require(info.st_size <= MAX_FILE and total <= MAX_BATCH, 'batch_size_limit')
            if not read:
                return
            if relative in ('manifest.json', 'receipt.json'):
                with os.fdopen(fd, 'rb', closefd=False) as source:
                    raw = source.read(MAX_FILE + 1)
                require(len(raw) == info.st_size, 'source_changed')
                raws[relative] = raw
                rows[relative] = (sha(raw), len(raw))
                if destination is not None:
                    write_new(destination / relative, raw)
            else:
                target = None if destination is None else destination / relative
                rows[relative] = (stream(fd, info.st_size, target), info.st_size)
        finally:
            os.close(fd)
    if read:
        # 先只看 fstat 把大小、數量界線走一遍，超界在讀任何內容之前就拒。
        walk_batch(path, owner, read=False)
        if destination is not None:
            os.mkdir(destination, 0o700)
    visit(None, str(path), '')
    return rows, raws, directories, versions


def validate(rows, raws, directories):
    """跟 Linux imap-backup.validate 同一份契約，只是逐檔比的是串流算出的 (sha, bytes)。"""
    require({'manifest.json', 'receipt.json'} <= rows.keys() and raws.keys() == {'manifest.json', 'receipt.json'},
            'batch_incomplete')
    manifest = json.loads(raws['manifest.json'], object_pairs_hook=unique)
    require(manifest.get('schema') == 'imap.ledger-export/v1', 'manifest_schema')
    date.fromisoformat(manifest['date'])
    require(isinstance(manifest.get('files'), list), 'manifest_files')
    wanted, total = {'manifest.json', 'receipt.json'}, 0
    for row in manifest['files']:
        name, hashed, size = row.get('path'), row.get('sha256'), row.get('bytes')
        require(isinstance(name, str) and EVENT.fullmatch(name), 'manifest_path')
        require(re.fullmatch('[a-f0-9]{64}', hashed or '') and Path(name).stem == hashed, 'event_name_hash')
        path = 'events/' + name
        require(path not in wanted, 'manifest_duplicate_path')
        wanted.add(path)
        require(type(size) is int and rows.get(path) == (hashed, size), 'event_hash_or_bytes')
        total += size
    require(set(rows) == wanted, 'unexpected_files')
    needed = {'events'} | {str(p) for name in wanted for p in PurePosixPath(name).parents if str(p) != '.'}
    require(directories == needed, 'unexpected_directories')
    receipt = json.loads(raws['receipt.json'], object_pairs_hook=unique)
    require(receipt.get('manifestSha256') == sha(raws['manifest.json'])
            and receipt.get('eventCount') == len(manifest['files'])
            and receipt.get('bytes') == total and receipt.get('sourceStable') is True, 'producer_receipt_mismatch')
    return manifest


def tree_sha(rows):
    return sha(''.join(f'{rows[p][0]}  {rows[p][1]}  {p}\n' for p in sorted(rows)).encode())


# ---- run：root 編排 ----------------------------------------------------------

def volume_info(path):
    result = subprocess.run([DISKUTIL, 'info', '-plist', str(path)], capture_output=True, timeout=60)
    require(result.returncode == 0, 'mount_missing')
    return plistlib.loads(result.stdout)


def is_mount(path):
    return os.path.ismount(str(path))


def check_mount(mount):
    path = mount['path']
    require(path.is_dir() and not path.is_symlink() and is_mount(path), 'mount_missing')
    info = volume_info(path)
    require(info.get('MountPoint') == str(path), 'mount_missing')
    require(info.get('VolumeUUID') == mount['volumeUUID'], 'mount_identity_mismatch')


def matching_mount(path, mounts):
    candidates = mounts
    if path.is_relative_to(VOLUMES_ROOT):
        candidates = [m for m in mounts if m['path'] != VOLUMES_ROOT and m['path'].is_relative_to(VOLUMES_ROOT)]
    matches = [m for m in candidates if inside(path, m['path'])]
    return max(matches, key=lambda m: len(m['path'].parts)) if matches else None


def check_mounts(config, extra_paths=(), checked_mount=None):
    for mount in config['mounts']:
        if mount != checked_mount:
            check_mount(mount)
    paths = [config[key] for key in ('exports', 'data', 'ledger', 'spool', 'state', 'lock', 'key', 'knownHosts')]
    paths.extend(extra_paths)
    for path in paths:
        require(not path.is_relative_to(VOLUMES_ROOT) or matching_mount(path, config['mounts']) is not None,
                'path_not_on_checked_mount')


def taipei():
    return os.path.realpath('/etc/localtime').endswith('/zoneinfo/Asia/Taipei') and time.strftime('%z') == '+0800'


def trusted(path):
    info = os.lstat(path)
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o022,
            'program_or_config_not_private')


def check_deploy_key(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise RuntimeError('deploy_key_mode')
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o600,
            'deploy_key_mode')


def check_known_hosts(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise RuntimeError('known_hosts_invalid')
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o022,
            'known_hosts_invalid')
    try:
        text = read_small(path, 64 * 1024).decode('utf-8')
    except PermissionError:
        raise
    except (OSError, UnicodeDecodeError, RuntimeError):
        raise RuntimeError('known_hosts_invalid')
    entries = [line.strip() for line in text.splitlines()
               if line.strip() and not line.lstrip().startswith('#')]
    require(len(entries) >= 1 and all(len(entry.split()) >= 3 for entry in entries), 'known_hosts_invalid')
    return len(entries)


def quoted(path):
    return '"' + str(path) + '"'


def profile(kind, config, run_id=None):
    lines = ['(version 1)', '(allow default)', '(deny file-write*)']
    writable = [{'export': config['exports'], 'collect': config['spool'], 'push': config['state']}[kind]]
    if kind == 'export':
        lines.append('(deny network*)')
        lines.append(f'(deny file-read* (subpath {quoted(config["state"])}) (subpath {quoted(config["spool"])}) '
                     f'(literal {quoted(config["key"])}) (subpath {quoted(config["data"] / "state")}))')
    elif kind == 'collect':
        lines.append('(deny network*)')
        lines.append(f'(deny file-read* (subpath {quoted(config["state"])}) (literal {quoted(config["key"])}))')
    else:
        lines.append(f'(deny file-read* (subpath {quoted(config["data"])}) '
                     f'(subpath {quoted(config["exports"])}) (subpath {quoted(config["spool"])}))')
        if run_id is not None:
            # push 只看得到本輪封存包，舊包與半成品都讀不到。
            lines.append(f'(allow file-read* (subpath {quoted(config["spool"] / ("run-" + run_id))}))')
        if config['remote'].startswith('/'):
            writable.append(Path(config['remote']))   # 只有測試的本機 bare repo 會走到；正式 REMOTES 沒有路徑。
    lines.append('(allow file-write* ' + ' '.join(f'(subpath {quoted(p)})' for p in writable)
                 + ' (literal "/dev/null") (literal "/dev/dtracehelper"))')
    return '\n'.join(lines)


WAIT_STEP = 5


def group_alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def stop_group(proc, grace=10, hard=20):
    """子程序自成一個 process group；把整組（含 git、ssh 孫程序）停掉，確認全數結束才回 True。"""
    pgid = proc.pid
    for signal_number, wait in [(None, 0), (15, grace), (9, hard)]:
        proc.poll()
        if not group_alive(pgid):
            return True
        if signal_number is None:
            continue
        try:
            os.killpg(pgid, signal_number)
        except ProcessLookupError:
            return True
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            proc.poll()
            if not group_alive(pgid):
                return True
            time.sleep(0.2)
    proc.poll()
    return not group_alive(pgid)


def ensure_stopped(proc, kind):
    """確認整組停了才返回；停不了就一直持鎖等（每輪再送 KILL），絕不讓下一輪在寫入者還活著時開始。"""
    if stop_group(proc):
        return
    emit({'phase': 'writer_still_running', 'stage': kind, 'pgid': proc.pid, 'lock': 'held'})
    while True:
        time.sleep(WAIT_STEP)
        try:
            os.killpg(proc.pid, 9)
        except ProcessLookupError:
            pass
        proc.poll()
        if not group_alive(proc.pid):
            emit({'phase': 'writer_stopped', 'stage': kind, 'pgid': proc.pid})
            return


def active_path(config):
    return config['lock'].with_name(config['lock'].name + '.active')


def legacy_unsafe_path(config):
    """3246ca4 之前版本（ebc378a）確認不了寫入者停止時留下的標記。不知道寫入者是誰，永不自動清除。"""
    return config['lock'].with_name(config['lock'].name + '.unsafe')


def remove_own_marker(marker, expected):
    """只在標記內容確實是本輪剛寫的那份（含本輪 nonce）時才刪；讀不到、內容不同或刪不掉就留著繼續擋。"""
    try:
        current = json.loads(read_small(marker, 4096))
    except (OSError, ValueError, RuntimeError):
        return False
    if current not in expected:
        return False
    try:
        marker.unlink()
    except OSError:
        return False
    return True


def spawn(argv, env, timeout, marker, info):
    """回傳 (結束碼, stdout, stderr, 逾時, pgid)；返回時整個 process group 一定已經結束。

    順序：先寫「即將啟動」標記 → 啟動（子程序在讀到 go 之前不做任何事）→ 把 pgid 寫進標記
    → 送 go。任何一次標記寫不進去都不送 go，停掉整組再失敗。整組確認結束後才刪標記；
    run 若在中途被殺，標記留著，下一輪先確認那組已結束才開始。"""
    info = {**info, 'nonce': uuid.uuid4().hex}
    pending = {**info, 'pgid': None}
    write_replace(marker, (json.dumps(pending) + '\n').encode())
    proc = subprocess.Popen(argv, env=env, cwd='/', stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, start_new_session=True)
    try:
        write_replace(marker, (json.dumps({**info, 'pgid': proc.pid}) + '\n').encode())
    except OSError:
        # 子程序還在等 go、沒做任何事。先確認整組停了（停不了就持鎖一直等），
        # 再只刪「本輪、本 nonce」那份標記；刪不掉或內容不符就留著，下一輪繼續擋。
        ensure_stopped(proc, info.get('phase', 'child'))
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            pipe.close()
        cleared = remove_own_marker(marker, [pending, {**info, 'pgid': proc.pid}])
        emit({'phase': 'writer_marker_failed', 'pgid': proc.pid, 'groupStopped': True, 'markerCleared': cleared})
        raise RuntimeError('writer_marker_failed')
    timed = False
    try:
        out, err = proc.communicate(input=b'G', timeout=timeout)
    except subprocess.TimeoutExpired:
        timed, out, err = True, b'', b''
    ensure_stopped(proc, info.get('phase', 'child'))
    if timed:
        try:
            out, err = proc.communicate(timeout=5)
        except (subprocess.TimeoutExpired, ValueError):
            pass
    try:
        marker.unlink()
    except OSError:
        pass        # 留著也安全：下一輪會確認該組已結束再清掉
    decode = lambda raw: (raw or b'').decode('utf-8', 'replace')
    return (124 if timed else proc.returncode), decode(out), decode(err), timed, proc.pid


def gate_path(config):
    return config['lock'].with_name(config['lock'].name + '.gate')


def require_gate(config, run_id, phase):
    """collect／push 只准由持鎖中的 run 為本輪本階段啟動：鎖要被別人持有，閘門檔要指名本輪、本階段與父程序。"""
    try:
        fd = os.open(str(config['lock']), os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise RuntimeError('run_lock_not_held')
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
            raise RuntimeError('run_lock_not_held')
    finally:
        os.close(fd)
    try:
        gate = json.loads(read_small(gate_path(config), 4096), object_pairs_hook=unique)
    except FileNotFoundError:
        raise RuntimeError('run_gate_missing')
    require(gate.get('runId') == run_id and gate.get('phase') == phase and gate.get('pid') == os.getppid(),
            'run_gate_mismatch')
    return gate


def child(kind, config, config_path, run_id):
    argv = [PYTHON, '-IB', str(Path(__file__).resolve()), kind, '--config', str(config_path), '--run', run_id,
            '--await-go']
    if darwin():
        argv = [SANDBOX, '-p', profile(kind, config, run_id)] + argv
    home = {'export': config['exports'], 'collect': config['spool'], 'push': config['state']}[kind]
    env = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'LANG': 'C.UTF-8', 'HOME': str(home), 'TMPDIR': str(home),
           'TZ': 'Asia/Taipei'}
    code, out, err, timed, _ = spawn(argv, env, TIMEOUT[kind], active_path(config), {'phase': kind, 'runId': run_id})
    # 逾時可能只收到半行，下一筆狀態仍須從新行開始。
    if out:
        sys.stdout.write(out if out.endswith('\n') else out + '\n')
    sys.stderr.write(err[-4000:])
    if timed:
        return 124, kind + '_timeout', out
    last = {}
    for line in out.splitlines():
        try:
            last = json.loads(line)
        except ValueError:
            pass
    return code, (last.get('reasonCode') if isinstance(last, dict) else None) or 'unknown', out


def check_previous(config):
    """上一輪留下的寫入者標記：舊版 .unsafe 一律擋（不自動清）；.active 的 pgid 不明或那組還活著就不開始，
    確認已結束才清掉。"""
    require(not os.path.lexists(legacy_unsafe_path(config)), 'previous_writer_unconfirmed:legacy_unsafe_marker')
    path = active_path(config)
    if not path.exists():
        return
    try:
        marker = json.loads(read_small(path, 4096))
    except (OSError, ValueError, RuntimeError):
        raise RuntimeError('previous_writer_unconfirmed')
    pgid = marker.get('pgid') if isinstance(marker, dict) else None
    require(type(pgid) is int and pgid > 1 and not group_alive(pgid), 'previous_writer_unconfirmed')
    emit({'phase': 'previous_writer_stopped', 'pgid': pgid, 'runId': marker.get('runId')})
    path.unlink()


def parse_phase_line(output, phase):
    for line in reversed(output.splitlines()):
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if isinstance(payload, dict) and payload.get('phase') == phase:
            return payload
    return {}


def next_backup(started):
    # 固定本輪的截止點，避免第一次逾時或睡眠跨過排程後又多算一天。
    now = datetime.fromtimestamp(started, ZoneInfo('Asia/Taipei'))
    early = now.replace(hour=17, minute=5, second=0, microsecond=0)
    late = early.replace(hour=23, minute=20)
    return next(slot.timestamp() for slot in (early, late, early + timedelta(days=1)) if slot > now)


def retry_context(exports):
    try:
        free = round(shutil.disk_usage(exports).free / (1 << 30), 1)
    except OSError:
        free = None
    busy = []
    incomplete = False
    patterns = {
        'node --test': 'node( +[^ ]+)* +--test',
        'npm ci': 'npm +ci',
        'pytest': '(python[0-9.]* +(-m +)?([^ ]*/)?)?pytest',
        'bfs': 'bfs',
        'du': 'du',
    }
    for name, command in patterns.items():
        # pgrep 只比對，不取回命令列或 PID；探測失敗不影響備份。
        pattern = '^([^ ]*/)?' + command + '( |$)'
        try:
            probe = subprocess.run(['/usr/bin/pgrep', '-f', pattern], timeout=1,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            incomplete = True
            continue
        if probe.returncode == 0:
            busy.append(name)
        elif probe.returncode != 1:
            incomplete = True
    context = {'freeGiB': free, 'busy': busy}
    if incomplete:
        context['busyIncomplete'] = True
    return context


def run_export(config, config_path, deadline, result):
    run_id = result['runId']
    result['exportAttempts'] = 1
    code, why, out = child('export', config, config_path, run_id)
    if code == 124 and why == 'export_timeout':
        delay = config.get('exportRetryDelay', EXPORT_RETRY_DELAY)
        # 三段各預留完整 timeout，另留 2 分鐘給收尾（每組 TERM/KILL 及管線正常上限 35 秒）。
        latest = deadline - sum(TIMEOUT.values()) - 120

        def can_retry(wait):
            # spawn 已 ensure_stopped，但 unlink 可能失敗。只接受確定不存在。
            try:
                active_path(config).lstat()
            except FileNotFoundError:
                return time.time() + wait < latest
            except OSError:
                pass
            return False

        if can_retry(delay):
            time.sleep(delay)
            context = retry_context(config['exports'])
            if can_retry(0):
                result.update(exportAttempts=2, retryContext=context)
                code, why, out = child('export', config, config_path, run_id)
                if code == 124 and why == 'export_timeout':
                    why = 'export_timeout_after_retry'
    if code != 0:
        raise RuntimeError('export_failed:' + why)
    meta = parse_phase_line(out, 'export')
    require(meta.get('status') == 'EXPORTED' and meta.get('runId') == run_id
            and type(meta.get('pendingAfter')) is int and meta['pendingAfter'] == 0,
            'export_pending_remaining')
    return meta


def finish_run(config, result):
    # 狀態檔只留階段與錯誤碼，不收事件檔名、子程序輸出或整份推送結果。
    summary = {key: result.get(key) for key in ('status', 'reasonCode', 'runId', 'exportAttempts')}
    summary['finishedAt'] = datetime.now(ZoneInfo('Asia/Taipei')).isoformat(timespec='seconds')
    if is_v2(config):  # v1 的 RUN_OK 行只允許 status 和 runId。
        result['finishedAt'] = summary['finishedAt']
    if summary['reasonCode']:
        code = ':'.join(summary['reasonCode'].split(':')[:2])
        summary['reasonCode'] = code if re.fullmatch(r'[A-Za-z0-9_-]+(?::[A-Za-z0-9_-]+)?', code) else 'unknown'
    try:
        write_replace(config['state'] / 'last-run.json', (json.dumps(summary) + '\n').encode())
    except OSError:
        if is_v2(config):
            result['statusWriteFailed'] = True
        else:
            emit({'phase': 'status_write_failed', 'runId': result['runId']})
    emit(result)
    return 0 if result['status'] == 'RUN_OK' else 1


def check_run_dir(config, key):
    info = os.lstat(config[key])
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700, key + '_owner_or_mode')


def run(config_path):
    started = time.time()
    require(darwin() or not REQUIRE_DARWIN, 'macos_required')
    require(os.geteuid() != 0, 'root_refused')
    program = Path(__file__).resolve()
    trusted(program)
    trusted(config_path)
    config = load_config(config_path)
    require(taipei(), 'timezone_not_taipei')
    if config['lock'].is_relative_to(VOLUMES_ROOT):
        lock_mount = matching_mount(config['lock'], config['mounts'])
        require(lock_mount is not None, 'path_not_on_checked_mount')
        check_mount(lock_mount)
    config['lock'].parent.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(str(config['lock']), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('overlap_refused')
        # 先驗證 state 所在卷與目錄。無法安全寫入或未拿到鎖時不碰狀態檔。
        state_mount = None
        if config['state'].is_relative_to(VOLUMES_ROOT):
            state_mount = matching_mount(config['state'], config['mounts'])
            require(state_mount is not None, 'path_not_on_checked_mount')
            check_mount(state_mount)
        check_run_dir(config, 'state')
        run_id = time.strftime('%Y%m%dT%H%M%S%z') + '-' + uuid.uuid4().hex[:8]
        result = {'runId': run_id, 'status': 'RUN_OK'}
        try:
            # 中途被殺或本輪寫不進去時，不讓監看沿用上一輪原因。
            (config['state'] / 'last-run.json').unlink(missing_ok=True)
            check_previous(config)
            gate_path(config).unlink(missing_ok=True)
            check_mounts(config, extra_paths=(config_path, program), checked_mount=state_mount)
            check_run_dir(config, 'spool')
            if is_v2(config):
                check_run_dir(config, 'exports')
            emit({'phase': 'start', 'runId': run_id})
            try:
                result.update(run_stages(config, config_path, next_backup(started), result))
            finally:
                gate_path(config).unlink(missing_ok=True)
        except Exception as error:
            result.update(status='FAILED', reasonCode=reason(error))
        return finish_run(config, result)
    finally:
        os.close(fd)


def run_stages(config, config_path, deadline, result):
    run_id = result['runId']
    gate = {'runId': run_id, 'pid': os.getpid()}
    export_meta = None
    if is_v2(config):
        write_replace(gate_path(config), json.dumps({**gate, 'phase': 'export'}).encode())
        export_meta = run_export(config, config_path, deadline, result)
    write_replace(gate_path(config), json.dumps({**gate, 'phase': 'collect'}).encode())
    code, why, _ = child('collect', config, config_path, run_id)
    if code != 0:
        raise RuntimeError('collect_failed:' + why)
    sealed = config['spool'] / ('run-' + run_id) / 'collect.json'
    require(json.loads(read_small(sealed, 16 * 1024 * 1024)).get('runId') == run_id, 'collect_failed:not_sealed')
    # 當輪 collect 成功並封存，才把閘門切到 push。
    push_gate = {**gate, 'phase': 'push'}
    if export_meta is not None:
        push_gate['pendingAfter'] = export_meta['pendingAfter']
    write_replace(gate_path(config), json.dumps(push_gate).encode())
    code, why, out = child('push', config, config_path, run_id)
    if code != 0:
        raise RuntimeError('push_failed:' + why)
    require('remote verified ' in out and f'run {run_id}' in out, 'push_not_verified')
    if is_v2(config):
        push_meta = parse_phase_line(out, 'push')
        pending_after = push_meta.get('pendingAfter')
        require(type(pending_after) is int and pending_after == 0, 'export_pending_remaining')
        return {
            'newBatches': push_meta.get('newBatches', []),
            'newEvents': push_meta.get('newEvents', 0),
            'pendingAfter': pending_after,
            'largeFiles': push_meta.get('largeFiles', []),
        }
    return {}


# ---- export：唯讀來源，只讀新檔，分批原子封存到 exports --------------------

class RetryableExportError(RuntimeError):
    """來源忙碌（.writer）或變動，可重試。"""


def assert_nonsecret(raw):
    try:
        text = raw.decode('utf-8')
        parsed = json.loads(text)
    except (UnicodeDecodeError, ValueError):
        raise RuntimeError('source_invalid_json')
    seen = set()

    def visit(value):
        if isinstance(value, str):
            if value in seen:
                return
            seen.add(value)
            for _ in range(4):
                require(not UNSAFE.search(value) and not UNSAFE_ASCII.search(value), 'secret_pattern')
                spaced = WS_NORMALIZE.sub(' ', value)
                if spaced != value:
                    require(not UNSAFE_ASCII.search(spaced), 'secret_pattern')
                matches = QUOTED_STR.findall(value)
                if '\n' in value:
                    matches = matches + QUOTED_STR_S.findall(value)
                for token in dict.fromkeys(matches):
                    try:
                        decoded = json.loads(token)
                    except ValueError:
                        continue
                    visit(decoded)
                decoded = unquote(value)
                if decoded == value:
                    break
                value = decoded
        elif isinstance(value, dict):
            for key, child in value.items():
                visit(key)
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    try:
        visit(text)
        visit(parsed)
    finally:
        seen.clear()


def dir_version(path, required=False):
    try:
        meta = os.lstat(str(path))
    except FileNotFoundError:
        require(not required, 'source_directory_missing')
        return None
    require(stat.S_ISDIR(meta.st_mode), 'source_directory_type')
    return (meta.st_dev, meta.st_ino, meta.st_mtime_ns, meta.st_ctime_ns)


def source_file_version(path):
    meta = os.lstat(str(path))
    require(stat.S_ISREG(meta.st_mode), 'source_not_regular')
    require(meta.st_size > 0, 'source_empty_file:' + safe_token(path.name))
    require(meta.st_size <= MAX_FILE, 'file_size_limit:' + safe_token(path.name))
    return (meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns)


def dot_entry_stamp(path):
    try:
        meta = os.lstat(str(path))
    except FileNotFoundError:
        raise RetryableExportError('source_changed_retry_after_writer')
    require(stat.S_ISREG(meta.st_mode), 'source_not_regular')
    return (meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns)


def snapshot_sources(ledger, data):
    """列出並 stat 全部來源（prediction-ledger 與 runs 三項）；不可刪改 .writer。"""
    if os.path.lexists(str(ledger / '.writer')):
        raise RetryableExportError('ledger_busy')
    dir_version(data, required=True)
    ledger_ver = dir_version(ledger, required=True)
    runs_ver = dir_version(data / 'runs', required=False)
    dir_stamps = {'ledger': ledger_ver, 'runs': runs_ver}
    dot_stamps, ledger_files, aux_files = {}, {}, {}

    try:
        ledger_entries = sorted(os.listdir(str(ledger)))
    except FileNotFoundError:
        raise RetryableExportError('source_changed_retry_after_writer')
    for name in ledger_entries:
        if name == '.writer':
            raise RetryableExportError('ledger_busy')
        require(not name.startswith('.env'), 'secret_filename')
        entry_path = ledger / name
        if name.startswith('.'):
            try:
                meta = os.lstat(str(entry_path))
            except FileNotFoundError:
                raise RetryableExportError('source_changed_retry_after_writer')
            if stat.S_ISDIR(meta.st_mode):
                raise RuntimeError('unknown_ledger_dir:' + safe_token(name))
            require(stat.S_ISREG(meta.st_mode), 'source_not_regular')
            dot_stamps['ledger/' + name] = (meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns)
            continue
        if name not in KINDS:
            try:
                meta = os.lstat(str(entry_path))
            except FileNotFoundError:
                raise RetryableExportError('source_changed_retry_after_writer')
            if stat.S_ISDIR(meta.st_mode):
                raise RuntimeError('unknown_ledger_dir:' + safe_token(name))
            if stat.S_ISLNK(meta.st_mode):
                raise RuntimeError('source_not_regular')
            raise RuntimeError('unexpected_source_name:' + safe_token(name))
        dir_stamps['ledger/' + name] = dir_version(entry_path, required=True)
        try:
            children = sorted(os.listdir(str(entry_path)))
        except FileNotFoundError:
            raise RetryableExportError('source_changed_retry_after_writer')
        for child in children:
            require(not child.startswith('.env'), 'secret_filename')
            child_path = entry_path / child
            if child.startswith('.'):
                dot_stamps[f'{name}/{child}'] = dot_entry_stamp(child_path)
                continue
            require(EVENT_FILE.fullmatch(child), 'unexpected_source_name:' + safe_token(child))
            try:
                f_stamp = source_file_version(child_path)
            except FileNotFoundError:
                raise RetryableExportError('source_changed_retry_after_writer')
            ledger_files[f'{name}/{child}'] = (child_path, f_stamp)

    for prefix in AUXILIARY_DIRS:
        directory = data / prefix
        d_ver = dir_version(directory, required=False)
        dir_stamps[prefix] = d_ver
        if d_ver is None:
            continue
        try:
            children = sorted(os.listdir(str(directory)))
        except FileNotFoundError:
            raise RetryableExportError('source_changed_retry_after_writer')
        for child in children:
            require(not child.startswith('.env'), 'secret_filename')
            child_path = directory / child
            if child.startswith('.'):
                dot_stamps[f'{prefix}/{child}'] = dot_entry_stamp(child_path)
                continue
            require(EVENT_FILE.fullmatch(child), 'unexpected_source_name:' + safe_token(child))
            try:
                f_stamp = source_file_version(child_path)
            except FileNotFoundError:
                raise RetryableExportError('source_changed_retry_after_writer')
            aux_files[f'{prefix}/{child}'] = (prefix, child_path, f_stamp)

    mod_path = data / MODULE_FAILURE_REL
    module_entry = None
    if os.path.lexists(str(mod_path)):
        try:
            module_entry = (mod_path, source_file_version(mod_path))
        except FileNotFoundError:
            raise RetryableExportError('source_changed_retry_after_writer')

    if os.path.lexists(str(ledger / '.writer')):
        raise RetryableExportError('ledger_busy')

    fingerprint = (
        tuple(sorted(dir_stamps.items())),
        tuple(sorted(dot_stamps.items())),
        tuple((k, v[1]) for k, v in sorted(ledger_files.items())),
        tuple((k, v[2]) for k, v in sorted(aux_files.items())),
        None if module_entry is None else module_entry[1],
    )
    return {'ledger': ledger_files, 'aux': aux_files, 'module': module_entry}, fingerprint


def load_existing_exports(exports, owner):
    """既有批次只核 manifest 與 receipt 的雜湊，不重讀 events/ 內文。"""
    done = {}
    for name in sorted(os.listdir(str(exports))):
        if not name.startswith('batch-'):
            continue
        require(BATCH.fullmatch(name), 'invalid_batch_name:' + safe_token(name))
        batch = exports / name
        b_info = os.lstat(str(batch))
        require(stat.S_ISDIR(b_info.st_mode), 'previous_batch_type')
        require(stat.S_IMODE(b_info.st_mode) == 0o700, 'private_mode_required')
        require((b_info.st_uid, b_info.st_gid) == owner, 'export_owner_mismatch')
        try:
            manifest_raw = read_owned_small(batch / 'manifest.json', owner)
            receipt_raw = read_owned_small(batch / 'receipt.json', owner)
            manifest = json.loads(manifest_raw, object_pairs_hook=unique)
            receipt = json.loads(receipt_raw, object_pairs_hook=unique)
            require(isinstance(manifest, dict) and manifest.get('schema') == 'imap.ledger-export/v1', 'previous_manifest_drift')
            date.fromisoformat(manifest['date'])
            require(isinstance(manifest.get('files'), list), 'previous_manifest_drift')
            require(isinstance(receipt, dict)
                    and receipt.get('manifestSha256') == sha(manifest_raw)
                    and receipt.get('eventCount') == len(manifest['files'])
                    and receipt.get('sourceStable') is True,
                    'previous_manifest_drift')
            total = 0
            for row in manifest['files']:
                require(isinstance(row, dict), 'previous_manifest_drift')
                rel, hashed, size = row.get('path'), row.get('sha256'), row.get('bytes')
                require(isinstance(rel, str) and EVENT.fullmatch(rel), 'previous_manifest_drift')
                require(re.fullmatch(r'[a-f0-9]{64}', hashed or '') and Path(rel).stem == hashed, 'previous_manifest_drift')
                require(type(size) is int and 0 <= size <= MAX_FILE, 'previous_manifest_drift')
                require(rel not in done, 'exported_twice:' + rel)
                done[rel] = row
                total += size
            require(receipt.get('bytes') == total, 'previous_manifest_drift')
        except RuntimeError as err:
            if str(err).startswith(('exported_twice:', 'private_mode_required', 'export_owner_mismatch', 'not_regular_file')):
                raise
            raise RuntimeError('previous_manifest_drift')
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise RuntimeError('previous_manifest_drift')
    return done


def read_owned_small(path, owner, limit=MAX_FILE):
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode), 'not_regular_file')
        require(stat.S_IMODE(info.st_mode) == 0o600, 'private_mode_required')
        require((info.st_uid, info.st_gid) == owner, 'export_owner_mismatch')
        require(info.st_size <= limit, 'file_size_limit')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            raw = stream.read(limit + 1)
        require(len(raw) == info.st_size, 'source_changed')
        return raw
    finally:
        os.close(fd)


def read_runs_targets(snap):
    """runs 三項檔案少又小，每場都讀內容以內容 sha256 決定目標路徑。"""
    aux_targets, aux_by_source, module_target = {}, {}, None
    for source_rel, (prefix, path, f_stamp) in sorted(snap['aux'].items()):
        try:
            raw = read_small(path, MAX_FILE)
            require(source_file_version(path) == f_stamp, 'source_changed')
        except (FileNotFoundError, RuntimeError) as err:
            if isinstance(err, FileNotFoundError) or str(err) == 'source_changed':
                raise RetryableExportError('source_changed_retry_after_writer')
            raise
        hashed = sha(raw)
        if prefix == 'runs/ledger-failures':
            require(path.stem == hashed, 'source_hash_mismatch')
        target = f'{prefix}/{hashed}.json'
        row = {'path': target, 'sha256': hashed, 'bytes': len(raw), 'sourcePath': source_rel}
        if target in aux_targets:
            require(aux_targets[target][0]['sha256'] == hashed, 'source_collision')
        aux_targets[target] = (row, path, f_stamp, raw)
        aux_by_source[source_rel] = hashed
    if snap['module'] is not None:
        mod_path, mod_stamp = snap['module']
        try:
            raw = read_small(mod_path, MAX_FILE)
            require(source_file_version(mod_path) == mod_stamp, 'source_changed')
        except (FileNotFoundError, RuntimeError) as err:
            if isinstance(err, FileNotFoundError) or str(err) == 'source_changed':
                raise RetryableExportError('source_changed_retry_after_writer')
            raise
        hashed = sha(raw)
        target = MODULE_FAILURE_PREFIX + hashed + '.json'
        row = {'path': target, 'sha256': hashed, 'bytes': len(raw), 'sourcePath': MODULE_FAILURE_REL}
        module_target = (target, row, mod_path, mod_stamp, raw)
    return aux_targets, aux_by_source, module_target


def verify_exported_still_present(done, snap, aux_targets, aux_by_source):
    for rel, row in done.items():
        if row.get('sourcePath') == MODULE_FAILURE_REL and rel.startswith(MODULE_FAILURE_PREFIX):
            continue
        if 'sourcePath' in row:
            require(rel in aux_targets and aux_by_source.get(row['sourcePath']) == row['sha256'],
                    'source_event_disappeared')
        else:
            require(rel in snap['ledger'], 'source_event_disappeared')


def count_pending_sources(ledger, data, exported_paths):
    """計算匯出後仍未在既有批次裡的所有來源目標數（prediction-ledger + runs 三項）。"""
    snap, _ = snapshot_sources(ledger, data)
    aux_targets, _, module_target = read_runs_targets(snap)
    pending = {rel for rel in snap['ledger'] if rel not in exported_paths}
    pending.update(target for target in aux_targets if target not in exported_paths)
    if module_target is not None and module_target[0] not in exported_paths:
        pending.add(module_target[0])
    return len(pending)


def clean_pending_exports(exports):
    for item in sorted(exports.iterdir()):
        if not item.name.startswith('.pending-'):
            continue
        info = os.lstat(str(item))
        if stat.S_ISDIR(info.st_mode):
            shutil.rmtree(item)
        else:
            item.unlink()


def export_stage(config, run_id):
    require(RUN.fullmatch(run_id), 'bad_run_id')
    require(is_v2(config), 'export_requires_v2')
    require_gate(config, run_id, 'export')
    exports, ledger, data = config['exports'], config['ledger'], config['data']
    root = os.lstat(str(exports))
    require(stat.S_ISDIR(root.st_mode) and root.st_uid == os.geteuid()
            and stat.S_IMODE(root.st_mode) == 0o700, 'exports_owner_or_mode')
    owner = (root.st_uid, root.st_gid)
    clean_pending_exports(exports)
    done = load_existing_exports(exports, owner)
    retry_delay = EXPORT_RETRY_DELAY if 'exportRetryDelay' not in config else config['exportRetryDelay']

    created_batches, new_events, large_files = [], 0, []
    planned_targets = None
    while True:
        if planned_targets is not None and not (planned_targets - set(done)):
            break
        sealed_batch = False
        for attempt in range(EXPORT_RETRY_LIMIT + 1):
            if attempt > 0 and retry_delay > 0:
                time.sleep(retry_delay)
            try:
                before_snap, before_fp = snapshot_sources(ledger, data)
                aux_targets, aux_by_source, module_target = read_runs_targets(before_snap)
                verify_exported_still_present(done, before_snap, aux_targets, aux_by_source)

                candidates = []
                for rel, (path, f_stamp) in sorted(before_snap['ledger'].items()):
                    if rel not in done and (planned_targets is None or rel in planned_targets):
                        candidates.append(('ledger', rel, path, f_stamp, None, None))
                for target, (row, path, f_stamp, raw) in sorted(aux_targets.items()):
                    if target not in done and (planned_targets is None or target in planned_targets):
                        candidates.append(('runs', target, path, f_stamp, row, raw))
                if module_target is not None:
                    target, row, path, f_stamp, raw = module_target
                    if target not in done and (planned_targets is None or target in planned_targets):
                        candidates.append(('runs', target, path, f_stamp, row, raw))
                candidates.sort(key=lambda item: item[1])

                if not candidates:
                    if planned_targets is not None:
                        for remaining in sorted(planned_targets - set(done)):
                            if not remaining.startswith(MODULE_FAILURE_PREFIX):
                                raise RuntimeError('source_event_disappeared')
                    _, after_fp = snapshot_sources(ledger, data)
                    if after_fp != before_fp:
                        raise RetryableExportError('source_changed_retry_after_writer')
                    sealed_batch = False
                    break

                require(len(created_batches) < EXPORT_MAX_BATCHES, 'export_batch_limit_exceeded')
                batch_planned = {item[1] for item in candidates} if planned_targets is None else planned_targets

                batch_items, batch_bytes = [], 0
                for item in candidates:
                    item_size = item[3][2]
                    if batch_items and (batch_bytes + item_size > EXPORT_BATCH_MAX_BYTES
                                        or len(batch_items) >= EXPORT_BATCH_MAX_FILES):
                        break
                    batch_items.append(item)
                    batch_bytes += item_size

                pending = exports / ('.pending-' + uuid.uuid4().hex)
                pending.mkdir(mode=0o700)
                batch_rows, batch_large = [], []
                try:
                    (pending / 'events').mkdir(mode=0o700)
                    for kind, target, path, f_stamp, pre_row, pre_raw in batch_items:
                        if kind == 'ledger':
                            try:
                                raw = read_small(path, MAX_FILE)
                                require(source_file_version(path) == f_stamp, 'source_changed')
                            except (FileNotFoundError, RuntimeError) as err:
                                if isinstance(err, FileNotFoundError) or str(err) == 'source_changed':
                                    raise RetryableExportError('source_changed_retry_after_writer')
                                raise
                            hashed = sha(raw)
                            require(path.stem == hashed, 'source_hash_mismatch')
                            row = {'path': target, 'sha256': hashed, 'bytes': len(raw)}
                        else:
                            try:
                                require(source_file_version(path) == f_stamp, 'source_changed')
                            except (FileNotFoundError, RuntimeError) as err:
                                if isinstance(err, FileNotFoundError) or str(err) == 'source_changed':
                                    raise RetryableExportError('source_changed_retry_after_writer')
                                raise
                            raw = pre_raw
                            row = pre_row
                            hashed = row['sha256']
                        assert_nonsecret(raw)
                        if len(raw) > LARGE_FILE_THRESHOLD:
                            batch_large.append({'path': target, 'bytes': len(raw)})
                        dest = pending / 'events' / target
                        dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                        write_new(dest, raw)
                        require(file_sha(dest) == (hashed, len(raw)), 'copy_hash')
                        batch_rows.append(row)

                    _, after_fp = snapshot_sources(ledger, data)
                    if after_fp != before_fp:
                        raise RetryableExportError('source_changed_retry_after_writer')

                    now = datetime.now(ZoneInfo('Asia/Taipei'))
                    manifest_raw = (json.dumps({'schema': 'imap.ledger-export/v1',
                                                'date': now.date().isoformat(),
                                                'files': batch_rows},
                                               ensure_ascii=False, indent=2) + '\n').encode()
                    write_new(pending / 'manifest.json', manifest_raw)
                    receipt = {
                        'status': 'EXPORTED_PENDING_P4_GITHUB_READBACK',
                        'at': now.isoformat(),
                        'invocationID': run_id,
                        'eventCount': len(batch_rows),
                        'bytes': sum(r['bytes'] for r in batch_rows),
                        'manifestSha256': sha(manifest_raw),
                        'sourceStable': True,
                        'backupSuccessful': False,
                        'externalCalls': 0,
                    }
                    write_new(pending / 'receipt.json', (json.dumps(receipt, indent=2) + '\n').encode())
                    os.chmod(pending, 0o700)
                    final = exports / ('batch-' + now.strftime('%Y%m%dT%H%M%S%z') + '-' + uuid.uuid4().hex[:8])
                    rename_new(pending, final)
                except BaseException:
                    shutil.rmtree(pending, ignore_errors=True)
                    raise

                for row in batch_rows:
                    done[row['path']] = row
                planned_targets = batch_planned
                created_batches.append(final.name)
                new_events += len(batch_rows)
                large_files.extend(batch_large)
                sealed_batch = True
                break
            except RetryableExportError as err:
                if attempt == EXPORT_RETRY_LIMIT:
                    raise RuntimeError(str(err))
        if not sealed_batch:
            break

    pending_after = None
    for attempt in range(EXPORT_RETRY_LIMIT + 1):
        if attempt > 0 and retry_delay > 0:
            time.sleep(retry_delay)
        try:
            pending_after = count_pending_sources(ledger, data, set(done))
            break
        except RetryableExportError as err:
            if attempt == EXPORT_RETRY_LIMIT:
                raise RuntimeError(str(err))
    emit({
        'phase': 'export',
        'status': 'EXPORTED' if pending_after == 0 else 'PENDING_REMAINING',
        'runId': run_id,
        'newBatches': created_batches,
        'newEvents': new_events,
        'pendingAfter': pending_after,
        'largeFiles': large_files,
    })
    require(pending_after == 0, 'export_pending_remaining')
    return 0


# ---- collect：收集帳號，無網路，只寫 spool -----------------------------------

def package_index(package, run_id):
    for directory in (package, package / 'ledger'):
        require(stat.S_ISDIR(os.lstat(directory).st_mode), 'package_missing')
    summary = json.loads(read_small(package / 'collect.json', 16 * 1024 * 1024), object_pairs_hook=unique)
    require(summary.get('schema') == COLLECT_SCHEMA and summary.get('runId') == run_id, 'stale_or_foreign_package')
    require(summary.get('daily') is None and summary.get('dailyMode') == 'disabled', 'collect_schema')
    names = [b['batch'] for b in summary['ledger']]
    require(names == sorted(set(names)) and all(BATCH.fullmatch(n) for n in names), 'collect_schema')
    require(sorted(os.listdir(package)) == ['collect.json', 'ledger'], 'package_unexpected_entries')
    require(sorted(os.listdir(package / 'ledger')) == names, 'package_unexpected_entries')
    return summary


def previous_batches(spool):
    """只把最新封存當候選。舊格式沒有來源 mtime 摘要，升級首輪完整複製。"""
    latest = max((p for p in spool.iterdir() if p.name.startswith('run-')), default=None)
    if latest is None or not RUN.fullmatch(latest.name[4:]):
        return {}
    try:
        ledger = package_index(latest, latest.name[4:])['ledger']
        for row in ledger:
            for key in ('treeSha256', 'manifestSha256', 'sourceMetadataSha256'):
                require(re.fullmatch('[0-9a-f]{64}', row[key]), 'collect_schema')
        return {row['batch']: (latest / 'ledger' / row['batch'], row) for row in ledger}
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def clone_batch(source, target):
    clone = getattr(ctypes.CDLL(None, use_errno=True), 'clonefile', None) if darwin() else None
    if clone is None:
        raise OSError('clonefile unavailable')
    # CLONE_NOFOLLOW_ANY：連中間路徑也不跟隨符號連結。
    if clone(os.fsencode(source), os.fsencode(target), 0x0008) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


class BadSeal(Exception):
    """上一份封存損壞，本輪全部改從來源複製。"""


def clone_verified(previous, target, rows, directories, owner):
    try:
        # 先擋連結、非一般檔、超界與錯誤權限，再讓核心遞迴 clone。
        walk_batch(previous, owner, read=False)
        try:
            clone_batch(previous, target)
        except OSError:
            if os.path.lexists(target):
                shutil.rmtree(target)
            return False
        cloned, _, dirs, _ = walk_batch(target, owner)
        # 直接比完整的 path → (sha256, bytes) 與目錄集合，包含 manifest、receipt。
        require(cloned == rows and dirs == directories, 'clone_changed')
        return True
    except (OSError, RuntimeError) as error:
        raise BadSeal from error


def collect_batch(source, target, owner, previous, spool_owner):
    rows, raws, directories, before = walk_batch(source, owner, None if previous else target)
    validate(rows, raws, directories)
    # stamp 的 size、mtime_ns；不要拿封存檔案的寫入時間當來源時間。
    metadata = [(path, before[path][5], before[path][6]) for path in sorted(rows)]
    row = {'batch': source.name, 'files': len(rows), 'bytes': sum(r[1] for r in rows.values()),
           'treeSha256': tree_sha(rows), 'manifestSha256': rows['manifest.json'][0],
           'sourceMetadataSha256': sha(json.dumps(metadata).encode())}
    mode, fallback = 'copy', False
    if previous:
        path, saved = previous
        if all(saved.get(key) == value for key, value in row.items()):
            if clone_verified(path, target, rows, directories, spool_owner):
                mode = 'clone'
            else:
                fallback = True
        if mode == 'copy':
            copied, _, dirs, versions = walk_batch(source, owner, target)
            require(versions == before and copied == rows and dirs == directories, 'source_changed')
    require(before == walk_batch(source, owner, read=False)[3], 'source_changed')
    return dict(row, mode=mode), fallback


def collect(config, run_id):
    require(RUN.fullmatch(run_id), 'bad_run_id')
    require_gate(config, run_id, 'collect')
    spool = config['spool']
    info = os.lstat(spool)
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700,
            'spool_owner_or_mode')
    for old in spool.iterdir():
        if old.name.startswith('.partial-'):
            shutil.rmtree(old)
    partial = spool / ('.partial-' + run_id)
    os.mkdir(partial, 0o700)
    try:
        summary = {'schema': COLLECT_SCHEMA, 'runId': run_id, 'at': datetime.now().astimezone().isoformat(),
                   'daily': None, 'dailyMode': 'disabled', 'ledger': [], 'skipped': []}
        exports = config['exports']
        root = os.lstat(exports)
        require(stat.S_ISDIR(root.st_mode) and stat.S_IMODE(root.st_mode) == 0o700, 'export_root_permissions')
        owner = (root.st_uid, root.st_gid)
        names = []
        for name in sorted(os.listdir(exports)):
            if not name.startswith('batch-'):
                if name.startswith(('.pending-', '.partial-')):
                    summary['skipped'].append(name)
                continue
            require(BATCH.fullmatch(name), 'invalid_batch_name:' + name[:80])
            names.append(name)
        previous = previous_batches(spool)
        ledger = partial / 'ledger'
        fallbacks = 0
        for candidates in (previous, {}):
            os.mkdir(ledger, 0o700)
            try:
                for name in names:
                    row, fallback = collect_batch(exports / name, ledger / name, owner, candidates.get(name),
                                                  (info.st_uid, info.st_gid))
                    summary['ledger'].append(row)
                    fallbacks += int(fallback)
                break
            except BadSeal:
                fallbacks += 1
                shutil.rmtree(ledger)
                summary['ledger'].clear()
            except (RuntimeError, OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                raise RuntimeError(reason(error) + ':' + name)
        write_new(partial / 'collect.json', (json.dumps(summary, indent=2) + '\n').encode())
        os.chmod(partial, 0o700)
        rename_new(partial, spool / ('run-' + run_id))
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    sealed = sorted(p for p in spool.iterdir() if p.name.startswith('run-') and p.name != 'run-' + run_id)
    for old in sealed[:max(0, len(sealed) - (KEEP_SEALED - 1))]:
        shutil.rmtree(old)
    copied = [row for row in summary['ledger'] if row['mode'] == 'copy']
    emit({'phase': 'collect', 'status': 'SEALED', 'runId': run_id, 'batches': len(summary['ledger']),
          'clonedBatches': len(summary['ledger']) - len(copied), 'copiedBatches': len(copied),
          'copiedBytes': sum(b['bytes'] for b in copied), 'cloneFallback': fallbacks,
          'bytes': sum(b['bytes'] for b in summary['ledger']), 'skipped': summary['skipped'], 'dailyMode': 'disabled'})
    return 0


# ---- push：推送帳號，讀不到來源，只推固定分支 --------------------------------

class Retired(RuntimeError):
    """本機 clone 已改名留存（未推 commit 仍在）；本輪中止，下一輪重新 clone。"""


# 可信 clone 的設定白名單：Git 實際載入的每一筆設定（不分檔案、不分 scope）都必須在這裡、值也要相符。
# 其餘任何鍵、任何 worktree／include 來源、replace／graft／alternates／shallow 都視為不可信：整份改名留存、不用它。
def trusted_keys(url):
    return {'core.repositoryformatversion': {'0'}, 'core.filemode': {'true', 'false'}, 'core.bare': {'false'},
            'core.logallrefupdates': {'true'}, 'core.ignorecase': {'true', 'false'},
            'core.precomposeunicode': {'true', 'false'}, 'remote.origin.url': {url},
            'remote.origin.fetch': {f'+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}'},
            'remote.origin.tagopt': {'--no-tags'}, f'branch.{BRANCH}.remote': {'origin'},
            f'branch.{BRANCH}.merge': {f'refs/heads/{BRANCH}'}}


UNTRUSTED_FILES = ['config.worktree', 'commondir', 'objects/info/alternates', 'objects/info/http-alternates',
                   'info/grafts', 'shallow', 'worktrees']
ATTRIBUTES = '* -merge -text -filter -ident -eol -working-tree-encoding\n'
PRESERVE = 'refs/jcv-preserve/'


class Pusher:
    def __init__(self, config, run_id):
        self.config, self.state, self.url, self.run_id = config, config['state'], config['remote'], run_id
        self.preserved, self.integrations, self.known_before_push = [], 0, set()
        known = ssh_file_option('UserKnownHostsFile', config['knownHosts'], 'config_path_knownHosts')
        require(re.fullmatch(PATH_CHARS, str(config['key'])), 'config_path_key')
        ssh = [SSH, '-F', '/dev/null', '-i', str(config['key'])]
        for option in ['BatchMode=yes', 'IdentitiesOnly=yes', 'IdentityAgent=none', 'StrictHostKeyChecking=yes',
                       'ConnectTimeout=15', 'GlobalKnownHostsFile=/dev/null', known,
                       'ClearAllForwardings=yes', 'UpdateHostKeys=no']:
            ssh += ['-o', option]
        self.env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.state), 'LANG': 'C.UTF-8', 'GIT_CONFIG_GLOBAL': '/dev/null',
                    'GIT_CONFIG_NOSYSTEM': '1', 'GIT_TERMINAL_PROMPT': '0', 'GIT_SSH_COMMAND': ' '.join(shlex.quote(part) for part in ssh),
                    'TMPDIR': str(self.state), 'GIT_NO_REPLACE_OBJECTS': '1'}

    def git(self, *args, cwd=None, codes=(0,), binary=False):
        result = subprocess.run([GIT, '-c', 'core.hooksPath=/dev/null', '-c', 'gc.autoDetach=false',
                                 '-c', 'commit.gpgSign=false', '-c', 'user.name=jcv-imap-backup',
                                 '-c', 'user.email=jcv-imap-backup@jcv-dev.invalid', '-c', 'core.autocrlf=false',
                                 '-c', 'core.safecrlf=false', '-c', 'push.followTags=false', '-c', 'tag.gpgSign=false',
                                 *args],
                                cwd=cwd, env=self.env, capture_output=True, text=not binary, timeout=300)
        if result.returncode not in codes:
            error = result.stderr if not binary else result.stderr.decode(errors='replace')
            sys.stderr.write((error.strip().splitlines() or [''])[-1][:300] + '\n')
            name = next((a for a in args if not a.startswith('-')), 'git')
            raise RuntimeError('git_' + re.sub('[^a-z]', '', name) + '_failed')
        return result

    def retire(self, repo):
        name = self.state / ('repo.retired-' + time.strftime('%Y%m%dT%H%M%S'))
        while name.exists():
            name = name.with_name(name.name + 'x')
        os.rename(repo, name)

    def trust(self, repo):
        """只讀設定、不執行任何會跑外部程式的 Git 指令；不可信就回原因字串。"""
        git_dir = repo / '.git'
        if git_dir.is_symlink() or not git_dir.is_dir():
            return 'gitdir_not_directory'
        for name in UNTRUSTED_FILES:
            if os.path.lexists(git_dir / name):
                return 'untrusted_file:' + name.replace('/', '.')
        replace = git_dir / 'refs/replace'
        if replace.exists() and any(replace.rglob('*')):
            return 'replace_refs'
        try:
            packed = (git_dir / 'packed-refs').read_bytes() if (git_dir / 'packed-refs').exists() else b''
            listing = self.git('config', '--list', '--show-scope', '-z', cwd=repo, binary=True).stdout
        except (OSError, RuntimeError):
            return 'config_unreadable'
        if b' refs/replace/' in packed:
            return 'replace_refs'
        allowed, seen = trusted_keys(self.url), set()
        fields = listing.split(b'\0')
        for scope, entry in zip(fields[0::2], fields[1::2]):
            scope, (key, _, value) = scope.decode(), entry.decode().partition('\n')
            if scope == 'command':
                continue
            if scope != 'local' or key not in allowed or value not in allowed[key] or key in seen:
                return 'config:' + scope + ':' + re.sub(r'[^a-z0-9_.-]', '_', key.lower())[:60]
            seen.add(key)
        if seen < {'remote.origin.url', 'remote.origin.fetch'}:
            return 'config_incomplete'
        return None

    def preserve(self, repo):
        """reset／clean／rebase 之前先保全。工作樹與 index 是否等於 HEAD 由本程式逐檔算 blob 判斷，
        不依賴 git status（assume-unchanged／skip-worktree 等旗標影響不了）；只要有任何差異、
        殘留鎖或半場操作，就整份複製並逐檔核對。HEAD 釘到 refs/jcv-preserve/<本輪>-0。做不到就停。"""
        why = worktree_differs(self, repo)
        if why:
            target = self.state / 'preserved' / (self.run_id + '-repo')
            try:
                target.parent.mkdir(mode=0o700, exist_ok=True)
                shutil.copytree(repo, target, symlinks=True)
                require(tree_listing(repo) == tree_listing(target), 'preserve_copy_mismatch')
            except (OSError, shutil.Error, RuntimeError) as error:
                raise RuntimeError('preserve_failed:' + reason(error))
            print(f'preserved worktree {target.name} ({why})', flush=True)
        self.pin(repo)

    def pin(self, repo):
        ref = f'{PRESERVE}{self.run_id}-{len(self.preserved)}'
        try:
            head = self.git('rev-parse', '--verify', 'HEAD^{commit}', cwd=repo).stdout.strip()
            self.git('update-ref', ref, head, '', cwd=repo)
            require(self.git('rev-parse', '--verify', ref, cwd=repo).stdout.strip() == head, 'preserve_ref_mismatch')
        except RuntimeError as error:
            raise RuntimeError('preserve_failed:' + reason(error))
        self.preserved.append({'ref': ref, 'commit': head})
        print(f'preserved {ref} {head}', flush=True)

    def clean(self, repo):
        why = self.trust(repo)
        require(why is None, 'repo_untrusted:' + str(why))
        for lock in (repo / '.git').rglob('*.lock'):
            lock.unlink()
        self.git('rebase', '--abort', cwd=repo, codes=(0, 1, 128))
        require(self.git('remote', 'get-url', 'origin', cwd=repo).stdout.strip() == self.url, 'remote_changed')
        require(self.git('symbolic-ref', '--short', 'HEAD', cwd=repo).stdout.strip() == BRANCH, 'branch_mismatch')
        self.git('reset', '--quiet', '--hard', 'HEAD', cwd=repo)
        self.git('clean', '--quiet', '-fdx', cwd=repo)
        self.git('rev-parse', '--verify', '--quiet', 'origin/' + BRANCH + '^{tree}', cwd=repo)
        attributes = repo / '.git/info/attributes'
        attributes.parent.mkdir(exist_ok=True)
        attributes.write_text(ATTRIBUTES)

    def repository(self):
        repo = self.state / 'repo'
        if repo.exists():
            why = self.trust(repo)
            if why:
                # 不可信的 clone 一個 Git 指令都不跑：整份改名留存（未推 commit、未提交內容都在），改用全新 clone。
                print('clone retired: repo_untrusted:' + why, flush=True)
                self.retire(repo)
        if repo.exists():
            self.preserve(repo)            # 保全失敗會直接中止，不進 clean。
            try:
                self.clean(repo)
            except (RuntimeError, OSError) as error:
                sys.stderr.write('clone retired: ' + reason(error) + '\n')
                self.retire(repo)
        if not repo.exists():
            fresh = self.state / 'repo.new'
            shutil.rmtree(fresh, ignore_errors=True)
            self.git('clone', '--quiet', '--no-tags', '--single-branch', '--branch', BRANCH, self.url, str(fresh))
            self.clean(fresh)
            rename_new(fresh, repo)
        return repo

    def fetch(self, repo):
        self.git('fetch', '--quiet', '--no-tags', self.url, '+refs/heads/' + BRANCH + ':refs/remotes/origin/' + BRANCH, cwd=repo)

    def integrate(self, repo):
        if self.integrations:
            self.pin(repo)                 # 重試前再釘一次目前 HEAD，才會 rebase。
        self.integrations += 1
        try:
            self.git('rebase', '--quiet', '-X', 'theirs', 'origin/' + BRANCH, cwd=repo)
            diff = ['diff', '--name-only', '--no-renames', 'origin/' + BRANCH, 'HEAD', '--', 'ledger']
            touched = self.git(*diff[:3], '--diff-filter=MDT', *diff[3:], cwd=repo).stdout
            added = self.git(*diff[:3], '--diff-filter=A', *diff[3:], cwd=repo).stdout
            known = set(self.git('ls-tree', '--name-only', 'origin/' + BRANCH, 'ledger/', cwd=repo).stdout.splitlines())
            require(not touched.strip() and not any('/'.join(p.split('/')[:2]) in known for p in added.splitlines()),
                    'ledger_overwrite_refused')
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            self.retire(repo)
            raise Retired(reason(error))


def worktree_differs(pusher, repo):
    """回傳差異原因；None 表示工作樹與 index 都逐檔等於 HEAD，reset --hard／clean -fdx 不會丟任何東西。"""
    git_dir = repo / '.git'
    for name in ['rebase-merge', 'rebase-apply', 'MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'BISECT_LOG',
                 'sequencer']:
        if os.path.lexists(git_dir / name):
            return 'in_progress'
    if any(git_dir.rglob('*.lock')):
        return 'lock_files'
    try:
        form = pusher.git('rev-parse', '--show-object-format', cwd=repo).stdout.strip()
        head = {}
        for entry in pusher.git('ls-tree', '-r', '-z', '--full-tree', 'HEAD', cwd=repo, binary=True).stdout.split(b'\0'):
            if entry:
                meta, path = entry.split(b'\t', 1)
                mode, kind, oid = meta.decode().split()
                head[path.decode('utf-8', 'surrogateescape')] = (mode, oid)
        index = {}
        for entry in pusher.git('ls-files', '-s', '-z', cwd=repo, binary=True).stdout.split(b'\0'):
            if entry:
                meta, path = entry.split(b'\t', 1)
                mode, oid, stage = meta.decode().split()
                if stage != '0':
                    return 'index_conflict'
                index[path.decode('utf-8', 'surrogateescape')] = (mode, oid)
    except (RuntimeError, ValueError):
        return 'git_state_unreadable'
    if index != head:
        return 'index_differs'
    tracked_dirs = {str(PurePosixPath(p).parent) for p in head} | {'.'}
    tracked_dirs |= {str(q) for p in head for q in PurePosixPath(p).parents}
    found = {}
    for path in repo.rglob('*'):
        relative = path.relative_to(repo).as_posix()
        if relative == '.git' or relative.startswith('.git/'):
            continue
        info = os.lstat(path)
        if stat.S_ISDIR(info.st_mode):
            if relative not in tracked_dirs:
                return 'untracked_directory'
            continue
        if stat.S_ISLNK(info.st_mode):
            target = os.fsencode(os.readlink(path))
            digest = hashlib.new(form)
            digest.update(b'blob %d\0' % len(target) + target)
            found[relative] = ('120000', digest.hexdigest())
        elif stat.S_ISREG(info.st_mode):
            # 跟 Git 一樣只看擁有者執行位元（S_IXUSR）。
            found[relative] = ('100755' if info.st_mode & stat.S_IXUSR else '100644', git_blob(path, info.st_size, form))
        else:
            return 'unexpected_file_type'
    return None if found == head else 'worktree_differs'


def tree_listing(root):
    rows = []
    for path in sorted(root.rglob('*')):
        info = os.lstat(path)
        relative = path.relative_to(root).as_posix()
        if stat.S_ISLNK(info.st_mode):
            rows.append((relative, 'l', os.readlink(path)))
        elif stat.S_ISDIR(info.st_mode):
            rows.append((relative, 'd', ''))
        else:
            rows.append((relative, 'f', file_sha(path)))
    return rows


def checked(repo, relative):
    path = repo / relative
    for parent in [path, *path.parents]:
        if parent == repo:
            return path
        require(not parent.is_symlink(), 'repository_symlink')
    raise RuntimeError('repository_path')


def git_blob(path, size, form):
    digest = hashlib.new(form)
    digest.update(b'blob %d\0' % size)
    with open(path, 'rb') as source:
        for chunk in iter(lambda: source.read(CHUNK), b''):
            digest.update(chunk)
    return digest.hexdigest()


def load_package(config, run_id):
    """只讀本輪封存包；結構封閉，每批重跑同一份契約，樹雜湊要跟 collect.json 相同。"""
    package = config['spool'] / ('run-' + run_id)
    summary = package_index(package, run_id)
    for row in summary['ledger']:
        rows, raws, directories, _ = walk_batch(package / 'ledger' / row['batch'])
        manifest = validate(rows, raws, directories)
        require(tree_sha(rows) == row['treeSha256'] and len(rows) == row['files'], 'package_changed')
        row['rows'] = rows
        row['eventCount'] = len(manifest['files'])
        row['largeFiles'] = [{'path': f['path'], 'bytes': f['bytes']}
                             for f in manifest['files'] if f['bytes'] > LARGE_FILE_THRESHOLD]
    return package, summary


def push(config, run_id):
    require(RUN.fullmatch(run_id), 'bad_run_id')
    gate = require_gate(config, run_id, 'push')
    state = config['state']
    info = os.lstat(state)
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid(), 'state_owner')
    claims = state / 'claims'
    claims.mkdir(mode=0o700, exist_ok=True)
    try:
        write_new(claims / run_id, b'')          # 原子領取：同一輪只推一次，重放即拒。
    except FileExistsError:
        raise RuntimeError('replay_refused')
    check_deploy_key(config['key'])
    check_known_hosts(config['knownHosts'])
    package, summary = load_package(config, run_id)
    pusher = Pusher(config, run_id)
    repo = pusher.repository()
    try:
        pusher.fetch(repo)
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        # 只容忍連不上：先在本機 commit，推不出去本輪仍算失敗，commit 留給下一輪。
        sys.stderr.write('fetch: ' + reason(error) + '\n')
    pusher.integrate(repo)
    fresh, expected = [], {}
    # 先全部比對遠端已有的同名批次；有任何不同就整輪不 commit、不推。
    for row in summary['ledger']:
        target = checked(repo, 'ledger/' + row['batch'])
        for path, value in row['rows'].items():
            expected['ledger/' + row['batch'] + '/' + path] = (package / 'ledger' / row['batch'] / path, value)
        if target.exists():
            have = {p.relative_to(target).as_posix(): file_sha(p) for p in target.rglob('*')
                    if not p.is_symlink() and p.is_file()}
            require(not any(p.is_symlink() for p in target.rglob('*')), 'repository_symlink')
            require(have == row['rows'], 'remote_batch_differs:' + row['batch'])
        else:
            fresh.append(row)
    for row in fresh:
        for path in sorted(row['rows']):
            source, target = package / 'ledger' / row['batch'] / path, checked(repo, f'ledger/{row["batch"]}/{path}')
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            require(file_sha(target) == row['rows'][path], 'copy_changed')
        pusher.git('add', '--', 'ledger/' + row['batch'], cwd=repo)
    if fresh:
        pusher.git('commit', '--quiet', '-m', f'data(imap): ledger {len(fresh)} batch(es) through {fresh[-1]["batch"]} '
                   f'(macos run {run_id})', cwd=repo)
        print(f'ledger backed up {len(fresh)}: ' + ' '.join(r['batch'] for r in fresh), flush=True)
    else:
        print(f'ledger no change ({len(summary["ledger"])} batches)', flush=True)
    head = publish(pusher, repo, expected)
    verify_remote(pusher, repo, head, expected)
    pusher.git('update-ref', 'refs/remotes/origin/' + BRANCH, head, cwd=repo)
    receipts = state / 'receipts'
    receipts.mkdir(mode=0o700, exist_ok=True)
    new_batches = [r['batch'] for r in fresh]
    receipt_payload = {
        'schema': RECEIPT_SCHEMA, 'runId': run_id, 'head': head, 'remote': config['remote'], 'branch': BRANCH,
        'verifiedFiles': len(expected), 'newBatches': new_batches, 'preserved': pusher.preserved,
        'at': datetime.now().astimezone().isoformat(),
    }
    if is_v2(config):
        pushed_new = [r for r in summary['ledger'] if r['batch'] not in pusher.known_before_push]
        v2_batches = [r['batch'] for r in pushed_new]
        v2_events = sum(r['eventCount'] for r in pushed_new)
        v2_large = sorted([lf for r in pushed_new for lf in r['largeFiles']], key=lambda item: item['path'])
        receipt_payload['newBatches'] = v2_batches
        receipt_payload['newEvents'] = v2_events
        receipt_payload['pendingAfter'] = gate.get('pendingAfter')
        receipt_payload['largeFiles'] = v2_large
    write_new(receipts / (run_id + '.json'), (json.dumps(receipt_payload, indent=2) + '\n').encode())
    if is_v2(config):
        emit({'phase': 'push', 'status': 'PUSHED', 'runId': run_id, 'head': head,
              'newBatches': v2_batches, 'newEvents': v2_events,
              'pendingAfter': gate.get('pendingAfter'), 'largeFiles': v2_large})
    print(f'remote verified {head} run {run_id}', flush=True)
    return 0


def push_once(pusher, repo, head):
    """只推固定網址的唯一分支：明確 URL（不經 pushurl／insteadOf）、明確 refspec、不帶 tag、不 force。"""
    result = pusher.git('push', '--porcelain', '--no-follow-tags', '--no-verify', pusher.url,
                        head + ':refs/heads/' + BRANCH, cwd=repo, codes=(0, 1, 128))
    refs = [line.split('\t') for line in result.stdout.splitlines() if '\t' in line]
    for flag, *rest in refs:
        require(len(rest) >= 1 and rest[0].split(':')[-1] == 'refs/heads/' + BRANCH
                and flag.strip() in ('', '=', '*', '!'), 'push_ref_unexpected')
    return result


def publish(pusher, repo, expected, attempts=3):
    for attempt in range(attempts):
        why = pusher.trust(repo)
        require(why is None, 'repo_untrusted_before_push:' + str(why))
        head = pusher.git('rev-parse', '--verify', 'HEAD^{commit}', cwd=repo).stdout.strip()
        # GIT_NO_REPLACE_OBJECTS＋無 replace／graft／shallow：這裡讀到的就是傳輸會送出的原始物件。
        verify_tree(pusher, repo, head, expected, 'candidate')      # 推之前先核候選 commit 的每個 blob
        ahead = pusher.git('rev-list', '--count', 'origin/' + BRANCH + '..' + head, cwd=repo).stdout.strip()
        if is_v2(pusher.config):
            remote_tree = pusher.git('ls-tree', '--name-only', 'origin/' + BRANCH, 'ledger/', cwd=repo).stdout.splitlines()
            pusher.known_before_push = {p.split('/', 1)[1] for p in remote_tree if p.startswith('ledger/')}
        result = push_once(pusher, repo, head)
        if result.returncode == 0:
            break
        if attempt == attempts - 1:
            sys.stderr.write((result.stderr.strip().splitlines() or [''])[-1][:300] + '\n')
            raise RuntimeError('git_push_failed')
        time.sleep(3)
        pusher.fetch(repo)
        pusher.integrate(repo)
    print(f'pushed {ahead} commit(s)', flush=True)
    return head


def verify_tree(pusher, repo, rev, expected, label):
    """rev 這個 commit 內，本輪每一檔的 blob 雜湊必須等於本輪封存包，且本輪批次底下沒有多的檔。"""
    form = pusher.git('rev-parse', '--show-object-format', cwd=repo).stdout.strip()
    require(form in ('sha1', 'sha256'), 'object_format')
    listing = pusher.git('ls-tree', '-r', '-z', '--full-tree', rev, '--', 'ledger', cwd=repo, binary=True).stdout
    tree = {}
    for entry in listing.split(b'\0'):
        if entry:
            meta, path = entry.split(b'\t', 1)
            tree[path.decode()] = meta.split()
    batches = {'/'.join(p.split('/')[:2]) for p in expected}
    present = {p for p in tree if '/'.join(p.split('/')[:2]) in batches}
    require(present == set(expected), label + '_tree_mismatch')
    for path, (source, (hashed, size)) in expected.items():
        mode, kind, blob = tree[path]
        require(kind == b'blob' and mode == b'100644' and blob.decode() == git_blob(source, size, form),
                label + '_blob_mismatch')


def verify_remote(pusher, repo, head, expected):
    """遠端讀回：固定網址的唯一分支 commit 等於本輪 HEAD，再核該 commit 的每個 blob。"""
    remote = pusher.git('ls-remote', pusher.url, 'refs/heads/' + BRANCH, cwd=repo).stdout.split()
    require(remote and remote[0] == head, 'remote_readback_mismatch')
    verify_tree(pusher, repo, head, expected, 'remote')


# ---- audit：唯讀核帳本、匯出收據與已匯出集合 ---------------------------------

def audit(config):
    exports, ledger, data = config['exports'], config['ledger'], config['data']
    exported, oversize, batches, problems = {}, [], [], []
    batch_names = []
    if is_v2(config):
        try:
            dir_version(data, required=True)
            dir_version(ledger, required=True)
            exp_info = os.lstat(str(exports))
            require(stat.S_ISDIR(exp_info.st_mode), 'export_root_permissions')
            batch_names = sorted(os.listdir(exports))
        except (RuntimeError, OSError) as error:
            problems.append({'reason': reason(error)})
    else:
        batch_names = sorted(os.listdir(exports))
    for name in batch_names:
        if not name.startswith('batch-'):
            continue
        try:
            require(BATCH.fullmatch(name), 'invalid_batch_name')
            rows, raws, directories, _ = walk_batch(exports / name)
            manifest = validate(rows, raws, directories)
            for row in manifest['files']:
                require(row['path'] not in exported, 'exported_twice:' + row['path'])
            for row in manifest['files']:
                exported[row['path']] = (row, name)
                if row['bytes'] > LINUX_MAX_FILE:
                    oversize.append({'batch': name, 'path': row['path'], 'sha256': row['sha256'], 'bytes': row['bytes']})
            batches.append(name)
        except (RuntimeError, OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            problems.append({'batch': name if BATCH.fullmatch(name) else 'invalid', 'reason': reason(error)})
    # 帳本來源：一般事件檔名就是內容 sha256；輔助事件看 sourcePath。module-failure 會被原地替換，只核已匯出 bytes。
    missing, mismatched = [], []
    for path, (row, name) in sorted(exported.items()):
        if row.get('sourcePath') == MODULE_FAILURE_REL and path.startswith(MODULE_FAILURE_PREFIX):
            continue
        source = data / row['sourcePath'] if 'sourcePath' in row else ledger / path
        try:
            require(inside(source, data) and not source.is_symlink(), 'source_path')
            if file_sha(source) != (row['sha256'], row['bytes']):
                mismatched.append(path)
        except FileNotFoundError:
            missing.append(path)
        except (RuntimeError, OSError):
            mismatched.append(path)
    pending = 0
    if is_v2(config):
        try:
            pending = count_pending_sources(ledger, data, set(exported))
        except (RuntimeError, OSError, ValueError) as error:
            problems.append({'reason': reason(error)})
    else:
        for kind in sorted(p.name for p in ledger.iterdir() if p.is_dir() and not p.is_symlink()) if ledger.is_dir() else []:
            for item in (ledger / kind).iterdir():
                if re.fullmatch(r'[a-f0-9]{64}\.json', item.name) and f'{kind}/{item.name}' not in exported:
                    pending += 1
    problems += [{'reason': 'source_event_disappeared', 'count': len(missing)}] if missing else []
    problems += [{'reason': 'ledger_hash_mismatch', 'count': len(mismatched)}] if mismatched else []
    report = {'status': 'PASS' if not problems else 'FAIL', 'batches': len(batches),
              'lastBatch': batches[-1] if batches else None, 'exportedEvents': len(exported),
              'exportedSetSha256': sha(''.join(f'{p}\n' for p in sorted(exported)).encode()),
              'exportedBytes': sum(r['bytes'] for r, _ in exported.values()), 'ledgerEventsNotYetExported': pending,
              'eventsOverLinux16MiB': oversize, 'problems': problems,
              'missingSample': missing[:5], 'mismatchedSample': mismatched[:5]}
    emit(report)
    return 0 if not problems else 1


def check_config(config_path):
    require(darwin() or not REQUIRE_DARWIN, 'macos_required')
    require(os.geteuid() != 0, 'root_refused')
    program = Path(__file__).resolve()
    trusted(program)
    trusted(config_path)
    config = load_config(config_path)
    require(taipei(), 'timezone_not_taipei')
    check_mounts(config, extra_paths=(config_path, program))
    for key in ('spool', 'state'):
        info = os.lstat(config[key])
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o700, key + '_owner_or_mode')
    if is_v2(config):
        exp_info = os.lstat(config['exports'])
        require(stat.S_ISDIR(exp_info.st_mode) and exp_info.st_uid == os.geteuid()
                and stat.S_IMODE(exp_info.st_mode) == 0o700, 'exports_owner_or_mode')
        for src_key in ('data', 'ledger'):
            dir_version(config[src_key], required=True)
            try:
                os.listdir(str(config[src_key]))
            except PermissionError:
                raise RuntimeError('source_not_readable')
    check_deploy_key(config['key'])
    known_entries = check_known_hosts(config['knownHosts'])
    report = {
        'status': 'CONFIG_OK',
        'program': str(program),
        'config': str(config_path),
        'mounts': [str(m['path']) for m in config['mounts']],
        'keyMode': '0600',
        'knownHostsEntries': known_entries,
        'remote': config['remote'],
        'dailyGate': config['dailyGate'],
    }
    if is_v2(config):
        report['schema'] = config['schema']
        report['exports'] = str(config['exports'])
        report['data'] = str(config['data'])
        report['ledger'] = str(config['ledger'])
    emit(report)
    return 0


def main(argv):
    os.umask(0o077)
    require(len(argv) >= 1 and argv[0] in ('run', 'export', 'collect', 'push', 'audit', 'check-config'), 'usage')
    if argv[0] in ('run', 'audit', 'check-config'):
        if len(argv) == 1:
            raw_config = str(DEFAULT_CONFIG)
        else:
            require(len(argv) == 3 and argv[1] == '--config', 'usage')
            raw_config = argv[2]
        config_path = canonical(raw_config, 'config_path')
        if argv[0] == 'run':
            return run(config_path)
        if argv[0] == 'audit':
            return audit(load_config(config_path))
        return check_config(config_path)
    require(len(argv) in (5, 6) and argv[1] == '--config' and argv[3] == '--run'
            and argv[5:] in ([], ['--await-go']), 'usage')
    config_path = canonical(argv[2], 'config_path')
    config = load_config(config_path)
    if argv[5:] == ['--await-go']:
        # run 先記下這組的 pgid 才送 go；沒收到就什麼都不做。
        require(sys.stdin.buffer.read(1) == b'G', 'go_missing')
    return {'export': export_stage, 'collect': collect, 'push': push}[argv[0]](config, argv[4])


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as error:
        emit({'status': 'FAILED', 'reasonCode': reason(error)})
        sys.exit(75 if str(error) == 'overlap_refused' else 1)
