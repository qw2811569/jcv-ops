# OPS-17：正式監看部署，sender 關閉

目標是正式機持續記錄連續 STOP、資料日落後與心跳中斷，保留事故但不送通知。授權來自 OPS-17 brief 及本人 2026-11-16「三項照建議順序都核准」；正式步驟由 Assistant t2d 執行。P4 程式原件、publisher、wrapper、site、帳本、P3 broker 不在可修改範圍。

沿用 JC-53 `2026-11-15-production-monitor-handoff.md` 與 OPS-11 的固定 SSH、metadata 身分核對、鎖、回復點、讀回及 WAIT_WINDOW 慣例；本頁只補維運執行單位，不另立產品契約。

| 單位 | 邊界及前提 | 正負驗收／回退 |
| --- | --- | --- |
| U1 現況 | `imap-monitor/inspect.py`、固定外層入口；當前環境 check | 系統及既有 user unit、drop-in hash、socket metadata；不送 socket request、不啟停、不取 producer lock。無現況收據不宣稱從未安裝 |
| U2 安裝入口 | `imap-monitor/`；固定 tar／manifest；只限監看五個 unit、專用程式與 state | stage 核閉合 manifest、型別、mode、SHA；activate 用 WorkingDirectory＋相對入口、sender disabled；碰到外來路徑、drop-in、UID 衝突或非安全時段即停。復原保留 journal/outbox/flock |
| U3 驗收 | Assistant 在審查後執行固定入口 | timer 有下次觸發；真 poll／heartbeat 輸出與 state；事件存在且無 live flags、沒有送出。主服務與 producer ACL 前後相符。失敗保留收據並停止前進 |
| U4 交付 | 本 repo 檢查、獨立 Herdr review、recipe proof | `python3 -B scripts/check.py`；隔離正負控制測試；proof 區分離線、正式、尚未證明；review 後才交 t2d activate。Herdr ready／自動合併不等於本人接受或通知驗收 |

本工作樹起始乾淨，沒有本 repo 專屬 AGENTS.md。codebase-memory 現有 102 個 project 沒有 jcv-ops 的適用索引，直接讀 OPS-11 原碼，不寫共享索引。

共用環境：worker sandbox 原命令因 `.shared-context.lock` 唯讀失敗；Assistant t2d 當輪代跑 `shared-context.py check` 回報 PASS，revision 139、state SHA256 `bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba`。這是外層代跑收據，非 worker 自跑 PASS。

候選：P4 `3b0a86d`，tar SHA256 `f22e38ab7308a11ada603a58f006d8028a2d61992fb11af23e4ee782318e994f`，manifest SHA256 `bde444035e44aad56eeea9c9023ac1788b5a93a0155d492f0478641e88420c87`，564 個內容檔。不在正式機 install/build，不碰 `/opt/jcv-imap/current`。

## 固定入口與回復點

目前入口只接受既定 action 及形如 `/opt/jcv-imap-monitor/backups/ops17-20261116-sender-disabled-v1` 的回復點。它不接受任意主機、SSH options、遠端命令、程式包或秘密路徑。

唯讀：先 `python3 -B imap-monitor/build-control.py --inspect` 產生 `.tmp/ops17-control-manifest.json` 與 SHA，再 `python3 -B imap-monitor/outer-operate.py inspect --expected-control-sha <inspect manifest SHA>`。收據寫 `.tmp/ops17-operation-receipts/<UTC>-<nonce>/`，包含 stdout/stderr 指紋與 SSH exit。傳輸只使用讀入一次並核 SHA 的同一份記憶體 bytes，不在驗後重讀。盤點包含系統 units、chenkuichen 的 user manager 與即使 manager 停止時的固定 user unit 安裝目錄；不宣稱盤點所有其他帳戶。

部署：先 `python3 -B imap-monitor/build-control.py` 產生 `.tmp/ops17-deploy-control-manifest.json` 及其 SHA；該 SHA 必須綁當輪審查過的 bytes，再交 Assistant 用：

