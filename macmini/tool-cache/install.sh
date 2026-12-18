#!/bin/bash
# 安裝、檢查或移除 mac-mini 的 zsh 工具快取設定。
set -euo pipefail

pinned_python="/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14"
python_bin="$pinned_python"
if [[ ! -x "$python_bin" ]]; then
  python_bin=/usr/bin/python3
  if [[ ! -x "$python_bin" ]]; then
    python_bin=$(command -v python3) || { printf 'ERROR: python3 not found\n' >&2; exit 1; }
  fi
  printf 'WARNING: %s unavailable, using %s\n' "$pinned_python" "$python_bin" >&2
fi
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
exec "$python_bin" -I -B - "$script_dir/tool-cache.zsh" "$@" <<'PY'
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile

SSD = Path("/Volumes/JCV-Projects")
UID = os.geteuid()
START = b"# >>> jcv-tool-cache >>>"
END = b"# <<< jcv-tool-cache <<<"
CREATED = b"# jcv-tool-cache created .zshenv\n"
JOINED = b"# jcv-tool-cache added a final newline\n"
SOURCE_BLOCK = (
    b'if [[ -f "${HOME}/.local/share/jcv-tool-cache/tool-cache.zsh" &&\n'
    b'      -r "${HOME}/.local/share/jcv-tool-cache/tool-cache.zsh" &&\n'
    b'      -O "${HOME}/.local/share/jcv-tool-cache/tool-cache.zsh" &&\n'
    b'      ! -L "${HOME}/.local/share/jcv-tool-cache/tool-cache.zsh" ]]; then\n'
    b'  source "${HOME}/.local/share/jcv-tool-cache/tool-cache.zsh"\n'
    b"fi\n"
)
VARIABLES = (
    "npm_config_cache", "npm_config_devdir", "PIP_CACHE_DIR",
    "UV_CACHE_DIR", "BUN_INSTALL_CACHE_DIR", "HOMEBREW_CACHE", "COREPACK_HOME",
    "YARN_CACHE_FOLDER", "npm_config_store_dir", "PUPPETEER_CACHE_DIR",
    "HF_HUB_CACHE", "GOCACHE", "PLAYWRIGHT_BROWSERS_PATH",
)
LEGACY = (".npm", ".cache", "Library/Caches/pip", "Library/Caches/node-gyp",
          "Library/Caches/Homebrew", ".bun/install/cache")


