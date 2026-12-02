"""共用 fixture：暫存內容 git、合成 adapter、loopback 小服務。全部只在暫存目錄，不碰正式內容。"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIVE_EDIT = HERE.parent
sys.path.insert(0, str(LIVE_EDIT))

GIT_ENV = {
    'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': '/nonexistent', 'LC_ALL': 'C',
    'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
    'GIT_AUTHOR_NAME': 'fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.invalid',
    'GIT_COMMITTER_NAME': 'fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.invalid',
}


def git(cwd, *args, check=True):
    return subprocess.run(['git', '-C', str(cwd), *args], env=GIT_ENV, check=check,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def make_repo(root, files):
    root.mkdir(parents=True)
    git(root, 'init', '-q', '-b', 'main')
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
    git(root, 'add', '-A')
    git(root, 'commit', '-q', '-m', 'seed')
    return root


ADAPTER = textwrap.dedent('''
    import json, os, sys
    request = json.loads(sys.stdin.read())
    root = request["content_root"]
    log = os.environ.get("FIXTURE_ADAPTER_LOG")
    with open(os.path.join(os.path.dirname(__file__), "calls.log"), "a") as h:
        h.write(json.dumps(request) + "\\n")
    target = request["target"]
    if target == "boom":
        print(json.dumps({"ok": False, "error": "generator_failed"})); sys.exit(2)
    if target == "half":
        open(os.path.join(root, "half-written.txt"), "w").write("partial")
        print(json.dumps({"ok": False, "error": "Traceback /secret/path"})); sys.exit(1)
    if target == "escape":
        print(json.dumps({"ok": True, "artifacts": ["../outside"], "public_paths": []})); sys.exit(0)
    if target == "leak":
        os.makedirs(os.path.join(root, "dist"), exist_ok=True)
        open(os.path.join(root, "dist", "leak.html"), "w").write("x")
        print(json.dumps({"ok": True, "artifacts": ["dist/leak.html"],
                          "public_paths": ["/invest-class/leak.html"]})); sys.exit(0)
    if target == "env":
        os.makedirs(os.path.join(root, "dist"), exist_ok=True)
        open(os.path.join(root, "dist", "env.html"), "w").write(os.environ.get("PATH", ""))
        print(json.dumps({"ok": True, "artifacts": ["dist/env.html"], "public_paths": []})); sys.exit(0)
    if target == "badurl":
        print(json.dumps({"ok": True, "artifacts": [], "public_paths": ["https://evil.example/"]})); sys.exit(0)
    if request["op"] == "qr":
        os.makedirs(os.path.join(root, "qr"), exist_ok=True)
        png = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                            "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")
        open(os.path.join(root, "qr", target + ".png"), "wb").write(png)
        print(json.dumps({"ok": True, "artifacts": ["qr/" + target + ".png"],
                          "public_paths": ["/invest-class/game-929/real-v2/player.html"]}))
        sys.exit(0)
    os.makedirs(os.path.join(root, "dist"), exist_ok=True)
    open(os.path.join(root, "dist", target + ".html"), "w").write("<p>built</p>")
    if target == "slow":
        import time
        time.sleep(1.5)
    if target == "hang":
        import subprocess, time
        # 留一個孫程序（同一程序群組），模擬仍會切版的下一層
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        time.sleep(120)
    paths = []
    reply = {"ok": True, "artifacts": ["dist/" + target + ".html"]}
    if request["op"] == "publish":
        # 模擬 P4：切版前驗證 Ops 交來的全域鎖（合成；P4 真程式由 P4 實作）
        here = os.path.dirname(__file__)
        sys.path.insert(0, here)
        import lock_handoff
        lock_path = open(os.path.join(here, "lock-path.txt")).read().strip()
        problem = lock_handoff.verify_inherited_lock(request.get("lock_fd"), lock_path)
        if problem:
            print(json.dumps({"ok": False, "error": problem})); sys.exit(3)
        site_log = os.path.join(here, "site-switches.log")
        count = len(open(site_log).read().splitlines()) if os.path.exists(site_log) else 0
        release = "rel-%04d" % (count + 1)
        with open(site_log, "a") as h:
            h.write(release + "\\n")  # 「切版」
        paths = ["/invest-class/materials/course-hub.html", "/invest-class/materials/extension-0929.html"]
        if target != "norelease":
            reply["release_id"] = release
        open(os.path.join(root, "dist", target + ".html"), "a").write(release)
    reply["public_paths"] = paths
    print(json.dumps(reply))
''')


class Workspace:
    """兩個合成內容 git＋adapter＋設定；呼叫端負責 cleanup()。"""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='ops54-')
        self.root = Path(self.tmp.name)
        self.courses = make_repo(self.root / 'live' / 'courses', {
            'LIVE-GUIDE.md': '# 課程內容地圖\n- slides/: 投影片\n- private/: 私人備稿，不公開\n',
            'slides/day1.md': '# Day 1\n開場\n台積電 2330 案例\n收尾\n',
            'slides/day2.md': '# Day 2\n萬海 2615\n萬海 2615 再提一次\n',
            'private/notes.md': '講稿：不公開\n',
            '.gitignore': 'dist-ignored/\n',
        })
        self.media = make_repo(self.root / 'live' / 'self-media', {
            'stock-reports/wafer-report/draft.md': '# 晶圓報告\n草稿\n',
        })
        adapter_dir = self.root / 'adapters' / 'courses' / 'live-edit'
        adapter_dir.mkdir(parents=True)
        (adapter_dir / 'adapter.py').write_text(ADAPTER)
        media_adapter = self.root / 'adapters' / 'self-media' / 'live-edit'
        media_adapter.mkdir(parents=True)
        (media_adapter / 'adapter.py').write_text(ADAPTER)
        self.adapter_log = adapter_dir / 'calls.log'
        self.site_log = adapter_dir / 'site-switches.log'
        self.lock_path = self.root / 'state' / 'locks' / 'global.lock'
        for directory in (adapter_dir, media_adapter):
            shutil.copy(LIVE_EDIT / 'lock_handoff.py', directory / 'lock_handoff.py')
            (directory / 'lock-path.txt').write_text(str(self.lock_path))
        self.config = {
            'server': {'listen': '127.0.0.1', 'port': 18209, 'token_file': str(self.root / 'token'),
                       'python': os.path.realpath(sys.executable),
                       'state_dir': str(self.root / 'state'), 'routes_file': str(self.root / 'routes.json'),
                       'public_origin': 'https://mac-mini.taila0e378.ts.net'},
            'repos': {
                'courses': {'root': str(self.courses), 'public': True,
                            'public_prefixes': ['/invest-class/', '/industry-map/'],
                            'adapter': str(adapter_dir / 'adapter.py'),
                            'adapter_timeout': 30, 'adapter_path_env': '/usr/bin:/bin',
                            'targets': {'build': ['slides', 'boom', 'half', 'escape', 'slow', 'hang'],
                                        'publish': ['site', 'badurl', 'slow', 'norelease', 'hang'],
                                        'qr': {'v2': '/invest-class/game-929/real-v2/player.html',
                                               'ext': '/invest-class/materials/extension-0929.html'}}},
                'self-media': {'root': str(self.media), 'public': False,
                               'adapter': str(media_adapter / 'adapter.py'),
                               'adapter_timeout': 30, 'targets': {'build': ['wafer-report', 'leak', 'env']}},
            },
        }

        routes = json.loads((LIVE_EDIT / 'templates' / 'routes.json.example').read_text(encoding='utf-8'))
        routes['mcp_token_file'] = str(self.root / 'token')
        (self.root / 'routes.json').write_text(json.dumps(routes))

    def write_config(self, extra=None):
        data = dict(self.config)
        if extra:
            data.update(extra)
        path = self.root / 'config.json'
        path.write_text(json.dumps(data))
        return path

    def cleanup(self):
        self.tmp.cleanup()
