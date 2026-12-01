# OPS-53 第一階段：reader 在 macOS 的離線隔離驗證

這裡只驗平台邊界，**不是 reader**。原 reader（`imap-monitor/assets/jcv-imap-reader.service`
指向的 `scripts/imap/monitor-reader.mjs`）的原碼、依賴和協定測試不在本 repo，因此本階段
不移植、不仿造 reader，也不定義 wire protocol。測試裡的 `FIXTURE_REQUEST` 只是 4 bytes
觸發字。monitor／heartbeat、ledger-export、launchd 安裝都不在本階段。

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
| 原 reader 協定、固定操作、資料範圍與原入口端到端 | 原碼未納入本 PR（續段） | reader 續段以原入口與原協定 fixture 重驗 |
| producer 真實鎖語義 | 只用合成 lock 檔驗「讀不到、改不了、不變」 | ledger producer 原碼與鎖語義取得後驗證 |
