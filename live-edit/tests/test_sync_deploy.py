#!/usr/bin/env python3
"""OPS-54 日同步與部署輔助離線測試：本地 bare remote、假可見性指令、合成 serve status。"""
import contextlib
import io
import json
import os
import plistlib
import secrets
import socket
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import Workspace, git  # noqa: E402

import daily_sync  # noqa: E402
import deploy  # noqa: E402


class Sync(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)
        self.remote = self.ws.root / 'remotes' / 'courses.git'
        self.remote.parent.mkdir()
        git(self.remote.parent, 'init', '-q', '--bare', '-b', 'main', str(self.remote))
        # 遠端 main 代表開發端，與正式內容無關；同步不得改它。
        dev = self.ws.root / 'dev'
        git(self.ws.root, 'clone', '-q', str(self.remote), str(dev))
        (dev / 'README.md').write_text('dev main\n')
        git(dev, 'add', '-A')
        git(dev, 'commit', '-q', '-m', 'dev')
        git(dev, 'push', '-q', 'origin', 'HEAD:refs/heads/main')
        self.main_before = self.remote_ref('main')
        self.url = 'file://' + str(self.remote)
        git(self.ws.courses, 'remote', 'add', 'live-github', self.url)
        self.visibility = self.ws.root / 'visibility.sh'
        self.set_visibility('echo PRIVATE')
        self.sync_spec = {'enabled': True, 'remote_name': 'live-github', 'remote_url': self.url,
                          'github_repo': 'fixture/courses', 'allow_create_live': True, 'exclude_globs': []}

    def set_visibility(self, body):
        self.visibility.write_text('#!/bin/sh\n' + body + '\n')
        self.visibility.chmod(0o755)

    def remote_ref(self, name):
        result = git(self.remote, 'rev-parse', '--verify', '-q', f'refs/heads/{name}', check=False)
        return result.stdout.decode().strip() or None

    def head(self):
        return git(self.ws.courses, 'rev-parse', 'HEAD').stdout.decode().strip()

    def run_sync(self, **overrides):
        spec = dict(self.sync_spec, **overrides)
        config = dict(self.ws.config)
        config['sync'] = {'allowed_protocols': ['file'], 'visibility_command': [str(self.visibility), '{repo}'],
                          'repos': {'courses': spec, 'self-media': {'enabled': False}}}
        with contextlib.redirect_stderr(io.StringIO()) as err:
            report, failed = daily_sync.run_all(config)
        self.assertNotIn('private/notes.md', err.getvalue())  # 告警不列內容路徑
        return report['courses'], failed, report

    def commit(self, rel, text):
        (self.ws.courses / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.ws.courses / rel).write_text(text)
        git(self.ws.courses, 'add', '-A')
        git(self.ws.courses, 'commit', '-q', '-m', 'edit')

    def test_creates_then_fast_forwards_live_without_touching_main(self):
        result, failed, report = self.run_sync()
        self.assertEqual((result['result'], failed), ('pushed', False))
        self.assertEqual(report['self-media'], {'result': 'disabled'})
        self.assertEqual(self.remote_ref('live'), self.head())
        self.commit('slides/day9.md', 'new')
        self.assertEqual(self.run_sync()[0]['result'], 'pushed')
        self.assertEqual(self.remote_ref('live'), self.head())
        self.assertEqual(self.run_sync()[0]['result'], 'up_to_date')
        self.assertEqual(self.remote_ref('main'), self.main_before)
        tags = git(self.remote, 'tag').stdout
        self.assertEqual(tags, b'')
        status = json.loads((Path(self.ws.config['server']['state_dir']) / 'sync-status.json').read_text())
        self.assertEqual(status['repos']['courses']['result'], 'up_to_date')

    def test_missing_live_without_permission_and_divergence_keep_local_commits(self):
        result, failed, _ = self.run_sync(allow_create_live=False)
        self.assertEqual((result, failed), ({'result': 'alert', 'code': 'live_missing'}, True))
        self.assertIsNone(self.remote_ref('live'))
        self.run_sync()
        other = self.ws.root / 'other'
        git(self.ws.root, 'clone', '-q', '-b', 'live', str(self.remote), str(other))
        (other / 'x.md').write_text('elsewhere')
        git(other, 'add', '-A')
        git(other, 'commit', '-q', '-m', 'elsewhere')
        git(other, 'push', '-q', 'origin', 'HEAD:refs/heads/live')
        remote_live = self.remote_ref('live')
        self.commit('slides/local.md', 'local')
        local = self.head()
        self.assertEqual(self.run_sync()[0], {'result': 'alert', 'code': 'diverged'})
        self.assertEqual(self.remote_ref('live'), remote_live)  # 不 force
        self.assertEqual(self.head(), local)  # 本地提交保留

    def test_mapping_visibility_and_private_files_block_push(self):
        self.assertEqual(self.run_sync(remote_url='file:///elsewhere.git')[0]['code'], 'mapping_mismatch')
        self.assertEqual(self.run_sync(github_repo='OWNER/COURSES-REPO')[0]['code'], 'mapping_unclear')
        self.assertEqual(self.run_sync(remote_name='nope')[0]['code'], 'mapping_mismatch')
        self.set_visibility('echo PUBLIC')
        self.assertEqual(self.run_sync()[0]['code'], 'remote_not_private')
        self.set_visibility('exit 4')
        self.assertEqual(self.run_sync()[0]['code'], 'visibility_unknown')
        self.set_visibility('echo PRIVATE')
        self.assertEqual(self.run_sync(exclude_globs=['private/*'])[0]['code'], 'private_path_not_for_remote')
        self.assertIsNone(self.remote_ref('live'))

    def test_offline_remote_and_forbidden_history_alert(self):
        git(self.ws.courses, 'remote', 'set-url', 'live-github', 'file:///nonexistent/remote.git')
        self.assertEqual(self.run_sync(remote_url='file:///nonexistent/remote.git')[0]['code'], 'remote_unreachable')
        git(self.ws.courses, 'remote', 'set-url', 'live-github', self.url)
        self.commit('.env', 'X=1')
        git(self.ws.courses, 'rm', '-q', '.env')
        git(self.ws.courses, 'commit', '-q', '-m', 'remove')
        self.assertEqual(self.run_sync()[0]['code'], 'forbidden_path_in_history')
        self.assertIsNone(self.remote_ref('live'))

    def test_untrusted_config_and_hooks(self):
        marker = self.ws.root / 'push-hook-ran'
        hook = self.ws.courses / '.git' / 'hooks' / 'pre-push'
        hook.write_text(f'#!/bin/sh\ntouch {marker}\n')
        hook.chmod(0o755)
        self.assertEqual(self.run_sync()[0]['result'], 'pushed')
        self.assertFalse(marker.exists())
        git(self.ws.courses, 'config', 'remote.live-github.pushurl', 'file:///elsewhere.git')
        self.assertEqual(self.run_sync()[0]['code'], 'git_config_untrusted')


