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
  --rollback          移除 ~/.zshenv 標記區段並移除已安裝腳本（逐 byte 還原原設定檔）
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
  if [ -x "/usr/bin/python3" ]; then
    PYTHON_BIN="/usr/bin/python3"
  elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python3)"
  else
    printf 'ERROR: python3 not found\n' >&2
    exit 1
  fi
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SOURCE_SCRIPT="${SCRIPT_DIR}/worker-tmpdir.zsh"

exec "$PYTHON_BIN" -I -B - "$MODE" "$TARGET_HOME" "$SSD_ROOT" "$SOURCE_SCRIPT" <<'PY'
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


def ensure_real_dir(path: Path, mode: int, label: str):
    st = refuse_symlink(path, label)
    if st is None:
        path.mkdir(mode=mode, parents=False, exist_ok=True)
        st = refuse_symlink(path, label)
    if st is None or not stat.S_ISDIR(st.st_mode):
        fail(f"{label} is not a directory: {path}")


def ensure_parent_dirs(install_dir: Path, target_home: Path):
    local_dir = target_home / ".local"
    share_dir = local_dir / "share"
    ensure_real_dir(local_dir, 0o755, ".local")
    ensure_real_dir(share_dir, 0o755, ".local/share")
    ensure_real_dir(install_dir, 0o755, "install dir")


def atomic_write_bytes(dest: Path, data: bytes, mode: int):
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.tmp.", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, dest)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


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


def run_apply(target_home: Path, source_script: Path):
    if not source_script.is_file() or source_script.is_symlink():
        fail(f"source script missing or invalid: {source_script}")
    source_bytes = source_script.read_bytes()

    st_home = refuse_symlink(target_home, "target home")
    if st_home is None or not stat.S_ISDIR(st_home.st_mode):
        fail(f"target home directory does not exist: {target_home}")

    install_dir = target_home / ".local" / "share" / "jcv-worker-tmpdir"
    installed_script = install_dir / "worker-tmpdir.zsh"
    backup_dir = install_dir / "backups"
    zshenv_path = target_home / ".zshenv"

    ensure_parent_dirs(install_dir, target_home)
    ensure_real_dir(backup_dir, 0o700, "backup dir")

    st_inst = refuse_symlink(installed_script, "installed script")
    if st_inst is not None and not stat.S_ISREG(st_inst.st_mode):
        fail(f"installed script path is not a regular file: {installed_script}")

    st_zshenv = refuse_symlink(zshenv_path, ".zshenv")
    if st_zshenv is not None and not stat.S_ISREG(st_zshenv.st_mode):
        fail(f".zshenv is not a regular file: {zshenv_path}")

    # Validate .zshenv markers BEFORE writing installed_script or backups so corrupted state fails closed atomically.
    if st_zshenv is None:
        orig_bytes = b""
        orig_mode = 0o644
        new_bytes = BLOCK_BYTES
    else:
        orig_bytes = zshenv_path.read_bytes()
        orig_mode = stat.S_IMODE(st_zshenv.st_mode)
        lines, span = find_marked_block(orig_bytes)
        if span is not None:
            start, end = span
            new_bytes = b"".join(lines[:start]) + BLOCK_BYTES + b"".join(lines[end + 1:])
        elif orig_bytes == b"" or orig_bytes.endswith(b"\n"):
            new_bytes = orig_bytes + BLOCK_BYTES
        else:
            new_bytes = orig_bytes + b"\n" + BLOCK_BYTES

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    script_changed = False
    if st_inst is None or installed_script.read_bytes() != source_bytes:
        if st_inst is not None:
            atomic_write_bytes(backup_dir / f"worker-tmpdir.zsh.{ts}.bak", installed_script.read_bytes(), 0o600)
        atomic_write_bytes(installed_script, source_bytes, 0o644)
        script_changed = True

    orig_snap = backup_dir / "zshenv.orig"
    orig_absent = backup_dir / "zshenv.orig.absent"
    refuse_symlink(orig_snap, "zshenv.orig")
    refuse_symlink(orig_absent, "zshenv.orig.absent")

    if not orig_snap.exists() and not orig_absent.exists():
        if st_zshenv is None:
            atomic_write_bytes(orig_absent, b"absent\n", 0o600)
        else:
            atomic_write_bytes(orig_snap, orig_bytes, 0o600)

    zshenv_changed = False
    if st_zshenv is None or orig_bytes != new_bytes:
        if st_zshenv is not None:
            atomic_write_bytes(backup_dir / f"zshenv.{ts}.bak", orig_bytes, 0o600)
        atomic_write_bytes(zshenv_path, new_bytes, orig_mode)
        zshenv_changed = True

    if script_changed or zshenv_changed:
        print(f"STATUS=APPLIED script_changed={int(script_changed)} zshenv_changed={int(zshenv_changed)}")
    else:
        print("STATUS=ALREADY_INSTALLED")
    sys.exit(0)


