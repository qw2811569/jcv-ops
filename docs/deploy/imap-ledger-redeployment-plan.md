# OPS-11 重部署計畫：C09 先、帳本後

本文件是 [既有部署收據](2026-11-14-imap-ledger.md) 的重部署增補，依本人及 Assistant 在本任務的最新裁示取代舊來源、順序與日期；原交接單的資料隔離、每日匯出、停止／回退與交件要求繼續適用。原生收據與實際執行仍記回該收據，不以計畫取代驗收。

## 現況與核准

11/16 12:17 已回復舊核准包 7ac2b616，四個帳本 units 已撤回，事件與回復點保留；帳本尚未啟用，首日報告未產生。本人 13:1x 已核准 C09 限定包先上、帳本改用新主線重建後上，兩者由 Assistant 直接執行；JC-53 監看可獨立部署，不開真 sender。

舊候選 51baaa55 與來源 4330349 全面停止重部署用途。它的 tar 沒有 pipeline/market-lineage.mjs，不能蓋掉 C09。舊套用工具已設 blockedReason，不會把舊草稿套進工作樹。現存控制來源只保留舊環境修復的歷史用途，不能照舊 stage／activate。

## 來源核對

已唯讀核對 P4 4c98f3a2defe9b652a281ae5484b23968e1825fa：包含 84eaa67 C09 與 dc18af9，run-live.mjs:102 的 ledgerRoot、:116 的 ledgerSidecar、:175 的 captureAdoption、:255 的 --ledger-root 皆在，原旁路接線可保留。

4c98f3a 的 daily.mjs:232 仍以 resolve(argv[1]) 與 import.meta.url 比對，沒有修好 current symlink 入口。dc18af9 是 readback 缺目錄／空 inventory 修正，不是 CLI 修正。P4 已開 JC-58 統一改 realpath 及補回歸；**包二帳本與包三監看必須等 JC-58 後的最終 commit／SHA**，不能再把 4c98f3a 當成已修入口的最終包。它只是新來源的祖先及功能核對基準。

來源證據在 .tmp/ops11-new-upstream-readback.json。4c98f3a 的參考檔案 SHA（不是封包 SHA）：

| 檔案 | SHA256 |
| --- | --- |
| pipeline/run-live.mjs | 60caecdb6e97847c9e5f44a238086eaca62fe710d8d8c06cdaf2f42c593cc66f |
| ledger/daily.mjs | 9719a13b21fd37b609fa988f1e7f6affe6da10bb9fac928e95eed1620b40cb1c |
| pipeline/market-lineage.mjs | ed25fd361294f1936d8a2786072419ff54d3f607a8d6afd3a71975cc16e24f5a |

## 同一個 current 的順序與回退

| 階段 | 切換前基底 | 切換目標 | 回退目標 | 回復點 |
| --- | --- | --- | --- | --- |
| 包一 C09 限定 | 7ac2b616（7322426 原包） | P4 提供的 C09 限定 SHA，待提供 | 7ac2b616 | C09 上線前重新保存 |
| 包二帳本 | 已部署並驗收的 C09 限定 SHA | JC-58 後主線帳本最終 SHA，待提供 | **C09 限定 SHA** | **C09 上線後、帳本安裝前重新保存** |

後者須建在前者之上；ledger 包需保留 C09 module 與五處接線，不能整檔覆回舊 4330349。兩個部署共用 deployment/run flock，但鎖只是互斥；每步還要驗實際 current、baseline SHA、回復點 previousBundleSha256 與 helper／核准清單，任一不同就停。不得猜 SHA、force、刪事件，或用 11/15 的舊回復點將帳本回退到 C09 之前。

包二若是主線完整 runtime closure，逐檔核對 P4 指定最終 commit 與 manifest，並重跑 C09 離線回歸，不能只憑「祖先包含 C09」就當作封包已保留它。JS dependencies／schema／calendar／fixture 的閉包與差異須在 P4 交接明列。

## C09 是否走 outer-operate

建議共用外層 SSH 傳輸、凍結清單、SHA 與收據格式，但分成明確的 c09／ledger profile；**C09 不呼叫現有會安裝帳本的 activate**。

