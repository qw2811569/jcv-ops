#!/usr/bin/env python3
"""OPS-54 公開入口：Funnel 443 → 本路由 127.0.0.1:18200 → 逐路徑＋方法「原 path」轉給 P4 唯一課程 origin 127.0.0.1:18201。

課程 879x 等內部上游、舊路徑映射與課程授權全由 P4 在 18201 處理；本路由不直連、不改寫 path、不 fallback。

預設拒絕：只有路由表明列的「精確路徑＋方法」才轉送，公開路徑只能在 /invest-class/ 或 /industry-map/ 底下；
MCP 只轉「確切的」/mcp/<token>（路由載入同一個 token 檔比對），其他 /mcp/ 子路徑一律 404。
不兜底任何前綴或 /。PD（18080、18081、3000）、Q002（8088、8443）不得作為上游，設定載入時即拒絕。

存取模式：
- public：公開（學生頁、輪詢狀態、加入遊戲）。
- app：放行到上游，由應用自己驗玩家／主持／房間（cookie、Authorization 原樣轉送）。
- login：路由層 HTTP Basic 登入；憑證檔未設定就整條關閉（fail closed）。轉送前移除 Authorization。
- closed：一律 404（內部限定、或資料未備）。上游未設定（null）的路由也視同 closed。

記錄只寫 route ID、方法、狀態碼、耗時；不寫路徑、query、標頭或內容（/mcp/<token> 不會進 log）。
"""
import argparse
import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import socket
import stat
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

METHODS = ('GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS')
ACCESS = ('public', 'app', 'login', 'closed')
MCP_PREFIX = '/mcp/'
ENTRY_PORT = 18200  # Funnel 443 的唯一目的地（HA 12/3 更正）
COURSE_ORIGIN = '127.0.0.1:18201'  # P4 #154：18200 後唯一的課程 origin
MCP_UPSTREAM = '127.0.0.1:18209'   # 與 mcp_server 固定 listener 配對
# 不論設定怎麼寫都不准進公開清單：P4 內部主持／控制頁與 API（沒有受控主持頁前，host.html 也不開）。
DENIED_PUBLIC = (
    re.compile(r'/host\.html$'),
    re.compile(r'pen-game-control'),
    re.compile(r'/pen-game/(control|action)(/|$)'),
)
# PD 靜態（18080）、PD 區網登入（18081）、PD API（3000）、Q002 bridge（8088）、Funnel 8443：永不公開、不轉送。
FORBIDDEN_PORTS = frozenset({18080, 18081, 3000, 8088, 8443})
PUBLIC_PREFIXES = ('/invest-class/', '/industry-map/')
TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{32,256}$')
HOP_BY_HOP = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'te',
              'trailer', 'trailers', 'transfer-encoding', 'upgrade', 'proxy-connection'}
LOOPBACK_HOSTS = ('127.0.0.1', '::1', 'localhost')
PATH_CHARS = re.compile(r"^/[A-Za-z0-9._~!$&'()*+,;=:@/%-]*$")
BAD_ENCODED = re.compile(r'%(2f|5c|00|2e)', re.I)


def log(**fields):
    fields = {'t': time.strftime('%Y-%m-%dT%H:%M:%S%z'), **fields}
    print(json.dumps(fields, separators=(',', ':')), file=sys.stderr, flush=True)


class ConfigError(ValueError):
    pass


def _owner_private(path):
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ConfigError('login credentials file must be a 0600 regular file owned by this user')


def hash_password(password, salt=None, iterations=310000):
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, iterations)
    return 'pbkdf2_sha256$%d$%s$%s' % (iterations, base64.b64encode(salt).decode(),
                                       base64.b64encode(digest).decode())


def load_credentials(path):
    _owner_private(path)
    users = {}
    with open(path, encoding='utf-8') as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            user, _, encoded = line.partition(':')
            parts = encoded.split('$')
            if not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', user) or len(parts) != 4 or parts[0] != 'pbkdf2_sha256':
                raise ConfigError('bad credentials line')
            users[user] = (int(parts[1]), base64.b64decode(parts[2]), base64.b64decode(parts[3]))
    if not users:
        raise ConfigError('credentials file has no users')
    return users


def check_basic(header, users):
    if not users or not header or not header.startswith('Basic '):
        return False
    try:
        user, _, password = base64.b64decode(header[6:], validate=True).decode('utf-8').partition(':')
    except (ValueError, UnicodeDecodeError):
        return False
    record = users.get(user)
    if record is None:
        hashlib.pbkdf2_hmac('sha256', password.encode(), b'0' * 16, 100000)  # 拉平時間差
        return False
    iterations, salt, digest = record
    return hmac.compare_digest(hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, iterations), digest)


