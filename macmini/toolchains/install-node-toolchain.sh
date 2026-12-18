#!/bin/bash
# 唯讀／冪等建置與驗證 mac-mini 正式 Node 工具鏈（/Volumes/JCV-Projects/runtime/_toolchains/node-v24.13.1）。
# 複製自既有的 nvm 安裝（不另行下載、不改動原 nvm 目錄、不使用個人路徑執行正式服務）。
set -u

MODE="check"
SOURCE_DIR="${HOME}/.nvm/versions/node/v24.13.1"
DEST_ROOT="/Volumes/JCV-Projects/runtime/_toolchains"
EXPECTED_VERSION="v24.13.1"
ALLOW_UNMOUNTED_DEST=0
MOUNT_BIN="${JCV_MOUNT_BIN:-/sbin/mount}"
PYTHON_BIN="${JCV_PYTHON_BIN:-}"

usage() {
  cat <<'EOF'
Usage: install-node-toolchain.sh [--check | --dry-run | --apply] [options]
  --check                  唯讀驗證目標工具鏈（預設模式）：node -v、SHA-256 與 .toolchain-manifest.json
  --dry-run                唯讀驗證來源並預檢目標狀態，不建立或修改任何檔案
  --apply                  冪等複製來源到目標 _toolchains/node-<version> 並鎖定唯讀與驗收
  --source <dir>           來源 Node 目錄（預設 $HOME/.nvm/versions/node/v24.13.1）
  --dest-root <dir>        目標 _toolchains 根目錄（預設 /Volumes/JCV-Projects/runtime/_toolchains）
  --version <ver>          預期 node -v 輸出（預設 v24.13.1）
  --allow-unmounted-dest   略過 /Volumes/JCV-Projects 掛載檢查（僅供測試）
  --mount-bin <path>       mount 指令路徑（預設 /sbin/mount）
  --python-bin <path>      python3 路徑（預設固定版 Python 3.14.11，無法執行時改用系統 Python）
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --check)
      MODE="check"
      shift
      ;;
    --dry-run)
      MODE="dry-run"
      shift
      ;;
    --apply)
      MODE="apply"
      shift
      ;;
    --source)
      [ "$#" -ge 2 ] || { printf 'ERROR: --source requires an argument\n' >&2; exit 2; }
      SOURCE_DIR="$2"
      shift 2
      ;;
    --dest-root)
      [ "$#" -ge 2 ] || { printf 'ERROR: --dest-root requires an argument\n' >&2; exit 2; }
      DEST_ROOT="$2"
      shift 2
      ;;
    --version)
      [ "$#" -ge 2 ] || { printf 'ERROR: --version requires an argument\n' >&2; exit 2; }
      EXPECTED_VERSION="$2"
      shift 2
      ;;
    --allow-unmounted-dest)
      ALLOW_UNMOUNTED_DEST=1
      shift
      ;;
    --mount-bin)
      [ "$#" -ge 2 ] || { printf 'ERROR: --mount-bin requires an argument\n' >&2; exit 2; }
      MOUNT_BIN="$2"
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

strip_trailing_slashes() {
  local p="$1"
  while [ "$p" != "/" ] && [ "${p%/}" != "$p" ]; do
    p="${p%/}"
  done
  printf '%s' "$p"
}

SOURCE_DIR="$(strip_trailing_slashes "$SOURCE_DIR")"
DEST_ROOT="$(strip_trailing_slashes "$DEST_ROOT")"

