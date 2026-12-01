# OPS-53：reader 在 macOS 的離線驗證

兩段：

- **第一階段（PR #66）**：只驗平台邊界（`reader_boundary.py`），不是 reader。測試裡的
  `FIXTURE_REQUEST` 只是 4 bytes 觸發字，不定義 wire protocol。
- **續段（本節之後的「reader 移植」）**：按 HA 核准的固定封存，原樣收入上游 reader 原碼，
  只換 macOS 路徑、卷查核與啟動邊界。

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

### 只換三件事

| Linux（上游） | macOS（本段） |
|---|---|
| socket `/run/jcv-imap-reader/reader.sock`；root `/var/lib/jcv-imap`；site `/srv/jcv-imap/site` | 由 `reader_launch.py` 參數決定：socket 目錄任選（不得在卷內），root／site 是核准掛載點下的相對路徑。`reader-macos.mjs` 把它們傳給上游 `startReader({ socketFile, reader })` 與 `createLocalReader({ root, siteRoot })`；上游的 Linux 預設值沒有改，也不會被使用 |
| systemd `ReadOnlyPaths`、`ProtectSystem=strict`、`RestrictAddressFamilies=AF_UNIX`、`IPAddressDeny=any` | `sandbox-exec` 規則 `reader_profile()`：全面禁寫，只留 socket 目錄；網路全禁，只留 socket 目錄內的 Unix socket bind／inbound；禁 fork，exec 只允許 node 本身；卷內整棵禁讀，只開放上游固定讀取範圍；producer lock 讀寫皆禁 |
| `RuntimeDirectory=jcv-imap-reader`、`RuntimeDirectoryMode=0750`、`Group=jcv-imap-readers`、`UMask=0007` | `SocketEndpoint.open_directory()` 建立／核對 socket 目錄（祖先可信、0750、指定 group）；`umask 0o007`。macOS 新檔繼承目錄 group，所以 socket 的 group 是 reader 群組；mode 0660 由上游 `chmod` 決定 |
| 無（Linux 不掛外接卷） | 卷查核：launcher 綁 VolumeUUID 與信任前提；reader 每個請求前後核掛載根描述符。詳見下節 |

協定（一行 JSON `{"command"}` 進、一行 `{"data": base64}` 出、錯誤回 `{"error":"READER_UNAVAILABLE"}`）、
指令白名單、讀取範圍、請求 256 bytes／回應 12 MiB 上限、20 秒逾時、16 連線上限、socket 已存在即拒絕：
全部由上游原碼決定，本段沒有重寫。

### 啟動邊界與卷查核

`reader_launch.py` 依序做下面幾步，任何一步失敗都回 `READER_LAUNCH_REFUSED <代碼>`（結束碼 2），
不建立 socket，也不 exec：

1. 平台必須是 macOS。參數只收正規化路徑；socket 路徑不得超過 `sun_path` 上限
   （`socket_path_too_long`）。
2. `verify_upstream()`：17 檔與 node_modules 和釘選相同。
3. 開掛載點：從 `/` 逐層 `O_NOFOLLOW`，必須是掛載根，以描述符取 VolumeUUID，與核准值比對
   （`mount_missing`、`mount_identity_mismatch`）。
4. 信任前提：`/` → 掛載根 → root／site，以及上游固定會開的 `state`、`runs`、`runs/attempts`、
   `manifests`、`releases`（存在才驗）。每一層都要是執行所有權的 APFS，owner 在信任集合內、
   沒有 ACL、他人不可寫（`ownership_not_enforced`、`mount_ancestor_untrusted`、`source_untrusted`）。
5. socket 目錄：建立或核對，取 `reader.sock.lock`。lock 被別人持有時回 `socket_endpoint_live`。
6. exec：`sandbox-exec -p <reader_profile> node reader-macos.mjs …`。掛載根描述符與 lock
   描述符留給 reader，持有到結束。環境只留 `PATH=/usr/bin:/bin`、`LANG=C`。

`reader-macos.mjs` 在 listen 前檢查一次；之後每個請求的讀取前後各檢查一次：

