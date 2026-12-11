# OPS-51 操作卡：mac-mini 每日備份（一般帳號 LaunchAgent，交 HA）

**本卡由 HA 在 mac-mini 照抄執行，全程用一般帳號 `chenkuichen`。** 不用 root、LaunchDaemon，也不建系統帳號；只有 M3 放金鑰那一步需要 `sudo` 讀快照。程式：`imap-backup/macos-backup.py`。排程：`imap-backup/macos/tw.jcv.imap-backup.plist`（`~/Library/LaunchAgents`，台北 17:05／23:20）。不需要新套件，只用 `/usr/bin/python3`、`/usr/bin/git`、`/usr/bin/ssh`、`/usr/bin/sandbox-exec`、`/usr/sbin/diskutil`。Linux 版 `imap-backup.py`、systemd unit 和控制指紋 `C` 都沒改，OPS-41 卡照舊。不要拿 OPS-41 的 B9 `verify`（systemd journal）驗 macOS。

每一步都要核對預期結果，不符就停下，把收據回報到 `/Volumes/JCV-Projects/tools/prod-requests/jcv-ops-imap-daily-mac-preflight.md` 的「## 結果」。**收據不貼資料正文、金鑰或 `.env`。** 本卡不動快照（只讀出金鑰複製一份），也不碰 reader、monitor、ledger-export 或發布器（下一階段）。

## 先講清楚：隔離界線與登入依賴

- **同 UID，沒有帳號級隔離。** collect、push 和 `chenkuichen` 底下的任何程式都是同一個 UID。這個帳號能讀的東西，包括金鑰、帳本工作副本、spool 和 state，同帳號的其他行程也都能讀寫。
- **sandbox 只是行程分段。** `sandbox-exec` 讓 collect 不能連網、只能寫 spool、讀不到 state 和金鑰；push 讀不到帳本來源和其他輪的包。這只能防誤用和意外外連，**不等於權限隔離**，同 UID 的行程一樣可以繞過。
- **登入依賴。** LaunchAgent 掛在 `gui/<uid>`，只在 `chenkuichen` 已登入時才會跑。重開機後沒登入就不跑，登出後也停。加密卷 `/Volumes/jcv-imap-recovery` 也要登入後掛上；沒掛上時每一場都回 `mount_missing`，不推。睡眠期間錯過的場次，醒來後只會合併補跑一次。
- **macOS 隱私權限（TCC）。** launchd 啟動的 `/usr/bin/python3` 讀 `/Volumes` 下的磁碟映像，可能被系統擋下（`Operation not permitted`）。M6 會用 launchd 實跑一場來確認。被擋就停下回報：要不要給 python3 磁碟存取權限，由本人決定，本卡不自己開。
- **失敗不會主動通知**，要看 M7 的 log 才知道。

## 程式行為

- `run`：拒絕 root；先核對程式和設定檔只有本人可寫（不能 group 或 others 可寫）；再核對時區 Asia/Taipei、取得 `run.lock`（重疊回 `overlap_refused`，結束碼 75）、核對 `/Volumes/jcv-imap-recovery` 的 VolumeUUID；最後產生本輪 ID，依序跑 collect 和 push。
- `collect`：每一批先只看 fstat 核對上限，再以不跟隨 symlink 的方式串流複製、核 sha256、再走一次 stat 核對來源沒變，合約與 Linux `validate` 相同。全部批次都通過，才用 `renamex_np(RENAME_EXCL)` 把 `.partial-<ID>` 封成 `run-<ID>`（原子 no-clobber）。**任何一批失敗，整輪就不封存、不推。**
- **只能由持鎖的當輪 run 觸發。** `collect`、`push` 開始時都要確認兩件事：`run.lock` 正由別的行程持有，且閘門檔 `run.lock.gate` 指名本輪 ID、本階段，並且是父程序 run 寫的。run 只有在當輪 collect 成功、封存包的 `runId` 相符之後，才把閘門切到 push。單獨執行 `collect`／`push`，或拿舊包、別輪的包，都會被拒絕（`run_lock_not_held`／`run_gate_mismatch`）。同一輪再推一次回 `replay_refused`。HA 只用 `RUN run`。
- `push`：金鑰必須是本人擁有的 `0600` 檔。重驗本輪包後，只推 `git@github.com:qw2811569/jcv-courses.git` 的 `data/imap-daily`：
  - **目的地鎖死**：fetch、push、ls-remote 一律用設定裡固定的網址，不經 `origin` 的 `pushurl`／`insteadOf`。refspec 只有 `<commit>:refs/heads/data/imap-daily`，加 `--no-follow-tags`、不 force、不推 tag；`--porcelain` 回報若出現其他 ref，就回 `push_ref_unexpected`。clone 要先通過可信檢查才會被使用：Git 實際載入的所有設定（不分檔案和 scope，含 `config.worktree`、include）只能是 M4b 列出的白名單鍵值，而且不能有 `refs/replace`、grafts、alternates、shallow 或額外 worktree。沒過的 clone 一個 Git 指令都不跑，直接整份改名成 `repo.retired-*` 保存（輸出 `clone retired: repo_untrusted:<原因>`），改用全新 clone。每次推之前也會再檢查一次，沒過就回 `repo_untrusted_before_push`，不推。
  - **推之前先核原始物件**：所有 Git 指令都帶 `GIT_NO_REPLACE_OBJECTS=1`，再加上前面的可信檢查（無 replace、graft、shallow），讀到的就是傳輸實際會送出的原始 commit 與 blob。每次推（含重試）之前，先核候選 commit 裡本輪每個檔的 Git blob 雜湊，要等於封存包；不符回 `candidate_blob_mismatch`／`candidate_tree_mismatch`，不推。`.git/info/attributes` 固定為 `-text -filter -ident -eol`，遠端的 `.gitattributes` 改不了位元。
  - 推完再讀回遠端驗證：commit 要等於本輪 HEAD，blob 再核一次；沒有變更也照驗。收據寫在 `state/receipts/<ID>.json`。
