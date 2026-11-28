# OPS-41 操作卡：P4 每日備份搬正式機、裝 JC-106 監看修正、開發機排程退役

## 11/27 起：開發機已停，由 MacBook 執行（乙案）

**以本段為準。** 下方舊卡僅留作歷史，不要照舊卡的主機、指令或回退流程操作。`jcv-code-dev` 已於 11/25 16:26 停機。本人 11/27 選乙：沿用 `qw2811569/jcv-courses` 的 `data/imap-daily`，並授權 B（正式機裝備份）、C（正式機裝 JC-106）。正式機步驟由 **MacBook 上的 Home Assistant** 執行；每步核對預期結果再往下，不符就看該步的失敗處理。

### 0. 本人加乙案的 deploy key（B 段之前）

在 **MacBook 終端機**（不是開發機）的同一個視窗貼下列指令。只做乙，不建新 repo。金鑰在正式機上產生，私鑰不離開正式機；第二條 `P` 只印公鑰。若產生金鑰的指令失敗，先停下確認，不覆蓋既有金鑰。

```sh
P() { ssh -F /dev/null -i "$HOME/.ssh/google_compute_engine" -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o HostKeyAlias=compute.6713727124463636319 -o "UserKnownHostsFile=$HOME/.ssh/google_compute_known_hosts" -o GlobalKnownHostsFile=/dev/null chenkuichen@34.80.207.76 "$@"; }
P 'sudo -n sh -c "set -e; umask 077; mkdir -p /etc/jcv-imap-backup; test ! -e /etc/jcv-imap-backup/deploy_key; ssh-keygen -q -t ed25519 -N \"\" -C jcv-dev-imap-backup -f /etc/jcv-imap-backup/deploy_key"' &&
  P 'sudo -n cat /etc/jcv-imap-backup/deploy_key.pub'
```

由**本人**在 <https://github.com/qw2811569/jcv-courses/settings/keys/new> 貼上公鑰，Title 填 `jcv-dev-imap-backup`，**勾 Allow write access**，再按 Add key。不要用 `gh repo deploy-key add`。乙案的寫入金鑰可觸及整個 `jcv-courses` repo（包括 CI 設定），不只備份分支。本人確認已加好再跑 B。

### A. MacBook 前置（不碰正式機）

A1 原本查開發機 shared-context；開發機已停機，此次跳過，不為此開機。A2 主線合併後，Home Assistant 在 MacBook 的乾淨 `main` clone 填入下列兩個實際路徑，再貼到同一個終端機（新視窗要重新設定）。`ARCHIVE_SHARE` 要指向 MacBook 上開發機備份的 `local/share`。

```sh
OPS_REPO="$HOME/app/jcv-ops"
ARCHIVE_SHARE="$HOME/jcv-archive/jcv-code-dev/local/share"
CANDIDATE_DIR="$ARCHIVE_SHARE/jcv-monitor-candidates-20261122/round-5"
INBOX="$ARCHIVE_SHARE/jcv-imap-ledger-inbox"
T=courses
C=28051c33e9388572a144a3c876784fd8de7e5d30e34c8fe26afcd2fe9264e09f
OP() { python3 -B imap-backup/outer-operate.py "$@" --candidate-dir "$CANDIDATE_DIR"; }

cd "$OPS_REPO" && test "$(git branch --show-current)" = main &&
  test -z "$(git status --porcelain)" && git pull --ff-only
```

A2 必須是 `Fast-forward` 或 `Already up to date`；失敗就停，不要強蓋。成功後，A3 和 A4 貼下面這段；指紋不等於 `C` 或測試最後不是 `OK` 就停、回報，不跑 B 或 C。

```sh
OP control-sha && test "$(OP control-sha)" = "$C" &&
  GIT_ALLOW_PROTOCOL=file python3 -B imap-backup/test_control.py
```

開跑前確認 `$HOME/.ssh/google_compute_engine` 與 `$HOME/.ssh/google_compute_known_hosts` 已存在，不要印出內容。B7／B10 要能用 MacBook 既有的 GitHub 認證讀私有 repo，並確認 `$INBOX` 是備份副本（16 批，最後 `batch-20261125T001529+0800-494e4724`），不是新建的空目錄。`OP` 的收據仍落在此 clone 的 `.tmp/ops-p4-move/receipts/`。

### B. 每日備份搬到正式機（乙）

**IMAP 每日備份自 11/24 23:20 之後就沒有新備份；B 段沒裝好之前，缺口會一直變大。** 開發機已停，沒有備援。下表若要求回退，跑 **B-回退** 後回報，不要嘗試啟動開發機 timer。B7／B10 的收件匣是停機時的副本，不會再新增批次；`inboxBatchesPending` 非空是正常的（已有的批次比正式機最後一筆備份 commit 新），但 `problems` 必須是空的。

