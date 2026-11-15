# IMAP ledger 正式部署收據

## 2026-11-15 15:53 Asia/Taipei：核對 Assistant 外層正式機唯讀收據

本 worker 直接讀取 Assistant（t2d）外層代跑留下的 `.tmp/ops11-native/20261115T074338Z-31ed98fd/`，未重新連正式機。`transport.json` 記錄 `sshExitCode=0`、target IP `34.80.207.76`、本機 identity 為 `jcv-code-dev`／`serious-courage-498515-g0`；stdout SHA256 為 `6fc2eb12f56db094ed3ce92182566abef66e47b712133dad579dbd00708d14c8`，與 transport receipt 一致。stdout timestamp `2026-11-15T07:43:40.284942+00:00`（台北 15:43:40）；目錄名稱 timestamp 為 `20261115T074338Z`。

核對到的部署前現況：

- guest metadata 是 `jcv-dev`／`jcv-dev-joyce-20260605`／instance `6713727124463636319`；program current 是 `/opt/jcv-imap/releases/7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291`，manifest SHA256 `dd9852f1713cc4f44499971af98c3a7e0fd3b74e303829bb2c12cc083a033a78`，1,366 項、0 mismatch，source `7322426749e678205681b244a00ddad599c0d286`。
- wrapper `/opt/jcv-imap/bin/run-production.sh` SHA256 `468947ede9902894537b2d50e0b78031f6f4cb97282ecf4cf6ae8a9d72def17f`；執行 `run-live.mjs` 時已帶 `--scheduled --run-date "$imap_run_date" --root "$IMAP_DATA_ROOT" --judgment-bundle-id "$imap_judgment_id"`，但目前沒有 ledger root 參數。
- `jcv-imap` 是 uid/gid 998，資料根 `/var/lib/jcv-imap` 為 owner `jcv-imap:jcv-imap`、0700；site `/srv/jcv-imap/site` 為 `jcv-imap:www-data`、2750，current 指向 `releases/20261030-2000-df56be70`。預測帳本與 `runs/ledger-failures` 均不存在。
- 正式主流程 timeout 30min，service `User/Group=jcv-imap`、`PrivateNetwork=no`，現有 drop-in 為 `30-imap-r026-timeout.conf`。`jcv-imap.timer` active/enabled；下一次 Mon 2026-11-16 15:10 Asia/Taipei，符合避開主流程時段。watchdog timer active。`jcv-imap-ledger.service` 與 `.timer` 均 `LoadState=not-found`。
- `/opt/jcv-imap`、`/var/lib/jcv-imap`、`/srv/jcv-imap/site` 所在 filesystem 實測 total 103,865,303,040 bytes、used 54,879,535,104 bytes、free 48,968,990,720 bytes（約 45.6 GiB）。沒有 IMAP path 的 kernel lock；`.writer` 不存在；`raw/*.json.gz` 364 個。
- `/var/lib/jcv-imap/runs/latest.json` SHA256 `d1c2401fc5d98c547e0b0d134c8a6894c88c8e62f48a3bd2774d8d80ac34a7b2`，讀回 `status=STOP`、`reasonCode=G-DATA-03`、runDate `2026-11-14`、scope `full`。這是部署前既存狀態，只記錄、不在本任務修復。
- service 最近一次 start 為 Sat 2026-11-14 10:00 Asia/Taipei，exit status 2；這是週六主流程執行，不能視作帳本驗收。

Assistant 外層表示以上輸出來自已核准唯讀 probe。原始 `transport.json`、`stdout.txt`、`stderr.txt`、`probe.py` 保存在任務 `.tmp/ops11-native/`，不提交 Git。正式機尚未變更，正式回復點尚未保存；在製作/送出任何候選封包或變更前，仍需依交接單再保存現場 current、wrapper、unit/drop-in 與非秘密設定的完整原件及 SHA。

## 2026-11-14 21:29 Asia/Taipei：採用 Assistant 外層代跑 IP，取消舊補查

本 worker 於 21:29 收到並記錄 Assistant（t2d）的外層唯讀代跑結果；代跑命令如下，精確起訖時間未提供，21:29 是本 worker 接收後記錄的時間：

```sh
gcloud compute instances describe jcv-dev --zone asia-east1-b --project jcv-dev-joyce-20260605 --account joyce.lee@cctech-support.com
```

