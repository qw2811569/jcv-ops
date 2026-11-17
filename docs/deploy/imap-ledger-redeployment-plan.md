# OPS-11 重部署計畫：C09 先、帳本後

本文件是 [既有部署收據](2026-11-14-imap-ledger.md) 的重部署增補，依本人及 Assistant 在本任務的最新裁示取代舊來源、順序與日期；原交接單的資料隔離、每日匯出、停止／回退與交件要求繼續適用。原生收據與實際執行仍記回該收據，不以計畫取代驗收。

## 現況與核准

11/16 12:17撤回舊帳本；16:48已切換C09包52d0d662，17:05 watchdog自然執行讀回成功。四個帳本units仍未重新安裝，事件與回復點保留；首日報告未產生，18:30為G-CAL-01；20:00已讀G-DATA-03／full及三份財報indices，依P4規則C09通過、停在C11；Assistant已准恢復帳本明早部署準備。本人 13:1x 已核准 C09 限定包先上、帳本改用新主線重建後上，兩者由 Assistant 直接執行；監看已交另一OPS任務，不放進OPS-11。

舊候選 51baaa55 與來源 4330349 全面停止重部署用途。它的 tar 沒有 pipeline/market-lineage.mjs，不能蓋掉 C09。舊套用工具已設 blockedReason，不會把舊草稿套進工作樹。現存控制來源只保留舊環境修復的歷史用途，不能照舊 stage／activate。

## 來源核對

已唯讀核對 P4 4c98f3a2defe9b652a281ae5484b23968e1825fa：包含 84eaa67 C09 與 dc18af9，run-live.mjs:102 的 ledgerRoot、:116 的 ledgerSidecar、:175 的 captureAdoption、:255 的 --ledger-root 皆在，原旁路接線可保留。

4c98f3a 的 daily.mjs:232 仍以 resolve(argv[1]) 與 import.meta.url 比對，沒有修好 current symlink 入口。dc18af9 是 readback 缺目錄／空 inventory 修正，不是 CLI 修正。P4 已開 JC-58 統一改 realpath 及補回歸；**後續正式帳本必須使用JC-58後的最終commit／SHA**，不能再把 4c98f3a 當成已修入口的最終包。它只是新來源的祖先及功能核對基準。

來源證據在 .tmp/ops11-new-upstream-readback.json。4c98f3a 的參考檔案 SHA（不是封包 SHA）：

| 檔案 | SHA256 |
| --- | --- |
| pipeline/run-live.mjs | 60caecdb6e97847c9e5f44a238086eaca62fe710d8d8c06cdaf2f42c593cc66f |
| ledger/daily.mjs | 9719a13b21fd37b609fa988f1e7f6affe6da10bb9fac928e95eed1620b40cb1c |
| pipeline/market-lineage.mjs | ed25fd361294f1936d8a2786072419ff54d3f607a8d6afd3a71975cc16e24f5a |

## 同一個 current 的順序與回退

| 階段 | 切換前基底 | 切換目標 | 回退目標 | 回復點 |
| --- | --- | --- | --- | --- |
| 包一 C09 限定 | 7ac2b616（7322426 原包） | 52d0d662（JC-57最終限定包） | 7ac2b616 | C09 上線前重新保存 |
| 包二帳本 | 已部署並驗收的 C09 限定 SHA | 07ae0af6（3b0a86d最終帳本包） | **C09 限定 SHA** | **C09 上線後、帳本安裝前重新保存** |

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

帳本候選／manifest已由3b0a86d最終包固定，baseline與rollback均為C09限定包52d0；控制清單尚須完成新一輪驗證，不設7ac2b616 fallback。帳本仍採指定日台北15:00截止的計畫；release_plan.py與release-plan.pending.json.in只是相依參數契約，不是目前入口，C09上線後回復點與新日期未讀回前保留null。

