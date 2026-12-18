# W2-3b 搬家手冊：`imap-backup` 遷入 `/Volumes/JCV-Projects/runtime/imap-backup/`（交 HA）

**本手冊由 HA 在 mac-mini 以一般帳號 `chenkuichen` 執行，全程不用 `sudo`、不新增 launchd 排程、不印出或雜湊任何憑證／金鑰內容。**

---

## 1. 概述與路徑對照

本次將 mac-mini 的 `tw.jcv.imap-backup` 程式與本機設定從內碟 `~/Library/Application Support/jcv-imap-backup/` 搬入外接 SSD `/Volumes/JCV-Projects/runtime/imap-backup/`，並同步納入雙卷 `VolumeUUID` 鎖定與 `known_hosts` 完整性檢查。路徑不再含空白，同時解除先前 OPS-52 的無空白路徑繞法。

| 項目 | 搬家前（舊位置） | 搬家後（正式 `runtime/`） | 備註 |
|---|---|---|---|
| 程式 | `~/Library/Application Support/jcv-imap-backup/macos-backup.py` | `/Volumes/JCV-Projects/runtime/imap-backup/macos-backup.py` | 權限 `0644`，`chenkuichen` 擁有 |
| 設定檔 | `~/Library/Application Support/jcv-imap-backup/config.json` | `/Volumes/JCV-Projects/runtime/imap-backup/config.json` | 權限 `0644`，`mounts` 須列雙卷 |
| 部署金鑰 | 舊 `config.json` 之 `key` 所指路徑 | `/Volumes/JCV-Projects/runtime/imap-backup/keys/deploy_key` | **權限必須維持 `0600`** |
| Known Hosts | 舊 `config.json` 之 `knownHosts`（含 OPS-52 繞法） | `/Volumes/JCV-Projects/runtime/imap-backup/known_hosts` | 權限 `0644`，非空且具完整 host key |
| 互斥鎖檔 | `~/Library/Application Support/jcv-imap-backup/run.lock` | `/Volumes/JCV-Projects/runtime/imap-backup/run.lock` | 持鎖前先驗證所屬 SSD 卷與 UUID |
| 加密卷資料／狀態 | `/Volumes/jcv-imap-recovery/jcv-imap-daily.zP1JmqJl/...` | **維持不動** | `data`/`exports`/`ledger`/`state`/`spool` 原地沿用，**不可重建 `state/repo`** |
| 日誌路徑 | `~/Library/Logs/jcv-imap-backup/run.log` | **維持不動** | 沿用既有 log 與 `plist` 設定 |
| LaunchAgent | `~/Library/LaunchAgents/tw.jcv.imap-backup.plist` | **同檔換版**（Label、17:05／23:20 排程不變） | 僅更新 `ProgramArguments` 兩條路徑 |

> **雙卷保護設計**：搬入 `/Volumes/JCV-Projects/runtime/imap-backup/` 後，`macos-backup.py` 會檢查所有位於 `/Volumes/` 下的路徑（含程式本身、`config.json`、`lock`、`key`、`knownHosts`、`exports`、`data`、`ledger`、`spool`、`state`），全部都必須落在 `config.json` `mounts` 所列且通過 `VolumeUUID` 驗證的掛載卷上，且持鎖前就會先確認 `lock` 所在卷已掛載，避免 SSD 未掛時誤在 `/Volumes/` 下建目錄。

---

## 2. 換版時間窗（務必避開 IMAP 排程窗）

換版會短暫 `bootout` `tw.jcv.imap-backup` 並執行手動 `run` 驗證，請務必避開所有 IMAP 正式排程窗（台北時間）：

- **禁止換版時段（台北時間）**：
  - 平日（週一～週五）`15:00–23:00`（`tw.jcv.imap.producer` 與 `17:05` `tw.jcv.imap-backup`）
  - 每日 `23:10–23:35`（`23:20` `tw.jcv.imap-backup`）
  - 每日 `23:55–00:20`（`00:05` `tw.jcv.imap.ledger-close`）
  - 週六 `09:50–10:20`（週六 `10:00` `tw.jcv.imap.producer`）
  - 每小時 `:05` 與 `:35` 前後 2 分鐘（`tw.jcv.imap.producer-watchdog`）
