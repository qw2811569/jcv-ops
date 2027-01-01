#!/usr/bin/env python3
"""Interrupt-and-rerun drill for macmini/cd-puller/cd_puller.py (JO-82, R3 prepare-only tx).

Reuses FakeApiState, start_fake_server, CdHarness, and SAFE_NOW from test_cd_puller.py.
Standard library only; compatible with Python 3.9 and 3.14.
Never touches production paths, ~/.config, LaunchAgents, real GitHub, or Telegram.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import cd_puller as cd  # noqa: E402
import test_cd_puller as tcp  # noqa: E402

TARGET_REL = "macmini/cd-puller/cd_puller.py"
TARGET_PATH = HERE / "cd_puller.py"
SAFE_NOW = tcp.SAFE_NOW
MAX_SAMPLED_EVENTS = 60
MAX_WORKERS = 3
MAX_RECOVERY_ROUNDS = 3
MISSED_SUCCESS = "可能漏一則成功通知（設計如此）"
PRIORITY_EVENTS = frozenset({"os.rename", "os.replace", "os.symlink", "subprocess.Popen"})
IGNORED_FIELDS = [
    "at_utc", "updated_at_utc", "built_at_utc", "started_at_utc", "expires_at_utc",
    "last_attempt_utc", "queued_at_utc", "last_tick_utc", "paused_at_utc",
    "duration_sec", "elapsed_sec",
    "last_receipt (timestamp and random hex suffix in filename)",
    "staging dir random 8-hex suffix",
    "per-run dynamic commit SHAs (mapped distinctly as <V1> and <V2>) and contract SHA-256",
]
_IGNORED_KEY_SET = frozenset({
    "at_utc", "updated_at_utc", "built_at_utc", "started_at_utc", "expires_at_utc",
    "last_attempt_utc", "queued_at_utc", "last_tick_utc", "paused_at_utc",
    "duration_sec", "elapsed_sec",
})
_RECEIPT_RE = re.compile(r"\d{8}T\d{6}Z-([^/]+)-([0-9a-f]{12}|none)-[0-9a-f]{6}\.json(?=\.|$|\s|')")
_STAGING_RE = re.compile(r"(/(?:staging|alt-staging)|<ALT_STG>)/([^/]+-[0-9a-f]{12})-[0-9a-f]{8}(/|$)")
_PREP_TX_NAME = "qw2811569_demo__svc-main.json"


def _ensure_internal_tmpdir() -> str:
    cur = os.environ.get("TMPDIR", "")
    if not cur or cur.startswith("/Volumes/"):
        os.environ["TMPDIR"] = "/tmp"
        tempfile.tempdir = "/tmp"
        return "/tmp"
    tempfile.tempdir = cur
    return cur


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _format_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _short_label(val: object, root_str: str) -> str:
    text = str(val or "").replace(root_str, "<TMP>") if root_str else str(val or "")
    text = _STAGING_RE.sub(r"\1/\2-<R>\3", text).replace("\n", " ").replace("\r", " ")
    return text[:69] + "..." if len(text) > 72 else text


def _is_write_open_event(args: tuple) -> bool:
    if len(args) < 3:
        return False
    mode, flags = args[1], args[2]
    if isinstance(mode, str) and any(ch in mode for ch in "wax+"):
        return True
    return mode is None and isinstance(flags, int) and bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))


def _is_mutating_event(event: str, args: tuple, ignore_paths: set[str]) -> bool:
    if event == "open":
        return bool(args) and str(args[0] or "") not in ignore_paths and _is_write_open_event(args)
    return event in ("os.rename", "os.replace", "os.remove", "os.mkdir", "os.symlink", "subprocess.Popen") or event.startswith("shutil.")


def _write_kill_log(kill_log: Path | None, rec: dict) -> None:
    if kill_log is None:
        return
    fd = os.open(str(kill_log), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def _child_main(args: argparse.Namespace) -> int:
    reg_path = Path(args.registry)
    trace_path = Path(args.trace) if args.trace else None
    kill_log = Path(args.kill_log) if args.kill_log else None
    kill_at, kill_rule, root_str, stg_str = args.kill_at, args.kill_rule, args.root_prefix or "", args.staging_root_prefix or ""
    def _mask_paths(s: str) -> str:
        out = s.replace(stg_str, "<ALT_STG>") if stg_str else s
        return out.replace(root_str, "<TMP>") if root_str else out
    ignore_paths: set[str] = set()
    for p in (trace_path, kill_log):
        if p is not None:
            ignore_paths.add(str(p))
            ignore_paths.add(os.path.realpath(str(p)))
    state = {"count": 0, "armed": False, "killed": False, "records": [], "in_hook": False, "in_stg_rmtree": False, "stg_rm_count": 0}

    def _kill_group(idx: int, event: str, label: str, full_target: str, argv_list: list[str] | None = None) -> None:
        if state["killed"]:
            return
        state["killed"] = True
        payload: dict = {"index": idx, "event": event, "target": label, "full_target": full_target, "signal": int(signal.SIGKILL)}
        if argv_list is not None:
            payload["argv"] = argv_list
        _write_kill_log(kill_log, payload)
        os.killpg(os.getpgrp(), signal.SIGKILL)

    def _audit_hook(event: str, ev_args: tuple) -> None:
        if not state["armed"] or state["in_hook"] or not _is_mutating_event(event, ev_args, ignore_paths):
            return
        state["in_hook"] = True
        try:
            state["count"] += 1
            idx = state["count"]
            argv_list: list[str] | None = None
            if event == "subprocess.Popen" and len(ev_args) >= 2:
                argv_list = [_mask_paths(str(x)) for x in (ev_args[1] or [])]
                full_t = " ".join(argv_list)
                label = _short_label(full_t, "")
            elif event in ("os.rename", "os.replace", "os.symlink") and len(ev_args) >= 2:
                s0 = _mask_paths(str(ev_args[0]))
                s1 = _mask_paths(str(ev_args[1]))
                full_t = f"{s0} -> {s1}"
                label = f"{_short_label(s0, '')} -> {_short_label(s1, '')}"
            else:
                raw0 = str(ev_args[0] if ev_args else "")
                full_t = _mask_paths(raw0)
                label = _short_label(full_t, "")
            if trace_path is not None:
                rec = {"index": idx, "event": event, "target": label, "full_target": full_t}
                if argv_list is not None:
                    rec["argv"] = argv_list
                state["records"].append(rec)
            if kill_at is not None and idx == kill_at:
                _kill_group(idx, event, label, full_t, argv_list)
            if kill_rule == "prepare-done-pre-activate" and event == "os.remove" and "/_cd/tx/" in full_t.replace("\\", "/") and full_t.endswith(".json"):
                _kill_group(idx, event, label, full_t, argv_list)
            if kill_rule == "staging-rmtree-mid":
                norm_t = full_t.replace("\\", "/")
                if event == "shutil.rmtree" and not state["in_stg_rmtree"] and ("/staging/" in norm_t or "/alt-staging/" in norm_t or "<ALT_STG>/" in norm_t):
                    state["in_stg_rmtree"] = True
                elif state["in_stg_rmtree"] and event == "os.remove":
                    state["stg_rm_count"] += 1
                    if state["stg_rm_count"] == 2:
                        _kill_group(idx, event, label, full_t, argv_list)
            if kill_rule and event == "subprocess.Popen" and argv_list is not None:
                is_two_svc = any(x.endswith("two_svc.py") for x in argv_list)
                if kill_rule == "export-mid" and "-I" in argv_list and "_export_worker" in " ".join(argv_list):
                    _kill_group(idx, event, label, full_t, argv_list)
                elif kill_rule == "prepare-mid" and is_two_svc and "prepare-b" in argv_list:
                    _kill_group(idx, event, label, full_t, argv_list)
                elif kill_rule == "between-activate-a-b" and is_two_svc and "activate-b" in argv_list:
                    _kill_group(idx, event, label, full_t, argv_list)
                elif kill_rule == "mirror-init-mid" and "git" in argv_list[0] and "init" in argv_list and "--bare" in argv_list:
                    _kill_group(idx, event, label, full_t, argv_list)
        finally:
            state["in_hook"] = False

    if kill_rule == "notify-before-send":
        orig_dispatch = cd.dispatch_telegram
        def _kill_before_tg(tg_cfg, text):
            del tg_cfg, text
            _kill_group(state["count"], "dispatch_telegram.before", "telegram", "telegram")
            return orig_dispatch({}, "")
        cd.dispatch_telegram = _kill_before_tg
    elif kill_rule == "notify-after-send":
        orig_dispatch = cd.dispatch_telegram
        def _kill_after_tg(tg_cfg, text):
            ok, status = orig_dispatch(tg_cfg, text)
            if ok:
                _kill_group(state["count"], "dispatch_telegram.after", "telegram", "telegram")
            return ok, status
        cd.dispatch_telegram = _kill_after_tg
    if args.switch_after_old_release_rename:
        orig_rename = cd.os.rename
        sw_target = Path(args.switch_after_old_release_rename)
        sw_link = sw_target.parent.parent / "current"
        sw_done = {"done": False}
        def _rename_then_switch(src, dst, *ra, **rkw):
            res = orig_rename(src, dst, *ra, **rkw)
            if not sw_done["done"] and str(dst).endswith(".old-release"):
                sw_done["done"] = True
                cd.atomic_symlink(sw_target, sw_link)
            return res
        cd.os.rename = _rename_then_switch
    if args.fail_tx_unlink:
        orig_unlink = Path.unlink
        def _deny_tx_unlink(self_p: Path, missing_ok: bool = False):
            if "/_cd/tx/" in str(self_p).replace("\\", "/") and self_p.suffix == ".json":
                raise PermissionError(f"denied tx unlink: {self_p}")
            return orig_unlink(self_p, missing_ok=missing_ok)
        Path.unlink = _deny_tx_unlink

    sys.addaudithook(_audit_hook)
    state["armed"] = True
    try:
        run_args = ["run", "--registry", str(reg_path)]
        if args.now:
            run_args.extend(["--now", args.now])
        rc = cd.main(run_args)
    finally:
        state["armed"] = False
    if trace_path is not None:
        trace_path.write_text(json.dumps(state["records"], ensure_ascii=False, indent=2), encoding="utf-8")
    return rc


def _two_svc_script_source() -> str:
    return (
        "import os, secrets, shutil, sys\n"
        "from pathlib import Path\n"
        "cmd = sys.argv[1]\n"
        "def atomic_link(target: Path, link: Path) -> None:\n"
        "    link.parent.mkdir(parents=True, exist_ok=True)\n"
        "    tmp = link.with_name('.current.' + str(os.getpid()) + '.' + secrets.token_hex(4) + '.tmp')\n"
        "    if tmp.is_symlink() or tmp.exists(): tmp.unlink()\n"
        "    os.symlink(str(target), str(tmp)); os.replace(str(tmp), str(link))\n"
        "def log_restart(rt: Path, line: str) -> None:\n"
        "    with (rt / 'restarts.log').open('a', encoding='utf-8') as f: f.write(line + '\\n')\n"
        "def read_mode(rel_dir: Path, name: str) -> str:\n"
        "    p = rel_dir / 'app' / name\n"
        "    return p.read_text(encoding='utf-8').strip() if p.exists() else 'ok'\n"
        "if cmd == 'prepare-a':\n"
        "    src, rel = Path(sys.argv[2]), Path(sys.argv[3]); sub = sys.argv[4] if len(sys.argv) > 4 else 'app'\n"
        "    (rel / sub).mkdir(parents=True, exist_ok=True); shutil.copy2(src / sub / 'ver.txt', rel / sub / 'ver.txt')\n"
        "elif cmd == 'prepare-b':\n"
        "    src, rel = Path(sys.argv[2]), Path(sys.argv[3]); sub = sys.argv[4] if len(sys.argv) > 4 else 'app'\n"
        "    dst_dir = rel / sub; dst_dir.mkdir(parents=True, exist_ok=True)\n"
        "    for item in (src / sub).iterdir():\n"
        "        if item.name == 'ver.txt': continue\n"
        "        dst = dst_dir / item.name\n"
        "        if item.is_dir(): shutil.copytree(item, dst, dirs_exist_ok=True)\n"
        "        else: shutil.copy2(item, dst)\n"
        "elif cmd == 'activate-a':\n"
        "    rt, rel, link, sha = Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), sys.argv[5]\n"
        "    if read_mode(rel, 'activate_mode.txt') != 'ok': sys.exit(1)\n"
        "    atomic_link(rel, link); (rt / 'svc_a.ver').write_text(sha + '\\n', encoding='utf-8'); log_restart(rt, f'activate-a {sha}')\n"
        "elif cmd == 'activate-b':\n"
        "    rt, rel, link, sha = Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), sys.argv[5]\n"
        "    if read_mode(rel, 'activate_b_mode.txt') != 'ok': sys.exit(1)\n"
        "    rsha = link.resolve().name if link.exists() else ''\n"
        "    (rt / 'svc_b.ver').write_text(rsha + '\\n', encoding='utf-8'); log_restart(rt, f'activate-b {rsha}')\n"
        "elif cmd == 'rollback-a':\n"
        "    rt, prev_rel, link, prev_sha = Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), sys.argv[5]\n"
        "    atomic_link(prev_rel, link); (rt / 'svc_a.ver').write_text(prev_sha + '\\n', encoding='utf-8'); log_restart(rt, f'rollback-a {prev_sha}')\n"
        "elif cmd == 'rollback-b':\n"
        "    rt, link = Path(sys.argv[2]), Path(sys.argv[3])\n"
        "    rsha = link.resolve().name if link.exists() else ''\n"
        "    (rt / 'svc_b.ver').write_text(rsha + '\\n', encoding='utf-8'); log_restart(rt, f'rollback-b {rsha}')\n"
        "elif cmd == 'health':\n"
        "    rt, link, sha = Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]\n"
        "    if not link.is_symlink() or not link.exists() or link.resolve().name != sha: sys.exit(1)\n"
        "    if read_mode(link.resolve(), 'health_mode.txt') != 'ok': sys.exit(1)\n"
        "    va = (rt / 'svc_a.ver').read_text().strip() if (rt / 'svc_a.ver').exists() else ''\n"
        "    vb = (rt / 'svc_b.ver').read_text().strip() if (rt / 'svc_b.ver').exists() else ''\n"
        "    sys.exit(0 if (va == sha and vb == sha) else 1)\n"
        "else: sys.exit(2)\n"
    )


def _two_svc_contract(h: tcp.CdHarness, two_svc_path: Path, *, two_step_prepare: bool = False, extra_comp: dict | None = None) -> dict:
    contract = h.default_contract()
    comp = contract["components"][0]
    if two_step_prepare:
        comp["prepare_release"] = [
            [sys.executable, str(two_svc_path), "prepare-a", "{source_dir}", "{release_dir}"],
            [sys.executable, str(two_svc_path), "prepare-b", "{source_dir}", "{release_dir}"],
        ]
    comp["activate"] = [
        [sys.executable, str(two_svc_path), "activate-a", "{runtime_root}", "{release_dir}", "{current_link}", "{sha}"],
        [sys.executable, str(two_svc_path), "activate-b", "{runtime_root}", "{release_dir}", "{current_link}", "{sha}"],
    ]
    comp["healthcheck"] = [[sys.executable, str(two_svc_path), "health", "{runtime_root}", "{current_link}", "{sha}"]]
    comp["rollback"] = [
        [sys.executable, str(two_svc_path), "rollback-a", "{runtime_root}", "{prev_release_dir}", "{current_link}", "{prev_sha}"],
        [sys.executable, str(two_svc_path), "rollback-b", "{runtime_root}", "{current_link}"],
    ]
    if extra_comp:
        contract["components"].append(extra_comp)
    return contract


def _write_registry(h: tcp.CdHarness, display_name: str = "看板") -> Path:
    h.registry["repos"][0]["display_name"] = display_name
    reg_path = h.root / "registry.json"
    reg_path.write_text(json.dumps(h.registry, ensure_ascii=False, indent=2), encoding="utf-8")
    return reg_path


def _add_repo_b(tmp_root: Path, api: tcp.FakeApiState, h_a: tcp.CdHarness, two_svc: Path) -> tuple[Path, Path, str]:
    root_b = tmp_root / "repo_b"; root_b.mkdir(exist_ok=True)
    remote_b, work_b, rt_b = root_b / "remote.git", root_b / "work", tmp_root / "runtime" / "svc-b"
    subprocess.check_call(["git", "init", "--bare", "-b", "main", str(remote_b)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    work_b.mkdir()
    for cmd in (["init", "-b", "main"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"], ["remote", "add", "origin", str(remote_b)]):
        subprocess.check_call(["git", "-C", str(work_b), *cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    c_b = {
        "schema": "jcv.cd-contract/v1", "repo": "qw2811569/demo-b", "release_branch": "main",
        "required_checks": ["ci/test"], "blackout_windows": [], "manual_gate_paths": [],
        "components": [{
            "id": "svc-b", "runtime_root": str(rt_b), "path_filters": ["app/**"], "budget_sec": 120,
            "lock_files": [], "preflight": [],
            "prepare_release": [[sys.executable, str(two_svc), "prepare-a", "{source_dir}", "{release_dir}"], [sys.executable, str(two_svc), "prepare-b", "{source_dir}", "{release_dir}"]],
            "activate": [[sys.executable, str(two_svc), "activate-a", "{runtime_root}", "{release_dir}", "{current_link}", "{sha}"], [sys.executable, str(two_svc), "activate-b", "{runtime_root}", "{release_dir}", "{current_link}", "{sha}"]],
            "healthcheck": [[sys.executable, str(two_svc), "health", "{runtime_root}", "{current_link}", "{sha}"]],
            "rollback": [[sys.executable, str(two_svc), "rollback-a", "{runtime_root}", "{prev_release_dir}", "{current_link}", "{prev_sha}"], [sys.executable, str(two_svc), "rollback-b", "{runtime_root}", "{current_link}"]],
            "natural_acceptance": ["ok"],
        }],
    }
    for k, v in {"app/ver.txt": "1", "app/activate_mode.txt": "ok", "app/activate_b_mode.txt": "ok", "app/health_mode.txt": "ok", "app/rollback_mode.txt": "ok"}.items():
        p = work_b / k; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(v, encoding="utf-8")
    cp = work_b / "deploy" / "cd.json"; cp.parent.mkdir(parents=True, exist_ok=True); cp.write_text(json.dumps(c_b), encoding="utf-8")
    subprocess.check_call(["git", "-C", str(work_b), "add", "-A"])
    subprocess.check_call(["git", "-C", str(work_b), "commit", "-m", "b v1"], stdout=subprocess.DEVNULL)
    subprocess.check_call(["git", "-C", str(work_b), "push", "origin", "main"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    v1_b = subprocess.check_output(["git", "-C", str(work_b), "rev-parse", "HEAD"], text=True).strip()
    with api.lock:
        api.check_runs_by_sha[v1_b] = [{"id": 200, "name": "ci/test", "status": "completed", "conclusion": "success"}]
        api.etag_by_sha[v1_b] = '"ok-b"'
    h_a.registry["repos"].append({
        "repo": "qw2811569/demo-b", "display_name": "B", "release_branch": "main",
        "git_url": str(remote_b), "allowed_runtime_roots": [str(rt_b)], "allowed_lock_roots": [str(tmp_root)],
        "enabled": True, "approved_contract_sha256": _file_sha256(cp),
    })
    return _write_registry(h_a), rt_b, v1_b


def _run_child(reg_path: Path, now_dt: datetime | None, *, root_prefix: Path, staging_root_prefix: Path | None = None, trace_path: Path | None = None, kill_at: int | None = None, kill_rule: str | None = None, kill_log: Path | None = None, fail_tx_unlink: bool = False, switch_after_old_release_rename: Path | None = None) -> tuple[int, dict | None, str]:
    cmd = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--_child", "--registry", str(reg_path), "--root-prefix", str(root_prefix)]
    if staging_root_prefix is not None:
        cmd.extend(["--staging-root-prefix", str(staging_root_prefix)])
    if now_dt is not None:
        cmd.extend(["--now", _format_iso(now_dt)])
    if trace_path is not None:
        cmd.extend(["--trace", str(trace_path)])
    if kill_at is not None:
        cmd.extend(["--kill-at", str(kill_at)])
    if kill_rule is not None:
        cmd.extend(["--kill-rule", kill_rule])
    if kill_log is not None:
        cmd.extend(["--kill-log", str(kill_log)])
    if fail_tx_unlink:
        cmd.append("--fail-tx-unlink")
    if switch_after_old_release_rename is not None:
        cmd.extend(["--switch-after-old-release-rename", str(switch_after_old_release_rename)])
    env = dict(os.environ)
    if not env.get("TMPDIR") or env["TMPDIR"].startswith("/Volumes/"):
        env["TMPDIR"] = "/tmp"
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", start_new_session=True, env=env)
    out, err = proc.communicate(timeout=45)
    parsed = None
    if out.strip():
        try:
            parsed = json.loads(out.strip().splitlines()[-1])
        except ValueError:
            parsed = None
    return proc.returncode, parsed, err.strip()


def _norm_str(s: str, root_str: str = "", *, stg_str: str = "", v1: str = "", v2: str = "", contract_sha256: str = "") -> str:
    out = s.replace(stg_str, "<ALT_STG>") if stg_str else s
    out = out.replace(root_str, "<TMP>") if root_str else out
    out = re.sub(r"\.\d+\.[0-9a-f]{8}\.tmp", ".<PID>.<R>.tmp", out)
    out = _RECEIPT_RE.sub(r"<STAMP>-\1-\2-<R>.json", out)
    out = _STAGING_RE.sub(r"\1/\2-<R>\3", out)
    if contract_sha256:
        out = out.replace(contract_sha256, "<CONTRACT_SHA256>")
    # Strict R3: keep <V1> and <V2> strictly distinct (NEVER collapse all 40-hex SHAs!)
    if v1:
        out = out.replace(v1, "<V1>").replace(v1[:12], "<V1_12>")
    if v2:
        out = out.replace(v2, "<V2>").replace(v2[:12], "<V2_12>")
    out = re.sub(r"([a-zA-Z0-9_-]+-(?:<V1_12>|<V2_12>))-[0-9a-f]{8}(?=/|$|\s|')", r"\1-<R>", out)
    return out


def _normalize_obj(obj: object, root_str: str, *, stg_str: str = "", v1: str = "", v2: str = "", contract_sha256: str = "") -> object:
    if isinstance(obj, dict):
        return {
            (_norm_str(k, root_str, stg_str=stg_str, v1=v1, v2=v2, contract_sha256=contract_sha256) if isinstance(k, str) else k): _normalize_obj(v, root_str, stg_str=stg_str, v1=v1, v2=v2, contract_sha256=contract_sha256)
            for k, v in sorted(obj.items()) if k not in _IGNORED_KEY_SET
        }
    if isinstance(obj, list):
        return [_normalize_obj(item, root_str, stg_str=stg_str, v1=v1, v2=v2, contract_sha256=contract_sha256) for item in obj]
    return _norm_str(obj, root_str, stg_str=stg_str, v1=v1, v2=v2, contract_sha256=contract_sha256) if isinstance(obj, str) else obj


def _diff_json(expected: object, actual: object, prefix: str = "") -> list[str]:
    if type(expected) is not type(actual):
        return [f"{prefix or '$'}: type {type(actual).__name__} != {type(expected).__name__}"]
    if isinstance(expected, dict):
        diffs = [f"{prefix}.{k}: missing" for k in sorted(set(expected) - set(actual))]
        diffs += [f"{prefix}.{k}: extra={actual[k]!r}" for k in sorted(set(actual) - set(expected))]
        for k in sorted(set(expected) & set(actual)):
            diffs.extend(_diff_json(expected[k], actual[k], f"{prefix}.{k}"))
        return diffs
    if isinstance(expected, list):
        if len(expected) != len(actual):
            return [f"{prefix}: len {len(actual)} != {len(expected)}"]
        return [d for i, (e, a) in enumerate(zip(expected, actual)) for d in _diff_json(e, a, f"{prefix}[{i}]")]
    return [f"{prefix}: {actual!r} != {expected!r}"] if expected != actual else []


def _verify_kill(rc_kill: int, kill_log: Path, *, act_v1: str = "", act_v2: str = "", exp_v1: str = "", exp_v2: str = "", exp_index: int | None = None, exp_event: str | None = None, exp_argv: list[str] | None = None, exp_full_target: str | None = None, exp_substr: str | None = None) -> list[str]:
    issues: list[str] = []
    if rc_kill != -signal.SIGKILL:
        issues.append(f"kill rc={rc_kill} exp={-signal.SIGKILL}")
    if not kill_log.is_file():
        return issues + ["missing kill_log"]
    rec = json.loads(kill_log.read_text(encoding="utf-8"))
    if rec.get("signal") != int(signal.SIGKILL):
        issues.append(f"kill_log signal={rec.get('signal')}")
    if exp_index is not None and rec.get("index") != exp_index:
        issues.append(f"killed index={rec.get('index')} exp={exp_index}")
    if exp_event is not None and rec.get("event") != exp_event:
        issues.append(f"killed event={rec.get('event')} exp={exp_event}")
    if exp_argv is not None:
        a_argv = [_norm_str(x, v1=act_v1, v2=act_v2) for x in (rec.get("argv") or [])]
        e_argv = [_norm_str(x, v1=exp_v1, v2=exp_v2) for x in exp_argv]
        if a_argv != e_argv:
            issues.append(f"killed argv={a_argv} exp={e_argv}")
    elif exp_full_target is not None:
        a_norm = _norm_str(str(rec.get("full_target") or ""), v1=act_v1, v2=act_v2)
        e_norm = _norm_str(exp_full_target, v1=exp_v1, v2=exp_v2)
        if a_norm != e_norm:
            issues.append(f"killed target={a_norm} exp={e_norm}")
    if exp_substr is not None and exp_substr not in str(rec.get("full_target") or ""):
        issues.append(f"killed target={rec.get('full_target')} missing {exp_substr!r}")
    return issues


def _read_ver(rt: Path, name: str) -> str:
    p = rt / name
    return p.read_text(encoding="utf-8").strip() if p.exists() else ""


def _read_restarts(rt: Path) -> list[str]:
    p = rt / "restarts.log"
    return [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()] if p.exists() else []


def _list_releases(rt: Path) -> set[str]:
    rel = rt / "releases"
    return {p.name for p in rel.iterdir()} if rel.is_dir() else set()


def _check_clean_leftovers(cd_root: Path, tx_name: str = _PREP_TX_NAME, alt_stg: Path | None = None) -> list[str]:
    issues: list[str] = []
    for label, p in (("maintenance", cd_root / "maintenance" / "svc-main.json"), ("tx", cd_root / "tx" / tx_name)):
        if p.exists() or p.is_symlink():
            issues.append(f"{label} left: {p.name}")
    for label, staging_dir in (("staging", cd_root / "staging"), ("alt_staging", alt_stg)):
        if staging_dir is not None and staging_dir.is_dir() and not staging_dir.is_symlink():
            left = sorted(p.name for p in staging_dir.iterdir())
            if left:
                issues.append(f"{label} left: {','.join(left[:3])}")
    lock_path = cd_root / "cd.lock"
    if lock_path.exists():
        fd = os.open(str(lock_path), os.O_RDONLY)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); fcntl.flock(fd, fcntl.LOCK_UN)
            except BlockingIOError:
                issues.append("cd.lock stuck")
        finally:
            os.close(fd)
    return issues


def _latest_receipt(cd_root: Path, comp_id: str = "svc-main") -> dict | None:
    st_path = cd_root / "state.json"
    if st_path.exists():
        try:
            lp = json.loads(st_path.read_text(encoding="utf-8")).get("components", {}).get(comp_id, {}).get("last_receipt")
            if isinstance(lp, str) and Path(lp).is_file():
                return json.loads(Path(lp).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return None


def _check_receipt(cd_root: Path, *, comp_id: str = "svc-main", exp_sha: str, exp_prev: str | None, exp_outcomes: tuple[str, ...]) -> list[str]:
    rcpt = _latest_receipt(cd_root, comp_id)
    if not rcpt:
        return ["receipt=none"]
    issues = []
    if rcpt.get("outcome") not in exp_outcomes: issues.append(f"receipt.outcome={rcpt.get('outcome')} exp={exp_outcomes}")
    if rcpt.get("sha") != exp_sha: issues.append(f"receipt.sha={str(rcpt.get('sha'))[:12]} exp={exp_sha[:12]}")
    if rcpt.get("prev_sha") != exp_prev: issues.append(f"receipt.prev_sha={str(rcpt.get('prev_sha'))[:12]} exp={str(exp_prev)[:12]}")
    if rcpt.get("component") != comp_id: issues.append(f"receipt.component={rcpt.get('component')} exp={comp_id}")
    return issues


def _repo_tg_calls(api: tcp.FakeApiState, label: str = "看板") -> list[str]:
    return [str((c.get("payload") or {}).get("text") or "") for c in api.telegram_calls if str((c.get("payload") or {}).get("text") or "").startswith(label)]


def _dup_telegram_count(api: tcp.FakeApiState) -> int:
    seen: set[str] = set()
    dups = 0
    for c in api.telegram_calls:
        txt = str((c.get("payload") or {}).get("text") or "")
        if txt in seen: dups += 1
        seen.add(txt)
    return dups


def _repo_status(parsed: dict | None, idx: int = 0) -> str:
    if not parsed:
        return "NO_OUTPUT"
    repos = parsed.get("repos") or []
    if len(repos) > idx and isinstance(repos[idx], dict):
        return str(repos[idx].get("status") or parsed.get("status") or "UNKNOWN")
    return str(parsed.get("status") or "UNKNOWN")


def _select_sample_events(records: list[dict], max_points: int = MAX_SAMPLED_EVENTS) -> list[dict]:
    if len(records) <= max_points:
        return list(records)
    # Keep the original interrupted health check and post-dispatch writes in both layouts.
    priority = [r for r in records if r["index"] in (44, 57, 58, 59) or r["event"] in PRIORITY_EVENTS or (r["event"] == "os.remove" and "/_cd/tx/" in r["full_target"].replace("\\", "/"))]
    if len(priority) >= max_points:
        return sorted(priority, key=lambda r: r["index"])
    pids = {r["index"] for r in priority}
    others = [r for r in records if r["index"] not in pids]
    need = max_points - len(priority)
    step = len(others) / float(need)
    return sorted(priority + [others[int(i * step)] for i in range(need)], key=lambda r: r["index"])


def _setup_v1_harness(tmp_root: Path, *, two_step_prepare: bool = False, extra_comp: dict | None = None, alt_staging_base: str | None = None):
    api = tcp.FakeApiState(); srv, port = tcp.start_fake_server(api); h = tcp.CdHarness(tmp_root, api, port)
    alt_stg: Path | None = None
    if alt_staging_base:
        alt_stg = (tmp_root / "alt-staging") if alt_staging_base == "auto" else (Path(alt_staging_base) / f"drill-{secrets.token_hex(4)}")
        alt_stg.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(str(alt_stg), 0o700)
        h.registry["repos"][0]["staging_root"] = str(alt_stg)
    if extra_comp is not None:
        h.registry["repos"][0]["allowed_runtime_roots"].append(str(Path(extra_comp["runtime_root"])))
    two_svc = tmp_root / "two_svc.py"; two_svc.write_text(_two_svc_script_source(), encoding="utf-8")
    reg_path = _write_registry(h)
    contract = _two_svc_contract(h, two_svc, two_step_prepare=two_step_prepare, extra_comp=extra_comp)
    files = {"app/ver.txt": "1", "app/activate_mode.txt": "ok", "app/activate_b_mode.txt": "ok", "app/health_mode.txt": "ok", "app/rollback_mode.txt": "ok"}
    if extra_comp is not None:
        files.update({"other/ver.txt": "1", "other/activate_mode.txt": "ok", "other/activate_b_mode.txt": "ok", "other/health_mode.txt": "ok", "other/rollback_mode.txt": "ok"})
    v1 = h.commit_and_push(files, contract=contract, message="feat: v1")
    cs = _file_sha256(h.work / "deploy" / "cd.json")
    rc, parsed, err = _run_child(reg_path, SAFE_NOW, root_prefix=tmp_root, staging_root_prefix=alt_stg)
    if rc != 0 or _repo_status(parsed) != "DEPLOYED":
        srv.shutdown(); srv.server_close()
        raise RuntimeError(f"v1 setup failed: rc={rc} status={_repo_status(parsed)} err={err}")
    if extra_comp is not None:
        rc2, parsed2, err2 = _run_child(reg_path, SAFE_NOW + timedelta(minutes=1), root_prefix=tmp_root, staging_root_prefix=alt_stg)
        if rc2 != 0 or _repo_status(parsed2) != "DEPLOYED":
            srv.shutdown(); srv.server_close()
            raise RuntimeError(f"v1 second comp setup failed: rc={rc2} status={_repo_status(parsed2)} err={err2}")
    api.telegram_calls.clear()
    return api, srv, h, two_svc, reg_path, v1, cs, alt_stg


def _rm_alt_stg(alt_stg: Path | None, alt_staging_base: str | None) -> None:
    if alt_stg is not None and alt_staging_base and alt_staging_base != "auto":
        shutil.rmtree(str(alt_stg), ignore_errors=True)


def _row(cell_id: str, scenario: str, kill_point: str, status: str, diff: str) -> dict:
    assert status in ("過", "沒過", "停住等人", MISSED_SUCCESS)
    return {"id": cell_id, "program": TARGET_REL, "scenario": scenario, "kill_point": kill_point, "status": status, "diff": diff}


def _run_golden_v2_trace(alt_staging_base: str | None = None) -> tuple[list[dict], dict]:
    with tempfile.TemporaryDirectory(prefix="cd-drill-golden-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, cs, alt_stg = _setup_v1_harness(tmp_root, alt_staging_base=alt_staging_base)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            trace_path = tmp_root / "trace.json"
            rc, parsed, err = _run_child(reg_path, SAFE_NOW + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg, trace_path=trace_path)
            if rc != 0 or _repo_status(parsed) != "DEPLOYED":
                raise RuntimeError(f"golden v2 failed: rc={rc} status={_repo_status(parsed)} err={err}")
            records = json.loads(trace_path.read_text(encoding="utf-8"))
            tx_rm_idx = next((r["index"] for r in records if r["event"] == "os.remove" and "/_cd/tx/" in r["full_target"].replace("\\", "/")), None)
            if tx_rm_idx is None:
                raise RuntimeError("golden trace missing prep tx unlink event")
            st = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
            return records, {"v1": v1, "v2": v2, "cs": cs, "tx_unlink_idx": tx_rm_idx, "state_norm": _normalize_obj(st, str(tmp_root), stg_str=str(alt_stg) if alt_stg else "", v1=v1, v2=v2, contract_sha256=cs)}
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _verify_wait_human(tmp_root: Path, api: tcp.FakeApiState, h: tcp.CdHarness, two_svc: Path, v1: str, t_after: datetime, alt_stg: Path | None = None) -> list[str]:
    """Strict R3 verifier for 停住等人: only valid after prep_tx is gone."""
    tx_p = h.cd_root / "tx" / _PREP_TX_NAME
    if tx_p.exists() or tx_p.is_symlink():
        return ["prep_tx still exists (cannot classify as 停住等人)"]
    cur_link = h.runtime_root / "current"
    cur_at_kill = cur_link.resolve().name if (cur_link.is_symlink() and cur_link.exists()) else "NONE"
    restarts_at_kill = _read_restarts(h.runtime_root)
    rels_at_kill = _list_releases(h.runtime_root)
    reg_b, rt_b, v1_b = _add_repo_b(tmp_root, api, h, two_svc)
    issues: list[str] = []
    api.telegram_calls.clear()
    for r_i in range(3):
        _, pr, _ = _run_child(reg_b, t_after + timedelta(minutes=5 * r_i), root_prefix=tmp_root, staging_root_prefix=alt_stg)
        if r_i == 0 and (_repo_status(pr, 1) != "DEPLOYED" or (rt_b / "current").resolve().name != v1_b):
            issues.append(f"other comp blocked: {_repo_status(pr, 1)}")
        cur_now = cur_link.resolve().name if (cur_link.is_symlink() and cur_link.exists()) else "NONE"
        if cur_now != cur_at_kill: issues.append(f"r{r_i+1} switched {cur_at_kill[:12]}->{cur_now[:12]}")
        if _read_restarts(h.runtime_root) != restarts_at_kill: issues.append(f"r{r_i+1} restarted svc-main")
        if not rels_at_kill.issubset(_list_releases(h.runtime_root)): issues.append(f"r{r_i+1} deleted releases")
    if len(_repo_tg_calls(api, "看板")) > 1:
        issues.append(f"wait_human tg={len(_repo_tg_calls(api, '看板'))} > 1")
    # Also push v3 and verify strict behavior in both cases (R4 minor 1)
    api.telegram_calls.clear()
    v3 = h.commit_and_push({"app/ver.txt": "3"}, message="feat: v3")
    for r_i in range(2):
        _run_child(reg_b, t_after + timedelta(minutes=20 + 5 * r_i), root_prefix=tmp_root, staging_root_prefix=alt_stg)
        cur_now = cur_link.resolve().name if (cur_link.is_symlink() and cur_link.exists()) else "NONE"
        if cur_at_kill != v1:
            if cur_now != cur_at_kill: issues.append(f"v3 r{r_i+1} switched {cur_at_kill[:12]}->{cur_now[:12]}")
            if _read_restarts(h.runtime_root) != restarts_at_kill: issues.append(f"v3 r{r_i+1} restarted svc-main")
        if not rels_at_kill.issubset(_list_releases(h.runtime_root)): issues.append(f"v3 r{r_i+1} deleted releases")
    if cur_at_kill != v1:
        if len(_repo_tg_calls(api, "看板")) > 1: issues.append(f"v3 tg={len(_repo_tg_calls(api, '看板'))} > 1")
    else:
        cur_final = cur_link.resolve().name if (cur_link.is_symlink() and cur_link.exists()) else "NONE"
        new_restarts = _read_restarts(h.runtime_root)[len(restarts_at_kill):]
        if cur_final != v3: issues.append(f"v3 cur={cur_final[:12]} exp={v3[:12]}")
        if new_restarts != [f"activate-a {v3}", f"activate-b {v3}"]: issues.append(f"v3 restarts={new_restarts}")
        if len(_repo_tg_calls(api, "看板")) != 1: issues.append(f"v3 tg={len(_repo_tg_calls(api, '看板'))} exp=1")
    return issues


def _check_deploy_invariants(h: tcp.CdHarness, api: tcp.FakeApiState, tmp_root: Path, golden: dict, expected_sha: str, *, v1_sha: str = "", cs: str = "", check_golden_state: bool = True, alt_stg: Path | None = None, allow_missing_success: bool = False) -> list[str]:
    issues: list[str] = []
    cur = h.runtime_root / "current"
    if not cur.is_symlink() or not cur.exists() or cur.resolve().name != expected_sha:
        issues.append(f"current={cur.resolve().name if cur.exists() else 'missing'} exp={expected_sha[:12]}")
    if _read_ver(h.runtime_root, "svc_a.ver") != expected_sha or _read_ver(h.runtime_root, "svc_b.ver") != expected_sha:
        issues.append("svc_a/svc_b mismatch")
    issues.extend(_check_clean_leftovers(h.cd_root, alt_stg=alt_stg))
    if check_golden_state:
        st = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
        st_diffs = _diff_json(golden["state_norm"], _normalize_obj(st, str(tmp_root), stg_str=str(alt_stg) if alt_stg else "", v1=v1_sha, v2=expected_sha, contract_sha256=cs))
        if st_diffs:
            issues.append("state diff: " + "; ".join(st_diffs[:3]))
    issues.extend(_check_receipt(h.cd_root, exp_sha=expected_sha, exp_prev=v1_sha, exp_outcomes=("DEPLOYED", "RECONCILED")))
    texts = _repo_tg_calls(api)
    if not api.telegram_calls:
        if not allow_missing_success:
            issues.append("漏送通知 (0)")
    elif len(api.telegram_calls) != 1 or len(texts) != 1:
        issues.append(f"成功通知預期一則，收到 {len(api.telegram_calls)} 則")
    elif texts[0].splitlines()[0] not in ("看板 裝好了", "看板 正式機已是這版且健檢正常，已補上記錄，未重裝") or expected_sha[:12] not in texts[0]:
        issues.append("成功通知結果或版號不符")
    return issues


def _run_sweep_cell(rec: dict, golden: dict, alt_staging_base: str | None = None) -> dict:
    k = rec["index"]
    cid, lbl = f"sweep-{k:03d}", f"#{k} {rec['event']} {rec['target']}"
    with tempfile.TemporaryDirectory(prefix=f"cd-drill-s{k}-") as d:
        tmp_root = Path(d)
        api, srv, h, two_svc, reg_path, v1, cs, alt_stg = _setup_v1_harness(tmp_root, alt_staging_base=alt_staging_base)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_at=k, kill_log=klog)
            issues = _verify_kill(rc_kill, klog, act_v1=v1, act_v2=v2, exp_v1=golden["v1"], exp_v2=golden["v2"], exp_index=k, exp_event=rec["event"], exp_argv=rec.get("argv"), exp_full_target=rec["full_target"])
            tx_exists = (h.cd_root / "tx" / _PREP_TX_NAME).exists()
            cur = h.runtime_root / "current"
            svcs_done = cur.is_symlink() and cur.exists() and cur.resolve().name == v2 and _read_ver(h.runtime_root, "svc_a.ver") == v2 and _read_ver(h.runtime_root, "svc_b.ver") == v2
            st_mid = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
            committed = st_mid.get("components", {}).get("svc-main", {}).get("current_sha") == v2
            if committed and not svcs_done:
                issues.append("unfinished v2 marked current_sha")
            # True mid-switch kill after prep_tx unlink (not yet healthy v2) -> strict 停住等人 check
            if not tx_exists and not svcs_done and k > golden["tx_unlink_idx"]:
                wh = _verify_wait_human(tmp_root, api, h, two_svc, v1, t0 + timedelta(minutes=5), alt_stg=alt_stg)
                issues.extend(wh)
                return _row(cid, "砍掉再跑", lbl, "停住等人" if not issues else "沒過", "stopped cleanly (3r + v3 + repo-b ok)" if not issues else "; ".join(issues))
            rounds, last_st = 0, ""
            for r_idx in range(1, MAX_RECOVERY_ROUNDS + 1):
                rounds = r_idx
                _, parsed, _ = _run_child(reg_path, t0 + timedelta(minutes=5 * r_idx), root_prefix=tmp_root, staging_root_prefix=alt_stg)
                last_st = _repo_status(parsed)
                if last_st in ("DEPLOYED", "RECONCILED", "NO_CHANGE"): break
            if last_st not in ("DEPLOYED", "RECONCILED", "NO_CHANGE"):
                issues.append(f"final_status={last_st}")
            issues.extend(_check_deploy_invariants(h, api, tmp_root, golden, v2, v1_sha=v1, cs=cs, alt_stg=alt_stg, allow_missing_success=committed))
            if not issues and not api.telegram_calls:
                return _row(cid, "砍掉再跑", lbl, MISSED_SUCCESS, "換版已記錄，收到 0 則")
            return _row(cid, "砍掉再跑", lbl, "過" if not issues else "沒過", f"ok ({rounds}r)" if not issues else f"({rounds}r) " + "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_prep_kill(cid: str, lbl: str, rule: str, golden: dict, *, two_step: bool = False, push_v3: bool = False, kill_twice: bool = False, alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix=f"cd-drill-{cid}-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, cs, alt_stg = _setup_v1_harness(tmp_root, two_step_prepare=two_step, alt_staging_base=alt_staging_base)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            exp_ev = "os.remove" if rule == "prepare-done-pre-activate" else "subprocess.Popen"
            exp_sub = "/_cd/tx/" if rule == "prepare-done-pre-activate" else ("_export_worker" if rule == "export-mid" else "prepare-b")
            rc1, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_rule=rule, kill_log=klog)
            issues = _verify_kill(rc1, klog, exp_event=exp_ev, exp_substr=exp_sub)
            if rule != "prepare-done-pre-activate" and not (h.cd_root / "tx" / _PREP_TX_NAME).is_file():
                issues.append("prep_tx missing after prepare kill")
            if kill_twice:
                k2 = tmp_root / "kill2.json"
                rc2, _, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_rule=rule, kill_log=k2)
                issues.extend(_verify_kill(rc2, k2, exp_event=exp_ev, exp_substr=exp_sub))
                t_next = t0 + timedelta(minutes=10)
            else:
                t_next = t0 + timedelta(minutes=5)
            # If prepare-done-pre-activate killed right at tx unlink (after tx deleted, before activate-a), verify 停住等人!
            if rule == "prepare-done-pre-activate" and not (h.cd_root / "tx" / _PREP_TX_NAME).exists():
                wh = _verify_wait_human(tmp_root, api, h, _ts, v1, t_next, alt_stg=alt_stg)
                issues.extend(wh)
                return _row(cid, "砍掉再跑", lbl, "停住等人" if not issues else "沒過", "stopped cleanly after tx unlink" if not issues else "; ".join(issues))
            if push_v3:
                v3 = h.commit_and_push({"app/ver.txt": "3"}, message="feat: v3")
                _, p1, _ = _run_child(reg_path, t_next, root_prefix=tmp_root, staging_root_prefix=alt_stg)
                if _repo_status(p1) != "DEPLOYED" or p1["repos"][0].get("sha") != v3: issues.append(f"r1={_repo_status(p1)}")
                if (h.runtime_root / "releases" / v2).exists(): issues.append("v2 half-release not cleaned")
                issues.extend(_check_deploy_invariants(h, api, tmp_root, golden, v3, v1_sha=v1, cs=cs, check_golden_state=False, alt_stg=alt_stg))
                return _row(cid, "砍掉再跑", lbl, "過" if not issues else "沒過", "ok (cleaned v2, DEPLOYED v3)" if not issues else "; ".join(issues))
            _, p1, _ = _run_child(reg_path, t_next, root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if _repo_status(p1) != "DEPLOYED": issues.append(f"r1={_repo_status(p1)}")
            issues.extend(_check_deploy_invariants(h, api, tmp_root, golden, v2, v1_sha=v1, cs=cs, check_golden_state=not two_step, alt_stg=alt_stg))
            return _row(cid, "砍掉再跑", lbl, "過" if not issues else "沒過", "ok (1r, DEPLOYED)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_manual_switch_v3(alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-ms3-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs, alt_stg = _setup_v1_harness(tmp_root, two_step_prepare=True, alt_staging_base=alt_staging_base)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc1, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_rule="prepare-mid", kill_log=klog)
            issues = _verify_kill(rc1, klog, exp_event="subprocess.Popen", exp_substr="prepare-b")
            third = h.runtime_root / "releases" / ("e" * 40); shutil.copytree(h.runtime_root / "releases" / v1, third)
            cd.atomic_symlink(third, h.runtime_root / "current")
            rb = _read_restarts(h.runtime_root)
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if _repo_status(p1) != "STATE_MISMATCH": issues.append(f"r1={_repo_status(p1)}")
            if not (h.runtime_root / "releases" / v2).exists(): issues.append("deleted v2 despite manual switch")
            if not (h.cd_root / "tx" / _PREP_TX_NAME).exists(): issues.append("deleted prep_tx despite manual switch")
            if _read_restarts(h.runtime_root) != rb or (h.runtime_root / "current").resolve() != third.resolve(): issues.append("mutated manual current")
            return _row("prepare-killed-manual-switch-v3", "砍掉再跑", "打包途中被砍→人工切到第三版", "過" if not issues else "沒過", "ok (STATE_MISMATCH, kept all)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_symlink_parent(alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-sym-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs, alt_stg = _setup_v1_harness(tmp_root, two_step_prepare=True, alt_staging_base=alt_staging_base)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc1, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_rule="prepare-mid", kill_log=klog)
            issues = _verify_kill(rc1, klog, exp_event="subprocess.Popen", exp_substr="prepare-b")
            ext_stg = tmp_root / "ext_stg"; ext_stg.mkdir(); sentinel = ext_stg / "keep.txt"; sentinel.write_text("safe", encoding="utf-8")
            stg_dir = alt_stg if alt_stg is not None else (h.cd_root / "staging"); shutil.rmtree(stg_dir); os.symlink(str(ext_stg), str(stg_dir))
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if _repo_status(p1) != "RELEASE_EXISTS_REFUSED": issues.append(f"r1={_repo_status(p1)}")
            if not sentinel.exists(): issues.append("outside sentinel deleted")
            if not (h.runtime_root / "releases" / v2).exists(): issues.append("deleted v2 despite symlink parent")
            return _row("symlink-parent-dir", "砍掉再跑", "父資料夾 staging 是捷徑", "過" if not issues else "沒過", "ok (refused, sentinel intact)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_corrupt_prep_tx(alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-badtx-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs, alt_stg = _setup_v1_harness(tmp_root, two_step_prepare=True, alt_staging_base=alt_staging_base)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc1, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_rule="prepare-mid", kill_log=klog)
            issues = _verify_kill(rc1, klog, exp_event="subprocess.Popen", exp_substr="prepare-b")
            tx_p = h.cd_root / "tx" / _PREP_TX_NAME; tx_p.write_text("{corrupt", encoding="utf-8")
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if _repo_status(p1) != "RELEASE_EXISTS_REFUSED": issues.append(f"r1={_repo_status(p1)}")
            if not (h.runtime_root / "releases" / v2).exists() or not tx_p.exists(): issues.append("deleted despite corrupt tx")
            return _row("corrupt-prep-tx", "砍掉再跑", "紀錄檔壞掉", "過" if not issues else "沒過", "ok (refused, kept corrupt tx)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_staging_base=alt_staging_base, alt_stg=alt_stg)


def _cell_unlink_fails_no_activate(alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-ulno-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs, alt_stg = _setup_v1_harness(tmp_root, alt_staging_base=alt_staging_base)
        try:
            h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            rb = _read_restarts(h.runtime_root)
            _, p1, _ = _run_child(reg_path, SAFE_NOW + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg, fail_tx_unlink=True)
            issues = []
            if _repo_status(p1) != "PREPARE_FAILED": issues.append(f"r1={_repo_status(p1)} exp=PREPARE_FAILED")
            if (h.runtime_root / "current").resolve().name != v1 or _read_restarts(h.runtime_root) != rb: issues.append("switched despite tx unlink failure")
            return _row("prep-tx-unlink-fails-no-activate", "砍掉再跑", "紀錄刪不掉（不准切換）", "過" if not issues else "沒過", "ok (PREPARE_FAILED, 0 switches)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_two_comps_same_sha(alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-2c-") as d:
        tmp_root = Path(d)
        two_svc, second_rt = tmp_root / "two_svc.py", tmp_root / "runtime" / "svc-b"
        extra_comp = {
            "id": "svc-b", "runtime_root": str(second_rt), "path_filters": ["other/**"], "budget_sec": 120, "preflight": [],
            "prepare_release": [[sys.executable, str(two_svc), "prepare-a", "{source_dir}", "{release_dir}", "other"], [sys.executable, str(two_svc), "prepare-b", "{source_dir}", "{release_dir}", "other"]],
            "activate": [[sys.executable, str(two_svc), "activate-a", "{runtime_root}", "{release_dir}", "{current_link}", "{sha}"], [sys.executable, str(two_svc), "activate-b", "{runtime_root}", "{release_dir}", "{current_link}", "{sha}"]],
            "healthcheck": [[sys.executable, str(two_svc), "health", "{runtime_root}", "{current_link}", "{sha}"]],
            "rollback": [[sys.executable, str(two_svc), "rollback-a", "{runtime_root}", "{prev_release_dir}", "{current_link}", "{prev_sha}"], [sys.executable, str(two_svc), "rollback-b", "{runtime_root}", "{current_link}"]],
        }
        api, srv, h, _ts, reg_path, v1, _cs, alt_stg = _setup_v1_harness(tmp_root, extra_comp=extra_comp, alt_staging_base=alt_staging_base)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2", "other/ver.txt": "2"}, message="feat: v2 both")
            t0 = SAFE_NOW + timedelta(minutes=5)
            _, p1, _ = _run_child(reg_path, t0, root_prefix=tmp_root, staging_root_prefix=alt_stg)
            klog = tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_rule="prepare-mid", kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr="prepare-b")
            if _repo_status(p1) != "DEPLOYED": issues.append(f"comp1={_repo_status(p1)}")
            _, p2, _ = _run_child(reg_path, t0 + timedelta(minutes=10), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if _repo_status(p2) != "DEPLOYED" or p2["repos"][0].get("component") != "svc-b": issues.append(f"comp2={_repo_status(p2)}")
            if (h.runtime_root / "current").resolve().name != v2 or (second_rt / "current").resolve().name != v2: issues.append("both comps not v2")
            issues.extend(_check_clean_leftovers(h.cd_root, "qw2811569_demo__svc-b.json", alt_stg=alt_stg))
            return _row("two-comps-same-sha", "砍掉再跑", "兩個元件同一個 SHA", "過" if not issues else "沒過", "ok (svc-b cleaned & DEPLOYED)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_activate_mid_wait_human(alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-amwh-") as d:
        tmp_root = Path(d)
        api, srv, h, two_svc, reg_path, v1, _cs, alt_stg = _setup_v1_harness(tmp_root, alt_staging_base=alt_staging_base)
        try:
            h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc1, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_rule="between-activate-a-b", kill_log=klog)
            issues = _verify_kill(rc1, klog, exp_event="subprocess.Popen", exp_substr="activate-b")
            issues.extend(_verify_wait_human(tmp_root, api, h, two_svc, v1, t0 + timedelta(minutes=5), alt_stg=alt_stg))
            return _row("activate-mid-wait-human", "砍掉再跑", "切換甲乙之間被砍", "停住等人" if not issues else "沒過", "ok (3r + v3 + repo-b deployed, 0 restarts)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_notify_kill(kind: str, golden: dict, alt_staging_base: str | None = None) -> dict:
    lbl = "送成功通知前（已移出待送）" if kind == "notify-before-send" else "通知已送、還沒記下來"
    with tempfile.TemporaryDirectory(prefix="cd-drill-ntf-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, cs, alt_stg = _setup_v1_harness(tmp_root, alt_staging_base=alt_staging_base)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_rule=kind, kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event=("dispatch_telegram.before" if kind == "notify-before-send" else "dispatch_telegram.after"))
            rc, parsed, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if rc != 0 or _repo_status(parsed) != "NO_CHANGE":
                issues.append(f"重跑 rc={rc} status={_repo_status(parsed)}")
            before = kind == "notify-before-send"
            issues.extend(_check_deploy_invariants(h, api, tmp_root, golden, v2, v1_sha=v1, cs=cs, alt_stg=alt_stg, allow_missing_success=before))
            if before and api.telegram_calls:
                issues.append("送出前已移出待送，重跑不應補送")
            if not issues and before:
                return _row(kind, "砍掉再跑", lbl, MISSED_SUCCESS, "換版已記錄，收到 0 則")
            return _row(kind, "砍掉再跑", lbl, "過" if not issues else "沒過", "ok (1r, 1 tg)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_alert_kill(alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-alert-") as d:
        root = Path(d)
        api, srv, h, _, reg_path, _, _, alt_stg = _setup_v1_harness(root, alt_staging_base=alt_staging_base)
        try:
            sha = h.commit_and_push({"app/ver.txt": "2"}, mark_green=False)
            h.set_ci(sha, "completed", "failure")
            klog = root / "kill.json"
            rc, _, _ = _run_child(reg_path, SAFE_NOW + timedelta(minutes=5), root_prefix=root,
                                  staging_root_prefix=alt_stg, kill_rule="notify-after-send", kill_log=klog)
            issues = _verify_kill(rc, klog, exp_event="dispatch_telegram.after")
            for minutes in (10, 15):
                _, parsed, _ = _run_child(reg_path, SAFE_NOW + timedelta(minutes=minutes),
                                          root_prefix=root, staging_root_prefix=alt_stg)
                if _repo_status(parsed) != "CI_FAILED":
                    issues.append(f"重跑結果={_repo_status(parsed)}")
            texts = [c["payload"]["text"] for c in api.telegram_calls]
            if (len(texts) != 2 or not texts[0].startswith("看板 主線檢查沒過") or sha[:12] not in texts[0]
                    or texts[1] != "（上一則可能已送到）\n" + texts[0]):
                issues.append(f"重送次數或提示不符，收到 {len(texts)} 則")
            if cd.load_state(h.cd_root / "state.json").get("pending_notifications"):
                issues.append("重送後待送清單未清空")
            return _row("alert-after-send", "砍掉再跑", "主線紅燈已送、還沒存檔", "沒過" if issues else "過",
                        "; ".join(issues) if issues else "收到原文與註明重送各一則，下一輪未再送")
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _wait_pid_exit(pid: int, timeout_sec: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def _cell_extract_mid(golden: dict, alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-ext-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, cs, alt_stg = _setup_v1_harness(tmp_root, alt_staging_base=alt_staging_base)
        shim_dir = tmp_root / "git_shim"
        shim_dir.mkdir()
        ready_file, release_file = tmp_root / "arc.ready", tmp_root / "arc.go"
        real_git = shutil.which("git") or "/usr/bin/git"
        shim = shim_dir / "git"
        shim.write_text(
            "#!/bin/sh\n"
            f"REAL_GIT={shlex.quote(real_git)}\n"
            "for a in \"$@\"; do\n"
            "  if [ \"$a\" = \"archive\" ]; then\n"
            f"    printf '%s %s\\n' \"$PPID\" \"$$\" > {shlex.quote(str(ready_file) + '.tmp')}\n"
            f"    mv {shlex.quote(str(ready_file) + '.tmp')} {shlex.quote(str(ready_file))}\n"
            "    i=0\n"
            f"    while [ ! -f {shlex.quote(str(release_file))} ] && [ \"$i\" -lt 150 ]; do sleep 0.1; i=$((i+1)); done\n"
            "    break\n"
            "  fi\n"
            "done\n"
            "exec \"$REAL_GIT\" \"$@\"\n",
            encoding="utf-8",
        )
        shim.chmod(0o755)
        parent: subprocess.Popen | None = None
        worker_pid = git_pid = 0
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2", "app/extra_a.txt": "aaa", "app/extra_b.txt": "bbb"}, message="feat: v2 ext")
            t0 = SAFE_NOW + timedelta(minutes=5)
            tg_before = len(api.telegram_calls)
            env = os.environ.copy()
            env["PATH"] = f"{shim_dir}{os.pathsep}{env.get('PATH', '')}"
            env["TMPDIR"] = _ensure_internal_tmpdir()
            parent = subprocess.Popen(
                [sys.executable, str(HERE / "cd_puller.py"), "run", "--registry", str(reg_path), "--now", _format_iso(t0)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
            )
            deadline = time.monotonic() + 10.0
            while not ready_file.exists() and time.monotonic() < deadline and parent.poll() is None:
                time.sleep(0.05)
            issues: list[str] = []
            if not ready_file.exists():
                issues.append(f"archive shim not reached (parent rc={parent.poll()})")
                return _row("extract-mid", "砍掉再跑", "解壓途中(獨立子程式持鎖)", "沒過", "; ".join(issues))
            worker_pid, git_pid = map(int, ready_file.read_text(encoding="utf-8").split())
            os.kill(parent.pid, signal.SIGKILL)
            if parent.wait(timeout=5) != -signal.SIGKILL:
                issues.append(f"parent rc={parent.returncode} exp={-signal.SIGKILL}")
            try:
                os.kill(worker_pid, 0)
            except ProcessLookupError:
                issues.append("worker did not survive parent SIGKILL")
            _, p_busy, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if p_busy.get("status") != "LOCK_BUSY":
                issues.append(f"r2={p_busy.get('status')} exp=LOCK_BUSY")
            if len(api.telegram_calls) != tg_before:
                issues.append(f"tg during LOCK_BUSY={len(api.telegram_calls) - tg_before}")
            release_file.write_text("go\n", encoding="utf-8")
            if not _wait_pid_exit(worker_pid, 10.0):
                issues.append("worker did not exit after release")
            _wait_pid_exit(git_pid, 5.0)
            scan_root = alt_stg if alt_stg is not None else (h.cd_root / "staging")
            stg_files = [p for p in scan_root.rglob("*") if p.is_file() and "/source/" in str(p).replace("\\", "/")]
            if not stg_files:
                issues.append("no extracted file from real worker")
            _, p_ok, _ = _run_child(reg_path, t0 + timedelta(minutes=10), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if _repo_status(p_ok) != "DEPLOYED":
                issues.append(f"r3={_repo_status(p_ok)}")
            issues.extend(_check_deploy_invariants(h, api, tmp_root, golden, v2, v1_sha=v1, cs=cs, check_golden_state=False, alt_stg=alt_stg))
            return _row("extract-mid", "砍掉再跑", "解壓途中(獨立子程式持鎖)", "過" if not issues else "沒過", f"ok (LOCK_BUSY -> {len(stg_files)} files -> DEPLOYED)" if not issues else "; ".join(issues))
        finally:
            try: release_file.write_text("go\n", encoding="utf-8")
            except OSError: pass
            if parent is not None and parent.poll() is None:
                try: os.kill(parent.pid, signal.SIGKILL); parent.wait(timeout=3)
                except OSError: pass
            for pid in (worker_pid, git_pid):
                if pid > 0:
                    try: os.kill(pid, signal.SIGKILL)
                    except OSError: pass
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_rename_race_manual_switch(alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-rrace-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs, alt_stg = _setup_v1_harness(tmp_root, two_step_prepare=True, alt_staging_base=alt_staging_base)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc1, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_rule="prepare-mid", kill_log=klog)
            issues = _verify_kill(rc1, klog, exp_event="subprocess.Popen", exp_substr="prepare-b")
            v2_dir = h.runtime_root / "releases" / v2
            rb = _read_restarts(h.runtime_root)
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg, switch_after_old_release_rename=v2_dir)
            if _repo_status(p1) != "STATE_MISMATCH": issues.append(f"r1={_repo_status(p1)} exp=STATE_MISMATCH")
            if not v2_dir.is_dir(): issues.append("v2 dir not restored")
            cur = h.runtime_root / "current"
            if not cur.is_symlink() or not cur.exists() or cur.resolve() != v2_dir.resolve(): issues.append("current broken or wrong")
            if (h.cd_root / "staging").is_dir() and any(p.name.endswith(".old-release") for p in (h.cd_root / "staging").iterdir()): issues.append(".old-release left behind")
            if _read_restarts(h.runtime_root) != rb: issues.append("restarted during race")
            return _row("rename-race-manual-switch", "砍掉再跑", "移走之後人工切到那一版", "過" if not issues else "沒過", "ok (restored v2, current healthy)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_old_sha_in_blocked_shas(golden: dict, alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-blk-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, cs, alt_stg = _setup_v1_harness(tmp_root, two_step_prepare=True, alt_staging_base=alt_staging_base)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc1, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_rule="prepare-mid", kill_log=klog)
            issues = _verify_kill(rc1, klog, exp_event="subprocess.Popen", exp_substr="prepare-b")
            st = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
            st["repos"]["qw2811569/demo"].setdefault("blocked_shas", {})[v2] = {"reason": "old engine", "at_utc": _format_iso(t0)}
            cd.atomic_write_json(h.cd_root / "state.json", st, mode=0o600)
            v3 = h.commit_and_push({"app/ver.txt": "3"}, message="feat: v3")
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if _repo_status(p1) != "DEPLOYED" or p1["repos"][0].get("sha") != v3: issues.append(f"r1={_repo_status(p1)}")
            if not (h.runtime_root / "releases" / v2).is_dir(): issues.append("blocked v2 deleted")
            if not (h.cd_root / "tx" / f"{_PREP_TX_NAME}.stale-{v2[:12]}").is_file(): issues.append("missing .stale-<v2>")
            if (h.cd_root / "tx" / _PREP_TX_NAME).exists(): issues.append("active prep_tx left")
            if (h.cd_root / "maintenance" / "svc-main.json").exists(): issues.append("maintenance left")
            if (h.runtime_root / "current").resolve().name != v3 or _read_ver(h.runtime_root, "svc_a.ver") != v3 or _read_ver(h.runtime_root, "svc_b.ver") != v3: issues.append("v3 not live")
            issues.extend(_check_receipt(h.cd_root, exp_sha=v3, exp_prev=v1, exp_outcomes=("DEPLOYED",)))
            if _dup_telegram_count(api) > 0: issues.append(f"dup tg={_dup_telegram_count(api)}")
            for scan_dir in (h.cd_root / "staging", alt_stg):
                if scan_dir is not None and scan_dir.is_dir() and any(p.name.startswith(f"svc-main-{v3[:12]}-") for p in scan_dir.iterdir()): issues.append("v3 staging left")
            return _row("old-sha-in-blocked-shas", "砍掉再跑", "舊 sha 在 blocked_shas", "過" if not issues else "沒過", "ok (kept v2, moved tx to .stale-, DEPLOYED v3)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_refused_then_push_v3_stale_tx(golden: dict, alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-rsv3-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, cs, alt_stg = _setup_v1_harness(tmp_root, two_step_prepare=True, alt_staging_base=alt_staging_base)
        v2_dir = None
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc1, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_rule="prepare-mid", kill_log=klog)
            issues = _verify_kill(rc1, klog, exp_event="subprocess.Popen", exp_substr="prepare-b")
            v2_dir = h.runtime_root / "releases" / v2
            if (v2_dir / "app").is_dir(): os.chmod(str(v2_dir / "app"), 0o555)
            os.chmod(str(v2_dir), 0o555)
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if _repo_status(p1) not in ("RELEASE_EXISTS_REFUSED", "STAGING_CLEANUP_FAILED"): issues.append(f"r1={_repo_status(p1)}")
            if not (h.cd_root / "tx" / _PREP_TX_NAME).is_file(): issues.append("prep_tx lost on refusal")
            v3 = h.commit_and_push({"app/ver.txt": "3"}, message="feat: v3")
            _, p2, _ = _run_child(reg_path, t0 + timedelta(minutes=10), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if _repo_status(p2) != "DEPLOYED" or p2["repos"][0].get("sha") != v3: issues.append(f"r2={_repo_status(p2)}")
            if not (h.cd_root / "tx" / f"{_PREP_TX_NAME}.stale-{v2[:12]}").is_file(): issues.append("missing .stale-<v2>")
            return _row("refused-then-push-v3-stale-tx", "砍掉再跑", "拒絕之後推 v3", "過" if not issues else "沒過", "ok (DEPLOYED v3, old tx in .stale-)" if not issues else "; ".join(issues))
        finally:
            for base in (h.runtime_root / "releases", h.cd_root / "staging", alt_stg):
                if base is not None and base.is_dir():
                    for r, ds, _fs in os.walk(str(base), followlinks=False):
                        try: os.chmod(r, 0o700)
                        except OSError: pass
                        ds[:] = [x for x in ds if not os.path.islink(os.path.join(r, x))]
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_mirror_init_killed(alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-mir-") as d:
        tmp_root = Path(d)
        api = tcp.FakeApiState(); srv, port = tcp.start_fake_server(api)
        alt_stg: Path | None = None
        try:
            h = tcp.CdHarness(tmp_root, api, port)
            if alt_staging_base:
                alt_stg = (tmp_root / "alt-staging") if alt_staging_base == "auto" else (Path(alt_staging_base) / f"drill-{secrets.token_hex(4)}")
                alt_stg.mkdir(parents=True, exist_ok=True, mode=0o700)
                os.chmod(str(alt_stg), 0o700)
                h.registry["repos"][0]["staging_root"] = str(alt_stg)
            two_svc = tmp_root / "two_svc.py"; two_svc.write_text(_two_svc_script_source(), encoding="utf-8")
            reg_path = _write_registry(h)
            v1 = h.commit_and_push({"app/ver.txt": "1"}, contract=_two_svc_contract(h, two_svc), message="feat: v1")
            klog = tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, SAFE_NOW, root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_rule="mirror-init-mid", kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr="--bare")
            _, p1, _ = _run_child(reg_path, SAFE_NOW + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if _repo_status(p1) != "DEPLOYED": issues.append(f"r1={_repo_status(p1)}")
            issues.extend(_check_receipt(h.cd_root, exp_sha=v1, exp_prev=None, exp_outcomes=("DEPLOYED",)))
            return _row("mirror-init-killed", "砍掉再跑", "建 mirror 資料夾後 git init 前", "過" if not issues else "沒過", "ok (1r, DEPLOYED)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_staging_clean_deployed(alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-scok-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, _v1, _cs, alt_stg = _setup_v1_harness(tmp_root, alt_staging_base=alt_staging_base)
        try:
            prep_nm = tmp_root / "prep_nm.py"
            exp_root = alt_stg if alt_stg is not None else (h.cd_root / "staging")
            prep_nm.write_text(
                "import pathlib, shutil, sys\n"
                "src, rel, exp = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])\n"
                "assert src.resolve().is_relative_to(exp.resolve()), f'{src} not under {exp}'\n"
                "nm = src / 'node_modules' / 'pkg'; nm.mkdir(parents=True, exist_ok=True); (nm / 'a.js').write_text('x', encoding='utf-8')\n"
                "shutil.copytree(src / 'app', rel / 'app', dirs_exist_ok=True)\n",
                encoding="utf-8",
            )
            c2 = h.default_contract()
            c2["components"][0]["prepare_release"] = [[sys.executable, str(prep_nm), "{source_dir}", "{release_dir}", str(exp_root)]]
            v2 = h.commit_and_push({"app/ver.txt": "2"}, contract=c2, message="feat: v2 nm")
            h.registry["repos"][0]["approved_contract_sha256"] = _file_sha256(h.work / "deploy" / "cd.json")
            reg_path.write_text(json.dumps(h.registry, ensure_ascii=False, indent=2), encoding="utf-8")
            _, p1, err = _run_child(reg_path, SAFE_NOW + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            issues = []
            if _repo_status(p1) != "DEPLOYED": issues.append(f"r1={_repo_status(p1)} err={err}")
            if (h.runtime_root / "current").resolve().name != v2: issues.append("current != v2")
            issues.extend(_check_clean_leftovers(h.cd_root, alt_stg=alt_stg))
            return _row("staging-clean-deployed", "暫存清理", "裝完（新舊位置皆空）", "過" if not issues else "沒過", "ok (new & old staging empty)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_staging_clean_failed(alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-scfail-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs, alt_stg = _setup_v1_harness(tmp_root, alt_staging_base=alt_staging_base)
        try:
            prep_fail = tmp_root / "prep_fail.py"
            prep_fail.write_text(
                "import pathlib, shutil, sys\n"
                "src, rel, should_fail = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3] == '1'\n"
                "nm = src / 'node_modules' / 'pkg'; nm.mkdir(parents=True, exist_ok=True); (nm / 'a.js').write_text('x', encoding='utf-8')\n"
                "shutil.copytree(src / 'app', rel / 'app', dirs_exist_ok=True)\n"
                "if should_fail: sys.exit(2)\n",
                encoding="utf-8",
            )
            c2 = h.default_contract()
            c2["components"][0]["prepare_release"] = [[sys.executable, str(prep_fail), "{source_dir}", "{release_dir}", "1"]]
            h.commit_and_push({"app/ver.txt": "2"}, contract=c2, message="feat: v2 fail")
            h.registry["repos"][0]["approved_contract_sha256"] = _file_sha256(h.work / "deploy" / "cd.json")
            reg_path.write_text(json.dumps(h.registry, ensure_ascii=False, indent=2), encoding="utf-8")
            _, p1, _ = _run_child(reg_path, SAFE_NOW + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            issues = []
            if _repo_status(p1) != "PREPARE_FAILED": issues.append(f"prep={_repo_status(p1)}")
            if (h.runtime_root / "current").resolve().name != v1: issues.append("prep fail moved current")
            issues.extend(_check_clean_leftovers(h.cd_root, alt_stg=alt_stg))

            c3 = h.default_contract()
            c3["components"][0]["prepare_release"] = [[sys.executable, str(prep_fail), "{source_dir}", "{release_dir}", "0"]]
            h.commit_and_push({"app/ver.txt": "3", "app/health_mode.txt": "fail"}, contract=c3, message="feat: v3 hc fail")
            h.registry["repos"][0]["approved_contract_sha256"] = _file_sha256(h.work / "deploy" / "cd.json")
            reg_path.write_text(json.dumps(h.registry, ensure_ascii=False, indent=2), encoding="utf-8")
            _, p2, _ = _run_child(reg_path, SAFE_NOW + timedelta(minutes=10), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if _repo_status(p2) not in ("ROLLED_BACK", "ROLLED_BACK_AND_PAUSED"): issues.append(f"hc={_repo_status(p2)}")
            if (h.runtime_root / "current").resolve().name != v1: issues.append("hc fail not rolled back")
            issues.extend(_check_clean_leftovers(h.cd_root, alt_stg=alt_stg))
            return _row("staging-clean-failed", "暫存清理", "裝壞（打包或健檢失敗，新舊位置皆空）", "過" if not issues else "沒過", "ok (prepare & hc fail both empty)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_staging_clean_killed_prepare(alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-sckill-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, _v1, _cs, alt_stg = _setup_v1_harness(tmp_root, two_step_prepare=True, alt_staging_base=alt_staging_base)
        try:
            prep_a_nm = tmp_root / "prep_a_nm.py"
            prep_a_nm.write_text(
                "import pathlib, shutil, sys\n"
                "src, rel = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])\n"
                "nm = src / 'node_modules' / 'pkg'; nm.mkdir(parents=True, exist_ok=True); (nm / 'a.js').write_text('x', encoding='utf-8')\n"
                "(rel / 'app').mkdir(parents=True, exist_ok=True); shutil.copy2(src / 'app' / 'ver.txt', rel / 'app' / 'ver.txt')\n",
                encoding="utf-8",
            )
            c2 = _two_svc_contract(h, _ts, two_step_prepare=True)
            c2["components"][0]["prepare_release"][0] = [sys.executable, str(prep_a_nm), "{source_dir}", "{release_dir}"]
            v2 = h.commit_and_push({"app/ver.txt": "2"}, contract=c2, message="feat: v2 nm kill")
            h.registry["repos"][0]["approved_contract_sha256"] = _file_sha256(h.work / "deploy" / "cd.json")
            reg_path.write_text(json.dumps(h.registry, ensure_ascii=False, indent=2), encoding="utf-8")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc1, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_rule="prepare-mid", kill_log=klog)
            issues = _verify_kill(rc1, klog, exp_event="subprocess.Popen", exp_substr="prepare-b")
            tx_p = h.cd_root / "tx" / _PREP_TX_NAME
            exp_root = alt_stg if alt_stg is not None else (h.cd_root / "staging")
            if not tx_p.is_file(): issues.append("prep_tx missing")
            else:
                tx_doc = json.loads(tx_p.read_text(encoding="utf-8"))
                if tx_doc.get("staging_root") != str(exp_root): issues.append(f"tx staging_root={tx_doc.get('staging_root')} exp={exp_root}")
                if not (exp_root / tx_doc["staging_name"] / "source" / "node_modules" / "pkg" / "a.js").is_file(): issues.append("missing mid-kill node_modules")
            if not (h.runtime_root / "releases" / v2).is_dir(): issues.append("missing mid-kill release dir")
            _, p_next, err = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if _repo_status(p_next) != "DEPLOYED": issues.append(f"r2={_repo_status(p_next)} err={err}")
            if (h.runtime_root / "current").resolve().name != v2: issues.append("current != v2")
            issues.extend(_check_clean_leftovers(h.cd_root, alt_stg=alt_stg))
            return _row("staging-clean-killed-prepare", "暫存清理", "被砍：打包途中再跑（新舊位置皆空）", "過" if not issues else "沒過", "ok (cleaned node_modules & old-release)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _cell_staging_clean_killed_after_deploy(cid: str, lbl: str, kill_rule: str, alt_staging_base: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix=f"cd-drill-{cid}-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, _v1, _cs, alt_stg = _setup_v1_harness(tmp_root, alt_staging_base=alt_staging_base)
        try:
            prep_nm = tmp_root / "prep_nm_multi.py"
            prep_nm.write_text(
                "import pathlib, shutil, sys\n"
                "src, rel = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])\n"
                "nm = src / 'node_modules' / 'pkg'; nm.mkdir(parents=True, exist_ok=True)\n"
                "for fn in ('a.js', 'b.js', 'c.js'): (nm / fn).write_text('x', encoding='utf-8')\n"
                "shutil.copytree(src / 'app', rel / 'app', dirs_exist_ok=True)\n",
                encoding="utf-8",
            )
            c2 = h.default_contract()
            c2["components"][0]["prepare_release"] = [[sys.executable, str(prep_nm), "{source_dir}", "{release_dir}"]]
            v2 = h.commit_and_push({"app/ver.txt": "2"}, contract=c2, message="feat: v2 nm post")
            h.registry["repos"][0]["approved_contract_sha256"] = _file_sha256(h.work / "deploy" / "cd.json")
            reg_path.write_text(json.dumps(h.registry, ensure_ascii=False, indent=2), encoding="utf-8")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc1, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, staging_root_prefix=alt_stg, kill_rule=kill_rule, kill_log=klog)
            exp_ev = "dispatch_telegram.before" if kill_rule == "notify-before-send" else "os.remove"
            issues = _verify_kill(rc1, klog, exp_event=exp_ev)
            exp_root = alt_stg if alt_stg is not None else (h.cd_root / "staging")
            left_dirs = [p for p in exp_root.iterdir() if p.name.startswith(f"svc-main-{v2[:12]}-")] if exp_root.is_dir() else []
            if len(left_dirs) != 1: issues.append(f"mid-kill staging dirs={len(left_dirs)} exp=1")
            elif kill_rule == "staging-rmtree-mid":
                rem_files = [p for p in left_dirs[0].rglob("*") if p.is_file()]
                if not rem_files: issues.append("mid-rmtree killed with 0 files left")
            if (h.runtime_root / "current").resolve().name != v2: issues.append("current != v2 at kill")
            _, p_next, err = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, staging_root_prefix=alt_stg)
            if _repo_status(p_next) != "NO_CHANGE": issues.append(f"r2={_repo_status(p_next)} exp=NO_CHANGE err={err}")
            issues.extend(_check_clean_leftovers(h.cd_root, alt_stg=alt_stg))
            if kill_rule == "notify-before-send":
                issues.extend(_check_receipt(h.cd_root, exp_sha=v2, exp_prev=_v1, exp_outcomes=("DEPLOYED",)))
                if api.telegram_calls:
                    issues.append("重跑不應補送成功通知")
                if not issues:
                    return _row(cid, "暫存清理", lbl, MISSED_SUCCESS, "暫存已清，收到 0 則")
            return _row(cid, "暫存清理", lbl, "過" if not issues else "沒過", "ok (NO_CHANGE swept new & old staging empty)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()
            _rm_alt_stg(alt_stg, alt_staging_base)


def _run_unittest_cell(cell_id: str, scenario: str, test_name: str) -> dict:
    _ensure_internal_tmpdir()
    suite = unittest.defaultTestLoader.loadTestsFromName(f"test_cd_puller.CdPullerUnitTests.{test_name}")
    res = unittest.TestResult(); suite.run(res)
    ok = res.wasSuccessful() and res.testsRun == 1
    errs = res.failures + res.errors
    return _row(cell_id, scenario, f"unittest: {test_name}", "過" if ok else "沒過", f"pass ({test_name})" if ok else (errs[0][1].strip().splitlines()[-1] if errs else "failed"))


def _match_only(cid: str, lbl: str, only: str | None) -> bool:
    return not only or only.lower() in cid.lower() or only.lower() in lbl.lower()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="JO-82 R3 interrupt-and-rerun drill for cd_puller.py")
    parser.add_argument("--json", dest="json_path")
    parser.add_argument("--only")
    parser.add_argument("--staging-root", nargs="?", const="auto", default=None, help="Run drill with an alternate staging_root (auto or base directory)")
    parser.add_argument("--_child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--registry", help=argparse.SUPPRESS)
    parser.add_argument("--now", help=argparse.SUPPRESS)
    parser.add_argument("--trace", help=argparse.SUPPRESS)
    parser.add_argument("--kill-at", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--kill-rule", help=argparse.SUPPRESS)
    parser.add_argument("--kill-log", help=argparse.SUPPRESS)
    parser.add_argument("--root-prefix", help=argparse.SUPPRESS)
    parser.add_argument("--staging-root-prefix", help=argparse.SUPPRESS)
    parser.add_argument("--fail-tx-unlink", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--switch-after-old-release-rename", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    _ensure_internal_tmpdir()
    if args._child:
        return _child_main(args)

    alt_stg_base = args.staging_root
    t_start = time.monotonic()
    sha256 = _file_sha256(TARGET_PATH)
    print(f"Target: {TARGET_REL} SHA-256={sha256}" + (f" staging_root={alt_stg_base}" if alt_stg_base else ""))
    records, golden = _run_golden_v2_trace(alt_stg_base)
    sampled = _select_sample_events(records, MAX_SAMPLED_EVENTS)
    print(f"Baseline mutating actions: N={len(records)}; sampled={len(sampled)} indices={[r['index'] for r in sampled]}")

    tasks = []
    for rec in sampled:
        cid, lbl = f"sweep-{rec['index']:03d}", f"#{rec['index']} {rec['event']} {rec['target']}"
        if _match_only(cid, lbl, args.only):
            tasks.append((cid, lambda r=rec: _run_sweep_cell(r, golden, alt_stg_base)))
    explicit = [
        ("export-mid", "匯出途中", lambda: _cell_prep_kill("export-mid", "匯出途中", "export-mid", golden, alt_staging_base=alt_stg_base)),
        ("prepare-mid", "打包途中", lambda: _cell_prep_kill("prepare-mid", "打包途中", "prepare-mid", golden, two_step=True, alt_staging_base=alt_stg_base)),
        ("prepare-done-pre-activate", "打包完還沒切換", lambda: _cell_prep_kill("prepare-done-pre-activate", "打包完還沒切換", "prepare-done-pre-activate", golden, alt_staging_base=alt_stg_base)),
        ("prepare-killed-then-push-v3", "打包途中被砍→接著推 v3", lambda: _cell_prep_kill("prepare-killed-then-push-v3", "打包途中被砍→接著推 v3", "prepare-mid", golden, two_step=True, push_v3=True, alt_staging_base=alt_stg_base)),
        ("prepare-killed-manual-switch-v3", "打包途中被砍→人工切到第三版", lambda: _cell_manual_switch_v3(alt_stg_base)),
        ("symlink-parent-dir", "父資料夾 staging 是捷徑", lambda: _cell_symlink_parent(alt_stg_base)),
        ("corrupt-prep-tx", "紀錄檔壞掉", lambda: _cell_corrupt_prep_tx(alt_stg_base)),
        ("prep-tx-unlink-fails-no-activate", "紀錄刪不掉（不准切換）", lambda: _cell_unlink_fails_no_activate(alt_stg_base)),
        ("two-comps-same-sha", "兩個元件同一個 SHA", lambda: _cell_two_comps_same_sha(alt_stg_base)),
        ("killed-twice-in-prepare", "連砍兩次", lambda: _cell_prep_kill("killed-twice-in-prepare", "連砍兩次", "prepare-mid", golden, two_step=True, kill_twice=True, alt_staging_base=alt_stg_base)),
        ("activate-mid-wait-human", "切換甲乙之間被砍", lambda: _cell_activate_mid_wait_human(alt_stg_base)),
        ("notify-before-send", "送成功通知前（已移出待送）", lambda: _cell_notify_kill("notify-before-send", golden, alt_stg_base)),
        ("alert-after-send", "主線紅燈已送", lambda: _cell_alert_kill(alt_stg_base)),
        ("notify-after-send", "通知已送、還沒記下來", lambda: _cell_notify_kill("notify-after-send", golden, alt_stg_base)),
        ("mirror-init-killed", "建 mirror 資料夾後 git init 前", lambda: _cell_mirror_init_killed(alt_stg_base)),
        ("extract-mid", "解壓途中(已有部分檔案)", lambda: _cell_extract_mid(golden, alt_stg_base)),
        ("rename-race-manual-switch", "移走之後人工切到那一版", lambda: _cell_rename_race_manual_switch(alt_stg_base)),
        ("old-sha-in-blocked-shas", "舊 sha 在 blocked_shas", lambda: _cell_old_sha_in_blocked_shas(golden, alt_stg_base)),
        ("refused-then-push-v3-stale-tx", "拒絕之後推 v3", lambda: _cell_refused_then_push_v3_stale_tx(golden, alt_stg_base)),
        ("staging-clean-deployed", "裝完（新舊位置皆空）", lambda: _cell_staging_clean_deployed(alt_stg_base)),
        ("staging-clean-failed", "裝壞（打包或健檢失敗，新舊位置皆空）", lambda: _cell_staging_clean_failed(alt_stg_base)),
        ("staging-clean-killed-prepare", "被砍：打包途中再跑（新舊位置皆空）", lambda: _cell_staging_clean_killed_prepare(alt_stg_base)),
        ("staging-clean-killed-post-deploy", "被砍：換版成功後刪暫存前再跑（新舊位置皆空）", lambda: _cell_staging_clean_killed_after_deploy("staging-clean-killed-post-deploy", "被砍：換版成功後刪暫存前再跑（新舊位置皆空）", "notify-before-send", alt_stg_base)),
        ("staging-clean-killed-mid-rmtree", "被砍：刪暫存刪到一半再跑（新舊位置皆空）", lambda: _cell_staging_clean_killed_after_deploy("staging-clean-killed-mid-rmtree", "被砍：刪暫存刪到一半再跑（新舊位置皆空）", "staging-rmtree-mid", alt_stg_base)),
    ]
    for cid, lbl, fn in explicit:
        if _match_only(cid, lbl, args.only):
            tasks.append((cid, fn))
    ut_specs = [
        ("ut-rerun-twice", "連跑兩次", "test_zero_api_calls_when_no_new_commit"),
        ("ut-source-bad-then-good", "來源先壞後好", "test_transient_fetch_error_does_not_block_sha_and_queued_rerun_beats_old_failure"),
        ("ut-source-bad-3-stages", "來源先壞後好", "test_r2_github_unreachable_60m_notifies_once_across_all_three_stages"),
        ("ut-unknown-leftover-refused", "不明殘留拒刪", "test_r1_leftover_release_cleanup_failure_and_refused_notify_once"),
    ]
    ut_filtered = [(c, s, t) for c, s, t in ut_specs if _match_only(c, t, args.only)]

    results: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futs = {pool.submit(fn): cid for cid, fn in tasks}
        for fut in as_completed(futs):
            cid = futs[fut]
            try:
                results[cid] = fut.result()
            except Exception as exc:  # noqa: BLE001
                results[cid] = _row(cid, "砍掉再跑", cid, "沒過", f"exception: {type(exc).__name__}: {exc}")
    rows = [results[cid] for cid, _ in tasks] + [_run_unittest_cell(c, s, t) for c, s, t in ut_filtered]
    elapsed = round(time.monotonic() - t_start, 2)
    total = len(rows)
    n_pass = sum(1 for r in rows if r["status"] == "過")
    n_wait = sum(1 for r in rows if r["status"] == "停住等人")
    n_missed = sum(r["status"] == MISSED_SUCCESS for r in rows)
    n_fail = sum(1 for r in rows if r["status"] == "沒過")
    print("程式 | 哪種情況 | 砍在哪一步 | 過或沒過 | 差在哪")
    print("--- | --- | --- | --- | ---")
    for r in rows:
        print(f"{r['program']} | {r['scenario']} | {r['kill_point']} | {r['status']} | {r['diff']}")
    print("")
    print("Ignored fields: " + ", ".join(IGNORED_FIELDS))
    print(f"Elapsed: {elapsed}s (max_workers={MAX_WORKERS})")
    print(f"RESULT total={total} pass={n_pass} wait_human={n_wait} missed_success={n_missed} fail={n_fail}")
    if args.json_path:
        out_p = Path(args.json_path); out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps({"target": TARGET_REL, "sha256": sha256, "baseline_total_events": len(records), "sampled_indices": [r["index"] for r in sampled], "ignored_fields": IGNORED_FIELDS, "elapsed_sec": elapsed, "rows": rows, "total": total, "pass": n_pass, "wait_human": n_wait, "missed_success": n_missed, "fail": n_fail}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if n_fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
