# OPS-15：CI 與測試機停機資料更新收據

AI_CONTEXT 目前仍是 revision 136；本輪尚未 refresh，尚未證明新版本兩端一致。
本人尚不用操作 VM；下一步由 Assistant t2d 代跑唯讀收集與開發端 check，P1 變數仍依本人裁示親設，本任務不設定。

## 本輪執行邊界與來源

- 工作樹 `/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-15-ci`，分支 `task/15-ci`，基底 `6d820abf78b15130beedb08da2d0ccc699d40215`。
- 2026-11-15 讀取現役 `shared-context.py`、`state.json`、`CI_ACCEPTANCE.md`、`autosync/shared-context-autosync-report.md`；未修改現役 profile。
- 主機名稱讀回 `jcv-code-dev.asia-east1-b.c.serious-courage-498515-g0.internal`；本輪未透過 metadata 重驗主機身分，不用它授權雲端資源操作。
- 開工頁面 revision 136，state SHA256 `28704946120cef55250b49e6f0af47a219a2ef69b6b8ae01691b5a44bb43f7b5`。CI 列仍是 RUNNING；測試列已是 TERMINATED，但缺本次停機時間。
- `/home/chenkuichen/app/PLAN.md` 的 2026-11-14 15:05 本人裁示：帳單 `01C88D-763F59-546A80` 不付款，額度用完後本人親設 P1 `CI_HOSTED_AVAILABLE=true`；project 停用約 30 天後磁碟可能被刪。這是政策與保留提醒的依據，不是 Google 文件驗證或本輪實測，也不是 project 已停用／磁碟確切刪除期限的證據。
- brief 所附 22:58 外層查詢為任務來源；下表不把它當成本輪收集腳本的輸出。

## 給 Assistant t2d 的唯讀收集命令