- **建議換版窗**：
  - **平日 `09:00–14:30`**（避開整點 `:05`／`:35`）
  - **週六 `11:00–16:30`** 或 **週日 `09:00–16:30`**（避開整點 `:05`／`:35`）

---

## 3. 前置檢查（唯讀、不印金鑰內容）

在 mac-mini 開啟終端機，先定義固定變數（不改任何檔案）：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
VOL_RECOVERY=/Volumes/jcv-imap-recovery
VOL_PROJECTS=/Volumes/JCV-Projects
OLD_PROG="$HOME/Library/Application Support/jcv-imap-backup"
NEW_PROG=/Volumes/JCV-Projects/runtime/imap-backup
PY=/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14
LOGDIR="$HOME/Library/Logs/jcv-imap-backup"
AGENT="$HOME/Library/LaunchAgents/tw.jcv.imap-backup.plist"
```

依序執行以下唯讀檢查，任一項不符就停下回報：

### 3.1 帳號、時區、Python 與工具

```sh
test "$(id -un)" = chenkuichen && echo USER_OK
readlink /etc/localtime | grep -q '/zoneinfo/Asia/Taipei$' && echo TZ_OK
test -x "$PY" && "$PY" -IB -c 'import sys; assert sys.version_info[:3] == (3, 14, 11); print("PY_OK", sys.version.split()[0])'
/usr/bin/git --version && test -x /usr/bin/sandbox-exec && echo TOOLS_OK
```

### 3.2 確認無進行中備份與殘留鎖標記

```sh
pgrep -fl 'macos-backup.py' || echo NO_ACTIVE_BACKUP_PROC
ls -la "$OLD_PROG"
```

預期：`NO_ACTIVE_BACKUP_PROC`，且 `$OLD_PROG` 內沒有 `run.lock.active` 或 `run.lock.unsafe`（若有殘留標記，先依 `docs/deploy/ops51-imap-backup-macos.md`「安全停點與復原」處理）。

### 3.3 確認雙卷掛載、取得兩個 `VolumeUUID` 並驗證無 symlink

```sh
test "$(/usr/sbin/diskutil info -plist "$VOL_RECOVERY" | plutil -extract MountPoint raw -)" = "$VOL_RECOVERY" && echo RECOVERY_MOUNT_OK
test "$(/usr/sbin/diskutil info -plist "$VOL_PROJECTS" | plutil -extract MountPoint raw -)" = "$VOL_PROJECTS" && echo PROJECTS_MOUNT_OK
RECOVERY_UUID=$(/usr/sbin/diskutil info -plist "$VOL_RECOVERY" | plutil -extract VolumeUUID raw -)
PROJECTS_UUID=$(/usr/sbin/diskutil info -plist "$VOL_PROJECTS" | plutil -extract VolumeUUID raw -)
echo "RECOVERY_UUID=$RECOVERY_UUID"
echo "PROJECTS_UUID=$PROJECTS_UUID"
test "$(/usr/bin/python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$VOL_PROJECTS/runtime")" = "$VOL_PROJECTS/runtime" && echo RUNTIME_REALPATH_OK
```

預期：印出 `RECOVERY_MOUNT_OK`、`PROJECTS_MOUNT_OK`、兩組標準 UUID（`8-4-4-4-12` 大寫十六進位）及 `RUNTIME_REALPATH_OK`。若 `/Volumes/...` 只是未掛載的空目錄，`MountPoint` 不會等於該路徑，必須停下掛卷。

### 3.4 唯讀檢查現行 `config.json`、`deploy_key` 權限與 `known_hosts` 完整性

```sh
OLD_CONF="$OLD_PROG/config.json"
OLD_KEY=$(/usr/bin/python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["key"])' "$OLD_CONF")
OLD_KNOWN=$(/usr/bin/python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["knownHosts"])' "$OLD_CONF")
echo "OLD_KEY=$OLD_KEY"
echo "OLD_KNOWN=$OLD_KNOWN"
stat -f '%Su %Sp %N' "$OLD_KEY"
test -s "$OLD_KNOWN" && echo KNOWN_HOSTS_NONEMPTY
diff -u "$OPS_REPO/imap-backup/known_hosts.github" "$OLD_KNOWN" || true
```

預期：
- `OLD_KEY` 權限為 `chenkuichen -rw-------`（即 `0600`，**嚴禁印出檔案內容或雜湊**）。
- `OLD_KNOWN` 非空（兼容先前 OPS-52 無空白路徑繞法），內容應涵蓋 `imap-backup/known_hosts.github` 之 `github.com ssh-ed25519 ...` host key。

### 3.5 拉取已合併 `main` 並執行離線測試

```sh
cd "$OPS_REPO"
test "$(git branch --show-current)" = main && test -z "$(git status --porcelain)" && git pull --ff-only
"$PY" -B imap-backup/test_macos.py
```

預期：`test_macos.py` 全部測試通過，最後一行印出 `OK`。

---

## 4. 備份與安全停點

於安全時間窗內執行：

```sh
UID_NUM=$(id -u)
BACKUP_DIR="$LOGDIR/plist-backups"
mkdir -p "$BACKUP_DIR"
chmod 0700 "$BACKUP_DIR"
test ! -e "$BACKUP_DIR/tw.jcv.imap-backup.plist.pre-runtime" && cp -p "$AGENT" "$BACKUP_DIR/tw.jcv.imap-backup.plist.pre-runtime"
launchctl bootout "gui/$UID_NUM/tw.jcv.imap-backup"
/usr/bin/python3 -c 'import fcntl,os,sys; fd=os.open(sys.argv[1], os.O_RDONLY); fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB); print("OLD_LOCK_FREE")' "$OLD_PROG/run.lock"
```

預期：備份檔已產生，排程已暫時卸載，且印出 `OLD_LOCK_FREE`。**原 `$OLD_PROG` 目錄暫時完整保留不刪，供驗收期間即時回退。**

---

## 5. 搬家與換版步驟

### 5.1 建立新目錄並安裝程式、`known_hosts` 與金鑰

```sh
umask 077
mkdir -p "$NEW_PROG/keys"
chmod 0700 "$NEW_PROG" "$NEW_PROG/keys"