class Route:
    def __init__(self, rid, path, methods, access, upstream, upstream_name, is_mcp=False):
        self.id, self.path, self.methods, self.access = rid, path, tuple(methods), access
        self.upstream, self.upstream_name, self.is_mcp = upstream, upstream_name, is_mcp


def load_token(path):
    try:
        info = os.lstat(path)
    except OSError:
        raise ConfigError('MCP token file missing')
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ConfigError('MCP token file must be a 0600 regular file owned by this user')
    with open(path, encoding='ascii') as handle:
        token = handle.read().strip()
    if not TOKEN_RE.fullmatch(token):
        raise ConfigError('MCP token file content is not a valid token')
    return token


def parse_upstream(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r'(127\.0\.0\.1|localhost|\[::1\]):\d{1,5}', value):
        raise ConfigError('upstream must be a loopback host:port')
    host, _, port = value.rpartition(':')
    port = int(port)
    if not 0 < port < 65536:
        raise ConfigError('bad upstream port')
    if port in FORBIDDEN_PORTS or port == ENTRY_PORT:
        raise ConfigError('upstream port is forbidden (PD / Q002 / entry itself)')
    return host.strip('[]'), port


def _clean_path(full):
    return (isinstance(full, str) and full.startswith('/') and '//' not in full and '/./' not in full
            and '/../' not in full and not full.endswith('/..') and not full.endswith('/.')
            and PATH_CHARS.match(full) is not None and '%' not in full)


def load_routes(data):
    """驗證路由設定並展開成 {精確路徑: Route}；任何可疑設定都拒絕啟動。"""
    if not isinstance(data, dict):
        raise ConfigError('route config must be an object')
    origin = data.get('public_origin', '')
    parts = urlsplit(origin)
    if parts.scheme != 'https' or not parts.hostname or parts.path not in ('', '/'):
        raise ConfigError('public_origin must be https://host')
    listen = data.get('listen', {})
    listen_host, listen_port = listen.get('host', '127.0.0.1'), int(listen.get('port', ENTRY_PORT))
    if listen_host != '127.0.0.1':
        raise ConfigError('router must listen on 127.0.0.1 (the Funnel 443 target)')
    if listen_port != ENTRY_PORT:
        raise ConfigError('router must listen on 127.0.0.1:18200 (the only Funnel 443 target)')
    declared = data.get('upstreams') or {}
    if not isinstance(declared, dict) or set(declared) - {'courses', 'mcp'}:
        raise ConfigError('only two upstreams exist: courses (P4 origin 127.0.0.1:18201) and mcp')
    upstreams = {}
    for name, value in declared.items():
        if name == 'courses' and value not in (None, COURSE_ORIGIN):
            raise ConfigError('courses upstream must be exactly 127.0.0.1:18201 (or null = closed)')
        if name == 'mcp' and value not in (None, MCP_UPSTREAM):
            raise ConfigError('mcp upstream must be exactly 127.0.0.1:18209 (or null = closed)')
        parsed = parse_upstream(value)
        upstreams[name] = parsed
    exact, mcp_route, ids = {}, None, set()
    for entry in data.get('routes', []):
        rid = entry.get('id')
        if not isinstance(rid, str) or not re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,63}', rid) or rid in ids:
            raise ConfigError('route id missing, invalid or duplicated')
        ids.add(rid)
        access = entry.get('access')
        if access not in ACCESS:
            raise ConfigError(f'{rid}: unknown access')
        methods = entry.get('methods') or []
        if not methods or any(m not in METHODS for m in methods):
            raise ConfigError(f'{rid}: methods must be listed explicitly')
        upstream_name = entry.get('upstream')
        if upstream_name not in upstreams:
            raise ConfigError(f'{rid}: upstream not declared')
        upstream = upstreams[upstream_name]
        if upstream is None:
            access = 'closed'
        if 'prefix' in entry:
            raise ConfigError(f'{rid}: prefix routes are not allowed; list exact paths')
        if entry.get('mcp_endpoint') is True:
            if upstream_name != 'mcp' or mcp_route is not None or 'paths' in entry or 'base' in entry \
                    or access != 'public' and upstream is not None:
                raise ConfigError('exactly one mcp_endpoint route to the mcp upstream is allowed')
            mcp_route = Route(rid, MCP_PREFIX + '<secret>', methods, access, upstream, 'mcp', is_mcp=True)
            continue
        if upstream_name == 'mcp':
            raise ConfigError('mcp upstream is only reachable through the mcp_endpoint route')
        base = entry.get('base', '')
        paths = entry.get('paths') or []
        if not paths:
            raise ConfigError(f'{rid}: paths required')
        if 'upstream_path' in entry:
            raise ConfigError(f'{rid}: path rewriting is not allowed; P4 maps paths inside 18201')
        for suffix in paths:
            full = base + suffix if isinstance(suffix, str) and isinstance(base, str) else None
            if not _clean_path(full) or not full.startswith(PUBLIC_PREFIXES):
                raise ConfigError(f'{rid}: public paths must be exact paths under /invest-class/ or /industry-map/')
            if any(pattern.search(full) for pattern in DENIED_PUBLIC) and access != 'closed':
                raise ConfigError(f'{rid}: host/control pages and APIs are never public on 18200')
            for method in methods:
                key = (full, method)
                if key in exact:
                    raise ConfigError(f'{rid}: path+method already routed by {exact[key].id}')
                exact[key] = Route(rid, full, methods, access, upstream, upstream_name)
    accept_hosts = data.get('accept_hosts') or [parts.hostname.lower()]
    if not all(isinstance(h, str) and re.fullmatch(r'[a-z0-9.-]+', h) for h in accept_hosts):
        raise ConfigError('accept_hosts must be plain host names')
    return {'origin': origin.rstrip('/'), 'host': parts.hostname.lower(), 'accept_hosts': set(accept_hosts),
            'listen': (listen_host, listen_port),
            'exact': exact, 'mcp': mcp_route,
            'mcp_token_file': data.get('mcp_token_file'),
            'max_body': int(data.get('max_body_bytes', 8 * 1024 * 1024)),
            'timeout': float(data.get('upstream_timeout', 60)),
            # MCP 的 build／publish 同步執行：等待上限要大於 adapter 逾時（courses 600、self-media 900 秒）
            'timeouts': {name: float(value) for name, value in (data.get('upstream_timeouts') or {}).items()
                         if name in ('courses', 'mcp')},
            'credentials_file': (data.get('login') or {}).get('credentials_file')}


