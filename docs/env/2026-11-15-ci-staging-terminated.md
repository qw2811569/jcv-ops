# OPS-15：CI 與測試機停機資料更新收據

AI_CONTEXT 新候選為 revision 139，現役仍為 136；候選 render／check 已通過，尚未證明新版本兩端一致。
本人不用操作 VM；P1 的 CI_HOSTED_AVAILABLE 名稱已存在，本輪未讀值或設定變數；現役 refresh 交 t2d 讀過候選後決定代跑。

## 本輪執行邊界與來源

- 工作樹 `/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-15-ci`，分支 `task/15-ci`，基底 `6d820abf78b15130beedb08da2d0ccc699d40215`。
- 2026-11-15 讀取現役 `shared-context.py`、`state.json`、`CI_ACCEPTANCE.md`、`autosync/shared-context-autosync-report.md`；未修改現役 profile。
- 主機名稱讀回 `jcv-code-dev.asia-east1-b.c.serious-courage-498515-g0.internal`；本輪未透過 metadata 重驗主機身分，不用它授權雲端資源操作。
- 開工頁面 revision 136，state SHA256 `28704946120cef55250b49e6f0af47a219a2ef69b6b8ae01691b5a44bb43f7b5`。CI 列仍是 RUNNING；測試列已是 TERMINATED，但缺本次停機時間。
- `/home/chenkuichen/app/PLAN.md` 的 2026-11-14 15:05 本人裁示：帳單 `01C88D-763F59-546A80` 不付款，額度用完後本人親設 P1 `CI_HOSTED_AVAILABLE=true`；project 停用約 30 天後磁碟可能被刪。這是政策與保留提醒的依據，不是 Google 文件驗證或本輪實測，也不是 project 已停用／磁碟確切刪除期限的證據。
- brief 所附 22:58 外層查詢為任務來源；下表不把它當成本輪收集腳本的輸出。

## 唯讀收集命令與本輪原件

2026-11-16 t2d 最新回報已代跑收集成功，取代先前「等本人收集」的安排；之後雲端唯讀與開發機外層 check 直接交 t2d。本次不需再收集或要求本人重跑。

原件 `.tmp/ops15/collection-native.json`，worker 核 SHA256 `098c07e5b7ebf05414726bec9f18346c1170d39b129a5bd2a283d8d816c9b4b2`、mode 0600。收集起訖為 2026-11-16 01:04:50.326077～01:04:58.656712 +0800；原件 UTC 為 2026-11-15T17:04:50.326077+00:00～17:04:58.656712+00:00，各查詢 exit 0。

| 項目 | 本輪原生讀回 |
| --- | --- |
| jcv-ci-1 | TERMINATED；lastStopTimestamp `2026-11-14T14:20:44.352-08:00`，台北 2026-11-15 06:20:44.352；instance 955611109486997079；t2d-standard-8 |
| jcv-staging | TERMINATED；lastStopTimestamp `2026-11-12T03:13:47.229-08:00`，台北 2026-11-12 19:13:47.229；instance 3948745368206475401；e2-standard-4 |
| disks | CI 100 GB／測試 150 GB，均為 pd-balanced、READY，仍連結原 VM |
| addresses | 只有 jcv-staging-static-ip：35.206.209.228、IN_USE；未證明 CI 的歷史 IP 目前可用，候選明寫沿用歷史值 |
| billing | billingEnabled=true；billingAccounts/01C88D-763F59-546A80 |
| P1 variable 名稱 | CI_HOSTED_AVAILABLE、JCV_CANARY_CHARTER_PATH、JCV_CANARY_PROTECTED_PIDS；沒有讀取值 |

brief 的「P1 尚未設」是先前快照；本輪名稱已出現，所以候選寫「名稱已存在，未驗證值、尚未證明 hosted 生效」，不把名稱存在推成值為 true。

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

同一 cwd 的以下兩項檢查已由 t2d 在沙箱外代跑完成，不需重跑：

```bash
python3 -B /home/chenkuichen/.config/jcv-development/shared-context.py check
python3 -B scripts/check.py
```

