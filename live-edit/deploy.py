#!/usr/bin/env python3
"""OPS-54 部署輔助（HA 在 mac-mini 執行；本身不改 launchd、不改 Funnel）。

子命令：
  init-token PATH            產生高熵 MCP 路徑 token，0600 O_EXCL 寫檔；只印路徑，不印值。
  add-login FILE USER        新增路由層登入帳號（密碼由 stdin 讀；檔案 0600，存 PBKDF2 雜湊）。
  render-launchd ...         產生三個 LaunchAgent plist 到指定資料夾（不放秘密、不 load）。
  check-plists DIR           靜態驗證 plist（標籤、loopback、無秘密、路徑在安裝目錄）。
  check-config CONFIG        載入連接器設定，逐一核對內容 git（本地設定白名單、乾淨工作樹、adapter 位置）。
  smoke-mcp CONFIG           經本機路由打 initialize＋tools/list；只印狀態碼、協定版本、工具數，不印網址或 token。
  preflight --expect-443     安裝後核對 443 只有 / → http://127.0.0.1:18200（其他埠只比指紋）。
  preflight ...              讀 `tailscale serve status --json` 的輸出，判斷 443 是否可安全新增；
                             只印非秘密摘要與既有設定指紋（含 8443），未知格式或已占用即停。
"""
import argparse
import getpass
import hashlib
import json
import os
import plistlib
import re
import secrets
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import public_router  # noqa: E402

LABELS = {
    'mcp': 'com.jcv.live-edit.mcp',
    'router': 'com.jcv.live-edit.router',
    'sync': 'com.jcv.live-edit.sync',
}
FUNNEL_PORT = '443'
ENTRY = 'http://127.0.0.1:18200'


def init_token(path):
    path = Path(os.path.expanduser(path))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    token = secrets.token_urlsafe(48)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='ascii') as handle:
        handle.write(token + '\n')
    print(f'token file: {path} (0600; value not printed)')


def add_login(path, user, password):
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', user):
        raise SystemExit('invalid user name')
    if len(password) < 12:
        raise SystemExit('password must be at least 12 characters')
    path = Path(os.path.expanduser(path))
    lines = []
    if path.exists():
        public_router._owner_private(path)
        lines = [line for line in path.read_text(encoding='utf-8').splitlines()
                 if line.strip() and not line.startswith(user + ':')]
    lines.append(f'{user}:{public_router.hash_password(password)}')
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + '.new')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        handle.write('\n'.join(lines) + '\n')
    os.replace(temporary, path)
    print(f'login user {user} stored in {path} (hash only)')


