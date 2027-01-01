#!/usr/bin/env python3
"""Try a launchd LaunchAgent before install and verify its receipt read-only."""
import sys

sys.dont_write_bytecode = True

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import plistlib
import re
import signal
import stat
import subprocess
import tempfile
import time

SCHEMA = "jcv.launchd-gate/v1"
DEFAULT_LAUNCHCTL = "/bin/launchctl"
DEFAULT_LOG = "/usr/bin/log"
STRIP_KEYS = (
    "StartInterval",
    "StartCalendarInterval",
    "KeepAlive",
    "WatchPaths",
    "QueueDirectories",
)
SAFE_ENV_KEYS = frozenset(
    {"PATH", "TZ", "LANG", "LC_ALL", "HOME", "TMPDIR", "USER", "SHELL"}
)
MAX_BYTES = 2 * 1024 * 1024
FUTURE_SKEW_SEC = 600
LOG_TIMEOUT_SEC = 60
TIMEOUT_HINT = "可能在等本人按『允許』，請到 mac-mini 螢幕前看"
PREDICATE = (
    'process == "kernel" AND eventMessage CONTAINS "System Policy:"'
    ' AND eventMessage CONTAINS "deny("'
)
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
INTERP_RE = re.compile(
    r"^(?:python(?:\d+(?:\.\d+)*)?|sh|bash|zsh|dash|ksh|node|ruby|perl)$", re.I
)
# Match the complete one-liner, including only a simple optional die message.
PERL_TIMEOUT_RE = re.compile(
    r"[ \t]*alarm[ \t]+[0-9]+[ \t]*;[ \t]*exec[ \t]+@ARGV"
    r"""(?:[ \t]+or[ \t]+die(?:[ \t]+(?:\$!|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'))?)?"""
    r"[ \t]*;?[ \t]*"
)
DENY_RE = re.compile(r"System Policy:\s+([^(\n]+?)\(\d+\)\s+deny\(")
RUNS_RE = re.compile(r"^\truns = ([1-9]\d*)", re.M)
NOT_RUN_RE = re.compile(r"^\tstate = not running\b", re.M)
EXIT_RE = re.compile(r"^\tlast exit code = (.+)$", re.M)
SECRET_RE = re.compile(
    r"(?:token|secret|passw(?:or)?d|pwd|api[_-]?key|access[_-]?key|private[_-]?key|"
    r"client[_-]?secret|auth(?:orization)?|credential|cookie|session[_-]?id|refresh[_-]?token)[\"']?\s*[:=]"
    r"|Bearer\s+\S+|Basic\s+[A-Za-z0-9+/=]{8,}|gh[pousr]_[A-Za-z0-9_]{10,}|github_pat_[A-Za-z0-9_]{10,}"
    r"|AIza[0-9A-Za-z\-_]{20,}|ya29\.[0-9A-Za-z\-_]+|sk-[A-Za-z0-9\-_]{16,}|xox[baprs]-[A-Za-z0-9\-]{10,}"
    r"|AKIA[0-9A-Z]{16}|(?:bot|\b)\d{8,10}:[A-Za-z0-9_-]{30,}\b"
    r"|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
    r"|[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@|(?:tok|sec|key)_[A-Za-z0-9_-]{8,}",
    re.I,
)
FIELD_CHECKS = (
    ("interpreter_sha256", "INTERPRETER_CHANGED", "直譯器已變更，請重跑 try。"),
    ("program_sha256", "PROGRAM_CHANGED", "程式檔內容已變更，請重跑 try。"),
    ("program_arguments", "ARGS_CHANGED", "plist ProgramArguments 已變更，請重跑 try。"),
    ("working_directory", "WORKDIR_CHANGED", "工作資料夾已變更，請重跑 try。"),
    ("macos_version", "MACOS_CHANGED", "macOS 版本已變更，請重跑 try。"),
    ("env_names", "ENV_CHANGED", "環境變數設定已變更，請重跑 try。"),
)