```sh
python3 -B imap-monitor/outer-deploy.py stage --restore-point /opt/jcv-imap-monitor/backups/ops17-20261116-sender-disabled-v1 --expected-control-sha <reviewed manifest SHA>
python3 -B imap-monitor/outer-deploy.py activate --restore-point /opt/jcv-imap-monitor/backups/ops17-20261116-sender-disabled-v1 --expected-control-sha <same SHA>
python3 -B imap-monitor/outer-deploy.py verify --restore-point /opt/jcv-imap-monitor/backups/ops17-20261116-sender-disabled-v1 --expected-control-sha <same SHA>
python3 -B imap-monitor/outer-deploy.py rollback --restore-point /opt/jcv-imap-monitor/backups/ops17-20261116-sender-disabled-v1 --expected-control-sha <same SHA>
```

- 每個 action 在任何正式盤點前就設整體 monotonic deadline，取 action 預算與下一個排程安全邊界的較早者；controller 與 inspect 子程序一律只用剩餘秒數，release／tar 逐檔驗證也會檢查期限。到期回 `WAIT_WINDOW`／75，盤點子程序非零或自身逾時即 STOP，不接著試下一個 unit；不會長時間持有 producer locks 跨過安全時段，無論成功、失敗都在 `finally` 關鎖。stage 的 SSH 封包先讀完、尚未取得 producer locks，才進入有期限的正式盤點。
- `stage`：核正式 metadata、現場 unit／user unit／socket／ACL、既有 IMAP runtime Node 版本／owner／mode／SHA、主流程空閒與窗口；取得既有 deployment/run lock。固定使用 `/opt/jcv-imap/runtime/bin/node`，要求版本至少 22，不能回落到系統 Node 20。盤點失敗或不完整即 STOP。只接受尚無監看、state、reader runtime 的初裝狀態；其他現況停止，不覆蓋。驗 tar 後只寫獨立監看 release、baseline、stage intent、staged receipt，不安裝主程式或建置。
- `activate`：再核同一來源、baseline、時段與鎖；建立專用系統帳號／群組，記 UID/GIDs；專用 monitor group 有其他使用者即拒絕，monitor UID 也必須沒有其他 passwd 帳號共用；不變更既有 broker 群組的成員。只裝五個監看 unit、專用 state 與 monitor current。三個 service 均用 WorkingDirectory＋相對 CLI。兩個 monitor service 封住 producer 並取得獨立唯讀 `/run`；main 只額外 bind reader，heartbeat 沒有 runtime bind，兩者皆無 live flags。reader 啟動後最多等 15 秒確認服務存活與 socket／父目錄身分；再實跑 poll、heartbeat，核 state、journal 的 `sender=disabled` 及 namespace 負控，再 enable 兩個 timer。
- `verify`：重核 current 固定指向、完整 manifest／package bytes／mode／root owner、unit bytes、隔離、心跳新鮮度、outbox 無 sent/mock-sent/dispatching/unconfirmed、兩個服務真輸出與 timer 下一次觸發；reader-unavailable 不當成功。保存實際 active/event IDs，不清 pending 事件。穩定 producer 設定先與核定 baseline 比對，會自然變動的 site current／status 則比對本次唯讀操作前後，不拿部署前的舊 hash 阻擋正常更新。
- `rollback`：只接受本次 activation intent；先停用兩個新 timer，當輪未完就停止前進、等待收尾後重跑。核已裝 unit 完全等於本次 bytes，停三個 service、撤回本次 unit／monitor current，恢復原本沒有監看的狀態。保留 release、UID/GIDs、兩份 state、outbox、namespace／IDs、heartbeat、monitor.flock inode 及 system journal。不重啟不認新事件的舊監看；不刪 foreign socket、producer 鎖或資料。stage 失敗僅留候選／收據，不會啟用服務。

所有正式 action 都避開現場 producer timer 的前後八分鐘，並保守避開 watchdog 每小時 :05/:35、平日 15:00–16:45 整段及 18:30/20:00/22:40，以及 11/16 OPS-11 16:47、17:07、17:37；activate 另預留八分鐘完整操作預算，其餘各留 90–120 秒，不能只在入口剛好安全就跨入禁區。**Assistant 必須先完成或退回 OPS-11 C09，再開始本案 stage／activate，不能交錯兩案 phase**；16:47 是已知開始點，不猜它的結束時間。共用 deployment lock 仍會拒絕現場交疊。busy、鎖忙或窗口衝突回傳 `WAIT_WINDOW`／75，由 Assistant 等窗口再重跑，不請本人決定。每次操作前後 producer／site／wrapper／帳本 unit 指紋、ACL、P3 sender socket metadata 不同即 STOP；verify／rollback 另在動作前核穩定設定基準，拒絕與其他部署混用。保留收據，不補修主流程。