| 動作 | c09 profile | ledger profile |
| --- | --- | --- |
| stage | 核限定 tar／manifest，對 7322426 原包僅允許 market-lineage 新檔與 run-live 五處接線；保存原包、登記 SHA。需要的 gate 只加精確路徑 | 以 C09 為 baseline，驗最終主線包與全部閉包，保留 C09 改動 |
| activate | 只切 program current 並留原生收據；不改 wrapper、units、drop-in 或資料根，不啟用帳本，不手動跑 publisher | 安裝隔離 units／相對入口／有限 timeout，加 --ledger-root 接線後切新 current |
| daily | 不提供此動作 | 手動派送與同次輪詢、讀報告／du／counter／新批次 |
| rollback | 回復 C09 前基底與其原件 | 回復 C09 包與帳本前原件，保留事件 |

C09 包不得含 ledgerSidecar／captureAdoption 等帳本啟動呼叫；這要對收到的實際 bytes／差異表驗，不能只信 profile 名。c09 模式不傳帳本 ASSETS，也不碰監看 sender。兩個 profile 都不動公開 route／地圖 payload，亦不 build、install 或 test 於正式機。

帳本候選、manifest、baseline 與 rollback SHA 待 JC-58 最終包後由凍結的 release plan 提供，沒有7ac2b616預設fallback；原帳本時間窗仍以指定日台北15:00截止的計畫為準。release_plan.py 及 release-plan.pending.json.in 是後續兩包相依的參數契約／待填範本，不是目前部署入口，未知欄位保留null，不當核准清單。

C09包已到件，其實作由獨立outer-c09.py／c09_control.py使用固定tar／manifest／原包pins，只有stage／activate／rollback；不載入帳本ASSETS。stage在程式／核准清單寫入前先產生全新回復點；activate／rollback再明確帶stage回傳的位置。C09只安裝並等自然排程，不跑imap-admin deploy-bundle、不手動rebuild，C11缺件仍可能正常STOP。stage／activate須顯式部署日期，該日台北18:15截止，避15:00–16:45及:04–:06／:34–:36；兩timer下次觸發均須至少三分鐘後、writers PID均0且雙鎖拿到。rollback沒有日期截止，仍須拿鎖且writers已停。這是Assistant要求18:30自然full前安裝的獨立窗口，不放寬舊帳本入口。

## 入口與測試

即使 JC-58 修 realpath，O1 仍保留 WorkingDirectory=/opt/jcv-imap/current＋相對 daily 入口，TimeoutStartSec=30min。原 User／Group／PrivateNetwork 與讀寫限制不放寬。新 integration test 必須使用最終候選對應 QA tree、manifest 與明確 source commit，不沿用 4330349 的 QA。

test_cli.py 備好兩項真 Node 測試：合併後 unit 命令從 current 工作目錄產生前日報告；JC-58 後 current 絕對入口也須產生報告。核檔名 SHA、0600、日期及 externalCalls=0。新版 stdout 可能多一個 sha256 欄位，需與持久事件 hash 核對，不誤把 stdout 與事件 bytes 要求完全相同。

目前純 Python 新參數、QA 綁定負件與 unit 設定共 11 項通過，既有回退相關 33 項通過。unit drop-in 已在開發工作樹改成相對入口與 30min；正式機仍是回退後無帳本 unit 的狀態。Node 兩項因包與 QA 尚未提供，尚未跑。這不是正式沙箱或主流程成功證明。收到包後另驗回退冪等、移除 units 後讀回、保留資料重用、新 acceptance 記錄及日期邊界；不刪既存 release／tar／事件來讓測試通過。

## watchdog 唯讀診斷

保存的原 wrapper 在 current 工作目錄以相對路徑呼叫 run-live，watchdog 則走 /opt/jcv-imap/bin/production-maintenance.mjs。因此 P4 上游 watchdog.mjs 有 CLI guard 問題，不足以證明既有正式 watchdog 空跑；維運 adapter 若直接呼叫 exported function，就不經該 CLI guard。

診斷已由Assistant外層執行並由worker重算SHA：.tmp/ops11-watchdog-receipts/20261116T055730Z-83fe1af8/，SSH0。adapter SHA與保存原件一致，證明它靜態import並直接呼叫watchdog export；最近12次:05／:35完成，最新exit0，status.json的watchdogAt在執行內且內容stale／IMAP_DEADLINE_MISSED。沒有watchdog空跑證據，不擴成維修任務。只讀metadata／unit／摘要，正式未改；詳既有部署收據13:57節。

共用環境頁revision139、state SHA bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba已由Assistant外層check PASS，之後才做成功的正式診斷。12:05的mtime落在當次watchdog journal起迄內，但沒有該刻完整status，保留指定歷史hash寫入者的證據限制；最新13:35的watchdogAt與mtime均已核對。

