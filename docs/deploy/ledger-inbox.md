# 帳本匯出收件匣

開發機每天台北時間 00:40，從正式機唯讀拿取已完成的帳本事件匯出批次，放在 `/home/chenkuichen/.local/share/jcv-imap-ledger-inbox/<batch 原名>/`。工具按原 manifest（逐檔清單）核對 SHA256 與 byte 數，全部相符才讓整批出現在收件匣；重複批次跳過，同名不同內容或核對失敗就拒收、保留證據並以非零退出碼結束。收到批次還不代表 GitHub 備份成功；P4 另做秘密掃描、schema 核對、PR 與 GitHub SHA 讀回。

## 執行與驗收邊界

- OPS-19 U1：`imap-ledger/read-exports.py` 僅透過固定 SSH 在正式機 Python 記憶體執行，不落地程式、不改 owner／mode、不刪搬、不操作服務。沿用 OPS-11 的 SSH key、host key alias、metadata 三項身分。每次外層執行重跑 shared-context check，核對 revision／state SHA；worker 只做 fixture。
- OPS-19 U2：`imap-ledger/pull-exports.py` 在開發機私有目錄暫存，核對成功才 rename。原始傳輸、stdout／stderr SHA 與收件結果保存在 `.tmp/ops-ledger-inbox-receipts/<UTC時間>-<id>/`，只輸出狀態與收據路徑，不輸出事件內容。資料與 proof 不進 Git。
- OPS-19 U3：`imap-ledger/units/` 供安裝到 `~/.config/systemd/user/`，本任務不 enable。fixture 與 repo checks 是本機證據；正式 dry-run、兩批收件、productionChanged=false 必須另有 Assistant 外層收據。

初始環境依 Assistant 提供的 revision 139 PASS、state SHA `bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba`；worker sandbox 的 `.shared-context.lock` 唯讀不代表本輪重驗成功。實際外層工具仍逐次執行 check，不繞過。

## Assistant 合併後重跑（OPS-20）

OPS-19 合併後第一次外層 dry-run 因 `Job=` 空值觸發 `IndexError`，收據在主線 checkout 的 `.tmp/ops-ledger-inbox-receipts/20261116T201424Z-f4c960f6/`。OPS-20 修正 `guard()`：Job 為空、缺欄位或首個 token 為 `0` 都視為沒有排隊工作；`Job=123 start` 仍以 `export_active` 拒絕。其他服務狀態與安全時段檢查照常執行。

在開發機外層先核對主線已包含 OPS-20 修補與本文件，不在 worker sandbox 連正式機。固定 SSH 入口為 `chenkuichen@34.80.207.76`、`compute.6713727124463636319`，不是依目前 gcloud project 猜目標。在主線 checkout 先列，確認 dry-run 退出碼為 0、收據 `status=LISTED` 且兩批與 manifest SHA 相符後，才執行真跑；失敗就保留收據並停下：

```sh
cd /home/chenkuichen/app/jcv-ops
python3 -B imap-ledger/pull-exports.py --dry-run
```

核對 dry-run 收據後，再於同一主線 checkout 執行：

```sh
python3 -B imap-ledger/pull-exports.py
```

兩個指令各輸出私有收據目錄；Assistant 讀 `transport.json`、逐筆傳輸的 SHA 與批次 manifest，再補正式驗收 proof。不要將 stdout 原文、事件或 stderr 貼進聊天。dry-run 只列批次名稱與 manifest SHA、不傳事件、不建立收件匣。真跑會重新讀取並核對，包括已存在批次，才能證明完整 bytes 相同。真跑應退出碼為 0、`status=VERIFIED`、`rejected=[]`、`productionChanged=false`，兩批應在 `received` 或經核對後以 `identical` 列入 `skipped`，並出現在 `/home/chenkuichen/.local/share/jcv-imap-ledger-inbox/`。

本次 brief 預期以下兩批與 manifest SHA256（清單檔的內容指紋）；這是待外層核對的預期值，不是正式驗收結果，也不在工具硬編碼：

| 批次原名 | manifest SHA256 |
|---|---|
| `batch-20261117T031546+0800-c485d70c` | `660825919968e0836046e13fc41785b4ba90094833ca3dcbd47de94161cbc6fc` |
| `batch-20261117T031804+0800-325a3ac4` | `4e4b2fbc17e2c155e49d812d9783dbfbe54de0f6b031aaa074e146e918df1fc0` |

手動批次 `batch-20261117T031804+0800-325a3ac4` 應有 1 事件、1154 bytes。本工具按正式回傳 manifest 驗收，不預填通過。收據逐批記錄 manifest SHA，`productionChanged=false` 的範圍是固定唯讀程式及匯出樹 inode／mode／owner／size／mtime／ctime 前後一致，正式檔案及目錄以 `O_NOATIME` 讀取（不更新存取時間）；不是整台 VM 所有檔案的比較，也不表示其他服務未自行運作。

每次遠端操作避開每小時 `:04–:06`、`:34–:36`，以及 00:14–00:17；匯出服務有 PID／job／active 狀態就停。讀取整段有截止時間，超時或跨入保留區間就拒用結果。沒有 manifest／receipt、含暫存標記或讀取中改變的批次跳過；正式 export 的 `.pending-*` 亦只記錄跳過。等下一個安全時段重跑即可，不清正式 lock、不強行接管、不啟停服務。

