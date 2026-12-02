"""OPS-54 正式內容操作層：只限設定好的兩個內容 git，每次修改即一個 commit。

安全邊界（不靠呼叫端自律）：
- repo ID 固定為 courses、self-media；路徑一律相對內容根，拒絕越界、symlink、git 元資料、
  秘密檔名與控制平面（.github 等）。
- git 一律以隔離環境執行：不讀系統／全域設定、hooks 指到空目錄、關 fsmonitor、禁止網路協定；
  內容 git 的本地設定只接受白名單鍵，避免 filter／fsmonitor 等可執行設定。
- 每個 repo 以執行緒鎖＋檔案鎖序列化；修改前要求乾淨工作樹，失敗一律 reset 回 HEAD，
  commit 前再檢查這次異動的每個路徑都合規，因此不會留下未 commit 的半套更新。
- build／publish／qr 只呼叫 Ops 設定裡固定的 interpreter＋adapter 與白名單 target ID。
"""
import base64
import fcntl
import fnmatch
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import signal
import time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lock_handoff  # noqa: E402

REPO_IDS = ('courses', 'self-media')
ADAPTER_OPS = ('build', 'publish', 'qr')
GUIDE_FILE = 'LIVE-GUIDE.md'
MAX_WRITE_BYTES = 4 * 1024 * 1024
MAX_TEXT_SCAN_BYTES = 2 * 1024 * 1024
MAX_READ_CHARS = 60000
MAX_OUTPUT_CHARS = 60000
SAFE_PATH = '/usr/bin:/bin'

# 名稱比對一律小寫：macOS 檔案系統預設不分大小寫。
DENY_EXACT = {
    '.github', '.ssh', '.gnupg', '.aws', '.config', 'secrets', '.netrc', '.npmrc',
    '.pypirc', '.git-credentials', '.htpasswd', 'id_rsa', 'id_ed25519', 'id_ecdsa', 'id_dsa',
}
DENY_GLOBS = (
    '.git*', '.env', '.env.*', '*.env', '*.key', '*.pem', '*.p12', '*.pfx', '*.keychain',
    '*.keychain-db', 'id_rsa*', 'id_ed25519*', 'id_ecdsa*', '*.token', 'mcp-token*',
    '*secret*', '*credential*', '.live-edit-tmp-*',
)
LOCAL_CONFIG_ALLOW = (
    r'core\.(repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|precomposeunicode|symlinks)',
    r'user\.(name|email)',
    r'extensions\.objectformat',
    r'init\.defaultbranch',
    r'remote\.[A-Za-z0-9_.-]+\.(url|fetch)',
    r'branch\.[A-Za-z0-9_./-]+\.(remote|merge)',
)
SHA_RE = re.compile(r'^[0-9a-f]{4,64}$')
ALLOWED_MODES = ('000000', '100644', '100755')  # 刪除、一般檔、可執行檔
GLOBAL_LOCK_NAME = 'global.lock'
PUBLISH_RULES = (
    'PUBLISH RULES: if publish returns ANY error (including timeout, release_id_missing, publish_result_unknown, '
    'internal_error), do NOT retry blindly. First open the public page (or scan the QR to reach it) and check the '
    'current content/version, then decide whether to publish again. Rollback = in a window when nobody else is '
    'editing: undo (mode=restore to the target step) -> build the needed targets -> publish -> read the page back '
    'and note the new release_id.')
HELD_LOCKS = []  # 逾時後仍有子程序存活時保留的上鎖 fd（不釋放）
KILL_GRACE_SECONDS = 5
BUSY_HINT = 'another change, build or publish is running; try again later (nothing was done)'
RELEASE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,95}$')


class ToolError(Exception):
    """固定錯誤代碼；detail 只放不含內容的短說明（如次數），不放檔案內容。"""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


def path_component_denied(name):
    lower = name.lower()
    if lower in DENY_EXACT:
        return True
    return any(fnmatch.fnmatchcase(lower, pattern) for pattern in DENY_GLOBS)


def check_relative(rel, allow_root=False):
    """回傳正規化的相對路徑（'' 代表根）；不合法即 ToolError。"""
    if rel is None:
        rel = ''
    if not isinstance(rel, str) or len(rel) > 1024:
        raise ToolError('invalid_path')
    if '\x00' in rel or '\\' in rel or rel.startswith('/') or rel.startswith('~'):
        raise ToolError('invalid_path')
    rel = rel.strip()
    if rel in ('', '.', './'):
        if allow_root:
            return ''
        raise ToolError('invalid_path')
    if rel.endswith('/'):
        rel = rel[:-1]
    parts = rel.split('/')
    for part in parts:
        if part in ('', '.', '..') or any(ord(c) < 32 for c in part):
            raise ToolError('invalid_path')
        if path_component_denied(part):
            raise ToolError('denied_path')
    return '/'.join(parts)


def _same_owner_private(path):
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('not a regular file')
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('file must be owner-only (0600)')


def load_config(path):
    path = Path(path).expanduser()
    with open(path, encoding='utf-8') as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError('config must be an object')
    repos = data.get('repos')
    if not isinstance(repos, dict) or not repos:
        raise ValueError('config.repos required')
    for name in repos:
        if name not in REPO_IDS:
            raise ValueError('unknown repo id in config')
    data['_config_path'] = str(path)
    return data


