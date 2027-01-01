#!/usr/bin/env python3
"""Interrupt-rerun drill for macmini/drive-backup/drive_backup.py."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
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
import tarfile
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "drive_backup.py"
TEST_FILE = HERE / "test_drive_backup.py"
FAKE_ID = "1fakeDriveItemIdForDrill000000001"
RUN_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}$")
RUNNING_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}-RUNNING$")
FAILED_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}-FAILED(?:-\d+)?$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
BASE_TIME = "2026-12-27T09:00:00+08:00"
BASE_RUN_ID = "2026-12-27-090000"
OLD_IDS = ("2026-12-13-090000", "2026-12-20-090000")
IGNORED_FIELDS = "started_at, finished_at, elapsed_sec, run_id, run_dir timestamp, lock path hash, staging temp paths"
ALWAYS_KEEP_EVENTS = {"os.rename", "os.symlink", "subprocess.Popen"}
WRITE_OFLAGS = (
    getattr(os, "O_WRONLY", 0)
    | getattr(os, "O_RDWR", 0)
    | getattr(os, "O_CREAT", 0)
    | getattr(os, "O_TRUNC", 0)
    | getattr(os, "O_APPEND", 0)
)
PKG_NAMES = ["data-pkg", "git-pkg"]
SUBPROCESS_TIMEOUT = 15
LOCAL_WARN_TOKEN = "這次沒列到雲端清單，份數不明"
LIST_FAIL_TOKEN = "雲端資料夾列不出來"


def _internal_temp_base() -> str:
    cur = os.path.realpath(tempfile.gettempdir())
    if not cur.startswith("/Volumes/") and os.access(cur, os.W_OK | os.X_OK):
        return cur
    if sys.platform == "darwin":
        try:
            r = subprocess.run(["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True, text=True, timeout=5)
            cand = r.stdout.strip()
            if cand and os.path.isdir(cand):
                rcand = os.path.realpath(cand)
                if not rcand.startswith("/Volumes/") and os.access(rcand, os.W_OK | os.X_OK):
                    return rcand
        except OSError:
            pass
    return "/tmp"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def make_fake_drive_tools(bin_dir: Path) -> dict[str, str]:
    bin_dir.mkdir(parents=True, exist_ok=True)
    _write_exec(bin_dir / "xattr", f"#!/bin/sh\necho '{FAKE_ID}'\nexit 0\n")
    _write_exec(
        bin_dir / "fileproviderctl",
        "#!/bin/sh\n"
        "echo 'isUploaded = 1;'\n"
        "echo 'isUploading = 0;'\n"
        "echo 'hasUnresolvedConflicts = 0;'\n"
        "echo 'isExcludedFromSync = 0;'\n"
        "exit 0\n",
    )
    env = dict(os.environ)
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    return env


def init_git_repo(repo: Path, filename: str, content: str) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Drill User",
        "GIT_AUTHOR_EMAIL": "drill@example.invalid",
        "GIT_COMMITTER_NAME": "Drill User",
        "GIT_COMMITTER_EMAIL": "drill@example.invalid",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True, env=env)
    (repo / filename).write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", filename], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True, env=env)
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()


def make_fixture(root: Path) -> dict:
    src = root / "src"
    stage = root / "stage"
    dest = root / "dest"
    logs = root / "logs"
    bin_dir = root / "bin"
    src.mkdir(parents=True, exist_ok=True)
    dest.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    data_dir = src / "資料"
    (data_dir / "nested").mkdir(parents=True)
    files = {
        "資料/說明 文件.txt": "你好，中斷重跑演練。\n".encode("utf-8"),
        "資料/nested/data.bin": bytes(range(256)) * 8,
        "資料/nested/note.txt": b"second file for tar integrity\n",
    }
    for rel, content in files.items():
        (src / rel).write_bytes(content)
    (data_dir / "link").symlink_to("說明 文件.txt")
    symlinks = {"資料/link": "說明 文件.txt"}
    repo_rel = "repos/sample-repo"
    head = init_git_repo(src / repo_rel, "README.md", "drill repo\n")
    packages = [
        {"name": "data-pkg", "base": str(src), "paths": ["資料"], "exclude": []},
        {"name": "git-pkg", "type": "git-bundle", "base": str(src), "paths": [repo_rel], "exclude": []},
    ]
    return {
        "root": root,
        "src": src,
        "stage": stage,
        "dest": dest,
        "logs": logs,
        "receipt": logs / "last.json",
        "index": logs / "last.index.json",
        "bin": bin_dir,
        "repo_rel": repo_rel,
        "head": head,
        "files": files,
        "symlinks": symlinks,
        "packages": packages,
    }


def write_cfg(fx: dict, **extra) -> Path:
    data = {
        "destination": str(fx["dest"]),
        "staging_dir": str(fx["stage"]),
        "receipt_path": str(fx["receipt"]),
        "internal_disk_path": str(fx["root"]),
        "external_disk_path": str(fx["root"]),
        "min_internal_gib": 0,
        "min_external_gib": 0,
        "keep_backups": 2,
        "upload_timeout_sec": 10,
        "upload_poll_sec": 0.02,
        "packages": fx["packages"],
    }
    data.update(extra)
    cfg = fx["root"] / "config.json"
    cfg.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return cfg


def seed_old_backups(fx: dict, run_ids: tuple[str, ...] = OLD_IDS) -> None:
    """Create valid old backups with same package set using the real backup script once."""
    tmp_root = fx["root"] / "_seed"
    tmp_root.mkdir(parents=True, exist_ok=True)
    seed_cfg_path = fx["root"] / "_seed_cfg.json"
    seed_rec = tmp_root / "seed.json"
    seed_stage = tmp_root / "stage"
    seed_cfg = {
        "destination": str(fx["dest"]),
        "staging_dir": str(seed_stage),
        "receipt_path": str(seed_rec),
        "internal_disk_path": str(fx["root"]),
        "external_disk_path": str(fx["root"]),
        "min_internal_gib": 0,
        "min_external_gib": 0,
        "keep_backups": None,
        "upload_timeout_sec": 10,
        "upload_poll_sec": 0.02,
        "packages": fx["packages"],
    }
    seed_cfg_path.write_text(json.dumps(seed_cfg, ensure_ascii=False), encoding="utf-8")
    env = make_fake_drive_tools(fx["bin"])
    env["HOME"] = str(fx["root"])
    env["TMPDIR"] = _internal_temp_base()
    first_id = run_ids[0]
    first_iso = f"{first_id[:10]}T{first_id[11:13]}:{first_id[13:15]}:{first_id[15:17]}+08:00"
    res = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "--config", str(seed_cfg_path), "--now", first_iso],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    if res.returncode != 0:
        raise RuntimeError(f"seed backup failed: {res.stderr or res.stdout}")
    first_dir = fx["dest"] / first_id
    for rid in run_ids[1:]:
        dst = fx["dest"] / rid
        shutil.copytree(first_dir, dst, symlinks=True)
        doc_path = dst / "backup-receipt.json"
        doc = json.loads(doc_path.read_text(encoding="utf-8"))
        doc["run_id"] = rid
        doc_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    shutil.rmtree(tmp_root, ignore_errors=True)
    seed_cfg_path.unlink(missing_ok=True)


def lock_path_for(dest: Path, home: Path) -> Path:
    digest = hashlib.sha256(os.path.realpath(str(dest)).encode("utf-8")).hexdigest()[:16]
    return home / "Library" / "Logs" / "jcv-drive-backup" / f"{digest}.lock"


def check_lock_free(dest: Path, home: Path) -> str | None:
    lp = lock_path_for(dest, home)
    if not lp.exists():
        return None
    fd = os.open(lp, os.O_RDWR)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return f"lock still held: {lp.name}"
        fcntl.flock(fd, fcntl.LOCK_UN)
        return None
    finally:
        os.close(fd)


def verify_restore(
    backup_dir: Path,
    fx: dict,
    *,
    expected_files: dict[str, bytes] | None = None,
    expected_symlinks: dict[str, str] | None = None,
    check_lock: bool = True,
) -> list[str]:
    errs: list[str] = []
    if expected_files is None:
        expected_files = fx["files"]
    if expected_symlinks is None:
        expected_symlinks = fx["symlinks"]
    if not backup_dir.is_dir():
        return [f"backup dir missing: {backup_dir.name}"]
    rec_file = backup_dir / "backup-receipt.json"
    if not rec_file.is_file():
        return [f"backup-receipt.json missing in {backup_dir.name}"]
    try:
        doc = json.loads(rec_file.read_text(encoding="utf-8"))
    except ValueError as exc:
        return [f"backup-receipt.json corrupt: {exc}"]
    if doc.get("tool") != "jcv-drive-backup" or doc.get("ok") is not True:
        errs.append(f"backup-receipt.json not ok: {doc.get('ok')!r}")
    if doc.get("package_names") != PKG_NAMES:
        errs.append(f"package_names mismatch: {doc.get('package_names')!r}")
    restore_dir = Path(tempfile.mkdtemp(prefix="dr-restore-", dir=_internal_temp_base()))
    try:
        tar_path = backup_dir / "data-pkg.tar.gz"
        man_path = backup_dir / "data-pkg.manifest.json"
        if not tar_path.is_file() or not man_path.is_file():
            errs.append("data-pkg archive or manifest missing")
        else:
            manifest = json.loads(man_path.read_text(encoding="utf-8"))
            with tarfile.open(tar_path, "r:gz") as tf:
                tf.extractall(restore_dir)
            seen_files: dict[str, bytes] = {}
            seen_links: dict[str, str] = {}
            for p in restore_dir.rglob("*"):
                rel = p.relative_to(restore_dir).as_posix()
                if p.is_symlink():
                    seen_links[rel] = os.readlink(p)
                elif p.is_file():
                    seen_files[rel] = p.read_bytes()
            if seen_files != expected_files:
                errs.append(f"restored files mismatch: got {sorted(seen_files)} want {sorted(expected_files)}")
            if seen_links != expected_symlinks:
                errs.append(f"restored symlinks mismatch: got {seen_links} want {expected_symlinks}")
            man_entries = {e["path"]: e for e in manifest.get("entries", [])}
            if set(man_entries) != set(expected_files) | set(expected_symlinks):
                errs.append(f"manifest entries mismatch: {sorted(man_entries)}")
            for rel, content in expected_files.items():
                me = man_entries.get(rel)
                if me and (me.get("size") != len(content) or me.get("sha256") != hashlib.sha256(content).hexdigest()):
                    errs.append(f"manifest hash mismatch for {rel}")
        bundle = backup_dir / "repos__sample-repo.bundle"
        if not bundle.is_file():
            errs.append("git bundle missing")
        else:
            cloned = restore_dir / "cloned-repo"
            r = subprocess.run(
                ["git", "clone", "-q", str(bundle), str(cloned)],
                capture_output=True,
                text=True,
                env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(restore_dir),
                     "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
            )
            if r.returncode != 0:
                errs.append(f"git clone bundle failed: {r.stderr.strip()[:120]}")
            else:
                hr = subprocess.run(
                    ["git", "-C", str(cloned), "rev-parse", "HEAD"],
                    capture_output=True,
                    text=True,
                    env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(restore_dir),
                         "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
                )
                if hr.returncode != 0 or hr.stdout.strip() != fx["head"]:
                    errs.append(f"restored git HEAD mismatch: {hr.stdout.strip()!r} != {fx['head']!r}")
    finally:
        shutil.rmtree(restore_dir, ignore_errors=True)
    if check_lock:
        lock_err = check_lock_free(fx["dest"], fx["root"])
        if lock_err:
            errs.append(lock_err)
    return errs


def run_cli(cfg_path: Path, now_iso: str, fx: dict, extra_args: tuple[str, ...] = (), timeout: float = 30) -> subprocess.CompletedProcess:
    env = make_fake_drive_tools(fx["bin"])
    env["HOME"] = str(fx["root"])
    env["TMPDIR"] = _internal_temp_base()
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "--config", str(cfg_path), "--now", now_iso, *extra_args],
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
    )


def _harness_code() -> str:
    return r"""
