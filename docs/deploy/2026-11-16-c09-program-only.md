# C09 限定程式安裝單（OPS-11）

本單依本人核准C09先上及Assistant「只安裝並等自然排程」裁示；不跑業務rebuild或原生deploy-bundle、不安裝帳本／監看。第七輪ba9224f有1 major及7 minor，現已依決定修正，**須新版開發檢查讀回及第八輪ba9224f..新HEAD審查通過才可執行**。目前正式機仍7ac，沒有C09安裝成功主張。本人不需操作，由Assistant逐步讀回。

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
| 控制清單 | 607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db，五個C09控制／檢查來源 |

控制原件在本任務 `.tmp/ops11-c09-control-607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db.json`，與c09_checks產生的content同SHA。任一來源改過，舊清單就不能再用；須重驗與審查，不手動改hash過關。舊帳本暫定40dc1be1已由07ae0af6取代，仍須另走帳本控制驗證；監看另案。本單只能操作C09。

開發檢查：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/c09_checks.py
```

只寫本機 `.tmp/ops11-c09-check-receipts/`。讀summary與每份輸出、逐一重算SHA；確認控制清單相同、C09原件測試10/10零skip、專案checks全過、QA每個候選runtime與依賴bytes不變。額外QA支援與fixture也留hash，不當正式payload；component原件測試不是正式full發布證明。

## 時段

審查通過後選最近安全空檔，以原生timer／PID／鎖為準；15:00–16:45及每小時:04–:06／:34–:36不進場，週六另避09:50–10:35。stage／activate必須指定當日，**18:00進場截止**；若來不及，改明天上午空檔，不趕18:30。所有寫入動作（含rollback）都須現有writers PID0、兩把鎖拿到，active timer的next至少三分鐘後。rollback允許timer原已inactive／disabled，但執行前後必須不變，不由本工具停開timer。

原生回傳明確分狀態：WAIT_WINDOW／exit75或STOP_NO_CHANGE／exit2且mutationStarted=false，代表尚未寫正式機，不做回退；先解讀原因再選窗口。STOP_NEEDS_WITHDRAWAL_RECEIPT且mutationStarted=true代表已寫回復點或程式／清單一部分，先讀回復點及停點，才決定續stage或rollback。SSH斷線／逾時或client後段寫收據失敗可能為REMOTE_RESULT_UNCERTAIN，mutationStarted=null；**不得當作沒有變更，也不得盲目重送**，先跑下方唯讀status找原點與current。各本機前置失敗也有目錄、STOP_NO_CHANGE及alert；已送SSH但結果不完整的情況會保持unknown。

## 一：stage，並保存全新回復點

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-c09.py stage --deployment-date 2026-11-16 --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-c09-control-607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db.json --expected-control-sha 607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db
```

預期SSH0、stdout.status=C09_STAGED_PINNED_NOT_ACTIVATED、programResolved仍7ac、mutationStarted=true。第一輪不帶restore-point，會保存全新點；若已完成／部分stage或rollback後重裝，見下方續作，不刪保留檔。C09_STAGED **不等於DEPLOY_ACCEPTED**。

實際寫入：在backup前先設mutationStarted=true，再保存root-owned／0700回復點（原current、非秘密控制原件／mode／UID／GID／SHA、7ac可用tar、site／counter／timers）；再補齊incoming／release／accepted tar，最後核准清單只追加完整52d0SHA。不改helper、wrapper、unit、site、data，不啟動服務。已有release必須完整bytes／symlink／owner／mode全符，accepted必須只有正確tar（或本次可續的空目錄），清單只允許{原件,本次追加件}，才接續缺少的步驟；異常檔保留、拒覆寫。

本機收據 `.tmp/ops11-c09-operation-receipts/<時間>-<隨機碼>/`。Assistant讀transport/stdout/stderr並重算SHA，核對完整restorePoint、候選／manifest、current不變、counter與site不變、核准清單及控制檔。通過才把**實際restorePoint**代入下一條；在這個讀回前沒有可執行的activate命令。


### 續作／回退後重新安裝

