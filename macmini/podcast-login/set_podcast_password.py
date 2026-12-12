#!/usr/bin/env python3
"""Set the shared `podcast` login password on the course site and on PD in one go.

Reads ONE line (the password) from stdin, hands it on stdin to each side's own setter
program in order (course first, then PD), and prints one short line per side:

    課程 OK
    PD OK

The password never goes into argv, the environment, a file, or any output. Each setter
is run as `/usr/bin/python3 -I -B <setter> --user podcast` and must print exactly `OK`
and exit 0 on success (interface agreed with t10 and t12, 2026-12-12).

A side whose setter is not installed yet is skipped (`PD 略過（還沒裝…）`); run again
once it is installed. If one side fails, the later sides are NOT run, so both sides never end up with
different passwords from one run; fix the cause and run again (re-setting is safe).

Usage (on mac-mini; normally fed by macbook-set-password.sh over ssh):
    printf '%s\\n' "$pw" | /usr/bin/python3 -I -B set_podcast_password.py
    /usr/bin/python3 -I -B set_podcast_password.py --status      # read-only; exit 1 if course not usable
    /usr/bin/python3 -I -B set_podcast_password.py --self-test   # fake setters in a temp dir

Exit codes: 0 no side failed and at least one set; 1 a side failed or none installed; 2 bad input.
Compatible with macOS /usr/bin/python3 (3.9+), standard library only.
"""
from __future__ import annotations

import fcntl
import os
import signal
import stat
import subprocess
import sys
import tempfile

USER = "podcast"
PYTHON = "/usr/bin/python3"
# (display name, absolute path of that side's setter, required). Order matters: course first.
# A required side must be installed; an optional side (PD, until PD-31 ships) may be skipped.
TARGETS = (
    ("課程", "/Volumes/JCV-Projects/runtime/live-edit/course-adapters/courses/current"
             "/scripts/course-live/site/set-podcast-login.py", True),
    ("PD", "/Volumes/JCV-Projects/runtime/portfolio-dashboard/current/scripts/set-login-password.py", False),
)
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


def run_setter(path: str, password: str, python: str, lock_fd: int | None = None) -> str | None:
    """Run one setter. Return None on success, else a short reason with the password redacted."""
    env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/"), "LANG": "en_US.UTF-8"}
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
        return f"無法執行（{exc.strerror}）"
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
        return f"逾時（超過 {TIMEOUT_SEC} 秒，已停止）"
    out = stdout.decode("utf-8", "replace")
    if proc.returncode == 0 and out in ("OK", "OK\n"):
        return None
    # Never relay the setter's own output: it could contain the password in some form.
    if proc.returncode == 0:
        return "設定程式沒有回 OK"
    return f"結束碼 {proc.returncode}（詳情請在 mac-mini 直接看該設定程式）"


def set_all(password: str, targets=TARGETS, python: str = PYTHON,
            lock_fd: int | None = None) -> tuple[bool, list[str]]:
    """Success means: no side failed and every required side was set.

    Every side is checked BEFORE any side is written, so a side that is broken, or a required
    side that is not installed, stops the run with nothing changed. An optional side whose
    setter does not exist yet is skipped: run again after it is installed to set it too.
    If a setter fails after an earlier side was already written, the result says which side
    already has the new password; running again with the same password repairs it.
    """
    plan = []
    for name, path, required in targets:
        real, reason = resolve_setter(path)
        if reason is NOT_INSTALLED and required:
            reason = "未裝（找不到設定程式；這一邊一定要有）"
        plan.append((name, real, reason))
    broken = [(n, r) for n, _, r in plan if r is not None and r is not NOT_INSTALLED]
    if broken:
        lines = [f"{n} 失敗：{r}" for n, r in broken]
        lines.append("全部都沒有改（先修好上面的問題再重跑）")
        return False, lines
    lines: list[str] = []
    written: list[str] = []
    failed = False
    for name, real, reason in plan:
        if reason is NOT_INSTALLED:
            lines.append(f"{name} 略過（還沒裝；裝好後整個重跑一次）")
            continue
        if failed:
            lines.append(f"{name} 未執行（前一個失敗）")
            continue
        err = run_setter(real, password, python, lock_fd)
        if err is None:
            written.append(name)
            lines.append(f"{name} OK")
        else:
            failed = True
            lines.append(f"{name} 失敗：{err}；這一邊是否已改成新密碼不確定")
    if failed and written:
        lines.append(f"注意：確定已改成新密碼的只有 {'、'.join(written)}，其他邊狀態不確定。"
                     "請用同一個密碼整個重跑一次補齊；講者／主持台等其他帳號不受影響。")
    return (not failed and bool(written)), lines


def locked_set_all(password: str, targets=TARGETS, python: str = PYTHON,
                   lock_path: str = LOCK_PATH) -> tuple[bool, list[str]]:
    os.makedirs(os.path.dirname(lock_path), mode=0o700, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False, ["沒有設定：另一次設定正在跑，等它結束再試"]
        return set_all(password, targets, python, fd)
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


FAKE_SETTER = """import sys
line = sys.stdin.readline().rstrip("\\n")
if sys.argv[1:] != ["--user", "podcast"]:
    sys.stderr.write("bad args\\n"); sys.exit(3)
if line == "reject-me-pw":
    sys.stderr.write("rejected " + line + "\\n"); sys.exit(4)
open(sys.argv[0] + ".got", "w").write(line)
print("OK")
"""


def self_test(python: str = sys.executable) -> bool:
    with tempfile.TemporaryDirectory(prefix="podcast-login-selftest-") as tmp_raw:
        tmp = os.path.realpath(tmp_raw)  # e.g. /var -> /private/var on macOS: no links in the path
        a = os.path.join(tmp, "a.py")
        b = os.path.join(tmp, "b.py")
        for p in (a, b):
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(FAKE_SETTER)
            os.chmod(p, 0o700)
        targets = (("課程", a, True), ("PD", b, False))
        ok, lines = set_all("selftest-pw-9", targets, python)
        good = ok and lines == ["課程 OK", "PD OK"]
        for p in (a, b):
            with open(p + ".got", encoding="utf-8") as fh:
                good = good and fh.read() == "selftest-pw-9"
        ok2, lines2 = set_all("reject-me-pw", targets, python)
        good = good and not ok2 and lines2[0].startswith("課程 失敗") and "reject-me-pw" not in "".join(lines2)
        good = good and lines2[1].startswith("PD 未執行")
        ok3, lines3 = set_all("selftest-pw-9", (("課程", a, True), ("PD", os.path.join(tmp, "missing.py"), False)), python)
        good = good and ok3 and lines3[1].startswith("PD 略過")
        ok4, _ = set_all("selftest-pw-9", (("課程", os.path.join(tmp, "missing.py"), True),), python)
        good = good and not ok4
    return good


def main(argv=None, stdin=None, stdout=None, targets=TARGETS, python: str = PYTHON,
         lock_path: str = LOCK_PATH) -> int:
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
    ok, lines = locked_set_all(password, targets, python, lock_path)
    del password
    for line in lines:
        print(line, file=stdout)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
