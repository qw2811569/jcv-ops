# OPS-51 操作卡：mac-mini 每日備份（macOS 版，交 HA）

**本卡由 HA 在 mac-mini 照抄執行。** 程式：`imap-backup/macos-backup.py`；排程：`imap-backup/macos/tw.jcv.imap-backup.plist`。Linux 版 `imap-backup.py`、systemd unit 和控制指紋 `C` 都沒改，OPS-41 卡照舊。不要拿 OPS-41 的 B9 `verify`（systemd journal）來驗 macOS，本卡用 M 段的收據驗。

每一步都要核對預期結果，不符就停下，把收據回報到 `/Volumes/JCV-Projects/tools/prod-requests/jcv-ops-imap-daily-mac-preflight.md` 的「## 結果」，不要硬做下一步。**收據不貼資料正文、金鑰或 `.env`。**

## 這版做什麼、不做什麼

- 一場備份由 root 跑 `run`，流程是：核對時區為 Asia/Taipei → 取得 `run.lock`（重疊就回 `overlap_refused`，結束碼 75）→ 核對掛載卷的 UUID 與 `GlobalPermissionsEnabled` → 產生本輪 ID → 以收集帳號跑 `collect` → 以推送帳號跑 `push`。root 只負責降權和啟動子程序，不讀來源，也不讀金鑰。
- `collect`：用 `sandbox-exec` 禁止所有網路，只能寫 spool，也讀不到 state 和金鑰。27 批全部驗過才封存成 `run-<ID>`（同檔案系統的原子 no-clobber）。**任何一批失敗，整輪就不封存、不推**，這點跟 Linux 的「部分成功也推」不同。
- `push`：讀不到帳本來源，也讀不到其他輪的包。先原子領取本輪 ID（重放回 `replay_refused`），重驗本輪包，只推 `jcv-courses` 的 `data/imap-daily`。推完用遠端讀回驗證：commit 要等於本機 HEAD，本輪每個檔的 blob 雜湊也要對得上。沒有變更也照樣驗證。收據寫在 `state/receipts/<ID>.json`。
- 斷網、衝突、回退時都保留未推的 commit：斷網時 commit 留在 `state/repo`，下一輪一起推；接不上遠端時，整份 clone 改名成 `repo.retired-*` 保存。
- **每日 reader 尚未移植**：設定的 `dailyGate` 必須是 `null`，這版只備份帳本匯出批次，以及 state 裡 Linux 留下的未推 commit。reader、monitor、ledger-export 和發布器都另案處理。**這套排程跑成功，不代表上游資料已經恢復更新。**

### 超大單檔的處理（批次 `batch-20261128T002600+0800-e903812f`，單檔 44,205,650 bytes）

- 預設單檔上限沿用 Linux 的 16 MiB，批次上限 128 MiB、項目數上限 40000 都不變。Linux 程式完全沒改。
- 只有設定檔 `oversizeEvents` 中逐筆釘死的事件，可以放寬到 64 MiB，四個欄位（批次、路徑、sha256、bytes）必須全部相符。64 MiB 低於 GitHub 單檔 100 MiB 的硬上限。這類事件以串流方式複製，邊複製邊核 sha256；推上遠端後會再核 blob。數值不符時回 `oversize_not_pinned` 或 `batch_size_limit`，整輪失敗，不跳過、不截斷，也不改寫歷史批次。
- 釘死的值只能從 M4 `audit` 回 `PASS` 的輸出抄，不能自己猜。
- 還原路徑：直接從 `data/imap-daily` 的 `ledger/batch-…/` 取原檔 bytes，交給 P4 的 `scripts/imap/ledger-export-intake.mjs` 處理（該工具沒有單檔上限，作法見 OPS-41 卡 E 段）。舊開發機的 `read-exports.py`／`pull-exports.py` 有 16 MiB 上限，但不在這條路徑上，不要拿它們還原這一批。

## M0 變數（每開一個新終端機都要重貼）