## 時段與主流程讀回

11/16 15:10 是 critical-early，P4 說明預期可能正常 STOP：G-DATA-03、IMAP_EARLY_NOT_AVAILABLE_EMPTY 或 G-CAL-01。systemd exit 2／failed 要照實記，但不能直接當作程序崩潰或本次回退損壞；也不能把正常 STOP 寫成地圖已更新。

原先帳本11/17 09:07只是暫定，改依C09安裝／自然執行與JC-58最終包實際到件決定，不承諾未核准的固定新日期。C09建議11/16 **17:07**開始stage、逐步讀回再activate，備選17:37；需先完成開發checks與獨立審查，且以原生timer／PID／鎖為準，不趕在截止前忽略讀回。若18:15前未完成就另選部署日，不手動rebuild。18:30 full的實際結果另留收據，C11未補仍可STOP；**15:10 critical-early STOP不能單獨證明C09 full修復成功，安裝完成也不是地圖已發布。**

JC-53 監看由其任務獨立處理，包三等 JC-58 後重打，不切 IMAP 主 current、不開真 sender；不併入帳本驗收。

## 請 P4 交付（Assistant 協調）

1. 包一與包二各自 tar 路徑、完整 SHA256、manifest 原件／SHA、source／producer commit、檔案數與逐檔差異表。包二另交 JC-58 commit 與最終主線 commit，驗 4c98f3a／84eaa67／dc18af9／JC-58 的 ancestry。
2. 包一對 7322426 的限定 backport 五處接線與無帳本呼叫證據；包二保留 C09 的差異／離線回歸證據。原包及每個前版可用 tar 都保留。
3. 對應每包的 QA tree／runtime manifest、Node／依賴來源、測試指令／結果；QA runtime bytes 必須等於候選，fixture 額外列出。包二須能跑上述兩個入口 integration cases。
4. C09 的原生驗收判準、預計窗口、失敗回退基底與完成通知，不能以 critical-early STOP 替代 full 修復驗收。
5. C09 上線後 actual current／helper／approved／wrapper／units SHA、原生 timer／UID／group／資料根讀回，讓 OPS-11 新回復點與 baseline 綁定。

C09最終包已收到：tar52d0d662、manifest34775f08、1368檔；worker逐檔重核四項差集與五處接線通過。C09可獨立凍結控制清單及審查；包二、包三仍等JC-58後最終SHA，不用暫定40dc1be1／2a3f9321部署，也不用舊51baaa55補缺值。C09步驟在 [程式限定安裝單](2026-11-16-c09-program-only.md)。

## 執行單位與交件

沿用本任務 U1–U5，維運 worker 只擁有本工作樹內列出的路徑；P4 封包由 P4 產製，正式命令由 Assistant 外層執行。

| 單位 | 檔案與前提 | 正件／負件及讀回 |
| --- | --- | --- |
| U1 現場 | 正式診斷與 docs/deploy 收據；目前環境 check PASS | metadata、實際 wrapper／unit／timer／鎖；host 或 current 不符即停 |
| U2 封包 | release_plan.py、stage-program.py、outer-operate.py；P4 實際 tar／SHA／QA 到齊 | C09 限定差異；帳本保留 C09／JC-58；缺 pin、舊包、QA 不同 bytes 拒收 |
| U3 切換／回退 | control.py、assets；各 profile 新回復點及最終審查 | C09 只換 program；ledger 旁路／unit；失敗回自己的 baseline，原事件保留 |
| U4 匯出 | export-events.py、export units；真 ledger 事件 | 新 InvocationID 與全部 batch-*、manifest／事件 SHA；秘密／不穩定輸入拒收，P4 一般 PR 收件 |
| U5 驗收 | test_cli.py、test_control.py、scripts/check.py、部署收據 | 真 Node 入口、原生報告／du／權限／counter／自然 timer；STOP 與成功分清，不用 mock 當正式證明 |

本機 checks 由 Assistant 執行 .tmp/ops11-check-redeployment-plan.py（含 python3 -B scripts/check.py），它只驗目前維運計畫與 unit，尚非新封包驗收。新包與正式讀回完成後，秘密掃描、最終提交，依 Assistant 指定新一輪以 4c6744b..最終 HEAD 獨立審查並登錄；之後一份 recipe proof 含手機／桌面實看，再交 ready。沒有新增核准關卡，也不在這個計畫自行 merge。
