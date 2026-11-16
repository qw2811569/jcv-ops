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

唯讀：`python3 -B imap-monitor/outer-operate.py inspect --expected-control-sha <inspect manifest SHA>`。這版入口與 `.tmp/ops17-control-manifest.json` 固定供 Assistant 首次讀回；收據寫 `.tmp/ops17-operation-receipts/<UTC>-<nonce>/`，包含 stdout/stderr 指紋與 SSH exit。

部署：先 `python3 -B imap-monitor/build-control.py` 產生 `.tmp/ops17-deploy-control-manifest.json` 及其 SHA；該 SHA 必須綁當輪審查過的 bytes，再交 Assistant 用：

```sh
python3 -B imap-monitor/outer-deploy.py stage --restore-point /opt/jcv-imap-monitor/backups/ops17-20261116-sender-disabled-v1 --expected-control-sha <reviewed manifest SHA>
python3 -B imap-monitor/outer-deploy.py activate --restore-point /opt/jcv-imap-monitor/backups/ops17-20261116-sender-disabled-v1 --expected-control-sha <same SHA>
python3 -B imap-monitor/outer-deploy.py verify --restore-point /opt/jcv-imap-monitor/backups/ops17-20261116-sender-disabled-v1 --expected-control-sha <same SHA>
python3 -B imap-monitor/outer-deploy.py rollback --restore-point /opt/jcv-imap-monitor/backups/ops17-20261116-sender-disabled-v1 --expected-control-sha <same SHA>
```

- `stage`：核正式 metadata、現場 unit／user unit／socket／ACL、Node 版本、主流程空閒與窗口；取得既有 deployment/run lock。只接受尚無監看、state、reader runtime 的初裝狀態；其他現況停止，不覆蓋。驗 tar 後只寫獨立監看 release、baseline、stage intent、staged receipt，不安裝主程式或建置。
- `activate`：再核同一來源、baseline、時段與鎖；建立專用系統帳號／群組，記 UID/GIDs；不變更既有 broker 群組的成員。只裝五個監看 unit、專用 state 與 monitor current。三個 service 均用 WorkingDirectory＋相對 CLI。兩個 monitor service 封住 producer 和 sender socket；無 live flags。先實跑 reader、poll、heartbeat，核 socket identity、state、journal 的 `sender=disabled` 及隔離設定，再 enable 兩個 timer。
- `verify`：重核 package/unit bytes、隔離、心跳新鮮度、outbox 無 sent/mock-sent/dispatching/unconfirmed、兩個服務真輸出與 timer 下一次觸發；reader-unavailable 不當成功。保存實際 active/event IDs，不清 pending 事件。
- `rollback`：只接受本次 activation intent；先停用兩個新 timer，當輪未完就停止前進、等待收尾後重跑。核已裝 unit 完全等於本次 bytes，停三個 service、撤回本次 unit／monitor current，恢復原本沒有監看的狀態。保留 release、UID/GIDs、兩份 state、outbox、namespace／IDs、heartbeat、monitor.flock inode 及 system journal。不重啟不認新事件的舊監看；不刪 foreign socket、producer 鎖或資料。stage 失敗僅留候選／收據，不會啟用服務。

所有正式 action 都避開現場 producer timer 的前後八分鐘，並保守避開 watchdog 每小時 :05/:35、平日 15:10/18:30/20:00/22:40，以及 11/16 OPS-11 17:07/17:37；busy、鎖忙或窗口衝突回傳 `WAIT_WINDOW`／75，由 Assistant 等窗口再重跑，不請本人決定。producer／site／wrapper／帳本 unit 指紋、ACL、P3 sender socket metadata 前後不同即 STOP，收據留存，不補修主流程。

兩個原候選 service 在 sender disabled 且有事件時會用 exit 2 表示待送；安裝副本加 `SuccessExitStatus=2`，讓 systemd 表示 poll 已完成，同時原 JSON／outbox 的 notificationPending 繼續保留。這不是通知成功。另把候選 sender 的 ReadOnlyPaths 改為 InaccessiblePaths，從 service 內隔離 socket；P3 本身不變。其他候選 unit bytes 與監看程式原件不動。

## 驗證狀態與界線

本機 `python3 -B imap-monitor/test_control.py`：10/10 通過，涵蓋窗口、SHA 漂移、scope、失敗 exit 保留、回退保留事件與鎖 inode；都是隔離 fixture，不是正式證明。已用核定 tar 重新驗 SHA／逐檔 mode／閉合清單，並對解包副本的三個 entry 執行 Node import，均成功；沒有執行 sender 或 poll。

專案 `python3 -B scripts/check.py` 在 sandbox 通過全部語法檢查，之後既有 Node workflow test 子程序 exit 1；原命令已申請主機重跑，尚無完成結果，不能列 PASS。

尚未證明：正式機目前是否有監看、現場事件、實際安裝與自然觸發、真 sender／手機收訊；最後兩項不在本次授權內。外層收據回來後再補實際結果，不預填部署成功。
