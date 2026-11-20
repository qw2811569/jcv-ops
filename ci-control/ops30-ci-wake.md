# OPS-30 舊 CI 喚醒查核與交接

舊 CI 喚醒在這次查核時無法把 `jcv-ci-1` 開起來，因為登入已失效。排程仍在跑，登入一恢復，只要舊標籤的工作排隊且雲端允許，就可能開機。停用與回復各備好一行命令，交由 Assistant 收到本人核准後執行。

## 2026-11-20 唯讀證據

- `jcv-code-dev` 的 `systemctl --user cat/show/list-timers` 讀到 `jcv-ci-wake.timer` 是 `enabled / active (waiting)`，由 `timers.target` 啟用。定義為 `OnBootSec=60`、`OnUnitInactiveSec=60`、`AccuracySec=5`。17:10 台北時間的讀回，上次觸發 17:09:46，服務 17:09:49 退出 2，下次排在 17:10:49。最近 35 則 journal 內有 7 次 `controller: command failed: gcloud rc=1`、7 次服務退出 2。
- Service 是 `Type=oneshot`、`TimeoutStartSec=300`、`static`，工作目錄是 P1 的 `~/app/test`。唯一載入的 `ExecStart` 是 `/usr/bin/python3 ~/.local/share/jcv-ci-control/wake.py`（unit 中為絕對路徑），兩個 unit 都在 `~/.config/systemd/user/`，無 drop-in。現役程式 SHA-256 為 `a5e62e2f7510408a210fdd94b6628bab442dd3e658c85da0cf935cf4e747e3c6`。維護來源是 jcv-ops 的 `ci-control/wake.py`。repo 檔案的 SHA-256 為 `b7a0e65a9cc6b7a10a35c76992339279b8499c69dbc9bc895c4ecc0def069c01`，所以啟動條件以現役檔為準。
- 現役 `wake.py:199–229` 先鎖住同機執行，再查 VM 身分、規格和狀態，更新使用時數，才查 hold 與排隊。它以 `joyce.lee@cctech-support.com` 查詢並啟動 `jcv-code-dev-20261005 / asia-east1-b / jcv-ci-1`。本次用相同帳號重跑唯讀 `instances describe`，回 `Reauthentication failed. cannot prompt during non-interactive execution.`，符合 journal 的 gcloud 錯誤，流程會在查需求前退出。帳單管理帳號的同一項唯讀查詢也卡在重新登入。本輪最新可用的原生 VM 收據仍是 11/16 01:04:58（台北）所記的 `TERMINATED`，位於共用環境的 `CI_ACCEPTANCE.md`。即時 VM、計費、雲端排程與生效的 IAM 未重驗。
- 控制器的全域 `wake-stop.json` 和 `witness-until.json` 均不存在。P2 的現役擋檔 `per-repo-20261017-g1/p2-hold.json` 存在，檔案修改時間是 11/09 18:47:48（台北），未讀內容。舊預算 hold 的特定值 `STOP monthly CI admission budget exhausted` 會被主控制器移除，月時數超過警戒線只通知。登入失效阻擋整個喚醒程序，P2 的擋檔另只阻擋 P2。IAM 或帳務是否也會拒絕啟動仍未知。

## 可見的啟動入口