- **改寫前先保全**：在任何 reset、clean、rebase 之前，把當時的 HEAD 釘到 `refs/jcv-preserve/<runId>-0`（重試時再釘 `-1`、`-2`），這些 ref 不推。工作樹和 index 是否等於 HEAD，由程式自己逐檔算 blob 判斷，不靠 `git status`，所以 `assume-unchanged`／`skip-worktree` 藏住的修改也會被發現。只要有任何差異（含 untracked、ignored、空目錄、index 不同、半場 rebase、殘留鎖），就先整份複製到 `state/preserved/<runId>-repo` 並逐檔核對。任何一步失敗就回 `preserve_failed` 停下，不往下改。保全的 ref 和路徑會記在收據的 `preserved`。
- 斷網時 commit 留在 `state/repo`，下一輪一起推；接不上遠端時，整份 clone 改名成 `repo.retired-*` 保存。
- **逾時處理**：collect、push 各自是獨立的 process group。啟動前先寫標記 `run.lock.active`，標記裡帶本輪的 nonce；子程序啟動後要先等 run 把 pgid 寫進標記、送出 go 才開始動作。結束或逾時後，run 會停掉整組（含 git、ssh 孫程序：先 TERM，再 KILL），**確認整組都結束了才刪標記、放鎖**。確認不了時，run 會持續持鎖、每 5 秒再送一次 KILL，直到確認結束為止（log 會出現 `writer_still_running`，結束後出現 `writer_stopped`）；這段期間其他輪次會回 `overlap_refused`。
  - **寫 pgid 失敗**：不送 go，先確認整組停了。只有在標記內容確實是本輪、本 nonce 那一份時才刪掉（log 出現 `"markerCleared": true`），補好空間後下一輪就能正常跑；刪不掉或內容不符就留著（`"markerCleared": false`），之後每一輪都回 `previous_writer_unconfirmed`，要照下方「安全停點與復原」處理。
  - **run 自己中途被殺**：標記會留著。下一輪若標記中的 pgid 是數字且那組已結束，就自動清掉標記繼續跑；pgid 不明（`null`）或那組還活著，就回 `previous_writer_unconfirmed`，不收集也不推。
  - **舊版標記 `run.lock.unsafe`**（`ebc378a` 版留下的）：無法判斷是哪個寫入者，**永遠不會自動清除**；只要它存在，每一輪都回 `previous_writer_unconfirmed:legacy_unsafe_marker`。
- `audit`：唯讀，核對帳本 hash、既有匯出 manifest／receipt 和已匯出集合，不寫游標。
- **單檔上限**：macOS 一律 64 MiB（低於 GitHub 100 MiB 的硬上限），批次 128 MiB、項目數 40000 與 Linux 相同。11/28 那一檔 44,205,650 bytes 會完整保留。超過上限整輪失敗，不跳過、不截斷。Linux 版仍是 16 MiB。還原時從 `data/imap-daily` 的 `ledger/batch-…/` 取原檔，交給 P4 `ledger-export-intake.mjs`（沒有單檔上限）；不要用有 16 MiB 上限的 `read-exports.py`／`pull-exports.py`。
- **每日 reader 尚未移植**：設定的 `dailyGate` 必須是 `null`，這版只備份帳本批次，以及 state 裡 Linux 留下的未推 commit。**這套排程跑成功，不代表上游資料已經恢復更新。**

## M0 固定路徑（每開一個新終端機都要重貼）

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
VOL=/Volumes/jcv-imap-recovery
WORK=/Volumes/jcv-imap-recovery/jcv-imap-daily.zP1JmqJl
DATA="$WORK/var/lib/jcv-imap"; EXP="$DATA/ledger-exports"; LEDGER="$DATA/prediction-ledger"
STATE="$WORK/var/lib/jcv-imap-backup"; SPOOL="$WORK/macos-spool"
PROG="/Users/chenkuichen/Library/Application Support/jcv-imap-backup"
CONF="$PROG/config.json"; KEY="$PROG/keys/deploy_key"; LOCK="$PROG/run.lock"
LOGDIR=/Users/chenkuichen/Library/Logs/jcv-imap-backup
AGENT=/Users/chenkuichen/Library/LaunchAgents/tw.jcv.imap-backup.plist
RUN() { /usr/bin/python3 -IB "$PROG/macos-backup.py" "$@" --config "$CONF"; }
G() { case "$PROG$KEY" in *[!A-Za-z0-9\ ._/+@-]*) echo PATH_UNSUPPORTED >&2; return 64;; esac
  /usr/bin/env -i PATH=/usr/bin:/bin HOME="$STATE" GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 \
  GIT_SSH_COMMAND="/usr/bin/ssh -F /dev/null -i '$KEY' -o BatchMode=yes -o IdentitiesOnly=yes -o IdentityAgent=none -o StrictHostKeyChecking=yes -o GlobalKnownHostsFile=/dev/null -o 'UserKnownHostsFile=\"$PROG/known_hosts\"'" \
  /usr/bin/git -C "$STATE/repo" "$@"; }
