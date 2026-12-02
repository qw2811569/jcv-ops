#!/usr/bin/env python3
"""OPS-54 連接器離線測試：合成內容 git＋loopback MCP；不使用實際憑證或正式內容。"""
import contextlib
import http.client
import io
import json
import os
import secrets
import sys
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
        media = self.store.guide('self-media')
        self.assertIn('public: no', media)
        self.assertIn('stock-reports: 1 files', media)  # 沒有 LIVE-GUIDE 時給目錄摘要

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

    def test_concurrent_writes_are_serialized(self):
        errors = []

        def worker(n):
            try:
                self.store.write('courses', f'concurrent/{n}.md', str(n))
            except ToolError as error:
                errors.append(error.code)
        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual(len(list((self.ws.courses / 'concurrent').iterdir())), 8)
        self.assertClean(self.ws.courses)


class Adapter(StoreBase):
    def test_build_commits_artifacts_and_sends_fixed_request(self):
        result = self.store.run_adapter('courses', 'build', 'slides')
        self.assertEqual(result['artifacts'], ['dist/slides.html'])
        request = json.loads(self.ws.adapter_log.read_text().splitlines()[-1])
        self.assertEqual(request, {'version': 1, 'op': 'build', 'target': 'slides',
                                   'content_root': str(self.ws.courses.resolve())})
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
        self.assertEqual(published['release_id'], 'rel-20261204-01')
        self.assertIn('content-git undo does not change the public site', published['public_rollback'])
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
                                                      'delete', 'history', 'undo', 'build', 'publish', 'qr',
                                                      'job'})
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
        self.assertEqual((status, body), (200, [{'jsonrpc': '2.0', 'id': 7, 'result': {}}]))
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
        self.assertIn(caught.exception.code, ('path_ignored', 'has_ignored_files'))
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


class Jobs(StoreBase):
    def calls(self, op, target):
        return [line for line in self.ws.adapter_log.read_text().splitlines()
                if f'"op": "{op}"' in line and f'"target": "{target}"' in line] if self.ws.adapter_log.exists() else []

    def test_m3_slow_publish_returns_job_id_then_result_without_duplicate_runs(self):
        connector = mcp_server.Connector(self.store, job_wait=0.2)
        first = connector.call_tool('publish', {'repo': 'courses', 'target': 'slow'})
        self.assertEqual(first['state'], 'running')
        retry = connector.call_tool('publish', {'repo': 'courses', 'target': 'slow'})  # 客戶端重試
        self.assertEqual(retry['job_id'], first['job_id'])
        deadline = time.time() + 20
        status = connector.call_tool('job', {'job_id': first['job_id']})
        while status.get('state') == 'running' and time.time() < deadline:
            time.sleep(0.1)
            status = connector.call_tool('job', {'job_id': first['job_id']})
        self.assertEqual(status['release_id'], 'rel-20261204-01')
        self.assertTrue(status['commit'])
        again = connector.call_tool('publish', {'repo': 'courses', 'target': 'slow'})  # 結果出來後又重試
        self.assertEqual(again['reused_job'], first['job_id'])
        self.assertEqual(len(self.calls('publish', 'slow')), 1)
        with self.assertRaises(ToolError):
            connector.call_tool('job', {'job_id': 'nope'})

    def test_m3_job_survives_client_disconnect_and_failure_is_reported(self):
        connector = mcp_server.Connector(self.store, job_wait=0.05)
        started = connector.call_tool('build', {'repo': 'courses', 'target': 'slow'})
        self.assertEqual(started['state'], 'running')
        # 客戶端走掉：工作照跑完、commit 可查
        job = connector.jobs.jobs[started['job_id']]
        self.assertTrue(job['done'].wait(20))
        self.assertEqual(connector.call_tool('job', {'job_id': started['job_id']})['artifacts'], ['dist/slow.html'])
        connector.jobs.wait = 20
        failed = connector.tool_result('build', {'repo': 'courses', 'target': 'boom'})
        self.assertEqual(failed['content'][0]['text'], 'error: adapter_failed (generator_failed)')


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
