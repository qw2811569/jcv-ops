#!/usr/bin/env python3
"""OPS-54 無狀態 Streamable HTTP MCP 連接器（只聽 loopback）。

- 唯一端點 POST /mcp/<token>；token 由部署程序產生、存在外部 0600 檔，服務啟動時載入。
- 不寫 access log；錯誤與記錄只含工具名、repo ID、結果代碼與耗時，不含網址、參數或內容。
- 無狀態：不發 Mcp-Session-Id；GET（SSE）與 DELETE 回 405。
"""
import argparse
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import store as store_module  # noqa: E402
from store import ToolError  # noqa: E402

SUPPORTED_VERSIONS = ('2025-06-18', '2025-03-26', '2024-11-05')
SERVER_INFO = {'name': 'jcv-live-edit', 'version': '1.0.0'}
MAX_BODY = 6 * 1024 * 1024
DEFAULT_PORT = 18209  # 18200＝公開入口、18201＝P4 課程 origin；MCP 不可占用兩者
ENTRY_PORT = 18200
COURSE_ORIGIN_PORT = 18201
FORBIDDEN_PORTS = frozenset({18080, 18081, 3000, 8088, 8443})
TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{32,256}$')
# 有 Origin（瀏覽器發起）時只收核准來源；伺服器對伺服器的正常協定呼叫沒有 Origin，照常可用。
DEFAULT_ALLOWED_ORIGINS = ('https://claude.ai', 'https://chatgpt.com', 'https://chat.openai.com')
JOB_WAIT_SECONDS = 20   # 小於外層 60 秒上游逾時；超過就回工作 ID
JOB_REUSE_SECONDS = 3600

REPO = {'type': 'string', 'enum': list(store_module.REPO_IDS),
        'description': 'courses = 課程（可公開部分）; self-media = 自媒體（全私有）'}
PATH = {'type': 'string', 'description': '相對內容根的路徑，例如 slides/day1.md'}
NOTE = {'type': 'string', 'description': '選填：一句修改說明，會寫進 commit'}


def tool(name, description, properties, required, read_only=False, destructive=False):
    return {
        'name': name, 'description': description,
        'inputSchema': {'type': 'object', 'properties': properties, 'required': required,
                        'additionalProperties': False},
        'annotations': {'readOnlyHint': read_only, 'destructiveHint': destructive,
                        'idempotentHint': read_only, 'openWorldHint': False},
    }


