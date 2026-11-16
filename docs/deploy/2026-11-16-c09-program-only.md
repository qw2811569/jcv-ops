# C09 限定程式安裝單（OPS-11）

本單依本人核准C09先上及Assistant「只安裝並等自然排程」裁示；沒有手動rebuild、imap-admin deploy-bundle或帳本／監看安裝。**目前只備妥入口，尚未正式執行；須開發檢查讀回及3c0a757..新HEAD獨立審查通過後才用本單。** 本人不需操作，Assistant直接執行並逐步讀回。

所有外層命令cwd：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task`。本機腳本只在jcv-code-dev執行；正式固定jcv-dev／jcv-dev-joyce-20260605／instance6713727124463636319／34.80.207.76，原生metadata不符即停。每次連線前重新跑標準shared-context check並與當前共用頁revision／SHA比對，不使用舊PASS取代。

## 固定原件與前置

| 項目 | 固定值 |
| --- | --- |
| C09 tar | /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/c09/code.tar |
| C09 SHA256 | 52d0d66271f1abc453d31593c5f7df2980ac385cbb72f0ae5eea116c9c9f0ec7 |
| C09 manifest | 34775f0857c1f77c99f2a99b1e7a17453a4533b0fe2946a2caac17502247a601，1368檔 |
| 原包／回退SHA | 7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291 |
| 原manifest | dd9852f1713cc4f44499971af98c3a7e0fd3b74e303829bb2c12cc083a033a78 |
| 原wrapper | 468947ede9902894537b2d50e0b78031f6f4cb97282ecf4cf6ae8a9d72def17f |
| 原root helper | 0e6de078e2b4a06ebdc16d4e970f7eba922b6af947d240517591f343ec89c577 |
| 原核准清單 | 21b7ea36bbacca5a87141b381c29de32468ca3a59f8114f182b7f1f60e2cacf9 |
| 控制清單 | d20fc66743d34a4dfaf5bf1f21041d6b824847c8662c6370264c73fa87184f83，五個C09控制／檢查來源 |

控制原件在本任務 `.tmp/ops11-c09-control-d20fc66743d34a4dfaf5bf1f21041d6b824847c8662c6370264c73fa87184f83.json`，與c09_checks產生的content同SHA。任一來源改過，舊清單就不能再用；須重驗與審查，不手動改hash過關。包二40dc1be1、包三2a3f9321仍暫定，不能使用本單部署。

開發檢查：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/c09_checks.py
```

只寫本機 `.tmp/ops11-c09-check-receipts/`。讀summary與每份輸出、逐一重算SHA；確認控制清單相同、C09原件測試10/10零skip、專案checks全過、QA每個候選runtime與依賴bytes不變。額外QA支援與fixture也留hash，不當正式payload；component原件測試不是正式full發布證明。

## 時段

11/16首選 **17:07**，備選 **17:37**，在同一個watchdog空檔分開stage、讀回、activate、讀回。stage／activate必須指定當日，台北18:15之後拒絕，15:00–16:45及每小時:04–:06／:34–:36拒絕；週六另避09:50–10:35。兩timer的原生next都需至少三分鐘後，writers MainPID／ControlPID必須0，deployment及run雙鎖必須拿到，空間至少2GiB。時間只是候選窗口，不能替代原生讀回。

若審查／讀回來不及，另選日期並明確改--deployment-date；不趕在18:30前跳步。WAIT_WINDOW／exit75表示未派送本次變更，等下一個安全窗口；不得當作需要撤線。其他STOP／SSH非零保留目錄與原件、alert已由入口送出，停止重跑，由Assistant讀停點與回復點。rollback無日期截止，但同樣不搶鎖、不在writer運行中切換。

