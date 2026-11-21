#!/bin/bash
# Run in the dedicated, standard macOS account only.
set +x
set -euo pipefail
umask 077

die() { printf '%s\n' "$*" >&2; exit 1; }

account=ops39pilot
base=ops39-base
step=${1:-}
if [[ "$step" == hardware ]]; then
  [[ "$(uname -s)" == Darwin ]] || die '請在新 Mac 上執行'
else
  [[ "$(uname -s)" == Darwin && "$(uname -m)" == arm64 ]] || die '請在 Apple Silicon Mac 上執行'
  [[ "$(id -un)" == "$account" && "$HOME" == "/Users/$account" ]] || die '請切換到 ops39pilot'
  if id -Gn | tr ' ' '\n' | grep -qx admin; then die 'ops39pilot 須為標準帳號'; fi
fi

here=$(cd "$(dirname "$0")" && pwd -P)
state=$HOME/.ops39
base_dir=$state/lima/$base
tool=$state/tool/bin/limactl
guest_entry=/opt/ops39/guest.sh

lock_lifecycle() {
  if [[ "${OPS39_VM_LOCK:-}" != "$state" ]]; then
    mkdir -p "$state"
    exec python3 -IB -c '
import fcntl
import os
import sys
root, *command = sys.argv[1:]
with open(root + "/vm-operation.lock", "a") as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("另一個試跑 VM 操作還在進行，先等它結束")
    if lock.fileno() != 9:
        os.dup2(lock.fileno(), 9, inheritable=True)
    else:
        os.set_inheritable(9, True)
    os.environ["OPS39_VM_LOCK"] = root
    os.execv("/bin/bash", ["/bin/bash", *command])
' "$state" "$here/vm.sh" "$@"
  fi
}

case "$step" in
  base|clone|stop|stop-base|delete) lock_lifecycle "$@" ;;
esac

size_vm() {
  local bytes gib available
  bytes=$(sysctl -n hw.memsize)
  gib=$((bytes / 1024 / 1024 / 1024))
  case "$gib" in
    24) cpus=3; memory=8; disk_floor=220 ;;
    32) cpus=4; memory=12; disk_floor=250 ;;
    48) cpus=6; memory=20; disk_floor=400 ;;
    *) die "讀到 ${gib} GiB，OPS-36 的配置只涵蓋 24／32／48 GB，請先交回規格。" ;;
  esac
  printf '配置為 %s vCPU／%s GiB RAM／60 GiB guest 磁碟，主機建議空間至少 %s GiB。\n' \
    "$cpus" "$memory" "$disk_floor"
  available=$(df -Pk / | awk 'NR==2 {print $4}')
  [[ "$available" =~ ^[0-9]+$ && "$available" -ge $((disk_floor * 1024 * 1024)) ]] ||
    die '主機可用空間低於本配置建議值'
}

lima() {
  [[ -x "$tool" ]] || die '先完成 Lima 安裝'
  [[ ! -e "$state/lima/_config/default.yaml" && ! -e "$state/lima/_config/override.yaml" ]] ||
    die '發現 Lima 全域覆寫'
  /usr/bin/env -i HOME="$HOME" USER="$account" LOGNAME="$account" LIMA_HOME="$state/lima" \
    PATH="$state/tool/bin:/usr/bin:/bin:/usr/sbin:/sbin" "$tool" "$@" 9>&-
}

guest() {
  lima shell --start=false --workdir=/ "$@"
}

root_guest() {
  guest "$vm" sudo -n /bin/bash "$guest_entry" "$@" </dev/null
}

read_clone() {
  vm=$(cat "$state/clone")
  [[ "$vm" =~ ^ops39-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || die '本輪 VM 名稱不符'
}

vm_status() {
  lima list --format '{{.Status}}' "$1"
}

vm_stopped() {
  local status
  status=$(vm_status "$1") || return 1
  [[ "$status" == Stopped || "$status" == Uninitialized ]]
}

no_lima_process() {
  local result
  if /usr/bin/pgrep -u "$(id -u)" -f "^$tool([[:space:]]|$)" >/dev/null; then
    return 1
  else
    result=$?
    [[ "$result" == 1 ]]
  fi
}

preserve_partial_vm() {
  local name=$1 dir destination
  dir=$state/lima/$name
  [[ -d "$dir" && ! -L "$dir" && ! -e "$dir/lima.yaml" && ! -L "$dir/lima.yaml" ]] || return 1
  [[ ! -e "$state/$name-start-requested" ]] || die '這台 VM 曾要求啟動，保留缺少設定的目錄'
  no_lima_process || die '仍有試跑 Lima 程序，等它結束再收尾'
  if compgen -G "$dir/*.pid" >/dev/null || compgen -G "$dir/*.sock" >/dev/null; then
    die '目錄有 Lima 程序或通訊紀錄，先保留現場'
  fi
  destination=$(mktemp -d "$state/partial-$name.XXXXXX") || die '無法建立保留目錄'
  mv "$dir" "$destination/" || die '無法保留半建 VM'
  printf '本輪 VM 尚未啟動，半建目錄已保留在 %s。\n' "$destination"
}

stop_vm() {
  local name=$1 status
  if preserve_partial_vm "$name"; then return; fi
  status=$(vm_status "$name") || die '無法確認本輪 VM 狀態'
  case "$status" in
    Running) lima stop "$name" || lima stop --force "$name" ;;
    Broken|Installing) lima stop --force "$name" ;;
    Stopped|Uninitialized) ;;
    *) die "本輪 VM 狀態無法安全判定：$status" ;;
  esac
  vm_stopped "$name" || die '本輪 VM 尚未讀回已停機，先保留現場'
  printf 'PASS %s 已停止。\n' "$name"
}

