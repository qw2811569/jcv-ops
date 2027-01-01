#!/usr/bin/env python3
"""Interrupt-and-rerun drill for macmini/cd-puller/cd_puller.py (JO-82, R1 tx rollback).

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
BLACKOUT_NOW = datetime(2026, 12, 12, 15, 0, 0, tzinfo=timezone.utc)
AFTER_BLACKOUT_NOW = datetime(2026, 12, 12, 16, 25, 0, tzinfo=timezone.utc)

MAX_SAMPLED_EVENTS = 60
MAX_WORKERS = 3
MAX_RECOVERY_ROUNDS = 3
PRIORITY_EVENTS = frozenset({"os.rename", "os.replace", "os.symlink", "subprocess.Popen"})
IGNORED_FIELDS = [
    "at_utc", "updated_at_utc", "built_at_utc", "started_at_utc", "expires_at_utc",
    "last_attempt_utc", "queued_at_utc", "last_tick_utc", "paused_at_utc",
    "duration_sec", "elapsed_sec",
    "last_receipt (timestamp and random hex suffix in filename)",
    "staging dir random 8-hex suffix",
    "per-run dynamic commit SHAs (v1, v2) and contract SHA-256",
    "last_failed_sha / last_failure_reason (only when sweep recovered via ROLLED_BACK -> DEPLOYED)",
]
_IGNORED_KEY_SET = frozenset({
    "at_utc", "updated_at_utc", "built_at_utc", "started_at_utc", "expires_at_utc",
    "last_attempt_utc", "queued_at_utc", "last_tick_utc", "paused_at_utc",
    "duration_sec", "elapsed_sec",
})
_RECEIPT_RE = re.compile(r"\d{8}T\d{6}Z-([^/]+)-([0-9a-f]{12}|none)-[0-9a-f]{6}\.json$")
_STAGING_RE = re.compile(r"(/staging/[^/]+-[0-9a-f]{12})-[0-9a-f]{8}(/|$)")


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
    text = _STAGING_RE.sub(r"\1-<R>\2", text).replace("\n", " ").replace("\r", " ")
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
    now_str = args.now
    trace_path = Path(args.trace) if args.trace else None
    kill_log = Path(args.kill_log) if args.kill_log else None
    kill_at, kill_rule, root_str = args.kill_at, args.kill_rule, args.root_prefix or ""
    ignore_paths: set[str] = set()
    for p in (trace_path, kill_log):
        if p is not None:
            ignore_paths.add(str(p))
            ignore_paths.add(os.path.realpath(str(p)))
    state = {"count": 0, "armed": False, "killed": False, "records": [], "in_hook": False, "tx_opens": 0}

    def _kill_group(idx: int, event: str, label: str, full_target: str = "") -> None:
        if state["killed"]:
            return
        state["killed"] = True
        _write_kill_log(kill_log, {"index": idx, "event": event, "target": label, "full_target": full_target or label, "signal": int(signal.SIGKILL)})
        os.killpg(os.getpgrp(), signal.SIGKILL)

    def _audit_hook(event: str, ev_args: tuple) -> None:
        if not state["armed"] or state["in_hook"] or not _is_mutating_event(event, ev_args, ignore_paths):
            return
        state["in_hook"] = True
        try:
            state["count"] += 1
            idx = state["count"]
            if event == "subprocess.Popen" and len(ev_args) >= 2:
                full_t = " ".join(str(x) for x in (ev_args[1] or [])).replace(root_str, "<TMP>") if root_str else " ".join(str(x) for x in (ev_args[1] or []))
                label = _short_label(full_t, "")
            elif event in ("os.rename", "os.replace", "os.symlink") and len(ev_args) >= 2:
                s0 = str(ev_args[0]).replace(root_str, "<TMP>") if root_str else str(ev_args[0])
                s1 = str(ev_args[1]).replace(root_str, "<TMP>") if root_str else str(ev_args[1])
                full_t = f"{s0} -> {s1}"
                label = f"{_short_label(s0, '')} -> {_short_label(s1, '')}"
            else:
                raw0 = str(ev_args[0] if ev_args else "")
                full_t = raw0.replace(root_str, "<TMP>") if root_str else raw0
                label = _short_label(full_t, "")
            if trace_path is not None:
                state["records"].append({"index": idx, "event": event, "target": label, "full_target": full_t})
            if kill_at is not None and idx == kill_at:
                _kill_group(idx, event, label, full_t)
            if kill_rule == "prepare-done" and event == "open" and _is_write_open_event(ev_args):
                p0 = str(ev_args[0] or "").replace("\\", "/")
                if "/_cd/tx/" in p0 and "svc-main.json" in p0:
                    state["tx_opens"] += 1
                    if state["tx_opens"] == 2:
                        _kill_group(idx, event, label, full_t)
            if kill_rule and event == "subprocess.Popen" and len(ev_args) >= 2:
                argv_seq = [str(x) for x in (ev_args[1] or [])]
                is_two_svc = any(x.endswith("two_svc.py") for x in argv_seq)
                if kill_rule == "between-activate-a-b" and is_two_svc and "activate-b" in argv_seq:
                    _kill_group(idx, event, label, full_t)
                elif kill_rule == "between-rollback-a-b" and is_two_svc and "rollback-b" in argv_seq:
                    _kill_group(idx, event, label, full_t)
                elif kill_rule == "prepare-mid" and is_two_svc and "prepare-b" in argv_seq:
                    _kill_group(idx, event, label, full_t)
                elif kill_rule == "mirror-init-mid" and "git" in argv_seq[0] and "init" in argv_seq and "--bare" in argv_seq:
                    _kill_group(idx, event, label, full_t)
        finally:
            state["in_hook"] = False

    if kill_rule == "notify-before-send":
        orig_dispatch = cd.dispatch_telegram
        def _kill_before_tg(tg_cfg, text):
            del tg_cfg, text
            _kill_group(state["count"], "dispatch_telegram.before", "telegram")
            return orig_dispatch({}, "")
        cd.dispatch_telegram = _kill_before_tg
    elif kill_rule == "notify-after-send":
        orig_dispatch = cd.dispatch_telegram
        def _kill_after_tg(tg_cfg, text):
            ok, status = orig_dispatch(tg_cfg, text)
            if ok:
                _kill_group(state["count"], "dispatch_telegram.after", "telegram")
            return ok, status
        cd.dispatch_telegram = _kill_after_tg

    if args.fail_tx_unlink:
        orig_unlink = Path.unlink
        def _deny_tx_unlink(self_p: Path, missing_ok: bool = False):
            if "/_cd/tx/" in str(self_p).replace("\\", "/") and self_p.suffix == ".json":
                raise PermissionError(f"denied tx unlink: {self_p}")
            return orig_unlink(self_p, missing_ok=missing_ok)
        Path.unlink = _deny_tx_unlink
    if args.switch_during_ls_remote:
        orig_ls_remote = cd.git_ls_remote
        sw_dir = Path(args.switch_during_ls_remote)
        sw_link = sw_dir.parent.parent / "current"
        sw_done = {"done": False}
        def _ls_and_switch(*la, **lkw):
            res = orig_ls_remote(*la, **lkw)
            if not sw_done["done"]:
                sw_done["done"] = True
                cd.atomic_symlink(sw_dir, sw_link)
            return res
        cd.git_ls_remote = _ls_and_switch
    if args.advance_clock_after_rollback_a is not None:
        base_dt = datetime.fromisoformat(now_str) if now_str else datetime.now(timezone.utc)
        adv_sec = int(args.advance_clock_after_rollback_a)
        adv_state = {"advanced": False}
        cd.utc_now = lambda: base_dt + timedelta(seconds=adv_sec if adv_state["advanced"] else 0)
        orig_run_step = cd.run_step_commands
        def _run_step_adv(cmds, bindings, **skw):
            ok, st, err = orig_run_step(cmds, bindings, **skw)
            if any("rollback-a" in str(a) for cmd in cmds for a in cmd):
                adv_state["advanced"] = True
            return ok, st, err
        cd.run_step_commands = _run_step_adv
        now_str = None  # let cd.run_once use live patched cd.utc_now()

    sys.addaudithook(_audit_hook)
    state["armed"] = True
    try:
        run_args = ["run", "--registry", str(reg_path)]
        if now_str:
            run_args.extend(["--now", now_str])
        if args.budget_sec is not None:
            run_args.extend(["--budget-sec", str(args.budget_sec)])
        rc = cd.main(run_args)
    finally:
        state["armed"] = False
    if trace_path is not None:
        trace_path.write_text(json.dumps(state["records"], ensure_ascii=False, indent=2), encoding="utf-8")
    return rc


def _two_svc_script_source() -> str:
    return (
        "import os, secrets, shutil, sys, time\n"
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
        "    src, rel = Path(sys.argv[2]), Path(sys.argv[3])\n"
        "    sub = sys.argv[4] if len(sys.argv) > 4 else 'app'\n"
        "    (rel / sub).mkdir(parents=True, exist_ok=True)\n"
        "    shutil.copy2(src / sub / 'ver.txt', rel / sub / 'ver.txt')\n"
        "elif cmd == 'prepare-b':\n"
        "    src, rel = Path(sys.argv[2]), Path(sys.argv[3])\n"
        "    sub = sys.argv[4] if len(sys.argv) > 4 else 'app'\n"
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
        "    if read_mode(prev_rel, 'rollback_mode.txt') != 'ok': sys.exit(1)\n"
        "    if (rt / 'rollback_a_sleep.txt').exists(): time.sleep(float((rt / 'rollback_a_sleep.txt').read_text().strip()))\n"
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
        "else:\n"
        "    sys.exit(2)\n"
    )


def _two_svc_contract(h: tcp.CdHarness, two_svc_path: Path, *, maintenance_marker: bool = True, two_step_prepare: bool = False, blackout_windows: list | None = None, extra_comp: dict | None = None) -> dict:
    contract = h.default_contract(blackout_windows=blackout_windows)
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
    if not maintenance_marker:
        comp["maintenance_marker"] = False
    if extra_comp:
        contract["components"].append(extra_comp)
    return contract


def _write_registry(h: tcp.CdHarness, display_name: str = "看板") -> Path:
    h.registry["repos"][0]["display_name"] = display_name
    reg_path = h.root / "registry.json"
    reg_path.write_text(json.dumps(h.registry, ensure_ascii=False, indent=2), encoding="utf-8")
    return reg_path


def _run_child(reg_path: Path, now_dt: datetime | None, *, root_prefix: Path, trace_path: Path | None = None, kill_at: int | None = None, kill_rule: str | None = None, kill_log: Path | None = None, budget_sec: int | None = None, fail_tx_unlink: bool = False, switch_during_ls_remote: Path | None = None, advance_clock_after_rollback_a: int | None = None) -> tuple[int, dict | None, str]:
    cmd = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--_child", "--registry", str(reg_path), "--root-prefix", str(root_prefix)]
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
    if budget_sec is not None:
        cmd.extend(["--budget-sec", str(budget_sec)])
    if fail_tx_unlink:
        cmd.append("--fail-tx-unlink")
    if switch_during_ls_remote is not None:
        cmd.extend(["--switch-during-ls-remote", str(switch_during_ls_remote)])
    if advance_clock_after_rollback_a is not None:
        cmd.extend(["--advance-clock-after-rollback-a", str(advance_clock_after_rollback_a)])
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


def _norm_kill_target(val: object) -> str:
    s = str(val or "")
    s = re.sub(r"\.\d+\.[0-9a-f]{8}\.tmp", ".<PID>.<R>.tmp", s)
    s = re.sub(r"\d{8}T\d{6}Z-([^/]+)-([0-9a-f]{12}|none)-[0-9a-f]{6}\.json", r"<STAMP>-\1-<SHA12>-<R>.json", s)
    s = re.sub(r"([a-zA-Z0-9_-]+)-[0-9a-f]{12}-[0-9a-f]{8}(?=/|$|\s|')", r"\1-<SHA12>-<R>", s)
    s = re.sub(r"[0-9a-f]{40}", "<SHA40>", s)
    return s


def _verify_kill(rc_kill: int, kill_log: Path, *, exp_index: int | None = None, exp_event: str | None = None, exp_full_target: str | None = None, exp_substr: str | None = None) -> list[str]:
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
    actual_full = str(rec.get("full_target") or "")
    if exp_full_target is not None:
        a_norm = _norm_kill_target(actual_full)
        e_norm = _norm_kill_target(exp_full_target)
        if a_norm != e_norm:
            issues.append(f"killed target={a_norm} exp={e_norm}")
    if exp_substr is not None and exp_substr not in actual_full:
        issues.append(f"killed target={actual_full} missing {exp_substr!r}")
    return issues


def _normalize_str(s: str, root_str: str, *, v1: str = "", v2: str = "", contract_sha256: str = "") -> str:
    out = s.replace(root_str, "<TMP>") if root_str else s
    # M8: normalize receipt filename BEFORE dynamic SHA replacement so v1/v2 SHAs stay distinguishable in receipt checks
    out = _RECEIPT_RE.sub(r"<STAMP>-\1-\2-<R>.json", out)
    out = _STAGING_RE.sub(r"\1-<R>\2", out)
    if contract_sha256:
        out = out.replace(contract_sha256, "<CONTRACT_SHA256>")
    if v1:
        out = out.replace(v1, "<V1>").replace(v1[:12], "<V1_12>")
    if v2:
        out = out.replace(v2, "<V2>").replace(v2[:12], "<V2_12>")
    return out


def _normalize_obj(obj: object, root_str: str, *, v1: str = "", v2: str = "", contract_sha256: str = "") -> object:
    if isinstance(obj, dict):
        return {
            (_normalize_str(k, root_str, v1=v1, v2=v2, contract_sha256=contract_sha256) if isinstance(k, str) else k): _normalize_obj(v, root_str, v1=v1, v2=v2, contract_sha256=contract_sha256)
            for k, v in sorted(obj.items()) if k not in _IGNORED_KEY_SET
        }
    if isinstance(obj, list):
        return [_normalize_obj(item, root_str, v1=v1, v2=v2, contract_sha256=contract_sha256) for item in obj]
    return _normalize_str(obj, root_str, v1=v1, v2=v2, contract_sha256=contract_sha256) if isinstance(obj, str) else obj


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


def _read_ver(rt: Path, name: str) -> str:
    p = rt / name
    return p.read_text(encoding="utf-8").strip() if p.exists() else ""


def _read_restarts(rt: Path) -> list[str]:
    p = rt / "restarts.log"
    return [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()] if p.exists() else []


def _check_clean_leftovers(cd_root: Path, comp_id: str = "svc-main") -> list[str]:
    issues: list[str] = []
    for label, p in (("maintenance", cd_root / "maintenance" / f"{comp_id}.json"), ("tx", cd_root / "tx" / f"{comp_id}.json")):
        if p.exists() or p.is_symlink():
            issues.append(f"{label} left: {p.name}")
    staging_dir = cd_root / "staging"
    if staging_dir.is_dir() and not staging_dir.is_symlink():
        left = sorted(p.name for p in staging_dir.iterdir())
        if left:
            issues.append(f"staging left: {','.join(left[:3])}")
    lock_path = cd_root / "cd.lock"
    if lock_path.exists():
        fd = os.open(str(lock_path), os.O_RDONLY)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fd, fcntl.LOCK_UN)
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
    issues: list[str] = []
    if rcpt.get("outcome") not in exp_outcomes:
        issues.append(f"receipt.outcome={rcpt.get('outcome')} exp={exp_outcomes}")
    if rcpt.get("sha") != exp_sha:
        issues.append(f"receipt.sha={str(rcpt.get('sha'))[:12]} exp={exp_sha[:12]}")
    if rcpt.get("prev_sha") != exp_prev:
        issues.append(f"receipt.prev_sha={str(rcpt.get('prev_sha'))[:12]} exp={str(exp_prev)[:12]}")
    if rcpt.get("component") != comp_id:
        issues.append(f"receipt.component={rcpt.get('component')} exp={comp_id}")
    return issues


def _dup_telegram_count(api: tcp.FakeApiState) -> int:
    seen: set[str] = set()
    dups = 0
    for call in api.telegram_calls:
        txt = str((call.get("payload") or {}).get("text") or "")
        if txt in seen:
            dups += 1
        seen.add(txt)
    return dups


def _repo_status(parsed: dict | None) -> str:
    if not parsed:
        return "NO_OUTPUT"
    repos = parsed.get("repos") or []
    if repos and isinstance(repos[0], dict):
        return str(repos[0].get("status") or parsed.get("status") or "UNKNOWN")
    return str(parsed.get("status") or "UNKNOWN")


def _select_sample_events(records: list[dict], max_points: int = MAX_SAMPLED_EVENTS) -> list[dict]:
    if len(records) <= max_points:
        return list(records)
    priority = [r for r in records if r["event"] in PRIORITY_EVENTS]
    if len(priority) >= max_points:
        return sorted(priority, key=lambda r: r["index"])
    pids = {r["index"] for r in priority}
    others = [r for r in records if r["index"] not in pids]
    need = max_points - len(priority)
    step = len(others) / float(need)
    return sorted(priority + [others[int(i * step)] for i in range(need)], key=lambda r: r["index"])


def _setup_v1_harness(tmp_root: Path, *, maintenance_marker: bool = True, two_step_prepare: bool = False, extra_comp: dict | None = None):
    api = tcp.FakeApiState()
    srv, port = tcp.start_fake_server(api)
    h = tcp.CdHarness(tmp_root, api, port)
    if extra_comp is not None:
        h.registry["repos"][0]["allowed_runtime_roots"].append(str(Path(extra_comp["runtime_root"])))
    two_svc = tmp_root / "two_svc.py"
    two_svc.write_text(_two_svc_script_source(), encoding="utf-8")
    reg_path = _write_registry(h)
    contract = _two_svc_contract(h, two_svc, maintenance_marker=maintenance_marker, two_step_prepare=two_step_prepare, extra_comp=extra_comp)
    files = {"app/ver.txt": "1", "app/activate_mode.txt": "ok", "app/activate_b_mode.txt": "ok", "app/health_mode.txt": "ok", "app/rollback_mode.txt": "ok"}
    if extra_comp is not None:
        files.update({"other/ver.txt": "1", "other/activate_mode.txt": "ok", "other/activate_b_mode.txt": "ok", "other/health_mode.txt": "ok", "other/rollback_mode.txt": "ok"})
    v1 = h.commit_and_push(files, contract=contract, message="feat: v1")
    cs = _file_sha256(h.work / "deploy" / "cd.json")
    rc, parsed, err = _run_child(reg_path, SAFE_NOW, root_prefix=tmp_root)
    if rc != 0 or _repo_status(parsed) != "DEPLOYED":
        srv.shutdown(); srv.server_close()
        raise RuntimeError(f"v1 setup failed: rc={rc} status={_repo_status(parsed)} err={err}")
    if extra_comp is not None:
        rc2, parsed2, err2 = _run_child(reg_path, SAFE_NOW + timedelta(minutes=1), root_prefix=tmp_root)
        if rc2 != 0 or _repo_status(parsed2) != "DEPLOYED":
            srv.shutdown(); srv.server_close()
            raise RuntimeError(f"v1 second comp setup failed: rc={rc2} status={_repo_status(parsed2)} err={err2}")
    api.telegram_calls.clear()
    return api, srv, h, two_svc, reg_path, v1, cs


def _row(cell_id: str, scenario: str, kill_point: str, passed: bool, diff: str) -> dict:
    return {"id": cell_id, "program": TARGET_REL, "scenario": scenario, "kill_point": kill_point, "status": "過" if passed else "沒過", "passed": passed, "diff": diff}


def _run_golden_v2_trace() -> tuple[list[dict], dict]:
    with tempfile.TemporaryDirectory(prefix="cd-drill-golden-") as d:
        tmp_root = Path(d)
        api, srv, h, _two_svc, reg_path, v1, cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            trace_path = tmp_root / "trace.json"
            rc, parsed, err = _run_child(reg_path, SAFE_NOW + timedelta(minutes=5), root_prefix=tmp_root, trace_path=trace_path)
            if rc != 0 or _repo_status(parsed) != "DEPLOYED":
                raise RuntimeError(f"golden v2 failed: rc={rc} status={_repo_status(parsed)} err={err}")
            st = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
            return json.loads(trace_path.read_text(encoding="utf-8")), {"v1": v1, "v2": v2, "cs": cs, "state_norm": _normalize_obj(st, str(tmp_root), v1=v1, v2=v2, contract_sha256=cs)}
        finally:
            srv.shutdown(); srv.server_close()


def _check_deploy_invariants(h: tcp.CdHarness, api: tcp.FakeApiState, tmp_root: Path, golden: dict, expected_sha: str, *, v1_sha: str = "", cs: str = "", check_golden_state: bool = True, exp_outcomes: tuple[str, ...] = ("DEPLOYED", "RECONCILED")) -> list[str]:
    issues: list[str] = []
    cur = h.runtime_root / "current"
    if not cur.is_symlink() or not cur.exists() or cur.resolve().name != expected_sha:
        issues.append(f"current={cur.resolve().name if cur.exists() else 'missing'} exp={expected_sha[:12]}")
    if _read_ver(h.runtime_root, "svc_a.ver") != expected_sha:
        issues.append(f"svc_a={_read_ver(h.runtime_root, 'svc_a.ver')[:12]} exp={expected_sha[:12]}")
    if _read_ver(h.runtime_root, "svc_b.ver") != expected_sha:
        issues.append(f"svc_b={_read_ver(h.runtime_root, 'svc_b.ver')[:12]} exp={expected_sha[:12]}")
    issues.extend(_check_clean_leftovers(h.cd_root))
    st = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
    if check_golden_state:
        st_diffs = _diff_json(golden["state_norm"], _normalize_obj(st, str(tmp_root), v1=v1_sha, v2=expected_sha, contract_sha256=cs))
        if st_diffs:
            issues.append("state diff: " + "; ".join(st_diffs[:3]))
    issues.extend(_check_receipt(h.cd_root, comp_id="svc-main", exp_sha=expected_sha, exp_prev=v1_sha, exp_outcomes=exp_outcomes))
    dups = _dup_telegram_count(api)
    if not api.telegram_calls:
        issues.append("漏送通知 (0)")
    elif dups > 0:
        issues.append(f"重複 {dups} 則")
    return issues


def _run_sweep_cell(rec: dict, golden: dict) -> dict:
    k = rec["index"]
    cid, lbl = f"sweep-{k:03d}", f"#{k} {rec['event']} {rec['target']}"
    with tempfile.TemporaryDirectory(prefix=f"cd-drill-s{k}-") as d:
        tmp_root = Path(d)
        api, srv, h, _two_svc, reg_path, v1, cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0 = SAFE_NOW + timedelta(minutes=5)
            klog = tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_at=k, kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_index=rec["index"], exp_event=rec["event"], exp_full_target=rec["full_target"])
            st_mid = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
            cur = h.runtime_root / "current"
            services_done = cur.is_symlink() and cur.exists() and cur.resolve().name == v2 and _read_ver(h.runtime_root, "svc_a.ver") == v2 and _read_ver(h.runtime_root, "svc_b.ver") == v2
            if st_mid.get("components", {}).get("svc-main", {}).get("current_sha") == v2 and not services_done:
                issues.append("unfinished v2 marked current_sha")
            rounds, last_st, statuses = 0, "", []
            for r_idx in range(1, MAX_RECOVERY_ROUNDS + 1):
                rounds = r_idx
                _, parsed, _ = _run_child(reg_path, t0 + timedelta(minutes=5 * r_idx), root_prefix=tmp_root)
                last_st = _repo_status(parsed)
                statuses.append(last_st)
                if last_st in ("DEPLOYED", "RECONCILED", "NO_CHANGE"):
                    break
            if last_st not in ("DEPLOYED", "RECONCILED", "NO_CHANGE"):
                issues.append(f"final_status={last_st}")
            allow_rb_hist = ("ROLLED_BACK" in statuses and last_st == "DEPLOYED")
            inv = _check_deploy_invariants(h, api, tmp_root, golden, v2, v1_sha=v1, cs=cs, check_golden_state=not allow_rb_hist)
            if allow_rb_hist:
                st_cur = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
                st_cur.get("components", {}).get("svc-main", {}).pop("last_failed_sha", None)
                st_cur.get("components", {}).get("svc-main", {}).pop("last_failure_reason", None)
                st_diffs = _diff_json(golden["state_norm"], _normalize_obj(st_cur, str(tmp_root), v1=v1, v2=v2, contract_sha256=cs))
                if st_diffs:
                    inv.append("state diff: " + "; ".join(st_diffs[:3]))
            issues.extend(inv)
            return _row(cid, "砍掉再跑", lbl, not issues, f"ok ({rounds}r)" if not issues else f"({rounds}r) " + "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_known1_activate_mid(*, maintenance_marker: bool = True, expired: bool = False) -> dict:
    cid = "known1b-activate-mid-no-marker" if not maintenance_marker else ("known1a-activate-mid-expired-marker" if expired else "known1a-activate-mid-marker")
    lbl = "activate 甲乙之間(無標記元件)" if not maintenance_marker else ("activate 甲乙之間(過期標記)" if expired else "activate 甲乙之間(有標記)")
    with tempfile.TemporaryDirectory(prefix="cd-drill-k1-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs = _setup_v1_harness(tmp_root, maintenance_marker=maintenance_marker)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b", kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr="activate-b")
            dt1 = t0 + timedelta(minutes=10 if expired else 2)
            _, p1, _ = _run_child(reg_path, dt1, root_prefix=tmp_root)
            if _repo_status(p1) != "ROLLED_BACK": issues.append(f"r1={_repo_status(p1)} exp=ROLLED_BACK")
            if (h.runtime_root / "current").resolve().name != v1 or _read_ver(h.runtime_root, "svc_a.ver") != v1 or _read_ver(h.runtime_root, "svc_b.ver") != v1: issues.append("r1 not rolled back to v1")
            issues.extend(_check_receipt(h.cd_root, exp_sha=v2, exp_prev=v1, exp_outcomes=("ROLLED_BACK",)))
            issues.extend(_check_clean_leftovers(h.cd_root))
            _, p2, _ = _run_child(reg_path, dt1 + timedelta(minutes=5), root_prefix=tmp_root)
            if _repo_status(p2) != "DEPLOYED": issues.append(f"r2={_repo_status(p2)} exp=DEPLOYED")
            if (h.runtime_root / "current").resolve().name != v2 or _read_ver(h.runtime_root, "svc_b.ver") != v2: issues.append("r2 not v2")
            issues.extend(_check_receipt(h.cd_root, exp_sha=v2, exp_prev=v1, exp_outcomes=("DEPLOYED",)))
            _, p3, _ = _run_child(reg_path, dt1 + timedelta(minutes=10), root_prefix=tmp_root)
            if _repo_status(p3) != "NO_CHANGE": issues.append(f"r3={_repo_status(p3)}")
            return _row(cid, "砍掉再跑", lbl, not issues, "ok (r1=ROLLED_BACK, r2=DEPLOYED)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_known1c_second_interrupt_blocks() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-k1c-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, k1, k2 = SAFE_NOW + timedelta(minutes=5), tmp_root / "k1.json", tmp_root / "k2.json"
            rc1, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b", kill_log=k1)
            issues = _verify_kill(rc1, k1, exp_event="subprocess.Popen", exp_substr="activate-b")
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            if _repo_status(p1) != "ROLLED_BACK": issues.append(f"r1={_repo_status(p1)}")
            rc2, _, _ = _run_child(reg_path, t0 + timedelta(minutes=10), root_prefix=tmp_root, kill_rule="between-activate-a-b", kill_log=k2)
            issues.extend(_verify_kill(rc2, k2, exp_event="subprocess.Popen", exp_substr="activate-b"))
            _, p2, _ = _run_child(reg_path, t0 + timedelta(minutes=15), root_prefix=tmp_root)
            if _repo_status(p2) != "ROLLED_BACK_AND_PAUSED": issues.append(f"r2={_repo_status(p2)}")
            st = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
            if v2 not in st["repos"]["qw2811569/demo"].get("blocked_shas", {}): issues.append("v2 not blocked on 2nd interrupt")
            if not st["components"]["svc-main"].get("paused"): issues.append("not paused")
            issues.extend(_check_clean_leftovers(h.cd_root))
            return _row("known1c-second-interrupt-blocks", "砍掉再跑", "同一版第二次中斷→封鎖並暫停", not issues, "ok (r1=ROLLED_BACK, r2=ROLLED_BACK_AND_PAUSED)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_known1d_manual_symlink() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-k1d-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            v2_dir = h.runtime_root / "releases" / v2
            shutil.copytree(h.runtime_root / "releases" / v1, v2_dir)
            cd.atomic_symlink(v2_dir, h.runtime_root / "current")
            rb = _read_restarts(h.runtime_root)
            _, p1, _ = _run_child(reg_path, SAFE_NOW + timedelta(minutes=5), root_prefix=tmp_root)
            _, p2, _ = _run_child(reg_path, SAFE_NOW + timedelta(minutes=10), root_prefix=tmp_root)
            issues = []
            if _repo_status(p1) != "STATE_MISMATCH" or _repo_status(p2) != "STATE_MISMATCH": issues.append(f"st={_repo_status(p1)},{_repo_status(p2)}")
            if _read_restarts(h.runtime_root) != rb: issues.append("restarted without tx")
            if len(api.telegram_calls) != 1: issues.append(f"tg={len(api.telegram_calls)}")
            return _row("known1d-manual-symlink-no-evidence", "砍掉再跑", "手動換捷徑(無交易紀錄→不動)", not issues, "ok (STATE_MISMATCH, 0 restarts)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_known1e_new_commit_v3() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-k1e-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b", kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr="activate-b")
            v3 = h.commit_and_push({"app/ver.txt": "3"}, message="feat: v3")
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            if _repo_status(p1) != "ROLLED_BACK" or p1["repos"][0].get("sha") != v2: issues.append(f"r1={_repo_status(p1)}/{p1['repos'][0].get('sha')}")
            if (h.runtime_root / "current").resolve().name != v1 or _read_ver(h.runtime_root, "svc_a.ver") != v1 or _read_ver(h.runtime_root, "svc_b.ver") != v1: issues.append("r1 not v1")
            issues.extend(_check_receipt(h.cd_root, exp_sha=v2, exp_prev=v1, exp_outcomes=("ROLLED_BACK",)))
            _, p2, _ = _run_child(reg_path, t0 + timedelta(minutes=10), root_prefix=tmp_root)
            if _repo_status(p2) != "DEPLOYED" or p2["repos"][0].get("sha") != v3: issues.append(f"r2={_repo_status(p2)}/{p2['repos'][0].get('sha')}")
            if (h.runtime_root / "current").resolve().name != v3 or _read_ver(h.runtime_root, "svc_a.ver") != v3 or _read_ver(h.runtime_root, "svc_b.ver") != v3: issues.append("r2 not v3")
            issues.extend(_check_receipt(h.cd_root, exp_sha=v3, exp_prev=v1, exp_outcomes=("DEPLOYED",)))
            issues.extend(_check_clean_leftovers(h.cd_root))
            return _row("known1e-activate-mid-new-commit", "砍掉再跑", "activate 甲乙之間後又推 v3", not issues, "ok (r1=ROLLED_BACK v2->v1, r2=DEPLOYED v3)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_known2_rollback_mid() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-k2-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2", "app/health_mode.txt": "fail"}, message="feat: bad v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-rollback-a-b", kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr="rollback-b")
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            if _repo_status(p1) != "ROLLED_BACK": issues.append(f"r1={_repo_status(p1)}")
            if (h.runtime_root / "current").resolve().name != v1 or _read_ver(h.runtime_root, "svc_a.ver") != v1 or _read_ver(h.runtime_root, "svc_b.ver") != v1: issues.append("r1 svcs not v1")
            issues.extend(_check_clean_leftovers(h.cd_root))
            _, p2, _ = _run_child(reg_path, t0 + timedelta(minutes=10), root_prefix=tmp_root)
            if _repo_status(p2) != "ROLLED_BACK_AND_PAUSED": issues.append(f"r2={_repo_status(p2)}")
            st = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
            if v2 not in st["repos"]["qw2811569/demo"].get("blocked_shas", {}): issues.append("v2 not blocked")
            return _row("known2-rollback-mid", "砍掉再跑", "rollback 甲乙之間", not issues, "ok (r1=ROLLED_BACK, r2=ROLLED_BACK_AND_PAUSED)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_known3_prepare(kind: str, golden: dict) -> dict:
    is_two = (kind == "prepare-mid")
    lbl = "prepare_release 途中" if is_two else "prepare_release 剛做完"
    with tempfile.TemporaryDirectory(prefix="cd-drill-k3-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, cs = _setup_v1_harness(tmp_root, two_step_prepare=is_two)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule=kind, kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event=("subprocess.Popen" if is_two else "open"), exp_substr=("prepare-b" if is_two else "/_cd/tx/"))
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            if _repo_status(p1) != "DEPLOYED": issues.append(f"r1={_repo_status(p1)}")
            issues.extend(_check_deploy_invariants(h, api, tmp_root, golden, v2, v1_sha=v1, cs=cs, check_golden_state=not is_two))
            return _row(f"known3-{kind}", "砍掉再跑", lbl, not issues, "ok (1r, DEPLOYED)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_blackout_recovery(mode: str) -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-bw-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2", "app/health_mode.txt": "ok" if mode == "activate" else "fail"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rule = "between-activate-a-b" if mode == "activate" else "between-rollback-a-b"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule=rule, kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr=("activate-b" if mode == "activate" else "rollback-b"))
            rm = len(_read_restarts(h.runtime_root))
            _, p1, _ = _run_child(reg_path, BLACKOUT_NOW, root_prefix=tmp_root)
            _, p2, _ = _run_child(reg_path, BLACKOUT_NOW + timedelta(minutes=5), root_prefix=tmp_root)
            if _repo_status(p1) != "WAIT_WINDOW" or _repo_status(p2) != "WAIT_WINDOW": issues.append(f"bw={_repo_status(p1)},{_repo_status(p2)}")
            if len(_read_restarts(h.runtime_root)) != rm: issues.append("restarted in blackout")
            if len(api.telegram_calls) != 1: issues.append(f"bw tg={len(api.telegram_calls)}")
            _, p3, _ = _run_child(reg_path, AFTER_BLACKOUT_NOW, root_prefix=tmp_root)
            if _repo_status(p3) != "ROLLED_BACK": issues.append(f"after={_repo_status(p3)} exp=ROLLED_BACK")
            if (h.runtime_root / "current").resolve().name != v1 or _read_ver(h.runtime_root, "svc_b.ver") != v1: issues.append("not v1 after bw")
            issues.extend(_check_clean_leftovers(h.cd_root))
            return _row(f"blackout-recovery-{mode}", "砍掉再跑", f"禁止時段內恢復({mode})", not issues, "ok (bw=0 restart/1 tg, after=ROLLED_BACK)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_notify_kill(kind: str, golden: dict) -> dict:
    lbl = "送通知前(pending已存)" if kind == "notify-before-send" else "通知已送、還沒記下來"
    with tempfile.TemporaryDirectory(prefix="cd-drill-ntf-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule=kind, kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event=("dispatch_telegram.before" if kind == "notify-before-send" else "dispatch_telegram.after"))
            _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            issues.extend(_check_deploy_invariants(h, api, tmp_root, golden, v2, v1_sha=v1, cs=cs))
            return _row(kind, "砍掉再跑", lbl, not issues, "ok (1r, 1 tg)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_mirror_init_killed() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-mir-") as d:
        tmp_root = Path(d)
        api = tcp.FakeApiState(); srv, port = tcp.start_fake_server(api)
        try:
            h = tcp.CdHarness(tmp_root, api, port)
            two_svc = tmp_root / "two_svc.py"; two_svc.write_text(_two_svc_script_source(), encoding="utf-8")
            reg_path = _write_registry(h)
            v1 = h.commit_and_push({"app/ver.txt": "1"}, contract=_two_svc_contract(h, two_svc), message="feat: v1")
            klog = tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, SAFE_NOW, root_prefix=tmp_root, kill_rule="mirror-init-mid", kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr="--bare")
            _, p1, _ = _run_child(reg_path, SAFE_NOW + timedelta(minutes=5), root_prefix=tmp_root)
            if _repo_status(p1) != "DEPLOYED": issues.append(f"r1={_repo_status(p1)}")
            issues.extend(_check_receipt(h.cd_root, exp_sha=v1, exp_prev=None, exp_outcomes=("DEPLOYED",)))
            return _row("mirror-init-killed", "砍掉再跑", "建 mirror 資料夾後 git init 前", not issues, "ok (1r, DEPLOYED)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_manual_switch_stale_tx() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-mctx-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b", kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr="activate-b")
            third = h.runtime_root / "releases" / ("e" * 40); shutil.copytree(h.runtime_root / "releases" / v1, third)
            cd.atomic_symlink(third, h.runtime_root / "current")
            rb = _read_restarts(h.runtime_root)
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            if _repo_status(p1) != "STATE_MISMATCH": issues.append(f"r1={_repo_status(p1)}")
            if _read_restarts(h.runtime_root) != rb or (h.runtime_root / "current").resolve() != third.resolve(): issues.append("mutated manual current")
            if len(api.telegram_calls) != 1: issues.append(f"tg={len(api.telegram_calls)}")
            return _row("manual-switch-stale-tx", "砍掉再跑", "人工換版後舊交易紀錄還在", not issues, "ok (STATE_MISMATCH, 0 restarts)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_symlink_parent_dir() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-sym-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="prepare-done", kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="open", exp_substr="/_cd/tx/")
            ext_stg = tmp_root / "ext_stg"; ext_stg.mkdir(); sentinel = ext_stg / "keep.txt"; sentinel.write_text("safe", encoding="utf-8")
            stg_dir = h.cd_root / "staging"; shutil.rmtree(stg_dir); os.symlink(str(ext_stg), str(stg_dir))
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            if _repo_status(p1) != "STATE_MISMATCH": issues.append(f"stg sym r1={_repo_status(p1)}")
            if not sentinel.exists(): issues.append("outside sentinel deleted")
            return _row("symlink-parent-dir", "砍掉再跑", "父資料夾 staging 是捷徑", not issues, "ok (STATE_MISMATCH, sentinel intact)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_two_comps_same_sha() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-2c-") as d:
        tmp_root = Path(d)
        two_svc = tmp_root / "two_svc.py"
        second_rt = tmp_root / "runtime" / "svc-b"
        extra_comp = {
            "id": "svc-b", "runtime_root": str(second_rt), "path_filters": ["other/**"], "budget_sec": 120,
            "preflight": [],
            "prepare_release": [
                [sys.executable, str(two_svc), "prepare-a", "{source_dir}", "{release_dir}", "other"],
                [sys.executable, str(two_svc), "prepare-b", "{source_dir}", "{release_dir}", "other"],
            ],
            "activate": [
                [sys.executable, str(two_svc), "activate-a", "{runtime_root}", "{release_dir}", "{current_link}", "{sha}"],
                [sys.executable, str(two_svc), "activate-b", "{runtime_root}", "{release_dir}", "{current_link}", "{sha}"],
            ],
            "healthcheck": [[sys.executable, str(two_svc), "health", "{runtime_root}", "{current_link}", "{sha}"]],
            "rollback": [
                [sys.executable, str(two_svc), "rollback-a", "{runtime_root}", "{prev_release_dir}", "{current_link}", "{prev_sha}"],
                [sys.executable, str(two_svc), "rollback-b", "{runtime_root}", "{current_link}"],
            ],
        }
        api, srv, h, _ts, reg_path, v1, _cs = _setup_v1_harness(tmp_root, extra_comp=extra_comp)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2", "other/ver.txt": "2"}, message="feat: v2 both")
            t0 = SAFE_NOW + timedelta(minutes=5)
            _, p1, _ = _run_child(reg_path, t0, root_prefix=tmp_root)
            klog = tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, kill_rule="prepare-mid", kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr="prepare-b")
            if _repo_status(p1) != "DEPLOYED": issues.append(f"comp1={_repo_status(p1)}")
            _, p2, _ = _run_child(reg_path, t0 + timedelta(minutes=10), root_prefix=tmp_root)
            if _repo_status(p2) != "DEPLOYED" or p2["repos"][0].get("component") != "svc-b": issues.append(f"comp2={_repo_status(p2)}")
            if (h.runtime_root / "current").resolve().name != v2 or (second_rt / "current").resolve().name != v2: issues.append("both comps not v2")
            issues.extend(_check_clean_leftovers(h.cd_root, "svc-b"))
            return _row("two-comps-same-sha", "砍掉再跑", "兩個元件同一個 SHA", not issues, "ok (svc-b cleaned & DEPLOYED)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_rollback_killed_again() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-rba-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, k1, k2 = SAFE_NOW + timedelta(minutes=5), tmp_root / "k1.json", tmp_root / "k2.json"
            rc1, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b", kill_log=k1)
            issues = _verify_kill(rc1, k1, exp_event="subprocess.Popen", exp_substr="activate-b")
            rc2, _, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, kill_rule="between-rollback-a-b", kill_log=k2)
            issues.extend(_verify_kill(rc2, k2, exp_event="subprocess.Popen", exp_substr="rollback-b"))
            tx_mid = json.loads((h.cd_root / "tx" / "svc-main.json").read_text(encoding="utf-8"))
            if tx_mid.get("rollback_attempts") != 1: issues.append(f"mid attempts={tx_mid.get('rollback_attempts')}")
            _, p3, _ = _run_child(reg_path, t0 + timedelta(minutes=10), root_prefix=tmp_root)
            if _repo_status(p3) != "ROLLED_BACK": issues.append(f"r3={_repo_status(p3)}")
            if (h.runtime_root / "current").resolve().name != v1 or _read_ver(h.runtime_root, "svc_b.ver") != v1: issues.append("not v1")
            issues.extend(_check_clean_leftovers(h.cd_root))
            return _row("rollback-killed-again", "砍掉再跑", "退回途中再被砍", not issues, "ok (attempts=1 then ROLLED_BACK)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_v3_red_ci_v2_still_rolls_back() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-v3r-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b", kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr="activate-b")
            v3 = h.commit_and_push({"app/ver.txt": "3"}, message="feat: red v3", mark_green=False)
            h.set_ci(v3, "completed", "failure", etag='"v3-red"')
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            if _repo_status(p1) != "ROLLED_BACK" or p1["repos"][0].get("sha") != v2: issues.append(f"r1={_repo_status(p1)}")
            if (h.runtime_root / "current").resolve().name != v1 or _read_ver(h.runtime_root, "svc_b.ver") != v1: issues.append("r1 not v1")
            _, p2, _ = _run_child(reg_path, t0 + timedelta(minutes=10), root_prefix=tmp_root)
            if _repo_status(p2) != "CI_FAILED": issues.append(f"r2={_repo_status(p2)} exp=CI_FAILED")
            if (h.runtime_root / "current").resolve().name != v1: issues.append("live moved despite red v3")
            return _row("v3-red-ci-v2-still-rolls-back", "砍掉再跑", "v3 CI 紅燈時 v2 照樣退回", not issues, "ok (r1=ROLLED_BACK, r2=CI_FAILED)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_blackout_starts_mid_step() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-bwm-") as d:
        tmp_root = Path(d)
        api, srv, h, two_svc, reg_path, v1, _cs = _setup_v1_harness(tmp_root)
        try:
            t0 = SAFE_NOW + timedelta(minutes=5)
            # Put the blackout window in v2's committed deploy/cd.json (approved), NOT by editing tx.json
            bw = [{"kind": "once", "start_iso": _format_iso(t0 + timedelta(seconds=70)), "end_iso": _format_iso(t0 + timedelta(seconds=180)), "reason": "mid-step bw"}]
            c2 = _two_svc_contract(h, two_svc, blackout_windows=bw)
            v2 = h.commit_and_push({"app/ver.txt": "2"}, contract=c2, message="feat: v2 bw")
            c2_sha = _file_sha256(h.work / "deploy" / "cd.json")
            cd.approve_contract(h.registry, "qw2811569/demo", c2_sha, now_utc=t0 - timedelta(seconds=10))
            klog = tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b", kill_log=klog, budget_sec=60)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr="activate-b")
            # Round 1 starts at t0 (70s before bw, budget=60s -> rollback-a allowed); after rollback-a, clock advances +20s -> remaining margin hits bw!
            _, p1, _ = _run_child(reg_path, t0, root_prefix=tmp_root, budget_sec=60, advance_clock_after_rollback_a=20)
            restarts = _read_restarts(h.runtime_root)
            if _repo_status(p1) != "WAIT_WINDOW": issues.append(f"r1={_repo_status(p1)} exp=WAIT_WINDOW")
            if not any(r.startswith("rollback-a ") for r in restarts): issues.append("rollback-a did not run")
            if any(r.startswith("rollback-b ") for r in restarts): issues.append("rollback-b ran inside blackout")
            if len(api.telegram_calls) != 1: issues.append(f"bw tg={len(api.telegram_calls)}")
            tx_mid = json.loads((h.cd_root / "tx" / "svc-main.json").read_text(encoding="utf-8"))
            if tx_mid.get("rollback_attempts") != 0: issues.append(f"mid bw attempts={tx_mid.get('rollback_attempts')} exp=0")
            _, p2, _ = _run_child(reg_path, t0 + timedelta(seconds=200), root_prefix=tmp_root)
            if _repo_status(p2) != "ROLLED_BACK": issues.append(f"r2={_repo_status(p2)} exp=ROLLED_BACK")
            if _read_ver(h.runtime_root, "svc_b.ver") != v1: issues.append("svc_b not v1 after bw")
            issues.extend(_check_clean_leftovers(h.cd_root))
            return _row("blackout-starts-mid-step", "砍掉再跑", "時段在退回步驟中間開始", not issues, "ok (stopped before rollback-b, attempts=0, resumed ROLLED_BACK)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_tx_unlink_fails_3_rounds() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-txu-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b", kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr="activate-b")
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, fail_tx_unlink=True)
            _, p2, _ = _run_child(reg_path, t0 + timedelta(minutes=10), root_prefix=tmp_root, fail_tx_unlink=True)
            _, p3, _ = _run_child(reg_path, t0 + timedelta(minutes=15), root_prefix=tmp_root, fail_tx_unlink=True)
            restarts = _read_restarts(h.runtime_root)
            rb_a_cnt = sum(1 for r in restarts if r.startswith("rollback-a "))
            rb_b_cnt = sum(1 for r in restarts if r.startswith("rollback-b "))
            if rb_a_cnt != 1 or rb_b_cnt != 1: issues.append(f"rollback restarts a={rb_a_cnt} b={rb_b_cnt} exp=1,1")
            if _repo_status(p1) != "ROLLED_BACK" or _repo_status(p2) != "TX_CLEANUP_FAILED" or _repo_status(p3) != "TX_CLEANUP_FAILED":
                issues.append(f"statuses={_repo_status(p1)},{_repo_status(p2)},{_repo_status(p3)}")
            st = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))["components"]["svc-main"]
            if st.get("consecutive_failures") != 1 or st.get("paused"): issues.append(f"state cf={st.get('consecutive_failures')} paused={st.get('paused')}")
            if _dup_telegram_count(api) != 0: issues.append(f"dup tg={_dup_telegram_count(api)}")
            return _row("tx-unlink-fails-3-rounds", "砍掉再跑", "紀錄刪不掉連跑三輪", not issues, "ok (3r, rollback=1x, TX_CLEANUP_FAILED once)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_manual_switch_during_ls_remote() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-msls-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b", kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr="activate-b")
            third = h.runtime_root / "releases" / ("e" * 40); shutil.copytree(h.runtime_root / "releases" / v1, third)
            rb_before = _read_restarts(h.runtime_root)
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root, switch_during_ls_remote=third)
            if _repo_status(p1) != "STATE_MISMATCH": issues.append(f"r1={_repo_status(p1)} exp=STATE_MISMATCH")
            if _read_restarts(h.runtime_root) != rb_before: issues.append("restarted after manual switch during ls-remote")
            if (h.runtime_root / "current").resolve() != third.resolve(): issues.append("overwrote manual third release")
            return _row("manual-switch-during-ls-remote", "砍掉再跑", "查遠端途中人工切到第三版", not issues, "ok (STATE_MISMATCH, 0 restarts)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_readonly_0555_half_release() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-0555-") as d:
        tmp_root = Path(d)
        api, srv, h, _ts, reg_path, v1, _cs = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b", kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr="activate-b")
            v2_dir = h.runtime_root / "releases" / v2
            if (v2_dir / "app").is_dir(): os.chmod(str(v2_dir / "app"), 0o555)
            os.chmod(str(v2_dir), 0o555)
            try:
                _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
                if _repo_status(p1) != "ROLLED_BACK": issues.append(f"r1={_repo_status(p1)} exp=ROLLED_BACK")
                if v2_dir.exists(): issues.append("0555 half-release not deleted")
                issues.extend(_check_clean_leftovers(h.cd_root))
                _, p2, _ = _run_child(reg_path, t0 + timedelta(minutes=10), root_prefix=tmp_root)
                if _repo_status(p2) != "DEPLOYED": issues.append(f"r2={_repo_status(p2)} exp=DEPLOYED")
            finally:
                if v2_dir.exists():
                    cd._chmod_dirs_writable(v2_dir)
            return _row("readonly-0555-half-release", "砍掉再跑", "半成品是 0555", not issues, "ok (r1=ROLLED_BACK deleted 0555, r2=DEPLOYED)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_rollback_needs_source_dir_missing_staging() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-rbsrc-") as d:
        tmp_root = Path(d)
        api, srv, h, two_svc, reg_path, v1, _cs = _setup_v1_harness(tmp_root)
        try:
            rb_py = (
                "import subprocess, sys\n"
                f"rc = subprocess.call([sys.executable, {str(two_svc)!r}, *sys.argv[1:]])\n"
                "sys.exit(rc)\n"
            )
            c2 = _two_svc_contract(h, two_svc)
            c2["components"][0]["rollback"] = [
                [sys.executable, "{source_dir}/scripts/rb.py", "rollback-a", "{runtime_root}", "{prev_release_dir}", "{current_link}", "{prev_sha}"],
                [sys.executable, "{source_dir}/scripts/rb.py", "rollback-b", "{runtime_root}", "{current_link}"],
            ]
            v2 = h.commit_and_push({"app/ver.txt": "2", "scripts/rb.py": rb_py}, contract=c2, message="feat: v2 src rb")
            c2_sha = _file_sha256(h.work / "deploy" / "cd.json")
            cd.approve_contract(h.registry, "qw2811569/demo", c2_sha, now_utc=SAFE_NOW + timedelta(minutes=4))
            t0, klog = SAFE_NOW + timedelta(minutes=5), tmp_root / "kill.json"
            rc_kill, _, _ = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b", kill_log=klog)
            issues = _verify_kill(rc_kill, klog, exp_event="subprocess.Popen", exp_substr="activate-b")
            stg_dir = h.cd_root / "staging"
            if stg_dir.is_dir():
                for child in list(stg_dir.iterdir()):
                    shutil.rmtree(str(child))
            _, p1, _ = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            if _repo_status(p1) != "ROLLED_BACK": issues.append(f"r1={_repo_status(p1)} exp=ROLLED_BACK")
            if (h.runtime_root / "current").resolve().name != v1 or _read_ver(h.runtime_root, "svc_b.ver") != v1: issues.append("not rolled back to v1")
            issues.extend(_check_clean_leftovers(h.cd_root))
            return _row("rollback-needs-source-dir-missing-staging", "砍掉再跑", "退回要用 {source_dir} 但原暫存已不見", not issues, "ok (re-exported & ROLLED_BACK)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _cell_prev_comp_rollback_blocks_second_comp() -> dict:
    with tempfile.TemporaryDirectory(prefix="cd-drill-1slot-") as d:
        tmp_root = Path(d)
        api, srv, h_a, two_svc, _reg_a, v1_a, _cs_a = _setup_v1_harness(tmp_root)
        try:
            # Build second independent repo-b in same registry
            root_b = tmp_root / "repo_b"; root_b.mkdir()
            remote_b = root_b / "remote.git"; work_b = root_b / "work"; rt_b = tmp_root / "runtime" / "svc-b"
            subprocess.check_call(["git", "init", "--bare", "-b", "main", str(remote_b)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            work_b.mkdir()
            subprocess.check_call(["git", "init", "-b", "main", str(work_b)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.check_call(["git", "-C", str(work_b), "config", "user.email", "t@example.com"])
            subprocess.check_call(["git", "-C", str(work_b), "config", "user.name", "t"])
            subprocess.check_call(["git", "-C", str(work_b), "remote", "add", "origin", str(remote_b)])
            def _push_b(files_b: dict, contract_b: dict | None = None, msg: str = "b") -> str:
                for k, v in files_b.items():
                    p = work_b / k; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(v, encoding="utf-8")
                if contract_b is not None:
                    cp = work_b / "deploy" / "cd.json"; cp.parent.mkdir(parents=True, exist_ok=True)
                    cp.write_text(json.dumps(contract_b, indent=2), encoding="utf-8")
                subprocess.check_call(["git", "-C", str(work_b), "add", "-A"])
                subprocess.check_call(["git", "-C", str(work_b), "commit", "-m", msg], stdout=subprocess.DEVNULL)
                subprocess.check_call(["git", "-C", str(work_b), "push", "origin", "main"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                sha_b = subprocess.check_output(["git", "-C", str(work_b), "rev-parse", "HEAD"], text=True).strip()
                with api.lock:
                    api.check_runs_by_sha[sha_b] = [{"id": 200, "name": "ci/test", "status": "completed", "conclusion": "success"}]
                    api.etag_by_sha[sha_b] = '"ok-b"'
                return sha_b
            c_b = {
                "schema": "jcv.cd-contract/v1", "repo": "qw2811569/demo-b", "release_branch": "main",
                "required_checks": ["ci/test"], "blackout_windows": [], "manual_gate_paths": [],
                "components": [{
                    "id": "svc-b", "runtime_root": str(rt_b), "path_filters": ["app/**"], "budget_sec": 120,
                    "lock_files": [], "preflight": [],
                    "prepare_release": [
                        [sys.executable, str(two_svc), "prepare-a", "{source_dir}", "{release_dir}"],
                        [sys.executable, str(two_svc), "prepare-b", "{source_dir}", "{release_dir}"],
                    ],
                    "activate": [
                        [sys.executable, str(two_svc), "activate-a", "{runtime_root}", "{release_dir}", "{current_link}", "{sha}"],
                        [sys.executable, str(two_svc), "activate-b", "{runtime_root}", "{release_dir}", "{current_link}", "{sha}"],
                    ],
                    "healthcheck": [[sys.executable, str(two_svc), "health", "{runtime_root}", "{current_link}", "{sha}"]],
                    "rollback": [
                        [sys.executable, str(two_svc), "rollback-a", "{runtime_root}", "{prev_release_dir}", "{current_link}", "{prev_sha}"],
                        [sys.executable, str(two_svc), "rollback-b", "{runtime_root}", "{current_link}"],
                    ],
                    "natural_acceptance": ["ok"],
                }],
            }
            v1_b = _push_b({"app/ver.txt": "1", "app/activate_mode.txt": "ok", "app/activate_b_mode.txt": "ok", "app/health_mode.txt": "ok", "app/rollback_mode.txt": "ok"}, c_b, "b v1")
            h_a.registry["repos"].append({
                "repo": "qw2811569/demo-b", "display_name": "B", "release_branch": "main",
                "git_url": str(remote_b), "allowed_runtime_roots": [str(rt_b)], "allowed_lock_roots": [str(tmp_root)],
                "enabled": True, "approved_contract_sha256": _file_sha256(work_b / "deploy" / "cd.json"),
            })
            reg_path = _write_registry(h_a)
            _, pb0, _ = _run_child(reg_path, SAFE_NOW + timedelta(minutes=1), root_prefix=tmp_root)
            if not pb0 or pb0["repos"][1]["status"] != "DEPLOYED":
                return _row("prev-comp-rollback-blocks-second-comp", "砍掉再跑", "前一個元件退回後同輪不動第二個", False, f"v1_b setup failed: {pb0}")
            h_a.commit_and_push({"app/ver.txt": "2", "app/health_mode.txt": "fail"}, message="bad a v2")
            v2_b = _push_b({"app/ver.txt": "2"}, msg="b v2")
            rb_before_b = _read_restarts(rt_b)
            _, p1, _ = _run_child(reg_path, SAFE_NOW + timedelta(minutes=5), root_prefix=tmp_root)
            issues = []
            st_a = p1["repos"][0]["status"] if p1 and len(p1.get("repos", [])) >= 2 else "NONE"
            st_b = p1["repos"][1]["status"] if p1 and len(p1.get("repos", [])) >= 2 else "NONE"
            if st_a != "ROLLED_BACK" or st_b != "DEFERRED_SINGLE_COMPONENT_LIMIT": issues.append(f"r1={st_a},{st_b}")
            if (rt_b / "current").resolve().name != v1_b or _read_restarts(rt_b) != rb_before_b: issues.append("repo-b mutated in same tick as repo-a rollback")
            _, p2, _ = _run_child(reg_path, SAFE_NOW + timedelta(minutes=10), root_prefix=tmp_root)
            if p2["repos"][1]["status"] != "DEPLOYED" or (rt_b / "current").resolve().name != v2_b: issues.append(f"r2_b={p2['repos'][1]['status']}")
            return _row("prev-comp-rollback-blocks-second-comp", "砍掉再跑", "前一個元件退回後同輪不動第二個", not issues, "ok (r1=ROLLED_BACK+DEFERRED, r2=DEPLOYED b)" if not issues else "; ".join(issues))
        finally:
            srv.shutdown(); srv.server_close()


def _run_unittest_cell(cell_id: str, scenario: str, test_name: str) -> dict:
    _ensure_internal_tmpdir()
    suite = unittest.defaultTestLoader.loadTestsFromName(f"test_cd_puller.CdPullerUnitTests.{test_name}")
    res = unittest.TestResult(); suite.run(res)
    ok = res.wasSuccessful() and res.testsRun == 1
    errs = res.failures + res.errors
    return _row(cell_id, scenario, f"unittest: {test_name}", ok, f"pass ({test_name})" if ok else (errs[0][1].strip().splitlines()[-1] if errs else "failed"))


def _match_only(cid: str, lbl: str, only: str | None) -> bool:
    return not only or only.lower() in cid.lower() or only.lower() in lbl.lower()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="JO-82 interrupt-and-rerun drill for cd_puller.py")
    parser.add_argument("--json", dest="json_path")
    parser.add_argument("--only")
    parser.add_argument("--_child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--registry", help=argparse.SUPPRESS)
    parser.add_argument("--now", help=argparse.SUPPRESS)
    parser.add_argument("--trace", help=argparse.SUPPRESS)
    parser.add_argument("--kill-at", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--kill-rule", help=argparse.SUPPRESS)
    parser.add_argument("--kill-log", help=argparse.SUPPRESS)
    parser.add_argument("--budget-sec", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--root-prefix", help=argparse.SUPPRESS)
    parser.add_argument("--fail-tx-unlink", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--switch-during-ls-remote", help=argparse.SUPPRESS)
    parser.add_argument("--advance-clock-after-rollback-a", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    _ensure_internal_tmpdir()
    if args._child:
        return _child_main(args)

    t_start = time.monotonic()
    sha256 = _file_sha256(TARGET_PATH)
    print(f"Target: {TARGET_REL} SHA-256={sha256}")
    records, golden = _run_golden_v2_trace()
    sampled = _select_sample_events(records, MAX_SAMPLED_EVENTS)
    print(f"Baseline mutating actions: N={len(records)}; sampled={len(sampled)} indices={[r['index'] for r in sampled]}")

    tasks = []
    for rec in sampled:
        cid, lbl = f"sweep-{rec['index']:03d}", f"#{rec['index']} {rec['event']} {rec['target']}"
        if _match_only(cid, lbl, args.only):
            tasks.append((cid, lambda r=rec: _run_sweep_cell(r, golden)))
    explicit = [
        ("known1a-activate-mid-marker", "activate 甲乙之間(有標記)", lambda: _cell_known1_activate_mid(maintenance_marker=True, expired=False)),
        ("known1a-activate-mid-expired-marker", "activate 甲乙之間(過期標記)", lambda: _cell_known1_activate_mid(maintenance_marker=True, expired=True)),
        ("known1b-activate-mid-no-marker", "activate 甲乙之間(無標記元件)", lambda: _cell_known1_activate_mid(maintenance_marker=False)),
        ("known1c-second-interrupt-blocks", "同一版第二次中斷→封鎖並暫停", _cell_known1c_second_interrupt_blocks),
        ("known1d-manual-symlink-no-evidence", "手動換捷徑(無交易紀錄→不動)", _cell_known1d_manual_symlink),
        ("known1e-activate-mid-new-commit", "activate 甲乙之間後又推 v3", _cell_known1e_new_commit_v3),
        ("known2-rollback-mid", "rollback 甲乙之間", _cell_known2_rollback_mid),
        ("known3-prepare-mid", "prepare_release 途中", lambda: _cell_known3_prepare("prepare-mid", golden)),
        ("known3-prepare-done", "prepare_release 剛做完", lambda: _cell_known3_prepare("prepare-done", golden)),
        ("blackout-recovery-activate", "禁止時段內恢復(activate)", lambda: _cell_blackout_recovery("activate")),
        ("blackout-recovery-rollback", "禁止時段內恢復(rollback)", lambda: _cell_blackout_recovery("rollback")),
        ("notify-before-send", "送通知前(pending已存)", lambda: _cell_notify_kill("notify-before-send", golden)),
        ("notify-after-send", "通知已送、還沒記下來", lambda: _cell_notify_kill("notify-after-send", golden)),
        ("mirror-init-killed", "建 mirror 資料夾後 git init 前", _cell_mirror_init_killed),
        ("manual-switch-stale-tx", "人工換版後舊交易紀錄還在", _cell_manual_switch_stale_tx),
        ("symlink-parent-dir", "父資料夾 staging 是捷徑", _cell_symlink_parent_dir),
        ("two-comps-same-sha", "兩個元件同一個 SHA", _cell_two_comps_same_sha),
        ("rollback-killed-again", "退回途中再被砍", _cell_rollback_killed_again),
        ("v3-red-ci-v2-still-rolls-back", "v3 CI 紅燈時 v2 照樣退回", _cell_v3_red_ci_v2_still_rolls_back),
        ("blackout-starts-mid-step", "時段在退回步驟中間開始", _cell_blackout_starts_mid_step),
        ("tx-unlink-fails-3-rounds", "紀錄刪不掉連跑三輪", _cell_tx_unlink_fails_3_rounds),
        ("manual-switch-during-ls-remote", "查遠端途中人工切到第三版", _cell_manual_switch_during_ls_remote),
        ("readonly-0555-half-release", "半成品是 0555", _cell_readonly_0555_half_release),
        ("rollback-needs-source-dir-missing-staging", "退回要用 {source_dir} 但原暫存已不見", _cell_rollback_needs_source_dir_missing_staging),
        ("prev-comp-rollback-blocks-second-comp", "前一個元件退回後同輪不動第二個", _cell_prev_comp_rollback_blocks_second_comp),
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
                results[cid] = _row(cid, "砍掉再跑", cid, False, f"exception: {type(exc).__name__}: {exc}")
    rows = [results[cid] for cid, _ in tasks] + [_run_unittest_cell(c, s, t) for c, s, t in ut_filtered]
    elapsed = round(time.monotonic() - t_start, 2)
    total, fail = len(rows), sum(1 for r in rows if not r["passed"])
    print("程式 | 哪種情況 | 砍在哪一步 | 過或沒過 | 差在哪")
    print("--- | --- | --- | --- | ---")
    for r in rows:
        print(f"{r['program']} | {r['scenario']} | {r['kill_point']} | {r['status']} | {r['diff']}")
    print("")
    print("Ignored fields: " + ", ".join(IGNORED_FIELDS))
    print(f"Elapsed: {elapsed}s (max_workers={MAX_WORKERS})")
    print(f"RESULT total={total} fail={fail}")
    if args.json_path:
        out_p = Path(args.json_path); out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps({"target": TARGET_REL, "sha256": sha256, "baseline_total_events": len(records), "sampled_indices": [r["index"] for r in sampled], "ignored_fields": IGNORED_FIELDS, "elapsed_sec": elapsed, "rows": rows, "total": total, "fail": fail}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
