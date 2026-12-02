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
        self.assertEqual(self.request('POST', f'/mcp/{self.token}', {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
                                      {'Origin': 'http://localhost:3000'})[0], 403)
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


class McpPort(unittest.TestCase):
    def test_mcp_refuses_pd_q002_and_entry_ports(self):
        ws = Workspace()
        self.addCleanup(ws.cleanup)
        for port in (18080, 18081, 3000, 8088, 8443, 18200, 18201):
            config = json.loads(json.dumps(ws.config))
            config['server']['port'] = port
            with self.subTest(port=port), self.assertRaises(ValueError):
                mcp_server.make_server(config, 'x' * 40)
        config = json.loads(json.dumps(ws.config))
        config['server']['listen'] = '0.0.0.0'
        with self.assertRaises(ValueError):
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
