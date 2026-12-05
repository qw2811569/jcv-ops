# OPS-53：reader 在 macOS 的離線驗證

兩段：

- **第一階段（PR #66）**：只驗平台邊界（`reader_boundary.py`），不是 reader。測試裡的
  `FIXTURE_REQUEST` 只是 4 bytes 觸發字，不定義 wire protocol。
- **續段（本節之後的「reader 移植」）**：按 HA 核准的固定封存，原樣收入上游 reader 原碼。
  wire format、指令、讀取範圍與讀取順序沿用上游；macOS 這邊補上 #66 的防禦邊界：peer UID、
  fd-relative 來源、socket 生命週期、期限、sandbox，另外加上可信的啟動入口、程式樹與 runtime。

monitor／heartbeat、ledger-export、launchd 安裝都不在這兩段。

## reader 移植（續段）

### 來源與釘選

| 項目 | 值 |
|---|---|
| 來源 | HA 唯讀收據 `done-jcv-ops-ops53-source-intake.md` 點名的 monitor release `a9eb8d72…36e7ae` |
| manifest | SHA-256 `4c7b1fbd058536809be1adbd21751fb115f150d6c5b2eda0328db5a4262cb8e5`，`imap.monitor-package/v1`，564 項 |
| baseCommit | `6d09874ca91a5fb326236d14dd1997f5e2ae9dfe` |
| 收入範圍 | `scripts/imap/monitor-reader.mjs` 依 manifest `imports` 的遞移閉包，共 17 檔，放在 `upstream/`，路徑與封存相同、bytes 未改 |
| npm 依賴 | 不從封存複製 node_modules。`upstream/package-lock.json` 的版本、resolved、integrity 取自 manifest `npm`。`npm ci --ignore-scripts` 裝出的 537 檔，與 manifest 的 node_modules 項逐檔 SHA 相同（摘要寫在 `PIN.json`） |
| 只登錄不收入 | `scripts/imap/monitor-deploy/contract.json`、`scripts/imap/units/jcv-imap-reader.service`（SHA 記在 `PIN.json` 的 `referenced`） |

每份收入的檔都從封存逐層 `lstat`，不跟 symlink，確認是一般檔，再核 path、大小與 SHA。
`reader_launch.py` 每次啟動前也重核一次（`verify_upstream`）；原碼或依賴不同就拒絕啟動。

**baseCommit 的測試不能沿用**。jcv-courses `6d09874c` 沒有 `monitor-reader.mjs`；
`production-monitor.mjs` 和多數閉包檔的 bytes 也與封存不同。`scripts/imap/{monitor,production-monitor}.test.mjs`
測的是舊版，而且要 import 閉包外的 fixture（`test/core-fixtures.mjs`、`pipeline/assemble.mjs`、
`pipeline/publish.mjs`）。收入這些等於擴大匯入，所以本段改用合成資料驗原契約。覆蓋差距見下。

**依賴範圍佐證（R1 minor）**：R0 曾讀過封存內 `node_modules/ajv/package.json` 的 `dependencies`
欄位一次，超出施工單列明範圍；這項差異保留在 PR 紀錄。R1 改用允許來源補證、不再讀封存
node_modules：`npm view ajv@8.20.0 dependencies dist.integrity`（registry）給出同樣四項範圍與同一
integrity；`npm ci` 裝出的 `node_modules/ajv/package.json` SHA-256 `1f9033ee…7989`（4405 bytes）等於
manifest 的同名項。

### 架構

Node 取不到 kernel peer UID，也沒有 `openat`，在上游 Node 程式內守不住 #66 的邊界。所以：

| 元件 | 角色 |
|---|---|
| `reader_entry.pl` | 直譯器啟動**之前**的入口，由系統的 `/usr/bin/perl` 執行（只用核心模組與系統的 `ls`／`df`／`mount`）。先驗 Python 本體、整棵 runtime 前綴（owner／mode、`ls -e` 看延伸 ACL、檔案系統所有權、symlink 實際目標在樹內、摘要），以及要執行的 Python 檔（service：bootstrap；client：helper 三檔），驗過才 exec |
| `reader_bootstrap.py` | 只用標準庫。以 fd 再驗一次直譯器（kernel 回報的執行檔）、runtime 前綴、node、整棵程式樹，驗過才 exec `reader_launch.py` |
| `reader_launch.py` | 啟動邊界與監督程序：配置與隔離、卷、socket、sandbox 自我檢查、worker 就緒、bind；啟動服務子行程，證明端點身分後才就緒；負責所有收尾（不刪端點） |
| `reader_service.py` | socket 端點：收送前核 kernel peer UID、wire format 照上游、共用絕對期限加 watchdog、鎖存停止條件 |
| `reader_source.py` | 每一個上游檔案系統呼叫對應的 fd-relative 操作（讀檔直接用 #66 `SourceRoot.read`） |
| `reader_worker.mjs`＋`reader_fs_hook.mjs`＋`reader_fs_shim.mjs` | sandbox 內執行上游原碼。只把 `production-monitor.mjs` 的 `node:fs/promises` 解析到替身，每個呼叫都轉成一個有界 IPC 操作 |
| `reader_protocol.py` | wire format 常數、ASCII 白名單、請求解析（服務與 requester 共用） |
| `reader_client.py`／`reader_client.mjs` | requester 端（下一段 monitor 用）：先核 reader 的 peer UID 再收送。Node 版每次請求都經 `reader_entry.pl client` 啟動 helper（與服務同一條信任鏈），並在呼叫前核入口檔本身的路徑信任前提、延伸 ACL 與 SHA 釘選 |

一次請求的流程：
1. accept 後核 peer UID。
2. 期限內收一行，用上游判定解析。
3. worker 用上游 `createLocalReader` 執行指令。上游每發出一個檔案系統呼叫，服務就做那一個 fd-relative 操作，結果經 IPC 傳回：
   - `open`：開檔、核身分，不讀內容；描述符以 handle 留在請求內。之後的 `stat`／`readFile` 都用同一個描述符。`readFile` 在這次實際使用的同一組描述符上（`/` → 掛載根 → 卷內各層 → 這個檔案描述符）先核三件事，才讀第一個 byte：完整父子鏈、整條鏈（含檔案）的信任前提、開檔時的 key。讀後再重走一次複核。`close` 或請求結束時釋放。
   - `opendir`：只開目錄，之後每次 `next` 只讀一筆；上游拒絕某一筆時停止迭代並 `closedir`；列完時再核目錄未變。
   - `readdir`（上游先收完整清單才驗）：有界地一次列出。
4. 不論成敗，在同一期限內做卷檢查。
5. 回應。

**不預讀**：讀取順序、每一步驗證、`latest` 的重讀與最後讀回順序（先重讀 status，再重查
`current`）都由上游自己決定。上游拒絕的那一步之後，後續檔案不會被開啟。`open` 只回大小、不讀
內容；上游依這個大小判定通過後才 `readFile`，讀取上限就是這個大小。來源內容只經 IPC 傳遞、
不落盤。服務只允許上游固定的列舉位置；每個指令最多 8256 個操作（attempt-files 最多 8193 筆），
同時最多開 4 個描述符。

**IPC 期限**：服務端的 IPC 兩端都設為非阻塞，以 64 KiB 為單位分段收送；每一段都以同一個絕對期限
計算剩餘時間。緩衝區已有完整一行時，解析前、解析後、派發任何來源操作前都核期限。worker 不消耗 pipe 或不回應時，在期限
到時停止，不會卡在單次 read／write。

**沿用上游的**：
- wire format：一行 `{"command"}` 進、一行 `{"data": base64}` 出、錯誤回 `{"error":"READER_UNAVAILABLE"}`、
  請求上限 256 bytes、回應上限 12 MiB。
- 指令白名單、讀取範圍、指令語義與所有驗證。
- `release-path`：上游以 root 組路徑，worker 傳入的 root 就是 `--logical-root`，所以回傳值是 producer
  邏輯根。實體讀取根是 `--root`，相對掛載點。
- 已存在 socket 即拒絕啟動。

`test_reader_service.py` 以 30 筆原始請求對照上游 `startReader`，回應逐 byte 相同。

**刻意不同的**（都不改 wire format）：
- 服務一次處理一個連線（上游最多 16 個並行）；每個連線共用從 accept 起算的 20 秒絕對期限。
- 上游 client 不核 reader 身分；macOS requester 要用 `reader_client.*`。

**停止條件**：服務遇到下列任一情況就停止，停止狀態會鎖存。
- 卷失效：來源操作回報卷變動、掛載不見或身分不符，或最後的卷檢查不符；
- 來源 I/O 逾期（poisoned）；
- 最後卷檢查逾期；
- worker 逾時、結束、協定錯誤或操作過多；
- 整個請求超過期限加 0.5 秒寬限（watchdog）。

停止時，服務只經非阻塞的狀態 pipe 送一次 `STOP <代碼>`（寫不進去就放棄），然後立即 `os._exit(1)`。
listener 和已接受的連線由核心隨行程結束關閉。服務本身不做任何清理或日誌 I/O，所以不會卡在那裡。
收尾紀錄由監督程序負責，STOP 代碼併在同一行（格式見下方「收尾紀錄」）；服務與監督程序不刪 socket 端點（殘留只經持鎖回收入口處理，見下）。

**服務與監督程序不刪端點。** 在 macOS 上，「核對 inode」與「依名稱 unlink」無法合成一個不可分割的操作，
所以服務與監督程序結束時都保留端點。下次啟動時若端點仍在，沿用上游行為拒絕啟動（`socket_exists`）。
殘留端點只由**持鎖回收入口**處理：它有自己的 root 保管 LaunchAgent（只能手動 `launchctl kickstart`，不可
RunAtLoad／KeepAlive），參數是同一條入口鏈（含 `env -i`、入口路徑與 bootstrap 釘選，與服務的 ProgramArguments
逐字相同）再加 `--reclaim`。它先驗程式摘要、核准設定與 launchd 生效中的工作紀錄（實際啟動的就是這個 LaunchAgent、
完整入口與釘選逐字、同一個 pid），才取得同一把 reader lock（有 reader 在跑就拒絕：`socket_endpoint_live`），**持鎖直到回收完成**：
端點必須是 socket、owner／group／mode 相符、連線被拒，移除前再核一次同一個 inode，才移除；任何不符都不動端點
（`READER_RECLAIM_REFUSED <代碼>`）。成功印 `MONITOR_READER_RECLAIM stale_removed`（沒有殘留時是 `absent`）。
回收的結束碼：回收完成、描述符都確認釋放、紀錄在期限內送達才是 0；任一未確認都非 0。
不要用 `rm` 直接刪：不持鎖的刪除不在本案的排他機制內。

**端點信任模型（HA 12/1 裁決：單帳號 LaunchAgent）。** reader 與之後的 monitor、heartbeat、ledger-export
都以 `chenkuichen` 一般帳號的 LaunchAgent 執行；不建專用帳號、不改 ACL。
- **明列假設**：同 UID 的程序和 root 都視為可信。reader lock（`flock`）只約束合作程序；本程式不宣稱能偵測
  非合作程序，也不宣稱能偵測同 UID 的所有行程。
- **安裝驗收（HA 現場驗，程式驗其核准設定）**：端點只由本案的 LaunchAgent 建立；所有核准的維護入口都走同一把
  reader lock；殘留端點只經持鎖回收入口處理。HA 驗收後產生**核准設定**（見下）並由 root 保管；沒有這份設定、
  或設定與實際啟動不符，正式入口一律不送 GO。本程式與測試都不產生正式設定；啟用排程另請示。

**核准設定（獨立、root 保管，位置寫死）。** 位置是 `/Library/Application Support/jcv-ops/ops53-reader-approved.json`，
保管者是 root（uid 0）。這兩者都寫死在程式裡，**不取自參數，也不用 `--trusted-uid`**，所以呼叫者無法自填。
程式在碰卷與端點之前核一次，bind 前與送 GO 前再各核一次（必須仍是同一份設定、同一份 plist），任一不符就拒絕，
沒有略過的參數：
- root 保管：從 `/` 起每層目錄與檔案都由 root 擁有、他人不可寫、無延伸 ACL、所有權生效；直屬目錄不接受 sticky
  例外；一般檔、單一連結、不超過 64 KiB、讀到的長度等於檔案大小（`approved_config_untrusted`）。
- 內容是 JSON，鍵集合固定：`schema`（`ops53-reader-approved/1`）、`account`、`launchAgent`、`socketDir`、
  `endpoint`、`lock`、`programDigest`、`maintenance`、`acceptance`、`acceptedBy`、`acceptedAt`
  （多鍵、缺鍵、schema 不同：`approved_config_invalid`）。
- 實際帳號：核准帳號寫死為 HA 裁定的 `chenkuichen`（不取自設定或參數）。執行身分的帳號名稱必須是它，
  `account` 必須等於 `{uid: 執行身分, name: "chenkuichen"}`，而且 real uid 等於 effective uid
  （`approved_account_mismatch`）。
- 端點與共同鎖：`socketDir` 等於 `--socket-dir`，`endpoint`、`lock` 等於其下的 `reader.sock`、`reader.sock.lock`
  （`approved_endpoint_mismatch`）；`programDigest` 等於 `--program-digest`（`approved_program_mismatch`）。
- 完整 LaunchAgent 設定：`launchAgent` 是 `{label, plistSha256, programArguments}`。plist 位置固定為
  `/Library/LaunchAgents/<label>.plist`，同樣要 root 保管；整份 plist 的 SHA-256 等於 `plistSha256`；鍵只能是
  `Label`、`ProgramArguments`、`RunAtLoad`、`KeepAlive`、`ProcessType`、`StandardOutPath`、`StandardErrorPath`、
  `ThrottleInterval`、`LimitLoadToSessionType`（例如 `EnvironmentVariables`、`UserName`、`Program`、
  `WorkingDirectory` 一律拒絕）；`Label` 相符；`ProgramArguments` 與 `programArguments` 逐字相同，執行入口必須是
  `/usr/bin/env -i PATH=/usr/bin:/bin LANG=C /usr/bin/perl <程式樹>/reader_entry.pl service`，而且不含
  `--reclaim`、`--check-only`
  （`approved_launch_agent_untrusted`、`approved_launch_agent_mismatch`）。
- **入口前生效的環境**：launchd 會把自己的環境（含 `launchctl setenv` 的全域變數）交給工作，而 `PERL5OPT`、
  `PERL5LIB`、`DYLD_*` 等會在 perl 入口的第一行執行前就生效。所以核准的入口以系統卷上的 `/usr/bin/env -i` 開頭，
  先清空 launchd 帶來的全部環境、只留固定的 `PATH`、`LANG`，再 exec perl 入口；入口在 service 模式一開始、任何
  檢查之前，核對自己的環境恰好是這兩個值，否則拒絕（`environment_not_clean`）。入口前的環境因此由核准參數決定、
  由入口證明，不依賴取樣 launchd 的環境清單。
- 實際收到的參數：launcher 收到的完整參數，必須等於 `programArguments` 入口前綴（`env -i …  service`）之後（去掉只給入口用的
  `--bootstrap-sha256`）逐字相同；另外只接受核准的持鎖回收呼叫（再加 `--reclaim`）與只驗不啟動的檢查（再加
  `--check-only`，不 bind、不送 GO）。多一個、少一個、順序不同都拒絕（`approved_invocation_mismatch`）。所以
  `--trusted-uid` 等所有參數都由 root 保管的設定決定。