C09使用獨立outer-c09.py／c09_control.py固定tar／manifest／原包pins；mutating動作為stage／activate／rollback，另有唯讀status，不載入帳本ASSETS。首次stage先存新點，部分stage或rollback後可明帶同點，核保留release／accepted精確pins與清單original/updated後接續；activate／rollback也帶真實點。C09只安裝並等自然執行，不跑deploy-bundle或rebuild，C11缺件仍可正常STOP。stage／activate須指定日、18:00截止，避15:00–16:45及:04–:06／:34–:36；所有mutating動作都需active timer next至少180秒、writers PID0／Invocation前後不變及雙鎖。rollback允許原inactive/disabled timer，當次前後不變且不自動開關；無日期截止。依最新裁示選最近安全空檔，今天18:00來不及就明天上午，不趕18:30。

## 入口與測試

即使 JC-58 修 realpath，O1 仍保留 WorkingDirectory=/opt/jcv-imap/current＋相對 daily 入口，TimeoutStartSec=30min。原 User／Group／PrivateNetwork 與讀寫限制不放寬。新 integration test 必須使用最終候選對應 QA tree、manifest 與明確 source commit，不沿用 4330349 的 QA。

test_cli.py 備好兩項真 Node 測試：合併後 unit 命令從 current 工作目錄產生前日報告；JC-58 後 current 絕對入口也須產生報告。核檔名 SHA、0600、日期及 externalCalls=0。新版 stdout 可能多一個 sha256 欄位，需與持久事件 hash 核對，不誤把 stdout 與事件 bytes 要求完全相同。

目前新控制的純Python檢查86項通過，包括真兩包stage續作、回退、傳輸收據與QA綁定負件。unit drop-in 已在開發工作樹改成相對入口與 30min；正式機是C09上線、無帳本unit的狀態。最終包與QA已到齊，Node兩項等新凍結checks外層回傳。這不是正式沙箱或主流程成功證明。收到包後另驗回退冪等、移除 units 後讀回、保留資料重用、新 acceptance 記錄及日期邊界；不刪既存 release／tar／事件來讓測試通過。

## watchdog 唯讀診斷

保存的原 wrapper 在 current 工作目錄以相對路徑呼叫 run-live，watchdog 則走 /opt/jcv-imap/bin/production-maintenance.mjs。因此 P4 上游 watchdog.mjs 有 CLI guard 問題，不足以證明既有正式 watchdog 空跑；維運 adapter 若直接呼叫 exported function，就不經該 CLI guard。

診斷已由Assistant外層執行並由worker重算SHA：.tmp/ops11-watchdog-receipts/20261116T055730Z-83fe1af8/，SSH0。adapter SHA與保存原件一致，證明它靜態import並直接呼叫watchdog export；最近12次:05／:35完成，最新exit0，status.json的watchdogAt在執行內且內容stale／IMAP_DEADLINE_MISSED。沒有watchdog空跑證據，不擴成維修任務。只讀metadata／unit／摘要，正式未改；詳既有部署收據13:57節。

共用環境頁revision139、state SHA bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba已由Assistant外層check PASS，之後才做成功的正式診斷。12:05的mtime落在當次watchdog journal起迄內，但沒有該刻完整status，保留指定歷史hash寫入者的證據限制；最新13:35的watchdogAt與mtime均已核對。

## 時段與主流程讀回

11/16 15:10 是 critical-early，P4 說明預期可能正常 STOP：G-DATA-03、IMAP_EARLY_NOT_AVAILABLE_EMPTY 或 G-CAL-01。systemd exit 2／failed 要照實記，但不能直接當作程序崩潰或本次回退損壞；也不能把正常 STOP 寫成地圖已更新。

帳本日期仍等C09穩定後決定，不以候選到件當作正式開始。C09依第七輪結果先修、外層checks及第八輪審查，再選最近安全空檔；今天18:00前來不及則改明天上午，不趕18:30。C09下一次:05／:35 watchdog先載入新release，需讀Invocation／Result／watchdogAt；stale不是安裝失敗。下一次自然主publisher另讀收據，C11缺件可正常STOP；安裝不是內容發布。

監看已交另一OPS任務處理，不併入OPS-11來源、安裝或驗收。

## 請 P4 交付（Assistant 協調）