**B7／B10 驗收門**：stdout 必須有有效的 JSON，含該步「預期」欄指定的 `status` 和 `"problems": []`，才能通過；不能只看結束碼。結束碼 2 若伴隨 stderr 的 `inbox directory not found`、stdout 無 JSON，是 `--inbox` 路徑錯誤，不是 `WAIT_PRODUCTION_DAILY`。停下，修正 `$INBOX` 指向現有的收件匣備份副本，再重跑原步；找不到副本就回報。其他無有效 JSON、缺 `status`／`problems` 或表中未列的結果，也先停下回報。未取得合格結果前，B7 不進 B8，B10 不算驗收完成。

| 步 | 指令 | 預期 | 失敗 → 怎麼辦 |
|---|---|---|---|
| B1 | `OP backup inspect --target "$T" --expected-control-sha "$C"` | `READY`、`blockers` 空；這步唯讀 | `BLOCKED`：據下方歷史 B 段的「訊息／意思與處理」表判讀，停下回報。不變更目的地、不回退 |
| B2 | `OP backup install --target "$T" --expected-control-sha "$C"` | `INSTALLED_TIMER_OFF` | `STOP foreign_*`／`unreviewed_dropin`／`other_target_installed`：不要跑 B-回退，停下回報。其他 `STOP`：跑 B-回退後回報 |
| B3 | 跳過 | 開發機 timer 已隨停機停止，不用再停 | 不啟動開發機 |
| B4 | 跳過 | 只有甲案才搬舊歷史 | 不建 repo、不跑 `sync-history.py` |
| B5（排程前後各 10 分鐘內不要手動跑） | `OP backup run --target "$T" --expected-control-sha "$C"` | `RUN_OK_PUSHED`，`output` 有 `pushed N commit(s)`（N > 0）和 `remote verified <40碼>`。帳本首推會有 `ledger backed up N:`，補推時可見 `ledger no change`；現役每日版本已備份則每日那行 `no change (…)` 正常 | `RUN_FAILED`：看 `output`，據歷史 B 段訊息表判讀後修正重跑；仍做不下去，跑 B-回退後回報 |
| B6（排程前後各 10 分鐘內不要手動跑） | `OP backup run --target "$T" --expected-control-sha "$C"` | `RUN_OK_NO_CHANGE`，`pushed 0 commit(s)`。若碰到 :05／:35 watchdog 改了 `status.json` 而 `RUN_OK_PUSHED`，避開上述時段再跑一次 | 同 B5 |
| B7 | `python3 -B imap-backup/check-remote.py --target "$T" --inbox "$INBOX"` | JSON 的 `status` 是 `WAIT_PRODUCTION_DAILY`（結束碼 2）或 `PASS`（結束碼 0），且 `problems` 是 `[]`，才進 B8。這步會從 GitHub 重新取回資料，核五個每日檔的格式與指紋，並逐檔比對帳本批次 | JSON 的 `status` 為 `FAIL`：不要 enable，跑 B-回退後回報。乙案不跑 B4。路徑錯誤或無有效 JSON：照上方驗收門處理 |
| B8 | `OP backup enable --target "$T" --expected-control-sha "$C"` | `WAIT_FIRST_RUN`（`no_timer_run_yet`）表示 B5／B6 的手動推送已驗證、timer 已啟用，但還沒跑第一場。若有補跑，最多等 18 分 5 秒（收集 3 分鐘、推送 10 分鐘、排隊 5 分鐘，另留 5 秒給啟動與輪詢），只有本場驗證成功才回 `RUNNING`。確認 `timer.NextElapseUSecRealtime` 是下個 17:05／23:20（台北時間） | `STOP run_before_enable`：回 B5。其他 `STOP` 依 B9 的原因處理，不當作驗收成功 |
| B9（下個 17:05 或 23:20 之後） | `OP backup verify --target "$T" --expected-control-sha "$C"` | `RUNNING` 且 `timer.LastTriggerUSec` 是剛才那場，才進 B10。`verify` 只認本次開機中緊接觸發的收集／推送，且推送的 `remote verified` 要與本機 HEAD 相符。每日檔沒變不會建立每日 commit，`commits` 只是最近三筆 | `WAIT_FIRST_RUN`（`no_timer_run_yet`）／`STOP trigger_before_boot`：等本次開機的下一場再跑 B9。`scheduled_run_not_found`：找不到緊接觸發的 job，貼收據回報，不跑 B10 或 B-回退。`collect_failed`／`push_failed`／`this_run_not_verified`：照下方處理。`backup_still_running`／`timer_trigger_changed`：等這場結束再跑 B9。`timer_trigger_unavailable`／`timer_not_scheduled`／其他 `STOP`：停下回報，不進 B10 |
| B10 | `python3 -B imap-backup/check-remote.py --target "$T" --inbox "$INBOX"` | JSON 的 `status` 是 `PASS`（結束碼 0）、`problems` 是 `[]`、`productionCommit` 有值，才算正式機每日備份驗收完成 | JSON 的 `status` 為 `WAIT_PRODUCTION_DAILY`（結束碼 2）：遠端分支尚無正式機寫入的每日備份 commit；`problems` 是 `[]` 就等下一場（17:05／23:20），**先重跑 B9，通過後再跑 B10**。連續兩場仍是此狀態就回報。JSON 的 `status` 為 `FAIL`：先跑 B5 再跑本步，仍是 `FAIL` 就跑 B-回退後回報。路徑錯誤或無有效 JSON：照上方驗收門處理 |