兩個原候選 service 在 sender disabled 且有事件時會用 exit 2 表示待送；安裝副本加 `SuccessExitStatus=2`，讓 systemd 表示 poll 已完成，同時原 JSON／outbox 的 notificationPending 繼續保留。這不是通知成功。sender 隔離改用 `TemporaryFileSystem=/run:ro`，因此 host 稍後建立 socket 也不會穿入這個獨立 `/run`，不依賴缺路徑時會被忽略的 optional InaccessiblePaths。每輪 ExecStartPre 實讀該 service 的 `/proc/self/mountinfo`，必須證明 `/run` 是唯讀 tmpfs 且 sender 路徑不存在，才輸出 `sender-isolated` 並准許 poll；正式驗收要求 journal 真有此輸出。P3 本身不變；未對正式 broker 做稍後建 socket 的故障注入。兩個 timer 與 P4 程式原件不改。

## 驗證狀態與界線

本機 `python3 -B imap-monitor/test_control.py`：首版 10/10；R1 修正 17/17；依正式讀回調整 runtime／ACL 後 22/22；R2 後 24/24；R3 後 31/31 通過。涵蓋窗口、SHA 漂移、scope、失敗 exit 保留、回退保留事件與鎖 inode、operation deadline、讀回失敗 fail-fast、鎖釋放、唯一 UID；都是隔離 fixture，不是正式證明。已用核定 tar 重新驗 SHA／逐檔 mode／閉合清單，並對解包副本的三個 entry 執行 Node import，均成功；沒有執行 sender 或 poll。

開發機對舊 `/usr/bin/node` 版 unit 跑 `systemd-analyze verify`，exit 1，原因是此機沒有該絕對入口。其後正式讀回確認系統 Node 20，不符合候選契約，所以三個監看 service 改用既有 IMAP runtime；沒有改動或安裝 runtime，本機 PATH 的 node 也不冒充正式入口。stage 先核實際版本與 root 控制，缺失即停。

專案 `python3 -B scripts/check.py` 在 sandbox 曾通過語法檢查、但 Node workflow test 子程序 exit 1；提權重跑未取得結果。t2d 對 `dcd7eff` 代跑的 rc=0、`jcv-ops checks PASS` 是舊版外層收據，SHA256 `9d874e6d7971ef24d65c9cfac31fc85d6d5898a2c0ddd34c8efe719c20498fb7`。R3 修正最終 commit `1480c81fa9b744efaa07e0aa0579795d3d952c8d` 的完整 repo checks 已交 t2d 補跑；worker 本地 31/31、AST 及 `git diff --check` 通過，不冒充外層 PASS。

## 2026-11-16 首次正式唯讀收據

Assistant t2d 執行固定 inspect，rc=0、SSH exit 0、`READ_ONLY`，metadata 核為 `jcv-dev`／`jcv-dev-joyce-20260605`／`6713727124463636319`。UTC `2026-11-16T08:02:05.747012+00:00`（台北 16:02）。本機收據 `.tmp/ops17-operation-receipts/20261116T080202Z-acb6919c/`，stdout SHA256 `e353f17c3ab290871e3b1426e5e32bcc2ef02537e83b0374bf1a9b6971a0f521`，stderr 空；worker 是讀回收據，不冒稱自行連線。

- 五個 monitor／heartbeat／reader unit 都 `not-found`；專用程式、兩份 state、reader runtime 皆不存在。系統與 chenkuichen user manager discovery exit 0，user installedUnits 為空。此範圍是**目前未安裝監看**，不是已安裝但 disabled；不能由現況倒推所有歷史時刻。
- `/run/jcv-imap-alert` 也不存在；沒有 broker socket／送出證明。ledger 四個 unit not-found 與 t2d 回報 OPS-11 已回退一致；本案不重裝帳本。
- 系統 `/usr/bin/node --version` 是 `v20.20.2`。依 OPS-11 既有 runtime 慣例，改用 `/opt/jcv-imap/runtime/bin/node`；版本及 bytes 不猜，會在 stage 前直接讀回、核 root 控制與至少 v22，並保留到後續穩定指紋比較。
- `getfacl` exit 127、空 stdout 只表示工具缺席，**不是 ACL 檢查通過**。現改以標準庫直接讀 kernel 的 `system.posix_acl_access`／`system.posix_acl_default` bytes，記 presence、長度與 SHA，加上 UID/GID/mode；只把明確 ENODATA 當無此屬性，其餘錯誤都拒絕 stage。舊 getfacl 結果仍保留資訊欄，不另裝套件，也不修改 ACL。
- publisher 在此收據為 failed、網站 current 是 `20261030-2000-df56be70`。這不是 packet 的資料日，也不是監看已偵測的事件；正式連續 STOP／資料落後仍要等 reader＋真 poll 讀取驗證。

