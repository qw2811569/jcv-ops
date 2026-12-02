#!/usr/bin/env python3
"""OPS-54 公開路由離線測試：臨時 loopback 假上游＋實際路由範本（埠換成動態埠）。"""
import base64
import contextlib
import http.client
import io
import json
import os
import secrets
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fixtures  # noqa: E402,F401
import public_router  # noqa: E402

TEMPLATE = fixtures.LIVE_EDIT / 'templates' / 'routes.json.example'
HOST = 'mac-mini.taila0e378.ts.net'


class Echo(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def handle_any(self):
        self.server.hits = getattr(self.server, 'hits', 0) + 1
        length = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(length) if length else b''
        if self.path.endswith('/api/host'):
            # 模擬應用自己的主持驗證：沒有正確 cookie 就 403。
            if self.headers.get('Cookie') != 'host=ok':
                return self.reply(403, {'error': 'host only'})
        if self.path.split('?')[0].endswith('player.html') and 'redirect=1' in self.path:
            self.send_response(302)
            self.send_header('Location', f'http://127.0.0.1:{self.server.server_address[1]}/invest-class/game-929/')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if self.path.split('?')[0].endswith('api/state') and 'stream=1' in self.path:
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain')
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            for piece in (b'tick1', b'tick2'):
                self.wfile.write(b'%x\r\n%s\r\n' % (len(piece), piece))
            self.wfile.write(b'0\r\n\r\n')
            return
        self.reply(200, {'upstream': self.server.name, 'method': self.command, 'path': self.path,
                         'headers': {k.lower(): v for k, v in self.headers.items()},
                         'body': body.decode('utf-8', 'replace')})

    def reply(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = handle_any


def start(server):
    threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
    return server


class Router(unittest.TestCase):
    def setUp(self):
        self.upstreams = {}
        for name in ('mcp', 'game929', 'game929v2', 'pen', 'presenter', 'materials'):
            server = start(ThreadingHTTPServer(('127.0.0.1', 0), Echo))
            server.name = name
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            self.upstreams[name] = server
        data = json.loads(TEMPLATE.read_text(encoding='utf-8'))
        for name, server in self.upstreams.items():
            if name in data['upstreams'] and (data['upstreams'][name] is not None):
                data['upstreams'][name] = f'127.0.0.1:{server.server_address[1]}'
        self.tmp = tempfile.TemporaryDirectory(prefix='ops54-router-')
        self.addCleanup(self.tmp.cleanup)
        self.token = secrets.token_urlsafe(32)  # 測試用隨機值
        token_file = Path(self.tmp.name) / 'mcp-token'
        token_file.write_text(self.token + '\n')
        token_file.chmod(0o600)
        data['mcp_token_file'] = str(token_file)
        self.data = data
        self.stderr = io.StringIO()
        redirect = contextlib.redirect_stderr(self.stderr)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        self.router = self.make_router(data)

    def make_router(self, data):
        server = public_router.make_server(data, port=0)
        start(server)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def req(self, method, path, body=None, headers=None, router=None):
        router = router or self.router
        connection = http.client.HTTPConnection('127.0.0.1', router.server_address[1], timeout=10)
        hdrs = {'Host': HOST}
        hdrs.update(headers or {})
        connection.request(method, path, body=body, headers=hdrs)
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        try:
            payload = json.loads(raw) if raw else None
        except ValueError:
            payload = raw
        return response.status, payload, response

    def test_student_pages_and_polling_are_public(self):
        status, body, _ = self.req('GET', '/invest-class/game-929/player.html')
        self.assertEqual((status, body['upstream'], body['path']), (200, 'game929', '/invest-class/game-929/player.html'))
        status, body, _ = self.req('GET', '/invest-class/game-929/real-v2/player.html?room=1')
        self.assertEqual((status, body['upstream'], body['path']), (200, 'game929v2', '/invest-class/game-929/real-v2/player.html?room=1'))
        self.assertEqual(self.req('HEAD', '/invest-class/game-929/real-v2/')[0], 200)
        status, body, _ = self.req('POST', '/invest-class/game-929/real-v2/api/join', b'{"name":"a"}',
                                   {'Content-Type': 'application/json'})
        self.assertEqual((status, body['upstream'], body['body']), (200, 'game929v2', '{"name":"a"}'))
        status, body, _ = self.req('GET', '/invest-class/api/pen-game/state?room=2')
        self.assertEqual((status, body['upstream'], body['path']), (200, 'pen', '/api/pen-game/state?room=2'))
        self.assertEqual(self.req('GET', '/invest-class/materials/pen-market-game.html')[0], 200)

    def test_preserves_host_origin_and_app_auth_but_strips_identity_headers(self):
        status, body, _ = self.req('POST', '/invest-class/game-929/api/order', b'{}', {
            'Cookie': 'player=abc', 'Authorization': 'Bearer player-token', 'Origin': f'https://{HOST}',
            'Tailscale-User-Login': 'spoof@example.com', 'X-Forwarded-For': '1.2.3.4', 'Content-Type': 'application/json'})
        headers = body['headers']
        self.assertEqual(status, 200)
        self.assertEqual(headers['host'], HOST)
        self.assertEqual(headers['origin'], f'https://{HOST}')
        self.assertEqual(headers['cookie'], 'player=abc')
        self.assertEqual(headers['authorization'], 'Bearer player-token')  # app 模式由應用自己驗
        self.assertEqual(headers['x-forwarded-proto'], 'https')
        self.assertNotIn('tailscale-user-login', headers)
        self.assertNotIn('x-forwarded-for', headers)
        self.assertEqual(self.req('GET', '/invest-class/game-929/api/host')[0], 403)  # 主持驗證留給應用
        self.assertEqual(self.req('GET', '/invest-class/game-929/api/host', headers={'Cookie': 'host=ok'})[0], 200)

    def test_wrong_method_unknown_path_and_prefix_fallthrough_are_refused(self):
        status, _, response = self.req('POST', '/invest-class/game-929/api/state')
        self.assertEqual((status, response.getheader('Allow')), (405, 'GET'))
        self.assertEqual(self.req('DELETE', '/invest-class/game-929/player.html')[0], 405)
        for path in ('/', '/invest-class/', '/invest-class/game-929/live/', '/invest-class/game-929/real/',
                     '/invest-class/game-929/player.html/../host.html', '/invest-class/game-929/%2e%2e/x',
                     '/invest-class/game-929//player.html', '/invest-class/materials/', '/api/',
                     '/invest-class/game-929/player.htm', '/private/notes.md', '/self-media/', '/.git/config',
                     '/invest-class/game-929', '/api/pen-game/state', '/api/pen-game/control',
                     '/invest-class/api/', '/invest-class/api/pen-game/control', '/api/x', '/industry'):
            with self.subTest(path=path):
                self.assertEqual(self.req('GET', path)[0], 404)

    def test_internal_closed_and_unprepared_routes_are_404(self):
        for method, path in (('GET', '/invest-class/materials/pen-game-control.html'),
                             ('GET', '/api/pen-game/control'), ('POST', '/api/pen-game/action'),
                             ('POST', '/invest-class/api/pen-game/action'),
                             ('GET', '/invest-class/materials/course-hub.html'), ('GET', '/industry-map/')):
            with self.subTest(path=path):
                self.assertEqual(self.req(method, path, b'' if method == 'POST' else None)[0], 404)

    def test_login_routes_fail_closed_then_require_credentials(self):
        self.assertEqual(self.req('GET', '/invest-class/presenter-sync/deck.html')[0], 404)
        credentials = Path(self.tmp.name) / 'logins'
        password = secrets.token_urlsafe(16)
        credentials.write_text('speaker:' + public_router.hash_password(password, iterations=1000) + '\n')
        credentials.chmod(0o600)
        data = json.loads(json.dumps(self.data))
        data['login']['credentials_file'] = str(credentials)
        router = self.make_router(data)
        status, _, response = self.req('GET', '/invest-class/presenter-sync/deck.html', router=router)
        self.assertEqual(status, 401)
        self.assertIn('Basic', response.getheader('WWW-Authenticate'))
        wrong = base64.b64encode(b'speaker:nope').decode()
        self.assertEqual(self.req('GET', '/invest-class/presenter-sync/deck.html',
                                  headers={'Authorization': 'Basic ' + wrong}, router=router)[0], 401)
        good = base64.b64encode(f'speaker:{password}'.encode()).decode()
        status, body, _ = self.req('GET', '/invest-class/presenter-sync/notes.html',
                                   headers={'Authorization': 'Basic ' + good}, router=router)
        self.assertEqual((status, body['upstream']), (200, 'presenter'))
        self.assertNotIn('authorization', body['headers'])  # 路由層登入不外送密碼
        self.assertEqual(self.req('GET', '/invest-class/game-929/host.html', router=router)[0], 401)
        # 狀態／講稿 API 由應用驗房間，路由只放行列出的方法
        self.assertEqual(self.req('PUT', '/invest-class/presenter-sync/api/state', b'{}', router=router)[0], 200)
        self.assertEqual(self.req('PUT', '/invest-class/presenter-sync/api/notes', b'{}', router=router)[0], 405)

    def test_misdirected_host_redirect_rewrite_and_streaming(self):
        self.assertEqual(self.req('GET', '/invest-class/game-929/player.html', headers={'Host': 'evil.example'})[0], 421)
        status, _, response = self.req('GET', '/invest-class/game-929/player.html?redirect=1')
        self.assertEqual(status, 302)
        self.assertEqual(response.getheader('Location'), f'https://{HOST}/invest-class/game-929/')
        status, body, _ = self.req('GET', '/invest-class/game-929/api/state?stream=1')
        self.assertEqual((status, body), (200, b'tick1tick2'))
        self.assertEqual(self.req('GET', '/invest-class/game-929/player.html',
                                  headers={'Upgrade': 'websocket', 'Connection': 'Upgrade'})[0], 400)

    def test_only_exact_mcp_endpoint_is_forwarded_and_logs_no_secret(self):
        token = self.token
        status, body, _ = self.req('POST', f'/mcp/{token}', b'{}', {'Content-Type': 'application/json'})
        self.assertEqual((status, body['upstream'], body['path']), (200, 'mcp', f'/mcp/{token}'))
        hits = self.upstreams['mcp'].hits
        self.assertEqual(self.req('PUT', f'/mcp/{token}', b'{}')[0], 405)
        for path in (f'/mcp/{token}?q=leak', f'/mcp/{token}/x', f'/mcp/{token}x', '/mcp/', '/mcp/other-' + 'a' * 40,
                     f'/mcp/{token[:-1]}', '/mcp'):
            with self.subTest(path=path[:12]):
                self.assertEqual(self.req('POST', path, b'{}')[0], 404)
        self.assertEqual(self.upstreams['mcp'].hits, hits)  # 不是確切端點就不轉交
        self.req('GET', '/invest-class/game-929/player.html?student=secret-query-value')
        logged = self.stderr.getvalue()
        self.assertIn('"route":"mcp"', logged)
        for leak in (token, '/mcp/', 'secret-query-value', 'player.html', 'invest-class'):
            self.assertNotIn(leak, logged)

    def test_upstream_down_is_502(self):
        data = json.loads(json.dumps(self.data))
        data['upstreams']['pen'] = '127.0.0.1:1'
        router = self.make_router(data)
        self.assertEqual(self.req('GET', '/invest-class/api/pen-game/state', router=router)[0], 502)

    def test_mcp_route_without_token_file_refuses_to_start(self):
        data = json.loads(json.dumps(self.data))
        data.pop('mcp_token_file')
        with self.assertRaises(public_router.ConfigError):
            public_router.make_server(data, port=0)
        token_file = Path(self.tmp.name) / 'loose-token'
        token_file.write_text(self.token)
        token_file.chmod(0o644)
        data['mcp_token_file'] = str(token_file)
        with self.assertRaises(public_router.ConfigError):
            public_router.make_server(data, port=0)


class RouteConfigValidation(unittest.TestCase):
    def base(self):
        return json.loads(TEMPLATE.read_text(encoding='utf-8'))

    def assertRejected(self, data):
        with self.assertRaises(public_router.ConfigError):
            public_router.load_routes(data)

    def test_template_is_valid_and_summary_has_no_secret(self):
        table = public_router.load_routes(self.base())
        summary = public_router.summarize(table)
        self.assertIn('/mcp/<secret>', summary)
        self.assertIn('/invest-class/game-929/real-v2/api/guess\tPOST\tapp', summary)
        self.assertIn('/invest-class/materials/pen-game-control.html\tGET,HEAD,POST\tclosed', summary)
        self.assertIn('/invest-class/api/pen-game/state\tGET\tpublic\t127.0.0.1:8793/api/pen-game/state', summary)
        self.assertNotIn('\t/api/', summary)
        self.assertEqual(table['listen'], ('127.0.0.1', 18200))
        for port in ('18080', '18081', ':3000', '8088', '8443'):
            self.assertNotIn(port, summary)
        self.assertIn('/industry-map/\tGET,HEAD\tclosed\t-', summary)

    def test_rejects_catch_all_prefixes_non_loopback_and_mcp_misuse(self):
        data = self.base()
        data['routes'].append({'id': 'all', 'upstream': 'pen', 'methods': ['GET'], 'access': 'public', 'paths': ['/']})
        self.assertRejected(data)
        data = self.base()
        data['routes'].append({'id': 'pfx', 'upstream': 'pen', 'methods': ['GET'], 'access': 'public', 'prefix': '/invest-class/'})
        self.assertRejected(data)
        for path in ('/api/pen-game/state', '/api/', '/other/x', '/invest-class', '/mcp/x'):
            data = self.base()
            data['routes'].append({'id': 'rootapi', 'upstream': 'pen', 'methods': ['GET'], 'access': 'public', 'paths': [path]})
            self.assertRejected(data)  # 公開路徑只能在 /invest-class/ 或 /industry-map/ 底下
        data = self.base()
        data['routes'].append({'id': 'multi', 'upstream': 'pen', 'methods': ['GET'], 'access': 'public',
                               'paths': ['/invest-class/a', '/invest-class/b'], 'upstream_path': '/api/x'})
        self.assertRejected(data)
        data = self.base()
        data['routes'].append({'id': 'mcp2', 'mcp_endpoint': True, 'upstream': 'mcp', 'methods': ['POST'], 'access': 'public'})
        self.assertRejected(data)
        data = self.base()
        data['upstreams']['pen'] = '10.0.0.5:8793'
        self.assertRejected(data)
        data = self.base()
        data['listen']['host'] = '0.0.0.0'
        self.assertRejected(data)
        data = self.base()
        data['routes'].append({'id': 'mcp3', 'upstream': 'mcp', 'methods': ['GET'], 'access': 'public', 'paths': ['/invest-class/x']})
        self.assertRejected(data)
        data = self.base()
        data['routes'].append({'id': 'dup', 'upstream': 'pen', 'methods': ['GET'], 'access': 'public',
                               'paths': ['/invest-class/api/pen-game/state']})
        self.assertRejected(data)
        data = self.base()
        data['upstreams']['pen'] = '127.0.0.1:18200'
        self.assertRejected(data)  # 不可指回自己

    def test_forbidden_ports_cannot_be_upstream_or_entry(self):
        for port in (18080, 18081, 3000, 8088, 8443):
            for name in ('pen', 'mcp', 'materials'):
                with self.subTest(port=port, name=name):
                    data = self.base()
                    data['upstreams'][name] = f'127.0.0.1:{port}'
                    self.assertRejected(data)
            data = self.base()
            data['upstreams']['pd'] = f'localhost:{port}'
            self.assertRejected(data)  # 就算沒有路由引用也不准宣告
        for port in (18080, 18470, 8443, 0):
            data = self.base()
            data['listen']['port'] = port
            self.assertRejected(data)  # 入口只能是 18200

    def test_credentials_file_must_be_private(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'logins'
            path.write_text('u:' + public_router.hash_password('x' * 12, iterations=1000) + '\n')
            path.chmod(0o644)
            with self.assertRaises(public_router.ConfigError):
                public_router.load_credentials(str(path))
            os.chmod(path, 0o600)
            self.assertIn('u', public_router.load_credentials(str(path)))


if __name__ == '__main__':
    unittest.main(verbosity=1)