第一項會讀現役 state、產生頁與其 hash 綁定收據，並使用既有 `.shared-context.lock`；不執行 refresh。第二項為專案隔離 fixture／語法檢查，不啟動現役維運入口。t2d 回報兩項 exit 0；worker 已讀回下列 log，並保留沙箱原始失敗，不把外層檢查冒稱 worker 親跑。

| t2d 外層收據 | log SHA256 | worker 讀回結果 |
| --- | --- | --- |
| `.tmp/ops15/outer-shared-context-check.log` | `839c331b72f8b06495559b934bf6854c68ab767d1f37fb16dbdc89e068fa4d8f` | PASS revision 136，state SHA 與開工 baseline 完全相同 |
| `.tmp/ops15/outer-project-check.log` | `f308979cfb2ea80e67422c2aaaacacaec821a27e8454125e814b4d74ab62b424` | 全套執行至末尾 `jcv-ops checks PASS`；末組 autosync 13 tests OK，非全專案只有 13 tests |

執行時間以 t2d 回報為準，未提供精確起訖時間；log mtime 分別為 2026-11-16 00:58:25 與 00:58:47 +0800，僅為檔案時間，不冒充執行時間。這兩項 PASS 屬更新前 revision 136；新 revision 的開發 check 與正式 autosync 仍須另外驗收。

## 更新入口與候選驗證

正規入口已由現役程式碼確認：

1. `refresh --receipt`：更新核心三機中測試機的狀態及 purpose；收據沿用其他欄位與歷史快照時間，不重播或假稱其他機器已重新查驗。
2. `refresh-ci --receipt`：要求 `scope=CI_VM_NATIVE_SNAPSHOT`、`status=PASS`、`vm`、`acceptance`、帶時區的 `checkedAt`、非空 `nativeEvidence` 絕對路徑與 SHA。只更新 CI 狀態、停機時間、路由限制和政策提醒，原驗收仍屬歷史。
3. `refresh-layout --receipt`：要求 `scope=SHARED_CONTEXT_LAYOUT_NATIVE`、精確 baseline revision／state SHA、CI receipt、previousPage 及 vmSummaries；只更新 CI／測試摘要，保留其他摘要。

已準備 `.tmp/ops15/prepare-candidate.py`，收到真實收據後由 worker 在本機執行：

```bash
python3 -B .tmp/ops15/prepare-candidate.py --collection .tmp/ops15/collection-native.json --output .tmp/ops15/candidate-v2
```

此命令只在全新候選目錄建立 core 檔案、非秘密 receipt 與 log，依序跑 check、上述三種 refresh、render、check，並限制 state 差異。所有 reference 保持絕對路徑及 SHA；現役 state 若已前進就停止，不能覆蓋其他 owner。預設不寫現役 profile，不呼叫雲端 CLI。

本機候選已完整通過 check → refresh → refresh-ci → refresh-layout → render → check：revision 136 → 137 → 138 → 139，候選最終 state SHA256 `cafdecdea6d80b17f8eac1dc6a11ab078d00a0225894a1ddaa0007ba2d1da346`。這個 SHA 綁定工作樹 evidence 路徑；現役改用穩定路徑後 SHA 會不同，不能拿此值當正式端驗收。

同一 `.tmp/ops15/verify-snapshot.py --state <state.json>` 核對修前現役 136 exit 1（CI RUNNING 與 native TERMINATED 不符、兩列缺停機時間及 CI 路由／政策），修後 candidate-v2 139 exit 0／PASS；輸出保留 before-snapshot-verification.json、after-candidate-verification.json。worker 另比較其他 VM、repo、billing／projects、主快照時間、主 acceptance、P3／P4 與 historical witnesses，皆不變。以既有 autosync dependency 讀取器核對 74 條來源的 hash 與 nonsecret 檢查通過；不是正式 bundle／同步證據。

完整外層交接在 `.tmp/ops15/t2d-refresh-handoff.md`；t2d 讀過候選與腳本後決定代跑，worker 不執行：

```bash
python3 -B .tmp/ops15/apply-profile.py --apply
python3 -B /home/chenkuichen/.config/jcv-development/shared-context.py check
```