- **生效設定：HA 安裝時人工驗收（HA 12/3 裁決）**：macOS 沒有公開 API 能讀出 launchd 已載入工作的完整生效設定，
  所以改由 HA 在安裝時人工核對，程式只讀 HA 寫的記錄（`verify_ha_acceptance`）。送 GO 的服務呼叫與會動端點的
  回收呼叫，都先要求這份記錄**存在、受控、與現況相符**；缺件或不符一律拒絕，不讀 launchd 就停。只驗不啟動的
  檢查（`--check-only`）不需要記錄。
  - 位置（HA 12/3 14:0x／15:0x 裁決；寫死，不取自參數或環境）：`<核准帳號的真實 home>/.local/state/jcv-ops-reader/ops53-reader-ha-acceptance.json`。
    home 由系統帳號資料（`pwd.getpwnam('chenkuichen')`）查得，不讀 `$HOME`；該帳號的 uid 必須是執行身分，home 必須是
    正規、不經 symlink 的絕對路徑。**舊位置 `/Library/Application Support/jcv-ops/ops53-reader-ha-acceptance.json`
    不再讀，沒有 fallback**：只有舊位置有記錄等於缺件。root 核准設定（`ops53-reader-approved.json`）與兩份 plist 是
    另外的物件，位置與 root 保管規則不變。
  - 父目錄信任（從 `/` 起逐層 `O_NOFOLLOW`，每層都要所有權生效、group／other 不可寫）：home 以上各層
    （`/`、`/Users`）root 擁有；home、`.local`、`.local/state` 由核准帳號擁有（不接受 sticky 例外）；狀態根
    `jcv-ops-reader` 由核准帳號擁有、權限**恰好 0700**。延伸 ACL：狀態根 `S` 本身不得有；`S` 的**嚴格祖先**
    （`/` 到 `.local/state`）只接受沒有、或每一項都可靠讀出是 deny 的延伸 ACL（OPS-53／JO-4，見下「真 home 祖先的
    deny-only ACL」）。記錄以 `O_NOFOLLOW|O_NONBLOCK` 開、一般檔、單一連結、owner 是
    核准帳號、權限**恰好 0600**、無延伸 ACL、≤16 KiB。任一不符（含不存在、symlink、FIFO、目錄）都是
    `ha_acceptance_missing`。程式不建立狀態根，也不建立或修改記錄。
  - 內容（JSON，鍵集合固定）：`schema`＝`ops53-reader-ha-acceptance/1`；`account`＝核准帳號；`service`＝
    `{"label", "plistSha256"}`、`reclaim`＝`{"label", "plistSha256"}`（兩份已核准 plist 的 SHA-256）；`programDigest`；
    `checks` 六項都是 `pass`：`plistSha256`、`launchctlProgram`、`launchctlProgramArguments`、`launchctlRunAtLoad`、
    `launchctlKeepAlive`、`noAutoReclaimTrigger`；`checkedAt`（帶時區的 ISO 8601，不晚於現在＋300 秒）；`checkedBy`
    非空白（格式不符：`ha_acceptance_invalid`）。
  - 相符：兩個 label 與核准設定相同；兩個 `plistSha256` 等於程式剛從磁碟讀到、已與核准設定相符的 plist 摘要；
    `programDigest` 等於本次（已驗過）的程式摘要；帳號相同（`ha_acceptance_mismatch`）。plist 或程式一改，摘要就不再
    相符，必須重新驗收。記錄每次放行前都重讀重核（`prepare`、bind 前、送 GO 前、回收取鎖前），執行中被移走或換成
    另一份就拒絕。
  - **明確接受**：這是安裝時的人工核對，不是執行期證明。程式沒有任何寫入、建立、改名這份記錄的路徑，測試只在
    暫存目錄合成記錄。下面的 launchd 部分欄位核對仍保留，作為額外的拒絕條件。
- **實際啟動來源**（額外的拒絕條件；會送 GO 的服務呼叫，以及會動端點的回收呼叫）：磁碟上的 plist 與參數相符還不夠，還要向 launchd 唯讀查詢
  `launchctl print gui/<uid>/<label>`（`/bin/launchctl`，stdout／stderr 分開收、10 秒期限；結束碼不是 0、stderr
  有內容、最後一行不完整都拒絕），嚴格解析頂層欄位（`path`、`type`、`state`、`program`、`pid`、`domain` 各恰好
  一次，`arguments` 區塊恰好一個；標頭、括號、重複欄位不符都拒絕：`launch_source_unverifiable`），並要求：
  - launchd 記錄的工作是 `LaunchAgent`、`running`、在 `gui/<uid>` domain、`path` 是核准的
    `/Library/LaunchAgents/<label>.plist`；
  - launchd 實際用來啟動的 `program` 與完整 `arguments` 和核准的 `programArguments` 逐字相同（含
    `/usr/bin/env -i` 與它的固定環境、`/usr/bin/perl`、入口路徑、`--bootstrap-sha256`）；
  - launchd 生效設定沒有工作目錄（`working directory`）；
  - 該工作的 `pid` 就是本行程，而且父行程是 launchd（pid 1）。入口 → `/usr/bin/arch` → bootstrap → launcher
    全程以 exec 接續（`env -i` 也是 exec），pid 不變，所以這證明本行程正是 launchd 依核准設定啟動的那個工作
    （`launch_source_mismatch`）。
  服務呼叫查服務的 LaunchAgent；回收呼叫查回收專用的 LaunchAgent，兩者都要通過。只驗不啟動的檢查
  （`--check-only`）不送 GO、不動端點，由 HA 手動執行，不要求 launchd 出處，但仍要通過其他所有核對。
- 核准的維護呼叫方式：`maintenance` 必須恰好是一項
  `{"name": "reader-reclaim", "label": <回收專用 label>, "plistSha256": <摘要>, "programArguments": <programArguments + ["--reclaim"]>}`。
  它的 plist 一樣在 `/Library/LaunchAgents/<label>.plist`、root 保管、整份摘要固定；鍵只能是 `Label`、
  `ProgramArguments`、`ProcessType`、`StandardOutPath`、`StandardErrorPath`、`LimitLoadToSessionType`（不可
  `RunAtLoad`、`KeepAlive`、`EnvironmentVariables`），label 不可與服務相同（`approved_maintenance_mismatch`、
  `approved_maintenance_untrusted`）。
- 驗收項目：`acceptance` 的鍵必須恰好是 `account`、`socketDirectory`、`endpointCreator`、`sharedLock`、
  `maintenanceEntries`、`manualReclaim`，每一項都是 `pass`；`acceptedBy`、`acceptedAt` 不可空白
  （`acceptance_incomplete`）。
- **程式可驗、每次放行前都要通過的條件**（`verify_endpoint_premise`，任一不符就不送 GO、不宣告 READY）：
  - 核准設定：存在、root 保管、與啟動時是同一份設定與 plist 且內容相符（`approved_config_missing`、
    `approved_config_changed` 或上面的 `approved_*`）；
  - socket 目錄：owner 是本身分（euid）、mode `0700`、無延伸 ACL、所有權生效、路徑仍指向同一個目錄
    （`endpoint_premise_directory`）；
  - reader lock：本程序持有，而且持有的描述符仍指向目錄裡那個 lock 檔（`endpoint_premise_lock`；未持鎖的第二個
    寫入者拿不到鎖：`socket_endpoint_live`）；
  - bind 前名稱上沒有任何殘留項目（`socket_exists`）；
  - 送 GO 前，名稱上的端點是本次 bind 取樣的 socket，owner 是本身分、mode `0660`（`endpoint_premise_endpoint`）。
  這些條件沒有旗標、參數或收據可以略過；測試只用隔離的合成 fixture 驗允許與拒絕。
- socket 目錄 `0700` 代表只有本身分（與 root）能連線；requester 必須以同一帳號執行。

**端點身分與放行（GO／SERVING／READY）。** socket 的群組在建立時就確定（繼承 socket 目錄），bind 後不依名稱
chown。服務 listen 後，**在收到監督程序的 GO 之前不派發任何請求**，連線只在 backlog 等候。監督程序：
1. 自連線證明端點身分：在 [取樣, 自連線, 取樣] 區間內名稱指向同一個 socket（型別、owner、group、mode 相符，
   `(dev, ino)` 不變且等於 bind 後的取樣），經這個名稱連上的對端 `LOCAL_PEERPID` 就是服務子行程；
2. 再核一次上面的放行條件；
3. **單一提交點**（`commit_go`）：先擋下 SIGTERM／SIGINT，最後檢查一次停止請求，沒有才寫 `GO`，之後解除遮罩。
   提交前已記錄的停止請求優先，不送 GO；檢查與寫入之間不會插入訊號處理。提交時記錄 `committed`；
4. **就緒提交**（`await_armed_and_commit`／`reader_service.accept_commit`），三方都用 GO 帶來的同一個 5 秒絕對
   期限（`GO <期限>`：`time.monotonic_ns()` 時基的**整數奈秒**，兩端同一整數比較、不因格式取整而分歧；**沒有寬限、
   不另開時鐘**），控制與狀態通道都是非阻塞 pipe：
   - **共同排序點是控制 pipe**（監督程序 → 服務；核心依寫入先後排序）。從 GO 之前到裁決完成，監督程序以
     `signal.set_wakeup_fd` 把控制 pipe 設為 wakeup fd（`arm_stop_wakeup`）：它收到的 SIGTERM／SIGINT 在**送達當下**
     由 CPython 的 C 層訊號處理寫一個位元組進控制 pipe，不等 Python 層的 handler、不受遮罩延後（這段期間監督程序
     不遮罩停止訊號）。監督程序結束時控制 pipe 會 EOF。裝不上 wakeup fd（例如不在主執行緒）就拒絕
     （`stop_channel_unavailable`），不送 GO。裁決完成後、收尾關閉控制 pipe 之前先解除；
   - 服務只經狀態 pipe 回報 `ARMED`，之後不派發；
   - 監督程序讀狀態 pipe：已有 STOP、EOF 或退出 → `stopped`；未提交前有停止請求 → 不提交；有 `ARMED` → 寫
     `COMMIT`（非阻塞）。檢查與寫入之間到達的停止，位元組排在 `COMMIT` 前面；
   - **檢查**（服務端，`reader_service.accept_commit`；這些都只是檢查，還不是接受）：擋下本身的停止訊號，期限內讀到
     **恰好**一行 `COMMIT`（前面或同一次讀到多的位元組＝停止已先到 → 不接受），以不等待的 `select` 確認控制 pipe
     上**沒有**後續資料、也沒有 EOF（之前寫進控制 pipe 的停止一定被看到），之後本身沒有待處理的停止、時鐘早於期限；
   - **有效接受（不可逆）只有一個事件、只有服務決定**：服務把 `ACK` 寫進狀態 pipe（可觀測、核心排序、全有或全無），
     **寫完之後**才讀 `t2 = monotonic_ns()`。`t2 < 期限` 就證明 `ACK` 在期限前已入列——接受在此成立、之後不再改判；
     `t2 >= 期限` 就無法證明，**不接受**、不派發、以 `ready_not_committed` 停止。所以期限前只有檢查；`ACK` 在期限後
     才入列（不論寫入前被延後，或寫後的時鐘已過期限）都不是有效接受。接受成立後寫證據 `ACCEPTED <t2>`，寫出才派發；
     證據寫不出去（`accepted_report_failed`）：接受已發生但不可觀測，服務不派發、停止；
   - 監督程序**不能**用自己讀到 `ACK` 的時間當證據（它在期限前讀到 `ACK`、而服務的 `t2 >= 期限` 時兩端會不同判），只認
     `ACK` 之後的 `ACCEPTED <t2>`、`t2 < 期限`（`accepted_fact`）；讀到的早晚不影響（期限內已生效，之後才看到證據）。
     `ACCEPTED` 前沒有 `ACK`、`ACK` 前有 STOP、格式不符或 `t2 >= 期限` → `service_acceptance_invalid`；
   - 監督程序每一輪**先記退出狀態、再記時間、再讀**狀態 pipe；讀到有效接受就判 `published`（同批後面的 STOP 是接受後
     的停止）。讀取開始時已過期限仍沒有：SIGKILL 服務，只在 `期限 + 5 秒` 前回收——這段**只觀察與回收**，不是接受時段：
     能被採信的證據都帶期限前的 `t2`。回收後把狀態 pipe 讀完（服務已不在）再裁決：有效接受 → `published`、記
     `MONITOR_READER_STOPPED accepted_report_read_after_deadline_service_killed`、非 0；只有 `ACK`（服務可能判定無法
     證明、或接受後在寫證據前被結束——兩者都沒派發）→ `service_acceptance_unproven`；什麼都沒有 →
     `service_not_serving`；回收逾時或出錯 → `service_acceptance_unknown`（`SETTLE` 記 kill／reap 實況）。後三者與
     invalid 都不宣告 READY，`main()` 以拒絕（2）結束；
   - `published` 時若已有停止請求（接受點之後才到），**先**轉送 SIGTERM，再寫稽核用的 `MONITOR_READER_READY`
     （不是就緒訊號）。
   - 剩餘限制：wakeup 位元組由 CPython 的 C 層訊號處理寫出，所以「監督程序收到停止」的時點是核心把訊號遞送給
     行程、C 層處理執行的那一刻；在那之前（核心排程）的延遲不在程式可觀察範圍。控制 pipe 滿或已關閉時 wakeup
     寫入失敗（`warn_on_full_buffer=False`）——控制 pipe 在這段期間只有 GO／COMMIT 兩行，服務關閉它代表已停止。

**GO 之前**任何一步失敗都不送 GO：服務 30 秒內收不到 GO 就自行停止（`endpoint_not_confirmed`），監督程序拒絕
啟動（`approved_*`、`acceptance_incomplete`、`endpoint_identity_unconfirmed`、`endpoint_premise_*` 或中斷），
保留名稱。**GO 之後**的失敗（`service_not_serving`、`ready_not_published`、停止）不宣告 READY，由收尾結束服務。證明只涵蓋放行那一刻。requester 另以
kernel peer UID 核對 reader。

監督程序的收尾在成功、失敗、中斷、例外各條路徑上都相同，只用一個 5 秒的絕對期限，日誌也在內。期限從
狀態 pipe EOF、寬限到期或失敗的那一刻起算：
0. **資源依賴**：服務與 worker 的回收、各描述符的關閉彼此沒有依賴——交給服務的 lock／listener 是同一個開檔描述
   的副本，監督程序關掉自己那份不會提早放掉 flock（服務那份在它結束前仍持有）；回收路徑上的端點只在持鎖時移除，
   之後 lock 與目錄的關閉才開始。收尾紀錄依賴前面的結果，中繼依賴紀錄送達。所以同一期限分成兩段：資源處置等到
   `期限 − 尾段`（`tail_reserve`：min(0.5 秒, 總長 1/4)），尾段的前半給收尾紀錄、後半給中繼收尾——不是新期限。
1. 服務與 worker 各自交給**回收執行緒**（`start_reaper`）；交接後該執行緒是子行程的**唯一負責者**（poll／wait／送訊號／回收），交出的主執行緒只讀它發佈的結果（`state['reaped']`），不再碰子行程；訊號只經子行程物件送出（`Popen` 先 poll、已回收就不送），不用數值 PID 呼叫 `os.kill`，回收後的 PID 即使被重用也不會被打到：服務在 EOF 時最多可用 0.5 秒自行結束以保留結束碼（這段
   等待也在執行緒裡，不先佔用收尾期限），之後 SIGKILL；主執行緒不呼叫可能卡住的 wait。回收執行緒建立失敗時，主執行緒
   只送 SIGKILL（不等待）並記狀態未知。
2. **同時**把描述符交給關閉執行緒（下一點）；主執行緒只等到 `期限 − 尾段`，結果在那一刻依完成時間固定：期限內未觀察到
   結束的記 `not reaped by deadline` 或 `exit not confirmed before cleanup deadline`，不記成已回收。`finish` 每一步
   各自隔離，任何一步拋例外只記在 `cleanup steps failed`，其餘照做；`finished` 只在全部步驟走完才設。