- 手上的掛載根描述符 `fstat` 成功，且 `(dev, ino)` 等於 launcher 量到的值；
- 掛載點路徑 `lstat` 是目錄、不是 symlink、同一 `(dev, ino)`；
- 上一層的 `dev` 不同，也就是路徑仍是掛載根。

不符時，該請求拒絕（讀後才發現的，資料丟棄）。reader 印出 `MONITOR_READER_VOLUME_CHANGED`，
關閉 socket，以結束碼 1 停止；不重試，也不換來源。實測：強制卸載後，macOS 撤銷舊描述符
（`fstat` 回 `EBADF`）；同一路徑再掛上同一或另一個卷，舊描述符也不會恢復。描述符開著時，
一般卸載會因卷忙碌而失敗。

上游 `createLocalReader` 讀檔時用逐層 `lstat`（不跟 symlink）加 `O_NOFOLLOW` 開檔，沒有
`reader_boundary.SourceRoot` 的逐檔 fd 鏈複核。本段不改上游讀法；信任前提只在啟動時驗，
請求時靠 sandbox 範圍與卷查核。這是沿用原協定的取捨，列在下方缺口。

### reader 移植的測試與證據

先在 `imap-monitor/macos/upstream` 跑 `npm ci --ignore-scripts`，再跑：

- `node --test imap-monitor/macos/test_reader_port.mjs`
- `python3 -B imap-monitor/macos/test_reader_launch.py`
- 真卷：`OPS53_DISK_IMAGE=1 python3 -B imap-monitor/macos/test_reader_launch.py DiskImageReader`

`scripts/check.py` 沒有納入這兩組（需要 `npm ci`；範圍限 `imap-monitor/macos/`）。CI 只做語法檢查。

| 組 | 平台 | 證據 |
|---|---|---|
| `test_reader_port.mjs` 釘選 | macOS、Linux | 17 檔 bytes＝manifest；收入集合＝`monitor-reader.mjs` 的 manifest 閉包；原碼的靜態 import／re-export 與 manifest 一致，其餘相依都能對到原碼的 `new URL(...)` |
| `test_reader_port.mjs` 協定 | macOS、Linux | 上游原 client 對上游原 server，真 Unix socket，合成資料：14 個固定指令逐 byte 相符（含要通過 packet schema 的 `latest`）；client 端拒非法指令且不連線；server 端拒非 JSON、多餘鍵、非白名單、路徑穿越、超過 256 bytes；中間層 symlink、`current` 指向非核准形式、缺檔、attempts 有不合格名稱都拒絕；範圍外的檔沒有任何指令讀得到；socket 已存在（檔或活端點）即拒絕且不刪。**這組的卷 guard 是注入的空函式**（只驗協定） |
| `test_reader_port.mjs` 唯讀 | macOS、Linux | 掃過全部指令兩輪後，整棵合成來源的內容、mtime、ctime、mode 與 producer lock 都沒變 |
| `test_reader_port.mjs` 卷 guard | macOS、Linux | 真 `fstat`／`lstat`：以 `/dev`（兩平台都是獨立掛載）驗通過；dev／ino 不符、描述符關閉、同名普通目錄、symlink、描述符指向別的目錄都拒絕。執行中違規：請求拒絕、只回報一次、socket 移除、卷恢復也不自動重開；讀後才違規時資料丟棄 |
| `test_reader_launch.py` `UpstreamPin` | macOS、Linux（需 npm ci） | 釘選通過；lockfile 與 manifest `npm` 相同；原碼改 1 byte、換成 symlink、缺檔、node_modules 多檔或改檔、缺 node_modules 都拒絕 |
| `ReadScope` | macOS、Linux | 讀取範圍剛好涵蓋上游固定讀取；鄰近路徑（`.bak`、子目錄、`notes.txt`、`latest.json`）不在範圍。規則內容；scope 重疊、lock 在範圍內、不安全字元都拒絕 |
| `TrustedTree` | 執行所有權的檔案系統 | 真 `fstat`。測試輸出 `[TrustedTree fs]` 會印出實際的檔案系統類型；檔案系統不執行所有權時 skip，不算通過 |
| `LaunchArguments` | macOS、Linux | 參數錯誤在探卷前拒絕；macOS 普通目錄回 `mount_missing`、不 exec；非 macOS 回 `platform_unsupported` |
| `MacOSSandbox` | macOS | 真 `sandbox-exec`、真 `reader_profile`：上游 reader 在規則內服務全部 14 個指令；範圍外讀檔／stat、讀寫 lock、寫來源、在 socket 目錄外寫檔或 bind、TCP／TCP6／UDP、spawn 子行程都得 `EPERM`；有非 sandbox 對照 |
| `DiskImageReader` | macOS＋`OPS53_DISK_IMAGE=1` | 暫存 APFS 映像（`-owners on`；每次掛載印 `[APFS receipt]`），經 `reader_launch.py` 真啟動：14 個指令相符、socket 0660、目錄 0750、group 正確；第二個啟動者 `socket_endpoint_live`；一般卸載被拒；SIGTERM 後結束碼 0、socket 移除；來源與 lock 未變。執行中強制卸載、執行中換第三個卷：請求拒絕、結束碼 1、`MONITOR_READER_VOLUME_CHANGED`。同名普通目錄 `mount_missing`、同路徑他卷 `mount_identity_mismatch`、不存在 `mount_missing`、`-owners off` `ownership_not_enforced`（不讀資料、不建 socket）；殘留 socket 時沿用上游拒絕啟動，且不刪它 |