def run_rollback(target_home: Path):
    install_dir = target_home / ".local" / "share" / "jcv-worker-tmpdir"
    installed_script = install_dir / "worker-tmpdir.zsh"
    backup_dir = install_dir / "backups"
    zshenv_path = target_home / ".zshenv"

    refuse_symlink(target_home / ".local", ".local")
    refuse_symlink(target_home / ".local" / "share", ".local/share")
    refuse_symlink(install_dir, "install dir")
    st_inst = refuse_symlink(installed_script, "installed script")
    st_zshenv = refuse_symlink(zshenv_path, ".zshenv")

    zshenv_changed = False
    if st_zshenv is not None:
        if not stat.S_ISREG(st_zshenv.st_mode):
            fail(f".zshenv is not a regular file: {zshenv_path}")
        orig_bytes = zshenv_path.read_bytes()
        lines, span = find_marked_block(orig_bytes)
        if span is not None:
            start, end = span
            stripped = b"".join(lines[:start]) + b"".join(lines[end + 1:])

            if backup_dir.is_dir() and not backup_dir.is_symlink():
                ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                atomic_write_bytes(backup_dir / f"zshenv.pre-rollback.{ts}.bak", orig_bytes, 0o600)

            orig_snap = backup_dir / "zshenv.orig"
            orig_absent = backup_dir / "zshenv.orig.absent"
            if orig_snap.is_file() and not orig_snap.is_symlink():
                snap_bytes = orig_snap.read_bytes()
                if not snap_bytes.endswith(b"\n") and stripped == snap_bytes + b"\n":
                    stripped = snap_bytes

            if orig_absent.is_file() and not orig_absent.is_symlink() and stripped == b"":
                zshenv_path.unlink()
            else:
                atomic_write_bytes(zshenv_path, stripped, stat.S_IMODE(st_zshenv.st_mode))
            zshenv_changed = True

    script_removed = False
    if st_inst is not None:
        if not stat.S_ISREG(st_inst.st_mode):
            fail(f"installed script is not a regular file: {installed_script}")
        installed_script.unlink()
        script_removed = True

    if zshenv_changed or script_removed:
        print(f"STATUS=ROLLED_BACK zshenv_changed={int(zshenv_changed)} script_removed={int(script_removed)}")
    else:
        print("STATUS=ALREADY_ABSENT")
    sys.exit(0)


def main():
    mode, home_arg, ssd_arg, src_arg = sys.argv[1:5]
    target_home = Path(home_arg)
    ssd_root = Path(ssd_arg)
    source_script = Path(src_arg)

    if mode == "check":
        run_check(target_home, ssd_root, source_script)
    elif mode == "apply":
        run_apply(target_home, source_script)
    elif mode == "rollback":
        run_rollback(target_home)
    else:
        fail(f"unsupported mode: {mode}", code=2)


if __name__ == "__main__":
    main()
PY
