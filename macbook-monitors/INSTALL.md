# HA 安裝卡 · MacBook 監看

等 mac-mini 的 ha-pending 換到本次版本、`jcv-ops/state` 實體目錄已存在，且正式機檢查設定已啟用 jcv-ops 再安裝。沿用原本的 SSH 別名、gh 登入和 LaunchAgent。確認原本週期分別是 1800、900 秒；若不同，將下方對應的 `--interval` 設為實際秒數（deploy-drift 可在腳本路徑後追加）。

## 已安裝監看的 MacBook

已照舊卡換過兩份 plist 的人，即使首輪因缺檔而出現 `exit 2`，也只要從新版 jcv-ops repo 根目錄複製下列四個檔案。缺少的目錄會自動建立。確認 `ls -l` 列出四個檔案，少一個就停。**不用修改或重載 plist。**

```zsh
/bin/zsh -e <<'ZSH'
dest="$HOME/jcv-jobs/monitor/macbook-monitors"
mkdir -p "$dest" "$HOME/jcv-jobs/logs"
cp macbook-monitors/{deploy_drift,heartbeat_wrap,monitor_common}.py macmini/ha-pending/monitor_summary.py "$dest/"
ls -l "$dest"/{deploy_drift,heartbeat_wrap,monitor_common,monitor_summary}.py
ZSH
```

跳過下方備份試連和 plist 重載，等下一輪回報，確認 `received_at` 已更新。若 `current` 為 `null`，查看 `macbook_versions.rk.error`。

自媒體的正式機檢查從 `/Volumes/JCV-Projects/runtime/jcv-ops/state/macbook-monitors/deploy-drift.json` 讀取 `macbook_versions.rk.current`（小寫 40 碼 SHA，無法取得時為 `null`）和 `received_at`（回報接收時間）。不傳送連結路徑。

## 先在 MacBook 備份和試連

在已合併版本的 jcv-ops repo 根目錄用 zsh 執行。記下印出的備份路徑，另存一份在 `~/jcv-jobs/monitor/jo19-last-backup`。切換失敗直接回退，避免重跑覆蓋備份位置。每段都在子 shell 執行，若有錯誤就停下。

```zsh
/bin/zsh -e <<'ZSH'
agents="$HOME/Library/LaunchAgents"
monitor="$HOME/jcv-jobs/monitor"
dest="$monitor/macbook-monitors"
backup=$(mktemp -d "$monitor/jo19-backup.XXXXXXXX")
echo "$backup"
for name in deploy-drift main-ci-red; do
  cp -p "$agents/local.jcv.$name.plist" "$backup/"
done
if [[ -f "$monitor/deploy-drift.state" ]]; then
  cp -p "$monitor/deploy-drift.state" "$backup/"
fi
echo "$backup" > "$monitor/jo19-last-backup"
export PATH="/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"
command -v gh
gh api repos/qw2811569/jcv-courses/commits/deploy%2Fmap-login-on-32153c6a --jq .sha </dev/null
ssh -n -o BatchMode=yes -o ConnectTimeout=10 mac-mini /usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/current/ops_prod_versions.py
mkdir -p "$dest" "$HOME/jcv-jobs/logs"
cp macbook-monitors/{deploy_drift,heartbeat_wrap,monitor_common}.py macmini/ha-pending/monitor_summary.py "$dest/"
ls -l "$dest"/{deploy_drift,heartbeat_wrap,monitor_common,monitor_summary}.py
ZSH
```

確認輸出包含課程分支 SHA 和四筆正式版資料，三個要比對的版本都可讀。`ls -l` 必須列出四個檔案，少一個就停，不要改 plist。

## 只換 ProgramArguments 並重載

整段執行。保留其他鍵和原腳本。卸載後最多等 15 秒，未卸載完成就停止。讀回只列參數與狀態。若切換失敗，依下方回退。