install -m 0644 "$OPS_REPO/imap-backup/macos-backup.py" "$NEW_PROG/macos-backup.py"
cmp "$OPS_REPO/imap-backup/macos-backup.py" "$NEW_PROG/macos-backup.py" && echo PROGRAM_OK

install -m 0644 "$OLD_KNOWN" "$NEW_PROG/known_hosts"
stat -f '%Su %Sp %N' "$NEW_PROG/known_hosts"
grep -v '^[[:space:]]*#' "$NEW_PROG/known_hosts" | grep -q 'github\.com ssh-ed25519 ' && echo KNOWN_HOSTS_OK

install -m 0600 "$OLD_KEY" "$NEW_PROG/keys/deploy_key"
stat -f '%Su %Sp %N' "$NEW_PROG/keys/deploy_key"
cmp -s "$OLD_KEY" "$NEW_PROG/keys/deploy_key" && echo KEY_MATCH_OK
```

預期：
- 印出 `PROGRAM_OK`、`KNOWN_HOSTS_OK`、`KEY_MATCH_OK`。
- `$NEW_PROG/keys/deploy_key` 顯示 `chenkuichen -rw-------`（`0600`）。
- `$NEW_PROG/known_hosts` 顯示 `chenkuichen -rw-r--r--`（`0644`）且含完整 GitHub host key。

### 5.2 產生新 `config.json`（沿用既有加密卷路徑、補齊雙卷 `mounts`）

從舊 `config.json` 繼承 `exports`、`data`、`ledger`、`spool`、`state`、`remote`、`dailyGate`，並將 `lock`、`key`、`knownHosts` 改指 `$NEW_PROG`、將 `mounts` 寫為雙卷：

```sh
env OLD_CONF="$OLD_CONF" NEW_PROG="$NEW_PROG" \
  VOL_RECOVERY="$VOL_RECOVERY" RECOVERY_UUID="$RECOVERY_UUID" \
  VOL_PROJECTS="$VOL_PROJECTS" PROJECTS_UUID="$PROJECTS_UUID" \
  /usr/bin/python3 -I - <<'PY'
import json, os
from pathlib import Path