```

**`G()` 的路徑引號（OPS-52）。** OpenSSH 會把 `UserKnownHostsFile` 的值依空白拆成多個檔案；`Application Support` 會被拆成 `…/Application` 和 `Support/known_hosts` 兩檔，嚴格檢查就讀不到真正的 known_hosts。所以這裡包兩層引號：外層單引號讓 git 呼叫的 shell 把整個 `-o` 值當一個參數，內層雙引號留給 OpenSSH，讓整條路徑仍是一個檔。程式 `Pusher` 用同樣的兩層引號（`UserKnownHostsFile="…"` 再經 `shlex.quote`），用的也是設定 `knownHosts` 指的同一個檔（`$PROG/known_hosts`）。路徑只准 `A-Z a-z 0-9`、空白和 `._/+@-`（與程式的設定白名單相同）；`$PROG` 或 `$KEY` 含其他字元（引號、反斜線、`$`、`%`、`~`、`,`、`#`、`=` 等）時，`G()` 印 `PATH_UNSUPPORTED` 並停（回 64），程式則在跑 Git 之前回 `config_path_knownHosts`／`config_path_key`。嚴格檢查選項不放寬：程式仍帶 `StrictHostKeyChecking=yes`、`GlobalKnownHostsFile=/dev/null`、`UpdateHostKeys=no`，`G()` 原有選項也不變。

**現役繞法照舊（到 M7 為止）。** HA 目前在 mac-mini 現役用的是「無空白路徑」繞法（實機 M4b 證實 `Application Support` 會被 OpenSSH 拆檔後採用），有效，**繼續保持到 M7 自然排程驗收通過為止**。本修正只改 repo 裡的程式、測試和本卡；不更新現役安裝的程式、設定或排程，也不搬 known_hosts。M7 之後要不要把現役改回 `Application Support` 路徑、換上這版程式，另開單處理。

## M1 前置檢查（唯讀）

```sh
test "$(id -un)" = chenkuichen && echo USER_OK
readlink /etc/localtime | grep -q '/zoneinfo/Asia/Taipei$' && echo TZ_OK
/usr/bin/python3 -c 'import sys; assert sys.version_info >= (3, 9); print("PY_OK", sys.version.split()[0])'
/usr/bin/git --version && test -x /usr/bin/sandbox-exec && echo TOOLS_OK
/usr/sbin/diskutil info -plist "$VOL" | plutil -extract VolumeUUID raw -
test -d "$EXP" && test -d "$LEDGER" && test -d "$STATE/repo/.git" && echo PATHS_OK
stat -f '%Su %Sp %N' "$STATE" "$EXP"
test "$(find "$EXP" \( -type f -o -type d \) -exec stat -f '%u:%g' {} + | sort -u | wc -l | tr -d ' ')" = 1 && echo EXPORT_OWNER_UNIFORM
test -z "$(find "$EXP" -type d ! -perm 0700)$(find "$EXP" -type f ! -perm 0600)" && echo EXPORT_MODE_OK
```

預期結果：印出 `USER_OK`、`TZ_OK`、`PY_OK 3.9+`、`TOOLS_OK`、`PATHS_OK`、`EXPORT_OWNER_UNIFORM`、`EXPORT_MODE_OK`；印出一行 UUID，記為 `VOLUUID`；`stat` 顯示兩個目錄的擁有者都是 `chenkuichen`。

任何一項不符就停下回報。不要 `chmod` 或 `chown` 匯出批次：collect 會核對原本的 0700／0600 與擁有者一致，改了就不是原件。時區不對時，由本人確認後再改。

## M2 拉主線、跑離線測試

```sh
cd "$OPS_REPO" && test "$(git branch --show-current)" = main && test -z "$(git status --porcelain)" && git pull --ff-only
/usr/bin/python3 -B imap-backup/test_macos.py
```

預期：`git pull` 回 `Fast-forward` 或 `Already up to date`；測試最後一行是 `OK`。

## M3 放程式、目錄、金鑰、設定（只寫本機，排程仍關）

```sh
umask 077
mkdir -p "$PROG/keys" "$LOGDIR" && chmod 0700 "$PROG" "$PROG/keys" "$LOGDIR"
test ! -e "$PROG/macos-backup.py" && install -m 0644 "$OPS_REPO/imap-backup/macos-backup.py" "$PROG/macos-backup.py"
test ! -e "$PROG/known_hosts" && install -m 0644 "$OPS_REPO/imap-backup/known_hosts.github" "$PROG/known_hosts"
cmp "$OPS_REPO/imap-backup/macos-backup.py" "$PROG/macos-backup.py" && echo PROGRAM_OK
mkdir "$SPOOL" && chmod 0700 "$SPOOL" && echo SPOOL_OK
chmod 0700 "$STATE" && echo STATE_OK
```

`install` 若因為檔案已存在而沒執行，表示之前放過。用 `cmp` 確認內容和主線相同即可，不要覆蓋。`mkdir "$SPOOL"` 失敗表示 spool 已存在，確認是本卡建的再往下。state 是快照搬來的 Linux 備份狀態，裡面可能有未推的 commit：**只改 mode，不刪除也不重建。**

**放推送金鑰（目的地 `$KEY`，`0600`，擁有者 chenkuichen）**：從快照複製唯一的推送金鑰。快照只讀不改；不要印出金鑰內容，也不要用自己的 SSH 金鑰代替。

```sh
SRC_KEY=/Volumes/jcv-prod-snapshot/var-lib-etc-20261130/etc/jcv-imap-backup/deploy_key
test ! -e "$KEY" && sudo test -f "$SRC_KEY" && sudo /bin/cat "$SRC_KEY" | (umask 077; /bin/cat > "$KEY") &&
  chmod 0600 "$KEY" && stat -f '%Su %Sp' "$KEY" && echo KEY_PLACED
```

預期印出 `chenkuichen -rw-------` 和 `KEY_PLACED`。找不到來源就回報缺件，不要另外產生金鑰。`backup.conf` 不需要。

**寫設定檔**：把 M1 的 UUID 填進 `VOLUUID`。