`WORK` 填 preflight 印出的 `WORK=` 路徑，`VOL` 填它所在的加密卷掛載點。

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
VOL='/Volumes/請填加密卷'
WORK='/Volumes/請填加密卷/jcv-imap-daily.XXXXXXXX'
PROG=/Library/JCV/imap-backup
CONF=$PROG/config.json
CU=_jcvimapcollect; PU=_jcvimappush; CUID=461; PUID=462
DATA="$WORK/var/lib/jcv-imap"; EXP="$DATA/ledger-exports"; LEDGER="$DATA/prediction-ledger"
STATE="$WORK/var/lib/jcv-imap-backup"; SPOOL="$WORK/macos-spool"
KEYDIR=/private/var/db/jcv-imap-backup-push; KEY=$KEYDIR/deploy_key
LOCK=/private/var/db/jcv-imap-backup/run.lock
RUN() { sudo /usr/bin/python3 -IB "$PROG/macos-backup.py" "$@" --config "$CONF"; }
```

## M1 前置檢查（唯讀）

```sh
readlink /etc/localtime | grep -q '/zoneinfo/Asia/Taipei$' && echo TZ_OK
/usr/bin/python3 -c 'import sys; assert sys.version_info >= (3, 9); print("PY_OK", sys.version.split()[0])'
/usr/bin/git --version && test -x /usr/bin/sandbox-exec && echo TOOLS_OK
/usr/sbin/diskutil info -plist "$VOL" | plutil -extract VolumeUUID raw -
/usr/sbin/diskutil info -plist "$VOL" | plutil -extract GlobalPermissionsEnabled raw -
test -d "$EXP" && test -d "$LEDGER" && test -d "$STATE/repo/.git" && echo PATHS_OK
pmset -g | grep -E ' sleep '
```

預期結果：印出 `TZ_OK`、`PY_OK 3.9+`、`TOOLS_OK` 和 `PATHS_OK`，並且印出一行 UUID，記為 `VOLUUID`。

- 時區不對：用 `sudo systemsetup -settimezone Asia/Taipei` 改好，再重跑 M1。
- `GlobalPermissionsEnabled` 是 `false`：跑 `sudo diskutil enableOwnership "$VOL"` 後重跑 M1。沒開這個選項，帳號隔離就無效，程式會回 `mount_ownership_disabled`。
- 系統睡眠（`sleep` 不是 0）會讓排程延到醒來才跑。是否要關閉睡眠由 HA 決定，但要記下目前設定。
- 加密卷沒掛上時，每一場都會回 `mount_missing`，不會推。重開機後要記得重新掛載。

## M2 拉主線、跑離線測試

```sh
cd "$OPS_REPO" && test "$(git branch --show-current)" = main && test -z "$(git status --porcelain)" && git pull --ff-only
/usr/bin/python3 -B imap-backup/test_macos.py
```

預期：`git pull` 回 `Fast-forward` 或 `Already up to date`；測試最後一行是 `OK`。

## M3 建帳號、目錄、權限（寫入 mac-mini，排程仍關）

```sh
id "$CU" 2>/dev/null || id "$PU" 2>/dev/null && { echo STOP_ACCOUNT_EXISTS; false; }
test -z "$(dscl . -search /Users UniqueID $CUID)$(dscl . -search /Users UniqueID $PUID)$(dscl . -search /Groups PrimaryGroupID $CUID)$(dscl . -search /Groups PrimaryGroupID $PUID)" || { echo STOP_ID_TAKEN; false; }
for spec in "$CU $CUID" "$PU $PUID"; do
  set -- $spec
  sudo dscl . -create /Groups/$1 && sudo dscl . -create /Groups/$1 PrimaryGroupID $2 && sudo dscl . -create /Groups/$1 Password '*' &&
  sudo dscl . -create /Users/$1 && sudo dscl . -create /Users/$1 UniqueID $2 && sudo dscl . -create /Users/$1 PrimaryGroupID $2 &&
  sudo dscl . -create /Users/$1 UserShell /usr/bin/false && sudo dscl . -create /Users/$1 NFSHomeDirectory /var/empty &&
  sudo dscl . -create /Users/$1 Password '*' && sudo dscl . -create /Users/$1 IsHidden 1 || { echo STOP_DSCL; break; }