import importlib.util, json, os, signal, subprocess, sys, time
from pathlib import Path
from unittest.mock import patch

ctrl = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
script = ctrl["script"]
spec = importlib.util.spec_from_file_location("drive_backup_drill", script)
db = importlib.util.module_from_spec(spec)
spec.loader.exec_module(db)

WRITE_OFLAGS = (
    getattr(os, "O_WRONLY", 0)
    | getattr(os, "O_RDWR", 0)
    | getattr(os, "O_CREAT", 0)
    | getattr(os, "O_TRUNC", 0)
    | getattr(os, "O_APPEND", 0)
)
ignore_exact = set(ctrl.get("ignore_paths", []))
dest_real = os.path.realpath(ctrl["dest"])

def _is_ignored(val):
    if not isinstance(val, (str, bytes)):
        return False
    s = val.decode("utf-8", "replace") if isinstance(val, bytes) else val
    return s == "/dev/null" or s in ignore_exact

def _detail(ev, args):
    if not args:
        return ""
    if ev == "os.rename" and len(args) >= 2:
        return f"{Path(str(args[0])).name}->{Path(str(args[1])).name}"
    if ev == "subprocess.Popen" and len(args) >= 2 and isinstance(args[1], (list, tuple)):
        parts = [str(x) for x in args[1]]
        base = " ".join(parts[:4])
        for flag in ("--prune-worker", "--baseline-worker"):
            if flag in parts and flag not in base:
                base += " " + flag
        return base
    p = str(args[0])
    return p[-80:] if len(p) > 80 else p

