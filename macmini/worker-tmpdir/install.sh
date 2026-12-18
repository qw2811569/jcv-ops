#!/bin/bash
# 安裝、檢查或退回 macmini/worker-tmpdir（只操作 ~/.zshenv 標記區段與 ~/.local/share/jcv-worker-tmpdir/）。
set -u

MODE=""
TARGET_HOME="${HOME}"
SSD_ROOT="/Volumes/JCV-Projects"
PYTHON_BIN="${JCV_PYTHON_BIN:-}"

usage() {
  cat <<'EOF'
Usage: install.sh [--check | --apply | --rollback] [options]
  --check             唯讀檢查安裝狀態與 SSD 掛載（預設；不寫入任何檔案）
  --apply             備份並安裝 worker-tmpdir.zsh 至 ~/.local/share/jcv-worker-tmpdir/，更新 ~/.zshenv
  --rollback          退回最近一次有變更的安裝，保留標記外的使用者修改
  --home <dir>        目標 HOME 目錄（預設 $HOME，供隔離測試）
  --ssd-root <dir>    SSD 根目錄（預設 /Volumes/JCV-Projects，供檢查與測試）
  --python-bin <path> python3 執行檔路徑
EOF
}

set_mode() {
  local next_mode="$1"
  if [ -n "$MODE" ] && [ "$MODE" != "$next_mode" ]; then
    printf 'ERROR: conflicting modes: --%s and --%s\n' "$MODE" "$next_mode" >&2
    exit 2
  fi
  MODE="$next_mode"
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --check)
      set_mode "check"
      shift
      ;;
    --apply)
      set_mode "apply"
      shift
      ;;
    --rollback)
      set_mode "rollback"
      shift
      ;;
    --home)
      [ "$#" -ge 2 ] || { printf 'ERROR: --home requires an argument\n' >&2; exit 2; }
      TARGET_HOME="$2"
      shift 2
      ;;
    --ssd-root)
      [ "$#" -ge 2 ] || { printf 'ERROR: --ssd-root requires an argument\n' >&2; exit 2; }
      SSD_ROOT="$2"
      shift 2
      ;;
    --python-bin)
      [ "$#" -ge 2 ] || { printf 'ERROR: --python-bin requires an argument\n' >&2; exit 2; }
      PYTHON_BIN="$2"
      shift 2
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    *)
      printf 'ERROR: unknown argument: %s\n' "$1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [ -z "$MODE" ]; then
  MODE="check"
fi

if [ -z "$TARGET_HOME" ] || [ -z "$SSD_ROOT" ]; then
  printf 'ERROR: --home and --ssd-root must be non-empty\n' >&2
  exit 2
fi

if [ -z "$PYTHON_BIN" ]; then
  PINNED_PYTHON="/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14"
  PYTHON_BIN="$PINNED_PYTHON"
  if [ ! -x "$PYTHON_BIN" ]; then
    PYTHON_BIN="/usr/bin/python3"
    if [ ! -x "$PYTHON_BIN" ]; then
      PYTHON_BIN="$(command -v python3)" || { printf 'ERROR: python3 not found\n' >&2; exit 1; }
    fi
    printf 'WARNING: %s unavailable, using %s\n' "$PINNED_PYTHON" "$PYTHON_BIN" >&2
  fi
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SOURCE_SCRIPT="${SCRIPT_DIR}/worker-tmpdir.zsh"

exec "$PYTHON_BIN" -I -B - "$MODE" "$TARGET_HOME" "$SSD_ROOT" "$SOURCE_SCRIPT" <<'PY'
from contextlib import ExitStack
import json
import uuid
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import stat
import sys
import tempfile