3. 關閉 state 登記的所有描述符：掛載點祖先、掛載根、listener、worker pipe、狀態與控制 pipe、lock、socket 目錄。
   這些都在取得當下就登記。每個關閉各自一個執行緒（`start_closes`／`settle_closes`），一個卡住不拖住其他，
   主執行緒不做可能卡住的 close；執行緒在**真正 close 之前**再核一次期限，過了就不 close。所有權只落在一方：結果
   固定時，尚未開始 close 的執行緒被收回（`NOT_ATTEMPTED`，closer 放進 `retained`），它之後看到標記就不 close；
   已開始的歸執行緒（`NOT_CONFIRMED`，不放進 `retained`，不會被處置兩次）。逐項各自隔離：某一項的
   清理執行緒**建立失敗**時，不改在主執行緒同步關閉，記為 `cleanup thread not started:<錯誤>; state unknown`、把
   關閉責任留在 `state['retained']`（收尾紀錄列出 `descriptors not closed by this program`），然後繼續處理其餘
   項目。結果依**完成時間**判定，並在期限當下取快照固定：期限後才完成的關閉一律記成未確認，不會被記成
   `released`。結果有五種：`released`（期限內完成）、`release-failed:<錯誤>; state unknown`、
   `not confirmed before cleanup deadline; state unknown`（已開始、期限內未完成）、
   `not attempted before cleanup deadline; state unknown`（期限已過，沒有 close，責任保留）、
   `cleanup thread not started:<錯誤>; state unknown`（責任保留）。除 `released` 外都使收尾未確認、非 0。
   端點保留不動。這裡不假定核心會在期限內完成任何關閉，只保證主執行緒不無界等待、每一項都有處置紀錄。
4. 最後才以剩餘時間寫一行收尾紀錄。所有紀錄（稽核用的 READY、收尾紀錄、拒絕／中斷訊息）都經**紀錄通道**：
   - launcher 一開始建立兩條 pipe 與一個短小的**中繼行程**：紀錄 pipe（寫入端非阻塞）交給中繼，中繼把每一行
     寫到 stderr（launchd 的一般檔案），**寫完整行才經回報 pipe 回一個 `.`**；寫入失敗回 `E` 後結束。任何一步
     建立失敗都把已建立的描述符與行程收掉，launcher 以 2 結束（不能提交、也不能收尾紀錄）；
   - `log` 分兩段，都受同一個期限：**入列**（寫進紀錄 pipe：只接受非阻塞 pipe、每次 ≤512 bytes、寫前核期限、
     寫後核完成時間）與**確認送達**（在期限內收到這一行的 `.`）。只有期限內確認送達才算數；入列但沒確認、
     中繼回報失敗、逾期，一律記成未確認；
   - 中繼與它的描述符納入**同一個**收尾期限（`shutdown_record_relay`）：服務、檢查、回收、拒絕與未預期的例外都經
     `main()` 的 `finally`；期限在收尾開始時定一次（`finish` 或回收收尾已定的就沿用），之後的拒絕訊息、送達確認、
     關閉紀錄 pipe、等中繼結束全部用它，不延長、不另開時鐘。期限前 0.05 秒中繼仍未結束就 SIGKILL 並在期限內回收；
   - 中繼啟動後才發生的初始化失敗（含非 `OSError` 的例外，收完照常往外拋）：中繼交給回收執行緒（SIGKILL、剩餘時間
     回收），**同時**把仍在本程序的描述符交給各自的關閉執行緒；交給中繼的兩端在各自 close 的當下就移出責任清單，
     不會被處置兩次。任一項清理拋錯、卡住或回收佔滿時段只記在該項（`RELAY_INIT_CLEANUP`）；沒處置的 closer 交回
     `RETAINED_CLOSERS`；
   - `shutdown_record_relay` 逐項各自處置、本身不往外拋例外（逐項結果在 `RELAY_SHUTDOWN`）：紀錄 pipe 的寫入端
     交給關閉執行緒（中繼在它關閉後讀到 EOF）；中繼交給回收執行緒（最多等到期限前 0.05 秒自行結束，之後 SIGKILL；
     等候途中拋錯也保底 SIGKILL）；主執行緒只讀回報 pipe 到中繼結束或期限前 0.05 秒，**之後不論中繼是否已回收**都
     把回報 pipe 交給關閉執行緒。中繼回收卡住、紀錄 pipe 關閉卡住或拋錯，都不影響其他項；
   - 每一步都依**完成時間**判定：兩個描述符的關閉、觀察到中繼結束（`poll()` 之後讀的時鐘）、讀到送達回報
     （`_collect_acks(..., deadline)`：期限後才讀到的 `.` 不計入送達），任一項在期限之後才完成、未完成或失敗都算
     未確認；期限後才輪到的關閉不啟動、責任保留並記錄；
   - `main()` 的 `finally` 裡每一步各自隔離：`finish()`、`log()` 拋任何例外都不會跳過中繼收尾，拋例外的步驟記為
     未確認；
   - `--check-only` 的收據**在中繼收尾之後**才輸出，而且只在同一期限內等它寫完（背景執行緒寫 stdout，不改 stdout
     的阻塞旗標）；stdout 卡住（例如滿的 pipe）不會拖住收尾，期限內沒寫完就不以 0 結束；
   - 所有入列的紀錄都在期限內確認送達、中繼在期限內正常結束、描述符都在期限內關閉，才算紀錄確認；否則服務、
     檢查與回收都**不得以 0 結束**。一般檔案的 I/O 只在中繼行程裡，卡住只會讓確認逾期，不會拖住提交與收尾。

**結束碼反映收尾是否確認**：資源收尾（子行程回收、描述符釋放）與收尾紀錄送達都確認，才算收尾成功。判定用
結構化結果（每個行程是否在期限內確認回收、每個描述符是否 `released`、紀錄是否送達），不從已格式化的紀錄文字
搜尋，所以端點路徑裡出現 `unknown` 之類的字不會影響判定。任一未確認
（含期限耗盡、`MONITOR_READER_CLEANUP_INCOMPLETE` 根本沒送出），launcher 一律以非 0 結束，即使服務本身以 0
結束、或是正常中斷；拒絕／中斷訊息沒送達時也一樣。期限耗盡、紀錄送不出去時，非 0 結束碼就是唯一的訊號。

**收尾紀錄**格式為一行：
`MONITOR_READER_CLEANUP[_INCOMPLETE] stop=<代碼>; MONITOR_READER_STOPPED <代碼>; <子行程…>; supervisor descriptors: <名稱=狀態,…>; endpoint at <路徑> not removed by this program (identity confirmed at <時間>|identity never confirmed); reclaim manually per install card`
（「reclaim manually」指持鎖回收入口 `--reclaim`，不是直接刪除）。
- 正常 SIGTERM 時是 `stop=terminated`，沒有 `MONITOR_READER_STOPPED` 段。
- 有任何未回收、狀態未知或釋放失敗時，前綴是 `_INCOMPLETE`。

紀錄逐項寫出實際狀態：
- 子行程：已回收（交給它的描述符隨結束釋放）；期限內未回收（列出 spawn 時交給它的描述符，目前是否仍持有
  **未知**）；或狀態無法確認。交接在 spawn 成功的當下就登記，早於關閉本程序的副本。
- 監督程序的每個描述符：上面四種結果之一（關閉失敗時不再重試，以免關到重用的號碼）。
- 端點：只寫路徑、「本程式未移除」，以及身分確認的時間（`identity confirmed at <時間>`）或
  `identity never confirmed`。不記錄 inode；「確認過身分」不代表已送 GO（停止請求可能在提交點前到達）。

bind 成功後若無法取樣端點身分，就先標成未登記，listener 交給共同收尾關閉，保留名稱。

服務收到 SIGTERM／SIGINT 時同樣立即結束，結束碼 0；launcher 只有在收尾與紀錄都確認時才以 0 結束。

### 啟動邊界

正式入口鏈由安裝卡的 root 擁有 plist 啟動：
`/usr/bin/env -i PATH=/usr/bin:/bin LANG=C /usr/bin/perl reader_entry.pl service <參數> --bootstrap-sha256 <sha>`。

1. **`reader_entry.pl`**（任何 Python 程式碼載入之前）依序驗。只支援 macOS，而且只接受唯一核准的 runtime
   配置：Command Line Tools 的 Python 3.9 framework，見 `%APPROVED`；其他平台或配置一律拒絕，不擴張通用支援。任何一項查證失敗（例如 `ls` 失敗或沒有輸出、
   讀不到某個項目）都當作無法證明，直接拒絕：
   - 入口檔本身、`--python` 本體、`reader_bootstrap.py` 的每一層路徑；
   - `--python-prefix` 整棵樹的每一項：owner 在信任集合、group／other 不可寫、沒有延伸 ACL；
   - 所在檔案系統執行所有權：macOS 要 apfs 且沒有 noowners，Linux 要 ext2-4／xfs／btrfs／tmpfs；
   - symlink **逐段**解析：絕對目標必須以樹根開頭、再從樹根逐段走，相對目標從 symlink 所在目錄逐段走；
     每一段（含 `..` 之後的位置、中途遇到的 symlink）都必須在樹內且存在，不只看終點；
   - 前綴摘要等於 `--python-prefix-digest`；
   - Python 本體 SHA 等於 `--python-sha256`，bootstrap SHA 等於 `--bootstrap-sha256`；
   - 核准配置（啟動搜尋路徑在 exec 前由此確定）。不符就回 `runtime_not_approved`：
     - 前綴的目錄名是 `3.9`；
     - 直譯器本體位於 `Resources/Python.app/Contents/MacOS/Python`；
     - **每個架構**的本體都只連結三個相依：CoreFoundation、`@executable_path/../../../../Python3`、libSystem；
       framework dylib `Python3` 每個架構都只連結 CoreFoundation 與 libSystem；
     - 前綴內恰好一個標準庫目錄 `lib/python3.9`，裡面有 `os.py` 與 `lib-dynload`；
     - 沒有 `lib/python39.zip`；
     - CPython 3.9 `Modules/getpath.c` 會看四個位置：本體所在目錄與上一層、已載入的 framework dylib 所在目錄
       （前綴）與上一層。這四個目錄都必須**只能由信任身分寫入**：owner 在信任集合、group／other 不可寫、
       不適用 sticky 例外、無 ACL、檔案系統執行所有權（`runtime_search_path_writable`）。所以「現在不存在」到
       Python 啟動時仍成立。這四處都不得有 `pyvenv.cfg`、`Modules`、`pybuilddir.txt`。
   - 載入相依：逐一檢查前綴內每個 Mach-O 檔。
     - **每個架構（每個 slice）都套用**的禁止項目：任何 `LC_RPATH` 或 `@rpath` 相依都拒絕
       （`runtime_rpath_present`），固定 runtime 不需要 runpath，也就不必模擬依賴鏈上的 runpath 搜尋；任何
       `LC_DYLD_ENVIRONMENT` 都拒絕；dylinker 必須是 `/usr/lib/dyld`。
     - 每個 Mach-O 都要恰好一個 arm64 slice，而且它的 CPU subtype 是 arm64 行程可載入的 `ARM64_ALL`／`ARM64_V8`
       （arm64e 等其他 subtype 拒絕）；fat 表記載的 CPU type／subtype 必須與 slice 自己的 header 一致，slice
       範圍必須落在檔案內；每個 slice 的 header 與所有 load commands 都必須落在**該 slice 的範圍內**（不讀到別的
       slice 或檔尾），讀到的長度必須完整。每條 load command 至少 8 bytes、依架構對齊（64-bit 8、32-bit 4）、完整
       落在 `sizeofcmds` 內；含字串的指令 `cmdsize` 不小於固定欄位長度（dylib 24、其餘 12），名稱位移不落在固定
       欄位內，名稱必須在指令內以 NUL 結尾；逐條消耗的總長必須**恰好等於** `sizeofcmds`
       （`runtime_architecture`、`runtime_dependency_unreadable`）。
     - **只對 arm64 slice**（實際執行的架構）做的事：解析每個相依，樹內目標必須是有可載入 arm64 slice 的
       Mach-O dylib（`MH_DYLIB`）；系統路徑交給 `dyld_info` 查。
     - 剩下的相依解析是確定的：`@loader_path` 依宣告它的映像本身展開，`@executable_path` 對可執行檔是它自己、
       對 dylib／bundle 是核准的 Python。展開後要逐段解析到樹內存在的一般檔，或是系統封存卷路徑
       （`/usr/lib/`、`/System/Library/`）。
     - 核准配置只在 Apple Silicon 上以 arm64 執行：入口以 `/usr/bin/arch -arm64` exec，所以只需證明 arm64 的
       相依；其他架構的 slice 只套用上面「每個架構」的禁止項目。
     - 系統路徑要經 Command Line Tools 的 `dyld_info -arch arm64 -platform`（先驗它的路徑信任前提）證明在磁碟或
       dyld shared cache 找得到。這裡只需要「找得到」，所以查的是**固定格式**的 `-platform` 區段，而不是長度不定
       的相依清單，每一段都能確認完成：每個請求的路徑恰好一段、每段恰好四行——路徑標頭 `路徑 [arm64|arm64e]:`、
       `    -platform:`、欄位表頭 `platform minOS sdk`、一行 macOS 平台與兩個版本號（`macOS` 或
       `zippered(macOS/Catalyst)`）。總行數必須是 4 的倍數；結束碼 0、stderr 沒有內容、讀到 EOF、最後一行完整。
       找不到的路徑不會有區段；少一段、多一段、順序或格式不符、或任何一行認不得都拒絕：
       `runtime_dependency_unverifiable`。
     - 所有工具（`dyld_info`、`mount`、`df`、`ls`、`uname`）都把 stdout（結果）與 stderr（診斷）分開收；讀取錯誤
       不當成 EOF（直接結束工具並拒絕）；60 秒內沒讀完就結束工具並拒絕；結束碼不是 0、stderr 有任何內容、stdout
       最後一行沒有換行（截斷）、或 stdout 不符合完整結構，就拒絕。`ls` 只接受長格式項目行（權限欄後只可有
       `@`），遞迴時另可有空行、`total` 行與目錄標頭；ACL 行、`+` 或任何其他行都拒絕。另外核對**覆蓋**：遞迴
       `ls` 列出的項目（相對路徑；symlink 為「名稱 -> 目標」）必須與摘要實際走訪的項目一一對應，缺一個、多一個或
       重複都拒絕（例如名稱含換行而無法逐項對應時）；單一路徑查核時，列出的名稱必須就是該路徑。
     - 格式不認得或截斷都拒絕。
     - Mach-O 分類分三種：確定是、確定不是（讀完整個不到 4 bytes 的檔，或開頭 4 bytes 不是任何已知 magic）、
       無法分類（開檔失敗、讀取失敗、短讀）。無法分類的一律拒絕（`runtime_dependency_unreadable`），不會被當成
       「不是 Mach-O」而跳過相依查核。SDK 定義的所有 magic 都算 Mach-O：`MH_MAGIC`、`MH_MAGIC_64`、
       `MH_CIGAM`、`MH_CIGAM_64`、`FAT_MAGIC`、`FAT_MAGIC_64`、`FAT_CIGAM`、`FAT_CIGAM_64`；只解析核准配置會出現
       的 little-endian 映像與 big-endian fat 標頭，其餘已知格式（反位元組序的映像或 fat 標頭）拒絕
       （`runtime_architecture`）。
   - service 模式下，入口在任何檢查之前先核對環境恰好是 `PATH=/usr/bin:/bin`、`LANG=C`（由核准的
     `/usr/bin/env -i` 前綴保證；否則 `environment_not_clean`），之後才把它設成固定值，它呼叫的系統工具不受呼叫端
     環境影響。

   驗過才 exec `<python> -I -B -S -c <內嵌 loader> …`（`-S` 不載入 site）。loader 是直譯器啟動後執行的第一段
   程式碼，只用標準庫，依序做兩件事：
   - 先核實際載入範圍：三個旗標都生效、`sys.prefix` 系列等於前綴、`sys.path` 與已載入模組都在前綴內；
   - 再以 `O_NOFOLLOW` 從確切路徑讀入已驗檔案，核 SHA-256 與入口剛算出的值相同，才 compile／exec。

   service 模式執行 bootstrap。client 模式依序執行 helper 的 `reader_protocol`、`reader_boundary`、`reader_client`，
   都不經名稱查找；helper 目錄不在 `sys.path`，旁邊放的同名或標準庫名稱檔案都不會被載入。client 模式另外
   拒絕 helper 目錄裡的 `__pycache__`／`.pyc`。摘要與 `reader_bootstrap.runtime_digest` 同一演算法，
   測試逐例比對；`reader_entry.pl digest --trusted-uid … --path <前綴>` 可替安裝卡算出 **runtime 前綴**的釘選值（`--python-prefix-digest`），不是程式樹的 `programDigest`（見安裝卡）。
   延伸 ACL 用 `ls -e` 判定，因為 macOS 的 `ls -l` 在檔案有 xattr 時只顯示 `@`、不顯示 `+`。