TOOLS = [
    tool('guide', '開工先叫：一頁內容地圖（有什麼、放哪、哪些公開／私有、慣用格式、build target）。',
         {'repo': REPO}, ['repo'], read_only=True),
    tool('list', '列資料夾內容（含檔案大小）；depth 控制層數，大量時用 offset 翻頁。',
         {'repo': REPO, 'path': PATH, 'depth': {'type': 'integer', 'minimum': 1, 'maximum': 6},
          'offset': {'type': 'integer', 'minimum': 0}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 500}},
         ['repo'], read_only=True),
    tool('search', '全文搜尋，回 檔名:行號 與前後幾行；files_only 只回檔名。用 offset 翻頁。',
         {'repo': REPO, 'query': {'type': 'string'}, 'path': PATH,
          'regex': {'type': 'boolean'}, 'case_sensitive': {'type': 'boolean'},
          'glob': {'type': 'string', 'description': '例如 *.md'},
          'context': {'type': 'integer', 'minimum': 0, 'maximum': 5},
          'files_only': {'type': 'boolean'},
          'offset': {'type': 'integer', 'minimum': 0}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}},
         ['repo', 'query'], read_only=True),
    tool('read', '讀文字檔，帶行號；可指定 start_line／end_line 只讀需要的段落。',
         {'repo': REPO, 'path': PATH, 'start_line': {'type': 'integer', 'minimum': 1},
          'end_line': {'type': 'integer', 'minimum': 1}}, ['repo', 'path'], read_only=True),
    tool('replace', '把檔內一段原文換成新文（原文必須剛好出現一次）；自動 commit。小改優先用它。',
         {'repo': REPO, 'path': PATH, 'old': {'type': 'string'}, 'new': {'type': 'string'}, 'message': NOTE},
         ['repo', 'path', 'old', 'new']),
    tool('write', '新增或整檔覆寫；encoding=base64 可寫圖片等二進位；overwrite=false 時檔案已存在就拒絕。自動 commit。',
         {'repo': REPO, 'path': PATH, 'content': {'type': 'string'},
          'encoding': {'type': 'string', 'enum': ['utf-8', 'base64']},
          'overwrite': {'type': 'boolean'}, 'message': NOTE}, ['repo', 'path', 'content']),
    tool('move', '搬移或改名檔案／資料夾（目的地不可已存在）；自動 commit。',
         {'repo': REPO, 'source': PATH, 'destination': PATH, 'message': NOTE},
         ['repo', 'source', 'destination']),
    tool('delete', '刪除檔案；資料夾要 recursive=true。自動 commit，可用 undo 救回。',
         {'repo': REPO, 'path': PATH, 'recursive': {'type': 'boolean'}, 'message': NOTE},
         ['repo', 'path'], destructive=True),
    tool('history', '最近的修改紀錄（commit、時間、說明）；給 path 只看該檔。',
         {'repo': REPO, 'path': PATH, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
          'offset': {'type': 'integer', 'minimum': 0}}, ['repo'], read_only=True),
    tool('undo', '退回某次修改：mode=revert 只撤銷該 commit；mode=restore 把整個內容回到該 commit 當時。'
         '都會留下新 commit，不抹歷史。',
         {'repo': REPO, 'commit': {'type': 'string', 'description': 'history 列出的 commit'},
          'mode': {'type': 'string', 'enum': ['revert', 'restore']}}, ['repo', 'commit']),
    tool('build', '用固定產生器重新產出成品（投影片、PDF、地圖、報告）；target 見 guide。',
         {'repo': REPO, 'target': {'type': 'string'}}, ['repo', 'target']),
    tool('publish', '讓已改好的課程公開頁／遊戲／地圖在公開網址生效（只限 courses）。',
         {'repo': {'type': 'string', 'enum': ['courses']}, 'target': {'type': 'string'}}, ['repo', 'target']),
    tool('qr', '產生指向公開網址的 QR 圖（只限 courses；只限外層已開放的落點）。',
         {'repo': {'type': 'string', 'enum': ['courses']}, 'target': {'type': 'string'}}, ['repo', 'target']),
    tool('job', '查 build／publish／qr 的工作狀態與結果（超過 20 秒的工作會先回 job_id）。',
         {'job_id': {'type': 'string'}}, ['job_id'], read_only=True),
]
TOOL_NAMES = {t['name'] for t in TOOLS}
ALLOWED_ARGS = {t['name']: set(t['inputSchema']['properties']) for t in TOOLS}
REQUIRED_ARGS = {t['name']: set(t['inputSchema']['required']) for t in TOOLS}
SCHEMAS = {t['name']: t['inputSchema']['properties'] for t in TOOLS}


def validate_args(name, args):
    """依 inputSchema 嚴格驗型別、enum、範圍；不通過就在碰 worktree 前拒絕。"""
    if not isinstance(args, dict) or set(args) - ALLOWED_ARGS[name] or REQUIRED_ARGS[name] - set(args):
        raise ToolError('invalid_arguments')
    for key, value in args.items():
        spec = SCHEMAS[name][key]
        kind = spec['type']
        if kind == 'string':
            ok = isinstance(value, str)
        elif kind == 'integer':
            ok = isinstance(value, int) and not isinstance(value, bool)
        elif kind == 'boolean':
            ok = isinstance(value, bool)
        else:
            ok = False
        if not ok:
            raise ToolError('invalid_arguments', key)
        if 'enum' in spec and value not in spec['enum']:
            raise ToolError('invalid_arguments', key)
        if kind == 'integer' and (value < spec.get('minimum', value) or value > spec.get('maximum', value)):
            raise ToolError('invalid_arguments', key)


