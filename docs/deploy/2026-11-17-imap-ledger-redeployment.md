# 2026-11-17 帳本重新部署執行清單

**已執行**：Assistant於11/17 03:14–03:19完成部署與daily；首日報告為/var/lib/jcv-imap/prediction-ledger/daily/5ef1dfa1a48979cf2fd7b265c1a2215bad46503d3ee5e6b157b118f9e81584f0.json，interrupted／樣本0，三次自然主流程已核為原有C11 STOP；site仍10/30舊版，帳本採用重試由P4 JC-71查，既有四批GitHub備份已核通過。本人不用動手。03:25核了當時兩批，16:11清冊已增為四批；16:29完成主流程／site影響診斷，維持現狀、不回退。P4四批收件已完成，現在只處理最後審查與proof，不重做安裝。原建議09:14由Assistant改於同樣安全的03:14執行。

本單原規劃台北09:14開始；下方時間表及一至六、八節保留當時指令供稽核，不能據此重跑安裝。實際候選07ae、C09回退基底52d0不變；JC-60另案。只有需要回退時才用第七節入口，須先核工作樹外封存完成；每條正式命令皆先核真收據，不批次串接。

## 已具備的放行依據

| 項目 | 釘住值 |
| --- | --- |
| 被審提交 | 49a80efecdcd1487187a33e30074b7b34f046d5f |
| 第十輪結論 | 0 blocker／0 major／2 minor；前輪三項已修，兩項新文字修正列在本單 |
| 控制清單（20來源） | 2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815 |
| 帳本tar | 07ae0af658019b68c1a71082d4f614be99e1356bc520128795545ace2e00d5d1 |
| manifest／source | d95c8432cb0380ad955f0ae3b3753a7d94099db25cb9dda4adb1ee05821f0917／3b0a86db66401162299c3823e4683941f4f2048e |
| 正式基底及回退 | 52d0d66271f1abc453d31593c5f7df2980ac385cbb72f0ae5eea116c9c9f0ec7 |
| 基底manifest | 34775f0857c1f77c99f2a99b1e7a17453a4533b0fe2946a2caac17502247a601 |
| 開發檢查原件 | .tmp/ops11-ledger-final-check-receipts/20261116T143207Z-149a9a08 |
| summary SHA | c8820d512ced1d0fd8162c91500812f4ad1b7c68fddae1d88524e8c44936e577 |
| 獨立回核SHA | 96c2571403b19a6a1a4529a80533320d1d5bccca4721c0ffff85dcd7fe9e57b6 |

十四步全exit0、28份輸出hash相符；Node101、project196、真CLI2及真包續作1項皆過，零失敗略過。控制來源、project script、QA1394＋65與tar／unit已逐份綁定。11/16 20:00及22:40自然主流程皆STOP G-DATA-03/full、有財報時段索引，依P4判準C09已過、停在C11；不是發布成功。第十輪報告.tmp/ops11-ledger-review-r10.txt已由Assistant登錄。本單兩處文字與22:40收據在49a80ef後補入，須隨部署後收據提交，不能稱已受同提交審查。

歷史安裝命令cwd為`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task`；第七節最新回退改用工作樹外凍結入口。正式操作與Node仍只由Assistant外層執行；不用本人再核准，不用worker送核准卡。

## 時間與每步共同讀回

- 11/17先在09:00做唯讀，**09:14才開始backup**。變更入口只在每小時`:14–:26`、`:44–:56`啟動，避開watchdog `:05／:35`前後八分鐘；到`:27–:43`或`:57–次時:13`就等，不趕著接下一條。第二個可用窗為09:44。實際timer若與此不同，以現場next與writer讀回為準，停下重排，不改排程。
- backup／stage／activate／daily限2026-11-17、15:00前；本次只排上午。平日15:10–16:40、18:30、20:00、22:40與週六10:00仍避開，不因本清單省略就可改主流程。rollback沒有15:00截止，但仍要writer與timer安全間隔。
- **每步進場**要兩個主／watchdog timer active/enabled、下次觸發至少480秒（180秒保留＋300秒操作預算）、兩個writer MainPID/ControlPID皆0，並取得deployment/run兩把flock。**動手後**只核writer Invocation/PID與timer狀態及絕對Next未變，不再要求剩餘480或180秒；writer與鎖的條件沒有取消。
- 每條outer命令會先shared-context check PASS，再核正式metadata：jcv-dev／jcv-dev-joyce-20260605／6713727124463636319，走既有固定SSH入口。身分、SHA、讀回或檔案型態不符就停，依後方狀態表處置。
- 外層最後印的`directory`是**開發機收據目錄**；先開該目錄transport.json與stdout.txt，重算stdout/stderr SHA並確認stderr。transport的REMOTE_RESULT_RECORDED只表示結果已保存，還要核stdout的native status、mutationStarted與各欄位，不能只看exit0。全部ledger正式命令收據在`.tmp/ops11-ledger-operation-receipts/`。