done
```

`STOP_ACCOUNT_EXISTS`：帳號已經存在，表示之前跑過。不要刪除帳號，停下回報。`STOP_ID_TAKEN`：UID 或 GID 已被占用，換成其他沒人用的 4xx 數字後重跑，並在收據裡記下實際用的值。

```sh
sudo install -d -o root -g wheel -m 0755 /Library/JCV "$PROG"
sudo install -o root -g wheel -m 0644 "$OPS_REPO/imap-backup/macos-backup.py" "$PROG/macos-backup.py"
sudo install -o root -g wheel -m 0644 "$OPS_REPO/imap-backup/known_hosts.github" "$PROG/known_hosts"
sudo install -d -o root -g wheel -m 0700 /Library/Logs/jcv-imap-backup /private/var/db/jcv-imap-backup
sudo install -d -o "$PU" -g "$PU" -m 0700 "$KEYDIR"
sudo install -d -o "$CU" -g "$CU" -m 0700 "$SPOOL"
sudo chmod +a "user:$PU allow list,search,read,readattr,readextattr,readsecurity,file_inherit,directory_inherit" "$SPOOL"
# state 是快照搬來的 Linux 備份狀態（可能有未推 commit）：只換擁有者，不刪不重建。
sudo chown -R "$PU:$PU" "$STATE" && sudo chmod 0700 "$STATE"
# 匯出批次保留原本的 0700/0600，只加收集帳號的唯讀 ACL；擁有者必須一致（collect 會核）。
test "$(sudo find "$EXP" \( -type f -o -type d \) -exec stat -f '%u:%g' {} + | sort -u | wc -l | tr -d ' ')" = 1 || echo STOP_EXPORT_OWNER_MIXED
sudo find "$EXP" -type d -exec chmod +a "user:$CU allow list,search,readattr,readextattr,readsecurity" {} +
sudo find "$EXP" -type f -exec chmod +a "user:$CU allow read,readattr,readextattr,readsecurity" {} +
# 只開「穿過」上層目錄的權限，不開列目錄。
for d in "$VOL" "$WORK" "$WORK/var" "$WORK/var/lib" "$DATA"; do sudo chmod +a "user:$CU allow search" "$d"; done
for d in "$VOL" "$WORK" "$WORK/var" "$WORK/var/lib"; do sudo chmod +a "user:$PU allow search" "$d"; done
```

`STOP_EXPORT_OWNER_MIXED`：匯出目錄裡的擁有者不一致，停下回報。不要自己 `chown` 來源。

**HA 注入私有檔**：把快照裡唯一的推送金鑰放到推送帳號的私有目錄。不要印出內容，也不要用管理者自己的 SSH 金鑰代替。

```sh
SRC_KEY=/Volumes/jcv-prod-snapshot/var-lib-etc-20261130/etc/jcv-imap-backup/deploy_key
sudo test -f "$SRC_KEY" && sudo test ! -e "$KEY" && sudo install -o "$PU" -g "$PU" -m 0600 "$SRC_KEY" "$KEY" && echo KEY_PLACED
```

找不到來源金鑰時回報缺件，不要另外產生金鑰。`backup.conf` 不需要。

**寫設定檔**：先把 M1 印出的 UUID 填進 `VOLUUID`。`oversizeEvents` 這時先留空，等 M4 通過後再填。

```sh
VOLUUID='請填M1印出的UUID'
sudo env VOL="$VOL" VOLUUID="$VOLUUID" DATA="$DATA" EXP="$EXP" LEDGER="$LEDGER" STATE="$STATE" SPOOL="$SPOOL" \
  KEY="$KEY" LOCK="$LOCK" PROG="$PROG" CU="$CU" PU="$PU" CONF="$CONF" /usr/bin/python3 -I -c '
import json, os
e = os.environ
c = {"schema": "jcv.imap-backup-macos/v1", "exports": e["EXP"], "data": e["DATA"], "ledger": e["LEDGER"],
     "mounts": [{"path": e["VOL"], "volumeUUID": e["VOLUUID"]}], "spool": e["SPOOL"], "state": e["STATE"],
     "lock": e["LOCK"], "key": e["KEY"], "knownHosts": e["PROG"] + "/known_hosts",
     "remote": "git@github.com:qw2811569/jcv-courses.git", "dailyGate": None,
     "collectUser": e["CU"], "pushUser": e["PU"], "oversizeEvents": []}
