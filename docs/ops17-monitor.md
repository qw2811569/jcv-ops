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

尚未證明：正式機目前是否有監看、現場事件、實際安裝與自然觸發、真 sender／手機收訊；最後兩項不在本次授權內。