上述時間與唯讀、安裝步驟均為原計畫。實際於03:14–03:19完成，不能再把任務狀態寫成「待09:14部署」；進度應照當前審查、proof或收尾停點更新。

## 一、09:00 唯讀stamp、writer與timer

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-read-ledger-timer-stamps.py
```

只讀正式metadata、systemctl show、stamp與site的lstat；本機寫`.tmp/ops11-ledger-timer-state-receipts/`，不清stamp、不啟停服務。預期SSH0、stdout.status=LEDGER_TIMER_STATE_READ_ONLY、productionChanged=false、current解析為52d0。

核主／watchdog timer active/enabled及絕對next、兩writer PID/Invocation；並讀RandomizedDelayUSec與AccuracyUSec。預期無隨機延遲；若非0或缺值、next異常，先停下核實，不放寬控制斷言。09:00唯讀若剛好撞watchdog，等09:14後再讀，PID須在實際操作入口為0。ledger四unit正常應not-found、ownServicesIdle=true；若有別的安裝或.writer，保留讀回停下，不自行清掉。

`stamp-jcv-imap-ledger*.timer`可能有舊檔，也可能不存在：按真值記owner/mode、UTC及台北mtime。**保留stamp，不做systemctl clean**。兩timer Persistent=true，啟用可能立即補跑錯過的00:05／00:15；export另有OnActiveSec=15min。daily會先等補跑結束再要求新Invocation，不能把補跑當本次手動驗收。

## 二、09:14後保存C09上線後的新回復點

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-backup.py --deployment-date 2026-11-17 --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-ledger-control-2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815.json --expected-control-sha 2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815
```

預期SSH0、native.status=RESTORE_POINT_SAVED_RUNTIME_UNCHANGED、runtimeChanged=false、previousApprovedTarSaved=true、previousBundleSha256=52d0、manifest=34775f08，且deploymentDate與at皆11/17台北。只新增root私有`/opt/jcv-imap/backups/ops11-ledger-*`，保存程式、accepted tar、wrapper、helper、allowlist、unit/drop-in與非秘密設定及SHA；不切current、不改site／排程。

核整份receipt.json、控制檔owner/mode/hash、原包保存與新point路徑；任何未完成point保留，不拿來stage。11/16的C09安裝前point回7ac，**不能用在這次帳本**。實際新point已於03:14產生：`/opt/jcv-imap/backups/ops11-ledger-20261117T031433+0800-29fda701`；下列安裝命令僅保留歷史形式。

## 三、用真backup收據印出完整命令

Assistant把**第二步外層輸出的開發機directory**原字串填入任務變數`OPS11_BACKUP_RECEIPT`，再跑下條。這是從真結果取值，不選舊目錄、不猜時間戳；缺真值就停在此步，不送stage。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-ledger-commands-from-backup.py --receipt-directory "$OPS11_BACKUP_RECEIPT" --deployment-date 2026-11-17 --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-ledger-control-2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815.json --expected-control-sha 2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815
```

這條只在開發機寫`.tmp/ops11-ledger-command-receipts/`，不SSH、不執行印出的命令。預期COMMANDS_PREPARED_NOT_EXECUTED；核restorePoint、日期、baseline52d0、candidate07ae、control2772及backupTransportSha256。它核真backup輸出hash、二十來源、同日新point、tar已保存，以及helper0e6de078／wrapper468947ed／allowlist99ac3150。碰到其他OPS變更就停，不能覆蓋。

印出的commands包含stage、stageReuse、activate、daily、rollback五條，**不是五條依序全跑**。首次用stage；回退後才用stageReuse。以下完整形式中的`OPS11_RESTORE_POINT`也只能填這次生成器核過的restorePoint；優先直接逐條貼commands中的完整命令，避免手填point。每步都用同一point、日期及清單。

## 四、stage：安置封包與核准SHA，尚不切換

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-operate.py stage --restore-point "$OPS11_RESTORE_POINT" --deployment-date 2026-11-17 --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-ledger-control-2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815.json --expected-control-sha 2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815
```