class GateStop(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code
        self.msg = msg


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise GateStop("INVALID_ARGS", "參數錯誤：{}".format(message))


def _macos_ver():
    return platform.mac_ver()[0] or ("non-macos-" + platform.system())


def _home_paths(env=None):
    candidates = []
    for raw in (
        os.path.expanduser("~"),
        os.path.realpath(os.path.expanduser("~")),
        (env or {}).get("HOME", ""),
    ):
        if isinstance(raw, str):
            norm = raw.rstrip("/")
            if len(norm) > 1 and norm.startswith("/") and norm not in candidates:
                candidates.append(norm)
    candidates.sort(key=len, reverse=True)
    return candidates


def _mask_home(text, homes):
    out = text
    for h in homes:
        pattern = re.escape(h) + r"(?=/|$|[^A-Za-z0-9._-])"
        out = re.sub(pattern, "~", out)
    return out


def _redact(line, secrets):
    if SECRET_RE.search(line) or any(s in line for s in secrets):
        return "（略）"
    return line


def _deny_detail(line):
    marker = "System Policy:"
    if marker in line:
        return line.split(marker, 1)[1].strip()
    return line


def _on_term(_signum, _frame):
    raise KeyboardInterrupt()


def _parse_ts(text):
    if not isinstance(text, str) or not text:
        return None
    norm = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        return None
    if dt.tzinfo and dt.utcoffset() is not None:
        return dt.astimezone(timezone.utc)
    return None


def _read_regular(path, missing_code, missing_msg, nofollow=False):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise GateStop(missing_code, missing_msg)
    except OSError:
        raise GateStop("RECEIPT_NOT_FILE", "無法讀取：{}".format(path))

    if nofollow and stat.S_ISLNK(st.st_mode):
        raise GateStop("RECEIPT_IS_SYMLINK", "收據不可為符號連結，請重跑 try。")

    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | (getattr(os, "O_NOFOLLOW", 0) if nofollow else 0)
    )
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise GateStop(missing_code, missing_msg)
    except OSError:
        raise GateStop("RECEIPT_NOT_FILE", "無法開啟：{}".format(path))

    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_size > MAX_BYTES:
            raise GateStop("RECEIPT_NOT_FILE", "檔案不是一般檔案或超過上限。")
        with os.fdopen(fd, "rb") as s:
            fd = -1
            data = s.read(MAX_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)

    if len(data) > MAX_BYTES:
        raise GateStop("RECEIPT_NOT_FILE", "檔案超過上限。")
    return data


def _sha256_file(path, code, desc):
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            raise GateStop(code, "{}不是一般檔案：{}".format(desc, path))
    except OSError:
        raise GateStop(code, "找不到或無法讀取{}：{}".format(desc, path))

    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _interpreter_index(argv):
    if argv[:2] != ["/usr/bin/perl", "-e"]:
        return 0
    if len(argv) < 3 or not PERL_TIMEOUT_RE.fullmatch(argv[2]):
        raise GateStop("BAD_PLIST", "只支援 perl -e 的 alarm 限時寫法。")
    i = 4 if argv[3:4] == ["--"] else 3
    if i >= len(argv) or not INTERP_RE.fullmatch(Path(argv[i]).name):
        raise GateStop("BAD_PLIST", "perl 限時參數後必須接直譯器和程式檔。")
    return i


def _interpreter_sha256(paths):
    hashes = [_sha256_file(path, "INTERPRETER_MISSING", "直譯器") for path in paths]
    if len(hashes) == 1:
        return hashes[0]  # Keep existing v1 fingerprints for unwrapped jobs.
    return hashlib.sha256("".join(hashes).encode("ascii")).hexdigest()