## 一：stage，並保存全新回復點

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-c09.py stage --deployment-date 2026-11-16 --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-c09-control-d20fc66743d34a4dfaf5bf1f21041d6b824847c8662c6370264c73fa87184f83.json --expected-control-sha d20fc66743d34a4dfaf5bf1f21041d6b824847c8662c6370264c73fa87184f83
```

預期SSH0、stdout.status=C09_STAGED_PINNED_NOT_ACTIVATED、programResolved仍7ac。stdout.restorePoint回傳**本次新建** `/opt/jcv-imap/backups/ops11-c09-<時間>-<隨機碼>`；不要拿11/15帳本舊回復點代填。

實際寫入：先保存root-owned／0700新回復點（原current、所有既有非秘密控制檔原件／mode／UID／GID／SHA、原7ac可用tar、site／counter與timers讀回），再新增incoming／release／accepted tar，最後核准清單只追加完整52d0d662…SHA。以現有root helper的verify_manifest驗封閉內容，**不改helper**；不切current、不改wrapper／unit／site／data、不啟動服務。失敗留下incoming與回復點，不自動刪除。

本機收據 `.tmp/ops11-c09-operation-receipts/<時間>-<隨機碼>/`。Assistant讀transport/stdout/stderr並重算SHA，核對完整restorePoint、候選／manifest、current不變、counter與site不變、核准清單及控制檔。通過才把**實際restorePoint**代入下一條；在這個讀回前沒有可執行的activate命令。

## 二：activate，只切program current

以下 `<stage回傳的restorePoint>` 是待讀回值，**不能原樣執行**；Assistant取得stage收據後寫成完整實際命令再執行。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-c09.py activate --deployment-date 2026-11-16 --restore-point '<stage回傳的restorePoint>' --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-c09-control-d20fc66743d34a4dfaf5bf1f21041d6b824847c8662c6370264c73fa87184f83.json --expected-control-sha d20fc66743d34a4dfaf5bf1f21041d6b824847c8662c6370264c73fa87184f83
```

預期SSH0、C09_INSTALLED_WAITING_NATURAL_TIMER、programResolved為releases/52d0d662…，businessCliExecuted=false。先驗舊包／回復原件、candidate accepted tar、完整release、現場控制檔及新核准條目，寫activation intent後才原子切換current。只寫current及本次回復點執行收據；site／counter／wrapper／units完全相同，兩timer仍active/enabled。systemd仍可能顯示上次11/14的exit2，這不是新程式已執行。

成功後等18:30自然full，讀回該次InvocationID、起迄、Result／exit、run收據、actual program manifest及site。C11缺件仍可機械STOP，不能把安裝或exit2一律當作發布成功／程式崩潰。沒有本單的daily或rebuild動作。

## 三：rollback，恢復7ac並保留全部資料

同樣把 `<stage回傳的restorePoint>` 換成實際值；rollback不需--deployment-date。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-c09.py rollback --restore-point '<stage回傳的restorePoint>' --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-c09-control-d20fc66743d34a4dfaf5bf1f21041d6b824847c8662c6370264c73fa87184f83.json --expected-control-sha d20fc66743d34a4dfaf5bf1f21041d6b824847c8662c6370264c73fa87184f83
```

預期SSH0、C09_WITHDRAWN_EVENTS_RETAINED，current回7ac、核准清單回本次stage保存原SHA；site／counter／wrapper／unit不變。先核全部回復輸入與原包，再確認current只可能7ac或52d0、核准清單只可能原件或本次追加版本；先切回原包，再還原清單，半途失敗可從同回復點重跑。**他人的current／清單／wrapper／unit已改過則停，不覆寫。** 所有事件、releases、accepted tar、回復點保留；沒有force／刪事件／停服務／改route。

若讀site時為data_file_not_regular或任何OSError，保留收據，唯讀lstat site根、site/current、site/status.json的型態／owner／mode後交Assistant，不自行改型態或追讀連結。讀回前不宣稱回退完成。

## 後續帳本

C09成功安裝並取得自然執行收據後，帳本包仍等JC-58最終SHA及QA。帳本部署前再保存**C09上線後**的新回復點，基底／回退均指向52d0d662…，不得使用本單C09前回復點把它回到7ac之前。正式帳本首日報告、du、事件匯出與P4一般PR收件等原驗收要求不變。