PID1 的 `ExecStart`／`ExecStartPre` 自帶 PID、起訖時間與 exit 結果。設定指紋會先排除這些 invocation 欄位，實際 argv／unit/drop-in bytes 仍核對；所以正常排程不會因新的 PID 被誤判為設定漂移。

## R1 獨立審查與接續

指定 Codex `gpt-6.1-sol`／max child reviewer 審查 `301fbfe9da115fa477e473c2bad7280f16fbd90b`，6 major、0 blocker/minor；已用 `herdr-task reviewed` 記錄第 1/2 輪。六項全數接受，修正對應如下：

| Finding | 修正與驗證邊界 |
| --- | --- |
| hash 後二次讀檔 | 兩個外層入口改傳同一份 verified bytes；並行修改反例測試通過 |
| 盤點失敗當初裝 | system/user discovery 必須 exit 0；無 manager 也查固定 user unit 目錄，缺盤點即 STOP |
| Type=simple socket 競態 | 有期限等待、檢查 service PID 與 socket／目錄 UID/GID/mode，錯身分或失敗即停 |
| 自然更新誤判越界 | verify／rollback 改用當輪前後快照；穩定設定另先比核定 baseline，不在撤回後才發現漂移 |
| verify 漏驗 current／release | acceptance 必經固定指向、完整 tree／manifest／mode／owner；無驗證不可成功 |
| optional sender 隔離遇缺路徑失效 | 獨立唯讀 `/run`、只 bind reader、native ExecStartPre mountinfo／absence 輸出；實際 unit 負控尚待 t2d |

reviewer 親跑：唯讀語法檢查（48 Python／6 shell／5 JavaScript）、`git diff --check`、7 項不寫檔控制案例、上述邏輯反例、核定 tar／manifest／564 個內容檔及三入口 import。worker 的 10/10 與 t2d 環境 PASS 由 reviewer 列為作者資料；完整 repo checks、其餘需暫存檔測試、正式現況、部署、namespace native 與自然 timer 尚未由 reviewer 親跑。不把外層既定尚待步驟列為已完成。

## R2：兩項 major 修正

第 2/2 輪受審 `ba6dfa88b2e00c593bce1f38bd295c68b3c9bfd3`：2 major、0 blocker/minor，已 recorded；本輪未通過，不可部署。兩項都接受：

1. runtime version 由 command 的 tuple 落盤成 list，導致 activate／verify／rollback 即使無漂移也 STOP。command 的所有出口現統一為 JSON 原生 list；補落盤 roundtrip 案例。同一支 `.tmp/ops17-json-roundtrip-repro.py` 修前 exit 1、修後 exit 0，log 分別為 `.tmp/ops17-json-roundtrip-before.log`／`after.log`。
2. reader listen() 在 UMask=0007 下先產生 0770 socket，之後非同步 chmod 0660。wait_reader 現在先驗服務存活；只把身分及父目錄全符、mode=0770 視為合法初始化而繼續期限內等待，只有 0660 才成功。錯 UID/GID/type、其他 mode 或服務死亡仍拒絕。同一支 `.tmp/ops17-reader-init-repro.py` 對 R2 Git 原碼 `--before` exit 1、對修後原碼 exit 0；補死亡 reader 不得因殘存 socket 成功的案例。

這兩份 repro 都是明確 synthetic subprocess／metadata fixture，證明控制邏輯修正，不是真實正式 runtime 或 Node socket 的負控。本機完整控制檔現在 24/24 通過；最終 HEAD 的 repo 全套及修後獨立複審仍待外層。

R2 reviewer 親跑 19/19 不寫檔案例、兩項邏輯反例、九檔 verified bytes 單次讀取、嵌入的 namespace JS 語法、全 repo 語法／diff、核定 tar 全部內容，並讀回核對 t2d 首次 inspect 與 dcd7eff 全套 checks 指紋；沒有把它們當最終 HEAD native。兩個 child reviewer 都已結束。