class Deploy(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)

    def run_main(self, *argv, stdin=''):
        out = io.StringIO()
        old_stdin = sys.stdin
        sys.stdin = io.StringIO(stdin)
        try:
            with contextlib.redirect_stdout(out):
                code = deploy.main(list(argv))
        finally:
            sys.stdin = old_stdin
        return code, out.getvalue()

    def test_init_token_is_private_exclusive_and_not_printed(self):
        path = self.ws.root / 'conf' / 'mcp-token'
        code, out = self.run_main('init-token', str(path))
        token = path.read_text().strip()
        self.assertEqual(code, 0)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertGreaterEqual(len(token), 60)
        self.assertNotIn(token, out)
        with self.assertRaises(FileExistsError):
            self.run_main('init-token', str(path))
        self.assertEqual(path.read_text().strip(), token)

    def test_add_login_stores_only_hash(self):
        path = self.ws.root / 'conf' / 'logins'
        password = secrets.token_urlsafe(16)
        code, out = self.run_main('add-login', str(path), 'speaker', stdin=password + '\n')
        text = path.read_text()
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(password, text + out)
        self.assertTrue(text.startswith('speaker:pbkdf2_sha256$'))

    def test_render_and_check_launchd(self):
        out = self.ws.root / 'agents'
        install = '/Users/example/.local/share/jcv-live-edit/app'
        code, _ = self.run_main('render-launchd', '--python', '/opt/homebrew/bin/python3', '--install-dir', install,
                                '--config', '/Users/example/.config/jcv-live-edit/config.json',
                                '--routes', '/Users/example/.config/jcv-live-edit/routes.json',
                                '--log-dir', '/Users/example/Library/Logs/jcv-live-edit', '--out', str(out))
        self.assertEqual(code, 0)
        self.assertEqual(deploy.check_plists(out, install), [])
        with open(out / 'com.jcv.live-edit.mcp.plist', 'rb') as handle:
            mcp = plistlib.load(handle)
        self.assertEqual(mcp['ProgramArguments'][2], install + '/mcp_server.py')
        self.assertTrue(mcp['KeepAlive'] and mcp['RunAtLoad'])
        with open(out / 'com.jcv.live-edit.sync.plist', 'rb') as handle:
            self.assertIn('StartCalendarInterval', plistlib.load(handle))
        with self.assertRaises(SystemExit):  # 不覆蓋既有檔
            self.run_main('render-launchd', '--python', '/x', '--install-dir', install, '--config', '/c',
                          '--routes', '/r', '--log-dir', '/l', '--out', str(out))
        tampered = dict(mcp, ProgramArguments=['/x', '-B', install + '/mcp_server.py', '/mcp/' + 'A' * 40])
        with open(out / 'com.jcv.live-edit.mcp.plist', 'wb') as handle:
            plistlib.dump(tampered, handle)
        self.assertTrue(any('secret' in p for p in deploy.check_plists(out, install)))
        self.assertEqual(self.run_main('check-plists', str(out))[0], 1)