fd = os.open(e["CONF"], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
os.write(fd, (json.dumps(c, indent=2) + "\n").encode()); os.close(fd)'
sudo chown root:wheel "$CONF" && sudo chmod 0644 "$CONF" && echo CONF_WRITTEN
```

如果 `$CONF` 已經存在會直接失敗（不覆蓋舊檔）。確認舊檔是本卡寫的才能刪掉重來。設定檔裡的路徑必須是真實路徑，不能經過 symlink：`/var` 要寫成 `/private/var`；卷名有空白可以，但不能含引號或反斜線。

## M4 先驗帳本、匯出收據與已匯出集合（唯讀）

```sh
mkdir -p "$OPS_REPO/.tmp" && RUN audit | tee "$OPS_REPO/.tmp/ops51-audit.json"
```

`audit` 只讀，不寫游標、不匯出、不推送，會逐檔核對 27 批的 manifest、receipt、事件 sha256，以及帳本來源的 hash。預期結果：

- 結束碼 0、`"status": "PASS"`、`"batches": 27`、`problems` 是 `[]`。
- `lastBatch` 是快照中最新的一批。
- `oversizeEvents` 只有一筆，`batch` 是 `batch-20261128T002600+0800-e903812f`，`bytes` 是 `44205650`。
- 記下 `exportedEvents`、`exportedSetSha256` 和 `ledgerEventsNotYetExported`。日後匯出移植時，要以這組已匯出集合為基線，不能從空游標開始。

`FAIL`：不要往下做。回報 `problems`、`missingSample`、`mismatchedSample`（這些只有路徑和 hash）。不要刪除批次，也不要重建游標、`.writer` 或鎖。

通過後，把那一筆原樣填進設定檔（四個欄位全部照抄）：

```sh
sudo /usr/bin/python3 -I -c '
import json, sys
conf, audit = sys.argv[1], json.load(open(sys.argv[2]))
assert audit["status"] == "PASS" and len(audit["oversizeEvents"]) == 1, "STOP"
c = json.load(open(conf)); c["oversizeEvents"] = audit["oversizeEvents"]
open(conf + ".new", "w").write(json.dumps(c, indent=2) + "\n")' "$CONF" "$OPS_REPO/.tmp/ops51-audit.json" &&
  sudo chown root:wheel "$CONF.new" && sudo chmod 0644 "$CONF.new" && sudo mv "$CONF.new" "$CONF" && RUN audit | tail -1
```

**核對 Git 狀態（只讀，不推）**：記錄保存下來的 HEAD、未推的 commit 數，以及遠端分支目前的 HEAD。

```sh
G() { sudo -u "$PU" env HOME="$STATE" GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 \
  GIT_SSH_COMMAND="/usr/bin/ssh -F /dev/null -i $KEY -o BatchMode=yes -o IdentitiesOnly=yes -o IdentityAgent=none -o StrictHostKeyChecking=yes -o GlobalKnownHostsFile=/dev/null -o UserKnownHostsFile=$PROG/known_hosts" \
  /usr/bin/git -C "$STATE/repo" "$@"; }
G remote get-url origin; G symbolic-ref --short HEAD; G rev-parse HEAD origin/data/imap-daily
G rev-list --count origin/data/imap-daily..HEAD; G ls-remote origin refs/heads/data/imap-daily
```

預期：`origin` 是 `git@github.com:qw2811569/jcv-courses.git`，分支是 `data/imap-daily`。記下三個 SHA 和未推數。如果 `ls-remote` 的 SHA 不是本機 `origin/data/imap-daily` 的祖先或同一個，代表遠端有新 commit，下一步 M6 會自動接上。不要 force push。

## M5 權限隔離驗收（唯讀）

```sh
F=$(sudo find "$EXP" -name receipt.json | head -1)
sudo -u "$CU" /bin/cat "$F" >/dev/null && echo C_READ_EXPORT_OK
sudo -u "$PU" /bin/cat "$F" >/dev/null 2>&1 || echo P_NO_EXPORT_OK
sudo -u "$CU" /bin/cat "$KEY" >/dev/null 2>&1 || echo C_NO_KEY_OK
sudo -u "$CU" /bin/ls "$STATE" >/dev/null 2>&1 || echo C_NO_STATE_OK
sudo -u "$CU" /usr/bin/touch "$EXP/.probe" 2>/dev/null && echo STOP_COLLECT_CAN_WRITE || echo C_NO_WRITE_OK
stat -f '%Sp %Su' "$F" "$KEY" "$STATE" "$SPOOL"
```

預期會印出五個 `*_OK`，並看到 `-rw------- <原擁有者>`、`-rw------- _jcvimappush`、`drwx------ _jcvimappush` 和 `drwx------ _jcvimapcollect`。只要有任何一行不符，就是權限沒設對：先停下回報，不要靠放寬 mode 來繞過。

## M6 手動跑兩場（推送；17:05／23:20 前後 10 分鐘內不要跑）

```sh
RUN run; echo "exit=$?"
```

第一場預期結果：

- `exit=0`，最後一行 `"status": "RUN_OK"`，並附上 `runId`。
- 中間有 `"status": "SEALED"`、`"batches": 27`、`pushed N commit(s)`，以及 `remote verified <40碼> run <runId>`。
- 第一次推送會出現 `ledger backed up …`，Linux 留下的未推 commit 也會一起推出去。

接著核對收據：

```sh
sudo cat "$STATE/receipts/<runId>.json"
G ls-remote origin refs/heads/data/imap-daily
```

收據裡的 `head` 要等於 `ls-remote` 印出的 SHA。

隔幾分鐘再跑第二場 `RUN run`。預期 `RUN_OK`、`ledger no change (27 batches)`、`pushed 0 commit(s)`，並且仍然要有 `remote verified … run <新runId>`。

失敗時對照下表：

| reasonCode | 意思與處理 |
|---|---|
| `mount_missing`、`mount_identity_mismatch`、`mount_ownership_disabled` | 卷沒掛上、掛錯卷，或沒開 ownership。修好再跑；這種情況沒收集也沒推送 |
| `overlap_refused`（結束碼 75） | 已經有另一場在跑。等它跑完再試 |
| `timezone_not_taipei` | 回 M1 |
| `collect_failed:<原因>:<批次>` | 收集失敗，本輪沒有推送。`batch_size_limit` 或 `oversize_not_pinned` 表示超大檔沒釘、或釘的值不對，回 M4；其他原因貼回報，不要刪除批次 |
| `push_failed:git_fetch_failed`、`push_failed:git_push_failed`、`push_failed:git_clone_failed` | 網路或金鑰有問題。commit 留在 `state/repo`，修好後下一場會一起推 |
| `push_failed:ledger_overwrite_refused`、`push_failed:git_rebase_failed` | 本機的 commit 接不上遠端。舊 clone 已改名為 `repo.retired-*` 保存，貼回報 |
| `push_failed:remote_batch_differs:<批次>` | 遠端有同名但內容不同的批次。程式不會覆寫，貼回報 |
| `push_failed:remote_readback_mismatch`、`remote_tree_mismatch`、`remote_blob_mismatch` | 推完讀回的結果跟本輪不符。不算成功，再跑一場；仍然不符就回報 |
| `push_failed:replay_refused`、`stale_or_foreign_package`、`package_changed` | 包被重放或被改過。貼回報 |

## M7 啟用排程（啟用門）

以下四項**全部成立**才可以啟用：M4 回 `PASS` 且 `oversizeEvents` 已釘；M5 印出五個 `_OK`；M6 兩場都是 `RUN_OK`，且收據 `head` 等於遠端；HA 已經把收據回報到 prod-requests。

```sh
/usr/bin/plutil -lint "$OPS_REPO/imap-backup/macos/tw.jcv.imap-backup.plist"
sudo test ! -e /Library/LaunchDaemons/tw.jcv.imap-backup.plist &&
  sudo install -o root -g wheel -m 0644 "$OPS_REPO/imap-backup/macos/tw.jcv.imap-backup.plist" /Library/LaunchDaemons/ &&
  sudo launchctl bootstrap system /Library/LaunchDaemons/tw.jcv.imap-backup.plist &&
  sudo launchctl print system/tw.jcv.imap-backup | grep -E 'state|Hour|Minute|program'
```

預期：plist 回 `OK`；`print` 看得到 17:05 和 23:20 兩組時間、`state = not running`。`RunAtLoad` 是 false，所以載入時不會立刻跑一場。

## M8 自然排程驗收（下一個 17:05 或 23:20 之後）

```sh
sudo tail -n 40 /Library/Logs/jcv-imap-backup/run.log
sudo ls -t "$STATE/receipts" | head -3
G ls-remote origin refs/heads/data/imap-daily
```

預期：最新一段的 `runId` 開頭是當天的 `T1705`／`T2320`（台北時間），最後一行是 `RUN_OK`。同一個 `runId` 的收據存在，而且收據 `head` 等於 `ls-remote` 的 SHA。只有手動跑的那幾場不算排程驗收；如果排程前後 10 分鐘內有人手動跑過，就等下一場再驗。連續兩場排程都失敗，就照 M6 的表處理並回報；需要停用時跑 M9。

## M9 回退

```sh
sudo launchctl bootout system/tw.jcv.imap-backup; sudo rm -f /Library/LaunchDaemons/tw.jcv.imap-backup.plist
sudo launchctl print system/tw.jcv.imap-backup 2>&1 | head -1
```

預期：最後一行顯示找不到服務（`Could not find service`）。回退只停掉本案的排程，**保留** `$STATE`（裡面可能有未推的 commit 和 `repo.retired-*`）、`$SPOOL`、金鑰、設定檔與兩個帳號。已經推到 GitHub 的 commit 不動。要收回金鑰另行開單，不在本卡範圍。

## 還沒證明的事

- 真實 GitHub 推送和 27 批真實資料：只能由 M4／M6 在現場證明。開發時只用合成 fixture（含 44,205,650 bytes 合成檔）和本機 bare repo 測過。
- launchd 在睡眠或關機後是否補跑：由 M8 觀察。macOS 醒來後只會合併補跑一次。
- 失敗目前沒有主動通知，要靠 M8 查 log 才會知道。
