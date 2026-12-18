#!/usr/bin/env python3
"""Set the shared `podcast` login password on the course site and on PD in one go.

Reads ONE line (the password) from stdin, hands it on stdin to each side's own setter
program in order (PD first, then course), and checks PD login once after both succeed:

    PD OK
    課程 OK
    PD 登入 OK

The password never goes into argv, the environment, a file, or any output. Each setter
is run as `$PY -I -B <setter> --user podcast` and must print exactly `OK`
and exit 0 on success (interface agreed with t10 and t12, 2026-12-12).

PD is skipped until its setter is installed (`PD 略過（還沒裝…）`). On setter failure,
restore the old PD credential only if the file still matches what the entry observed
after the PD setter. A failed course setter can leave the course credential changed.
A failed login check prints `PD 登入 FAIL：<reason>` and keeps both new credentials.

Usage on mac-mini with pinned Python 3.14 (normally fed by macbook-set-password.sh over ssh):
    PY=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14
    printf '%s\\n' "$pw" | "$PY" -I -B set_podcast_password.py
    "$PY" -I -B set_podcast_password.py --status      # read-only; exit 1 if course not usable
    "$PY" -I -B set_podcast_password.py --self-test   # fake setters in a temp dir

Exit codes: 0 at least one setter succeeded and all attempted checks passed.
1 a setter failed or none installed, 2 bad input, 3 both setters succeeded but PD login failed.
Standard library only, still compatible with Python 3.9.
"""
from __future__ import annotations

import base64
from contextlib import closing
import fcntl
import hashlib
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

USER = "podcast"
PYTHON = "/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14"
# (display name, absolute path of that side's setter, required).
# A required side must be installed; an optional side (PD, until PD-31 ships) may be skipped.
TARGETS = (
    ("PD", "/Volumes/JCV-Projects/runtime/portfolio-dashboard/current/scripts/set-login-password.py", False),
    ("課程", "/Volumes/JCV-Projects/runtime/live-edit/course-adapters/courses/current"
             "/scripts/course-live/site/set-podcast-login.py", True),
)
PD_PASSWORD_FILE = Path(".config/jcv/portfolio-dashboard/login-podcast.json")
PD_LOGIN_URL = "http://127.0.0.1:3002/api/session/bootstrap"
PD_LOGIN_TIMEOUT_SEC = 10
PD_LOGIN_MAX_BODY = 64 * 1024
MIN_LEN = 6        # course side's rule for the podcast user; checked here so no side is half-set
MAX_LEN = 128
MAX_STDIN = 4096
TIMEOUT_SEC = 60
# One run at a time, so two runs cannot interleave and leave the sides with different passwords.
LOCK_PATH = os.path.expanduser("~/.local/state/jcv-podcast-login.lock")


class InputError(Exception):
    pass


def read_password(stream) -> str:
    raw = stream.read(MAX_STDIN + 1)
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if len(raw) > MAX_STDIN:
        raise InputError("輸入太長")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError("輸入不是 UTF-8") from None
    line, _, rest = text.partition("\n")
    if line.endswith("\r"):
        line = line[:-1]
    if rest.strip("\r\n"):
        raise InputError("只能有一行密碼")
    if not line:
        raise InputError("沒有收到密碼")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in line):
        raise InputError("密碼不可以有控制字元")
    if len(line) < MIN_LEN:
        raise InputError(f"密碼至少 {MIN_LEN} 個字")
    if len(line) > MAX_LEN:
        raise InputError(f"密碼最多 {MAX_LEN} 個字")
    return line


NOT_INSTALLED = object()
ACL_WRITE = ("write", "append", "add_file", "add_subdirectory", "delete_child", "delete",
             "writeattr", "writeextattr", "writesecurity", "chown")


def _acl_allows_write(path: str) -> bool:
    """macOS only: True if an ACL entry grants any write-like right (or ACLs cannot be read)."""
    if sys.platform != "darwin":
        return False
    try:
        out = subprocess.run(["/bin/ls", "-lde", path], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=10, check=True).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return True
    for line in out.splitlines()[1:]:
        entry = line.strip()
        if " allow " in f" {entry} " and any(r in entry.replace(",", " ").split() for r in ACL_WRITE):
            return True
    return False