| 欄位 | Assistant 外層代跑讀回 |
| --- | --- |
| status | `RUNNING` |
| 外部 IP | `34.80.207.76` |
| 內部 IP | `10.140.0.2` |

以上 IP 與已讀共用環境頁一致；明確標為 Assistant 外層代跑，不冒稱本 worker 親跑。依 Assistant 指示，本 worker 已取消仍掛著的 IP 補查等待，工具讀回 `Script terminated`，不再為這項重送核准。下一步沿既有 O1 SSH 入口核對 guest metadata 與 IMAP 現場；尚未執行正式變更。

本機已備妥但尚未執行的唯讀腳本 SHA256：`ops11-native-preflight.py` 為 `83fac7e9434bc203a77f1343c2eac954fa5e7385dc4b21b7731b50d7063a362b`；`ops11-read-native.py` 為 `cabf634e7f92053d30c0389a40f265e1c9343cd46681e9f489c97164abb6cbbb`。兩者只在本任務 `.tmp/`，輸出收據也留在該處，不列入提交。

## 2026-11-14 21:02 Asia/Taipei：雲端 VM 識別已讀回，補查 IP 待核准

前節的工具核准已生效，`gcloud compute instances describe` 完成並讀回 exit 0；stdout 如下：

```json
{
  "id": "6713727124463636319",
  "name": "jcv-dev",
  "status": "RUNNING",
  "zone": "https://www.googleapis.com/compute/v1/projects/jcv-dev-joyce-20260605/zones/asia-east1-b"
}
```

名稱、project、zone 與 instance ID 符合既有 O1 目標。前一筆欄位指定沒有帶出網路介面的 IP，因此已修正為下列唯讀補查，待工具核准後再取得結果：

```sh
gcloud compute instances describe jcv-dev --account=joyce.lee@cctech-support.com --project=jcv-dev-joyce-20260605 --zone=asia-east1-b --format='json(name,id,status,zone,networkInterfaces)'
```

此節只證明雲端 API 的 VM 識別，尚未讀回 guest metadata 或 IMAP 現場。前節詢問核准卡是否送達的停點，已由第一筆查詢實際執行解除；共用環境 PASS 仍是 Assistant 外層代跑。正式機未修改，回復點、首日報告與 `du` 仍未產生。

## 2026-11-14 20:32 Asia/Taipei：第二步雲端唯讀查詢仍待工具核准

本回合已送出下列沙盒外唯讀查詢，截止 20:32 尚未取得 stdout、exit code 或執行完成收據；工具仍回報等待中。未把「已送出」當成正式機身分已驗證，也未進行 SSH 或任何正式機修改。

```sh
gcloud compute instances describe jcv-dev --account=joyce.lee@cctech-support.com --project=jcv-dev-joyce-20260605 --zone=asia-east1-b --format='json(name,id,status,zone,networkInterfaces.networkIP,networkInterfaces.accessConfigs.natIP)'
```

- 本 worker 已將 Assistant 外層代跑 PASS 提交為 `a0cb80f`，不再重跑或為 `check` 提權。先前被中斷的等待已不存在，沒有把它當成親跑 PASS。
- `git -C /home/chenkuichen/app/jcv-courses rev-parse HEAD` 本次讀回 `e1f016b2eb1a3e830e5443cdd2edcf2604825849`；`git diff --stat 4330349 HEAD` 只列每日收件／讀回工具及其文件、測試共七檔，沒有改原有主流程。部署來源仍以本任務核准的 `4330349` 為準，尚未產生候選包。
- 已依任務規則回報核准等待異常；`herdr-task feedback` 讀回 `Already filed: https://github.com/eliasstravik/shepherdr/issues/1014. Nothing to do. Carry on.`，未自行新增 issue。
- Herdr 狀態已更新為「需確認正式機查詢核准卡是否送達」，並以問題卡詢問是否看得到這筆核准。尚未收到答覆。
- 正式機回復點仍未建立，因為沒有收到第二步的現場讀回；沒有需要回退的正式變更。首日報告、事件匯出與正式 `du` 均尚未產生，任務未 ready。

## 2026-11-14 20:03 Asia/Taipei：採用 Assistant 外層代跑 PASS，續做唯讀核對

Assistant（t2d）於本任務對話回報：先前沙盒外 `check` 等待超過三十分鐘且沒有背景程序，已由外層直接執行 `python3 /home/chenkuichen/.config/jcv-development/shared-context.py check`，原樣結果如下：