delete_vm() {
  local name=$1 status
  if preserve_partial_vm "$name"; then return; fi
  status=$(vm_status "$name") || die '無法確認本輪 VM 狀態'
  case "$status" in
    Stopped) lima delete "$name" ;;
    Uninitialized) lima delete --force "$name" ;;
    *) die '先停本輪 VM，再刪除' ;;
  esac
}

check_config() {
  lima list --json --all-fields "$1" | python3 -IB -c '
import json, sys
try:
    vm = json.load(sys.stdin)
    c = vm["config"]
    keys = {key for key in ("ftp_proxy", "http_proxy", "https_proxy", "no_proxy", "all_proxy")
            for key in (key, key.upper())}
    assert vm["status"] == "Running" and not vm.get("errors")
    assert vm["vmType"] == "vz" and vm["arch"] == "aarch64"
    assert vm["sshAddress"] == "127.0.0.1"
    assert c["plain"] is True and c["networkOpts"]["hostLoopback"] is False
    assert c["propagateProxyEnv"] is False and c["hostResolver"]["enabled"] is False
    assert all(not c.get(k) for k in ("mounts", "networks", "portForwards"))
    assert c["ssh"]["forwardAgent"] is False and c["ssh"]["loadDotSSHPubKeys"] is False
    assert c["containerd"]["system"] is False and c["containerd"]["user"] is False
    assert all(c["env"].get(key) == "" for key in keys)
except (AssertionError, KeyError, TypeError, ValueError):
    sys.exit("Lima 生效設定讀回不符")
print("PASS Lima VZ ARM64、預設 user-mode、關 host loopback／proxy／掛載／轉送，管理 SSH 限 127.0.0.1")
'
  guest "$1" python3 -B /opt/ops39/probe.py proxy-env </dev/null
}

primary_ip() {
  local interface
  /sbin/ifconfig -a inet | awk '$1 == "inet" {print $2}' | python3 -B "$here/probe.py" host-ips || return 1
  interface=$(/sbin/route -n get default | awk '/interface:/ {print $2}')
  /usr/sbin/ipconfig getifaddr "$interface"
}

host_endpoints() {
  python3 -B "$here/probe.py" check 127.0.0.1 18091 "$2"
  python3 -B "$here/probe.py" check "$1" 443 "$2"
}

runner_vm() {
  read_clone
  [[ "$1" == "$vm" ]] || die '請輸入 GitHub 讀回核對的本輪 clone 名稱'
  [[ "$(cat "$state/verified-lan")" == "$(primary_ip)" ]] ||
    die 'Mac 網路已改變，停止並用新 clone 重做隔離檢查'
  check_config "$vm"
  root_guest verify
}

