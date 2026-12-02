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
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import Workspace, git  # noqa: E402

import deploy  # noqa: E402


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

    def test_render_and_check_launchd_use_the_single_resolved_interpreter(self):
        out = self.ws.root / 'agents'
        install = '/Users/example/.local/share/jcv-live-edit/app'
        config = str(self.ws.write_config())
        python = os.path.realpath(sys.executable)
        code, _ = self.run_main('render-launchd', '--install-dir', install, '--config', config,
                                '--routes', '/Users/example/.config/jcv-live-edit/routes.json',
                                '--log-dir', '/Users/example/Library/Logs/jcv-live-edit', '--out', str(out))
        self.assertEqual(code, 0)
        self.assertEqual(sorted(p.name for p in out.iterdir()),
                         ['com.jcv.live-edit.mcp.plist', 'com.jcv.live-edit.router.plist'])  # 沒有 sync
        self.assertEqual(deploy.check_plists(out, install, python), [])
        self.assertEqual(self.run_main('check-plists', str(out), '--install-dir', install, '--config', config)[0], 0)
        with open(out / 'com.jcv.live-edit.mcp.plist', 'rb') as handle:
            mcp = plistlib.load(handle)
        self.assertEqual(mcp['ProgramArguments'][:3], [python, '-B', install + '/mcp_server.py'])
        self.assertTrue(mcp['KeepAlive'] and mcp['RunAtLoad'])
        with self.assertRaises(SystemExit):  # 不覆蓋既有檔
            self.run_main('render-launchd', '--install-dir', install, '--config', config,
                          '--routes', '/r', '--log-dir', '/l', '--out', str(out))
        with self.assertRaises(SystemExit):  # 舊旗標已移除
            self.run_main('render-launchd', '--python', '/x', '--install-dir', install, '--config', config,
                          '--routes', '/r', '--log-dir', '/l', '--out', str(self.ws.root / 'agents2'))
        other = dict(mcp, ProgramArguments=['/usr/bin/python3'] + mcp['ProgramArguments'][1:])
        with open(out / 'com.jcv.live-edit.mcp.plist', 'wb') as handle:
            plistlib.dump(other, handle)
        self.assertIn('com.jcv.live-edit.mcp: interpreter differs from server.python',
                      deploy.check_plists(out, install, python))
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
        os.unlink(ws.media / 'stray.md')
        routes = json.loads(Path(ws.config['server']['routes_file']).read_text())
        routes['mcp_token_file'] = str(ws.root / 'other-token')
        Path(ws.config['server']['routes_file']).write_text(json.dumps(routes))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIn('router mcp_token_file and connector token_file differ', deploy.check_config(str(path)))
        held = ws.write_config({'repos': dict(ws.config['repos'], **{'self-media': dict(ws.config['repos']['self-media'],
                                                                                          enabled=False, adapter='/nonexistent')})})
        with contextlib.redirect_stdout(io.StringIO()) as out:
            problems = deploy.check_config(str(held))
        self.assertNotIn('self-media: adapter not installed', problems)  # P5 HOLD：不裝 adapter 也不報錯
        self.assertIn('self-media: disabled', out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            problems = deploy.check_config(str(ws.write_config({'sync': {'repos': {}}})))
        self.assertIn('sync section is not supported in this version (no automatic GitHub push)', problems)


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
            routes['mcp_token_file'] = str(token_file)
            router = public_router.make_server(routes, port=0, _test_upstreams={
                'mcp': ('127.0.0.1', mcp.server_address[1])})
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
        # M10：換 token 後舊端點必須被路由拒絕（不從 log 取值；用備份的舊 token 檔）
        old_file = ws.root / 'old-token'
        old_file.write_text(secrets.token_urlsafe(32) + '\n')
        old_file.chmod(0o600)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = deploy.main(['smoke-mcp', str(ws.write_config()), '--router', f'127.0.0.1:{router.server_address[1]}',
                                '--token-file', str(old_file), '--expect-rejected'])
        self.assertEqual(code, 0)
        self.assertIn('"status": 404', out.getvalue())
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
        self.assertEqual(self.run_preflight('')[0], 3)  # 空輸入＝讀不到，不是「沒有設定」
        self.assertEqual(self.run_preflight('{}')[0], 0)
        with socket.socket() as busy:
            busy.bind(('127.0.0.1', 0))
            busy.listen()
            port = busy.getsockname()[1]
            code, out = self.run_preflight({}, '--port', f'127.0.0.1:{port}')
            self.assertEqual((code, json.loads(out)['loopback_ports'][f'127.0.0.1:{port}']), (3, 'busy'))
            self.assertEqual(self.run_preflight({}, '--port', f'127.0.0.1:{port}', '--allow-busy')[0], 0)


FAKE_TAILSCALE = r"""
import json, os, sys
state_file, log, mode = os.environ['FAKE_TS_STATE'], os.environ['FAKE_TS_LOG'], os.environ.get('FAKE_TS_MODE', '')
args = sys.argv[1:]
with open(log, 'a') as handle:
    handle.write(' '.join(args) + '\n')
state = json.load(open(state_file))
host = 'mac-mini.taila0e378.ts.net'
if args[:3] == ['serve', 'status', '--json']:
    if mode == 'status-fail' or (mode == 'post-status-fail' and os.path.exists(state_file + '.enabled')):
        sys.exit(1)
    if mode == 'status-empty':
        sys.exit(0)
    if mode == 'status-garbage':
        print('not json'); sys.exit(0)
    print(json.dumps(state)); sys.exit(0)
if args[:3] == ['funnel', '--bg', '--https=443']:
    open(state_file + '.enabled', 'w').close()
    if mode == 'enable-fail':
        sys.exit(2)
    handlers = {'/': {'Proxy': args[3]}}
    if mode == 'hijack':
        handlers['/pd'] = {'Proxy': 'http://127.0.0.1:18080'}
    state.setdefault('TCP', {})['443'] = {'HTTPS': True}
    state.setdefault('Web', {})[host + ':443'] = {'Handlers': handlers}
    state.setdefault('AllowFunnel', {})[host + ':443'] = True
    if mode == 'touch-8443':
        state['Web'][host + ':8443']['Handlers']['/other'] = {'Proxy': 'http://127.0.0.1:1'}
    json.dump(state, open(state_file, 'w')); sys.exit(0)
if args == ['funnel', '--https=443', 'off']:
    state.get('TCP', {}).pop('443', None)
    state.get('Web', {}).pop(host + ':443', None)
    state.get('AllowFunnel', {}).pop(host + ':443', None)
    json.dump(state, open(state_file, 'w')); sys.exit(0)
sys.exit(9)
"""


class FunnelGuard(unittest.TestCase):
    """B1：只用靜態狀態樣本＋假 tailscale CLI；不呼叫現役 Funnel。"""

    HOST = 'mac-mini.taila0e378.ts.net'

    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory(prefix='ops54-funnel-')
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.cli = self.dir / 'tailscale'
        self.cli.write_text('#!' + sys.executable + '\n' + FAKE_TAILSCALE)
        self.cli.chmod(0o755)
        self.state = self.dir / 'state.json'
        self.log = self.dir / 'calls.log'
        self.set_state(SERVE_8443)
        self.entry = socket.socket()
        self.entry.bind(('127.0.0.1', 0))
        self.entry.listen()
        self.entry_addr = self.entry.getsockname()
        self.addCleanup(self.entry.close)

    def set_state(self, data):
        self.state.write_text(json.dumps(data))
        if os.path.exists(str(self.state) + '.enabled'):
            os.unlink(str(self.state) + '.enabled')

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def run_guard(self, action, mode=''):
        env = {'FAKE_TS_STATE': str(self.state), 'FAKE_TS_LOG': str(self.log), 'FAKE_TS_MODE': mode}
        with unittest.mock.patch.dict(os.environ, env):
            return deploy.funnel_status(str(self.cli), self.HOST)

    def mutations(self):
        return [c for c in self.calls() if c.startswith('funnel')]

    def test_status_is_read_only_and_reports_ownership(self):
        code, status = self.run_guard('status')
        self.assertEqual((code, status['state'], status['443_only_ours']), (0, 'free', False))
        ours = json.loads(json.dumps(SERVE_8443))
        ours['TCP']['443'] = {'HTTPS': True}
        ours['Web']['mac-mini.taila0e378.ts.net:443'] = {'Handlers': {'/': {'Proxy': 'http://127.0.0.1:18200'}}}
        ours['AllowFunnel']['mac-mini.taila0e378.ts.net:443'] = True
        self.set_state(ours)
        code, status = self.run_guard('status')
        self.assertEqual((code, status['443_only_ours']), (0, True))
        self.assertNotIn('FAKEq002', json.dumps(status))
        weird = json.loads(json.dumps(ours))
        weird['Foreground'] = {'x': 1}  # 未知欄位＝格式不明：即使 443 看起來是本案，也不報正向歸屬
        self.set_state(weird)
        code, status = self.run_guard('status')
        self.assertEqual((code, status['443_only_ours'], status['443_check']), (3, False, 'unknown_format'))
        for mode in ('status-fail', 'status-empty', 'status-garbage'):
            with self.subTest(mode=mode):
                self.assertEqual(self.run_guard('status', mode)[0], 3)
        self.assertEqual([c for c in self.calls() if not c.startswith('serve status')], [])  # 只讀

    def test_no_automatic_funnel_switch_remains(self):
        self.assertFalse(hasattr(deploy, 'funnel_on') or hasattr(deploy, 'funnel_off') or hasattr(deploy, 'run_tailscale'))
        for command in ('funnel-on', 'funnel-off'):
            with self.subTest(command=command), self.assertRaises(SystemExit), \
                    contextlib.redirect_stderr(io.StringIO()):
                deploy.main([command, '--tailscale', str(self.cli)])
        root = Path(deploy.__file__).resolve().parent
        for path in root.glob('*.py'):
            text = path.read_text(encoding='utf-8')
            self.assertNotIn("'funnel', '--bg'", text)
            self.assertNotIn("'--https=443', 'off'", text)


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