MARKER_START = b"# >>> jcv-worker-tmpdir >>>"
MARKER_END = b"# <<< jcv-worker-tmpdir <<<"
BLOCK_BYTES = (
    b"# >>> jcv-worker-tmpdir >>>\n"
    b'if [[ -r "${HOME}/.local/share/jcv-worker-tmpdir/worker-tmpdir.zsh" && ! -L "${HOME}/.local/share/jcv-worker-tmpdir/worker-tmpdir.zsh" ]]; then\n'
    b'  source "${HOME}/.local/share/jcv-worker-tmpdir/worker-tmpdir.zsh"\n'
    b"fi\n"
    b"# <<< jcv-worker-tmpdir <<<\n"
)


def fail(msg, code=1):
    sys.stderr.write(f"ERROR: {msg}\n")
    sys.exit(code)


def refuse_symlink(path: Path, label: str):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        fail(f"{label} must not be a symlink: {path}")
    return st


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def find_marked_block(raw: bytes):
    lines = raw.splitlines(keepends=True)
    starts = [i for i, ln in enumerate(lines) if ln.rstrip(b"\r\n") == MARKER_START]
    ends = [i for i, ln in enumerate(lines) if ln.rstrip(b"\r\n") == MARKER_END]
    if not starts and not ends:
        return lines, None
    if len(starts) != 1 or len(ends) != 1 or ends[0] <= starts[0]:
        fail("corrupted or duplicate jcv-worker-tmpdir marker block in .zshenv")
    return lines, (starts[0], ends[0])


def check_ssd_mounted(ssd_root: Path) -> str:
    try:
        st_ssd = os.lstat(ssd_root)
    except FileNotFoundError:
        return "unmounted_missing"
    except OSError as exc:
        return f"error_{type(exc).__name__}"
    if stat.S_ISLNK(st_ssd.st_mode) or not stat.S_ISDIR(st_ssd.st_mode):
        return "not_a_dir"
    parent = ssd_root.parent
    try:
        st_parent = os.lstat(parent)
    except OSError as exc:
        return f"parent_error_{type(exc).__name__}"
    if st_ssd.st_dev == st_parent.st_dev:
        return "unmounted_same_fs"
    return "mounted"


def run_check(target_home: Path, ssd_root: Path, source_script: Path):
    if not source_script.is_file() or source_script.is_symlink():
        fail(f"source script missing or invalid: {source_script}")
    source_bytes = source_script.read_bytes()
    source_sha = sha256_bytes(source_bytes)

    install_dir = target_home / ".local" / "share" / "jcv-worker-tmpdir"
    installed_script = install_dir / "worker-tmpdir.zsh"
    zshenv_path = target_home / ".zshenv"

    refuse_symlink(target_home / ".local", ".local")
    refuse_symlink(target_home / ".local" / "share", ".local/share")
    refuse_symlink(install_dir, "install dir")
    st_inst = refuse_symlink(installed_script, "installed script")
    st_zshenv = refuse_symlink(zshenv_path, ".zshenv")

    if st_inst is None:
        script_status = "missing"
    elif not stat.S_ISREG(st_inst.st_mode):
        fail(f"installed script is not a regular file: {installed_script}")
    else:
        inst_bytes = installed_script.read_bytes()
        script_status = "match" if sha256_bytes(inst_bytes) == source_sha else "drift"

    if st_zshenv is None:
        zshenv_status = "missing"
    elif not stat.S_ISREG(st_zshenv.st_mode):
        fail(f".zshenv is not a regular file: {zshenv_path}")
    else:
        raw = zshenv_path.read_bytes()
        lines, span = find_marked_block(raw)
        if span is None:
            zshenv_status = "absent"
        else:
            block = b"".join(lines[span[0]:span[1] + 1])
            zshenv_status = "match" if block == BLOCK_BYTES else "drift"

    ssd_status = check_ssd_mounted(ssd_root)

    if script_status == "match" and zshenv_status == "match":
        overall = "INSTALLED"
        rc = 0
    elif script_status == "missing" and zshenv_status in ("missing", "absent"):
        overall = "NOT_INSTALLED"
        rc = 2
    elif script_status == "drift" or zshenv_status == "drift":
        overall = "DRIFT"
        rc = 2
    else:
        overall = "PARTIAL"
        rc = 2

    print(f"STATUS={overall}")
    print(f"script={script_status} ({installed_script})")
    print(f"zshenv_block={zshenv_status} ({zshenv_path})")
    print(f"ssd_mount={ssd_status} ({ssd_root})")
    sys.exit(rc)