**B9 首次正式機驗收**：目前只用 systemd 255 的原生紀錄測試，未在正式機的 systemd 249 實測。**第一次在正式機跑 B9，結果若與預期不符，停下回報，不進 B10，也不要先回退。**

**B9 觸發來源限制**：systemd 249 的歷史 journal 無法證明是哪一方啟動工作；若本次開機的排程紀錄缺失，時間接近的手動工作仍可能被誤判成排程，收據會以 `triggerSourceWarning` 提醒。**排程前後各 10 分鐘內不要手動跑 B5／B6**。若已在這段時間手動跑過，即使 B9 回 `RUNNING` 也不進 B10；等下一場再驗。

**B9 查失敗**：`collect_failed` 是收集失敗，`push_failed` 是推送失敗，`this_run_not_verified` 是本場缺成功結束或與 HEAD 相符的驗證。只有初次判定為 `this_run_not_verified` 時，程式才會同步 journal、等 6 秒再重讀一次；`collect_failed`／`push_failed` 不重讀，直接回傳該原因。晚到的 `remote verified` 只有帶本場推送的 `_SYSTEMD_INVOCATION_ID` 才採用。若第一次 B9 回 `this_run_not_verified`，但 journal 裡有本場的 `remote verified`，停下貼收據回報，**不要跑 B-回退**。其他情況可避開上述時段跑 B5 查原因，修好後等下一場再跑 B9；手動補推不能算排程驗收。確認是備份失敗且修不好，才跑 B-回退後回報。

**B-回退**：`OP backup rollback --target "$T" --expected-control-sha "$C"`。預期 `ROLLED_BACK`，三個 unit 都是 `not-found`。會停掉並移除本案 unit 與程式，保留 `/var/lib/jcv-imap-backup`（可能有尚未推送的 commit）、金鑰和帳號。已推到 GitHub 的 commit 不動。開發機已停，沒有備援；貼結果回報。遇到外來 unit、未審 drop-in 或已裝其他目的地時，仍遵守 B1／B2 的停止條件，不強行回退或改目的地。

### C. 裝 JC-106 監看（可與 B 對調先後）

只用 MacBook 備份副本的 round-5。JC-106 只換監看指標、重啟唯讀服務，通知發送維持停用。指紋與 OPS-38 先後限制見下方歷史 C 段的說明；**操作指令以這張表為準**。

第一次切換在 C4 前貼 `JC106_POINT=jc106-v1`；回退後再裝要選未用過的回復點，例如 `JC106_POINT=jc106-v2`。記下當輪的值：C4、C5 與 C-回退必須用同一個 `--point`。換終端機時先設定成當輪 C4 用的值（可從成功的 C4 收據 `restorePoint` 末段確認）；不確定就停下回報，不要用預設值代替。

| 步 | 指令 | 預期 | 失敗 → 怎麼辦 |
|---|---|---|---|
| C1 | `(cd "$CANDIDATE_DIR" && shasum -a 256 -c SHA256SUMS)` | 兩行 `OK` | 停，回報。C3 仍會另外核對程式釘死的 tar 指紋 |
| C2 | `OP jc106 inspect --expected-control-sha "$C"` | `READ_ONLY`、`current: old`、兩個 timer `active`／`enabled` | `STOP`：唯讀，沒有變更。`installed_unit_drift`／`unreviewed_dropin`／`sender_must_stay_disabled`：停，回報 |
| C3 | `OP jc106 stage --expected-control-sha "$C"` | `STAGED`、`files: 564`、`current: old`，`newReadsCurrentOutbox` 兩份都有 | `STOP`：服務沒動，可重跑；多出的 release 目錄留著 |
| C4 | `OP jc106 switch --expected-control-sha "$C" --point "${JC106_POINT:?}"` | `SWITCHED_SENDER_DISABLED`、`current: new`、`eventsRetained: true` | 結束碼 75 `BUSY_RETRY`：沒換版、排程照常，等主流程或當輪監看結束、或部署鎖釋放後重跑。`STOP`：若 `current` 還是 `old` 且兩個 timer、`reader` 都 `active`，監看照舊，停下回報；否則跑 C-回退 |
| C5（等過一個整十分，例如 :10） | `OP jc106 verify --expected-control-sha "$C" --point "${JC106_POINT:?}"` | `RUNNING_JC106_SENDER_DISABLED`、兩份 `reports` 都 `sender: disabled`、`eventsRetained: true`；C5 的 `state.heartbeat.checkedAt` 要晚於 C4 收據中的同一欄位 | 結束碼 75：一分鐘後重跑。`STOP`：跑 C-回退。若其餘核對通過但心跳時間沒更新，先不算驗收完成，等下一輪再查；仍未更新就回報 |