```sh
VOLUUID='請填M1印出的UUID'
env VOL="$VOL" VOLUUID="$VOLUUID" DATA="$DATA" EXP="$EXP" LEDGER="$LEDGER" STATE="$STATE" SPOOL="$SPOOL" \
  KEY="$KEY" LOCK="$LOCK" PROG="$PROG" CONF="$CONF" /usr/bin/python3 -I -c '
import json, os
e = os.environ
c = {"schema": "jcv.imap-backup-macos/v1", "exports": e["EXP"], "data": e["DATA"], "ledger": e["LEDGER"],
     "mounts": [{"path": e["VOL"], "volumeUUID": e["VOLUUID"]}], "spool": e["SPOOL"], "state": e["STATE"],
     "lock": e["LOCK"], "key": e["KEY"], "knownHosts": e["PROG"] + "/known_hosts",
     "remote": "git@github.com:qw2811569/jcv-courses.git", "dailyGate": None}
fd = os.open(e["CONF"], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
os.write(fd, (json.dumps(c, indent=2) + "\n").encode()); os.close(fd)' && chmod 0644 "$CONF" && echo CONF_WRITTEN
```

`$CONF` 已存在時會直接失敗，不會覆蓋。確認舊檔是本卡寫的才能刪掉重來。設定檔不含秘密，只有路徑。

## M4 先離線驗帳本與游標，再驗 Git（不推）

**4a 帳本、匯出收據、已匯出集合（離線、唯讀）：**

```sh
mkdir -p "$OPS_REPO/.tmp" && RUN audit | tee "$OPS_REPO/.tmp/ops51-audit.json"
```

預期結果：

- 結束碼 0、`"status": "PASS"`、`"batches": 27`、`problems` 是 `[]`。
- `lastBatch` 是快照中最新的一批。
- `eventsOverLinux16MiB` 只有一筆：`batch-20261128T002600+0800-e903812f`，`bytes` 是 `44205650`。
- 記下 `exportedEvents`、`exportedSetSha256` 和 `ledgerEventsNotYetExported`。日後匯出移植時，要以這組已匯出集合當游標基線，不能從空游標開始。

`FAIL`：不要往下做。回報 `problems`、`missingSample`、`mismatchedSample`（只有路徑和 hash）。不要刪除批次，也不要重建游標、`.writer`、鎖或未推的 commit。

**4b 保存的 Git 狀態（先離線，再讀遠端，都不推）：**

```sh
G remote get-url origin; G symbolic-ref --short HEAD; G status --porcelain | head -5
G rev-parse HEAD origin/data/imap-daily; G rev-list --count origin/data/imap-daily..HEAD
G ls-remote origin refs/heads/data/imap-daily
R=$(G ls-remote origin refs/heads/data/imap-daily | cut -f1); G cat-file -e "$R^{commit}" 2>/dev/null &&
  { G merge-base --is-ancestor "$R" HEAD && echo REMOTE_IS_ANCESTOR || echo REMOTE_DIVERGED; } || echo REMOTE_HAS_NEW_COMMITS
```

預期：`origin` 是 `git@github.com:qw2811569/jcv-courses.git`，分支是 `data/imap-daily`。記下 HEAD、`origin/data/imap-daily`、遠端 SHA 和未推數。

- `REMOTE_IS_ANCESTOR`：最單純的情況。
- `REMOTE_HAS_NEW_COMMITS`／`REMOTE_DIVERGED`：遠端有本機沒有的 commit。M5 會先把目前的 HEAD 釘成 `refs/jcv-preserve/<runId>-0`，再 fetch，把未推的 commit rebase 接上去；接不上就把 clone 改名保存、不推。**任何情況都不要 force push、不要 `reset`。**
- `G status --porcelain` 有輸出，代表有未提交內容。不管 `git status` 有沒有顯示，M5 都會自己逐檔比對；只要有差異，就先整份複製到 `$STATE/preserved/<runId>-repo` 再清理。記下這裡的輸出，M5 後要拿來核對。

**可信設定預檢（必做）**：搬來的 clone 只要沒通過可信檢查，M5 就會整份改名保存並改用全新 clone，那麼 Linux 留下的未推 commit 就不會自動推出去。所以先看清楚：

```sh
G config --list --show-scope; ls "$STATE/repo/.git"; G for-each-ref refs/replace
```

設定只能是 `local` scope，鍵也只能是以下幾個：`core.repositoryformatversion=0`、`core.filemode`、`core.bare=false`、`core.logallrefupdates=true`、`core.ignorecase`、`core.precomposeunicode`、`remote.origin.url=git@github.com:qw2811569/jcv-courses.git`、`remote.origin.fetch=+refs/heads/data/imap-daily:refs/remotes/origin/data/imap-daily`、`remote.origin.tagopt=--no-tags`（可以沒有）、`branch.data/imap-daily.remote=origin`、`branch.data/imap-daily.merge=refs/heads/data/imap-daily`。另外 `.git` 底下不能有 `config.worktree`、`commondir`、`shallow`、`worktrees`、`info/grafts`、`objects/info/alternates`，`refs/replace` 必須是空的。只要有任何一項不符，而 4b 的未推數又大於 0，就停下回報，不要跑 M5。
- `ls-remote` 連不上：金鑰或網路有問題，先停下回報。

## M5 手動跑兩場（推送；17:05／23:20 前後 10 分鐘內不要跑）

```sh
RUN run; echo "exit=$?"
```

第一場預期結果：

- `exit=0`，最後一行 `"status": "RUN_OK"`，並附上 `runId`。
- 中間有 `"status": "SEALED"`、`"batches": 27`、`pushed N commit(s)`，以及 `remote verified <40碼> run <runId>`。
- 第一次推送會出現 `ledger backed up …`；Linux 留下的未推 commit 也會一起推出去，N 會大於等於 4b 記下的未推數。

接著核對收據：

```sh
cat "$STATE/receipts/<runId>.json"; G ls-remote origin refs/heads/data/imap-daily
```

