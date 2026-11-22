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
files: [scripts/**, .github/**, .gitignore, ci-usage/**]
links: [context, sync, ci, maintenance]
- [x] 在本機完成隔離測試與所有程式語法檢查 {#checks-local}
  by: codex
  from: agent
- [x] 設定 GitHub 託管 runner 自動執行檢查 {#checks-github}
  by: codex
- [x] 查本月雲端用量並省掉任務分支的重複檢查 {#checks-hosted-quota}
  by: codex
  tech: OPS-37。按 UTC 重算五庫，實際 1,906 分鐘。OPS 保留 PR 檢查並去掉任務分支 push 的重複工作，離線驗 Herdr 紅燈判斷。真 PR 走 ready，外層審核未放行獨立測試分支。四庫 diff 與原始數字見 docs/ci/hosted-quota-savings/README.md。
- [x] 讓其他 Linux 主機也能跑完維運測試 {#checks-linux-portable}
  by: codex
  tech: OPS-40。九支測試用暫存檔、合成封包和主機模擬。開發機歷史案例需明確指定測試類別。完整檢查在開發機與模擬缺少專用路徑的環境均通過。Mac ARM64 由 PR #43 重跑驗收。

## 說明安裝位置與來源 {#docs}
  kind: knowledge
files: [README.md, docs/**, retention/**]
- [x] 寫清楚還原步驟、歷史來源及未驗證界線 {#docs-entry}
  by: codex
  from: agent
- [x] 比較三條無金鑰 CI 控制方案，讓本人決定是否實施 {#docs-ci-auth-options}
  by: codex
  from: agent
  tech: APP-16 只評估費用、停機、權限、秘密、改動量、失效與回退；不部署、不建 GCP 資源。
- [x] 補齊保全出件、Mac 還原與選檔驗收 {#docs-ops33-retention}
  by: codex
  tech: OPS-33 沿 docs/retention/ops-rs-app.md。U1 在 retention/ 固定私有目的地並驗中斷續跑與 Mac 同版還原。U2 逐群重算 OPS-31 清冊並寫持久選檔索引，疑似秘密只讀 metadata。U3 更新三張核准卡，接 scripts/check.py 並做獨立審查及 proof。失敗保留現地原件與收據，任何真出件、還原或停機均另依核准。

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

- [x] OPS-38 唯讀回查 11/19–11/21 STOP 與正式監看事件 {#imap-monitor-ops38-readback}
  tech: Assistant 11/22 01:14 外層代跑。7 場完整版 STOP，6 場有對應事件；週六場未追加，週五 G-DATA-05 顯示未記錄。正式 sender 關閉，broker socket 缺失。
- [x] OPS-38 交 P4 修法、建議通知管道並封存離線草稿 {#imap-monitor-ops38-candidate}
  tech: 報告對回 7 場 STOP 與事件，提供週六場次追加及 G-DATA-05 修法。建議 P3 既有 Telegram。正式缺轉送入口，六步及回復是候選草稿，啟用票須重審，不可直接執行。正式收訊未驗。

## OPS-23 decisions
- OPS-34 JC-96 準備部署。U1 在 `imap-carry/` 新增 JC-96 pin 與控制清單，沿用封存的 OPS-28 transport、正式 helper 和政策。拿 JC-93 與 JC-96 tar 離線重算 27 條原例外、0 條新增，用實際 helper 驗兩包及例外改 bytes 的負件。U2 用固定命令交付 inspect 到 rollback-check，從新 backup 收據綁定 restore point，沿用正式閒置、鎖及寫入時段護欄。U3 沿用 OPS-32 journal 場次讀回，釘住週一 11/23 的自然完整版，核發布與既定市場／財報證據，帳本沿原讀回。持久交接依 `docs/deploy/ops34-jc96.md`，Assistant 合併並更新主線後代跑。正式部署、發布及回退實跑需要各自的正式收據。
- OPS-34 R1 接受 1 blocker、3 major。正式端擋 JP-58 保留窗，備份回應先落原件再封交接並可重續，1589 可讀發布前序的下市證據，2883 接受已公布的 2026Q3。
- OPS-34 R2 接受兩項 major。六步固定入口可從既有成功收據補登或重印，含備份末行丟失及 stage／activate 索引中斷。缺原始回應即停，避免第二次正式寫入。
- OPS-32 接續 OPS-28 U3。U1 新增獨立封存的完整版場次讀回入口，沿用原 SSH、正式身分和服務閒置檢查。按原部署日期與台北時段讀取場內 attempt，以同內容的 journal 報告核對 invocation。不指定時走原讀回命令。U2 用固定 fixture 比對原輸出 bytes，驗三場邊界、無場次、錯誤時段與只讀結果，再跑專案檢查。U3 把固定命令與控制清單加入持久交接，保留歷史原件，由 Assistant 合併後在排程空檔代跑。撤回新入口即可回到既有命令。
- OPS-28 R2 核過原部署、v4 交接及 R1 修正。補查帳本備援目錄，首份整體失敗仍保留原件及未知判定。唯讀讀回先核服務閒置，繼續使用本票的原寫入時段規定。原 v4 交接另存唯讀副本，新清單接上同一備份點。
- OPS-28 R1 指出三項 major，已記錄於實際部署工具提交 `2cb2580`。補上自然場次的兩支市場程式指紋、整份帳本日報失敗時的重試未知結果、一般續作命令的四步界線。原始部署收據保留原清單與 source，後續唯讀及常備命令用修正後清單。正式機現役已是 JC-93，修讀回工具無須重裝。
- 2026-11-20 OPS-28：依本人核准部署 JC-93 `1185d3fd…`，回退 JC-84 `c6095094…`。沿用 OPS-25 共用程式與正式操作順序，另封本票的入口和 control manifest，讓原交接的指紋仍可驗。U1 重算包、差集與接收清單，使用本輪正式 `inspect` 匯出的 helper 驗 27 個既有例外及變更 bytes 負件。U2 外層逐步 backup／stage／activate／verify／rollback-check，核 current、原政策、原 helper 與回退包。U3 唯讀檢查下一次自然 18:30、1589 下市證據與帳本，封存固定命令和原件。任何一步的收據不符即停，保留原件；正式機寫入時段、proof 和 review 依本票，操作卡在 `docs/deploy/ops28-jc93.md`。
- OPS-27：只改 OPS-26 專用入口、原生探針、控制清單、測試、交接與本計畫。U1 重現外層收到晚到成功回應仍 exit 0，修到保留原生收據但以 WAIT 結束。U2 傳遞手選版號，無指定時沿用同場證據，並在正式指標可證明開跑前即存在時讀出當時版號。缺證回 unknown。U3 將 OPS-25 proof 摘要按原 SHA 還原到開發機持久私有目錄，驗摘要保留原列及字元十六進位，交固定命令給 Assistant。依 repo checks 及真 P4 程式讀合成資料驗收。正式機唯讀由 Assistant 外層代跑，回退用本票前的入口與清單。
- OPS-27 第一輪修正：事後讀回與同場狀態只用來核對已證明的開跑版號。補了場次結束後換版的負件，沒有開跑證據就回 unknown。最後一份外層收據寫完才確認安全窗，跨窗改寫成 WAIT 並保留探針原件。
- OPS-26 第二輪審查：原共用入口與 OPS-25 封存清單均相符。補上同場歷史讀回原件，開發端核 control pin／stdout SHA，正式端核同一 attempt ID、finish 路徑與 SHA、讀回時間。後一場覆寫站台狀態後仍可用這份原件。探針回傳後至收據完成都需留在安全窗。原件缺失時保留 unknown，不能拿較晚狀態當基準。
- 2026-11-20 OPS-26：沿既有 outer-operate／readback 的正式身分與 SSH，新增專用唯讀入口。U1 釘住 OPS control manifest 與 JC-91 Git archive，按台北日期查 18:30 自然 full 的 start／finish，避排程及忙碌服務，僅解包到本次私有暫存。U2 以合成資料驗唯讀、選場次、WAIT_WINDOW 與 SHA 拒絕，保留原生 JSON 供 P4 私下讀取，由 Assistant 外層在審查後代跑。第一輪審查指出舊封存控制來源漂移及正式站台基準遺失。修正版用 OPS-26 專屬入口，保留原共用入口的 SHA，並依實體站台收據核對同一場次的基準。worker 不 SSH、不觸發排程。任何檢查失敗保留收據並停止，正式環境無須回退。
- 2026-11-18 OPS-25：本人已核准部署 JC-84 主線包 c6095094（source 33a720c），取代舊 4fab4336。沿用 imap-carry 流程，新增封閉的 OPS-25 profile；只改 imap-carry/**、本計畫、docs/deploy/ops25-jc84.md 與必要檢查入口。U1 核 1415 檔、9 新增／9 修改／0 刪除、27 個原生拒收路徑及真 helper 離線正負件；U2 新 restore point、stage／activate／verify／rollback-check，回退 22c2821 且保留政策 fdcff679；U3 下一次自然 18:30 full 與日報唯讀讀回、持久 handoff、proof／review／ready。所有正式操作與 shared-context check 由 Assistant 外層代跑；本機／宿主檢查留本票原始log；worker 不 SSH、不 sudo、不手動觸發任何 producer。正式寫入仍只在 :14–:26／:44–:56 並避開 publisher、timer、writer；控制或 SHA 漂移即停，失敗證據保留，不以部署等同恢復。
- [x] 核對 JC-84 封包並備妥接收與回退入口 {#ops25-receive}
  by: codex
  tech: 23:14外層shared-context PASS／revision139；真inspect stdout SHA與helper匯出一致，approved清單1249 bytes／10b68f5b已釘。實際helper離線接收原拒3／新拒0，27例外改bytes並重算manifest仍拒，bindings相同；九操作dry-run全不dispatch。最新續令限定11/19白天，入口09:14～18:20。舊包22:40已LOCAL_PUBLISHED/full且siteStatus新版，不能算新包成果；仍未部署、不ready，待最終checks與獨立審查。
- [x] 由外層部署並保全新還原點 {#ops25-deploy}
  by: codex
  tech: 11/19 09:14外層backup成功，point ops25-20261119T091404+0800-0fea66e7；worker核transport/stdout/stderr/source SHA、20份control bytes/mode/SHA、政策1593 bytes/998:998/0600/fdcff679及時段一致，runtimeChanged=false。現用包與政策未切換；已由真收據產生stage固定命令，待外層安全窗執行。R1在4b0a2ce記錄1/2、無findings；本輪只更新進度，不改已審部署來源。
  tech: 11/19 10:44外層stage成功，收據024408Z-c37161b3；worker核stdout/stderr/source/payload/manifest/delta SHA及27條例外、bindings、helper d1e7cd0b吻合，current仍51b3d69e；只完成放包與精確接收控制更新，尚未activate。固定三步命令已備於.tmp/ops25-commands-from-backup.json，外層逐條成功才往下；WAIT等時段、STOP保全收據，不自動rollback。
  tech: 11/19 11:14外層activate/verify/rollback-check三步成功；worker已核各transport/stdout/stderr/source SHA與point/control，candidate=c6095094、manifest304313f4、bindings兩值不變、政策fdcff679。rollback target/previousTar=51b3d69e、removePolicySha256=null、preservePolicySha256=fdcff679；只核可回退，未實際rollback。原件索引.tmp/ops25-deployment-verified.json。
- [~] 核自然地圖與日報結果並交付證據 {#ops25-proof}
  by: codex
  tech: 固定持久交接腳本.tmp/ops25-save-handoff.sh已備、未執行；只用四份部署成功收據與新backup保存ops25-handoff，命令指向主線，既存即停。15:44後早版、18:44後full與ledger唯讀腳本已備於.tmp/ops25-{readback,readback-full,ledger-readback}.sh；不手動觸發producer。持久交接、自然驗收、proof預覽、最終提交/R2/ready仍待，不把部署當恢復。
  by: claude（codex額度用完接手）
  tech: 11/19 12:01外層已存ops25-handoff；worker親跑verify-handoff得PERSISTENT_HANDOFF_HASH_MODE_COMMANDS_PASS（集合/SHA/0400/0500/pin/主線命令）。帳本daily timer為每日00:05 Asia/Taipei（後經18:44讀回更正：publisher每次也寫日報，首份不必等00:05）。待15:44早版、18:44 full與日報讀回，再proof/R2/ready。
  tech: 15:44外層早版讀回074415Z-62a882ff：15:10 attempt 006d642b LOCAL_PUBLISHED/critical-early，release 20261119-1510-e9fb9747、site current相同，17關全過；6781/2327 2026Q3、2883上季至12/3 policy fdcff679。ledger.service仍為部署前00:05 failed/exit1，timer next 11/20 00:05。待18:44 full與日報。
  tech: 18:44 full讀回104421Z-dbc22c0a：18:30 e4320f77 STOP G-DATA-03/C05/S3/1589「official universe removal lacks effective announcement」，fullAcceptance=false，site仍15:10早版；首敗照錄，1589判讀交P4/下一票。ledger讀回104423Z-dc59ca8b：首份日報7767b01a（15:10 sidecar推定）interrupted、adoptionRetryFailed=false、無ledger_failed。下一步checks/R2/proof/ready；verify-mainline合併後跑。
- 2026-11-18 OPS-23 唯讀補讀：18:30 full仍STOP G-CAL-01／S3，16:10與16:40為G-DATA-05，網站仍10/30；全部場次與原早版STOP已保留Proof。Assistant/P4要求本票新增固定probe，只讀三個指定attempt的finish／可選failure、16:10官方收盤CAS之21個關鍵股原值、18:30官方來源市場狀態與目前input-manifest evaluationDate；不取鎖、不執行Node／publisher、不連外抓資料、不落正式檔、不輸出研究全文。依時間窗關聯的索引明標推定，未保存的message/cause/marketStatus照實缺席，不拿最新raw冒充原場次。所有checks與正式probe由Assistant外層代跑；新commit最終ready仍需新增審查，先不ready，等待P4判讀是否另票修正。
- 2026-11-18 OPS-23 政策差異：stage／activate／verify 已成功，bindings符合、rollback-ready。組裝 `20261118T052410Z-11dc8bf2` 原工具 exitCode0/PASS，但本票三股全carry預期攔下；P4與Assistant確認6781／2327已有2026Q3、只2883沿用2026Q2至12/3是原核准子集，可以安裝，不再問本人。只補綁定此 assemblyId／policy SHA／receipt SHA 的明確確認旗標，保留原政策與operator receipt，不重assemble；REJECTED、非零、其他profile及來源過期仍拒收。新commit需外層checks與Assistant新增一輪最終審查，worker不SSH、不跑checks。
- 2026-11-18 OPS-23 stage 停點：12:44 inspect／backup 成功，point `ops23-20261118T124450+0800-55302c7d`；12:45 stage 因 `candidate_gate_paths` 停止，runtimeChanged=false，未切 release。U2 修正僅限精確 ledger/recompute-2027.mjs 路徑及固定 SHA、寫入前真 helper scope 驗證、保留首敗 stage-intent 的同點續作，以及新工具讀取舊已驗 backup 收據的明確相容門。外層匯出 control-15 原件後才確認完整拒收清單；checks 全交 Assistant。依 Assistant 最新續令目標改 18:30 前；P4 操作卡沒有 15:00 截止，新工具仍保留原安全窗口與 publisher／timer／writer／鎖門，另經外層 checks 及新增 xhigh review 才續 stage。不重 backup、不刪首敗證據、不放寬 package SHA 或目錄 scope。
- 2026-11-17 OPS-23 R2：e7cf0d5 外層完整host驗證rc0、API實值c7c194e7…MATCH；R2仍找到journal拆行與critical-early/full兩項major，已記錄2/2並接受。修成invocation/stream完整JSON重組及15:10早版、18:30full分開讀回，保留前次STOP／未完成且不跳slot，補source replay與consumer整合負件。新HEAD待外層checks及Assistant增加一輪；不在沙箱跑checks、未部署、不ready。部署截止15:10不變，full驗收需等自然18:30。
- 2026-11-17 OPS-23 bindings：5ead33e 外層兩項 regression 舊 FAIL／新 PASS、全套 checks PASS；候選 offline_binding_sha 失敗，整份腳本 rc1。已保存失敗 log／repro 副本。根因為 worker 將 canonicalJson 誤算成壓縮 JSON；依同一 code.tar 的兩格縮排＋尾換行重算，更正 implementation pin 並保存實際 API 回傳的交叉證據，完全相等門不變。新 HEAD 待外層重跑，R2 未使用、正式未變更。
- 2026-11-17 OPS-23 R1：88a6c6f 第一輪 fresh-eyes 找到兩項 major（timer 子程序 TZ 與 UTC parser 衝突；readback 跳過只有 start 的首輪），已記錄 1/2。修正兩項、補正負件及 restrictive umask 新候選 mode；同錯路徑舊／新 SHA 離線 repro、全套 checks 與精確候選入口一律待 Assistant 外層執行。通過後再用最後一輪審查，不在沙箱跑 checks；未部署、不 ready。
- 2026-11-17 OPS-23：依 P4 `22c2821` 操作卡部署 final-22c2821 帳本候選與缺件沿用政策。只改 `imap-carry/**`、`docs/deploy/ops23-filing-carry.md`、本計畫及必要測試入口；不改 P4／OPS-11 工作樹。U1 固定唯讀前置與封閉包核驗；U2 備份、stage、activate／07ae 回退；U3 私有暫存只讀組裝、核 SHA／dry-run 後防覆蓋安裝；U4 下一次自然發布同 attempt 與網站證明、proof。worker 不 SSH／sudo，正式命令由 Assistant 外層逐步執行。最新時段是 11/18 09:14 後、15:10 前；同錯兩次即停。U1 外層收據 20261117T134909Z-76fe93fa 已核 baseline／政策不存在、SHA 與 metadata；b3e8e98 外層 checks PASS，後續 checks 一律由 Assistant 跑。簽核時間已定 2026-11-17T03:12:37+08:00（P4 session cecabb9e）。U2～U4 工具及離線正負件已寫，待外層 checks／候選入口與 fresh-eyes 審查；正式變更尚未執行，不 ready。

## decisions
- 2026-11-22 OPS-37：雲端支出維持 US$0。沿 OPS-36 查五庫 Actions，不更動設定。先固定量測截點與計費口徑，再改 OPS 觸發條件，保留 PR 檢查名稱和路由。外層審核拒絕獨立測試分支，改用既有實跑紅綠收據測 Herdr 的離線判斷，再讀回 ready 建出的真 PR。PR 排隊沿用舊版。其他四庫只交可對固定版本套用的 diff、實際分鐘數與回退方式。完整帳單由本人在 Billing 核對，共用環境檢查交外層 Assistant 代跑。
- 2026-11-18 OPS-24：依 JC-71「維運下一步」1–6，只新增 `imap-ledger/*probe-adoption-retry.py`、`imap-ledger/test_adoption_probe.py`、`imap-ledger/ops24-references.json.in`、本計畫與 `docs/diag/2026-11-18-ledger-adoption-retry.md`；`scripts/check.py` 只掛入新離線測試。U1 凍結 3b0a86d 參照路徑與 SHA，固定 SSH／metadata／來源 SHA，先核 pending 同筆再查保存 root 的末端 fixture；U2 排程帳號的核心權限檢查、非秘密路徑、flat/events 對應事件及隔離正負測試；U3 Assistant 外層 shared-context check、安全時段正式唯讀收據，最後獨立 review、recipe proof 與 ready。正式不落檔、不取鎖、不執行產品模組；所有來源以 O_NOATIME 讀取，失敗只保留開發機收據。復原不需正式操作，停用本票 probe 即可；未取得 native 收據不得宣稱缺檔或根因已證明。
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
- 2026-11-18 OPS-22 R7 定案：P1 v3 真工作 run44238031012 在 static 有2項realpath／alias比對失敗，外層已緊急回退到曾完整綠燈run44164695982的v2。Assistant t1h0 明確要求工具也預設v2（PrivateTmp／TMPDIR=/tmp），保留CPU8-11／400%／12G／P1各2workers／第二實例／drain／清理；v3不再有啟用入口，只辨識舊unit及安全維護遺留物。沿U5收尾修manage／test_manage、README／handoffs與本計畫：先重現現役v2仍試建alias的失敗，再驗相同unit upgrade回already at revision、bytes與mtime不變、不建備份／alias或重建slice，另驗舊v3回v2保留原件。README移除v3安裝步驟並列明失敗，外層可選清理只動已驗ownership且空的歷史目錄，本票不執行；v4短runner root非symlink設計留後續。已加第7輪，最終提交完整checks／審查仍需外層；worker不跑sudo、服務或GitHub寫入。
- 2026-11-18 OPS-22 原生收尾文件：v2 下 P1 run44164695982 的三個 job 全綠，verify-local 在第二實例1833完成；v3 在9284a2b審查／完整checks通過後由外層排空停止、重套、兩P1真硬連結與71-byte socket probe、恢復六服務均通過。一般身分 stat -L 因 runner root 0700 失敗，外層 sudo 讀回六目標995:986／0700及六_work同device2064；僅修 README 的兩行只讀指令為 sudo -n，保留權限並同步 handoffs 目前狀態。原生前後原始輸出在本票 proof，不提交收據；新提交追加審查與外層完整checks仍待，v3真job與新採樣不由v2綠燈代替。worker不執行sudo、不重套服務、不改其他repo。
- 2026-11-18 OPS-22 U5 掛載點補充：本機 link(2) 與 systemd v255 namespace.c 顯示，兩個獨立 ReadWritePaths 會成為不同 bind mount，即使 st_dev 相同仍可 EXDEV。因此短 TMPDIR 採 root 擁有、目標固定的 alias `/mnt/data/ght/<代號>` → 該實例 `/_tmp-ops22`，實體目錄在原 runner root 內、ghrunner 0700；service 保留唯一 ReadWritePaths=自身 root，兩端解析到同一可寫掛載範圍，不放寬整顆資料碟。只接受有 root 意向紀錄、root 擁有且 readlink 目標逐字相符的這種 symlink，其餘 symlink 仍拒絕；清理直接走已驗證實體目錄，purge 解除 alias 再清本實例實體目錄，保留中斷重試能力。P1 的硬連結測試會 realpath 暫存，而 Unix socket 測試使用原 TMPDIR 字串，均需真服務範圍 probe 與新完整 CI 證明，st_dev 相等不代替硬連結成功。Moli DNS 失敗後以 GitHub connector 讀官方 systemd 原始碼；不執行 sudo 或掛載實驗。
- 2026-11-18 OPS-22 R6：CPU／2-worker 重跑 run 44097043307 已無逾時，Vitest 63 分鐘在 90 分鐘預算內，但 release-cwd-app-compat 的硬連結由資料碟 checkout 連到根碟 /tmp 時 EXDEV，仍不得 ready。Assistant t1h0 授權 TMPDIR 改為資料碟 `/mnt/data/ght/<代號>`（p1、p2、op、rs、p4、p3），每路徑不超過 20 bytes、ghrunner 0700、服務與 config 的 ReadWritePaths 涵蓋；PrivateTmp 繼續保護直接使用 /tmp 的程式，CPU8-11／400%／12G／兩 P1 各2 worker 均不變。沿用 ce-plan／ce-work 既有計畫：U5 只改本票 manage／cleanup／對應測試、README／handoffs 與本計畫。root 保護的短目錄意向紀錄先寫入控制區，再建立目錄，未知既有路徑／symlink／權限或裝置漂移拒絕；升級接受完整舊 v2 bytes，remove 保留、purge 依已知 ownership 清該實例，destroy 拒絕未知／未清短目錄。清理仍須全數排空停止，降權清短 TMPDIR 的已結束暫存、保留 0700 根目錄與保護名稱，舊 helper 保留而使用 v3 固定入口。正負測試涵蓋同裝置／硬連結、Unix socket、目錄隔離與拒絕漂移、生命週期、清理 dry-run／失敗傳遞；外層 exact checks、第六輪、閒置重套、同裝置與 socket 真 probe、新 P1 完整綠燈及新採樣仍為交付 gate。前兩次失敗與採樣分開保留，不跨 slice 重建合併計數，不改 P1 或其他 repo。
- 2026-11-17 OPS-22 R4：bac2986 無 blocker／major，1 minor 為測試硬編碼環境值 2，導致只調常數至 3 時不符文件所述 checks 流程。接受並修正，期望值跟隨常數，另明確跑 2／3 兩種設定；預設仍為 2，現役程式與原生設定未因此更動。worker 已先重現 3-worker 測試失敗，再驗修後預設與 3-worker 全 suite 通過；新提交須 Assistant 再加審查輪次與外層 exact-commit checks，不能沿用 bac2986 的第 4 輪放行。
- 2026-11-17 OPS-22 原生完整 CI 失敗後續：run 44046028791 的 verify-local 在 Vitest 逾時，不能 ready。Assistant t1h0 明確授權並增加第 4 輪：共同 slice 加 AllowedCPUs=8-11，CPUQuota=400% 不變；兩個 P1 service 由單一 VITEST_MAX_WORKERS 常數產生環境值 2，其他庫不設。P1 自己把測試設定改成優先環境值、否則 os.availableParallelism()，worker 不改 P1 repo。U4 只改本票 manage／測試、README／handoffs 與本計畫：保留 OPS-21、OPS-22 v1 及已知 2／3-worker v2 完整 bytes 的升級識別；備份按來源 hash 分開，不能撞掉第一次備份。正件驗兩 P1 環境、3-worker 調整、舊版升級及 live cpuset 採樣；負件驗未知設定仍拒絕。外層只在第 4 輪審過後依新 state 路徑 drain→停六服務／空 cgroup→upgrade→驗 EffectiveCPUs 與 Node 可用並行度→restore→啟動；保留這次失敗收據與前段資源採樣，重跑要另存採樣，不能跨 slice 重建合併計數。2-worker 是否能在 P1 90 分鐘步驟預算內完成仍待原生重跑，接近預算時可依 README 把常數改 3、重新檢查審查與閒置重套，不能用延長測試時間或改 workflow 換綠燈。
- 2026-11-17 OPS-22 R2 修正：原五／六實例收據保持完整；單一實例解除後，restore 以 --removed-instance 明示，必須先完整 API 讀回舊 ID 已消失、同名新 ID 已帶回原 labels，才略過舊 ID 並恢復其餘實例。清理中途刪除失敗由子程序非零向外傳遞、保留部分刪除 JSON，管理工具回 cleanupFailed=true／resumeAllowed=false，不因空間已恢復而重啟；觸發門檻限定 20..100 GiB，不得低於固定安全值。正負 fixture 見 ci-runner 三組測試；兩輪已用完，這份修正仍須 Assistant 增加審查輪次並通過後才可原生安裝／ready，舊 SHA 的 checks 不當成新提交結果。
- 2026-11-17 OPS-22：只改 `ci-runner/**`、`scripts/check.py` 與本計畫。U1 保留既有五實例的名稱／狀態，新增 `portfolio-dashboard-2` 映射到同一 P1 repo 與 labels，共用 400% CPU／12G slice；以已知 OPS-21 bytes 為唯一升級來源，核有效 FragmentPath／DropInPaths，未知 unit／drop-in 拒絕。U2 統一 `PrivateTmp=yes`、`TMPDIR=/tmp`。R1 找到 idle→stop 接單競態，Assistant t1h0 已核五庫路由均要求自訂 label，並授權外層先存原清單→清空自訂 labels→讀回→等 busy=false／無 Runner.Worker 連續 30 秒→停服務；維護後恢復原 labels，不取消 job、不改 workflow。流程詳見 README，不把歷史路由核對當永久保證。U3 全部服務與 config cgroup 空、當次 API 保持無自訂 labels／busy=false 才可升級及清理；根碟 15 GiB 或資料碟 20 GiB 門檻，先 dry-run 再明示刪除。只清已結束的 `_work/_temp`／checkout，以及至少 14 天沒有存取或變更的工具／npm／pip／Playwright cache；降權 ghrunner，拒絕 parent symlink／跨 mount／保護名稱，noatime 時保留 cache，HOME cache 掛載根只清內容。清後磁碟仍低於安全值即保持停止。R1 的 3 major／1 minor 均納入修正；本機正負 fixture 與完整 checks 不代替雙 P1 busy、verify-local、12G 採樣及真清理磁碟數字，缺件維持 Working，不先 ready 自動合併。回退第二實例沿 remove→遠端 ID／名稱消失→purge；worker 不執行 sudo、GitHub 寫入或服務操作。
