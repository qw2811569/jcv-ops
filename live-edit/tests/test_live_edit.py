#!/usr/bin/env python3
"""OPS-54 連接器離線測試：合成內容 git＋loopback MCP；不使用實際憑證或正式內容。"""
import contextlib
import http.client
import io
import json
import os
import secrets
import sys
import fcntl
import io
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import Workspace, git  # noqa: E402

import mcp_server  # noqa: E402
import store  # noqa: E402
from store import ToolError  # noqa: E402


class StoreBase(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)
        self.store = store.Store(self.ws.config)

    def commits(self, root):
        return int(git(root, 'rev-list', '--count', 'HEAD').stdout)

    def assertCode(self, code, fn, *args, **kwargs):
        with self.assertRaises(ToolError) as caught:
            fn(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def assertClean(self, root):
        self.assertEqual(git(root, 'status', '--porcelain', '--untracked-files=all').stdout, b'')


class ReadTools(StoreBase):
    def test_guide_lists_targets_and_guide_text(self):
        text = self.store.guide('courses')
        self.assertIn('課程內容地圖', text)
        self.assertIn('build targets: slides', text)
        # AI 開工叫 guide 就看得到：發布出錯先開網頁／掃 QR 核對，不盲目重試；回退步驟
        self.assertIn('do NOT retry blindly', text)
        self.assertIn('open the public page (or scan the QR', text)
        self.assertIn('undo (mode=restore to the target step) -> build the needed targets -> publish', text)
        self.assertIn('move: tracked regular files only', text)
        media = self.store.guide('self-media')
        self.assertIn('public: no', media)
        self.assertIn('stock-reports: 1 files', media)  # 沒有 LIVE-GUIDE 時給目錄摘要
        self.assertNotIn('PUBLISH RULES', media)  # 自媒體不發布

    def test_list_hides_git_and_pages(self):
        text = self.store.list('courses', '', depth=2)
        self.assertNotIn('.git/', text)
        self.assertNotIn('.gitignore', text)
        self.assertIn('slides/day1.md', text)
        page = self.store.list('courses', '', depth=2, limit=1)
        self.assertIn('next offset=1', page)

    def test_search_returns_line_numbers_context_and_pages(self):
        text = self.store.search('courses', '萬海', context=0, limit=1)
        self.assertIn('slides/day2.md:2', text)
        self.assertIn('more: offset=1', text)
        self.assertNotIn('台積電', text)  # 只回需要的行
        files = self.store.search('courses', '萬海', files_only=True)
        self.assertIn('slides/day2.md  (2 matches)', files)
        self.assertEqual(self.store.search('courses', 'nothing-here'), 'no matches')
        self.assertCode('invalid_query', self.store.search, 'courses', '(', regex=True)

    def test_read_range_has_line_numbers(self):
        text = self.store.read('courses', 'slides/day1.md', 2, 3)
        self.assertEqual(text.splitlines()[:2], ['2| 開場', '3| 台積電 2330 案例'])
        self.assertIn('continue with start_line=4', text)

    def test_rejects_traversal_git_secrets_symlinks_and_unknown_repo(self):
        for bad in ('../x', '/etc/passwd', 'a/../../b', '.git/config', 'x/.GIT/HEAD', '.github/workflows/a.yml',
                    '.env', 'conf/prod.env', 'id_rsa', 'keys/server.pem', '~root', 'a\\b', 'a\x00b'):
            with self.subTest(bad=bad):
                with self.assertRaises(ToolError):
                    self.store.read('courses', bad)
        (self.ws.courses / 'link').symlink_to('/etc')
        self.assertCode('symlink_refused', self.store.read, 'courses', 'link/hosts')
        self.assertCode('symlink_refused', self.store.write, 'courses', 'link/x', 'y')
        self.assertNotIn('link', self.store.list('courses'))
        self.assertCode('unknown_repo', self.store.read, 'other', 'x')
        os.unlink(self.ws.courses / 'link')


class Mutations(StoreBase):
    def test_replace_requires_unique_and_commits(self):
        before = self.commits(self.ws.courses)
        self.assertCode('old_not_unique', self.store.replace, 'courses', 'slides/day2.md', '萬海 2615', 'x')
        self.assertCode('old_not_found', self.store.replace, 'courses', 'slides/day2.md', '不存在', 'x')
        result = self.store.replace('courses', 'slides/day1.md', '開場', '開場白', message='改字')
        self.assertEqual(result['line'], 2)
        self.assertEqual(self.commits(self.ws.courses), before + 1)
        self.assertIn('開場白', (self.ws.courses / 'slides/day1.md').read_text())
        self.assertClean(self.ws.courses)

    def test_write_move_delete_history_undo_roundtrip(self):
        self.store.write('courses', 'slides/day3.md', '# Day 3\n')
        self.assertCode('already_exists', self.store.write, 'courses', 'slides/day3.md', 'x', overwrite=False)
        self.store.move('courses', 'slides/day3.md', 'archive/day3.md')
        self.assertTrue((self.ws.courses / 'archive/day3.md').exists())
        deleted = self.store.delete('courses', 'archive/day3.md')
        history = self.store.history('courses', limit=5)
        self.assertIn('delete archive/day3.md', history)
        self.store.undo('courses', deleted['commit'])
        self.assertEqual((self.ws.courses / 'archive/day3.md').read_text(), '# Day 3\n')
        first = git(self.ws.courses, 'rev-list', '--max-parents=0', 'HEAD').stdout.decode().strip()
        self.store.undo('courses', first[:10], mode='restore')
        self.assertFalse((self.ws.courses / 'archive').exists())
        log = git(self.ws.courses, 'log', '--format=%s').stdout.decode()
        self.assertIn('restore to', log)  # 退回也是新 commit，不抹歷史
        self.assertEqual(self.commits(self.ws.courses), 6)
        self.assertClean(self.ws.courses)

    def test_binary_write_and_dir_delete(self):
        self.store.write('courses', 'img/a.png', 'iVBORw0KGgo=', encoding='base64')
        self.assertCode('binary_file', self.store.read, 'courses', 'img/a.png')
        self.assertCode('is_directory_use_recursive', self.store.delete, 'courses', 'img')
        self.store.delete('courses', 'img', recursive=True)
        self.assertFalse((self.ws.courses / 'img').exists())

    def test_rejects_dirty_tree_ignored_and_denied_without_half_updates(self):
        before = self.commits(self.ws.courses)
        self.assertCode('path_ignored', self.store.write, 'courses', 'dist-ignored/x.html', 'x')
        self.assertFalse((self.ws.courses / 'dist-ignored').exists())
        self.assertCode('denied_path', self.store.write, 'courses', 'deploy-secret.txt', 'x')
        (self.ws.courses / 'stray.txt').write_text('manual edit')
        self.assertCode('worktree_dirty', self.store.write, 'courses', 'slides/x.md', 'x')
        os.unlink(self.ws.courses / 'stray.txt')
        self.assertEqual(self.commits(self.ws.courses), before)
        self.assertClean(self.ws.courses)

    def test_untrusted_local_git_config_blocks_writes(self):
        git(self.ws.courses, 'config', 'core.fsmonitor', 'touch /nonexistent/pwned')
        self.assertCode('git_config_untrusted', self.store.write, 'courses', 'a.md', 'x')
        git(self.ws.courses, 'config', '--unset', 'core.fsmonitor')
        git(self.ws.courses, 'config', 'filter.x.clean', 'false')
        self.assertCode('git_config_untrusted', self.store.write, 'courses', 'a.md', 'x')

    def test_hooks_in_repo_are_not_executed(self):
        marker = self.ws.root / 'hook-ran'
        hook = self.ws.courses / '.git' / 'hooks' / 'pre-commit'
        hook.write_text(f'#!/bin/sh\ntouch {marker}\n')
        hook.chmod(0o755)
        self.store.write('courses', 'hooked.md', 'x')
        self.assertFalse(marker.exists())

    def test_undo_conflict_leaves_no_half_state(self):
        first = self.store.replace('courses', 'slides/day1.md', '收尾', '收尾一')
        self.store.replace('courses', 'slides/day1.md', '收尾一', '收尾二')
        before = self.commits(self.ws.courses)
        self.assertCode('undo_conflict', self.store.undo, 'courses', first['commit'])
        self.assertEqual(self.commits(self.ws.courses), before)
        self.assertClean(self.ws.courses)
        self.assertCode('unknown_commit', self.store.undo, 'courses', 'deadbeef')

    def test_concurrent_writes_either_succeed_or_report_busy(self):
        errors, done = [], []

        def worker(n):
            try:
                self.store.write('courses', f'concurrent/{n}.md', str(n))
                done.append(n)
            except ToolError as error:
                errors.append(error.code)
        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertTrue(done)
        self.assertEqual(set(errors) - {'busy_try_later'}, set())  # 不排隊：忙就明說
        files = sorted(p.name for p in (self.ws.courses / 'concurrent').iterdir())
        self.assertEqual(files, sorted(f'{n}.md' for n in done))  # 忙碌的那些沒有任何副作用
        self.assertEqual(self.commits(self.ws.courses), 1 + len(done))
        self.assertClean(self.ws.courses)


class Adapter(StoreBase):
    def test_build_commits_artifacts_and_sends_fixed_request(self):
        result = self.store.run_adapter('courses', 'build', 'slides')
        self.assertEqual(result['artifacts'], ['dist/slides.html'])
        request = json.loads(self.ws.adapter_log.read_text().splitlines()[-1])
        self.assertEqual(request, {'version': 1, 'op': 'build', 'target': 'slides',
                                   'content_root': str(self.ws.courses.resolve())})  # 只有四欄
        self.assertClean(self.ws.courses)

    def test_publish_and_qr_return_public_urls(self):
        published = self.store.run_adapter('courses', 'publish', 'site')
        self.assertEqual(published['urls'], ['https://mac-mini.taila0e378.ts.net/invest-class/materials/course-hub.html'])
        qr = self.store.run_adapter('courses', 'qr', 'v2')
        self.assertTrue(qr['urls'][0].endswith('/invest-class/game-929/real-v2/player.html'))

    def test_r1_m9_only_served_paths_get_urls_release_id_kept_qr_refused_before_generation(self):
        published = self.store.run_adapter('courses', 'publish', 'site')
        self.assertEqual(published['not_public'], ['/invest-class/materials/extension-0929.html'])
        self.assertNotIn('extension-0929', json.dumps(published['urls']))
        self.assertEqual(published['release_id'], 'rel-0001')
        self.assertIn('then publish again', published['rollback'])
        calls = len(self.ws.adapter_log.read_text().splitlines())
        self.assertCode('target_not_public', self.store.run_adapter, 'courses', 'qr', 'ext')
        self.assertEqual(len(self.ws.adapter_log.read_text().splitlines()), calls)  # 沒有生成 QR
        # 沒有外層清單時，publish 一律不給網址
        config = json.loads(json.dumps(self.ws.config))
        config['server'].pop('routes_file')
        bare = store.Store(config)
        self.assertEqual(bare.run_adapter('courses', 'publish', 'site')['urls'], [])

    def test_rejects_unknown_target_private_publish_and_bad_replies(self):
        self.assertCode('unknown_target', self.store.run_adapter, 'courses', 'build', 'rm -rf /')
        self.assertCode('repo_not_public', self.store.run_adapter, 'self-media', 'publish', 'wafer-report')
        self.assertCode('repo_not_public', self.store.run_adapter, 'self-media', 'qr', 'wafer-report')
        self.assertCode('adapter_bad_reply', self.store.run_adapter, 'courses', 'build', 'escape')
        self.assertCode('adapter_bad_reply', self.store.run_adapter, 'courses', 'publish', 'badurl')
        with self.assertRaises(ToolError) as caught:
            self.store.run_adapter('courses', 'build', 'half')
        self.assertEqual((caught.exception.code, caught.exception.detail), ('adapter_failed', 'unspecified'))
        self.assertFalse((self.ws.courses / 'half-written.txt').exists())  # 失敗回到 HEAD
        self.assertClean(self.ws.courses)

    def test_self_media_build_artifacts_stay_private(self):
        result = self.store.run_adapter('self-media', 'build', 'wafer-report')
        self.assertEqual((result['artifacts'], result['urls']), (['dist/wafer-report.html'], []))
        self.assertCode('adapter_bad_reply', self.store.run_adapter, 'self-media', 'build', 'leak')
        self.assertFalse((self.ws.media / 'dist' / 'leak.html').exists())  # 壞回覆整筆回滾
        request = json.loads((self.ws.root / 'adapters' / 'self-media' / 'live-edit' / 'calls.log').read_text().splitlines()[0])
        self.assertEqual(request['op'], 'build')

    def test_adapter_gets_fixed_minimal_path(self):
        self.store.run_adapter('self-media', 'build', 'env')
        seen = (self.ws.media / 'dist' / 'env.html').read_text()
        self.assertEqual(seen, '/usr/bin:/bin')  # Ops 不擴大 PATH；adapter 自行解析固定 Node

    def test_self_media_cannot_be_configured_public(self):
        bad = json.loads(json.dumps(self.ws.config))
        bad['repos']['self-media']['public'] = True
        with self.assertRaises(ValueError):
            store.Store(bad)
        bad = json.loads(json.dumps(self.ws.config))
        bad['repos']['self-media']['targets']['publish'] = ['x']
        with self.assertRaises(ValueError):
            store.Store(bad)
        bad = json.loads(json.dumps(self.ws.config))
        bad['repos']['courses']['adapter'] = str(self.ws.courses / 'adapter.py')
        with self.assertRaises(ValueError):
            store.Store(bad)  # adapter 不可放在可編輯的內容樹內


class McpHttp(unittest.TestCase):
    """實際起 loopback HTTP，跑客戶端會走的完整流程。"""

    def setUp(self):
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)
        self.token = secrets.token_urlsafe(32)  # 測試用隨機值，不是任何部署憑證
        self.stderr = io.StringIO()
        redirect = contextlib.redirect_stderr(self.stderr)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        self.httpd = mcp_server.make_server(self.ws.config, self.token, port=0)
        thread = threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.port = self.httpd.server_address[1]

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=30)
        data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        hdrs = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream'}
        hdrs.update(headers or {})
        connection.request(method, path, body=data, headers=hdrs)
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        return response.status, (json.loads(raw) if raw else None), response

    def rpc(self, method, params=None, rid=1, headers=None):
        status, body, _ = self.request('POST', f'/mcp/{self.token}',
                                       {'jsonrpc': '2.0', 'id': rid, 'method': method, 'params': params or {}}, headers)
        self.assertEqual(status, 200)
        return body

    def call(self, name, **arguments):
        body = self.rpc('tools/call', {'name': name, 'arguments': arguments})
        return body['result']

    def test_full_client_flow_initialize_list_read_edit_undo(self):
        init = self.rpc('initialize', {'protocolVersion': '2025-03-26', 'capabilities': {},
                                       'clientInfo': {'name': 'fixture-client', 'version': '0'}})
        self.assertEqual(init['result']['protocolVersion'], '2025-03-26')
        self.assertIn('tools', init['result']['capabilities'])
        status, body, _ = self.request('POST', f'/mcp/{self.token}',
                                       {'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        self.assertEqual((status, body), (202, None))
        negotiated = self.rpc('initialize', {'protocolVersion': '1999-01-01'})
        self.assertEqual(negotiated['result']['protocolVersion'], mcp_server.SUPPORTED_VERSIONS[0])
        tools = self.rpc('tools/list', headers={'MCP-Protocol-Version': '2025-06-18'})['result']['tools']
        self.assertEqual({t['name'] for t in tools}, {'guide', 'list', 'search', 'read', 'replace', 'write', 'move',
                                                      'delete', 'history', 'undo', 'build', 'publish', 'qr'})
        self.assertIn('課程內容地圖', self.call('guide', repo='courses')['content'][0]['text'])
        hit = self.call('search', repo='courses', query='台積電', context=0)['content'][0]['text']
        self.assertIn('slides/day1.md:3', hit)
        edit = self.call('replace', repo='courses', path='slides/day1.md', old='台積電', new='聯發科')
        commit = json.loads(edit['content'][0]['text'])['commit']
        self.assertIn('3| 聯發科', self.call('read', repo='courses', path='slides/day1.md')['content'][0]['text'])
        self.call('undo', repo='courses', commit=commit)
        self.assertIn('台積電', (self.ws.courses / 'slides/day1.md').read_text())
        qr = self.call('qr', repo='courses', target='v2')
        self.assertEqual(qr['content'][1]['type'], 'image')

    def test_tool_errors_are_short_codes(self):
        result = self.call('read', repo='courses', path='../../etc/passwd')
        self.assertTrue(result['isError'])
        self.assertEqual(result['content'][0]['text'], 'error: invalid_path')
        result = self.call('read', repo='courses', path='slides/day1.md', bogus=1)
        self.assertEqual(result['content'][0]['text'], 'error: invalid_arguments')
        body = self.rpc('tools/call', {'name': 'shell', 'arguments': {}})
        self.assertEqual(body['error']['code'], -32602)
        body = self.rpc('no/such/method')
        self.assertEqual(body['error']['code'], -32601)

    def test_http_semantics_and_wrong_token(self):
        self.assertEqual(self.request('POST', '/mcp/wrong', {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'})[0], 404)
        self.assertEqual(self.request('POST', f'/mcp/{self.token}?x=1', {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'})[0], 404)
        status, _, response = self.request('GET', f'/mcp/{self.token}')
        self.assertEqual((status, response.getheader('Allow')), (405, 'POST'))
        self.assertEqual(self.request('DELETE', f'/mcp/{self.token}')[0], 405)
        self.assertEqual(self.request('POST', f'/mcp/{self.token}', b'{', )[0], 400)
        self.assertEqual(self.request('POST', f'/mcp/{self.token}', {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
                                      {'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self.request('POST', f'/mcp/{self.token}', {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
                                      {'MCP-Protocol-Version': '1999-01-01'})[0], 400)
        ping = {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}
        for origin in ('http://localhost:3000', 'null', 'https://evil.example', 'https://claude.ai.evil.example'):
            with self.subTest(origin=origin):
                self.assertEqual(self.request('POST', f'/mcp/{self.token}', ping, {'Origin': origin})[0], 403)
        for origin in ('https://claude.ai', 'https://chatgpt.com'):
            self.assertEqual(self.request('POST', f'/mcp/{self.token}', ping, {'Origin': origin})[0], 200)
        status, body, _ = self.request('POST', f'/mcp/{self.token}', [
            {'jsonrpc': '2.0', 'id': 7, 'method': 'ping'}, {'jsonrpc': '2.0', 'method': 'notifications/cancelled'}])
        self.assertEqual((status, body['error']['code']), (400, -32600))  # 不收 batch
        self.assertEqual(self.request('GET', '/healthz')[0], 200)

    def test_logs_never_contain_token_paths_or_content(self):
        self.call('write', repo='courses', path='private/secret-plan-x.md', content='不能進 log 的內容')
        self.call('read', repo='courses', path='slides/day2.md')
        self.request('POST', f'/mcp/{self.token}', b'{')
        self.request('GET', f'/mcp/{self.token}')
        logged = self.stderr.getvalue()
        self.assertIn('"tool":"read"', logged)
        for leak in (self.token, 'slides/day2.md', '不能進 log', 'secret-plan', '/mcp/'):
            self.assertNotIn(leak, logged)


class R1Regressions(StoreBase):
    def test_m4_wrong_types_never_touch_worktree(self):
        connector = mcp_server.Connector(self.store)
        before = (self.ws.courses / 'slides/day1.md').read_bytes()
        result = connector.tool_result('write', {'repo': 'courses', 'path': 'slides/day1.md', 'content': 'x',
                                                 'overwrite': 'false'})
        self.assertEqual((result['isError'], result['content'][0]['text']), (True, 'error: invalid_arguments (overwrite)'))
        self.assertEqual((self.ws.courses / 'slides/day1.md').read_bytes(), before)
        result = connector.tool_result('delete', {'repo': 'courses', 'path': 'slides', 'recursive': 'false'})
        self.assertTrue(result['isError'])
        self.assertTrue((self.ws.courses / 'slides/day2.md').exists())
        for bad in ({'repo': 'courses', 'path': 'slides/day1.md', 'start_line': True},
                    {'repo': 'courses', 'path': 'slides/day1.md', 'start_line': 0},
                    {'repo': 'courses', 'path': 7}, {'repo': 'nope', 'path': 'a'}):
            self.assertEqual(connector.tool_result('read', bad)['content'][0]['text'].split(' (')[0],
                             'error: invalid_arguments')
        self.assertEqual(self.commits(self.ws.courses), 1)

    def test_m5_ignored_existing_file_is_not_modified(self):
        target = self.ws.courses / 'dist-ignored' / 'old.html'
        target.parent.mkdir()
        target.write_bytes(b'<p>old</p>')
        self.assertCode('path_ignored', self.store.replace, 'courses', 'dist-ignored/old.html', 'old', 'new')
        self.assertCode('path_ignored', self.store.write, 'courses', 'dist-ignored/old.html', 'new')
        with self.assertRaises(ToolError) as caught:
            self.store.move('courses', 'dist-ignored/old.html', 'moved.html')
        self.assertIn(caught.exception.code, ('path_ignored', 'has_ignored_files', 'not_tracked'))
        self.assertEqual(target.read_bytes(), b'<p>old</p>')
        self.assertEqual(self.commits(self.ws.courses), 1)

    def test_m5_failure_after_commit_rolls_back_to_start_and_freezes_if_unrecoverable(self):
        repo = self.store.repo('courses')
        start = repo.head()
        original = repo.after_commit_check

        def boom():
            raise ToolError('commit_incomplete')
        repo.after_commit_check = boom
        self.assertCode('commit_incomplete', self.store.write, 'courses', 'slides/new.md', 'x')
        self.assertEqual(repo.head(), start)  # 已建立的 commit 被撤回
        self.assertFalse((self.ws.courses / 'slides/new.md').exists())
        self.assertClean(self.ws.courses)
        self.assertFalse(repo.frozen)
        repo.after_commit_check = original
        original_clean = repo.is_clean
        answers = iter([True])  # 交易開始時乾淨；回退後查驗一律「不乾淨」
        repo.is_clean = lambda: next(answers, False)
        try:
            with self.assertRaises(ToolError):
                with repo.transaction():
                    raise ToolError('injected')
        finally:
            repo.is_clean = original_clean
        self.assertTrue(repo.frozen)
        self.assertCode('repo_needs_attention', self.store.write, 'courses', 'slides/x.md', 'x')

    def test_m6_overlapping_roots_and_trusted_files_inside_content_are_refused(self):
        def config_with(change):
            config = json.loads(json.dumps(self.ws.config))
            change(config)
            return config
        cases = [
            lambda c: c['repos']['self-media'].update(root=c['repos']['courses']['root']),
            lambda c: c['repos']['self-media'].update(root=c['repos']['courses']['root'] + '/slides'),
            lambda c: c['repos']['courses'].update(adapter=str(self.ws.media / 'adapter.py')),
            lambda c: c['repos']['courses'].update(adapter_python=str(self.ws.media / 'python3')),
            lambda c: c['server'].update(token_file=str(self.ws.courses / 'tok')),
            lambda c: c['server'].update(routes_file=str(self.ws.media / 'routes.json')),
        ]
        (self.ws.courses / 'slides' / '.git').mkdir()  # 讓子目錄也像 git 根，測重疊
        for change in cases:
            with self.subTest(change=change), self.assertRaises((ValueError, OSError)):
                store.Store(config_with(change))
        os.rmdir(self.ws.courses / 'slides' / '.git')

    def test_m6_undo_cannot_restore_symlink_or_gitlink(self):
        os.symlink('/etc/passwd', self.ws.courses / 'evil-link')
        git(self.ws.courses, 'add', 'evil-link')
        git(self.ws.courses, 'commit', '-q', '-m', 'add link')
        git(self.ws.courses, 'rm', '-q', 'evil-link')
        git(self.ws.courses, 'commit', '-q', '-m', 'remove link')
        removal = git(self.ws.courses, 'rev-parse', 'HEAD').stdout.decode().strip()
        head = removal
        git(self.ws.courses, 'update-index', '--add', '--cacheinfo', f'160000,{head},sub')
        git(self.ws.courses, 'commit', '-q', '-m', 'add gitlink')
        git(self.ws.courses, 'rm', '-q', '--cached', 'sub')
        git(self.ws.courses, 'commit', '-q', '-m', 'remove gitlink')
        gitlink_removal = git(self.ws.courses, 'rev-parse', 'HEAD').stdout.decode().strip()
        before = self.commits(self.ws.courses)
        self.assertCode('denied_file_type', self.store.undo, 'courses', removal)
        self.assertCode('denied_file_type', self.store.undo, 'courses', gitlink_removal)
        self.assertFalse(os.path.lexists(self.ws.courses / 'evil-link'))
        self.assertEqual(self.commits(self.ws.courses), before)
        self.assertClean(self.ws.courses)

    def test_m1_long_single_line_read_always_advances(self):
        self.store.write('courses', 'gen.html', '<html>' + 'x' * 200000 + '</html>\nsecond line\n')
        text = self.store.read('courses', 'gen.html')
        self.assertLessEqual(len(text), store.MAX_READ_CHARS + 400)
        self.assertIn('line 1 truncated', text)
        self.assertIn('continue with start_line=2', text)
        self.assertIn('2| second line', self.store.read('courses', 'gen.html', 2))

    def test_p5_hold_repo_is_not_loaded(self):
        config = json.loads(json.dumps(self.ws.config))
        config['repos']['self-media']['enabled'] = False
        held = store.Store(config)
        self.assertCode('unknown_repo', held.read, 'self-media', 'stock-reports/wafer-report/draft.md')
        self.assertCode('unknown_repo', held.run_adapter, 'self-media', 'build', 'wafer-report')


class HaFix(StoreBase):
    """HA 裁決後：全域鎖同步執行、git mv、單一 interpreter、publish 版號與可信交接。"""

    def hold_global_lock(self):
        fd = os.open(self.ws.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(os.close, fd)
        return fd

    def switches(self):
        return self.ws.site_log.read_text().splitlines() if self.ws.site_log.exists() else []

    def test_m3_busy_global_lock_means_no_side_effect_for_any_repo(self):
        fd = self.hold_global_lock()
        before = (self.commits(self.ws.courses), self.commits(self.ws.media))
        for call in (lambda: self.store.write('courses', 'x.md', 'x'),
                     lambda: self.store.replace('courses', 'slides/day1.md', '開場', '改'),
                     lambda: self.store.move('courses', 'slides/day1.md', 'slides/moved.md'),
                     lambda: self.store.delete('courses', 'slides/day2.md'),
                     lambda: self.store.undo('courses', 'deadbeef'),
                     lambda: self.store.write('self-media', 'y.md', 'y'),
                     lambda: self.store.run_adapter('courses', 'publish', 'site'),
                     lambda: self.store.run_adapter('self-media', 'build', 'wafer-report')):
            with self.assertRaises(ToolError) as caught:
                call()
            self.assertEqual(caught.exception.code, 'busy_try_later')
        self.assertEqual((self.commits(self.ws.courses), self.commits(self.ws.media)), before)
        self.assertEqual(self.switches(), [])
        self.assertFalse(self.ws.adapter_log.exists())
        self.assertIn('Day 1', self.store.read('courses', 'slides/day1.md'))  # 讀取不受鎖影響
        self.assertIn('seed', self.store.history('courses'))
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.store.write('courses', 'x.md', 'x')

    def test_m3_publish_while_slow_publish_runs_is_busy_and_switches_once(self):
        results = {}

        def slow():
            results['slow'] = self.store.run_adapter('courses', 'publish', 'slow')
        thread = threading.Thread(target=slow)
        thread.start()
        deadline = time.time() + 10
        while not self.ws.adapter_log.exists() and time.time() < deadline:
            time.sleep(0.05)
        self.assertCode('busy_try_later', self.store.run_adapter, 'courses', 'publish', 'slow')
        self.assertCode('busy_try_later', self.store.write, 'courses', 'z.md', 'z')
        thread.join(20)
        self.assertEqual(results['slow']['release_id'], 'rel-0001')
        self.assertEqual(self.switches(), ['rel-0001'])  # 只有一次切版
        self.assertEqual(len(self.ws.adapter_log.read_text().splitlines()), 1)

    def test_m9_release_id_passthrough_and_missing_is_explicit(self):
        first = self.store.run_adapter('courses', 'publish', 'site')
        self.assertEqual(first['release_id'], 'rel-0001')
        self.assertIn('release rel-0001', git(self.ws.courses, 'log', '-1', '--format=%s').stdout.decode())
        with self.assertRaises(ToolError) as caught:
            self.store.run_adapter('courses', 'publish', 'norelease')
        self.assertEqual(caught.exception.code, 'release_id_missing')
        self.assertIn('check the public page before any retry', caught.exception.detail)
        self.assertEqual(self.switches(), ['rel-0001', 'rel-0002'])  # 已切版：照實說，不假報成功
        self.assertClean(self.ws.courses)  # 內容照實 commit

    def test_m9_rollback_is_undo_then_publish_with_new_release(self):
        edit = self.store.replace('courses', 'slides/day1.md', '開場', '新開場')
        self.assertEqual(self.store.run_adapter('courses', 'publish', 'site')['release_id'], 'rel-0001')
        self.store.undo('courses', edit['commit'])
        again = self.store.run_adapter('courses', 'publish', 'site')
        self.assertEqual(again['release_id'], 'rel-0002')
        self.assertIn('開場', (self.ws.courses / 'slides/day1.md').read_text())
        self.assertNotIn('新開場', (self.ws.courses / 'slides/day1.md').read_text())

    def test_m3_timeout_kills_whole_group_before_releasing_lock(self):
        self.store.repo('courses').adapter_timeout = 1
        started = time.time()
        with self.assertRaises(ToolError) as caught:
            self.store.run_adapter('courses', 'publish', 'hang')
        self.assertEqual(caught.exception.code, 'publish_result_unknown')
        self.assertLess(time.time() - started, 20)
        self.assertFalse(self.store.repo('courses').held_forever)
        self.store.write('courses', 'after.md', 'x')  # 鎖已放、服務可用
        self.assertClean(self.ws.courses)

    def test_m5_move_uses_git_mv_and_restores_on_failure(self):
        result = self.store.move('courses', 'slides/day1.md', 'archive/day1.md')
        self.assertTrue(result['commit'])
        status = git(self.ws.courses, 'show', '--stat', '--format=', 'HEAD', '-M').stdout.decode()
        self.assertIn('=>', status)  # git 視為改名
        repo = self.store.repo('courses')
        start = repo.head()
        original = repo.commit_staged

        def boom(message):
            raise ToolError('injected')
        repo.commit_staged = boom
        try:
            self.assertCode('injected', self.store.move, 'courses', 'archive/day1.md', 'slides/back.md')
        finally:
            repo.commit_staged = original
        self.assertEqual(repo.head(), start)
        self.assertTrue((self.ws.courses / 'archive/day1.md').exists())
        self.assertFalse((self.ws.courses / 'slides/back.md').exists())
        self.assertClean(self.ws.courses)
        self.assertCode('not_found', self.store.move, 'courses', 'missing.md', 'x.md')

    def test_m6_interpreter_must_be_resolved_absolute_executable(self):
        link = self.ws.root / 'py-link'
        os.symlink(os.path.realpath(sys.executable), link)
        for value in ('python3', str(link), str(self.ws.root / 'missing'), str(self.ws.root)):
            config = json.loads(json.dumps(self.ws.config))
            config['server']['python'] = value
            with self.subTest(value=value), self.assertRaises((ValueError, OSError)):
                store.Store(config)
        config = json.loads(json.dumps(self.ws.config))
        config['repos']['courses']['adapter_python'] = '/usr/bin/python3'
        with self.assertRaises(ValueError):
            store.Store(config)  # 不允許第二個 interpreter


class PerOpHandoff(StoreBase):
    """三種 op 都由 Ops 父程序持同一把全域鎖；只有 publish 把鎖 fd 交給子程序。"""

    def fd_log(self):
        path = self.ws.adapter_log.parent / 'fds.log'
        return [json.loads(line) for line in path.read_text().splitlines()]

    def last_request(self):
        return json.loads(self.ws.adapter_log.read_text().splitlines()[-1])

    def test_build_and_qr_send_four_fields_and_inherit_no_fd_while_parent_holds_lock(self):
        for op, target in (('build', 'slides'), ('qr', 'v2')):
            with self.subTest(op=op):
                self.store.run_adapter('courses', op, target)
                self.assertEqual(sorted(self.last_request()), ['content_root', 'op', 'target', 'version'])
                record = self.fd_log()[-1]
                self.assertEqual(record['op'], op)
                self.assertEqual(record['lock_fds'], [])         # 子程序沒有繼承任何鎖 fd
                self.assertIs(record['parent_holds'], True)       # 但父程序全程持鎖

    def test_publish_explicitly_passes_the_same_locked_fd(self):
        result = self.store.run_adapter('courses', 'publish', 'site')
        request = self.last_request()
        self.assertEqual(sorted(request), ['content_root', 'lock_fd', 'op', 'target', 'version'])
        record = self.fd_log()[-1]
        self.assertEqual(record['lock_fds'], [request['lock_fd']])  # 子程序只拿到指定的那一個
        self.assertIs(record['parent_holds'], True)
        self.assertEqual(result['release_id'], 'rel-0001')

    def test_contract_against_fixed_p4_153_adapter_parser(self):
        """離線核對 #153 09c3fe42 的 parse()：Ops 實際送出的三種 request 都被接受；舊的 build+lock_fd 會被拒。"""
        import importlib.util
        snapshot = Path(__file__).resolve().parent / 'p4-153-adapter-09c3fe42.py.snapshot'
        spec = importlib.util.spec_from_loader('p4_153_adapter', loader=None)
        module = importlib.util.module_from_spec(spec)
        module.__file__ = str(snapshot)  # 只用 parse()，不執行 build／delegate
        exec(compile(snapshot.read_text(encoding='utf-8'), str(snapshot), 'exec'), module.__dict__)
        self.store.run_adapter('courses', 'build', 'slides')
        self.store.run_adapter('courses', 'qr', 'v2')
        self.store.run_adapter('courses', 'publish', 'site')
        requests = [json.loads(line) for line in self.ws.adapter_log.read_text().splitlines()]
        holder = os.open(self.ws.lock_path, os.O_RDONLY)  # 讓 publish 的 lock_fd 在本程序也是開著的 fd
        self.addCleanup(os.close, holder)
        for request in requests:
            if 'lock_fd' in request:
                request = dict(request, lock_fd=holder)
            with self.subTest(op=request['op']):
                parsed, error = module.parse(json.dumps(request).encode())
                self.assertIsNone(error)
        old = dict(requests[0], lock_fd=holder)  # 335ebf3d 的錯誤形狀
        self.assertEqual(module.parse(json.dumps(old).encode())[1], 'bad_request')


class HaFinal(StoreBase):
    """06:0x 裁決：不收 batch、move 只准已追蹤一般檔；兩項負件都證明沒有副作用。"""

    def snapshot(self):
        tree = sorted(str(p.relative_to(self.ws.courses)) for p in self.ws.courses.rglob('*') if '.git' not in p.parts)
        return (git(self.ws.courses, 'rev-parse', 'HEAD').stdout, tree,
                git(self.ws.courses, 'status', '--porcelain', '--ignored').stdout)

    def test_batch_with_write_and_long_operation_is_rejected_before_any_dispatch(self):
        token = secrets.token_urlsafe(32)
        with contextlib.redirect_stderr(io.StringIO()):
            httpd = mcp_server.make_server(self.ws.config, token, port=0)
        threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        dispatched = []
        original = httpd.connector.handle
        httpd.connector.handle = lambda message: dispatched.append(message) or original(message)
        before = self.snapshot()
        batch = json.dumps([
            {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
             'params': {'name': 'write', 'arguments': {'repo': 'courses', 'path': 'batch.md', 'content': 'x'}}},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
             'params': {'name': 'publish', 'arguments': {'repo': 'courses', 'target': 'slow'}}},
            {'jsonrpc': '2.0', 'id': 3, 'method': 'ping'}]).encode()
        connection = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=30)
        connection.request('POST', f'/mcp/{token}', body=batch, headers={'Content-Type': 'application/json'})
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        self.assertEqual((response.status, body['error']['code']), (400, -32600))
        self.assertEqual(body['error']['message'], 'batch requests are not supported')
        self.assertEqual(dispatched, [])                       # 沒有任何元素被派發
        self.assertFalse(self.ws.adapter_log.exists())          # 長操作沒有啟動
        self.assertEqual(self.snapshot(), before)               # 內容、HEAD、忽略檔都沒變

    def test_single_request_still_works_after_batch_rejection(self):
        connector = mcp_server.Connector(self.store)
        reply = connector.handle({'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call',
                                  'params': {'name': 'write', 'arguments': {'repo': 'courses', 'path': 'one.md',
                                                                            'content': 'ok'}}})
        self.assertFalse(reply['result']['isError'])
        self.assertTrue((self.ws.courses / 'one.md').exists())

    def test_move_rejects_directory_before_any_change_and_keeps_ignored_files(self):
        notes = self.ws.courses / 'slides' / 'dist-ignored'
        notes.mkdir()
        (notes / 'local-note.html').write_text('not in git')     # 被 .gitignore 忽略的本機檔
        before = self.snapshot()
        for source in ('slides', 'slides/dist-ignored'):
            with self.subTest(source=source):
                self.assertCode('move_regular_files_only', self.store.move, 'courses', source, 'archive')
        self.assertEqual(self.snapshot(), before)
        self.assertEqual((notes / 'local-note.html').read_text(), 'not in git')
        self.assertFalse((self.ws.courses / 'archive').exists())

    def test_move_rejects_untracked_or_ignored_regular_files_and_renames_tracked_file(self):
        (self.ws.courses / 'dist-ignored').mkdir()
        (self.ws.courses / 'dist-ignored' / 'x.html').write_text('ignored')
        before = self.snapshot()
        self.assertCode('not_tracked', self.store.move, 'courses', 'dist-ignored/x.html', 'x.html')
        self.assertEqual(self.snapshot(), before)
        result = self.store.move('courses', 'slides/day2.md', 'slides/day-two.md')  # 相鄰正件
        self.assertTrue(result['commit'])
        self.assertTrue((self.ws.courses / 'slides/day-two.md').exists())
        self.assertFalse((self.ws.courses / 'slides/day2.md').exists())
        self.assertEqual((self.ws.courses / 'dist-ignored' / 'x.html').read_text(), 'ignored')


class LockHandoff(unittest.TestCase):
    """契約 v1：先驗持鎖＋同一開檔實體；驗證不呼叫 flock、不讀寫繼承 fd。"""

    def setUp(self):
        import lock_handoff
        self.lh = lock_handoff
        tmp = tempfile.TemporaryDirectory(prefix='ops54-lock-')
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'global.lock'

    def ops_hold(self):
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.lh.stamp(fd)
        self.addCleanup(os.close, fd)
        return fd

    def child_verify(self, fd=None, passed=None):
        """真的開子程序，只顯式傳指定 fd（close_fds 預設），模擬 adapter 端驗證。"""
        code = ('import json, sys; sys.path.insert(0, sys.argv[1]); import lock_handoff;'
                'print(json.dumps(lock_handoff.verify_inherited_lock(json.loads(sys.argv[2]), sys.argv[3])))')
        proc = subprocess.run([sys.executable, '-B', '-c', code, str(Path(store.__file__).parent), json.dumps(fd),
                               str(self.path)], pass_fds=tuple(passed or ()), capture_output=True, check=True)
        return json.loads(proc.stdout)

    def test_ops_holding_and_passing_its_fd_is_accepted_without_changing_lock_or_offset(self):
        fd = self.ops_hold()
        offset = os.lseek(fd, 0, os.SEEK_CUR)
        self.assertIsNone(self.child_verify(fd, [fd]))
        self.assertEqual(os.lseek(fd, 0, os.SEEK_CUR), offset)  # 不動共用 offset
        other = os.open(self.path, os.O_RDONLY)
        try:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)  # 父鎖仍在
        finally:
            os.close(other)

    def test_direct_run_without_fd_is_refused(self):
        self.ops_hold()
        for value in (None, 0, 1, 2, True, 'x', 999):
            with self.subTest(value=value):
                self.assertIsNotNone(self.child_verify(value))

    def test_same_inode_but_unlocked_is_refused_and_never_locked_by_verifier(self):
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        self.assertEqual(self.child_verify(fd, [fd]), 'lock_not_held')
        # 連 marker 偽成 0 offset 也一樣；驗證後檔案仍沒有人持鎖（驗證者沒有取得鎖）
        probe = os.open(self.path, os.O_RDONLY)
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(probe, fcntl.LOCK_UN)
        finally:
            os.close(probe)
        # 有過期 marker（Ops 當掉沒清）但沒人持鎖：自己新開的 fd offset 對不上
        os.pwrite(fd, b'12345\n', 0)
        self.assertEqual(self.child_verify(fd, [fd]), 'not_same_open_file')

    def test_other_holder_present_is_not_mistaken_for_ops(self):
        self.ops_hold()  # 別人（例如另一個 Ops 操作）持鎖
        mine = os.open(self.path, os.O_RDONLY)
        self.addCleanup(os.close, mine)
        self.assertEqual(self.child_verify(mine, [mine]), 'not_same_open_file')
        wrong = Path(self.path.parent) / 'other.lock'
        wrong.write_text('1\n')
        other_fd = os.open(wrong, os.O_RDONLY)
        self.addCleanup(os.close, other_fd)
        self.assertEqual(self.child_verify(other_fd, [other_fd]), 'not_via_ops_lock')

    def test_after_ops_releases_old_fd_is_refused(self):
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.lh.stamp(fd)
        self.lh.clear(fd)
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.assertEqual(self.child_verify(fd, [fd]), 'lock_not_held')

    def test_direct_adapter_publish_is_refused_before_switch(self):
        ws = Workspace()
        self.addCleanup(ws.cleanup)
        adapter = ws.root / 'adapters' / 'courses' / 'live-edit' / 'adapter.py'
        request = {'version': 1, 'op': 'publish', 'target': 'site', 'content_root': str(ws.courses)}
        proc = subprocess.run([sys.executable, '-B', str(adapter)], input=json.dumps(request).encode(),
                              capture_output=True)
        self.assertEqual((proc.returncode, json.loads(proc.stdout)['error']), (3, 'not_via_ops_lock'))
        self.assertFalse(ws.site_log.exists())  # 沒有切版


class McpPort(unittest.TestCase):
    def test_mcp_refuses_pd_q002_and_entry_ports(self):
        ws = Workspace()
        self.addCleanup(ws.cleanup)
        for port in (18080, 18081, 3000, 8088, 8443, 18200, 18201, 8793, 18210, 0):
            config = json.loads(json.dumps(ws.config))
            config['server']['port'] = port
            with self.subTest(port=port), self.assertRaises(ValueError):
                mcp_server.make_server(config, 'x' * 40, port=0)  # 正式埠固定 18209
        for host in ('0.0.0.0', '::1', 'localhost'):
            config = json.loads(json.dumps(ws.config))
            config['server']['listen'] = host
            with self.subTest(host=host), self.assertRaises(ValueError):
                mcp_server.make_server(config, 'x' * 40, port=0)


class TokenFile(unittest.TestCase):
    def test_token_file_must_be_private_and_valid(self):
        ws = Workspace()
        self.addCleanup(ws.cleanup)
        path = ws.root / 'tok'
        path.write_text(secrets.token_urlsafe(32))
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            mcp_server.load_token(path)
        path.chmod(0o600)
        self.assertGreaterEqual(len(mcp_server.load_token(path)), 32)
        path.write_text('short')
        with self.assertRaises(ValueError):
            mcp_server.load_token(path)


if __name__ == '__main__':
    unittest.main(verbosity=1)