cwd：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-15-ci`。

```bash
python3 -B .tmp/ops15/collect-readonly.py --output .tmp/ops15/collection-native.json
```

腳本固定執行以下五個查詢；只列指定欄位，不開啟憑證檔、不輸出完整 CLI 錯誤內容。gcloud 可能依自身慣例寫入原有本機 log；腳本只建立本工作樹內的新收據，不寫共用 state。

```bash
gcloud --account joyce.lee@cctech-support.com --project jcv-code-dev-20261005 --quiet compute instances list --format='json(name,id,status,lastStopTimestamp,machineType,zone,disks.source,networkInterfaces.network,networkInterfaces.networkIP,networkInterfaces.accessConfigs.natIP)'
gcloud --account joyce.lee@cctech-support.com --project jcv-code-dev-20261005 --quiet compute disks list --format='json(name,sizeGb,type,status,zone,users)'
gcloud --account joyce.lee@cctech-support.com --project jcv-code-dev-20261005 --quiet compute addresses list --format='json(name,address,status,addressType,region,users)'
gcloud --account joyce.lee@cctech-support.com --project jcv-code-dev-20261005 --quiet billing projects describe jcv-code-dev-20261005 --format='json(projectId,billingEnabled,billingAccountName)'
gh variable list --repo qw2811569/portfolio-dashboard --json name --jq '.[].name'
```

讀取 instances 的狀態、停機時間、機型與識別；disks 的狀態、容量、類型與連結；addresses 的保留位址與狀態；project 的 billing 狀態；P1 repo variable **名稱**。不讀取 variable 值；名稱不存在可以證明尚未設該名稱，名稱存在則不能推定值為 true。

輸出 `.tmp/ops15/collection-native.json`，權限 0600，拒絕覆寫；記錄各查詢 argv、起訖時間、退出碼與選定資料。任一命令失敗不產生半份收據。沒有 start／stop／snapshot／刪除／帳單或變數寫入命令。

腳本 SHA256：`38d9475b02308336bd43650ba627e13171560b642c5f00b63b8f26b5c4fdd859`。腳本及原始收據依 brief 留在 `.tmp/ops15/`，不提交。

同一 cwd 請另代跑：

```bash
python3 -B /home/chenkuichen/.config/jcv-development/shared-context.py check
python3 -B scripts/check.py
```

第一項會讀現役 state、產生頁與其 hash 綁定收據，並使用既有 `.shared-context.lock`；不執行 refresh。第二項為專案隔離 fixture／語法檢查，不啟動現役維運入口。請回傳真實退出碼與摘要；worker 不為此送核准卡或提權重試。

## 更新入口與候選驗證

正規入口已由現役程式碼確認：

1. `refresh --receipt`：更新核心三機中測試機的狀態及 purpose；收據沿用其他欄位與歷史快照時間，不重播或假稱其他機器已重新查驗。
2. `refresh-ci --receipt`：要求 `scope=CI_VM_NATIVE_SNAPSHOT`、`status=PASS`、`vm`、`acceptance`、帶時區的 `checkedAt`、非空 `nativeEvidence` 絕對路徑與 SHA。只更新 CI 狀態、停機時間、路由限制和政策提醒，原驗收仍屬歷史。
3. `refresh-layout --receipt`：要求 `scope=SHARED_CONTEXT_LAYOUT_NATIVE`、精確 baseline revision／state SHA、CI receipt、previousPage 及 vmSummaries；只更新 CI／測試摘要，保留其他摘要。

已準備 `.tmp/ops15/prepare-candidate.py`，收到真實收據後由 worker 在本機執行：

```bash
python3 -B .tmp/ops15/prepare-candidate.py --collection .tmp/ops15/collection-native.json --output .tmp/ops15/candidate
```

此命令只在全新候選目錄建立 core 檔案、非秘密 receipt 與 log，依序跑 check、上述三種 refresh、render、check，並限制 state 差異。所有 reference 保持絕對路徑及 SHA；現役 state 若已前進就停止，不能覆蓋其他 owner。預設不寫現役 profile，不呼叫雲端 CLI。

候選如通過，接著才交 Assistant 閱讀並決定現役 refresh；需要把非秘密收據放進穩定的 profile evidence，不能直接讓現役 state 引用此工作樹 `.tmp`。正式端只等待既有 autosync，不手動連線、不強制同步、失敗不回退。

## 驗證紀錄

| 項目 | 本輪結果 |
| --- | --- |
| 開工現役 check | exit 3：`Read-only file system`，不能建立 `.shared-context.lock`；未提權重試，未宣稱 PASS |
| 現有 autosync 狀態 | 讀到 2026-11-14 21:03:51 +0800 PASS，revision 136，正式 `cliCheck` 與開工 state SHA 相同；這是更新前歷史收據 |
| Collector AST／命令範圍與拒絕覆寫檢查 | PASS；五個命令皆為指定讀取；測試未呼叫任何雲端命令 |
| 候選產生器 AST | PASS；真 receipt 尚未到達，未執行候選 refresh |
| `python3 -B scripts/check.py` | exit 1；語法檢查 PASS（Python 40、shell 6、mjs 5），第一個 Node suite 未通過，後續 suite 未由此命令執行 |
| 直接跑該 Node suite 診斷 | 5 PASS／1 失敗，關鍵錯誤 `spawnSync .../bin/node EPERM`；屬沙箱限制，等待外層全套結果，不改測試 |
| `python3 -B shared-context/shared-context.test.py` | 21 tests PASS，為隔離測試，不是現役環境驗收 |
| `git diff --check` | PASS（交接前） |
| 本輪 native receipt SHA／起訖時間 | 待 Assistant 代跑，尚無原件 |
| 新 revision／開發 check／正式 autosync | 尚未執行；不能以 revision 136 的舊 PASS 代替 |

傳訊給 t2d 的工具等待未返回，已中止等待，不能確認送達；已用 Herdr feedback 記錄該問題。此頁保留完整命令供外層直接執行，不要求本人核准沙箱外雲端命令。

## 尚未證明

- 本輪 native 查詢、receipt SHA、新候選 state 與新 revision。
- 現役 refresh 後開發端 check，以及正式 autosync 後相同 revision／state SHA、WARNING 解除。
- 專案完整檢查通過、最終秘密掃描、Herdr reviewer 與 proof；尚未 ready。
- P1 hosted 生效；本任務不設定變數，也不啟動 CI。
- 抵免餘額、停機根因、project 停用時間、磁碟刪除期限；不把本人政策當成 native 量測。
