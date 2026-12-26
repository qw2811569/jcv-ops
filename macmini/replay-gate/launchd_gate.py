#!/usr/bin/env python3
"""Try a launchd LaunchAgent before install and verify its receipt read-only."""
import sys

sys.dont_write_bytecode = True

import argparse, hashlib, json, math, os, platform, plistlib, re, signal, stat, subprocess, tempfile, time
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = "jcv.launchd-gate/v1"
DEFAULT_LAUNCHCTL, DEFAULT_LOG = "/bin/launchctl", "/usr/bin/log"
STRIP_KEYS = ("StartInterval", "StartCalendarInterval", "KeepAlive", "WatchPaths", "QueueDirectories")
SAFE_ENV_KEYS = frozenset({"PATH", "TZ", "LANG", "LC_ALL", "HOME", "TMPDIR", "USER", "SHELL"})
MAX_BYTES, FUTURE_SKEW_SEC, LOG_TIMEOUT_SEC = 2 * 1024 * 1024, 600, 60
TIMEOUT_HINT = "可能在等本人按『允許』，請到 mac-mini 螢幕前看"
PREDICATE = 'process == "kernel" AND eventMessage CONTAINS "System Policy:" AND eventMessage CONTAINS "deny("'
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
INTERP_RE = re.compile(r"^(?:python(?:\d+(?:\.\d+)*)?|sh|bash|zsh|dash|ksh|node|ruby|perl)$", re.I)
DENY_RE = re.compile(r"System Policy:\s+([^(\n]+?)\(\d+\)\s+deny\(")
RUNS_RE, NOT_RUN_RE = re.compile(r"^\truns = ([1-9]\d*)", re.M), re.compile(r"^\tstate = not running\b", re.M)
EXIT_RE = re.compile(r"^\tlast exit code = (.+)$", re.M)
SECRET_RE = re.compile(
    r"(?:token|secret|passw(?:or)?d|pwd|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret|auth(?:orization)?|credential|cookie|session[_-]?id|refresh[_-]?token)\s*[:=]"
    r"|Bearer\s+\S+|Basic\s+[A-Za-z0-9+/=]{8,}|gh[pousr]_[A-Za-z0-9_]{10,}|github_pat_[A-Za-z0-9_]{10,}|AIza[0-9A-Za-z\-_]{20,}|ya29\.[0-9A-Za-z\-_]+"
    r"|sk-[A-Za-z0-9\-_]{16,}|xox[baprs]-[A-Za-z0-9\-]{10,}|AKIA[0-9A-Z]{16}|(?:bot|\b)\d{8,10}:[A-Za-z0-9_-]{30,}\b"
    r"|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@|(?:tok|sec|key)_[A-Za-z0-9_-]{8,}", re.I)
FIELD_CHECKS = (("interpreter_sha256", "INTERPRETER_CHANGED", "直譯器已變更，請重跑 try。"), ("program_sha256", "PROGRAM_CHANGED", "程式檔內容已變更，請重跑 try。"),
                ("program_arguments", "ARGS_CHANGED", "plist ProgramArguments 已變更，請重跑 try。"), ("working_directory", "WORKDIR_CHANGED", "工作資料夾已變更，請重跑 try。"),
                ("macos_version", "MACOS_CHANGED", "macOS 版本已變更，請重跑 try。"), ("env_names", "ENV_CHANGED", "環境變數設定已變更，請重跑 try。"))

class GateStop(Exception):
    def __init__(self, code, msg): super().__init__(msg); self.code, self.msg = code, msg
class _Parser(argparse.ArgumentParser):
    def error(self, message): raise GateStop("INVALID_ARGS", "參數錯誤：{}".format(message))

def _macos_ver(): return platform.mac_ver()[0] or ("non-macos-" + platform.system())
def _redact(line, secrets): return "（略）" if (SECRET_RE.search(line) or any(s in line for s in secrets)) else line
def _on_term(_signum, _frame): raise KeyboardInterrupt()

def _parse_ts(text):
    if not isinstance(text, str) or not text: return None
    try: dt = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError: return None
    return dt.astimezone(timezone.utc) if (dt.tzinfo and dt.utcoffset() is not None) else None