class Jobs:
    """build／publish／qr 背景工作：同 repo+op+target 進行中只跑一份；同內容版本成功過就直接回前次結果。"""

    def __init__(self, store, wait=JOB_WAIT_SECONDS):
        self.store, self.wait = store, wait
        self.lock = threading.Lock()
        self.jobs = {}

    def run(self, repo, op, target):
        r = self.store.repo(repo)
        head = r.head()
        key = (repo, op, target)
        with self.lock:
            for job in self.jobs.values():
                if job['key'] == key and job['state'] == 'running':
                    return self.wait_for(job)
                if (job['key'] == key and job['state'] == 'ok' and job['head_after'] == head
                        and time.time() - job['finished'] < JOB_REUSE_SECONDS):
                    return dict(job['result'], reused_job=job['id'])  # 客戶端重試不重複發布
            job = {'id': secrets.token_hex(8), 'key': key, 'state': 'running', 'result': None,
                   'head_after': None, 'finished': None, 'done': threading.Event()}
            self.jobs[job['id']] = job
        threading.Thread(target=self.execute, args=(job,), daemon=True).start()
        return self.wait_for(job)

    def execute(self, job):
        repo, op, target = job['key']
        started = time.monotonic()
        try:
            job['result'] = self.store.run_adapter(repo, op, target)
            job['state'] = 'ok'
            code = 'ok'
        except ToolError as error:
            job['result'] = {'ok': False, 'error': error.code, 'detail': error.detail}
            job['state'] = 'failed'
            code = error.code
        except Exception as error:  # noqa: BLE001 - 不外洩細節
            job['result'] = {'ok': False, 'error': 'internal_error'}
            job['state'] = 'failed'
            code = 'internal_error:' + type(error).__name__
        try:
            job['head_after'] = self.store.repo(repo).head()
        except ToolError:
            job['head_after'] = None
        job['finished'] = time.time()
        log('job', tool=op, repo=repo, result=code, ms=int((time.monotonic() - started) * 1000))
        job['done'].set()

    def wait_for(self, job):
        if job['done'].wait(self.wait):
            return self.public(job)
        return {'ok': True, 'job_id': job['id'], 'state': 'running',
                'hint': 'still running; call job(job_id) later instead of re-running'}

    def public(self, job):
        if job['state'] == 'failed':
            raise ToolError(job['result']['error'], job['result'].get('detail'))
        return dict(job['result'], job_id=job['id'])

    def status(self, job_id):
        job = self.jobs.get(job_id)
        if job is None:
            raise ToolError('unknown_job')
        if job['state'] == 'running':
            return {'ok': True, 'job_id': job_id, 'state': 'running'}
        return self.public(job)


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def log(event, **fields):
    fields = {'t': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'event': event, **fields}
    print(json.dumps(fields, ensure_ascii=False, separators=(',', ':')), file=sys.stderr, flush=True)