def _find_prog_idx(argv, interp_idx):
    name = Path(argv[interp_idx]).name.lower()
    if not INTERP_RE.match(name):
        return interp_idx
    i = interp_idx + 1
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            if i + 1 < len(argv):
                return i + 1
            break
        # Perl bundles switches (e.g. -wne). Its -W and -X take no operand.
        if name == "perl" and re.match(r"-[0-9aAcCdDfFgHlnpsStTuUvVwWX]*[eE]", tok):
            raise GateStop("BAD_PLIST", "Perl 使用行內程式，無法對應程式檔。")
        if name != "perl" and tok in ("-W", "-X", "-o"):
            i += 2
            continue
        if tok in ("-c", "-m"):
            raise GateStop("BAD_PLIST", "ProgramArguments 使用 -c/-m，無法對應程式檔。")
        if interp_idx and name in ("node", "ruby") and tok.startswith("-e"):
            raise GateStop("BAD_PLIST", "直譯器使用行內程式，無法對應程式檔。")
        if tok.startswith("-"):
            i += 1
            continue
        return i
    raise GateStop("BAD_PLIST", "找不到直譯器要執行的程式檔參數。")


def _load_plist(path):
    raw = _read_regular(path, "PLIST_MISSING", "找不到 plist：{}".format(path))
    try:
        doc = plistlib.loads(raw)
    except GateStop:
        raise
    except Exception:
        raise GateStop("BAD_PLIST", "plist 格式錯誤無法解析。")

    if not isinstance(doc, dict):
        raise GateStop("BAD_PLIST", "plist 最外層必須是 dict。")
    if "Program" in doc:
        raise GateStop(
            "BAD_PLIST",
            "plist 不可使用 Program 鍵，請改用 ProgramArguments 並寫完整絕對路徑。",
        )

    label = doc.get("Label")
    argv = doc.get("ProgramArguments")
    env = doc.get("EnvironmentVariables") or {}
    wd = doc.get("WorkingDirectory", "")

    if not isinstance(label, str) or not LABEL_RE.fullmatch(label) or ".." in label:
        raise GateStop("BAD_PLIST", "plist Label 不合法。")
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x for x in argv):
        raise GateStop("BAD_PLIST", "ProgramArguments 必須是非空字串陣列。")
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise GateStop("BAD_PLIST", "EnvironmentVariables 必須是字串對照表。")
    if not isinstance(wd, str):
        raise GateStop("BAD_PLIST", "WorkingDirectory 必須是字串。")

    interp_idx = _interpreter_index(argv)
    prog_idx = _find_prog_idx(argv, interp_idx)
    if not os.path.isabs(argv[interp_idx]):
        raise GateStop(
            "BAD_PLIST",
            "直譯器路徑必須是絕對路徑（以 / 開頭），請修改 plist 的 ProgramArguments。",
        )
    if not os.path.isabs(argv[prog_idx]):
        raise GateStop(
            "BAD_PLIST",
            "程式檔路徑必須是絕對路徑（以 / 開頭），請修改 plist 的 ProgramArguments。",
        )
    # Without "or die", Perl can exit zero even if exec failed.
    if interp_idx and not os.access(argv[interp_idx], os.X_OK):
        raise GateStop("INTERPRETER_MISSING", "找不到或無法執行內層直譯器：{}".format(argv[interp_idx]))
    interpreters = [argv[0], argv[interp_idx]] if interp_idx else [argv[0]]
    return doc, label, argv, env, wd, interpreters, prog_idx