1. 包一與包二各自 tar 路徑、完整 SHA256、manifest 原件／SHA、source／producer commit、檔案數與逐檔差異表。包二另交 JC-58 commit 與最終主線 commit，驗 4c98f3a／84eaa67／dc18af9／JC-58 的 ancestry。
2. 包一對 7322426 的限定 backport 五處接線與無帳本呼叫證據；包二保留 C09 的差異／離線回歸證據。原包及每個前版可用 tar 都保留。
3. 對應每包的 QA tree／runtime manifest、Node／依賴來源、測試指令／結果；QA runtime bytes 必須等於候選，fixture 額外列出。包二須能跑上述兩個入口 integration cases。
4. C09 的原生驗收判準、預計窗口、失敗回退基底與完成通知，不能以 critical-early STOP 替代 full 修復驗收。
5. C09 上線後 actual current／helper／approved／wrapper／units SHA、原生 timer／UID／group／資料根讀回，讓 OPS-11 新回復點與 baseline 綁定。

C09最終包52d0d662已核四項差集。帳本最終包也已到：07ae0af658019b68c1a71082d4f614be99e1356bc520128795545ace2e00d5d1，manifest d95c8432cb0380ad955f0ae3b3753a7d94099db25cb9dda4adb1ee05821f0917／1394檔、source3b0a86db66401162299c3823e4683941f4f2048e；取代暫定40dc1be1。worker已核JC-58八個改動blob、保留C09及dependencies，組QA與隔離控制草稿（基底／回退52d0），尚未套用／審查／正式執行。監看另由其他OPS任務處理，不進本案。C09步驟見 [程式限定安裝單](2026-11-16-c09-program-only.md)。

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

## 11/16 18:20：帳本控制凍結待檢查／審查

[重新部署操作單](2026-11-17-imap-ledger-redeployment.md)使用控制SHA b047d858a56bfde0822d723b7472c98eda5a6e85afb5124000659f6024e10b4d，二十來源與1394個runtime／65個QA fixture綁定。舊控制fd09870a、50e50697及51ba候選控制均不得正式使用。新版已套本任務工作樹，沒有正式執行；外層完整checks和獨立review未完成。建議11/17 09:07起，但先核C09自然主流程，並在C09後保存新point；rollback固定C09，不用C09安裝前point。

## 18:52讀回後：正式帳本暫緩

不可變attempt eb46f703-30d7-4c36-8f15-064c7e76bb4b為G-CAL-01／full，stopDetail缺席，FinMind記數0，該窗無三類財報indices。P4指出官方收盤/profile可能回空，不能據此認定C09已過。撤回11/17 09:07的先前建議；不執行backup／stage／activate／daily新動作，等C09穩定及Assistant重新排日期。20:00、22:40按自然排程唯讀觀察，不手動重建、不修資料、不動監看服務。完整凍結開發checks可獨立進行，不能當成正式放行。

## 19:05補讀與後續觀察

18:30 raw新增兩檔，分別official_close_twse／official_profile_twse，合計311,233壓縮bytes；沒有t187ap06財報保存證據。指定Invocation journal19筆、GateError原文0，仍G-CAL-01/full，分類WAIT_OFFICIAL_ENDPOINTS_PER_P4。帳本正式新動作繼續暫緩；Assistant已排20:08與22:48唯讀，exit75每兩分鐘重讀，worker不重複排程。P4判讀已收到，下一步是等兩場自然證據與C09穩定，不重新要求本人核准。

## 20:08通過P4判準後：準備11/17上午

C09自然20:00已到財報階段，C09_PASSED_C11_STOP_PER_P4；Assistant確認可準備帳本重部署。前述18:52/19:05暫緩是歷史停點，最新允許凍結驗收／提交審查與明早新point計畫；尚未執行正式帳本。建議11/17 09:07後，先check/review，再C09後新point，rollback52d0，candidate07ae；每步讀回才接續。22:48自然讀回照Assistant原排程。若明早current不再52d0或其他pins不符即停，不覆蓋P4後續部署。完整checks尚無原件，不能跳過。

## 審查前CI bootstrap修正

新checkout不存在.tmp，首組export14項實測全FileNotFoundError。已在scripts/check.py先建立本checkout.tmp（0700，既有symlink拒絕），同一首組14項再跑全過；不是完整project PASS。二十個部署控制來源、包07ae、QA audit都未改，只有projectChecksSha256更新；新清單9a239bcb640a8d5a40edc30959f20f53000ad69efd092948baf9df0d32f52539取代b047的檢查／部署交接用途。