## R3：安全窗口 deadline 與 UID 唯一性

reviewer 對 `c6bc0a3358c4f5ca0b54240532a164191fb6aee4` 找到兩項 major，已記錄第 3/3 輪，詳見 `.tmp/ops17-review-r3.txt`：

1. stage 的入口窗口檢查沒有涵蓋整個 action。合成盤點在 17:24:59 開始、15 次 systemctl 各可花 45 秒，會越過 17:35 watchdog。`1480c81` 加入 action 整體 monotonic deadline，以 action 預算與下一個安全窗口邊界較早者為限；controller／inspect 子程序、tar／release 逐檔檢查都用剩餘時間。stage 封包在鎖外先讀；盤點失敗即停；action 失敗由 `finally` 釋放 producer locks。新增 deadline、fail-fast 與鎖釋放測試。
2. monitor 帳號原檢查只排除共用 primary GID，可能與外部帳號共用 UID。新增 passwd UID 唯一性檢查及衝突反例測試。

本機控制測試 31/31、Python AST、diff check 通過。Assistant 外層 checks 尚待新 HEAD 收據；brief 最初 review 上限 2，Assistant 已加到 3，主責不能自行開第 4 輪。通過外層 checks 後，請 Assistant 再加一輪，由 fresh-eyes 審 `1480c81`；修後複審通過前不 stage／activate／ready。仍須先完成／退回 C09，並按正式現況重算安全窗口。正式輸出留在 `.tmp/ops17-operation-receipts/` 與同一份 recipe proof，不提交秘密／完整 journal，也不另開跨月交接。

尚未證明：IMAP runtime 與 kernel ACL 的新版 native gate、現場連續 STOP／資料日事件、實際安裝與自然觸發、真 sender／手機收訊；最後兩項不在本次授權內。實際結果放 native 收據與 proof，不預填部署成功。

## R4／R5：template 盤點與 linked configuration

R4 審查 `808e3fc` 發現：正式盤點內的 `jcv-unit-failure-alert@.service` 是沒有 instance 的 template，對它執行 `systemctl show` 會被拒絕，造成 stage fail-fast。`21d6623` 將 abstract template 改為盤點 unit 檔與 drop-in，具名 instance 仍查有效執行狀態；同一個隔離 fixture 對修前回失敗、修後通過。R4 另列 reader 15 秒期限沒有約束兩次內部 show 的 minor；整體 action deadline 仍有效，這項保留、不擴大本輪修正。

Assistant 對 `21d6623` 的完整 repo checks 代跑 exit 0，log `.tmp/ops17-checks-21d6623.log` SHA256 `a990f6d0110ec9e4137abec015b4823c5a4e2438cac8b970048d1e4fae5122a9`。這是修 linked configuration 前的收據，不能代替本輪最終 HEAD 檢查。

R5 只審 `808e3fc..21d6623`，1 major：template 為 symlink 時只記 target 字串，目標檔的 bytes 漂移不會進 `protected()`。兩輪都已透過 Herdr 記錄，報告節錄在 `.tmp/ops17-review-r4.txt`／`ops17-review-r5.txt`。本輪新增解析後目標 metadata／SHA；缺檔、讀取失敗、錯誤型別或解析失敗都停止，`/dev/null` 的標準 mask 則記實際字元裝置身分。linked drop-in 目錄與其 child symlink 也讀回目標，不再略過。

同一組三個隔離檔案反例：目標 ExecStart 變更、broken link、linked drop-in 內容變更，修前 3/3 失敗、修後 3/3 通過；真實輸出 `.tmp/ops17-r5-links-before.log`／`ops17-r5-links-after.log`。完整控制測試 36/36 通過，另含 `/dev/null` mask。這些只在 TemporaryDirectory 操作，不呼叫正式機／systemctl 或通知，不是正式設定漂移的故障注入。

第 5/5 輪已用完，修後 commit 仍需 Assistant 新增複審額度及補跑完整 checks；尚不 stage／activate／ready。正式安全窗口、C09 完成或回退前提與原回復點不變；部署來源 SHA 必須在最終複審後重新核對。

## 19:44 stage 通過、20:13 activate 在 baseline gate 停止

