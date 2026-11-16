# 帳本重新部署操作單：C09之後

> **恢復準備、尚未正式執行**：20:00已符合P4的C09通過判準，Assistant確認可準備明早11/17部署。建議09:07後，先完成凍結checks／獨立審查，再保存C09上線後新point；下方命令只有依序讀回通過才可往下。22:40自然場次仍待22:48讀回。

帳本尚未重新部署，首日報告尚未產生；本人不用操作，由Assistant外層執行既有核准步驟。本單只適用下列凍結候選，不能套舊51baaa55或C09自己的回退點。

| 釘住的項目 | SHA／位置 |
| --- | --- |
| 正式基底與回退 | 52d0d66271f1abc453d31593c5f7df2980ac385cbb72f0ae5eea116c9c9f0ec7 |
| 帳本tar | 07ae0af658019b68c1a71082d4f614be99e1356bc520128795545ace2e00d5d1 |
| manifest／檔案 | d95c8432cb0380ad955f0ae3b3753a7d94099db25cb9dda4adb1ee05821f0917／1394 |
| sourceCommit | 3b0a86db66401162299c3823e4683941f4f2048e |
| 控制清單／二十個來源 | 9a239bcb640a8d5a40edc30959f20f53000ad69efd092948baf9df0d32f52539 |
| 控制清單原件（開發機） | /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-ledger-control-9a239bcb640a8d5a40edc30959f20f53000ad69efd092948baf9df0d32f52539.json |
| 封包原件（開發機） | /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/final-3b0a86d/mainline-ledger/code.tar |

所有命令cwd：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task`。控制清單不含秘密，另綁QA audit與專案check script SHA。C09受審的五個控制來源607d3185未更動，C09包未重打；這次帳本完整凍結檢查已通過並獨立核對，仍待提交／獨立審查，尚未正式執行。

## 先決讀回與開發驗收

11/16 C09切換及17:05 watchdog已讀回；18:30已讀G-CAL-01，20:00已讀G-DATA-03/full與財報證據，依P4規則C09已過、停在C11；原件見部署收據。current仍52d0、manifest仍34775f08，exit2不能寫成發布成功。下列舊18:30一般讀回不必重跑：若是新程式例外而非預期STOP，停下交Assistant，不動帳本。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-read-c09-natural.py
```

此指令只讀正式metadata／unit／安全摘要與SHA，本機寫`.tmp/ops11-c09-natural-receipts/`。沒有Node或publisher執行。它不做資料補件，也不把stale當成C09失敗。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-checks.py --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-ledger-control-9a239bcb640a8d5a40edc30959f20f53000ad69efd092948baf9df0d32f52539.json --expected-control-sha 9a239bcb640a8d5a40edc30959f20f53000ad69efd092948baf9df0d32f52539
```

只在開發機寫`.tmp/ops11-ledger-final-check-receipts/`及隔離測試暫存，不連正式。依序跑Node版本、unit verify、兩calendar、秘密策略對照、兩個真CLI入口、真封包stage續作、is-main-module、C09原件十項、四組ledger測試及專案checks。QA的1394個runtime／依賴檔案及65個額外fixture前後核SHA，不用mock當正式報告。本次14步exit0，worker已核28輸出hash；Node六組101項、project191項、真CLI兩項與真包續作一項均過、零失敗略過。原件.tmp/ops11-ledger-final-check-receipts/20261116T132534Z-6bad68a2，summary SHA 1d0382e3ce52fa15afed984bcab36491523b4e117cd4f670b2d6c80ca375b7cb；這是開發驗收，非正式帳本結果。

## 建議窗口與新回復點

建議11/17台北09:07開始，先完成上述C09自然讀回、凍結檢查與獨立審查。所有正式連線先重新shared-context check並核guest metadata。backup／stage／activate／daily限指定日15:00前，避:04–:06、:34–:36及週六09:50–10:35；主與watchdog timer都須active/enabled、下次觸發至少180秒、writers PID0、雙flock到手。09:07是建議，現場讀回不符就等其他安全空檔，不移動主流程排程。

正式第一條：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-backup.py --deployment-date 2026-11-17 --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-ledger-control-9a239bcb640a8d5a40edc30959f20f53000ad69efd092948baf9df0d32f52539.json --expected-control-sha 9a239bcb640a8d5a40edc30959f20f53000ad69efd092948baf9df0d32f52539
```

預期`RESTORE_POINT_SAVED_RUNTIME_UNCHANGED`、SSH0、`previousApprovedTarSaved=true`、`previousBundleSha256=52d0...`；只新增root私有`/opt/jcv-imap/backups/ops11-ledger-*`，保存C09程式、accepted tar、非秘密控制與SHA，不改current／wrapper／unit／site／資料。必須先獨立核transport、完整原件和新point，再產生後四條的完整命令。

C09先前point `/opt/jcv-imap/backups/ops11-c09-20261116T164752+0800-ea2cd692`回7ac，**不能用來做帳本回退**。新point未執行前不填假路徑或重用舊point。

## 取得新point後的動作