def _fingerprint(argv, env, wd, interp_sha, prog_sha, macos_ver):
    blob = json.dumps(
        {
            "program_arguments": argv,
            "environment": sorted(env.items()),
            "working_directory": wd,
            "interpreter_sha256": interp_sha,
            "program_sha256": prog_sha,
            "macos_version": macos_ver,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _reject_constant(_):
    raise GateStop("RECEIPT_CORRUPT", "收據 JSON 含非法數值，請重跑 try。")


def _parse_json_strict(raw):
    def no_dup(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise GateStop("RECEIPT_CORRUPT", "收據 JSON 含重複鍵，請重跑 try。")
            out[k] = v
        return out

    try:
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=no_dup,
            parse_constant=_reject_constant,
        )
    except GateStop:
        raise
    except (UnicodeDecodeError, ValueError, TypeError):
        raise GateStop("RECEIPT_CORRUPT", "收據不是合法的 JSON，請重跑 try。")

    if not isinstance(data, dict):
        raise GateStop("RECEIPT_CORRUPT", "收據最外層必須是 JSON 物件。")
    return data


def _ctl(launchctl, *args):
    cmd = [launchctl] + list(args)
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _is_absent(res):
    if res is None or res.returncode == 0:
        return False
    err = (res.stderr or "").lower()
    return (
        res.returncode == 113
        or "could not find service" in err
        or "not found" in err
    )


def _bootout_verify(launchctl, service, tmp_label):
    old_i = signal.signal(signal.SIGINT, signal.SIG_IGN)
    old_t = signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        for wait in (0.0, 0.1):
            if wait:
                time.sleep(wait)
            _ctl(launchctl, "bootout", service)
            if _is_absent(_ctl(launchctl, "print", service)):
                return True
        print(
            "卸載失敗：暫時排程 {} 仍在載入中（或無法確認狀態），請手動執行：launchctl bootout {}".format(
                tmp_label, service
            ),
            flush=True,
        )
        return False
    finally:
        signal.signal(signal.SIGINT, old_i)
        signal.signal(signal.SIGTERM, old_t)


def _ensure_unloaded(launchctl, service, tmp_label, boot_ok):
    old_i = signal.signal(signal.SIGINT, signal.SIG_IGN)
    old_t = signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        if not boot_ok and _is_absent(_ctl(launchctl, "print", service)):
            return True
        return _bootout_verify(launchctl, service, tmp_label)
    finally:
        signal.signal(signal.SIGINT, old_i)
        signal.signal(signal.SIGTERM, old_t)


def _query_denied(log_bin, t0, interpreters, secrets, homes):
    if log_bin == DEFAULT_LOG:
        time.sleep(1.0)
    cmd = [
        log_bin,
        "show",
        "--start",
        t0.strftime("%Y-%m-%d %H:%M:%S"),
        "--style",
        "compact",
        "--info",
        "--predicate",
        PREDICATE,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=LOG_TIMEOUT_SEC)
    except (OSError, subprocess.TimeoutExpired):
        return False, []
    if res.returncode != 0:
        return False, []

    names = set()
    for path in interpreters:
        names.update((Path(path).name, Path(os.path.realpath(path)).name))
    if any(n.lower().startswith("python") for n in names):
        names.add("Python")

    denied = []
    for line in res.stdout.splitlines():
        m = DENY_RE.search(line)
        if m:
            proc_name = m.group(1).strip()
            if proc_name in names or INTERP_RE.fullmatch(proc_name):
                denied.append(_mask_home(_redact(line.rstrip(), secrets), homes))
    return True, denied


def _write_receipt(receipts_dir, label, fp, rec):
    root = Path(receipts_dir)
    label_dir = root / label
    dest = label_dir / "{}.json".format(fp)
    if any(p.is_symlink() for p in (root, label_dir, dest)):
        raise GateStop("RECEIPT_IS_SYMLINK", "收據路徑不可為符號連結。")

    label_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".receipt-", dir=str(label_dir))
    try:
        payload = (json.dumps(rec, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, dest)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return dest


def _check_fields(data, expected):
    for field, code, msg in FIELD_CHECKS:
        if data.get(field) != expected[field]:
            raise GateStop(code, msg)


def _diagnose_mismatch(label_dir, expected):
    best = None
    candidates = label_dir.glob("*.json") if label_dir.is_dir() else ()
    for item in candidates:
        if item.is_symlink() or not item.is_file():
            continue
        try:
            raw = _read_regular(item, "NO_RECEIPT", "不存在。", nofollow=True)
            data = _parse_json_strict(raw)
            mtime = item.stat().st_mtime_ns
        except (GateStop, OSError):
            continue
        ts = _parse_ts(data.get("timestamp")) or datetime.fromtimestamp(0, tz=timezone.utc)
        key = (ts, mtime)
        if best is None or key > best[0]:
            best = (key, data)

    if best is None:
        raise GateStop("NO_RECEIPT", "找不到這個排程的試跑收據，請先執行 launchd_gate.py try。")
    _check_fields(best[1], expected)
    raise GateStop("ENV_CHANGED", "環境變數設定已變更，請重跑 try。")


def cmd_try(ns):
    if not math.isfinite(ns.timeout) or ns.timeout <= 0:
        raise GateStop("INVALID_ARGS", "--timeout 必須是大於 0 的數字。")

    doc, label, argv, env, wd, interpreters, prog_idx = _load_plist(ns.plist)
    interp_sha = _interpreter_sha256(interpreters)
    actual_prog = os.path.abspath(ns.program) if ns.program else argv[prog_idx]
    prog_sha = _sha256_file(actual_prog, "PROGRAM_MISSING", "程式檔")
    macos_ver = _macos_ver()
    fp = _fingerprint(argv, env, wd, interp_sha, prog_sha, macos_ver)
    homes = _home_paths(env)
    secrets = [v for k, v in env.items() if k not in SAFE_ENV_KEYS and len(v) >= 4]
    tmp_label = "local.jcv.launchd-try.{}".format(os.getpid())
    service = "gui/{}/{}".format(os.getuid(), tmp_label)

    run_args = list(argv)
    run_args[prog_idx] = actual_prog
    run_args.extend(ns.extra)

    exit_code = None
    timed_out = False
    interrupted = False
    boot_ok = False
    started_bootstrap = False
    unloaded = True
    lines = []
    t0 = datetime.now()

    old_term = signal.signal(signal.SIGTERM, _on_term)
    try:
        with tempfile.TemporaryDirectory(prefix="launchd-try-") as td:
            out_file = Path(td) / "out.log"
            err_file = Path(td) / "err.log"
            tmp_plist = Path(td) / "try.plist"
            tmp_doc = {k: v for k, v in doc.items() if k not in STRIP_KEYS}
            tmp_doc.update(
                Label=tmp_label,
                RunAtLoad=True,
                ProgramArguments=run_args,
                StandardOutPath=str(out_file),
                StandardErrorPath=str(err_file),
            )
            tmp_plist.write_bytes(plistlib.dumps(tmp_doc))
            poll = 0.05 if ns.launchctl == DEFAULT_LAUNCHCTL else 0.01

            try:
                started_bootstrap = True
                boot = _ctl(
                    ns.launchctl,
                    "bootstrap",
                    "gui/{}".format(os.getuid()),
                    str(tmp_plist),
                )
                if boot is not None and boot.returncode == 0:
                    boot_ok = True
                    deadline = time.monotonic() + ns.timeout
                    while True:
                        info = _ctl(ns.launchctl, "print", service)
                        if info is None or info.returncode != 0:
                            break
                        if RUNS_RE.search(info.stdout) and NOT_RUN_RE.search(info.stdout):
                            m = EXIT_RE.search(info.stdout)
                            if m and re.fullmatch(r"-?\d+", m.group(1).strip()):
                                exit_code = int(m.group(1).strip())
                            break
                        if time.monotonic() >= deadline:
                            timed_out = True
                            print(TIMEOUT_HINT, flush=True)
                            break
                        time.sleep(poll)
            except KeyboardInterrupt:
                interrupted = True
            finally:
                if started_bootstrap:
                    unloaded = _ensure_unloaded(
                        ns.launchctl, service, tmp_label, boot_ok
                    )

            for p in (out_file, err_file):
                if p.exists():
                    lines.extend(
                        p.read_text(encoding="utf-8", errors="replace").splitlines()
                    )
    finally:
        signal.signal(signal.SIGTERM, old_term)

    log_ok, denied = _query_denied(ns.log_bin, t0, interpreters, secrets, homes)
    ok = (
        boot_ok
        and not timed_out
        and not interrupted
        and exit_code == 0
        and unloaded
        and log_ok
        and not denied
    )
    rec = {
        "schema": SCHEMA,
        "label": label,
        "fingerprint": fp,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "macos_version": macos_ver,
        "program_arguments": [_mask_home(a, homes) for a in argv],
        "env_names": sorted(env.keys()),
        "working_directory": _mask_home(wd, homes),
        "interpreter_sha256": interp_sha,
        "program_sha256": prog_sha,
        "program_override": bool(ns.program),
        "extra_args": list(ns.extra),
        "bootstrap_ok": boot_ok,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "interrupted": interrupted,
        "unloaded": unloaded,
        "log_ok": log_ok,
        "system_denied": denied,
        "output_tail": [_mask_home(_redact(line, secrets), homes) for line in lines[-20:]],
        "ok": ok,
    }
    dest = _write_receipt(ns.receipts, label, fp, rec)
    print(
        "{} label={} exit={} denied={} unloaded={} receipt={}".format(
            "TRY_OK" if ok else "TRY_FAIL",
            label,
            exit_code,
            len(denied),
            unloaded,
            dest.name,
        )
    )
    if not ok:
        reasons = []
        if not boot_ok:
            reasons.append("排程未載入（bootstrap 失敗），請檢查 plist 格式與路徑後重跑 try。")
        if timed_out:
            reasons.append("執行逾時，可能在等本人按「允許」，請到 mac-mini 螢幕前確認後重跑 try。")
        if interrupted:
            reasons.append("執行被中斷（Ctrl-C 或 SIGTERM），請確認後重跑 try。")
        if boot_ok and not timed_out and not interrupted and exit_code != 0:
            if exit_code is None:
                reasons.append("取不到程式結束碼，請檢查收據的 output_tail 後重跑 try。")
            else:
                reasons.append(
                    "程式結束碼為 {}（非 0），請檢查收據的 output_tail 修正錯誤後重跑 try。".format(
                        exit_code
                    )
                )
        if denied:
            reasons.append(
                "系統隱私權限擋下 {} 筆存取，請核對下方被擋紀錄並處理權限後重跑 try。".format(
                    len(denied)
                )
            )
        if not log_ok:
            reasons.append(
                "系統紀錄查詢失敗（log show 未成功），無法確認是否有隱私權限阻擋，請檢查權限後重跑 try。"
            )
        if not unloaded:
            reasons.append("暫時排程未確認卸載，請先執行上方印出的 launchctl bootout 指令清理。")
        for reason in reasons:
            print("原因：{}".format(reason))
    if not ok and denied:
        detail = _deny_detail(denied[0])
        extra_note = "（另有 {} 筆見收據）".format(len(denied) - 1) if len(denied) > 1 else ""
        print(
            "被擋紀錄：{}{}；如果這不是你的程式會讀的位置，可能是同時在跑的別支，等一分鐘再跑一次。".format(
                detail, extra_note
            )
        )
    return 0 if ok else 2


def cmd_check(ns):
    if not math.isfinite(ns.max_age_days) or ns.max_age_days <= 0:
        raise GateStop("INVALID_ARGS", "--max-age-days 必須大於 0。")

    _, label, argv, env, wd, interpreters, prog_idx = _load_plist(ns.plist)
    homes = _home_paths(env)
    expected = {
        "interpreter_sha256": _interpreter_sha256(interpreters),
        "program_sha256": _sha256_file(argv[prog_idx], "PROGRAM_MISSING", "程式檔"),
        "program_arguments": [_mask_home(a, homes) for a in argv],
        "working_directory": _mask_home(wd, homes),
        "macos_version": _macos_ver(),
        "env_names": sorted(env.keys()),
    }
    fp = _fingerprint(
        argv,
        env,
        wd,
        expected["interpreter_sha256"],
        expected["program_sha256"],
        expected["macos_version"],
    )
    root = Path(ns.receipts)
    label_dir = root / label
    dest = label_dir / "{}.json".format(fp)
    if os.path.islink(root) or os.path.islink(label_dir):
        raise GateStop("RECEIPT_IS_SYMLINK", "收據目錄不可為符號連結，請重跑 try。")

    try:
        os.lstat(dest)
    except FileNotFoundError:
        _diagnose_mismatch(label_dir, expected)

    raw = _read_regular(dest, "NO_RECEIPT", "找不到收據。", nofollow=True)
    data = _parse_json_strict(raw)
    if (
        data.get("schema") != SCHEMA
        or data.get("label") != label
        or data.get("fingerprint") != fp
    ):
        raise GateStop("RECEIPT_BAD_SCHEMA", "收據格式或指紋不符，請重跑 try。")

    _check_fields(data, expected)

    denied = data.get("system_denied")
    if isinstance(denied, list) and denied:
        raise GateStop(
            "RECEIPT_DENIED",
            "試跑時系統擋下 {} 筆存取，請先處理隱私權限。".format(len(denied)),
        )
    if (
        data.get("ok") is not True
        or type(data.get("exit_code")) is not int
        or data.get("exit_code") != 0
        or data.get("unloaded") is not True
        or data.get("log_ok") is not True
        or not isinstance(denied, list)
    ):
        raise GateStop(
            "RECEIPT_NOT_OK",
            "收據未通過（ok/exit_code/unloaded/log_ok），請重跑 try。",
        )

    ts = _parse_ts(data.get("timestamp"))
    now = datetime.now(timezone.utc)
    if ts is None:
        raise GateStop("RECEIPT_BAD_TIME", "收據時間欄位缺失或格式錯誤，請重跑 try。")
    if (ts - now).total_seconds() > FUTURE_SKEW_SEC:
        raise GateStop("RECEIPT_FUTURE", "收據時間超過目前時間 10 分鐘以上，請確認系統時間。")
    if (now - ts).total_seconds() > ns.max_age_days * 86400:
        raise GateStop(
            "RECEIPT_EXPIRED",
            "收據超過 {} 天效期，請重跑 try。".format(ns.max_age_days),
        )

    print("GATE_OK label={} fingerprint={} receipt={}".format(label, fp[:12], dest.name))
    return 0


def main(argv=None):
    raw = sys.argv[1:] if argv is None else list(argv)
    args = []
    i = 0
    while i < len(raw):
        if raw[i] == "--extra" and i + 1 < len(raw):
            args.append("--extra=" + raw[i + 1])
            i += 2
        else:
            args.append(raw[i])
            i += 1

    parser = _Parser(prog="launchd_gate.py", allow_abbrev=False)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_try = sub.add_parser("try", allow_abbrev=False)
    for opt, kw in (
        ("--plist", {"required": True}),
        ("--receipts", {"required": True}),
        ("--program", {}),
        ("--extra", {"action": "append", "default": []}),
        ("--timeout", {"type": float, "default": 120.0}),
        ("--launchctl", {"default": DEFAULT_LAUNCHCTL}),
        ("--log-bin", {"default": DEFAULT_LOG}),
    ):
        p_try.add_argument(opt, **kw)

    p_chk = sub.add_parser("check", allow_abbrev=False)
    for opt, kw in (
        ("--plist", {"required": True}),
        ("--receipts", {"required": True}),
        ("--max-age-days", {"type": float, "default": 7.0}),
    ):
        p_chk.add_argument(opt, **kw)

    try:
        ns = parser.parse_args(args)
        if ns.cmd == "try":
            return cmd_try(ns)
        return cmd_check(ns)
    except GateStop as exc:
        msg = _mask_home(exc.msg.replace("\n", " ").strip(), _home_paths())
        print("GATE_STOP {} {}".format(exc.code, msg))
        return 2
    except SystemExit as exc:
        if exc.code in (0, None):
            return 0
        print("GATE_STOP INVALID_ARGS 參數錯誤，請檢查呼叫指令後重試。")
        return 2


if __name__ == "__main__":
    sys.exit(main())