C5 的 `state["/var/lib/jcv-imap-monitor"].stops` 和 `state["/var/lib/jcv-imap-monitor-heartbeat"].stops` 各列出最多六筆連續 STOP 事件。`stopObservation` 在各清單的項目裡，要等唯讀服務收到同一個首場起算的連續 STOP 收據才會補上；當下沒有不算失敗。

**C-回退**：`OP jc106 rollback --expected-control-sha "$C" --point "${JC106_POINT:?}"`。`JC106_POINT` 必須是當輪 C4 用的值，例如當輪用 `jc106-v2`，回退就用 `--point jc106-v2`。預期 `ROLLED_BACK_TO_F22E38AB`、`current: old`。切換前後都可跑；會先拿 outbox 副本確認舊版讀得懂才動服務，並保留事件、送達紀錄、心跳與鎖檔。若 `compat_failed`，舊版讀不了現況，服務沒動，停下回報；其他 `STOP` 看 `current`、`timers`、`reader`，重跑一次，還是 `STOP` 就回報。結束碼 75 等一分鐘再跑。`readerUnavailable: true` 表示那輪可能遇到主流程寫檔，待下個整十分再用 C2 複查。切換時監看會停一兩分鐘，發布、網站與帳本照常工作。

### D. 開發機已停，不做退役指令

- D1、D3、D4 的 timer 已隨開發機停機停止，不需操作；D5 也不用開機查。
- D2（把收件匣封存到 release）之後另案處理，不在本次授權內，不上傳、不建 release。

---

## 歷史操作卡（11/27 前，勿照跑）

需求權威：`/home/chenkuichen/.local/share/jcv-p4-handoff-20261125/ops-dev-services-and-jc106.md`。
本頁正本在 repo `docs/deploy/ops41-p4-move.md`；`.tmp/ops-p4-move/RUNBOOK.md` 是同一份的副本。
正式機步驟由 app Assistant（t1h0）代跑。每步一條指令，對到「預期」才走下一步，對不到就照「失敗」那一格做。

## 0. 本人要做的事（約 5 分鐘，做完才能跑 B 段）

正式機要推備份上 GitHub，需要一把新金鑰。先選一個，兩個都可以，差在金鑰外洩時別人能碰到什麼：

| | 甲（建議）：新開一個只放備份的私有 repo | 乙：沿用 `jcv-courses` 的 `data/imap-daily` 分支 |
|---|---|---|
| 金鑰能碰到 | 只有備份 | 整個 P4 repo 的所有分支，包含 CI 設定（這個 repo 掛著 MacBook 的 CI runner） |
| 為什麼 | 帳號是 GitHub Free，私有 repo 不能限制「只能推某個分支」（2026-11-25 查 API 回 403 `Upgrade to GitHub Pro`），所以要限就得分開放 | P4 交接檔原本的寫法 |
| 代價 | P4 的 `docs/data/imap-prediction-ledger/README.md` 寫「帳本只能進私人 jcv-courses」，要請 t64 加一句也准這個 repo。舊備份歷史原封搬過去，commit 編號不變 | 不用改任何規則 |

在開發機的終端機開一個視窗，**整段一次貼**（`P` 這個縮寫只在同一個視窗有效，所以不要用對話框的 `!` 一行一行跑）。**金鑰在正式機上產生，私鑰不離開正式機，畫面只會出現可公開的那一半。**

```sh
P() { ssh -F /dev/null -i ~/.ssh/google_compute_engine -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o HostKeyAlias=compute.6713727124463636319 -o UserKnownHostsFile=$HOME/.ssh/google_compute_known_hosts -o GlobalKnownHostsFile=/dev/null chenkuichen@34.80.207.76 "$@"; }
# 甲才要這兩行；選乙就跳過
gh repo create qw2811569/jcv-imap-backup --private
gh api -X PUT repos/qw2811569/jcv-imap-backup/actions/permissions -F enabled=false
# 甲乙都要
P 'sudo -n sh -c "set -e; umask 077; mkdir -p /etc/jcv-imap-backup; test ! -e /etc/jcv-imap-backup/deploy_key; ssh-keygen -q -t ed25519 -N \"\" -C jcv-dev-imap-backup -f /etc/jcv-imap-backup/deploy_key"'
P 'sudo -n cat /etc/jcv-imap-backup/deploy_key.pub'
```

最後一行會印出一串 `ssh-ed25519 AAAA… jcv-dev-imap-backup`。複製它，打開下面的網頁，Title 填 `jcv-dev-imap-backup`，貼上，**勾 Allow write access**，按 Add key：

- 甲：<https://github.com/qw2811569/jcv-imap-backup/settings/keys/new>
- 乙：<https://github.com/qw2811569/jcv-courses/settings/keys/new>

要用網頁加，不要用 `gh repo deploy-key add`：gh 加的金鑰綁在開發機的登入上，日後開發機的 gh 登出，金鑰會一起失效，備份就斷了。

然後告訴 t1h0 選甲還是乙，以及三個授權：①正式機裝備份（B 段）②正式機裝 JC-106（C 段）③開發機退役（D 段）。

要收回金鑰：同一個網頁按 Delete，再跑 `P 'sudo -n rm /etc/jcv-imap-backup/deploy_key /etc/jcv-imap-backup/deploy_key.pub'`。