2. **`reader_bootstrap.py`** 以 fd 再驗一次：
   - 執行中的直譯器（`proc_pidpath`）等於 `--python`，SHA 相符；
   - 實際載入範圍：`-I -B -S` 三個旗標都生效；`sys.prefix` 系列等於 `--python-prefix`；`sys.path` 全在前綴內；
     已載入模組的檔案都在前綴或程式樹內；
   - runtime 前綴整棵樹，含 `acl_get_fd_np`、`fstatfs` 與 symlink 目標；
   - `--node` 的 SHA；
   - 整棵程式樹的信任前提與 `--program-digest`；程式樹不得有 `__pycache__`／`.pyc`，直譯器只執行已驗的來源。

   驗過才 exec `reader_launch.py`。

   **已核准的 SSD 程式樹（HA 12/3 14:0x／15:0x 裁決，唯一例外）。** 程式樹的實際路徑恰好是
   `/Volumes/JCV-Projects/runtime/jcv-ops/<40 位小寫十六進位 SHA>`，而且所在卷就是以 `noowners` 掛載在
   `/Volumes/JCV-Projects` 的 APFS 時（位置與卷都寫死在 `reader_entry.pl` 與 `reader_bootstrap.py`，不取自參數或環境），
   入口、bootstrap 與 launcher 都**不以 owner 當依據**（noowners 卷回報的 owner 是合成值）：
   - `reader_entry.pl`：入口檔與 bootstrap 的路徑改走 `approved_chain`——卷以上各層（`/`、`/Volumes`）照原信任前提，
     卷內各層不是 symlink、同一個卷、group／other 不可寫（無 sticky 例外）、`ls -e` 無延伸 ACL；bootstrap 仍核
     `--bootstrap-sha256`。service 模式另在**任何 Python 載入前**算整棵程式樹摘要（與 `program_digest` 同一演算法；
     symlink、hard link、特殊檔、`__pycache__`、`.pyc` 拒絕，ACL 以 `ls -lReAn` 逐項對應），不等於 `--program-digest`
     就拒絕（`program_digest_mismatch`）。
   - `reader_bootstrap.program_digest`（bootstrap 與 launcher 的 `prepare`／`reclaim` 共用）：從 `/` 逐層 `O_NOFOLLOW`，
     卷以上照 `trusted()`；卷掛載點與其下每層、樹內每項都要 `fstatfs` 確認仍在同一個核准卷（`MNT_IGNORE_OWNERSHIP`、
     掛載點相符、`st_dev` 相同）、無延伸 ACL、group／other 不可寫；其餘（無 symlink／hard link／特殊檔／bytecode）
     照舊，摘要演算法與輸出不變。
   - 位置相符但卷有執行所有權時照一般規則（owner 仍是依據）；名稱不是 40 位小寫十六進位、不在 `runtime/jcv-ops/` 下、
     經 symlink 的別名、其他卷，一律照一般規則（在 noowners 卷上就是 `program_untrusted`）。共用的 `trusted()`、
     runtime 前綴、`--node`、`--python`、來源卷、socket 目錄、root 核准設定與 plist 的規則都不放寬。
   - 完整性只靠外部釘選：`--program-digest`（root 保管的 plist）、root 核准設定的 `programDigest`、HA 記錄的
     `programDigest` 三處逐字相同（launcher 比對後兩者）。樹不自己產生預期值；預期值的產製見安裝說明。
     client 模式（requester helper）不在這個例外內，放在這種樹上仍拒絕。

macOS framework 版 Python 的 `bin/python3.x` 只是轉呼叫的 stub，要用 `Python.app/Contents/MacOS/Python` 本體。

`reader_launch.py` 再依序驗，任一步不符都回 `READER_LAUNCH_REFUSED <代碼>`（結束碼 2）：
1. 參數：路徑正規化；socket 路徑不超過 `sun_path`；至少一個 `--allowed-uid` 與 `--producer-lock`。
   邏輯根不得與虛擬 site 根 `/ops53-reader-site` 互相包含。
2. 隔離：socket 目錄是唯一可寫位置。先比字串，再用 `/` 起的 `O_NOFOLLOW` fd 鏈，以檔案系統身分
   `(dev, ino)` 核對：socket 目錄不在程式樹、node／Python 前綴、來源卷之內，它們也不在 socket 目錄之內。
   大小寫不同的拼法或別名路徑也成立。建立 socket 目錄後再核一次。
3. 程式樹、上游釘選、runtime：與 bootstrap 同一套實作，重核一次。
4. 卷：掛載根、VolumeUUID；root／site 與固定目錄的信任前提；每個 producer lock 都要是卷內實際存在的
   一般檔（`producer_lock_missing`）。
5. socket 目錄與 lock：`ReaderEndpoint`（沿用 `SocketEndpoint`，目錄改為 owner 本身分、`0700`）；已存在 socket
   就拒絕（`socket_exists`）。bind 之前先核一次放行條件（見「端點信任模型」）。
6. sandbox 自我檢查：在服務規則內讀寫每個 lock、寫程式樹，必須全部 EPERM。
7. 在 worker 規則內啟動 worker，核三件事：Node 版本 >= 22、ajv 實際解析位置在本樹，以及上游確實
   拿到檔案系統替身（worker 啟動時的自我測試）。
8. `umask 0o117` 直接 bind 成 0660，群組繼承自 socket 目錄（不依名稱 chown）；取樣並核端點型別、owner、
   group、mode；不 listen。
9. launcher 留下當監督程序，以 `-I -B -S` 在服務規則內啟動 `reader_service.py` 子行程，交下描述符。服務 listen
   後經狀態 pipe 回報 READY（內部）；監督程序證明端點身分、再核放行條件、在單一提交點送 GO，收到服務的
   `SERVING` 才印 `MONITOR_READER_READY`（見上方「端點身分與放行」）。
   - SIGTERM／SIGINT 的處理在 `main()` 一開始就安裝，早於建立 worker 與 bind。handler **只記錄停止請求**，
     不在任意位置拋例外，所以資源取得、bind 與身分取樣不會被切在中間。
   - 請求在安全點處理：`prepare()` 各步驟之間、bind 與取樣完成之後、等候 READY 的迴圈裡、提交點。提交之前
     就中斷啟動；提交之後則轉送 SIGTERM 給服務，20 秒內未結束就由收尾強制結束。
   - 所有已取得的資源由同一個 `finally` 收尾（見上方「停止條件」的期限與逾時紀錄）；`main()` 的
     `finally` 也會收尾 `prepare()` 回傳之後的任何路徑。
   - bind 成功後立刻取樣端點身分；取樣失敗時保留名稱並記錄（見上方「停止條件」）。監督程序與服務
     不刪端點（殘留只經 `--reclaim` 持鎖回收）。
   - lock 由監督程序與服務一起持有到結束。

**sandbox 規則**
- 服務：全面禁寫，只留 socket 目錄；網路只收 socket 目錄內的 Unix 連線（實測 socket 目錄內 bind
  也被允許，其他位置 bind 與對外連線都拒絕）；不 fork、不再 exec；卷內整棵禁讀，只開放上游固定範圍；
  lock 讀寫皆禁。
- worker：完全不寫、不開網路、不 fork／不再 exec；來源卷與 socket 目錄整棵禁讀。
- 兩者對卷外的讀取都採預設允許（runtime 需要）；最小讀權由安裝卡以正式身分與規則驗。

**卷身分**：VolumeUUID 只在啟動時用 diskutil 取得。之後每個操作都從 `/` 重走，核兩件事：新開的掛載根
與手上的掛載根描述符是同一 fsid；手上描述符的 `(dev, ino)` 沒變。強制卸載後 macOS 會撤銷舊描述符
（實測 `fstat` 得 `EBADF`），之後就算同一路徑再掛上卷也不會恢復。

### reader 移植的測試與證據

先在 `imap-monitor/macos/upstream` 跑 `npm ci --ignore-scripts`，再跑：

- `node --test imap-monitor/macos/test_reader_port.mjs`
- `python3 -B imap-monitor/macos/test_reader_service.py`
- `python3 -B imap-monitor/macos/test_reader_launch.py`
- 真卷：`OPS53_DISK_IMAGE=1 python3 -B imap-monitor/macos/test_reader_launch.py DiskImageReader`

`scripts/check.py` 沒有納入這些（要先 `npm ci`；範圍限 `imap-monitor/macos/`），CI 只做語法檢查。

