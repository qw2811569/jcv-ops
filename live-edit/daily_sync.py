#!/usr/bin/env python3
"""OPS-54 每日同步：各內容 git 只 fast-forward 推到「自己對應」GitHub repo 的 refs/heads/live。

保守規則（任何一項不符就保留本地提交、告警、不推）：
- 只處理設定裡 enabled=true 的 repo；remote 名稱、URL 必須與設定完全相同（不猜目的地）。
- 目的 repo 可見性必須是 PRIVATE（內容含私人備稿）；查不到也算不符。
- HEAD 樹與這次要推的 commit 不可含秘密／控制平面路徑或 exclude_globs（不屬於該遠端的檔）。
- 遠端 live 存在時必須是本地 HEAD 的祖先；不存在時只有 allow_create_live=true 才建立。
- 推送只用 HEAD:refs/heads/live，不 force、不碰 main、不推 tag；hooks 指到空目錄。
告警＝退出碼 1＋stderr 一行 JSON＋state_dir/sync-status.json；不刪任何資料。
"""
import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import store as store_module  # noqa: E402
from store import ToolError  # noqa: E402


SYNC_ALLOWED_DOTFILES = ('.gitignore', '.gitattributes')
GITHUB_SSH = re.compile(r'git@github\.com:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)\.git')
GITHUB_SSH_URL = re.compile(r'ssh://git@github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)\.git')
GITHUB_HTTPS = re.compile(r'https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)\.git')


class SyncAlert(Exception):
    pass


def log(**fields):
    fields = {'t': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'event': 'sync', **fields}
    print(json.dumps(fields, separators=(',', ':')), file=sys.stderr, flush=True)


class Syncer:
    def __init__(self, repo, spec, sync_cfg, state_dir):
        self.repo = repo  # store.Repo（沿用路徑規則與本地設定白名單）
        self.spec = spec
        self.protocols = sync_cfg.get('allowed_protocols', ['ssh', 'https'])
        self.visibility_command = sync_cfg.get('visibility_command')
        self.state_dir = state_dir
        self.timeout = int(sync_cfg.get('network_timeout', 120))

    def git(self, *args, check=True, network=False):
        protocol_flags = ['-c', 'protocol.allow=never']
        if network:
            for name in self.protocols:
                protocol_flags += ['-c', f'protocol.{name}.allow=always']
        env = dict(os.environ)
        # 網路推送沿用使用者既有的 ssh／憑證設定；但不讀系統設定、不跑 hooks、不提示輸入。
        env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_TERMINAL_PROMPT': '0', 'LC_ALL': 'C',
                    'GIT_LITERAL_PATHSPECS': '1', 'GIT_OPTIONAL_LOCKS': '0'})
        argv = ['git', '-C', str(self.repo.root), '-c', f'core.hooksPath={self.repo.hooks_dir}',
                '-c', 'core.fsmonitor=false', '-c', 'push.followTags=false', *protocol_flags, *args]
        try:
            result = subprocess.run(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=self.timeout if network else 120)
        except subprocess.TimeoutExpired:
            raise SyncAlert('remote_unreachable' if network else 'git_timeout')
        if check and result.returncode != 0:
            raise SyncAlert('remote_unreachable' if network else 'git_failed')
        return result

    def url_slug(self, url):
        """只認正式 GitHub URL 形狀，回 (協定, owner/repo)；file:// 只在測試設定允許時接受。"""
        for scheme, pattern in (('ssh', GITHUB_SSH), ('ssh', GITHUB_SSH_URL), ('https', GITHUB_HTTPS)):
            match = pattern.fullmatch(url)
            if match:
                return scheme, match.group(1)
        if 'file' in self.protocols and url.startswith('file:///') and url.endswith('.git'):
            parts = url[len('file://'):-len('.git')].split('/')
            return 'file', '/'.join(parts[-2:])
        raise SyncAlert('mapping_mismatch')

    def check_mapping(self):
        """remote 名稱、設定 URL、git 實際會用的 fetch／push URL（含 insteadOf 改寫）與 github_repo 綁成同一個 repo。"""
        name, url = self.spec.get('remote_name'), self.spec.get('remote_url')
        slug = self.spec.get('github_repo')
        if not (isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', name) and isinstance(url, str) and url
                and isinstance(slug, str) and re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', slug)):
            raise SyncAlert('mapping_unclear')
        if 'OWNER/' in url or slug.startswith('OWNER/'):
            raise SyncAlert('mapping_unclear')
        scheme, url_repo = self.url_slug(url)
        if scheme not in self.protocols or url_repo.lower() != slug.lower():
            raise SyncAlert('mapping_mismatch')
        actual = self.git('config', '--get-all', f'remote.{name}.url', check=False).stdout.decode().split()
        if actual != [url]:
            raise SyncAlert('mapping_mismatch')
        if self.git('config', '--get-all', f'remote.{name}.pushurl', check=False).stdout.strip():
            raise SyncAlert('mapping_mismatch')
        for extra in ((), ('--push',)):
            effective = self.git('remote', 'get-url', '--all', *extra, name, check=False)
            if effective.returncode != 0 or effective.stdout.decode().split() != [url]:
                raise SyncAlert('effective_url_mismatch')  # 例如全域 url.*.insteadOf／pushInsteadOf 改寫了目的地
        return name, slug

    def check_visibility(self, slug):
        if not self.visibility_command:
            raise SyncAlert('visibility_unknown')
        argv = [part.replace('{repo}', slug) for part in self.visibility_command]
        try:
            result = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=self.timeout)
        except (OSError, subprocess.TimeoutExpired):
            raise SyncAlert('visibility_unknown')
        value = result.stdout.decode('utf-8', 'replace').strip().upper()
        if result.returncode != 0 or not value:
            raise SyncAlert('visibility_unknown')
        if value != 'PRIVATE':
            raise SyncAlert('remote_not_private')

    def check_trees(self, revisions):
        seen = set()
        for revision in revisions:
            tree = self.git('rev-parse', '--verify', '-q', revision + '^{tree}').stdout.decode().strip()
            if tree in seen:
                continue
            seen.add(tree)
            listing = self.git('ls-tree', '-r', '-z', '--full-tree', tree).stdout
            names = []
            for entry in filter(None, listing.split(b'\x00')):
                meta, _, path = entry.partition(b'\t')
                if meta.split(b' ', 1)[0] not in (b'100644', b'100755'):
                    raise SyncAlert('forbidden_path_in_history')  # symlink／gitlink 不推
                names.append(path.decode('utf-8', 'surrogateescape'))
            self.check_paths(names)

    def check_paths(self, names):
        excludes = self.spec.get('exclude_globs') or []
        for name in names:
            # .gitignore／.gitattributes 是連接器不可改、但可隨內容樹同步的檔；其餘一律依連接器路徑規則。
            parent, _, base = name.rpartition('/')
            checked = parent if base in SYNC_ALLOWED_DOTFILES else name
            try:
                if checked:
                    store_module.check_relative(checked)
            except ToolError:
                raise SyncAlert('forbidden_path_in_history')
            if any(fnmatch.fnmatchcase(name, pattern) for pattern in excludes):
                raise SyncAlert('private_path_not_for_remote')

    def run(self):
        r = self.repo
        with r.locked():
            try:
                r.verify_git_config()
            except ToolError:
                raise SyncAlert('git_config_untrusted')
            head = r.head()
            if not head:
                raise SyncAlert('no_commits')
            warnings = [] if r.is_clean() else ['worktree_dirty']
            name, slug = self.check_mapping()
            self.check_visibility(slug)
            self.check_trees(['HEAD'])
            listing = self.git('ls-remote', '--heads', name, 'refs/heads/live', network=True).stdout.decode().split()
            remote_sha = listing[0] if listing else None
            if remote_sha:
                if remote_sha == head:
                    return {'result': 'up_to_date', 'warnings': warnings}
                self.git('fetch', '--no-tags', '--no-write-fetch-head', name,
                         '+refs/heads/live:refs/live-edit/remote-live', network=True)
                if self.git('merge-base', '--is-ancestor', remote_sha, head, check=False).returncode != 0:
                    raise SyncAlert('diverged')
                span = [head, '^' + remote_sha]
            else:
                if not self.spec.get('allow_create_live'):
                    raise SyncAlert('live_missing')
                span = [head]
            # 逐一檢查這次新增可達的每個 commit 樹（含 merge 中間樹），依樹去重。
            commits = self.git('rev-list', *span).stdout.decode().split()
            self.check_trees(commits)
            pushed = self.git('push', '--porcelain', '--no-verify', name, f'{head}:refs/heads/live',
                              check=False, network=True)
            if pushed.returncode != 0:
                raise SyncAlert('push_rejected')
            return {'result': 'pushed', 'commit': head[:12], 'warnings': warnings}