def launch_agents(python, install_dir, config, routes, log_dir, sync_hour=23, sync_minute=30):
    env = {'PATH': '/opt/homebrew/bin:/usr/bin:/bin', 'LANG': 'en_US.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1'}

    def agent(key, script, extra_args, keep_alive):
        plist = {
            'Label': LABELS[key],
            'ProgramArguments': [python, '-B', os.path.join(install_dir, script), *extra_args],
            'WorkingDirectory': install_dir,
            'EnvironmentVariables': env,
            'StandardOutPath': os.path.join(log_dir, key + '.out.log'),
            'StandardErrorPath': os.path.join(log_dir, key + '.err.log'),
            'ProcessType': 'Background',
            'Umask': 0o077,
        }
        if keep_alive:
            plist.update({'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 10})
        else:
            plist.update({'RunAtLoad': False,
                          'StartCalendarInterval': {'Hour': sync_hour, 'Minute': sync_minute}})
        return plist

    return {
        'mcp': agent('mcp', 'mcp_server.py', ['--config', config], True),
        'router': agent('router', 'public_router.py', ['--config', routes], True),
        'sync': agent('sync', 'daily_sync.py', ['--config', config], False),
    }


def render_launchd(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    agents = launch_agents(args.python, args.install_dir, args.config, args.routes, args.log_dir)
    for key, plist in agents.items():
        target = out / (LABELS[key] + '.plist')
        if target.exists():
            raise SystemExit(f'refuse to overwrite existing {target}')
        with open(target, 'wb') as handle:
            plistlib.dump(plist, handle)
        print(target)


SECRET_HINT = re.compile(r'/mcp/[A-Za-z0-9_-]{8,}|token=|password|secret', re.I)


def check_plists(directory, install_dir=None):
    problems = []
    for key, label in LABELS.items():
        path = Path(directory) / (label + '.plist')
        try:
            with open(path, 'rb') as handle:
                plist = plistlib.load(handle)
        except (OSError, plistlib.InvalidFileException):
            problems.append(f'{label}: missing or unreadable')
            continue
        raw = path.read_text(encoding='utf-8', errors='replace')
        if plist.get('Label') != label:
            problems.append(f'{label}: label mismatch')
        argv = plist.get('ProgramArguments') or []
        if len(argv) < 3 or argv[1] != '-B':
            problems.append(f'{label}: ProgramArguments must be [python, -B, script, ...]')
        elif install_dir and not argv[2].startswith(install_dir.rstrip('/') + '/'):
            problems.append(f'{label}: script outside install dir')
        if SECRET_HINT.search(raw):
            problems.append(f'{label}: looks like it contains a secret')
        if key in ('mcp', 'router'):
            if plist.get('KeepAlive') is not True or plist.get('RunAtLoad') is not True:
                problems.append(f'{label}: long-running service needs RunAtLoad+KeepAlive')
        elif 'StartCalendarInterval' not in plist or plist.get('KeepAlive'):
            problems.append(f'{label}: sync must be a calendar job without KeepAlive')
        for log_key in ('StandardOutPath', 'StandardErrorPath'):
            if not str(plist.get(log_key, '')).startswith('/'):
                problems.append(f'{label}: {log_key} must be absolute')
    return problems


def check_config(path):
    import store
    config = store.load_config(path)
    token_file = os.path.expanduser(config.get('server', {}).get('token_file', ''))
    problems = []
    try:
        store._same_owner_private(token_file)
    except (OSError, ValueError):
        problems.append('token file missing or not 0600 (value not read)')
    try:
        content = store.Store(config)
    except (ValueError, OSError) as error:
        return [f'config: {error}']
    for name, repo in content.repos.items():
        try:
            repo.verify_git_config()
        except store.ToolError as error:
            problems.append(f'{name}: {error.code}')
        if not repo.is_clean():
            problems.append(f'{name}: worktree_dirty')
        if not repo.head():
            problems.append(f'{name}: no commits')
        if repo.adapter and not os.path.isfile(repo.adapter):
            problems.append(f'{name}: adapter not installed')
        print(f'{name}: root ok, public={repo.public}, targets=' +
              json.dumps({k: list(v) for k, v in repo.targets.items()}))
    return problems


def smoke_mcp(config_path, router='127.0.0.1:18200', host='mac-mini.taila0e378.ts.net'):
    import http.client
    import store
    config = store.load_config(config_path)
    token_file = os.path.expanduser(config['server']['token_file'])
    store._same_owner_private(token_file)
    with open(token_file, encoding='ascii') as handle:
        token = handle.read().strip()
    address, _, port = router.rpartition(':')
    if int(port) in public_router.FORBIDDEN_PORTS or address not in ('127.0.0.1', 'localhost'):
        raise SystemExit('refuse: smoke target must be the loopback entry, never PD / Q002 ports')
    results = []
    for message in ({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                     'params': {'protocolVersion': '2025-06-18', 'capabilities': {},
                                'clientInfo': {'name': 'ops54-smoke', 'version': '1'}}},
                    {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}}):
        connection = http.client.HTTPConnection(address, int(port), timeout=15)
        try:
            connection.request('POST', '/mcp/' + token, body=json.dumps(message).encode(),
                               headers={'Host': host, 'Content-Type': 'application/json',
                                        'Accept': 'application/json, text/event-stream'})
            response = connection.getresponse()
            body = response.read()
        except OSError as error:
            results.append({'step': message['method'], 'error': type(error).__name__})
            break
        finally:
            connection.close()
        entry = {'step': message['method'], 'status': response.status}
        try:
            result = json.loads(body).get('result', {})
            entry['protocolVersion'] = result.get('protocolVersion')
            entry['tools'] = len(result.get('tools', [])) if 'tools' in result else None
        except (ValueError, AttributeError):
            pass
        results.append({k: v for k, v in entry.items() if v is not None})
    del token
    return results


def _port_free(host, port):
    family = socket.AF_INET6 if ':' in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:16]


def analyze_serve_status(data, host):
    """回傳 (safe, summary)；summary 不含 handler 路徑或 proxy 目標（Q002 的路徑含秘密）。"""
    if data in (None, {}):
        data = {}
    if not isinstance(data, dict) or set(data) - {'TCP', 'Web', 'AllowFunnel', 'Services', 'Foreground', 'ETag'}:
        return False, {'state': 'unknown_format'}
    tcp, web, funnel = data.get('TCP') or {}, data.get('Web') or {}, data.get('AllowFunnel') or {}
    if not all(isinstance(x, dict) for x in (tcp, web, funnel)):
        return False, {'state': 'unknown_format'}
    if data.get('Foreground') or data.get('Services'):
        return False, {'state': 'unknown_format', 'reason': 'foreground or service config present'}
    ports = set()
    for key in tcp:
        ports.add(str(key))
    for key in list(web) + list(funnel):
        if not isinstance(key, str) or ':' not in key:
            return False, {'state': 'unknown_format'}
        ports.add(key.rsplit(':', 1)[1])
    by_port = {}
    for port in sorted(ports):
        part = {'TCP': tcp.get(port) if port in tcp else tcp.get(int(port)) if port.isdigit() else None,
                'Web': {k: v for k, v in web.items() if k.rsplit(':', 1)[1] == port},
                'AllowFunnel': {k: v for k, v in funnel.items() if k.rsplit(':', 1)[1] == port}}
        by_port[port] = fingerprint(part)
    occupied = FUNNEL_PORT in ports
    summary = {'state': 'occupied' if occupied else 'free', 'ports': sorted(ports, key=lambda p: int(p) if p.isdigit() else 0),
               'fingerprints': by_port,
               'other_hosts': sorted({k.rsplit(':', 1)[0] for k in list(web) + list(funnel)} - {host})}
    return not occupied, summary


def check_443_target(data, host):
    """安裝後核對：443 只有本案一條 / → http://127.0.0.1:18200，且已開 Funnel；不印其他埠內容。"""
    if not isinstance(data, dict):
        return False, 'unknown_format'
    tcp = (data.get('TCP') or {}).get(FUNNEL_PORT)
    web = {k: v for k, v in (data.get('Web') or {}).items() if isinstance(k, str) and k.endswith(':' + FUNNEL_PORT)}
    funnel = {k: v for k, v in (data.get('AllowFunnel') or {}).items() if isinstance(k, str) and k.endswith(':' + FUNNEL_PORT)}
    if not isinstance(tcp, dict) or not tcp.get('HTTPS') or set(tcp) - {'HTTPS'}:
        return False, '443_tcp_not_plain_https'
    if list(web) != [f'{host}:{FUNNEL_PORT}'] or funnel != {f'{host}:{FUNNEL_PORT}': True}:
        return False, '443_host_or_funnel_mismatch'
    handlers = (web[f'{host}:{FUNNEL_PORT}'] or {}).get('Handlers')
    if handlers != {'/': {'Proxy': ENTRY}}:
        return False, '443_target_not_entry_18200'
    return True, '443 -> 127.0.0.1:18200 only'


def preflight(args):
    raw = sys.stdin.read() if args.serve_json == '-' else Path(args.serve_json).read_text(encoding='utf-8')
    try:
        data = json.loads(raw) if raw.strip() else {}
    except ValueError:
        data = 'invalid'
    host = args.host
    safe, summary = analyze_serve_status(data, host)
    ports = {}
    for spec in args.port or []:
        h, _, p = spec.rpartition(':')
        if h not in ('127.0.0.1', '::1') or not p.isdigit() or int(p) in public_router.FORBIDDEN_PORTS:
            raise SystemExit('refuse: only this project\'s loopback ports may be checked (never PD / Q002)')
        ports[spec] = 'free' if _port_free(h, int(p)) else 'busy'
        if ports[spec] == 'busy' and not args.allow_busy:
            safe = False
    summary['loopback_ports'] = ports
    if args.expect_443:
        ok, reason = check_443_target(data, host)
        summary['443_check'] = reason
        summary.pop('safe_to_add_443', None)
        print(json.dumps(summary, indent=1, sort_keys=True))
        return 0 if ok and all(v == 'free' or args.allow_busy for v in ports.values()) else 3
    summary['safe_to_add_443'] = bool(safe)
    print(json.dumps(summary, indent=1, sort_keys=True))
    return 0 if safe else 3


def main(argv=None):
    parser = argparse.ArgumentParser(description='OPS-54 deployment helper')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('init-token')
    p.add_argument('path')
    p = sub.add_parser('add-login')
    p.add_argument('file')
    p.add_argument('user')
    p = sub.add_parser('render-launchd')
    p.add_argument('--python', required=True)
    p.add_argument('--install-dir', required=True)
    p.add_argument('--config', required=True)
    p.add_argument('--routes', required=True)
    p.add_argument('--log-dir', required=True)
    p.add_argument('--out', required=True)
    p = sub.add_parser('check-plists')
    p.add_argument('directory')
    p.add_argument('--install-dir')
    p = sub.add_parser('check-config')
    p.add_argument('config')
    p = sub.add_parser('smoke-mcp')
    p.add_argument('config')
    p.add_argument('--router', default='127.0.0.1:18200')
    p = sub.add_parser('preflight')
    p.add_argument('--serve-json', default='-')
    p.add_argument('--host', default='mac-mini.taila0e378.ts.net')
    p.add_argument('--port', action='append', help='loopback host:port 須未被占用（安裝前）')
    p.add_argument('--allow-busy', action='store_true', help='安裝後重驗時允許本案埠已在聽')
    p.add_argument('--expect-443', action='store_true', help='安裝後：核對 443 只指向 127.0.0.1:18200')
    args = parser.parse_args(argv)
    if args.command == 'init-token':
        init_token(args.path)
    elif args.command == 'add-login':
        if sys.stdin.isatty():
            password = getpass.getpass('password: ')
            if password != getpass.getpass('again: '):
                raise SystemExit('passwords differ')
        else:
            password = sys.stdin.readline().rstrip('\n')
        add_login(args.file, args.user, password)
    elif args.command == 'render-launchd':
        for value in (args.python, args.install_dir, args.config, args.routes, args.log_dir):
            if not value.startswith('/'):
                raise SystemExit('all paths must be absolute (launchd does not expand ~)')
        render_launchd(args)
    elif args.command == 'check-plists':
        problems = check_plists(args.directory, args.install_dir)
        print('\n'.join(problems) if problems else 'plists OK')
        return 1 if problems else 0
    elif args.command == 'check-config':
        problems = check_config(args.config)
        print('\n'.join(problems) if problems else 'config OK')
        return 1 if problems else 0
    elif args.command == 'smoke-mcp':
        results = smoke_mcp(args.config, args.router)
        print(json.dumps(results))
        ok = len(results) == 2 and all(r.get('status') == 200 for r in results) and results[1].get('tools') == 13
        return 0 if ok else 1
    elif args.command == 'preflight':
        return preflight(args)
    return 0


if __name__ == '__main__':
    sys.exit(main())