| 組 | 平台 | 證據 |
|---|---|---|
| `test_reader_port.mjs` | macOS、Linux | 釘選與閉包；上游原 client／server 的參考行為；worker 的替身確實生效、14 個指令經 IPC 回上游 bytes、broker 全部拒絕時每個指令都失敗（worker 不直接碰檔案系統）、上游拒絕後不再開檔、`latest` 最後是 status 再 current、每個 open 之後是同一 handle 的 read 與 close、opendir 第一筆不合格就只讀一筆並 closedir |
| `test_reader_service.py` `Protocol` | macOS、Linux | 經 peer-checked client 拿到上游 bytes；上游原 client 相容；30 筆原始請求與上游 `startReader` 逐 byte 相同；白名單與上游 `validCommand` 逐例相同，含全形與阿拉伯數字 |
| `ReadOrder` | macOS、Linux | 服務實際執行的操作清單：UUID 不是 v4 時只做 `lstat(root)`；status 不合 schema 時不碰 manifest／release／packet；`latest` 依上游最後讀回順序；上游重讀發現 status 被改就拒絕；路徑在根外、無效 handle、不允許的操作都拒絕，來源不變；每個 read 都接在同一路徑的 open 之後、之後 close；attempt-files 第一筆不合格時只讀一筆就 closedir |
| `PeerIdentity` | macOS、Linux | 未授權 requester 拿不到任何 byte、不觸發請求；reader uid 不符時一個 byte 都不送；Node requester 經 `reader_entry.pl client` 走同一條信任鏈（macOS＋CLT Python）：helper 摘要、入口 SHA、Python SHA、runtime 前綴摘要或路徑不符、程式目錄群組可寫、helper 目錄有 `__pycache__` 時都在連線前拒絕。**同一 uid 模擬** |
| `SourceBoundary` | macOS、Linux | symlink、hard link（open 階段就拒絕、不讀內容）、他人可寫、缺檔都拒絕且服務繼續；清單超量立即拒絕；檔案超過上限時上游依 open 回報的大小拒絕、不讀內容；open 之後檔案被換成新 inode 或就地改寫時，從已驗描述符的讀取都拒絕；上層目錄整個被換走時，在第一個 `pread` 之前就拒絕（一個 byte 都沒讀；檢查在實際讀取的同一組描述符上）；全掃兩輪唯讀。**卷身分與掛載根判斷是注入的 fake** |
| `StopConditions`／`Watchdog`／`WorkerIPC`／`HelperLoader` | macOS、Linux | 讀取失敗時，卷正常就繼續，卷失效就停止；最後卷檢查卡住時在期限內停止；來源 I/O 卡住時在期限內停止；來源回報卷變動後鎖存停止；worker 不回應、結束、操作過多、協定錯誤都停止；worker 不再消耗 pipe（4 MiB 回覆）時在期限內停止；慢速 requester 被切斷；watchdog 在期限加寬限後才觸發、可解除；緊急停止只送狀態、不碰 socket、狀態 pipe 滿時也立即結束；緩衝區裡的完整一行在期限後不派發；入口內嵌 loader 缺 `-S`、前綴不符、任一 helper 的 SHA 不符時拒絕；helper 旁放的 `json.py`、`socket.py`、同名套件都不會被載入；symlink 的 helper 開不了 |
| `test_reader_launch.py` `UpstreamPin`／`ProgramTree`／`Bootstrap`／`Entry`／`EntryDependencies`／`ApprovedRuntime`（macOS＋CLT）／`SupervisorCleanup`／`Layout`／`Isolation`／`ReadScope`／`LaunchArguments` | macOS、Linux | 釘選；程式樹與 runtime 摘要；bootstrap 只匯入標準庫、拒絕非釘選直譯器、拒絕指到樹外的 symlink；perl 入口的摘要與 bootstrap 逐例相同（含絕對路徑的 symlink）；中途經過樹外的 symlink 兩邊都拒絕；合成 Mach-O 的相依：樹內、`@executable_path`／`@loader_path`、系統封存卷、fat 檔都接受；樹外、`..` 走出樹、檔案不存在、`/usr/lib/../local`、任何 runpath 或 `@rpath` 相依都拒絕，截斷的 Mach-O 拒絕；fat 檔第二個架構才有問題時一樣拒絕；`LC_DYLD_ENVIRONMENT` 與非 `/usr/lib/dyld` 的 dylinker 拒絕；系統路徑在磁碟與 shared cache 都找不到時拒絕（macOS）；CLT Python 的原樣複本通過核准配置；在本體旁、上一層、前綴、前綴上一層加 `pyvenv.cfg`，或加 `pybuilddir.txt`、`Modules/Setup.local`、`python39.zip`、第二個標準庫目錄、改版本目錄名，都在 exec 前拒絕（macOS＋CLT）；收尾在服務收不回時（含日誌）仍守住單一期限，並列出交給它的描述符（持有狀態未知）；stderr 真的阻塞（接到已滿的 pipe）時收尾與日誌仍在期限內結束；重複呼叫不重做；正常收尾回收行程、釋放描述符、保留端點；某個描述符釋放失敗時記成狀態未知，其他照樣釋放；被換掉或未登記的端點不被動到；停止請求在 bind 前已到時，bind 與取樣照常完成，之後的安全點才中斷；期限已過時不啟動日誌寫入；日誌寫入卡住時在期限當下結束、不會之後寫出；一個描述符關閉卡住不拖住其他，期限當下的結果之後不被改寫；`ServiceGate`：只有 `GO <期限>` 才放行，`GO` 沒帶期限、EOF、其他內容、逾時都不派發；服務只在同一期限內（沒有寬限）接受 `COMMIT` 並回報 ACCEPTED，逾期、內容不符、逾時都不接受；接受途中到達的停止優先（不接受），解除遮罩後照常處理；控制 pipe 上 `COMMIT` 之前、同一次讀到或接受點之前到達的停止位元組、`COMMIT` 後 EOF 或多一行都不接受；讀完 `COMMIT` 後被拖過期限不接受；`GO` 只收整數奈秒（舊的小數格式拒絕）、行後多出位元組立即拒絕；受控時鐘：`ACK` 寫後時鐘 = 期限 −1 奈秒接受、= 期限或 +1 奈秒不接受，監督端同一整數比較同判；舊版取整反例（期限 100.0000000、t2 99.9999998）兩端同判；`ACK` 寫入前被延到期限後、或寫後時鐘跨期限都不接受；證據行寫不出去不派發；接受成立後證據晚寫不改判；`ApprovedConfig`：HA 人工驗收記錄缺件時服務與回收呼叫都拒絕、檢查呼叫不受影響、程式不自行建立記錄；記錄權限不是恰好 0600（0644／0640／0400／0700）、symlink、第二個連結都拒絕（missing）；JSON 壞、schema 不符、多鍵或缺鍵、任一核對項不是 pass 或缺項、核對者空白、核對時間沒有時區或無法解析或在未來都拒絕（invalid）；帳號、服務或回收的 label／plist 摘要、程式摘要不符都拒絕（mismatch）；plist 改動或程式改動後舊記錄被拒、重新驗收後通過；驗證前後記錄的 inode／mtime／內容不變、程式原始碼只在唯讀函式開啟記錄；正式位置沒有記錄時在查 launchd 前拒絕；放行條件每次重核記錄，執行中被移走或換成另一份就拒絕（`EndpointPremise`）；正式位置、保管者（root）與核准帳號（`chenkuichen`）寫死；入口不是 `env -i` 開頭、`env` 沒有 `-i`、`env -i` 多帶一個變數都拒絕；回收呼叫也要 launchd 出處（父行程不是 launchd、launchd 記錄的是服務的參數都拒絕）；launchd 生效設定帶工作目錄時拒絕；回收的 LaunchAgent 有 RunAtLoad／KeepAlive／EnvironmentVariables、label 與服務相同、少 `plistSha256` 都拒絕；帳號不是核准帳號時拒絕；實際啟動來源：父行程不是 launchd、launchd 的工作是別的 pid、launchd 記錄的參數少一個或多一個、plist 位置不同、不是 LaunchAgent、不在執行、重複欄位、空輸出、亂碼、截斷、參數區塊格式不符都拒絕；只驗不啟動的檢查呼叫不查 launchd；真的 launchd 查詢對不存在的 label 拒絕；完整相符的合成設定對服務、回收、檢查三種呼叫都通過；保管者只有 root 時本身分擁有的設定被拒、他人可寫、直屬目錄他人可寫、第二個連結、設定不存在都拒絕；帳號／端點／lock／程式摘要不符、多鍵或 schema 不同、任一驗收項不是 pass 或缺項、`acceptedBy` 空白都拒絕；plist 的 Label、ProgramArguments、多出 `EnvironmentVariables`／`UserName`／`Program`、任何位元組改動、他人可寫、執行入口不是 perl 入口都拒絕；實際參數少一個、多一個（含自填 `--trusted-uid`）、順序不同、沒有參數紀錄都拒絕；維護呼叫不是恰好「同一入口鏈＋`--reclaim`」都拒絕；`Reclaim`：紀錄沒送達或描述符未確認釋放時回收以非 0 結束；殘留端點在持鎖下移除、沒有殘留時不做事；有 reader 持鎖、端點仍可連線、不是核准的回收呼叫、設定不是 root 保管時都不動端點；收尾：判定用結構化結果，端點路徑含 `unknown` 時仍判定成功；紀錄只寫非阻塞 pipe（一般檔案、阻塞描述符、沒有通道都不寫）、期限後不寫、中繼卡住（pipe 滿）時在期限內回傳未確認；中繼寫完整行才回報送達、在期限內收尾；中繼的 stderr 卡住或寫入失敗時紀錄未確認、中繼在期限內被結束；中繼建立失敗不留下描述符；中繼啟動後才失敗時在期限內結束並回收中繼；`main()` 的拒絕訊息與中繼收尾用同一個期限、未預期例外也收掉中繼、回收沿用自己的收尾期限且中繼未確認時不以 0 結束（macOS）；中繼回報失敗後的紀錄一律未確認；紀錄沒送達或資源未確認時 `cleanupConfirmed` 為假；期限後才觀察到結束的行程不記成已回收；中繼在期限後才觀察到結束、紀錄 pipe 在期限後才關閉都不算確認且其餘資源照樣釋放；關閉時拋例外仍結束中繼並關閉另一個描述符；期限後才讀到的送達回報不計入；期限已用完時（中繼卡住、部分初始化）不再等待；紀錄 pipe 的關閉慢或卡住時主執行緒只等到期限、中繼照樣結束回收、回報 pipe 照樣關閉；等中繼途中拋錯仍 SIGKILL；中繼回收佔滿時段時回報 pipe 與紀錄 pipe 仍在期限內關閉；部分初始化時中繼回收佔滿時段，描述符仍各自處置；尚未開始的關閉執行緒在結果固定時被收回、之後不會 close（責任只交回一次）；整條 launcher（真中繼、真 finish）：正常 `--check-only` 回 0 且紀錄送達；worker 回收佔滿時段時描述符全部釋放、收尾紀錄 INCOMPLETE、中繼兩端釋放、回 1；登記資源後拒絕、worker 回收卡住時描述符全釋放、拒絕紀錄送達、回 2；回收執行緒無法建立時主執行緒仍 SIGKILL、描述符全釋放、回 1；`finish` 中一步拋錯時描述符照樣釋放、回 1；持鎖回收時 lock 的關閉執行緒建立失敗 → 回 1、責任交回呼叫端的 `cleanup['retained']`；清理執行緒建立失敗的那一項保留責任並記錄、其餘照樣關閉（`close_registered`、`finish`、回收都驗）；部分初始化時清理的 close 一個拋錯一個卡住，中繼照樣回收、兩項各自有結果、在期限內返回；中繼初始化的非 `OSError` 例外收乾淨後往外拋；`main()` 的 `finish()`／`log()` 拋錯時中繼仍收尾、中斷路徑不以 0 結束；`--check-only` 收據在中繼收尾之後、同一期限內輸出，stdout 卡住時在期限內以非 0 結束（macOS）；收尾：期限前開始、期限後才完成的關閉記成未確認，期限後才開始的執行緒不 close；`EndpointPremise`：沒有核准設定、設定在啟動後被換成另一份都拒絕；owner 本身分且 0700 的目錄、持鎖、相符端點通過；目錄 mode／owner 不符、未持鎖或 lock 檔被換、第二個寫入者、bind 前殘留、端點 mode／owner 不符或換成別的 inode 都拒絕；沒有略過條件的參數；`SupervisorHandover`（合成服務子行程）：ARMED 且未逾期才寫 COMMIT，收到 ACCEPTED（之前沒有 STOP）才 published；ARMED 後有 STOP、STOP 在 ACCEPTED 之前、子行程退出、停止請求、逾期才 ARMED、COMMIT 後期限內沒有 ACCEPTED、一直沒 ARMED 都不算就緒；沒有核准設定時不 bind、不啟動服務；服務正常結束但收尾紀錄沒送達時 `supervise` 回傳非 0；服務回報 SERVING 才宣告 READY；送 GO 後沒回報就收尾、不宣告；確認後、提交點前送來的真訊號優先（不送 GO）；提交中送達的訊號被擋到 GO 寫出後才記錄，之後不宣告 READY、停止服務；bind 前放行條件不符時不建立端點、不啟動服務；確認後端點被放寬時不送 GO；**真交握**（合成服務跑 `reader_service.accept_commit`，以檔案同步點暫停）：正常接受才派發並宣告 READY；`COMMIT` 已寫、服務尚未到接受點時監督程序收到真 SIGTERM → 服務不接受、不派發、不宣告 READY；監督程序查完停止請求、`COMMIT` 還沒寫時收到訊號 → 停止位元組排在前面、服務不接受；接受已成立、證據被拖到 SIGKILL 之後 → 回收後只有 `ACK` → `service_acceptance_unproven`、沒有派發、不記 READY；證據寫在監督程序期限後最後一次讀取之後、SIGKILL 之前 → 回收後讀到 → `published`、服務確實接受、非 0；檢查通過但 `ACK` 拖到最後讀取之後、SIGKILL 之前 → 服務不接受、`service_acceptance_unproven`；期限後回收逾時 → `service_acceptance_unknown`、不記 READY、收尾 INCOMPLETE；接受點之後、監督程序讀到 `ACCEPTED` 之前的停止 → 判 `published`、先轉送 SIGTERM 再寫 READY；READY 之後的停止轉送給服務；wakeup fd 裝不上時不送 GO；裁決後 wakeup fd 已解除；監督程序在期限前最後一次讀取之後才到的 `ACCEPTED`（期限前寫入）在期限後那一輪仍讀到；`AcceptanceFact`（兩端真判定邏輯、真 pipe、事件控制時點）：`ACK` 在期限後、最後讀取前入列 → 兩端同判未接受（unproven）；與服務的 STOP 同批 → stopped；`ACK` 在最後讀取後、kill 前入列 → 未接受；`ACK` 在期限前入列但寫後時鐘跨期限 → 未接受；期限內已接受、證據在期限後才到 → 兩端同判已接受（published）；證據在最後讀取後才到 → 回收後讀到（published-killed）；回收逾時或出錯 → unknown、不記 READY；正常接受不等期限；`SingleChildOwner`（實際 `start_reaper`／`finish`，假子行程＋假程序表：回收後同一數字 PID 改代表另一物件）：寬限內自行結束的子行程不收任何訊號；已回收、PID 已重用的子行程不收訊號；存活的子行程只經物件收一次 SIGKILL、回收後不再收；回收未確認時責任留在回收執行緒、主執行緒不碰；回收執行緒建不起來時主執行緒只經物件送一次就停手；回收後才出錯不再送訊號；`NoRawPidSignal`：launcher 原始碼沒有 `os.kill`／`os.killpg`；真 `supervise`（記錄代理包住真 Popen）：正常停止回服務自己的結束碼、收尾未確認回 1、GO 後失敗走例外收尾，三者交接後主執行緒都不再 poll／wait／送訊號；arm64e slice、fat 表與 slice header 不一致、slice 超出檔案、`MH_CIGAM_64`／`MH_CIGAM`／`FAT_CIGAM` 拒絕、樹內 dylib 是反位元組序時也拒絕（不跳過）；load commands 超出所屬 slice、`sizeofcmds` 與逐條總長不符、`cmdsize` 未對齊、名稱沒有 NUL 結尾、名稱位移落在固定欄位內、樹內相依是 arm64e 都拒絕；名稱含換行（ACL 查核無法逐項對應）時拒絕；啟動設定的查詢目錄可被他人寫入（含 sticky）時在 exec 前拒絕（macOS＋CLT）；`EndpointConfirmation`（macOS）：子行程 listen 的端點通過證明，同名換成別的 listener、pid 不符、名稱不存在都不通過，群組在建立時就繼承自目錄；service 模式的環境不是恰好 `PATH`／`LANG` 固定值時拒絕；樹外或懸空的 symlink、可寫項目、非信任 owner、讀不到的項目（ACL 無法查證）、延伸 ACL（含被 xattr 遮住 `+` 的情況，macOS）、noowners 卷（macOS）都拒絕；bootstrap 缺 `-S`／`-I`、前綴不符、程式樹有 bytecode 快取時拒絕；字串層與身分層隔離（含大小寫別名，檔案系統區分大小寫時 skip）；規則內容；參數錯誤在碰卷前拒絕 |
| `MacOSSandbox` | macOS | 真 `sandbox-exec`。服務規則：範圍內可讀；範圍外讀／stat、lock 讀寫、寫來源、寫程式樹、寫 socket 目錄以外的任何位置、其他位置 bind、對外 Unix 連線、TCP、spawn 都得 EPERM；繼承的 listener 可 accept。worker 規則：讀卷、讀 socket 目錄、寫入、TCP、spawn 都得 EPERM。自我檢查在規則放寬時拒絕；lock 不存在或是 symlink 時拒絕 |
| `ApprovedProgramTree` | macOS（工作目錄在 noowners 掛載的 `/Volumes/JCV-Projects`；位置以測試行程內改指的合成 `runtime/jcv-ops` 代替） | 已核准 SSD 程式樹：摘要等於 README 的獨立產製程式，也等於同內容放在執行所有權暫存目錄時的一般規則摘要；內容、相依、新增檔改動都改變摘要；symlink、hard link、`__pycache__`、`.pyc`、FIFO 拒絕（`program_tree_invalid`）；檔案、目錄、樹根、父層、祖先 group／other 可寫（含 sticky）或有延伸 ACL 都拒絕（`program_untrusted`）；名稱不是 40 位小寫十六進位、大寫、長度不符、不在核准父層下、經 symlink 的別名、程式寫死的卷不符，一律照一般規則拒絕；位置相符但卷執行所有權時 owner 仍是依據；共用 `trusted()`、runtime 前綴、`verify_executable`、`open_trusted_directory` 在 noowners 上仍拒絕 |
| `HaRecordLocation` | macOS（ACL 案例）、Linux | HA 記錄只讀 `<home>/.local/state/jcv-ops-reader/ops53-reader-ha-acceptance.json`：讀取前後 inode／mtime／內容與目錄內容不變；home 由帳號資料查得（`$HOME` 指到別處無影響；帳號 uid 不是執行身分、帳號不存在、home 經 symlink／相對／不正規／`/` 都拒絕）；記錄缺件、只有合成舊位置有記錄、狀態根不存在都拒絕且不自行建立；owner 不符、狀態根不是恰好 0700（含 sticky）、記錄不是 0600、狀態根／`.local`／home 是 symlink、記錄是 symlink／第二個連結／FIFO（不阻塞）／目錄都拒絕；home 以上各層不是 root 擁有（正式值）、home／`.local`／`.local/state`／home 父層 group 或 other 可寫、狀態根／記錄有延伸 ACL（含 deny）、home／`.local` 有 allow 項都拒絕（home／`.local` 只含 deny 項時放行，OPS-53／JO-4）；狀態根在 noowners 卷上拒絕。全部 `ha_acceptance_missing`。合成 home，不碰真人 home |
| `ApprovedLayoutReader` | macOS＋CLT＋`OPS53_DISK_IMAGE=1` | 等價分盤：程式樹是 noowners SSD 上合成「已核准位置」的完整複本（含已核實相依；入口與 bootstrap 複本裡寫死的父層一行改成合成位置），socket 目錄與 HA 記錄在 SSD 上執行所有權的 APFS 映像中的合成 home（`…/.local/state/jcv-ops-reader`）。繼承 `DiskImageReader` 全部案例（真服務、來源卷、runtime、殘留端點、持鎖回收、入口鏈釘選都照舊）。另驗：perl → bootstrap → launcher 全鏈走到 launcher 讀正式 root 核准設定才拒絕（`approved_config_untrusted`）；在拒絕 exec `/usr/bin/arch` 的 sandbox 下，相符時 perl 入口只剩 `exec_failed`，改程式、改相依、加檔案時 perl 在任何 Python 載入前就 `program_digest_mismatch`、加 symlink 時 `program_tree_invalid`，bootstrap 直接執行與 launcher 也各自拒絕；bootstrap 換掉、plist 釘選不符都拒絕；樹搬離核准位置時入口照一般規則 `ownership_not_enforced`。HA 記錄只在合成舊位置、狀態根 0750、記錄 0640、記錄 symlink、plist 改動而記錄未更新時，服務在開卷／建 socket 目錄／bind 之前、回收在取鎖之前拒絕（socket 目錄不存在、來源不變）；相符時 `--check-only` 收據、真服務就緒並回應、端點 0660、socket 目錄 0700；執行中記錄被移走時回收在取鎖前拒絕；停止後持鎖回收殘留端點；記錄未被改寫 |
| `StateAncestorAcl` | macOS（TMPDIR 在執行所有權的 APFS，例如 SSD 上 `-owners on` 的映像） | 真 home 形狀（`U`（代 `/Users`）／帳號 home 0755＋預設 `everyone deny delete`／`.local/state/jcv-ops-reader` 0700）：判定只收全 deny（含多項、繼承旗標、繼承來的 deny、一般檔），allow-only、deny＋allow 任一順序都拒；文字讀法項數不符、標頭不符、allow、欄位含冒號、亂碼都拒；`acl_get_fd_np` 失敗（EACCES、無 errno）、逐項讀取 EIO、未知標記、標記讀取失敗、零項、`acl_to_text` 失敗都拒（真 libc 包一層注入失敗）；HA 記錄：無 ACL 對照通過、home 預設 deny 通過、四個嚴格祖先都只含 deny 通過，同層在 `boot.trusted`／`rb.trusted_ancestor` 仍被拒；任一祖先 allow／混合拒、無權開下一層拒；`S` 或記錄帶 deny 拒、home／`/Users` 替身可他寫、`S` 0750、記錄 0640、`/Users` 替身非 root（正式值）、uid 不符、`.local` 是 symlink 都拒；socket 目錄：home 預設 deny 時 `S/socket` 建立為本身分 0700，任一祖先 allow／混合、`S` 帶 deny（`socket_parent_untrusted`）、`S/socket` 帶 deny（`socket_dir_identity`）、home 可他寫都拒；上層不是 `S`（`.local/state/other`、home）、其他 socket 根（帶 deny）、查不到核准帳號都照原規則拒；程式樹、runtime、`open_trusted_directory`、`require_trusted_chain`、perl `digest` 在 deny home 下仍拒（拿掉 ACL 的對照 perl 通過） |
| `HomeAclReclaim` | macOS（同上） | 持鎖回收：無 ACL 對照與 home 預設 deny 都 `stale_removed`；home 混 allow、`.local` allow、`S` 或 HA 記錄帶 deny → `ha_acceptance_missing`，`S/socket` 帶 deny → HA 記錄過關後 `socket_dir_identity`，都不動端點；復原後回收成功 |
| `HomeAclLayoutReader` | macOS＋CLT＋`OPS53_DISK_IMAGE=1` | 繼承 `ApprovedLayoutReader`（含 `DiskImageReader`）全部案例，合成 home 先帶預設 `everyone deny delete`：真服務 READY、`--check-only`、perl → bootstrap → launcher 入口鏈到讀正式 root 設定才停、持鎖回收照舊；另驗停點：home 混 allow → 服務 `ha_acceptance_missing`（不建 socket 目錄）、`--check-only` `socket_parent_untrusted`；`S` 帶 deny → 服務 `ha_acceptance_missing`、`--check-only` `socket_parent_untrusted`；`S/socket` 帶 deny → 服務 `socket_dir_identity`；復原後服務就緒 |
| `RuntimeAncestorAcl` | macOS（TMPDIR 在執行所有權的 APFS） | 真 home 形狀下的核准 Node（`<home>/.nvm/versions/node/v24.13.1/bin/node`）：home 預設 deny 時 launcher／bootstrap 帶 anchor 通過、不帶 anchor 照舊拒；六個嚴格祖先都只含 deny 通過；任一祖先 allow／deny＋allow 任一順序 → `runtime_untrusted`；`bin` 或本體帶 deny／allow → `runtime_untrusted`；釘選不符 → `runtime_digest_mismatch`；祖先可他寫、anchor 不是祖先、ACL 認不得 → `runtime_untrusted`；經 symlink → `runtime_invalid` |
| `PythonAncestorAcl` | macOS＋系統 perl＋CLT Python | CLT 複本放在真 home 形狀（`<home>/F/Versions/3.9`）：home、`Versions`、home 父層只含 deny 時 perl 入口（停在 bootstrap 釘選＝runtime 各關都過）與 bootstrap `verify_executable`＋`runtime_digest` 都通過；home／`Versions` allow 或混合 → perl `runtime_untrusted`（或 `runtime_search_path_writable`）、bootstrap `runtime_untrusted`；prefix、`lib`、`MacOS` 目錄、本體帶 deny → 兩者 `runtime_untrusted`；本體釘選不符 → 兩者 `runtime_digest_mismatch` |
| `HomeAclNodeLayoutReader` | macOS＋CLT＋`OPS53_DISK_IMAGE=1` | 繼承 `HomeAclLayoutReader`，核准 Node 移到帶預設 deny 的合成 home 下：真服務、入口鏈、回收照舊；`.nvm` allow、`bin`／本體 deny → 正式入口鏈（perl → bootstrap）`runtime_untrusted`、launcher 直跑 `runtime_untrusted`；home 混 allow → 入口鏈 `runtime_untrusted`、launcher 直跑先停在 HA 記錄 `ha_acceptance_missing` |
| `EndpointObjectAcl` | macOS（TMPDIR 在執行所有權的 APFS） | 真 home 形狀下：lock 帶 deny／allow／混合 ACL → 取鎖 `socket_lock_acl` 且鎖已放（另一描述符取得 `LOCK_NB`），無 ACL 對照通過；取鎖後 lock 加 ACL → GO 前 `endpoint_premise_lock`；bind 後端點加 ACL → GO 前 `endpoint_premise_endpoint`、`socket_identity` `reader_socket_acl`；bind 取樣讀的是端點名稱路徑（不是 listener fd）、看到 ACL 即 `reader_socket_acl`；服務接手的 `InheritedEndpoint.socket_identity` 端點帶 allow → `reader_socket_acl`、名稱換成另一個同 owner／mode 的 socket → `socket_path_changed`；回收：殘留端點帶 deny／allow → `stale_socket_acl`、lock 帶 ACL → `socket_lock_acl`，前後 (dev, ino, ctime) 不變；讀 ACL 途中名稱被換 → `socket_path_changed`、兩個 socket 都沒刪；ACL 讀不到（libc 不可用）視為有 ACL → 拒絕；拿掉 ACL 後回收成功 |
| `SourceApproval` | macOS、Linux | 寫死的核准來源五值；只有逐字相同才選中（recovery／snapshot 卷、錯 UUID、祖先或子目錄當 root、尾斜線、根以外 site、別的 lock、沒有 lock、多一把 lock、掛載點尾斜線或大小寫不同都不選中）；服務端掛載點不是寫死值、身分不是四層都拒絕（`source_exception_invalid`） |
| `ApprovedNoownersSource` | macOS＋CLT＋`OPS53_DISK_IMAGE=1` | 合成 noowners APFS（`hdiutil -owners off`）代替核准卷，程式樹複本與測試行程只改寫死的掛載點／UUID 兩行：未選中時 `ownership_not_enforced`（首版行為）；選中後 `--check-only` 通過（`sourceNoowners: true`，`ownershipEnforced: false`）、真服務回應全部合成指令、停止後來源指紋不變；祖先當 root、根以外 site、別的 lock、多一把 lock、同卷兄弟樹、另一個 noowners 卷都 `ownership_not_enforced`；`data/runs`、`data/manifests` 0775 與 `data` 帶 ACL 照舊 `source_untrusted`；共同鎖為 0664 一般檔時通過；根身分（09:0x）：`data` 本身的 `lstat` 只在名稱所指正是釘選目錄時通過，釘選身分不同、同卷同名換根、`data` 不存在、換成 symlink（`lstat`／`readlink`）都不回成功；真服務的 `release-path` 在換根後回 `MONITOR_READER_UNAVAILABLE`、復原後回原路徑；服務端：`data` 下的開檔／讀、`data` 本身通過，兄弟樹、祖先列目錄、沒有例外、`data` 身分不同、掛載性質認不得都 `ownership_not_enforced`；Node 在帶預設 deny 的真 home 形狀下 `verify_executable` 回 `runtime_untrusted`（無 ACL 對照通過） |
| `DiskImageReader` | macOS＋`OPS53_DISK_IMAGE=1` | 程式樹複製到暫存 APFS 目錄；runtime 用 root 擁有的 CLT Python（前綴整棵驗）與複製到可信暫存目錄的 node；入口鏈的釘選與拒絕由正式入口鏈（perl 入口 → bootstrap → launcher）驗；需要真的服務的項目，以同一個核准 runtime 直接執行 launcher，只在該行程內把寫死的核准設定位置、保管者、核准帳號與 launchd 工作紀錄指向合成 fixture（正式入口沒有這條路；這些成功案例不證明 launchd 出處）。驗了：`--check-only` 收據；14 個指令；`release-path` 邏輯根；上游原 client 相容；requester uid 不符拒送；未授權 requester 被丟棄；第二個啟動者；一般卸載被拒；SIGTERM 後 worker 結束、端點保留並記錄（`identity confirmed at <時間>`；持鎖回收或測試的人工回收後才能再啟動）；socket 目錄是 owner 本身分的 `0700`；來源與 lock 未變；執行中強制卸載或換卷都停止；缺卷、同名普通目錄、他卷、忽略所有權、程式摘要、runtime 摘要、bootstrap 摘要、非釘選直譯器、實際參數多一個（自填信任身分）、殘留 socket 都拒絕；正式入口鏈在正式位置沒有 root 保管的設定時拒絕（`approved_config_untrusted`，同時證明入口鏈的釘選都通過）；以核准的回收呼叫持鎖回收殘留端點後可重新啟動，reader 在跑時回收被拒（`socket_endpoint_live`）；端點未通過確認時，已授權的請求在 backlog 拿不到任何回覆、服務停止；確認期間收到停止請求時不送 GO、不宣告就緒；服務在 READY 前就結束（模擬 sandbox-exec／直譯器在接手前退出）、spawn 失敗、READY 前收到 SIGTERM、`prepare()` 之後立刻有停止請求時，bind 了但連不上、監督程序回收服務子行程與 worker、釋放描述符、保留端點；人工回收端點後可重新啟動 |