def read_file(path):
    st = refuse_symlink(path, path.name)
    if st is None:
        return None
    if not stat.S_ISREG(st.st_mode):
        fail(f"not a regular file: {path}")
    return path.read_bytes(), stat.S_IMODE(st.st_mode)


def with_block(raw):
    lines, span = find_marked_block(raw)
    if span is not None:
        start, end = span
        return b"".join(lines[:start]) + BLOCK_BYTES + b"".join(lines[end + 1:])
    sep = b"\n" if raw and not raw.endswith(b"\n") else b""
    return raw + sep + BLOCK_BYTES


def restored_env(current, original, same_file):
    # Preserve deletions, replacements and edits outside the managed block.
    if current is None:
        return None
    raw, mode = current
    lines, span = find_marked_block(raw)
    if span is None:
        return current
    start, end = span
    if b"".join(lines[start:end + 1]) != BLOCK_BYTES:
        fail("managed .zshenv block edited since apply")
    before = original[0] if original else b""
    if raw == with_block(before) and same_file:
        return original
    old_lines, old_span = find_marked_block(before)
    old_block = b""
    if old_span:
        old_block = b"".join(old_lines[old_span[0]:old_span[1] + 1])
    return b"".join(lines[:start]) + old_block + b"".join(lines[end + 1:]), mode


def stage(path, data, mode, cleanup):
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp = Path(name)
    cleanup.callback(tmp.unlink, missing_ok=True)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fchmod(f.fileno(), mode)
        os.fsync(f.fileno())
    return tmp


def replace_all(changes, cleanup, staged_files=None):
    # Stage both directions before publishing. Hard links retain the exact
    # original inode for compensation without needing extra disk space on error.
    prepared = []
    for path, current, new in changes:
        if current == new:
            continue
        if staged_files and path in staged_files:
            staged = staged_files[path]
        else:
            staged = stage(path, *new, cleanup) if new is not None else None
        undo = None
        if current is not None:
            undo = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
            os.link(path, undo)
            cleanup.callback(undo.unlink, missing_ok=True)
        prepared.append((path, staged, undo))

    with ExitStack() as restore:
        for path, staged, undo in prepared:
            if staged is None:
                path.unlink()
            else:
                os.replace(staged, path)
            if undo is None:
                restore.callback(path.unlink)
            else:
                restore.callback(os.replace, undo, path)
        restore.pop_all()


def snapshot(backups, prefix, script, env, failed):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    folder = Path(tempfile.mkdtemp(prefix=f"{prefix}-{stamp}-", dir=backups))
    failed.callback(folder.rmdir)
    for name, item in (("zshenv", env), ("script", script)):
        path = folder / (name if item else name + ".absent")
        with path.open("xb") as stream:
            failed.callback(path.unlink)
            os.fchmod(stream.fileno(), 0o600)
            if item:
                stream.write(item[0])
            stream.flush()
            os.fsync(stream.fileno())
    return folder


def load_original(folder, name, mode):
    if mode is None:
        if read_file(folder / (name + ".absent")) is None:
            fail(f"missing absence record: {name}")
        return None
    item = read_file(folder / name)
    if item is None:
        fail(f"missing backup: {name}")
    return item[0], mode