class Connector:
    def __init__(self, store, job_wait=JOB_WAIT_SECONDS):
        self.store = store
        self.jobs = Jobs(store, job_wait)

    def call_tool(self, name, args):
        if name not in TOOL_NAMES:
            raise RpcError(-32602, 'unknown tool')
        validate_args(name, args)
        s = self.store
        repo = args.get('repo')
        if name == 'guide':
            return s.guide(repo)
        if name == 'list':
            return s.list(repo, args.get('path', ''), args.get('depth', 1), args.get('offset', 0), args.get('limit', 200))
        if name == 'search':
            return s.search(repo, args['query'], args.get('path', ''), bool(args.get('regex', False)),
                            bool(args.get('case_sensitive', False)), args.get('glob'), args.get('context', 2),
                            args.get('offset', 0), args.get('limit', 20), bool(args.get('files_only', False)))
        if name == 'read':
            return s.read(repo, args['path'], args.get('start_line', 1), args.get('end_line'))
        if name == 'replace':
            return s.replace(repo, args['path'], args['old'], args['new'], args.get('message'))
        if name == 'write':
            return s.write(repo, args['path'], args['content'], args.get('encoding', 'utf-8'),
                           bool(args.get('overwrite', True)), args.get('message'))
        if name == 'move':
            return s.move(repo, args['source'], args['destination'], args.get('message'))
        if name == 'delete':
            return s.delete(repo, args['path'], bool(args.get('recursive', False)), args.get('message'))
        if name == 'history':
            return s.history(repo, args.get('path'), args.get('limit', 20), args.get('offset', 0))
        if name == 'undo':
            return s.undo(repo, args['commit'], args.get('mode', 'revert'))
        if name == 'job':
            return self.jobs.status(args['job_id'])
        return self.jobs.run(repo, name, args['target'])

    def tool_result(self, name, args):
        started = time.monotonic()
        repo = args.get('repo') if isinstance(args, dict) and args.get('repo') in store_module.REPO_IDS else None
        try:
            value = self.call_tool(name, args)
        except ToolError as error:
            log('tool', tool=name, repo=repo, result=error.code, ms=int((time.monotonic() - started) * 1000))
            message = f'error: {error.code}' + (f' ({error.detail})' if error.detail else '')
            return {'content': [{'type': 'text', 'text': message}], 'isError': True}
        except RpcError:
            raise
        except Exception as error:  # 不回 traceback、路徑或內容。
            log('tool', tool=name, repo=repo, result='internal_error', kind=type(error).__name__,
                ms=int((time.monotonic() - started) * 1000))
            return {'content': [{'type': 'text', 'text': 'error: internal_error'}], 'isError': True}
        log('tool', tool=name, repo=repo, result='ok', ms=int((time.monotonic() - started) * 1000))
        content = []
        if isinstance(value, str):
            content.append({'type': 'text', 'text': value})
        else:
            content.append({'type': 'text', 'text': json.dumps(value, ensure_ascii=False, separators=(',', ':'))})
            if name == 'qr':
                for rel in value.get('artifacts', [])[:3]:
                    image = self.store.artifact_image(repo, rel)
                    if image:
                        content.append({'type': 'image', 'data': image, 'mimeType': 'image/png'})
        return {'content': content, 'isError': False}

    def handle(self, message):
        """處理一則 JSON-RPC；通知回 None。"""
        if not isinstance(message, dict) or message.get('jsonrpc') != '2.0':
            return {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'invalid request'}}
        method = message.get('method')
        has_id = 'id' in message
        rid = message.get('id')
        if not has_id:
            return None  # notifications/initialized、cancelled 等：無狀態，無需動作。
        if 'method' not in message:
            return None  # 客戶端回應（response）；本服務不發請求，直接忽略。
        if not isinstance(rid, (str, int)) or isinstance(rid, bool):
            return {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'invalid id'}}
        params = message.get('params', {})
        if params is None:
            params = {}
        try:
            if not isinstance(method, str) or not isinstance(params, dict):
                raise RpcError(-32600, 'invalid request')
            if method == 'initialize':
                requested = params.get('protocolVersion')
                version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
                result = {'protocolVersion': version,
                          'capabilities': {'tools': {'listChanged': False}},
                          'serverInfo': SERVER_INFO,
                          'instructions': '先叫 guide(repo) 了解內容地圖；用 search/read 只取需要的行；'
                                          '小改用 replace；每次修改自動 commit，可 history/undo。'}
            elif method == 'ping':
                result = {}
            elif method == 'tools/list':
                result = {'tools': TOOLS}
            elif method == 'tools/call':
                name = params.get('name')
                args = params.get('arguments', {})
                if args is None:
                    args = {}
                if not isinstance(name, str):
                    raise RpcError(-32602, 'invalid params')
                result = self.tool_result(name, args)
            elif method in ('resources/list', 'prompts/list'):
                result = {method.split('/')[0]: []}
            elif method == 'resources/templates/list':
                result = {'resourceTemplates': []}
            else:
                raise RpcError(-32601, 'method not found')
            return {'jsonrpc': '2.0', 'id': rid, 'result': result}
        except RpcError as error:
            return {'jsonrpc': '2.0', 'id': rid, 'error': {'code': error.code, 'message': error.message}}