def _read_regular(path, missing_code, missing_msg, nofollow=False):
    try: st = os.lstat(path)
    except FileNotFoundError: raise GateStop(missing_code, missing_msg)
    except OSError: raise GateStop("RECEIPT_NOT_FILE", "無法讀取：{}".format(path))
    if nofollow and stat.S_ISLNK(st.st_mode): raise GateStop("RECEIPT_IS_SYMLINK", "收據不可為符號連結，請重跑 try。")
    try: fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | (getattr(os, "O_NOFOLLOW", 0) if nofollow else 0))
    except FileNotFoundError: raise GateStop(missing_code, missing_msg)
    except OSError: raise GateStop("RECEIPT_NOT_FILE", "無法開啟：{}".format(path))
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_size > MAX_BYTES: raise GateStop("RECEIPT_NOT_FILE", "檔案不是一般檔案或超過上限。")
        with os.fdopen(fd, "rb") as s: fd = -1; data = s.read(MAX_BYTES + 1)
    finally:
        if fd >= 0: os.close(fd)
    if len(data) > MAX_BYTES: raise GateStop("RECEIPT_NOT_FILE", "檔案超過上限。")
    return data

def _sha256_file(path, code, desc):
    try:
        if not stat.S_ISREG(os.stat(path).st_mode): raise GateStop(code, "{}不是一般檔案：{}".format(desc, path))
    except OSError: raise GateStop(code, "找不到或無法讀取{}：{}".format(desc, path))
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""): h.update(chunk)
    return h.hexdigest()

def _find_prog_idx(argv):
    if not INTERP_RE.match(Path(argv[0]).name): return 0
    i = 1
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            if i + 1 < len(argv): return i + 1
            break
        if tok in ("-W", "-X", "-o"): i += 2; continue
        if tok in ("-c", "-m"): raise GateStop("BAD_PLIST", "ProgramArguments 使用 -c/-m，無法對應程式檔。")
        if tok.startswith("-"): i += 1; continue
        return i
    raise GateStop("BAD_PLIST", "找不到直譯器要執行的程式檔參數。")

def _load_plist(path):
    try: doc = plistlib.loads(_read_regular(path, "PLIST_MISSING", "找不到 plist：{}".format(path)))
    except GateStop: raise
    except Exception: raise GateStop("BAD_PLIST", "plist 格式錯誤無法解析。")
    if not isinstance(doc, dict): raise GateStop("BAD_PLIST", "plist 最外層必須是 dict。")
    label, argv, env, wd = doc.get("Label"), doc.get("ProgramArguments"), doc.get("EnvironmentVariables") or {}, doc.get("WorkingDirectory", "")
    if not isinstance(label, str) or not LABEL_RE.fullmatch(label) or ".." in label: raise GateStop("BAD_PLIST", "plist Label 不合法。")
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x for x in argv): raise GateStop("BAD_PLIST", "ProgramArguments 必須是非空字串陣列。")
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()): raise GateStop("BAD_PLIST", "EnvironmentVariables 必須是字串對照表。")
    if not isinstance(wd, str): raise GateStop("BAD_PLIST", "WorkingDirectory 必須是字串。")
    return doc, label, argv, env, wd, _find_prog_idx(argv)

