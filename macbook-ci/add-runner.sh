#!/bin/bash
# Usage: add-runner.sh <repo> <runner-name> <labels>   (registers a runner in VM jcv-mac-ci; token never printed)
set -euo pipefail
export LIMA_HOME=$HOME/ci-mac/lima
REPO=$1 NAME=$2 LABELS=$3
gh api -X POST "repos/qw2811569/$REPO/actions/runners/registration-token" --jq .token |
"$HOME/ci-mac/tool/bin/limactl" shell jcv-mac-ci sudo -n bash -c '
set -euo pipefail
read -r T
REPO=$1 NAME=$2 LABELS=$3
SHA=670adb2f268fe21dcbb58b3db0e0aa9d5b3bddfe2c651481336e561ff86de945
TGZ=/home/runner/runner-2.338.2.tgz
if [[ ! -f $TGZ ]]; then
  curl -fsSL --retry 2 -o $TGZ https://github.com/actions/runner/releases/download/v2.338.2/actions-runner-linux-arm64-2.338.2.tar.gz
fi
echo "$SHA  $TGZ" | sha256sum -c - >/dev/null
D=/home/runner/runner-$NAME
if [[ ! -f $D/.runner ]]; then
  install -d -m 700 -o runner -g runner $D
  tar -xzf $TGZ -C $D && chown -R runner:runner $D
  cd $D
  sudo -u runner ./config.sh --unattended --replace --url https://github.com/qw2811569/$REPO --token "$T" --name "$NAME" --labels "$LABELS" --work _work >/dev/null
  ./svc.sh install runner >/dev/null
fi
cd $D && ./svc.sh start >/dev/null && echo "OK $NAME"
' _ "$REPO" "$NAME" "$LABELS"
