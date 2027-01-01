#!/usr/bin/env python3
"""Interrupt-and-rerun drill for macmini/cd-puller/cd_puller.py (JO-82).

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

# 2026-12-12 09:15 TPE (outside daily 22:20-00:20 blackout)
SAFE_NOW = tcp.SAFE_NOW
# 2026-12-12 23:00 TPE (inside daily 22:20-00:20 blackout)
BLACKOUT_NOW = datetime(2026, 12, 12, 15, 0, 0, tzinfo=timezone.utc)
# 2026-12-13 00:25 TPE (after daily 22:20-00:20 blackout)
AFTER_BLACKOUT_NOW = datetime(2026, 12, 12, 16, 25, 0, tzinfo=timezone.utc)

MAX_SAMPLED_EVENTS = 60
MAX_WORKERS = 3
MAX_RECOVERY_ROUNDS = 3

PRIORITY_EVENTS = frozenset({"os.rename", "os.replace", "os.symlink", "subprocess.Popen"})
IGNORED_FIELDS = [
    "at_utc",
    "updated_at_utc",
    "built_at_utc",
    "started_at_utc",
    "expires_at_utc",
    "last_attempt_utc",
    "queued_at_utc",
    "last_tick_utc",
    "paused_at_utc",
    "duration_sec",
    "elapsed_sec",
    "last_receipt (timestamp and random hex suffix in filename)",
    "staging dir random 8-hex suffix",
    "per-run dynamic commit SHAs (v1, v2) and contract SHA-256",
]
_IGNORED_KEY_SET = frozenset({
    "at_utc",
    "updated_at_utc",
    "built_at_utc",
    "started_at_utc",
    "expires_at_utc",
    "last_attempt_utc",
    "queued_at_utc",
    "last_tick_utc",
    "paused_at_utc",
    "duration_sec",
    "elapsed_sec",
})
_RECEIPT_RE = re.compile(r"\d{8}T\d{6}Z-([^/]+)-([0-9a-f]{12}|none)-[0-9a-f]{6}\.json$")
_STAGING_RE = re.compile(r"(/staging/[^/]+-[0-9a-f]{12})-[0-9a-f]{8}(/|$)")


def _ensure_internal_tmpdir() -> str:
    """Use internal-disk system temp dir instead of external /Volumes/... cache paths."""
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
    text = str(val or "")
    if root_str:
        text = text.replace(root_str, "<TMP>")
    text = _STAGING_RE.sub(r"\1-<R>\2", text)
    text = text.replace("\n", " ").replace("\r", " ")
    if len(text) > 72:
        text = text[:69] + "..."
    return text


def _is_write_open_event(args: tuple) -> bool:
    if len(args) < 3:
        return False
    mode = args[1]
    flags = args[2]
    if isinstance(mode, str) and any(ch in mode for ch in "wax+"):
        return True
    if mode is None and isinstance(flags, int):
        write_mask = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        if flags & write_mask:
            return True
    return False


def _is_mutating_event(event: str, args: tuple, ignore_paths: set[str]) -> bool:
    if event == "open":
        if not args:
            return False
        path_s = str(args[0] or "")
        if path_s in ignore_paths:
            return False
        return _is_write_open_event(args)
    if event in ("os.rename", "os.replace", "os.remove", "os.mkdir", "os.symlink", "subprocess.Popen"):
        return True
    if event.startswith("shutil."):
        return True
    return False


def _child_main(args: argparse.Namespace) -> int:
    """Subprocess entry point: install audit hook and run cd_puller.py run."""
    reg_path = Path(args.registry)
    now_str = args.now
    trace_path = Path(args.trace) if args.trace else None
    kill_at = args.kill_at
    kill_rule = args.kill_rule
    root_str = args.root_prefix or ""
    ignore_paths: set[str] = set()
    if trace_path is not None:
        ignore_paths.add(str(trace_path))
        ignore_paths.add(os.path.realpath(str(trace_path)))

    state = {"count": 0, "armed": False, "killed": False, "records": [], "in_hook": False}

    def _kill_group() -> None:
        if state["killed"]:
            return
        state["killed"] = True
        os.killpg(os.getpgrp(), signal.SIGKILL)

    def _audit_hook(event: str, ev_args: tuple) -> None:
        if not state["armed"] or state["in_hook"]:
            return
        if not _is_mutating_event(event, ev_args, ignore_paths):
            return
        state["in_hook"] = True
        try:
            state["count"] += 1
            idx = state["count"]
            target = ev_args[0] if ev_args else ""
            if event == "subprocess.Popen" and len(ev_args) >= 2:
                argv_s = " ".join(str(x) for x in (ev_args[1] or []))
                label = _short_label(argv_s, root_str)
            elif event in ("os.rename", "os.replace", "os.symlink") and len(ev_args) >= 2:
                label = f"{_short_label(ev_args[0], root_str)} -> {_short_label(ev_args[1], root_str)}"
            else:
                label = _short_label(target, root_str)

            if trace_path is not None:
                state["records"].append({"index": idx, "event": event, "target": label})

            if kill_at is not None and idx == kill_at:
                _kill_group()

            if kill_rule == "between-activate-a-b":
                if event == "subprocess.Popen" and len(ev_args) >= 2:
                    argv_seq = [str(x) for x in (ev_args[1] or [])]
                    if any(x.endswith("two_svc.py") for x in argv_seq) and "activate-b" in argv_seq:
                        _kill_group()
            elif kill_rule == "between-rollback-a-b":
                if event == "subprocess.Popen" and len(ev_args) >= 2:
                    argv_seq = [str(x) for x in (ev_args[1] or [])]
                    if any(x.endswith("two_svc.py") for x in argv_seq) and "rollback-b" in argv_seq:
                        _kill_group()
            elif kill_rule == "prepare-mid":
                if event == "subprocess.Popen" and len(ev_args) >= 2:
                    argv_seq = [str(x) for x in (ev_args[1] or [])]
                    if any(x.endswith("two_svc.py") for x in argv_seq) and "prepare-b" in argv_seq:
                        _kill_group()
            elif kill_rule == "prepare-done":
                if event == "open" and _is_write_open_event(ev_args):
                    p = str(ev_args[0] or "").replace("\\", "/")
                    if "/maintenance/" in p and "svc-main.json" in p:
                        _kill_group()
                elif event == "subprocess.Popen" and len(ev_args) >= 2:
                    argv_seq = [str(x) for x in (ev_args[1] or [])]
                    if any(x.endswith("two_svc.py") for x in argv_seq) and "activate-a" in argv_seq:
                        _kill_group()
            elif kill_rule == "mirror-init-mid":
                if event == "subprocess.Popen" and len(ev_args) >= 2:
                    argv_seq = [str(x) for x in (ev_args[1] or [])]
                    if "git" in argv_seq[0] and "init" in argv_seq and "--bare" in argv_seq:
                        _kill_group()
        finally:
            state["in_hook"] = False

    if kill_rule == "notify-before-send":
        orig_dispatch = cd.dispatch_telegram

        def _kill_before_tg(tg_cfg, text):
            del tg_cfg, text
            _kill_group()
            return orig_dispatch({}, "")

        cd.dispatch_telegram = _kill_before_tg
    elif kill_rule == "notify-after-send":
        orig_dispatch = cd.dispatch_telegram

        def _kill_after_tg(tg_cfg, text):
            ok, status = orig_dispatch(tg_cfg, text)
            if ok:
                _kill_group()
            return ok, status

        cd.dispatch_telegram = _kill_after_tg

    sys.addaudithook(_audit_hook)
    state["armed"] = True
    try:
        rc = cd.main(["run", "--registry", str(reg_path), "--now", now_str])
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
        "    os.symlink(str(target), str(tmp))\n"
        "    os.replace(str(tmp), str(link))\n"
        "def log_restart(rt: Path, line: str) -> None:\n"
        "    logp = rt / 'restarts.log'\n"
        "    with logp.open('a', encoding='utf-8') as f:\n"
        "        f.write(line + '\\n')\n"
        "def read_mode(rel_dir: Path, name: str) -> str:\n"
        "    p = rel_dir / 'app' / name\n"
        "    return p.read_text(encoding='utf-8').strip() if p.exists() else 'ok'\n"
        "if cmd == 'prepare-a':\n"
        "    src, rel = Path(sys.argv[2]), Path(sys.argv[3])\n"
        "    (rel / 'app').mkdir(parents=True, exist_ok=True)\n"
        "    shutil.copy2(src / 'app' / 'ver.txt', rel / 'app' / 'ver.txt')\n"
        "elif cmd == 'prepare-b':\n"
        "    src, rel = Path(sys.argv[2]), Path(sys.argv[3])\n"
        "    app_dst = rel / 'app'\n"
        "    app_dst.mkdir(parents=True, exist_ok=True)\n"
        "    for item in (src / 'app').iterdir():\n"
        "        if item.name == 'ver.txt': continue\n"
        "        dst = app_dst / item.name\n"
        "        if item.is_dir(): shutil.copytree(item, dst, dirs_exist_ok=True)\n"
        "        else: shutil.copy2(item, dst)\n"
        "    if (src / 'other').exists():\n"
        "        shutil.copytree(src / 'other', rel / 'other', dirs_exist_ok=True)\n"
        "elif cmd == 'activate-a':\n"
        "    rt, rel, link, sha = Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), sys.argv[5]\n"
        "    if read_mode(rel, 'activate_mode.txt') != 'ok':\n"
        "        print('activate_a failed', file=sys.stderr); sys.exit(1)\n"
        "    atomic_link(rel, link)\n"
        "    (rt / 'svc_a.ver').write_text(sha + '\\n', encoding='utf-8')\n"
        "    log_restart(rt, f'activate-a {sha}')\n"
        "elif cmd == 'activate-b':\n"
        "    rt, rel, link, sha = Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), sys.argv[5]\n"
        "    if read_mode(rel, 'activate_b_mode.txt') != 'ok':\n"
        "        print('activate_b failed', file=sys.stderr); sys.exit(1)\n"
        "    resolved_sha = link.resolve().name if link.exists() else ''\n"
        "    (rt / 'svc_b.ver').write_text(resolved_sha + '\\n', encoding='utf-8')\n"
        "    log_restart(rt, f'activate-b {resolved_sha}')\n"
        "elif cmd == 'rollback-a':\n"
        "    rt, prev_rel, link, prev_sha = Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), sys.argv[5]\n"
        "    if read_mode(prev_rel, 'rollback_mode.txt') != 'ok':\n"
        "        print('rollback_a failed', file=sys.stderr); sys.exit(1)\n"
        "    atomic_link(prev_rel, link)\n"
        "    (rt / 'svc_a.ver').write_text(prev_sha + '\\n', encoding='utf-8')\n"
        "    log_restart(rt, f'rollback-a {prev_sha}')\n"
        "elif cmd == 'rollback-b':\n"
        "    rt, link = Path(sys.argv[2]), Path(sys.argv[3])\n"
        "    resolved_sha = link.resolve().name if link.exists() else ''\n"
        "    (rt / 'svc_b.ver').write_text(resolved_sha + '\\n', encoding='utf-8')\n"
        "    log_restart(rt, f'rollback-b {resolved_sha}')\n"
        "elif cmd == 'health':\n"
        "    rt, link, sha = Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]\n"
        "    if not link.is_symlink() or not link.exists():\n"
        "        print('missing current link', file=sys.stderr); sys.exit(1)\n"
        "    resolved = link.resolve()\n"
        "    if resolved.name != sha:\n"
        "        print(f'current={resolved.name} expected={sha}', file=sys.stderr); sys.exit(1)\n"
        "    if read_mode(resolved, 'health_mode.txt') != 'ok':\n"
        "        print('health_mode failed', file=sys.stderr); sys.exit(1)\n"
        "    va = (rt / 'svc_a.ver').read_text(encoding='utf-8').strip() if (rt / 'svc_a.ver').exists() else ''\n"
        "    vb = (rt / 'svc_b.ver').read_text(encoding='utf-8').strip() if (rt / 'svc_b.ver').exists() else ''\n"
        "    if va != sha or vb != sha:\n"
        "        print(f'svc mismatch a={va[:12]} b={vb[:12]} exp={sha[:12]}', file=sys.stderr); sys.exit(1)\n"
        "else:\n"
        "    sys.exit(2)\n"
    )


def _two_svc_contract(
    h: tcp.CdHarness,
    two_svc_path: Path,
    *,
    maintenance_marker: bool = True,
    two_step_prepare: bool = False,
) -> dict:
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
    comp["healthcheck"] = [
        [sys.executable, str(two_svc_path), "health", "{runtime_root}", "{current_link}", "{sha}"],
    ]
    comp["rollback"] = [
        [sys.executable, str(two_svc_path), "rollback-a", "{runtime_root}", "{prev_release_dir}", "{current_link}", "{prev_sha}"],
        [sys.executable, str(two_svc_path), "rollback-b", "{runtime_root}", "{current_link}"],
    ]
    if not maintenance_marker:
        comp["maintenance_marker"] = False
    return contract


def _write_registry(h: tcp.CdHarness, display_name: str = "看板") -> Path:
    h.registry["repos"][0]["display_name"] = display_name
    reg_path = h.root / "registry.json"
    reg_path.write_text(json.dumps(h.registry, ensure_ascii=False, indent=2), encoding="utf-8")
    return reg_path


def _run_child(
    reg_path: Path,
    now_dt: datetime,
    *,
    root_prefix: Path,
    trace_path: Path | None = None,
    kill_at: int | None = None,
    kill_rule: str | None = None,
) -> tuple[int, dict | None, str]:
    cmd = [
        sys.executable,
        "-I",
        "-B",
        str(Path(__file__).resolve()),
        "--_child",
        "--registry",
        str(reg_path),
        "--now",
        _format_iso(now_dt),
        "--root-prefix",
        str(root_prefix),
    ]
    if trace_path is not None:
        cmd.extend(["--trace", str(trace_path)])
    if kill_at is not None:
        cmd.extend(["--kill-at", str(kill_at)])
    if kill_rule is not None:
        cmd.extend(["--kill-rule", kill_rule])
    env = dict(os.environ)
    cur_tmp = env.get("TMPDIR", "")
    if not cur_tmp or cur_tmp.startswith("/Volumes/"):
        env["TMPDIR"] = "/tmp"
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,
        env=env,
    )
    out, err = proc.communicate(timeout=45)
    parsed: dict | None = None
    if out.strip():
        try:
            parsed = json.loads(out.strip().splitlines()[-1])
        except ValueError:
            parsed = None
    return proc.returncode, parsed, err.strip()


def _normalize_str(
    s: str,
    root_str: str,
    *,
    v1: str = "",
    v2: str = "",
    contract_sha256: str = "",
) -> str:
    out = s.replace(root_str, "<TMP>") if root_str else s
    out = _RECEIPT_RE.sub(r"<STAMP>-\1-<SHA12>-<R>.json", out)
    out = _STAGING_RE.sub(r"\1-<R>\2", out)
    if contract_sha256:
        out = out.replace(contract_sha256, "<CONTRACT_SHA256>")
    if v1:
        out = out.replace(v1, "<V1>")
        out = out.replace(v1[:12], "<V1_12>")
    if v2:
        out = out.replace(v2, "<V2>")
        out = out.replace(v2[:12], "<V2_12>")
    return out


def _normalize_obj(
    obj: object,
    root_str: str,
    *,
    v1: str = "",
    v2: str = "",
    contract_sha256: str = "",
) -> object:
    if isinstance(obj, dict):
        out = {}
        for k, v in sorted(obj.items()):
            if k in _IGNORED_KEY_SET:
                continue
            nk = (
                _normalize_str(k, root_str, v1=v1, v2=v2, contract_sha256=contract_sha256)
                if isinstance(k, str)
                else k
            )
            out[nk] = _normalize_obj(
                v, root_str, v1=v1, v2=v2, contract_sha256=contract_sha256
            )
        return out
    if isinstance(obj, list):
        return [
            _normalize_obj(item, root_str, v1=v1, v2=v2, contract_sha256=contract_sha256)
            for item in obj
        ]
    if isinstance(obj, str):
        return _normalize_str(obj, root_str, v1=v1, v2=v2, contract_sha256=contract_sha256)
    return obj


def _diff_json(expected: object, actual: object, prefix: str = "") -> list[str]:
    diffs: list[str] = []
    if type(expected) is not type(actual):
        return [f"{prefix or '$'}: type {type(actual).__name__} != {type(expected).__name__} ({actual!r} vs {expected!r})"]
    if isinstance(expected, dict):
        ek = set(expected.keys())
        ak = set(actual.keys())
        for k in sorted(ek - ak):
            diffs.append(f"{prefix}.{k}: missing")
        for k in sorted(ak - ek):
            diffs.append(f"{prefix}.{k}: extra={actual[k]!r}")
        for k in sorted(ek & ak):
            diffs.extend(_diff_json(expected[k], actual[k], f"{prefix}.{k}"))
    elif isinstance(expected, list):
        if len(expected) != len(actual):
            diffs.append(f"{prefix}: len {len(actual)} != {len(expected)}")
        else:
            for idx, (e_item, a_item) in enumerate(zip(expected, actual)):
                diffs.extend(_diff_json(e_item, a_item, f"{prefix}[{idx}]"))
    elif expected != actual:
        diffs.append(f"{prefix}: {actual!r} != {expected!r}")
    return diffs


def _read_ver(rt: Path, name: str) -> str:
    p = rt / name
    return p.read_text(encoding="utf-8").strip() if p.exists() else ""


def _read_restarts(rt: Path) -> list[str]:
    p = rt / "restarts.log"
    if not p.exists():
        return []
    return [line.strip() for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def _check_lock_acquirable(cd_root: Path) -> bool:
    lock_path = cd_root / "cd.lock"
    if not lock_path.exists():
        return True
    fd = os.open(str(lock_path), os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    finally:
        os.close(fd)


def _check_clean_leftovers(cd_root: Path, comp_id: str = "svc-main") -> list[str]:
    issues: list[str] = []
    marker = cd_root / "maintenance" / f"{comp_id}.json"
    if marker.exists() or marker.is_symlink():
        issues.append(f"maintenance marker left: {marker.name}")
    staging_dir = cd_root / "staging"
    if staging_dir.is_dir():
        left = sorted(p.name for p in staging_dir.iterdir())
        if left:
            issues.append(f"staging left: {','.join(left[:3])}")
    if not _check_lock_acquirable(cd_root):
        issues.append("cd.lock stuck")
    return issues


def _latest_receipt(cd_root: Path, comp_id: str = "svc-main") -> dict | None:
    st_path = cd_root / "state.json"
    if st_path.exists():
        try:
            st = json.loads(st_path.read_text(encoding="utf-8"))
            lp = st.get("components", {}).get(comp_id, {}).get("last_receipt")
            if isinstance(lp, str) and Path(lp).is_file():
                return json.loads(Path(lp).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    rdir = cd_root / "receipts"
    if not rdir.is_dir():
        return None
    files = sorted(
        (p for p in rdir.iterdir() if p.suffix == ".json" and p.name != "state-save-alert.json"),
        key=lambda p: p.stat().st_mtime,
    )
    if not files:
        return None
    try:
        return json.loads(files[-1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _all_receipt_outcomes(cd_root: Path) -> list[str]:
    rdir = cd_root / "receipts"
    if not rdir.is_dir():
        return []
    out: list[str] = []
    for p in sorted(rdir.iterdir()):
        if p.suffix != ".json" or p.name == "state-save-alert.json":
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            out.append(str(doc.get("outcome") or ""))
        except (OSError, ValueError):
            continue
    return out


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
    priority_ids = {r["index"] for r in priority}
    if len(priority) >= max_points:
        return sorted(priority, key=lambda r: r["index"])
    others = [r for r in records if r["index"] not in priority_ids]
    need = max_points - len(priority)
    if need <= 0 or not others:
        return priority
    if need >= len(others):
        return sorted(priority + others, key=lambda r: r["index"])
    step = len(others) / float(need)
    picked_others = [others[int(i * step)] for i in range(need)]
    merged = sorted(priority + picked_others, key=lambda r: r["index"])
    return merged


def _setup_v1_harness(
    tmp_root: Path,
    *,
    maintenance_marker: bool = True,
    two_step_prepare: bool = False,
) -> tuple[tcp.FakeApiState, object, tcp.CdHarness, Path, Path, str, str]:
    api = tcp.FakeApiState()
    srv, port = tcp.start_fake_server(api)
    h = tcp.CdHarness(tmp_root, api, port)
    two_svc = tmp_root / "two_svc.py"
    two_svc.write_text(_two_svc_script_source(), encoding="utf-8")
    reg_path = _write_registry(h)
    contract = _two_svc_contract(
        h,
        two_svc,
        maintenance_marker=maintenance_marker,
        two_step_prepare=two_step_prepare,
    )
    v1 = h.commit_and_push(
        {
            "app/ver.txt": "1",
            "app/activate_mode.txt": "ok",
            "app/activate_b_mode.txt": "ok",
            "app/health_mode.txt": "ok",
            "app/rollback_mode.txt": "ok",
        },
        contract=contract,
        message="feat: v1",
    )
    contract_sha256 = _file_sha256(h.work / "deploy" / "cd.json")
    rc, parsed, err = _run_child(reg_path, SAFE_NOW, root_prefix=tmp_root)
    if rc != 0 or _repo_status(parsed) != "DEPLOYED":
        srv.shutdown()
        srv.server_close()
        raise RuntimeError(f"v1 setup failed: rc={rc} status={_repo_status(parsed)} err={err}")
    api.telegram_calls.clear()
    return api, srv, h, two_svc, reg_path, v1, contract_sha256


def _row(
    cell_id: str,
    scenario: str,
    kill_point: str,
    passed: bool,
    diff: str,
    *,
    rounds: int | None = None,
) -> dict:
    return {
        "id": cell_id,
        "program": TARGET_REL,
        "scenario": scenario,
        "kill_point": kill_point,
        "status": "過" if passed else "沒過",
        "passed": passed,
        "diff": diff,
        "rounds": rounds,
    }


def _run_golden_v2_trace() -> tuple[list[dict], dict]:
    with tempfile.TemporaryDirectory(prefix="cd-drill-golden-") as d:
        tmp_root = Path(d)
        api, srv, h, _two_svc, reg_path, v1, contract_sha256 = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            trace_path = tmp_root / "trace.json"
            rc, parsed, err = _run_child(
                reg_path,
                SAFE_NOW + timedelta(minutes=5),
                root_prefix=tmp_root,
                trace_path=trace_path,
            )
            if rc != 0 or _repo_status(parsed) != "DEPLOYED":
                raise RuntimeError(f"golden v2 failed: rc={rc} status={_repo_status(parsed)} err={err}")
            records = json.loads(trace_path.read_text(encoding="utf-8"))
            st = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
            golden = {
                "v1": v1,
                "v2": v2,
                "contract_sha256": contract_sha256,
                "state_norm": _normalize_obj(
                    st, str(tmp_root), v1=v1, v2=v2, contract_sha256=contract_sha256
                ),
                "telegram_count": len(api.telegram_calls),
            }
            return records, golden
        finally:
            srv.shutdown()
            srv.server_close()


def _check_deploy_invariants(
    h: tcp.CdHarness,
    api: tcp.FakeApiState,
    tmp_root: Path,
    golden: dict,
    expected_sha: str,
    *,
    v1_sha: str = "",
    contract_sha256: str = "",
    check_golden_state: bool = True,
) -> list[str]:
    issues: list[str] = []
    cur = h.runtime_root / "current"
    if not cur.is_symlink() or not cur.exists() or cur.resolve().name != expected_sha:
        got = cur.resolve().name if cur.exists() else "missing"
        issues.append(f"current={got[:12]} exp={expected_sha[:12]}")
    va = _read_ver(h.runtime_root, "svc_a.ver")
    vb = _read_ver(h.runtime_root, "svc_b.ver")
    if va != expected_sha:
        issues.append(f"svc_a={va[:12]} exp={expected_sha[:12]}")
    if vb != expected_sha:
        issues.append(f"svc_b={vb[:12]} exp={expected_sha[:12]}")
    issues.extend(_check_clean_leftovers(h.cd_root))

    st = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
    if check_golden_state:
        st_norm = _normalize_obj(
            st, str(tmp_root), v1=v1_sha, v2=expected_sha, contract_sha256=contract_sha256
        )
        st_diffs = _diff_json(golden["state_norm"], st_norm)
        if st_diffs:
            issues.append("state diff: " + "; ".join(st_diffs[:3]))
    else:
        comp_st = st.get("components", {}).get("svc-main", {})
        if comp_st.get("current_sha") != expected_sha:
            issues.append(f"state.current_sha={str(comp_st.get('current_sha'))[:12]}")
        if comp_st.get("paused"):
            issues.append("component paused")
        if expected_sha in st.get("repos", {}).get("qw2811569/demo", {}).get("blocked_shas", {}):
            issues.append("target sha blocked")

    rcpt = _latest_receipt(h.cd_root)
    if not rcpt or rcpt.get("outcome") not in ("DEPLOYED", "RECONCILED"):
        issues.append(f"receipt={rcpt.get('outcome') if rcpt else 'none'}")

    tg_n = len(api.telegram_calls)
    if tg_n == 0:
        issues.append("漏送通知 (0)")
    elif tg_n > 1:
        issues.append(f"重複 {tg_n - 1} 則")
    return issues


def _run_sweep_cell(rec: dict, golden: dict) -> dict:
    k = rec["index"]
    cell_id = f"sweep-{k:03d}"
    kill_label = f"#{k} {rec['event']} {rec['target']}"
    with tempfile.TemporaryDirectory(prefix=f"cd-drill-s{k}-") as d:
        tmp_root = Path(d)
        api, srv, h, _two_svc, reg_path, v1, contract_sha256 = _setup_v1_harness(tmp_root)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0 = SAFE_NOW + timedelta(minutes=5)
            rc_kill, _p_kill, _e_kill = _run_child(
                reg_path, t0, root_prefix=tmp_root, kill_at=k
            )
            if rc_kill >= 0:
                return _row(cell_id, "砍掉再跑", kill_label, False, f"process not killed (rc={rc_kill})")

            mid_issues: list[str] = []
            st_mid = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
            comp_mid = st_mid.get("components", {}).get("svc-main", {})
            cur = h.runtime_root / "current"
            cur_sha = cur.resolve().name if (cur.is_symlink() and cur.exists()) else ""
            va_mid = _read_ver(h.runtime_root, "svc_a.ver")
            vb_mid = _read_ver(h.runtime_root, "svc_b.ver")
            services_done = (cur_sha == v2 and va_mid == v2 and vb_mid == v2)
            if comp_mid.get("current_sha") == v2 and not services_done:
                mid_issues.append("unfinished v2 marked current_sha")

            rounds = 0
            last_status = ""
            for r_idx in range(1, MAX_RECOVERY_ROUNDS + 1):
                rounds = r_idx
                _rc, parsed, _err = _run_child(
                    reg_path, t0 + timedelta(minutes=5 * r_idx), root_prefix=tmp_root
                )
                last_status = _repo_status(parsed)
                if last_status in ("DEPLOYED", "RECONCILED", "NO_CHANGE"):
                    break

            issues = mid_issues + _check_deploy_invariants(
                h, api, tmp_root, golden, v2, v1_sha=v1, contract_sha256=contract_sha256
            )
            if last_status not in ("DEPLOYED", "RECONCILED", "NO_CHANGE"):
                issues.insert(0, f"final_status={last_status}")
            if v2 in st_mid.get("repos", {}).get("qw2811569/demo", {}).get("blocked_shas", {}):
                issues.append("v2 blocked mid-crash")

            diff_msg = f"ok ({rounds} round)" if not issues else f"({rounds}r) " + "; ".join(issues)
            return _row(cell_id, "砍掉再跑", kill_label, len(issues) == 0, diff_msg, rounds=rounds)
        finally:
            srv.shutdown()
            srv.server_close()


def _cell_known1a_activate_mid_marker(*, expired: bool = False) -> dict:
    cell_id = "known1a-activate-mid-expired-marker" if expired else "known1a-activate-mid-marker"
    label = "activate 甲乙之間(過期標記)" if expired else "activate 甲乙之間(有標記)"
    with tempfile.TemporaryDirectory(prefix="cd-drill-k1a-") as d:
        tmp_root = Path(d)
        api, srv, h, _two_svc, reg_path, v1, _cs = _setup_v1_harness(tmp_root, maintenance_marker=True)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0 = SAFE_NOW + timedelta(minutes=5)
            rc_kill, _p, _e = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b")
            if rc_kill >= 0:
                return _row(cell_id, "砍掉再跑", label, False, f"not killed (rc={rc_kill})")
            cur = h.runtime_root / "current"
            assert cur.resolve().name == v2
            assert _read_ver(h.runtime_root, "svc_a.ver") == v2
            assert _read_ver(h.runtime_root, "svc_b.ver") == v1
            marker = h.cd_root / "maintenance" / "svc-main.json"
            assert marker.exists()
            st_mid = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
            mid_issues: list[str] = []
            if st_mid["components"]["svc-main"].get("current_sha") == v2:
                mid_issues.append("unfinished v2 marked current_sha")

            dt_next = t0 + timedelta(minutes=10 if expired else 2)
            _rc1, p1, _e1 = _run_child(reg_path, dt_next, root_prefix=tmp_root)
            st1 = _repo_status(p1)
            issues = list(mid_issues)
            if st1 != "RECONCILED":
                issues.append(f"r1={st1} exp=RECONCILED")
            issues.extend(_check_deploy_invariants(h, api, tmp_root, {}, v2, check_golden_state=False))
            _rc2, p2, _e2 = _run_child(reg_path, dt_next + timedelta(minutes=5), root_prefix=tmp_root)
            st2 = _repo_status(p2)
            if st2 != "NO_CHANGE":
                issues.append(f"r2={st2} exp=NO_CHANGE")
            return _row(cell_id, "砍掉再跑", label, not issues, "ok (1 round, RECONCILED)" if not issues else "; ".join(issues), rounds=1)
        finally:
            srv.shutdown()
            srv.server_close()


def _cell_known1b_activate_mid_no_marker() -> dict:
    cell_id = "known1b-activate-mid-no-marker"
    label = "activate 甲乙之間(無標記元件)"
    with tempfile.TemporaryDirectory(prefix="cd-drill-k1b-") as d:
        tmp_root = Path(d)
        api, srv, h, _two_svc, reg_path, v1, _cs = _setup_v1_harness(tmp_root, maintenance_marker=False)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0 = SAFE_NOW + timedelta(minutes=5)
            rc_kill, _p, _e = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b")
            if rc_kill >= 0:
                return _row(cell_id, "砍掉再跑", label, False, f"not killed (rc={rc_kill})")
            assert (h.runtime_root / "current").resolve().name == v2
            assert _read_ver(h.runtime_root, "svc_a.ver") == v2
            assert _read_ver(h.runtime_root, "svc_b.ver") == v1
            assert not (h.cd_root / "maintenance" / "svc-main.json").exists()

            _rc1, p1, _e1 = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            st1 = _repo_status(p1)
            issues: list[str] = []
            if st1 != "RECONCILED":
                issues.append(f"r1={st1} exp=RECONCILED")
            issues.extend(_check_deploy_invariants(h, api, tmp_root, {}, v2, check_golden_state=False))
            return _row(cell_id, "砍掉再跑", label, not issues, "ok (1 round, RECONCILED)" if not issues else "; ".join(issues), rounds=1)
        finally:
            srv.shutdown()
            srv.server_close()


def _cell_known1c_activate_mid_retry_fails() -> dict:
    cell_id = "known1c-activate-mid-retry-fails"
    label = "activate 甲乙之間(重做仍失敗→退回)"
    with tempfile.TemporaryDirectory(prefix="cd-drill-k1c-") as d:
        tmp_root = Path(d)
        api, srv, h, _two_svc, reg_path, v1, _cs = _setup_v1_harness(tmp_root, maintenance_marker=True)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0 = SAFE_NOW + timedelta(minutes=5)
            rc_kill, _p, _e = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b")
            if rc_kill >= 0:
                return _row(cell_id, "砍掉再跑", label, False, f"not killed (rc={rc_kill})")
            # Break svc_b on v2 so re-activate fails and must roll back to v1
            (h.runtime_root / "releases" / v2 / "app" / "activate_b_mode.txt").write_text("fail", encoding="utf-8")
            restarts_before = len(_read_restarts(h.runtime_root))
            _rc1, p1, _e1 = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            st1 = _repo_status(p1)
            restarts_after_r1 = len(_read_restarts(h.runtime_root))
            _rc2, p2, _e2 = _run_child(reg_path, t0 + timedelta(minutes=10), root_prefix=tmp_root)
            st2 = _repo_status(p2)
            restarts_after_r2 = len(_read_restarts(h.runtime_root))

            issues: list[str] = []
            if st1 != "ROLLED_BACK":
                issues.append(f"r1={st1} exp=ROLLED_BACK")
            if st2 != "BLOCKED_SHA":
                issues.append(f"r2={st2} exp=BLOCKED_SHA")
            if (h.runtime_root / "current").resolve().name != v1:
                issues.append("current != v1")
            if _read_ver(h.runtime_root, "svc_a.ver") != v1 or _read_ver(h.runtime_root, "svc_b.ver") != v1:
                issues.append(f"svcs not v1: a={_read_ver(h.runtime_root, 'svc_a.ver')[:8]} b={_read_ver(h.runtime_root, 'svc_b.ver')[:8]}")
            if restarts_after_r2 != restarts_after_r1:
                issues.append(f"r2 restarted again ({restarts_after_r1}->{restarts_after_r2})")
            if restarts_after_r1 - restarts_before > 4:
                issues.append(f"too many restarts ({restarts_after_r1 - restarts_before})")
            st = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
            if v2 not in st.get("repos", {}).get("qw2811569/demo", {}).get("blocked_shas", {}):
                issues.append("v2 not blocked")
            issues.extend(_check_clean_leftovers(h.cd_root))
            if len(api.telegram_calls) != 1:
                issues.append(f"tg_count={len(api.telegram_calls)} exp=1")
            return _row(cell_id, "砍掉再跑", label, not issues, "ok (1 round, ROLLED_BACK)" if not issues else "; ".join(issues), rounds=1)
        finally:
            srv.shutdown()
            srv.server_close()


def _cell_known1d_manual_symlink_no_evidence() -> dict:
    cell_id = "known1d-manual-symlink-no-evidence"
    label = "手動換捷徑(無證據→不動)"
    with tempfile.TemporaryDirectory(prefix="cd-drill-k1d-") as d:
        tmp_root = Path(d)
        api, srv, h, _two_svc, reg_path, v1, _cs = _setup_v1_harness(tmp_root, maintenance_marker=True)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            v2_dir = h.runtime_root / "releases" / v2
            shutil.copytree(h.runtime_root / "releases" / v1, v2_dir)
            cd.atomic_symlink(v2_dir, h.runtime_root / "current")
            # No marker, no active_attempt; svc_a and svc_b remain at v1
            restarts_before = _read_restarts(h.runtime_root)
            t0 = SAFE_NOW + timedelta(minutes=5)
            _rc1, p1, _e1 = _run_child(reg_path, t0, root_prefix=tmp_root)
            _rc2, p2, _e2 = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            issues: list[str] = []
            if _repo_status(p1) != "STATE_MISMATCH":
                issues.append(f"r1={_repo_status(p1)} exp=STATE_MISMATCH")
            if _repo_status(p2) != "STATE_MISMATCH":
                issues.append(f"r2={_repo_status(p2)} exp=STATE_MISMATCH")
            if _read_restarts(h.runtime_root) != restarts_before:
                issues.append("unexpected restart without evidence")
            if _read_ver(h.runtime_root, "svc_a.ver") != v1 or _read_ver(h.runtime_root, "svc_b.ver") != v1:
                issues.append("services mutated")
            if len(api.telegram_calls) != 1:
                issues.append(f"tg_count={len(api.telegram_calls)} exp=1")
            return _row(cell_id, "砍掉再跑", label, not issues, "ok (STATE_MISMATCH, 0 restarts)" if not issues else "; ".join(issues), rounds=1)
        finally:
            srv.shutdown()
            srv.server_close()


def _cell_known1e_activate_mid_new_commit() -> dict:
    cell_id = "known1e-activate-mid-new-commit"
    label = "activate 甲乙之間後又推 v3"
    with tempfile.TemporaryDirectory(prefix="cd-drill-k1e-") as d:
        tmp_root = Path(d)
        api, srv, h, _two_svc, reg_path, v1, _cs = _setup_v1_harness(tmp_root, maintenance_marker=True)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0 = SAFE_NOW + timedelta(minutes=5)
            rc_kill, _p, _e = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-activate-a-b")
            if rc_kill >= 0:
                return _row(cell_id, "砍掉再跑", label, False, f"not killed (rc={rc_kill})")
            v3 = h.commit_and_push({"app/ver.txt": "3"}, message="feat: v3")
            statuses: list[str] = []
            for r_idx in range(1, MAX_RECOVERY_ROUNDS + 1):
                _rc, p, _e = _run_child(reg_path, t0 + timedelta(minutes=5 * r_idx), root_prefix=tmp_root)
                statuses.append(_repo_status(p))
                if statuses[-1] == "DEPLOYED" and (h.runtime_root / "current").resolve().name == v3:
                    break
            issues: list[str] = []
            if (h.runtime_root / "current").resolve().name != v3:
                issues.append(f"current!={v3[:12]} statuses={statuses}")
            if _read_ver(h.runtime_root, "svc_a.ver") != v3 or _read_ver(h.runtime_root, "svc_b.ver") != v3:
                issues.append("services not at v3")
            issues.extend(_check_clean_leftovers(h.cd_root))
            st = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
            if st["components"]["svc-main"].get("current_sha") != v3:
                issues.append("state.current_sha != v3")
            if v2 in st["repos"]["qw2811569/demo"].get("blocked_shas", {}):
                issues.append("v2 wrongly blocked")
            return _row(cell_id, "砍掉再跑", label, not issues, f"ok ({statuses})" if not issues else "; ".join(issues), rounds=len(statuses))
        finally:
            srv.shutdown()
            srv.server_close()


def _cell_known2_rollback_mid() -> dict:
    cell_id = "known2-rollback-mid"
    label = "rollback 甲乙之間"
    with tempfile.TemporaryDirectory(prefix="cd-drill-k2-") as d:
        tmp_root = Path(d)
        api, srv, h, _two_svc, reg_path, v1, _cs = _setup_v1_harness(tmp_root, maintenance_marker=True)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2", "app/health_mode.txt": "fail"}, message="feat: bad v2")
            t0 = SAFE_NOW + timedelta(minutes=5)
            rc_kill, _p, _e = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule="between-rollback-a-b")
            if rc_kill >= 0:
                return _row(cell_id, "砍掉再跑", label, False, f"not killed (rc={rc_kill})")
            assert (h.runtime_root / "current").resolve().name == v1
            assert _read_ver(h.runtime_root, "svc_a.ver") == v1
            assert _read_ver(h.runtime_root, "svc_b.ver") == v2

            _rc1, p1, _e1 = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            st1 = _repo_status(p1)
            issues: list[str] = []
            if st1 != "ROLLED_BACK":
                issues.append(f"r1={st1} exp=ROLLED_BACK")
            if (h.runtime_root / "current").resolve().name != v1:
                issues.append("current != v1")
            if _read_ver(h.runtime_root, "svc_a.ver") != v1 or _read_ver(h.runtime_root, "svc_b.ver") != v1:
                issues.append(f"svcs not v1: a={_read_ver(h.runtime_root, 'svc_a.ver')[:8]} b={_read_ver(h.runtime_root, 'svc_b.ver')[:8]}")
            issues.extend(_check_clean_leftovers(h.cd_root))
            st = json.loads((h.cd_root / "state.json").read_text(encoding="utf-8"))
            if v2 not in st.get("repos", {}).get("qw2811569/demo", {}).get("blocked_shas", {}):
                issues.append("v2 not blocked")
            if len(api.telegram_calls) != 1:
                issues.append(f"tg_count={len(api.telegram_calls)} exp=1")
            _rc2, p2, _e2 = _run_child(reg_path, t0 + timedelta(minutes=10), root_prefix=tmp_root)
            if _repo_status(p2) != "BLOCKED_SHA":
                issues.append(f"r2={_repo_status(p2)} exp=BLOCKED_SHA")
            return _row(cell_id, "砍掉再跑", label, not issues, "ok (1 round, ROLLED_BACK)" if not issues else "; ".join(issues), rounds=1)
        finally:
            srv.shutdown()
            srv.server_close()


def _cell_known3_prepare(kind: str, golden: dict) -> dict:
    cell_id = f"known3-{kind}"
    label = "prepare_release 途中" if kind == "prepare-mid" else "prepare_release 剛做完"
    is_two_step = (kind == "prepare-mid")
    with tempfile.TemporaryDirectory(prefix="cd-drill-k3-") as d:
        tmp_root = Path(d)
        api, srv, h, _two_svc, reg_path, v1, contract_sha256 = _setup_v1_harness(
            tmp_root,
            maintenance_marker=True,
            two_step_prepare=is_two_step,
        )
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0 = SAFE_NOW + timedelta(minutes=5)
            rc_kill, _p, _e = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule=kind)
            if rc_kill >= 0:
                return _row(cell_id, "砍掉再跑", label, False, f"not killed (rc={rc_kill})")
            assert (h.runtime_root / "releases" / v2).exists(), "expected leftover release dir"
            assert list((h.cd_root / "staging").iterdir()), "expected leftover staging dir"

            _rc1, p1, _e1 = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            st1 = _repo_status(p1)
            issues: list[str] = []
            if st1 != "DEPLOYED":
                issues.append(f"r1={st1} exp=DEPLOYED")
            issues.extend(
                _check_deploy_invariants(
                    h,
                    api,
                    tmp_root,
                    golden,
                    v2,
                    v1_sha=v1,
                    contract_sha256=contract_sha256,
                    check_golden_state=not is_two_step,
                )
            )
            return _row(cell_id, "砍掉再跑", label, not issues, "ok (1 round, DEPLOYED)" if not issues else "; ".join(issues), rounds=1)
        finally:
            srv.shutdown()
            srv.server_close()


def _cell_blackout_recovery(mode: str) -> dict:
    cell_id = f"blackout-recovery-{mode}"
    label = f"禁止時段內恢復({mode})"
    with tempfile.TemporaryDirectory(prefix="cd-drill-bw-") as d:
        tmp_root = Path(d)
        api, srv, h, _two_svc, reg_path, v1, _cs = _setup_v1_harness(tmp_root, maintenance_marker=True)
        try:
            health_val = "ok" if mode == "activate" else "fail"
            rule = "between-activate-a-b" if mode == "activate" else "between-rollback-a-b"
            v2 = h.commit_and_push({"app/ver.txt": "2", "app/health_mode.txt": health_val}, message="feat: v2")
            t0 = SAFE_NOW + timedelta(minutes=5)
            rc_kill, _p, _e = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule=rule)
            if rc_kill >= 0:
                return _row(cell_id, "砍掉再跑", label, False, f"not killed (rc={rc_kill})")

            restarts_mid = len(_read_restarts(h.runtime_root))
            _rc1, p1, _e1 = _run_child(reg_path, BLACKOUT_NOW, root_prefix=tmp_root)
            _rc2, p2, _e2 = _run_child(reg_path, BLACKOUT_NOW + timedelta(minutes=5), root_prefix=tmp_root)
            restarts_bw = len(_read_restarts(h.runtime_root))
            issues: list[str] = []
            if _repo_status(p1) != "WAIT_WINDOW":
                issues.append(f"bw1={_repo_status(p1)}")
            if _repo_status(p2) != "WAIT_WINDOW":
                issues.append(f"bw2={_repo_status(p2)}")
            if restarts_bw != restarts_mid:
                issues.append(f"restarted in blackout ({restarts_mid}->{restarts_bw})")
            if len(api.telegram_calls) != 1:
                issues.append(f"bw tg_count={len(api.telegram_calls)} exp=1")

            _rc3, p3, _e3 = _run_child(reg_path, AFTER_BLACKOUT_NOW, root_prefix=tmp_root)
            st3 = _repo_status(p3)
            exp_st = "RECONCILED" if mode == "activate" else "ROLLED_BACK"
            exp_sha = v2 if mode == "activate" else v1
            if st3 != exp_st:
                issues.append(f"after={st3} exp={exp_st}")
            if (h.runtime_root / "current").resolve().name != exp_sha:
                issues.append("current != expected")
            if _read_ver(h.runtime_root, "svc_a.ver") != exp_sha or _read_ver(h.runtime_root, "svc_b.ver") != exp_sha:
                issues.append("services != expected")
            issues.extend(_check_clean_leftovers(h.cd_root))
            return _row(cell_id, "砍掉再跑", label, not issues, f"ok (bw=0 restart/1 tg, after={exp_st})" if not issues else "; ".join(issues), rounds=3)
        finally:
            srv.shutdown()
            srv.server_close()


def _cell_notify_kill(kind: str, golden: dict) -> dict:
    cell_id = kind
    label = "送通知前(pending已存)" if kind == "notify-before-send" else "通知已送、還沒記下來"
    with tempfile.TemporaryDirectory(prefix="cd-drill-ntf-") as d:
        tmp_root = Path(d)
        api, srv, h, _two_svc, reg_path, v1, contract_sha256 = _setup_v1_harness(tmp_root, maintenance_marker=True)
        try:
            v2 = h.commit_and_push({"app/ver.txt": "2"}, message="feat: v2")
            t0 = SAFE_NOW + timedelta(minutes=5)
            rc_kill, _p, _e = _run_child(reg_path, t0, root_prefix=tmp_root, kill_rule=kind)
            if rc_kill >= 0:
                return _row(cell_id, "砍掉再跑", label, False, f"not killed (rc={rc_kill})")
            _rc1, p1, _e1 = _run_child(reg_path, t0 + timedelta(minutes=5), root_prefix=tmp_root)
            issues = _check_deploy_invariants(
                h, api, tmp_root, golden, v2, v1_sha=v1, contract_sha256=contract_sha256
            )
            return _row(cell_id, "砍掉再跑", label, not issues, "ok (1 round, 1 tg)" if not issues else "; ".join(issues), rounds=1)
        finally:
            srv.shutdown()
            srv.server_close()


def _cell_mirror_init_killed() -> dict:
    cell_id = "mirror-init-killed"
    label = "建 mirror 資料夾後 git init 前"
    with tempfile.TemporaryDirectory(prefix="cd-drill-mir-") as d:
        tmp_root = Path(d)
        api = tcp.FakeApiState()
        srv, port = tcp.start_fake_server(api)
        try:
            h = tcp.CdHarness(tmp_root, api, port)
            two_svc = tmp_root / "two_svc.py"
            two_svc.write_text(_two_svc_script_source(), encoding="utf-8")
            reg_path = _write_registry(h)
            v1 = h.commit_and_push(
                {"app/ver.txt": "1", "app/health_mode.txt": "ok", "app/activate_mode.txt": "ok"},
                contract=_two_svc_contract(h, two_svc),
                message="feat: v1",
            )
            rc_kill, _p, _e = _run_child(reg_path, SAFE_NOW, root_prefix=tmp_root, kill_rule="mirror-init-mid")
            if rc_kill >= 0:
                return _row(cell_id, "砍掉再跑", label, False, f"not killed (rc={rc_kill})")
            mirror_dir = h.cd_root / "mirrors" / "qw2811569__demo.git"
            assert mirror_dir.is_dir() and not (mirror_dir / "HEAD").exists()

            _rc1, p1, _e1 = _run_child(reg_path, SAFE_NOW + timedelta(minutes=5), root_prefix=tmp_root)
            issues = _check_deploy_invariants(h, api, tmp_root, {}, v1, check_golden_state=False)
            if _repo_status(p1) != "DEPLOYED":
                issues.insert(0, f"r1={_repo_status(p1)} exp=DEPLOYED")
            return _row(cell_id, "砍掉再跑", label, not issues, "ok (1 round, DEPLOYED)" if not issues else "; ".join(issues), rounds=1)
        finally:
            srv.shutdown()
            srv.server_close()


def _run_unittest_cell(cell_id: str, scenario: str, test_name: str) -> dict:
    _ensure_internal_tmpdir()
    full_name = f"test_cd_puller.CdPullerUnitTests.{test_name}"
    suite = unittest.defaultTestLoader.loadTestsFromName(full_name)
    result = unittest.TestResult()
    suite.run(result)
    ok = result.wasSuccessful() and result.testsRun == 1
    if ok:
        diff = f"pass ({test_name})"
    else:
        errs = result.failures + result.errors
        diff = errs[0][1].strip().splitlines()[-1] if errs else f"testsRun={result.testsRun}"
    return _row(cell_id, scenario, f"unittest: {test_name}", ok, diff, rounds=None)


def _match_only(cell_id: str, label: str, only: str | None) -> bool:
    if not only:
        return True
    needle = only.lower()
    return needle in cell_id.lower() or needle in label.lower()


def _print_table(rows: list[dict]) -> None:
    print("程式 | 哪種情況 | 砍在哪一步 | 過或沒過 | 差在哪")
    print("--- | --- | --- | --- | ---")
    for r in rows:
        print(f"{r['program']} | {r['scenario']} | {r['kill_point']} | {r['status']} | {r['diff']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="JO-82 interrupt-and-rerun drill for cd_puller.py")
    parser.add_argument("--json", dest="json_path", help="Write JSON report to file")
    parser.add_argument("--only", help="Run only cells matching substring")
    parser.add_argument("--_child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--registry", help=argparse.SUPPRESS)
    parser.add_argument("--now", help=argparse.SUPPRESS)
    parser.add_argument("--trace", help=argparse.SUPPRESS)
    parser.add_argument("--kill-at", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--kill-rule", help=argparse.SUPPRESS)
    parser.add_argument("--root-prefix", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args._child:
        _ensure_internal_tmpdir()
        return _child_main(args)

    _ensure_internal_tmpdir()
    t_start = time.monotonic()
    target_sha256 = _file_sha256(TARGET_PATH)
    print(f"Target: {TARGET_REL} SHA-256={target_sha256}")

    records, golden = _run_golden_v2_trace()
    sampled = _select_sample_events(records, MAX_SAMPLED_EVENTS)
    sampled_indices = [r["index"] for r in sampled]
    print(f"Baseline mutating actions: N={len(records)}; sampled={len(sampled)} indices={sampled_indices}")

    tasks: list[tuple[str, str, object]] = []
    for rec in sampled:
        cid = f"sweep-{rec['index']:03d}"
        lbl = f"#{rec['index']} {rec['event']} {rec['target']}"
        if _match_only(cid, lbl, args.only):
            tasks.append((cid, lbl, lambda r=rec: _run_sweep_cell(r, golden)))

    explicit_specs = [
        ("known1a-activate-mid-marker", "activate 甲乙之間(有標記)", lambda: _cell_known1a_activate_mid_marker(expired=False)),
        ("known1a-activate-mid-expired-marker", "activate 甲乙之間(過期標記)", lambda: _cell_known1a_activate_mid_marker(expired=True)),
        ("known1b-activate-mid-no-marker", "activate 甲乙之間(無標記元件)", _cell_known1b_activate_mid_no_marker),
        ("known1c-activate-mid-retry-fails", "activate 甲乙之間(重做仍失敗→退回)", _cell_known1c_activate_mid_retry_fails),
        ("known1d-manual-symlink-no-evidence", "手動換捷徑(無證據→不動)", _cell_known1d_manual_symlink_no_evidence),
        ("known1e-activate-mid-new-commit", "activate 甲乙之間後又推 v3", _cell_known1e_activate_mid_new_commit),
        ("known2-rollback-mid", "rollback 甲乙之間", _cell_known2_rollback_mid),
        ("known3-prepare-mid", "prepare_release 途中", lambda: _cell_known3_prepare("prepare-mid", golden)),
        ("known3-prepare-done", "prepare_release 剛做完", lambda: _cell_known3_prepare("prepare-done", golden)),
        ("blackout-recovery-activate", "禁止時段內恢復(activate)", lambda: _cell_blackout_recovery("activate")),
        ("blackout-recovery-rollback", "禁止時段內恢復(rollback)", lambda: _cell_blackout_recovery("rollback")),
        ("notify-before-send", "送通知前(pending已存)", lambda: _cell_notify_kill("notify-before-send", golden)),
        ("notify-after-send", "通知已送、還沒記下來", lambda: _cell_notify_kill("notify-after-send", golden)),
        ("mirror-init-killed", "建 mirror 資料夾後 git init 前", _cell_mirror_init_killed),
    ]
    for cid, lbl, fn in explicit_specs:
        if _match_only(cid, lbl, args.only):
            tasks.append((cid, lbl, fn))

    unittest_specs = [
        ("ut-rerun-twice", "連跑兩次", "test_zero_api_calls_when_no_new_commit"),
        ("ut-source-bad-then-good", "來源先壞後好", "test_transient_fetch_error_does_not_block_sha_and_queued_rerun_beats_old_failure"),
        ("ut-source-bad-3-stages", "來源先壞後好", "test_r2_github_unreachable_60m_notifies_once_across_all_three_stages"),
        ("ut-unknown-leftover-refused", "不明殘留拒刪", "test_r1_leftover_release_cleanup_failure_and_refused_notify_once"),
    ]
    unittest_rows: list[dict] = []
    for cid, scen, tname in unittest_specs:
        if _match_only(cid, tname, args.only):
            unittest_rows.append((cid, scen, tname))

    results_by_id: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futs = {pool.submit(fn): cid for cid, _lbl, fn in tasks}
        for fut in as_completed(futs):
            cid = futs[fut]
            try:
                results_by_id[cid] = fut.result()
            except Exception as exc:  # noqa: BLE001
                results_by_id[cid] = _row(cid, "砍掉再跑", cid, False, f"exception: {type(exc).__name__}: {exc}")

    rows = [results_by_id[cid] for cid, _lbl, _fn in tasks]
    for cid, scen, tname in unittest_rows:
        rows.append(_run_unittest_cell(cid, scen, tname))

    elapsed = round(time.monotonic() - t_start, 2)
    total = len(rows)
    fail = sum(1 for r in rows if not r["passed"])

    _print_table(rows)
    print("")
    print("Ignored fields: " + ", ".join(IGNORED_FIELDS))
    print(f"Elapsed: {elapsed}s (max_workers={MAX_WORKERS})")
    print(f"RESULT total={total} fail={fail}")

    if args.json_path:
        out_p = Path(args.json_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(
            json.dumps(
                {
                    "target": TARGET_REL,
                    "sha256": target_sha256,
                    "baseline_total_events": len(records),
                    "sampled_indices": sampled_indices,
                    "ignored_fields": IGNORED_FIELDS,
                    "elapsed_sec": elapsed,
                    "rows": rows,
                    "total": total,
                    "fail": fail,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