def run_all(config, only=None):
    server = config.get('server', {})
    state_dir = Path(os.path.expanduser(server.get('state_dir', '~/.local/state/jcv-live-edit')))
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    sync_cfg = config.get('sync') or {}
    report, failed = {}, False
    for name, spec in (sync_cfg.get('repos') or {}).items():
        if only and name != only:
            continue
        if name not in store_module.REPO_IDS:
            report[name] = {'result': 'alert', 'code': 'unknown_repo'}
            failed = True
            continue
        if not spec.get('enabled') or (config.get('repos', {}).get(name) or {}).get('enabled', True) is False:
            report[name] = {'result': 'disabled'}  # 含整個 repo 停用（例如 P5 HOLD）
            continue
        try:
            repo_spec = config['repos'][name]
            repo = store_module.Repo(name, repo_spec, state_dir, server.get('public_origin', 'https://invalid'))
            report[name] = Syncer(repo, spec, sync_cfg, state_dir).run()
        except SyncAlert as alert:
            report[name] = {'result': 'alert', 'code': str(alert)}
            failed = True
        except (KeyError, ValueError, OSError) as error:
            report[name] = {'result': 'alert', 'code': 'setup_error', 'kind': type(error).__name__}
            failed = True
        log(repo=name, **report[name])
    status = {'time': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'repos': report}
    path = state_dir / 'sync-status.json'
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(status, indent=1) + '\n', encoding='utf-8')
    os.replace(temporary, path)
    return report, failed


def main(argv=None):
    parser = argparse.ArgumentParser(description='OPS-54 daily fast-forward sync to each repo live branch')
    parser.add_argument('--config', required=True)
    parser.add_argument('--repo', choices=store_module.REPO_IDS)
    args = parser.parse_args(argv)
    os.umask(0o077)
    config = store_module.load_config(args.config)
    report, failed = run_all(config, args.repo)
    print(json.dumps(report, ensure_ascii=False))
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
