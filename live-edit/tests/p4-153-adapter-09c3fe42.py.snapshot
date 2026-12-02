#!/usr/bin/env python3
"""courses 的 live-edit repo adapter（Ops 契約 v1）。只用 Python 標準函式庫。

HA 把本 repo 的已審版本安裝到內容樹外、連接器不可寫的位置，由 Ops 以固定 interpreter
與固定安裝路徑呼叫（不經 shell、不帶參數）。stdin 一個 UTF-8 JSON 物件：

  {"version":1,"op":"build","target":"<核准 ID>","content_root":"<絕對路徑>"}

- build：交給同一安裝樹的 scripts/course-live/content/builder.py（固定產生器）。
- publish／qr：原樣轉交同一安裝樹的 scripts/course-live/site/adapter.py（JC-121），
  stdout 與 exit code 原樣回傳；該模組未安裝時明確失敗 site_module_missing。
成功 exit 0，stdout 一個 JSON：{"ok":true,"artifacts":[...],"public_paths":[...]}。
失敗非零，stdout {"ok":false,"error":"<固定代碼>"}；不回 traceback、token 或整份 log。
本檔不載入、不執行內容根裡的任何程式。
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOWED_KEYS = {"version", "op", "target", "content_root"}
# Ops→P4 publish 交接（OPS-54）：只有 publish 可多帶 lock_fd。整數本身不是授權；
# 本檔不取鎖、不重新 open，只把同一個已繼承的描述符原號傳給受信 site adapter，由它（#154）驗是否真的受鎖。
PUBLISH_KEYS = ALLOWED_KEYS | {"lock_fd"}
MAX_INPUT = 64 * 1024
SITE_TIMEOUT = 900


def emit(code, obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return code


def fail(error, code=2):
    return emit(code, {"ok": False, "error": error})


def parse(raw):
    if len(raw) > MAX_INPUT:
        return None, "bad_request"
    try:
        req = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, "bad_request"
    if not isinstance(req, dict):
        return None, "bad_request"
    allowed = PUBLISH_KEYS if req.get("op") == "publish" else ALLOWED_KEYS
    if set(req) - allowed:
        return None, "bad_request"
    if "lock_fd" in req:
        fd = req["lock_fd"]
        if not isinstance(fd, int) or isinstance(fd, bool) or fd < 3:
            return None, "bad_request"
        try:
            os.fstat(fd)  # 必須是本行程已繼承、開著的描述符；不開新檔補位
        except OSError:
            return None, "bad_request"
    if req.get("version") != 1 or isinstance(req.get("version"), bool):
        return None, "unsupported_version"
    if req.get("op") not in ("build", "publish", "qr"):
        return None, "unsupported_op"
    for key in ("target", "content_root"):
        if not isinstance(req.get(key), str) or not req[key]:
            return None, "bad_request"
    if not os.path.isabs(req["content_root"]):
        return None, "bad_content_root"
    return req, None


def load_builder():
    path = ROOT / "scripts" / "course-live" / "content" / "builder.py"
    spec = importlib.util.spec_from_file_location("jcv_courses_live_builder", str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def delegate_site(raw, lock_fd=None):
    site = ROOT / "scripts" / "course-live" / "site" / "adapter.py"
    if site.is_symlink() or not site.is_file():
        return fail("site_module_missing", 3)
    try:
        # stdin 原文照傳（含 lock_fd 號碼）；pass_fds 讓子程序拿到同一號、同一個 open file description。
        proc = subprocess.run([sys.executable, str(site)], input=raw, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, cwd=str(ROOT), timeout=SITE_TIMEOUT,
                              pass_fds=(lock_fd,) if lock_fd is not None else ())
    except subprocess.TimeoutExpired:
        return fail("site_timeout", 3)
    try:
        out = json.loads(proc.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return fail("site_bad_output", 3)
    if not isinstance(out, dict) or not isinstance(out.get("ok"), bool) or out["ok"] != (proc.returncode == 0):
        return fail("site_bad_output", 3)
    return emit(proc.returncode, out)


def main():
    raw = sys.stdin.buffer.read(MAX_INPUT + 1)
    req, error = parse(raw)
    if error:
        return fail(error)
    if req["op"] in ("publish", "qr"):
        # 子工具的 JSON 整份原樣回傳（publish 的 release_id 等欄位不剝除）。
        return delegate_site(raw, req.get("lock_fd") if req["op"] == "publish" else None)
    try:
        builder = load_builder()
    except Exception:  # noqa: BLE001
        return fail("internal_error", 3)
    code, result = builder.build(req["target"], req["content_root"])
    return emit(code, result)


if __name__ == "__main__":
    sys.exit(main())
