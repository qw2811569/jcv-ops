#!/bin/bash
# Runs inside the disposable Ubuntu guest.
set +x
set -euo pipefail

root=/opt/ops39
probe=$root/probe.py
runner=ops39runner
runner_home=/home/$runner
version=2.338.2
archive=actions-runner-linux-arm64-$version.tar.gz
runner_sha=670adb2f268fe21dcbb58b3db0e0aa9d5b3bddfe2c651481336e561ff86de945

die() { printf '%s\n' "$*" >&2; exit 1; }

as_runner() {
  runuser -u "$runner" -- env -i HOME="$runner_home" USER="$runner" LOGNAME="$runner" \
    PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 "$@"
}

if [[ "${1:-}" == configure ]]; then
  # This branch runs under the unprivileged account with a clean environment.
  [[ "$(id -un)" == "$runner" && $# == 2 ]] || die '註冊身分不符'
  cd "$runner_home/runner"
  IFS= read -r ACTIONS_RUNNER_INPUT_TOKEN || die '未收到短效註冊 token'
  [[ "$ACTIONS_RUNNER_INPUT_TOKEN" =~ ^[a-zA-Z0-9_-]{10,255}$ ]] || die '短效 token 格式不符'
  export ACTIONS_RUNNER_INPUT_TOKEN
  if ! ./config.sh --unattended --ephemeral --no-default-labels --disableupdate \
       --url https://github.com/qw2811569/jcv-ops --name "$2" --labels "ops36-m6-check-$2" \
       --work _work >/dev/null 2>&1; then
    die '註冊失敗。先在 GitHub 看本輪 runner 名稱是否已有登記。'
  fi
  unset ACTIONS_RUNNER_INPUT_TOKEN
  agent_id=$(python3 -IB "$probe" runner-id "$2")
  printf '已登記 %s，GitHub runner ID %s。等待 GitHub 讀回後再開始接單。\n' "$2" "$agent_id"
  exit 0
fi

if [[ "${1:-}" == listen ]]; then
  [[ "$(id -un)" == "$runner" && $# == 1 ]] || die 'runner 啟動身分不符'
  cd "$runner_home/runner"
  exec ./run.sh
fi

[[ "$(id -u)" == 0 && "$(uname -m)" == aarch64 && "$(ps -p 1 -o comm=)" == systemd ]] ||
  die '只可在 Ubuntu ARM64 的 Lima guest 執行'
# shellcheck source=/dev/null
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || die 'Ubuntu 版本不符'

check_proxy() {
  python3 -B "$probe" proxy-env
  apt-config dump | python3 -B "$probe" apt-proxy
  {
    shopt -s nullglob
    for file in /etc/environment /etc/environment.d/*.conf /usr/lib/environment.d/*.conf; do
      if [[ -e "$file" ]]; then cat "$file" || exit 1; fi
    done
  } | python3 -B "$probe" system-proxy
  printf 'PASS guest sudo／APT／system proxy 為空或直連\n'
}

check_runner() {
  [[ "$(id -Gn "$runner")" == "$runner" ]] || die 'runner 帳號有額外群組'
  # sudo -l prints policy file details, so inspect only the return status.
  if sudo -n -l -U "$runner" >/dev/null 2>&1; then die 'runner 有 sudo 權限'; fi
  as_runner python3 -B "$probe" proxy-env
  runuser -l "$runner" -c "python3 -B $probe proxy-env"
  printf 'PASS runner 無 sudo／登入與啟動環境無 proxy\n'
}

check_mounts() {
  local types
  types=$(findmnt -rn -o FSTYPE) || die '讀取 guest 掛載失敗'
  if grep -Eq '^(virtiofs|9p|fuse\.sshfs|fuse\.lima)$' <<< "$types"; then
    die 'guest 有主機掛載'
  fi
  [[ ! -S /run/host-services/ssh-auth.sock ]] || die 'guest 有 SSH agent socket'
  printf 'PASS guest 無主機目錄掛載與共享 SSH agent\n'
}

public_https() {
  as_runner curl --ipv4 --noproxy '*' --fail --silent --show-error --max-time 20 \
    --output /dev/null https://github.com/
  as_runner curl --ipv4 --noproxy '*' --fail --silent --show-error --max-time 20 \
    --output /dev/null https://ports.ubuntu.com/ubuntu-ports/dists/noble/InRelease
  printf 'PASS runner 能連 GitHub 和 Ubuntu 套件站 HTTPS\n'
}

clean_rules() {
  local tables save rules
  tables=$(nft list tables) || die '無法讀取 guest 的 nftables 規則'
  [[ -z "$tables" ]] || die 'guest 預先存在 nftables 規則，無法做前後對照'
  for save in iptables-legacy-save ip6tables-legacy-save; do
    if command -v "$save" >/dev/null; then
      rules=$("$save") || die '無法讀取 guest 的 legacy iptables 規則'
      [[ "$rules" != *"-A "* && "$rules" != *" DROP "* && "$rules" != *" REJECT "* ]] ||
        die 'guest 預先存在 legacy iptables 封鎖'
    fi
  done
  printf 'PASS guest 沒有先套出站限制\n'
}

counter() {
  nft -j list counter inet ops39 lan_probe | python3 -c '
import json, sys
items = [row["counter"]["packets"] for row in json.load(sys.stdin)["nftables"] if "counter" in row]
if len(items) != 1:
    sys.exit(1)
print(items[0])'
}

check_current_rules() {
  local tables
  tables=$(nft list tables) || die '無法讀取 guest 的 nftables 規則'
  [[ "$tables" == 'table inet ops39' ]] || die 'guest 防火牆表已變動'
  nft --stateless list table inet ops39 | cmp -s "$root/firewall.live" - ||
    die 'guest 防火牆內容已變動'
  [[ "$(cat /proc/sys/kernel/random/boot_id)" == "$(cat "$root/verified-boot")" ]] ||
    die '本次開機尚未完成隔離驗收'
}

case "${1:-}" in
  base)
    check_mounts
    check_proxy
    useradd --user-group --create-home --shell /bin/bash "$runner"
    check_runner
    # Ubuntu's cloud image uses the ports archive. Install through HTTPS.
    test -f /etc/apt/sources.list.d/ubuntu.sources
    sed -i 's@http://ports.ubuntu.com/@https://ports.ubuntu.com/@g' /etc/apt/sources.list.d/ubuntu.sources
    apt-get -o APT::Update::Error-Mode=any update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ca-certificates curl git nftables shellcheck time libicu74 libssl3t64 libkrb5-3 liblttng-ust1t64 zlib1g
    # Only the per-boot probe may load rules on this disposable guest.
    systemctl mask --now nftables.service
    clean_rules
    public_https
    printf 'PASS Ubuntu ARM64 基礎工具已齊，未註冊 runner\n'
    ;;
  before)
    check_mounts
    check_proxy
    check_runner
    clean_rules
    ip -4 route get 192.168.5.2 >/dev/null
    as_runner python3 -B "$probe" check 192.168.5.2 18091 "$3" --blocked
    as_runner python3 -B "$probe" check "$2" 443 "$3"
    public_https
    ;;
  firewall)
    lan=$(python3 -B "$probe" private-ip "$2")
    clean_rules
    # Standalone public DNS. No DNS or HTTPS exception to any private subnet.
    printf '%s\n' 'nameserver 1.1.1.1' 'nameserver 1.0.0.1' > "$root/resolv.conf"
    ln -sfn "$root/resolv.conf" /etc/resolv.conf
    nft -f - <<NFT
table inet ops39 {
    counter lan_probe {}
    chain output {
        type filter hook output priority filter; policy drop;
        oifname "lo" accept
        meta nfproto ipv6 counter drop
        tcp sport 22 ct state established ct direction reply accept
        ip daddr 255.255.255.255 udp sport 68 udp dport 67 accept
        ip daddr $lan tcp dport 443 counter name lan_probe reject with tcp reset
        ip daddr { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.0.0.0/24, 192.168.0.0/16, 198.18.0.0/15, 224.0.0.0/3 } counter reject
        ip daddr { 1.1.1.1, 1.0.0.1 } udp dport 53 accept
        ip daddr { 1.1.1.1, 1.0.0.1 } tcp dport 53 accept
        tcp dport 443 accept
    }
}
NFT
    nft --stateless list table inet ops39 > "$root/firewall.live"
    before=$(counter)
    as_runner python3 -B "$probe" check "$lan" 443 "$3" --blocked
    after=$(counter)
    [[ "$after" -gt "$before" ]] || die '未觀察到防火牆擋下同一個 LAN 對照'
    printf 'PASS 同一個 LAN 端點被防火牆擋下，計數 %s → %s\n' "$before" "$after"
    as_runner python3 -B "$probe" check 192.168.5.2 18091 "$3" --blocked
    public_https
    cat /proc/sys/kernel/random/boot_id > "$root/verified-boot"
    ;;
  download)
    check_mounts
    check_proxy
    check_runner
    check_current_rules
    install -d -m 700 -o "$runner" -g "$runner" "$runner_home/runner"
    as_runner bash -se -- "$archive" "$version" "$runner_sha" <<'DOWNLOAD'
cd "$HOME/runner"
[[ ! -e config.sh && ! -e .runner ]]
curl --ipv4 --noproxy '*' --proto '=https' --proto-redir '=https' -fsSL --retry 2 \
  --max-time 180 -o runner.tar.gz "https://github.com/actions/runner/releases/download/v$2/$1"
printf '%s  runner.tar.gz\n' "$3" | sha256sum --check
tar -xzf runner.tar.gz
rm runner.tar.gz
./bin/Runner.Listener --version
DOWNLOAD
    ;;
  verify)
    check_current_rules
    check_mounts
    check_proxy
    check_runner
    public_https
    ;;
  register)
    check_current_rules
    [[ -f "$runner_home/runner/config.sh" && ! -e "$runner_home/runner/.runner" ]] ||
      die 'runner 檔案缺少或已註冊，不重用此 clone'
    mkdir "$root/registration-attempt" || die '本輪已嘗試登記，請先到 GitHub 確認結果'
    exec runuser -u "$runner" -- env -i HOME="$runner_home" USER="$runner" LOGNAME="$runner" \
      PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 \
      bash "$root/guest.sh" configure "$2"
    ;;
  runner)
    check_current_rules
    agent_id=$(as_runner python3 -IB "$probe" runner-id "$2" "$runner_home/runner/.runner")
    [[ "$agent_id" == "$3" ]] || die '確認的 GitHub runner ID 與本輪 guest 不符'
    mkdir "$root/listener-attempt" || die '本輪已啟動過 runner，不再接工'
    as_runner bash "$root/guest.sh" listen
    ;;
  *) die '未知 guest 步驟' ;;
esac