| 入口 | 現況與啟動條件 |
| --- | --- |
| `jcv-ci-wake.timer` → `.service` → `wake.py` → P1 | 每輪仍會觸發。登入恢復後，若 VM 正是預期的 `TERMINATED`、沒有有效 hold、雲端允許 start，且 P1 在 `queued`／`in_progress` 的 run 裡有 `queued` job，標籤至少含 `jcv-dev` 或 `jcv-ci-1` 之一且全在允許集合內，就會發出啟動要求。現役允許集合是 `self-hosted, linux, x64, jcv-dev, jcv-ci-1, linux-x64`。GitHub 的 `CI_HOSTED_AVAILABLE` 只影響 workflow 要排給誰，喚醒程式沒有讀它。 |
| P1 GitHub workflow、重跑或舊 ref | 查到預設 `main` 在 `9a4bd0959`，日常路由用開發機 `jcv-code-dev-ci`，指定的 hosted 路由用 GitHub runner。當時有 7 個 queued run，jobs API 沒列出 job，所以當次沒觀察到符合條件的排隊工作。舊 ref 或舊工作重跑只要形成前列標籤，仍可間接觸發同一個 timer。查過的 workflow 沒有直接呼叫 GCP start。 |
| 同一 controller 內的 P2 lane | 現役 `p2-wake.py` 先查同目錄的 `p2-hold.json`，現有檔案使它直接回傳空清單，連 GitHub 都不查。遠端 repo 已封存、無登記 runner，也沒有觀察到未完成的 run。即使解封，只有在 P2 擋檔解除、有帶 `self-hosted,jcv-ci-1,p2` 的合格排隊 job，且主控制器也通過前置檢查時，才會進到同一個 VM start 分支。 |
| P3／P4 lane 與舊 P4 喚醒程式 | 兩個現役 lane 及舊 `p4-wake.py` 保留入口，但 `guarded_demand` 直接回空，P3／P4 排隊對舊 VM 不構成需求。相同的 `jcv-ci-1` 標籤已掛在各自在線的開發機 runner 上。 |
| 人工啟動 `.service`、直接跑 `wake.py`、`--register` 或 witness 檔 | 人工啟動 service 或直接跑腳本仍能走同一條路。傳 `--register`，或有有效期限且距當下最多兩小時的 `witness-until.json` 時，可略過排隊條件。本輪檔案不存在，也沒找到其他排程呼叫這些入口。 |
| 其他本機 timer、P1 維運、GitHub 與備份 | 查了開發機載入的 system/user timer、反向 unit 依賴、現行 unit/cron 定義、P1/OPS/P2/P3/P4/RS workflow 樹及相關維運程式。未找到第二個現役 start 呼叫者。`jcv-gcloud-reauth.timer` 只偵測登入。`jcv-capacity-retry.timer` 處理模型容量失敗。`jcv-post-boot-check.service` 會讀取舊 timer 狀態，APP-26 換型腳本的開機目標是 `jcv-code-dev`。歷史安裝候選與備份未發現現役排程引用。 |
| GCP Console、CLI/API、其他主機或雲端排程 | 其他具權限的身分仍可透過 GCP 啟動 VM。本次無法讀到即時 resource policies 或雲端 start 稽核，因此無法確認遠端是否另有排程，也無法保證其他身分不能啟動。 |

## 待核准命令

由 Assistant 在 `jcv-code-dev` 上，以該 user systemd 的原使用者，從已合入且經審查的 jcv-ops checkout 執行。一行一段。

```bash
./ci-control/ops30-disable-ci-wake.sh --check
./ci-control/ops30-disable-ci-wake.sh --apply --yes
./ci-control/ops30-disable-ci-wake.sh --rollback
```

- `--check` 唯讀，末行是 `CHECK_OK`。
- `--apply --yes` 先保存 timer 的檔案與啟用、活躍狀態，再停 timer 和可能正在跑的該次 service，解除開機啟用，將原位置 mask，也就是以指向 `/dev/null` 的連結讓 systemd 拒絕啟動這個 timer。備份放在同一個 systemd 設定目錄下的 `ops30-ci-wake-backup`，位於 unit 搜尋目錄之外。讀回持久 mask 和停止狀態後，末行是 `APPLY_OK timer=masked:inactive`。缺 `--yes` 時立即拒絕。已發出或已被雲端接受的 start 不能靠停止本機 service 撤回。
- `--rollback` 還原 timer 原檔及原本的 enabled/active 設定。依這次讀回，預期末行是 `ROLLBACK_OK timer=enabled:active`，重跑會加上 `snapshot=absent`。回復 active 有可能立刻喚醒輪詢，因此也要取得本人同意。保留 service 的定義，先前中斷的單次 invocation 不會續跑。操作若中途失敗，保留備份及錯誤供重試。文件若被外部改過，應先讀回再處理。
- 核准停用後，外層先代跑共享環境核對，再操作並做唯讀讀回。沙箱內略過的核對命令是 `python3 /home/chenkuichen/.config/jcv-development/shared-context.py check`。停用讀回以 `--check` 的 `masked/inactive` 與無下一次觸發為準。有獨立的重開核准時，再讀回相同狀態和 journal。