def _fingerprint(argv, env, wd, interp_sha, prog_sha, macos_ver):
    blob = json.dumps({"program_arguments": argv, "environment": sorted(env.items()), "working_directory": wd,
                       "interpreter_sha256": interp_sha, "program_sha256": prog_sha, "macos_version": macos_ver},
                      sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()

def _parse_json_strict(raw):
    def no_dup(pairs):
        out = {}
        for k, v in pairs:
            if k in out: raise GateStop("RECEIPT_CORRUPT", "收據 JSON 含重複鍵，請重跑 try。")
            out[k] = v
        return out
    try: data = json.loads(raw.decode("utf-8"), object_pairs_hook=no_dup, parse_constant=lambda _: (_ for _ in ()).throw(GateStop("RECEIPT_CORRUPT", "收據 JSON 含非法數值，請重跑 try。")))
    except GateStop: raise
    except (UnicodeDecodeError, ValueError, TypeError): raise GateStop("RECEIPT_CORRUPT", "收據不是合法的 JSON，請重跑 try。")
    if not isinstance(data, dict): raise GateStop("RECEIPT_CORRUPT", "收據最外層必須是 JSON 物件。")
    return data

def _ctl(launchctl, *args):
    try: return subprocess.run([launchctl] + list(args), capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc: return subprocess.CompletedProcess([launchctl] + list(args), 127, "", str(exc))

def _bootout_verify(launchctl, service, tmp_label):
    old_i, old_t = signal.signal(signal.SIGINT, signal.SIG_IGN), signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        for wait in (0.0, 0.1):
            if wait: time.sleep(wait)
            _ctl(launchctl, "bootout", service)
            if _ctl(launchctl, "print", service).returncode != 0: return True
        print("卸載失敗：暫時排程 {} 仍在載入中，請手動執行：launchctl bootout {}".format(tmp_label, service), flush=True)
        return False
    finally: signal.signal(signal.SIGINT, old_i); signal.signal(signal.SIGTERM, old_t)

def _query_denied(log_bin, t0, interp_path, secrets):
    if log_bin == DEFAULT_LOG: time.sleep(1.0)
    cmd = [log_bin, "show", "--start", t0.strftime("%Y-%m-%d %H:%M:%S"), "--style", "compact", "--info", "--predicate", PREDICATE]
    try: res = subprocess.run(cmd, capture_output=True, text=True, timeout=LOG_TIMEOUT_SEC)
    except (OSError, subprocess.TimeoutExpired): return False, []
    if res.returncode != 0: return False, []
    names = {Path(interp_path).name, Path(os.path.realpath(interp_path)).name}
    if any(n.lower().startswith("python") for n in names): names.add("Python")
    return True, [_redact(l.rstrip(), secrets) for l in res.stdout.splitlines() if (m := DENY_RE.search(l)) and m.group(1).strip() in names]

def _write_receipt(receipts_dir, label, fp, rec):
    root, label_dir = Path(receipts_dir), Path(receipts_dir) / label
    dest = label_dir / "{}.json".format(fp)
    if any(p.is_symlink() for p in (root, label_dir, dest)): raise GateStop("RECEIPT_IS_SYMLINK", "收據路徑不可為符號連結。")
    label_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".receipt-", dir=str(label_dir))
    try:
        with os.fdopen(fd, "wb") as f: f.write((json.dumps(rec, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        os.chmod(tmp_name, 0o600); os.replace(tmp_name, dest)
    except BaseException:
        if os.path.exists(tmp_name): os.unlink(tmp_name)
        raise
    return dest

def _check_fields(data, expected):
    for field, code, msg in FIELD_CHECKS:
        if data.get(field) != expected[field]: raise GateStop(code, msg)

def _diagnose_mismatch(label_dir, expected):
    best = None
    for item in (label_dir.glob("*.json") if label_dir.is_dir() else ()):
        if item.is_symlink() or not item.is_file(): continue
        try: data, mtime = _parse_json_strict(_read_regular(item, "NO_RECEIPT", "不存在。", nofollow=True)), item.stat().st_mtime_ns
        except (GateStop, OSError): continue
        key = (_parse_ts(data.get("timestamp")) or datetime.fromtimestamp(0, tz=timezone.utc), mtime)
        if best is None or key > best[0]: best = (key, data)
    if best is None: raise GateStop("NO_RECEIPT", "找不到這個排程的試跑收據，請先執行 launchd_gate.py try。")
    _check_fields(best[1], expected)
    raise GateStop("ENV_CHANGED", "環境變數設定已變更，請重跑 try。")

def cmd_try(ns):
    if not math.isfinite(ns.timeout) or ns.timeout <= 0: raise GateStop("INVALID_ARGS", "--timeout 必須是大於 0 的數字。")
    doc, label, argv, env, wd, prog_idx = _load_plist(ns.plist)
    interp_sha, actual_prog = _sha256_file(argv[0], "INTERPRETER_MISSING", "直譯器"), (os.path.abspath(ns.program) if ns.program else argv[prog_idx])
    prog_sha, macos_ver = _sha256_file(actual_prog, "PROGRAM_MISSING", "程式檔"), _macos_ver()
    fp, secrets = _fingerprint(argv, env, wd, interp_sha, prog_sha, macos_ver), [v for k, v in env.items() if k not in SAFE_ENV_KEYS and len(v) >= 4]
    tmp_label = "local.jcv.launchd-try.{}".format(os.getpid()); service = "gui/{}/{}".format(os.getuid(), tmp_label)
    run_args = list(argv); run_args[prog_idx] = actual_prog; run_args.extend(ns.extra)
    exit_code, timed_out, interrupted, boot_ok, unloaded, lines, t0 = None, False, False, False, True, [], datetime.now()
    old_term = signal.signal(signal.SIGTERM, _on_term)
    try:
        with tempfile.TemporaryDirectory(prefix="launchd-try-") as td:
            out_file, err_file, tmp_plist = Path(td) / "out.log", Path(td) / "err.log", Path(td) / "try.plist"
            tmp_doc = {k: v for k, v in doc.items() if k not in STRIP_KEYS}
            tmp_doc.update(Label=tmp_label, RunAtLoad=True, ProgramArguments=run_args, StandardOutPath=str(out_file), StandardErrorPath=str(err_file))
            tmp_plist.write_bytes(plistlib.dumps(tmp_doc))
            poll = 0.05 if ns.launchctl == DEFAULT_LAUNCHCTL else 0.01
            if _ctl(ns.launchctl, "bootstrap", "gui/{}".format(os.getuid()), str(tmp_plist)).returncode != 0:
                if _ctl(ns.launchctl, "print", service).returncode == 0: unloaded = _bootout_verify(ns.launchctl, service, tmp_label)
            else:
                boot_ok, deadline = True, time.monotonic() + ns.timeout
                try:
                    while True:
                        info = _ctl(ns.launchctl, "print", service)
                        if info.returncode != 0: break
                        if RUNS_RE.search(info.stdout) and NOT_RUN_RE.search(info.stdout):
                            m = EXIT_RE.search(info.stdout)
                            if m and re.fullmatch(r"-?\d+", m.group(1).strip()): exit_code = int(m.group(1).strip())
                            break
                        if time.monotonic() >= deadline: timed_out = True; print(TIMEOUT_HINT, flush=True); break
                        time.sleep(poll)
                except KeyboardInterrupt: interrupted = True
                finally: unloaded = _bootout_verify(ns.launchctl, service, tmp_label)
            for p in (out_file, err_file):
                if p.exists(): lines.extend(p.read_text(encoding="utf-8", errors="replace").splitlines())
    finally: signal.signal(signal.SIGTERM, old_term)
    log_ok, denied = _query_denied(ns.log_bin, t0, argv[0], secrets)
    ok = boot_ok and not timed_out and not interrupted and exit_code == 0 and unloaded and log_ok and not denied
    rec = {"schema": SCHEMA, "label": label, "fingerprint": fp, "timestamp": datetime.now(timezone.utc).isoformat(), "macos_version": macos_ver, "program_arguments": argv,
           "env_names": sorted(env.keys()), "working_directory": wd, "interpreter_sha256": interp_sha, "program_sha256": prog_sha, "program_override": bool(ns.program), "extra_args": list(ns.extra),
           "bootstrap_ok": boot_ok, "exit_code": exit_code, "timed_out": timed_out, "interrupted": interrupted, "unloaded": unloaded, "log_ok": log_ok, "system_denied": denied, "output_tail": [_redact(l, secrets) for l in lines[-20:]], "ok": ok}
    dest = _write_receipt(ns.receipts, label, fp, rec)
    print("{} label={} exit={} denied={} unloaded={} receipt={}".format("TRY_OK" if ok else "TRY_FAIL", label, exit_code, len(denied), unloaded, dest.name))
    return 0 if ok else 2

def cmd_check(ns):
    if not math.isfinite(ns.max_age_days) or ns.max_age_days <= 0: raise GateStop("INVALID_ARGS", "--max-age-days 必須大於 0。")
    _, label, argv, env, wd, prog_idx = _load_plist(ns.plist)
    expected = {"interpreter_sha256": _sha256_file(argv[0], "INTERPRETER_MISSING", "直譯器"), "program_sha256": _sha256_file(argv[prog_idx], "PROGRAM_MISSING", "程式檔"),
                "program_arguments": argv, "working_directory": wd, "macos_version": _macos_ver(), "env_names": sorted(env.keys())}
    fp = _fingerprint(argv, env, wd, expected["interpreter_sha256"], expected["program_sha256"], expected["macos_version"])
    root = Path(ns.receipts); label_dir = root / label; dest = label_dir / "{}.json".format(fp)
    if os.path.islink(root) or os.path.islink(label_dir): raise GateStop("RECEIPT_IS_SYMLINK", "收據目錄不可為符號連結，請重跑 try。")
    try: os.lstat(dest)
    except FileNotFoundError: _diagnose_mismatch(label_dir, expected)
    data = _parse_json_strict(_read_regular(dest, "NO_RECEIPT", "找不到收據。", nofollow=True))
    if data.get("schema") != SCHEMA or data.get("label") != label or data.get("fingerprint") != fp: raise GateStop("RECEIPT_BAD_SCHEMA", "收據格式或指紋不符，請重跑 try。")
    _check_fields(data, expected)
    denied = data.get("system_denied")
    if isinstance(denied, list) and denied: raise GateStop("RECEIPT_DENIED", "試跑時系統擋下 {} 筆存取，請先處理隱私權限。".format(len(denied)))
    if data.get("ok") is not True or type(data.get("exit_code")) is not int or data.get("exit_code") != 0 or data.get("unloaded") is not True or data.get("log_ok") is not True or not isinstance(denied, list):
        raise GateStop("RECEIPT_NOT_OK", "收據未通過（ok/exit_code/unloaded/log_ok），請重跑 try。")
    ts, now = _parse_ts(data.get("timestamp")), datetime.now(timezone.utc)
    if ts is None: raise GateStop("RECEIPT_BAD_TIME", "收據時間欄位缺失或格式錯誤，請重跑 try。")
    if (ts - now).total_seconds() > FUTURE_SKEW_SEC: raise GateStop("RECEIPT_FUTURE", "收據時間超過目前時間 10 分鐘以上，請確認系統時間。")
    if (now - ts).total_seconds() > ns.max_age_days * 86400: raise GateStop("RECEIPT_EXPIRED", "收據超過 {} 天效期，請重跑 try。".format(ns.max_age_days))
    print("GATE_OK label={} fingerprint={} receipt={}".format(label, fp[:12], dest.name)); return 0

def main(argv=None):
    raw, args, i = sys.argv[1:] if argv is None else list(argv), [], 0
    while i < len(raw):
        args.append("--extra=" + raw[i + 1] if raw[i] == "--extra" and i + 1 < len(raw) else raw[i])
        i += 2 if raw[i] == "--extra" and i + 1 < len(raw) else 1
    parser = _Parser(prog="launchd_gate.py", allow_abbrev=False); sub = parser.add_subparsers(dest="cmd", required=True)
    p_try, p_chk = sub.add_parser("try", allow_abbrev=False), sub.add_parser("check", allow_abbrev=False)
    for opt, kw in (("--plist", {"required": True}), ("--receipts", {"required": True}), ("--program", {}), ("--extra", {"action": "append", "default": []}),
                    ("--timeout", {"type": float, "default": 120.0}), ("--launchctl", {"default": DEFAULT_LAUNCHCTL}), ("--log-bin", {"default": DEFAULT_LOG})): p_try.add_argument(opt, **kw)
    for opt, kw in (("--plist", {"required": True}), ("--receipts", {"required": True}), ("--max-age-days", {"type": float, "default": 7.0})): p_chk.add_argument(opt, **kw)
    try: ns = parser.parse_args(args); return cmd_try(ns) if ns.cmd == "try" else cmd_check(ns)
    except GateStop as exc: print("GATE_STOP {} {}".format(exc.code, exc.msg.replace("\n", " ").strip())); return 2
    except SystemExit as exc: return 0 if exc.code in (0, None) else (print("GATE_STOP INVALID_ARGS 參數錯誤，請檢查呼叫指令後重試。") or 2)

if __name__ == "__main__": sys.exit(main())