收據的 `head` 要等於 `ls-remote` 的 SHA。再核對改寫前的保全：

```sh
test "$(G rev-parse refs/jcv-preserve/<runId>-0)" = "<4b的HEAD>" && echo KEPT
ls "$STATE/preserved" 2>/dev/null
```

要印出 `KEPT`，且收據 `preserved[0].commit` 也要等於 4b 的 HEAD。4b 的 `G status --porcelain` 若有輸出，`$STATE/preserved/<runId>-repo` 必須存在，裡面要有那些檔。

隔幾分鐘再跑第二場 `RUN run`。預期 `RUN_OK`、`ledger no change (27 batches)`、`pushed 0 commit(s)`，並且仍然要有 `remote verified … run <新runId>`。

失敗時對照下表：

| reasonCode | 意思與處理 |
|---|---|
| `mount_missing`、`mount_identity_mismatch` | 加密卷沒掛上，或掛錯卷。掛好再跑；這種情況沒收集也沒推送 |
| `overlap_refused`（結束碼 75） | 已經有另一場在跑。等它跑完再試 |
| `previous_writer_unconfirmed` | 上一場的寫入程序沒能確認停止。跑 `cat "$LOCK.active"` 取 `pgid`：若是數字，再跑 `ps -o pid,command -g <pgid>` 看還有哪些程序，等它們結束（程式下一場會自動確認並清掉標記）。若 `pgid` 是 `null`、檔案讀不懂，或程序一直不結束，照「安全停點與復原」處理。不要直接刪標記，也不要刪 `.git/*.lock` |
| `previous_writer_unconfirmed:legacy_unsafe_marker` | 有舊版留下的 `run.lock.unsafe`，程式不會自動清除。照「安全停點與復原」處理 |
| `run_lock_not_held`、`run_gate_missing`、`run_gate_mismatch` | 有人單獨執行了 `collect`／`push`，或拿舊包、別輪的包來推。這種情況沒推送；只用 `RUN run` |
| `push_failed:preserve_failed:<原因>` | 改寫前沒能保全未推提交或未提交內容（例如空間不足），所以停下沒動 clone。補空間後再跑；仍失敗就回報 |
| `push_failed:candidate_blob_mismatch`、`push_failed:candidate_tree_mismatch` | 推之前發現候選 commit 的位元跟封存包不同，所以沒推。本機 commit 留在 `state/repo`，貼回報，不要重跑硬推 |
| `push_failed:push_ref_unexpected` | push 回報動到固定分支以外的 ref。貼回報 |
| `push_failed:repo_untrusted_before_push:<原因>` | 推之前發現 clone 不再通過可信檢查，所以沒推。貼回報 |
| `writer_marker_failed` | 寫不進寫入者標記的 pgid（例如空間不足），子程序沒有開始動作，整組已確認停止。log 若是 `"markerCleared": true`，補空間後等下一場即可；若是 `false`，下一場會回 `previous_writer_unconfirmed`，照「安全停點與復原」處理 |
| log 出現 `writer_still_running` 但還沒有 `writer_stopped` | run 正持鎖等寫入程序結束，不是失敗。不要殺 run，也不要刪鎖；超過 10 分鐘仍沒有 `writer_stopped` 就回報 |
| `root_refused`、`program_or_config_not_private`、`spool_owner_or_mode`、`state_owner_or_mode` | 用錯帳號，或檔案權限不對。回 M3 |
| `timezone_not_taipei` | 回 M1 |
| `collect_failed:<原因>:<批次>` | 收集失敗，本輪沒有推送。`batch_size_limit` 表示有檔案超過 64 MiB，或整批超過 128 MiB；其他原因也一樣貼回報，不要刪除或修改批次 |
| `push_failed:deploy_key_mode` | 金鑰不是本人擁有的 0600 檔。回 M3 |
| `push_failed:git_fetch_failed`、`push_failed:git_push_failed`、`push_failed:git_clone_failed` | 網路或金鑰有問題。commit 留在 `state/repo`，修好後下一場會一起推 |
| `push_failed:ledger_overwrite_refused`、`push_failed:git_rebase_failed` | 本機的 commit 接不上遠端。舊 clone 已改名為 `repo.retired-*` 保存，貼回報，不要 force |
| `push_failed:remote_batch_differs:<批次>` | 遠端有同名但內容不同的批次。程式不會覆寫，貼回報 |
| `push_failed:remote_readback_mismatch`、`remote_tree_mismatch`、`remote_blob_mismatch` | 推完讀回的結果跟本輪不符。不算成功，再跑一場；仍然不符就回報 |
| `push_failed:replay_refused`、`stale_or_foreign_package`、`package_changed` | 包被重放或被改過。貼回報 |

## M6 載入 LaunchAgent（啟用門），並用 launchd 實跑一場

以下四項**全部成立**才可以載入：M4a 回 `PASS`；M4b 沒有連線錯誤；M5 兩場都是 `RUN_OK`，收據 `head` 等於遠端，且印出 `KEPT`；HA 已經把收據回報到 prod-requests。

```sh
/usr/bin/plutil -lint "$OPS_REPO/imap-backup/macos/tw.jcv.imap-backup.plist"
mkdir -p /Users/chenkuichen/Library/LaunchAgents && test ! -e "$AGENT" &&
  install -m 0644 "$OPS_REPO/imap-backup/macos/tw.jcv.imap-backup.plist" "$AGENT" &&
  launchctl bootstrap "gui/$(id -u)" "$AGENT" &&
  launchctl print "gui/$(id -u)/tw.jcv.imap-backup" | grep -E 'state|Hour|Minute|path'
```

預期：plist 回 `OK`；`print` 看得到 17:05 和 23:20 兩組時間。`RunAtLoad` 是 false，所以載入時不會立刻跑。

