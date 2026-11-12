#!/usr/bin/env bash
# APP-26：僅供 VM 外的 Google Cloud Shell；不得在 jcv-code-dev 執行。
set -euo pipefail
APP26_DEADLINE=''
APP26_PREFLIGHT_ONLY=0
while (( $# )); do
    case "$1" in
        --deadline) [[ $# -ge 2 ]] || { echo '--deadline 缺少含時區的截止時間' >&2; exit 64; }; APP26_DEADLINE=$2; shift 2;;
        --preflight-only) APP26_PREFLIGHT_ONLY=1; shift;;
        *) echo '用法：bash cloudshell.sh --deadline 2026-11-13T06:30:00+08:00 [--preflight-only]' >&2; exit 64;;
    esac
done
check_deadline() {
    python3 - "$APP26_DEADLINE" <<'PY'
import datetime, sys
try:
    deadline = datetime.datetime.fromisoformat(sys.argv[1])
    assert deadline.tzinfo is not None, 'must include timezone'
    assert datetime.datetime.now(datetime.timezone.utc) < deadline, 'deadline expired'
except (ValueError, AssertionError) as error:
    raise SystemExit('拒絕：請指定未到期且含時區的 --deadline；' + str(error))
PY
}
check_deadline
APP26_ACCOUNT=joyce.lee@cctech-support.com
APP26_PROJECT=serious-courage-498515-g0
APP26_ZONE=asia-east1-b
APP26_VM=jcv-code-dev
APP26_SA=jcv-ci-controller@serious-courage-498515-g0.iam.gserviceaccount.com
APP26_NEW=e2-custom-16-24576
APP26_OLD=e2-custom-12-32768
APP26_DIR=$(mktemp -d /tmp/app26-cloudshell.XXXXXX)
export APP26_ACCOUNT APP26_PROJECT APP26_ZONE APP26_VM APP26_SA APP26_NEW APP26_OLD APP26_DIR

if (( APP26_PREFLIGHT_ONLY == 0 )); then
    case "$(hostname)" in jcv-code-dev*) echo '拒絕：請在 VM 外的 Cloud Shell 執行。' >&2; exit 1;; esac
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
    if [[ $(state) == STOPPING ]]; then wait_state TERMINATED 180 || return 1; fi
    if [[ $(state) == PROVISIONING || $(state) == STAGING ]]; then wait_state RUNNING 180 || return 1; fi
    if [[ $(state) == TERMINATED ]]; then
        cloud compute instances set-machine-type "$APP26_VM" --machine-type "$APP26_OLD" || return 1
        cloud compute instances set-service-account "$APP26_VM" --no-service-account --no-scopes || return 1
        cloud compute instances start "$APP26_VM" --async || return 1
        wait_state RUNNING 300 || return 1
    fi
    [[ $(state) == RUNNING ]] || return 1
    cloud compute instances describe "$APP26_VM" --format='yaml(id,status,machineType,serviceAccounts,networkInterfaces.accessConfigs.natIP)' || return 1
    return 0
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

# 全球與區域是兩個獨立上限。必須先兩者都足夠，才允許進入 stop。
timeout 90s gcloud compute project-info describe --account "$APP26_ACCOUNT" --project "$APP26_PROJECT" --format=json > "$APP26_DIR/global-quota.json"
timeout 90s gcloud compute regions describe asia-east1 --account "$APP26_ACCOUNT" --project "$APP26_PROJECT" --format=json > "$APP26_DIR/region-quota.json"
python3 - "$APP26_DIR/global-quota.json" "$APP26_DIR/region-quota.json" <<'PY'
import json, sys
failed = False
for filename, metric in zip(sys.argv[1:], ('CPUS_ALL_REGIONS', 'CPUS')):
    data = json.load(open(filename))
    matches = [q for q in data.get('quotas', []) if q['metric'] == metric]
    if len(matches) != 1:
        raise SystemExit('拒絕停機：找不到唯一的 ' + metric)
    quota = matches[0]
    # 此腳本先確認原 12 核 VM 正在跑；停機會釋放它目前佔用的 12 核。
    required = max(float(quota['usage']), 12) - 12 + 16
    limit = float(quota['limit'])
    enough = limit == -1 or limit >= required
    print(f"{metric}: limit={limit:g}, usage={quota['usage']}, afterResize={required:g}, {'PASS' if enough else 'BLOCKED'}")
    failed = failed or not enough
if failed:
    raise SystemExit('拒絕停機：全球或區域 CPU 配額不足，請交 Assistant 確認配額與維護窗口；尚未 stop。')
PY
if (( APP26_PREFLIGHT_ONLY == 1 )); then
    echo "僅完成唯讀檢查，未停機或改設定；收據：$APP26_DIR"
    exit 0
fi
check_deadline

# Cloud Shell 中獨立背景看守：15 分鐘仍未完成就回復原機型並開機。
# 它不在即將停機的 VM 上，不增加雲端服務；Cloud Shell 必須保持運作。
nohup bash -c '
sleep 900
while [[ ! -f "$APP26_DIR/complete" ]]; do
    if rescue; then
        touch "$APP26_DIR/complete"
        exit 0
    fi
    echo "救援未完成，保留失敗記錄；60 秒後重試。" >&2
    sleep 60
done' \
    </dev/null >"$APP26_DIR/watchdog.log" 2>&1 &
APP26_WATCHDOG=$!
finish() {
    local app26_exit=$?
    trap - EXIT INT TERM
    if (( app26_exit != 0 )) || [[ $(state) != RUNNING ]]; then
        if ! rescue; then
            echo "救援未完成；看守保留並重試。收據：$APP26_DIR/watchdog.log" >&2
            (( app26_exit != 0 )) || app26_exit=1
            exit "$app26_exit"
        fi
    fi
    if [[ $(state) != RUNNING ]]; then
        echo "尚未確認 RUNNING，不標記完成、不停止看守。" >&2
        (( app26_exit != 0 )) || app26_exit=1
        exit "$app26_exit"
    fi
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