## 21:29凍結checks通過：提交／審查

最終9a239bcb清單已跑14步全0；原件.tmp/ops11-ledger-final-check-receipts/20261116T132534Z-6bad68a2，summary SHA 1d0382e3ce52fa15afed984bcab36491523b4e117cd4f670b2d6c80ca375b7cb。worker核28輸出、14 step receipts、目前20來源與QA1394＋65和tar閉包。Node101項、project191項、真CLI2與stage續作1皆零失敗／略過。正式ledger未安裝、point未存；先提交、加足一輪Claude review，過了明早09:07後新point。

## 第十輪修正範圍

第九輪cf47bd6為0B/0M/3m，已由Assistant登錄並加第十輪，三項全修。ledger控制入口與stage/backup開頭要求480秒（180保留＋300預算）；動手後只比writer與timer狀態/絕對Next未變，不因倒數減少誤判撤線。rollback先等兩個own service自然結束，只停timer不派service stop；Persistent stamp保留、不systemctl clean，明早先唯讀lstat與PID/Job。回退後同point重裝stage --reuse-staged→activate→daily，產生器多印stageReuse。新控制2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815；候選07ae、回退52d0與C09五控制均未變。完整checks另跑，cf47bd6..新HEAD審查，前輪101/191不是新source的PASS。

## 22:35新清單外層檢查通過

Assistant在開發機跑完2772的14步、全exit0，worker獨立核28輸出／14 step receipt、20控制來源與project script、QA1394＋65閉包、tar／manifest及unit bytes；Node101、project196、真CLI2與真stage續作1均過、零失敗略過。原件.tmp/ops11-ledger-final-check-receipts/20261116T143207Z-149a9a08，summary SHA c8820d512ced1d0fd8162c91500812f4ad1b7c68fddae1d88524e8c44936e577，independent-readback SHA 96c2571403b19a6a1a4529a80533320d1d5bccca4721c0ffff85dcd7fe9e57b6。本輪checks已取得原件，前述「另跑」停點解除，仍待提交／第十輪cf47bd6..新HEAD審查。正式未變、無首日報告；JC-60依Assistant決定另案、不換07ae候選。明早依原單先唯讀stamp，再C09後新point，不以新測試PASS替代正式讀回。

## 22:48 C09第二次自然場次一致

22:40自然主流程Inv 05ae80af18254028a7fd2c514cc2fef8、STOP G-DATA-03/full，七份本次indices含三份財報，全部重用既有CAS、沒有新raw檔；P4分類C09_PASSED_C11_STOP_PER_P4，與20:00一致。原件.tmp/ops11-c09-run-evidence-receipts/20261116T144800Z-9e2e3e8d，stdout SHA 68a59146831876dbdc6b0d24807de87a9c41168bb38d96c3e1e2280b33c14c7e，worker已核transport／probe／fetchedAt／journal Invocation。正式仍52d0、ledger未重裝；07ae/2772與明早新point計畫不變。這是49a80ef後補的文件讀回，未改受審控制來源；最終收據提交須另有對應review紀錄。

## 第十輪登錄後：以09:14晨間清單接續

49a80ef第十輪0B/0M/2m已登錄；依Assistant只修兩處操作文字、不另加輪，併正式部署後收據提交。最新唯一執行清單為2026-11-17-imap-ledger-redeployment.md，09:00唯讀stamp、09:14起新point與逐步stage/activate/daily，啟動窗:14–:26及:44–:56，較先前09:07建議後移，避watchdog前後八分鐘。進場PID0/雙鎖/480秒皆保留；回退二次busy是exit2＋alert，重跑同point先75等閒置。20控制來源與2772不變；07ae部署及52d0回退不變，JC-60不併入。後續原生與GitHub／proof仍未驗，不ready。

## 11/17 03:19：正式帳本已執行