## A. 開發機前置（不碰正式機）

每開一個新的終端機都先貼這段（`T` 照本人選的填）：

```sh
cd /home/chenkuichen/app/jcv-ops
C=9bc60030120d77a88de8587987bb33ef0fc0e556d369e65f47c319f667219b6d
T=dedicated      # 甲=dedicated，乙=courses
OP="python3 -B imap-backup/outer-operate.py"
```

| 步 | 指令 | 預期 | 失敗 |
|---|---|---|---|
| A1 | `python3 /home/chenkuichen/.config/jcv-development/shared-context.py check` | `"status": "PASS"` | 停，先處理共用環境 |
| A2 | `git -C /home/chenkuichen/app/jcv-ops pull --ff-only` | `Fast-forward` 或 `Already up to date` | 有人改過這個工作樹就停，不要強蓋 |
| A3 | `$OP control-sha` | 印出的值等於上面的 `C` | 不同就停：程式跟審過的不是同一份 |
| A4 | `python3 -B imap-backup/test_control.py` | 最後一行 `OK` | 停，貼輸出回報 |

`outer-operate.py` 只連正式機、只送 `C` 綁定的那份程式，走 stdin 不在正式機落檔；每次的收據在 `.tmp/ops-p4-move/receipts/`。

## B. 每日備份搬到正式機

正式機會多出：帳號 `jcv-imap-backup`；`/opt/jcv-imap-backup/`（程式）；`/etc/jcv-imap-backup/`（設定與金鑰，只有 root 看得到）；`/var/lib/jcv-imap-backup/`；三個 unit：

- `p4-imap-daily-backup.timer`：每天 17:05、23:20（台北），關機錯過會補跑。
- `p4-imap-daily-backup-collect.service`：唯讀收集。專用帳號、沒有網路、只看得到網站資料和帳本匯出兩處，寫不進去。
- `p4-imap-daily-backup.service`：推 GitHub。有網路但看不到正式資料，程式寫死只推 `data/imap-daily`。

17:05 剛好是 watchdog 的 :05，不用避開：備份只讀不上鎖，讀到一半資料換了會自己重讀，五次都對不上才算失敗；開發機版同一時刻已經跑了六週。

| 步 | 指令 | 預期 | 失敗 → 怎麼辦 |
|---|---|---|---|
| B1 | `$OP backup inspect --target $T --expected-control-sha $C` | `"status": "READY"`，`blockers` 空的。這步只讀 | `BLOCKED`：看 `blockers`，見下方對照表。正式機沒有任何變更，不用回退 |
| B2 | `$OP backup install --target $T --expected-control-sha $C` | `"status": "INSTALLED_TIMER_OFF"` | `STOP foreign_*`／`unreviewed_dropin`／`other_target_installed`：沒有動到既有的東西，**不要跑 B-回退**，停，回報。其他 `STOP`：跑 B-回退 |
| B3 | `systemctl --user stop p4-imap-daily-backup.timer` | 沒有輸出；`systemctl --user is-active p4-imap-daily-backup.timer` 印 `inactive` | 這只是**暫停**，不是退役。下面任何一步走不下去，就 `systemctl --user start p4-imap-daily-backup.timer`，漏掉的場次會立刻自動補跑 |
| B4（只有甲） | `python3 -B imap-backup/sync-history.py` | 第一次 `"status": "PUSHED_NEW"`；回退後重來會是 `MERGED` 或 `ALREADY`，都算過 | 失敗多半是第 0 段的 repo 沒建好；建好再跑。只寫新 repo、不 force、不改 jcv-courses，可重跑 |
| B5 | `$OP backup run --target $T --expected-control-sha $C` | `"status": "RUN_OK_PUSHED"`，`output` 有 `pushed N commit(s)`（N 大於 0）和 `remote verified <40碼>`。第一次會有 `ledger backed up N:`；上次推不出去、這次補推的話會是 `ledger no change`。現役那一版若開發機已備份過，每日那行是 `no change (…)`，正常 | `RUN_FAILED`：看 `output`，見對照表。修好再跑一次就好，不會重複 |
| B6 | `$OP backup run --target $T --expected-control-sha $C` | `"status": "RUN_OK_NO_CHANGE"`，`output` 有 `pushed 0 commit(s)`。若剛好跨過 :05／:35，watchdog 改了 `status.json`，會是 `RUN_OK_PUSHED`，再跑一次即可 | 同 B5 |
| B7 | `python3 -B imap-backup/check-remote.py --target $T` | `"status": "WAIT_PRODUCTION_DAILY"`（結束碼 2）或 `"PASS"`，`problems` 空的。它從 GitHub 重新下載，核五個檔的格式與指紋、帳本每一批跟開發機收件匣逐檔相同；甲還會核舊分支備份過的檔案都在 | `FAIL`：不要 enable。`history`：重跑 B4 再重跑 B7。其他：貼輸出回報；跑 B-回退，再照 B3 把開發機 timer start 回來 |
| B8 | `$OP backup enable --target $T --expected-control-sha $C` | `"status": "RUNNING"`，`NextElapseUSecRealtime` 是下一個 17:05／23:20。如果是回退後再 enable，會先補跑一次漏掉的場次，指令會等它跑完 | `STOP run_before_enable`：回 B5。其他 `STOP`：跑 B-回退＋start 開發機 timer |
| B9（下一個 17:05 或 23:20 之後） | `$OP backup verify --target $T --expected-control-sha $C` | `"status": "RUNNING"`，`LastTriggerUSec` 是剛才那場，`commits` 三筆裡有 `jcv-imap-backup` 做的 `data(imap): backup …`（同一場先每日、後帳本，所以最上面常是 `ledger`） | `STOP last_run_not_verified`：跑 B5 看原因；修不好跑 B-回退＋start 開發機 timer |
| B10 | `python3 -B imap-backup/check-remote.py --target $T` | `"status": "PASS"`，`productionCommit` 有值。**這是准許停開發機的門檻**：看到正式機自己做的每日 commit，格式與指紋都對。`inboxBatchesPending` 有東西是正常的：那是正式機上次備份之後才匯出的批次，下一場會帶上 | `WAIT_PRODUCTION_DAILY`：那場沒有新版（例如休市），等下一場再跑。`FAIL`：先跑一次 B5 再跑本步；還是 `FAIL` 就貼輸出回報，**不要退掉正式機、也不要退役開發機**，把開發機 timer start 回來並存即可 |

