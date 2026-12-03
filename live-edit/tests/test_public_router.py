#!/usr/bin/env python3
"""OPS-54 公開路由離線測試（雙層 fixture）。

第一層：本路由（正式角色 127.0.0.1:18200）。
第二層：假 P4 課程 origin（正式角色 127.0.0.1:18201）——自己驗主持／講者／玩家授權，
        並在內部把 /invest-class/api/pen-game/state 映射到假 879x 的舊路徑 /api/pen-game/state。
路由只認識 origin，不知道 879x 的埠；測試核對送到 origin 的是原 path、認證原樣保留。
全部臨時 loopback 埠，不碰實機。
"""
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
RESTRICTED = ('host.html', '/api/host', '/api/host/action', '/presenter-sync/', '/api/me', '/api/order',
              '/api/judgment', '/api/main/choice', '/api/guess')


def start(server):
    threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
    return server


class Recorder(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, handler, name):
        super().__init__(('127.0.0.1', 0), handler)
        self.name, self.seen = name, []


class Base(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def reply(self, status, payload, extra=()):
        data = json.dumps(payload).encode()
        self.send_response(status)
        for key, value in extra:
            self.send_header(key, value)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def body(self):
        length = int(self.headers.get('Content-Length') or 0)
        return self.rfile.read(length) if length else b''


class Internal(Base):
    """假 879x：只有課程 origin 會打到這裡。"""

    def handle_any(self):
        self.server.seen.append((self.command, self.path))
        self.reply(200, {'internal': self.server.name, 'path': self.path})

    do_GET = do_HEAD = do_POST = do_PUT = handle_any


class CourseOrigin(Base):
    """假 P4 唯一課程 origin（18201 角色）。"""

    def handle_any(self):
        body = self.body()
        headers = {k.lower(): v for k, v in self.headers.items()}
        self.server.seen.append({'method': self.command, 'path': self.path, 'headers': headers})
        path = self.path.split('?')[0]
        if any(marker in path for marker in RESTRICTED) and headers.get('cookie') != 'course-auth=ok':
            return self.reply(403, {'origin': 'courses', 'error': 'course auth required'})
        if path.endswith('player.html') and 'redirect=1' in self.path:
            return self.reply(302, {}, [('Location', f'http://127.0.0.1:{self.server.server_address[1]}/invest-class/game-929/')])
        if path.endswith('/api/state') and 'stream=1' in self.path:
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain')
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            for piece in (b'tick1', b'tick2'):
                self.wfile.write(b'%x\r\n%s\r\n' % (len(piece), piece))
            self.wfile.write(b'0\r\n\r\n')
            return
        internal = None
        if path == '/invest-class/api/pen-game/state':
            # P4 內部映射到舊路徑；Ops 路由完全不知道這段。
            pen = self.server.internal['pen']
            connection = http.client.HTTPConnection('127.0.0.1', pen.server_address[1], timeout=5)
            connection.request('GET', '/api/pen-game/state')
            internal = json.loads(connection.getresponse().read())
            connection.close()
        self.reply(200, {'origin': 'courses', 'method': self.command, 'path': self.path, 'headers': headers,
                         'body': body.decode('utf-8', 'replace'), 'internal': internal})

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = handle_any


class Mcp(Base):
    def handle_any(self):
        self.body()
        self.server.seen.append((self.command, self.path))
        self.reply(200, {'origin': 'mcp', 'path': self.path})

    do_GET = do_POST = do_PUT = do_DELETE = handle_any


class Router(unittest.TestCase):
    def serve(self, server):
        start(server)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def setUp(self):
        self.internal = {name: self.serve(Recorder(Internal, name)) for name in ('pen', 'game929', 'presenter')}
        self.origin = self.serve(Recorder(CourseOrigin, 'courses'))
        self.origin.internal = self.internal
        self.mcp = self.serve(Recorder(Mcp, 'mcp'))
        self.tmp = tempfile.TemporaryDirectory(prefix='ops54-router-')
        self.addCleanup(self.tmp.cleanup)
        self.token = secrets.token_urlsafe(32)  # 測試用隨機值
        token_file = Path(self.tmp.name) / 'mcp-token'
        token_file.write_text(self.token + '\n')
        token_file.chmod(0o600)
        data = json.loads(TEMPLATE.read_text(encoding='utf-8'))
        data['mcp_token_file'] = str(token_file)
        self.data = data
        self.stderr = io.StringIO()
        redirect = contextlib.redirect_stderr(self.stderr)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        self.router = self.make_router(data)

    def make_router(self, data):
        server = public_router.make_server(data, port=0, _test_upstreams={
            'courses': ('127.0.0.1', self.origin.server_address[1]),
            'mcp': ('127.0.0.1', self.mcp.server_address[1])})
        return self.serve(server)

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

    def internal_hits(self):
        return sum(len(server.seen) for server in self.internal.values())

    def test_template_matches_p4_interface(self):
        self.assertEqual(self.data['upstreams'], {'courses': '127.0.0.1:18201', 'mcp': '127.0.0.1:18209'})
        table = public_router.load_routes(self.data)
        self.assertEqual(table['listen'], ('127.0.0.1', 18200))
        self.assertEqual({r.upstream for r in table['exact'].values()}, {('127.0.0.1', 18201)})
        paths = {p for p, _ in table['exact']}
        self.assertIn('/invest-class/api/pen-game/state', paths)
        for banned in ('/api/pen-game/state', '/api/pen-game/control', '/api/pen-game/action',
                       '/invest-class/materials/pen-game-control.html', '/invest-class/api/pen-game/control',
                       '/invest-class/api/pen-game/action'):
            self.assertNotIn(banned, paths)
        self.assertEqual(table['mcp'].upstream, ('127.0.0.1', 18209))

    def test_every_listed_path_reaches_origin_with_original_path(self):
        table = public_router.load_routes(self.data)
        auth = {'Cookie': 'course-auth=ok'}
        for (path, method), route in sorted(table['exact'].items()):
            if route.access == 'closed':
                continue
            with self.subTest(path=path, method=method):
                before = len(self.origin.seen)
                status, _, _ = self.req(method, path + '?q=1', b'{}' if method in ('POST', 'PUT') else None, auth)
                self.assertEqual(status, 200)
                self.assertEqual(len(self.origin.seen), before + 1)
                seen = self.origin.seen[-1]
                self.assertEqual((seen['method'], seen['path']), (method, path + '?q=1'))  # 原 path、不改寫
                self.assertEqual(seen['headers']['cookie'], 'course-auth=ok')

    def test_pen_state_goes_through_origin_not_directly_to_internal(self):
        status, body, _ = self.req('GET', '/invest-class/api/pen-game/state?room=2')
        self.assertEqual(status, 200)
        self.assertEqual((body['origin'], body['path']), ('courses', '/invest-class/api/pen-game/state?room=2'))
        self.assertEqual(body['internal'], {'internal': 'pen', 'path': '/api/pen-game/state'})  # 映射只在 P4 內
        self.assertEqual(self.internal['pen'].seen, [('GET', '/api/pen-game/state')])
        hits = len(self.origin.seen)
        for path in ('/api/pen-game/state', '/api/pen-game/control', '/api/pen-game/action', '/api/',
                     '/invest-class/api/pen-game/control', '/invest-class/api/pen-game/action',
                     '/invest-class/materials/pen-game-control.html'):
            for method in ('GET', 'POST'):
                with self.subTest(path=path, method=method):
                    self.assertEqual(self.req(method, path, b'' if method == 'POST' else None)[0], 404)
        self.assertEqual(len(self.origin.seen), hits)
        self.assertEqual(self.internal['pen'].seen, [('GET', '/api/pen-game/state')])

    def test_host_presenter_and_player_auth_stays_with_origin(self):
        for method, path in (('GET', '/invest-class/game-929/api/host'),
                             ('POST', '/invest-class/game-929/real-v2/api/host/action'),
                             ('GET', '/invest-class/presenter-sync/deck.html'),
                             ('PUT', '/invest-class/presenter-sync/api/state'),
                             ('GET', '/invest-class/game-929/real-v2/api/me'),
                             ('POST', '/invest-class/game-929/api/order')):
            with self.subTest(path=path):
                body = b'{}' if method in ('POST', 'PUT') else None
                self.assertEqual(self.req(method, path, body)[0], 403)  # 匿名：origin 拒絕
                self.assertEqual(self.req(method, path, body, {'Cookie': 'course-auth=ok'})[0], 200)

    def test_p4_pair_brochure_pdf_get_head_forwarded_neighbors_closed(self):
        pdf = '/invest-class/materials/brochure-2026-09-20.pdf'
        for method in ('GET', 'HEAD'):
            before = len(self.origin.seen)
            self.assertEqual(self.req(method, pdf)[0], 200)
            self.assertEqual(len(self.origin.seen), before + 1)
            self.assertEqual((self.origin.seen[-1]['method'], self.origin.seen[-1]['path']), (method, pdf))
        status, _, response = self.req('POST', pdf, b'')
        self.assertEqual((status, response.getheader('Allow')), (405, 'GET, HEAD'))
        hits = len(self.origin.seen)
        for path in ('/invest-class/materials/brochure-2026-09-21.pdf', '/invest-class/materials/brochure.pdf',
                     '/invest-class/materials/brochure-2026-09-20.pdf.bak', '/invest-class/materials/brochure-2026-09-20.PDF',
                     '/invest-class/materials/brochure-2026-09-20.pdf/', '/invest-class/materials/', '/invest-class/brochure-2026-09-20.pdf',
                     '/invest-class/materials/%E6%8B%9B%E7%94%9F.pdf'):
            for method in ('GET', 'HEAD'):
                with self.subTest(path=path, method=method):
                    self.assertEqual(self.req(method, path)[0], 404)
        self.assertEqual(len(self.origin.seen), hits)  # 鄰近未知檔都不轉交

    def test_p4_pair_presenter_pages_get_needs_auth_head_not_sent(self):
        for page in ('deck.html', 'notes.html'):
            path = '/invest-class/presenter-sync/' + page
            with self.subTest(page=page):
                self.assertEqual(self.req('GET', path)[0], 403)                           # 匿名：origin 拒絕
                self.assertEqual(self.req('GET', path, headers={'Cookie': 'course-auth=ok'})[0], 200)
                hits = len(self.origin.seen)
                status, _, response = self.req('HEAD', path, headers={'Cookie': 'course-auth=ok'})
                self.assertEqual((status, response.getheader('Allow')), (405, 'GET'))
                self.assertEqual(len(self.origin.seen), hits)                            # HEAD 不送 P4

    def test_r1_m1_host_pages_are_not_public_on_18200(self):
        hits = len(self.origin.seen)
        for path in ('/invest-class/game-929/host.html', '/invest-class/game-929/real-v2/host.html'):
            for headers in (None, {'Cookie': 'course-auth=ok'}):
                with self.subTest(path=path, headers=headers):
                    self.assertEqual(self.req('GET', path, headers=headers)[0], 404)
        self.assertEqual(len(self.origin.seen), hits)

    def test_r1_m10_token_rotation_needs_router_reload_and_old_endpoint_stops(self):
        old = self.token
        new = secrets.token_urlsafe(32)
        Path(self.data['mcp_token_file']).write_text(new + '\n')
        reloaded = self.make_router(self.data)  # 卡片：換檔後重載 router 與 MCP
        hits = len(self.mcp.seen)
        self.assertEqual(self.req('POST', f'/mcp/{old}', b'{}', router=reloaded)[0], 404)
        self.assertEqual(len(self.mcp.seen), hits)  # 舊端點不再轉交
        self.assertEqual(self.req('POST', f'/mcp/{new}', b'{}', router=reloaded)[0], 200)
        # 未重載的舊 router 仍拿舊值：證明卡片必須重載
        self.assertEqual(self.req('POST', f'/mcp/{new}', b'{}')[0], 404)

    def test_preserves_host_origin_authorization_and_strips_identity_spoofing(self):
        status, body, _ = self.req('POST', '/invest-class/game-929/api/order', b'{"q":1}', {
            'Cookie': 'course-auth=ok', 'Authorization': 'Bearer player-token', 'Origin': f'https://{HOST}',
            'Tailscale-User-Login': 'spoof@example.com', 'X-Forwarded-For': '1.2.3.4', 'Content-Type': 'application/json'})
        headers = body['headers']
        self.assertEqual(status, 200)
        self.assertEqual(body['body'], '{"q":1}')
        self.assertEqual(headers['host'], HOST)
        self.assertEqual(headers['origin'], f'https://{HOST}')
        self.assertEqual(headers['authorization'], 'Bearer player-token')
        self.assertEqual(headers['x-forwarded-proto'], 'https')
        self.assertNotIn('tailscale-user-login', headers)
        self.assertNotIn('x-forwarded-for', headers)

    def test_wrong_method_unknown_path_and_prefix_fallthrough_are_refused(self):
        status, _, response = self.req('POST', '/invest-class/game-929/api/state')
        self.assertEqual((status, response.getheader('Allow')), (405, 'GET'))
        self.assertEqual(self.req('DELETE', '/invest-class/game-929/player.html')[0], 405)
        self.assertEqual(self.req('PUT', '/invest-class/presenter-sync/api/notes', b'{}')[0], 405)
        hits = len(self.origin.seen)
        for path in ('/', '/invest-class/', '/invest-class/game-929/live/', '/invest-class/game-929/real/',
                     '/invest-class/game-929/player.html/../host.html', '/invest-class/game-929/%2e%2e/x',
                     '/invest-class/game-929//player.html', '/invest-class/materials/', '/api/', '/api/x',
                     '/invest-class/game-929/player.htm', '/private/notes.md', '/self-media/', '/.git/config',
                     '/invest-class/game-929', '/invest-class/api/', '/industry', '/industry-map/',
                     '/invest-class/materials/secret-draft.md'):
            with self.subTest(path=path):
                self.assertEqual(self.req('GET', path)[0], 404)
        self.assertEqual(len(self.origin.seen), hits)  # 未列路徑不轉交

    def test_misdirected_host_redirect_rewrite_and_streaming(self):
        self.assertEqual(self.req('GET', '/invest-class/game-929/player.html', headers={'Host': 'evil.example'})[0], 421)
        status, _, response = self.req('GET', '/invest-class/game-929/player.html?redirect=1')
        self.assertEqual(status, 302)
        self.assertEqual(response.getheader('Location'), f'https://{HOST}/invest-class/game-929/')
        status, body, _ = self.req('GET', '/invest-class/game-929/api/state?stream=1')
        self.assertEqual((status, body), (200, b'tick1tick2'))
        self.assertEqual(self.req('GET', '/invest-class/game-929/player.html',
                                  headers={'Upgrade': 'websocket', 'Connection': 'Upgrade'})[0], 400)

    def test_only_exact_mcp_endpoint_is_forwarded_and_never_to_course_origin(self):
        token = self.token
        status, body, _ = self.req('POST', f'/mcp/{token}', b'{}', {'Content-Type': 'application/json'})
        self.assertEqual((status, body['origin'], body['path']), (200, 'mcp', f'/mcp/{token}'))
        mcp_hits, origin_hits = len(self.mcp.seen), len(self.origin.seen)
        self.assertEqual(self.req('PUT', f'/mcp/{token}', b'{}')[0], 405)
        for path in (f'/mcp/{token}?q=leak', f'/mcp/{token}/x', f'/mcp/{token}x', '/mcp/', '/mcp/other-' + 'a' * 40,
                     f'/mcp/{token[:-1]}', '/mcp'):
            with self.subTest(path=path[:12]):
                self.assertEqual(self.req('POST', path, b'{}')[0], 404)
        self.assertEqual((len(self.mcp.seen), len(self.origin.seen)), (mcp_hits, origin_hits))
        self.req('GET', '/invest-class/game-929/player.html?student=secret-query-value')
        logged = self.stderr.getvalue()
        self.assertIn('"route":"mcp"', logged)
        for leak in (token, '/mcp/', 'secret-query-value', 'player.html', 'invest-class'):
            self.assertNotIn(leak, logged)

    def test_login_mode_still_fails_closed_then_requires_credentials(self):
        data = json.loads(json.dumps(self.data))
        for route in data['routes']:
            if route['id'] == 'presenter-pages':
                route['access'] = 'login'
        self.assertEqual(self.req('GET', '/invest-class/presenter-sync/deck.html', router=self.make_router(data))[0], 404)
        credentials = Path(self.tmp.name) / 'logins'
        password = secrets.token_urlsafe(16)
        credentials.write_text('speaker:' + public_router.hash_password(password, iterations=1000) + '\n')
        credentials.chmod(0o600)
        data['login']['credentials_file'] = str(credentials)
        router = self.make_router(data)
        status, _, response = self.req('GET', '/invest-class/presenter-sync/deck.html', router=router)
        self.assertEqual(status, 401)
        self.assertIn('Basic', response.getheader('WWW-Authenticate'))
        good = base64.b64encode(f'speaker:{password}'.encode()).decode()
        status, body, _ = self.req('GET', '/invest-class/presenter-sync/notes.html', router=router,
                                   headers={'Authorization': 'Basic ' + good, 'Cookie': 'course-auth=ok'})
        self.assertEqual(status, 200)
        self.assertNotIn('authorization', body['headers'])  # 路由層登入不外送密碼；課程 cookie 照轉

    def test_origin_down_is_502_without_fallback(self):
        router = self.serve(public_router.make_server(self.data, port=0, _test_upstreams={
            'courses': ('127.0.0.1', 1), 'mcp': ('127.0.0.1', self.mcp.server_address[1])}))
        self.assertEqual(self.req('GET', '/invest-class/api/pen-game/state', router=router)[0], 502)
        self.assertEqual(self.internal_hits(), 0)

    def test_mcp_route_without_valid_token_file_refuses_to_start(self):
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
        with self.assertRaises(public_router.ConfigError):
            public_router.make_server(self.data, port=0, _test_upstreams={'courses': ('10.0.0.1', 18201)})


class P4PairedTable(unittest.TestCase):
    """與 P4 d4947cf7 的 scripts/course-live/site/outer-routes.json 快照逐 path＋method 比對。"""

    SNAPSHOT = Path(__file__).resolve().parent / 'p4-outer-routes-d4947cf7.json.snapshot'

    def test_template_matches_fixed_p4_outer_routes_exactly(self):
        import compare_p4_routes
        diffs, n_ops, n_p4 = compare_p4_routes.compare(TEMPLATE, self.SNAPSHOT)
        self.assertEqual(diffs, [])
        self.assertEqual(n_ops, n_p4)
        snapshot = json.loads(self.SNAPSHOT.read_text(encoding='utf-8'))
        self.assertIn('c118d15c', snapshot['basedOn'])

    def test_compare_tool_reports_the_four_known_gaps_on_old_template(self):
        import compare_p4_routes
        old = json.loads(TEMPLATE.read_text(encoding='utf-8'))
        old['routes'] = [r for r in old['routes'] if r['id'] != 'materials-brochure']
        for route in old['routes']:
            if route['id'] == 'presenter-pages':
                route['methods'] = ['GET', 'HEAD']
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as handle:
            json.dump(old, handle)
        self.addCleanup(os.unlink, handle.name)
        diffs, _, _ = compare_p4_routes.compare(handle.name, self.SNAPSHOT)
        self.assertEqual(sorted(diffs), sorted([
            ('GET', '/invest-class/materials/brochure-2026-09-20.pdf', None, 'public'),
            ('HEAD', '/invest-class/materials/brochure-2026-09-20.pdf', None, 'public'),
            ('HEAD', '/invest-class/presenter-sync/deck.html', 'app', None),
            ('HEAD', '/invest-class/presenter-sync/notes.html', 'app', None)]))


class RouteConfigValidation(unittest.TestCase):
    def base(self):
        return json.loads(TEMPLATE.read_text(encoding='utf-8'))

    def assertRejected(self, data):
        with self.assertRaises(public_router.ConfigError):
            public_router.load_routes(data)

    def route(self, **entry):
        data = self.base()
        data['routes'].append(dict({'id': 'extra', 'upstream': 'courses', 'methods': ['GET'], 'access': 'public'}, **entry))
        return data

    def test_template_is_valid_and_summary_has_no_secret_or_banned_port(self):
        table = public_router.load_routes(self.base())
        self.assertEqual(table['timeouts'], {'courses': 60.0, 'mcp': 960.0})  # MCP 同步 build／publish 等得到結果
        summary = public_router.summarize(table)
        self.assertIn('/mcp/<secret>', summary)
        self.assertIn('/invest-class/game-929/real-v2/api/guess\tPOST\tapp\t127.0.0.1:18201', summary)
        self.assertIn('/invest-class/api/pen-game/state\tGET\tpublic\t127.0.0.1:18201', summary)
        self.assertIn('/industry-map/\tGET,HEAD\tclosed', summary)
        self.assertNotIn('\t/api/', summary)
        for port in ('18080', '18081', ':3000', '8088', '8443', ':879'):
            self.assertNotIn(port, summary)

    def test_course_upstream_must_be_p4_origin_only(self):
        for value in ('127.0.0.1:8793', '127.0.0.1:8794', '127.0.0.1:8797', '127.0.0.1:8798', '127.0.0.1:18202',
                      'localhost:18201', '127.0.0.1:18200'):
            data = self.base()
            data['upstreams']['courses'] = value
            with self.subTest(value=value):
                self.assertRejected(data)
        for name in ('pen', 'game929', 'fallback', 'static'):
            data = self.base()
            data['upstreams'][name] = '127.0.0.1:8793'
            with self.subTest(name=name):
                self.assertRejected(data)  # 不准另宣告直連上游或 fallback
        data = self.base()
        data['upstreams']['courses'] = None
        table = public_router.load_routes(data)
        self.assertEqual({r.access for r in table['exact'].values()}, {'closed'})

    def test_rejects_catch_all_prefix_root_api_rewrite_and_mcp_misuse(self):
        self.assertRejected(self.route(paths=['/']))
        self.assertRejected(self.route(prefix='/invest-class/'))
        for path in ('/api/pen-game/state', '/api/', '/other/x', '/invest-class', '/mcp/x'):
            with self.subTest(path=path):
                self.assertRejected(self.route(paths=[path]))
        self.assertRejected(self.route(paths=['/invest-class/x'], upstream_path='/api/pen-game/state'))
        self.assertRejected(self.route(mcp_endpoint=True, upstream='mcp', methods=['POST']))
        self.assertRejected(self.route(upstream='mcp', paths=['/invest-class/x']))
        self.assertRejected(self.route(paths=['/invest-class/api/pen-game/state']))  # 重複
        data = self.base()
        data['listen']['host'] = '0.0.0.0'
        self.assertRejected(data)

    def test_r1_m2_internal_pages_listener_and_mcp_upstream_are_locked(self):
        for path in ('/invest-class/api/pen-game/control', '/invest-class/api/pen-game/action',
                     '/invest-class/materials/pen-game-control.html', '/invest-class/game-929/host.html',
                     '/invest-class/game-929/real-v2/host.html', '/invest-class/api/pen-game/control/x'):
            for access in ('public', 'app', 'login'):
                with self.subTest(path=path, access=access):
                    self.assertRejected(self.route(paths=[path], access=access, methods=['GET', 'POST']))
        for value in ('127.0.0.1:8793', '127.0.0.1:18210', '127.0.0.1:9999', 'localhost:18209'):
            data = self.base()
            data['upstreams']['mcp'] = value
            with self.subTest(mcp=value):
                self.assertRejected(data)
        for host in ('::1', 'localhost', '0.0.0.0'):
            data = self.base()
            data['listen']['host'] = host
            with self.subTest(host=host):
                self.assertRejected(data)

    def test_forbidden_ports_cannot_be_upstream_entry_or_mcp(self):
        for port in (18080, 18081, 3000, 8088, 8443, 18200, 18201):
            data = self.base()
            data['upstreams']['mcp'] = f'127.0.0.1:{port}'
            with self.subTest(mcp=port):
                self.assertRejected(data)
        for port in (18080, 18081, 3000, 8088, 8443):
            data = self.base()
            data['upstreams']['courses'] = f'127.0.0.1:{port}'
            with self.subTest(courses=port):
                self.assertRejected(data)
        for port in (18080, 18201, 18470, 8443, 0):
            data = self.base()
            data['listen']['port'] = port
            with self.subTest(listen=port):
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