### CI 與開機自檢

GitHub 即時查詢顯示 P1、P3、P4 和 OPS 的 `CI_HOSTED_AVAILABLE=false`。P1 兩個開發機 runner 在線，使用 `jcv-code-dev-ci`。P3 與 P4 的開發機 runner 也在線，分別保留各自的舊相容標籤。OPS 用 `jcv-code-dev-ci`。RS 的遠端 `main` 工作流程直接用 `ubuntu-latest`，雖然 repo 變數也是 `false`。停舊喚醒 timer 不會改這些路由或 runner。舊 P1 ref 如果只要舊標籤，仍會缺 runner。MacBook Pro 是本人指定的後續 CI 主機，本票未驗證登記或工作結果。

開發機現有 `jcv-post-boot-check.service` 會把 `jcv-ci-wake.timer` 列為應啟用且活躍的項目，而 APP-26 快照檔仍存在。若目前這套自檢在下次開機執行，預期的 mask 會使報告記下 `recoveryStatus=FAIL`，觸發「APP-26 開機自檢失敗」告警，並讓自檢退出 1。自檢會寫報告，但只讀 timer 狀態。外層應將這項預期差異交給 APP-26／遷移主責處理。

### 選配 IAM 第二道阻擋

另案經本人核准後，可對喚醒使用者加入只作用在舊 CI VM 的 IAM Deny。用一個只綁在 instance ID `955611109486997079` 的專用標籤作為條件。動手前先透過唯讀權限排查確認權限來源，並核對該標籤只作用在目標 VM，沒有從專案層繼承、也不會影響 staging。不要直接拔掉共用個人帳號的專案角色。

```bash
gcloud policy-intelligence troubleshoot-policy iam \
  //compute.googleapis.com/projects/jcv-code-dev-20261005/zones/asia-east1-b/instances/jcv-ci-1 \
  --project=jcv-code-dev-20261005 \
  --principal-email=joyce.lee@cctech-support.com --permission=compute.instances.start
```

由另案 IAM 管理員將已核對的 tag key/value ID 填入下列 `ops30-ci-wake-deny.json`，並以已核准身分執行。建立後重跑上述權限排查，另對 staging 的等效查詢核對結果；不必送 VM start 來驗證。

```json
{
  "displayName": "OPS-30 obsolete CI VM start",
  "rules": [{
    "denyRule": {
      "deniedPrincipals": ["principal://goog/subject/joyce.lee@cctech-support.com"],
      "deniedPermissions": ["compute.googleapis.com/instances.start"],
      "denialCondition": {
        "title": "Only the retired CI VM tag",
        "expression": "resource.matchTagId('tagKeys/REPLACE_KEY_ID', 'tagValues/REPLACE_VALUE_ID')"
      }
    }
  }]
}
```

```bash
gcloud iam policies create ops30-ci-wake-deny \
  --attachment-point=cloudresourcemanager.googleapis.com/projects/jcv-code-dev-20261005 \
  --kind=denypolicies --policy-file=ops30-ci-wake-deny.json
gcloud iam policies delete ops30-ci-wake-deny \
  --attachment-point=cloudresourcemanager.googleapis.com/projects/jcv-code-dev-20261005 \
  --kind=denypolicies
```

刪除命令僅用於撤回上述新建的 policy。參考 [Google IAM Deny 操作](https://docs.cloud.google.com/iam/docs/deny-access)、[支援的拒絕權限](https://docs.cloud.google.com/iam/docs/deny-permissions-support)、[權限排查命令](https://docs.cloud.google.com/sdk/gcloud/reference/policy-intelligence/troubleshoot-policy/iam)。