case "$step" in
  hardware)
    sw_vers
    uname -m
    sysctl -n hw.memsize
    df -h /
    [[ "$(uname -m)" == arm64 ]] || die '需要 ARM64 Mac，請關閉 Rosetta 終端機'
    size_vm
    ;;
  base)
    size_vm
    mkdir -p "$state"
    [[ ! -e "$base_dir" ]] || die '基礎 VM 已存在，請先查明前次狀態'
    if [[ ! -x "$tool" ]]; then
      archive=$(mktemp "$state/lima-archive.XXXXXX")
      trap 'rm -f "$archive"' EXIT
      curl --proto '=https' --proto-redir '=https' -fsSL --retry 2 --max-time 180 \
        -o "$archive" https://github.com/lima-vm/lima/releases/download/v2.3.0/lima-2.3.0-Darwin-arm64.tar.gz
      printf '%s  %s\n' b7af444bd8f91d3c307477e562f2cf3bd7595d62b9429185e4fa841563578cfc "$archive" |
        shasum -a 256 -c -
      mkdir "$state/tool"
      tar -xzf "$archive" -C "$state/tool"
    fi
    [[ "$(lima --version)" == 'limactl version 2.3.0' ]] || die 'Lima 必須使用本包已核指紋的 2.3.0'
    { printf 'cpus: %s\nmemory: %sGiB\n' "$cpus" "$memory"; cat "$here/lima.yml"; } > "$state/base.yml"
    lima validate "$state/base.yml"
    lima create --tty=false --name="$base" "$state/base.yml"
    touch "$state/$base-start-requested"
    lima start --tty=false "$base"
    guest "$base" sudo -n install -d -m 755 /opt/ops39 </dev/null
    for file in guest.sh probe.py; do
      guest "$base" sudo -n tee "/opt/ops39/$file" < "$here/$file" >/dev/null
    done
    check_config "$base"
    guest "$base" sudo -n /bin/bash "$guest_entry" base </dev/null
    lima stop "$base"
    [[ "$(vm_status "$base")" == Stopped ]]
    lima protect "$base"
    touch "$state/base-ready"
    printf 'PASS 基礎 VM 已停止並保護；裡面沒有 runner 登記或 GitHub 憑證。\n'
    ;;
  clone)
    [[ -f "$state/base-ready" && "$(vm_status "$base")" == Stopped ]] ||
      die '基礎 VM 尚未備妥或未停機'
    [[ ! -e "$state/clone" ]] || die '本輪已有 clone，先收尾'
    vm=ops39-$(uuidgen | tr '[:upper:]' '[:lower:]')
    (set -o noclobber; printf '%s\n' "$vm" > "$state/clone")
    lima clone --tty=false "$base" "$vm"
    touch "$state/$vm-start-requested"
    lima start --tty=false "$vm"
    check_config "$vm"
    printf '本輪 VM／runner 名稱 %s\n' "$vm"
    ;;
  network)
    read_clone
    [[ $# == 3 ]] || die '需提供本輪測試服務的 Mac IPv4 和 ID'
    lan=$(python3 -B "$here/probe.py" private-ip "$2")
    [[ "$lan" == "$(primary_ip)" ]] || die '測試服務 IP 與 Mac 目前上網介面不符'
    check_config "$vm"
    host_endpoints "$lan" "$3"
    root_guest before "$lan" "$3"
    root_guest firewall "$lan" "$3"
    host_endpoints "$lan" "$3"
    root_guest download
    printf '%s\n' "$lan" > "$state/verified-lan"
    printf 'PASS 網路對照與 runner 下載完成，可關閉 Mac 上的測試服務。\n'
    ;;
  register)
    [[ $# == 2 ]] || die '請輸入 pre-register 顯示的本輪 clone 名稱'
    runner_vm "$2"
    unset registration_token
    IFS= read -r -s -p '貼 GitHub 短效註冊 token，畫面不會顯示，按 Enter：' registration_token
    printf '\n' >&2
    [[ "$registration_token" =~ ^[a-zA-Z0-9_-]{10,255}$ ]] || die '短效 token 格式不符'
    # The secret reaches config.sh only through its process environment in the guest.
    # Piping stdout also makes Lima use SSH without a TTY, so stdin cannot be echoed.
    printf '%s\n' "$registration_token" |
      guest "$vm" sudo -n /bin/bash "$guest_entry" register "$vm" | cat
    ;;
  runner)
    [[ $# == 3 ]] || die '請輸入本輪 clone 名稱和管理員交付的確認檔'
    read_clone
    confirmation=$(python3 -IB "$here/probe.py" confirmed-runner "$3" "$vm")
    IFS=' ' read -r confirmed_run_id confirmed_runner_id <<< "$confirmation"
    runner_vm "$2"
    printf '已核對 GitHub run %s 與 runner %s，開始接單。\n' "$confirmed_run_id" "$confirmed_runner_id"
    root_guest runner "$vm" "$confirmed_runner_id"
    ;;
  metrics)
    read_clone
    sysctl vm.swapusage
    memory_pressure -Q
    df -h /
    guest "$vm" free -m </dev/null
    guest "$vm" df -h / </dev/null
    ;;
  stop)
    if [[ ! -e "$state/clone" ]]; then
      printf '沒有本輪 clone 可停機。\n'
      exit 0
    fi
    read_clone
    if [[ ! -d "$state/lima/$vm" ]]; then
      printf '本輪 clone 並未建立。\n'
      exit 0
    fi
    stop_vm "$vm"
    ;;
  stop-base)
    [[ -d "$base_dir" ]] || die '沒有本輪的基礎 VM'
    stop_vm "$base"
    ;;
  delete)
    if [[ -e "$state/clone" ]]; then
      read_clone
      if [[ -d "$state/lima/$vm" ]]; then
        delete_vm "$vm"
      fi
      rm -f "$state/clone" "$state/verified-lan" "$state/$vm-start-requested"
    fi
    if [[ -d "$base_dir" ]]; then
      if ! preserve_partial_vm "$base"; then
        vm_stopped "$base" || die '基礎 VM 尚未停機'
        if [[ "$(lima list --format '{{.Protected}}' "$base")" == true ]]; then lima unprotect "$base"; fi
        delete_vm "$base"
      fi
    fi
    rm -f "$state/base-ready" "$state/$base-start-requested"
    if [[ -x "$tool" ]]; then lima list; fi
    printf '本輪 VM 已清除，可登出並刪除 ops39pilot。\n'
    ;;
  *) die '使用 hardware／base／clone／network／register／runner／metrics／stop／stop-base／delete' ;;
esac
