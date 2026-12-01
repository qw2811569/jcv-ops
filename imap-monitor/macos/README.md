# OPS-53 第一階段：reader 在 macOS 的離線隔離驗證

這裡只驗平台邊界，**不是 reader**。原 reader（`imap-monitor/assets/jcv-imap-reader.service`
指向的 `scripts/imap/monitor-reader.mjs`）的原碼、依賴和協定測試不在本 repo，因此本階段
不移植、不仿造 reader，也不定義 wire protocol。測試裡的 `FIXTURE_REQUEST` 只是 4 bytes
觸發字。monitor／heartbeat、ledger-export、launchd 安裝都不在本階段。

| 檔案 | 用途 |
|---|---|
| `reader_boundary.py` | 來源綁定（`SourceRoot`）、Unix socket 端點（`SocketEndpoint`）、sandbox 規則（`sandbox_profile`） |
| `test_reader_boundary.py` | 合成 fixture 的離線測試 |

## 對照 Linux 基線

| Linux（`jcv-imap-reader.service`、`control.py::wait_reader()`） | 本階段 macOS 對應 |
|---|---|
| `ReadOnlyPaths=/var/lib/jcv-imap /srv/jcv-imap/site …` | `sandbox_profile()`：`(deny file-write*)`，只留 socket 目錄可寫 |
| `RestrictAddressFamilies=AF_UNIX`、`IPAddressDeny=any` | 程式只建 `AF_UNIX`；sandbox `(deny network*)`，只留 socket 目錄的 Unix socket |
| `RuntimeDirectoryMode=0750`、group `jcv-imap-readers` | `SocketEndpoint`：父目錄 owner／group 固定、mode `0o750`，不可為 symlink |
| socket `uid 0`、group readers、mode `0o660`（`0o770` 是初始化過渡） | socket owner 由參數指定（正式身分 HA 另卡決定），group 固定、mode `0o660` |
| `reader_failed_before_ready`、`reader_readiness_timeout` | 客戶端 `connect()` 有限逾時；`serve_one()` 的 accept／request 逾時與短讀都拒絕 |
| 資料目錄在 Linux 固定路徑 | `SourceRoot`：掛載點＋`VolumeUUID`＋核准相對路徑；沒有替代來源參數 |

## 驗了什麼

`python3 -B imap-monitor/macos/test_reader_boundary.py`（macOS、Linux 都可跑；Linux 上
sandbox 與磁碟映像兩組會 skip）。

- **來源（`SourceBoundary`，卷身分用注入的 probe 模擬）**：正確卷＋核准路徑可讀，讀前後
  來源樹與 producer lock 指紋不變；未核准、絕對、`..`、非正規路徑拒絕；缺卷、同名普通
  目錄、錯 UUID、`diskutil` 回報的掛載點不符拒絕，且拒絕後不開任何檔；讀取中換卷、
  卸載、檔案被改寫（含同大小改寫）拒絕；檔案或中間目錄是 symlink、掛載點是 symlink 拒絕；
  非一般檔、超量拒絕。
- **socket（`SocketBoundary`，真 Unix socket，同一身分）**：父目錄與 socket 的 type／owner／
  group／mode；核准 uid 可取得回應；kernel 回報的 peer uid 不在核准集合時，handler 不執行
  即關閉；同路徑是普通檔或 symlink 拒絕且不動它；活端點衝突拒絕且活端點照常服務；拒連的
  舊 socket 才移除；目錄 mode／group 錯或是 symlink 拒絕；accept 逾時、request 逾時、短讀
  都在期限內結束；沒有端點時客戶端失敗；只建立 `AF_UNIX`。
- **OS 層（`MacOSSandbox`，macOS 才跑）**：reader 子行程在 `sandbox-exec` 內，讀核准檔並
  服務一個授權客戶端；同一子行程寫來源、建檔、改名、刪檔、chmod、讀或寫或改名 producer
  lock、在來源旁建 lock、TCP connect／bind、在 socket 目錄外 bind Unix socket，全部得到
  `EPERM`。對照：不在 sandbox 時同一身分可寫這些檔，所以拒絕來自 sandbox。前後指紋相同。
  另一子行程只核准別的 uid，授權客戶端被拒。
- **真卷（`DiskImageVolume`，`OPS53_DISK_IMAGE=1` 才跑）**：用 `hdiutil` 建暫存 APFS 映像，
  掛在暫存目錄（`-mountroot`、`-nobrowse`，不掛 `/Volumes`，不需 sudo）。用真 `diskutil` 讀
  `VolumeUUID`：正確卷可讀、錯 UUID 拒絕；讀到一半 `hdiutil detach -force` 拒絕；卸載後
  留同名普通目錄拒絕；另一個同 volname 的映像掛到同一路徑，UUID 不符拒絕。

## 沒驗到的（mock 不算實機證據）

| 未驗項 | 原因 | 後續驗證方式（HA 安裝卡） |
|---|---|---|
| 跨身分權限：別的帳號因目錄 `0750`／socket `0660` 連不到 socket；reader 專用身分讀不到未核准資料 | 不可 sudo、不可建帳號或改 ACL；測試都在同一 uid | 建 reader 與 monitor 專用帳號後，以 `sudo -u <未授權帳號>` 實測 connect 得 `EACCES`、讀未核准路徑失敗 |
| peer uid 授權用的是「設定成不含自己的 uid」來模擬未授權客戶端 | 同上，無第二個 uid | 同上，以真未授權帳號連線 |
| socket owner 為 root 或 reader 專用帳號、group 為 readers group | 不可 chown 給他人 | 安裝後以 `stat` 核對，與 `wait_reader()` 條件對照 |
| 真 `/Volumes/<卷>` 的外接或網路卷拔除、熱插拔換卷 | 不可存取真實卷；只用暫存映像驗卸載 | 現場以實卷做拔除／換卷演練 |
| launchd 啟動、`sandbox-exec` 在 launchd 下的實際規則 | 不碰 launchd；sandbox 只在測試子行程 | 安裝卡以真 plist 啟動後重跑寫入、lock、TCP 拒絕 |
| 原 reader 協定、固定操作、資料範圍與原入口端到端 | 原碼未取得 | 收到固定原碼後，以原入口與原協定 fixture 重驗 |
| producer 真實的鎖語義 | 只用合成 lock 檔驗「讀不到、改不了、不變」 | ledger producer 原碼與鎖語義取得後驗證 |