Assistant 對 `2e561c4` 代跑完整 checks PASS，log SHA256 `1cdd157d62cce98a37bd40f20a493ff755d05c4d952db9659d9df0dd804b9a61`。R6 只審 `21d6623..2e561c4`，沒有 blocker／major／新 minor，已記在該 commit；既有 reader deadline minor 保留。報告節錄 `.tmp/ops17-review-r6.txt`，不能當作後續修正的審查。

- 19:30 stage：`WAIT_WINDOW`／75，沒有進入 stage 寫入；收據 `20261116T113034Z-b6b825a0`。
- 19:44 stage：`STAGED_SENDER_DISABLED`／0，收據 `20261116T114400Z-fe88bc9d`，stdout SHA256 `ab149e914d8e3f78bb017067c2ae1d1192df665461fac26b2410c2b6f30fad4b`。正式 IMAP runtime `v24.13.1`、trusted true，kernel ACL exit 0，核定 tar／manifest／564 檔通過；只完成獨立 release 與 v1 回復點的 stage。
- 20:13 activate：`STOP`／1、`baseline_changed_restage`，收據 `20261116T121303Z-fa4fb1a1`，stdout SHA256 `37e5a2b675c667e2054b49cb813c348bf9bb308797bef3448778e7c4e73f0676`。程式停在 `save(activation-intent.json)` 之前，因此這次沒有寫 activation intent、帳號、state、unit 或 monitor current；先前 stage 保留。verify 未執行。沒有 activation intent 不執行 rollback；正式 unit/state 的新唯讀讀回尚待外層確認。

原因是 activate 跨階段對整份 protected baseline 比對，包含主流程會自然更新的 `/srv/jcv-imap/site/current` 與 `status.json`。Assistant 回報中間 20:00 主流程有執行；現有 STOP 收據本身沒有逐欄差異，不能斷言正式當輪只有這兩項改變。修正為跨 stage→activate 只比較 `stable=True`，與 verify／rollback 一致；activate 仍用新快照進入 `acceptance(before)`，該次完整前後比對不放寬。

新增直接呼叫 activate 的隔離反例：正常發布修前回相同 `baseline_changed_restage`、修後可到首次 intent 寫入邊界；六種穩定設定／sender 漂移仍在首次寫入前拒絕；操作中 site 變動仍拒絕。輸出 `.tmp/ops17-baseline-before.log`／`after.log`，完整控制測試 39/39。測試用 mock 在首次寫入前終止，不是正式安裝證明。本輪最終 HEAD 仍需外層完整 checks 與新增 R7 複審。

修後重試採新回復點 `/opt/jcv-imap-monitor/backups/ops17-20261116-sender-disabled-v2`，保留 v1 與失敗收據。建議在同一個安全窗口依序 stage→activate→verify，每步 exit 0 才繼續；本日若即時窗口仍符合，20:44 開始，verify 可接在 activate 完成後。所有時間仍由現場 timer／PID／鎖與固定入口 gate 決定，75 等待、其他非零停；不跨 22:40 主流程預排硬跑。

## 20:44 v2 半安裝：preflight 讀回修正與同點續作

`3ff503a` 完整 checks 外層 PASS，log SHA256 `7630951500cfc496d793cfbb24438622756057912be8a01c26532bc9d2d0453d`；R7 沒有 blocker／major／新 minor，已記錄。20:44 v2 stage 成功，收據 `20261116T124400Z-a841d1b6`；activate 在 `sender_not_isolated` 停止，收據 `20261116T124404Z-665af1b6`、stdout SHA256 `13f6032dbff8566801f8b4cbae42649d4759163f44f4099482b808a686b4f464`。

20:49 固定 inspect 收據 `20261116T124954Z-7bc979e7` 核實三個 service 均 loaded/inactive、MainPID/ControlPID=0、ExecMainStartTimestamp=n/a，兩個 timer inactive/disabled，sender 與 reader runtime 不存在。這是已寫帳號／state／五個 unit／monitor current、但從未啟動的半安裝，沒有 poll、heartbeat 或通知。三個 service 落盤 SHA 都與受審 ASSETS 相同、沒有 drop-in；兩個 monitor 的 TemporaryFileSystem 正好 `/run:ro`，namespacePreflight=true，只有 senderPathPreflight=false。不能將這個 STOP 解讀為發現 P3 broker。