以下是參數契約，`POINT`須由上條真收據取出且獨立讀回後，替換為完整字串再交Assistant執行；本段尚不是可直接貼的正式命令。

| 動作 | 命令尾端（共同入口outer-operate.py，必帶本單控制清單與SHA） | 預期 |
| --- | --- | --- |
| stage | stage --restore-point POINT --deployment-date 2026-11-17 | STAGED_PINNED_NOT_ACTIVATED；current仍52d0、20個精確ledger gate paths、tar07ae／manifestd95c |
| activate | activate --restore-point POINT --deployment-date 2026-11-17 | INSTALLED_ACCEPTANCE_PENDING；current07ae、相對daily入口、30min timeout、兩新timer與主timer有效 |
| daily | daily --restore-point POINT --deployment-date 2026-11-17 | 先NATIVE_SERVICE_PENDING，續讀同attempt至DAILY_AND_EXPORT_EXECUTED；不得另起attempt |
| rollback | rollback --restore-point POINT | WITHDRAWN_EVENTS_RETAINED；current52d0、四ledger units撤回、主timer原狀、事件／failures／exports／releases／backup保留 |

stage只寫新release／accepted、精確root gate與核准清單；不切current。不完整stage可在相同point明帶`--reuse-staged`接續，僅接受保留資料精確符合pins、helper／清單屬original/updated。錯誤或額外檔不覆蓋、不刪除、不force，保留收據交Assistant。activate保留原wrapper參數，只加--ledger-root；先讓PID1讀到可選設定與預設值，再換wrapper，帳本失敗仍由run-live旁路隔離。

每天00:05離線帳本、00:15事件白名單匯出；正式第一次daily須讀新InvocationID、帶日期的報告SHA／owner／mode、externalCalls、counter前後相同、新batch目錄／manifest／eventCount及du。P4收**全部batch-***，包括timer可能先匯出的首日事件，普通PR與GitHub讀回未完成前`githubBackupSuccessful=false`。

## 等待、失敗與回退

- `WAIT_WINDOW`／exit75：本次沒寫入，依reasonCode等下一分鐘或安全空檔；`window_expired`改建議日期與受審操作單後再做，不盲目跨日重送。daily若已有本次attempt，換日期不得冒稱同日驗收完成，保留原收據。
- `STOP_NO_CHANGE`／mutationStarted=false：動手前拒絕，讀reasonCode處理前提；不因這種狀態啟動回退。
- `STOP_NEEDS_WITHDRAWAL_RECEIPT`／mutationStarted=true：控制已可能寫入，保留收據，依相同point回退，逐步讀回；rollback無15:00截止，但仍查timer間隔／writers與鎖，不開關既有主timer。
- `REMOTE_RESULT_UNCERTAIN`／mutationStarted=null：SSH結果或收據不完整，先唯讀診斷，不當作零變更，不盲目重送。此ledger入口不提供status；使用既有唯讀probe並由Assistant核point／current／unit實況。
- `STOP_BACKUP_INCOMPLETE`：只可能寫了新回復點、runtimeChanged=false；保留不完整point與原收據，交Assistant檢查，不用它stage、也不因此改正式runtime。
- 回退若停在`data_file_not_regular`或**任何OSError類別名**：保留收據，唯讀補`/srv/jcv-imap/site`與`site/current`的lstat型態／owner／mode及status檔SHA，交Assistant；不自行把site/current改型態。不能用site錯誤作為刪除事件或鎖的理由。

未證明：同head獨立review、C09後新回復點、帳本正式報告／du／匯出／下一次主流程、P4私有repo備份讀回、proof及ready。沒有在本次工作執行正式重部署。

## 真回復點到後列印完整命令

開發機工具`.tmp/ops11-ledger-commands-from-backup.py`以真backup receipt directory、deployment-date、控制清單與SHA為四個必填參數，先核輸出hash、凍結backup source、日期、C09 manifest/tar及helper/wrapper/approved pins，再產stage/activate/daily/rollback四條帶真point的完整命令。只寫本任務.tmp/ops11-ledger-command-receipts，不SSH或執行命令；不填假point。七項合成正負件通過，正式point尚未執行，不能把工具輸出當正式部署證明。完整接續與審查CLI在.tmp/ops11-ledger-redeploy-final-handoff.md。

CI暫存初始化增補：全新checkout原先未建.tmp，實測首組14項全FileNotFoundError；scripts/check.py現在先建立本checkout私有暫存目錄並拒絕symlink，同一首組14項全過。這只證CI bootstrap，完整project/Node仍待外層。二十個部署控制來源及QA audit未變，只有projectChecksSha256改變；控制清單已由歷史b047改為9a239bcb640a8d5a40edc30959f20f53000ad69efd092948baf9df0d32f52539。舊清單會被完整checker以project_checks_drift拒絕，不可再用舊命令當正式放行。

21:29外層完整checks已通過，且worker回核二十來源/QA/28輸出；先前「完整project/Node仍待外層」是歷史停點，由本段與部署收據最新結果取代。現在下一步是13路徑提交／新review，正式新point留明早。