mode = ctrl["mode"]
if mode in ("discover", "kill"):
    events = []
    count = 0
    in_hook = False
    kill_at = ctrl.get("kill_at")
    hit_out = ctrl.get("hit_out")
    def hook(ev, args):
        global count, in_hook
        if in_hook:
            return
        matched = False
        if ev == "open":
            if len(args) >= 3 and not isinstance(args[0], int) and not _is_ignored(args[0]):
                amode, aflags = args[1], args[2]
                if (isinstance(amode, str) and any(c in amode for c in "wax+")) or (
                    amode is None and isinstance(aflags, int) and bool(aflags & WRITE_OFLAGS)
                ):
                    matched = True
        elif ev in ("os.rename", "os.remove", "os.mkdir", "os.symlink", "subprocess.Popen"):
            if ev == "os.remove" and args and _is_ignored(args[0]):
                return
            if ev == "os.rename" and len(args) >= 2 and (_is_ignored(args[0]) or _is_ignored(args[1])):
                return
            matched = True
        elif ev.startswith("shutil."):
            matched = True
        if not matched:
            return
        count += 1
        if mode == "discover":
            events.append({"idx": count, "event": ev, "detail": _detail(ev, args)})
        elif count == kill_at:
            in_hook = True
            if hit_out:
                payload = json.dumps({"idx": count, "event": ev, "detail": _detail(ev, args)}, ensure_ascii=False).encode("utf-8")
                fd = os.open(hit_out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                try:
                    os.write(fd, payload)
                    os.fsync(fd)
                finally:
                    os.close(fd)
            os.kill(os.getpid(), signal.SIGKILL)
    sys.addaudithook(hook)
    rc = db.main(["--config", ctrl["cfg"], "--now", ctrl["now"]])
    if mode == "discover":
        Path(ctrl["events_out"]).write_text(json.dumps(events, ensure_ascii=False), encoding="utf-8")
    sys.exit(rc)

if mode == "vanished_mid_read":
    target = Path(ctrl["vanish_target"])
    orig_collect = db.collect_entries
    def collect_then_rm(pkg, vanished=None):
        res = orig_collect(pkg, vanished)
        if pkg["name"] == "data-pkg" and target.exists():
            target.unlink()
        return res
    with patch.object(db, "collect_entries", side_effect=collect_then_rm):
        sys.exit(db.main(["--config", ctrl["cfg"], "--now", ctrl["now"]]))

if mode in ("dest_hang", "dest_eintr"):
    state = {"build_tar_called": False, "build_bundles_called": False, "list_calls": 0}
    orig_mkdir = Path.mkdir
    orig_tar = db.build_tar
    orig_bundles = db.build_bundles

    def _is_dest(path):
        try:
            return os.path.realpath(str(path)) == dest_real
        except OSError:
            return False

    def fake_list_argv(dest):
        state["list_calls"] += 1
        if mode == "dest_hang":
            sub_code = "import time\ntime.sleep(60)\n"
        else:
            sub_code = "raise InterruptedError(4, 'Interrupted system call')\n"
        return [sys.executable, "-I", "-B", "-c", sub_code, str(dest)]

    def fake_mkdir(self_p, *args, **kwargs):
        if ctrl.get("fail_mkdir") and self_p.name.endswith("-RUNNING") and _is_dest(self_p.parent):
            raise PermissionError(13, "simulated unwritable destination")
        return orig_mkdir(self_p, *args, **kwargs)

    def spy_tar(*args, **kwargs):
        state["build_tar_called"] = True
        return orig_tar(*args, **kwargs)

    def spy_bundles(*args, **kwargs):
        state["build_bundles_called"] = True
        return orig_bundles(*args, **kwargs)

    try:
        with patch.object(db, "_list_dest_argv", side_effect=fake_list_argv), \
             patch.object(Path, "mkdir", autospec=True, side_effect=fake_mkdir), \
             patch.object(db, "build_tar", side_effect=spy_tar), \
             patch.object(db, "build_bundles", side_effect=spy_bundles):
            rc = db.main(["--config", ctrl["cfg"], "--now", ctrl["now"]])
    finally:
        if ctrl.get("state_out"):
            Path(ctrl["state_out"]).write_text(json.dumps(state), encoding="utf-8")
    sys.exit(rc)

if mode == "prune_worker_hang":
    def fake_worker_argv(*args, **kwargs):
        return [sys.executable, "-I", "-B", "-c", "import time\ntime.sleep(60)\n"]
    with patch.object(db, "PRUNE_WORKER_TIMEOUT", 1.0), \
         patch.object(db, "_prune_worker_argv", side_effect=fake_worker_argv):
        sys.exit(db.main(["--config", ctrl["cfg"], "--now", ctrl["now"]]))

if mode == "prune_worker_kill_midway":
    orig_argv = db._prune_worker_argv
    hit_out = ctrl["hit_out"]
    target_token = ctrl["target_token"]
    wrapper_code = (
        "import json, os, runpy, signal, sys\n"
        "hit_out, target_token = sys.argv[1], sys.argv[2]\n"
        "script, rest = sys.argv[3], sys.argv[4:]\n"
        "armed = True\n"
        "in_target = False\n"
        "removed_seen = 0\n"
        "def _hook(ev, args):\n"
        "    global armed, in_target, removed_seen\n"
        "    if not armed:\n"
        "        return\n"
        "    if ev == 'shutil.rmtree' and args:\n"
        "        in_target = target_token in str(args[0])\n"
        "        return\n"
        "    if in_target and ev == 'os.remove':\n"
        "        removed_seen += 1\n"
        "        if removed_seen == 2:\n"
        "            armed = False\n"
        "            payload = json.dumps({'event': ev, 'path': str(args[0]) if args else '', 'removed_before_kill': removed_seen - 1}).encode('utf-8')\n"
        "            fd = os.open(hit_out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)\n"
        "            try:\n"
        "                os.write(fd, payload)\n"
        "                os.fsync(fd)\n"
        "            finally:\n"
        "                os.close(fd)\n"
        "            os.kill(os.getpid(), signal.SIGKILL)\n"
        "sys.addaudithook(_hook)\n"
        "sys.argv = [script] + rest\n"
        "runpy.run_path(script, run_name='__main__')\n"
    )
    def wrap_worker_argv(*args, **kwargs):
        real = orig_argv(*args, **kwargs)
        # real is [py, "-I", "-B", script, ...flags]
        return real[:3] + ["-c", wrapper_code, hit_out, target_token] + real[3:]
    with patch.object(db, "_prune_worker_argv", side_effect=wrap_worker_argv):
        sys.exit(db.main(["--config", ctrl["cfg"], "--now", ctrl["now"]]))

if mode == "kill_after_rename_before_confirmed":
    hit_out = ctrl["hit_out"]
    run_id = ctrl["run_id"]
    renamed_final = False
    in_hook = False
    def _hook(ev, args):
        global renamed_final, in_hook
        if in_hook or ev != "os.rename" or len(args) < 2:
            return
        src_name, dst_name = Path(str(args[0])).name, Path(str(args[1])).name
        if src_name == f"{run_id}-RUNNING" and dst_name == run_id:
            renamed_final = True
        elif renamed_final and src_name == "last.index.json.part" and dst_name == "last.index.json":
            in_hook = True
            payload = json.dumps({"event": ev, "src": src_name, "dst": dst_name}).encode("utf-8")
            fd = os.open(hit_out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, payload)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.kill(os.getpid(), signal.SIGKILL)
    sys.addaudithook(_hook)
    sys.exit(db.main(["--config", ctrl["cfg"], "--now", ctrl["now"]]))

if mode == "post_success_rewrite_eio":
    rec_real = os.path.realpath(ctrl["receipt"])
    orig_wja = db._write_json_atomic
    writes = {"n": 0}
    def fail_third(path, data, **kwargs):
        if os.path.realpath(str(path)) == rec_real:
            writes["n"] += 1
            if writes["n"] == 3:
                raise OSError(5, "Input/output error")
        return orig_wja(path, data, **kwargs)
    with patch.object(db, "_write_json_atomic", side_effect=fail_third):
        sys.exit(db.main(["--config", ctrl["cfg"], "--now", ctrl["now"]]))

raise SystemExit(f"unknown mode: {mode}")
"""


def run_harness(ctrl: dict, fx: dict, timeout: float = SUBPROCESS_TIMEOUT) -> tuple[subprocess.CompletedProcess | None, bool]:
    ctrl_path = fx["root"] / f"ctrl-{os.getpid()}-{time.monotonic_ns()}.json"
    ctrl_path.write_text(json.dumps(ctrl, ensure_ascii=False), encoding="utf-8")
    env = make_fake_drive_tools(fx["bin"])
    env["HOME"] = str(fx["root"])
    env["TMPDIR"] = _internal_temp_base()
    try:
        try:
            proc = subprocess.run(
                [sys.executable, "-B", "-c", _harness_code(), str(ctrl_path)],
                capture_output=True,
                text=True,
                env=env,
                timeout=timeout,
            )
            return proc, False
        except subprocess.TimeoutExpired:
            return None, True
    finally:
        ctrl_path.unlink(missing_ok=True)


def sample_events(events: list[dict], limit: int = 60) -> list[dict]:
    if len(events) <= limit:
        return list(events)
    keep_idx = {e["idx"] for e in events if e["event"] in ALWAYS_KEEP_EVENTS}
    rest = [e["idx"] for e in events if e["idx"] not in keep_idx]
    slots = max(0, limit - len(keep_idx))
    if slots > 0 and rest:
        if slots >= len(rest):
            keep_idx.update(rest)
        else:
            step = (len(rest) - 1) / max(1, slots - 1) if slots > 1 else 0
            for i in range(slots):
                pos = round(i * step)
                keep_idx.add(rest[pos])
    return [e for e in events if e["idx"] in keep_idx]


def make_row(case: str, kill_point: str, rounds: int, ok: bool, diff: str) -> dict:
    return {
        "program": "drive_backup.py",
        "case": case,
        "kill_point": kill_point,
        "rounds": rounds,
        "ok": ok,
        "diff": diff,
    }


def case_baseline() -> dict:
    with tempfile.TemporaryDirectory(prefix="dr-base-", dir=_internal_temp_base()) as td:
        fx = make_fixture(Path(os.path.realpath(td)))
        seed_old_backups(fx)
        cfg = write_cfg(fx, keep_backups=2)
        res = run_cli(cfg, BASE_TIME, fx)
        if res.returncode != 0:
            return make_row("baseline", "-", 1, False, f"rc={res.returncode}: {(res.stderr or res.stdout).strip()[:120]}")
        rec = json.loads(fx["receipt"].read_text(encoding="utf-8"))
        if rec.get("ok") is not True:
            return make_row("baseline", "-", 1, False, f"receipt ok={rec.get('ok')!r}")
        errs = verify_restore(fx["dest"] / BASE_RUN_ID, fx)
        completed = sorted(p.name for p in fx["dest"].iterdir() if RUN_DIR_RE.fullmatch(p.name) and p.is_dir())
        if completed != ["2026-12-20-090000", BASE_RUN_ID]:
            errs.append(f"retention mismatch: {completed}")
        return make_row("baseline", "-", 1, not errs, "; ".join(errs) or "ok")


def discover_events() -> list[dict]:
    with tempfile.TemporaryDirectory(prefix="dr-disc-", dir=_internal_temp_base()) as td:
        fx = make_fixture(Path(os.path.realpath(td)))
        seed_old_backups(fx)
        cfg = write_cfg(fx, keep_backups=2)
        events_out = fx["root"] / "events.json"
        ctrl = {
            "mode": "discover",
            "script": str(SCRIPT),
            "cfg": str(cfg),
            "dest": str(fx["dest"]),
            "now": BASE_TIME,
            "events_out": str(events_out),
            "ignore_paths": [str(events_out)],
        }
        proc, timed = run_harness(ctrl, fx, timeout=30)
        if timed or proc is None or proc.returncode != 0:
            raise RuntimeError(f"discover failed: timed={timed} rc={None if proc is None else proc.returncode} err={'' if proc is None else proc.stderr[:200]}")
        return json.loads(events_out.read_text(encoding="utf-8"))


def _snap_dir(path: Path) -> dict[str, str]:
    return {p.name: sha256_file(p) for p in sorted(path.iterdir()) if p.is_file()}


def _verify_minimal_index(fx: dict, expected_run_id: str) -> list[str]:
    errs: list[str] = []
    if not fx["index"].is_file():
        return ["local index missing after success"]
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import drive_backup as db
    doc, warn = db._load_local_index(fx["index"], fx["dest"])
    if doc is None or warn is not None:
        return [f"local index rejected by _load_local_index: {warn or 'None'}"]
    if doc.get("version") != 3:
        errs.append(f"local index version mismatch: {doc.get('version')}")
    if doc.get("pending") is not None:
        errs.append(f"local index pending not cleared: {doc.get('pending')!r}")
    conf = doc.get("confirmed")
    if not isinstance(conf, dict):
        return errs + ["local index confirmed slot missing"]
    if conf.get("run_id") != expected_run_id:
        errs.append(f"local index confirmed run_id mismatch: {conf.get('run_id')}")
    if conf.get("package_names") != PKG_NAMES:
        errs.append(f"local index package_names mismatch: {conf.get('package_names')!r}")
    if "complete" in doc or "backups" in doc:
        errs.append("local index contains legacy complete/backups fields")
    bdir = fx["dest"] / expected_run_id
    listed: dict[str, tuple[int, str]] = {}
    for p in conf.get("packages") or []:
        for f in p.get("files") or []:
            fname = f["name"]
            if fname in listed:
                errs.append(f"local index duplicate file entry: {fname}")
            listed[fname] = (f["size"], f["sha256"])
    actual: dict[str, tuple[int, str]] = {}
    if not bdir.is_dir():
        errs.append(f"backup dir missing for index check: {expected_run_id}")
    else:
        for p in sorted(bdir.iterdir()):
            if p.is_file() and not p.is_symlink() and p.name != "backup-receipt.json":
                actual[p.name] = (p.stat().st_size, sha256_file(p))
    if listed != actual:
        missing = sorted(set(actual) - set(listed))
        extra = sorted(set(listed) - set(actual))
        mismatched = sorted(k for k in set(actual) & set(listed) if actual[k] != listed[k])
        errs.append(f"local index files mismatch: missing={missing} extra={extra} mismatched={mismatched}")
    return errs


def run_one_kill(ev: dict, *, rename_final_idx: int, prune_worker_idx: int) -> dict:
    idx = ev["idx"]
    label = f"#{idx} {ev['event']} ({ev['detail']})"
    with tempfile.TemporaryDirectory(prefix=f"dr-k{idx}-", dir=_internal_temp_base()) as td:
        fx = make_fixture(Path(os.path.realpath(td)))
        seed_old_backups(fx)
        pre_kill_snaps = {oid: _snap_dir(fx["dest"] / oid) for oid in OLD_IDS}
        cfg = write_cfg(fx, keep_backups=2)
        hit_out = fx["root"] / "kill-hit.json"
        ctrl = {
            "mode": "kill",
            "script": str(SCRIPT),
            "cfg": str(cfg),
            "dest": str(fx["dest"]),
            "now": BASE_TIME,
            "kill_at": idx,
            "hit_out": str(hit_out),
            "ignore_paths": [str(hit_out)],
        }
        proc, timed = run_harness(ctrl, fx, timeout=20)
        if timed or proc is None:
            return make_row("kill-rerun", label, 0, False, "killed run timed out")
        if proc.returncode != -signal.SIGKILL:
            return make_row("kill-rerun", label, 0, False, f"expected SIGKILL, got rc={proc.returncode}")
        if not hit_out.is_file():
            return make_row("kill-rerun", label, 0, False, "kill hit marker missing (SIGKILL not verified)")
        try:
            hit = json.loads(hit_out.read_text(encoding="utf-8"))
        except ValueError as exc:
            return make_row("kill-rerun", label, 0, False, f"kill hit marker corrupt: {exc}")
        if hit.get("idx") != idx or hit.get("event") != ev["event"]:
            return make_row("kill-rerun", label, 0, False, f"kill hit mismatch: got {hit} want idx={idx} event={ev['event']}")
        hit_out.unlink(missing_ok=True)
        errs: list[str] = []
        # Check killed run never wrote ok=True for unfinished BASE_RUN_ID.
        if fx["receipt"].is_file():
            try:
                rec_after_kill = json.loads(fx["receipt"].read_text(encoding="utf-8"))
                if rec_after_kill.get("ok") is True and rec_after_kill.get("run_id") == BASE_RUN_ID:
                    rerrs = verify_restore(fx["dest"] / BASE_RUN_ID, fx, check_lock=False)
                    if rerrs:
                        errs.append(f"receipt lied ok=True after kill: {'; '.join(rerrs)}")
            except ValueError:
                pass
        # Major 3: verify complete expected pre-rerun backup set and pre-kill snapshots BEFORE rerunning.
        pre_completed = sorted(p.name for p in fx["dest"].iterdir() if RUN_DIR_RE.fullmatch(p.name) and p.is_dir())
        if idx <= rename_final_idx:
            want_pre = sorted(OLD_IDS)
            if pre_completed != want_pre:
                errs.append(f"pre-rerun completed mismatch (idx<={rename_final_idx}): got {pre_completed} want {want_pre}")
            for oid in OLD_IDS:
                if not (fx["dest"] / oid).is_dir():
                    errs.append(f"pre-rerun old backup missing: {oid}")
                elif _snap_dir(fx["dest"] / oid) != pre_kill_snaps[oid]:
                    errs.append(f"pre-rerun old backup modified: {oid}")
            kept_old = OLD_IDS[1]
            kept_old_snap = pre_kill_snaps[kept_old]
        elif idx <= prune_worker_idx:
            want_pre = sorted([*OLD_IDS, BASE_RUN_ID])
            if pre_completed != want_pre:
                errs.append(f"pre-rerun completed mismatch (idx<={prune_worker_idx}): got {pre_completed} want {want_pre}")
            for oid in OLD_IDS:
                if not (fx["dest"] / oid).is_dir():
                    errs.append(f"pre-rerun old backup missing: {oid}")
                elif _snap_dir(fx["dest"] / oid) != pre_kill_snaps[oid]:
                    errs.append(f"pre-rerun old backup modified: {oid}")
            if not (fx["dest"] / BASE_RUN_ID).is_dir():
                return make_row("kill-rerun", label, 0, False, f"expected {BASE_RUN_ID} present before rerun (idx>{rename_final_idx})")
            errs.extend(verify_restore(fx["dest"] / BASE_RUN_ID, fx, check_lock=False))
            kept_old = BASE_RUN_ID
            kept_old_snap = _snap_dir(fx["dest"] / BASE_RUN_ID)
        else:
            want_pre = sorted([OLD_IDS[1], BASE_RUN_ID])
            if pre_completed != want_pre:
                errs.append(f"pre-rerun completed mismatch (idx>{prune_worker_idx}): got {pre_completed} want {want_pre}")
            if not (fx["dest"] / OLD_IDS[1]).is_dir():
                errs.append(f"pre-rerun old backup missing: {OLD_IDS[1]}")
            elif _snap_dir(fx["dest"] / OLD_IDS[1]) != pre_kill_snaps[OLD_IDS[1]]:
                errs.append(f"pre-rerun old backup modified: {OLD_IDS[1]}")
            if not (fx["dest"] / BASE_RUN_ID).is_dir():
                return make_row("kill-rerun", label, 0, False, f"expected {BASE_RUN_ID} present before rerun (idx>{prune_worker_idx})")
            errs.extend(verify_restore(fx["dest"] / BASE_RUN_ID, fx, check_lock=False))
            kept_old = BASE_RUN_ID
            kept_old_snap = _snap_dir(fx["dest"] / BASE_RUN_ID)
        # Re-run up to 3 rounds without cleaning anything.
        recovered = False
        rounds_used = 0
        final_run_id = None
        for r in range(1, 4):
            rounds_used = r
            now_r = f"2026-12-27T09:{r * 5:02d}:00+08:00"
            res = run_cli(cfg, now_r, fx, timeout=30)
            if res.returncode == 0:
                rec = json.loads(fx["receipt"].read_text(encoding="utf-8"))
                if rec.get("ok") is True:
                    recovered = True
                    final_run_id = rec.get("run_id")
                    break
        if not recovered or not final_run_id:
            return make_row("kill-rerun", label, rounds_used, False, f"did not recover in {rounds_used} rounds")
        errs.extend(verify_restore(fx["dest"] / final_run_id, fx))
        leftover_running = sorted(p.name for p in fx["dest"].iterdir() if RUNNING_DIR_RE.fullmatch(p.name))
        if leftover_running:
            errs.append(f"leftover -RUNNING: {leftover_running}")
        leftover_failed = sorted(p.name for p in fx["dest"].iterdir() if FAILED_DIR_RE.fullmatch(p.name))
        if leftover_failed:
            errs.append(f"leftover -FAILED: {leftover_failed}")
        want = sorted([kept_old, final_run_id])
        completed = sorted(p.name for p in fx["dest"].iterdir() if RUN_DIR_RE.fullmatch(p.name) and p.is_dir())
        if completed != want:
            errs.append(f"completed dirs mismatch: got {completed} want {want}")
        if (fx["dest"] / kept_old).is_dir():
            if _snap_dir(fx["dest"] / kept_old) != kept_old_snap:
                errs.append(f"kept backup {kept_old} contents changed during rerun")
        else:
            errs.append(f"kept backup {kept_old} vanished after rerun")
        errs.extend(_verify_minimal_index(fx, final_run_id))
        return make_row("kill-rerun", label, rounds_used, not errs, "; ".join(errs) or "ok")


def case_double_run_same_day() -> dict:
    with tempfile.TemporaryDirectory(prefix="dr-dbl-", dir=_internal_temp_base()) as td:
        fx = make_fixture(Path(os.path.realpath(td)))
        cfg = write_cfg(fx, keep_backups=4)
        r1 = run_cli(cfg, "2026-12-27T09:00:00+08:00", fx)
        if r1.returncode != 0:
            return make_row("double-run-same-day", "-", 1, False, f"run1 failed: {r1.stderr[:120]}")
        d1 = fx["dest"] / "2026-12-27-090000"
        snap1 = {p.name: sha256_file(p) for p in sorted(d1.iterdir()) if p.is_file()}
        r2 = run_cli(cfg, "2026-12-27T10:00:00+08:00", fx)
        if r2.returncode != 0:
            return make_row("double-run-same-day", "-", 2, False, f"run2 failed: {r2.stderr[:120]}")
        d2 = fx["dest"] / "2026-12-27-100000"
        errs = []
        after1 = {p.name: sha256_file(p) for p in sorted(d1.iterdir()) if p.is_file()}
        if after1 != snap1:
            errs.append("first backup modified by second run")
        errs.extend(verify_restore(d1, fx))
        errs.extend(verify_restore(d2, fx))
        return make_row("double-run-same-day", "-", 2, not errs, "; ".join(errs) or "ok")


def case_source_bad_then_good() -> dict:
    with tempfile.TemporaryDirectory(prefix="dr-badgood-", dir=_internal_temp_base()) as td:
        fx = make_fixture(Path(os.path.realpath(td)))
        seed_old_backups(fx)
        cfg = write_cfg(fx, keep_backups=2)
        src_data = fx["src"] / "資料"
        hidden = fx["root"] / "資料.hidden"
        src_data.rename(hidden)
        r1 = run_cli(cfg, "2026-12-27T09:00:00+08:00", fx)
        errs = []
        if r1.returncode == 0:
            errs.append("bad source returned rc=0")
        rec1 = json.loads(fx["receipt"].read_text(encoding="utf-8"))
        if rec1.get("ok") is not False:
            errs.append(f"bad source receipt ok={rec1.get('ok')!r}")
        for oid in OLD_IDS:
            if not (fx["dest"] / oid).is_dir():
                errs.append(f"old backup deleted on failure: {oid}")
        lock_err = check_lock_free(fx["dest"], fx["root"])
        if lock_err:
            errs.append(lock_err)
        hidden.rename(src_data)
        r2 = run_cli(cfg, "2026-12-27T09:10:00+08:00", fx)
        if r2.returncode != 0:
            errs.append(f"recovery run failed: {r2.stderr[:120]}")
        else:
            errs.extend(verify_restore(fx["dest"] / "2026-12-27-091000", fx))
        return make_row("source-bad-then-good", "-", 2, not errs, "; ".join(errs) or "ok")


def case_source_vanished_mid_read() -> dict:
    with tempfile.TemporaryDirectory(prefix="dr-vanish-", dir=_internal_temp_base()) as td:
        fx = make_fixture(Path(os.path.realpath(td)))
        cfg = write_cfg(fx, keep_backups=4)
        vanish_rel = "資料/nested/note.txt"
        expected_files = {k: v for k, v in fx["files"].items() if k != vanish_rel}
        ctrl = {
            "mode": "vanished_mid_read",
            "script": str(SCRIPT),
            "cfg": str(cfg),
            "dest": str(fx["dest"]),
            "now": BASE_TIME,
            "vanish_target": str(fx["src"] / vanish_rel),
            "ignore_paths": [],
        }
        proc, timed = run_harness(ctrl, fx, timeout=25)
        if timed or proc is None or proc.returncode != 0:
            return make_row("source-vanished-mid-read", "-", 1, False, f"timed={timed} rc={None if proc is None else proc.returncode}")
        errs = []
        rec = json.loads(fx["receipt"].read_text(encoding="utf-8"))
        pkg_rec = next(p for p in rec["packages"] if p["name"] == "data-pkg")
        if vanish_rel not in pkg_rec.get("vanished", []):
            errs.append(f"vanished missing from receipt: {pkg_rec.get('vanished')!r}")
        day_dir = fx["dest"] / BASE_RUN_ID
        man = json.loads((day_dir / "data-pkg.manifest.json").read_text(encoding="utf-8"))
        if vanish_rel not in man.get("vanished", []):
            errs.append(f"vanished missing from manifest: {man.get('vanished')!r}")
        errs.extend(verify_restore(day_dir, fx, expected_files=expected_files))
        return make_row("source-vanished-mid-read", "-", 1, not errs, "; ".join(errs) or "ok")


def _case_dest_list(case_name: str, mode: str) -> dict:
    with tempfile.TemporaryDirectory(prefix=f"dr-{case_name}-", dir=_internal_temp_base()) as td:
        fx = make_fixture(Path(os.path.realpath(td)))
        unwritable = case_name.endswith("-unwritable")
        refuse_m4 = case_name == "dest-list-hang-no-baseline-refuse"
        cfg = write_cfg(fx, keep_backups=2, notify_over_backups=1, dest_list_timeout_sec=1)
        seed_old_backups(fx)
        if case_name in ("dest-list-hang-local-index", "dest-list-eintr-local-index"):
            r1 = run_cli(cfg, "2026-12-21T09:00:00+08:00", fx)
            if r1.returncode != 0:
                return make_row(case_name, "-", 1, False, f"warmup run failed: {r1.stderr[:120]}")
            fx["receipt"].write_text(json.dumps({"tool": "jcv-drive-backup", "ok": False, "result": "failed"}), encoding="utf-8")
        elif case_name == "dest-list-hang-first-upgrade-last-json":
            r1 = run_cli(cfg, "2026-12-21T09:00:00+08:00", fx)
            if r1.returncode != 0:
                return make_row(case_name, "-", 1, False, f"warmup run failed: {r1.stderr[:120]}")
            fx["index"].unlink(missing_ok=True)
        elif refuse_m4:
            fx["receipt"].write_text(json.dumps({"tool": "jcv-drive-backup", "ok": False, "result": "failed"}), encoding="utf-8")
        old_before = sorted(p.name for p in fx["dest"].iterdir() if RUN_DIR_RE.fullmatch(p.name))
        old_snaps = {oid: _snap_dir(fx["dest"] / oid) for oid in old_before}
        state_out = fx["root"] / "state.json"
        ctrl = {
            "mode": mode,
            "script": str(SCRIPT),
            "cfg": str(cfg),
            "dest": str(fx["dest"]),
            "now": BASE_TIME,
            "fail_mkdir": unwritable,
            "state_out": str(state_out),
            "ignore_paths": [str(state_out)],
        }
        proc, timed = run_harness(ctrl, fx, timeout=12)
        state = json.loads(state_out.read_text(encoding="utf-8")) if state_out.is_file() else {}
        if timed or proc is None:
            return make_row(case_name, mode, 1, False, "hung past timeout")
        errs: list[str] = []
        rec = json.loads(fx["receipt"].read_text(encoding="utf-8")) if fx["receipt"].is_file() else {}
        for oid in old_before:
            if not (fx["dest"] / oid).is_dir():
                errs.append(f"old backup deleted: {oid}")
            elif _snap_dir(fx["dest"] / oid) != old_snaps[oid]:
                errs.append(f"old backup modified: {oid}")
        lock_err = check_lock_free(fx["dest"], fx["root"])
        if lock_err:
            errs.append(lock_err)
        if state.get("list_calls", 0) < 2:
            errs.append(f"expected retry (list_calls>=2), got {state.get('list_calls')}")
        warnings = rec.get("warnings") or []
        if not any(LOCAL_WARN_TOKEN in str(w) for w in warnings):
            errs.append(f"warnings missing '{LOCAL_WARN_TOKEN}': {warnings!r}")
        if unwritable or refuse_m4:
            if proc.returncode == 0 or rec.get("ok") is not False:
                errs.append(f"expected failure, got rc={proc.returncode} ok={rec.get('ok')!r}")
            if state.get("build_tar_called") or state.get("build_bundles_called"):
                errs.append("packaging ran despite pre-check failure")
            if unwritable and LIST_FAIL_TOKEN not in str(rec.get("error", "")):
                errs.append(f"error missing '{LIST_FAIL_TOKEN}': {rec.get('error')!r}")
            if refuse_m4:
                pkg_errs = " ".join(str(p.get("error", "")) for p in rec.get("packages") or [])
                if "--accept-shrink" not in pkg_errs:
                    errs.append(f"missing --accept-shrink hint: {pkg_errs!r}")
        else:
            if proc.returncode != 0 or rec.get("ok") is not True:
                errs.append(f"expected ok=True fallback, got rc={proc.returncode} err={rec.get('error')!r}")
            if rec.get("backup_count") is not None or rec.get("over_limit") is not None:
                errs.append(f"expected backup_count=None over_limit=None, got {rec.get('backup_count')}/{rec.get('over_limit')}")
            if rec.get("pruned"):
                errs.append(f"must not prune when cloud list failed: {rec.get('pruned')!r}")
            errs.extend(verify_restore(fx["dest"] / BASE_RUN_ID, fx))
            errs.extend(_verify_minimal_index(fx, BASE_RUN_ID))
        return make_row(case_name, mode, 1, not errs, "; ".join(errs) or "ok")


def case_corrupt_index_cloud_ok() -> dict:
    with tempfile.TemporaryDirectory(prefix="dr-coridx-", dir=_internal_temp_base()) as td:
        fx = make_fixture(Path(os.path.realpath(td)))
        cfg = write_cfg(fx, keep_backups=None, notify_over_backups=5)
        fx["index"].parent.mkdir(parents=True, exist_ok=True)
        fx["index"].write_text("{corrupt", encoding="utf-8")
        r = run_cli(cfg, BASE_TIME, fx)
        errs = []
        if r.returncode != 0:
            errs.append(f"failed on corrupt local index: {r.stderr[:120]}")
        else:
            rec = json.loads(fx["receipt"].read_text(encoding="utf-8"))
            if not any("已當成沒有" in str(w) for w in rec.get("warnings") or []):
                errs.append("missing corrupt index warning")
            errs.extend(verify_restore(fx["dest"] / BASE_RUN_ID, fx))
            errs.extend(_verify_minimal_index(fx, BASE_RUN_ID))
        return make_row("dest-list-corrupt-index-cloud-ok", "-", 1, not errs, "; ".join(errs) or "ok")


def case_b2_unverified_retained_no_prune() -> dict:
    with tempfile.TemporaryDirectory(prefix="dr-b2-", dir=_internal_temp_base()) as td:
        fx = make_fixture(Path(os.path.realpath(td)))
        seed_old_backups(fx)
        existing_failed = fx["dest"] / "2026-12-10-090000-FAILED"
        existing_failed.mkdir()
        cfg = write_cfg(fx, keep_backups=2)
        env = make_fake_drive_tools(fx["bin"])
        env["HOME"] = str(fx["root"])
        env["TMPDIR"] = _internal_temp_base()
        # Override xattr so retained backup 2026-12-20-090000 fails upload verification.
        _write_exec(
            fx["bin"] / "xattr",
            "#!/bin/sh\n"
            "case \"$3\" in\n"
            "  *2026-12-20-090000*) exit 1 ;;\n"
            "esac\n"
            f"echo '{FAKE_ID}'\nexit 0\n",
        )
        r = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--config", str(cfg), "--now", BASE_TIME],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        errs = []
        if r.returncode != 0:
            errs.append(f"run failed: {r.stderr[:120]}")
        else:
            rec = json.loads(fx["receipt"].read_text(encoding="utf-8"))
            if rec.get("pruned"):
                errs.append(f"should not prune when retained backup unverified: {rec.get('pruned')}")
            if rec.get("cleaned_failed"):
                errs.append(f"should not clean -FAILED when retained backup unverified: {rec.get('cleaned_failed')}")
            if not (fx["dest"] / OLD_IDS[0]).is_dir():
                errs.append(f"oldest backup deleted despite unverified retained backup: {OLD_IDS[0]}")
            if not existing_failed.is_dir():
                errs.append("existing -FAILED dir deleted despite unverified retained backup")
            if not any("上傳狀態未確認" in str(w) for w in rec.get("warnings") or []):
                errs.append(f"missing B2 warning: {rec.get('warnings')}")
            errs.extend(verify_restore(fx["dest"] / BASE_RUN_ID, fx))
        return make_row("b2-unverified-retained-no-prune", "-", 1, not errs, "; ".join(errs) or "ok")


def case_prune_worker_hang() -> dict:
    with tempfile.TemporaryDirectory(prefix="dr-pwhang-", dir=_internal_temp_base()) as td:
        fx = make_fixture(Path(os.path.realpath(td)))
        seed_old_backups(fx)
        old_snaps = {oid: _snap_dir(fx["dest"] / oid) for oid in OLD_IDS}
        existing_failed = fx["dest"] / "2026-12-10-090000-FAILED"
        existing_failed.mkdir()
        cfg = write_cfg(fx, keep_backups=2, notify_over_backups=1)
        ctrl = {"mode": "prune_worker_hang", "script": str(SCRIPT), "cfg": str(cfg), "dest": str(fx["dest"]), "now": BASE_TIME, "ignore_paths": []}
        proc, timed = run_harness(ctrl, fx, timeout=15)
        if timed or proc is None:
            return make_row("prune-worker-hang", "worker sleep 60s", 1, False, "main hung past timeout")
        errs: list[str] = []
        rec = json.loads(fx["receipt"].read_text(encoding="utf-8")) if fx["receipt"].is_file() else {}
        if proc.returncode != 0 or rec.get("ok") is not True:
            errs.append(f"expected ok=True, got rc={proc.returncode} ok={rec.get('ok')!r}")
        if not any("這次沒清舊份" in str(w) for w in rec.get("warnings") or []):
            errs.append(f"missing '這次沒清舊份' warning: {rec.get('warnings')!r}")
        if rec.get("backup_count") is not None or rec.get("over_limit") is not None:
            errs.append(f"expected None counts, got {rec.get('backup_count')}/{rec.get('over_limit')}")
        for oid in OLD_IDS:
            if not (fx["dest"] / oid).is_dir() or _snap_dir(fx["dest"] / oid) != old_snaps[oid]:
                errs.append(f"old backup altered: {oid}")
        if not existing_failed.is_dir():
            errs.append("existing -FAILED dir deleted despite hung worker")
        lock_err = check_lock_free(fx["dest"], fx["root"])
        if lock_err:
            errs.append(lock_err)
        errs.extend(verify_restore(fx["dest"] / BASE_RUN_ID, fx))
        errs.extend(_verify_minimal_index(fx, BASE_RUN_ID))
        return make_row("prune-worker-hang", "worker sleep 60s", 1, not errs, "; ".join(errs) or "ok")


def case_prune_worker_killed_midway() -> dict:
    with tempfile.TemporaryDirectory(prefix="dr-pwkill-", dir=_internal_temp_base()) as td:
        fx = make_fixture(Path(os.path.realpath(td)))
        seed_old_backups(fx)
        before_old0_files = sorted(p.name for p in (fx["dest"] / OLD_IDS[0]).iterdir() if p.is_file())
        keep_snap = _snap_dir(fx["dest"] / OLD_IDS[1])
        existing_failed = fx["dest"] / "2026-12-10-090000-FAILED"
        existing_failed.mkdir()
        cfg = write_cfg(fx, keep_backups=2, notify_over_backups=5)
        hit_out = fx["root"] / "pw-hit.json"
        ctrl = {
            "mode": "prune_worker_kill_midway",
            "script": str(SCRIPT),
            "cfg": str(cfg),
            "dest": str(fx["dest"]),
            "now": BASE_TIME,
            "hit_out": str(hit_out),
            "target_token": f"{OLD_IDS[0]}-FAILED",
            "ignore_paths": [str(hit_out)],
        }
        proc, timed = run_harness(ctrl, fx, timeout=20)
        if timed or proc is None:
            return make_row("prune-worker-killed-midway", "rmtree", 1, False, "run1 timed out")
        errs: list[str] = []
        if not hit_out.is_file():
            errs.append("worker kill hit marker missing")
        rec1 = json.loads(fx["receipt"].read_text(encoding="utf-8")) if fx["receipt"].is_file() else {}
        if proc.returncode != 0 or rec1.get("ok") is not True:
            errs.append(f"run1 expected ok=True, got rc={proc.returncode} ok={rec1.get('ok')!r}")
        if not any("這次沒清舊份" in str(w) for w in rec1.get("warnings") or []):
            errs.append(f"run1 missing '這次沒清舊份' warning: {rec1.get('warnings')!r}")
        if rec1.get("backup_count") is not None or rec1.get("over_limit") is not None:
            errs.append(f"run1 expected None counts, got {rec1.get('backup_count')}/{rec1.get('over_limit')}")
        old0_failed = fx["dest"] / f"{OLD_IDS[0]}-FAILED"
        if not old0_failed.is_dir():
            errs.append(f"expected {OLD_IDS[0]}-FAILED left after midway kill")
        else:
            rem_files = sorted(p.name for p in old0_failed.iterdir() if p.is_file())
            if not (0 < len(rem_files) < len(before_old0_files)):
                errs.append(f"m2 expected partial deletion inside {old0_failed.name}: remaining={len(rem_files)} before={len(before_old0_files)}")
        if not existing_failed.is_dir():
            errs.append("expected existing -FAILED left after midway kill")
        if not (fx["dest"] / OLD_IDS[1]).is_dir() or _snap_dir(fx["dest"] / OLD_IDS[1]) != keep_snap:
            errs.append(f"{OLD_IDS[1]} altered after midway kill")
        lock_err = check_lock_free(fx["dest"], fx["root"])
        if lock_err:
            errs.append(lock_err)
        errs.extend(verify_restore(fx["dest"] / BASE_RUN_ID, fx))
        # Round 2 cleans both -FAILED dirs and prunes OLD_IDS[1]
        r2 = run_cli(cfg, "2026-12-27T09:05:00+08:00", fx, timeout=30)
        if r2.returncode != 0:
            errs.append(f"run2 failed: {r2.stderr[:120]}")
        else:
            leftover_failed = sorted(p.name for p in fx["dest"].iterdir() if FAILED_DIR_RE.fullmatch(p.name))
            if leftover_failed:
                errs.append(f"run2 leftover -FAILED: {leftover_failed}")
            completed = sorted(p.name for p in fx["dest"].iterdir() if RUN_DIR_RE.fullmatch(p.name) and p.is_dir())
            if completed != [BASE_RUN_ID, "2026-12-27-090500"]:
                errs.append(f"run2 completed mismatch: {completed}")
            errs.extend(verify_restore(fx["dest"] / "2026-12-27-090500", fx))
            errs.extend(_verify_minimal_index(fx, "2026-12-27-090500"))
        return make_row("prune-worker-killed-midway", "worker rmtree", 2, not errs, "; ".join(errs) or "ok")


def case_prune_uncertain_receipt_keeps_failed() -> dict:
    with tempfile.TemporaryDirectory(prefix="dr-pwunc-", dir=_internal_temp_base()) as td:
        fx = make_fixture(Path(os.path.realpath(td)))
        seed_old_backups(fx)
        cfg = write_cfg(fx, keep_backups=2, notify_over_backups=5)
        # Warmup creates valid local .index.json so baseline check passes step 1.
        rw = run_cli(cfg, "2026-12-21T09:00:00+08:00", fx, timeout=30)
        if rw.returncode != 0:
            return make_row("prune-uncertain-receipt-keeps-failed", "-", 1, False, f"warmup failed: {rw.stderr[:120]}")
        unc_dir = fx["dest"] / "2026-12-22-090000"
        unc_dir.mkdir()
        (unc_dir / "backup-receipt.json").write_text("{corrupt", encoding="utf-8")
        existing_failed = fx["dest"] / "2026-12-10-090000-FAILED"
        existing_failed.mkdir()
        before_dirs = sorted(p.name for p in fx["dest"].iterdir() if RUN_DIR_RE.fullmatch(p.name) and p.is_dir())
        r = run_cli(cfg, BASE_TIME, fx, timeout=30)
        errs: list[str] = []
        if r.returncode != 0:
            errs.append(f"run failed: {r.stderr[:120]}")
        else:
            rec = json.loads(fx["receipt"].read_text(encoding="utf-8"))
            if rec.get("ok") is not True:
                errs.append(f"expected ok=True, got {rec.get('ok')!r}")
            if rec.get("pruned") or rec.get("cleaned_failed"):
                errs.append(f"must not delete anything on uncertain receipt: pruned={rec.get('pruned')} cleaned={rec.get('cleaned_failed')}")
            warns = rec.get("warnings") or []
            if not any("不確定" in str(w) and "本次不刪任何舊備份" in str(w) for w in warns):
                errs.append(f"missing uncertain warning: {warns!r}")
            for d in before_dirs:
                if not (fx["dest"] / d).is_dir():
                    errs.append(f"existing backup deleted: {d}")
            if not existing_failed.is_dir():
                errs.append("existing -FAILED dir deleted on uncertain receipt")
            errs.extend(verify_restore(fx["dest"] / BASE_RUN_ID, fx))
            errs.extend(_verify_minimal_index(fx, BASE_RUN_ID))
        return make_row("prune-uncertain-receipt-keeps-failed", "-", 1, not errs, "; ".join(errs) or "ok")


def case_kill_after_rename_before_confirmed_blocks_shrink() -> dict:
    with tempfile.TemporaryDirectory(prefix="dr-pendsh-", dir=_internal_temp_base()) as td:
        fx = make_fixture(Path(os.path.realpath(td)))
        data_bin = fx["src"] / "資料/nested/data.bin"
        data_bin.write_bytes(b"s" * 100)
        cfg = write_cfg(fx, keep_backups=None)
        r1 = run_cli(cfg, "2026-12-20T09:00:00+08:00", fx, timeout=30)
        if r1.returncode != 0:
            return make_row("kill-after-rename-before-confirmed-blocks-shrink", "-", 1, False, f"run1 failed: {r1.stderr[:120]}")
        # Grow source to 5000B, kill after rename to final_dir and before promoting pending -> confirmed
        data_bin.write_bytes(b"L" * 5000)
        hit_out = fx["root"] / "pend-hit.json"
        ctrl = {
            "mode": "kill_after_rename_before_confirmed",
            "script": str(SCRIPT),
            "cfg": str(cfg),
            "dest": str(fx["dest"]),
            "now": BASE_TIME,
            "run_id": BASE_RUN_ID,
            "hit_out": str(hit_out),
            "ignore_paths": [str(hit_out)],
        }
        proc, timed = run_harness(ctrl, fx, timeout=20)
        errs: list[str] = []
        if timed or proc is None or proc.returncode != -signal.SIGKILL:
            return make_row("kill-after-rename-before-confirmed-blocks-shrink", "promote confirmed", 1, False, f"expected SIGKILL, got timed={timed} rc={None if proc is None else proc.returncode}")
        if not hit_out.is_file():
            errs.append("kill hit marker missing")
        idx_mid = json.loads(fx["index"].read_text(encoding="utf-8")) if fx["index"].is_file() else {}
        conf_mid = idx_mid.get("confirmed") or {}
        if conf_mid.get("source") != "local_index" or not any(p.get("name") == "data-pkg" and p.get("source_bytes", 0) < 1000 for p in conf_mid.get("packages") or []):
            errs.append(f"unexpected confirmed slot after kill: {conf_mid}")
        if (idx_mid.get("pending") or {}).get("run_id") != BASE_RUN_ID:
            errs.append(f"unexpected pending slot after kill: {idx_mid.get('pending')}")
        # Shrink source back to 100B -> MUST be blocked by pending (5000B)
        data_bin.write_bytes(b"s" * 100)
        r3 = run_cli(cfg, "2026-12-27T09:05:00+08:00", fx, timeout=30)
        rec3 = json.loads(fx["receipt"].read_text(encoding="utf-8")) if fx["receipt"].is_file() else {}
        if r3.returncode == 0 or rec3.get("ok") is not False:
            errs.append(f"shrunk run unexpectedly passed: rc={r3.returncode}")
        else:
            pkg_errs = " ".join(str(p.get("error", "")) for p in rec3.get("packages") or [])
            if "shrunk" not in pkg_errs:
                errs.append(f"expected shrink error, got: {pkg_errs!r}")
        # Restore 5000B -> recovery run succeeds and clears pending
        data_bin.write_bytes(b"L" * 5000)
        fx["files"]["資料/nested/data.bin"] = b"L" * 5000
        r4 = run_cli(cfg, "2026-12-27T09:10:00+08:00", fx, timeout=30)
        if r4.returncode != 0:
            errs.append(f"recovery run failed: {r4.stderr[:120]}")
        else:
            errs.extend(verify_restore(fx["dest"] / "2026-12-27-091000", fx))
            errs.extend(_verify_minimal_index(fx, "2026-12-27-091000"))
        return make_row("kill-after-rename-before-confirmed-blocks-shrink", "promote confirmed", 3, not errs, "; ".join(errs) or "ok")


def case_post_success_receipt_rewrite_eio() -> dict:
    with tempfile.TemporaryDirectory(prefix="dr-pweio-", dir=_internal_temp_base()) as td:
        fx = make_fixture(Path(os.path.realpath(td)))
        seed_old_backups(fx)
        cfg = write_cfg(fx, keep_backups=2)
        ctrl = {
            "mode": "post_success_rewrite_eio",
            "script": str(SCRIPT),
            "cfg": str(cfg),
            "dest": str(fx["dest"]),
            "now": BASE_TIME,
            "receipt": str(fx["receipt"]),
            "ignore_paths": [],
        }
        proc, timed = run_harness(ctrl, fx, timeout=20)
        if timed or proc is None:
            return make_row("post-success-receipt-rewrite-eio", "3rd receipt write", 1, False, "timed out")
        errs: list[str] = []
        if proc.returncode != 0:
            errs.append(f"expected rc=0, got {proc.returncode}: {proc.stderr[:120]}")
        if "WARNING: post-success prune/receipt update failed" not in (proc.stderr or ""):
            errs.append(f"missing stderr warning: {proc.stderr[:120]!r}")
        rec = json.loads(fx["receipt"].read_text(encoding="utf-8")) if fx["receipt"].is_file() else {}
        if rec.get("ok") is not True or rec.get("result") != "ok":
            errs.append(f"ok receipt overwritten: ok={rec.get('ok')!r} result={rec.get('result')!r}")
        if len(rec.get("packages") or []) != len(PKG_NAMES):
            errs.append(f"packages corrupted: {rec.get('packages')!r}")
        lock_err = check_lock_free(fx["dest"], fx["root"])
        if lock_err:
            errs.append(lock_err)
        errs.extend(verify_restore(fx["dest"] / BASE_RUN_ID, fx))
        errs.extend(_verify_minimal_index(fx, BASE_RUN_ID))
        return make_row("post-success-receipt-rewrite-eio", "3rd receipt write", 1, not errs, "; ".join(errs) or "ok")


def run_existing_test(test_method: str, case_label: str) -> dict:
    old_tmpdir = os.environ.get("TMPDIR")
    os.environ["TMPDIR"] = _internal_temp_base()
    try:
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        loader = unittest.TestLoader()
        suite = loader.loadTestsFromName(f"test_drive_backup.DriveBackupTests.{test_method}")
        import io
        buf = io.StringIO()
        runner = unittest.TextTestRunner(stream=buf, verbosity=1)
        res = runner.run(suite)
        ok = res.wasSuccessful() and res.testsRun == 1
        detail = f"existing test: {test_method}" if ok else f"{test_method}: {buf.getvalue().strip()[-160:]}"
        return make_row(case_label, test_method, 1, ok, detail)
    finally:
        if old_tmpdir is None:
            os.environ.pop("TMPDIR", None)
        else:
            os.environ["TMPDIR"] = old_tmpdir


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
    print(f"VERSION macmini/drive-backup/drive_backup.py sha256={version_sha}")

    rows: list[dict] = []
    only = args.only

    def want(name: str) -> bool:
        return only is None or only == name

    if want("baseline"):
        rows.append(case_baseline())

    only_kill_idx = None
    if only and only.startswith("kill-") and only[5:].isdigit():
        only_kill_idx = int(only[5:])

    if want("kill-rerun") or only_kill_idx is not None:
        events = discover_events()
        rename_final_idx = next(
            (e["idx"] for e in events if e["event"] == "os.rename" and e["detail"] == f"{BASE_RUN_ID}-RUNNING->{BASE_RUN_ID}"),
            None,
        )
        prune_worker_idx = next(
            (e["idx"] for e in events if e["event"] == "subprocess.Popen" and "--prune-worker" in e["detail"]),
            None,
        )
        if rename_final_idx is None or prune_worker_idx is None:
            raise RuntimeError(f"missing boundary events: rename_final_idx={rename_final_idx} prune_worker_idx={prune_worker_idx}")
        if only_kill_idx is not None:
            sampled = [e for e in events if e["idx"] == only_kill_idx]
        else:
            sampled = sample_events(events, 60)
        print(f"AUDIT_EVENTS total={len(events)} sampled={len(sampled)} rename_final_idx={rename_final_idx} prune_worker_idx={prune_worker_idx}")
        for e in sampled:
            print(f"  SAMPLE #{e['idx']} {e['event']} {e['detail']}")
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {
                ex.submit(run_one_kill, e, rename_final_idx=rename_final_idx, prune_worker_idx=prune_worker_idx): e["idx"]
                for e in sampled
            }
            done_map = {}
            for fut in as_completed(futs):
                done_map[futs[fut]] = fut.result()
        for e in sampled:
            rows.append(done_map[e["idx"]])

    if want("double-run-same-day"):
        rows.append(case_double_run_same_day())
        rows.append(run_existing_test("test_same_second_rerun_never_touches_existing_final_dir", "same-second-rerun"))

    if want("source-bad-then-good"):
        rows.append(case_source_bad_then_good())

    if want("source-vanished-mid-read"):
        rows.append(case_source_vanished_mid_read())
        rows.append(run_existing_test("test_vanished_subdir_during_walk_and_files_before_tar", "vanished-subdir-existing"))

    dest_cases = [
        ("dest-list-hang-local-index", "dest_hang"),
        ("dest-list-hang-first-upgrade-last-json", "dest_hang"),
        ("dest-list-hang-no-baseline-refuse", "dest_hang"),
        ("dest-list-hang-unwritable", "dest_hang"),
        ("dest-list-eintr-local-index", "dest_eintr"),
        ("dest-list-eintr-unwritable", "dest_eintr"),
    ]
    for name, mode in dest_cases:
        if want(name) or (only == "dest-list-hang" and mode == "dest_hang") or (only == "dest-list-eintr" and mode == "dest_eintr"):
            rows.append(_case_dest_list(name, mode))

    if want("dest-list-corrupt-index-cloud-ok"):
        rows.append(case_corrupt_index_cloud_ok())

    if want("b2-unverified-retained-no-prune"):
        rows.append(case_b2_unverified_retained_no_prune())

    if want("prune-worker-hang"):
        rows.append(case_prune_worker_hang())

    if want("prune-worker-killed-midway"):
        rows.append(case_prune_worker_killed_midway())

    if want("prune-uncertain-receipt-keeps-failed"):
        rows.append(case_prune_uncertain_receipt_keeps_failed())

    if want("kill-after-rename-before-confirmed-blocks-shrink"):
        rows.append(case_kill_after_rename_before_confirmed_blocks_shrink())

    if want("post-success-receipt-rewrite-eio"):
        rows.append(case_post_success_receipt_rewrite_eio())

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
                    "version": {"file": "macmini/drive-backup/drive_backup.py", "sha256": version_sha},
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
