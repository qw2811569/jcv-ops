# 維運工具原始碼

## 產生並檢查環境說明 {#context}
tech: shared-context renderer / refresh / check
files: [shared-context/**]
- [x] 保留 P2 相關歷史並收錄現役產生器 {#context-import}
  by: codex
- [x] 測試直接呼叫產生器，不再依賴 P2 launcher {#context-tests}
  by: codex

## 同步環境說明到正式機 {#sync}
tech: autosync / operator / atomic receiver
files: [autosync/**]
links: [context]
- [x] 原樣收錄現役同步程式與測試 {#sync-import}
  by: codex
- [x] 新入口升版後由既有 timer 自然同步 {#sync-entry}
  by: codex

## 保存各專案的 CI 控制程式 {#ci}
tech: ephemeral runner controller / guest / registration
files: [ci-control/**]
- [x] 原樣收錄現存控制程式並核對最新驗收雜湊 {#ci-import}
  by: codex
- [ ] 喚醒 CI 改用開發機的無金鑰帳號 {#ci-metadata-auth}
  from: agent
  tech: APP-26；保留 OPS-1 未安裝差異，只安裝帳號、獨立 CLOUDSDK_CONFIG 與非同步 start 的最小補丁。

## 保存開發機維護工具 {#maintenance}
tech: cache cleanup / historical layout maintenance
files: [tools/**, maintenance/**]
- [x] 保留程式與說明，排除執行資料及舊備份 {#maintenance-import}
  by: codex
- [!] 讓 Herdr 開機自動續接並回報硬體與排程檢查 {#maintenance-boot-recovery}
  by: codex
  from: agent
  tech: 第一次救援後 core、scheduler、四個 Assistant 已恢復，部分 worker 仍需 switch/resume；目標換型由本人擱置，不宣稱全自動續跑完成。
- [x] 備妥換型腳本、已啟用的復原入口與停機前快照 {#maintenance-boot-prepare}
  by: codex
  tech: APP-26；外部 cloudshell.sh 尚未執行，重開驗收留待續作；本機檢查通過。
- [x] 補全球配額檢查並記錄第一次換型救援結果 {#maintenance-global-quota}
  by: codex
  from: agent
  tech: APP-26 11/13 最新續令「不用送申請」；create 已因重複偏好被 API 拒絕，新申請未建立，舊偏好不動。換型擱置，只修自檢與腳本並保留失敗證據。
- [x] 救援未完成時保留看守並繼續重試 {#maintenance-rescue-guard}
  by: codex
  tech: APP-26 第一輪確認的 major；離線重現修前失敗與修後通過，不操作 VM。Assistant 已加最後一輪審查。

## 自動檢查可攜的程式與測試 {#checks}
tech: Python compile / bash -n / node --check / GitHub-hosted Actions
files: [scripts/**, .github/**, .gitignore]
links: [context, sync, ci, maintenance]
- [x] 在本機完成隔離測試與所有程式語法檢查 {#checks-local}
  by: codex
  from: agent
- [x] 設定 GitHub 託管 runner 自動執行檢查 {#checks-github}
  by: codex

## 說明安裝位置與來源 {#docs}
  kind: knowledge
files: [README.md, docs/**]
- [x] 寫清楚還原步驟、歷史來源及未驗證界線 {#docs-entry}
  by: codex
  from: agent
- [x] 比較三條無金鑰 CI 控制方案，讓本人決定是否實施 {#docs-ci-auth-options}
  by: codex
  from: agent
  tech: APP-16 只評估費用、停機、權限、秘密、改動量、失效與回退；不部署、不建 GCP 資源。

## 保存共用 Herdr 規則與審查分級 {#workflow}
tech: JAB-5 固定原件 / SHA-256 / 開發機 sourceRoot
files: [workflow/**, scripts/*workflow*, scripts/sync-work-order-rules.mjs, scripts/check.py, docs/herdr-source-migration.md, README.md, PLAN.md]
- [x] 原樣搬入固定 Git 原件並驗證六份入口一致 {#workflow-import}
  by: codex
- [x] 備妥切換、備份、還原與隔離正負測試 {#workflow-tools}
  by: codex
- [x] 完成開發機切換與全套檢查 {#workflow-cutover}
  by: codex
  from: agent
  tech: 外層完整 checks exit 0；本人親跑切換，worker 沙箱內讀回設定／備份 SHA、七份匯出與六份入口不變；原生還原只做 dry-run。
- [x] 記錄 Claude 首輪複審與 minor 處置 {#workflow-delivery}
  by: codex
  from: agent
  tech: 首輪無 blocker／major，八項 minor 的逐項處置見遷移文件；最後同 head 複審、proof 與交付以 Herdr ready 紀錄為準，不在 PLAN 預填結果。舊收尾 CLI 維持另案。

## 正式部署產業地圖監看 {#imap-monitor}
tech: OPS-17 / JC-53 / fixed transport / sender disabled
files: [imap-monitor/**, docs/ops17-monitor.md, scripts/check.py]
- [x] 備妥核 SHA 的固定讀回、stage、activate、verify、rollback 入口 {#imap-monitor-entry}
  by: codex
- [x] 第一輪審查並修正已確認的六項 major，隔離控制測試通過 {#imap-monitor-r1}
  by: codex
  tech: R1 審查 301fbfe；修正後仍需最後一輪，不宣稱 fresh-eyes 通過。
- [x] Assistant t2d 讀回正式現況並補跑專案完整 checks {#imap-monitor-readback}
  by: codex
  tech: 16:02 五個監看unit not-found；系統Node20/getfacl缺席，改既有IMAP runtime與kernel ACL gate。本次外層完整checks在dcd7eff通過，最終HEAD另驗。
- [ ] 最後審查後由 Assistant 啟用，驗真 poll／heartbeat／事件及 sender disabled {#imap-monitor-native}
  tech: v2 已半安裝但未啟動；21:13兩monitor preflight=true/Count2、timer disabled。5523612 checks PASS，R8指出共同finish漏identities及續作漏user排他，已record8/8且未正式續作。本輪修兩項並實跑共同finish的隔離流程，46/46通過；新HEAD待外層checks/R9，再同點v2 activate→verify。
- [ ] recipe proof、手機桌面預覽與 Herdr ready {#imap-monitor-proof}

## OPS-23 decisions
- 2026-11-18 OPS-23 唯讀補讀：18:30 full仍STOP G-CAL-01／S3，16:10與16:40為G-DATA-05，網站仍10/30；全部場次與原早版STOP已保留Proof。Assistant/P4要求本票新增固定probe，只讀三個指定attempt的finish／可選failure、16:10官方收盤CAS之21個關鍵股原值、18:30官方來源市場狀態與目前input-manifest evaluationDate；不取鎖、不執行Node／publisher、不連外抓資料、不落正式檔、不輸出研究全文。依時間窗關聯的索引明標推定，未保存的message/cause/marketStatus照實缺席，不拿最新raw冒充原場次。所有checks與正式probe由Assistant外層代跑；新commit最終ready仍需新增審查，先不ready，等待P4判讀是否另票修正。
- 2026-11-18 OPS-23 政策差異：stage／activate／verify 已成功，bindings符合、rollback-ready。組裝 `20261118T052410Z-11dc8bf2` 原工具 exitCode0/PASS，但本票三股全carry預期攔下；P4與Assistant確認6781／2327已有2026Q3、只2883沿用2026Q2至12/3是原核准子集，可以安裝，不再問本人。只補綁定此 assemblyId／policy SHA／receipt SHA 的明確確認旗標，保留原政策與operator receipt，不重assemble；REJECTED、非零、其他profile及來源過期仍拒收。新commit需外層checks與Assistant新增一輪最終審查，worker不SSH、不跑checks。
- 2026-11-18 OPS-23 stage 停點：12:44 inspect／backup 成功，point `ops23-20261118T124450+0800-55302c7d`；12:45 stage 因 `candidate_gate_paths` 停止，runtimeChanged=false，未切 release。U2 修正僅限精確 ledger/recompute-2027.mjs 路徑及固定 SHA、寫入前真 helper scope 驗證、保留首敗 stage-intent 的同點續作，以及新工具讀取舊已驗 backup 收據的明確相容門。外層匯出 control-15 原件後才確認完整拒收清單；checks 全交 Assistant。依 Assistant 最新續令目標改 18:30 前；P4 操作卡沒有 15:00 截止，新工具仍保留原安全窗口與 publisher／timer／writer／鎖門，另經外層 checks 及新增 xhigh review 才續 stage。不重 backup、不刪首敗證據、不放寬 package SHA 或目錄 scope。
- 2026-11-17 OPS-23 R2：e7cf0d5 外層完整host驗證rc0、API實值c7c194e7…MATCH；R2仍找到journal拆行與critical-early/full兩項major，已記錄2/2並接受。修成invocation/stream完整JSON重組及15:10早版、18:30full分開讀回，保留前次STOP／未完成且不跳slot，補source replay與consumer整合負件。新HEAD待外層checks及Assistant增加一輪；不在沙箱跑checks、未部署、不ready。部署截止15:10不變，full驗收需等自然18:30。
- 2026-11-17 OPS-23 bindings：5ead33e 外層兩項 regression 舊 FAIL／新 PASS、全套 checks PASS；候選 offline_binding_sha 失敗，整份腳本 rc1。已保存失敗 log／repro 副本。根因為 worker 將 canonicalJson 誤算成壓縮 JSON；依同一 code.tar 的兩格縮排＋尾換行重算，更正 implementation pin 並保存實際 API 回傳的交叉證據，完全相等門不變。新 HEAD 待外層重跑，R2 未使用、正式未變更。
- 2026-11-17 OPS-23 R1：88a6c6f 第一輪 fresh-eyes 找到兩項 major（timer 子程序 TZ 與 UTC parser 衝突；readback 跳過只有 start 的首輪），已記錄 1/2。修正兩項、補正負件及 restrictive umask 新候選 mode；同錯路徑舊／新 SHA 離線 repro、全套 checks 與精確候選入口一律待 Assistant 外層執行。通過後再用最後一輪審查，不在沙箱跑 checks；未部署、不 ready。
- 2026-11-17 OPS-23：依 P4 `22c2821` 操作卡部署 final-22c2821 帳本候選與缺件沿用政策。只改 `imap-carry/**`、`docs/deploy/ops23-filing-carry.md`、本計畫及必要測試入口；不改 P4／OPS-11 工作樹。U1 固定唯讀前置與封閉包核驗；U2 備份、stage、activate／07ae 回退；U3 私有暫存只讀組裝、核 SHA／dry-run 後防覆蓋安裝；U4 下一次自然發布同 attempt 與網站證明、proof。worker 不 SSH／sudo，正式命令由 Assistant 外層逐步執行。最新時段是 11/18 09:14 後、15:10 前；同錯兩次即停。U1 外層收據 20261117T134909Z-76fe93fa 已核 baseline／政策不存在、SHA 與 metadata；b3e8e98 外層 checks PASS，後續 checks 一律由 Assistant 跑。簽核時間已定 2026-11-17T03:12:37+08:00（P4 session cecabb9e）。U2～U4 工具及離線正負件已寫，待外層 checks／候選入口與 fresh-eyes 審查；正式變更尚未執行，不 ready。

## decisions
- 2026-11-17 OPS-21：只改 `ci-runner/**`、本 repo `.github/workflows/check.yml`、`scripts/check.py` 與本計畫。U1 固定開發機身份、專用無權限帳號、資料碟路徑、官方 runner 版本／SHA、共同 slice 與 stdin token；U2 安裝／移除／清空工具及正負 fixture；U3 本 repo 開關、RS patch、P1 交接與原生驗收指令。先做本機 dry-run／完整 checks／fresh-eyes review；sudo、GitHub 寫入、服務安裝及原生驗收由 Assistant 外層代跑。P1 最新順序為 runner 在線→外層設 false→P1 改九支 workflow→PR 綠→合併→本人 repin。本次外層原生安裝在註冊後因 .runner UTF-8 BOM 失敗，修正統一 JSON 解碼並保留負例；半完成三庫採核遠端 offline ID→DELETE→確認 ID／名稱皆消失→purge→重裝，不手補 complete。Assistant 後補 P1 預裝／adapter 文件與 BOM 修正併入新增的第三輪，未完成的審查啟動已取消，不當通過。沒有三庫自架綠燈、帳號隔離、共同資源上限與單實例真移除收據，不宣稱完成、不 ready。回退先停服務，再於共同 slice 與服務隔離下用 root 保護的官方程式、初次註冊備份和 stdin remove token 解除；核 GitHub ID／名稱消失後才顯式 purge，最後刪帳號；不碰正式機、不開 CI 機、不改其他 repo。
- 2026-11-17 OPS-19：只新增開發機唯讀收件工具、持久 user unit 範本、fixture 測試與 `docs/deploy/ledger-inbox.md`，不部署正式檔、不啟用 timer、不碰 P4。U1 固定 SSH／metadata／shared-context gate 與穩定批次讀取；U2 manifest 逐檔 hash／bytes、原子收件、重複／衝突與中斷收據；U3 台北 00:40 unit、安裝／停用與外層初跑指令。正負驗收用隔離 fixture 及 `scripts/check.py`；正式 dry-run／真跑／兩批驗 hash／productionChanged=false 由 Assistant 外層代跑。失敗保留收據及拒收原件、不覆寫既有收件；復原只停用開發 timer，不動正式。現況及未證明項目見同份交付文件，Herdr ready 另受 fresh-eyes／proof gate 約束。
- 2026-11-16 OPS-17：依 brief 部署 JC-53 正式監看，sender disabled；執行單位、授權與驗收見 `docs/ops17-monitor.md`，只改 `imap-monitor/` 及本任務文件／檢查。外層 Assistant t2d 負責正式執行，先唯讀、審查後 activate，不動 P4 repo／publisher／帳本／P3。
- 2026-11-14 OPS-13：依本人題 1 A 搬遷固定 JAB-5 原件與現用 review-policy，不改規則或 P1／P3／P4；實作及驗收見 `docs/herdr-source-migration.md`。來源切換採 jcv-ops 已提交版本匯出，保留設定備份與 SHA 防護還原。
- 2026-11-13 APP-26 第一輪審查發現救援失敗被尾端 describe 掩蓋，且無條件結束看守。Assistant 同意離線修正並加最後一輪；必須確認 RUNNING 才標記 complete／停止看守，否則回傳失敗並由背景看守重試。換型擱置與不申請配額的界線不變。
- 2026-11-13 APP-26 本人最新指示「不用送申請」：停止所有配額寫入，不更新或撤回舊偏好。剛才 create 已被 API 拒絕，沒有建立 24 的新申請。換型擱置，只完成報告、preflight、教訓與新版唯讀沙箱驗證，不安排停機。
- 2026-11-13 APP-26 第一次外部換型的 start 因 CPUS_ALL_REGIONS=12 失敗，救援已回復 12 vCPU／32 GiB／無 SA。依 app Assistant 續令，只申請免費全球配額 24、補全球及區域 preflight 與參數化截止時間；不新增付費資源、不再停機。自檢分開標示服務復原與目標換型未完成，metadata 無 SA 的 404 記資訊，不能冒稱切換完成。
- 2026-11-13 APP-26：本人同意開發機改 16 vCPU／24 GiB 並掛 CI 專屬 SA；新增開機入口與唯讀自檢、外部操作腳本，實跑證據留 .tmp/APP-26，不提交。正式機只透過既有 autosync 同步說明，不改服務。CI 安裝採現役原件上的窄補丁，避免夾帶 OPS-1 未授權的 guest 更新。
- 2026-11-12 APP-15：建立私人 jcv-ops，以上六部分沿現有系統分工收錄；只搬原始碼，不改安裝方式或啟動任何服務。
- P2 僅於暫時 clone 過濾兩個程式及兩份指定審查文件的歷史。receipt 因 brief 明定排除而不帶入，P2 主工作樹及遠端不修改。
- 測試只調整新 repo 的路徑與呼叫邊界；P2 launcher 整合測試留在原歷史。現役程式、autosync 測試及 maintenance 原件保持 bytes 相同。
- 2026-11-12 APP-16：依本人續令，只在文件中比較 GitHub WIF、開發機掛 SA、Scheduler＋Run／Functions；費率查官方原件，成本以明示假設計算；實作與新資源留待本人另行決定。