讀回程式的 dict 只留下重複 `ExecStartPre` 最後一列，漏掉前一個 sender path test。現改為彙整全部 pre rows 計算兩項 preflight；保留舊最後一列 `ExecStartPreSha256`，避免既有 baseline 因讀回 schema 升級誤擋，另輸出完整列的 SHA 與 Count。完整 unit/drop-in bytes 原本就各有 SHA，且本案安裝 unit 必須逐字等於 ASSETS。相同多列回傳 fixture 修前失敗、修後通過；新版正式 Count／兩項判定仍待外層讀回。

正式 BindReadOnlyPaths 讀回 `/run/jcv-imap-reader:/run/jcv-imap-reader:rbind`，因此另修正下一個 gate：主監看只接受相同 source/target 的這個唯讀序列化或原短式，heartbeat 仍只能空白。外來 source、target、額外 bind 全拒絕；沒有放寬 sender namespace 或 live flags。

同一個 activate 入口可續作 v2，但只接受完整的本案 pre-start 狀態：staged／activation-intent 的 candidate、unit 清單、ASSETS 相符；既有帳號／群組只能查驗，不建立或更動；UID/GID 與 identities 收據一致；完整 release／unit／sandbox 重核；三服務從未啟動、timer disabled、reader runtime 不存在，兩份私有 state 的 UID/GID/0700 正確且仍空白，沒有 first-poll／activated／rollback／resume 標記。所有檢查通過後才保存 resume-intent，接續原本的 reader→poll→heartbeat→acceptance→enable timers；不重寫 unit/current、不清 state。不符任一條件即停，不自動改成重裝。若續作也失敗，保留收據並判讀或執行同點 rollback，journal／outbox／UID/GIDs／flock 保留。

完整本機控制測試 44/44，包含多列 preflight、native bind 格式、禁止續作時建立帳號、完整未啟動半安裝正件，以及已啟動、timer 已啟用、reader runtime、state 非空、階段標記、UID/mode、candidate、ACL 漂移的首次寫入前負件。正式仍未啟動，本輪新 HEAD 待完整外層 checks 與新增 R8 複審；R7 不涵蓋此修正。建議審過後 21:14 於現場允許的窗口，只重跑 v2 activate，再 verify；不用重 stage 或刪除 v2／state，不動 P3 broker。

## R8：共同啟用函式與 user-unit 排他修正

Assistant 對 `5523612` 的完整 checks PASS，log SHA256 `28efb7084f5fc9cecab7d5d319246a5a30fee428e20abe23200ea2617b5cab0a`。21:13 新版正式 inspect 收據 `20261116T131340Z-3bbb6827` 核對兩個 monitor service 均為兩項 preflight=true、Count=2；reader／timer 的 false/0 是預期值。三服務仍未啟動、timer disabled，sender／reader runtime 不存在。只讀 probe 已證明多列漏讀修正，但不代表啟用成功。

R8 審 `5523612` 找到兩項 major，已記錄第 8/8 輪：共同 `finish_activation` 漏傳 identities，會在 reader start 後 NameError；續作漏了既有 user monitor／reader 排他檢查。這版沒有交正式續作，現場仍是未啟動的 v2 半安裝。完整 findings 節錄 `.tmp/ops17-review-r8.txt`。

本輪明確把已驗證 identities 傳入共同函式，首次啟用與續作均使用該參數；把既有 system/user discovery 完整性與 user monitor 排他條件抽成共用檢查，初裝與續作都在首次寫入前執行。沒有放寬 root unit、身份、state、phase 或 sender 隔離條件。

測試改為實際執行共同 finish 函式，只 mock 外部 service、readiness、acceptance 與收據 I/O；首次啟用及續作都驗到 reader→poll→heartbeat→enable timers 和最終收據。修前同流程出現 NameError，修後通過，輸出 `.tmp/ops17-r8-before.log`／`after.log`。另用相同、finish 皆 stub 的 user-conflict gate fixture 排除 NameError 干擾：修前 user 安裝／live reader／盤點不完整五件未拒絕，修後全在寫入前拒絕，輸出 `.tmp/ops17-user-exclusion-before.log`／`after.log`。這些是隔離控制證據，不是正式 service 執行。

完整控制測試 46/46；新 HEAD 全 repo checks 與新增 R9 仍待外層。審後建議 21:44 的安全窗口使用同一 v2 activate→verify；既有 unit/ASSETS/inspect 封包沒有改，無須重 stage，仍以現場 gate 為準。驗收結果留原生收據與同一份 proof，尚不 ready。