Assistant已提前於03:14–03:19完成新point／stage／activate／daily，worker核七份原件及來源SHA，正式current07ae。首日報告5ef1dfa1…、11/16／interrupted／樣本0，外部呼叫0、FinMind計數未增加，du ledger10500／exports32264 bytes。回退point ops11-ledger-20261117T031433+0800-29fda701回C09 52d0。批次有03:15:46補跑與03:18:04手動兩批，首批manifest詳細SHA待唯讀補查；15:10自然主流程由Assistant讀，之後補proof／PR／備份及ready。新清單2772與20來源未改，JC-60未併入；不要再照歷史準備停點重跑安裝。

## 11/17 03:25：全部兩批清冊核對通過

補跑batch-20261117T031546+0800-c485d70c manifest66082591…，手動batch-20261117T031804+0800-325a3ac4 manifest4e4b2fbc…；兩批各1事件／1154 bytes，對應兩份interrupted／樣本0報告，逐事件SHA與權限已原生核對，worker比完整批次集合與原權限清冊一致。原件.tmp/ops11-deployed-ledger-receipts/20261116T192531Z-e7a1de99、獨立核對.tmp/ops11-batches-independent-readback.json。部署收據補齊，可提交三文件；15:10自然主流程、P4 PR／GitHub、proof／ready仍待，不宣稱備份已完成。

## 11/17 16:29：維持現狀、不回退，收件重試交P4

完整唯讀影響讀回sectionErrors空；三次自然主流程C11／G-DATA-03與部署前資料STOP一致，site停止狀態照常寫入、current仍10/30舊版。帳本adoption-retry未完成，outboxKey 09bdde42227931eefdc706311d49099fe1333ee94fc003c22ed58229c1b2ab76；根因可能在程式／輸入／設定，原始exception未存，不猜修，交P4另票。維持07ae、不回退；proof已列Not proven。接續取既有四批到開發機（不啟動服務）→P4普通PR／合併後GitHub讀回→整案PR、proof preview、最終review紀錄與ready。既有ctrl2772未改，沒有把首次人工daily成功等同採用收件成功。

## 四批遠端備份與採用重試承接已核

四批已在JC-63／PR95合併08dc14c38251d37af2635e6175d06773bd7f8061收回，P4 GitHub讀回cf40a6f1447d8e9313852790a1ddec30ab55683b通過，2事件／2308 bytes；worker比四manifest與O1取回原件完全一致。adoption-retry交JC-71／t1p5，不換正式包，根因仍未定。維持07ae、不回退；接續同artifact更新與最終preview、OPS最後提交／checks／秘密掃描及final review紀錄，ready後由Herdr自行推送及建立PR，不手動push／開PR／merge。

## 第十一輪收尾必修

9eab18c第十一輪0B／2M／4m已登錄，正式機維持07ae。scripts/check.py只移動本票測試呼叫位置，讓main的既有新增測試能乾淨合入；不做分支merge／rebase，須核合併模擬與包含main的整合checks。2772中projectChecksSha256留作歷史，不能拿來放行新入口。20控制來源與原清單另封存到工作樹外固定位置，含真backup／commands，先做實際讀回再解除回退入口的保存阻塞。封存不連正式機、不執行rollback。

19:50讀回已解除上述保存與整合檢查停點：持久目錄ops11-ledger-recovery-2772fb42的30檔／0600、目錄0700、20來源閘門均實核，inventory SHA27fbb3a56c0227dc84190e6997863efe42a65ab772435777fce0baac8198abcf。外層固定d3d093a與main5ffeccc，分支196、整合312項（Python306＋Node6）全過、零失敗略過，六輸出hash相符，222份秘密掃描零命中；summary SHA3ed2c04a59bd311e982df74d2924618be360905a134d3c61e224d0ac3020179c，獨立讀回SHAe26302436cc70af360ae676ba7a23e53e5ae76144cca87bd675fcc72c72fb078。首次包裝umask影響fixture的失敗原件仍保留，未改候選或凍結測試。尚待最後文件提交、第十二輪審查及proof新兩寬；不重新部署。

原操作單過時的09:14、未建point、未有proof id已標歷史或改為真值；03:53空批觸發來源未證明，不能猜是誰重啟timer。proof最終更新版需新兩寬與Not proven檢查；目前剩餘限制仍是JC-71採用重試、C11原有缺件、午後新件與後續自然出口未驗。審查額度已用完，修正提交須由Assistant增加一輪，不能拿9eab的紀錄替新HEAD放行。
