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
    /usr/bin/python3 -I -B set_podcast_password.py --status      # which setters are installed
    /usr/bin/python3 -I -B set_podcast_password.py --self-test   # fake setters in a temp dir

Exit codes: 0 no side failed and at least one set; 1 a side failed or none installed; 2 bad input.
Compatible with macOS /usr/bin/python3 (3.9+), standard library only.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile

USER = "podcast"
PYTHON = "/usr/bin/python3"
# (display name, absolute path of that side's setter). Order matters: course first.
TARGETS = (
    ("課程", "/Volumes/JCV-Projects/runtime/live-edit/course-adapters/courses/current"
             "/scripts/course-live/site/set-podcast-login.py"),
    ("PD", "/Volumes/JCV-Projects/runtime/portfolio-dashboard/current/scripts/set-login-password.py"),
)
MIN_LEN = 6        # course side's rule for the podcast user; checked here so no side is half-set
MAX_LEN = 128
MAX_STDIN = 4096
TIMEOUT_SEC = 60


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


def check_setter(path: str) -> str | None:
    """Return None if the setter file is safe to run, else a short reason (no secrets)."""
    if not os.path.isabs(path):
        return "路徑不是絕對路徑"
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return "未裝（找不到設定程式）"
    except OSError as exc:
        return f"讀不到設定程式（{exc.strerror}）"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return "設定程式不是一般檔案"
    if st.st_uid != os.getuid():
        return "設定程式不是本帳號擁有"
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return "設定程式可被其他人改寫"
    return None


def _redact(text: str, password: str) -> str:
    text = text.replace(password, "***") if password else text
    return text[:200]


def run_setter(path: str, password: str, python: str) -> str | None:
    """Run one setter. Return None on success, else a short reason with the password redacted."""
    env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/"), "LANG": "en_US.UTF-8"}
    try:
        proc = subprocess.run(
            [python, "-I", "-B", path, "--user", USER],
            input=(password + "\n").encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd="/",
            timeout=TIMEOUT_SEC,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return f"逾時（超過 {TIMEOUT_SEC} 秒）"
    except OSError as exc:
        return f"無法執行（{exc.strerror}）"
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    if proc.returncode == 0 and out.strip() == "OK" and password not in out:
        return None
    last = next((ln for ln in reversed(err.strip().splitlines()) if ln.strip()), "")
    reason = f"結束碼 {proc.returncode}"
    if proc.returncode == 0:
        reason = "設定程式沒有回 OK"
    if last:
        reason += "：" + _redact(last.strip(), password)
    return reason


def set_all(password: str, targets=TARGETS, python: str = PYTHON) -> tuple[bool, list[str]]:
    """Success means: no side failed and at least one side was set.

    A side whose setter file does not exist yet (not installed) is skipped, not failed:
    run again after it is installed to set it too.
    """
    lines: list[str] = []
    failed = False
    done = 0
    for name, path in targets:
        if failed:
            lines.append(f"{name} 未執行（前一個失敗；修好後整個重跑）")
            continue
        if os.path.isabs(path) and not os.path.lexists(path):
            lines.append(f"{name} 略過（還沒裝；裝好後整個重跑一次）")
            continue
        reason = check_setter(path) or run_setter(path, password, python)
        if reason is None:
            done += 1
            lines.append(f"{name} OK")
        else:
            failed = True
            lines.append(f"{name} 失敗：{reason}")
    return (not failed and done > 0), lines


def status(targets=TARGETS) -> list[str]:
    out = []
    for name, path in targets:
        reason = check_setter(path)
        out.append(f"{name} {'已裝' if reason is None else reason}：{path}")
    return out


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
    with tempfile.TemporaryDirectory(prefix="podcast-login-selftest-") as tmp:
        a = os.path.join(tmp, "a.py")
        b = os.path.join(tmp, "b.py")
        for p in (a, b):
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(FAKE_SETTER)
            os.chmod(p, 0o700)
        targets = (("課程", a), ("PD", b))
        ok, lines = set_all("selftest-pw-9", targets, python)
        good = ok and lines == ["課程 OK", "PD OK"]
        for p in (a, b):
            with open(p + ".got", encoding="utf-8") as fh:
                good = good and fh.read() == "selftest-pw-9"
        ok2, lines2 = set_all("reject-me-pw", targets, python)
        good = good and not ok2 and lines2[0].startswith("課程 失敗") and "reject-me-pw" not in lines2[0]
        good = good and lines2[1].startswith("PD 未執行")
        ok3, lines3 = set_all("selftest-pw-9", (("課程", a), ("PD", os.path.join(tmp, "missing.py"))), python)
        good = good and ok3 and lines3[1].startswith("PD 略過")
        ok4, _ = set_all("selftest-pw-9", (("PD", os.path.join(tmp, "missing.py")),), python)
        good = good and not ok4
    return good


def main(argv=None, stdin=None, stdout=None, targets=TARGETS, python: str = PYTHON) -> int:
    argv = sys.argv[1:] if argv is None else argv
    stdout = stdout or sys.stdout
    if argv == ["--status"]:
        for line in status(targets):
            print(line, file=stdout)
        return 0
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
    ok, lines = set_all(password, targets, python)
    del password
    for line in lines:
        print(line, file=stdout)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