```zsh
/bin/zsh -e <<'ZSH'
monitor="$HOME/jcv-jobs/monitor"
backup=$(cat "$monitor/jo19-last-backup")
cat > "$backup/reload.zsh" <<'RELOAD'
agents="$HOME/Library/LaunchAgents"
monitor="$HOME/jcv-jobs/monitor"
backup=${0:A:h}
domain="gui/$(id -u)"
if [[ "$1" == rollback ]]; then
  for name in deploy-drift main-ci-red; do
    cp -p "$backup/local.jcv.$name.plist" "$agents/"
  done
fi
plutil -lint "$agents/local.jcv.deploy-drift.plist" "$agents/local.jcv.main-ci-red.plist"
reload_monitor() {
  local name="$1" mode="$2" label="local.jcv.$1"
  if launchctl print "$domain/$label" >/dev/null 2>&1; then
    launchctl bootout "$domain/$label" || return 1
  fi
  for attempt in {1..15}; do
    launchctl print "$domain/$label" >/dev/null 2>&1 || break
    sleep 1
  done
  if launchctl print "$domain/$label" >/dev/null 2>&1; then
    echo "$label 卸載逾時" >&2
    return 1
  fi
  if [[ "$mode" == rollback && "$name" == deploy-drift ]]; then
    if [[ -f "$backup/deploy-drift.state" ]]; then
      cp -p "$backup/deploy-drift.state" "$monitor/" || return 1
    elif [[ -f "$monitor/deploy-drift.state" ]]; then
      mv "$monitor/deploy-drift.state" "$backup/new-deploy-drift.state" || return 1
    fi
  fi
  launchctl bootstrap "$domain" "$agents/$label.plist" || return 1
  launchctl print "$domain/$label" | sed -n '/arguments = {/,/}/p; /state = /p; /last exit code = /p'
}
set -o pipefail
failed=0
for name in deploy-drift main-ci-red; do
  reload_monitor "$name" "$1" || { echo "$name 重載失敗" >&2; failed=1; }
done
exit "$failed"
RELOAD
/bin/zsh -n "$backup/reload.zsh"
/usr/bin/python3 -I -B - <<'PY'
from pathlib import Path
import plistlib
home = Path.home()
monitor = home / "jcv-jobs/monitor"
dest = monitor / "macbook-monitors"
agents = home / "Library/LaunchAgents"
ci = agents / "local.jcv.main-ci-red.plist"
old = plistlib.loads(ci.read_bytes())["ProgramArguments"]
if old != ["/bin/zsh", str(monitor / "main-ci-red.sh")]:
    raise SystemExit("main-ci-red 參數與預期不同，尚未修改")
for name, args in (
    ("deploy-drift", [str(dest / "deploy_drift.py")]),
    ("main-ci-red", [str(dest / "heartbeat_wrap.py"), "--name", "main-ci-red",
                     "--interval", "900", "--", *old]),
):
    path = agents / f"local.jcv.{name}.plist"
    data = plistlib.loads(path.read_bytes())
    data["ProgramArguments"] = ["/usr/bin/python3", *args]
    path.write_bytes(plistlib.dumps(data, sort_keys=False))
PY
/bin/zsh -e "$backup/reload.zsh" install
ZSH
```

## 首輪驗收（mac-mini）

等兩個原排程各跑完一次。在 mac-mini 執行下列指令。確認兩筆時間都是切換後、摘要符合實況。正常應為 `ok`，超過寬限期的版本應為 `stale` 並列出 repo 和落後分鐘數。第一次 `fail` 尚未觸發告警，仍要查明原因。連續兩次為 `log_error`。沒收到檔案是 `empty`，超過兩個週期再加十分鐘是 `stale`。若沒有兩筆，先查 jcv-ops 檢查設定和 MacBook 本地 log。

```zsh
/usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/current/ha_pending.py --json |
  /usr/bin/python3 -I -B -c '
import json, sys
for repo in json.load(sys.stdin)["prod_checks"]["repos"]:
    if repo["repo"] == "jcv-ops":
        for item in repo["items"]:
            if item["id"] in ("main-ci-red", "deploy-drift"):
                print(item["id"], item["status"], item["detail"])'
```

## 回退（MacBook，可另開終端機）

先核對印出的備份目錄。下列指令呼叫安裝時留下的重載腳本，還原兩份 plist、lint、bootout、還原舊狀態、bootstrap 並讀回。若某項已卸載會跳過它的 bootout。任一項失敗仍會嘗試重載另一項。

```zsh
backup=$(cat "$HOME/jcv-jobs/monitor/jo19-last-backup")
echo "$backup"
[[ -n "$backup" ]] && /bin/zsh -e "$backup/reload.zsh" rollback
```

回退後不再送回報，mac-mini 會顯示過期。舊 deploy-drift 的 GCP 目標仍停機。