**B-回退**：`$OP backup rollback --target $T --expected-control-sha $C`，預期 `"status": "ROLLED_BACK"`，三個 unit 都是 `not-found`。會停掉並移除 unit 與程式，保留 `/var/lib/jcv-imap-backup`（裡面可能有還沒推的 commit）、金鑰和帳號。已經推上 GitHub 的 commit 不用動。接著 `systemctl --user start p4-imap-daily-backup.timer`（已經 D1 停用的話照 D1 的回退）。

| 訊息 | 意思與處理 |
|---|---|
| `deploy_key_missing` | 第 0 段金鑰還沒放好，或權限不是 root 的 0600 |
| `github_port_22_unreachable` | 正式機連不到 github.com:22。停，回報；不要改防火牆 |
| `git_missing` | 正式機沒有 git。停，回報；裝套件要另外授權 |
| `reader_gate_changed` | 正式機的唯讀讀取程式跟 10/30 的指紋不同。停，回報，要重新核輸出格式 |
| `ledger_exports_unexpected` | 帳本匯出目錄不存在或權限不是 0700。停，回報 |
| `hostname_assert_would_fail` | 主機名不是 `jcv-dev` 開頭，unit 會拒絕啟動。停，回報 |
| `timer_active_disable_first` | 已經 enable 過又重裝。要改版先跑 B-回退再從 B1 走 |
| `other_target_installed` | 已經裝了另一個目的地。先 `$OP backup rollback --target <原本的>`，再請本人照第 0 段收回舊金鑰、重新產生並加到新 repo（GitHub 一把金鑰只能配一個 repo），然後從 B1 走；舊目的地的本機 clone 會自動改名留存 |
| `git_clone_failed` | 第一次連 GitHub 就失敗：金鑰沒加到對的 repo。還沒有本機 commit，修好重跑 B5 |
| `git_fetch_failed`、`git_push_failed` | 網路問題，或金鑰沒勾 Allow write。commit 已留在本機，修好再跑 B5 會一起推 |
| `remote_readback_mismatch` | 推上去之後讀回不是同一個 commit（有別人同時在推）。再跑一次 B5 |
| `daily_snapshot_racing`、`daily_packet_sha_mismatch`、`daily_reader_denied_*` | 剛好在發布或讀不到。再跑一次 B5；連續三次就回報 |
| `ledger_rejected` | 某一批帳本格式或指紋不對，只有那批沒備份，其他都已推。貼 `ledgerRejected` 回報 |
| `remote_batch_differs`、`same_name_different_bytes` | 同名批次內容不同，程式不覆寫。貼輸出回報 |
| `ledger_overwrite_refused`、`git_rebase_failed`、`git_diff_failed`、`git_lstree_failed` | 本機沒推出去的 commit 跟遠端接不起來。程式沒推，舊 clone 已改名 `repo.retired-*` 留存。再跑一次 B5 會重新 clone；貼輸出回報 |
| `export_root_permissions`、`git_reset_failed` 等表上沒有的 | 貼整段輸出回報。多個原因會用 `:` 串在一起 |
| `backup_still_running` | 備份還在跑，過幾分鐘重跑同一條 |
| `repository_symlink` | 備份分支裡被放了符號連結。停，回報 |
| `foreign_*`、`unreviewed_dropin` | 正式機上有同名但不是本案的東西。不要跑 B-回退，停，回報 |

## C. JC-106 監看安裝包（跟 B 段先後都可以）