def change(mode, home, source, failed, cleanup):
    local = home / ".local"
    install = local / "share" / "jcv-worker-tmpdir"
    backups = install / "backups"
    for path in (local, local / "share", install, backups):
        st = refuse_symlink(path, path.name)
        if st is None:
            if mode == "apply":
                path.mkdir(mode=0o700 if path == backups else 0o755)
                failed.callback(path.rmdir)
        elif not stat.S_ISDIR(st.st_mode):
            fail(f"not a directory: {path}")

    script_path = install / "worker-tmpdir.zsh"
    env_path = home / ".zshenv"
    active_path = backups / "last-apply.json"
    script = read_file(script_path)
    env = read_file(env_path)
    active = read_file(active_path)
    for legacy in ("zshenv.orig", "zshenv.orig.absent"):
        refuse_symlink(backups / legacy, legacy)

    if mode == "apply":
        src = read_file(source)
        if src is None:
            fail(f"missing source: {source}")
        new_script = script if script and script[0] == src[0] else (src[0], 0o644)
        raw, permissions = env or (b"", 0o644)
        new_env = (with_block(raw), permissions)
        if script == new_script and env == new_env:
            return "STATUS=ALREADY_INSTALLED"

        folder = snapshot(backups, "apply", script, env, failed)
        # Record the identity of the installed file before publication so a
        # later user-created file is never mistaken for an absent original.
        env_tmp = stage(env_path, *new_env, cleanup) if new_env != env else env_path
        st = env_tmp.stat()
        state = dict(folder=folder.name, script_mode=script and script[1],
                     env_mode=env and env[1], env_id=[st.st_dev, st.st_ino],
                     script_sha=sha256_bytes(new_script[0]))
        new_active = (json.dumps(state).encode(), 0o600)
        replace_all([(script_path, script, new_script), (env_path, env, new_env),
                     (active_path, active, new_active)], cleanup, {env_path: env_tmp})
        return f"STATUS=APPLIED script_changed={int(script != new_script)} zshenv_changed={int(env != new_env)}"

    if active is None:
        if script or (env and find_marked_block(env[0])[1]):
            fail("no current apply record; inspect legacy installation before rollback")
        return "STATUS=ALREADY_ABSENT"

    state = json.loads(active[0])
    name = state["folder"]
    if not name.startswith("apply-") or Path(name).name != name:
        fail("invalid apply record")
    folder = backups / name
    refuse_symlink(folder, "apply backup")
    old_script = load_original(folder, "script", state["script_mode"])
    old_env = load_original(folder, "zshenv", state["env_mode"])
    if script and sha256_bytes(script[0]) != state["script_sha"]:
        fail("installed script edited since apply")
    st = env_path.stat() if env else None
    same_file = st is not None and [st.st_dev, st.st_ino] == state["env_id"]
    new_env = restored_env(env, old_env, same_file)
    snapshot(backups, "pre-rollback", script, env, failed)
    replace_all([(env_path, env, new_env), (script_path, script, old_script),
                 (active_path, active, None)], cleanup)
    return f"STATUS=ROLLED_BACK zshenv_changed={int(env != new_env)} script_removed={int(bool(script) and not old_script)}"


def run_change(mode, home, source):
    st = refuse_symlink(home, "target home")
    if st is None or not stat.S_ISDIR(st.st_mode):
        fail(f"target home directory does not exist: {home}")
    lock = home / ".jcv-worker-tmpdir.lock"
    try:
        lock.mkdir(mode=0o700)
    except FileExistsError:
        fail(f"installer locked: {lock}")
    try:
        with ExitStack() as failed, ExitStack() as cleanup:
            result = change(mode, home, source, failed, cleanup)
            failed.pop_all()
    finally:
        lock.rmdir()
    print(result)


def main():
    mode, home_arg, ssd_arg, src_arg = sys.argv[1:5]
    target_home = Path(home_arg)
    ssd_root = Path(ssd_arg)
    source_script = Path(src_arg)

    if mode == "check":
        run_check(target_home, ssd_root, source_script)
    elif mode in ("apply", "rollback"):
        run_change(mode, target_home, source_script)
    else:
        fail(f"unsupported mode: {mode}", code=2)


if __name__ == "__main__":
    main()
PY
