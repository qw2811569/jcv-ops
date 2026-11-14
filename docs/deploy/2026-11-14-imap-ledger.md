# IMAP ledger 正式部署收據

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