def summarize(table):
    """非秘密路由摘要（給操作卡核對；MCP 只寫前綴）。"""
    rows = {}
    for (path, method), route in table['exact'].items():
        target = '-' if route.upstream is None else '%s:%d' % route.upstream
        rows.setdefault((route.id, path, route.access, target), []).append(method)
    lines = [f'{rid}\t{path}\t{",".join(sorted(methods))}\t{access}\t{up}'
             for (rid, path, access, up), methods in sorted(rows.items(), key=lambda kv: kv[0][1])]
    route = table['mcp']
    if route:
        lines.append(f'{route.id}\t{route.path}\t{",".join(route.methods)}\t{route.access}\t'
                     + ('-' if route.upstream is None else '%s:%d' % route.upstream))
    return '\n'.join(lines)


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'jcv-public'
    sys_version = ''

    def log_message(self, *args):
        pass  # 不記 access log（路徑可能含秘密）。

    def log_error(self, *args):
        pass

    def finish_log(self, route_id, status):
        log(route=route_id, method=self.command if self.command in METHODS else '-', status=status,
            ms=int((time.monotonic() - self.started) * 1000))

    def plain(self, status, route_id, extra=()):
        body = {404: b'not found\n', 405: b'method not allowed\n', 401: b'login required\n',
                400: b'bad request\n', 413: b'too large\n', 421: b'misdirected\n',
                502: b'upstream unavailable\n', 403: b'forbidden\n'}.get(status, b'error\n')
        self.close_connection = True
        self.send_response(status)
        for key, value in extra:
            self.send_header(key, value)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'close')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)
        self.finish_log(route_id, status)

    def match(self, path):
        table = self.server.table
        if path.startswith(MCP_PREFIX):
            route, token = table['mcp'], self.server.mcp_token
            if route is None or token is None:
                return None, ()
            if hmac.compare_digest(path.encode(), (MCP_PREFIX + token).encode()):
                return route, route.methods
            return None, ()
        candidates = [r for (p, m), r in table['exact'].items() if p == path]
        if not candidates:
            return None, ()
        route = table['exact'].get((path, self.command))
        return route, tuple(sorted({m for r in candidates for m in r.methods}))

    def dispatch(self):
        self.started = time.monotonic()
        raw = self.path
        if not raw.startswith('/') or len(raw) > 4096:
            return self.plain(400, 'none')
        path, _, query = raw.partition('?')
        if (not PATH_CHARS.match(path) or BAD_ENCODED.search(path) or '//' in path or '/./' in path
                or '/../' in path or path.endswith('/..') or path.endswith('/.')):
            return self.plain(404, 'none')
        host = (self.headers.get('Host') or '').split(':')[0].lower()
        if host not in self.server.table['accept_hosts'] or len(self.headers.get_all('Host') or []) != 1:
            return self.plain(421, 'none')
        route, allowed = self.match(path)
        if route is None and not allowed:
            return self.plain(404, 'none')
        if route is None:
            any_route = next(r for (p, m), r in self.server.table['exact'].items() if p == path)
            if any_route.access == 'closed' or any_route.upstream is None:
                return self.plain(404, any_route.id)
            return self.plain(405, any_route.id, [('Allow', ', '.join(allowed))])
        if route.access == 'closed' or route.upstream is None:
            return self.plain(404, route.id)
        if self.command not in route.methods:
            return self.plain(405, route.id, [('Allow', ', '.join(route.methods))])
        if route.is_mcp and query:
            return self.plain(404, route.id)
        if (self.headers.get('Upgrade') or '').strip():
            return self.plain(400, route.id)  # 路由表沒有 WebSocket；一律不升級。
        if route.access == 'login':
            users = self.server.users
            if users is None:
                return self.plain(404, route.id)  # 憑證未設定：整條關閉。
            if not check_basic(self.headers.get('Authorization'), users):
                return self.plain(401, route.id, [('WWW-Authenticate', 'Basic realm="jcv-course", charset="UTF-8"')])
        try:
            body = self.read_request_body()
        except ValueError as error:
            return self.plain(error.args[0], route.id)
        self.forward(route, raw, body)  # 原 path＋query，不改寫

    def read_request_body(self):
        transfer = [v.strip().lower() for v in self.headers.get_all('Transfer-Encoding') or []]
        lengths = self.headers.get_all('Content-Length') or []
        if transfer:
            if lengths or transfer != ['chunked']:
                raise ValueError(400)
            body = bytearray()
            while True:
                line = self.rfile.readline(1026)
                if not line.endswith(b'\r\n'):
                    raise ValueError(400)
                size_text = line[:-2].split(b';', 1)[0].strip()
                if not size_text or len(size_text) > 8 or not re.fullmatch(rb'[0-9a-fA-F]+', size_text):
                    raise ValueError(400)
                size = int(size_text, 16)
                if size == 0:
                    while self.rfile.readline(1026) not in (b'\r\n', b''):
                        pass
                    return bytes(body)
                if len(body) + size > self.server.table['max_body']:
                    raise ValueError(413)
                body.extend(self.rfile.read(size))
                if self.rfile.read(2) != b'\r\n':
                    raise ValueError(400)
        if not lengths:
            return None
        if len(lengths) != 1 or not lengths[0].strip().isdigit():
            raise ValueError(400)
        size = int(lengths[0])
        if size > self.server.table['max_body']:
            raise ValueError(413)
        body = self.rfile.read(size)
        if len(body) != size:
            raise ValueError(400)
        return body

    def upstream_headers(self, route, body):
        connection_tokens = {t.strip().lower() for v in self.headers.get_all('Connection') or [] for t in v.split(',')}
        headers = []
        for key, value in self.headers.items():
            lower = key.lower()
            if (lower in HOP_BY_HOP or lower in connection_tokens or lower == 'content-length'
                    or lower.startswith('tailscale-') or lower.startswith('x-forwarded-')
                    or lower in ('forwarded', 'x-real-ip')):
                continue
            if lower == 'authorization' and route.access == 'login':
                continue
            headers.append((key, value))
        headers.append(('X-Forwarded-Proto', 'https'))
        headers.append(('X-Forwarded-Host', self.server.table['host']))
        if body is not None:
            headers.append(('Content-Length', str(len(body))))
        headers.append(('Connection', 'close'))
        return headers

    def rewrite_location(self, value, route):
        host, port = route.upstream
        for prefix in (f'http://{host}:{port}', f'http://localhost:{port}', f'http://127.0.0.1:{port}',
                       f'http://{self.server.table["host"]}'):
            if value.startswith(prefix):
                return self.server.table['origin'] + value[len(prefix):]
        return value

    def forward(self, route, raw_path, body):
        host, port = route.upstream
        timeout = self.server.table['timeouts'].get(route.upstream_name, self.server.table['timeout'])
        connection = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            connection.putrequest(self.command, raw_path, skip_host=True, skip_accept_encoding=True)
            for key, value in self.upstream_headers(route, body):
                connection.putheader(key, value)
            connection.endheaders(body)
            response = connection.getresponse()
        except (OSError, http.client.HTTPException):
            connection.close()
            return self.plain(502, route.id)
        try:
            self.close_connection = True
            self.send_response(response.status, response.reason)
            connection_tokens = {t.strip().lower() for t in (response.getheader('Connection') or '').split(',')}
            length = response.getheader('Content-Length')
            no_body = self.command == 'HEAD' or response.status in (204, 304) or 100 <= response.status < 200
            for key, value in response.getheaders():
                lower = key.lower()
                if lower in HOP_BY_HOP or lower in connection_tokens or lower == 'content-length':
                    continue
                if lower == 'location':
                    value = self.rewrite_location(value, route)
                self.send_header(key, value)
            chunked = False
            if no_body:
                if length is not None:
                    self.send_header('Content-Length', length)
            elif length is not None and length.isdigit():
                self.send_header('Content-Length', length)
            else:
                chunked = True
                self.send_header('Transfer-Encoding', 'chunked')
            self.send_header('Connection', 'close')
            self.end_headers()
            if not no_body:
                while True:
                    piece = response.read1(65536) if hasattr(response, 'read1') else response.read(65536)
                    if not piece:
                        break
                    if chunked:
                        self.wfile.write(b'%x\r\n%s\r\n' % (len(piece), piece))
                    else:
                        self.wfile.write(piece)
                    self.wfile.flush()
                if chunked:
                    self.wfile.write(b'0\r\n\r\n')
            self.finish_log(route.id, response.status)
        except (OSError, http.client.HTTPException):
            self.finish_log(route.id, 'aborted')
        finally:
            connection.close()

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = dispatch