**開發機 runtime 的實測結果**：nvm 的 node 在家目錄下，家目錄有 ACL；Homebrew Python 的 Cellar 群組可寫。
兩者都被正確地以 `runtime_untrusted` 拒絕。正式安裝要把 runtime 放在只有信任身分能改的位置。

### reader 移植沒驗到的（mock 不算實機證據）

| 未驗項 | 原因 | 後續驗證方式（HA 安裝卡） |
|---|---|---|
| 原 jcv-courses 協定測試 | baseCommit 的測試對應舊版原碼，且要閉包外 fixture；只用合成資料驗原契約 | 若 HA 能提供與封存 bytes 相同的測試檔與 fixture 固定來源，再補跑 |
| 單帳號模型下的連線範圍：reader 與 requester 都是 `chenkuichen`、socket 目錄 `0700` | HA 12/1 裁決不建專用帳號、不改 ACL；測試都在同一 uid | 安裝卡在 `chenkuichen` 的 LaunchAgent 下驗 socket 目錄 owner／`0700`、端點 owner／`0660`，並以錯誤 `--server-uid` 實測 requester 拒送 |
| 正式程式樹與 runtime 的所有權、各摘要的保管位置 | 測試用暫存複本與本身分；已核准 SSD 程式樹只在合成位置（測試行程與複本裡改指寫死的父層）驗，沒有在 `/Volumes/JCV-Projects/runtime/jcv-ops/` 建任何東西 | 安裝卡依「安裝說明」產製與讀回 `R` 的 `programDigest`；runtime 仍在 root 擁有的路徑；`--program-digest`、`--python-prefix-digest`、`--node-sha256`、`--python-sha256` 寫進 root 擁有的 launchd plist |
| 真 home 與其祖先的權限、ACL | 不讀、不測真人 home；測試用 SSD 上執行所有權的合成 APFS 裡的真 home 形狀（home 0755、預設 `everyone deny delete`），home 以上各層的保管者在測試行程內改指為本身分 | 安裝卡預檢 `/`、`/Users`、home、`.local`、`.local/state`、`S`、`S/socket` 各層 owner／mode／ACL；`S` 的嚴格祖先只含 deny 項可通過，任何 allow、`S` 以下有 ACL 都會拒絕，需另交 HA，不改 ACL 湊通過 |
| client 模式（requester helper）放在已核准 SSD 程式樹 | 本次例外只及 service 入口、bootstrap、launcher；client 模式的 helper 仍要所有權 | monitor 安裝另案處理 |
| 驗證到執行之間的空窗（perl 入口驗完到 Python 載入） | 只有信任身分能改；入口已驗 owner／mode／ACL 與檔案系統所有權，無法做到原子 | 由 root 擁有的 plist 與 root 擁有的 runtime／程式樹保證；安裝卡驗 |
| `/usr/bin/perl`、`/bin/ls`、`/bin/df`、`/sbin/mount` 本身 | 系統卷封存的系統程式，視為作業系統的一部分 | 安裝卡確認 SIP／系統卷封存啟用 |
| 卷外讀取的最小權限 | sandbox 對卷外讀取採預設允許 | 安裝卡以正式身分與規則驗 |
| launchd 下的行為 | 不碰 launchd | 安裝卡以真 plist 啟動後重跑拒絕項 |
| 端點只由本案 LaunchAgent 建立、所有核准維護入口共用 reader lock | HA 12/1 裁決列為安裝驗收；同 UID 與 root 視為可信，程式不偵測非合作程序 | 安裝卡（擬稿，過審後交 HA）列出每個入口並驗收；啟用排程另請示 |
| socket 端點的回收 | 服務與監督程序不刪端點；殘留時照上游拒絕啟動 | 只用核准設定寫明的持鎖回收呼叫（同一入口鏈加 `--reclaim`）：它持同一把 reader lock 直到回收完成；安裝卡驗收時演練一次，並確認沒有其他回收方式（不直接 `rm`） |
| launchd 生效設定（HA 12/3 裁決：安裝時人工驗收） | 沒有公開 API 能讀出已載入工作的完整生效設定；`launchctl print` 的輸出依 launchctl(1) 不是 API。依 HA 裁決改採人工驗收，程式只讀 HA 記錄並核對摘要；這不是執行期證明 | 安裝卡（見下「HA 人工驗收記錄」）：HA 核 plist SHA-256、以 `launchctl print` 讀回 Program／ProgramArguments／RunAtLoad／KeepAlive 與核准內容一致、確認服務與回收 plist 都沒有 StartInterval、StartCalendarInterval、WatchPaths 等自動觸發鍵，再人工寫 0600 記錄。plist 或程式改動就重新驗收。本輪只做程式與離線合成正反測，沒有跑現役 launchctl、沒有建正式記錄 |
| 實際啟動來源（launchd 工作紀錄）與入口前環境 | 不碰 launchd、不建 LaunchAgent；入口前環境由核准的 `env -i` 前綴決定、入口自己核對（測試以 `env -i` 與不乾淨的環境各跑一次）；解析器以本機既有工作的唯讀查詢對照格式，判定以合成的 launchd 紀錄驗允許與拒絕；真的查詢對不存在的 label 拒絕 | 安裝卡以核准的 LaunchAgent 啟動後，確認 `launchctl print` 的 pid／arguments 與核准設定相符且送出 GO；並以手動執行同一條命令（不是 launchd 啟動）確認被拒（`launch_source_mismatch`） |
| 核准設定的產生與保管 | 程式只驗不產生；測試只在本測試行程內把寫死的位置與保管者改指到合成 fixture；正式入口鏈（perl → bootstrap → launcher）在正式位置沒有設定時拒絕（`approved_config_untrusted`） | HA 現場驗收後在 `/Library/Application Support/jcv-ops/` 產生設定、在 `/Library/LaunchAgents/` 放 plist，兩者都由 root 保管；以缺設定、改一個欄位、改 plist、多一個參數各啟動一次，確認都不送 GO |
| 就緒接受的已知限制（R21） | 有效接受＝服務寫 `ACK` 後讀到 `t2 < 期限`，證據 `ACCEPTED <t2>` 在之後才寫。服務在 `t2 < 期限` 之後、證據寫出之前被結束（或證據寫入失敗）時，接受已發生但不可觀測：服務沒有派發，監督程序記 `service_acceptance_unproven`、不記 READY；`t2` 是服務自己的時鐘讀值，同 UID 程序可偽造，屬既有單帳號信任模型。兩者都不會造成錯誤資料或重複寫入（reader 唯讀；READY 只在證據存在時寫一次） | 交 HA 作已知限制；不延長期限 |
| 不可中斷 I/O 的實卷演練 | 只用注入的慢速 probe 驗「期限內停止」 | 安裝卡以 launchd 監看並以實卷演練 |
| 正式實卷熱插拔、網路卷 | 只用暫存映像 | 現場以實卷演練 |
| producer 真實鎖語義 | 只用合成 lock 檔驗「讀不到、改不了、不變」 | ledger producer 原碼與鎖語義取得後驗證 |
| hard link | 沿用 #66：來源檔 `st_nlink` 必須是 1 | 若 producer 實際使用 hard link，要另議 |

---

# 第一階段（PR #66）：平台邊界