old = json.loads(Path(os.environ['OLD_CONF']).read_text())
new_prog = os.environ['NEW_PROG']
cfg = {
    'schema': 'jcv.imap-backup-macos/v1',
    'exports': old['exports'],
    'data': old['data'],
    'ledger': old['ledger'],
    'mounts': [
        {'path': os.environ['VOL_RECOVERY'], 'volumeUUID': os.environ['RECOVERY_UUID']},
        {'path': os.environ['VOL_PROJECTS'], 'volumeUUID': os.environ['PROJECTS_UUID']},
    ],
    'spool': old['spool'],
    'state': old['state'],
    'lock': f'{new_prog}/run.lock',
    'key': f'{new_prog}/keys/deploy_key',
    'knownHosts': f'{new_prog}/known_hosts',
    'remote': old['remote'],
    'dailyGate': old.get('dailyGate'),
}
out_path = Path(new_prog) / 'config.json'
fd = os.open(str(out_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
try:
    os.write(fd, (json.dumps(cfg, indent=2) + '\n').encode())
finally:
    os.close(fd)
os.chmod(out_path, 0o644)
print('CONF_WRITTEN')
PY
```

### 5.3 切換 plist 前的三道實機驗證

```sh
"$PY" -IB "$NEW_PROG/macos-backup.py" check-config --config "$NEW_PROG/config.json"
"$PY" -IB "$NEW_PROG/macos-backup.py" audit --config "$NEW_PROG/config.json"
"$PY" -IB "$NEW_PROG/macos-backup.py" run --config "$NEW_PROG/config.json"
```

預期：
1. `check-config` 結束碼 0，JSON 含 `"status": "CONFIG_OK"`、`"keyMode": "0600"`、`"knownHostsEntries"` >= 1、`mounts` 含兩個卷。
2. `audit` 結束碼 0，JSON 含 `"status": "PASS"`、`"problems": []`。
3. `run` 結束碼 0，最後一行 `"status": "RUN_OK"`，中間有 `"remote verified <40碼> run <runId>"`。

確認無誤後核對最新收據與遠端一致：

```sh
STATE=$(/usr/bin/python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["state"])' "$NEW_PROG/config.json")
LATEST_RECEIPT=$(ls -t "$STATE/receipts" | head -1)
cat "$STATE/receipts/$LATEST_RECEIPT"
/usr/bin/env -i PATH=/usr/bin:/bin HOME="$STATE" GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 \
  GIT_SSH_COMMAND="/usr/bin/ssh -F /dev/null -i '$NEW_PROG/keys/deploy_key' -o BatchMode=yes -o IdentitiesOnly=yes -o IdentityAgent=none -o StrictHostKeyChecking=yes -o GlobalKnownHostsFile=/dev/null -o 'UserKnownHostsFile=\"$NEW_PROG/known_hosts\"'" \
  /usr/bin/git -C "$STATE/repo" ls-remote origin refs/heads/data/imap-daily
```

預期：收據的 `head` 等於 `ls-remote` 回傳的 SHA。

### 5.4 安裝並載入新版 LaunchAgent

```sh
/usr/bin/plutil -lint "$OPS_REPO/imap-backup/macos/tw.jcv.imap-backup.plist"
install -m 0644 "$OPS_REPO/imap-backup/macos/tw.jcv.imap-backup.plist" "$AGENT"
launchctl bootstrap "gui/$UID_NUM" "$AGENT"
launchctl print "gui/$UID_NUM/tw.jcv.imap-backup" | grep -E 'state =|program =|macos-backup\.py|config\.json|Hour|Minute|last exit code ='
```

預期：`plutil` 回 `OK`；`launchctl print` 顯示程式與設定均已指向 `/Volumes/JCV-Projects/runtime/imap-backup/`，排程仍為 `17:05` 與 `23:20`。

---

## 6. 健康驗證（launchd + TCC + 遠端 readback）

在安全時間窗內以 launchd 實跑一場，確認 TCC 權限與環境變數下能正常存取雙卷並推送：

```sh
launchctl kickstart "gui/$UID_NUM/tw.jcv.imap-backup"
sleep 120
tail -n 25 "$LOGDIR/run.log"
launchctl print "gui/$UID_NUM/tw.jcv.imap-backup" | grep -E 'state =|runs =|last exit code ='
```

預期：
- `run.log` 最後一段含 `remote verified` 與 `"status": "RUN_OK"`，無 `Operation not permitted` 或 `PermissionError`。
- `last exit code = 0`。
- 若 `com.jiucai.mac-disk-watch`（`prod-watch`）有巡檢到，確認下輪未對 `tw.jcv.imap-backup` 產生告警。

---

## 7. 自然驗收窗與舊目錄收尾

1. **自然驗收窗（連續 2 場，台北時間下一個 `17:05` 與 `23:20`）**：
   兩場過後各自開終端機執行（先重設變數，不依賴先前的 shell 工作階段）：
   ```sh
   NEW_PROG=/Volumes/JCV-Projects/runtime/imap-backup
   OLD_PROG="$HOME/Library/Application Support/jcv-imap-backup"
   LOGDIR="$HOME/Library/Logs/jcv-imap-backup"
   STATE=$(/usr/bin/python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["state"])' "$NEW_PROG/config.json")

   tail -n 40 "$LOGDIR/run.log"
   launchctl print "gui/$(id -u)/tw.jcv.imap-backup" | grep -E 'runs =|last exit code ='
   LATEST_RECEIPT=$(ls -t "$STATE/receipts" | head -1)
   cat "$STATE/receipts/$LATEST_RECEIPT"
   /usr/bin/env -i PATH=/usr/bin:/bin HOME="$STATE" GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 \
     GIT_SSH_COMMAND="/usr/bin/ssh -F /dev/null -i '$NEW_PROG/keys/deploy_key' -o BatchMode=yes -o IdentitiesOnly=yes -o IdentityAgent=none -o StrictHostKeyChecking=yes -o GlobalKnownHostsFile=/dev/null -o 'UserKnownHostsFile=\"$NEW_PROG/known_hosts\"'" \
     /usr/bin/git -C "$STATE/repo" ls-remote origin refs/heads/data/imap-daily
   ```
   兩場皆須符合：最新收據 `runId` 對應當天 `T1705`／`T2320`、`run.log` 結尾為 `RUN_OK`、`remote verified`、收據 `head` 等於遠端 `ls-remote` SHA、`last exit code = 0`。

2. **舊目錄改名留存（不直接刪除，保留至少 7 天）**：
   連續 2 場自然排程通過後，再將舊目錄改名封存（若有位於 `Application Support` 外的 OPS-52 無空白 `known_hosts` 繞法檔，**7 天保留期內維持原位不動**，避免回退時舊 `config.json` 找不到該檔；期滿確認不需回退後再另行清理）：
   ```sh
   mv "$OLD_PROG" "$OLD_PROG.retired-$(date +%Y%m%d)"
   ```

---

## 8. 回退步驟

若新路徑執行出現異常、TCC 拒絕存取或自然排程失敗，立刻執行以下步驟退回 `~/Library/Application Support/jcv-imap-backup/`（**全程保留 `$STATE`、`$SPOOL`、`$LOGDIR` 與 `$NEW_PROG` 供查因，不動遠端已推 commit**）：

```sh
UID_NUM=$(id -u)
OLD_PROG="$HOME/Library/Application Support/jcv-imap-backup"
AGENT="$HOME/Library/LaunchAgents/tw.jcv.imap-backup.plist"
BACKUP_PLIST="$HOME/Library/Logs/jcv-imap-backup/plist-backups/tw.jcv.imap-backup.plist.pre-runtime"

launchctl bootout "gui/$UID_NUM/tw.jcv.imap-backup" 2>/dev/null || true
pgrep -fl 'macos-backup.py' || echo NO_ACTIVE_BACKUP_PROC
```

確認沒有殘留行程後（若有，依 `docs/deploy/ops51-imap-backup-macos.md` 等待寫入組結束再繼續）：

```sh
# 若第 7 節已將舊目錄改名，先移回原位
RETIRED=$(find "$(dirname "$OLD_PROG")" -maxdepth 1 -type d -name 'jcv-imap-backup.retired-*' | sort -r | head -1)
test -n "$RETIRED" && test ! -e "$OLD_PROG" && mv "$RETIRED" "$OLD_PROG"

cp -p "$BACKUP_PLIST" "$AGENT"
/usr/bin/plutil -lint "$AGENT"
launchctl bootstrap "gui/$UID_NUM" "$AGENT"
launchctl kickstart "gui/$UID_NUM/tw.jcv.imap-backup"
sleep 120
tail -n 25 "$HOME/Library/Logs/jcv-imap-backup/run.log"
launchctl print "gui/$UID_NUM/tw.jcv.imap-backup" | grep -E 'state =|last exit code ='
```

預期：回退後 `run.log` 恢復 `RUN_OK`，`last exit code = 0`。