接著在 17:05／23:20 前後 10 分鐘以外的時段，用 launchd 實跑一場，確認 TCC 沒有擋：

```sh
launchctl kickstart "gui/$(id -u)/tw.jcv.imap-backup"; sleep 120; tail -n 20 "$LOGDIR/run.log"
```

預期最後一行是 `RUN_OK`。如果看到 `PermissionError`、`Operation not permitted` 或 `export_root_permissions`，就是 launchd 啟動的 python3 被 TCC 擋了：跑 M8 回退並回報，由本人決定是否開磁碟存取權限。

## M7 自然排程驗收（下一個 17:05 或 23:20 之後）

```sh
tail -n 40 "$LOGDIR/run.log"; ls -t "$STATE/receipts" | head -3; G ls-remote origin refs/heads/data/imap-daily
```

預期：最新一段的 `runId` 開頭是當天的 `T1705`／`T2320`（台北時間），最後一行是 `RUN_OK`；同一個 `runId` 的收據存在，而且收據 `head` 等於 `ls-remote` 的 SHA。

如果排程前後 10 分鐘內有人手動跑過，或那段時間帳號沒登入、卷沒掛上，都不算驗收，等下一場再驗。連續兩場排程都失敗，就照 M5 的表處理並回報；需要停用時跑 M8。

## 安全停點與復原（`previous_writer_unconfirmed` 一直不消時）

程式只會自動清掉「pgid 是數字且那組已確認結束」的 `.active` 標記。其他情況都要人工確認，步驟如下：

1. **先到安全停點**：停掉排程，確保不會有新的一場開始，也確定目前沒有 run 在持鎖。

   ```sh
   launchctl bootout "gui/$(id -u)/tw.jcv.imap-backup" 2>/dev/null
   /usr/bin/python3 -c 'import fcntl,os,sys; fd=os.open(sys.argv[1], os.O_RDONLY); fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB); print("LOCK_FREE")' "$LOCK"
   ```

   要印出 `LOCK_FREE`。如果出現 `BlockingIOError`，代表還有 run 持鎖在等（log 會有 `writer_still_running`），等它結束，不要殺 run。

2. **確認沒有寫入程序**：下面三個指令都必須沒有輸出（標記裡有 pgid 時，第三個指令把 `<pgid>` 換成實際數字）。

   ```sh
   pgrep -fl 'macos-backup.py'; pgrep -fl "git.*$STATE"
   ps -o pid,command -g <pgid> | tail -n +2
   ```

   有任何輸出就等它們結束；一直不結束就回報，不要強殺。

3. **標記改名留存**：不要刪除，改名保存，日後可以查證。

   ```sh
   for m in "$LOCK.unsafe" "$LOCK.active"; do test -e "$m" && mv "$m" "$m.cleared-$(date +%Y%m%dT%H%M%S)"; done; ls "$(dirname "$LOCK")"
   ```

4. **恢復**：先手動跑一場 `RUN run`（17:05／23:20 前後 10 分鐘以外），確認 `RUN_OK`。只有 M6 已經載入過排程的情況，才用 `launchctl bootstrap "gui/$(id -u)" "$AGENT"` 重新載入。把步驟 1–3 的輸出回報到 prod-requests。


## M8 回退

```sh
launchctl bootout "gui/$(id -u)/tw.jcv.imap-backup"; rm -f "$AGENT"
launchctl print "gui/$(id -u)/tw.jcv.imap-backup" 2>&1 | head -1
```

預期：最後一行顯示找不到服務。回退只停掉本案的排程，**保留** `$STATE`（裡面可能有未推的 commit 和 `repo.retired-*`）、`$SPOOL`、`$PROG`（程式、設定、金鑰）和 log。已經推到 GitHub 的 commit 不動，也不 force 或 revert 遠端。要收回金鑰另行開單。

## 還沒證明的事

- 真實 GitHub 推送和 27 批真實資料，只能由 M4／M5 在現場證明。開發時只用合成 fixture（含 44,205,650 bytes 合成檔）和本機 bare repo 測過。
- launchd 底下的 TCC 行為和睡眠後補跑，要由 M6／M7 現場觀察。

---

## 改讀正式資料夾（v2：補上匯出步驟）

> 本節供單機切換讀取正式 `imap-producer` 唯讀資料夾，沿用既有 `tw.jcv.imap-backup` 排程（台北時間 17:05／23:20，不新增排程），全程以目前登入帳號（`$(id -un)`）執行，不印出憑證或金鑰內容。

### 架構與行為重點

- **設定檔 schema `jcv.imap-backup-macos/v2`**：`run` 改為依序執行 `export → collect → push`，全程共用同一把 `run.lock`、閘門檔（`run.lock.gate`）、寫入者標記（`run.lock.active`）、逾時與 process group 停止保證。v1 設定仍維持原行為（不跑 `export`），可先換程式、再切設定。
- **唯讀來源與目錄隔離**：`data`（`/Volumes/JCV-Projects/runtime/imap-producer/data`）與 `ledger`（`.../prediction-ledger`）為唯讀來源；`exports`（例如 `/Volumes/JCV-Projects/runtime/imap-backup/ledger-exports`，權限 `0700`）必須設在 `data` 之外（備份自己的資料夾）。程式不依賴 producer 的 `releases/` 目錄，也不讀取或碰觸 `data/state/run.lock`。
- **`export` 階段 sandbox**：`sandbox-exec` 禁止連網、僅允許寫入 `exports`，並封鎖讀取 `state`、`spool`、`key` 與 `data/state`。
- **增量與來源契約**：
  - 既有批次只核 `manifest.json` 與 `receipt.json` 的雜湊，不重讀已匯出事件；僅對新檔檢查「檔名＝sha256」（`prediction-ledger` 與 `runs/ledger-failures`；`runs/ledger-adoptions` 檔名為採用 key 不核檔名雜湊；`runs/ledger-module-failure.json` 覆寫時收成新事件）、跑 `assert_nonsecret` 憑證字樣檢查並複製。
  - 支援全部 11 種 `KINDS` 與 `runs/ledger-adoptions`、`runs/ledger-failures`、`runs/ledger-module-failure.json`（缺少屬正常）；出現未知目錄、怪檔名、symlink、空檔或毀損 JSON、或已匯出事件消失（`ledger-module-failure.json` 除外）一律停下。
  - `.writer`（目錄／檔／symlink）存在或前後兩次列表與 stat 變動時，預設等待 60 秒重試，最多 3 次（絕不刪改 `.writer`）；仍不穩則整場失敗。