已取得回復點時，用下列stage帶回同一個真實點；它會先核原點與完整保留檔，再接續，不重新寫已有正確release／tar。`<實際回復點>`不能原樣執行。若第一步已部分登記清單，沒帶點會STOP_NO_CHANGE，先用status找到它。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-c09.py stage --deployment-date 2026-11-16 --restore-point '<實際回復點>' --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-c09-control-607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db.json --expected-control-sha 607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db
```

本版驗的是C09程式安裝，刻意未呼叫原生deploy-bundle：未跑supports_selector及jcv-imap身分Node approval，未跑其chmod階段、accepted/receipt.json及deploy-audit.jsonl；也未rebuild。本工具自行固定檔644／目錄755、以原生verify_manifest核閉包、比對原judgment/approval bytes未變、用私有回復點留自己的安裝收據。上述不等於原生DEPLOY_ACCEPTED或地圖發布；c09_checks會以0e6de078…原生helper副本做真正純Python驗證，1368檔須通過。

## 二：activate，只切program current

以下 `<stage回傳的restorePoint>` 是待讀回值，**不能原樣執行**；Assistant取得stage收據後寫成完整實際命令再執行。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-c09.py activate --deployment-date 2026-11-16 --restore-point '<stage回傳的restorePoint>' --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-c09-control-607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db.json --expected-control-sha 607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db
```

預期SSH0、C09_INSTALLED_WAITING_NATURAL_TIMER、programResolved為releases/52d0d662…，businessCliExecuted=false。先驗舊包／回復原件、candidate accepted tar、完整release、現場控制檔及新核准條目，寫activation intent後才原子切換current。只寫current及本次回復點執行收據；site／counter／wrapper／units完全相同，兩timer仍active/enabled。systemd仍可能顯示上次11/14的exit2，這不是新程式已執行。

成功後先觀察**下一次:05／:35 watchdog**（最早載入新release的自然執行）：讀其InvocationID、ExecMainStart/Exit、Result／exit及status.json.watchdogAt，確認在activate之後。stale／IMAP_DEADLINE_MISSED是既有內容過期，不代表C09安裝失敗。再讀下一次自然主publisher（今天18:30，若改明日則以原生timer為準）的Invocation、起迄、Result／exit、run收據、program及site。C11缺件仍可機械STOP，不能把安裝或exit2當作發布成功／程式崩潰。沒有本單的daily或rebuild動作。

## 三：rollback，恢復7ac並保留全部資料

同樣把 `<stage回傳的restorePoint>` 換成實際值；rollback不需--deployment-date。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-c09.py rollback --restore-point '<stage回傳的restorePoint>' --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-c09-control-607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db.json --expected-control-sha 607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db
```

預期SSH0、C09_WITHDRAWN_EVENTS_RETAINED，current回7ac、核准清單回本點原件，事件／releases／accepted／回復點保留。先核完整回復輸入及原程式、current與清單只准本次兩版本；switch前與switch後檢查writers InvocationID／MainPID／ControlPID不變且PID0。先切回原包，再還原清單；若半途失敗可重跑同點。timer狀態只要求本次前後不變。**別人的current／清單／wrapper／unit有變就停，不覆寫。** rollback完成後可用同一點重新stage再activate，或清單已回原件時另存新點stage，不必刪候選。

若讀site時為file_not_regular_or_too_large或任何OSError，保留收據，唯讀lstat site根、site/current、site/status.json的型態／owner／mode後交Assistant，不自行改型態或追讀連結。讀回前不宣稱回退完成。


## 唯讀status：SSH結果不明與自然watchdog讀回

此命令不需日期／回復點，不拿寫入鎖、不改正式檔；先重新核shared-context，再回C09_READ_ONLY_STATUS，列ops11-c09-*點、current、核准清單、watchdog及安全status欄位。它是當下觀察，非原子部署驗收；不能單憑一張快照判斷失聯的root程序已結束。後續stage／activate／rollback仍各自重拿鎖與驗現況。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-c09.py status --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-c09-control-607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db.json --expected-control-sha 607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db
```

SSH逾時後先讀這份目錄與status；點有receipt／staged標記、current／清單符合哪一階段，交Assistant決定用同點續作或回退。不刪、force或猜新回復點。

## 後續帳本

C09穩定並取得自然執行收據後，帳本改用JC-58最終包07ae0af6…／manifest d95c8432…／source3b0a86d，已離線核1394檔並組QA；目前不執行正式步驟。帳本之前再保存C09上線後新回復點，基底／回退固定52d0，不能拿本單C09前回復點把它回到7ac。監看由另一OPS任務處理，不併入OPS-11。帳本報告、du、匯出、P4一般PR收件及proof等原交件要求不變。