def _dirs_safe(d: str) -> str | None:
    """Reason if `d` or any directory above it could be changed by another account, else None.

    lstat is used, so a `current` symlink is checked as the link itself (its owner), while
    the directories it is reached through are checked by their own chain.
    """
    while True:
        try:
            dst = os.lstat(d)
        except OSError as exc:
            return f"讀不到上層資料夾（{exc.strerror}）"
        if dst.st_uid not in (0, os.getuid()):
            return f"上層資料夾不是本帳號或 root 擁有：{d}"
        if not stat.S_ISLNK(dst.st_mode):
            sticky_root = dst.st_uid == 0 and dst.st_mode & stat.S_ISVTX  # e.g. /tmp
            if dst.st_mode & (stat.S_IWGRP | stat.S_IWOTH) and not sticky_root:
                return f"上層資料夾可被其他人改寫：{d}"
            if _acl_allows_write(d):
                return f"上層資料夾有允許寫入的 ACL：{d}"
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def resolve_setter(path: str):
    """Return (real_path, None) if safe to run, (None, NOT_INSTALLED) if absent, else (None, reason).

    Safe means: the real file (after following `current` links) is a regular file owned by
    this account, and neither it nor any directory above it can be changed by another account
    (owner is this account or root; no group/other write bit).
    """
    if not os.path.isabs(path):
        return None, "路徑不是絕對路徑"
    parts = path.split(os.sep)
    # Walk every component: only a component named `current` may be a symlink.
    prefix = os.sep
    for comp in parts[1:]:
        prefix = os.path.join(prefix, comp)
        try:
            cst = os.lstat(prefix)
        except FileNotFoundError:
            break
        except OSError as exc:
            return None, f"讀不到設定程式（{exc.strerror}）"
        if stat.S_ISLNK(cst.st_mode) and comp != "current":
            if prefix == path:
                return None, "設定程式本身是連結（只有上層的 current 可以是連結）"
            return None, f"路徑中有連結（只有名為 current 的那一層可以是連結）：{prefix}"
    try:
        first = os.lstat(path)
    except FileNotFoundError:
        if "current" in parts:
            cur = os.sep.join(parts[:parts.index("current") + 1])
            if os.path.islink(cur) and not os.path.exists(cur):
                return None, "current 指向不存在的版本（已失效，不是還沒裝）"
            if os.path.islink(cur):
                releases = os.path.realpath(os.path.join(os.path.dirname(cur), "releases")) + os.sep
                if not os.path.realpath(cur).startswith(releases):
                    return None, "current 沒有指向同一層的 releases/ 裡"
        return None, NOT_INSTALLED
    except OSError as exc:
        return None, f"讀不到設定程式（{exc.strerror}）"
    if stat.S_ISLNK(first.st_mode):
        return None, "設定程式本身是連結（只有上層的 current 可以是連結）"
    real = os.path.realpath(path)
    # A `current` link must lead into that component's sibling `releases/` directory
    # (the CD/live_root layout), and `releases/` itself must not be a link.
    if "current" in parts:
        root = os.sep.join(parts[:parts.index("current")])
        rel_dir = os.path.join(root, "releases")
        if os.path.islink(rel_dir):
            return None, "releases/ 是連結"
        releases = os.path.realpath(rel_dir) + os.sep
        if not real.startswith(releases):
            return None, "current 沒有指向同一層的 releases/ 裡"
    elif real != os.path.normpath(path):
        return None, "路徑中有連結（只有名為 current 的那一層可以是連結）"
    try:
        st = os.lstat(real)
    except OSError as exc:
        return None, f"讀不到設定程式（{exc.strerror}）"
    if not stat.S_ISREG(st.st_mode):
        return None, "設定程式不是一般檔案"
    if st.st_uid != os.getuid():
        return None, "設定程式不是本帳號擁有"
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return None, "設定程式可被其他人改寫"
    if _acl_allows_write(real):
        return None, "設定程式有允許寫入的 ACL"
    for chain_start in (os.path.dirname(path), os.path.dirname(real)):
        reason = _dirs_safe(chain_start)
        if reason:
            return None, reason
    try:
        with open(real, "rb") as fh:
            compile(fh.read(), real, "exec", dont_inherit=True)
    except OSError as exc:
        return None, f"讀不到設定程式（{exc.strerror}）"
    except (SyntaxError, ValueError):
        return None, "設定程式有語法錯誤"
    return real, None


def check_setter(path: str) -> str | None:
    """Short reason the setter cannot be used (no secrets), or None if it is safe to run."""
    _, reason = resolve_setter(path)
    if reason is NOT_INSTALLED:
        return "未裝（找不到設定程式）"
    return reason


