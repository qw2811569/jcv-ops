# HA 安裝卡 · MacBook 監看

等 mac-mini 的 ha-pending 已換到本次版本、`jcv-ops/state` 實體目錄已存在，且正式機檢查設定已啟用 jcv-ops 再安裝。沿用 MacBook 既有的 SSH 別名、gh 登入和兩個 LaunchAgent，不加排程。確認原本週期分別是 1800、900 秒，且 deploy-drift 的 LaunchAgent 環境能找到 gh。若週期不同，把下方對應的 `--interval` 設為實際秒數（deploy-drift 可在腳本路徑後追加）。

## 在 MacBook 備份、複製

從已合併版本的 jcv-ops repo 根目錄開新 zsh，逐段執行。任一命令失敗就先停。記下印出的備份目錄，回退時使用同一份。舊 deploy-drift.state 格式也一併保留。

```zsh
set -e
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
mkdir -p "$dest" "$HOME/jcv-jobs/logs"
cp macbook-monitors/{deploy_drift,heartbeat_wrap,monitor_common}.py macmini/ha-pending/monitor_summary.py "$dest/"
```

## 只換 ProgramArguments

由 Python 展開家目錄，保留其他鍵與原本的 shell 腳本。先驗兩份再重載。讀回時只看執行參數與狀態，避免輸出環境變數。

```zsh
/usr/bin/python3 -I -B - <<'PY'
from pathlib import Path
import plistlib
home = Path.home()
monitor = home / "jcv-jobs/monitor"
dest = monitor / "macbook-monitors"
for name, args in (
    ("deploy-drift", [str(dest / "deploy_drift.py")]),
    ("main-ci-red", [str(dest / "heartbeat_wrap.py"), "--name", "main-ci-red",
                     "--interval", "900", "--", "/bin/zsh", str(monitor / "main-ci-red.sh")]),
):
    path = home / "Library/LaunchAgents" / f"local.jcv.{name}.plist"
    data = plistlib.loads(path.read_bytes())
    data["ProgramArguments"] = ["/usr/bin/python3", *args]
    path.write_bytes(plistlib.dumps(data, sort_keys=False))
PY
plutil -lint "$agents/local.jcv.deploy-drift.plist" "$agents/local.jcv.main-ci-red.plist"
domain="gui/$(id -u)"
for name in deploy-drift main-ci-red; do
  label="local.jcv.$name"
  launchctl bootout "$domain/$label"
  launchctl bootstrap "$domain" "$agents/$label.plist"
  launchctl print "$domain/$label" | sed -n '/arguments = {/,/}/p; /state = /p; /last exit code = /p'
done
```

## 首輪驗收（mac-mini）

等兩個原排程各跑完一次。在 mac-mini 執行下列指令。確認兩筆時間都是切換後、摘要符合實況。正常應為 `ok`，超過寬限期的版本應為 `stale` 並列出 repo 和落後分鐘數。第一次 `fail` 尚未觸發告警，仍要查明原因；連續兩次為 `log_error`。沒收到檔案是 `empty`，超過兩個週期再加十分鐘是 `stale`。若沒有兩筆，先查 jcv-ops 檢查設定和 MacBook 本地 log。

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

## 回退（MacBook）

使用上面記下的 `backup` 和同一組路徑。還原 plist 並驗證，卸載後再還原舊監看狀態。若上次 bootstrap 已失敗，先用 `launchctl print` 確認該項未載入，略過該項 bootout。

```zsh
for name in deploy-drift main-ci-red; do
  cp -p "$backup/local.jcv.$name.plist" "$agents/"
done
plutil -lint "$agents/local.jcv.deploy-drift.plist" "$agents/local.jcv.main-ci-red.plist"
for name in deploy-drift main-ci-red; do
  label="local.jcv.$name"
  launchctl bootout "$domain/$label"
  if [[ "$name" == deploy-drift ]]; then
    if [[ -f "$backup/deploy-drift.state" ]]; then
      cp -p "$backup/deploy-drift.state" "$monitor/"
    elif [[ -f "$monitor/deploy-drift.state" ]]; then
      mv "$monitor/deploy-drift.state" "$backup/new-deploy-drift.state"
    fi
  fi
  launchctl bootstrap "$domain" "$agents/$label.plist"
  launchctl print "$domain/$label" | sed -n '/arguments = {/,/}/p; /state = /p'
done
```

回退後不再送回報，mac-mini 會顯示過期。舊 deploy-drift 的 GCP 目標仍停機。
