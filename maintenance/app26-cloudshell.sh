#!/usr/bin/env bash
# APP-26：僅供 VM 外的 Google Cloud Shell；不得在 jcv-code-dev 執行。
set -euo pipefail
APP26_ACCOUNT=joyce.lee@cctech-support.com
APP26_PROJECT=serious-courage-498515-g0
APP26_ZONE=asia-east1-b
APP26_VM=jcv-code-dev
APP26_SA=jcv-ci-controller@serious-courage-498515-g0.iam.gserviceaccount.com
APP26_NEW=e2-custom-16-24576
APP26_OLD=e2-custom-12-32768
APP26_DIR=$(mktemp -d /tmp/app26-cloudshell.XXXXXX)
export APP26_ACCOUNT APP26_PROJECT APP26_ZONE APP26_VM APP26_SA APP26_NEW APP26_OLD APP26_DIR

case "$(hostname)" in jcv-code-dev*) echo '拒絕：請在 VM 外的 Cloud Shell 執行。' >&2; exit 1;; esac
if [[ $(TZ=Asia/Taipei date +%F) != 2026-11-13 ]] || [[ $(TZ=Asia/Taipei date +%H%M) -ge 0630 ]]; then
    echo '拒絕：已超過本次 06:30 準備截止，交 Assistant 改期。' >&2
    exit 1
fi

cloud() {
    timeout 90s gcloud "$@" --account "$APP26_ACCOUNT" --project "$APP26_PROJECT" --zone "$APP26_ZONE" --quiet
}
state() { cloud compute instances describe "$APP26_VM" --format='value(status)'; }
wait_state() {
    local app26_expected=$1 app26_until=$((SECONDS + $2))
    while (( SECONDS < app26_until )); do
        if [[ $(state) == "$app26_expected" ]]; then return 0; fi
        sleep 10
    done
    echo "等待 $app26_expected 逾時" >&2
    return 1
}
rescue() (
    # 喚回原機型，不需要操作人重新登入 VM。RUNNING 則保留現狀供回讀，不再停一次。
    set +e
    exec 9>"$APP26_DIR/rescue.lock"
    flock -w 600 9 || return 1
    if [[ $(state) == STOPPING ]]; then wait_state TERMINATED 180; fi
    if [[ $(state) == PROVISIONING || $(state) == STAGING ]]; then wait_state RUNNING 180; fi
    if [[ $(state) == TERMINATED ]]; then
        cloud compute instances set-machine-type "$APP26_VM" --machine-type "$APP26_OLD"
        cloud compute instances set-service-account "$APP26_VM" --no-service-account --no-scopes
        cloud compute instances start "$APP26_VM" --async
        wait_state RUNNING 300
    fi
    cloud compute instances describe "$APP26_VM" --format='yaml(id,status,machineType,serviceAccounts,networkInterfaces.accessConfigs.natIP)'
)
export -f cloud state wait_state rescue

# 停機前只讀確認；沒有 token 進 stdout／檔案。scope 只在後面的受控停機階段更改。
timeout 60s gcloud auth print-access-token --account "$APP26_ACCOUNT" --project "$APP26_PROJECT" >/dev/null
cloud compute instances describe "$APP26_VM" --format=json > "$APP26_DIR/before.json"
python3 - "$APP26_DIR/before.json" <<'PY'
import json, sys
v = json.load(open(sys.argv[1]))
assert str(v['id']) == '8145180930410995598', 'VM id changed'
assert v['status'] == 'RUNNING', 'VM is not RUNNING'
assert v['machineType'].endswith('/e2-custom-12-32768'), 'Original machine changed'
assert not v.get('serviceAccounts'), 'Original SA changed; recalculate rollback'
assert v['networkInterfaces'][0]['accessConfigs'][0]['natIP'] == '34.81.197.227', 'IP changed'
PY

# Cloud Shell 中獨立背景看守：15 分鐘仍未完成就回復原機型並開機。
# 它不在即將停機的 VM 上，不增加雲端服務；Cloud Shell 必須保持運作。
nohup bash -c 'sleep 900; if [[ ! -f "$APP26_DIR/complete" ]]; then rescue; fi' \
    </dev/null >"$APP26_DIR/watchdog.log" 2>&1 &
APP26_WATCHDOG=$!
finish() {
    local app26_exit=$?
    trap - EXIT INT TERM
    if (( app26_exit != 0 )); then rescue; fi
    touch "$APP26_DIR/complete"
    kill "$APP26_WATCHDOG" 2>/dev/null || true
    echo "Cloud Shell 收據：$APP26_DIR"
    exit "$app26_exit"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# 整段有總時限；錯誤／逾時由外層救援，不讓 VM 因中途命令失敗留在關機狀態。
timeout --signal=TERM --kill-after=10s 900s bash -euo pipefail -c '
cloud compute instances stop "$APP26_VM" --async
wait_state TERMINATED 300
cloud compute instances set-machine-type "$APP26_VM" --machine-type "$APP26_NEW"
cloud compute instances set-service-account "$APP26_VM" --service-account "$APP26_SA" --scopes cloud-platform
cloud compute instances start "$APP26_VM" --async
wait_state RUNNING 300
cloud compute instances describe "$APP26_VM" --format=json > "$APP26_DIR/after.json"
python3 - "$APP26_DIR/after.json" <<"PY"
import json, sys
v = json.load(open(sys.argv[1]))
assert v["status"] == "RUNNING", "VM not RUNNING"
assert v["machineType"].endswith("/e2-custom-16-24576"), "Machine type mismatch"
assert [s["email"] for s in v.get("serviceAccounts", [])] == ["jcv-ci-controller@serious-courage-498515-g0.iam.gserviceaccount.com"], "SA mismatch"
assert v["networkInterfaces"][0]["accessConfigs"][0]["natIP"] == "34.81.197.227", "IP changed"
PY
cloud compute instances describe "$APP26_VM" --format="yaml(id,status,machineType,serviceAccounts,networkInterfaces.accessConfigs.natIP)"
'

# 卡住時的一行開機救援（同樣只能在 VM 外執行）：
# gcloud compute instances start jcv-code-dev --zone asia-east1-b --account joyce.lee@cctech-support.com --project serious-courage-498515-g0 --quiet