class CheckConfig(unittest.TestCase):
    def test_reports_missing_token_and_dirty_tree_without_reading_values(self):
        ws = Workspace()
        self.addCleanup(ws.cleanup)
        path = ws.write_config()
        with contextlib.redirect_stdout(io.StringIO()):
            problems = deploy.check_config(str(path))
        self.assertIn('token file missing or not 0600 (value not read)', problems)
        token = Path(ws.config['server']['token_file'])
        token.write_text(secrets.token_urlsafe(32))
        token.chmod(0o600)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(deploy.check_config(str(path)), [])
        (ws.media / 'stray.md').write_text('x')
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(deploy.check_config(str(path)), ['self-media: worktree_dirty'])


class SmokeMcp(unittest.TestCase):
    def test_smoke_through_router_prints_no_token(self):
        import threading
        import mcp_server
        import public_router
        ws = Workspace()
        self.addCleanup(ws.cleanup)
        token = secrets.token_urlsafe(32)
        token_file = Path(ws.config['server']['token_file'])
        token_file.write_text(token + '\n')
        token_file.chmod(0o600)
        with contextlib.redirect_stderr(io.StringIO()):
            mcp = mcp_server.make_server(ws.config, token, port=0)
            threading.Thread(target=mcp.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
            self.addCleanup(mcp.server_close)
            self.addCleanup(mcp.shutdown)
            routes = json.loads((Path(deploy.__file__).parent / 'templates' / 'routes.json.example').read_text())
            routes['upstreams']['mcp'] = f'127.0.0.1:{mcp.server_address[1]}'
            routes['mcp_token_file'] = str(token_file)
            router = public_router.make_server(routes, port=0)
            threading.Thread(target=router.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
            self.addCleanup(router.server_close)
            self.addCleanup(router.shutdown)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = deploy.main(['smoke-mcp', str(ws.write_config()), '--router',
                                    f'127.0.0.1:{router.server_address[1]}'])
        self.assertEqual(code, 0)
        self.assertNotIn(token, out.getvalue())
        self.assertIn('"tools": 13', out.getvalue())
        for target in ('127.0.0.1:18080', '127.0.0.1:3000', '127.0.0.1:8088', '10.0.0.1:18200'):
            with self.assertRaises(SystemExit):
                deploy.smoke_mcp(str(ws.write_config()), target)


SERVE_8443 = {
    'TCP': {'8443': {'HTTPS': True}},
    'Web': {'mac-mini.taila0e378.ts.net:8443': {'Handlers': {'/mcp/FAKEq002pathvalue0123456789': {'Proxy': 'http://127.0.0.1:8088'}}}},
    'AllowFunnel': {'mac-mini.taila0e378.ts.net:8443': True},
}


class Preflight(unittest.TestCase):
    def run_preflight(self, data, *extra):
        out = io.StringIO()
        old = sys.stdin
        sys.stdin = io.StringIO(data if isinstance(data, str) else json.dumps(data))
        try:
            with contextlib.redirect_stdout(out):
                code = deploy.main(['preflight', *extra])
        finally:
            sys.stdin = old
        return code, out.getvalue()

    def test_free_443_keeps_8443_fingerprint_without_printing_paths(self):
        code, out = self.run_preflight(SERVE_8443)
        summary = json.loads(out)
        self.assertEqual((code, summary['state'], summary['safe_to_add_443']), (0, 'free', True))
        self.assertNotIn('FAKEq002', out)
        self.assertNotIn('8088', out)
        after = json.loads(json.dumps(SERVE_8443))
        after['TCP']['443'] = {'HTTPS': True}
        after['Web']['mac-mini.taila0e378.ts.net:443'] = {'Handlers': {'/': {'Proxy': 'http://127.0.0.1:18200'}}}
        after['AllowFunnel']['mac-mini.taila0e378.ts.net:443'] = True
        code_after, out_after = self.run_preflight(after)
        after_summary = json.loads(out_after)
        self.assertEqual((code_after, after_summary['state']), (3, 'occupied'))
        self.assertEqual(after_summary['fingerprints']['8443'], summary['fingerprints']['8443'])
        code_expect, out_expect = self.run_preflight(after, '--expect-443')
        self.assertEqual((code_expect, json.loads(out_expect)['443_check']), (0, '443 -> 127.0.0.1:18200 only'))
        self.assertNotIn('FAKEq002', out_expect)

    def test_expect_443_rejects_pd_targets_extra_paths_and_missing_funnel(self):
        def state(handlers, funnel=True):
            data = json.loads(json.dumps(SERVE_8443))
            data['TCP']['443'] = {'HTTPS': True}
            data['Web']['mac-mini.taila0e378.ts.net:443'] = {'Handlers': handlers}
            if funnel:
                data['AllowFunnel']['mac-mini.taila0e378.ts.net:443'] = True
            return data
        for handlers in ({'/': {'Proxy': 'http://127.0.0.1:18080'}}, {'/': {'Proxy': 'http://127.0.0.1:3000'}},
                         {'/': {'Proxy': 'http://127.0.0.1:8088'}}, {'/': {'Proxy': 'http://127.0.0.1:18081'}},
                         {'/': {'Proxy': 'http://127.0.0.1:18200'}, '/pd': {'Proxy': 'http://127.0.0.1:18080'}},
                         {'/': {'Path': '/Users'}}):
            with self.subTest(handlers=handlers):
                self.assertEqual(self.run_preflight(state(handlers), '--expect-443')[0], 3)
        self.assertEqual(self.run_preflight(state({'/': {'Proxy': 'http://127.0.0.1:18200'}}, funnel=False),
                                            '--expect-443')[0], 3)
        self.assertEqual(self.run_preflight(SERVE_8443, '--expect-443')[0], 3)

    def test_never_probes_pd_or_q002_ports(self):
        for port in (18080, 18081, 3000, 8088, 8443):
            with self.assertRaises(SystemExit):
                self.run_preflight({}, '--port', f'127.0.0.1:{port}')

    def test_unknown_or_occupied_or_busy_port_stops(self):
        self.assertEqual(self.run_preflight('not json')[0], 3)
        self.assertEqual(self.run_preflight({'Weird': 1})[0], 3)
        self.assertEqual(self.run_preflight({'TCP': {'443': {'TCPForward': '127.0.0.1:9'}}})[0], 3)
        self.assertEqual(self.run_preflight('')[0], 0)
        with socket.socket() as busy:
            busy.bind(('127.0.0.1', 0))
            busy.listen()
            port = busy.getsockname()[1]
            code, out = self.run_preflight({}, '--port', f'127.0.0.1:{port}')
            self.assertEqual((code, json.loads(out)['loopback_ports'][f'127.0.0.1:{port}']), (3, 'busy'))
            self.assertEqual(self.run_preflight({}, '--port', f'127.0.0.1:{port}', '--allow-busy')[0], 0)


class Docs(unittest.TestCase):
    """固定公開 origin 可出現；秘密連接器 URL 不可出現在任何追蹤檔。"""

    def test_no_connector_url_in_tracked_files(self):
        root = Path(__file__).resolve().parents[2]
        import re
        pattern = re.compile(r'/mcp/[A-Za-z0-9_-]{20,}')
        files = [p for p in (root / 'live-edit').rglob('*') if '__pycache__' not in p.parts]
        files += list((root / 'docs').glob('ops54*'))
        for path in files:
            rel = path.relative_to(root)
            if not path.is_file():
                continue
            text = path.read_text(encoding='utf-8', errors='replace')
            hits = [m for m in pattern.findall(text) if 'FAKE' not in m and not m.endswith('A' * 20)]
            self.assertEqual(hits, [], rel)


if __name__ == '__main__':
    unittest.main(verbosity=1)
