#!/usr/bin/env python3
"""Interrupt-rerun drill for imap-backup/macos-backup.py (v2, local bare repo)."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "macos-backup.py"
KNOWN_HOSTS_SRC = HERE / "known_hosts.github"
PROD_REMOTE = "REMOTES = {'git@github.com:qw2811569/jcv-courses.git'}"
DARWIN = platform.system() == "Darwin"
IGNORED_FIELDS = "runId, timestamps, batch-<ts>-<rand> names, .pending-<rand> names, commit SHA, preserved ref names"
ALWAYS_KEEP_EVENTS = {"os.rename", "os.symlink", "subprocess.Popen"}
WRITE_OFLAGS = (
    getattr(os, "O_WRONLY", 0)
    | getattr(os, "O_RDWR", 0)
    | getattr(os, "O_CREAT", 0)
    | getattr(os, "O_TRUNC", 0)
    | getattr(os, "O_APPEND", 0)
)
UUID = "11111111-2222-3333-4444-555555555555"

HOOK_SNIPPET = r"""
# --- DRILL HOOK ---
_DRILL_CTRL = None
_DRILL_COUNT = 0
_DRILL_STAGE = None
_DRILL_IN_HOOK = False

def _drill_load(stage):
    global _DRILL_CTRL, _DRILL_COUNT, _DRILL_STAGE, _DRILL_IN_HOOK
    ctrl_env = __DRILL_CTRL_PATH__
    p = Path(ctrl_env)
    if not p.is_file():
        return
    try:
        _DRILL_CTRL = json.loads(p.read_text(encoding='utf-8'))
    except Exception:
        return
    _DRILL_COUNT = 0
    _DRILL_STAGE = stage
    _DRILL_IN_HOOK = False
    ignore_exact = set(_DRILL_CTRL.get('ignore_paths', []))
    hit_paths = _DRILL_CTRL.get('hit_paths') or {}
    write_flags = (
        getattr(os, 'O_WRONLY', 0)
        | getattr(os, 'O_RDWR', 0)
        | getattr(os, 'O_CREAT', 0)
        | getattr(os, 'O_TRUNC', 0)
        | getattr(os, 'O_APPEND', 0)
    )
    def _ignored(val):
        if not isinstance(val, (str, bytes)):
            return False
        s = val.decode('utf-8', 'replace') if isinstance(val, bytes) else val
        return s == '/dev/null' or s in ignore_exact
    def _detail(ev, args):
        if not args:
            return ''
        if ev == 'os.rename' and len(args) >= 2:
            return f"{Path(str(args[0])).name}->{Path(str(args[1])).name}"
        if ev == 'subprocess.Popen' and len(args) >= 2 and isinstance(args[1], (list, tuple)):
            cmd = [str(x) for x in args[1]]
            exe = Path(cmd[0]).name if cmd else ''
            if exe == 'git':
                parts = ['git']
                i = 1
                while i < len(cmd):
                    if cmd[i] == '-c' and i + 1 < len(cmd):
                        i += 2
                        continue
                    parts.append(cmd[i])
                    i += 1
                    if len(parts) >= 5:
                        break
                return ' '.join(parts)
            if exe == 'sandbox-exec':
                stage_tok = 'unknown'
                for tok in cmd:
                    if tok in ('export', 'collect', 'push'):
                        stage_tok = tok
                        break
                return f'sandbox-exec {stage_tok}'
            return ' '.join(cmd[:5])
        s = str(args[0])
        return s[-80:] if len(s) > 80 else s
    def _hook(ev, args):
        global _DRILL_COUNT, _DRILL_IN_HOOK
        if _DRILL_IN_HOOK:
            return
        matched = False
        if ev == 'open':
            if len(args) >= 3 and not isinstance(args[0], int) and not _ignored(args[0]):
                amode, aflags = args[1], args[2]
                if (isinstance(amode, str) and any(c in amode for c in 'wax+')) or (
                    amode is None and isinstance(aflags, int) and bool(aflags & write_flags)
                ):
                    matched = True
        elif ev in ('os.rename', 'os.remove', 'os.mkdir', 'os.symlink', 'subprocess.Popen'):
            if ev == 'os.remove' and args and _ignored(args[0]):
                return
            if ev == 'os.rename' and len(args) >= 2 and (_ignored(args[0]) or _ignored(args[1])):
                return
            matched = True
        elif ev.startswith('shutil.'):
            matched = True
        if not matched:
            return
        _DRILL_COUNT += 1
        mode = _DRILL_CTRL.get('mode')
        if mode == 'discover':
            rec = {'stage': _DRILL_STAGE, 'idx': _DRILL_COUNT, 'event': ev, 'detail': _detail(ev, args)}
            sys.stderr.write('__DRILL_AUDIT__' + json.dumps(rec, ensure_ascii=False) + '\n')
            sys.stderr.flush()
        elif mode == 'kill' and _DRILL_STAGE == _DRILL_CTRL.get('stage') and _DRILL_COUNT == _DRILL_CTRL.get('idx'):
            _DRILL_IN_HOOK = True
            hp = hit_paths.get(_DRILL_STAGE)
            if hp:
                payload = json.dumps({'stage': _DRILL_STAGE, 'idx': _DRILL_COUNT, 'event': ev, 'detail': _detail(ev, args)}, ensure_ascii=False).encode('utf-8')
                fd = os.open(hp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                try:
                    os.write(fd, payload)
                    os.fsync(fd)
                finally:
                    os.close(fd)
            os.kill(os.getpid(), 9)
    sys.addaudithook(_hook)
# --- END DRILL HOOK ---
"""


def sha_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def sha256_file(path: Path) -> str:
    return sha_bytes(path.read_bytes())


def _internal_temp_base() -> str:
    cur = os.path.realpath(tempfile.gettempdir())
    if not cur.startswith("/Volumes/") and os.stat(cur).st_gid == os.getgid() and os.access(cur, os.W_OK | os.X_OK):
        return cur
    if DARWIN:
        try:
            r = subprocess.run(["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True, text=True, timeout=5)
            cand = r.stdout.strip()
            if cand and os.path.isdir(cand):
                rcand = os.path.realpath(cand)
                if not rcand.startswith("/Volumes/") and os.stat(rcand).st_gid == os.getgid() and os.access(rcand, os.W_OK | os.X_OK):
                    return rcand
        except OSError:
            pass
    return "/tmp"


def make_temp_root(prefix: str) -> Path:
    return Path(os.path.realpath(tempfile.mkdtemp(prefix=prefix, dir=_internal_temp_base())))


def git(*args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.hooksPath=/dev/null", *args],
        cwd=cwd,
        check=check,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "TMPDIR": _internal_temp_base(),
             "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
    )


def build_patched_program(root: Path, remote: Path, ctrl_path: Path, audit_log: Path) -> Path:
    src = SCRIPT.read_text(encoding="utf-8")
    if src.count(PROD_REMOTE) != 1:
        raise RuntimeError("PROD_REMOTE anchor not found uniquely")
    patched = src.replace(PROD_REMOTE, f"REMOTES = {{{str(remote)!r}}}")
    snippet = HOOK_SNIPPET.replace("__DRILL_CTRL_PATH__", repr(str(ctrl_path)))
    patched = patched.replace("def rename_new(source, target):\n", snippet + "\ndef rename_new(source, target):\n", 1)
    # Emit os.rename audit event for rename_new before renamex_np / renameat2
    patched = patched.replace(
        '    """同檔案系統原子改名，目標已存在就失敗（macOS renamex_np RENAME_EXCL；Linux renameat2 NOREPLACE）。"""\n',
        '    """同檔案系統原子改名，目標已存在就失敗（macOS renamex_np RENAME_EXCL；Linux renameat2 NOREPLACE）。"""\n'
        '    sys.audit("os.rename", str(source), str(target), -1, -1)\n',
        1,
    )
    # Inject overrides right before __main__ so they override def is_mount/volume_info/taipei
    override = (
        f"\nPYTHON = {sys.executable!r}\n"
        "REQUIRE_DARWIN = False\n"
        "taipei = lambda: True\n"
        f"VOLUMES_ROOT = Path({str(root / 'Volumes')!r})\n"
        f"is_mount = lambda path: Path(path) == Path({str(root / 'vol')!r})\n"
        f"volume_info = lambda path: {{'MountPoint': {str(root / 'vol')!r}, 'VolumeUUID': {UUID!r}}}\n\n"
    )
    main_guard = "if __name__ == '__main__':\n"
    if main_guard not in patched:
        raise RuntimeError("main guard anchor not found")
    patched = patched.replace(main_guard, override + main_guard, 1)
    # In child(), capture __DRILL_AUDIT__ lines and child exit returncode (M8) before stderr truncation
    old_err = "    sys.stderr.write(err[-4000:])\n"
    child_exit_log = root / "child-exit.jsonl"
    new_err = (
        f"    with open({str(child_exit_log)!r}, 'a', encoding='utf-8') as _cf:\n"
        "        _cf.write(json.dumps({'stage': kind, 'returncode': code}) + '\\n')\n"
        "        _cf.flush()\n"
        "        os.fsync(_cf.fileno())\n"
        "    _kept = []\n"
        "    _audits = []\n"
        "    for _ln in err.splitlines():\n"
        "        if _ln.startswith('__DRILL_AUDIT__'):\n"
        "            _audits.append(_ln[len('__DRILL_AUDIT__'):])\n"
        "        else:\n"
        "            _kept.append(_ln)\n"
        "    if _audits:\n"
        f"        with open({str(audit_log)!r}, 'a', encoding='utf-8') as _af:\n"
        "            for _a in _audits:\n"
        "                _af.write(_a + '\\n')\n"
        "    _rest = '\\n'.join(_kept)\n"
        "    if _rest:\n"
        "        sys.stderr.write((_rest + '\\n')[-4000:])\n"
    )
    if old_err not in patched:
        raise RuntimeError("child stderr anchor not found")
    patched = patched.replace(old_err, new_err, 1)
    # Install audit hook inside main() after argv parsing (and after --await-go for children)
    old_main_run = "        if argv[0] == 'run':\n            return run(config_path)\n"
    new_main_run = (
        "        if argv[0] == 'run':\n"
        "            _drill_load('run')\n"
        "            return run(config_path)\n"
    )
    if old_main_run not in patched:
        raise RuntimeError("main run anchor not found")
    patched = patched.replace(old_main_run, new_main_run, 1)
    old_main_child = "    return {'export': export_stage, 'collect': collect, 'push': push}[argv[0]](config, argv[4])\n"
    new_main_child = (
        "    _drill_load(argv[0])\n"
        "    return {'export': export_stage, 'collect': collect, 'push': push}[argv[0]](config, argv[4])\n"
    )
    if old_main_child not in patched:
        raise RuntimeError("main child anchor not found")
    patched = patched.replace(old_main_child, new_main_child, 1)
    # Also tee run's own __DRILL_AUDIT__ lines via stderr inside discover mode by capturing stderr from parent.
    prog = root / "program" / "macos-backup.py"
    prog.parent.mkdir(parents=True, exist_ok=True)
    prog.write_text(patched, encoding="utf-8")
    prog.chmod(0o644)
    return prog


def make_fixture(root: Path) -> dict:
    remote = root / "remote.git"
    ctrl_path = root / "drill-ctrl.json"
    audit_log = root / "audit-events.jsonl"
    prog = build_patched_program(root, remote, ctrl_path, audit_log)
    known_hosts = root / "known_hosts.github"
    known_hosts.write_text(KNOWN_HOSTS_SRC.read_text(encoding="utf-8"), encoding="utf-8")
    known_hosts.chmod(0o644)
    vol = root / "vol"
    data = vol / "var/lib/jcv-imap"
    exports = root / "v2-exports"
    ledger = data / "prediction-ledger"
    data_state = data / "state"
    spool = root / "spool"
    state = vol / "var/lib/jcv-imap-backup"
    for p in (exports, ledger, data_state, spool, state):
        p.mkdir(parents=True, mode=0o700)
        p.chmod(0o700)
    (data_state / "run.lock").write_bytes(b"")
    (data_state / "run.lock").chmod(0o600)
    (root / "keys").mkdir(mode=0o700)
    (root / "keys/deploy_key").write_bytes(b"not a key\n")
    (root / "keys/deploy_key").chmod(0o600)
    git("init", "-q", "--bare", "-b", "data/imap-daily", str(remote))
    seed = root / "seed"
    git("init", "-q", "-b", "data/imap-daily", str(seed))
    (seed / "README.md").write_text("seed\n", encoding="utf-8")
    git("add", "README.md", cwd=seed)
    git("commit", "-q", "-m", "seed", cwd=seed)
    git("push", "-q", str(remote), "data/imap-daily", cwd=seed)
    cfg = {
        "schema": "jcv.imap-backup-macos/v2",
        "exports": str(exports),
        "data": str(data),
        "ledger": str(ledger),
        "mounts": [{"path": str(vol), "volumeUUID": UUID}],
        "spool": str(spool),
        "state": str(state),
        "lock": str(root / "lock/run.lock"),
        "key": str(root / "keys/deploy_key"),
        "knownHosts": str(known_hosts),
        "remote": str(remote),
        "dailyGate": None,
        "exportRetryDelay": 0,
    }
    cfg_path = root / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cfg_path.chmod(0o644)

    expected_events: dict[str, bytes] = {}
    for kind, payload in (("daily", {"kind": "daily", "n": 1}), ("prediction", {"kind": "prediction", "n": 2})):
        raw = (json.dumps(payload) + "\n").encode("utf-8")
        h = sha_bytes(raw)
        d = ledger / kind
        d.mkdir(parents=True, mode=0o700, exist_ok=True)
        (d / f"{h}.json").write_bytes(raw)
        (d / f"{h}.json").chmod(0o600)
        expected_events[f"{kind}/{h}.json"] = raw
    for subdir, payload in (
        ("runs/ledger-adoptions", {"adopt": 1}),
        ("runs/ledger-failures", {"fail_note": 1}),
    ):
        raw = (json.dumps(payload) + "\n").encode("utf-8")
        h = sha_bytes(raw)
        d = data / subdir
        d.mkdir(parents=True, mode=0o700, exist_ok=True)
        (d / f"{h}.json").write_bytes(raw)
        (d / f"{h}.json").chmod(0o600)
        expected_events[f"{subdir}/{h}.json"] = raw
    mod_raw = (json.dumps({"reportStatus": "ledger_failed"}) + "\n").encode("utf-8")
    mod_h = sha_bytes(mod_raw)
    mod_path = data / "runs/ledger-module-failure.json"
    mod_path.write_bytes(mod_raw)
    mod_path.chmod(0o600)
    expected_events[f"runs/ledger-module-failure/{mod_h}.json"] = mod_raw

    return {
        "root": root,
        "prog": prog,
        "cfg": cfg_path,
        "remote": remote,
        "ctrl": ctrl_path,
        "audit_log": audit_log,
        "data": data,
        "ledger": ledger,
        "exports": exports,
        "spool": spool,
        "state": state,
        "lock": root / "lock/run.lock",
        "expected_events": expected_events,
    }


def run_prog(fx: dict, *args: str, timeout: float = 30) -> subprocess.CompletedProcess:
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "C.UTF-8", "TZ": "Asia/Taipei",
           "HOME": str(fx["root"]), "TMPDIR": _internal_temp_base()}
    return subprocess.run(
        [sys.executable, "-IB", str(fx["prog"]), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
    )


def parse_last_json(stdout: str) -> dict:
    for line in reversed(stdout.splitlines()):
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return {}


def remote_log(remote: Path) -> list[str]:
    return git("log", "--format=%s", "data/imap-daily", cwd=remote).stdout.splitlines()


def remote_head(remote: Path) -> str:
    return git("rev-parse", "data/imap-daily", cwd=remote).stdout.strip()


def check_lock_free(lock_path: Path) -> str | None:
    if not lock_path.exists():
        return None
    fd = os.open(lock_path, os.O_RDWR)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return "run.lock still held"
        fcntl.flock(fd, fcntl.LOCK_UN)
        return None
    finally:
        os.close(fd)


def verify_restore(fx: dict, expected_commits: int = 2) -> list[str]:
    errs: list[str] = []
    # Check lock + gate + active cleared
    lerr = check_lock_free(fx["lock"])
    if lerr:
        errs.append(lerr)
    for suffix in (".gate", ".active"):
        p = fx["lock"].with_name(fx["lock"].name + suffix)
        if p.exists():
            errs.append(f"stale lock helper left: {p.name}")
    # Check last-run.json
    last_path = fx["state"] / "last-run.json"
    if not last_path.is_file():
        errs.append("state/last-run.json missing")
    else:
        last = json.loads(last_path.read_text(encoding="utf-8"))
        if last.get("status") != "RUN_OK":
            errs.append(f"last-run.json status={last.get('status')!r} reason={last.get('reasonCode')!r}")
        else:
            rid = last.get("runId")
            rec_path = fx["state"] / "receipts" / f"{rid}.json"
            if not rec_path.is_file():
                errs.append(f"receipt missing for runId={rid}")
            else:
                rec = json.loads(rec_path.read_text(encoding="utf-8"))
                if rec.get("head") != remote_head(fx["remote"]):
                    errs.append("receipt head != remote HEAD")
    # Check commit count (no duplicate commits!)
    log = remote_log(fx["remote"])
    if len(log) != expected_commits:
        errs.append(f"commit count mismatch: got {len(log)} want {expected_commits}: {log}")
    # Restore via fresh git clone and compare every event byte-for-byte
    clone = make_temp_root("dr-imap-restore-")
    try:
        r = git("clone", "-q", "--branch", "data/imap-daily", str(fx["remote"]), str(clone / "repo"), check=False)
        if r.returncode != 0:
            errs.append(f"git clone restore failed: {r.stderr.strip()[:120]}")
        else:
            seen: dict[str, bytes] = {}
            dups: list[str] = []
            ledger_dir = clone / "repo" / "ledger"
            if not ledger_dir.is_dir():
                errs.append("restored ledger/ dir missing")
            else:
                for batch in sorted(p for p in ledger_dir.iterdir() if p.is_dir()):
                    ev_dir = batch / "events"
                    if not ev_dir.is_dir():
                        continue
                    for f in sorted(ev_dir.rglob("*.json")):
                        rel = f.relative_to(ev_dir).as_posix()
                        if rel in seen:
                            dups.append(rel)
                        seen[rel] = f.read_bytes()
            if dups:
                errs.append(f"duplicate events in remote batches: {dups}")
            if seen != fx["expected_events"]:
                errs.append(f"restored events mismatch: got {sorted(seen)} want {sorted(fx['expected_events'])}")
    finally:
        shutil.rmtree(clone, ignore_errors=True)
    # Run audit
    ar = run_prog(fx, "audit", "--config", str(fx["cfg"]), timeout=20)
    arep = parse_last_json(ar.stdout)
    if ar.returncode != 0 or arep.get("status") != "PASS" or arep.get("ledgerEventsNotYetExported") != 0:
        errs.append(f"audit failed: rc={ar.returncode} status={arep.get('status')!r} pending={arep.get('ledgerEventsNotYetExported')!r}")
    return errs


def make_row(case: str, kill_point: str, rounds: int, ok: bool, diff: str) -> dict:
    return {
        "program": "macos-backup.py",
        "case": case,
        "kill_point": kill_point,
        "rounds": rounds,
        "ok": ok,
        "diff": diff,
    }


def case_baseline() -> dict:
    root = make_temp_root("dr-imap-base-")
    try:
        fx = make_fixture(root)
        res = run_prog(fx, "run", "--config", str(fx["cfg"]))
        last = parse_last_json(res.stdout)
        if res.returncode != 0 or last.get("status") != "RUN_OK":
            return make_row("baseline", "-", 1, False, f"rc={res.returncode} last={last} err={res.stderr[:120]}")
        errs = verify_restore(fx)
        return make_row("baseline", "-", 1, not errs, "; ".join(errs) or "ok")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def discover_events() -> list[dict]:
    root = make_temp_root("dr-imap-disc-")
    try:
        fx = make_fixture(root)
        fx["ctrl"].write_text(
            json.dumps({
                "mode": "discover",
                "ignore_paths": [str(fx["audit_log"]), str(fx["root"] / "child-exit.jsonl")],
            }),
            encoding="utf-8",
        )
        res = run_prog(fx, "run", "--config", str(fx["cfg"]), timeout=45)
        if res.returncode != 0:
            non_audit = "\n".join(ln for ln in res.stderr.splitlines() if not ln.startswith("__DRILL_AUDIT__"))
            raise RuntimeError(f"discover failed rc={res.returncode}: stdout={res.stdout[-300:]} stderr={non_audit[-300:]}")
        events: list[dict] = []
        # Child stage events were teed into audit_log; run's own events are in res.stderr.
        if fx["audit_log"].is_file():
            for line in fx["audit_log"].read_text(encoding="utf-8").splitlines():
                if line.strip():
                    events.append(json.loads(line))
        for line in res.stderr.splitlines():
            if line.startswith("__DRILL_AUDIT__"):
                events.append(json.loads(line[len("__DRILL_AUDIT__"):]))
        return events
    finally:
        shutil.rmtree(root, ignore_errors=True)


def find_post_push_events(events: list[dict]) -> list[dict]:
    """Identify key events after git push succeeds before local state is recorded."""
    selected: list[dict] = []
    push_popen_idx = None
    for e in events:
        if e["stage"] == "push" and e["event"] == "subprocess.Popen" and "git" in e["detail"] and "push" in e["detail"]:
            push_popen_idx = e["idx"]
            break
    if push_popen_idx is not None:
        for e in events:
            if e["stage"] == "push" and e["idx"] > push_popen_idx:
                d = e["detail"]
                if (e["event"] == "subprocess.Popen" and "update-ref" in d) or ("receipts" in d):
                    selected.append(e)
    run_push_popen_idx = None
    for e in events:
        if e["stage"] == "run" and e["event"] == "subprocess.Popen" and "sandbox-exec push" in e["detail"]:
            run_push_popen_idx = e["idx"]
            break
    for e in events:
        if e["stage"] == "run" and "last-run.json" in e["detail"]:
            if run_push_popen_idx is None or e["idx"] > run_push_popen_idx:
                selected.append(e)
    return selected


def sample_events(events: list[dict], limit: int = 60) -> list[dict]:
    if len(events) <= limit:
        return list(events)
    must_keys = {(e["stage"], e["idx"]) for e in events if e["event"] in ALWAYS_KEEP_EVENTS}
    must_keys.update((e["stage"], e["idx"]) for e in find_post_push_events(events))
    rest = [e for e in events if (e["stage"], e["idx"]) not in must_keys]
    slots = max(0, limit - len(must_keys))
    if slots > 0 and rest:
        if slots >= len(rest):
            must_keys.update((e["stage"], e["idx"]) for e in rest)
        else:
            step = (len(rest) - 1) / max(1, slots - 1) if slots > 1 else 0
            for i in range(slots):
                e = rest[round(i * step)]
                must_keys.add((e["stage"], e["idx"]))
    return [e for e in events if (e["stage"], e["idx"]) in must_keys]


def run_one_kill(ev: dict, *, case_name: str = "kill-rerun", require_remote_pushed: bool = False) -> dict:
    stage, idx = ev["stage"], ev["idx"]
    label = f"{stage}#{idx} {ev['event']} ({ev['detail']})"
    root = make_temp_root(f"dr-imap-{stage}{idx}-")
    try:
        fx = make_fixture(root)
        hit_paths = {
            "run": str(fx["root"] / ".drill-hit-run.json"),
            "export": str(fx["exports"] / ".drill-hit-export.json"),
            "collect": str(fx["spool"] / ".drill-hit-collect.json"),
            "push": str(fx["state"] / ".drill-hit-push.json"),
        }
        child_exit_log = fx["root"] / "child-exit.jsonl"
        ignore_paths = list(hit_paths.values()) + [str(child_exit_log), str(fx["audit_log"])]
        fx["ctrl"].write_text(
            json.dumps({
                "mode": "kill",
                "stage": stage,
                "idx": idx,
                "hit_paths": hit_paths,
                "ignore_paths": ignore_paths,
            }),
            encoding="utf-8",
        )
        res = run_prog(fx, "run", "--config", str(fx["cfg"]), timeout=30)
        errs: list[str] = []
        if res.returncode == 0:
            return make_row(case_name, label, 0, False, "kill did not trigger (rc=0)")
        # M8: verify fsync'd hit record matches exact (stage, idx, event) AND process died with SIGKILL.
        hit_file = Path(hit_paths[stage])
        if not hit_file.is_file():
            return make_row(case_name, label, 0, False, f"kill hit marker missing for {stage}#{idx}")
        try:
            hit = json.loads(hit_file.read_text(encoding="utf-8"))
        except ValueError as exc:
            return make_row(case_name, label, 0, False, f"kill hit marker corrupt: {exc}")
        if hit.get("stage") != stage or hit.get("idx") != idx or hit.get("event") != ev["event"]:
            return make_row(case_name, label, 0, False, f"kill hit mismatch: got {hit} want {stage}#{idx} {ev['event']}")
        hit_file.unlink(missing_ok=True)
        if stage == "run":
            if res.returncode != -signal.SIGKILL:
                return make_row(case_name, label, 0, False, f"expected run SIGKILL (-9), got rc={res.returncode}")
        else:
            child_rcs = []
            if child_exit_log.is_file():
                for ln in child_exit_log.read_text(encoding="utf-8").splitlines():
                    if ln.strip():
                        obj = json.loads(ln)
                        if obj.get("stage") == stage:
                            child_rcs.append(obj.get("returncode"))
            if -signal.SIGKILL not in child_rcs:
                return make_row(case_name, label, 0, False, f"expected {stage} child SIGKILL (-9), got {child_rcs}")
        # Check killed run did not record RUN_OK prematurely unless it genuinely finished.
        last_path = fx["state"] / "last-run.json"
        if last_path.is_file():
            try:
                last_doc = json.loads(last_path.read_text(encoding="utf-8"))
                if last_doc.get("status") == "RUN_OK":
                    errs.append("last-run.json says RUN_OK after kill")
            except ValueError:
                pass
        if require_remote_pushed:
            if len(remote_log(fx["remote"])) != 2:
                errs.append(f"expected remote commit already pushed before kill, log={remote_log(fx['remote'])}")
        # Disable kill hook and re-run up to 3 rounds without cleaning anything.
        fx["ctrl"].unlink(missing_ok=True)
        recovered = False
        rounds_used = 0
        last_reason = ""
        for r in range(1, 4):
            rounds_used = r
            rr = run_prog(fx, "run", "--config", str(fx["cfg"]), timeout=30)
            last = parse_last_json(rr.stdout)
            if rr.returncode == 0 and last.get("status") == "RUN_OK":
                recovered = True
                break
            last_reason = str(last.get("reasonCode") or f"rc={rr.returncode}")
        if not recovered:
            errs.append(f"did not recover in {rounds_used} rounds (last={last_reason})")
            return make_row(case_name, label, rounds_used, False, "; ".join(errs))
        errs.extend(verify_restore(fx))
        return make_row(case_name, label, rounds_used, not errs, "; ".join(errs) or "ok")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_double_run_same_day() -> dict:
    root = make_temp_root("dr-imap-dbl-")
    try:
        fx = make_fixture(root)
        r1 = run_prog(fx, "run", "--config", str(fx["cfg"]))
        l1 = parse_last_json(r1.stdout)
        if r1.returncode != 0 or l1.get("status") != "RUN_OK":
            return make_row("double-run-same-day", "-", 1, False, f"run1 failed: {l1}")
        log1 = remote_log(fx["remote"])
        r2 = run_prog(fx, "run", "--config", str(fx["cfg"]))
        l2 = parse_last_json(r2.stdout)
        errs = []
        if r2.returncode != 0 or l2.get("status") != "RUN_OK":
            errs.append(f"run2 failed: {l2}")
        if l2.get("newBatches") != [] or l2.get("newEvents") != 0 or l2.get("pendingAfter") != 0:
            errs.append(f"run2 not idempotent: newBatches={l2.get('newBatches')} newEvents={l2.get('newEvents')} pending={l2.get('pendingAfter')}")
        if remote_log(fx["remote"]) != log1:
            errs.append("run2 added commit on identical source")
        errs.extend(verify_restore(fx))
        return make_row("double-run-same-day", "-", 2, not errs, "; ".join(errs) or "ok")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_source_bad_then_good() -> dict:
    root = make_temp_root("dr-imap-badgood-")
    try:
        fx = make_fixture(root)
        bad_raw = b"{not json"
        bad_h = sha_bytes(bad_raw)
        bad_path = fx["ledger"] / "daily" / f"{bad_h}.json"
        bad_path.write_bytes(bad_raw)
        bad_path.chmod(0o600)
        r1 = run_prog(fx, "run", "--config", str(fx["cfg"]))
        l1 = parse_last_json(r1.stdout)
        errs = []
        if r1.returncode == 0 or l1.get("status") != "FAILED":
            errs.append(f"bad source did not fail: rc={r1.returncode} last={l1}")
        if remote_log(fx["remote"]) != ["seed"]:
            errs.append(f"remote changed on bad source: {remote_log(fx['remote'])}")
        lerr = check_lock_free(fx["lock"])
        if lerr:
            errs.append(lerr)
        bad_path.unlink()
        r2 = run_prog(fx, "run", "--config", str(fx["cfg"]))
        l2 = parse_last_json(r2.stdout)
        if r2.returncode != 0 or l2.get("status") != "RUN_OK":
            errs.append(f"recovery failed: rc={r2.returncode} last={l2}")
        else:
            errs.extend(verify_restore(fx))
        return make_row("source-bad-then-good", "-", 2, not errs, "; ".join(errs) or "ok")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def run_existing_test(full_name: str, short_name: str) -> dict:
    tmp_root = make_temp_root("dr-imap-ut-")
    old_tmpdir = os.environ.get("TMPDIR")
    os.environ["TMPDIR"] = str(tmp_root)
    try:
        sys.path.insert(0, str(HERE))
        loader = unittest.TestLoader()
        suite = loader.loadTestsFromName(f"test_macos.{full_name}")
        buf = io.StringIO()
        res = unittest.TextTestRunner(stream=buf, verbosity=1).run(suite)
        ok = res.wasSuccessful() and res.testsRun == 1
        detail = f"existing test: {short_name}" if ok else f"{short_name}: {buf.getvalue().strip()[-160:]}"
        return make_row("existing-test", short_name, 1, ok, detail)
    finally:
        if old_tmpdir is None:
            os.environ.pop("TMPDIR", None)
        else:
            os.environ["TMPDIR"] = old_tmpdir
        shutil.rmtree(tmp_root, ignore_errors=True)


def print_table(rows: list[dict]) -> None:
    print("程式｜哪種情況｜砍在哪一步｜重跑輪數｜過或沒過｜差在哪")
    print("---|---|---|---|---|---")
    for r in rows:
        status = "過" if r["ok"] else "沒過"
        diff = r["diff"].replace("\n", " ").replace("|", "/")
        kp = r["kill_point"].replace("\n", " ").replace("|", "/")
        print(f"{r['program']}｜{r['case']}｜{kp}｜{r['rounds']}｜{status}｜{diff}")
    print(f"IGNORED_FIELDS: {IGNORED_FIELDS}")
    fail = sum(1 for r in rows if not r["ok"])
    print(f"RESULT total={len(rows)} fail={fail}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", dest="json_path")
    ap.add_argument("--only")
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args(argv)
    workers = max(1, min(3, args.workers))
    version_sha = sha256_file(SCRIPT)
    print(f"VERSION imap-backup/macos-backup.py sha256={version_sha}")

    rows: list[dict] = []
    only = args.only

    def want(name: str) -> bool:
        return only is None or only == name

    if want("baseline"):
        rows.append(case_baseline())

    only_stage_idx = None
    if only and "#" in only:
        st_part, idx_part = only.split("#", 1)
        if st_part in ("run", "export", "collect", "push") and idx_part.isdigit():
            only_stage_idx = (st_part, int(idx_part))

    events: list[dict] | None = None
    if want("kill-rerun") or want("push-ok-local-unrecorded") or only_stage_idx is not None:
        events = discover_events()

    if (want("kill-rerun") or only_stage_idx is not None) and events is not None:
        if only_stage_idx is not None:
            sampled = [e for e in events if (e["stage"], e["idx"]) == only_stage_idx]
        else:
            sampled = sample_events(events, 60)
        print(f"AUDIT_EVENTS total={len(events)} sampled={len(sampled)}")
        for e in sampled:
            print(f"  SAMPLE {e['stage']}#{e['idx']} {e['event']} {e['detail']}")
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(run_one_kill, e): i for i, e in enumerate(sampled)}
            done_map = {}
            for fut in as_completed(futs):
                done_map[futs[fut]] = fut.result()
        for i in range(len(sampled)):
            rows.append(done_map[i])

    if want("push-ok-local-unrecorded") and events is not None:
        post_events = find_post_push_events(events)
        if not post_events:
            rows.append(make_row("push-ok-local-unrecorded", "-", 0, False, "no post-push audit events found"))
        else:
            seen_keys = set()
            unique_post = []
            for e in post_events:
                k = (e["stage"], e["idx"])
                if k not in seen_keys:
                    seen_keys.add(k)
                    unique_post.append(e)
            for e in unique_post:
                rows.append(run_one_kill(e, case_name="push-ok-local-unrecorded", require_remote_pushed=True))

    if want("double-run-same-day"):
        rows.append(case_double_run_same_day())

    if want("source-bad-then-good"):
        rows.append(case_source_bad_then_good())

    existing = [
        ("Run.test_round_trip_with_big_event_then_no_change", "test_round_trip_with_big_event_then_no_change"),
        ("V2ExportAndRun.test_resume_after_mid_multibatch_interruption", "test_resume_after_mid_multibatch_interruption"),
        ("Run.test_unpushed_commits_survive_offline_and_go_out_next_run", "test_unpushed_commits_survive_offline_and_go_out_next_run"),
        ("V2ExportAndRun.test_writer_busy_retries_and_never_deletes_or_renames_writer", "test_writer_busy_retries_and_never_deletes_or_renames_writer"),
        ("M5Timeout.test_marker_from_killed_run_blocks_until_group_gone", "test_marker_from_killed_run_blocks_until_group_gone"),
    ]
    if want("existing-tests"):
        for full_name, short_name in existing:
            rows.append(run_existing_test(full_name, short_name))

    if only is not None and not rows:
        rows.append(make_row(only, "-", 0, False, f"--only matched 0 cases: {only}"))

    print_table(rows)
    fail = sum(1 for r in rows if not r["ok"])
    if args.json_path:
        out = Path(args.json_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(
                {
                    "version": {"file": "imap-backup/macos-backup.py", "sha256": version_sha},
                    "ignored_fields": IGNORED_FIELDS,
                    "total": len(rows),
                    "fail": fail,
                    "rows": rows,
                },
                ensure_ascii=False,
                indent=2,
            ) + "\n",
            encoding="utf-8",
        )
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