預期SSH0、STAGED_PINNED_NOT_ACTIVATED；currentUnchanged仍52d0、candidate07ae／manifestd95c、二十個精確ledger gate paths、helper與approved新SHA非空。傳輸後重核tar SHA，逐檔驗manifest。只新增07ae release／accepted tar、更新精確root gate與核准清單並寫point/staged.json；不改wrapper、unit、site，不跑npm/build/test/publisher。

stage如中途寫入而停，先保存收據並走回退；同point保留檔精確符合pins的續作僅用生成器的stageReuse（加--reuse-staged），不刪release/tar或force通過。

## 五、activate：切程式、安裝帳本旁路與兩timer

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-operate.py activate --restore-point "$OPS11_RESTORE_POINT" --deployment-date 2026-11-17 --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-ledger-control-2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815.json --expected-control-sha 2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815
```

預期SSH0、INSTALLED_ACCEPTANCE_PENDING、program指07ae，保存這次acceptanceFile。必核：

- unit verify與兩calendar通過；root-owned drop-in合併User/Group=jcv-imap、PrivateNetwork=yes、NoNewPrivileges=yes、ProtectSystem=strict、ProtectHome=yes、UMask0077；相對daily入口、WorkingDirectory=/opt/jcv-imap/current、TimeoutStartUSec=30min。
- ledger／export timer與原主timer active/enabled；00:05／00:15 Asia/Taipei及真next照讀，原主排程未改。export有限重試、10min／5次、間隔1min、MemoryMax1GiB。
- prediction-ledger、runs/ledger-failures、ledger-exports三根owner998:998／0700；事件／報告0600。publisher UMask0027產生的子目錄0750屬正常，不能強行全改0700。
- 主wrapper保留原參數，只加--ledger-root；publisher有IMAP_LEDGER_ROOT預設及可選EnvironmentFile（ignore_errors=yes）。先載入並斷言drop-in，最後換wrapper；原site/current與status SHA在本操作內未變，不開route，不手動啟動主publisher。

此步寫current symlink、八個明列控制檔、wrapper及三個私有資料根，daemon-reload後enable兩timer；補跑可能立即啟動。主service上次正常資料STOP可仍failed/exit2，不能當成這次activate失敗，也不能寫成地圖恢復。

## 六、daily：同一acceptance逐次讀到報告與新匯出

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-operate.py daily --restore-point "$OPS11_RESTORE_POINT" --deployment-date 2026-11-17 --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-ledger-control-2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815.json --expected-control-sha 2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815
```

預期先NATIVE_SERVICE_PENDING，phase ledger；如補跑正忙，先等，不另起attempt。每45–60秒讀**同一條daily命令**，僅在前述安全窗內送出；遇排除窗等下一窗，已在跑的服務讓它自然完成。依序會觀察新ledger Invocation成功、轉phase export，再派送並讀新export Invocation；最後DAILY_AND_EXPORT_EXECUTED。外層每次SSH最多300秒，不用一條SSH等半小時；原生服務timeout30min，未完成屬pending，不能提前說逾時或重新activate。

daily只啟動ledger／export服務、讀計數與驗收結果，不啟動主publisher、不呼叫FinMind。export前會reset-failed再start，避免補跑已撞start-limit影響手動驗收。

完成必收：