| 檔案 | 用途 |
|---|---|
| `reader_boundary.py` | 來源綁定（`SourceRoot`）、Unix socket 端點（`SocketEndpoint`、`connect`）、sandbox 規則（`sandbox_profile`） |
| `test_reader_boundary.py` | 合成 fixture 的離線測試 |

`scripts/check.py` 沒有納入這組測試（本階段範圍限 `imap-monitor/macos/`），CI 只做語法檢查。
要手動跑：`python3 -B imap-monitor/macos/test_reader_boundary.py`。

### 安裝說明：已核准 SSD 程式樹與 HA 人工驗收記錄（擬稿；正式安裝卡由助理另審，過審後交 HA；本輪不執行）

本段是操作說明，不是安裝授權；啟用排程前先問本人。本輪沒有建立任何正式目錄、記錄或 plist。分盤依 HA 12/3 14:0x 裁決：

- `R=/Volumes/JCV-Projects/runtime/jcv-ops/<完整核准 SHA>`：程式（獨立正式版，平鋪 `imap-monitor/macos` 子樹＋已核實的
  `upstream/node_modules`）。不是 clone、worktree 或 symlink；不在內碟。
- `S=<chenkuichen 的真實 home>/.local/state/jcv-ops-reader`（`0700`）：HA 人工記錄 `S/ops53-reader-ha-acceptance.json`
  （`chenkuichen`、`0600`）、`S/socket/`（端點與共同鎖）、reader 的小型執行狀態。內碟 APFS 執行所有權。
- root 核准設定 `/Library/Application Support/jcv-ops/ops53-reader-approved.json` 與兩份 `/Library/LaunchAgents/<label>.plist`
  的位置與 root 保管規則不變，不跟著搬。

**`programDigest` 的產製與讀回（預期值不由 `R` 自己產生）。** 摘要＝`sha256(concat(相對路徑 NUL 內容 sha256 LF))`，
逐目錄依名稱排序、深度優先；只含目錄與一般檔。`reader_entry.pl digest` 是 runtime 前綴摘要（允許 symlink、不擋
bytecode／hard link），**不是**程式樹驗證，不可代用。

1. **staging（可信來源）**：在 `runtime/jcv-ops/` 同卷建私有空目錄 `T`（不是 `R`），
   `set -o pipefail; git -C <開發 repo> archive <SHA>:imap-monitor/macos | tar -x -C "$T"`，兩端退出碼都要 0。
   `cd "$T/upstream" && npm ci --ignore-scripts`，再以 staging 本身（尚未放上正式位置、由核准 SHA 匯出）核相依：
   `/usr/bin/env -i PATH=/usr/bin:/bin LANG=C <核准 python> -I -B -S -c 'import sys; sys.path.insert(0, sys.argv[1]); import reader_launch as l; print(l.verify_upstream())' "$T"`，
   結果必須是 `files` 17、`nodeModules` 537，`manifestSha256`／`release` 等於 `PIN.json`。`find "$T" -type l -o -name __pycache__ -o -name '*.py[co]'`
   必須沒有輸出；`ls -lReA "$T"` 不得出現 ACL 行；目錄與檔案不得 group／other 可寫。
2. **預期值（獨立實作，不 import 樹內程式）**：把下面這段（取自核准 SHA 的本 README：
   `git -C <開發 repo> show <SHA>:imap-monitor/macos/README.md`）存成樹外的檔案，以系統 Python 執行
   `/usr/bin/python3 -I -B -S <檔案> "$T"`，輸出即預期 `programDigest`：

<!-- ops53-independent-digest -->
```python
import hashlib, os, stat, sys
def walk(directory, prefix, lines):
    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        info = os.lstat(path)
        if stat.S_ISDIR(info.st_mode):
            walk(path, prefix + name + '/', lines)
        elif stat.S_ISREG(info.st_mode):
            with open(path, 'rb') as handle:
                lines.append(prefix + name + '\0' + hashlib.sha256(handle.read()).hexdigest() + '\n')
        else:
            sys.exit('not a directory or regular file: ' + prefix + name)
lines = []
walk(sys.argv[1], '', lines)
print(hashlib.sha256(''.join(lines).encode()).hexdigest())
```

3. **放上正式位置**：`R` 必須尚不存在；以同卷 `mv "$T" "$R"`（rename，不覆蓋、不複製）。`git -C "$R" rev-parse --git-common-dir`
   應失敗。`R` 與其父層（`/Volumes/JCV-Projects/runtime`、`…/jcv-ops`）不得 group／other 可寫、不得有延伸 ACL。
4. **讀回（受審實作、但不用 `R` 自己的檔案）**：`git -C <開發 repo> show <SHA>:imap-monitor/macos/reader_bootstrap.py`
   存到樹外的私有目錄 `V/reader_bootstrap.py`，再執行
   `/usr/bin/env -i PATH=/usr/bin:/bin LANG=C <核准 python> -I -B -S -c 'import sys; sys.path.insert(0, sys.argv[1]); import reader_bootstrap as b; print(b.program_digest(sys.argv[2], frozenset(int(u) for u in sys.argv[3:])))' "$V" "$R" <與 plist 相同的每個 --trusted-uid>`。
   這條走已核准 SSD 程式樹的規則；輸出必須等於第 2 步的預期值。`--bootstrap-sha256` 是
   `git -C <開發 repo> show <SHA>:imap-monitor/macos/reader_bootstrap.py | shasum -a 256`，也要等於 `R/reader_bootstrap.py` 的 SHA-256。
5. 預期值必須和兩份 plist 的 `--program-digest`、root 核准設定的 `programDigest` 逐字相同；HA 記錄寫入後讀回再核一次。

**首次安裝順序（與 R1 後修訂卡一致；細節以過審的安裝卡為準）**：(1) 預檢、留回退點；(2)–(3) 依上面產製完整 `R`、核對
pin，放好 root 核准設定與兩份 plist（此時**不需要也不讀** HA 記錄）；(4) 在不自動啟動的條件下由 HA 人工核對兩個
label（`launchctl print` 的 Program／ProgramArguments／RunAtLoad／KeepAlive、沒有 StartInterval／StartCalendarInterval／
WatchPaths／QueueDirectories／StartOnMount 等自動觸發鍵、回收只有手動 kickstart）；(5) 全部相符才由 HA **人工**寫
`S/ops53-reader-ha-acceptance.json`（鍵見上「生效設定」；`chown chenkuichen`、`chmod 0600`；`S` 維持 `chenkuichen`、`0700`），
再讀回核對；(6) 另行核准的手動正反驗收。程式與腳本都不產生這份記錄。`--check-only` 會建 socket 目錄、取鎖並啟動
worker，不能代驗 GO、READY 或回收。

**變更與信任的已知限制（HA 12/3 裁決記成已知限制）**：

- 同 UID 視為可信（12/1 單帳號模型）。核對之後若有人以同 UID 就地替換程式樹或 plist，程式在**下一次**放行核對時才會
  因摘要不符拒絕；已在跑的服務、或在兩次核對之間就地替換的檔案，可能讓未驗的版本被放行。noowners 的 `R` 只靠摘要，
  摘要不是防止同 UID 就地替換的原子保證。
- 程式樹或任一 plist 有任何改動，人工驗收即失效：**先停舊版本**，以新的 `R`（新 SHA 目錄）放新版本（不就地改舊目錄），
  重新產製／讀回摘要、重新人工核對、重寫 HA 記錄，再啟動。
- 停止與接受同時發生時，停止前可能再處理**一個**已排隊的唯讀請求（reader 對來源唯讀，不會造成錯誤資料或重複寫入）。
- 真 home 祖先的 deny-only ACL（OPS-53／JO-4，HA 12/5 07:12 預檢見 home 帶預設 `0: group:everyone deny delete` 而停）：
  只在「核准帳號真實 home（`pwd`，不讀 `$HOME`）下狀態根 `S=<home>/.local/state/jcv-ops-reader` 的嚴格祖先」這條鏈，
  延伸 ACL 改為「沒有，或每一項都是 deny」即可通過；deny 只收回 mode 給的權限，不會把修改權授給其他身分。判定
  （`reader_launch.ancestor_acl_kind`，同一個描述符只取樣一次）：`acl_get_fd_np` 取得後，逐項 `acl_get_tag_type`
  必須都是 `ACL_EXTENDED_DENY`，`acl_to_text` 的文字也必須恰好同樣項數、每行第 5 欄是 `deny`（可帶 `,file_inherit`
  等旗標），至少一項、至多 64 項。任何 allow（含與 deny 混合、任何順序）、未知標記、零項、讀取或解析失敗、兩種讀法
  不一致、非 macOS 的任何延伸 ACL：一律拒絕。用到的兩處：HA 記錄的 `open_ha_state_directory`（`/` 到 `.local/state`；
  `S` 仍照 `boot.trusted` 不得有 ACL）、`ReaderEndpoint.open_directory`（只有 socket 目錄的上層**恰好是** `S` 時，
  `/` 到 `S` 的上一層改用同一判定，`S` 本身仍 `rb.trusted_ancestor`；其他 socket 根、執行身分不是核准帳號一律原規則）。
  `S` 本身、socket 目錄、HA 記錄、`reader.sock.lock`、`reader.sock` 仍拒任何延伸 ACL（下一項）。owner／mode／所有權
  生效／不是 symlink／逐層 `O_NOFOLLOW` 照舊。共用的 `boot.trusted`、`rb.trusted_ancestor`、`rb.has_acl`、
  `rb.require_trusted_chain` 的預設與 perl 入口的預設都沒有放寬：程式樹、root 核准設定、plist 照舊拒任何延伸 ACL；
  `--python`／`--node` 只有所在目錄（python 為 prefix）的嚴格祖先改用同一判定（下面「核准 Node／Python」）。perl 入口與 bootstrap 不碰 `S` 這條鏈（它們只驗程式樹、runtime、直譯器與 node），
  所以不會在前面先拒。不改家目錄 ACL，沒有旗標或寬鬆 fallback。
- lock 與端點本身的延伸 ACL（OPS-53／JO-4 續作，HA 12/5 08:05；父目錄 `0700` 且無 ACL 不能證明子項沒有 ACL）：
  - `reader.sock.lock`：`ReaderEndpoint.acquire()` 在 #66 的 `O_NOFOLLOW`／一般檔／owner／單一連結／`flock` 之後，以
    **同一個持有的描述符**（就是名稱所指的 vnode）核無 ACL；有或無法判定就放鎖、關描述符、`socket_lock_acl`。正常服務
    （`prepare`）與持鎖回收都經此。GO 前的 `lock_is_held()` 在核「持有描述符與名稱同一 inode」之後再核同一描述符無
    ACL，不符 `endpoint_premise_lock`。
  - `reader.sock`：Unix socket 的檔案系統物件不能 `open`，listener／連線的 socket fd 也不是那個 vnode，所以以路徑
    `acl_get_link_np`（不跟 symlink）讀 ACL，讀前讀後核「socket 目錄名稱仍是持有的目錄 fd、端點名稱仍是本次取樣的
    (dev, ino)、ctime 不變」（`rb.named_acl_absent`；改 ACL 會改 ctime）。用在：bind 後取樣（`bind_endpoint` →
    `ReaderEndpoint.socket_identity`，`reader_socket_acl`）、GO 前放行條件（`endpoint_premise_endpoint`）、服務接手後
    listen 時的身分檢查（`reader_service.InheritedEndpoint.socket_identity`，`reader_socket_acl`）。名稱被換成別的
    物件：`socket_path_changed`。
  - 持鎖回收（`ReaderEndpoint.clear_stale`，取代 #66 同名方法、條件不減）：取得 lock（同上）→ 殘留端點 type／owner／
    group／mode → 連線探測前核 ACL（同一 inode、ctime 等於最初取樣）→ 探測被拒 → 移除前再核一次 → 才 `unlink`。有 ACL
    `stale_socket_acl`、身分或 ctime 有變 `socket_path_changed`，都不動端點、照原收尾釋放描述符。
- 核准 noowners 來源（OPS-53／JO-4 續作，HA 12/5 08:05；12/1 單帳號信任模型下 HA 接受的已知限制）：
  `reader_source` 寫死唯一一組來源：掛載點 `/Volumes/JCV-Projects`、VolumeUUID `88DFC98B-A54D-45E4-9099-9B069B9B843A`、
  root `runtime/imap-producer/data`、site `runtime/imap-producer/data/site`、共同鎖 `runtime/imap-producer/data/state/run.lock`
  （producer／ledger-close 同一把；0664 一般檔，與 `reader.sock.lock` 不同鎖，reader 只核它是卷內一般檔、sandbox 讀寫皆禁）。
  參數逐字等於這組值（`approved_noowners_source`，只有 macOS，不比前綴；lock 恰好這一把）才「選中」，參數本身不能
  授權別的值。launcher 在已驗 UUID 的掛載根描述符上逐層 `O_NOFOLLOW` 開出 掛載根→`runtime`→`imap-producer`→`data`
  的 (dev, ino)（`approved_source_keys`），交給服務；服務再核寫死的掛載點／UUID／root／site 才採用。只略過「所有權
  生效」一項（`require_source_chain`）：該描述符在掛載根以下、`fstatfs` 確知是 apfs＋`MNT_IGNORE_OWNERSHIP`、掛載點正是
  核准掛載點（`known_noowners`；讀不到或認不得照舊 `ownership_not_enforced`）、沿途每一層等於同一組目錄身分、操作目標
  在 `data` 之下（含 `data` 本身）。祖先（`runtime`、`imap-producer`）只能作為必經路徑，不能當讀取目標；兄弟樹、其他卷
  （含 `jcv-imap-recovery`、`jcv-prod-snapshot`）、同卷其他目錄照舊拒絕。owner（noowners 的合成值仍要在信任集合）、
  group／other 不可寫、延伸 ACL、hard link、同一裝置、唯讀、sandbox 與鎖約束照舊。不改卷所有權。
  操作目標正是 `data` 本身、而它以名稱取樣時（上游每個指令先 `lstat(root)`，`release-path` 只靠這一步），名稱所指的
  物件也必須就是釘選的那個目錄（同一 (dev, ino)，`lstat` 前後各核一次；HA 12/5 09:0x）；不符、取不到或被換成 symlink
  都不回成功結果（`source_root_changed`）。
  `VerifiedSource.read()`（#66 `SourceRoot`，服務請求路徑不用）不在例外內，照舊拒絕。
- 核准 Node／Python 的嚴格祖先（OPS-53／JO-4，HA 12/5 08:3x）：`S` 祖先用的 deny-only 判定提成共用核心
  `reader_bootstrap.ancestor_acl_kind`／`trusted(..., deny_only_acl=True)`（bootstrap 只用標準庫，驗證前不載入本地模組；
  launcher 的 `S` 鏈只沿用同一份）。只給這些核准用途，以 anchor 指定「到哪一層之前」：
  - `--node`（有 `--node-sha256` 釘選）：anchor＝所在目錄。所在目錄的嚴格祖先（例如 `/`、`/Users`、home、`.nvm`、
    `versions`、`node`、`v24.13.1`）接受只含 deny；`bin` 本身與 `node` 本體照舊拒任何 ACL。bootstrap `verify` 與
    launcher `prepare` 都這樣呼叫 `verify_executable`；perl 入口不驗 node。
  - `--python`（有 `--python-sha256` 與 `--python-prefix-digest` 釘選）：anchor＝`--python-prefix`（bootstrap 先核 prefix
    正規且包含本體，才拿它當 anchor）。prefix 的嚴格祖先接受只含 deny；prefix 本身、整棵受檢子樹（含 `MacOS` 目錄）、
    本體照舊。perl 入口同規則：`trusted_file($python, …, $prefix)`、`runtime_digest` 的 `trusted_chain($prefix, …, $prefix)`，
    以及啟動設定查詢目錄中 prefix 的上一層；判讀 `ls -lden`：權限欄後可有 `@`／`+`，其後每行必須是
    「 <連號>: <UUID> [inherited ]deny <權限>」，allow、認不得的行、標了 `+` 卻沒有項目行都拒絕。
  - 預設（沒有 anchor）照舊拒任何延伸 ACL：程式樹、helper、來源、root 設定、plist、其他 runtime 路徑不受影響。
    allow／混合／未知／讀取失敗拒絕；owner／mode、卷所有權、不是 symlink、檔案與 prefix 摘要釘選照舊。
  - perl 入口與 bootstrap 各自獨立實作同一規則（不同語言無法共用程式碼），以同一組合成案例對照（`PythonAncestorAcl`）。