```json
{"status":"PASS","revision":135,"stateSha256":"6587a1ba15f9d6e03c10341bbecc0abdab1bfa3c943eafb14d5ade8652aacb89"}
```

此筆明確是 **Assistant 外層代跑收據**，不是本 worker 親跑的 PASS；代跑的精確時間未提供。本人再由 Assistant 確認繼續原核准部署，並指定不再為 `check` 提權。20:03 本 worker 重新讀取的共用環境頁仍列 revision 135 與同一 state SHA256，據此續做第二步；正式 live metadata 仍須另行讀回。

前一個續做回合在送出 Herdr status 時等待一小時，由 Assistant 中斷；Assistant 回報沒有指令或核准程序在跑。本 worker 此刻 `git status --short --branch` 讀回 `## task/11-task`，沒有未提交變動；未把中斷中的命令當成已執行，也尚未連正式機。

## 2026-11-14 17:16 Asia/Taipei：前置檢查等待執行核准

本窗口尚未連正式機、部署或啟用帳本；首日報告位置尚未產生。停在交接單第一步，沒有把未完成的環境檢查當成 PASS。

### 本機指令與讀回

| 指令 | 本次讀回 |
| --- | --- |
| `pwd -P` | `/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task` |
| `hostname` | `jcv-code-dev.asia-east1-b.c.serious-courage-498515-g0.internal`；僅本機 hostname，未以 live metadata 驗身分 |
| `git status --short --branch` | `## task/11-task`；tracked 工作樹原本乾淨 |
| `git rev-parse HEAD main` | 兩者均為 `34b8cae096ff52e635956c33ce54dfd0fe397bbb`（本窗口開始時） |
| `python3 /home/chenkuichen/.config/jcv-development/shared-context.py check` | 沙盒內 exit 3：`shared-context: fail-closed: [Errno 30] Read-only file system: '/home/chenkuichen/.config/jcv-development/.shared-context.lock'` |
| 同一個 `check`，以 `sandbox_permissions=require_escalated` 重跑 | 已送出工具執行核准，截止本節時間尚無執行結果；不得標 PASS |
| `git -C /home/chenkuichen/app/jcv-courses log -5 --oneline` | 來源 HEAD `4330349`，含 JC-44 `01b424c`、JC-45 `acb4ef1`、JC-47 `1fa36f3` 的合併紀錄 |
| `git -C /home/chenkuichen/app/jcv-courses merge-base --is-ancestor <來源 commit> 4330349` | 上述三個來源 commit 逐一 exit 0 |
| `python3 -B scripts/check.py` | exit 0，`jcv-ops checks PASS`；離線隔離測試，不是正式帳本驗收 |

已讀取共用環境頁 revision 135；它列正式目標 `jcv-dev`／`jcv-dev-joyce-20260605`。本次 check 尚未通過，故這些頁面欄位不是本窗口 live metadata 證據，也未據此執行 VM 操作。

### 本機來源 SHA256

| 檔案（相對 `jcv-courses`） | SHA256 |
| --- | --- |
| `migration/p4-release-readiness.md` | `8d692181d5905f46669ff3fac45f74df843e92644decf0eda1c4f5939aa5d2fa` |
| `lecture/新手投資講座/industry-map/ledger/config.json` | `918e1511eab30d4c841c79969de6aa646a9722359d14e6426e6812646ff2c12e` |
| `lecture/新手投資講座/industry-map/ledger/measurement-approval.json` | `bec4fd526d5677a2cbea92ba9b2f10806d1c836efb7d05a8419eda1aa38c4473` |

### 回復點與回退

- 正式機回復點尚未建立，因為本窗口尚未通過第一步，沒有連線或修改正式機。
- 沒有需要還原的正式 wrapper、unit、program 或資料；本窗口未執行任何回退命令，也未更動共用環境頁。
- 續做入口：取得必要工具執行結果並確認 `shared-context.py check` PASS 後，依原交接單第二步原生讀回現場、確認排程空檔；不以本機 hostname 或歷史正式收據代替。

### 尚未執行／未證明

正式 host／project 的 live metadata、program manifest／逐檔 SHA、wrapper／UID／group、資料與 site 指向、timer／timeout／空間／writer、正式回復點、候選／撤線封包、ledger unit／旁路／每日事件匯出、首日報告與 `du`、FinMind 零增量、下一次自然 publisher、GitHub 事件備份讀回、同 head 獨立 review、proof 與 ready，均未完成。