- reportPath為`/var/lib/jcv-imap/prediction-ledger/daily/<sha>.json`實際路徑，內容hash等檔名、asOfDate=2026-11-16、generatedAt晚於本attempt開始、owner/mode及externalCalls各0；報告狀態與樣本數照實，不能把樣本不足寫成預測驗證成功。
- counterHashesBefore與After完全相同；ledger及export新Invocation、Result=success／ExecMainStatus0。du原輸出含prediction-ledger與ledger-exports實測bytes。
- exportBatch.directory、manifestSha256、eventCount、bytes與InvocationID；批次manifest及逐事件SHA／byte數已原生核對，所有檔案只在白名單。eventCount=0可能是補跑先匯出，必核**全部batch-***，不只手動那一批。
- githubBackupSuccessful=false維持到P4以一般PR收回私有repo並從GitHub核SHA；不能把正式匯出成功寫成GitHub備份已成功。

## 七、失敗、等待與回退

| 讀回／exit | 動作 |
| --- | --- |
| WAIT_WINDOW／75、mutationStarted=false | 本次未寫入；依reasonCode等待安全窗或writer/service結束，再重送同point。window_expired不跨日盲重送，保留結果交worker重排日期。 |
| STOP_NO_CHANGE／2、mutationStarted=false | 入口前提不符；先讀reasonCode，不因這次零變更自動撤線；如先前已有成功stage/activate，仍要照該既有狀態判斷，不當作整案零變更。 |
| STOP_BACKUP_INCOMPLETE | 新point可能未完整，runtimeChanged=false；保留該point及收據，不拿它stage、不改正式runtime。 |
| STOP_NEEDS_WITHDRAWAL_RECEIPT／2、mutationStarted=true | 可能已寫控制，保存收據並用同point rollback；不能重跑activate或daily掩蓋。外層會alert，勿忽略。 |
| REMOTE_RESULT_UNCERTAIN、mutationStarted=null | SSH／結果不完整；先用第一步唯讀probe看current、own services、timer與site型態，不當零變更、不盲重送。交worker核原件再決定接續或回退。 |
| native_service_failed／new_dated_daily_report_missing／finmind_counters_changed | 正式驗收不符，保留結果與原件、停止接續，走同point回退並alert；不能修改資料或放寬驗收。 |

讀回不符時由Assistant保存收據並發告警；outer-operate遇exit2或未知結果本身也會告警，已告警者不重複轟炸。若是人工核SHA／身分／權限不符而入口未告警，執行：

```sh
/home/chenkuichen/.local/bin/herdr-task alert "OPS-11 帳本讀回不符" --body "已停止接續；請依本次收據與同一回復點核對及回退，不刪事件或鎖。"
```

最新回退完整命令（沒有deployment-date；cwd可用`/home/chenkuichen/app/jcv-ops`）。Assistant已把30檔保存到下列持久目錄，worker另逐檔核SHA／0600、目錄0700及20來源閘門；inventory SHA為27fbb3a56c0227dc84190e6997863efe42a65ab772435777fce0baac8198abcf，獨立讀回SHA cabf437c60bc264f1b6175c84af4c60bea1e2f608f1373c703bb9e03940b0f4d。沒有執行回退。原生成器commands.rollback的工作樹路徑只留作歷史，不能在任務清理後繼續使用。凍結20來源與原清單保持2772，避免未來main的檔案變動讓回退失去入口；真的要回退時仍須重新核現場安全條件，不把本次保存當作現場放行。

```sh
python3 -B /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops11-ledger-recovery-2772fb42/imap-ledger/outer-operate.py rollback --restore-point /opt/jcv-imap/backups/ops11-ledger-20261117T031433+0800-29fda701 --control-manifest /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops11-ledger-recovery-2772fb42/ops11-ledger-control-2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815.json --expected-control-sha 2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815
```

先等ledger與export MainPID/ControlPID0、inactive/failed、無queued Job／auto-restart；**第一次檢查**尚忙時WAIT_WINDOW／75，無變更。服務閒置後只disable兩個timer；**停timer後第二次檢查**若遇先前排隊工作剛起動，已發生變更，會STOP_NEEDS_WITHDRAWAL_RECEIPT／2並告警，不是75。此時timer可能已停、current仍07ae；留收據等服務自然結束，重跑同point rollback。重跑會先75等待，直到閒置才完成；不對service送stop、不刪.writer。自身timeout／crash遺留marker也保留，交worker／P4判讀，不自行清除。

成功預期SSH0、WITHDRAWN_EVENTS_RETAINED、programCurrent回52d0；四ledger units回原先not-found、publisher EnvironmentFiles與wrapper回保存版、主timer狀態及next未改、site在本操作內未改、serviceStopSent=false。事件、failures、exports、程式releases、accepted與backup全部保留。驗回復點原件與實際讀回，不宣稱未完成的回退成功。