- `S` 底下由 launchd 寫的 StandardOut／StandardError 檔不是 reader 的安全物件，程式不檢查（HA 12/5 08:3x 接受的已知
  限制）。程式逐一檢查的 `S` 物件只有：`S` 本身、`S/socket`、`reader.sock.lock`、`reader.sock`、HA 記錄；不是「`S` 的所有
  後代都逐檔檢查」。
- **仍不成立的安裝前提（不改程式規則）**：`data/runs`、`data/manifests`（現場另有 `indices`、`raw`）為 `0775`：
  `check_trusted_tree` → `require_source_chain` 的 group 可寫規則獨立於所有權，回 `source_untrusted`（合成 noowners 卷實測）。
  依 HA 12/5 08:3x，由 HA 在 12/7 21:00 安裝步驟記舊 mode 後 `chmod g-w`、讀回後才建 reader；程式不自修，不動
  `data/state/run.lock`。在那之前不能宣稱整條入口鏈在正式環境可用。

## 信任模型（來源讀取的保證只在這個前提下成立）

**前提**：從 `/` 到核准檔的每一層（掛載點上層、掛載根、卷內各層目錄、核准檔本身），都只能
由信任身分修改。`SourceRoot(trusted_uids=...)` 是信任集合，預設只有 root，正式值由安裝卡決定
（例如加上 producer 的 uid）。每一層都要符合：

- 所在檔案系統確實執行 owner／mode：用已開啟的 fd 做 `fstatfs`。macOS 一期**只接受 APFS**，
  且掛載旗標不得有 `MNT_IGNORE_OWNERSHIP`（忽略所有權時 `st_uid` 是合成值，權限判斷不看
  owner）。HFS+ 即使啟用所有權，磁碟上存成 `_unknown` 的 owner 仍可能浮動（`hdiutil(1)`），
  從 fd 無法可靠排除，所以 HFS+ 與其他類型一律拒絕；不提供 HFS+ 支援。信任集合也不得含
  `_unknown`（uid 99）。Linux（只供離線測試）類型白名單為 ext2–4／xfs／btrfs／tmpfs，但實測
  只在 ext4 上跑過，其餘類型的權限行為未經實測。判定不了就拒絕，回
  `ownership_not_enforced`。這條先驗，因為下面幾條只有在所有權生效時才有意義；
- owner 屬於信任集合；
- 沒有延伸 ACL（macOS `acl_get_fd_np`、Linux `system.posix_acl_*`；判斷不了就當作有）；
- group／other 不可寫。唯一例外是 root 擁有的 sticky 目錄（如 Linux `/tmp`）：它不能是
  最後一層，下一層也必須由信任身分擁有。

**驗證時點與結果**：都用手上已開啟的 fd 檢查。
- **讀前拒絕**：開檔後、讀任何資料前驗一次。不符就拒絕，一個 byte 都不讀。
- **讀後不回傳**：讀完、重走並核完父子鏈後，兩組 fd 再各驗一次。不符就拒絕，已讀的資料
  丟棄、不回傳給呼叫端。這一步是取樣，只能發現取樣當下的狀態。

拒絕碼：檔案系統不執行所有權回 `ownership_not_enforced`；其他條件不符時，卷外回
`mount_ancestor_untrusted`，卷內與核准檔回 `source_untrusted`。

**保證**：前提成立時，非信任身分無法改名、替換、新增或刪除路徑上的任何一層，也無法改核准檔
內容。所以讀取期間若路徑或內容有變，一定是信任身分做的（見「不保證」）；非信任身分無法讓
reader 讀到核准路徑以外的資料。

**不保證**：
- 信任身分本身的動作。root 可以做任何事；producer 在讀取期間的並行寫入只能偵測，不能阻止。
- 下方第 5–7 條的逐層取樣（fd key、ctime、重走、父子鏈）只用來偵測信任身分的並行變動，
  偵測到就拒絕、由呼叫端重試。它**不是原子保證**：信任身分在取樣之間的變動可能漏掉。
- 卸載、重新掛載也屬於信任身分（root／DiskArbitration）的動作，由卷身分檢查偵測。非 root
  使用者在 macOS 只能掛在自己擁有的目錄上，這是平台前提，本 PR 未實證。

## 不變條件

**來源（`SourceRoot.read`）**
0. 信任前提（見上節）在讀資料前與最後各驗一次；不符即拒絕。
1. 掛載點從 `/` 逐層 `O_NOFOLLOW|O_DIRECTORY` 開啟；任何一層是 symlink 即拒絕。
2. 掛載判斷用描述符：掛載根與上一層 `st_dev` 不同。
3. 卷身分綁在已開啟的掛載點描述符上：`fstatfs(fd)` 取裝置與掛載點，再用裝置問
   `diskutil` 拿 `VolumeUUID`（`DeviceNode`、`MountPoint` 都要相符），最後再 `fstatfs(fd)`
   確認沒變。身分包含 UUID、fsid、`st_dev`、`st_ino`。
4. 核准檔：從掛載描述符逐層 `O_NOFOLLOW` 開啟，每層同一 `st_dev`；必須是一般檔，
   `st_nlink == 1`（不信任 hard link；若原 reader 需要，要等原碼與契約再議），大小有上限。
5. 讀前讀後同一 fd 的 `(dev, ino, size, mtime_ns, ctime_ns, nlink)` 必須相同，讀到的量不得超過
   開檔時大小。
6. 描述符仍開著時，用同一掛載描述符再探一次卷，身分必須相同。
7. 從 `/` 重走掛載點與核准路徑，取樣比對是否同一卷、同一檔、同一 key。沿途目錄（含掛載根）
   的 `(dev, ino, mtime_ns, ctime_ns)` 在三個時點取樣：讀完時、重走時、重走開檔之後（兩組
   fd 都取）。最後用兩組手上的 fd 取樣整條父子鏈：`/` → 掛載點上層 → 掛載根 → 卷內各層 →
   核准檔，每個父 fd 底下的名稱是否仍指向下一層 fd 的同一 inode。卷外上層常有無關增刪，
   只比 inode，不比時間戳。**取樣發現任何變動就拒絕**（讀後不回傳）；取樣失敗也回
   `source_path_changed`。這是偵測，**不是原子保證**：兩次取樣之間的變動可能漏掉，所以抵擋
   非信任身分靠的是信任前提，不是取樣。代價是沿途目錄只要有增刪（例如 producer 在同層寫
   新檔），這次讀取就拒絕，由呼叫端重試。
8. 共用絕對期限：探卷（`diskutil` 的 timeout）、每個讀取區塊、複核都檢查期限。
   `read_bounded()` 只等到同一個絕對期限；不論成功或失敗，結果都要在期限內取得才採用，
   非預期錯誤轉成 `source_unreadable`。若有單一 `read()` 卡在 I/O 無法取消，就回
   `source_timeout`，並把該來源標成 poisoned，之後一律拒絕，交由上層結束行程回收。
9. 沒有替代來源參數；任何拒絕都不會改讀別處。

**socket（`SocketEndpoint`、`connect`）**
1. socket 父目錄的每一層祖先都從 `/` 逐層 `O_NOFOLLOW` 開啟。每層只能由 root 或本身分
   擁有，沒有延伸 ACL，且他人不可寫（root 擁有的 sticky 目錄除外）。socket 目錄本身也不得有
   延伸 ACL。
2. socket 目錄以描述符建立與檢查（`mkdirat`、`fchown`、`fchmod`、`fstat`）：owner、group、
   `0o750`；並確認路徑仍指向同一個目錄。
3. 啟停以 `<name>.lock`（`flock`）序列化，持鎖者才可清舊端點、bind、關閉。清舊端點的條件是：
   必須是 socket、owner／group／mode 相符、連線被拒。活端點、身分不符或非 socket 都拒絕，
   且不動它。
4. `bind` 時 `umask 0o117`，直接建立 `0o660`。記下本次的 `(dev, ino)`；關閉或初始化失敗時，
   只移除該 inode。lock 檔不刪。`close()` 用 `finally` 保證釋放 listener、lock 與目錄 fd，
   移除失敗時先釋放再拋出。初始化失敗時，即使清理也失敗，拋出的仍是原本的初始化錯誤。
5. 伺服端用 kernel 回報的 peer uid 授權；客戶端 `connect()` 連上後先核伺服端 uid，再交易。
6. `accept` 有界；handler、`recv_exact`、`send_all` 共用從 accept 起算的同一個絕對期限，
   超過回 `deadline_exceeded`。
7. 只建立 `AF_UNIX`。

**sandbox（`sandbox_profile`）**：全面禁寫，只留 socket 目錄；socket 目錄與來源樹不得互相
包含。來源整棵禁讀，只開放核准檔與其上層目錄（上層目錄可列名稱，讀不到其他檔，連 stat
都不行）。producer lock 讀寫皆禁，且不得在核准清單內。網路全禁，只留 socket 目錄內的
Unix socket。

## 對照 Linux 基線

| Linux（`jcv-imap-reader.service`、`control.py::wait_reader()`） | 本階段 macOS 對應 |
|---|---|
| `ReadOnlyPaths=…`、`ProtectSystem=strict` | `sandbox_profile()` 禁寫、來源只讀核准範圍 |
| `RestrictAddressFamilies=AF_UNIX`、`IPAddressDeny=any` | 程式只建 `AF_UNIX`；sandbox `(deny network*)`，只留 socket 目錄的 Unix socket |
| `RuntimeDirectoryMode=0750`、group `jcv-imap-readers` | 父目錄 `0o750`、group 固定、祖先可信 |
| socket `uid 0`、group readers、`0o660` | socket owner 由參數指定（正式身分由 HA 另卡決定），`0o660` |
| `reader_failed_before_ready`、`reader_readiness_timeout` | 客戶端連線逾時、伺服端身分核對；伺服端 accept／request／response 共用期限 |

## 測試組與證據等級

| 組 | 平台 | 證據 |
|---|---|---|
| `SourceBoundary` | macOS、Linux | 卷探測與掛載判斷用注入的 fake（**mock**），只驗邏輯：描述符綁定、換掛載點／換檔／換上層、ctime、hard link、symlink、期限與 poisoned。信任前提用真實所有權與 mode：owner 不在信任集合、上層或卷內可被他人寫 → **讀前拒絕**、不讀資料；最終複核期間權限放寬（資料已讀完）→ **讀後不回傳**。ACL 與「檔案系統不執行所有權」那幾案用注入的 `has_acl`／`ownership_semantics`（**mock**），都是讀前拒絕，沒有改任何 ACL |
| `TrustPrimitives` | macOS、Linux | 新建暫存目錄真偵測為「無 ACL」且「執行所有權」；fd 無效或平台不明時判定為不執行（fail closed）。macOS 旗標／類型規則（只收 APFS；HFS+、`MNT_IGNORE_OWNERSHIP`、msdos／exfat／smbfs 拒絕）用注入的 statfs 驗；HFS+ 沒有真卷實測（一期不支援，只驗拒絕）。macOS 只讀偵測家目錄既有的 ACL（沒有就 skip）。sticky 例外規則用注入的 stat 驗 |
| `SocketBoundary` | macOS、Linux | 真 Unix socket、同一 uid；未授權用「核准集合不含自己」模擬 |
| `ProfileBoundary` | macOS、Linux | 規則產生器的範圍與重疊檢查 |
| `MacOSSandbox` | macOS | 真 `sandbox-exec`，假卷：讀未核准檔／stat、寫來源、lock、IPv4／IPv6 TCP、UDP、socket 目錄外 Unix bind 全 `EPERM`；有非 sandbox 對照 |
| `DiskImageVolume` | macOS＋`OPS53_DISK_IMAGE=1` | 暫存 APFS 映像（`hdiutil`，不需 sudo，掛在暫存目錄）。用真 `fstatfs`＋`diskutil` 驗錯 UUID、讀中 `detach -force`、同名普通目錄、同名不同卷，**並在 sandbox 子行程內用真卷探測服務一次請求**。映像一律以 `hdiutil attach -owners on` 掛載（使用者掛的映像預設忽略所有權），每次掛載把 `f_fstypename`、`f_flags`、`MNT_IGNORE_OWNERSHIP` 寫進測試輸出（`[APFS receipt]`）。另以 `-owners off` 掛一個真卷：`MNT_IGNORE_OWNERSHIP` 已設，讀前拒絕 `ownership_not_enforced`，不讀資料 |

## 沒驗到的（mock 不算實機證據）

| 未驗項 | 原因 | 後續驗證方式（HA 安裝卡） |
|---|---|---|
| 信任前提在正式路徑成立：`/Volumes` 與卷內目錄確實只由信任身分可改，非信任帳號實際改不動 | 不可 sudo、不可建帳號；fixture 都由本身分擁有，信任集合含本身分 | 安裝卡以正式 trusted_uids 對實卷跑一次讀取；以非信任帳號嘗試改名／建檔，確認得 `EACCES` |
| 正式來源卷有開啟所有權 | 本機觀察：使用者掛的映像預設忽略所有權，本 worktree 所在的外接卷也設了 `MNT_IGNORE_OWNERSHIP`；這類卷會被拒絕 | 安裝卡確認正式卷 `fstatfs` 無 `MNT_IGNORE_OWNERSHIP`（必要時由本人以 `diskutil enableOwnership` 開啟）後再接 |
| macOS 非 root 只能掛在自己擁有的目錄上 | 平台前提，未實證 | 安裝卡以非信任帳號嘗試 `hdiutil attach -mountpoint` 到信任目錄，確認失敗 |
| 跨身分權限：別的帳號受 `0750`／`0660` 擋住；reader 專用身分讀不到未核准資料 | 不可 sudo、不可建帳號或改 ACL；測試都在同一 uid | 建專用帳號後以 `sudo -u <未授權帳號>` 實測 connect 得 `EACCES`、讀未核准路徑失敗 |
| 真未授權客戶端與伺服端冒名 | 無第二個 uid | 同上 |
| socket 由 root 或 reader 專用帳號擁有 | 不可 chown 給他人 | 安裝後以 `stat` 核對，與 `wait_reader()` 條件對照 |
| 不合作的同 uid 行程：不取 lock、bind 後尚未 listen 的 socket，身分又相符時，仍可能被當成舊端點清掉 | lock 只約束合作的端點；同 uid 行程本來就能刪改該目錄 | 正式環境 socket 目錄只給 reader 專用身分，安裝卡驗證 |
| 單一 `read()` 卡在不可中斷 I/O（例如網路卷失聯） | 行程內無法取消；只做到期限內回應＋poisoned | 安裝卡以 launchd 監看 poisoned 後結束重啟，並以實卷演練 |
| 真 `/Volumes/<卷>` 的外接或網路卷拔除、熱插拔換卷 | 不可存取真實卷；只用暫存映像 | 現場以實卷演練 |
| launchd 下的 sandbox 與正式規則（來源樹以外的讀取未限制） | 不碰 launchd；sandbox 只用在測試子行程 | 安裝卡以真 plist 啟動後重跑拒絕項 |
| 原 reader 協定、固定操作、資料範圍與原入口端到端 | 原碼未納入第一階段 | 已由上方「reader 移植（續段）」以原入口、合成資料重驗；剩餘缺口列在該節 |
| producer 真實鎖語義 | 只用合成 lock 檔驗「讀不到、改不了、不變」 | ledger producer 原碼與鎖語義取得後驗證 |