### reader 移植沒驗到的（mock 不算實機證據）

| 未驗項 | 原因 | 後續驗證方式（HA 安裝卡） |
|---|---|---|
| 原 jcv-courses 協定測試 | baseCommit 的測試對應舊版原碼，且要閉包外 fixture；只用合成資料驗原契約 | 若 HA 能提供與封存 bytes 相同的測試檔與 fixture 固定來源，再補跑 |
| 合成 attempts、`calls`、`quota`、`run` 的內容形狀 | reader 對這幾個指令只回原 bytes、不驗內容；合成內容只驗傳遞 | monitor 續段以合成舊 outbox 與 attempts 驗 monitor 端的解析 |
| 正式身分：reader 專用帳號、客戶端群組、信任集合 | 不可 sudo、不可建帳號；測試都是同一 uid，信任集合含本身分 | 安裝卡建帳號後以 `sudo -u <未授權帳號>` 實測連線得 `EACCES`、讀範圍外失敗 |
| 上游 reader 不核 peer uid，授權只靠 socket 0660＋目錄 0750＋group | 沿用原協定，不另加 | 安裝卡驗未授權帳號連不上 |
| 請求時的信任前提（逐檔 fd 鏈複核） | 上游讀法沒有；啟動時驗、請求時靠 sandbox＋卷查核 | 安裝卡確認正式來源樹只由信任身分可改 |
| launchd 下的 sandbox 與正式路徑 | 不碰 launchd | 安裝卡以真 plist 啟動後重跑拒絕項 |
| 殘留 socket 的回收 | 上游與 Linux unit（`Restart=no`、`RuntimeDirectoryPreserve=yes`）都不自動清；本段照舊 | 安裝卡定義人工回收步驟 |
| 單一 `read()` 卡在不可中斷 I/O | 上游沒有期限機制；本段不改 | 安裝卡以 launchd 監看並演練 |
| 正式實卷熱插拔、網路卷 | 只用暫存映像 | 現場以實卷演練 |
| producer 真實鎖語義 | 只用合成 lock 檔驗「讀不到、改不了、不變」 | ledger producer 原碼與鎖語義取得後驗證 |

---

# 第一階段（PR #66）：平台邊界

| 檔案 | 用途 |
|---|---|
| `reader_boundary.py` | 來源綁定（`SourceRoot`）、Unix socket 端點（`SocketEndpoint`、`connect`）、sandbox 規則（`sandbox_profile`） |
| `test_reader_boundary.py` | 合成 fixture 的離線測試 |

`scripts/check.py` 沒有納入這組測試（本階段範圍限 `imap-monitor/macos/`），CI 只做語法檢查。
要手動跑：`python3 -B imap-monitor/macos/test_reader_boundary.py`。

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