rollback停在data_file_not_regular或任何OSError類別名時，保留收據；用第一步probe補`/srv/jcv-imap/site`、site/current與status.json的lstat型態／owner／mode，交worker判讀，不自行改site型態。foreign current/helper/allowlist/wrapper/unit不覆蓋、不force；正式身分不符立即停。

## 八、回退後同包重裝

保留07ae release／accepted是預期。若同point、同核准日決定再裝，使用生成器的**stageReuse → activate → daily**；stageReuse的完整形式如下。不能直接activate，也不能刪保留檔讓一般stage過。跨日／baseline／point有變化就先重排。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-operate.py stage --reuse-staged --restore-point "$OPS11_RESTORE_POINT" --deployment-date 2026-11-17 --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-ledger-control-2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815.json --expected-control-sha 2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815
```

## 九、交件進度與最後審查

1. 已核正式transport／stdout／stderr、首日報告位置、du、unit／mode與四批SHA，原件及point保留；實際讀回在部署收據，不以本清單冒充執行結果。
2. 11/17 15:10／15:40／16:10三次自然publisher皆核到07ae及唯一Invocation／不可變attempt，STOP C11／G-DATA-03。這支持所查場次沒有新增發布阻斷，不能擴稱地圖恢復或所有回歸排除。不手動rebuild。
3. P4已以JC-63／私人PR95收既有四批，GitHub讀回通過；午後新增日報與pending不在本次備份範圍，每日00:15自然出口仍待另讀。
4. proof id為`imap-ledger-proof-f016`，只更新同一份recipe；每次最終更新後都以任務browser核390×844與1280×800及Not proven，不沿用舊版截圖。
5. 第十一輪9eab18c為0B／2M／4m，已登錄；修正d3d093a的整合checks、秘密掃描與持久回退保存已讀回通過，見部署收據19:50節。補收據後的文件提交仍需Assistant增加第十二輪審9eab18c..最終HEAD，不借用舊輪放行。Herdr會在ready推送及建立OPS PR，不另手動push／開PR／merge，不把尚未讀回的遠端CI寫成通過。

部署前開發驗收的196項是歷史證據；第十一輪修正入口後已另核d3d093a分支196項，以及與main5ffeccc整合的Python306＋Node6共312項，全過、零略過。檢查原件20261117T114926Z-b9073749，summary SHA 3ed2c04a59bd311e982df74d2924618be360905a134d3c61e224d0ac3020179c；同次秘密掃描222份零命中。原2772的projectChecksSha256只保留歷史，不用於新腳本放行。原清單與二十控制來源、P4 tar07ae及C09回退52d0不改；03:14新point已建立。

## 16:29診斷後的接續

三次自然publisher已由不可變收據與journal確認C11／G-DATA-03／exit2，site stopped仍更新、current與marketTradeDate仍10/30；沒有在所查三次新增發布阻斷，也未恢復地圖。維持07ae、不回退。帳本同日adoption-retry未完成，outboxKey 09bdde42227931eefdc706311d49099fe1333ee94fc003c22ed58229c1b2ab76，原始exception未保存，P4另票查根因；不能把ledger_failed當單純STOP的正常結果。proof Not proven已明列這項限制與P4備份尚未完成。下一步只唯讀取回既有四個batch交P4自己的獨立worktree，普通PR合併後GitHub讀回；不手動觸發新export或rebuild。之後整案PR／秘密掃描、proof手機桌面preview及最終review紀錄才ready。

## P4回覆後的最終收尾

JC-71承接adoption-retry（不換正式包）；JC-63／私人PR95已收四批，精確cf40a6f1447d8e9313852790a1ddec30ab55683b的GitHub讀回passed，2事件／2308 bytes，收據SHA5754943b7ffe66d378d53de30b645a695926de09bef1ff38654d4897d469fff3。worker核四manifest與取回原件一致；午後新件不在本次備份scope。proof只更新既有imap-ledger-proof-f016，最終preview／OPS checks／秘密掃描／PR／review紀錄後ready，不再建重複P4收件PR。