| 指紋 | 值 | 2026-11-25 核對 |
|---|---|---|
| 來源 commit | `481583b3aebeaafd94f73e09a5aa8b2c476ff58d`（已進主線 `733676c`） | `SOURCE.txt` 相符 |
| `program.tar` | `a9eb8d72f4e86b0e736f71a8eff06c431d543d7d4561d5a64917cd17ad36e7ae`（2,068,480 bytes） | 相符 |
| `program/manifest.json` | `4c7b1fbd058536809be1adbd21751fb115f150d6c5b2eda0328db5a4262cb8e5` | 相符，564 檔，`monitor-package.py verify` PASS |
| 回退目標 tar（OPS-17 現役） | `f22e38ab7308a11ada603a58f006d8028a2d61992fb11af23e4ee782318e994f` | 相符 |
| 回退目標 manifest | `bde444035e44aad56eeea9c9023ac1788b5a93a0155d492f0478641e88420c87` | 相符 |

位置：`/home/chenkuichen/.local/share/jcv-monitor-candidates-20261122/round-5/`（只用 round-5）。兩包比對：不同的檔 8 個（含 manifest），unit 完全相同，所以正式機 unit 不用換，只換 `/opt/jcv-imap-monitor/current` 指標並重啟唯讀服務。**通知發送維持停用**；OPS-38 的啟用草稿綁舊包，啟用要另開票重封。B 段的新 unit 名稱含 imap，會被 OPS-38 草稿的保護盤點看到，所以 OPS-38 若要做，要在 B、C 段都做完之後才取基準（先取基準再裝 B，它的回退會回 `backup_baseline_drift`）。

| 步 | 指令 | 預期 | 失敗 → 怎麼辦 |
|---|---|---|---|
| C1 | `(cd /home/chenkuichen/.local/share/jcv-monitor-candidates-20261122/round-5 && sha256sum -c SHA256SUMS)` | 兩行 `OK` | 停，包被動過 |
| C2 | `$OP jc106 inspect --expected-control-sha $C` | `"status": "READ_ONLY"`、`"current": "old"`、兩個 timer `active`／`enabled` | `STOP`：只讀步驟，沒有變更。`installed_unit_drift`／`unreviewed_dropin`／`sender_must_stay_disabled` 表示監看被改過，停，回報 |
| C3 | `$OP jc106 stage --expected-control-sha $C` | `"status": "STAGED"`、`"files": 564`、`"current": "old"`，`newReadsCurrentOutbox` 兩份都有 | `STOP`：服務沒動；可重跑。多出的 release 目錄留著無害 |
| C4 | `$OP jc106 switch --expected-control-sha $C` | `"status": "SWITCHED_SENDER_DISABLED"`、`"current": "new"`、`"eventsRetained": true` | 結束碼 75 `BUSY_RETRY`：`producer_running` 是主流程正在跑、`poll_still_running` 是當輪監看沒收尾、`deployment_lock_busy` 是有人在部署。都沒有換版、排程照常，等它跑完再重跑同一條。`STOP`：看輸出——`current` 是 `old` 且兩個 timer、`reader` 都 `active`，代表沒換成、監看照舊；其他情況（`new`，或有任何一個不是 `active`）就跑 C-回退 |
| C5（等過一個整十分，例如 :10） | `$OP jc106 verify --expected-control-sha $C` | `"status": "RUNNING_JC106_SENDER_DISABLED"`、兩份 `reports` 都 `"sender": "disabled"`、`eventsRetained` 為 `true`。`state` 的 `checkedAt` 晚於 C4 | 結束碼 75：過一分鐘重跑。`STOP`：跑 C-回退 |

C5 的 `stops` 會列出連續 STOP 事件。`stopObservation` 要等唯讀服務讀到「同一個首場起算的連續 STOP」收據才會補上；當下沒有就不是失敗，等有收據那天再對場次與原因碼。

**C-回退**：`$OP jc106 rollback --expected-control-sha $C`，預期 `"status": "ROLLED_BACK_TO_F22E38AB"`、`"current": "old"`。切換前、切到一半、切換後都能跑，可重跑。它先拿 outbox 副本確認舊版讀得懂才動服務，事件、送達紀錄、心跳與鎖檔都保留。之後要再裝一次，C4、C5 加 `--point jc106-v2`（回復點不能重名）。若 `compat_failed`：舊版讀不了現在的狀態，什麼都沒動，停在新版，回報。其他 `STOP`：看輸出的 `current` 與 `timers`，再跑一次 C-回退；第二次還 `STOP` 就貼輸出回報。結束碼 75 就過一分鐘重跑。判斷監看有沒有在跑看 `current`、`timers`、`reader` 三個欄位，不要只看 `current`。輸出的 `readerUnavailable: true` 代表那一輪剛好讀到主流程在寫檔，下一個整十分會自己恢復，用 C2 複查。

切換時監看會停一兩分鐘，發布主程式、網站、帳本照常跑。

## D. 開發機退役（B10 回 `PASS` 後才做 D1、D2；D3、D4 隨時可做）