第一項固定核對 baseline 136／state SHA、renderer SHA、collection SHA，任一漂移即停。新增穩定 evidence `/home/chenkuichen/.config/jcv-development/evidence/ops15-ci-staging-20261116-098c07e5b7eb/`，在 `.tmp/ops15/stable-candidate/` 重做候選，再沿現役原 main 的 refresh／refresh-ci／refresh-layout／check 更新五個 profile core 檔。整組持原 shared-context.lock，內層只重用已持有的同一把鎖以免 deadlock，產生器原檔不變；各步 revision／SHA 必須等於穩定路徑候選。結果寫 `.tmp/ops15/profile-apply-result.json`（0600）；已存在的 evidence／候選／收據拒絕覆寫，失敗停住不回退。

腳本沒有雲端、operator、timer 或服務呼叫。不能讓現役 state 引用工作樹 `.tmp`。第二項另留原生 CLI check；正式端只等待既有 autosync，不手動連線、不強制同步、失敗不回退，最後核相同 revision／SHA 及 WARNING 解除。

## 驗證紀錄

| 項目 | 本輪結果 |
| --- | --- |
| 開工現役 check | exit 3：`Read-only file system`，不能建立 `.shared-context.lock`；未提權重試，未宣稱 PASS |
| t2d 外層現役 check | exit 0／PASS，revision 136，state SHA 與 baseline 相同；worker 已讀回原 log |
| 現有 autosync 狀態 | 讀到 2026-11-14 21:03:51 +0800 PASS，revision 136，正式 `cliCheck` 與開工 state SHA 相同；這是更新前歷史收據 |
| Collector AST／命令範圍與拒絕覆寫檢查 | PASS；五個命令皆為指定讀取；測試未呼叫任何雲端命令 |
| 候選產生器／外層 helper AST | PASS；本機 candidate-v2 六步均 PASS，現役 refresh 尚未執行 |
| worker `python3 -B scripts/check.py` | exit 1；語法檢查 PASS（Python 40、shell 6、mjs 5），第一個 Node suite 未通過，後續 suite 未由此命令執行 |
| 直接跑該 Node suite 診斷 | 5 PASS／1 失敗，關鍵錯誤 `spawnSync .../bin/node EPERM`；原始失敗保留，沒有修改測試 |
| t2d 外層 `python3 -B scripts/check.py` | exit 0，全套 `jcv-ops checks PASS`；原失敗 Node suite 6 PASS，後續 suite 均執行完成 |
| `python3 -B shared-context/shared-context.test.py` | 21 tests PASS，為隔離測試，不是現役環境驗收 |
| `git diff --check` | PASS（交接前） |
| 本輪 native receipt SHA／起訖時間 | 已核對原件，詳上方 SHA 與收集時間 |
| 新 revision／開發 check／正式 autosync | 尚未執行；不能以 revision 136 的舊 PASS 代替 |

先前 tell-assistant 工具等待未返回，已中止等待並用 Herdr feedback 記錄。現已收到 t2d 兩項檢查及 native collection，以最新回覆為準；後續外層指令交接保留在 task 工作樹與對話，不發雲端核准卡。

## 尚未證明

- 現役套用；本輪 native collection 與候選已完成，不等於現役 refresh。
- 現役 refresh 後開發端 check，以及正式 autosync 後相同 revision／state SHA、WARNING 解除。
- 最終秘密掃描與 Herdr reviewer；專案全套已有 t2d 外層 PASS，尚未 ready。
- P1 hosted 生效；本任務不設定變數，也不啟動 CI。
- 抵免餘額、停機根因、project 停用時間、磁碟刪除期限；不把本人政策當成 native 量測。

Proof `ci-proof-8525` v2 已發布（候選階段），內含本輪 native 擷取、同程式修前失敗／候選通過及真實 check 輸出，附 Not proven。已用本任務 browser 在 390×844 與 1280×800 實開預覽並截圖／看圖；手機先列停機摘要，長輸出改為可展開段落。現役套用完成後須更新同一 artifact，不能把候選 v2 當作新版本兩端一致的證據。