def run_setter(path: str, password: str, python: str,
               lock_fd: int | None = None) -> tuple[int | None, str | None]:
    """Return the exit code and a fixed failure reason. A timeout has no usable exit code."""
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LANG": "en_US.UTF-8"}
    try:
        proc = subprocess.Popen(
            [python, "-I", "-B", path, "--user", USER],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd="/",
            # The setter (and anything it starts) inherits the lock, so even if this entry is
            # killed mid-write the next run cannot start until they have all exited.
            pass_fds=() if lock_fd is None else (lock_fd,),
            start_new_session=True,
        )
    except OSError as exc:
        return None, f"無法執行（{exc.strerror}）"
    try:
        stdout, _ = proc.communicate((password + "\n").encode("utf-8"), timeout=TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # the whole group, not only the direct child
        except OSError:
            pass
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            # Something outside the group still holds the pipes: stop waiting on them.
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe:
                    pipe.close()
            proc.wait(timeout=5)
        return None, f"逾時（超過 {TIMEOUT_SEC} 秒，已停止）"
    out = stdout.decode("utf-8", "replace")
    if proc.returncode == 0 and out in ("OK", "OK\n"):
        return 0, None
    # Never relay the setter's own output: it could contain the password in some form.
    if proc.returncode == 0:
        return 0, "設定程式沒有回 OK"
    return proc.returncode, f"結束碼 {proc.returncode}"


def read_pd_password(path: Path) -> bytes | None:
    """Read a private PD credential, with None representing an absent file."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise OSError("PD 密碼檔須為本帳號擁有且群組和其他人無權限的一般檔")
        return fh.read()


def restore_pd_password(path: Path, previous: bytes | None, written: bytes | None) -> bool:
    """Restore only if the PD file still matches the bytes observed after its setter."""
    if read_pd_password(path) != written:
        return False
    if previous == written:
        return True
    staging = None
    try:
        if previous is None:
            path.unlink()
        else:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as fh:
                staging = Path(fh.name)
                os.fchmod(fh.fileno(), 0o600)
                fh.write(previous)
                fh.flush()
                os.fsync(fh.fileno())
            # Recheck after staging so a change during the temp file write is also detected.
            if read_pd_password(path) != written:
                return False
            os.replace(staging, path)
            staging = None
        dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        return read_pd_password(path) == previous
    finally:
        if staging is not None:
            staging.unlink(missing_ok=True)


def report_pd_recovery(path: Path, previous: bytes | None, written: bytes | None) -> tuple[bool, str]:
    try:
        restored = restore_pd_password(path, previous, written)
    except OSError:
        restored = False
    if not restored:
        return False, "PD 還原失敗：兩邊密碼可能不同，請交 t8"
    if previous == written:
        return True, "PD 密碼沒有改"
    if previous is None:
        return True, "PD 已還原（原本沒有專用密碼檔）"
    return True, "PD 已還原成原本的密碼"


class _ProbeSocket(socket.socket):
    """Apply the deadline even to reads inside HTTP header and chunk parsing."""

    def set_remaining_timeout(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise socket.timeout()
        self.settimeout(remaining)

    def recv_into(self, *args):
        self.set_remaining_timeout()
        return super().recv_into(*args)


def probe_pd_login(password: str, url: str = PD_LOGIN_URL,
                   timeout: float = PD_LOGIN_TIMEOUT_SEC) -> str | None:
    """Check PD once and return only a fixed failure reason, if any."""
    deadline = time.monotonic() + timeout
    auth = base64.b64encode(f"{USER}:{password}".encode("utf-8")).decode("ascii")
    target = urlsplit(url)
    if target.scheme != "http" or target.hostname is None:
        return "連不上 127.0.0.1:3002"
    path = target.path or "/"
    if target.query:
        path += "?" + target.query
    body = bytearray()
    try:
        # The PD endpoint uses direct IPv4 HTTP. HTTPConnection neither proxies nor follows redirects.
        with _ProbeSocket(socket.AF_INET, socket.SOCK_STREAM) as sock, closing(
                HTTPConnection(target.hostname, target.port)) as conn:
            sock.deadline = deadline
            sock.set_remaining_timeout()
            sock.connect((conn.host, conn.port))
            conn.sock = sock
            sock.set_remaining_timeout()
            conn.request("POST", path, body=b"", headers={"Authorization": f"Basic {auth}"})
            with conn.getresponse() as response:
                sock.set_remaining_timeout()
                if response.status == 401:
                    return "HTTP 401（密碼不符或 3002 還不是新版）"
                if response.status == 429:
                    return "HTTP 429（被鎖，15 分鐘後再試）"
                if response.status != 200:
                    return f"HTTP {response.status}"
                while response.length != 0 and len(body) < PD_LOGIN_MAX_BODY:
                    sock.set_remaining_timeout()
                    chunk = response.read1(min(4096, PD_LOGIN_MAX_BODY - len(body)))
                    if not chunk:
                        break
                    body.extend(chunk)
                complete = response.length == 0 or (response.length is None and len(body) < PD_LOGIN_MAX_BODY)
                if time.monotonic() >= deadline:
                    raise socket.timeout()
    except (TimeoutError, socket.timeout):
        return f"逾時（超過 {timeout:g} 秒）"
    except (OSError, HTTPException):
        return "連不上 127.0.0.1:3002"

    if complete:
        try:
            result = json.loads(body)
        except (ValueError, RecursionError):
            result = None
        if isinstance(result, dict) and len(result) == 1 and result.get("ok") is True:
            return None
    return '回應不是 {"ok":true}'


def set_all(password: str, targets=TARGETS, python: str = PYTHON,
            lock_fd: int | None = None, *, pd_password_path: Path | None = None,
            pd_probe=probe_pd_login) -> tuple[int, list[str]]:
    """Set PD and course in order and return the exit code and result lines."""
    plan: dict[str, str] = {}
    broken = []
    lines: list[str] = []
    for name, path, required in targets:
        real, reason = resolve_setter(path)
        if reason is NOT_INSTALLED and required:
            reason = "未裝（找不到設定程式；這一邊一定要有）"
        if reason is NOT_INSTALLED:
            lines.append(f"{name} 略過（還沒裝；裝好後整個重跑一次）")
        elif reason is not None:
            broken.append(f"{name} 失敗：{reason}")
        else:
            plan[name] = real
    if broken:
        return 1, broken + ["全部都沒有改（先修好上面的問題再重跑）"]

    pd_path = pd_password_path if pd_password_path is not None else Path.home() / PD_PASSWORD_FILE
    previous = written = None
    if "PD" in plan:
        try:
            previous = read_pd_password(pd_path)
        except OSError:
            return 1, ["PD 失敗：專用密碼檔無法安全讀取", "全部都沒有改"]
        _, err = run_setter(plan["PD"], password, python, lock_fd)
        try:
            written = read_pd_password(pd_path)
        except OSError:
            return 1, [f"PD 失敗：{err or '專用密碼檔無法安全讀取'}，課程未執行",
                       "PD 還原失敗：兩邊密碼可能不同，請交 t8"]
        if err is not None:
            restored, recovery = report_pd_recovery(pd_path, previous, written)
            lines = [f"PD 失敗：{err}，課程未執行", recovery]
            if restored:
                lines.append("全部都沒有改")
            return 1, lines
        if written is None:
            return 1, ["PD 失敗：設定程式回 OK 後找不到專用密碼檔，課程未執行",
                       "PD 狀態不確定，請交 t8"]

    if "課程" not in plan:
        return (0, ["PD OK"]) if "PD" in plan else (1, lines)
    rc, err = run_setter(plan["課程"], password, python, lock_fd)
    if err is None:
        if "PD" not in plan:
            return 0, lines + ["課程 OK"]
        lines.extend(["PD OK", "課程 OK"])
        try:
            reason = pd_probe(password)
        except Exception:
            reason = "驗收程式錯誤"
        if reason is not None:
            return 3, lines + [f"PD 登入 FAIL：{reason}"]
        return 0, lines + ["PD 登入 OK"]

    # The course setter only guarantees no write on exit code 2.
    course_state = "課程沒有改" if rc == 2 else "課程狀態不確定（可能已改成新密碼）"
    lines.append(f"課程 失敗：{err}，{course_state}")
    restored = True
    if "PD" in plan:
        restored, recovery = report_pd_recovery(pd_path, previous, written)
        lines.append(recovery)
    if rc == 2 and restored:
        lines.append("全部都沒有改")
    return 1, lines


def locked_set_all(password: str, targets=TARGETS, python: str = PYTHON,
                   lock_path: str = LOCK_PATH, *,
                   pd_password_path: Path | None = None,
                   pd_probe=probe_pd_login) -> tuple[int, list[str]]:
    os.makedirs(os.path.dirname(lock_path), mode=0o700, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 1, ["沒有設定：另一次設定正在跑，等它結束再試"]
        return set_all(password, targets, python, fd, pd_password_path=pd_password_path, pd_probe=pd_probe)
    finally:
        os.close(fd)


def status(targets=TARGETS) -> tuple[bool, list[str]]:
    """Read-only readiness: False if a required side cannot be used right now."""
    out = []
    ready = True
    for name, path, required in targets:
        reason = check_setter(path)
        if reason is not None and (required or not reason.startswith("未裝")):
            ready = False
        out.append(f"{name} {'已裝' if reason is None else reason}：{path}")
    return ready, out


FAKE_SETTER = """import hashlib, os, sys
line = sys.stdin.readline().rstrip("\\n")
if sys.argv[1:] != ["--user", "podcast"]:
    sys.stderr.write("bad args\\n"); sys.exit(3)
digest = hashlib.sha256(line.encode("utf-8")).hexdigest()
if sys.argv[0].endswith("a.py") and digest == "{rejected_digest}":
    sys.stderr.write("rejected " + line + "\\n"); sys.exit(2)
fd = os.open(sys.argv[0] + ".got", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as fh:
    fh.write(digest)
print("OK")
"""


def self_test(python: str = sys.executable) -> bool:
    with tempfile.TemporaryDirectory(prefix="podcast-login-selftest-") as tmp_raw:
        tmp = os.path.realpath(tmp_raw)  # e.g. /var -> /private/var on macOS: no links in the path
        a = os.path.join(tmp, "a.py")
        b = os.path.join(tmp, "b.py")
        rejected = "reject-me-pw"
        fake_setter = FAKE_SETTER.format(rejected_digest=hashlib.sha256(rejected.encode()).hexdigest())
        for p in (a, b):
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(fake_setter)
            os.chmod(p, 0o700)
        targets = (("課程", a, True), ("PD", b, False))
        pd_path = Path(b + ".got")
        expected = hashlib.sha256(b"selftest-pw-9").hexdigest()

        def fake_probe(password):
            if password == "selftest-pw-9":
                return None
            return "HTTP 500"

        rc, lines = set_all("selftest-pw-9", targets, python, pd_password_path=pd_path, pd_probe=fake_probe)
        good = rc == 0 and lines == ["PD OK", "課程 OK", "PD 登入 OK"]
        for p in (a, b):
            with open(p + ".got", encoding="utf-8") as fh:
                good = good and fh.read() == expected
        rc2, lines2 = set_all(rejected, targets, python, pd_password_path=pd_path, pd_probe=fake_probe)
        good = good and rc2 == 1 and lines2[0].startswith("課程 失敗") and rejected not in "".join(lines2)
        good = good and lines2[1] == "PD 已還原成原本的密碼" and pd_path.read_text() == expected
        good = good and lines2[-1] == "全部都沒有改"
        rc3, lines3 = set_all("selftest-pw-9", (("課程", a, True), ("PD", os.path.join(tmp, "missing.py"), False)),
                              python, pd_probe=fake_probe)
        good = good and rc3 == 0 and lines3[0].startswith("PD 略過")
        rc4, _ = set_all("selftest-pw-9", (("課程", os.path.join(tmp, "missing.py"), True),),
                         python, pd_probe=fake_probe)
        good = good and rc4 == 1
    return good


def main(argv=None, stdin=None, stdout=None, targets=TARGETS, python: str = PYTHON,
         lock_path: str = LOCK_PATH, *, pd_password_path: Path | None = None,
         pd_probe=probe_pd_login) -> int:
    argv = sys.argv[1:] if argv is None else argv
    stdout = stdout or sys.stdout
    if argv == ["--status"]:
        ready, lines = status(targets)
        for line in lines:
            print(line, file=stdout)
        return 0 if ready else 1
    if argv == ["--self-test"]:
        good = self_test()
        print("self-test PASS" if good else "self-test FAIL", file=stdout)
        return 0 if good else 1
    if argv:
        print("用法：從 stdin 給一行密碼；或 --status、--self-test", file=stdout)
        return 2
    if stdin is None:
        stdin = sys.stdin.buffer
    try:
        password = read_password(stdin)
    except InputError as exc:
        print(f"沒有設定：{exc}", file=stdout)
        return 2
    rc, lines = locked_set_all(password, targets, python, lock_path,
                               pd_password_path=pd_password_path, pd_probe=pd_probe)
    del password
    for line in lines:
        print(line, file=stdout)
    return rc


if __name__ == "__main__":
    sys.exit(main())