收據若 `status=STOP` 或退出碼非零，先讀 `reasonCode`／`rejected`／`transport`；原始 stdout／stderr 只在私有目錄查看，不直接公開。`same_name_different_bytes` 必須讓主責比較收件匣原件與收據下的 `rejected-<batch>`，不能刪掉原件再重跑以消除衝突。manifest 不符同樣保留拒收候選。一般中斷會移出 `.partial-*`；SIGKILL／斷電可能留下隱藏 partial，但不會讓半套成為 `batch-*`，下次重跑先將它移到當次 `interrupted-<batch>` 證據，再重新收件。收據中的 `started.json` 沒有 `transport.json` 代表程序未正常完成，不能視為成功。

## 安裝持久 user timer（本任務不執行）

合併後先確認 `/home/chenkuichen/app/jcv-ops` 有已驗收版本；從任務工作樹退出，避免 timer 依賴日後回收的工作樹。以下只安裝 unit（排程設定檔），`cp --no-clobber` 不覆蓋現有設定；若已存在，先比較內容，不能直接假定已更新。

```sh
cd /home/chenkuichen/app/jcv-ops
install -d -m 0700 /home/chenkuichen/.config/systemd/user
cp --no-clobber imap-ledger/units/jcv-imap-ledger-inbox.service /home/chenkuichen/.config/systemd/user/
cp --no-clobber imap-ledger/units/jcv-imap-ledger-inbox.timer /home/chenkuichen/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user is-enabled jcv-imap-ledger-inbox.timer
systemctl --user cat jcv-imap-ledger-inbox.service jcv-imap-ledger-inbox.timer
```

預期 `is-enabled` 為 `disabled`（未安裝時為 not-found），不是 enabled。本任務只提交範本與說明，不寫 `~/.config/systemd/user/`；Assistant 驗收後安裝、確認 disabled，再自行 enable：

```sh
systemctl --user enable --now jcv-imap-ledger-inbox.timer
systemctl --user list-timers jcv-imap-ledger-inbox.timer --all
```

`OnCalendar` 明定 Asia/Taipei 每天 00:40，無隨機延遲，`Persistent=true` 讓 user manager 重啟時補跑漏掉的一次；補跑仍受安全時段 gate 約束，若遇保留區間會失敗並等下次每日排程或人工重跑。user timer 要有持續運作的 user manager；可讀 `loginctl show-user chenkuichen -p Linger` 確認，不在本任務修改 linger。

停用、查錯與人工補跑：

```sh
systemctl --user disable --now jcv-imap-ledger-inbox.timer
systemctl --user is-enabled jcv-imap-ledger-inbox.timer
systemctl --user status jcv-imap-ledger-inbox.service --no-pager
journalctl --user -u jcv-imap-ledger-inbox.service -n 30 --no-pager
python3 -B /home/chenkuichen/app/jcv-ops/imap-ledger/pull-exports.py
```

停用 timer 不刪任何批次、不停止正式服務。不要刪除收件匣、拒收證據或收據來處理錯誤；清理另案。

## 本機驗證

```sh
python3 -B imap-ledger/test_pull_exports.py
python3 -B scripts/check.py
systemd-analyze --user verify imap-ledger/units/jcv-imap-ledger-inbox.service imap-ledger/units/jcv-imap-ledger-inbox.timer
systemd-analyze calendar '*-*-* 00:40:00 Asia/Taipei'
```

fixture 為明確標示的假事件；可驗證拿到／完整重複跳過／同名不同 bytes 拒收／manifest SHA、事件 SHA 與 bytes 不符拒收／寫入中斷／SIGKILL 後重試／路徑與 symlink 拒收／互斥鎖／dry-run 不拿事件。它們不證明正式連線或 GitHub 備份。正式兩批、timer 安裝狀態與 GitHub 備份各以外層收據為準。

OPS-20 的 `GuardJobTests` 額外以四種 `systemctl show` fixture 驗證 `Job=`、`Job=0`、缺 Job 放行，以及 `Job=123 start` 拒絕。同一個 `Job=` 測試應在修前重現 `IndexError`、修後通過；這只證明讀取端判斷，合併後的正式 dry-run 與兩批收件仍由 Assistant 補證。本輪也檢查 `read-exports.py` 與 `pull-exports.py` 的 split／位置索引，沒有其他同類空欄位取第一項的寫法；hostname 的 `split('.')[0]` 保留空字串項，argv 與檔案 stamp 的索引有長度檢查或固定結構。

第一輪審查在 `1144923` 重現兩項 major：狀態查詢可跨入 watchdog 保留時段，以及首輪 snapshot 的 `source_changed` 中止整輪列舉。修正後在查詢前設定不延長的截止時間，查詢後再核時段，並只將 `source_changed` 記入 skipped 後繼續；其他安全錯誤仍中止。兩項相同 repro 修前失敗、修後通過，另補截止時間順序測試。真實輸出留在任務 proof 的 `r1-before.txt`／`r1-after.txt`，不進 Git。