case "$EXPECTED_VERSION" in
  ""|"."|".."|*/*)
    printf 'ERROR: invalid --version value: %s\n' "$EXPECTED_VERSION" >&2
    exit 2
    ;;
esac

if [ "$DEST_ROOT" = "/" ]; then
  DEST_DIR="/node-${EXPECTED_VERSION}"
else
  DEST_DIR="${DEST_ROOT}/node-${EXPECTED_VERSION}"
fi

sha256_file() {
  local target="$1"
  local digest=""
  if command -v shasum >/dev/null 2>&1; then
    digest="$(shasum -a 256 "$target" | awk '{print $1}')" || return 1
  elif command -v sha256sum >/dev/null 2>&1; then
    digest="$(sha256sum "$target" | awk '{print $1}')" || return 1
  else
    digest="$("$PYTHON_BIN" -I - "$target" <<'PY'
import hashlib, sys
h = hashlib.sha256()
with open(sys.argv[1], "rb") as f:
    for chunk in iter(lambda: f.read(1024 * 1024), b""):
        h.update(chunk)
print(h.hexdigest())
PY
)" || return 1
  fi
  case "$digest" in
    ????????????????????????????????????????????????????????????????)
      case "$digest" in
        *[!0-9a-fA-F]*)
          printf 'ERROR: invalid SHA-256 digest for %s\n' "$target" >&2
          return 1
          ;;
      esac
      printf '%s\n' "$digest"
      return 0
      ;;
  esac
  printf 'ERROR: failed to compute SHA-256 for %s\n' "$target" >&2
  return 1
}

is_volume_mounted() {
  local target="$1"
  local mount_out=""
  local line=""
  mount_out="$("$MOUNT_BIN" 2>/dev/null)" || return 1
  while IFS= read -r line; do
    case "$line" in
      *" on ${target} ("*)
        return 0
        ;;
    esac
  done <<EOF
$mount_out
EOF
  return 1
}

check_dest_mount_gate() {
  case "$DEST_ROOT" in
    /Volumes/JCV-Projects|/Volumes/JCV-Projects/*)
      if [ "$ALLOW_UNMOUNTED_DEST" != "1" ]; then
        if ! is_volume_mounted "/Volumes/JCV-Projects"; then
          printf 'ERROR: /Volumes/JCV-Projects is not mounted; refusing to write to %s\n' "$DEST_ROOT" >&2
          return 1
        fi
      fi
      ;;
  esac
  return 0
}

validate_node_dir() {
  local dir="$1"
  local label="$2"
  local node_bin="${dir}/bin/node"
  if [ -L "$dir" ]; then
    printf 'ERROR: %s must not be a symlink: %s\n' "$label" "$dir" >&2
    return 1
  fi
  if [ ! -d "$dir" ]; then
    printf 'ERROR: %s directory missing: %s\n' "$label" "$dir" >&2
    return 1
  fi
  if [ -L "$node_bin" ] || [ ! -f "$node_bin" ] || [ ! -x "$node_bin" ]; then
    printf 'ERROR: %s bin/node must be a regular executable non-symlink file: %s\n' "$label" "$node_bin" >&2
    return 1
  fi
  local actual_ver=""
  actual_ver="$("$node_bin" -v 2>/dev/null)" || {
    printf 'ERROR: %s failed to run bin/node -v: %s\n' "$label" "$node_bin" >&2
    return 1
  }
  if [ "$actual_ver" != "$EXPECTED_VERSION" ]; then
    printf 'ERROR: %s version mismatch: got %s, expected %s\n' "$label" "$actual_ver" "$EXPECTED_VERSION" >&2
    return 1
  fi
  return 0
}

verify_manifest() {
  local dir="$1"
  local actual_sha="$2"
  local manifest_path="${dir}/.toolchain-manifest.json"
  if [ -L "$manifest_path" ] || [ ! -f "$manifest_path" ]; then
    printf 'ERROR: manifest missing or symlink: %s\n' "$manifest_path" >&2
    return 1
  fi
  "$PYTHON_BIN" -I - "$manifest_path" "$EXPECTED_VERSION" "$actual_sha" <<'PY'
import json
import sys

manifest_path, expected_ver, actual_sha = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    doc = json.loads(open(manifest_path, encoding="utf-8").read())
except (OSError, UnicodeDecodeError, ValueError) as exc:
    print(f"ERROR: invalid manifest JSON: {type(exc).__name__}", file=sys.stderr)
    sys.exit(1)

if not isinstance(doc, dict) or doc.get("schema") != "jcv.toolchain-manifest/v1":
    print("ERROR: unexpected manifest schema", file=sys.stderr)
    sys.exit(1)
if doc.get("version") != expected_ver:
    print(f"ERROR: manifest version mismatch: {doc.get('version')!r} != {expected_ver!r}", file=sys.stderr)
    sys.exit(1)
if doc.get("node_bin_relpath") != "bin/node":
    print("ERROR: manifest node_bin_relpath mismatch", file=sys.stderr)
    sys.exit(1)
if doc.get("node_bin_sha256") != actual_sha:
    print(f"ERROR: SHA-256 mismatch: manifest={doc.get('node_bin_sha256')} actual={actual_sha}", file=sys.stderr)
    sys.exit(1)
PY
}

write_manifest() {
  local dir="$1"
  local node_sha="$2"
  local manifest_path="${dir}/.toolchain-manifest.json"
  "$PYTHON_BIN" -I - "$manifest_path" "$EXPECTED_VERSION" "$node_sha" <<'PY'
import datetime
import json
import sys

manifest_path, version, node_sha = sys.argv[1], sys.argv[2], sys.argv[3]
doc = {
    "schema": "jcv.toolchain-manifest/v1",
    "version": version,
    "node_bin_relpath": "bin/node",
    "node_bin_sha256": node_sha,
    "source_type": "nvm_copy",
    "created_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
}
with open(manifest_path, "w", encoding="utf-8") as stream:
    stream.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
PY
}

verify_installed_dest() {
  local expected_source_sha="${1:-}"
  if [ -L "$DEST_DIR" ]; then
    printf 'ERROR: destination must not be a symlink: %s\n' "$DEST_DIR" >&2
    return 1
  fi
  if ! validate_node_dir "$DEST_DIR" "dest"; then
    return 1
  fi
  local dest_sha=""
  dest_sha="$(sha256_file "${DEST_DIR}/bin/node")" || return 1
  if ! verify_manifest "$DEST_DIR" "$dest_sha"; then
    return 1
  fi
  if [ -n "$expected_source_sha" ] && [ "$dest_sha" != "$expected_source_sha" ]; then
    printf 'ERROR: destination SHA-256 (%s) != source SHA-256 (%s)\n' "$dest_sha" "$expected_source_sha" >&2
    return 1
  fi
  printf '%s\n' "$dest_sha"
  return 0
}

if [ -L "$DEST_ROOT" ]; then
  printf 'ERROR: dest-root must not be a symlink: %s\n' "$DEST_ROOT" >&2
  exit 1
fi

if [ "$MODE" = "check" ]; then
  check_dest_mount_gate || exit 1
  if [ ! -e "$DEST_DIR" ] && [ ! -L "$DEST_DIR" ]; then
    printf 'NOT_INSTALLED: %s\n' "$DEST_DIR"
    exit 2
  fi
  verified_sha="$(verify_installed_dest "")" || exit 1
  printf 'OK: path=%s version=%s sha256=%s\n' "$DEST_DIR" "$EXPECTED_VERSION" "$verified_sha"
  exit 0
fi

# Both --dry-run and --apply require a valid source directory.
validate_node_dir "$SOURCE_DIR" "source" || exit 1
SOURCE_SHA="$(sha256_file "${SOURCE_DIR}/bin/node")" || exit 1

if [ "$MODE" = "dry-run" ]; then
  check_dest_mount_gate || exit 1
  if [ -e "$DEST_DIR" ] || [ -L "$DEST_DIR" ]; then
    verified_sha="$(verify_installed_dest "$SOURCE_SHA")" || exit 1
    printf 'ALREADY_INSTALLED: path=%s version=%s sha256=%s\n' "$DEST_DIR" "$EXPECTED_VERSION" "$verified_sha"
    exit 0
  fi
  printf 'WOULD_INSTALL: dest=%s version=%s sha256=%s\n' "$DEST_DIR" "$EXPECTED_VERSION" "$SOURCE_SHA"
  exit 0
fi

# --apply mode
check_dest_mount_gate || exit 1

if [ -e "$DEST_DIR" ] || [ -L "$DEST_DIR" ]; then
  verified_sha="$(verify_installed_dest "$SOURCE_SHA")" || {
    printf 'ERROR: existing destination failed integrity check; refusing to overwrite: %s\n' "$DEST_DIR" >&2
    exit 1
  }
  printf 'ALREADY_INSTALLED: path=%s version=%s sha256=%s\n' "$DEST_DIR" "$EXPECTED_VERSION" "$verified_sha"
  exit 0
fi

mkdir -p "$DEST_ROOT" || exit 1
STAGE_DIR="${DEST_DIR}.staging.$$"
cleanup_stage() {
  if [ -e "$STAGE_DIR" ] || [ -L "$STAGE_DIR" ]; then
    chmod -R u+w "$STAGE_DIR" 2>/dev/null || true
    rm -rf "$STAGE_DIR"
  fi
}
trap cleanup_stage EXIT INT TERM

cp -RPp "$SOURCE_DIR" "$STAGE_DIR" || exit 1
validate_node_dir "$STAGE_DIR" "staging" || exit 1
STAGE_SHA="$(sha256_file "${STAGE_DIR}/bin/node")" || exit 1
if [ "$STAGE_SHA" != "$SOURCE_SHA" ]; then
  printf 'ERROR: staged SHA-256 mismatch: staged=%s source=%s\n' "$STAGE_SHA" "$SOURCE_SHA" >&2
  exit 1
fi
write_manifest "$STAGE_DIR" "$STAGE_SHA" || exit 1
chmod -R a-w "$STAGE_DIR" || exit 1
mv "$STAGE_DIR" "$DEST_DIR" || exit 1

verified_sha="$(verify_installed_dest "$SOURCE_SHA")" || exit 1
printf 'INSTALLED: path=%s version=%s sha256=%s\n' "$DEST_DIR" "$EXPECTED_VERSION" "$verified_sha"
exit 0