| 步 | 指令 | 預期 | 回退 |
|---|---|---|---|
| D1 | `systemctl --user disable --now p4-imap-daily-backup.timer` | `Removed …/timers.target.wants/p4-imap-daily-backup.timer` | 先跑 B-回退，再 `systemctl --user enable --now p4-imap-daily-backup.timer`（會立刻補跑一次，推回 jcv-courses，正常） |
| D2a | `systemctl --user disable --now jcv-imap-ledger-inbox.timer` | `Removed …jcv-imap-ledger-inbox.timer` | `systemctl --user enable --now jcv-imap-ledger-inbox.timer` |
| D2b | `mkdir -p .tmp/ops-p4-move/inbox && tar --sort=name --owner=0 --group=0 --numeric-owner --exclude=.pull.lock -C ~/.local/share -czf .tmp/ops-p4-move/inbox/jcv-imap-ledger-inbox-20261125.tar.gz jcv-imap-ledger-inbox && (cd .tmp/ops-p4-move/inbox && sha256sum *.tar.gz > SHA256SUMS && cat SHA256SUMS)` | 印出一行 SHA256，檔案約 0.6 MB（原 6.8 MB） | 刪掉重做；收件匣原件不動 |
| D2c | 甲：`gh release create imap-ledger-inbox-20261125 -R qw2811569/jcv-imap-backup --target data/imap-daily --title "IMAP ledger inbox 20261125" --notes "OPS-41" .tmp/ops-p4-move/inbox/*.tar.gz .tmp/ops-p4-move/inbox/SHA256SUMS`；乙把 `-R` 改成 `qw2811569/jcv-courses` | 印出 release 網址 | `gh release delete imap-ledger-inbox-20261125 -R <同一個> --cleanup-tag --yes` |
| D2d | `rm -rf .tmp/ops-p4-move/back && gh release download imap-ledger-inbox-20261125 -R qw2811569/jcv-imap-backup -D .tmp/ops-p4-move/back && (cd .tmp/ops-p4-move/back && sha256sum -c SHA256SUMS)`（乙改 `-R`） | `jcv-imap-ledger-inbox-20261125.tar.gz: OK` | 不 OK 就刪 release 重做 D2b |
| D3 | `systemctl --user disable --now jcv-imap-monitor.timer` | `Removed …jcv-imap-monitor.timer`（這支是模擬版，正式機監看不受影響） | `systemctl --user enable --now jcv-imap-monitor.timer` |
| D4 | `systemctl --user disable --now imap-early-report-20261013.timer p4-deploy-v33-20261015.timer p4-v34-staging-20261016.timer p4-earnings-batch1-20261019.timer` | 四行 `Removed …` | 都是十月的一次性排程，不用回退；要的話 `enable` 同名 |
| D5 | `systemctl --user list-timers --all --no-pager '*imap*' 'p4-*'` | `0 timers listed.` | 還有就看是哪一支，回對應步驟 |

unit 檔案保留在 `~/.config/systemd/user/`，只停用不刪。

## E. 交 P4（t64）知道的事

- **帳本收件的來源換地方**：以後從備份分支的 `ledger/batch-…/` 拿，原檔 bytes 不變。git 不存空目錄，也不保留 0600 權限，餵 `ledger-export-intake.mjs --inbox` 前先補：`for b in ledger/batch-*; do mkdir -p $b/events; done; find ledger -type d -exec chmod 700 {} +; find ledger -type f -exec chmod 600 {} +`。2026-11-25 用這個做法把 16 批餵給 P4 收件工具，結果與原收件匣只差收件時間。
- **舊備份有一筆本來就壞**：`daily/2026-10-20/20261020-1510-342031b8/` 的 `status.json` 是 0 bytes、`packet.json` 斷在 81,920 bytes（10/21 23:20 寫到一半，隔天被一起 commit 進 `2f00a15`）。完整原件在 `33c55df`，要不要補由 P4 決定。新版先寫暫存檔再改名，不會再發生。
- 每日備份失敗目前沒有主動通知（開發機版也沒有）；要看就跑 B9。

## F. 沒有證明的、留著沒做的

- 正式機的 git 版本、能不能連 github.com:22、帳本匯出目前的目錄狀態：沒連過正式機，由 B1 當場讀。
- 正式機是 systemd 249（2026-11 部署紀錄），沙箱只在開發機的 255 實跑過。B2 會在正式機跑 `systemd-analyze verify`，真正能不能啟動由 B5 證明；起不來就 B-回退，不影響既有服務。
- 真的 GitHub 金鑰與真的推送：開發機只對真分支做過 `--dry-run`，真推是 B5。
- 正式機的 JC-106 切換：開發機用真 systemd、OPS-17 真 unit、兩版真監看包、合成資料演練過切換、驗證、回退與負例，不等於正式資料。
- 17:05／23:20 自然觸發：由 B9 驗。
- `imap-monitor/stop-history.py`（OPS-38 的唯讀巡檢）還是從通知原文取場數與原因，沒有改成讀 `stopObservation`。JC-106 交接要求安裝票一併更新；改它會讓 OPS-38 文件裡的控制指紋失效，所以留到 C5 通過後跟 OPS-38 一起重封。在那之前，C5 的 `stops` 已印出新欄位。