def lstat(path, parent_fd=None):
    try:
        return os.stat(path, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def require_dir(path, info):
    if info is not None and (not stat.S_ISDIR(info.st_mode) or info.st_uid != UID):
        raise ValueError(f"必須是本人擁有的一般目錄: {path}")


def read_owned_file(path):
    info = lstat(path)
    if info is None:
        return None, 0o600
    if not stat.S_ISREG(info.st_mode) or info.st_uid != UID:
        raise ValueError(f"必須是本人擁有的一般檔案: {path}")
    return path.read_bytes(), stat.S_IMODE(info.st_mode)


def write_atomic(path, contents, mode):
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(contents)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def timestamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def backup(path, contents, action):
    dest = path / f"zshenv.{action}.{timestamp()}.bak"
    write_atomic(dest, contents, 0o600)
    print(f"zshenv_backup={dest}")


def marked_block(lines, name):
    start = f"# >>> {name} >>>".encode()
    end = f"# <<< {name} <<<".encode()
    starts = [i for i, line in enumerate(lines) if line.rstrip(b"\r\n") == start]
    ends = [i for i, line in enumerate(lines) if line.rstrip(b"\r\n") == end]
    if not starts and not ends:
        return None
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise ValueError(f".zshenv 的 {name} 標記缺漏、重複或順序錯誤")
    return starts[0], ends[0] + 1


def strip_block(raw):
    lines = (raw or b"").splitlines(keepends=True)
    span = marked_block(lines, "jcv-tool-cache")
    if span is None:
        return raw, False
    start, end = span
    before, after = b"".join(lines[:start]), b"".join(lines[end:])
    note = lines[start + 1]
    if note == CREATED and not before and not after:
        return None, True
    if note == JOINED and not after:
        before = before.removesuffix(b"\n")
    return before + after, True


def install_block(raw):
    lines = (raw or b"").splitlines(keepends=True)
    worker = marked_block(lines, "jcv-worker-tmpdir")
    position = worker[1] if worker else len(lines)
    before, after = b"".join(lines[:position]), b"".join(lines[position:])
    note = CREATED if raw is None else b""
    if before and not before.endswith(b"\n"):
        before += b"\n"
        note = JOINED
    return before + START + b"\n" + note + SOURCE_BLOCK + END + b"\n" + after


def mount_status(ssd):
    volume = lstat(ssd)
    if volume is None:
        return "unmounted_missing", None
    parent = lstat(ssd.parent)
    if parent is None or not stat.S_ISDIR(parent.st_mode) or not stat.S_ISDIR(volume.st_mode):
        return "invalid", None
    parent_device = str(parent.st_dev)
    if ssd != SSD and ssd.resolve() != SSD:
        parent_device = os.environ.get("JCV_TOOL_CACHE_FAKE_PARENT_DEV") or parent_device
    if str(volume.st_dev) == parent_device:
        return "unmounted_same_fs", None
    return "mounted", volume.st_dev


@contextmanager
def open_dir(path, parent_fd=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def ssd_dir(path, parent_fd, device, *, private):
    try:
        os.mkdir(path, 0o700, dir_fd=parent_fd)
    except FileExistsError:
        pass
    with open_dir(path, parent_fd) as fd:
        info = os.fstat(fd)
        if (info.st_dev != device or info.st_uid != UID
                or (private and stat.S_IMODE(info.st_mode) != 0o700)):
            raise ValueError(f"SSD 目錄裝置、擁有者或權限不符: {path}")
        yield fd


def link_state(path, expected, parent_fd=None):
    probe = path.name if parent_fd is not None else path
    info = lstat(probe, parent_fd)
    if info is None:
        return "missing", None
    if stat.S_ISLNK(info.st_mode):
        target = os.readlink(probe, dir_fd=parent_fd)
        path_target = os.path.normpath(path.parent / target)
        return ("match" if path_target == str(expected) else "foreign_link"), target
    return ("directory" if stat.S_ISDIR(info.st_mode) else "other_type"), None


def valid_ssd_target(path, device, *, private):
    if device is None:
        return False
    info = lstat(path)
    return (info is not None and stat.S_ISDIR(info.st_mode)
            and info.st_dev == device and info.st_uid == UID
            and (not private or stat.S_IMODE(info.st_mode) == 0o700))


def legacy_size(path):
    try:
        result = subprocess.run(["/usr/bin/du", "-sh", "--", str(path)],
                                capture_output=True, text=True, timeout=30)
        if result.returncode == 0:
            return result.stdout.split("\t", 1)[0].strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "unknown"


def lima_backups(caches):
    return sorted(caches.glob("lima.pre-jo15-*"))


def running_lima(ssd):
    # An alternate root may supply a fixture pgrep through PATH.
    pgrep = "/usr/bin/pgrep" if ssd.resolve() == SSD else shutil.which("pgrep")
    if pgrep is None:
        return "pgrep unavailable"
    for pattern in ("limactl", r"qemu.*|vz.*|lima.*|com\.apple\.Virtualization\.VirtualMachine"):
        result = subprocess.run([pgrep, "-x", pattern], capture_output=True, timeout=10)
        if result.returncode == 0:
            return f"limactl/qemu/vz 程序仍在執行 (PID {os.fsdecode(result.stdout).strip()!r})"
        if result.returncode != 1:
            return f"pgrep failed ({result.returncode})"
    return None


def apply_lima(caches, ssd):
    lima = caches / "lima"
    expected = ssd / "cache/tool/lima"
    mount, device = mount_status(ssd)
    if device is None:
        print(f"lima_link=skipped ({mount})")
        return False
    if not caches.exists():
        print(f"lima_link=skipped (缺少 {caches})")
        return False
    require_dir(caches.parent, lstat(caches.parent))
    with open_dir(caches) as caches_fd, open_dir(ssd) as ssd_fd:
        require_dir(caches, os.fstat(caches_fd))
        state, target = link_state(lima, expected, caches_fd)
        if state == "match":
            print(f"lima_link=match ({lima} -> {target})")
            return False
        if state not in ("missing", "directory"):
            print(f"lima_link=skipped ({state}: {target or lima})")
            return False
        if state == "directory":
            require_dir(lima, lstat("lima", caches_fd))
        if os.fstat(ssd_fd).st_dev != device:
            print("lima_link=skipped (SSD 掛載已變更)")
            return False

        reason = running_lima(ssd)
        if reason:
            print(f"lima_link=skipped ({reason})")
            return False

        with ssd_dir("cache", ssd_fd, device, private=False) as cache_fd:
            with ssd_dir("tool", cache_fd, device, private=True) as tool_fd:
                with ssd_dir("lima", tool_fd, device, private=True) as dest_fd:
                    if state == "directory" and os.listdir(dest_fd):
                        print(f"lima_link=skipped (目的地已有資料: {expected})")
                        return False

        old = None
        if state == "directory":
            old = f"lima.pre-jo15-{timestamp()}"
            if lstat(old, caches_fd) is not None:
                raise ValueError(f"Lima 備份已存在: {caches / old}")
            os.rename("lima", old, src_dir_fd=caches_fd, dst_dir_fd=caches_fd)
        try:
            os.symlink(expected, "lima", dir_fd=caches_fd)
        except OSError:
            if old and lstat("lima", caches_fd) is None:
                os.rename(old, "lima", src_dir_fd=caches_fd, dst_dir_fd=caches_fd)
            elif old:
                print(f"lima_backup={caches / old} ({legacy_size(caches / old)})")
            raise

        print(f"lima_link=created ({lima} -> {expected})")
        if old:
            print(f"lima_backup={caches / old} ({legacy_size(caches / old)})")
        return True


def show_restore(caches, ssd):
    lima = caches / "lima"
    state, target = link_state(lima, ssd / "cache/tool/lima")
    if state != "match":
        return
    link = shlex.quote(str(lima))
    expected = shlex.quote(target)
    guard = f'[ -L {link} ] && [ "$(readlink {link})" = {expected} ]'
    backups = [path for path in lima_backups(caches)
               if path.is_dir() and not path.is_symlink()]
    print("lima_link=kept（停止 Lima 後，需要還原時執行）")
    if not backups:
        print(f"  {guard} && unlink {link}")
    for path in backups:
        source = shlex.quote(str(path))
        print(f"  {guard} && [ -d {source} ] && [ ! -L {source} ] && unlink {link} && mv {source} {link}")


def zsh_values(home, ssd):
    zsh = "/bin/zsh" if Path("/bin/zsh").is_file() else shutil.which("zsh")
    if zsh is None:
        return {}
    env = dict(os.environ, HOME=str(home), ZDOTDIR=str(home),
               JCV_TOOL_CACHE_SSD_ROOT=str(ssd), JCV_TOOL_CACHE_READONLY_CHECK="1")
    for name in VARIABLES:
        env.pop(name, None)
    # JO-12 does not allocate a temporary directory for this diagnostic shell.
    env.pop("HERDR_BROWSER_TASK", None)
    command = "builtin printf '%s\\0' jcv-tool-cache-values " + " ".join(
        '"${%s+x}" "${%s-}"' % (name, name) for name in VARIABLES
    )
    try:
        result = subprocess.run([zsh, "-c", command], env=env, capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    count = 2 * len(VARIABLES)
    fields = result.stdout.split(b"\0")
    if result.returncode or len(fields) < count + 2 or not fields[-count - 2].endswith(b"jcv-tool-cache-values"):
        return {}
    data = fields[-count - 1:-1]
    return {name: os.fsdecode(value) if present == b"x" else None
            for name, present, value in zip(VARIABLES, data[::2], data[1::2])}


def on_ssd(value, ssd, device):
    if not value or device is None or not Path(value).is_absolute():
        return False
    try:
        resolved = Path(value).resolve(strict=True)
        mount = ssd.resolve()
        return (resolved.is_dir() and (resolved == mount or mount in resolved.parents)
                and resolved.stat().st_dev == device)
    except (OSError, RuntimeError, ValueError):
        return False


def run_check(home, ssd, caches, raw, desired, has_block, current, source):
    block_status = "match" if raw == desired else "drift" if has_block else "absent"
    script_status = "missing" if current is None else "match" if current == source else "drift"
    mount, device = mount_status(ssd)
    print(f"zshenv_block={block_status}")
    print(f"script={script_status}")
    print(f"ssd_mount={mount} ({ssd})")

    values = zsh_values(home, ssd)
    variables_ok = bool(values)
    for name in VARIABLES:
        value = values.get(name)
        good = on_ssd(value, ssd, device)
        variables_ok &= good
        shown = repr(value) if value is not None else "<unset>" if values else "<unavailable>"
        print(f"{name}={shown} ssd={'yes' if good else 'no'}")

    links_ok = True
    for name, destination in (("lima", ssd / "cache/tool/lima"),
                              ("ms-playwright", ssd / "cache/ms-playwright")):
        state, target = link_state(caches / name, destination)
        if state == "match" and not valid_ssd_target(destination, device, private=name == "lima"):
            state = "target_invalid"
        links_ok &= state == "match"
        print(f"{name}_link={state}" + (f" (-> {target!r})" if target is not None else ""))

    old_paths = [home / name for name in LEGACY] + sorted(caches.glob("lima*.pre-jo15-*"))
    for path in old_paths:
        print(f"legacy={path} size={legacy_size(path) if lstat(path) is not None else 'missing'}")
    if raw == desired and script_status == "match" and device is not None and variables_ok and links_ok:
        print("STATUS=INSTALLED")
        return 0
    if not has_block and current is None and values and mount != "invalid":
        print("STATUS=NOT_INSTALLED")
        return 2
    print("STATUS=PARTIAL")
    return 1


def run(args, source_path):
    home = Path(os.path.abspath(args.home))
    ssd = Path(os.path.abspath(args.ssd_root))
    if ssd == Path("/"):
        raise ValueError("SSD 路徑不可為 /")
    dirs = [home / ".local", home / ".local/share", home / ".local/share/jcv-tool-cache"]
    backups = dirs[-1] / "backups"
    installed = dirs[-1] / "tool-cache.zsh"
    zshenv = home / ".zshenv"
    caches = home / "Library/Caches"
    with open_dir(home) as home_fd:
        require_dir(home, os.fstat(home_fd))
        if args.apply or args.remove:
            fcntl.flock(home_fd, fcntl.LOCK_EX)
        raw, mode = read_owned_file(zshenv)
        stripped, has_block = strip_block(raw)
        for directory in dirs:
            require_dir(directory, lstat(directory))
        current, _ = read_owned_file(installed)

        if args.remove:
            if has_block:
                require_dir(backups, lstat(backups))
                for directory in (*dirs, backups):
                    directory.mkdir(mode=0o700, exist_ok=True)
                backup(backups, raw, "pre-remove")
                if stripped is None:
                    zshenv.unlink()
                else:
                    write_atomic(zshenv, stripped, mode)
            if current is not None:
                installed.unlink()
            print("STATUS=REMOVED" if has_block or current is not None else "STATUS=ALREADY_ABSENT")
            show_restore(caches, ssd)
            return 0

        source = source_path.read_bytes()
        desired = install_block(stripped)
        if not args.apply:
            return run_check(home, ssd, caches, raw, desired, has_block, current, source)

        os.umask(0o077)
        require_dir(backups, lstat(backups))
        for directory in (*dirs, backups):
            directory.mkdir(mode=0o700, exist_ok=True)
        if raw != desired and raw is not None:
            backup(backups, raw, "pre-apply")
        if current != source:
            write_atomic(installed, source, 0o600)
        if raw != desired:
            write_atomic(zshenv, desired, mode)
        lima_changed = apply_lima(caches, ssd)
        print("STATUS=APPLIED" if raw != desired or current != source or lima_changed else "STATUS=ALREADY_APPLIED")
        return 0


def main():
    parser = argparse.ArgumentParser(prog="install.sh", description="管理 mac-mini 的 zsh 工具快取")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="唯讀檢查（預設）")
    modes.add_argument("--apply", action="store_true", help="安裝 zsh 設定與 Lima 連結")
    modes.add_argument("--remove", action="store_true", help="移除 zsh 設定並保留 Lima 連結")
    parser.add_argument("--home", default=os.environ.get("HOME"), help="目標 HOME（供隔離測試）")
    parser.add_argument("--ssd-root", default=str(SSD), help="SSD 掛載點（供隔離測試）")
    args = parser.parse_args(sys.argv[2:])
    if not args.home or not args.ssd_root:
        parser.error("HOME 和 SSD 路徑不得為空")
    try:
        return run(args, Path(sys.argv[1]))
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


sys.exit(main())
PY