def resolve_interpreter(value):
    """唯一受信 interpreter：設定值必須是已解析（不含 symlink）的絕對路徑、可執行的一般檔。"""
    if not isinstance(value, str) or not value.startswith('/'):
        raise ValueError('server.python must be an absolute path')
    if os.path.realpath(value) != value:
        raise ValueError('server.python must already be resolved (realpath, no symlinks)')
    info = os.stat(value)
    if not stat.S_ISREG(info.st_mode) or not os.access(value, os.X_OK):
        raise ValueError('server.python must be an executable regular file')
    return value


class Repo:
    def __init__(self, name, spec, state_dir, public_origin, python=None, lock_path=None):
        if name not in REPO_IDS:
            raise ValueError('unknown repo id')
        self.name = name
        root = Path(os.path.expanduser(spec['root']))
        self.root = Path(os.path.realpath(root))
        if not (self.root / '.git').is_dir() or (self.root / '.git').is_symlink():
            raise ValueError(f'{name}: content root must be a git work tree with a real .git directory')
        self.public = bool(spec.get('public', False))
        if name == 'self-media' and self.public:
            raise ValueError('self-media must never be public')
        self.public_prefixes = tuple(spec.get('public_prefixes', ())) if self.public else ()
        for prefix in self.public_prefixes:
            if not (isinstance(prefix, str) and prefix.startswith('/') and prefix.endswith('/') and len(prefix) > 2):
                raise ValueError('public prefix must look like /name/')
        self.public_origin = public_origin.rstrip('/')
        targets = spec.get('targets', {}) or {}
        self.targets = {}
        self.qr_targets, self.qr_unavailable = {}, set()
        for op in ADAPTER_OPS:
            ids = targets.get(op) or ({} if op == 'qr' else [])
            if op != 'build' and not self.public and ids:
                raise ValueError(f'{name}: {op} is not allowed for a private repo')
            if op == 'qr':
                # qr target 必須事先綁定一個公開路徑，生成前就能對照外層清單。
                if not isinstance(ids, dict):
                    raise ValueError('qr targets must map target id -> public path')
                for target, path in ids.items():
                    if not isinstance(path, str) or not path.startswith(self.public_prefixes or ('\x00',)):
                        raise ValueError('qr target path must be under a public prefix')
                self.qr_targets = dict(ids)
                ids = list(ids)
            for target in ids:
                if not isinstance(target, str) or not re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,63}', target):
                    raise ValueError('invalid target id')
            self.targets[op] = tuple(ids)
        if 'adapter_python' in spec:
            raise ValueError('adapter_python is gone; adapters run with the single server.python')
        self.adapter_python = python
        self.adapter = spec.get('adapter')
        if self.adapter:
            self.adapter = os.path.realpath(os.path.expanduser(self.adapter))
            if os.path.commonpath([self.adapter, str(self.root)]) == str(self.root):
                raise ValueError(f'{name}: adapter must live outside the content root')
        self.adapter_timeout = int(spec.get('adapter_timeout', 600))
        self.adapter_path_env = spec.get('adapter_path_env', SAFE_PATH)
        self.state_dir = Path(state_dir)
        # 全服務單一全域鎖（所有 repo 共用同一個檔）；P4 adapter 依此驗證 publish 經 Ops。
        self.lock_path = Path(lock_path) if lock_path else self.state_dir / 'locks' / GLOBAL_LOCK_NAME
        self.hooks_dir = self.state_dir / 'empty-hooks'
        self.git_home = self.state_dir / 'git-home'
        for directory in (self.lock_path.parent, self.hooks_dir, self.git_home):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.frozen = False
        self.hold_lock_request = False
        self.held_forever = HELD_LOCKS  # 全服務共用：任何一個卡住，所有 repo 都停寫

    # ---- git -----------------------------------------------------------
    def git_env(self):
        return {
            'PATH': SAFE_PATH, 'HOME': str(self.git_home), 'LC_ALL': 'C', 'LANG': 'C',
            'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
            'GIT_TERMINAL_PROMPT': '0', 'GIT_OPTIONAL_LOCKS': '0', 'GIT_LITERAL_PATHSPECS': '1',
            'GIT_AUTHOR_NAME': 'jcv-live-edit', 'GIT_AUTHOR_EMAIL': 'live-edit@localhost',
            'GIT_COMMITTER_NAME': 'jcv-live-edit', 'GIT_COMMITTER_EMAIL': 'live-edit@localhost',
        }

    def git(self, *args, check=True, input_bytes=None, literal=True):
        argv = ['git', '-C', str(self.root),
                '-c', f'core.hooksPath={self.hooks_dir}', '-c', 'core.fsmonitor=false',
                '-c', 'core.pager=cat', '-c', 'core.editor=true', '-c', 'commit.gpgsign=false',
                '-c', 'protocol.allow=never', '-c', 'core.quotePath=false',
                '-c', 'advice.detachedHead=false', '-c', 'core.untrackedCache=false', *args]
        env = self.git_env()
        if not literal:
            env.pop('GIT_LITERAL_PATHSPECS')  # check-ignore 不支援；呼叫端改用 ./ 前綴避開 pathspec 魔術字
        result = subprocess.run(argv, env=env, input=input_bytes,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        if check and result.returncode != 0:
            raise ToolError('git_failed')
        return result

    def verify_git_config(self):
        """拒絕內容 git 裡任何可執行或改變行為的本地設定（filter、fsmonitor、include…）。"""
        git_dir = self.root / '.git'
        if git_dir.is_symlink() or not git_dir.is_dir():
            raise ToolError('git_config_untrusted')
        result = self.git('config', '--local', '--no-includes', '--null', '--list', check=False)
        if result.returncode not in (0, 1):
            raise ToolError('git_config_untrusted')
        for entry in result.stdout.split(b'\x00'):
            if not entry:
                continue
            key = entry.split(b'\n', 1)[0].decode('utf-8', 'replace').lower()
            if not any(re.fullmatch(pattern.lower(), key) for pattern in LOCAL_CONFIG_ALLOW):
                raise ToolError('git_config_untrusted')

    def is_clean(self):
        out = self.git('status', '--porcelain=v1', '-z', '--untracked-files=all').stdout
        return out == b''

    def head(self):
        result = self.git('rev-parse', '--verify', '-q', 'HEAD', check=False)
        return result.stdout.decode().strip() if result.returncode == 0 else None

    def rollback(self, start, paths=None):
        """回到交易起點（含撤掉這次已建立但未承認的 commit），並查驗結果；回不去就凍結寫入。
        paths 給定時只清理本次觸及的路徑，不掃除無關檔。"""
        if start:
            self.git('reset', '-q', '--hard', start, check=False)
        else:
            self.git('update-ref', '-d', 'HEAD', check=False)
            self.git('rm', '-r', '-q', '--cached', '--ignore-unmatch', '.', check=False)
        if paths is None:
            self.git('clean', '-f', '-d', '-q', check=False)
        elif paths:
            self.git('clean', '-f', '-d', '-q', '--', *paths, check=False)
        try:
            restored = self.head() == start and self.is_clean()
        except ToolError:
            restored = False
        if not restored:
            self.frozen = True
            print(json.dumps({'event': 'repo_frozen', 'repo': self.name}), file=sys.stderr, flush=True)

    @contextmanager
    def locked(self):
        """非阻塞取得全域鎖；被占就回 busy_try_later，不排隊。yield 已上鎖的 fd（可交給 adapter 驗證）。"""
        if self.held_forever:
            raise ToolError('repo_needs_attention')
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        keep = False
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ToolError('busy_try_later')
            lock_handoff.stamp(fd)  # 不變式：先持鎖才 stamp
            try:
                yield fd
            finally:
                if self.hold_lock_request:
                    # 發布子程序可能仍在跑：不清 marker、不解鎖，保留 fd，整個服務停寫等 HA。
                    keep = True
                    self.held_forever.append(fd)
                    self.frozen = True
                else:
                    lock_handoff.clear(fd)  # 不變式：先清 marker 才解鎖
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            if not keep:
                os.close(fd)

    @contextmanager
    def transaction(self, paths=None):
        """全域鎖＋乾淨工作樹前提；例外時回到交易起點 commit，不留半套更新或未承認的 commit。"""
        with self.locked() as fd:
            if self.frozen:
                raise ToolError('repo_needs_attention')
            self.verify_git_config()
            if not self.is_clean():
                raise ToolError('worktree_dirty')
            start = self.head()
            try:
                yield fd
            except BaseException:
                self.rollback(start, paths)
                raise

    def commit_staged(self, message):
        """暫存全部異動、檢查每個異動路徑，再 commit；沒有異動回 None。"""
        self.git('add', '-A', '--', '.')
        raw = self.git('diff', '--cached', '--raw', '-z', '--no-renames', '--no-abbrev').stdout.split(b'\x00')
        changed = []
        for meta, name in zip(raw[0::2], raw[1::2]):
            if not meta:
                break
            fields = meta.decode('ascii', 'replace').lstrip(':').split()
            new_mode = fields[1] if len(fields) > 1 else ''
            if new_mode not in ALLOWED_MODES:
                raise ToolError('denied_file_type')  # symlink（120000）、gitlink（160000）等一律拒絕
            path = name.decode('utf-8', 'surrogateescape')
            try:
                check_relative(path)
            except ToolError:
                raise ToolError('denied_path')
            changed.append(path)
        if not changed:
            return None
        self.git('commit', '-q', '--no-verify', '-m', message)
        self.after_commit_check()
        return self.head(), changed

    def after_commit_check(self):
        if not self.is_clean():
            raise ToolError('commit_incomplete')

    # ---- 路徑 ----------------------------------------------------------
    def resolve(self, rel, allow_root=False, must_exist=True):
        rel = check_relative(rel, allow_root=allow_root)
        current = self.root
        if rel:
            for part in rel.split('/'):
                current = current / part
                try:
                    info = os.lstat(current)
                except FileNotFoundError:
                    if must_exist:
                        raise ToolError('not_found')
                    continue
                if stat.S_ISLNK(info.st_mode):
                    raise ToolError('symlink_refused')
        return rel, current

    def walk(self, start_rel=''):
        """深度優先列出合規、非 symlink 的檔案（相對路徑）；跳過被拒名稱。"""
        _, start = self.resolve(start_rel, allow_root=True)
        if start.is_file():
            yield start_rel
            return
        stack = [start]
        while stack:
            directory = stack.pop()
            try:
                entries = sorted(os.scandir(directory), key=lambda e: e.name, reverse=True)
            except (NotADirectoryError, PermissionError):
                continue
            for entry in entries:
                if path_component_denied(entry.name) or entry.is_symlink():
                    continue
                rel = os.path.relpath(entry.path, self.root).replace(os.sep, '/')
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    yield rel

    def subtree_guard(self, rel, path):
        """刪除／搬移資料夾前：子孫不得含 symlink、拒絕名稱或被 ignore 的未追蹤檔。"""
        if path.is_dir():
            for directory, dirs, files in os.walk(path):
                for name in dirs + files:
                    full = os.path.join(directory, name)
                    if path_component_denied(name) or os.path.islink(full):
                        raise ToolError('denied_path')
        ignored = self.git('status', '--porcelain=v1', '-z', '--ignored', '--untracked-files=all',
                           '--', rel).stdout
        if any(item.startswith(b'!!') for item in ignored.split(b'\x00') if item):
            raise ToolError('has_ignored_files')

    def ignored(self, rel):
        return self.git('check-ignore', '-q', '--', './' + rel, check=False, literal=False).returncode == 0

    def ensure_not_ignored(self, rel):
        if self.ignored(rel):
            raise ToolError('path_ignored')


def _is_text(data):
    if b'\x00' in data[:8192]:
        return False
    try:
        data.decode('utf-8')
    except UnicodeDecodeError:
        return False
    return True


def _commit_message(tool, rel, note):
    message = f'live-edit: {tool} {rel}'.strip()
    if isinstance(note, str) and note.strip():
        clean = ' '.join(note.split())[:200]
        message += '\n\n' + clean
    return message


def _inside(path, root):
    return path == root or path.startswith(root.rstrip('/') + '/')


def validate_deployment(config, repos):
    """整個部署的信任邊界：內容根互不重疊；受信執行檔與控制檔不在任何可編內容根內。"""
    roots = [str(r.root) for r in repos.values()]
    for i, a in enumerate(roots):
        for b in roots[i + 1:]:
            if _inside(a, b) or _inside(b, a):
                raise ValueError('content roots must be distinct and must not contain each other')
    server = config.get('server', {})
    trusted = []
    for r in repos.values():
        for value in (r.adapter, r.adapter_python):
            if value:
                trusted.append(os.path.realpath(os.path.expanduser(value)))
    for key in ('token_file', 'state_dir', 'routes_file'):
        if server.get(key):
            trusted.append(os.path.realpath(os.path.expanduser(server[key])))
    if config.get('_config_path'):
        trusted.append(os.path.realpath(config['_config_path']))
    for path in trusted:
        for root in roots:
            if _inside(path, root):
                raise ValueError('trusted executables and control files must live outside every content root')


def load_public_paths(routes_file):
    """外層 18200 實際開放的 GET 精確路徑（public／app、上游非 null）；publish／qr 只回這些網址。"""
    if not routes_file:
        return frozenset()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import public_router
    with open(os.path.expanduser(routes_file), encoding='utf-8') as handle:
        table = public_router.load_routes(json.load(handle))
    return frozenset(path for (path, method), route in table['exact'].items()
                     if method == 'GET' and route.access in ('public', 'app') and route.upstream is not None)


class Store:
    def __init__(self, config):
        server = config.get('server', {})
        state_dir = Path(os.path.expanduser(server.get('state_dir', '~/.local/state/jcv-live-edit')))
        state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.state_dir = state_dir
        self.public_origin = server.get('public_origin', 'https://mac-mini.taila0e378.ts.net')
        self.python = resolve_interpreter(server.get('python'))
        self.lock_path = state_dir / 'locks' / GLOBAL_LOCK_NAME
        # enabled:false 的 repo（例如 P5 HOLD）完全不載入：工具回 unknown_repo，不建 adapter。
        self.repos = {name: Repo(name, spec, state_dir, self.public_origin, self.python, self.lock_path)
                      for name, spec in config['repos'].items() if spec.get('enabled', True) is not False}
        validate_deployment(config, self.repos)
        self.public_paths = load_public_paths(server.get('routes_file'))
        for r in self.repos.values():
            for target, path in r.qr_targets.items():
                if path not in self.public_paths:
                    r.qr_unavailable.add(target)

    def repo(self, name):
        if name not in self.repos:
            raise ToolError('unknown_repo')
        return self.repos[name]

    # ---- 唯讀 ----------------------------------------------------------
    def guide(self, repo):
        r = self.repo(repo)
        head = [f'repo: {r.name}', f'public: {"yes (" + ", ".join(r.public_prefixes) + ")" if r.public else "no (private only)"}']
        for op in ADAPTER_OPS:
            if r.targets.get(op):
                head.append(f'{op} targets: {", ".join(r.targets[op])}')
        head.append('tools: list/search/read for lookup; replace for small edits (old text must be unique); '
                    'write/move/delete (move: tracked regular files only, no folders); every change is one git commit; '
                    'history + undo to go back. One change at a time: busy_try_later means nothing was done, try later.')
        if r.targets.get('publish') or r.targets.get('qr'):
            head.append(PUBLISH_RULES)
        guide = r.root / GUIDE_FILE
        if guide.is_file() and not guide.is_symlink():
            text = guide.read_text(encoding='utf-8', errors='replace')
            if len(text) > MAX_READ_CHARS:
                text = text[:MAX_READ_CHARS] + '\n[guide truncated]'
            return '\n'.join(head) + '\n\n' + text
        counts = {}
        for rel in r.walk(''):
            top = rel.split('/', 1)[0] if '/' in rel else '(root files)'
            counts[top] = counts.get(top, 0) + 1
        lines = [f'- {name}: {count} files' for name, count in sorted(counts.items())]
        return '\n'.join(head) + f'\n\n{GUIDE_FILE} missing; top-level map:\n' + '\n'.join(lines)

    def list(self, repo, path='', depth=1, offset=0, limit=200):
        r = self.repo(repo)
        depth = max(1, min(int(depth or 1), 6))
        offset, limit = max(0, int(offset or 0)), max(1, min(int(limit or 200), 500))
        rel, base = r.resolve(path, allow_root=True)
        if not base.is_dir():
            raise ToolError('not_a_directory')
        rows = []

        def visit(directory, prefix, level):
            for entry in sorted(os.scandir(directory), key=lambda e: e.name):
                if path_component_denied(entry.name) or entry.is_symlink():
                    continue
                name = prefix + entry.name
                if entry.is_dir(follow_symlinks=False):
                    rows.append(name + '/')
                    if level < depth:
                        visit(entry.path, name + '/', level + 1)
                elif entry.is_file(follow_symlinks=False):
                    rows.append(f'{name}  {entry.stat(follow_symlinks=False).st_size}B')
        visit(base, '', 1)
        page = rows[offset:offset + limit]
        footer = f'[{offset + 1}-{offset + len(page)} of {len(rows)}' + (
            f'; next offset={offset + len(page)}]' if offset + len(page) < len(rows) else ']')
        return f'{rel or "."}/\n' + '\n'.join(page) + '\n' + footer

    def search(self, repo, query, path='', regex=False, case_sensitive=False, glob=None,
               context=2, offset=0, limit=20, files_only=False):
        r = self.repo(repo)
        if not isinstance(query, str) or not query or len(query) > 300:
            raise ToolError('invalid_query')
        context = max(0, min(int(context if context is not None else 2), 5))
        offset, limit = max(0, int(offset or 0)), max(1, min(int(limit or 20), 100))
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            pattern = re.compile(query if regex else re.escape(query), flags)
        except re.error:
            raise ToolError('invalid_query')
        if glob is not None and (not isinstance(glob, str) or len(glob) > 100):
            raise ToolError('invalid_query')
        start = check_relative(path, allow_root=True)
        hits, files_hit, out, size = 0, 0, [], 0
        more = False
        for rel in r.walk(start):
            if glob and not (fnmatch.fnmatch(rel, glob) or fnmatch.fnmatch(rel.rsplit('/', 1)[-1], glob)):
                continue
            full = r.root / rel
            try:
                if full.stat().st_size > MAX_TEXT_SCAN_BYTES:
                    continue
                data = full.read_bytes()
            except OSError:
                continue
            if not _is_text(data):
                continue
            lines = data.decode('utf-8', 'replace').splitlines()
            matched = [i for i, line in enumerate(lines) if pattern.search(line)]
            if not matched:
                continue
            files_hit += 1
            if files_only:
                if hits >= offset and len(out) < limit:
                    out.append(f'{rel}  ({len(matched)} matches)')
                elif hits >= offset + limit:
                    more = True
                hits += 1
                continue
            for i in matched:
                if hits >= offset + limit:
                    more = True
                    break
                if hits >= offset:
                    lo, hi = max(0, i - context), min(len(lines), i + context + 1)
                    block = [f'{rel}:{i + 1}']
                    for j in range(lo, hi):
                        mark = '>' if j == i else ' '
                        block.append(f'{mark}{j + 1}| {lines[j][:400]}')
                    text = '\n'.join(block)
                    size += len(text)
                    if size > MAX_OUTPUT_CHARS:
                        more = True
                        break
                    out.append(text)
                hits += 1
            if more:
                break
        if not out:
            return 'no matches' if offset == 0 else 'no more matches'
        footer = f'[results {offset + 1}-{offset + len(out)}' + (
            f'; more: offset={offset + len(out)}]' if more else '; end]')
        return ('\n' if files_only else '\n--\n').join(out) + '\n' + footer

    def read(self, repo, path, start_line=1, end_line=None):
        r = self.repo(repo)
        rel, full = r.resolve(path)
        if not full.is_file():
            raise ToolError('not_a_file')
        size = full.stat().st_size
        if size > MAX_TEXT_SCAN_BYTES * 4:
            raise ToolError('file_too_large', f'{size}B')
        data = full.read_bytes()
        if not _is_text(data):
            raise ToolError('binary_file', f'{size}B')
        lines = data.decode('utf-8', 'replace').splitlines()
        start = max(1, int(start_line or 1))
        end = len(lines) if end_line is None else min(len(lines), int(end_line))
        out, used, last, note = [], 0, start - 1, ''
        for n in range(start, end + 1):
            row = f'{n}| {lines[n - 1]}'
            if used + len(row) > MAX_READ_CHARS:
                if not out:
                    # 單行就超過上限（常見於產生的 HTML）：回有界片段並保證前進。
                    out.append(row[:MAX_READ_CHARS])
                    last = n
                    note = (f'; line {n} truncated at {MAX_READ_CHARS} of {len(lines[n - 1])} chars,'
                            ' use search with a short query to locate text inside it')
                break
            out.append(row)
            used += len(row) + 1
            last = n
        footer = f'[{rel} lines {start}-{last} of {len(lines)}{note}'
        footer += f'; continue with start_line={last + 1}]' if last < len(lines) else ']'
        return '\n'.join(out) + ('\n' if out else '') + footer

    def history(self, repo, path=None, limit=20, offset=0):
        r = self.repo(repo)
        limit, offset = max(1, min(int(limit or 20), 100)), max(0, int(offset or 0))
        args = ['log', f'-n{limit}', f'--skip={offset}', '--date=format:%Y-%m-%d %H:%M',
                '--format=%h %ad %s', '--shortstat']
        if path:
            args += ['--', check_relative(path)]
        if not r.head():
            return 'no commits'
        text = r.git(*args).stdout.decode('utf-8', 'replace')
        rows = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if 'changed' in line and rows:
                rows[-1] += '  (' + line.split(',')[0] + ')'
            else:
                rows.append(line)
        return '\n'.join(rows) if rows else 'no commits'

    # ---- 修改（每次一個 commit）------------------------------------------
    def _done(self, result, extra=None):
        if result is None:
            payload = {'ok': True, 'commit': None, 'note': 'no change'}
        else:
            payload = {'ok': True, 'commit': result[0][:12], 'files': result[1][:50]}
        if extra:
            payload.update(extra)
        return payload

    def _write_atomic(self, full, data):
        full.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.live-edit-tmp-', dir=full.parent)
        try:
            with os.fdopen(fd, 'wb') as handle:
                handle.write(data)
            if full.exists():
                os.chmod(temporary, stat.S_IMODE(full.stat().st_mode))
            else:
                os.chmod(temporary, 0o644)
            os.replace(temporary, full)
        except BaseException:
            if os.path.exists(temporary):
                os.unlink(temporary)
            raise

    def _make_parents(self, r, rel):
        """建立缺少的上層資料夾，回傳新建清單（失敗時由呼叫端移除）。"""
        current, created = r.root, []
        for part in rel.split('/')[:-1]:
            current = current / part
            if os.path.islink(current):
                raise ToolError('symlink_refused')
            if current.exists():
                if not current.is_dir():
                    raise ToolError('not_a_directory')
                continue
            os.mkdir(current, 0o755)
            created.append(current)
        return created

    @staticmethod
    def _remove_dirs(created):
        for directory in reversed(created):
            try:
                os.rmdir(directory)
            except OSError:
                pass

    def write(self, repo, path, content, encoding='utf-8', overwrite=True, message=None):
        r = self.repo(repo)
        if not isinstance(content, str):
            raise ToolError('invalid_content')
        if encoding == 'base64':
            try:
                data = base64.b64decode(content, validate=True)
            except (ValueError, TypeError):
                raise ToolError('invalid_content')
        elif encoding == 'utf-8':
            data = content.encode('utf-8')
        else:
            raise ToolError('invalid_encoding')
        if len(data) > MAX_WRITE_BYTES:
            raise ToolError('content_too_large')
        rel, full = r.resolve(path, must_exist=False)
        with r.transaction(paths=[rel.split('/')[0]]):
            existed = full.exists()
            if existed and not full.is_file():
                raise ToolError('not_a_file')
            if existed and not overwrite:
                raise ToolError('already_exists')
            created = self._make_parents(r, rel)
            try:
                r.ensure_not_ignored(rel)
                self._write_atomic(full, data)
                result = r.commit_staged(_commit_message('update' if existed else 'create', rel, message))
            except BaseException:
                if not existed and full.exists() and r.ignored(rel):
                    os.unlink(full)
                self._remove_dirs(created)
                raise
        return self._done(result, {'bytes': len(data)})

    def replace(self, repo, path, old, new, message=None):
        r = self.repo(repo)
        if not isinstance(old, str) or not old or not isinstance(new, str):
            raise ToolError('invalid_content')
        rel, full = r.resolve(path)
        with r.transaction(paths=[rel]):
            if not full.is_file():
                raise ToolError('not_a_file')
            r.ensure_not_ignored(rel)  # 被忽略的未追蹤檔改了也不會進 commit：改前就拒絕
            data = full.read_bytes()
            if not _is_text(data):
                raise ToolError('binary_file')
            try:
                text = data.decode('utf-8')
            except UnicodeDecodeError:
                raise ToolError('not_utf8')
            count = text.count(old)
            if count == 0:
                raise ToolError('old_not_found')
            if count > 1:
                raise ToolError('old_not_unique', f'{count} matches')
            updated = text.replace(old, new, 1).encode('utf-8')
            if len(updated) > MAX_WRITE_BYTES:
                raise ToolError('content_too_large')
            line = text[:text.index(old)].count('\n') + 1
            self._write_atomic(full, updated)
            result = r.commit_staged(_commit_message('replace', rel, message))
        return self._done(result, {'line': line})

    def move(self, repo, source, destination, message=None):
        r = self.repo(repo)
        src_rel, src = r.resolve(source)
        dst_rel, dst = r.resolve(destination, must_exist=False)
        if dst_rel == src_rel or dst_rel.startswith(src_rel + '/'):
            raise ToolError('invalid_path')
        # 只搬已追蹤的一般檔：目錄（可能含 git 管不到的忽略檔）在任何 git mv 或變更前就拒絕。
        if not stat.S_ISREG(os.lstat(src).st_mode):
            raise ToolError('move_regular_files_only')
        with r.locked():
            if r.frozen:
                raise ToolError('repo_needs_attention')
            r.verify_git_config()
            if not r.is_clean():
                raise ToolError('worktree_dirty')
            if dst.exists() or os.path.islink(dst):
                raise ToolError('already_exists')
            entries = r.git('ls-files', '-s', '-z', '--', src_rel).stdout.split(b'\x00')
            entries = [e for e in entries if e]
            if (len(entries) != 1 or entries[0].split(b'\t', 1)[-1].decode('utf-8', 'surrogateescape') != src_rel
                    or entries[0].split(b' ', 1)[0] not in (b'100644', b'100755')):
                raise ToolError('not_tracked')
            start = r.head()
            created = self._make_parents(r, dst_rel)
            try:
                if r.git('mv', '-k', '--', src_rel, dst_rel, check=False).returncode != 0 or not dst.exists():
                    raise ToolError('move_failed')
                result = r.commit_staged(_commit_message('move', f'{src_rel} -> {dst_rel}', message))
            except BaseException:
                self._undo_move(r, start, src_rel, dst_rel, created)
                raise
        return self._done(result)

    def _undo_move(self, r, start, src_rel, dst_rel, created):
        """git mv＋commit 失敗：撤掉本次 commit（若有），以 git restore 還原來源、移除目的；不掃其他檔。"""
        if r.head() != start and start:
            r.git('reset', '-q', '--soft', start, check=False)
        r.git('restore', '--source=HEAD', '--staged', '--worktree', '--', src_rel, check=False)
        r.git('rm', '-r', '-q', '--cached', '--ignore-unmatch', '--', dst_rel, check=False)
        dst = r.root / dst_rel
        if os.path.lexists(dst) and not dst.is_dir():
            os.unlink(dst)  # 只會是本次 git mv 搬過去的那一個一般檔
        self._remove_dirs(created)
        try:
            restored = r.head() == start and r.is_clean()
        except ToolError:
            restored = False
        if not restored:
            r.frozen = True
            print(json.dumps({'event': 'move_restore_unconfirmed', 'repo': r.name}), file=sys.stderr, flush=True)
            raise ToolError('move_restore_unconfirmed')

    def delete(self, repo, path, recursive=False, message=None):
        r = self.repo(repo)
        rel, full = r.resolve(path)
        with r.transaction(paths=[rel]):
            r.subtree_guard(rel, full)
            if full.is_dir():
                if not recursive:
                    raise ToolError('is_directory_use_recursive')
                for directory, dirs, files in os.walk(full, topdown=False):
                    for name in files:
                        os.unlink(os.path.join(directory, name))
                    for name in dirs:
                        os.rmdir(os.path.join(directory, name))
                os.rmdir(full)
            else:
                os.unlink(full)
            result = r.commit_staged(_commit_message('delete', rel, message))
        return self._done(result)

    def undo(self, repo, commit, mode='revert'):
        r = self.repo(repo)
        if not isinstance(commit, str) or not SHA_RE.fullmatch(commit.lower()):
            raise ToolError('invalid_commit')
        if mode not in ('revert', 'restore'):
            raise ToolError('invalid_mode')
        with r.transaction(paths=[]):
            found = r.git('rev-parse', '--verify', '-q', commit.lower() + '^{commit}', check=False)
            if found.returncode != 0:
                raise ToolError('unknown_commit')
            sha = found.stdout.decode().strip()
            if r.git('merge-base', '--is-ancestor', sha, 'HEAD', check=False).returncode != 0:
                raise ToolError('unknown_commit')
            subject = r.git('log', '-1', '--format=%s', sha).stdout.decode('utf-8', 'replace').strip()[:120]
            if mode == 'revert':
                parents = r.git('rev-list', '--parents', '-n1', sha).stdout.split()
                if len(parents) > 2:
                    raise ToolError('merge_commit_unsupported')
                if len(parents) == 1:
                    # 根 commit：退回等於清空該 commit 新增的檔案。
                    names = r.git('ls-tree', '-r', '-z', '--name-only', sha).stdout.split(b'\x00')
                    for name in filter(None, names):
                        r.git('rm', '-q', '--ignore-unmatch', '--', name.decode('utf-8', 'surrogateescape'))
                elif r.git('revert', '--no-edit', '--no-commit', sha, check=False).returncode != 0:
                    r.git('revert', '--abort', check=False)
                    raise ToolError('undo_conflict')
                message = f'live-edit: undo {sha[:12]} ({subject})'
            else:
                r.git('read-tree', '-u', '--reset', sha)
                message = f'live-edit: restore to {sha[:12]} ({subject})'
            result = r.commit_staged(message)
        return self._done(result)

    # ---- 受信 adapter ----------------------------------------------------
    def run_adapter(self, repo, op, target):
        r = self.repo(repo)
        if op not in ADAPTER_OPS:
            raise ToolError('invalid_op')
        if op != 'build' and not r.public:
            raise ToolError('repo_not_public')
        if not isinstance(target, str) or target not in r.targets.get(op, ()):
            raise ToolError('unknown_target')
        if op == 'qr' and target in r.qr_unavailable:
            raise ToolError('target_not_public')  # 外層 18200 沒開這個落點：不生成 QR
        if not r.adapter or not r.adapter_python:
            raise ToolError('adapter_not_installed')
        adapter = Path(r.adapter)
        if adapter.is_symlink() or not adapter.is_file():
            raise ToolError('adapter_not_installed')
        env = {'PATH': r.adapter_path_env, 'HOME': os.path.expanduser('~'), 'LANG': 'C.UTF-8',
               'LC_ALL': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1'}
        published_problem = None
        with r.transaction() as lock_fd:
            # 三種 op 都由 Ops 父程序持同一把全域鎖。只有 publish 把鎖交給子程序：JSON 附 lock_fd、
            # pass_fds=(lock_fd,)；build／qr 只送 version/op/target/content_root 四欄、不繼承任何 fd
            # （#153 09c3fe42 對 build／qr 多欄位一律 bad_request）。
            fields = {'version': 1, 'op': op, 'target': target, 'content_root': str(r.root)}
            inherit = ()
            if op == 'publish':
                fields['lock_fd'] = lock_fd
                inherit = (lock_fd,)
            request = json.dumps(fields).encode()
            proc = self._run_adapter_process(r, adapter, request, env, inherit, op)
            try:
                reply = json.loads(proc.stdout[:1024 * 1024].decode('utf-8'))
            except (ValueError, UnicodeDecodeError):
                raise ToolError('adapter_bad_reply')
            if not isinstance(reply, dict):
                raise ToolError('adapter_bad_reply')
            if proc.returncode != 0 or reply.get('ok') is not True:
                code = reply.get('error') if isinstance(reply.get('error'), str) else ''
                code = code if re.fullmatch(r'[a-z0-9_.-]{1,64}', code or '') else 'unspecified'
                raise ToolError('adapter_failed', code)
            artifacts = reply.get('artifacts', [])
            public_paths = reply.get('public_paths', [])
            if not isinstance(artifacts, list) or not isinstance(public_paths, list):
                raise ToolError('adapter_bad_reply')
            clean_artifacts = []
            for item in artifacts[:50]:
                try:
                    clean_artifacts.append(check_relative(item))
                except ToolError:
                    raise ToolError('adapter_bad_reply')
            urls, not_public = [], []
            for item in public_paths[:50]:
                if (not r.public or not isinstance(item, str) or '..' in item or '?' in item
                        or '#' in item or '//' in item or not item.startswith(r.public_prefixes or ('\x00',))):
                    raise ToolError('adapter_bad_reply')
                if item in self.public_paths:
                    urls.append(r.public_origin + item)
                else:
                    not_public.append(item)  # P4 有產物，但 18200 沒開：不給網址
            if op == 'qr' and (public_paths != [r.qr_targets[target]] or not_public):
                raise ToolError('adapter_bad_reply')
            release_id = reply.get('release_id')
            if op == 'publish' and (not isinstance(release_id, str) or not RELEASE_RE.fullmatch(release_id)):
                # adapter 說成功但沒有有效版號：內容照實 commit，明示狀態，不假報成功
                published_problem = 'release_id_missing'
            result = r.commit_staged(f'live-edit: {op} {target}' + (f' release {release_id}' if
                                                                     op == 'publish' and not published_problem else ''))
        if published_problem:
            commit = result[0][:12] if result else 'none'
            raise ToolError(published_problem, f'publish reported ok without a valid release_id; content commit {commit}; '
                                               'check the public page before any retry')
        extra = {'op': op, 'target': target, 'artifacts': clean_artifacts, 'urls': urls}
        if not_public:
            extra['not_public'] = not_public
            extra['note'] = 'not_public paths were produced by the course repo but are not served by the public entry'
        if op == 'publish':
            extra['release_id'] = release_id
            extra['rollback'] = 'undo/restore the content to the target step, then publish again for a new release_id'
        return self._done(result, extra)

    def _run_adapter_process(self, r, adapter, request, env, inherit, op):
        """同步執行 adapter；inherit 只在 publish 時是本次的鎖 fd，其餘為空（close_fds 維持預設）。逾時就結束整個程序群組，
        確認全部結束才讓交易收尾放鎖；仍有存活者就保留鎖、停寫，交 HA。"""
        try:
            proc = subprocess.Popen([r.adapter_python, '-B', str(adapter)], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=str(adapter.parent),
                                    env=env, pass_fds=inherit, start_new_session=True)
        except OSError:
            raise ToolError('adapter_not_installed')
        try:
            stdout, _ = proc.communicate(request, timeout=r.adapter_timeout)
        except subprocess.TimeoutExpired:
            gone = self._end_group(proc)
            if not gone:
                r.hold_lock_request = True
                raise ToolError('adapter_still_running', 'lock kept; service stopped writing; hand to HA')
            raise ToolError('publish_result_unknown' if op == 'publish' else 'adapter_timeout',
                            'check history and the public page before any retry' if op == 'publish' else None)
        if not self._group_gone(proc.pid):
            # adapter 回了，但留下仍在跑的子程序（可能還會切版）：同樣不放鎖
            if not self._end_group(proc):
                r.hold_lock_request = True
                raise ToolError('adapter_still_running', 'lock kept; service stopped writing; hand to HA')
        return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, None)

    @staticmethod
    def _group_gone(pgid):
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        return False

    def _end_group(self, proc):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                pass
            deadline = time.monotonic() + KILL_GRACE_SECONDS
            while time.monotonic() < deadline:
                try:
                    proc.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    pass
                if self._group_gone(proc.pid):
                    return True
        return self._group_gone(proc.pid)

    def artifact_image(self, repo, rel):
        """QR 圖若是小 PNG，回 base64 供客戶端直接顯示。"""
        r = self.repo(repo)
        try:
            rel, full = r.resolve(rel)
        except ToolError:
            return None
        if not rel.lower().endswith('.png') or not full.is_file() or full.stat().st_size > 300_000:
            return None
        return base64.b64encode(full.read_bytes()).decode()


def now_ms():
    return int(time.monotonic() * 1000)
