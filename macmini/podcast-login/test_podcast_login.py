#!/usr/bin/env python3
"""Tests for macmini/podcast-login (entry program, MacBook dialog script, release tool)."""
from __future__ import annotations

import base64
from contextlib import contextmanager, suppress
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import set_podcast_password as spp  # noqa: E402

PW = "Test-pw-4821"
PW_HASH = hashlib.sha256(PW.encode()).hexdigest()

RECORDING_SETTER = r"""import hashlib, os, sys, json
line = sys.stdin.readline()
rest = sys.stdin.read()
json.dump({"argv": sys.argv[1:], "line": line, "rest": rest,
           "env": dict(os.environ)}, open(sys.argv[0] + ".got", "w"))
mode = open(sys.argv[0] + ".mode").read().strip() if os.path.exists(sys.argv[0] + ".mode") else "ok"
if mode == "reject":
    sys.stderr.write("rejected " + line.strip() + "\n"); sys.exit(2)
if password_path is not None and mode != "fail":
    fd = os.open(password_path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as cred:
        cred.write("third-party-value" if mode == "replacepd-reject" else
                   hashlib.sha256(line.strip().encode()).hexdigest())
if mode == "ok":
    print("OK")
elif mode == "replacepd-reject":
    sys.stderr.write("rejected " + line.strip() + "\n"); sys.exit(2)
elif mode in ("fail", "writefail"):
    sys.stderr.write("boom while saving " + line.strip() + "\n"); sys.exit(5)
elif mode == "echo":
    print(line.strip())
elif mode == "noisy":
    print("saved");
elif mode == "okspace":
    print(" OK ")
elif mode == "lockcheck":
    import fcntl
    fd = os.open(open(sys.argv[0] + ".lockpath").read().strip(), os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); held = False
    except OSError:
        held = True
    open(sys.argv[0] + ".held", "w").write(str(held)); print("OK")
elif mode in ("sleep", "writesleep"):
    import time; time.sleep(5); print("OK")
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="podcast-login-test-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.pd_path = self.tmp / "login-podcast.json"
        self.course_path = self.tmp / "fake-course-credential"
        self.pd_probe = Mock(return_value=None)
        probe_socket = patch.object(spp, "_ProbeSocket", side_effect=AssertionError("Use a substituted PD probe"))
        probe_socket.start()
        self.addCleanup(probe_socket.stop)

    def setter(self, name, mode="ok", password_path=None):
        p = self.tmp / f"{name}.py"
        path = str(password_path) if password_path is not None else None
        p.write_text(f"password_path = {path!r}\n" + RECORDING_SETTER, encoding="utf-8")
        os.chmod(p, 0o700)
        (self.tmp / f"{name}.py.mode").write_text(mode, encoding="utf-8")
        return str(p)

    def got(self, path):
        p = Path(path + ".got")
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def set_both(self, course, pd):
        targets = (("課程", course, True), ("PD", pd, False))
        return spp.locked_set_all(PW, targets, sys.executable, str(self.tmp / "state" / "lock"),
                                  pd_password_path=self.pd_path, pd_probe=self.pd_probe)

    def seed_pd(self, value):
        self.pd_path.write_bytes(value)
        self.pd_path.chmod(0o600)


class ReadPassword(Base):
    def r(self, data: bytes):
        return spp.read_password(io.BytesIO(data))

    def test_one_line(self):
        self.assertEqual(self.r(PW.encode() + b"\n"), PW)
        self.assertEqual(self.r(PW.encode()), PW)
        self.assertEqual(self.r(PW.encode() + b"\r\n"), PW)
        self.assertEqual(self.r("密碼一二三四".encode() + b"\n"), "密碼一二三四")

    def test_rejects(self):
        for data in (b"", b"\n", b"short\n", b"abcdef\nsecond\n", b"abc\tdef\n",
                     b"x" * 129 + b"\n", b"x" * 5000, b"\xff\xfe\xfd\xfc\xfb\xfa\n"):
            with self.assertRaises(spp.InputError, msg=data[:20]):
                self.r(data)

    def test_trailing_blank_lines_ok(self):
        self.assertEqual(self.r(PW.encode() + b"\n\n"), PW)


class PDLoginProbe(unittest.TestCase):
    @contextmanager
    def server(self, status=200, body=b'{"ok":true}', location=None, stall=None, content_length=None,
               byte_interval=None):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                requests.append((self.command, self.path, self.headers.get("Authorization"), data))
                if stall is not None:
                    stall.wait(5)
                    return
                self.send_response(status)
                if location is not None:
                    self.send_header("Location", location)
                self.send_header("X-Test-Detail", PW)
                self.send_header("Content-Length", str(len(body) if content_length is None else content_length))
                with suppress(BrokenPipeError, ConnectionResetError):
                    self.end_headers()
                    if byte_interval is None:
                        self.wfile.write(body)
                    else:
                        for i in range(len(body)):
                            self.wfile.write(body[i:i + 1])
                            time.sleep(byte_interval)

            do_GET = do_POST

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}/api/session/bootstrap", requests
            finally:
                if stall is not None:
                    stall.set()
                server.shutdown()
                thread.join()

    def test_success_sends_one_empty_authenticated_post(self):
        with self.server() as (url, requests):
            self.assertIsNone(spp.probe_pd_login(PW, url))
        auth = "Basic " + base64.b64encode(f"podcast:{PW}".encode()).decode("ascii")
        self.assertEqual(requests, [("POST", "/api/session/bootstrap", auth, b"")])

    def test_http_errors_are_fixed_and_do_not_retry(self):
        cases = {
            401: "HTTP 401（密碼不符或 3002 還不是新版）",
            429: "HTTP 429（被鎖，15 分鐘後再試）",
            500: "HTTP 500",
            201: "HTTP 201",
        }
        for status, expected in cases.items():
            with self.subTest(status=status), self.server(status=status, body=PW.encode()) as (url, requests):
                self.assertEqual(spp.probe_pd_login(PW, url), expected)
                self.assertEqual(len(requests), 1)

    def test_redirect_does_not_follow_location(self):
        for location in ("/redirected", "http://[invalid"):
            with self.subTest(location=location), self.server(status=302, location=location) as (url, requests):
                self.assertEqual(spp.probe_pd_login(PW, url), "HTTP 302")
                self.assertEqual([request[1] for request in requests], ["/api/session/bootstrap"])

    def test_unexpected_bodies(self):
        cases = (
            b'{"ok":false}',
            PW.encode(),
            b'{"ok":1}',
            b'{"ok":true,"extra":null}',
            b'{"ok":true}' + b" " * (64 * 1024) + b"unexpected suffix",
        )
        for index, body in enumerate(cases):
            with self.subTest(case=index), self.server(body=body) as (url, requests):
                self.assertEqual(spp.probe_pd_login(PW, url), '回應不是 {"ok":true}')
                self.assertEqual(len(requests), 1)

    def test_body_limit_and_incomplete_response(self):
        body = b'{"ok":true}'
        with self.server(body=body.ljust(64 * 1024)) as (url, _):
            self.assertIsNone(spp.probe_pd_login(PW, url))
        with self.server(body=body, content_length=len(body) + 1) as (url, _):
            self.assertEqual(spp.probe_pd_login(PW, url), '回應不是 {"ok":true}')

    def test_connection_refused(self):
        # Find a free port, then release it: on macOS a bound but non-listening socket makes
        # connect() hang until the timeout instead of being refused.
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}/api/session/bootstrap"
        self.assertEqual(spp.probe_pd_login(PW, url, timeout=5), "連不上 127.0.0.1:3002")

    def test_timeout(self):
        with self.server(stall=threading.Event()) as (url, requests):
            self.assertEqual(spp.probe_pd_login(PW, url, timeout=0.2), "逾時（超過 0.2 秒）")
            self.assertEqual(len(requests), 1)

    def test_environment_proxies_are_ignored(self):
        proxy = "http://127.0.0.1:9"
        with self.server() as (url, requests), patch.dict(os.environ, {
            "http_proxy": proxy, "HTTP_PROXY": proxy, "all_proxy": proxy, "ALL_PROXY": proxy,
            "no_proxy": "", "NO_PROXY": "",
        }):
            self.assertIsNone(spp.probe_pd_login(PW, url))
            self.assertEqual(len(requests), 1)

    def test_slow_body_respects_total_timeout(self):
        with self.server(body=b" " * 30, byte_interval=0.1) as (url, requests):
            start = time.monotonic()
            reason = spp.probe_pd_login(PW, url, timeout=0.5)
            elapsed = time.monotonic() - start
            self.assertEqual(reason, "逾時（超過 0.5 秒）")
            self.assertLess(elapsed, 1.5)
            self.assertEqual(len(requests), 1)


class SetAll(Base):
    def test_probe_exception_preserves_setter_results_and_redacts_detail(self):
        course = self.setter("course", password_path=self.course_path)
        pd = self.setter("pd", password_path=self.pd_path)
        self.pd_probe.side_effect = RuntimeError("secret-pw")
        rc, lines = self.set_both(course, pd)
        self.assertEqual(rc, 3)
        self.assertEqual(lines, ["PD OK", "課程 OK", "PD 登入 FAIL：驗收程式錯誤"])
        self.assertNotIn("secret-pw", "\n".join(lines))

    def test_course_failure_restores_default_pd_path(self):
        path = self.tmp / ".config/jcv/portfolio-dashboard/login-podcast.json"
        path.parent.mkdir(mode=0o700, parents=True)
        pd = self.setter("pd", password_path=path)
        course = self.setter("course", "reject")
        targets = (("PD", pd, False), ("課程", course, True))
        with patch.dict(os.environ, HOME=str(self.tmp)):
            for previous in (None, b"original"):
                with self.subTest(previous=previous):
                    if previous is not None:
                        path.write_bytes(previous)
                        path.chmod(0o600)
                    rc, lines = spp.set_all(PW, targets, sys.executable, pd_probe=self.pd_probe)
                    self.assertEqual(rc, 1)
                    self.assertIn("課程沒有改", lines[0])
                    self.assertIn("PD 已還原", lines[1])
                    self.assertEqual(path.read_bytes() if path.exists() else None, previous)
        self.pd_probe.assert_not_called()

    def test_both_ok_and_password_only_on_stdin(self):
        a = self.setter("a", password_path=self.course_path)
        b = self.setter("b", password_path=self.pd_path)
        with open(a, "a", encoding="utf-8") as fh:
            fh.write(f"\nassert open({str(self.pd_path)!r}).read() == hashlib.sha256(line.strip().encode()).hexdigest()\n")
        rc, lines = self.set_both(a, b)
        self.assertEqual(rc, 0)
        self.assertEqual(lines, ["PD OK", "課程 OK", "PD 登入 OK"])
        self.assertEqual(self.course_path.read_text(), PW_HASH)
        self.assertEqual(self.pd_path.read_text(), PW_HASH)
        self.pd_probe.assert_called_once_with(PW)
        self.assertNotIn(PW, "\n".join(lines))
        for p in (a, b):
            g = self.got(p)
            self.assertEqual(g["argv"], ["--user", "podcast"])
            self.assertEqual(g["line"], PW + "\n")
            self.assertEqual(g["rest"], "")
            self.assertNotIn(PW, json.dumps(g["env"]))
            self.assertEqual(set(g["env"]) - {"__CF_USER_TEXT_ENCODING", "LC_CTYPE"},
                             {"PATH", "HOME", "LANG"})

    def test_first_failure_stops_and_redacts(self):
        a, b = self.setter("a"), self.setter("b", "fail", self.pd_path)
        self.seed_pd(b"old credential")
        rc, lines = self.set_both(a, b)
        self.assertEqual(rc, 1)
        self.assertIn("PD 失敗：結束碼 5，課程未執行", lines)
        self.assertIn("全部都沒有改", lines)
        self.assertIsNone(self.got(a))
        self.assertEqual(self.pd_path.read_bytes(), b"old credential")
        self.assertNotIn(PW, "\n".join(lines))
        self.pd_probe.assert_not_called()

    def test_course_rejection_restores_existing_or_absent_pd_credential(self):
        self.course_path.write_bytes(b"old course credential")
        a = self.setter("a", "reject", self.course_path)
        b = self.setter("b", password_path=self.pd_path)
        for previous in (None, b"", b"old\x00credential\xff\n"):
            with self.subTest(previous=previous):
                if previous is not None:
                    self.seed_pd(previous)
                rc, lines = self.set_both(a, b)
                self.assertEqual(rc, 1)
                self.assertIn("課程沒有改", lines[0])
                self.assertIn("PD 已還原", lines[1])
                self.assertIn("全部都沒有改", lines)
                self.assertEqual(spp.read_pd_password(self.pd_path), previous)
                self.assertEqual(self.course_path.read_bytes(), b"old course credential")
                if previous is not None:
                    self.assertEqual(self.pd_path.stat().st_mode & 0o777, 0o600)
                self.assertNotIn(PW, "\n".join(lines))
        self.pd_probe.assert_not_called()

    def test_pd_partial_write_restored_and_course_not_run(self):
        for mode in ("writefail", "writesleep"):
            for previous in (None, b"old pd credential"):
                with self.subTest(mode=mode, previous=previous):
                    self.pd_path.unlink(missing_ok=True)
                    if previous is not None:
                        self.seed_pd(previous)
                    a = self.setter("a")
                    b = self.setter("b", mode, self.pd_path)
                    with patch.object(spp, "TIMEOUT_SEC", 1):
                        rc, lines = self.set_both(a, b)
                    self.assertEqual(rc, 1)
                    self.assertIn("逾時" if mode == "writesleep" else "結束碼 5", lines[0])
                    self.assertIn("課程未執行", lines[0])
                    self.assertIn("全部都沒有改", lines)
                    self.assertIsNone(self.got(a))
                    self.assertEqual(spp.read_pd_password(self.pd_path), previous)
                    self.assertNotIn(PW, "\n".join(lines))

    def test_course_failure_preserves_third_party_pd_change(self):
        self.seed_pd(b"old pd credential")
        a = self.setter("a", "replacepd-reject", self.pd_path)
        b = self.setter("b", password_path=self.pd_path)
        rc, lines = self.set_both(a, b)
        self.assertEqual(rc, 1)
        self.assertEqual(self.pd_path.read_bytes(), b"third-party-value")
        self.assertIn("課程沒有改", lines[0])
        self.assertIn("PD 還原失敗：兩邊密碼可能不同，請交 t8", lines)
        self.assertNotIn("全部都沒有改", lines)
        self.assertNotIn(PW, "\n".join(lines))

    def test_pd_restore_rechecks_after_staging_and_discards_temp_file(self):
        self.seed_pd(b"new pd credential")
        fsync = os.fsync

        def change_pd_during_fsync(fd):
            fsync(fd)
            self.pd_path.write_bytes(b"third-party-value")

        with patch.object(spp.os, "fsync", side_effect=change_pd_during_fsync):
            restored = spp.restore_pd_password(self.pd_path, b"old pd credential", b"new pd credential")
        self.assertFalse(restored)
        self.assertEqual(self.pd_path.read_bytes(), b"third-party-value")
        self.assertEqual(list(self.tmp.iterdir()), [self.pd_path])

    def test_unsafe_pd_credential_blocks_both_setters(self):
        a = self.setter("a")
        b = self.setter("b", password_path=self.pd_path)
        original = self.tmp / "original"
        original.write_bytes(b"original credential")
        original.chmod(0o600)
        self.pd_path.symlink_to(original)
        for kind in ("symlink", "group-readable", "fifo"):
            with self.subTest(kind=kind):
                rc, lines = self.set_both(a, b)
                self.assertEqual(rc, 1)
                self.assertIn("專用密碼檔無法安全讀取", lines[0])
                self.assertIn("全部都沒有改", lines)
                self.assertIsNone(self.got(a))
                self.assertIsNone(self.got(b))
                self.assertEqual(original.read_bytes(), b"original credential")
            self.pd_path.unlink()
            if kind == "symlink":
                self.seed_pd(b"too wide")
                self.pd_path.chmod(0o640)
            elif kind == "group-readable":
                os.mkfifo(self.pd_path, 0o600)

    def test_setter_echoing_password_is_failure_and_not_printed(self):
        a = self.setter("a", "echo")
        rc, lines = spp.set_all(PW, (("課程", a, True),), sys.executable)
        self.assertEqual(rc, 1)
        self.assertNotIn(PW, "\n".join(lines))

    def test_setter_must_say_exactly_ok(self):
        a = self.setter("a", "noisy")
        rc, lines = spp.set_all(PW, (("課程", a, True),), sys.executable)
        self.assertEqual(rc, 1)
        self.assertIn("沒有回 OK", lines[0])

    def test_timeout(self):
        a = self.setter("a", "sleep")
        old = spp.TIMEOUT_SEC
        spp.TIMEOUT_SEC = 1
        self.addCleanup(setattr, spp, "TIMEOUT_SEC", old)
        rc, lines = spp.set_all(PW, (("課程", a, True),), sys.executable)
        self.assertEqual(rc, 1)
        self.assertIn("逾時", lines[0])

    def test_unsafe_or_missing_setters_not_run(self):
        a = self.setter("a")
        os.chmod(a, 0o720)
        link = self.tmp / "link.py"
        os.symlink(a, link)  # link to an unsafe file: the real file is what gets checked
        fifo = self.tmp / "fifo.py"
        os.mkfifo(fifo)
        cases = {
            a: "可被其他人改寫",
            str(link): "本身是連結",
            str(fifo): "不是一般檔案",
            "relative.py": "不是絕對路徑",
        }
        for path, want in cases.items():
            rc, lines = spp.set_all(PW, (("課程", path, True),), sys.executable)
            self.assertEqual(rc, 1)
            self.assertIn(want, lines[0])
        self.assertIsNone(self.got(a))

    def test_setter_stderr_never_relayed(self):
        a = self.setter("a", "fail")
        for pw in ("Test\u2028pw-4821", "Test-pw\\n4821", PW):
            rc, lines = spp.set_all(pw, (("課程", a, True),), sys.executable)
            self.assertEqual(rc, 1)
            self.assertNotIn("boom", "\n".join(lines))
            for part in pw.split("\u2028"):
                self.assertNotIn(part, "\n".join(lines))

    def test_broken_later_side_stops_before_any_write(self):
        a, b = self.setter("a"), self.setter("b")
        os.chmod(b, 0o722)
        rc, lines = spp.set_all(PW, (("課程", a, True), ("PD", b, False)), sys.executable)
        self.assertEqual(rc, 1)
        self.assertIsNone(self.got(a), "course must not be written when PD is broken")
        self.assertIn("全部都沒有改", lines[-1])

    def test_writable_parent_dir_refused(self):
        sub = self.tmp / "sub"
        sub.mkdir()
        p = sub / "s.py"
        shutil.copy(self.setter("x"), p)
        os.chmod(p, 0o700)
        os.chmod(sub, 0o777)
        self.addCleanup(os.chmod, sub, 0o700)
        rc, lines = spp.set_all(PW, (("課程", str(p), True),), sys.executable)
        self.assertEqual(rc, 1)
        self.assertIn("上層資料夾可被其他人改寫", lines[0])

    def test_runs_resolved_file_through_current_link(self):
        rel = self.tmp / "releases" / "r1"
        rel.mkdir(parents=True)
        real = rel / "s.py"
        shutil.copy(self.setter("x"), real)
        os.chmod(real, 0o700)
        os.symlink(rel, self.tmp / "current")
        rc, lines = spp.set_all(PW, (("課程", str(self.tmp / "current" / "s.py"), True),), sys.executable)
        self.assertEqual(rc, 0, lines)
        self.assertEqual(self.got(str(real))["line"], PW + "\n")

    def test_broken_path_is_failure_not_skip(self):
        f = self.tmp / "file"
        f.write_text("x")
        a = self.setter("a")
        rc, lines = spp.set_all(PW, (("課程", a, True), ("PD", str(f / "child.py"), False)), sys.executable)
        self.assertEqual(rc, 1)
        self.assertIsNone(self.got(a))

    def test_required_course_missing_fails_and_writes_nothing(self):
        b = self.setter("b")
        rc, lines = spp.set_all(PW, (("課程", str(self.tmp / "nope.py"), True), ("PD", b, False)), sys.executable)
        self.assertEqual(rc, 1)
        self.assertIn("一定要有", lines[0])
        self.assertIsNone(self.got(b))

    def test_course_state_is_uncertain_even_if_pd_is_restored(self):
        for mode in ("writefail", "writesleep", "echo"):
            with self.subTest(mode=mode):
                self.seed_pd(b"old pd credential")
                a = self.setter("a", mode, self.course_path)
                b = self.setter("b", password_path=self.pd_path)
                with patch.object(spp, "TIMEOUT_SEC", 1):
                    rc, lines = self.set_both(a, b)
                self.assertEqual(rc, 1)
                self.assertIn("課程狀態不確定（可能已改成新密碼）", lines[0])
                self.assertIn("PD 已還原成原本的密碼", lines)
                self.assertNotIn("全部都沒有改", lines)
                self.assertEqual(self.pd_path.read_bytes(), b"old pd credential")
                self.assertEqual(self.course_path.read_text(), PW_HASH)
                self.assertNotIn(PW, "\n".join(lines))

    def test_lock_blocks_concurrent_run(self):
        import fcntl
        lock = str(self.tmp / "state" / "lock")
        os.makedirs(os.path.dirname(lock))
        fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        a = self.setter("a")
        rc, lines = spp.locked_set_all(PW, (("課程", a, True),), sys.executable, lock)
        self.assertEqual(rc, 1)
        self.assertIn("另一次設定正在跑", lines[0])
        self.assertIsNone(self.got(a))
        fcntl.flock(fd, fcntl.LOCK_UN)
        rc, _ = spp.locked_set_all(PW, (("課程", a, True),), sys.executable, lock)
        self.assertEqual(rc, 0)

    def test_dangling_current_is_failure_not_skip(self):
        root = self.tmp / "pd"
        (root / "releases").mkdir(parents=True)
        os.symlink(root / "releases" / "gone", root / "current")
        a = self.setter("a")
        rc, lines = spp.set_all(PW, (("課程", a, True), ("PD", str(root / "current" / "s.py"), False)),
                                sys.executable)
        self.assertEqual(rc, 1)
        self.assertIn("失效", lines[0])
        self.assertIsNone(self.got(a), "course must not be written when PD's current is dangling")

    def test_current_outside_releases_with_missing_setter_is_failure(self):
        root = self.tmp / "pd2"
        (root / "releases").mkdir(parents=True)
        other = self.tmp / "other"
        other.mkdir()
        os.symlink(other, root / "current")
        a = self.setter("a")
        rc, lines = spp.set_all(PW, (("課程", a, True), ("PD", str(root / "current" / "s.py"), False)),
                                sys.executable)
        self.assertEqual(rc, 1)
        self.assertIn("releases", lines[0])
        self.assertIsNone(self.got(a))

    def test_setter_with_syntax_error_stops_before_any_write(self):
        a, b = self.setter("a"), self.setter("b")
        Path(b).write_text("def (:\n")
        rc, lines = spp.set_all(PW, (("課程", a, True), ("PD", b, False)), sys.executable)
        self.assertEqual(rc, 1)
        self.assertIn("語法錯誤", lines[0])
        self.assertIsNone(self.got(a))

    def test_timeout_kills_whole_process_group(self):
        a = self.setter("a")
        late = a + ".late"
        child = "import time; time.sleep(3); open(%r, 'w').write('late')" % late
        Path(a).write_text("import subprocess, sys, time\n"
                           "subprocess.Popen([sys.executable, '-c', %r])\n"
                           "time.sleep(30)\n" % child)
        old = spp.TIMEOUT_SEC
        spp.TIMEOUT_SEC = 1
        self.addCleanup(setattr, spp, "TIMEOUT_SEC", old)
        rc, lines = spp.set_all(PW, (("課程", a, True),), sys.executable)
        self.assertEqual(rc, 1)
        self.assertIn("逾時", lines[0])
        import time
        time.sleep(4)
        self.assertFalse(Path(late).exists(), "grandchild must be killed with the group")

    def test_ok_must_be_exact(self):
        rc, lines = spp.set_all(PW, (("課程", self.setter("a", "okspace"), True),), sys.executable)
        self.assertEqual(rc, 1)

    def test_setter_holds_lock_while_running(self):
        lock = str(self.tmp / "state" / "lock")
        a = self.setter("a", "lockcheck")
        Path(a + ".lockpath").write_text(lock)
        rc, lines = spp.locked_set_all(PW, (("課程", a, True),), sys.executable, lock)
        self.assertEqual(rc, 0, lines)
        self.assertEqual(Path(a + ".held").read_text(), "True")

    def test_current_link_must_point_into_sibling_releases(self):
        root = self.tmp / "svc"
        (root / "releases" / "r1").mkdir(parents=True)
        other = self.tmp / "elsewhere"
        other.mkdir()
        for d in (root / "releases" / "r1", other):
            shutil.copy(self.setter("x"), d / "s.py")
            os.chmod(d / "s.py", 0o700)
        os.symlink(other, root / "current")
        rc, lines = spp.set_all(PW, (("課程", str(root / "current" / "s.py"), True),), sys.executable)
        self.assertEqual(rc, 1)
        self.assertIn("releases", lines[0])
        (root / "current").unlink()
        os.symlink(root / "releases" / "r1", root / "current")
        sub_link = root / "releases" / "r1" / "lnk"
        os.symlink(root / "releases" / "r1", sub_link)
        rc, lines = spp.set_all(PW, (("課程", str(root / "current" / "lnk" / "s.py"), True),), sys.executable)
        self.assertEqual(rc, 1, "extra link below current must be refused")
        self.assertIn("連結", lines[0])
        mid = self.tmp / "mid"
        os.symlink(root / "releases", mid)
        rc, lines = spp.set_all(PW, (("課程", str(mid / "r1" / "s.py"), True),), sys.executable)
        self.assertEqual(rc, 1)
        self.assertIn("連結", lines[0])

    def test_not_installed_is_skipped_not_failed(self):
        a = self.setter("a", password_path=self.course_path)
        self.pd_path.symlink_to(self.tmp / "absent")
        missing = str(self.tmp / "missing.py")
        rc, lines = self.set_both(a, missing)
        self.assertEqual(rc, 0)
        self.assertTrue(lines[0].startswith("PD 略過"))
        self.assertEqual(lines[1], "課程 OK")
        self.assertEqual(self.course_path.read_text(), PW_HASH)
        self.assertTrue(self.pd_path.is_symlink())
        self.pd_probe.assert_not_called()
        rc, lines = spp.set_all(PW, (("課程", missing, True), ("PD", missing, False)), sys.executable)
        self.assertEqual(rc, 1, "nothing set must not count as success")

    def test_macmini_setter_python(self):
        self.assertEqual(spp.PYTHON, "/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14")

    def test_targets_are_absolute_and_pd_first(self):
        self.assertEqual([(n, r) for n, _, r in spp.TARGETS], [("PD", False), ("課程", True)])
        for _, p, _ in spp.TARGETS:
            self.assertTrue(os.path.isabs(p))

    def test_pd_password_file_path(self):
        self.assertEqual(spp.PD_PASSWORD_FILE, Path(".config/jcv/portfolio-dashboard/login-podcast.json"))


class Main(Base):
    def run_main(self, argv, data=b"", targets=None):
        out = io.StringIO()
        rc = spp.main(argv, io.BytesIO(data), out, targets or (), sys.executable,
                      str(self.tmp / "state" / "lock"), pd_password_path=self.pd_path, pd_probe=self.pd_probe)
        return rc, out.getvalue()

    def test_ok_flow(self):
        t = (("課程", self.setter("a"), True), ("PD", self.setter("b", password_path=self.pd_path), False))

        def check_lock(password):
            lock = str(self.tmp / "state" / "lock")
            rc, lines = spp.locked_set_all(password, (), sys.executable, lock, pd_probe=self.pd_probe)
            self.assertEqual(rc, 1)
            self.assertIn("另一次設定正在跑", lines[0])

        self.pd_probe.side_effect = check_lock
        rc, out = self.run_main([], PW.encode() + b"\n", t)
        self.assertEqual(rc, 0)
        self.assertEqual(out, "PD OK\n課程 OK\nPD 登入 OK\n")
        self.assertNotIn(PW, out)
        self.pd_probe.assert_called_once_with(PW)

    def test_probe_failure_exits_three_and_keeps_new_credentials(self):
        self.seed_pd(b"old PD credential")
        self.course_path.write_bytes(b"old course credential")
        t = (("課程", self.setter("a", password_path=self.course_path), True),
             ("PD", self.setter("b", password_path=self.pd_path), False))
        self.pd_probe.return_value = "HTTP 500"
        rc, out = self.run_main([], PW.encode() + b"\n", t)
        self.assertEqual(rc, 3)
        self.assertEqual(out, "PD OK\n課程 OK\nPD 登入 FAIL：HTTP 500\n")
        self.pd_probe.assert_called_once_with(PW)
        self.assertEqual(self.pd_path.read_text(), PW_HASH)
        self.assertEqual(self.course_path.read_text(), PW_HASH)
        self.assertNotIn(PW, out)

    def test_failed_run_has_exit_one_and_no_setter_output(self):
        t = (("課程", self.setter("a", "writefail", self.course_path), True),
             ("PD", self.setter("b", password_path=self.pd_path), False))
        stderr = io.StringIO()
        with patch.object(sys, "stderr", stderr):
            rc, out = self.run_main([], PW.encode() + b"\n", t)
        self.assertEqual(rc, 1)
        self.assertIn("課程狀態不確定", out)
        self.assertNotIn(PW, out + stderr.getvalue())
        self.assertNotIn("boom", out + stderr.getvalue())
        self.assertEqual(stderr.getvalue(), "")
        self.pd_probe.assert_not_called()

    def test_bad_input_touches_nothing(self):
        a = self.setter("a")
        rc, out = self.run_main([], b"abc\n", (("課程", a, True),))
        self.assertEqual(rc, 2)
        self.assertIn("沒有設定", out)
        self.assertIsNone(self.got(a))

    def test_status_and_unknown_args(self):
        rc, out = self.run_main(["--status"], targets=(("課程", str(self.tmp / "nope.py"), True),))
        self.assertEqual(rc, 1, "required course missing is not ready")
        self.assertIn("未裝", out)
        rc, out = self.run_main(["--status"], targets=(("課程", self.setter("a"), True),
                                                       ("PD", str(self.tmp / "nope.py"), False)))
        self.assertEqual(rc, 0, out)
        rc, _ = self.run_main(["--password", PW])
        self.assertEqual(rc, 2)

    def test_self_test_cli(self):
        proc = subprocess.run([sys.executable, "-I", "-B", str(HERE / "set_podcast_password.py"),
                               "--self-test"], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("self-test PASS", proc.stdout)


OSA_STUB = """#!/bin/sh
cat >/dev/null
n=$(cat "{d}/n" 2>/dev/null || echo 0); n=$((n+1)); echo $n >"{d}/n"
echo "$@" >>"{d}/osa-args"
a=$(sed -n "${{n}}p" "{d}/answers")
[ "$a" = "__CANCEL__" ] && exit 1
printf '%s\\n' "$a"
"""
SSH_STUB = """#!/bin/sh
echo "$@" >"{d}/ssh-args"
cat >"{d}/ssh-stdin"
echo "課程 OK"; echo "PD OK"
"""


class MacbookScript(Base):
    def setUp(self):
        super().setUp()
        d = self.tmp
        src = (HERE / "macbook-set-password.sh").read_text(encoding="utf-8")
        self.assertEqual(src.count("/usr/bin/osascript"), 1)
        self.assertEqual(src.count("/usr/bin/ssh"), 1)
        for name, body in (("osascript", OSA_STUB), ("ssh", SSH_STUB)):
            p = d / name
            p.write_text(body.format(d=d), encoding="utf-8")
            os.chmod(p, 0o755)
        src = src.replace("/usr/bin/osascript", str(d / "osascript")).replace("/usr/bin/ssh", str(d / "ssh"))
        self.script = d / "script.sh"
        self.script.write_text(src, encoding="utf-8")

    def run_script(self, answers):
        (self.tmp / "answers").write_text("\n".join(answers) + "\n", encoding="utf-8")
        return subprocess.run(["/bin/sh", str(self.script)], capture_output=True, text=True, timeout=30)

    def test_matching_passwords_sent_once_on_stdin(self):
        p = self.run_script([PW, PW])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, "課程 OK\nPD OK\n")
        self.assertEqual((self.tmp / "ssh-stdin").read_text(encoding="utf-8"), PW + "\n")
        args = (self.tmp / "ssh-args").read_text(encoding="utf-8")
        self.assertNotIn(PW, args)
        self.assertIn("mac-mini", args)
        self.assertIn("/usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/podcast-login/current/"
                      "set_podcast_password.py", args)
        self.assertNotIn(PW, (self.tmp / "osa-args").read_text(encoding="utf-8"))
        self.assertNotIn(PW, p.stdout + p.stderr)

    def test_trace_mode_does_not_print_password(self):
        (self.tmp / "answers").write_text(PW + "\n" + PW + "\n", encoding="utf-8")
        p = subprocess.run(["/bin/sh", "-x", str(self.script)], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn(PW, p.stdout + p.stderr)

    def test_exported_variable_not_leaked_to_ssh_env(self):
        (self.tmp / "answers").write_text(PW + "\n" + PW + "\n", encoding="utf-8")
        stub = (self.tmp / "ssh").read_text(encoding="utf-8").replace('echo "$@"', 'env >"{d}/ssh-env"; echo "$@"'.format(d=self.tmp))
        (self.tmp / "ssh").write_text(stub, encoding="utf-8")
        env = dict(os.environ, p1="inherited", p2="inherited")
        p = subprocess.run(["/bin/sh", str(self.script)], capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn(PW, (self.tmp / "ssh-env").read_text(encoding="utf-8"))

    def test_mismatch_or_cancel_sends_nothing(self):
        for answers in ([PW, PW + "x"], ["__CANCEL__"], [PW, "__CANCEL__"], ["", ""]):
            for f in ("n", "ssh-stdin"):
                (self.tmp / f).unlink(missing_ok=True)
            p = self.run_script(answers)
            self.assertEqual(p.returncode, 1, answers)
            self.assertIn("沒有改任何東西", p.stdout)
            self.assertFalse((self.tmp / "ssh-stdin").exists(), answers)
            self.assertNotIn(PW, p.stdout + p.stderr)


class Release(Base):
    def test_cd_rollback_verifies_previous_release_without_running_its_tool(self):
        contract = json.loads((HERE.parents[1] / "deploy" / "cd.json").read_text(encoding="utf-8"))
        podcast = next(c for c in contract["components"] if c["id"] == "podcast-login")
        source = self.tmp / "exported"
        src = source / "macmini" / "podcast-login"
        shutil.copytree(HERE, src, ignore=shutil.ignore_patterns("__pycache__", "test_*.py"))
        runtime = self.tmp / "runtime"
        runtime.mkdir()
        old, new = (runtime / "releases" / (ch * 40) for ch in "ab")
        link = runtime / "current"
        tool = src / "release.py"
        py = [sys.executable, "-I", "-B", str(tool)]

        def run(argv):
            return subprocess.run(argv, capture_output=True, text=True, timeout=60)

        original = tool.read_bytes()
        tool.write_text("raise SystemExit('target release.py must not be run')\n")
        result = run([sys.executable, "-I", "-B", str(HERE / "release.py"), "prepare",
                      "--source-dir", str(source), "--release-dir", str(old), "--sha", old.name])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        tool.write_bytes(original)
        result = run(py + ["prepare", "--source-dir", str(source), "--release-dir", str(new), "--sha", new.name])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        bindings = dict(source_dir=source, release_dir=new, prev_release_dir=old, current_link=link)
        activate, rollback = ([arg.format(**bindings) for arg in podcast[phase][0]]
                              for phase in ("activate", "rollback"))
        for argv in (activate, rollback):
            self.assertEqual(argv[0], spp.PYTHON)
            argv[0] = sys.executable  # CI has no mac-mini runtime volume.
        for argv, target in ((activate, new), (rollback, old), (activate, new)):
            result = run(argv)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(link.resolve(), target)

        with (old / "release.py").open("ab") as fh:
            fh.write(b"# tampered\n")
        result = run(rollback)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("checksum mismatch: release.py", result.stderr)
        self.assertEqual(link.resolve(), new)

    def test_preflight_refuses_writable_runtime(self):
        src = self.tmp / "src"
        (src / "macmini").mkdir(parents=True)
        shutil.copytree(HERE, src / "macmini" / "podcast-login",
                        ignore=shutil.ignore_patterns("__pycache__", "test_*.py"))
        runtime = self.tmp / "rt"
        runtime.mkdir()
        os.chmod(runtime, 0o777)
        p = subprocess.run([sys.executable, "-I", "-B", str(HERE / "release.py"), "preflight",
                            "--source-dir", str(src), "--runtime-root", str(runtime)],
                           capture_output=True, text=True, timeout=60)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("writable", p.stdout + p.stderr)

    def test_prepare_activate_verify(self):
        src = self.tmp / "src"
        (src / "macmini").mkdir(parents=True)
        shutil.copytree(HERE, src / "macmini" / "podcast-login",
                        ignore=shutil.ignore_patterns("__pycache__", "test_*.py"))
        runtime = self.tmp / "runtime"
        runtime.mkdir()
        rel = runtime / "releases" / ("a" * 40)
        tool = str(HERE / "release.py")
        py = [sys.executable, "-I", "-B", tool]
        for args in (["preflight", "--source-dir", str(src), "--runtime-root", str(runtime)],
                     ["prepare", "--source-dir", str(src), "--release-dir", str(rel), "--sha", "a" * 40],
                     ["activate", "--target", str(rel), "--link", str(runtime / "current")]):
            p = subprocess.run(py + args, capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        names = sorted(x.name for x in rel.iterdir())
        self.assertEqual(names, ["SHA256SUMS", "macbook-set-password.sh", "release.py",
                                 "set_podcast_password.py"])
        bad = runtime / "releases" / ("b" * 40)
        shutil.copytree(rel, bad)
        (bad / "macbook-set-password.sh").unlink()
        lines = [ln for ln in (bad / "SHA256SUMS").read_text().splitlines() if "macbook" not in ln]
        (bad / "SHA256SUMS").write_text("\n".join(lines) + "\n")
        p = subprocess.run(py + ["activate", "--target", str(bad), "--link", str(runtime / "current")],
                           capture_output=True, text=True, timeout=60)
        self.assertNotEqual(p.returncode, 0, "release missing the MacBook script must not activate")
        p = subprocess.run(py + ["verify", "--release-dir", str(bad)], capture_output=True, text=True, timeout=60)
        self.assertNotEqual(p.returncode, 0, "verify must require all three files")
        p = subprocess.run(py + ["activate", "--target", os.path.relpath(rel), "--link", str(runtime / "cur2")],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(os.path.isabs(os.readlink(runtime / "cur2")))
        p = subprocess.run([sys.executable, "-I", "-B", str(runtime / "current" / "set_podcast_password.py"),
                            "--self-test"], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=1)