def load_token(path):
    path = Path(os.path.expanduser(path))
    store_module._same_owner_private(path)
    token = path.read_text(encoding='ascii').strip()
    if not TOKEN_RE.fullmatch(token):
        raise ValueError('token file content is not a valid token')
    return token


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'jcv-live-edit'
    sys_version = ''

    def log_message(self, *args):
        pass  # 不記 access log：路徑含秘密 token。

    def log_error(self, *args):
        pass

    def send_bytes(self, status, body=b'', content_type='application/json', extra=()):
        self.close_connection = True
        self.send_response(status)
        for key, value in extra:
            self.send_header(key, value)
        if body:
            self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'close')
        self.end_headers()
        if body and self.command != 'HEAD':
            self.wfile.write(body)

    def send_json(self, status, payload):
        self.send_bytes(status, json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))

    def path_ok(self):
        expected = ('/mcp/' + self.server.token).encode()
        return hmac.compare_digest(self.path.encode('utf-8', 'replace'), expected)

    def do_GET(self):
        if self.path == '/healthz':
            return self.send_json(200, {'ok': True})
        if not self.path_ok():
            return self.send_bytes(404)
        self.send_bytes(405, extra=[('Allow', 'POST')])

    do_DELETE = do_GET

    def do_HEAD(self):
        self.send_bytes(404 if not self.path_ok() else 405, extra=[('Allow', 'POST')] if self.path_ok() else ())

    def do_PUT(self):
        self.send_bytes(404 if not self.path_ok() else 405, extra=[('Allow', 'POST')] if self.path_ok() else ())

    do_PATCH = do_PUT
    do_OPTIONS = do_PUT

    def read_body(self):
        if self.headers.get_all('Transfer-Encoding'):
            raise ValueError(411)
        lengths = self.headers.get_all('Content-Length') or []
        if len(lengths) != 1 or not lengths[0].isdigit():
            raise ValueError(411)
        size = int(lengths[0])
        if size <= 0 or size > MAX_BODY:
            raise ValueError(413)
        body = self.rfile.read(size)
        if len(body) != size:
            raise ValueError(400)
        return body

    def do_POST(self):
        if not self.path_ok():
            return self.send_bytes(404)
        origins = self.headers.get_all('Origin') or []
        if origins and (len(origins) != 1 or origins[0] not in self.server.allowed_origins):
            return self.send_bytes(403)  # 有 Origin 只收核准來源（含拒絕 null／本機來源）
        version = self.headers.get('MCP-Protocol-Version')
        if version and version not in SUPPORTED_VERSIONS:
            return self.send_json(400, {'jsonrpc': '2.0', 'id': None,
                                        'error': {'code': -32600, 'message': 'unsupported protocol version'}})
        content_type = (self.headers.get('Content-Type') or '').split(';')[0].strip().lower()
        if content_type != 'application/json':
            return self.send_bytes(415)
        try:
            body = self.read_body()
        except ValueError as error:
            return self.send_bytes(error.args[0])
        try:
            message = json.loads(body.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            return self.send_json(400, {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'parse error'}})
        connector = self.server.connector
        if isinstance(message, list):
            if not message or len(message) > 50:
                return self.send_json(400, {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'invalid batch'}})
            replies = [r for r in (connector.handle(m) for m in message) if r is not None]
            return self.send_json(200, replies) if replies else self.send_bytes(202)
        reply = connector.handle(message)
        if reply is None:
            return self.send_bytes(202)
        return self.send_json(200, reply)


def make_server(config, token, port=None, job_wait=JOB_WAIT_SECONDS):
    """正式只聽 127.0.0.1:18209（與路由 mcp 上游配對）；port 參數只供離線測試接臨時埠，CLI 不提供。"""
    server_cfg = config.get('server', {})
    if server_cfg.get('listen', '127.0.0.1') != '127.0.0.1':
        raise ValueError('MCP server must listen on 127.0.0.1')
    configured = server_cfg.get('port', DEFAULT_PORT)
    if configured != DEFAULT_PORT:
        raise ValueError('MCP server port is fixed at 18209 (paired with the router mcp upstream)')
    origins = server_cfg.get('allowed_origins', list(DEFAULT_ALLOWED_ORIGINS))
    if not isinstance(origins, list) or not all(isinstance(o, str) and re.fullmatch(r'https://[a-z0-9.-]+', o)
                                                  for o in origins):
        raise ValueError('allowed_origins must be a list of https://host origins')
    httpd = ThreadingHTTPServer(('127.0.0.1', configured if port is None else port), Handler)
    httpd.daemon_threads = True
    httpd.token = token
    httpd.allowed_origins = frozenset(origins)
    httpd.connector = Connector(store_module.Store(config), job_wait)
    return httpd


def main(argv=None):
    parser = argparse.ArgumentParser(description='OPS-54 live-edit MCP connector (loopback only)')
    parser.add_argument('--config', required=True)
    args = parser.parse_args(argv)
    os.umask(0o077)
    config = store_module.load_config(args.config)
    token = load_token(config['server']['token_file'])
    httpd = make_server(config, token)
    log('start', listen=f'{httpd.server_address[0]}:{httpd.server_address[1]}', repos=sorted(config['repos']))
    httpd.serve_forever()


if __name__ == '__main__':
    main()