def make_server(data, port=None, _test_upstreams=None):
    """port／_test_upstreams 只供離線測試接臨時埠（CLI 不提供）；正式設定一律 18200 → 18201。"""
    table = load_routes(data)
    if _test_upstreams:
        if set(_test_upstreams) - {'courses', 'mcp'} or any(h != '127.0.0.1' for h, _ in _test_upstreams.values()):
            raise ConfigError('test upstreams must be loopback courses/mcp only')
        for route in list(table['exact'].values()) + ([table['mcp']] if table['mcp'] else []):
            if route.upstream is not None and route.upstream_name in _test_upstreams:
                route.upstream = _test_upstreams[route.upstream_name]
    mcp_token = None
    if table['mcp'] is not None and table['mcp'].upstream is not None:
        if not table['mcp_token_file']:
            raise ConfigError('mcp_endpoint route needs mcp_token_file')
        mcp_token = load_token(os.path.expanduser(table['mcp_token_file']))
    users = None
    if table['credentials_file']:
        users = load_credentials(os.path.expanduser(table['credentials_file']))
    host, listen_port = table['listen']
    family = socket.AF_INET6 if host == '::1' else socket.AF_INET

    class Server(ThreadingHTTPServer):
        address_family = family
        daemon_threads = True

    httpd = Server((host, listen_port if port is None else port), Handler)
    httpd.table, httpd.users, httpd.mcp_token = table, users, mcp_token
    return httpd


def main(argv=None):
    parser = argparse.ArgumentParser(description='OPS-54 public router (loopback; default deny)')
    parser.add_argument('--config', required=True)
    parser.add_argument('--check', action='store_true', help='只驗證設定並印非秘密摘要')
    args = parser.parse_args(argv)
    with open(os.path.expanduser(args.config), encoding='utf-8') as handle:
        data = json.load(handle)
    if args.check:
        table = load_routes(data)
        print(summarize(table))
        if table['mcp'] is not None and table['mcp'].upstream is not None:
            load_token(os.path.expanduser(table['mcp_token_file'] or '/nonexistent'))
            print('mcp: exact endpoint only (token file ok; value not printed)')
        credentials = table['credentials_file']
        if credentials:
            load_credentials(os.path.expanduser(credentials))
        print('login: ' + ('configured' if credentials else 'not configured (login routes closed)'))
        return
    httpd = make_server(data)
    log(route='-', event='start', listen='%s:%d' % httpd.server_address[:2],
        routes=len({r.id for r in httpd.table['exact'].values()}) + (1 if httpd.table['mcp'] else 0))
    httpd.serve_forever()


if __name__ == '__main__':
    main()