- **拆批與完成防呆**：每批上限 64 MiB、20,000 檔，單檔上限 64 MiB（超過 50,000,000 bytes 照樣備份並於 `largeFiles` 列出）；無新檔不產空批；每批先寫 `.pending-*` 再原子改名，多批中途失敗時已封存批次仍有效。`RUN_OK` 與推送收據均記錄 `newBatches`、`newEvents`、`pendingAfter`（含 `runs` 三項），`pendingAfter` 非 0 絕不回 `RUN_OK`。

### 1. 安裝（避開 17:05／23:20 與整點 `:05`／`:35` 排程窗）

先設定路徑變數（依實際環境核對 `VOL_PROJECTS` 與 `VOL_RECOVERY` 均已掛載）：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
RUNTIME_BACKUP=/Volumes/JCV-Projects/runtime/imap-backup
PRODUCER_DATA=/Volumes/JCV-Projects/runtime/imap-producer/data
LEDGER_SRC="$PRODUCER_DATA/prediction-ledger"
EXP_NEW="$RUNTIME_BACKUP/ledger-exports"
VOL_PROJECTS=/Volumes/JCV-Projects
VOL_RECOVERY=/Volumes/jcv-imap-recovery
OLD_EXP="$VOL_RECOVERY/jcv-imap-daily.zP1JmqJl/var/lib/jcv-imap/ledger-exports"
STATE=$(/usr/bin/python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["state"])' "$RUNTIME_BACKUP/config.json")
AGENT="$HOME/Library/LaunchAgents/tw.jcv.imap-backup.plist"
```

1. **備份舊程式與舊設定，並停用排程到安全停點**：

   ```sh
   test -z "$(pgrep -fl 'macos-backup.py')" && echo NO_ACTIVE_BACKUP_PROC &&
     (launchctl bootout "gui/$(id -u)/tw.jcv.imap-backup" 2>/dev/null || true) &&
     /usr/bin/python3 -c 'import fcntl,os,sys; fd=os.open(sys.argv[1], os.O_RDONLY); fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB); print("LOCK_FREE")' "$RUNTIME_BACKUP/run.lock" &&
     { test -e "$RUNTIME_BACKUP/macos-backup.py.v1.bak" || cp -p "$RUNTIME_BACKUP/macos-backup.py" "$RUNTIME_BACKUP/macos-backup.py.v1.bak"; } &&
     { test -e "$RUNTIME_BACKUP/config.json.v1.bak" || cp -p "$RUNTIME_BACKUP/config.json" "$RUNTIME_BACKUP/config.json.v1.bak"; } &&
     echo BACKUP_AND_QUIESCE_OK
   ```

   **必須同時印出 `NO_ACTIVE_BACKUP_PROC`、`LOCK_FREE` 與 `BACKUP_AND_QUIESCE_OK` 才可進步驟 2**；若有任何步驟失敗或無輸出就停下處理。

2. **更新程式並先以 v1 設定確認向下相容**：

   ```sh
   install -m 0644 "$OPS_REPO/imap-backup/macos-backup.py" "$RUNTIME_BACKUP/macos-backup.py"
   cmp "$OPS_REPO/imap-backup/macos-backup.py" "$RUNTIME_BACKUP/macos-backup.py" && echo PROGRAM_OK
   /usr/bin/python3 -IB "$RUNTIME_BACKUP/macos-backup.py" check-config --config "$RUNTIME_BACKUP/config.json"
   /usr/bin/python3 -IB "$RUNTIME_BACKUP/macos-backup.py" audit --config "$RUNTIME_BACKUP/config.json"
   ```

3. **建立備份專用 `exports` 目錄並繼承既有批次游標基線（不刪舊批次）**：

   ```sh
   umask 077
   mkdir -p "$EXP_NEW" && chmod 0700 "$EXP_NEW"
   for b in "$OLD_EXP"/batch-*; do
     test -d "$b" || continue
     name=$(basename "$b")
     test ! -e "$EXP_NEW/$name" && cp -Rp "$b" "$EXP_NEW/$name"
   done
   ls "$EXP_NEW" | grep '^batch-' | wc -l
   test "$(find "$EXP_NEW" -exec stat -f '%u:%g' {} + | sort -u | wc -l | tr -d ' ')" = 1 && echo EXPORT_OWNER_UNIFORM
   test -z "$(find "$EXP_NEW" -type d ! -perm 0700)$(find "$EXP_NEW" -type f ! -perm 0600)" && echo EXPORT_MODE_OK
   ```

   預期批次數與舊版 `audit` 一致（例如 27 批），並印出 `EXPORT_OWNER_UNIFORM` 與 `EXPORT_MODE_OK`（代表 `$EXP_NEW` 本身及其內全部批次的 uid:gid 與 0700／0600 一致；若群組不同可對複本執行 `chgrp -R "$(id -g)" "$EXP_NEW"`），且原 `$OLD_EXP` 完整保留不動。

4. **切換為 `jcv.imap-backup-macos/v2` 設定檔**：

   ```sh
   env CONF="$RUNTIME_BACKUP/config.json" NEW_EXP="$EXP_NEW" \
     DATA="$PRODUCER_DATA" LEDGER="$LEDGER_SRC" \
     /usr/bin/python3 -I - <<'PY'
   import json, os
   from pathlib import Path
   conf_path = Path(os.environ['CONF'])
   cfg = json.loads(conf_path.read_text())
   cfg['schema'] = 'jcv.imap-backup-macos/v2'
   cfg['exports'] = os.environ['NEW_EXP']
   cfg['data'] = os.environ['DATA']
   cfg['ledger'] = os.environ['LEDGER']
   tmp = conf_path.with_name('config.json.v2.tmp')
   fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
   try:
       os.write(fd, (json.dumps(cfg, indent=2) + '\n').encode())
   finally:
       os.close(fd)
   os.chmod(tmp, 0o644)
   os.replace(tmp, conf_path)
   print('V2_CONFIG_WRITTEN')
   PY
   ```

   註：因 `spool` 與 `state` 仍位於 `/Volumes/jcv-imap-recovery`，`mounts` 維持保留該加密卷（其未掛載時會依既有保護回 `mount_missing`）；只有確認 `spool`／`state` 與金鑰都已不在該卷上時才可從 `mounts` 移除。

### 2. 驗收

1. **唯讀預檢與審計**：

   ```sh
   /usr/bin/python3 -IB "$RUNTIME_BACKUP/macos-backup.py" check-config --config "$RUNTIME_BACKUP/config.json"
   /usr/bin/python3 -IB "$RUNTIME_BACKUP/macos-backup.py" audit --config "$RUNTIME_BACKUP/config.json"
   ```

   預期：`check-config` 回 `CONFIG_OK`（`schema` 為 `jcv.imap-backup-macos/v2`）；`audit` 回 `PASS` 且 `ledgerEventsNotYetExported` 顯示待補齊的未匯出數。

2. **手動第一場（首次拆批補齊）與第二場（0 新增）**：

   ```sh
   STATE=$(/usr/bin/python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["state"])' "$RUNTIME_BACKUP/config.json")
   /usr/bin/python3 -IB "$RUNTIME_BACKUP/macos-backup.py" run --config "$RUNTIME_BACKUP/config.json"
   /usr/bin/python3 -IB "$RUNTIME_BACKUP/macos-backup.py" audit --config "$RUNTIME_BACKUP/config.json"
   ls -t "$STATE/receipts" | head -1
   ```

   預期：
   - 第一場結束碼 0，最後一行 `"status": "RUN_OK"`，含非空 `newBatches`、`newEvents > 0`、`"pendingAfter": 0`；每批 `<= 64 MiB`、無 `.pending-*` 殘留。
   - 核對最新收據（`$STATE/receipts/<runId>.json`）含 `newBatches`、`newEvents`、`"pendingAfter": 0`，且 `head` 等於遠端 `ls-remote origin refs/heads/data/imap-daily` SHA。
   - `audit` 顯示 `"status": "PASS"` 與 `"ledgerEventsNotYetExported": 0`。
   - 隔幾分鐘手動跑第二場 `run`：預期 `"status": "RUN_OK"`、`"newBatches": []`、`"newEvents": 0`、`"pendingAfter": 0`、`pushed 0 commit(s)`，不產空批。

3. **重新載入既有 LaunchAgent 並實跑一場（驗 TCC）與自然排程**：

   ```sh
   launchctl bootstrap "gui/$(id -u)" "$AGENT"
   launchctl kickstart "gui/$(id -u)/tw.jcv.imap-backup"
   sleep 120
   tail -n 30 "$HOME/Library/Logs/jcv-imap-backup/run.log"
   ```

   預期 `run.log` 結尾為 `RUN_OK` 且 `"pendingAfter": 0`；並於下一個台北時間 17:05 或 23:20 自然排程後覆核 `run.log` 與最新收據。

### 3. 退回（還原舊程式與舊設定；不刪任何批次、state、遠端 commit）

若新流程異常或被 TCC 拒絕，執行以下步驟退回 v1，**嚴禁刪除任何 `batch-*`、`state`、`spool`、log，也不改動遠端任何 commit**：

```sh
(launchctl bootout "gui/$(id -u)/tw.jcv.imap-backup" 2>/dev/null || true) &&
  test -z "$(pgrep -fl 'macos-backup.py')" && echo NO_ACTIVE_BACKUP_PROC &&
  /usr/bin/python3 -c 'import fcntl,os,sys; fd=os.open(sys.argv[1], os.O_RDONLY); fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB); print("LOCK_FREE")' "$RUNTIME_BACKUP/run.lock" &&
  cp -p "$RUNTIME_BACKUP/macos-backup.py.v1.bak" "$RUNTIME_BACKUP/macos-backup.py" &&
  cp -p "$RUNTIME_BACKUP/config.json.v1.bak" "$RUNTIME_BACKUP/config.json" &&
  chmod 0644 "$RUNTIME_BACKUP/macos-backup.py" "$RUNTIME_BACKUP/config.json" &&
  /usr/bin/python3 -IB "$RUNTIME_BACKUP/macos-backup.py" check-config --config "$RUNTIME_BACKUP/config.json" &&
  launchctl bootstrap "gui/$(id -u)" "$AGENT" &&
  echo ROLLBACK_RESTORED_OK
```

預期：**必須同時看到 `NO_ACTIVE_BACKUP_PROC`、`LOCK_FREE`、`CONFIG_OK` 與 `ROLLBACK_RESTORED_OK`**；若有任何一步失敗或仍有行程存活就停下處理（勿強制寫檔），排程恢復以 v1 執行（不跑 `export`）。已產生的 `$EXP_NEW` 批次與 `$STATE`、`repo` 原地保留供查因。
