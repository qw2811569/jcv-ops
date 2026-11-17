# IMAP ledger 正式部署收據

## 2026-11-17：PR #24 CI失敗與權限fixture修正

帳本維持正式07ae，首日日報位置見下方03:19收據；本人不用操作正式機或調整帳務。第十二輪29dd08f已登錄0B／0M／3m，proof v4兩寬已核，ready已建立[OPS PR #24](https://github.com/qw2811569/jcv-ops/pull/24)；隨後CI讀回失敗，驗收尚未完成。本節只修開發機測試及沿用main的CI設定，不更新正式bundle、controller、unit、wrapper或事件。

- [自架PR檢查44082468624](https://github.com/qw2811569/jcv-ops/actions/runs/44082468624)確實進入scripts/check.py，失敗在test_control.py三個權限fixture案例：activation錯誤路徑、0750資料目錄讀回、慢服務驗收。原始job=134036269267，log `.tmp/ops11-ci-134036269267.log` SHA **f5cc2c8c1a63b0024fc05f3ef7116fceea4e8917e8b815118e84745455573fc4**，FAILED(failures=3)。main5ffeccc的原檢查44034791002為success，不能把本次失敗歸成基底已紅。
- 在未修改的29dd08f測試來源，以umask0077單跑相同三例，得到相同三個失敗。原件`.tmp/ops11-ci-fixture-checks/20261117T122928Z-ba72995b`，status=EXPECTED_RED_REPRODUCED、子測試exit1，summary SHA **b91ec63cb6e88ccc846f87f9c67d9c6a691cfeb001642b42518baad00955de8f**；來源SHA972d471b98963af9f2221f6a6ceaeaae4e48b116117263b706ba3a769887dd74。
- 修正只有fixture明確chmod：負件的ledger-failures根固定為0755，必須被0700規則拒絕；正件daily目錄固定0750，不再讓mkdir的權限被runner umask壓成0700。原斷言全保留，不修改runner安全設定或controller。修後53項在0077與0022各全過，無skip；原件`.tmp/ops11-ci-fixture-checks/20261117T122955Z-9fce728a`，summary SHA **fa1b93d830ca115e2eba7ce6ea0ac93cea424e3ba07a7f924f5a2982152b7dae**，來源SHA **3c6790ebfb979001452ee00470908167ae1e392a566ad0502421a12f39505c9f**。worker只跑Python隔離fixture；測試內名為node的假執行檔也是Python，沒有執行真Node或SSH。
- [另一個push檢查44082455233](https://github.com/qw2811569/jcv-ops/actions/runs/44082455233)的ubuntu-latest job沒有開始、steps為空；官方annotation回報帳戶付款或spending limit問題。分支的舊workflow仍硬指定ubuntu-latest，現只同步main已核准的一行runner選擇式；workflow完整bytes等main5ffeccce3d9871214ac605dfac428270d9aa78fd，SHA **428543c463b502176bc9ba7dbac3ede2a466d4ce4e79b32fc275728a7a8dc004**。未改帳務、repo變數、工作步驟或權限，沒有merge/rebase分支。

新Git測試來源與2772中的歷史test_control.py指紋不同；**2772仍只用於已核過的工作樹外凍結回退入口**，不拿新Git來源配舊清單放行，也不重寫原清單。正式tar07ae、實際controller及持久封存的20個來源均維持部署版。下方舊輪「20來源等當時Git」及checks皆為當時收據，不能套到本次測試修正提交。

本次尚待外層完整project／整合檢查、秘密掃描、新提交審查及GitHub CI新執行；未宣稱已轉綠，不再安裝或回退正式機。十二輪額度已用完，新提交須由Assistant增加一輪；舊29dd08f的review不能替新HEAD放行。原有C11缺件、JC-71採用重試與午後新件未備份的限制不變。

## 2026-11-17 19:50 Asia/Taipei：收尾整合檢查與持久回退入口已核

帳本已在正式機執行，首日日報仍見下方03:19收據；本人不用操作。第十一輪必修已完成本機修正與原件讀回，尚待最後文件提交的新一輪審查，未ready。本節沒有SSH、正式寫入或rollback；維持07ae、不回退，JC-71與C11限制不變。

- Assistant已在開發機外層保存`/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops11-ledger-recovery-2772fb42`；原輸出`.tmp/ops11-preserve-run.log`為RECOVERY_BUNDLE_SAVED_AND_READ_BACK、30檔、productionChanged=false、rollbackExecuted=false。worker另逐檔讀回30個regular檔案、owner為開發帳號、檔案0600／所有目錄0700，inventory SHA **27fbb3a56c0227dc84190e6997863efe42a65ab772435777fce0baac8198abcf**；實際匯入凍結outer-operate並執行sources()核過20來源，沒有派送SSH。獨立原件`.tmp/ops11-durable-recovery-independent.json`，SHA **cabf437c60bc264f1b6175c84af4c60bea1e2f608f1373c703bb9e03940b0f4d**。這次核的是工作樹外真檔案，不是只核演練副本；新回退命令使用此持久目錄。
- 外層檢查原件`.tmp/ops11-closeout-check-receipts/20261117T114926Z-b9073749`，summary SHA **3ed2c04a59bd311e982df74d2924618be360905a134d3c61e224d0ac3020179c**，status=TASK_AND_MAIN_INTEGRATION_CHECKS_EXIT_ZERO_NEEDS_READBACK。worker已核三步exit0、六輸出SHA及腳本SHA，headBefore／After皆`d3d093a3e05631263ecd67b4171f3b40f280e6aa`；main固定`5ffeccce3d9871214ac605dfac428270d9aa78fd`，未fetch或merge。完整merge-tree沒有衝突標記，SHA 1c55c66447c2fb227f08c8a21b79663e7b4728dd3cdd21c4f82814cdd027009d；整合樹是兩方已提交內容與乾淨合併的check.py，不是另外建分支放行。
- 本任務分支13組Python共196項全OK；整合樹17組Python共306項，加Node六項，共**312項全過，零失敗／略過**。兩方測試呼叫及參數均保留，沒有弱化斷言。原2772的projectChecksSha256留作部署前歷史，不拿它放行新腳本。獨立讀回`.tmp/ops11-closeout-independent-readback.json`，SHA **e26302436cc70af360ae676ba7a23e53e5ae76144cca87bd675fcc72c72fb078**。
- 同次秘密掃描綁d3d093a，222份branch blobs／tracked files、findings與oversize皆空。這是已知樣式掃描，不宣稱排除所有未知秘密格式；最終文件提交後另掃新HEAD，不冒稱遠端CI已過。
- 首次新包裝檢查原件`20261117T094848Z-d3380b1e`保留：task-project exit1、三個權限案例失敗，後兩步未跑。原因是檢查包裝的umask0077外洩到子測試，將fixture預期0750／0755壓成0700；沒有據此改controller或凍結測試。修正僅讓輸出檔顯式0600，測試前恢復繼承umask（成功收據為0o2）；新包裝腳本SHA **7dd8f6c75d362ba328481c4ae7151211ad2b0be9057b78489b5342cfd0816d65**，失敗版另存該收據目錄check-runner-before.py。

本次只補三份文件，非文件來源維持d3d093a；上述測試綁該提交，不把它們冒稱在尚未產生的文件提交或遠端CI重跑。proof沿用`imap-ledger-proof-f016`，版號、當時review狀態與手機／桌面真截圖分開記在artifact來源紀錄；最終更新須新核兩寬與Not proven。新文件提交必須由Assistant增加第十二輪，範圍9eab18c..最終HEAD；通過後才由Herdr ready自行推送與開PR，不手動merge。

## 2026-11-17：第十一輪收尾審查與回退保存修正（當時停點）

帳本已在正式機執行，首日日報仍見下方03:19收據；本人不用操作。第十一輪審查9eab18c為0 blocker／2 major／4 minor，已如實登錄，尚未ready；正式機沒有因本輪審查而變更。兩項major是分支檢查入口合併衝突，以及回退清單只在任務工作樹；不是新發現正式發布失敗。

- 以唯讀`git merge-tree 34b8cae main 9eab18c`重現一處scripts/check.py衝突；main當時為5ffeccc。修正只把本任務七組測試移到入口後段，保留原測試與參數，不合併、重設或rebase分支。`git merge-file -p`已exit0、無衝突，兩方測試呼叫均保留；新入口SHA ae3bc98a14205cc30fdeff6870d6c0c525afe8b4cab60d9af654bf514639939a，整合入口SHA 11aff96bbef5c9dd238d1bfea2ad39ade070b328f9ec331716fd1e5c193bfb1d。另須對提交後完整樹核合併結果，並在包含main新增測試的整合樹跑完整checks及秘密掃描，不能只沿用9eab的196項。
- 原控制清單2772的projectChecksSha256=`2778936c2ccca32029560b22ec15ec6a883ef20e705d87c7a12ee5cad70a5247`只對應部署前歷史腳本；移動檢查後不再拿它放行目前project checks，也不重寫原清單。outer-operate仍逐一核20控制來源，回退不依賴projectChecksSha256。
- 已備非秘密回退封存器`.tmp/ops11-preserve-recovery.py`：20個原控制來源、原清單、五份backup原件、原commands及新回退命令，共30檔。當時先完成工作樹內演練；工作樹外實際保存與獨立讀回現已完成，詳見上方19:50收據，不能拿演練替代外部保存。
- 持久位置`/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops11-ledger-recovery-2772fb42`已實際保存及核對，owner為開發帳號、目錄0700、檔案0600；不依賴日後main或Herdr工作樹。封存不連正式機、不執行回退；原historical-commands.json只供稽核，不直接執行舊工作樹路徑。下方最新回退入口使用此位置，實際保存證據見19:50收據。
- 03:53:38空批的觸發來源未證明；原件有export timer LastTriggerUSec=19:53:38Z與Invocation ff893314597141309f082f7579824360。OnActiveSec=15min的timer若被重啟，可能再產生空批；不能由時間倒推出是哪個任務重啟，亦不把空批當遺失事件。

第十一輪原件`.tmp/ops11-review-r11.txt`保留完整findings。既有四批GitHub、C11與JC-71結論不變；修正、工作樹外保存、整合checks與新提交審查完成後才ready，由Herdr自行推送及建立PR，不手動push／開PR／merge。遠端CI在PR建立前尚未讀回，不能用本機PASS代稱。

## 2026-11-17：P4既有四批GitHub備份讀回已核，JC-71承接採用重試

帳本已在正式機執行，首日日報位置見下方03:19／16:29收據；本人不用動手。維持07ae、不回退，採用重試已由P4另票JC-71承接。既有四批非秘密事件已收進私人repo且GitHub讀回通過；這只證四批的2事件／2308 bytes，不代表午後新日報／pending也已備份，亦不代表地圖恢復或採用完成。

### 唯讀傳回與P4 GitHub對照

- 原件`.tmp/ops11-export-transfer-receipts/20261117T085940Z-cc06911d`，SSH0／productionChanged=false／sourceStable=true。worker核transport／stdout／archive、tar十個regular檔案及解出inbox原件，四manifest／receipt、兩事件逐檔SHA與bytes相符。archive SHA 01b1c263df8e1193f3d5925542361195e5c6ad018bb6b4e0f1f01feab8421b58；transfer-inventory SHA 64370479cd7713be810c0593496399aa39fbec6b11f86dd4dfdffed6a3a60b34；獨立核對`.tmp/ops11-export-transfer-independent.json`，SHA 6ead237a522a85d04cf2e68c4c442ca692b4275f0e87bd6f857c1ff1c19888af。沒有重啟export或改正式事件。
- P4已由JC-63普通[PR #95](https://github.com/qw2811569/jcv-courses/pull/95)收件，merge=`08dc14c38251d37af2635e6175d06773bd7f8061`；毋須再建重複批次PR。後續讀回用完整commit `cf40a6f1447d8e9313852790a1ddec30ab55683b`（PR #97的讀回工具修正版本，包含前述收件commit）；本機Git已核ancestry。主線讀回工具的修正不進本任務正式bundle。
- 實際GitHub讀回原件`/home/chenkuichen/.local/share/jcv-imap-ledger-readbacks/readback-cf40a6f.json`，SHA **5754943b7ffe66d378d53de30b645a695926de09bef1ff38654d4897d469fff3**；generatedAt=2026-11-17T00:32:22.260Z、status=passed、transport=github、backupSuccessful=true、四批／兩事件／2308 bytes。worker逐一比對四manifest指紋、事件SHA／bytes與取回inbox，並比該commit的Git blobs；不是把本機commit當遠端下載，新的GitHub下載由P4工具完成，本worker核其真收據。
- 遠端正本：[私人repo精確commit事件目錄](https://github.com/qw2811569/jcv-courses/tree/cf40a6f1447d8e9313852790a1ddec30ab55683b/docs/data/imap-prediction-ledger)。四批manifest SHA依序660825919968e0836046e13fc41785b4ba90094833ca3dcbd47de94161cbc6fc、4e4b2fbc17e2c155e49d812d9783dbfbe54de0f6b031aaa074e146e918df1fc0、6c1139241c0910ba67a81c06f97961be1c41c3b13404fc879d8a53476f3229d1（兩個空批共用）。P4 readback的receiptSha是收件收據SHA，與O1原source receiptSha語意不同，未拿它們硬比或重寫。
- runtime原匯出receipt的backupSuccessful=false保持原樣；成功證據是另外的P4 GitHub讀回收據。獨立核對`.tmp/ops11-github-backup-independent.json`，SHA e5492736101451433ec819b5a9fdcb721fb979f48e5d8a4c6f4d9ec2e86e85db。午後新增的11/17日報與pending依下一次00:15出口回收，本次只有唯讀取回既有批次。

### P4承接與proof

P4 Assistant已承接JC-71（worker t1p5／codex）：只讀對照3b0a86d與主線pending producer、daily.mjs:103–117，合成pending離線重現，補reasonCode並附可修的失敗轉綠測試；不索取正式pending原件、不換正式bundle、不開JC-60。outboxKey仍`09bdde42227931eefdc706311d49099fe1333ee94fc003c22ed58229c1b2ab76`；原始例外未保存，根因仍未定，不把另案承接寫成已修復。此承接由Assistant轉述，本worker未執行該票。

proof已發布artifact `imap-ledger-proof-f016` v2；worker與第十一輪reviewer已讀390×844及1280×800真截圖，首屏結論與限制可讀，手機JSON長行在框內橫捲、未撐破頁面。收尾修正後更新**同一artifact**，重新核最終版兩寬及Not proven；不建立第二份proof。OPS最終提交／checks／秘密掃描與對應review紀錄完成後才ready，再由Herdr自行push及建立PR，不手動push／開PR／merge。

## 2026-11-17 16:29 Asia/Taipei：影響診斷完成，維持現狀、不回退

帳本已在正式機執行，首日報告仍為`/var/lib/jcv-imap/prediction-ledger/daily/5ef1dfa1a48979cf2fd7b265c1a2215bad46503d3ee5e6b157b118f9e81584f0.json`；本人不用動手。核對後同意Assistant的處置：維持07ae、不回退，帳本採用重試失敗交P4另案查。這是接受部署並保留功能限制，不是帳本收件全通或地圖恢復。

完整唯讀原件`.tmp/ops11-ledger-impact-receipts/20261117T082936Z-fbe5ae09`，SSH0／status READ_ONLY_LEDGER_IMPACT／sectionErrors空／productionChanged=false。worker核stdout/stderr與保存probe等本機REMOTE、host/project／current07ae／manifestd95c。stdout SHA 0d3de94080bba796c069a3562edc69e92eb0fe1357dd7b77ea7fecb6c3b97c42，transport SHA b9963532cfe9ac68365a991bd5cb73786525cdd2da629458ce001921dfa46fdf；獨立核對`.tmp/ops11-impact-independent-readback.json`，SHA **2bee55e258312b491260b995db8f6b6386b8d36a9b736870ed759de668933975**。

- 15:10／15:40／16:10三份不可變start/finish與唯一journal Invocation皆確認STOP／G-DATA-03／critical-early、stopDetail.code=C11，退出碼2、FinMind0。更早11/14 10:00、11/16 15:10／20:00／22:40四個時段的不可變收據也都STOP G-DATA-03；歷史Invocation未重讀者明列UNPROVEN，退出碼另沿先前原生收據，不補造數字。
- site/status.json仍照常寫stopped／G-DATA-03，mtime台北16:10:37.046014，SHA a5bb275d169607f31e8df9510af4247bf05109a024067783981d5cdfc90d0d5c。current仍releases/20261030-2000-df56be70，symlink mtime台北10/30 20:01:35.526852；release marketTradeDate=2026-10-30、SHA 429b7f4958b2888b721b5e85bc5503650fa1aa56e3a944b8c49ce65d95133f5b。所以所查場次仍是原有C11停止，沒有看到新增發布阻斷，也沒有恢復地圖更新；不能擴稱所有未來回歸均排除。
- 11/17三份日報均包含ledger_failed／stage=adoption-retry／outboxKey=`09bdde42227931eefdc706311d49099fe1333ee94fc003c22ed58229c1b2ab76`，另有missing_snapshot、early_only、pipeline_stopped(G-DATA-03)、unregistered_claims。這個採用收件重試未完成是帳本側額外問題，不能當單純STOP的預期狀態或預測樣本已註冊。
- 原始pending為`/var/lib/jcv-imap/runs/ledger-adoptions/09bdde42227931eefdc706311d49099fe1333ee94fc003c22ed58229c1b2ab76.json`，內容SHA e044b42e7721c8773a0a5764993c3ef78d7f7815d916ecd30c4407014fdc2382、307825 bytes、owner998:998／0600；父目錄0750與publisher UMask0027相符。檔名是採用outbox key，不是內容SHA，nameMatchesSha=false符合producer封裝，不能據此判毀損。adoption-intent／outbox-completed皆未建立，failure目錄與runs/ledger-failures無事件，ledger-module-failure.json不存在；沒有截斷。
- 原始exception被capture/retry的catch省略，現有事件只證重試失敗，不能從中斷定是程式、輸入或設定哪一項根因。P4須用釘住3b0a86d及非秘密pending原件離線重現；本任務不臨場改正式程式或重放採用。收件重試問題與原有C11分開交辦。

不回退的理由：主流程不可變report與site停止狀態仍維持原有C11行為，旁路未改變所查三次發布結果，沒有新外部呼叫；現有事件完整保留且失敗可追，回退不會補C11或修採用資料。若後續出現新發布例外、event/hash損壞或資源風險，仍用本次03:14 point按既有runbook回退；目前未執行回退。

P4說明已準備於`.tmp/ops11-p4-handoff.md`，proof的Not proven列完整outboxKey與採用重試未修、根因未定、樣本0。接續取回既有全部匯出batch走P4普通PR與合併後GitHub SHA讀回；不能把四批中的空批次或本機提交當備份成功。整案PR／秘密掃描、proof手機桌面preview與最終提交review紀錄後才ready。

## 2026-11-17：三次自然主流程已確認C11 STOP，事件／site補讀修正

正式帳本當日日報仍ledger_failed；三次自然主流程的不可變收據已確認是C11／G-DATA-03資料STOP，不是僅憑exit2推測。本人不用操作；事件與site區段因維運probe漏import而未讀齊，先修唯讀reader並重跑，不改正式服務或資料。

原件`.tmp/ops11-ledger-impact-receipts/20261117T082338Z-4a450800`，SSH0／productionChanged=false；status=READ_ONLY_LEDGER_IMPACT_PARTIAL，sectionErrors的ledgerEvents與site皆NameError。worker核stdout/stderr SHA；stdout SHA a73eb3f02fba5b645f2eafe727a516196de6bcf784171c94ea74602cc248ff59，transport SHA ad42c4160154dd08e951b730a5773bfd331686f4929131a392a7e2ca523381e2。

| 不可變startedAt（UTC） | attemptId | journal InvocationID | finish SHA256 |
| --- | --- | --- | --- |
| 2026-11-17T07:10:01.478Z | 5294953b-4ac0-4ce9-b50e-ad4032ca1f03 | 18e9bc8cbe0f49f781b4f77b07a0716c | bd393944113bc217054380f38e797368ebbb363c7be0247c620134ffbe4adeb1 |
| 2026-11-17T07:40:01.254Z | 3e7c0bb5-6a22-4372-8abc-4ca9fa9773b3 | 34d5db6be16b4d69a33a7cd9b9a894da | 00edea4c0382542b8f6b40a5c918d91d25a46cc155ffb370ca713821a978bce6 |
| 2026-11-17T08:10:01.466Z | 477c8d2c-b9d7-4b70-8856-cde57adae4af | 6c9481e47d6a486bb735c892962669f0 | 16bb7ea188a25d916e181ce90559ab7291bdd86c11f23c790abbfdd2bfc88a7b |

三筆均STOP／G-DATA-03／critical-early、stopDetail gate=G-DATA-03／code=C11、cacheComplete=false／finmindCalls0；journal時間相關退出碼皆2。15:10 finish於07:10:55.318Z，start SHA 8fc0a1dcadddaf5c6c912d1eb865533cebe0dfd2c30d48561572fd04db8e6812。這已支持「資料C11仍擋主流程」，與11/16已保存G-DATA-03/full及部署前exit2一致；更早不可變attempt另由新probe定點回讀，不能把舊latest冒稱immutable證據。

來源daily.mjs在receipt非LOCAL_PUBLISHED時只加pipeline_stopped，通常無其他失敗時為interrupted；ledger_failed另由failure／module-failure／adoption-retry等issues決定。因此不能把新ledger_failed一概說成STOP時的正常狀態，也不能從重複日報推出每次有新throw。具體失敗事件、site是否照常更新及維持／回退建議仍待原件。

NameError已用本機真lstat重現，缺的是ZoneInfo；新probe補import。前五項合成檢查未執行meta，這次補真metadata時區、ledgerEvents與module-failure、site symlink/status/release、舊attempt時間窗等，共十項通過，無Node或正式執行。原件.tmp/ops11-impact-probe-local-checks.json，SHA 0b59ad3faa7d7614d2574c6cc6395e14c55ec6b4b5846f2ea682a66a4808c730；probe檔SHA 38a14bd6d2e201fba1d905276308e9e7aff6ca91ea73751199195889c7f95b91，REMOTE SHA 6e79531a39917656cf02cbda8e3d2084ae8a9861aa6ce4a413f9da862f823edc。保留這些為本機回歸，不當正式site驗收。

固定重跑入口不變：python3 -B .tmp/ops11-diagnose-ledger-impact.py（本任務cwd，正式零寫入）。另補11/14 10:00、11/16 15:10／20:00／22:40四個部署前時段的不可變start/finish；歷史未讀journal處明列Invocation未綁定，不造舊native退出碼。現場只寫本機.tmp/ops11-ledger-impact-receipts／shared lock，未回退、不rebuild，部署controller2772未變。待sectionErrors空後再交根因及處置建議，未ready。

## 2026-11-17：帳本當日ledger_failed唯讀診斷中，發布影響尚待原件

帳本仍安裝於07ae，03:19首日報告可讀；本人不用操作。16:11新讀回出現三份11/17 ledger_failed日報，現階段未取得15:10不可變attempt／reasonCode，不能寫成主流程驗收通過，也不能只憑日報狀態認定地圖被帳本擋住。Assistant要求正式零寫入診斷；未回退、未重建或改正式設定。

- 原件.tmp/ops11-deployed-ledger-receipts/20261117T081138Z-02d7c0db，SSH0／productionChanged=false，stdout SHA 126ff2e8c0dbaf8384fd194a8890a4c590f48ef2b54ad8899b19a7755b958159。worker核stdout/stderr SHA。current07ae／manifestd95c相符，ownServicesIdle=true，.writer不存在。
- 最新native Invocation=6c9481e47d6a486bb735c892962669f0，是16:10開始、16:10:37結束，exit2／Result=exit-code；故reader正確標EXPECTED_SLOT_NOT_LATEST，沒有冒充15:10收據。15:10／15:40／16:10日報generatedAt分別07:10:55.322Z、07:40:13.008Z、08:10:37.058Z，皆ledger_failed、independentSamples0、externalCalls各0。四批包含原兩批加03:30:46／03:53:38兩個0事件批，不能只保留舊兩批清單。
- 已核07ae對應manifest中的run-live.mjs、daily.mjs、store.mjs內容SHA。run-live.mjs:104–124先取主流程report、寫finish，再呼叫ledgerSidecar，ledger失敗有捕捉，最後回傳原report；:247在旁路前寫site stopped與latest，:257對STOP設exit2。這是來源路徑證據，不是這三次實際reasonCode已確認。
- daily.mjs:167–175會把同日failure／ledger-module-failure及adoption-retry問題列入issues，:200因此產生ledger_failed；所以三份日報不等於三次新throw。:212–228的catch又會刻意只存通用ledger_failed、不存原始exception，若正式原件只有通用碼，根因要明列未知，不能猜修。觀察到independentSamples0較符合正常彙總報告的形狀，但仍需issues與failure原件確認。
- codebase-memory coverage顯示本候選QA路徑outside_project／unavailable，已改讀上列釘住來源，沒有依舊圖推論完整性。使用engineering:incident-response的唯讀triage界線，只記目前影響與證據，不開其他代理或對外發訊。

新唯讀`.tmp/ops11-diagnose-ledger-impact.py`直接讀07:00–09:00 UTC的publisher journal摘要、逐一配不可變start／finish（含15:10），不再依賴latest unit等於15:10；回傳每筆reasonCode／scope、journal Invocation與相關exit。也讀daily issues、failure／module-failure、adoption pending摘要與hash、site/current及status/release摘要，隱藏judgmentBytes與自由文字；不呼叫Node或市場API、不更動正式。

五項本機合成檢查通過：失敗碼保留但私人input bytes不輸出、journal退出碼／gate摘要、歷史15:10不依賴latest、缺journal明列UNPROVEN、start/finish不符拒絕。原件.tmp/ops11-impact-probe-local-checks.json，檔SHA da86b63cca984a44b52f356571c66ddc6e0492c9a5098f4e515bafab35534260／REMOTE SHA b5f61986a2f9d798bdd59cecf383c659c35ae2d583decfa508e2b55df5ef31ad；這些不是正式診斷結果。下一步先由Assistant外層跑新probe，收到原件再回答資料STOP或新例外、地圖影響及維持／回退建議，尚未替這些問題下結論。

## 2026-11-17：15:10後唯讀reader失敗已重現並修正，正式結果待重跑

帳本已於03:19在正式機執行，首日報告位置仍見下方03:25收據；本人不用操作。Assistant於16:01執行後續唯讀reader時遇report_status_unknown，這是維運reader白名單中止讀回，不是已讀到publisher失敗。15:10的新Invocation／reasonCode仍未取得，不能宣告主流程驗收完成。

- 真失敗原件`.tmp/ops11-deployed-ledger-receipts/20261117T080123Z-61219178`；SSH2、productionChanged=false、shared-context PASS revision139。stdout SHA b86fa4d86e61622a9aedc05dc0f173896eaf1c93ba16d7d964fe496f118077b7，transport SHA bf3eaa20c052c205d5ae9ef60fb873ce58ec4eb10a6426ebd4cbf9e92b8bbea3；worker已回核。錯誤在讀daily.reportStatus時發生，沒有正式寫入或rebuild。
- 只修改本任務.tmp/ops11-read-deployed-ledger.py：未知reportStatus保留原值、reportStatusKnown=false、successInferredFromStatus=false，不再以狀態白名單中止；既有檔案hash／路徑／權限檢查仍保留。各診斷區段獨立，某區失敗列sectionErrors與INCOMPLETE，不隱藏其他結果或當作完整驗收通過。
- 新publisher區先讀jcv-imap.service InvocationID、ExecMainStatus、Result、PID及開始／結束，核current=07ae及manifest=d95c，鎖定2026-11-17 15:10台北這次；按原生執行時間窗找唯一不可變finish並比對start／attemptId，回SHA、reasonCode、scope與有限stopDetail。不是用會被watchdog覆蓋的site status代替。若還在跑、換時段或程式不符，照實標pending／mismatch，不推定成功。
- 八項本機合成回歸：同一未知狀態before失敗／after保留、區段隔離、正確Invocation時間窗與收據配對、running pending、錯program、錯slot、錯start/finish。原件`.tmp/ops11-readonly-reader-fix-checks.json`，SHA 985595fa99e691f2f638675dde90faa1892a8ac02e7c83cb00661e78ad7dcdd3；synthetic檔案與ownership stub，不是正式15:10證據，未跑Node或正式指令。
- 新reader檔SHA 68cb3bd96bfd6145be75adbc4e06022c892169d7dcdab12dc3d41b9ca8771141，REMOTE SHA 9847b13991af249fe593dfb1799faf802d61bc989fa7eb4930b113463890652b；不改受審controller、unit、清單2772、候選07ae或正式資料。收據三文件先前已提交c729a6f，這段診斷追加待接續提交，不冒稱先前提交已包含本段。

外層重跑固定指令（本任務cwd；只寫開發機.tmp/ops11-deployed-ledger-receipts與shared-check鎖，正式零寫入）：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-read-deployed-ledger.py
```

預期取得publisher.status=PUBLISHER_IMMUTABLE_ATTEMPT_READ及新的nativeUnit／attempt資料，並保留全部daily及batch清冊。若sectionErrors非空或publisher仍pending/mismatch，仍屬未完整讀回，不以rc0放行。實際reasonCode／scope、是否出現ledger_failed／新unknown狀態都待真原件，不預填、不修正式服務。後續P4普通PR／GitHub備份、proof／整案PR／ready依原runbook，尚未完成。

## 2026-11-17 03:25 Asia/Taipei：全部兩批事件清冊已讀回核對

帳本已在正式機執行，首日手動報告為`/var/lib/jcv-imap/prediction-ledger/daily/5ef1dfa1a48979cf2fd7b265c1a2215bad46503d3ee5e6b157b118f9e81584f0.json`。本人不用動手；補跑批次與手動批次的完整manifest／receipt／事件SHA已齊，接著提交本收據與r10文字修正，等15:10自然主publisher。報告仍interrupted／樣本0，GitHub備份尚未完成。

Assistant在本任務開發機cwd外層唯讀執行：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-read-deployed-ledger.py
```

原件`.tmp/ops11-deployed-ledger-receipts/20261116T192531Z-e7a1de99`，SSH0／stderr空／productionChanged=false；shared-context PASS revision139，host/project/id與07ae current均相符。worker核stdout/stderr與probe SHA，保存probe等本機固定REMOTE。transport SHA e7e1ee88c4cdf6e754f2990d4ec78c87992519fb377c2d698bd86ac21fad0ba5；stdout SHA ef5280eb9f20c9945dca2a40457b828feb1b52e1440e3727738d458e7ee55adf；probe SHA 996f49d3048471ed35775e3871f12dd1d79e1d6e3d264fadfe605b5c07e5c2f6。獨立核對`.tmp/ops11-batches-independent-readback.json`，SHA **8a6870ddac1541ffa96e415e2aa0fab15f3b0658c59ff659eeb04abc98981233**。

| 正式ledger-exports下批次 | manifest SHA256 | receipt SHA256 | export InvocationID |
| --- | --- | --- | --- |
| batch-20261117T031546+0800-c485d70c | 660825919968e0836046e13fc41785b4ba90094833ca3dcbd47de94161cbc6fc | 9234b0fc63f16e5f15ee9205cadbc7188083c9fecb9d8d884786a626c4740655 | 6a50b2045e024026b8681f2063550c60 |
| batch-20261117T031804+0800-325a3ac4 | 4e4b2fbc17e2c155e49d812d9783dbfbe54de0f6b031aaa074e146e918df1fc0 | efb84741760cfa5579aeac3ff5a747c07ec16c2785c30802f657379dcc61df54 | 14ea63e14e04439ba9c8c3f79880d068 |

兩批各1事件／1154 bytes，共2事件／2308 bytes；第一批為Persistent補跑，事件daily/6fad9d22bd52e4d5f54accf361df023c7599f3687af8d388a7cfd16ae340e6b5.json；第二批為手動驗收，事件daily/5ef1dfa1a48979cf2fd7b265c1a2215bad46503d3ee5e6b157b118f9e81584f0.json。原生probe逐事件核實內容SHA／bytes、manifest與receipt吻合；worker比對兩份報告與兩批清冊一對一、批次集合等於03:19權限清冊，沒有漏補跑那批。批次根owner998:998／0700，事件998:998／0600。

兩報告皆asOfDate=2026-11-16、reportStatus=interrupted、independentSamples=0、externalCalls三類各0；native服務皆success／exit0且PID0，最新ledger Invocation=ee14e87d31b84005aa1137010d5db83c，export Invocation=14ea63e14e04439ba9c8c3f79880d068。這補齊下方03:19節「首批SHA待讀」的歷史停點，不把沒有樣本寫成預測成效通過。

P4收全部兩批走普通PR，兩receipt的backupSuccessful均false；githubBackupSuccessful仍false。15:10新自然Invocation／07ae不可變收據、GitHub讀回、整案PR／秘密掃描、proof／preview與最終提交review紀錄尚待完成，未ready。此次只補三份文件；控制2772二十來源與project script不變，不重跑Node或正式變更。

## 2026-11-17 03:14–03:19 Asia/Taipei：正式帳本已執行，七份操作收據核對通過

帳本已在正式機執行，首日報告為`/var/lib/jcv-imap/prediction-ledger/daily/5ef1dfa1a48979cf2fd7b265c1a2215bad46503d3ee5e6b157b118f9e81584f0.json`。本人不用動手；接續只需補查全部匯出批次的完整SHA及等待15:10自然主publisher。reportStatus=interrupted、independentSamples=0，這證明帳本入口與日報產出，不代表預測成效通過。githubBackupSuccessful仍false。

Assistant在開發機外層執行03:14–03:19的核准步驟，判斷此空檔符合避watchdog／主流程與15:00前的限制，將建議09:14提前；沒有改排程。候選07ae、控制2772、C09回退52d0及部署日11/17均未變，JC-60未併入。本worker先保存轉述草稿，再逐份回核下列原件，沒有從worker連正式機。

### 原件、SHA與執行順序

原件共同根`.tmp/ops11-ledger-operation-receipts/`。七份transport均REMOTE_RESULT_RECORDED／SSH0／stderr空、shared-context PASS、control2772；worker核十四份輸出hash、每動作來源SHA與凍結清單一致。backup→stage→activate→daily三次pending→完成，均同point與11/17日期。

| 動作／原件目錄 | stdout.status | stdout SHA256 |
| --- | --- | --- |
| backup／20261116T191432Z-2856384b | RESTORE_POINT_SAVED_RUNTIME_UNCHANGED | 9fd7b03addebb3fb3acd38f998dbeac41274c1e59053492a10b9f811d5daac50 |
| stage／20261116T191513Z-cf921d77 | STAGED_PINNED_NOT_ACTIVATED | 2eeb427b250e419699beaf7583d6c31ac7eec27092f46db34ad23d10520b5d2f |
| activate／20261116T191541Z-97e3e2f0 | INSTALLED_ACCEPTANCE_PENDING | 163594666077b35e0cffcf6fd912a23e7979b3be9f102de8428716fc83643c48 |
| daily／20261116T191605Z-a915b3d6 | NATIVE_SERVICE_PENDING | ba1dba23a498e36706bc973e05ce68ece09ab33384662f2ea88fb1fa5e08681e |
| daily／20261116T191709Z-5dc5a693 | NATIVE_SERVICE_PENDING | 1278f86360378b2223950171ea4789c240023c69a768635a58159b857b176677 |
| daily／20261116T191802Z-28d6a21d | NATIVE_SERVICE_PENDING | 428ef0057747655640a9bc2f16d4564f3a8981799c3de24db7710078e10744b3 |
| daily／20261116T191854Z-7e077dd7 | DAILY_AND_EXPORT_EXECUTED | fb26e477cd5badb78cdb5ba1f7ddeaca3641158aff63db6e95151a3c8d526681 |

獨立核對原件`.tmp/ops11-deployed-independent-readback.json`，SHA **102d1ec5856022d6353ebd163a328732b345139f98b7768cdcc5ffc2e6e29569**；內含各transport SHA、完整報告／匯出摘要與stamp實讀。本次核對只讀開發機已保存收據，不重跑Node、正式部署或手動publisher。

- 02:57唯讀原件`.tmp/ops11-ledger-timer-state-receipts/20261116T185713Z-b1a3d857`：host/project/id符合jcv-dev／jcv-dev-joyce-20260605／6713727124463636319，主與watchdog RandomizedDelayUSec皆0，ledger服務原先閒置；probe等本機唯讀原件、stdout/stderr SHA相符。兩stamp為root:root／0644／0 bytes，mtime台北11/16 11:56:38（export .052769、ledger .055769），均保留、不clean。
- 新回復點`/opt/jcv-imap/backups/ops11-ledger-20261117T031433+0800-29fda701`，保存C09 manifest34775f08、previousApprovedTarSaved=true、runtimeChanged=false。commands原件`.tmp/ops11-ledger-command-receipts/20261116T191500Z-47e35ad7/commands.json`，SHA faf5945d3b324abdd6526570a113530fc933eaa1c13d19ccdfcbe4d47f156676，真point／2772／07ae相符。這次回退到52d0，不是7ac。
- stage新增20個精確ledger gate paths、tar07ae／manifestd95c相符，current仍52d0。activate切program到07ae，acceptanceFile daily-attempt-2026-11-17-1a980a3883c44082820bfd2e74b07ffd.json；site/current及status SHA與這次point相同，未發布或改route。
- 合併unit與timer已按controller的全部斷言重新核對：User/Group jcv-imap、PrivateNetwork=yes、ProtectSystem=strict、ProtectHome=yes、NoNewPrivileges=yes、UMask0077；相對daily入口、WorkingDirectory=current、30min timeout。00:05／00:15台北排程與原主timer active/enabled；export有限重試與記憶體上限相符。三資料根及子目錄998:998／0700、報告與匯出檔0600。

### 首日報告與實測

報告asOfDate=2026-11-16、generatedAt=2026-11-16T19:16:07.203Z，reportStatus=interrupted、independentSamples=0，externalCalls={ai:0,finmind:0,other:0}。原生驗收核報告內容hash等檔名；worker核結果原件與owner/mode。Persistent補跑ledger／export於19:15:45Z／19:15:46Z成功，手動ledger於19:16:07Z、export於19:18:04Z亦Result=success／ExecMainStatus0。第一次補跑不冒稱手動驗收。

FinMind前後SHA完全相同：calls=0b1c5bf282e6c17ce0b948fe944983c74d84227826dfab6f627658582cf61252；quota=dfc4350ad3eeb6dde971de39df5690202e205e6435979fe888e345e6c337cc59。du真輸出：

```text
10500	/var/lib/jcv-imap/prediction-ledger
32264	/var/lib/jcv-imap/ledger-exports
```

### 全部事件批次（包含補跑）

| 正式目錄 | 已讀回的證據 | 尚待補查 |
| --- | --- | --- |
| /var/lib/jcv-imap/ledger-exports/batch-20261117T031546+0800-c485d70c | Persistent補跑批；0700，事件daily/6fad9d22bd52e4d5f54accf361df023c7599f3687af8d388a7cfd16ae340e6b5.json為0600；manifest/receipt均存在0600 | manifest／receipt完整SHA、eventCount與bytes及Invocation |
| /var/lib/jcv-imap/ledger-exports/batch-20261117T031804+0800-325a3ac4 | 手動批，manifest 4e4b2fbc17e2c155e49d812d9783dbfbe54de0f6b031aaa074e146e918df1fc0；1事件／1154 bytes；Invocation 14ea63e14e04439ba9c8c3f79880d068；事件daily/5ef1dfa1a48979cf2fd7b265c1a2215bad46503d3ee5e6b157b118f9e81584f0.json，owner998:998／0600 | 再與全部批次唯讀清冊一起收回 |

P4要收上述**全部batch-***，不只手動那批；githubBackupSuccessful=false，沒有宣稱GitHub備份完成。補查腳本`.tmp/ops11-read-deployed-ledger.py`已備，重用固定SSH與shared check，只讀manifest／receipt及白名單事件SHA、報告摘要、unit／stamp；正式零寫入，本機寫.tmp/ops11-deployed-ledger-receipts。尚未執行此補查，不填假首批SHA。

### 回退入口與未完成事項

若後續讀回不符，保留收據並依同point執行（只有真的需要撤線時才跑）：

```sh
python3 -B /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops11-ledger-recovery-2772fb42/imap-ledger/outer-operate.py rollback --restore-point /opt/jcv-imap/backups/ops11-ledger-20261117T031433+0800-29fda701 --control-manifest /home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops11-ledger-recovery-2772fb42/ops11-ledger-control-2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815.json --expected-control-sha 2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815
```

先等兩個own service閒置，停timer後二次busy是exit2＋alert，重跑同點先75等完成；不送service stop、不刪.writer或事件。成功須WITHDRAWN_EVENTS_RETAINED、current52d0及原wrapper／unit讀回，不拿「已送出」當回退成功。

待完成：全部batch完整清冊、15:10自然主publisher新Invocation／07ae不可變收據、P4普通PR／GitHub核SHA、整案PR／秘密掃描、proof發布及手機／桌面preview、最終提交review紀錄與ready。兩處r10文字與本次正式收據一併待提交，不把後來文件冒稱49a80ef已審。

## 2026-11-16：第十輪已登錄，兩項文字修正併部署收據

帳本尚未重新部署，首日報告未產生；本人不用操作。Assistant回報49a80ef第十輪0 blocker／0 major／2 minor已登錄，前輪三minor全修；worker已讀報告原件核被審SHA。兩個新minor依Assistant決定只補文件、不另加審查輪，併部署後收據提交，不把後續文件冒稱第十輪已審。

- 報告.tmp/ops11-ledger-review-r10.txt，SHA **a30d97c2ed803c3efc8bf305fb40f1fe01debd2faae7274b9285e56ee227e621**。進場文字已把writer PID0與雙flock移回開頭；動手後只是取消剩餘秒數重查，writer／timer快照斷言仍在。
- 回退文字已分第一次busy的WAIT_WINDOW／75、停timer後第二次busy的STOP_NEEDS_WITHDRAWAL_RECEIPT／2＋alert；後者留原件，重跑同point先75等服務閒置。沒有改controller行為。
- 完整晨間清單[2026-11-17-imap-ledger-redeployment.md](2026-11-17-imap-ledger-redeployment.md)：09:00唯讀stamp，09:14開始新C09後point；安全窗為:14–:26、:44–:56，再用真point列stage／activate／daily／rollback。兩次自然C09判準均過，候選仍07ae、控制2772、回退52d0；JC-60另案。
- 唯讀stamp probe補RandomizedDelayUSec／AccuracyUSec、watchdog.service writer及site/current等lstat；不改服務或檔案。檔案SHA 5165b30824883976e764cdd135c1041e9cfc8f9a3fe625f3555c22e2d06727f7，REMOTE SHA 8bcc1ab6a2ecf70839979223668b99b57865b32e4f4e8f8d1448c50c7a524696。本機AST與八個idle條件通過，僅有systemctl show；尚未在正式執行，不能填明早stamp實值。
- .tmp/ops11-morning-checklist-local-check.json保存本機讀回檢查；二十控制來源、project script與二十ledger gate paths仍綁2772。只補文件與唯讀probe，沒有重跑Node／正式操作，也未重打P4 tar。

## 2026-11-16 22:48 Asia/Taipei：C09自然主流程再次符合P4通過判準

帳本尚未重新部署，首日報告未產生；本人不用操作。Assistant外層唯讀讀回22:40自然主流程，與20:00一致：full／G-DATA-03且有本次財報索引，依P4指定判準為C09已過、停在既有C11缺件；未發布新地圖。正式current仍C09包52d0，帳本候選維持07ae，新point與帳本安裝仍留明早。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-read-c09-run-evidence.py --scheduled-at '2026-11-16T22:40:00+08:00'
```

cwd為本任務工作樹。原件`.tmp/ops11-c09-run-evidence-receipts/20261116T144800Z-9e2e3e8d`，SSH0、stderr空、productionChanged=false；worker重算輸出與probe SHA，probe等於本機固定REMOTE。shared-context外層PASS revision139／bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba；native host/project/id仍jcv-dev／jcv-dev-joyce-20260605／6713727124463636319。

| 原件 | SHA256 |
| --- | --- |
| transport.json | c96660385aa9245c8b11266e02ebcc8cc2ec990432de1a8b22f4dd304c4c3b30 |
| stdout.txt | 68a59146831876dbdc6b0d24807de87a9c41168bb38d96c3e1e2280b33c14c7e |
| probe.py | 47083c5312a9af9fad1da5604ca2d166b13372639ceb805c80749f03ba26b4e0 |
| worker independent-readback | ecdd3eb3a0821302ae2ed953ad2381a72a3dccca5c33998a3760d058b89d341f |

- InvocationID=05ae80af18254028a7fd2c514cc2fef8；service台北22:40:00–22:40:46，ExecMainStatus=2、Result=exit-code、MainPID/ControlPID皆0。attempt=e71dbdec-a611-4547-8215-be6060cc1f36，起迄2026-11-16T14:40:01.458Z–2026-11-16T14:40:46.619Z；finish原件`/var/lib/jcv-imap/runs/attempts/e71dbdec-a611-4547-8215-be6060cc1f36-finish.json`，SHA 0eac8187f468021968116b967cc31f5c85ca0824658f301de409dce0fd529351，start SHA 9ac0da1663198dbcc50bb7b73a5a96e23a78167edea58fcce5a554ff60ee61ac。
- report=STOP／G-DATA-03／full，date與runDate皆2026-11-16、finmindCalls=0、stopDetail缺席。journal19筆、GateError原文0；publishedRelease=null，不能寫成地圖恢復或發布成功。
- 本窗**新增raw檔0、bytes0**；七個新時段索引含三份財報，皆重用既有CAS內容。financialRawDuringAttempt=true指本次fetchedAt綁到可驗財報raw，不能改寫成新增三個財報檔。probe核gzip解壓SHA與長度，worker在本機核收據完整性及fetchedAt落在attempt內。

| 財報來源 | 本次index SHA256 | raw SHA256 | 本次fetchedAt |
| --- | --- | --- | --- |
| official_filings_twse | 0fa974c501db9370fe7c44f57da7b0359f88e0cfeba59fb51ddee39549e00ddd | 9cea1161feed98c5ff9b891cb5d7e1e49f2ccceaa22a5840b20596fef9c2e731 | 2026-11-16T14:40:44.094Z |
| official_filings_tpex | 1927a57e98267ad8ba2d37d8c755404707f3dc20c829ebb6b032b59762534701 | 17c078afa1679f4e290b1fa30671886ff3f19c2846285b1bf6ffbc9cc0332511 | 2026-11-16T14:40:46.509Z |
| official_filings_twse | 987d8bda37671310ed31747e687588f42c099cda226a1c1aa395fcb05cefe892 | f3ca3cfe090e5fbd3e8234d6d9a5e4676b4dfbf264552c391f03b636d444ea1e | 2026-11-16T14:40:44.055Z |

sourceClassificationComplete=true，分類C09_PASSED_C11_STOP_PER_P4。C11缺6781／2327／2883沿用P4既有判讀，本probe未重算逐股coverage。兩次自然場次結果一致，只支持P4指定C09判準，不宣稱排除所有其他缺陷；不修C11、不手動rebuild、不增加FinMind呼叫。獨立核對原件`.tmp/ops11-c09-2240-independent-readback.json`。

本節為49a80ef提交後新增的正式讀回收據；第十輪當前受審範圍仍cf47bd6..49a80ef，不能把之後收據提交冒稱已受同輪審查。控制來源／清單2772與候選07ae未改，明早仍先唯讀stamp及C09後新回復點。

## 2026-11-16 22:32–22:35 Asia/Taipei：第十輪前凍結檢查讀回通過

帳本尚未重新部署，首日報告未產生；本人不用操作。Assistant外層執行新清單2772的完整checks，worker已獨立回核，現在可提交本輪七個路徑並以cf47bd6..新HEAD啟動第十輪唯讀審查。正式productionChanged=false／nativeAcceptance=false，不把開發驗收當正式結果。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-checks.py --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-ledger-control-2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815.json --expected-control-sha 2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815
```

cwd為本任務工作樹。原件`.tmp/ops11-ledger-final-check-receipts/20261116T143207Z-149a9a08`；14步exit0、28份stdout/stderr hash及14份step receipt與summary逐一相符。worker另核目前二十個控制來源、project check script、QA audit、1394個runtime與65個額外fixture及兩個symlink、P4 tar與manifest逐檔bytes、四個unit及drop-in與凍結assets；全相符，讀回未重跑Node或連正式。

| 原件／釘住項目 | SHA256 |
| --- | --- |
| summary.json | c8820d512ced1d0fd8162c91500812f4ad1b7c68fddae1d88524e8c44936e577 |
| independent-readback.json | 96c2571403b19a6a1a4529a80533320d1d5bccca4721c0ffff85dcd7fe9e57b6 |
| 控制清單 | 2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815 |
| 候選tar（未重打） | 07ae0af658019b68c1a71082d4f614be99e1356bc520128795545ace2e00d5d1 |
| manifest／sourceCommit（未變） | d95c8432cb0380ad955f0ae3b3753a7d94099db25cb9dda4adb1ee05821f0917／3b0a86db66401162299c3823e4683941f4f2048e |

- Node v24.13.1；unit verify與00:05／00:15 Asia/Taipei兩calendar皆exit0，unit verify stderr空。
- 六組Node依序1、10、30、10、13、37，共101項pass，fail／skip／cancelled／todo皆0。兩項真CLI入口與一項真包stage續作亦OK；均是開發機隔離測試，不是正式報告。
- project checks十三組依序14、53、10、9、7、4、27、8、5、13、12、21、13，共196項，全OK、0 fail/error/skip；相較前輪191項，增加五項本輪control回歸，非重複計數。
- 秘密策略對照仍39個case／35個不同輸入，source SHA ced6e991d9d19880717db296b0ebf1ef310ddcd28b5458c9af7401ad520de276；不是全Git歷史或正式匯出內容的秘密掃描。
- Assistant轉述JC-60已合併217469d，並明定本案維持07ae、不換包；本人若簽JC-60另案小部署。本次未核JC-60來源，也未把它併入候選或正式設定。

本輪來源在checks後未再改，僅補收據／操作文件及唯讀審查brief。正式新point、ledger報告／du／batch與下一次自然publisher、P4私有repo備份、整案PR／秘密掃描／proof／ready均未完成。明早先讀stamp，審查通過後才依操作單保存C09後新point；原9a檢查保留為歷史，不作本版放行。

## 2026-11-16：第九輪三項minor全修，待第十輪檢查／審查

帳本尚未重新部署，首日報告未產生；本人不用操作。第九輪cf47bd6結果0 blocker／0 major／3 minor，Assistant已登錄並加第十輪，決定三項全修；受審範圍cf47bd6..新HEAD，正式仍C09包52d0。本輪沒有連正式，也沒有清stamp或啟停unit。

- 報告原件`.tmp/ops11-ledger-review-r9.txt`，SHA **5dc87e4ce9abf1f2633fa9c6622cbe9043d92f426c10ec634780dd7a94a533d1**。C09原有三個minor另維持，這次沒有修改五個C09來源或P4 tar。
- m1 before：185秒可進，六秒後179秒被同一180秒門檻誤擋；after：入口改480秒，185秒就不動手，進入後只核writer Invocation／PID及timer LoadState/ActiveState/UnitFileState/絕對Next不變，179秒但排程未變不誤擋。timer改期仍拒。backup亦同一預算，收尾比固定Next。原件`.tmp/ops11-r10-before.json`／`ops11-r10-after.json`是隔離clock重現，不是正式故障注入。
- m2 before：own MainPID=123時仍派disable timer及stop service；after：先等兩服務PID0、非activating/auto-restart／無queued Job，只disable timer，從不派service stop。timer停用時已有排隊服務開始會留收據等待自然完成再重跑，不刪.writer。新增idleOwnServices與serviceStopSent=false讀回；歷史「不殺writer」文字已加更正，不改寫曾執行的舊回退紀錄。
- Persistent=true的stamp若涵蓋錯過00:05/00:15，enable可能立刻補跑ledger與export；保留stamp、不systemctl clean，補跑符合每日結算／備份目的，daily會先等再要新Invocation。新唯讀`.tmp/ops11-read-ledger-timer-stamps.py`只讀stamp型態／大小／UTC與台北mtime及own services PID/Job／.writer，明早新point前由Assistant跑；目前尚無真stamp結果。
- m3 操作單補同point回退後stage --reuse-staged→activate→daily，產生器額外印stageReuse；首次stage與重裝stageReuse擇一，不把五條全跑。保留既有tar、release、事件、舊attempt，跨日要停下重排。
- 本機Python91項全過：control53、stage11（真包續作1）、transport9、export14、CLI綁定／unit4；產生器七個合成正負件、stamp probe八個idle條件與AST通過。原件`.tmp/ops11-review10-local-checks/summary.json`，SHA **dd4b9d65e1323aac9e398a4f661cfc45d95f6c76a5d2c7ef11d03cf817529298**。沒有Node、正式連線或Herdr操作，不能當本輪完整外層PASS。
- 新清單 **2772fb421c88e649e2be8fbadc9a9987fd4aff65f916f352a2a6dbae020dc815**，二十個來源；tar07ae／manifestd95c／source3b0a86d及rollback52d0未變。舊9a只屬cf47前輪已驗版，本輪控制來源有改，必須跑新清單checks再提交審查。13:25–13:29 UTC的101/191 PASS保留歷史，不套到新source；新2772結果由上方22:32節取代本節待檢查停點。

## 2026-11-16 21:25–21:29 Asia/Taipei：帳本最終凍結驗收通過，待提交審查

帳本尚未重新部署，首日報告未產生；本人不用操作。Assistant外層跑完最終凍結檢查，worker已逐份獨立核對，通過後可提交並啟動新一輪Claude唯讀審查。正式機仍C09包52d0，本次productionChanged=false／nativeAcceptance=false，不把開發驗收當成正式報告、匯出或地圖發布。

### 實際檢查指令與SHA

Assistant在開發機、本任務cwd執行：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-checks.py --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-ledger-control-9a239bcb640a8d5a40edc30959f20f53000ad69efd092948baf9df0d32f52539.json --expected-control-sha 9a239bcb640a8d5a40edc30959f20f53000ad69efd092948baf9df0d32f52539
```

原件`.tmp/ops11-ledger-final-check-receipts/20261116T132534Z-6bad68a2`，summary status=CHECK_COMMANDS_EXIT_ZERO_NEEDS_REPORT_READBACK；14步exit0。worker逐份核28個stdout/stderr SHA、14份step receipt與summary一致，另對目前二十個控制來源／scripts/check.py SHA、QA audit、1394個runtime與65個fixture的閉包/hash及兩個symlink、P4 tar bytes與manifest逐檔回核；都相符。生成的unit四檔與drop-in也逐byte等於凍結assets，沒有在這次讀回重跑Node。

| 原件／釘住項目 | SHA256 |
| --- | --- |
| summary.json | 1d0382e3ce52fa15afed984bcab36491523b4e117cd4f670b2d6c80ca375b7cb |
| independent-readback.json | f84402c6bd2d041f4cb79338e39375ddc4e7e3bd9cdd8329451e42e224651cc1 |
| 控制清單 | 9a239bcb640a8d5a40edc30959f20f53000ad69efd092948baf9df0d32f52539 |
| QA audit | 935125bacb7ea1b2b92d5fa42d9c267f47d6fa185612aa4b4d8ab0930a318493 |
| program.tar（21,555,200 bytes） | 07ae0af658019b68c1a71082d4f614be99e1356bc520128795545ace2e00d5d1 |
| program manifest（1394檔） | d95c8432cb0380ad955f0ae3b3753a7d94099db25cb9dda4adb1ee05821f0917 |

sourceCommit仍3b0a86db66401162299c3823e4683941f4f2048e、baseline／rollback仍52d0；檢查後只補本收據／操作文件，二十個來源與project checks script均未再修改。舊b047不再作新檢查／部署交接清單。

### 逐組結果

- Node版本v24.13.1；systemd-analyze verify exit0、stderr空。00:05與00:15 Asia/Taipei兩個calendar均exit0，開發機當刻next分別11/17 00:05／00:15；這不是明早安裝後正式timer的下次觸發時間，正式仍要另讀。
- SECRET_POLICY_PARITY_PASS：39個case／35個不同輸入，P4來源SHA ced6e991d9d19880717db296b0ebf1ef310ddcd28b5458c9af7401ad520de276。這證秘密拒絕策略對照，不等於已掃描所有Git歷史或正式備份內容。
- 真合併unit的current相對入口與JC58後current絕對入口兩項皆OK；兩者都實際產生報告，合併unit案例另核前一日、hash、0600及externalCalls各0。真C09／帳本兩包stage在寫allowlist中斷後續作一項OK，tar與manifest inode保留；這是開發機隔離資料，不是正式故障注入。

| Node測試組 | tests／pass | fail／skipped／cancelled |
| --- | --- | --- |
| is-main-module | 1 | 0／0／0 |
| c09-original-fixtures | 10 | 0／0／0 |
| ledger | 30 | 0／0／0 |
| activation | 10 | 0／0／0 |
| projection | 13 | 0／0／0 |
| intake | 37 | 0／0／0 |

六組合計101項，todo亦全0；四個ledger相關組為30＋10＋13＋37，不能再套舊4330349的53項當這次總數。C09原件十項在最終帳本runtime上跑過，確認保留已核准C09接線／回歸。

- `python3 -B scripts/check.py`顯示jcv-ops checks PASS；十三組依序14、48、10、9、7、4、27、8、5、13、12、21、13，共191項，全部OK、0 fail/error/skip。根目錄.tmp初始化修正已包含在本次SHA內，乾淨checkout首組before14errors→after14OK另保留原件，不拿它替代本次191項。
- 剩餘正式驗收：新C09後point、帳本stage／activate／daily／真報告與du／新batch、下一次自然publisher、P4私有repo一般PR與GitHub讀回、秘密掃描與整案PR／proof／ready。今晚22:40場次仍由Assistant22:48讀，不重新建立任務。

交接單`.tmp/ops11-ledger-redeploy-final-handoff.md`中的13路徑提交與review命令現在可執行；先記這次新commit再審，不把e382972或C09第八輪當本次ledger已審。新point第一條仍留明早11/17 09:07後與審查通過才跑；不知道真point之前不印假完整stage命令。

## 2026-11-16：審查前修正乾淨checkout的測試入口

帳本尚未重新部署，首日報告未產生；本人不用操作，Assistant依更新控制清單跑外層檢查與審查，明早部署步驟仍未執行。20:00 C09原生判準已通過，正式仍52d0。

- 只改scripts/check.py的測試暫存初始化：建立本checkout.tmp／0700，不修改既有目錄mode；若.tmp是symlink則拒絕。沒有更動二十個部署控制來源、QA runtime、fixture或P4 tar。
- 同一乾淨fixture先後執行真test_export.py首組：before exit1、十四個FileNotFoundError；after exit0、十四項OK。檢查程式在首組後明確停止，沒有把其他project／Node測試當作已跑。before/after原件`.tmp/ops11-clean-checkout-before.json`與`ops11-clean-checkout-after.json`，重現入口`.tmp/ops11-repro-clean-checkout.py`；這是本機CI啟動負件／正件，不是正式帳本證據。
- 原b047清單的projectChecksSha256已過期；新清單 **9a239bcb640a8d5a40edc30959f20f53000ad69efd092948baf9df0d32f52539** 位於`.tmp/ops11-ledger-control-9a239bcb640a8d5a40edc30959f20f53000ad69efd092948baf9df0d32f52539.json`。兩清單的二十個files與qaAuditSha256逐一相同，唯一metadata差異是projectChecksSha256；不要把新清單說成重打program封包。
- 最新完整checks、明早backup、commit與互動reviewer指令均已換成9a239bcb，見`.tmp/ops11-ledger-redeploy-final-handoff.md`；審查brief`.tmp/ops11-ledger-redeploy-review-brief.md`。若舊b047檢查曾啟動，checker會以project_checks_drift拒絕，保留收據；本節仍未取得完整PASS原件，不以十四項bootstrap代替191項project或Node。

## 2026-11-16 20:08 Asia/Taipei：C09符合P4通過判準，恢復帳本重部署準備

帳本尚未重新部署，首日報告未產生；本人不用操作。20:00自然主流程已到財報階段，依P4指定判準為C09已過、停在既有C11三股缺件。Assistant已確認C09穩定，可準備11/17上午帳本部署；正式仍C09包52d0，未執行帳本新回復點、stage、activate或daily。22:40場次仍由Assistant在22:48讀回，不重複排程。

### 指令與原件

Assistant在開發機本任務cwd執行：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-read-c09-run-evidence.py --scheduled-at '2026-11-16T20:00:00+08:00'
```

原件`.tmp/ops11-c09-run-evidence-receipts/20261116T120800Z-d7b3d6a5`，SSH0、stderr空；shared-context PASS revision139／bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba；native host/project/id仍為核准jcv-dev／jcv-dev-joyce-20260605／6713727124463636319。worker重算：

| 原件 | SHA256 |
| --- | --- |
| transport.json | ab416c56ee9ec0fb474e9a11fac59e6b4a3b21ccbeb078b8c386e8c064db3476 |
| stdout.txt | c45ca6fd4f6b59d191262e55da12504582aeb575dc9bd6d6ad775e5efc362571 |
| probe.py（等本機REMOTE） | 47083c5312a9af9fad1da5604ca2d166b13372639ceb805c80749f03ba26b4e0 |

### 自然主流程與財報保存證據

- InvocationID=b1a3664b3b024d23b026f6b7a2e2de92，service台北20:00:00–20:00:55，ExecMainStatus=2、Result=exit-code、PID均0。program仍/opt/jcv-imap/releases/52d0d66271f1abc453d31593c5f7df2980ac385cbb72f0ae5eea116c9c9f0ec7。
- 不可變finish：`/var/lib/jcv-imap/runs/attempts/35257553-f862-47e6-be3f-26a1b35e0857-finish.json`，SHA **9d220ab563afde629fd3b87145fe018171d29af6fd790ff4ff531f6a0a68295b**，start SHA **cfdc715b0679f9df2c54fabcd537b486c88e2350a084bc8591139dce7b6e4550**；attemptId=35257553-f862-47e6-be3f-26a1b35e0857，起迄12:00:01.412Z–12:00:54.982Z。report=STOP／G-DATA-03／full、runDate與date皆2026-11-16、historicalReplay=false、cacheComplete=false、finmindCalls=0、stopDetail缺席。這是正常資料閘門STOP，未寫地圖發布成功。
- 該窗新增raw兩檔為TPEx收盤及profile，合計563,231壓縮bytes；TPEx收盤raw SHA c0872325e33d042609aa50f3ecbf74bf57b9641e2630d96b3c65643a38f2bdb0／382,402 bytes，profile SHA de9f92e42f3979b276a3a1688506d531c556d422463e92f42dd4fb3eb9fefdea／180,829 bytes。時段indices共七份，含先前TWSE資料及三份財報；財報三份是**既有CAS內容、這次新索引**，不能誤寫成新增三個財報raw檔。

| 財報來源 | 本次index SHA256 | raw SHA256 | 本次fetchedAt |
| --- | --- | --- | --- |
| official_filings_tpex | 83a1fe1161ad4817600e68b8b3a350ea0c5c714d971d90e30ada8146fce76e97 | 17c078afa1679f4e290b1fa30671886ff3f19c2846285b1bf6ffbc9cc0332511 | 2026-11-16T12:00:54.926Z |
| official_filings_twse | 84fc05a37562a1f6a563c0894acc7e00a647cdaf3cf35c265ceb34b3543dd2bf | f3ca3cfe090e5fbd3e8234d6d9a5e4676b4dfbf264552c391f03b636d444ea1e | 2026-11-16T12:00:54.724Z |
| official_filings_twse | e7e6b9bcb726c66d6766b0f8b98dcdfad3b2865fc8580388fa410880cc06e318 | 9cea1161feed98c5ff9b891cb5d7e1e49f2ccceaa22a5840b20596fef9c2e731 | 2026-11-16T12:00:54.764Z |

- 三份財報raw均由probe核gzip解壓內容SHA及長度，financialRawDuringAttempt=true、sourceClassificationComplete=true；依P4指定「full＋G-DATA-03＋有t187ap06財報」規則，分類C09_PASSED_C11_STOP_PER_P4。C11的6781／2327／2883缺件名單沿用P4／Assistant判讀，本probe未重新計算逐股coverage；不是把限定包不存在的stopDetail補造出來，也不擴成所有潛在缺陷都排除。
- journal19筆、GateError原文0；publishedRelease=null。原有site可能仍stale，這不否定本次C09判準，也不證明地圖已更新。獨立核對`.tmp/ops11-c09-2000-independent-readback.json`。

### 接續與停止邊界

最新Assistant裁示已解除「只准觀察、不可準備」停點：可備明早11/17 09:07後空檔、先完成凍結checks／獨立review，再保存C09上線後**新point**。基底與回退固定52d0，帳本tar固定07ae0af6／source3b0a86d，控制SHA仍b047d858a56bfde0822d723b7472c98eda5a6e85afb5124000659f6024e10b4d。先前C09安裝前point回7ac，仍不可誤用。新point未執行前沒有可填的真路徑；不執行舊包，不手動publisher/rebuild，不修C11，不動其他OPS監看。

目前`.tmp/ops11-ledger-final-check-receipts/`尚不存在：完整Node／project checks沒有新結果，不能沿用舊source PASS；需Assistant外層跑既有凍結命令、worker核輸出後再提交／新審查。帳本正式報告、du、匯出、下一次自然主流程與P4 GitHub備份仍未驗收，沒有ready。

## 2026-11-16 19:05 Asia/Taipei：18:30 raw來源補讀完成，仍等官方端點

帳本尚未重新部署，首日報告未產生；本人不用操作。18:30仍為G-CAL-01／full，依P4規則WAIT_OFFICIAL_ENDPOINTS_PER_P4，不能當成C09已過。Assistant已安排20:08及22:48讀各場自然執行；exit75則每兩分鐘重讀。這是Assistant回報的外層安排，本worker沒有另建排程，也未把兩場尚未回傳的結果填成成功。

### 指令與真收據

Assistant在開發機本任務cwd執行；transport.requestedInvocationID=null，原生先核最新unit確屬18:30場次，再固定Invocation413e1b5c9c7642559d89ed5fd08f4786：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-read-c09-run-evidence.py --scheduled-at '2026-11-16T18:30:00+08:00'
```

原件`.tmp/ops11-c09-run-evidence-receipts/20261116T110526Z-d63c6a99`；SSH0、stderr空，shared-context PASS revision139／bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba。native metadata為jcv-dev／jcv-dev-joyce-20260605／6713727124463636319，program仍C09包52d0。worker獨立核：

| 原件 | SHA256 |
| --- | --- |
| transport.json | 260e227e9707c3b36d749533797a32b201fffa56c96e05ce67436c8ef6675bfe |
| stdout.txt | 98b43b285ba545e075f01d0c26e42d209c86a5f6787752a117d110246002e349 |
| probe.py（亦等本機腳本REMOTE） | 47083c5312a9af9fad1da5604ca2d166b13372639ceb805c80749f03ba26b4e0 |

### 本次讀回

- 同一不可變finish SHA **fa50f81fc9e7442d919ce59d53a446fe2a8f90b03fc6ee285aa4bef81e6fad1b**，attemptId仍eb46f703-30d7-4c36-8f15-064c7e76bb4b，起迄10:30:01.454Z–10:30:39.925Z；start SHA仍2a6f9e5fc5e28c31e4ec3c03d42a5634ba66a5aebd0449d62b6d2d4084c2a2f7。report仍STOP／G-CAL-01／full／finmindCalls0、stopDetail缺席；沒有產生新的主流程attempt。
- journal依`-u jcv-imap.service _SYSTEMD_INVOCATION_ID=413e1b5c9c7642559d89ed5fd08f4786`讀19筆，gateErrorEntries=0，固定訊息分類皆空；有讀到G-CAL-01 gate碼。這只表示本次讀回沒有GateError原文，不能說程式從未拋GateError。StandardOutput=journal、StandardError=inherit。
- attempt時間窗新增raw兩檔，壓縮檔總大小**311,233 bytes**（下表兩檔合計）；兩份時段index各自連回同一raw SHA與compressed SHA，gzip解開後的bytes／hash亦由原生probe核對。只有TWSE官方收盤與profile保存證據，未見該窗TPEx或t187ap06財報保存證據；不能以缺少保存檔推論完全沒有嘗試那些HTTP請求。

| 來源類別 | 壓縮bytes | raw解壓SHA256 | 壓縮檔SHA256 |
| --- | --- | --- | --- |
| official_profile_twse | 240275 | 1a7214fd00ca87f9cba361be4329357e5219bea568010df8dd25241e4f94487d | 27bf2dc4c49441c2d9a99339b76607593720916d2847c227d66c65d152c85e45 |
| official_close_twse | 70958 | d56d8c8a6575cc54294ee6d1015feee62229ccb99d012df68f6ab7f9fe26e5b9 | d25c049ae3e6bca4951adeab8c437fbbdc67d1b1039fdd6ed10a2a28dbc063ad |

- TWSE收盤index SHA 17b34beb9233c3e3758e6dfef81888f4822870e660aa6373488c30a803b54d86、fetchedAt=10:30:04.725Z；profile index SHA 50f1f4eb68a94ff17bdc2016b817509f5962593c3dcec6d2ed25eb3190337fe0、fetchedAt=10:30:04.854Z。兩檔raw的mtime分別10:30:04.747566Z及10:30:04.888568Z，均在attempt內。
- financialRawDuringAttempt=false、financialRawHashes空、sourceClassificationComplete=true；後者只表示觀測到的兩檔及兩份index都能分類，不表示所有端點都成功。依P4規則仍WAIT_OFFICIAL_ENDPOINTS_PER_P4；publishedRelease=null，不宣稱C09全過、C11缺三股已定位或地圖恢復。
- 獨立讀回`.tmp/ops11-c09-1830-run-evidence-independent-readback.json`。本次probe正式零寫入，只在開發機保存收據；帳本新回復點與重部署繼續暫緩，20:00／22:40結果待回傳。離線帳本控制SHA b047d858a56bfde0822d723b7472c98eda5a6e85afb5124000659f6024e10b4d未變，不以文件增補重跑Node或主流程。

## 2026-11-16 18:52 Asia/Taipei：不可變收據為G-CAL-01，帳本重部署暫緩

帳本尚未重新部署，首日報告未產生；本人不用操作。Assistant已把G-CAL-01交P4判讀，正式仍C09包52d0；本次沒有執行stage／activate／daily／rollback，先前11/17 09:07建議時段撤回，待C09穩定後另排。

- Assistant在開發機本任務cwd執行`python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-read-c09-attempt.py`；原件`.tmp/ops11-c09-attempt-receipts/20261116T105251Z-693fe264`，SSH0、stderr空、productionChanged=false。shared-context本次PASS revision139／bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba；native metadata為jcv-dev／jcv-dev-joyce-20260605／6713727124463636319。
- worker重算transport SHA **02cbab4135d7732a2104a1517802bcdc44e1485f368ff37c1cdcfde0a19fb9b4**，stdout SHA **e3e0429b5359db01808b6b8c1052439105d9dc7f6d5e9a41a1b67129637c4197**，probe SHA **34fd9ef52681c2b603b905f16333f19aa402aaa6b5e623ebed79b661d743bd90**，均相符。program52d0、manifest34775f0857c1f77c99f2a99b1e7a17453a4533b0fe2946a2caac17502247a601，三個controller source pins均相符；正式入口沒有改動。
- 本次不可變finish：`/var/lib/jcv-imap/runs/attempts/eb46f703-30d7-4c36-8f15-064c7e76bb4b-finish.json`，SHA **fa50f81fc9e7442d919ce59d53a446fe2a8f90b03fc6ee285aa4bef81e6fad1b**，672 bytes；對應start SHA **2a6f9e5fc5e28c31e4ec3c03d42a5634ba66a5aebd0449d62b6d2d4084c2a2f7**。attemptId=eb46f703-30d7-4c36-8f15-064c7e76bb4b，startedAt=2026-11-16T10:30:01.454Z、finishedAt=2026-11-16T10:30:39.925Z；依18:30 service時間窗內唯一finish與start配對，service Invocation413e1b5c9c7642559d89ed5fd08f4786。journalMatches=0，沒有宣稱journal JSON直接綁住這個attempt。
- 實際report為STOP／**G-CAL-01**／scope=full／runDate與date皆2026-11-16／historicalReplay=false／cacheComplete=false／finmindCalls=0；stopDetail缺席。這只說已記錄的FinMind呼叫數為零，不代表沒有嘗試免費官方端點。
- 該窗內TWSE_ci、TWSE_fh、TPEx_ci的財報index各0；gateEvidence emittedGate=null、C09AllChecksPassed=null、onlyRemainingDefectProven=false。不能寫C09全過、不能寫只剩6781／2327／2883，也不能因財報index為零就說沒有嘗試請求。獨立讀回`.tmp/ops11-c09-gcal01-independent-readback.json`。
- P4經Assistant判讀：full路徑先做交易日檢查，再admitOfficialMarket（免費官方收盤與profile，行情齊後才做C09基線比對），再ingestFilings（C11）；G-CAL-01不代表C09通過，最可能是官方端點回空／不完整。這是P4判讀與可能原因，不冒稱本次已抓到具體GateError訊息或失敗URL。
- 依新指示備好可指定場次的`.tmp/ops11-read-c09-run-evidence.py`：對同一Invocation執行journalctl -u加精確filter，只輸出錯誤類別／固定訊息分類／gate碼／hash；列attempt起迄間新raw檔的路徑、實際大小、來源類別，核index與gzip CAS SHA。舊CAS重用另列時段index，不能把零新增raw當成零抓取。18:30、20:00、22:40各需一筆真收據；目前新腳本尚未連正式。
- 分類依P4規則並標PER_P4：G-CAL-01照等；full的G-DATA-03且有t187ap06財報證據為C09已過／卡C11，沒有則還卡C09。來源未知或缺證不硬套規則；LOCAL_PUBLISHED須G-PUB-01及native成功，才視作發布讀回，另核current release.json／marketTradeDate。原限定包仍沒有emitted gate細節，不擴成所有潛在缺陷都已排除。

收據只新增事實與讀回入口；帳本控制二十個來源SHA b047d858a56bfde0822d723b7472c98eda5a6e85afb5124000659f6024e10b4d未變，離線完整checks／獨立review仍待外層。任何正式帳本新動作均先暫緩。

## 2026-11-16 18:44 Asia/Taipei：C09自然主流程已執行，停止關卡待補讀

帳本尚未重新部署，首日報告未產生；本人不用操作，Assistant已外層唯讀讀回C09自然主流程，本worker獨立核原件。這次只證明新程式自然執行並STOP，未證明C09／C11的正式關卡結果，也沒有手動rebuild或修C11資料。

- 指令：`python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-diagnose-watchdog.py`，cwd本任務工作樹；原件`.tmp/ops11-watchdog-receipts/20261116T104400Z-61f5fe39/`，SSH0、stderr空、productionChanged=false。transport未附本次獨立shared-context check欄位，不冒稱worker親跑或另一次PASS；新補讀入口會在連線前實跑check。
- worker重算transport SHA e52364ea67a5bca5b2897af39c41b90fa5444e6b6c2a13f1ccf72dc346168dc4，stdout SHA ee49e45b22ee268550303173b9ff2b9dcc21be60f36df2ad6d81cce5a5ac4ec2，probe SHA 317891b70c62a5232a9f440c761d882f681fab7bbeba797b599c027b9955ec34，均相符。
- programCurrent仍為/opt/jcv-imap/releases/52d0d66271f1abc453d31593c5f7df2980ac385cbb72f0ae5eea116c9c9f0ec7。主service InvocationID=413e1b5c9c7642559d89ed5fd08f4786，台北18:30:00–18:30:40，ExecMainStatus=2、Result=exit-code，PID均0；主timer active/enabled，下一次20:00。40秒比舊執行11–15秒長，但時間長短不能證明走到哪個關卡。
- 18:35 watchdog自然成功，InvocationID=fe25df377cff4bd3b2f3f069dc791250、exit0。site/status.json SHA cfbe540981f04074752245860f1a12cc2ea1dd53b5a2e97f7150bfa590a6e89f，mtime=10:35:01.571053Z、watchdogAt=10:35:01.551Z；內容stale／IMAP_DEADLINE_MISSED。這是watchdog後來的狀態，不能拿它充當18:30 STOP原因。
- 逐讀C09 tar52d0內的run-live.mjs：94行save以flag=wx保存runs/attempts/<UUID>-start／finish.json，108行把report寫finish；218行safeFailure結果沒有stopDetail。finmind-credential.mjs:25–26只保留STOP／reasonCode，且C09、C11都可能G-DATA-03。所以補讀要對準這次不可變finish與journal Invocation，不能猜stopDetail存在或把G-DATA-03直接翻成C11。
- 已備`.tmp/ops11-read-c09-attempt.py`：只讀本次start/finish、指定Invocation的journal安全摘要、同時段官方財報indices及對應非秘密CAS，核SHA並列代表股缺件／重複／日期問題。只在開發機驗AST及純摘要／選取負件，未連正式；原始秘密、錯誤訊息、網址與完整財報內容不回傳。若stopDetail缺席或關卡未紀錄，輸出null與未證明清單；若由程式順序與快取推論，只標inferred，不說所有C09檢查都已PASS。
- 獨立讀回`.tmp/ops11-c09-1830-independent-readback.json`。本次補讀結果尚未取得；不得先寫「只剩6781／2327／2883」或放行帳本正式安裝。

補讀完整命令（Assistant外層、cwd本任務）：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-read-c09-attempt.py
```

正式機零寫入，本機只新增`.tmp/ops11-c09-attempt-receipts/<timestamp-id>/`，存probe／stdout／stderr／transport及shared-context檢查收據。此命令不執行Node、主publisher、FinMind請求、unit動作或資料修補。

## 2026-11-16 18:20 Asia/Taipei：最終帳本控制凍結，未正式執行

帳本尚未重部署，首日報告未產生；本人不用操作，正式仍C09包52d0。控制已依最終tar07ae／source3b0a86d改成以C09為基底與回退，20個精確ledger gate paths；不重打P4 tar，不含其他OPS監看服務。詳[重新部署操作單](2026-11-17-imap-ledger-redeployment.md)。

- 控制清單SHA **b047d858a56bfde0822d723b7472c98eda5a6e85afb5124000659f6024e10b4d**，原件`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-ledger-control-b047d858a56bfde0822d723b7472c98eda5a6e85afb5124000659f6024e10b4d.json`；二十個來源另綁QA audit及scripts/check.py SHA。舊fd09870a與50e50697只屬未完成草稿，不准正式使用。
- C09切換與17:05自然watchdog已核；18:30自然publisher尚未取得收據。新回復點尚未執行，不能把C09前point拿來回退帳本。建議11/17 09:07、指定日15:00截止，另核timer≥180秒、writers Invocation／PID、雙鎖與週六／watchdog空檔。
- 同一preflight_fixture的before原件`.tmp/ops11-ledger-final-3b0a86d/preflight-before.json`：舊control誤回STOP_NEEDS_WITHDRAWAL_RECEIPT，舊stage直接RuntimeError；after原件preflight-after.json兩者均exit2／STOP_NO_CHANGE／mutationStarted=false。真正開始寫入才標可能需要回退；SSH未知保留null，不說未變更。
- stage支援相同point明帶reuse-staged，核保留tar／release的SHA、閉包、owner／mode後補缺，helper與清單只准original/updated。真C09／帳本兩包測試在寫清單故障後接續，保留tar與manifest inode，不刪事件／回復點。
- 本機Python檢查86項全過：control48、stage11（含真封包1）、transport9、export14、CLI綁定／unit4；AST通過。原件`.tmp/ops11-ledger-final-3b0a86d/local-final-check-receipts/summary.json`，SHA **c847b069f0a4ae4aa1bc0d474f2cdef1f82c469353453d9e3f70a18fc8f858c6**。沒有執行Node、Herdr或SSH；不把這些fixture當正式帳本證明。
- C09最終包逐檔及JC-58差集audit已核；QA另補Git 3b0a86d的C09原件fixture22檔，額外fixture合計65，與runtime分列。實際tar SHA仍07ae0af6，manifest仍d95c8432，config／measurement仍918e1511／bec4fd52。
- 需要Assistant外層跑完整凍結checks、讀tests／fail／skip與每份輸出SHA，再提交／獨立審查；目前沒有這次PASS收據，不沿用舊4330349測試。正式ledger／report／du／事件匯出／下一次publisher、P4 GitHub備份、proof／ready均未完成。

外層開發檢查（cwd本任務，只寫任務.tmp與隔離測試暫存）：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-checks.py --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-ledger-control-b047d858a56bfde0822d723b7472c98eda5a6e85afb5124000659f6024e10b4d.json --expected-control-sha b047d858a56bfde0822d723b7472c98eda5a6e85afb5124000659f6024e10b4d
```

## 2026-11-16 17:08 Asia/Taipei：C09切換後watchdog自然執行讀回

帳本仍未安裝，首日報告未產生；本人不用操作，Assistant外層代跑既有C09唯讀status，worker核對原收據。17:05 watchdog已在16:48切換C09之後自然執行成功；18:30主流程尚未讀回，不能把本項當成地圖發布。

- 指令同下節C09的`outer-c09.py status`，cwd本任務工作樹；控制SHA仍607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db。原件`.tmp/ops11-c09-operation-receipts/20261116T090800Z-7b8ed759`，SSH0、stderr空、mutationStarted=false；shared-context PASS revision139／bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba。
- transport SHA 75f4820ea3a6695183bf52efdb6ca03a6f05354874bfbb868206a282130e2979，stdout SHA 5eb25dde7cc68ced633341854d584df09711764e594eaaffeae24be373e6602b；worker均重算相符。current仍52d0d662，approved SHA仍99ac3150bfc9012bb78be10610a293774be82110f35fb8b05072fb43f057b8c3，回復點仍/opt/jcv-imap/backups/ops11-c09-20261116T164752+0800-ea2cd692。
- watchdog自然起迄台北17:05:00–17:05:01，InvocationID=43b48d26037548f4b7aeee2bc81c26ea、Result=success、ExecMainStatus=0，MainPID／ControlPID均0。timer active/enabled，下次17:35；沒有手動觸發watchdog。
- site安全摘要watchdogAt=2026-11-16T09:05:01.476Z，落在該次自然執行；status=stale、reasonCode=IMAP_DEADLINE_MISSED、activeReleaseId=20261030-2000-df56be70、nextExpectedAt=2026-11-02T19:30:00+08:00。此stale是既有資料時效狀態，不據此宣稱C09失敗或發布完成。本步沒有讀瀏覽器畫面。
- 獨立讀回`.tmp/ops11-c09-watchdog-independent-readback.json`。未改正式資料、wrapper、unit或site；帳本仍待最終包控制審查、新回復點及後續正式驗收。

## 2026-11-16 16:47–16:48 Asia/Taipei：C09限定程式安裝完成，等自然執行

C09程式current已切到52d0d662；帳本仍未安裝、首日報告尚未產生。本人不用操作，Assistant已依原核准在開發機外層執行。本節只證明程式安裝，不等於地圖發布或帳本驗收；17:05 watchdog與18:30自然主流程尚待後續收據。

控制來源為受審eab3a623cb9fa7e8c67699ea65812551e9634aca／SHA607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db，第八輪0 blocker／0 major／3 minor，前輪1M/7m已修。剩餘minor保留為操作限制：atomic暫存殘留可能擋accepted_closure；status單欄錯誤可能整份停止；跨日必須換明確deployment-date。原報告.tmp/ops11-c09-review-round8.txt，SHA f9413290086b21f5c45777e9f0dffb0680791b6c5ab279ff7e3eb9055373f846；本次未碰這些失敗停點，沒以刪檔或force繞過。

### 實際指令（cwd本任務開發工作樹，Assistant代跑）

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-c09.py status --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-c09-control-607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db.json --expected-control-sha 607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db
```

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-c09.py stage --deployment-date 2026-11-16 --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-c09-control-607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db.json --expected-control-sha 607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db
```

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-c09.py activate --deployment-date 2026-11-16 --restore-point '/opt/jcv-imap/backups/ops11-c09-20261116T164752+0800-ea2cd692' --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-c09-control-607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db.json --expected-control-sha 607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db
```

三次shared-context各自PASS revision139／state SHA bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba；transport的verifiedAt是舊雲端快照時間，不冒稱當次即時Cloud查詢。每次原生控制另核jcv-dev／jcv-dev-joyce-20260605／instance6713727124463636319後才做動作。三次SSH0、stderr空；worker重算原件、核對transport及受審source SHA aca290139eb67d9d752ffd35de3f855306d1639fc5439a0b19ff19a8641e1432、package verifier SHA 6ab03844ae06f610f011e3e6231dd0729188ffe18e884309b7179f3ffe54ab03。

| 步驟／本機原件目錄（.tmp/ops11-c09-operation-receipts/） | transport SHA256 | stdout SHA256 |
| --- | --- | --- |
| status／20261116T084730Z-685d1bee | 4099db66386c8aece15f28b583ac164a0fe5be86b1cb259da02c99007274ae09 | 5353ffb9a183fb74568ad3e1ea605922bf8cbdb5677bbcb59134bee6e4b9f7ad |
| stage／20261116T084749Z-768d2e0f | 95d1f97f9fc9706e897986a4d86b6c5944e52f76af886bdf4d21bd3254dded16 | e9c7bca605fa0f53c5c21f45d811f18fd8918422411f0a2dcd86f65fb41127fd |
| activate／20261116T084812Z-e27cde3c | 45a8544f15488c9196757789430c19507b32ca448a20af99991ecef9133e0f50 | a860217b861e302b0422be4125fe2fe2d269a82a03b10b0592a4e8cac55452b7 |

- 16:47 status：C09_READ_ONLY_STATUS、mutationStarted=false，current為7ac2b616，C09回復點清單空。原核准清單SHA21b7ea36…、12個既有SHA；site摘要reasonCode=G-DATA-03，watchdogAt=null，不推測被白名單省略的status原文字段。
- 16:47 stage：C09_STAGED_PINNED_NOT_ACTIVATED、runtimeChanged=false；C09_EXACT_BYTES_AND_FIVE_HOOKS_PASS，tar52d0d662…／21,299,200 bytes／manifest34775f08…／1368檔，四項雙側差集與本機audit完全一致，ledgerEnabled=false。current仍7ac。
- 新回復點 **/opt/jcv-imap/backups/ops11-c09-20261116T164752+0800-ea2cd692**；先保存原控制／current與7ac可用tar，再新增C09 release／accepted tar及精確核准SHA。此點是**C09安裝前**的回退點，回退到7ac；後續帳本必須另保存**C09上線後**新點，回退目標52d0，不能誤用本點。
- 16:48 activate：C09_INSTALLED_WAITING_NATURAL_TIMER，programCurrent／programResolved都為 /opt/jcv-imap/releases/52d0d66271f1abc453d31593c5f7df2980ac385cbb72f0ae5eea116c9c9f0ec7，businessCliExecuted=false；依受審路徑已在切換前重核保存原件與7ac tar、候選accepted tar及完整release，不是只看exit code。沒有手動rebuild／deploy-bundle／publisher或ledger start。
- stage至activate的13個控制檔SHA／mode／UID／GID完全相同，只有stage新增核准條目，切換步驟不再改控制；核准清單新SHA **99ac3150bfc9012bb78be10610a293774be82110f35fb8b05072fb43f057b8c3**。wrapper仍468947ede9902894537b2d50e0b78031f6f4cb97282ecf4cf6ae8a9d72def17f，helper仍0e6de078e2b4a06ebdc16d4e970f7eba922b6af947d240517591f343ec89c577，沒有修改wrapper參數、unit或site。
- site.current仍releases/20261030-2000-df56be70，status SHA **2c0b721d53d55b3efff92129755c260d8cf7dcb6a5a318f2064217573fb0f57b**；兩步一致。finmind-calls SHA 0b1c5bf282e6c17ce0b948fe944983c74d84227826dfab6f627658582cf61252，finmind-quota SHA dfc4350ad3eeb6dde971de39df5690202e205e6435979fe888e345e6c337cc59，兩步一致，沒有因安裝增加呼叫。
- 主／watchdog兩timer均active/enabled，next分別11/16台北18:30及17:05；三個相關service MainPID／ControlPID均0，InvocationID在兩步之間不變。主流程最後一次16:40:00–16:40:11、exit2／Result=exit-code、Invocation e98958d03dc94db08270ea3ddddcc7c8，是**切換前舊程式**執行，不歸因於C09，也不當成新程式自然驗收。watchdog最後16:35 exit0，Invocation d327b68aeecf4af48948d7801840d2cb，同樣早於切換。

完整獨立讀回 .tmp/ops11-c09-installed-independent-readback.json；沒有再SSH、重跑安裝或篡改原收據。

### 回退指令（備妥，未執行）

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-c09.py rollback --restore-point '/opt/jcv-imap/backups/ops11-c09-20261116T164752+0800-ea2cd692' --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-c09-control-607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db.json --expected-control-sha 607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db
```

若需C09回退，先依原生guard核active timer≥180秒、writer PID／Invocation與雙鎖；不強制開timer，不刪事件／accepted／release／回復點。實際應讀C09_WITHDRAWN_EVENTS_RETAINED、current回7ac、原清單21b7ea36、site/counter不變，未執行前不填成功。若SSH結果未知先status，不盲目重送；若觸及atomic暫存或status讀取minor停點則保留收據交Assistant，不force。

## 2026-11-16：第七輪C09審查修正候選，尚未正式安裝

帳本仍未運行、首日報告沒有；本人不需操作，Assistant依外層收據與第八輪結果接續。正式仍7ac2b616。本節是開發修正與測試，不宣稱C09已安裝。

- 第七輪ba9224f結果0 blocker／1 major／7 minor，原文.tmp/ops11-c09-review-round7.md；已由Assistant登錄並加第八輪。本輪只審ba9224f..新HEAD，八項依決定全修。原控制d20fc667不可用於新版。
- 新控制清單SHA **607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db**，五個C09來源；候選tar52d0及manifest34775未改。控制清單在.tmp/ops11-c09-control-607d3185d66ec4fa80cc4fa61fccfa879b24ab857cd0945ca7b1dedf5db663db.json。
- M1：backup前設mutationStarted=true；動手前錯誤為STOP_NO_CHANGE或WAIT_WINDOW，已寫後為STOP_NEEDS_WITHDRAWAL_RECEIPT，SSH結果未知保留unknown，不冒稱零變更。stage可帶同一restore-point續作；逐byte／owner／mode／link核保留release與accepted，清單只准original/updated，完成缺失步驟。完整測試涵蓋accepted寫入失敗後續作、activate→rollback→stage→activate，候選tar／manifest inode保持不變，不刪原件。
- m1/m2：rollback也查active timer next至少180秒；inactive／disabled可保留，不強制開timer。切換前與後核writers InvocationID／MainPID／ControlPID；當次timer狀態前後完全相同，避免等鎖的新writer被漏報。
- m3：本worker實際以純Python執行helper副本 /home/chenkuichen/.local/share/jcv-imap-r031-20261029/continue1/imap-admin-before.py（SHA 0e6de078e2b4a06ebdc16d4e970f7eba922b6af947d240517591f343ec89c577）的verify_manifest，C09 payload1368檔PASS。c09_checks亦新增實際呼叫與native-gate-verification.json；沒有跑原生deploy-bundle、Node approval或rebuild，略過項目列進操作單，C09_STAGED不等於DEPLOY_ACCEPTED。
- m4–m7：操作單加入先觀察下一個:05／:35 watchdog的Invocation／Result及watchdogAt，stale不作C09失敗判斷；C09讀檔錯誤碼改用實際file_not_regular_or_too_large／OSError類名；新增唯讀status列本案回復點、current、清單、watchdog安全摘要；本機host／argv／來源／tar／context失敗也留收據及alert、sshDispatched=false。SSH或後段收據錯誤則保持uncertain，先status，不盲目重送。
- 本機可攜27項通過，AST／diff-check通過；實包測試另列專用檢查，不讓其他機器的一般checks依賴本機tar。before/after在.tmp/ops11-c09-review8-before-after.json：同樣的動手前TimeoutExpired，ba9224f誤回STOP_NEEDS_WITHDRAWAL_RECEIPT，新版回STOP_NO_CHANGE／mutationStarted=false。這是隔離測試，不是正式故障注入。

外層新檢查命令（cwd本任務）：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/c09_checks.py
```

本節尚未取得該次完整收據，不能沿用ba9224f的7bb1df6c通過。新版本須純Python原生helper驗1368檔、原件Node10項及專案157項全過，零skip；讀回同控制SHA後才提交／第八輪。審查過才選最近安全空檔；18:00來不及就明天上午，不趕18:30。

JC-58最終帳本tar07ae0af6／manifestd95c8432／1394檔／source3b0a86d已獨立核對，未改tar。相較暫定40dc1be1只新增lib/is-main-module.mjs、修改七個入口及manifest；八個code blobs等Git指定來源，C09模組與依賴不變。QA在.tmp/ops11-ledger-final-3b0a86d/，隔離控制草稿已把基底／回退改52d0、保留unit相對入口＋30min，本機control40／stage7／export14過。外層runtime QA及兩項CLI檢查入口.tmp/ops11-check-final-ledger-runtime.py尚待回傳；控制草稿未套工作樹、未審、未正式執行，新日期與C09上線後回復點未填。不併入監看，先等C09穩定與自然執行。

## 2026-11-16 13:57 Asia/Taipei：watchdog 原生讀回通過，C09 候選已獨立核對

正式機仍是回退後的7ac2b616，帳本沒有運行、首日報告未產生；本人無需操作，正式命令由Assistant外層執行。本節只記已取得的收據，尚未執行C09安裝。重部署依 [最新計畫](imap-ledger-redeployment-plan.md)：C09先、帳本等JC-58後最終包，舊51baaa55不再部署；12:20節的11/17建議日期已被此順序取代。

回退修正已提交d7b5922，計畫／unit相對入口及30min已提交3c0a757。Assistant外層回傳共用環境check PASS：revision139、state SHA `bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba`；精確check起訖未另提供，不冒稱worker親跑，也不再把135當目前驗證。

### watchdog 命令與指紋

Assistant在開發機、本任務cwd代跑：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-diagnose-watchdog.py
```

原件 `.tmp/ops11-watchdog-receipts/20261116T055730Z-83fe1af8/`，SSH0／WATCHDOG_READ_ONLY_DIAGNOSTIC，stderr空。worker獨立重算：

| 原件 | SHA256 |
| --- | --- |
| transport.json | cfed277676be1f6a2698cd5b80a49fea8acb27968f39ce933d41e254eefc74a2 |
| stdout.txt | 0f4101b22f938af73db9e5593cf0c2c27300f6740349822c22441bb0bd6590e8 |
| probe.py | 317891b70c62a5232a9f440c761d882f681fab7bbeba797b599c027b9955ec34 |

metadata為jcv-dev／jcv-dev-joyce-20260605／6713727124463636319；current仍 `/opt/jcv-imap/releases/7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291`。

- watchdog.service的ExecStart為 `/bin/bash /opt/jcv-imap/bin/run-production.sh watchdog`，WorkingDirectory=/opt/jcv-imap/current、User/Group=jcv-imap。Environment只讀回名稱及非秘密PATH：`/opt/jcv-imap/runtime/bin:/usr/bin:/bin`；其他值遮罩，未開憑證檔。
- wrapper SHA `468947ede9902894537b2d50e0b78031f6f4cb97282ecf4cf6ae8a9d72def17f`，第16行以相對路徑呼叫run-live、沒有--ledger-root；第19行呼叫 `/opt/jcv-imap/bin/production-maintenance.mjs`。adapter SHA `201e53f4978cbdd87645ebdb0ce5b5bfec08acf40609e422169f2b79c662e542`，與P4保存的security-v3/v4原件逐byte SHA相同。第3行靜態import watchdog，第10行直接呼叫watchdog({root})，**不經watchdog.mjs的CLI guard**。既有watchdog不是因該guard而空跑。
- 最近12組起迄為11/16台北08:05至13:35，每:05／:35都有Finished、JOB_RESULT=done。最新service為13:35:00–13:35:01、Result=success、ExecMainStatus=0、InvocationID=fd7f7e8e99e64a2ba712821e2f91d019，PID均0。watchdog timer active/enabled，下次14:05；這是最近六小時的原生證據，不延伸為過去兩週全部執行歷史。
- `/var/lib/jcv-imap/site` 是指到 `/srv/jcv-imap/site` 的symlink。status.json為998:33／0640，SHA `755caa7d2813ad950b73e8cdbbdd6c245ebf7066f6d74a8c0fcbcb4a9f03fc6c`、mtime=13:35:01.436989；內容status=stale、reasonCode=IMAP_DEADLINE_MISSED、watchdogAt=2026-11-16T05:35:01.421Z、nextExpectedAt=2026-11-02T19:30:00+08:00、activeReleaseId=20261030-2000-df56be70。watchdogAt／mtime均落在最新執行起迄內，證明狀態檔持續寫入stale；未在本步驗瀏覽器實際顯示。
- 12:05那次journal起迄04:05:00.499402Z–04:05:01.533160Z，涵蓋先前status mtime04:05:01.453379Z，與既有watchdog寫入路徑吻合。但未留當時完整status／watchdogAt，所以不把c358a3ba→54085908的指定歷史hash變化宣稱為逐筆寫入證明；12:17回退前後site完全相同的檢查仍有效。
- 主service仍是11/14台北10:00–10:00:15的exit2／Result=exit-code，主timer active/enabled，下次11/16台北15:10。P4說明這是既有機械STOP（G-DATA-03）；本步沒有觸發主流程，也沒有修該資料缺件。

首次診斷 `.tmp/ops11-watchdog-receipts/20261116T055303Z-c8ca5540/` 的SSH1是probe摘要未處理MESSAGE=null，非正式watchdog故障。stderr SHA `655813401a517a93778d6a82cdf76da5957c40d91be1a4f4c5732c23f0bbdcfe`。已保留before/after：`.tmp/ops11-watchdog-probe-fix-checks/receipt.json`，相同null輸入舊版AttributeError、修正後8種輸入通過，非文字只記型別及值SHA；兩次probe均未寫正式機。

### 開發機計畫檢查讀回

Assistant執行 `.tmp/ops11-check-redeployment-plan.py` 的原件 `.tmp/ops11-plan-check-receipts/20261116T055306Z-a1071171/`，summary SHA `a625bfa321e4571ef6354041b58380708d367c5f6e43efe1ad012f9ea4b85479`。worker已核十份輸出SHA、當時十四個來源SHA；node-version、unit verify、00:05／00:15 calendar、專案checks五步exit0。十組測試14/33/7/4/8/5/13/12/21/13，共130項、十組OK，沒有以skip補數。獨立讀回在該目錄independent-readback.json；本節與後續計畫文件是讀回後新增，不改已測程式。

這是DEVELOPMENT_PLAN_CHECKS_EXIT_ZERO_NOT_PACKAGE_ACCEPTANCE；兩項JC-58後真Node入口整合、正式報告／du／事件／匯出／自然publisher仍未完成，不以舊包QA充當新包驗收。

### C09 最終包到件（本機核對，正式尚未安裝）

Assistant轉P4 JC-57主線947b28a與 P4封包交接 `docs/specs/imap/2026-11-16-deploy-candidates.md`，指定C09只安裝並等自然排程，不跑imap-admin deploy-bundle、不手動rebuild。後兩包40dc1be1／2a3f9321仍暫定、不部署。

本機讀 `/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/c09/code.tar`，SHA `52d0d66271f1abc453d31593c5f7df2980ac385cbb72f0ae5eea116c9c9f0ec7`、21,299,200 bytes；manifest SHA `34775f0857c1f77c99f2a99b1e7a17453a4533b0fe2946a2caac17502247a601`、1368項。以c09_package.verify_pair對固定7ac原tar逐檔核：新增market-lineage.mjs／source-metadata/candidate-source.json、修改run-live.mjs／bundle-manifest.json，無移除；五處接線從舊bytes獨立重建後完全相同，market-lineage SHA ed25fd36…；其他檔及兩symlink都等原包，無帳本啟動呼叫。完整四檔雙側SHA在 `.tmp/ops11-c09-package-audit.json`，未重新打包或改tar。

C09新入口為outer-c09.py／c09_control.py：stage內先保存全新私有回復點及7ac原tar，再驗既有root gate、登記精確SHA；activate只切program current，rollback只還原current與本次核准清單，均不改wrapper／unit／site、不刪資料。19項本機隔離測試已過，含真tar差集、故障拒收、半回退重跑與foreign控制拒覆寫；外層C09原件／專案checks、審查與正式新回復點／安裝／下一次自然執行仍待收據。

## 2026-11-16 12:20 Asia/Taipei：修正版rollback已完成；帳本部署未通過，待修正後另排窗口

正式機已回到舊核准bundle7ac2b616，帳本四個units皆not-found；首日報告未產生，這不是部署完成。本人已授權Assistant直接執行既定正式動作，無需再貼命令。接著先提交本次回退修正，再修ledger入口／有限timeout／可指定日期及安全重部署；建議2026-11-17台北09:07開始，須外層checks與新一輪審查通過後才執行，不趕今天15:00截止。

12:17修復回退收據 `.tmp/ops11-operation-receipts/20261116T041707Z-9d5e4c39/`：SSH0，WITHDRAWN_EVENTS_RETAINED；transport SHA `faa1162d93b8e0180e1283830b3cad67f13055c5dba53a6f3c67c1bebdbc32d3`，stdout SHA `18a80634825cbe520469aada25aba2464e824626f8bcbb8971d2ac0ca0a78e57`，stderr空。source SHA `98d87c945025b3b57deaf58bc88b4073a8452a09c434a44fcf40a6f274ca3106`匹配本次controller；清單7a9a200a…已核。worker獨立重算SHA並核結果。

- programCurrent=`/opt/jcv-imap/releases/7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291`；四個ledger/export timer/service已停止並移除，publisher EnvironmentFiles已清空；主timer仍active/enabled，下次07:10UTC＝11/16 15:10。主publisher依然是原11/14失敗exit2，不冒稱已成功跑新一輪，也不修G-DATA-03。
- 保留prediction-ledger（含.writer如存在）、ledger-failures、ledger-exports、所有program releases及原回復點，沒有刪事件、force或改site route。實際原始SHA還原再由唯讀診斷補驗，不只靠指令exit。
- site.current仍releases/20261030-2000-df56be70；status SHA `54085908b0e54f3ac47217cb4091c30f3a2bb2082116e5572d289f122b26a406`。11:56activate時為c358a3ba…；12:06唯讀已記status.json與site目錄mtime=04:05:01.453379Z，早於12:17回退。修正版rollback在寫控制前後會核site_state完全相同，成功回傳證明這個hash不是它改寫。與12:05watchdog排程相符，但mtime本身不能確證寫入者，待唯讀watchdog時間／journal讀回；不假造「正常寫入」證明。

本次事故鏈：stage成功→activate成功→daily因argv current連結與模組realpath不同而CLI空跑→初次rollback在第一個timer disable後的reset-failed步驟附近失敗、形成半回退→移除撤線不必要reset-failed、補指令錯誤metadata及不存在unit讀回後，rollback完成。舊收據沒有保存失敗子程序stderr，確切歷史錯誤文字無法追溯；reset-failed停點是依步驟／現場及隔離負件的強推論，不寫成已取得原stderr。

本提交只含control.py、test_control.py及收據，控制33項／AST已過；同回退負件在舊版失敗、修正版可連跑兩次。其他部署修正另提交，最終一輪按Assistant指示看4c6744b..新HEAD。正式15:10自然舊主流程結果由Assistant另讀回，尚未在本節宣稱正常。

## 2026-11-16 12:17 Asia/Taipei：正式daily驗收失敗，初次回退失敗，修正回退待讀回

正式安裝曾完成，但帳本首次原生執行空跑、首日報告未產生，因此部署尚未驗收。本人已授權Assistant直接執行既定正式步驟；未要求本人再貼命令。新安裝不得繼續；目前優先依原回復點還原，不能以15:10自然主流程代替失敗驗收。

### 實際執行與讀回

- activate：`.tmp/ops11-operation-receipts/20261116T035633Z-77a1a263/`，11:56:34台北，SSH0、INSTALLED_ACCEPTANCE_PENDING，stdout SHA `dbfa92f39dd1d353f01865e3f615f6ffbb2bfe89e94a5cbdaa3a63d549bab7db`、stderr空。worker重算SHA並以純資料assert_units驗實際合併值通過。program51baaa55，三根998:998/0700，ledger00:05與export00:15Asia/Taipei，主timer下次11/16 15:10；主publisher維持11/14 10:00 exit2既有失敗，site.current仍releases/20261030-2000-df56be70，不修G-DATA-03。
- 主publisher TimeoutStartUSec=30min未改；ledger每日oneshot的TimeoutStartUSec=infinity、MemoryMax=infinity是未設上限的minor風險，不是這次正常exit0空跑的原因；export timeout30min/MemoryMax1GiB。沒有臨時放寬主流程上限。
- daily派送：`.tmp/ops11-operation-receipts/20261116T035707Z-b0bcf131/`，SSH0/NATIVE_SERVICE_PENDING，phase ledger，startedAt11:57:08.551812+08:00。
- daily失敗讀回：`.tmp/ops11-operation-receipts/20261116T035807Z-10c9450d/`，SSH2/STOP_NEEDS_WITHDRAWAL_RECEIPT/new_dated_daily_report_missing，stdout SHA `3a956f7172a21f3a2f9503faf7ad52daeb7e97ee993c14f31fafd3706c9933e7`，stderr空。未重跑daily或造新驗收。
- 原回退：`.tmp/ops11-operation-receipts/20261116T040600Z-d3939a56/`，12:06台北，SSH2/STOP_NEEDS_WITHDRAWAL_RECEIPT/CalledProcessError，stdout SHA `0ec96f6f9cbb265540aa810dac3fc147a345e813089c2bafb0a168ec1eb7556e`、stderr空；這不是回退成功。
- 回退後唯讀：`.tmp/ops11-diagnostic-receipts/20261116T040614Z-41658c57/`；metadata jcv-dev/project jcv-dev-joyce-20260605/id6713727124463636319相符。current仍候選51baaa55；ledger timer inactive/disabled，export timer仍active/enabled，兩service MainPID/ControlPID=0，.writer不存在；原主timer仍15:10。site根/current/status三者lstat分別directory/symlink/file，owner均998，沒有改型態。

### 兩個故障的證據與限制

1. 真正daily入口故障：原生ledger InvocationID 7f3ddd2ec2b741788de7dd8f857084aa，03:57:08UTC啟動並同秒exit0，只有systemd起迄訊息；daily/failure目錄不存在，ledger-failures空、exports空。CLI要求current絕對路徑，但模組實際解析release路徑，入口條件false。開發機同候選 `.tmp/ops11-cli-repro/20261116T040522Z-24b92780/receipt.json` 的module SHA `5b16ab85d901d460fa82eddb2eea77dc2f55c674ca85b0fbd9c64ee022b36120` 與原生完全相同：實體絕對路徑及current下相對路徑都產生11/15 interrupted報告、externalCalls全0；只有current絕對路徑exit0/0bytes/0報告。證明不是沒有新日期主流程資料所以無報告。未在正式機build/test或注入故障。
2. 回退停點：stop_owned_units順序是disable --now ledger.timer→reset-failed ledger.timer→export.timer，才到services。現場只停第一個timer，故失敗限縮為第一個disable或reset-failed；最可能是已停unit被PID1卸載後reset-failed失敗。原CLI把CalledProcessError子指令與stderr丟掉，**不能從舊收據精確還原歷史stderr**，不偽稱確證。開發隔離負件讓reset-failed回Unit not loaded，舊controller回退失敗；修正版不需reset即可停完四units並連續回退兩次成功。

### 修復回退（待Assistant外層執行／讀回）

只移除撤線時不必要的reset-failed，保留disable/stop與PID讀回；daily送export前的reset不變。新增NativeCommandError回報失敗argv/exit/stderrSHA（不印stderr值），並在收尾先查LoadState，缺失units不再查無效屬性。所有metadata／鎖／writer、回復點SHA、原program驗證及foreign控制拒覆寫維持。無force、不刪事件/回復點、不變更site或主timer。

新控制清單SHA **`7a9a200a4ee60cd972ec60d8d7c762d2945992ec407d72859444580268c45270`**；只准本次回退，不准用它重啟尚未修正的ledger。`.tmp/ops11-rollback-recovery-checks/receipt.json` 控制33項／AST過，舊回退負件失敗、修正版可重跑；這是緊急回退修正、尚未另審或提交，不冒用第六輪核准。候選tar／assets均未修改。

```text
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-operate.py rollback --restore-point '/opt/jcv-imap/backups/ops11-20261115T220854+0800-34a1de4e' --expected-control-sha 7a9a200a4ee60cd972ec60d8d7c762d2945992ec407d72859444580268c45270
```

預期WITHDRAWN_EVENTS_RETAINED、current還原7ac2b616、wrapper/helper/approved還原原SHA、兩新timer停用、主timer仍15:10，事件/回復點保留；實際未讀回前不稱恢復。接著只讀更新版 `.tmp/ops11-diagnose-ledger.py`，已支援被移除units及舊program沒有ledger模組的正常狀態。若再失敗，新輸出會帶實際子指令；停止、不強制重試。

新wrapper跟原主流程一樣採相對路徑，開發repro顯示不受同一CLI連結問題影響；但正式15:10新publisher仍未驗，額外await旁路的CPU/時間也未證明。若15:10前未恢復，不保證候選安全、不自行停主timer或改其他主流程設定，須即時alert並交Assistant協調。預設仍優先完整回復舊核准bundle。

## 2026-11-16 11:50 Asia/Taipei：本人已執行stage，獨立讀回通過；待activate／daily

本次正式收據證明候選已上傳並登記，當時program current仍是舊核准版；尚未讀到帳本服務啟動或首日報告。本人已由Assistant收到activate，須逐步回傳directory再讀回，不合併步驟。第六輪 `4c6744b7fe8a92f9a0531bdf3c63858a65d8658b` 已登錄0 blocker／0 major／1 minor；報告 `.tmp/ops11-review-round6.txt` SHA256 `6dbb07cc711f9ebdb6f185825d092a41416d2f320fcd29e2345d117354d9f993`。Assistant裁示該文件minor併部署後收據、最後另審，不改已受審控制來源。

本人2026-11-16台北11:48執行的完整開發機命令（cwd本任務worktree）：

```text
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-operate.py stage --restore-point '/opt/jcv-imap/backups/ops11-20261115T220854+0800-34a1de4e' --expected-control-sha fb0ca4d75f6a8224499cee555b84dae7bc1c4b8968052595ecdad90fed86442a
```

收據 `.tmp/ops11-operation-receipts/20261116T034842Z-e5448e15/`。Assistant先核，本worker重算transport／stdout／stderr並核輸出與候選manifest：

| 讀回 | 實際值 |
| --- | --- |
| SSH／status | 0／STAGED_PINNED_NOT_ACTIVATED |
| transport SHA256 | `aea94a1bfc19b628365da06cd4d513176f4e524473f486924c4c9c03eea1837e` |
| stdout SHA256 | `26d4ce9765f9bb111ab592640d9cd75979ca6429b64991d3821bd9e5bdeef1b5` |
| stderr | 空，SHA256 e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855 |
| stage來源 SHA256 | `a49f5b75697ec1f93a78eeca0a54458179e0183217358b14365f82b35e604b21`，等於已受審stage-program.py |
| 控制清單 | `fb0ca4d75f6a8224499cee555b84dae7bc1c4b8968052595ecdad90fed86442a` |
| 候選 | `51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0` |
| manifest | `b3e8838425542c544a6f36751aa37ef8f57d7d5feb295c4c876b28c0f61df677` |
| rootGateAddedPaths | 16個，逐一等於候選manifest需要的ledger精確路徑 |
| stage回傳 helper SHA256 | `a50723631085e84fe0a558938e010965bd13d3203e1da2c7461b23259971d0ac` |
| stage回傳 approved SHA256 | `230c30b7c69be9827c0b2997a6d73fd3f690f39bb7283ab5b9b5b518bee67354` |
| currentUnchanged | `/opt/jcv-imap/releases/7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291` |
| 原生版本 | v24.13.1／systemd 249 (249.11-0ubuntu3.23) |
| freeBytes | 48798711808 bytes（約48.8GB，高於2GiB最低保留） |
| FinMind environment | 僅讀回路徑存在，未讀內容 |
| finmind-calls.json SHA256 | `0b1c5bf282e6c17ce0b948fe944983c74d84227826dfab6f627658582cf61252` |
| finmind-quota.json SHA256 | `dfc4350ad3eeb6dde971de39df5690202e205e6435979fe888e345e6c337cc59` |

入口已通過metadata、鎖／PID、原program全manifest、現場helper API及候選閉包驗證後才寫入。實際新增release／accepted tar，更新root helper與approved清單，保存回復點staged.json；這步不切current、不安裝units或改wrapper、不啟動publisher。activate仍會在寫入前重核現場helper／approved的實體SHA。獨立判讀 `.tmp/ops11-stage-independent-readback.json`；本機暫存不入Git。

第六輪文件minor現已補：rollback讀site失敗，reasonCode是data_file_not_regular或任何OSError類別名稱（包括FileNotFoundError／NotADirectoryError／PermissionError／OSError；ELOOP可能只呈現OSError）時，timer/service可能已停而控制檔尚未還原。保存收據與停點，唯讀lstat **site根目錄、site/current、site/status.json** 的型態／owner／mode，交Assistant決定，不跟連結讀內容、不自行改型態、刪檔或繞過安全讀取；不能宣稱WITHDRAWN_EVENTS_RETAINED。此為文件修改，不改正式或受審程式。

下一步僅讀activate結果；通過才派送daily。正式主流程15:10前需完成首次讀回；入口15:00截止及watchdog分鐘避讓不變。reportPath／du／實際unit sandbox／owner-mode／counter前後不變／匯出批次／P4收件／自然主流程仍待後續收據。

## 2026-11-16 06:16 Asia/Taipei：第五輪四項 minor 已修，送第六輪前檢查

第六輪提交前外層 fullcheck 已讀回：`.tmp/ops11-check-receipts/20261115T221802Z-34fabcb0/`，summary SHA256 `83acf4f347ae8f9b616b729c9c99a26b0d16082d52031b2a4c1c46b9c27225d3`，控制清單 `fb0ca4d75f6a8224499cee555b84dae7bc1c4b8968052595ecdad90fed86442a`。五步 exit 0，十份輸出 SHA 符合；secret-policy 39筆／35個不同輸入與P4 Node一致；ledger 53/53、零 fail/skip/cancel/todo，unit verify exit 0；專案 export14／control30 與其餘六組均 OK（共116項），`jcv-ops checks PASS`。這是開發機外層結果，不是正式服務驗收。

帳本尚未在正式機啟動，首日報告尚未產生。本人不用新增核准；Assistant要求stage繼續暫停，四項一起修完才交最終命令。第五輪 `d74167cfb914726c82445f81e654aaed7e791935` 已登錄0 blocker／0 major／4 minor，報告 `.tmp/ops11-review-round5.txt` SHA256 `be186d5578e0c6e06657cc493951f2733ee80e4791ea90bf684f72f1ad79f2f7`；Assistant已加第六輪，只看d74167c之後差異。尚未產生本次新提交／審查結果。

- m1：JSON片段同時以原模式與re.S取樣，`dict.fromkeys`保留兩種切法聯集，不把6231f72原本會拒絕的反向換行形狀放行。新增Python-only token／sk假字串負件，以匯出函式確認不發佈batch；不加入要求P4結果相同的Node對照表，因為O1刻意更嚴格。不改P4函式／來源SHA、原事件bytes或白名單。
- m2：rollback讀site失敗且reasonCode為 `data_file_not_regular` 或任何OSError類別名稱（FileNotFoundError／NotADirectoryError／PermissionError／OSError，ELOOP可能僅回OSError）時，保存transport／stdout／stderr及實際停止位置。本任務timers/services可能已停止，但helper／allowlist／wrapper／current可能尚未還原；不得當作WITHDRAWN_EVENTS_RETAINED。先以不跟隨連結的唯讀方式讀回site根目錄、site/current與site/status.json三者的lstat型態／owner／mode，交Assistant判斷，不讀秘密或追讀連結，不自行改型態、移除FIFO／symlink或繞過安全讀取。其他回退邊界仍保留原事件／locks／site。
- m3：新增DATA／SITE之外的根目錄負件，要求 `data_root_invalid`，並確認os.open完全沒被呼叫；原固定兩根正常路徑及symlink/FIFO負件維持通過。這是補原有規則覆蓋，沒有修改data_bytes實作或增加可讀根。
- m4：舊「39種」用詞改為「39筆」。本輪對照維持39筆測試、**35個不同的實際raw輸入字串**，Node輸出新增動態計算的uniqueInputs。本機已由產生的cases逐筆去重確認39／35，真Node仍待外層。計數以傳入assertNonSecret的字串為準，不把plain／escaped重複輸入當新種類；未改過去原始收據輸出或SHA。

本機 `.tmp/ops11-round5-fix-checks/receipt.json`：export14／control30，共44項通過；AST／bash-n通過，均為隔離檔案與假的systemd／Node／UID。`.tmp/ops11-round5-before-after/`以相同Python-only負件，d74167c被接受而測試失敗，聯集修正後拒絕、測試通過；沒有正式執行或GitHub寫入。P4 Node對照仍為原39筆，新增Python-only形狀不混入。

控制清單 `.tmp/ops11-control-manifest.json` SHA256 **`fb0ca4d75f6a8224499cee555b84dae7bc1c4b8968052595ecdad90fed86442a`**（18檔），候選program.tar仍 **`51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0`**，未改P4repo或assets。第六輪整包檢查已在本節開頭列出，已匹配本版控制清單，不沿用前版整包結果。

本輪外層檢查須驗五步exit0、十份輸出SHA、policy39筆／35不同輸入、ledger53零fail/skip、project八組14/30/8/5/13/12/21/13共116項。舊009f6752的通過不能替代本輪。回復點、WAIT_WINDOW75不撤線、全batch收件、不修G-DATA-03等邊界不變；正式stage／activate／daily／rollback、首日報告／du／全部真批次／P4 PR／自然publisher／proof／ready全未完成。

## 2026-11-16 05:09 Asia/Taipei：第四輪三項 minor 已修，送第五輪前檢查

第五輪提交前外層 fullcheck 已讀回：`.tmp/ops11-check-receipts/20261115T220044Z-6cc238b2/`，summary SHA256 `4934fec3e5d91bcc06648acd6f6569c67505b3bbdf3d7969e3b94b260c766b33`，控制清單 `009f67522a71a01a01d9f090374910fffef2e7ca92b5610b4beb358ba939f7cd`。五步 exit 0，十份輸出 SHA 符合；secret-policy 39筆與P4 Node一致；ledger 53/53、零 fail/skip/cancel/todo，unit verify exit 0；專案 export13／control29 與其餘六組均 OK（共114項），`jcv-ops checks PASS`。這是開發機外層結果，不是正式服務驗收。

正式帳本尚未安裝，首日報告尚未產生。本人不用新增核准；Assistant 明確要求stage先不動，修完交本人最終版。第四輪 `6231f72fa3dfb837c22d8d43c331356ce7c0e5b2` 已登錄0 blocker／0 major／3 minor，完整 `.tmp/ops11-review-round4.txt` SHA256 `9008578baecdd07eef6286da971e6870d95f378ee0706803009643d27d484557`。Assistant已加第五輪，只審6231f72之後這次差異；新工作樹不能沿用第四輪通過。

- m1：JSON字串片段掃描補 `re.S`，對齊P4 `/gs`。新增「反斜線緊接真正換行，後接unicode escaped token／sk樣式」負件，確認不會發佈批次；外層秘密對照增加兩種字串各三種形式，從33增至39筆。P4 e1f016b來源SHA及完整regex字串仍不變，Node對照待外層執行；不修改事件原bytes或跳過事件。
- m2：site_state 的status.json改經data_bytes，僅允許固定DATA／SITE兩根，dirfd逐層O_NOFOLLOW、O_NONBLOCK與一般檔案檢查；主current仍只readlink。stage的counter也改由同等data_bytes直接開檔，再fstat確認一般檔案，移除is_file／is_symlink先查後讀的空隙。新增site與stage counter正常路徑、symlink／FIFO負件。尚未證明正式status.json型態；activate在寫控制檔之前先以安全讀取驗site，若現場是symlink／FIFO便停止，不會改型態或追讀。
- m3：下方「後續部署命令的實際參數」四條4e21舊SHA均改為本版SHA；更早的 `<POINT>`／33498命令所在草稿明標歷史、禁止執行。下方歷史測試／清單值只屬當時，不代替本次檢查。

本機 `.tmp/ops11-round4-fix-checks/receipt.json`：export13／control29，共42項通過，AST／bash-n通過；systemd／Node／UID為隔離假資料。`.tmp/ops11-round4-before-after/`：同一新測試對6231f72重現換行樣式被匯出、site FIFO卡住（3秒子程序逾時終止），修正版拒絕。counter-precheck-race.json另用原main內三段未改AST在假路徑重現「檢查後換連結仍被追讀」，新reader拒絕替換連結；沒有執行完整stage main或碰正式機。stage-counter before測試缺新helper的失敗本身不當作TOCTOU證明。

控制清單 `.tmp/ops11-control-manifest.json` SHA256 **`009f67522a71a01a01d9f090374910fffef2e7ca92b5610b4beb358ba939f7cd`**，18檔。候選 `program.tar` 仍 **`51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0`**，manifest b3e88384…／1385項；P4 repo未改。第五輪整包檢查已在本節開頭列出，已匹配本版控制清單，不沿用前版整包結果。

最新cwd仍本任務worktree；下方四條實際命令及 `.tmp/ops11-stage-handoff.md` 使用本版控制SHA。回復點仍 `/opt/jcv-imap/backups/ops11-20261115T220854+0800-34a1de4e`。本次僅開發機修正；正式stage／activate／daily／rollback、首日報告／du、全部真批次／P4 PR、下一次自然publisher與proof／ready都尚未完成。WAIT_WINDOW75、全部batch收件與不修G-DATA-03的邊界維持。

## 2026-11-16 03:05 Asia/Taipei：第三輪三項 minor 已修，送第四輪前檢查

第四輪提交前外層 fullcheck 已讀回：`.tmp/ops11-check-receipts/20261115T190955Z-e4edb885/`，summary SHA256 `74573f5f39ea24117c58271f9fc10d2e4daa6e3809b0b8e652a2171582c1a6a4`，控制清單 `a5e446faf6bce81dec142ff043e6d5e0613c3a506a60b6d1e8848ddf752c23f7`。五步 exit 0，十份輸出 SHA 符合；secret-policy 33種與P4 Node一致；ledger 53/53、零 fail/skip/cancel/todo，unit verify exit 0；專案 export12／control27 與其餘六組均 OK（共111項），`jcv-ops checks PASS`。這是開發機外層結果，不是正式服務驗收。

正式帳本尚未安裝，首日報告尚未產生。本人不用新增部署核准；外層須先跑本版 checks、更新本節讀回、提交並完成第四輪，未通過不 stage。Assistant 已登錄 cc838fe 的第三輪並加至四輪，不能把該輪套用到本次新提交。

第三輪完整報告 `.tmp/ops11-review-round3.txt` SHA256 `cca5756b03676b66effa3ae52233634857e4b7ce98aa2ef9f74d10d10d7039f6`，受審 `cc838fe0e2d365a2ae3e9fd26166e81d05871ba1`，0 blocker／0 major／3 minor；Assistant 指定三項全修。

- 秘密樣式：保留 P4 e1f016b 的完整 regex 字串／來源 SHA，預設 re.I 與 re.I|re.A 都掃，任一命中就拒絕。另在只供比對的文字副本將 Unicode 空白／BOM 轉普通空白，再掃 ASCII 模式；因為只有兩模式仍會漏掉「中文緊貼 Bearer 並接 Unicode 空白」組合，已在本輪以假字串重現。原事件 bytes 完全不改。新增指定五種中文緊貼負件、Unicode 空白與組合負件。outer-checks 加一個 dev-only secret-policy 步驟：讀 P4 固定 Git blob（來源 SHA ced6e991…），不改函式抽出 assertNonSecret，對同33種 plain／JSON escaped／percent encoded 假字串，以 Python 與 Node 對照，輸出只有結果／筆數／來源 SHA。Node 尚未由 worker 執行。
- 時間窗：stage／activate／daily 以獨立 WindowWait 回 `WAIT_WINDOW`、exit **75**，不再誤報 `STOP_NEEDS_WITHDRAWAL_RECEIPT`／exit2。activate／daily 在 guard 讀 watchdog PID 前先查時間，函式內再次檢查，以免避讓時段反而先被 writer_active 誤判。watchdog_window 每隔一分鐘重試相同動作，直到離開 :04–:06／:34–:36；不啟動新驗收、不撤線。window_expired 不再自動重試，停止本任務新的派送、保留已安裝控制與事件及收據，通知 Assistant 安排後續安全窗口；不改截止、不碰主流程排程、不因時間窗到期自行撤線。其他實際錯誤維持原本停止／撤線規則。
- 安全讀取：counter_state 與 daily report 都改經 data_bytes，固定 DATA dirfd、逐層 O_NOFOLLOW、O_NONBLOCK 與一般檔案檢查；symlink／FIFO 直接拒絕，不追讀、不等待管道。
- P4 收件：須收 `/var/lib/jcv-imap/ledger-exports/` 下**全部 `batch-*`**，逐批核 manifest／receipt／事件 SHA，不能只收 daily 驗收結果的 exportBatch。activate 後15分鐘 timer 可能已先匯出首日事件，manual daily 後的批次可以是0筆；0筆不能證明之前含事件的批次已回私有 repo。依交接走一般 PR／GitHub下載 hash，未完成仍 `backupSuccessful=false`。

本機 `.tmp/ops11-round3-fix-checks/receipt.json`：export12／control27（共39項）通過，AST／bash-n通過；全為隔離檔案與假的systemd／Node／UID。`.tmp/ops11-round3-before-after/receipt.json` 以相同新測試對 cc838fe 的來源重現秘密、等待狀態、counter、report 缺口，修正版全過；舊 counter 的 FIFO 在3秒測試逾時後由測試程序終止，未涉及正式機。不是正式服務 proof。

控制清單 `.tmp/ops11-control-manifest.json` SHA256 **`a5e446faf6bce81dec142ff043e6d5e0613c3a506a60b6d1e8848ddf752c23f7`**（18檔）。候選 `program.tar` 完全不變，仍 **`51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0`**；本輪沒有改 P4 repo。第四輪整包檢查已在本節開頭列出，已匹配本版控制清單，不沿用前版整包結果。

正式回復點仍 `/opt/jcv-imap/backups/ops11-20261115T220854+0800-34a1de4e`。部署入口參數一律用本節新控制 SHA；下方各歷史段落的舊清單／PASS只屬當時版本，不能代替新檢查。stage／activate／daily／rollback 與正式 unit verify／首日報告／du／下一次自然 publisher／真實全部批次／P4 PR／proof 仍未完成。

## 2026-11-16 02:34 Asia/Taipei：第二輪八項 minor 已依 Assistant 決定修正，送第三輪前檢查

第三輪提交前外層 fullcheck 已讀回：`.tmp/ops11-check-receipts/20261115T184752Z-6baecfcd/`，summary SHA256 `ebafdf9f921664ea3fbab1002777c1ad435243b0606e6f569fcf1c06e9db8124`，控制清單 `4e21f4dd47dd761f6cbfee6621aa4838c87304c46a86bce4aec8f7ff0004c86e`。四步 exit 0，八份輸出 SHA 符合；ledger 53/53、零 fail/skip/cancel/todo，unit verify exit 0；專案 export11／control21 與其餘六組均 OK（共104項），`jcv-ops checks PASS`。這是開發機外層結果，不是正式服務驗收。

正式帳本尚未安裝，首日報告尚未產生。本人不用新增部署核准，接著由 Assistant 外層檢查、提交並啟動第三輪；未讀到本輪結果前不連正式機。

### 第二輪與治理讀回

完整 `.tmp/ops11-review-round2.txt` 已讀，SHA256 `80c58d6e3640fec486ef75b927a6bc9244fa417909f5c43dec5100efd81b4002`。Claude `t1b4` 審 `30dc08c764df9fb3bf4e7f3988ca1244ec11e981`，0 blocker／0 major，確認 M1–M3 已修。八項 minor 原屬不擋 stage，Assistant 另明確要求正式部署前全修；本 worker 依此實作。t2d 已結束 reviewer 並在該 commit 登錄第二輪；Assistant 已用 review-more 增為總共三輪。沒有把新工作樹算作已審。

### 八項實作與讀回

| 項目 | 本次結果 |
| --- | --- |
| 1：防重開機誤報匯出成功 | 以非空、非零且不同於原值的 InvocationID 證明新執行；單調時間只作記錄，不再作完成判斷。export receipt 另存 systemd 的 INVOCATION_ID。成功結果必須讀到不早於本次請求且 invocationID 相同的新 batch，核 manifest SHA、eventCount、bytes 及每個事件 copy 的 SHA／大小，再回傳 directory／manifestSha256／eventCount／invocationID。空批次也核對。舊批次／其他 invocation／新執行但沒有新產物都不能冒稱成功。 |
| 2：清除舊 start-limit | manual daily 派送 export 前先 systemctl reset-failed，再重讀狀態及派送。原計畫的自動重試上限仍保留。 |
| 3：daily 時間窗 | stage 原有保護不變；activate/daily 共用 window_now：11/16 台北 15:00 截止，:04–:06、:34–:36 拒絕；在任何派送與 acceptance 狀態寫入前檢查。包含 poll，不把過窗當作服務已完成。 |
| 4：完整 P4 秘密樣式 | 直接取 `e1f016b2eb1a3e830e5443cdd2edcf2604825849` 的 intake-contracts.mjs 第 74 行完整 regex，含 .ssh／.aws／.config/gcloud、憑證路徑與 Windows 路徑。來源檔 SHA `ced6e991d9d19880717db296b0ebf1ef310ddcd28b5458c9af7401ad520de276`，pattern SHA `900cb5726cdeb5519c29bf1dce6d4011aed2a7030cf52edacb0f0af69beb1387`；實際比對 regex 字串完全相同。沒有放寬或 skip 事件。 |
| 5：實體權限 | activate 回傳帳本根、ledger-failures、exports 三根的 uid/gid／owner/group／mode；daily 完成再遞迴讀事件與批次。要求 jcv-imap 的 998:998，三根0700、檔案0600；帳本／failures 內部目錄允許0700或publisher正常建立的0750，exports子目錄維持0700。只讀，不偷偷 chmod 或碰 publisher UMask。批次內容讀取用 DATA dirfd 與逐層 O_NOFOLLOW，拒絕 runtime-owned symlink。 |
| 6：accepted 預檢 | 先拒絕 accepted/NEW 已存在或為 symlink，才建立 incoming／公開 release。candidate 本身也拒絕 symlink，既有證據不覆蓋。 |
| 7：成功路徑／foreign wrapper | 新成功路徑測試驗證 publisher drop-in寫入→verify→reload→必要值斷言→切program→換wrapper→enable→最終斷言，並確認不手動start主流程。foreign_wrapper 測試證明拒覆寫且保留所有控制檔與 current。 |
| 8：收據時序 | 已直接修補下方原「full outer-checks 尚待重跑」段落，寫入174406Z PASS及匹配SHA，不再把提交前已跑的檢查漏記。本次新清單仍需另外跑。 |

### 檢查、凍結與限制

`.tmp/ops11-round2-before-after/receipt.json` 保留相同測試bytes在原30dc08c上重現重開機誤判／缺批次／daily過窗／P4路徑政策缺口的失敗，再在修正版通過；是隔離模擬，非正式服務 proof。`.tmp/ops11-round2-final-checks/`：export 11、control 21 項全過，AST／bash -n 通過，使用假的systemd／Node與UID metadata，不冒稱已驗正式權限。

控制清單新 SHA256 **`4e21f4dd47dd761f6cbfee6621aa4838c87304c46a86bce4aec8f7ff0004c86e`**（18檔），取代前一版d616ad1f。`program.tar` 仍為 **`51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0`**；manifest仍是b3e88384…，沒有修改候選runtime或P4repo。舊的174406Z PASS仍只適用於先前控制清單，最新fullcheck已在本節開頭列出，已匹配本版控制清單，不沿用前版整包結果。

回復點仍 `/opt/jcv-imap/backups/ops11-20261115T220854+0800-34a1de4e`；所有正式 stage／activate／daily／rollback 均尚未執行。下一步：外層fullchecks、只提交 `imap-ledger/` 與此收據，fresh第三輪review；不開新的平行任務，不手動merge/push/rebase。正式後的新收據提交仍須由Assistant提供可用review輪次，不能假借本輪記錄。

## 2026-11-16 01:32 Asia/Taipei：完整 review 已判讀，修正候選待最終重跑及第二輪審查

正式帳本尚未安裝，首日報告尚未產生。本人不用重新核准部署，接著由 Assistant 外層檢查、提交修正並啟動第二輪；未收到本輪無 major 以上的結果前不 stage。

### 已取得的外層讀回

- `.tmp/ops11-review-round1.txt` 共 158 行，SHA256 `9d25ec5588705b9ede7797b48ea7c3735a3218b88fd03be404938af5a32bdcfe`，本 worker 已完整讀回 M1–M3、m1–m9。
- t2d 已執行 `herdr-task reviewed`，第一輪已登錄在 `dafddc690ce825bc8c2475fbda91600638967a46`；不是把修正工作樹當成已複審。
- `.tmp/ops11-check-receipts/20261115T165719Z-0db0d0d3/summary.json` SHA256 `883648c53b1e7e32660ebbf4772342f08f9c9e103e2ca5eef75f313541ba373e`。四步 exit 0，八份 stdout/stderr SHA 實際重算全符合：Node `v24.13.1`；unit verify 0.425 秒；ledger 53/53 過、fail/cancel/skip/todo 均 0、64.441 秒；專案檢查 PASS、21.625 秒，含當時的 export 8 與 control 6 項。
- 上一筆外層通過對應控制清單 `081d145f…`；收到完整報告後又補了下列修正，所以它不是下方最新控制清單的整包通過證據。候選 runtime 沒變，原 ledger 53 項證據仍屬同一個 tar。

### 完整 finding 處置（含低於必修門檻的保留理由）

| finding | 本次處置 |
| --- | --- |
| M1 | 固定路徑 module failure 按內容 SHA 保存各版；舊匯出副本仍核 hash，不要求可變來源保留舊版。不可變來源消失仍拒收。 |
| M2 | 非秘密 Environment 預設＋可選 EnvironmentFile＋wrapper fallback；唯讀檢查在檔案寫入前，合併值確認後才換 wrapper；回退先還原 wrapper／程式，再撤 drop-in、reload，最後移除 conf。 |
| M3 | 已移除 OnBootSec 與本次開機必須跑過 daily 的限制。改驗持久保存、對應前一台北日期的內容定址 daily 報告；目前有 writer 就暫時拒收。保留 OnActiveSec=15min 以在 timer 啟用／開機後補一次，重試每十分鐘至多五次。回退明確 stop ledger/export service 並 reset-failed，保留 writer／事件。 |
| m1 | 必需安全／PATH／UMask／工作目錄／讀寫遮蔽路徑／publisher 可選設定／timer／重試上限／export MemoryMax 均不符就 STOP；選擇性 CPU/Memory 統計可空白。 |
| m2 | **部分改善、保留嚴格防覆寫。**先停有本任務檔案／安裝意圖可核的 ledger/export units，再檢查 foreign helper/allowlist/wrapper/current。仍不在未知 JC-51 修改上自動拆腳本或移除 SHA；若漂移就保留現場、回報協調，不宣稱完整回退。這是 brief「不覆寫其他工作」的保留邊界，測試證明自己服務先停、foreign helper bytes 不變。 |
| m3 | 兩輪 inventory 改留 path/hash/size/檔案版本，不留整份歷史 bytes；只在逐筆驗證／新增複製時讀 bytes，清掉秘密掃描 closure 的大字串引用。另加 export MemoryMax=1G 並要求原生合併值等於 1073741824。**仍保留全歷史 SHA／秘密複核的線性 CPU/IO**，因為直接跳過舊副本會失去本次要求的篡改檢查；不是宣稱整個匯出成本固定。 |
| m4 | 失敗只清本次成功建立、尚未公開的 pending，來源／已完成批次不刪；finally 釋放 flock。程序被強制殺掉的殘留不冒稱已清。 |
| m5 | native verify_manifest 在 incoming 暫存樹上執行，通過才公開 releases 目錄。原生 helper 先驗唯一插入點、API 與 __name__ 入口形狀，不符停。 |
| m6 | check.py 已加跑 export/control 邊界測試，包含舊批次＋可變來源、舊副本篡改、回退失敗窗口及後續讀回。 |
| m7 | manual acceptance 改 systemctl start --no-block，透過回復點的 root0600 daily-attempt.json 記錄階段；重複同一 daily 命令只前進／讀回該次嘗試。執行中／auto-restart／尚未觀察到新執行都回 NATIVE_SERVICE_PENDING，真正結束失敗才 STOP；不用客戶端 180 秒代替原生服務結果。不接管 stale writer。 |
| m8 | InaccessiblePaths 加 -，不存在時不因 namespace 建立失敗，存在時仍遮蔽；stage 只 stat 回報秘密 env 路徑存在與否，不讀其內容。 |
| m9 | **保留 broad 詞樣式，不在 OPS-11 單獨放寬或跳過事件。**P4 intake-contracts 的 assertNonSecret 同樣拒 token/credential/.env 等核心字詞，O1 單改仍無法完成 P4 收件；跳過則破壞完整增量事件集。已用目前規則掃 pinned judgement/approvals/rubric/config/measurement 十檔，全部 PASS，只輸出 metadata；這不是實際 snapshot 全面證明。首批如拒收，按交接停下回報 P4，不修改原事件或宣稱備份成功。 |

P4 核對來源 `ledger/intake-contracts.mjs`（相對 industry-map）當時 SHA256 `ced6e991d9d19880717db296b0ebf1ef310ddcd28b5458c9af7401ad520de276`。只讀，未改 P4 repository。

### 最新本機檢查與凍結

`.tmp/ops11-round1-final-verification/`：export 10 項、control 11 項全部過；AST、bash -n、四個 unit＋ledger drop-in 的隔離 systemd-analyze verify 通過。控制測試使用合成 systemd/Node，不是正式服務 proof；記憶體案例使用 16 個各約 64 KiB 的合成事件，只證明 inventory 不保留完整 payload，不外推正式一年用量。最初失敗的記憶體測試輸出仍留在 `.tmp/ops11-round1-final-tests/`，未刪除。

控制清單新 SHA256 **`d616ad1f310c87d497aba22e62acdb83a05fd27746fa9797289961614912b11f`**（18 檔）；`program.tar` 仍為 **`51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0`**，manifest 仍為 `b3e8838425542c544a6f36751aa37ef8f57d7d5feb295c4c876b28c0f61df677`。所有早稿 expected-control-sha 均已失效；下方部署命令參數已更新，但仍未允許跳過第二輪。

Stage 新增唯讀版本／前提讀回：原生 node --version（>=22）、systemd 版本、counter 檔 regular/SHA、秘密 env 路徑存在性、磁碟保留空間；均在任何候選／root control 寫入前。版本命令不是正式 build/test，不執行行情。若任一 counter 或 native helper 形狀不符就停止，不自行修正式環境。

本段修正已於 2026-11-16 01:44–01:45 由外層完成 full outer-checks：`.tmp/ops11-check-receipts/20261115T174406Z-589b48e2/` PASS，summary SHA `1ac0d5bf527c00657eae2866fce6d53d422db1b319e80c0e1d07b2385864fc5c`，ledger 53/53／零 skip、unit verify 0、專案八組共 93 個測試 OK，早於提交 `30dc08c`。其八份 stdout/stderr SHA 均讀回相符，對應當時控制清單 d616ad1f；後續第三輪修正須另查最新清單的結果。原檢查入口及 cwd 如下：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-checks.py
```

正式回復點仍是 `/opt/jcv-imap/backups/ops11-20261115T220854+0800-34a1de4e`。`daily` 現在可能需要重複同一命令逐次讀回；NATIVE_SERVICE_PENDING 不是成功也不是失敗，只有 DAILY_AND_EXPORT_EXECUTED 才完成首次驗收。外層等待原生 job 時保持 working，不要求本人決策。

第二輪是目前設定的最後一輪；正式部署後必須再提交實際收據，該新提交仍需 fresh review 紀錄。依 brief，只有 Assistant 可增補輪次，不能把尚未發生的正式證據冒記在本輪上；到時未有輪次就停在交件前，不能 ready。

## 2026-11-15 23:21 Asia/Taipei：第一輪三個 major 與已轉述 minor 已修，待完整報告及外層重跑

正式帳本尚未安裝，首日報告尚未產生；本次只有開發機原始碼及隔離檢查變更。本人不用重新核准部署，需由 Assistant 外層代存完整審查報告、記錄本輪 review 及重跑專案檢查；未通過第二輪前不 stage。

### 第一輪審查來源與讀回界線

Assistant（t2d）回報：Claude reviewer `t198`（name `ops-11-review`）對 commit `dafddc690ce825bc8c2475fbda91600638967a46` 的第一輪審查完成，0 blocker、3 major、9 minor。本 worker 嘗試 `hc read t198 --lines 400`，沙箱內 exit 5：`cannot open core lock: Read-only file system (os error 30)`，沒有取得完整報告。額外讀取等待已終止，不把它當作讀回成功；目前只以 t2d 原訊息轉述判讀 M1/M2/M3 及 m1/m4/m5/m6/m8。m2/m3/m7/m9 尚缺原文，不假造內容、不宣稱駁回或已處理。

已請外層把原報告保存到 `.tmp/ops11-review-round1.txt`。本輪 `herdr-task reviewed --commit dafddc690ce825bc8c2475fbda91600638967a46` 仍需外層執行；尚未計為已登錄。未開第二輪，也未把本輪 major 說成已獨立複審通過。

### 實際修正與本機讀回

| finding（依 t2d 轉述） | 修正及本機驗證 |
| --- | --- |
| M1：固定路徑診斷被覆寫會永久卡匯出 | 只有 `runs/ledger-module-failure.json` 視為可變來源；歷次匯出仍核 manifest/copy SHA 並保留原 bytes，新版另追加。內容定址事件／不可變輔助來源消失仍 STOP。覆寫→再次匯出→來源移除的隔離檔案案例通過，舊批次遭竄改仍拒收。 |
| M2：環境檔缺席／中途失敗可擋主流程 | publisher drop-in 提供非秘密 `Environment=` 預設值，`EnvironmentFile=-`；wrapper 自身也有 ledger root 預設，保留原主流程參數。啟用前先做全部資料路徑讀檢、裝 drop-in、verify/calendar、reload 並斷言，再切程式及最後換 wrapper。回退先核完所有備份與舊 runtime，停本次 timers、先還原舊 wrapper／程式，再撤控制檔；reload 後才移除設定。隔離案例證明缺 env 仍保留原 flags、後段資料路徑已存在時不先建立帳本、舊 runtime 壞時不先改控制檔、移除設定前 wrapper 已還原。 |
| M3：開機立即觸發且無限重試 | export timer 改 `OnActiveSec=15min`，不依 VM 長 uptime 立即觸發；保留 00:15 與 Persistent。service 設 `StartLimitIntervalSec=10min`、`StartLimitBurst=5`、`RestartSec=60s`，一般錯誤 1/2 不重試；暫時忙碌 75 才在此上限內重試。實際 native 啟動次數仍待正式讀回，本機未啟動服務。 |
| m1：必需 unit 合併值不符不能只記錄 | UMask／PATH／UID 名稱／安全隔離／工作目錄／可寫路徑／遮蔽路徑、publisher 預設／可選設定檔、有限重試及 timer enabled/active/next time 均須斷言。未知或空白的必要值 STOP；CPU/Memory 等選擇性統計仍可空白。負件測試通過。 |
| m4：失敗殘留 pending | 只清本次尚未公開的 pending 暫存批次，成功 batch 與來源事件保留；清理失敗也會釋放 export flock。兩輪來源變動拒收後無 pending 的測試通過。 |
| m5：native gate verify 前不發布 release 目錄 | 在本次 incoming 暫存樹上呼叫現場 helper 的 verify_manifest，通過後才搬到 releases；不核過就不建立正式候選目錄。尚待正式 stage 讀回。 |
| m6：專案檢查缺匯出測試 | `scripts/check.py` 加跑 `test_export.py`、新 `test_control.py`；涵蓋可變來源、舊批次篡改及啟用／回退負件。 |
| m8：不存在的遮蔽路徑 | ledger/export 的 InaccessiblePaths 都加忽略缺席前綴 `-`；路徑存在時仍遮蔽。開發機 systemd-analyze verify 通過。 |

相同測試 bytes 的前後證據保存於 `.tmp/ops11-review1-repro-dafddc6/receipt.json`：從 Git blob 重建原 `dafddc6` 來源與原 assets，配合同一份新測試，匯出套件與四項控制案例原版均 exit 1，修正版均 exit 0。這是隔離故障注入；systemd／Node 使用替身，不是正式服務或實際 Node 主流程的 proof。原失敗輸出與較早測試材料均保留。

本機最終 `python3 -B imap-ledger/test_export.py` 八項全過；`python3 -B imap-ledger/test_control.py` 六項全過；Python AST 通過。`.tmp/ops11-review1-after/` 留 stdout/stderr/SHA。四份 unit 與 ledger drop-in 複製到隔離目錄後實跑 `systemd-analyze verify` exit 0、stdout/stderr 均空，沒有 daemon-reload 或 start。

### 凍結與下一個外層檢查

正式候選 `program.tar` SHA 仍為 **`51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0`**；本次沒有改候選 runtime。控制清單已更新為 **`081d145fb9a722cc0019c4010a137d97c2e96590cc06d8a21f36ba31866114be`**，18 檔（新增 control 測試）；它取代所有較早 control SHA。`scripts/check.py` 另屬專案檢查，SHA `315d0963e70686186879c011b587f879231137d3dc0c056e2904250e9db7bb7d`，不當作正式部署 payload。

有限規則秘密掃描在本次 20 個 source/docs/check 檔與候選 tar 的 1,386 個一般檔案命中 0；收據 `.tmp/ops11-review1-after/secret-scan.json`，不是 gitleaks/history scan。本節追加在掃描時間之後；正式 PR 前仍須對最終提交再掃描。

外層先用 `hc read t198 --lines 400` 代存完整原文，再讀回未提供的四個 minor；沒有原文就不啟動第二輪或聲稱第一輪全部處理。接著可代跑以下開發機命令（不 SSH、不啟動服務）：

cwd：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task`

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-checks.py
```

命令先核候選／QA／控制清單，依序跑 Node 版本、隔離 unit verify、原 ledger 53 項、專案檢查（含新增 14 項 Python 邊界案例）；任何一步非零就停止並留收據。本機只新增 `.tmp/ops11-check-receipts/<時間>-<唯一碼>/` 的 unit 副本／測試輸出／合成 tmp，並更新 Herdr 狀態。修正版完整專案檢查尚未由外層重跑，不把舊版 PASS 當成本版 PASS；目前不提交第二輪、不 stage、不 ready。

## 2026-11-15 22:39 Asia/Taipei：外層重跑全部通過，提交及第一輪獨立 review 待外層執行

正式帳本尚未安裝，首日報告尚未產生；QA 補件後原檢查入口已全部通過。本人不需重新核准部署，下一步是外層提交本任務檔案並啟動第一輪唯讀 Claude review，收到 findings 後再決定是否可 stage。

Assistant（t2d）22:35 在開發機代跑原 `outer-checks.py`，本 worker 逐份讀回 `.tmp/ops11-check-receipts/20261115T143528Z-c563b305/` 的 summary、stdout、stderr；六份 stdout/stderr SHA 全部重算一致。這是外層執行、worker 讀回，不冒稱本 worker 執行 Node。

| 檢查 | 實際讀回 | stdout SHA256 |
| --- | --- | --- |
| Node | `v24.13.1`；exit 0；0.007 秒 | `adc2fc6c2cfc7713e5d938152d45594a33c82a28857fb99667a5a5388c399e1a` |
| ledger | 53 項、pass 53、fail 0、cancelled 0、skipped 0、todo 0；exit 0；46.535 秒 | `97d3c77460448d1a937521a4b186709c3adc24ccbc20d1af6e50a2153c210b51` |
| 專案檢查 | `jcv-ops checks PASS`；Python／shell／Node 語法通過，六組隔離測試均 OK；exit 0；16.483 秒 | `ced3219c8f7688a09d29ea9fb14584dcbf01b64b92f88796ad39dbfd20bad4ea` |

Node／ledger stderr 均空，SHA256 `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`；專案 stderr 是 unittest 正常報告，所有組別 OK，SHA256 `485a66b523760add989d3a446bab622b12fd53f4903cff3f95258eb4b2351bd5`。專案語法檢查涵蓋 `.py=47`、`.sh=6`、`.mjs=2`。主流程、ledger、projection 測試使用的是候選 bytes 與另加的合成 fixture，不是正式市場資料或正式服務驗收。

失敗前同一入口是 53 項中 16 過、37 失敗；只補 QA 歷史檔、未改 runtime 或測試後，現在 53 項全過。候選 tar SHA 仍為 `51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0`；控制清單 SHA 仍為 `3b9615d3e39b7da3b0af65b4b764e8d88f6736ae88b6fd10dc048c97cb44f32f`。原失敗收據保留，沒有被成功收據覆蓋。

### 提交前秘密掃描與範圍

本 worker 在開發機以 Python 對本任務 18 個待提交原始檔／收據檔，以及候選 tar 的 1,386 個一般檔案，執行明確秘密簽章及字面憑證模式掃描：private key、GitHub token、AWS access key、Google API key、長字面 credential、JWT；命中 0，沒有輸出任何值。收據 `.tmp/ops11-secret-scan.json`。本機沒有 `gitleaks`，所以不宣稱執行過 gitleaks 或完整 Git history 掃描；這筆是本次候選與待提交內容的有限規則掃描。

只提交 `imap-ledger/` 與本收據；`.tmp/` 內封包、原始收據、QA、掃描結果與 reviewer brief 全部留在本機，不進 Git。Git index、commit、Herdr status 與 reviewer 程序均依最新執行邊界交外層處理。本 worker `git diff --check` 通過。

第一輪 reviewer brief 在 `.tmp/ops11-review-brief.md`；需先提交，再用 fresh Claude `claude --permission-mode plan` 互動子程序審查 `main...HEAD` 的任務差異、凍結候選與操作來源。main 在任務開始後已有其他任務進入，不能把 `git diff main HEAD` 顯示的基底新增檔案差異誤認為本任務刪除；本任務不合併或 rebase 共享分支。

此時尚未開啟 reviewer、沒有 review round 紀錄，也尚未 stage、追加 allowlist、啟用服務或產出正式報告。這筆離線通過不代替原生 unit 合併值、首日盲點報告／du、主流程下一次自然排程、正式事件匯出與 GitHub 備份讀回；不 ready。

## 2026-11-15 22:34 Asia/Taipei：離線測試失敗已定位為 QA 缺件，已補件待外層重跑

正式帳本仍未安裝，首日報告尚未產生；本次只修開發機 QA 材料。本人不需重新核准部署，下一步由 Assistant 外層代跑原 `outer-checks.py`，通過並讀回後才進提交、獨立 review 與 stage。

### 外層失敗收據（保留，不算通過）

Assistant（t2d）22:27 在開發機執行原檢查入口，收據 `.tmp/ops11-check-receipts/20261115T142747Z-5d050ad4/`：

- `node --version` exit 0，讀回 `v24.13.1`，符合 >=22。
- ledger tests 53／pass 16／fail 37／skip 0，exit 1；開始 `2026-11-15T14:27:49.337645+00:00`，耗時 2.798 秒。
- `ledger-stdout.txt` SHA256 `072762481bc3081b07793ddc3bca0d559ead94e500639c8561b419edc9e089f9`；stderr 空。`scripts/check.py` 因前項失敗尚未執行。
- 9 項 `ENOENT` 與 28 項 `G-ENG-02: missing or ambiguous adopted approval`。尚無 staging／allowlist／unit／wrapper 變更。

### 原因、實際修正與讀回

`ledger/fixtures.mjs` 呼叫 `test/core-fixtures.mjs` 的 `syntheticApproval()`，需要複製歷史 research 目錄，再讀 `research/approvals/2026-10-09-a.json`。QA 原先只有正式候選需要的 research 閉包，缺了歷史測試材料；該函式先把暫存 root 存入共用變數才讀 approval，第一次缺檔拋錯後，後續案例共用這個尚未組好的 root，因此找不到採用核准。失敗堆疊與原始碼可對應兩類錯誤，沒有改測試或放寬核准 gate。

已由同一個 `4330349` 補入 QA 專用的七檔：`research/approvals/2026-10-09-a.json`、`2026-10-09-a-dates-v2.json`；`research/judgment/2026-10-08-legacy929.json`；`research/proposals/2026-10-09-headlines.json`、`2026-10-09-periodend.json`；`research/reviews/2026-10-09-headlines-codex-review.md`、`2026-10-09-rubric-v2-codex-review.md`。以上路徑均相對 `lecture/新手投資講座/industry-map/`。

同步修正 `imap-ledger/build-bundle.py`：QA 複製候選 bytes 後，只補缺少的歷史 research 材料；禁止任何 QA 支援檔覆寫不同的 runtime bytes，並在材料準備後逐項重核 manifest。現有 `owner-rulings.jsonl` 與所有正式 research／程式都保留候選 bytes；沒有用移動中的 HEAD 取代它們。

本 worker 實跑 Python 重新組包至 `.tmp/ops11-release-qa-fixed/`；與原候選的 tar SHA256 均為 **`51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0`**，manifest 仍是 `b3e8838425542c544a6f36751aa37ef8f57d7d5feb295c4c876b28c0f61df677`。七檔以新增方式補到原 QA；原 tar／payload 未寫入。已逐項核對 QA 與 payload 的 1,385 項 SHA，以及 a 核准／日期續版／judgment 的 12 次引用 SHA（6 個不同參考檔），全部符合。Python AST 檢查通過；尚未由本 worker 執行 Node。

本機修正收據 `.tmp/ops11-qa-approval-repair.json` 保留每個補件的來源 SHA／大小、失敗計數、重建 SHA 與靜態讀回；`.tmp/ops11-release-4330349/qa-support-receipt.json` 記錄完整 QA 額外材料。不把靜態檢查當成 Node 測試已通過，也尚未證明正式安裝／每日執行。

`build-bundle.py` 新 SHA256 `74c65cdd41d017a6e6b6f5e3133ad64f160291571a112204a646b39bc869179c`；控制清單 `.tmp/ops11-control-manifest.json` 新 SHA256 **`3b9615d3e39b7da3b0af65b4b764e8d88f6736ae88b6fd10dc048c97cb44f32f`**。它取代下方歷史控制 SHA；後續命令的 `--expected-control-sha` 已更新，正式操作原始碼與 assets 沒有改動。

### 下一個外層命令（原入口，不連正式機）

cwd：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task`

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-checks.py
```

會更新 Herdr status，並新增 `.tmp/ops11-check-receipts/<時間>-<唯一碼>/` 及其合成測試暫存檔；依序跑 Node 版本、53 項 ledger 測試、`scripts/check.py`，失敗即停。不改正式機、候選 tar、Git index 或憑證。需回傳新收據目錄，逐項讀回才算通過；尚不執行 stage。

## 2026-11-15 22:21 Asia/Taipei：外層回復點已保存並核對，下一步為開發機離線檢查

本人 22:08 在外層執行 `python3 -B imap-ledger/outer-backup.py`；本 worker 只讀回現有收據，未重新 SSH。收據目錄：

```text
/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/.tmp/ops11-backup-receipts/20261115T140853Z-ed616fce
```

| 項目 | 已核對讀回 |
| --- | --- |
| sshExitCode／stderr | `0`／空；stderr SHA `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| stdout SHA256 | `9e090e2cb6bb4a6c94c3b488bb7c8c3a2a57d18494940a98acc75e16ee3a38e9`，實際檔案重算符合 |
| 實際 probe source SHA256 | `904d0d818552ac455153419d3d8a5485284840b341fae69d60e3796449100b50`，與 receipt/source.py 及目前工作樹原件一致 |
| 共用環境 check | Assistant 外層 `PASS`，revision `136`，state SHA `28704946120cef55250b49e6f0af47a219a2ef69b6b8ae01691b5a44bb43f7b5` |
| 正式回復點 | `/opt/jcv-imap/backups/ops11-20261115T220854+0800-34a1de4e` |
| 正式收據時間 | `2026-11-15T22:08:54.891258+08:00`（台北） |
| 原封包與 runtime | `previousApprovedTarSaved=true`、`runtimeChanged=false`；program 仍是核准基底 `7ac2b616…65291` |
| 控制檔 | 13 檔已保存 owner／mode／SHA；ledger service/timer、export service/timer、ledger.conf 共 5 個預期不存在項均已記錄 |
| allowlist 原件 SHA | `21b7ea36bbacca5a87141b381c29de32468ca3a59f8114f182b7f1f60e2cacf9` |
| 現場 imap-admin 原件 SHA | `0e6de078e2b4a06ebdc16d4e970f7eba922b6af947d240517591f343ec89c577` |
| wrapper SHA | `468947ede9902894537b2d50e0b78031f6f4cb97282ecf4cf6ae8a9d72def17f`，與 15:43 預檢相同 |
| site／latest | current `releases/20261030-2000-df56be70`；site status SHA `6664643fa2d1b9873db1a27af902d86bc649955732676d3c172ca1bbef3917ce`；latest SHA `d1c2401fc5d98c547e0b0d134c8a6894c88c8e62f48a3bd2774d8d80ac34a7b2` |
| 主流程下次 | `Mon 2026-11-16 07:10:00 UTC`，即週一 11/16 台北 **15:10**；timer enabled/active |

這筆只完成回復點保存；尚未 stage、追加 root allowlist、改 helper、啟用帳本或執行 daily。既存 `STOP / G-DATA-03` 仍由 JC-51 處理，本任務不修復。

### 送 Node 前的 QA 材料修正（候選 tar 不變）

本 worker 靜態核對發現 QA 副本原先缺少 `industry-map/test/core-fixtures.mjs` 與 `docs/specs/imap/reviews/2026-10-09-p2-claude-review.md`，因此沒有送出會立即缺檔的 Node 命令。已從同一個 `4330349` 加入 QA 專用 test/fixtures 與必要 review fixture，並同步修正 `build-bundle.py` 的 QA 產生步驟；它們沒有進入正式候選 tar。缺件紀錄保存在 `.tmp/ops11-qa-preparation-negative.json`。

`.tmp/ops11-qa-static-validation.json` 已核對 57 個模組、219 個相對 import、1,385 項 QA runtime/dependency bytes；候選 tar SHA 仍為 `51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0`。Node 尚未執行，以上只證明 QA 材料閉合。

新增外層檢查入口 `imap-ledger/outer-checks.py`，SHA256 `7f14d82722963cf3c9754895fffbf95d419b26f6d49376440ad6f1584ab7b014`。由於 QA 製作工具與檢查入口更新，控制檔清單已重新凍結為 `.tmp/ops11-control-manifest.json`，SHA256 **`135f14d8d7d0d0c743ca7c24766ee827217c0760baef9b706cef44ea822e1858`**。先前草稿的 control SHA 已被此值取代；舊值會被 client 拒絕，不能略過檢查。

### 下一個外層命令（只在開發機跑，沒有 SSH）

cwd：

```text
/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task
```

完整命令：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-checks.py
```

此命令依序執行 `node --version`（要求 >=22）、候選 QA 的 `ledger.test.mjs`／`activation.test.mjs`／`projection.test.mjs`，再執行 `python3 -B scripts/check.py`。先核候選 tar／manifest 及 QA 全部 runtime bytes；只在開發機執行，未取得第一項成功結果就不進下一項。任何失敗停止，stdout／stderr／exit／elapsed 保留，不把失敗或 skip 算通過。

會寫入／變更：

- 更新 Herdr status 為「回復點已保存，執行離線驗收」（38%，預估 18h）。UI 更新失敗不取代實際檢查收據。
- 新增本任務 `.tmp/ops11-check-receipts/<UTC時間>-<唯一碼>/`，包含每項 stdout、stderr、exit code、時間及 SHA；合成 fixture 的暫存目錄也限制在該次 `tmp/`，並以 `IMAP_FINMIND_ENV_FILE` 指向不存在的合成測試路徑。
- Node 測試可能在 QA 副本的 `.tmp/` 產生合成投影；不改正式候選 tar、Git index、正式機、研究 canonical 或現有憑證。此步不會執行 npm install/build、行情或正式 publisher。

請回傳新增的收據目錄。stdout 的 `CHECK_COMMANDS_EXIT_ZERO_NEEDS_REPORT_READBACK` 只表示三條命令 exit 0；還需本 worker 逐份讀回 tests/fail/skip 才能算驗收通過。timeout/非零時先停，不直接送 stage。

### 後續部署命令的實際參數（仍須 checks／commit／獨立 review 通過）

回復點固定採用 `/opt/jcv-imap/backups/ops11-20261115T220854+0800-34a1de4e`，不再使用早稿 `<POINT>`。三個正式步驟分開執行、逐筆讀回；此刻都尚未執行：

```sh
python3 -B imap-ledger/outer-operate.py stage --restore-point '/opt/jcv-imap/backups/ops11-20261115T220854+0800-34a1de4e' --expected-control-sha fb0ca4d75f6a8224499cee555b84dae7bc1c4b8968052595ecdad90fed86442a
python3 -B imap-ledger/outer-operate.py activate --restore-point '/opt/jcv-imap/backups/ops11-20261115T220854+0800-34a1de4e' --expected-control-sha fb0ca4d75f6a8224499cee555b84dae7bc1c4b8968052595ecdad90fed86442a
python3 -B imap-ledger/outer-operate.py daily --restore-point '/opt/jcv-imap/backups/ops11-20261115T220854+0800-34a1de4e' --expected-control-sha fb0ca4d75f6a8224499cee555b84dae7bc1c4b8968052595ecdad90fed86442a
```

需要撤線時的實際命令：

```sh
python3 -B imap-ledger/outer-operate.py rollback --restore-point '/opt/jcv-imap/backups/ops11-20261115T220854+0800-34a1de4e' --expected-control-sha fb0ca4d75f6a8224499cee555b84dae7bc1c4b8968052595ecdad90fed86442a
```

上述命令會寫入的正式控制檔／資料根、gate 範圍、排程保護、回退與保留事件規則，沿下方部署草稿。任何 JC-51／其他維運造成的 program 或控制檔 drift 都應停下，不能用此回復點覆寫較新工作。這份文件與 `imap-ledger/` 目前仍待外層 Git 提交；Node checks、Claude 同 head 獨立 review、正式安裝與驗收尚未完成，不 ready。

## 2026-11-15 18:30 Asia/Taipei：候選封包及外層操作草稿已產生，尚未部署

**歷史草稿，禁止照抄：本節含 `<POINT>` 的四條命令與33498控制清單已失效，只保留當時設計與產物。實際執行請用上方「後續部署命令的實際參數」及最新受審清單；仍須逐步讀回。**

本節是工作樹內實際產物與外層執行草稿。正式機仍未變更；本 worker 未執行 Node、SSH、Herdr status 或 Git 寫入。所有外層命令均先停止於一次操作的讀回，不串接自動部署。時間窗拒絕以 WAIT_WINDOW／exit75 另處理：watchdog_window 等下一分鐘重試相同動作（避讓分鐘內仍會等待），不撤線；window_expired 停止新的派送、保存現況與收據並通知 Assistant 安排後續安全窗口，不改截止或自行撤線。其他實際錯誤才依原規則保留收據；stage／activate 已動控制檔時執行下面的撤線命令。

### 本機產物與檢查

| 項目 | 實際值 |
| --- | --- |
| 核准來源 | `43303490175a6f33727d6f8b886aea42bc1aef63` |
| 候選 | `.tmp/ops11-release-4330349/program.tar`；21,463,040 bytes |
| 候選 SHA256 | `51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0` |
| 候選 manifest | `.tmp/ops11-release-4330349/bundle-manifest.json`；SHA256 `b3e8838425542c544a6f36751aa37ef8f57d7d5feb295c4c876b28c0f61df677`；1,385 項 |
| 控制檔清單 | `.tmp/ops11-control-manifest.json`；SHA256 `33498d13f5dd3f3f6bd1859b23498a0d8f1e9a444b98dfe2c1acf5e43eb0116a` |
| 原封包／撤線版本 | `7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291`；原 tar 仍在 `/home/chenkuichen/.local/share/jcv-imap-v351-20261029/pipeline-code-r2.tar` |
| 製作工具 | `imap-ledger/build-bundle.py`；只用 Python／Git 讀取，不執行 Node 或 npm |

候選保留原包 1,366 項中的 1,364 項完全相同，只以核准 commit 的原始 bytes 替換 `pipeline/run-live.mjs`、`lib/snapshot-validation.mjs`，新增 ledger 16 項與 schema 3 項。依賴、calendar、research、renderer、publisher 及其他主流程程式不變；這是混合既有核准基底的 O1 closure，manifest 的 `o1Extension` 明列來源與例外，不宣稱全包都等於 repo HEAD。`run-live` 另傳 `failureMessage`，但保留的 publisher 仍依原介面處理，沒有順帶更新失敗處理、研究或 G-DATA-03。

實跑 `python3 -B imap-ledger/build-bundle.py ...` 成功；相對 import 191 個有對應檔。以另一輸出目錄重建，兩份 tar SHA 完全相同。Python AST 全檔語法檢查與 `bash -n imap-ledger/assets/wrapper` 通過。`python3 -B imap-ledger/test_export.py` 五項隔離檢查通過：原 bytes／增量去重／輔助 sourcePath、dangling writer 不移除、hash 篡改與 symlink 拒絕、假秘密拒絕、兩次掃描間 writer 變動拒絕；均只寫任務 `.tmp/`。

`.tmp/ops11-gate-validation.json` 記錄 repo 版 gate 對實際 tar 的負／正檢查：原 gate 以 `scope` 拒收；只追加候選需要的 ledger 精確路徑後，1,385 項逐檔檢查通過，未核准 ledger 路徑及 `.env` 仍拒收。這是 repo 模板的離線檢查，尚未證明正式 root helper 相同。真正 stage 會使用回復點保存的現場 helper bytes，只在 `bundle_path` 插入 16 個精確 ledger 路徑，保留其他邏輯，並用現場 `verify_manifest` 再驗；形狀或 API 不符即停。

### approved-bundles 條目（提案，禁止整份覆蓋現場清單）

`.tmp/ops11-release-4330349/approved-bundles-entry.json` 依既有 schema 準備：

```json
{
  "schema": "imap.approved-program/v1",
  "bundleSha256": [
    "7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291",
    "51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0"
  ]
}
```

現場清單可能還有其他 SHA／欄位，因此 `stage-program.py` 只追加新 SHA，完整保留其他原值；以保存的現場 SHA 擋掉併發變更。實際現場清單尚未完整讀回，由第一個外層回復點操作驗 schema、原封包仍在清單及保存原件。不可把提案檔直接 `cp` 到正式機。

### 第一個需要外層執行的命令：保存回復點

執行端是 **開發機 jcv-code-dev**，cwd 固定為：

```text
/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task
```

完整命令（一次執行，無需另組 SSH／redirect）：

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task/imap-ledger/outer-backup.py
```

會執行／寫入：

- 先由外層執行現役 `shared-context.py check`，並核 CLI 的 revision／SHA 與共用頁前後一致。18:21 本 worker 讀到共用頁已升為 revision **136**／state SHA `28704946120cef55250b49e6f0af47a219a2ef69b6b8ae01691b5a44bb43f7b5`，因此先前外層 revision 135 PASS 不當成本次新的驗證。這一步只依既有 check 建必要鎖檔，不改共用頁或 state。
- 更新 Herdr status 為「候選封包已備妥，保存正式回復點」；這是外層執行的 Herdr 狀態寫入。UI 更新若失敗，備份仍有獨立收據。
- 沿既有 Google SSH key、固定 host key alias、`sudo -n python3 -I -B -` 入口執行 `save-restore-point.py`；驗正式 metadata、program／wrapper／完整 manifest closure、無 writer、無 `.writer`、核准清單含原 SHA、磁碟 reserve，取得既有 deployment/run kernel locks，絕不刪鎖。
- 正式機只建立 `/opt/jcv-imap/backups/ops11-<台北時間>-<唯一碼>/`（root:root、0700），保存 program tree、current target、wrapper、root adapters、approved-bundles、active-judgment-id、相關 unit／drop-in、已存在的非秘密 ledger.conf、原 owner／mode／SHA／缺件表及 timer 狀態。前一個 approved tar 若在 accepted/ 且 SHA 相符也保存；若沒有，收據明列 `previousApprovedTarSaved=false`，原 release 與完整 program 備份仍保留，原 exact tar 仍在開發機。
- 開發機只新增本任務 `.tmp/ops11-backup-receipts/<UTC時間>-<唯一碼>/`，保存 check stdout/stderr、SSH stdout/stderr、實際腳本、transport.json。沒有 service start/stop、program/site 切換、設定或市場資料寫入，不讀 `/etc/jcv-imap.env`。

`save-restore-point.py` SHA256 `904d0d818552ac455153419d3d8a5485284840b341fae69d60e3796449100b50`；`outer-backup.py` SHA256 `8c43bba300c4d119420c96a7ccca0356a5c326a666a94e1ba92be8e3cc9b3b55`。請回傳此次新增的本機收據目錄與 stdout；必須 `sshExitCode=0` 且有完整 `receipt.json`，再採用其中 `directory` 作以下 `<POINT>`。不要猜 POINT。若 source／program／wrapper 因 JC-51 或其他人前進，會停在 drift，不覆蓋、不接管。

窗口限制：避開 watchdog 的 :04–:06、:34–:36，已有 kernel lock 就停；不晚於週一 11/16 **15:00 台北**啟動變更，為 15:10 主流程保留十分鐘。失敗或逾時保留已產出的目錄，不重試／清鎖，先讀收據。CHECK 未 PASS 時不連正式機。

### 後續外層命令草稿：先檢查與審查，逐步讀回後才變更

以下 cwd 均為上述任務工作樹；`<POINT>` 必須換成第一步成功回傳的完整正式機回復點路徑。先跑開發機 Node 的隔離 ledger 檢查，原件是候選 bytes 的 QA 副本，沒有正式資料或真實行情：

```sh
node --test --test-isolation=none ".tmp/ops11-release-4330349/qa/lecture/新手投資講座/industry-map/ledger/ledger.test.mjs" ".tmp/ops11-release-4330349/qa/lecture/新手投資講座/industry-map/ledger/activation.test.mjs" ".tmp/ops11-release-4330349/qa/lecture/新手投資講座/industry-map/ledger/projection.test.mjs"
```

接著由外層跑專案必要檢查（會含 Node），保留完整 exit／fail／skip：

```sh
python3 -B scripts/check.py
```

Git 寫入也由外層做；只包含本任務明確路徑，尚未執行：

```sh
git add -- imap-ledger docs/deploy/2026-11-14-imap-ledger.md
git commit -m 'feat(ops11): prepare pinned ledger bundle and guarded deployment operations' -- imap-ledger docs/deploy/2026-11-14-imap-ledger.md
```

必須先有上述 checks、秘密掃描與 Herdr 指定 Claude 同 head 獨立 review（至多兩輪、major 以上必修），不能把本 worker 的 AST／fixture 檢查冒充 fresh review。review 範圍是本文件與 `imap-ledger/`，以及候選逐檔 manifest／相對 base 的差異；不讀實際帳本事件、憑證或其他服務資料。尚未執行 review、reviewed 或 ready。

checks／review 通過且回復點核對後，staging 與 root 核准清單更新命令：

```sh
python3 -B imap-ledger/outer-operate.py stage --restore-point '<POINT>' --expected-control-sha 33498d13f5dd3f3f6bd1859b23498a0d8f1e9a444b98dfe2c1acf5e43eb0116a
```

這會傳送 exact tar，在正式 `/opt/jcv-imap/incoming/` 驗 SHA、member/type/size、逐檔 manifest、相容基底差異及現場 gate。只新增 `/opt/jcv-imap/releases/51baaa55...255bb0/`、`accepted/<完整SHA>/bundle.tar`、回復點的 `staged.json`，並原子追加 root allowlist 及 helper 的精確 ledger path 白名單。program current、site、units 和主流程不啟動；不走會 rebuild 的 legacy `deploy-bundle`。回讀 `STAGED_PINNED_NOT_ACTIVATED`、helper/allowlist SHA 與 current 未變後才往下。

啟用命令（同一個 reviewed control SHA）：

```sh
python3 -B imap-ledger/outer-operate.py activate --restore-point '<POINT>' --expected-control-sha 33498d13f5dd3f3f6bd1859b23498a0d8f1e9a444b98dfe2c1acf5e43eb0116a
```

會寫入的控制檔與資料目錄：

- `/etc/jcv-imap-ledger.conf`（root:root 0600，只有三個 root 路徑）。
- `/etc/systemd/system/jcv-imap.service.d/40-ops11-ledger.conf`（只新增 EnvironmentFile；保留原 User/Group、30min timeout 與排程）。
- `/etc/systemd/system/jcv-imap-ledger.{service,timer}` 與 `jcv-imap-ledger.service.d/20-ops11.conf`：jcv-imap、0077、PATH、PrivateNetwork、NoNewPrivileges、ProtectSystem/Home、兩個 ReadWritePaths、FinMind／nginx InaccessiblePaths；00:05 Asia/Taipei、Persistent。
- `/opt/jcv-imap/bin/export-ledger-events.py` 與 `/etc/systemd/system/jcv-imap-ledger-export.{service,timer}`：jcv-imap、0077、PrivateNetwork、唯讀來源，只開 export root 寫入；00:15 與開機 15min 補跑，daily 未收尾／writer busy 才暫時重試，秘密或 hash 等永久錯誤不無限重試。
- `/var/lib/jcv-imap/{prediction-ledger,ledger-exports}` 與 `/var/lib/jcv-imap/runs/ledger-failures`：新建 owner jcv-imap:jcv-imap、0700；已存在即停止供核對，不清空或 chmod 舊資料。
- `/opt/jcv-imap/bin/run-production.sh`：只在現場原命令加 `--ledger-root "$IMAP_LEDGER_ROOT"`，原參數完整保留；新 wrapper SHA `bd91011431b1ccaf62fa00e163c37b63cb4fec3cca43fcdf4d0c79ee148ccdf0`。
- `systemd-analyze verify` 與兩個 calendar 檢查通過後，才原子切 program current、daemon-reload、enable --now **兩個新增 timer**。不 start publisher、不改 site/current／payload／route／auth／quota。Persistent／OnBoot timer 可能立即啟動 offline ledger 或 export，這是正式執行，結果仍須下一步驗收。

手動一次 daily 與 export 驗收命令：

```sh
python3 -B imap-ledger/outer-operate.py daily --restore-point '<POINT>' --expected-control-sha 33498d13f5dd3f3f6bd1859b23498a0d8f1e9a444b98dfe2c1acf5e43eb0116a
```

會實際啟動兩個新增 oneshot；保存 FinMind counter 前後 SHA、首日 report path／hash／摘要、du、合併 unit、下次 timer、CPUUsage／cgroup MemoryPeak／時間戳。只輸出報告日期、狀態、獨立樣本與 externalCalls，不回傳內部事件全文。`G-DATA-03` 既存 STOP 下可產生 `interrupted`，不能要求 complete 或補抓原件。cgroup MemoryPeak 不冒充單一 Node peak RSS；旁路專用資源與未來自然 full 尚待觀察。匯出只追加白名單內容定址事件與輔助 sourcePath，兩次集合／bytes／根目錄版本一致後才原子發布 `ledger-exports/batch-.../`，保留來源、舊批次及失敗暫存。

所有操作的開發機 transport receipt 都新增於 `.tmp/ops11-operation-receipts/<唯一碼>/`，正式收據寫入該 POINT。exit 124 表示 client timeout，不能推論遠端已停止；先讀原件與現場，不重新送同一寫入操作。

### 回復指令：撤帳本，保留事件與當下地圖 payload

stage 或 activate 有改控制檔而任何必要檢查失敗時，外層在確認 writer 已收尾後執行：

```sh
python3 -B imap-ledger/outer-operate.py rollback --restore-point '<POINT>' --expected-control-sha 33498d13f5dd3f3f6bd1859b23498a0d8f1e9a444b98dfe2c1acf5e43eb0116a
```

〔歷史文字更正：當時實作仍會systemctl stop服務，以下「不殺writer」說法與程式不一致；第十輪已改成等服務自然結束、只停timer，見本收據最新段。〕會停用兩個新增 timer，等 ledger/export 的 MainPID 為零；不殺 writer、不移除 `.writer`。核對現場 control 仍等於本次安裝或原備份 bytes，防止覆蓋 JC-51／其他維運修改；恢復保存的 wrapper、allowlist、helper、設定與 unit 原件，刪除的只會是本次明確新建控制檔。切回原 program `7ac2b616...65291`（兩個舊 runtime 檔恢復、新版旁路不再呼叫），daemon-reload，讀回原 timer 與切換前後 site SHA 一致。保留 prediction-ledger、failure、export、全部 release、backup、暫存與 journal；不走會回滾地圖 payload 的 legacy `rollback`。

若 rollback 發現 foreign program／helper／wrapper／控制檔或 source drift，就停止並保留；不得覆蓋新狀態。最短告警命令（只在真實失敗發生後由外層執行，body 用實際固定原因碼）：

```sh
/home/chenkuichen/.local/bin/herdr-task alert 'OPS-11 部署停止' --body '實際失敗步驟與固定原因碼；原件已保留，請讀本任務收據。'
```

### 未證明與交件邊界

Node／完整專案 checks、獨立 review、正式回復點、實際 root helper patch、unit verify/calendar、安裝與 daily/export、首日報告／du／counter 零增量、下一次自然 publisher、新採用／二十日結果、P4 私人 repo 收件／PR／GitHub 重新下載驗 SHA、乾淨主機還原與 per-process RSS，均未完成或尚未證明。匯出收據固定 `backupSuccessful=false`；P4 必須沿 JC-49 一般 PR 收件與遠端讀回，O1 不在正式機放 GitHub 登入。今晚草稿完成不等於正式部署或 ready，尚未發 proof／開 PR／push／合併。

## 2026-11-15 15:53 Asia/Taipei：核對 Assistant 外層正式機唯讀收據

本 worker 直接讀取 Assistant（t2d）外層代跑留下的 `.tmp/ops11-native/20261115T074338Z-31ed98fd/`，未重新連正式機。`transport.json` 記錄 `sshExitCode=0`、target IP `34.80.207.76`、本機 identity 為 `jcv-code-dev`／`serious-courage-498515-g0`；stdout SHA256 為 `6fc2eb12f56db094ed3ce92182566abef66e47b712133dad579dbd00708d14c8`，與 transport receipt 一致。stdout timestamp `2026-11-15T07:43:40.284942+00:00`（台北 15:43:40）；目錄名稱 timestamp 為 `20261115T074338Z`。

核對到的部署前現況：

- guest metadata 是 `jcv-dev`／`jcv-dev-joyce-20260605`／instance `6713727124463636319`；program current 是 `/opt/jcv-imap/releases/7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291`，manifest SHA256 `dd9852f1713cc4f44499971af98c3a7e0fd3b74e303829bb2c12cc083a033a78`，1,366 項、0 mismatch，source `7322426749e678205681b244a00ddad599c0d286`。
- wrapper `/opt/jcv-imap/bin/run-production.sh` SHA256 `468947ede9902894537b2d50e0b78031f6f4cb97282ecf4cf6ae8a9d72def17f`；執行 `run-live.mjs` 時已帶 `--scheduled --run-date "$imap_run_date" --root "$IMAP_DATA_ROOT" --judgment-bundle-id "$imap_judgment_id"`，但目前沒有 ledger root 參數。
- `jcv-imap` 是 uid/gid 998，資料根 `/var/lib/jcv-imap` 為 owner `jcv-imap:jcv-imap`、0700；site `/srv/jcv-imap/site` 為 `jcv-imap:www-data`、2750，current 指向 `releases/20261030-2000-df56be70`。預測帳本與 `runs/ledger-failures` 均不存在。
- 正式主流程 timeout 30min，service `User/Group=jcv-imap`、`PrivateNetwork=no`，現有 drop-in 為 `30-imap-r026-timeout.conf`。`jcv-imap.timer` active/enabled；下一次 Mon 2026-11-16 15:10 Asia/Taipei，符合避開主流程時段。watchdog timer active。`jcv-imap-ledger.service` 與 `.timer` 均 `LoadState=not-found`。
- `/opt/jcv-imap`、`/var/lib/jcv-imap`、`/srv/jcv-imap/site` 所在 filesystem 實測 total 103,865,303,040 bytes、used 54,879,535,104 bytes、free 48,968,990,720 bytes（約 45.6 GiB）。沒有 IMAP path 的 kernel lock；`.writer` 不存在；`raw/*.json.gz` 364 個。
- `/var/lib/jcv-imap/runs/latest.json` SHA256 `d1c2401fc5d98c547e0b0d134c8a6894c88c8e62f48a3bd2774d8d80ac34a7b2`，讀回 `status=STOP`、`reasonCode=G-DATA-03`、runDate `2026-11-14`、scope `full`。這是部署前既存狀態，只記錄、不在本任務修復。
- service 最近一次 start 為 Sat 2026-11-14 10:00 Asia/Taipei，exit status 2；這是週六主流程執行，不能視作帳本驗收。

Assistant 外層表示以上輸出來自已核准唯讀 probe。原始 `transport.json`、`stdout.txt`、`stderr.txt`、`probe.py` 保存在任務 `.tmp/ops11-native/`，不提交 Git。正式機尚未變更，正式回復點尚未保存；在製作/送出任何候選封包或變更前，仍需依交接單再保存現場 current、wrapper、unit/drop-in 與非秘密設定的完整原件及 SHA。

## 2026-11-14 21:29 Asia/Taipei：採用 Assistant 外層代跑 IP，取消舊補查

本 worker 於 21:29 收到並記錄 Assistant（t2d）的外層唯讀代跑結果；代跑命令如下，精確起訖時間未提供，21:29 是本 worker 接收後記錄的時間：

```sh
gcloud compute instances describe jcv-dev --zone asia-east1-b --project jcv-dev-joyce-20260605 --account joyce.lee@cctech-support.com
```

| 欄位 | Assistant 外層代跑讀回 |
| --- | --- |
| status | `RUNNING` |
| 外部 IP | `34.80.207.76` |
| 內部 IP | `10.140.0.2` |

以上 IP 與已讀共用環境頁一致；明確標為 Assistant 外層代跑，不冒稱本 worker 親跑。依 Assistant 指示，本 worker 已取消仍掛著的 IP 補查等待，工具讀回 `Script terminated`，不再為這項重送核准。下一步沿既有 O1 SSH 入口核對 guest metadata 與 IMAP 現場；尚未執行正式變更。

本機已備妥但尚未執行的唯讀腳本 SHA256：`ops11-native-preflight.py` 為 `83fac7e9434bc203a77f1343c2eac954fa5e7385dc4b21b7731b50d7063a362b`；`ops11-read-native.py` 為 `cabf634e7f92053d30c0389a40f265e1c9343cd46681e9f489c97164abb6cbbb`。兩者只在本任務 `.tmp/`，輸出收據也留在該處，不列入提交。

## 2026-11-14 21:02 Asia/Taipei：雲端 VM 識別已讀回，補查 IP 待核准

前節的工具核准已生效，`gcloud compute instances describe` 完成並讀回 exit 0；stdout 如下：

```json
{
  "id": "6713727124463636319",
  "name": "jcv-dev",
  "status": "RUNNING",
  "zone": "https://www.googleapis.com/compute/v1/projects/jcv-dev-joyce-20260605/zones/asia-east1-b"
}
```

名稱、project、zone 與 instance ID 符合既有 O1 目標。前一筆欄位指定沒有帶出網路介面的 IP，因此已修正為下列唯讀補查，待工具核准後再取得結果：

```sh
gcloud compute instances describe jcv-dev --account=joyce.lee@cctech-support.com --project=jcv-dev-joyce-20260605 --zone=asia-east1-b --format='json(name,id,status,zone,networkInterfaces)'
```

此節只證明雲端 API 的 VM 識別，尚未讀回 guest metadata 或 IMAP 現場。前節詢問核准卡是否送達的停點，已由第一筆查詢實際執行解除；共用環境 PASS 仍是 Assistant 外層代跑。正式機未修改，回復點、首日報告與 `du` 仍未產生。

## 2026-11-14 20:32 Asia/Taipei：第二步雲端唯讀查詢仍待工具核准

本回合已送出下列沙盒外唯讀查詢，截止 20:32 尚未取得 stdout、exit code 或執行完成收據；工具仍回報等待中。未把「已送出」當成正式機身分已驗證，也未進行 SSH 或任何正式機修改。

```sh
gcloud compute instances describe jcv-dev --account=joyce.lee@cctech-support.com --project=jcv-dev-joyce-20260605 --zone=asia-east1-b --format='json(name,id,status,zone,networkInterfaces.networkIP,networkInterfaces.accessConfigs.natIP)'
```

- 本 worker 已將 Assistant 外層代跑 PASS 提交為 `a0cb80f`，不再重跑或為 `check` 提權。先前被中斷的等待已不存在，沒有把它當成親跑 PASS。
- `git -C /home/chenkuichen/app/jcv-courses rev-parse HEAD` 本次讀回 `e1f016b2eb1a3e830e5443cdd2edcf2604825849`；`git diff --stat 4330349 HEAD` 只列每日收件／讀回工具及其文件、測試共七檔，沒有改原有主流程。部署來源仍以本任務核准的 `4330349` 為準，尚未產生候選包。
- 已依任務規則回報核准等待異常；`herdr-task feedback` 讀回 `Already filed: https://github.com/eliasstravik/shepherdr/issues/1014. Nothing to do. Carry on.`，未自行新增 issue。
- Herdr 狀態已更新為「需確認正式機查詢核准卡是否送達」，並以問題卡詢問是否看得到這筆核准。尚未收到答覆。
- 正式機回復點仍未建立，因為沒有收到第二步的現場讀回；沒有需要回退的正式變更。首日報告、事件匯出與正式 `du` 均尚未產生，任務未 ready。

## 2026-11-14 20:03 Asia/Taipei：採用 Assistant 外層代跑 PASS，續做唯讀核對

Assistant（t2d）於本任務對話回報：先前沙盒外 `check` 等待超過三十分鐘且沒有背景程序，已由外層直接執行 `python3 /home/chenkuichen/.config/jcv-development/shared-context.py check`，原樣結果如下：

```json
{"status":"PASS","revision":135,"stateSha256":"6587a1ba15f9d6e03c10341bbecc0abdab1bfa3c943eafb14d5ade8652aacb89"}
```

此筆明確是 **Assistant 外層代跑收據**，不是本 worker 親跑的 PASS；代跑的精確時間未提供。本人再由 Assistant 確認繼續原核准部署，並指定不再為 `check` 提權。20:03 本 worker 重新讀取的共用環境頁仍列 revision 135 與同一 state SHA256，據此續做第二步；正式 live metadata 仍須另行讀回。

前一個續做回合在送出 Herdr status 時等待一小時，由 Assistant 中斷；Assistant 回報沒有指令或核准程序在跑。本 worker 此刻 `git status --short --branch` 讀回 `## task/11-task`，沒有未提交變動；未把中斷中的命令當成已執行，也尚未連正式機。

## 2026-11-14 17:16 Asia/Taipei：前置檢查等待執行核准

本窗口尚未連正式機、部署或啟用帳本；首日報告位置尚未產生。停在交接單第一步，沒有把未完成的環境檢查當成 PASS。

### 本機指令與讀回

| 指令 | 本次讀回 |
| --- | --- |
| `pwd -P` | `/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-11-task` |
| `hostname` | `jcv-code-dev.asia-east1-b.c.serious-courage-498515-g0.internal`；僅本機 hostname，未以 live metadata 驗身分 |
| `git status --short --branch` | `## task/11-task`；tracked 工作樹原本乾淨 |
| `git rev-parse HEAD main` | 兩者均為 `34b8cae096ff52e635956c33ce54dfd0fe397bbb`（本窗口開始時） |
| `python3 /home/chenkuichen/.config/jcv-development/shared-context.py check` | 沙盒內 exit 3：`shared-context: fail-closed: [Errno 30] Read-only file system: '/home/chenkuichen/.config/jcv-development/.shared-context.lock'` |
| 同一個 `check`，以 `sandbox_permissions=require_escalated` 重跑 | 已送出工具執行核准，截止本節時間尚無執行結果；不得標 PASS |
| `git -C /home/chenkuichen/app/jcv-courses log -5 --oneline` | 來源 HEAD `4330349`，含 JC-44 `01b424c`、JC-45 `acb4ef1`、JC-47 `1fa36f3` 的合併紀錄 |
| `git -C /home/chenkuichen/app/jcv-courses merge-base --is-ancestor <來源 commit> 4330349` | 上述三個來源 commit 逐一 exit 0 |
| `python3 -B scripts/check.py` | exit 0，`jcv-ops checks PASS`；離線隔離測試，不是正式帳本驗收 |

已讀取共用環境頁 revision 135；它列正式目標 `jcv-dev`／`jcv-dev-joyce-20260605`。本次 check 尚未通過，故這些頁面欄位不是本窗口 live metadata 證據，也未據此執行 VM 操作。

### 本機來源 SHA256

| 檔案（相對 `jcv-courses`） | SHA256 |
| --- | --- |
| `migration/p4-release-readiness.md` | `8d692181d5905f46669ff3fac45f74df843e92644decf0eda1c4f5939aa5d2fa` |
| `lecture/新手投資講座/industry-map/ledger/config.json` | `918e1511eab30d4c841c79969de6aa646a9722359d14e6426e6812646ff2c12e` |
| `lecture/新手投資講座/industry-map/ledger/measurement-approval.json` | `bec4fd526d5677a2cbea92ba9b2f10806d1c836efb7d05a8419eda1aa38c4473` |

### 回復點與回退

- 正式機回復點尚未建立，因為本窗口尚未通過第一步，沒有連線或修改正式機。
- 沒有需要還原的正式 wrapper、unit、program 或資料；本窗口未執行任何回退命令，也未更動共用環境頁。
- 續做入口：取得必要工具執行結果並確認 `shared-context.py check` PASS 後，依原交接單第二步原生讀回現場、確認排程空檔；不以本機 hostname 或歷史正式收據代替。

### 尚未執行／未證明

正式 host／project 的 live metadata、program manifest／逐檔 SHA、wrapper／UID／group、資料與 site 指向、timer／timeout／空間／writer、正式回復點、候選／撤線封包、ledger unit／旁路／每日事件匯出、首日報告與 `du`、FinMind 零增量、下一次自然 publisher、GitHub 事件備份讀回、同 head 獨立 review、proof 與 ready，均未完成。
