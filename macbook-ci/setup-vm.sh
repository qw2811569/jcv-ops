#!/bin/bash
# Build an Ubuntu 24.04 ARM64 VM on this Mac with a GitHub Actions runner installed (not yet registered).
set -euo pipefail
ROOT=$HOME/ci-mac
export LIMA_HOME=$ROOT/lima
VM=jcv-mac-ci
LIMACTL=$ROOT/tool/bin/limactl
RUNNER_VER=2.338.2
RUNNER_SHA=670adb2f268fe21dcbb58b3db0e0aa9d5b3bddfe2c651481336e561ff86de945

mkdir -p "$ROOT" "$LIMA_HOME"
if [[ ! -x "$LIMACTL" ]]; then
  echo "== 下載 Lima 2.3.0"
  curl --proto '=https' -fsSL --retry 2 -o "$ROOT/lima.tgz" \
    https://github.com/lima-vm/lima/releases/download/v2.3.0/lima-2.3.0-Darwin-arm64.tar.gz
  echo "b7af444bd8f91d3c307477e562f2cf3bd7595d62b9429185e4fa841563578cfc  $ROOT/lima.tgz" | shasum -a 256 -c -
  mkdir -p "$ROOT/tool" && tar -xzf "$ROOT/lima.tgz" -C "$ROOT/tool" && rm "$ROOT/lima.tgz"
fi
"$LIMACTL" --version

if ! "$LIMACTL" list -q 2>/dev/null | grep -qx "$VM"; then
  script_dir=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
  template="$script_dir/../macbook-pilot/lima.yml"
  if [[ ! -f "$template" || ! -r "$template" ]]; then
    printf '錯誤：找不到或無法讀取 repo 的 Lima 設定：%s\n' "$template" >&2
    exit 1
  fi
  echo "== 建立 VM $VM"
  { printf 'cpus: 8\nmemory: 8GiB\n'; cat "$template"; } > "$ROOT/vm.yml"
  "$LIMACTL" validate "$ROOT/vm.yml"
  "$LIMACTL" create --tty=false --name="$VM" "$ROOT/vm.yml"
fi
"$LIMACTL" start --tty=false "$VM" || true

echo "== 安裝基礎套件與 runner"
"$LIMACTL" shell "$VM" sudo -n bash -se <<EOF
set -euo pipefail
sed -i 's@http://ports.ubuntu.com/@https://ports.ubuntu.com/@g' /etc/apt/sources.list.d/ubuntu.sources
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  ca-certificates curl git shellcheck time python3 libicu74 libssl3t64 libkrb5-3 liblttng-ust1t64 zlib1g
id runner >/dev/null 2>&1 || useradd --user-group --create-home --shell /bin/bash runner
install -d -m 700 -o runner -g runner /home/runner/actions-runner
cd /home/runner/actions-runner
if [[ ! -x bin/Runner.Listener ]]; then
  curl -fsSL --retry 2 -o r.tgz https://github.com/actions/runner/releases/download/v${RUNNER_VER}/actions-runner-linux-arm64-${RUNNER_VER}.tar.gz
  echo "${RUNNER_SHA}  r.tgz" | sha256sum -c -
  tar -xzf r.tgz && rm r.tgz && chown -R runner:runner .
fi
./bin/installdependencies.sh >/dev/null 2>&1 || true
sudo -u runner ./bin/Runner.Listener --version
EOF
echo "PASS VM $VM 已建好，runner 已安裝（尚未註冊）"
