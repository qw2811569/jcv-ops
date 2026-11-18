# OPS-23：換季缺財報沿用上季部署

目標是恢復產業地圖的自然發布；只有程式切換或政策 dry-run 通過，均不算恢復。正式機操作一律由 Assistant 外層執行，worker 只在本工作樹準備、測試、核收據。

## 已定案的依據與邊界

- 唯一操作卡：P4 `22c282119efe35981dafadc407ddc4b42430f659` 的 `docs/specs/imap/2026-11-17-filing-carry-activation.md` 一至五節。
- 本人已授權部署與安裝政策。P4 Assistant t1h0 本輪確認，主線後續六個 commit 不要求重打包；正式會遇到的 ledger/store.mjs 差異對平鋪帳本無影響，且不在 carry 實作綁定清單。這是 P4 的部署判斷，不是 worker 的正式機讀回。
- 最新指定時段：原定 2026-11-18 15:10 前完成；11/18 12:45 stage 停止後，Assistant 續令改目標為 18:30 前。P4 操作卡沒有 15:00 截止，原工具的 15:00 是配合舊時程的保護；本次改為當日 18:20 前啟動，仍避開各 publisher 前後十分鐘，且只在每小時 :14–:26、:44–:56 啟動。實際 timer、writer 與安全餘裕仍須現場核對。新工具需外層 checks／新增 xhigh review 通過才可續作。
- 候選 tar：`51b3d69ea3cf3517dde73c3c26a002d0d7cd2419f59831da8f05b3aadea486f2`；manifest：`9c11f4812ead35d90a5835af96ec9fb3a0c5cf2572fee087a5fcbd8bef708d8b`，1406 檔。只部署 mainline-ledger，不部署 monitor 包。
- 回退目標：`07ae0af658019b68c1a71082d4f614be99e1356bc520128795545ace2e00d5d1`，manifest `d95c8432cb0380ad955f0ae3b3753a7d94099db25cb9dda4adb1ee05821f0917`。OPS-11 原回退會退到更舊包，不能當本次回退指令。
- 日曆：OPS-18 `6ea66d9` 指定檔，SHA `02d74876b8c3eb28fecb410b26e571c6707266e7e270ed11917323b5e6e76277`。
- 不改 P4、不改正式原件、判斷或帳本，不覆蓋既有政策、不手動執行 publisher/rebuild，不改任何 timer／服務權限。沿用固定 SSH 參數、metadata 三項身分核對與 stdout/stderr/exit 收據。
- 同一錯誤重試兩次仍失敗即停止，按操作卡回退或維持停止；未知遠端結果先讀回，不盲目重送。

## 執行單位與驗收

| 單位 | 本票檔案／責任 | 前提與正件 | 負件與復原 |
|---|---|---|---|
| U1 | `imap-carry/` 封閉包驗證、固定唯讀 transport | 核 cwd、主機、候選全 SHA、逐檔與 symlink 入口；Assistant 核正式 release、timer、writer、資料根、政策不存在、磁碟 | SHA／身分／owner 漂移即拒絕；不寫正式環境 |
| U2 | 本票備份、stage、activate／rollback 入口 | 每步讀前一步真收據；保存 07ae restore point，驗候選入口後只切候選 release | writer／timer 忙則等；任何未知控制變更即停；不回退 OPS-11 的帳本服務 |
| U3 | 只讀組裝、核摘要、獨立安裝入口 | 原簽核時間有出處；release 與資料根外私有 scratch；三股 carried=true、2026Q2、期限 11/19／11/19／12/3、bindings implementationSha256 相同 | REJECTED／非零即停；正式政策原已存在即停；安裝以防覆蓋、cmp 與 SHA 證明 |
| U4 | 自然排程讀回、收據與 proof | 同一次 attempt PASS、full、非 replay、LOCAL_PUBLISHED；site/current／manifest／頁面同版，三股明示上季 | 不手動重跑；如 STOP 照實記原因。回退只撤本票政策與 release 控制變更，保留歷史 |

`PLAN.md` 保留進度。專案檢查使用 `python3 -B scripts/check.py`；新增部署控制用隔離正負件驗證。固定 transport 的 `--dry-run` 只檢本機封包與來源，不 SSH。正式操作、自然發布與網站畫面均須本輪真收據，不能以 fixture 代替。

## 目前證據與待補

- 本工作樹與主 repo 都沒有 CLAUDE.md／AGENTS.md；依本輪提供的全域規則、brief 與操作卡工作。
- `AI_CONTEXT.md` 已讀，host 是 jcv-code-dev，physical cwd 是本票 worktree；revision 139／state SHA 與 brief 一致。
- shared-context check 引用 Assistant 2026-11-17 20:15 外層 PASS，不是 worker 親跑。每條正式命令仍會自行跑開發端 check，並由遠端核 jcv-dev／jcv-dev-joyce-20260605／6713727124463636319。
- 原始 owner decidedAt：`2026-11-17T03:12:37+08:00`，P4 Assistant session `cecabb9e` 的本人「可以」，回應 03:00:27 的方案 A 詢問；UTC 原始時間戳 `2026-11-16T19:12:37.245Z`。依 P4 Assistant 回傳保留到秒，不拿另一筆約 20:25 的部署核准代替。先前「精確分鐘未取得」已撤回。
- Assistant 已執行 U1，收據 `.tmp/ops23-operation-receipts/20261117T134909Z-76fe93fa/`；transport stdout／stderr SHA 重算一致。native：`expectedBaseline=true`、`policyAbsent=true`，metadata 三項吻合；四 timer active/enabled、五個 service 閒置、無 queued job／`.writer`，磁碟 free `48,455,376,896` bytes（原門檻 2 GiB），Node `v24.13.1`。這是 11/17 21:49 快照，正式每步仍重新查。
- 當次 latest STOP 只列 2883，尚不能單憑這筆推論其他兩股已補齊。組裝若遇原件已有新季列，會保留摘要並回 `stock_changed_requires_assistant_review`、不安裝；交 Assistant 核對與 brief 的差異，不偽造上季標籤。
- U2～U4 尚未在正式機執行；回退可用性尚待本票新 restore point 的 `rollback-check` 收據。

## U1 外層唯讀指令（歷史，已執行）

cwd：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-23-jc-62`。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-23-jc-62/imap-carry/outer-operate.py inspect --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-23-jc-62/.tmp/ops23-control-481cf6a0d4be3c5f92a27cb7694629e34d893ad7229d5f2b22f55ea3154c35eb.json --expected-control-sha 481cf6a0d4be3c5f92a27cb7694629e34d893ad7229d5f2b22f55ea3154c35eb
```

這條命令只准 Assistant 外層執行。先跑開發端 shared-context check，再用固定 SSH／sudo 唯讀核正式 metadata 與指定非秘密狀態；不讀憑證，不啟停服務、不寫正式檔案，只在本票 `.tmp/ops23-operation-receipts/<時間>-<隨機>/` 保存收據。

預期 transport：`sshExitCode=0`、`REMOTE_RESULT_RECORDED`；`stdout.txt` 是 native `PREFLIGHT_RECORDED_NOT_DEPLOYED`，`expectedBaseline=true`、`policyAbsent=true`、`mutationStarted=false`。Assistant 回傳目錄即可，worker 重開原件核 SHA。即使命令成功，writer 正忙、timer 不符、磁碟不足等仍須核對，不能據此直接部署。

`b3e8e98` 本機 5 項測試通過。沙箱全套 Node 子程序卡住，由 Assistant 中斷後外層重跑：HEAD `b3e8e98`、工作樹乾淨、rc=0、`jcv-ops checks PASS`，原件 `.tmp/ops23-outer-check.log`。這不是後續部署工具版本的檢查；後續 checks 一律交 Assistant 外層，不再從沙箱執行。

## U2～U4 目前固定入口

本節是待審的執行卡，不是部署收據。當前控制 manifest SHA：`e3365d0731131e8bb67ee77bbad0953131787f0bceeb6dd318b076f77abb0435`，八份來源精確綁定，任一來源變動即拒絕。新的來源清單包含 U1 入口，所以不要重用上節歷史 manifest。檢查／review 未完成前不啟動正式變更。

所有命令 cwd 都是本工作樹。每條遠端命令會先跑開發端 shared-context check，核 revision 139 與指定 state SHA，再以固定 SSH 參數核正式 metadata。變更只允許 11/18 09:14～18:20 前、每小時 :14–:26／:44–:56 啟動；另避開 publisher 前後 10 分鐘，現場全部 timer 至少留 6 分鐘（操作 3 分＋保留 3 分），native 總執行上限 3 分鐘。它只鎖既有 deployment/run inode，五個 service 必須閒置且無 job／auto-restart，timer、InvocationID 或控制檔變動就停；不建立／刪除 lock 或 `.writer`。

1. **備份（本次已完成，不重跑）**：只新增 root 私有 `/opt/jcv-imap/backups/ops23-*`，保存完整 07ae 程式、accepted tar、root 控制檔與 SHA，政策須不存在。完整逐檔核驗後才寫 `backup.json`，沒有完整收據不能往下。以下命令保留作入口說明，本次沿用 12:44 的同一 point。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-23-jc-62/imap-carry/outer-operate.py backup --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-23-jc-62/.tmp/ops23-control-e3365d0731131e8bb67ee77bbad0953131787f0bceeb6dd318b076f77abb0435.json --expected-control-sha e3365d0731131e8bb67ee77bbad0953131787f0bceeb6dd318b076f77abb0435
```

預期 `RESTORE_POINT_SAVED_RUNTIME_UNCHANGED`、`runtimeChanged=false`。不是 OPS-11 的舊 point；不能用 OPS-11 rollback（它會退到更舊包並撤帳本服務）。

2. **印出本票真 point 的後續指令**：`commands.py --backup-receipt-directory <上一步外層收據目錄> --control-manifest <本節完整 manifest 路徑> --expected-control-sha <本節完整 SHA>`。生成器核 stdout／stderr SHA、原 action、原生 backup 身分與控制 SHA，只印命令，不 SSH。回傳 `COMMANDS_PREPARED_NOT_EXECUTED`。以下步驟採生成器印出的完整命令，逐條執行與核收據，不能整批串跑。

3. **stage**：預期 `STAGED_PINNED_NOT_ACTIVATED`，current 仍 07ae。新增候選 release／accepted tar；原 root gate 只增加本票組裝工具、說明、政策提案及 `ledger/recompute-2027.mjs` 四個精確路徑，各自 SHA 固定，approved 清單只追加候選 SHA。不放行整個 ledger 目錄。寫入前先以正式 helper 檢查候選全部檔案及 symlink 路徑；解包後再由該 helper 的 `verify_manifest()` 驗一次。全部原控制檔／unit／非秘密設定均核原始 owner、mode、SHA；不改 wrapper、unit 或 timer。候選 1406 檔、兩個允許的 symlink、manifest、逐檔大小與 SHA、30 檔差集 SHA 均須吻合。部分失敗的 incoming／release／accepted 原件保留，不能刪掉重跑假裝初次部署。

4. **activate → verify**：先核候選完整 bytes、原包及 root controls；用 point 內 `current` symlink 跑組裝 CLI `--help`，必須印用法，並讀實際 `filingPolicyBindings()`。之後只原子切 `/opt/jcv-imap/current`。activate 預期 `ACTIVATED_POLICY_NOT_INSTALLED`；verify 預期 `RELEASE_VERIFIED_POLICY_NOT_INSTALLED`。網站、呼叫計數與 timer 應不變，不啟動 service／publisher。bindings 必須是 implementation `c7c194e712be5064bf7dc94eb8babcce4165d7e92ee822fe0e60ed4af72beaae`、proposal `bb2177828c688bb9cc9b2a941121201f92e60b1fe86f56c21b3753f921b0f165`。

5. **assemble**：只在 point 下面建立 root 私有 `assembly-<id>/`，位於資料根與 release 外；放入核 SHA 的 OPS-18 日曆，依操作卡使用原簽核時間，不填 `--observed-on`。輸出政策、原工具 receipt／summary、stdout／stderr 與 operator receipt，全數保留。只有原工具 rc=0／status PASS、兩個 accepted=true、三股 carried=true／2026Q2、期限 11/19／11/19／12/3、bindings 和日曆 SHA 一致，才回 `ASSEMBLED_PASS_NOT_INSTALLED`。`REJECTED`、非零或三股情況有變均回 rc=2，不安裝。

6. **核摘要後才 install**：再用生成器加 `--assembly-receipt-directory <assemble 外層收據目錄>`，它會印出帶真 `--assembly-id` 與 `--approved-policy-sha` 的 install 命令。Assistant 必須先讀 summary、priorSelection、dryRun 和 SHA，再用此命令。安裝入口核同日與來源 index 集合／現役 pointer／input-manifest 沒變；有變先重新 assemble，保留舊 scratch。它以既有 jcv-imap 身分、dirfd／O_NOFOLLOW／O_EXCL 建立 mode 0600 政策，既有檔或 symlink 一律拒絕；不 chmod／chown 既有資料。安裝後比較完整 bytes（cmp 等價）與 SHA、owner 998:998／0600。預期 `POLICY_INSTALLED_NATURAL_PUBLISH_PENDING`；再跑 verify，預期 `DEPLOYMENT_VERIFIED_PUBLICATION_NOT_INFERRED`。

7. **rollback-check**：只讀完整新 point、07ae 原程式與保存 tar、root 控制檔、現行 pointer 及本票政策 SHA，回 `ROLLBACK_READY_NOT_EXECUTED` 才算回退入口可用。保存生成器印出的 rollback 全指令（含真 point 與控制 SHA）。本案不實際執行回退。

8. **分開讀自然早版與 full**：精確候選 `pipeline/run-mode.mjs:11–15` 明定交易日 18:30 前為 critical-early。11/18 15:10 執行 `readback`，成功早版回 `NATURAL_EARLY_PUBLICATION_VERIFIED_FULL_PENDING`／`fullAcceptance=false`；不是 full。等原定 18:30 場次結束後，用 `readback --readback-phase full`（生成器的 `readbackFull`）核完整發布。兩階段分別選 15:10–15:40／18:30–20:00 的首個 scheduled start，保留首輪及先前所有場次的 UUID／finish／STOP。任何較早 start 缺 finish 都維持 INCOMPLETE，不以後輪成功代替；預期 slot 沒有 start 也不跳到下一個 slot。

   Journal 依同一 invocation／stream 重組完整多行 JSON，解碼後須與不可變 finish.report 完全相同，才算配對；finish 在 ledger sidecar 前保存，而 stdout 在其後，所以查詢涵蓋到本次讀回時間，不假定只差兩分鐘。full 成功才回 `NATURAL_PUBLICATION_VERIFIED`／`readbackChecksStatus=PASS`／`fullAcceptance=true`，另核同 UUID、full、非 replay、LOCAL_PUBLISHED、gates、manifest、public release／packet／完整網站 bytes、site/current 及三股實際期別。早版不公開的代表股明列 `publicInThisScope=false`，不假造標籤。若 STOP 則記當次原因；full 較晚成功也保留前面 STOP。此 PASS 是原件讀回驗證，沒有另跑 pipeline。手機／桌面畫面另驗。

`--dry-run` 只在本工作樹寫 transport 收據、不跑 shared check、不 SSH。正式 transport 出現 `REMOTE_RESULT_UNCERTAIN` 時先查現況，不重送變更。相同錯誤兩次即停，是否需要回退按操作卡／本輪證據判斷。

## 本票回退

用生成器印出的 **OPS-23 rollback** 命令；不要拿 OPS-11 recovery 命令當本票回退。它重新核三項 metadata、窗口、writer／timer／locks、07ae 完整程式與 tar，僅接受原控制 bytes 或本票預定 bytes。若有本票 install-intent 且正式政策 SHA 完全相同，先以原 runtime 身分移除該檔，再切回 07ae，還原 gate／approved 清單；外來政策或控制漂移均停，不移除。網站歷史、帳本、所有 timer、release／accepted、scratch 與 backup 皆保留，不 start／stop service。預期 `ROLLED_BACK_TO_07AE_HISTORY_RETAINED`。這是已備妥的復原機制，尚非本輪實際回退收據。

## 尚未證明

- R2 修正後新版的外層全套檢查、精確候選 symlink 正負入口與新增一輪 fresh-eyes 審查，等待外層。
- 本票新 restore point、stage／activate、政策組裝／安裝與 rollback-check，尚未執行。
- 自然 publisher 的 PASS／full／LOCAL_PUBLISHED 與真網站畫面，尚未證明。
- 11/19 後若 6781／2327 仍缺新季列會整版 STOP；2883 單股資格到 12/3 不保證整版更新，混期也不作新準確度帳本量測。

## 第一輪審查與修正

R1 reviewer 審 `88a6c6f`：無 blocker、兩項 major、無 minor；報告原件 `.tmp/ops23-review-r1.txt`，已用 Herdr reviewed 記錄在受審 commit。兩項均接受，正式操作尚未開始。

- Timer 格式：common 子程序原設 `TZ=Asia/Taipei`，但 native gap parser 只收 UTC，會在共同前置失敗；改為子程序固定 `TZ=UTC`。操作窗口與政策觀察日仍使用明列的 Asia/Taipei，不受這次格式修正影響。
- 首輪收據：原只掃 finish，會漏掉 start 後中斷的首輪；改先選最早 scheduled start，核同一 UUID 的 finish。缺 finish 回 `NATURAL_ATTEMPT_INCOMPLETE`／rc2、保留首輪 ID，不選後續成功場次；同時間多個首輪亦拒絕猜選。
- 另在自查補齊新候選樹的目錄 mode 正規化，避免外層 umask 0077 把本應 0755 的新 release 建成 0700；只處理本票剛建立的封閉樹，不碰既有目錄。候選離線驗證會實際用 0077 建樹再核完整 manifest。

`.tmp/ops23-host-checks.sh` 先對固定舊 SHA 與修正 HEAD 跑相同離線 repro，分存 `.tmp/ops23-regression-before.json`／`after.json`（真本機子程序與明列的合成 attempt，不是正式場次），再跑全套檢查、候選入口與全部 action dry-run。新檢查尚待 Assistant 外層執行，不把修正或測試程式已寫好當作 PASS。通過後才啟動最後一輪審查，本票審查放行並核正式每步收據後才交 ready。

## 5ead33e 外層結果與 bindings 更正

Assistant 外層 `5ead33e`：舊 `88a6c6f` 同一 repro 兩項均 FAIL，新 `5ead33e` 兩項均 PASS；全套 `scripts/check.py` rc=0、`jcv-ops checks PASS`。之後候選離線驗證遇 `offline_binding_sha`，整份 host 腳本 rc=1，因此尚未放行部署、也未使用最後一輪審查。

失敗原件已另存 `.tmp/ops23-host-checks-5ead33e-binding-failed.log`，SHA `4046c0a942db7b2385e4a5ac6eeb1f0992921dd0fb462ef33b57f721b3377414`。兩項 repro 亦保留帶來源 SHA 的副本，不以後續重跑覆蓋失敗證據。

根因是 worker 先前用壓縮 JSON 重算固定值，未遵循候選 `lib/packet-projector.mjs::canonicalJson()` 的「鍵排序、兩格縮排、尾端一個換行」。這不是候選 tar／manifest 漂移。從同一 `code.tar` 讀 `implementation` 的 17 檔 bytes，按正本規則重算的 2361 bytes map 得 implementation `c7c194e712be5064bf7dc94eb8babcce4165d7e92ee822fe0e60ed4af72beaae`；proposal 不變。重建依據保留 `.tmp/ops23-binding-reconstruction.json`，明列它是 Python 按原始碼重建，尚待原生 API 交叉核對。

更正固定值，並讓 `offline.py` 在比較前保存精確解包候選的實際 `filingPolicyBindings()` 回傳、expected、tar／manifest SHA 到獨立 `ops23-binding-api-readback-*.json`，失敗也保留實值；仍以完全相等作門檻。新 HEAD 需外層重跑 host 腳本，必須同時取得 `MATCH`、候選入口／封閉驗證 PASS 與全 action dry-run 後，才做 R2 與正式操作。

## e7cf0d5 外層 PASS 與第二輪修正

Assistant 外層 `e7cf0d5` 完整 host 腳本 rc0，log `.tmp/ops23-host-checks-2.log`，SHA `a64211fa26fa4b3f2ed1dcd73da733940280acdde718bd7f2e2485248bb0f981`。精確候選 API 實值與固定值 MATCH（implementation `c7c194e7…`），候選逐檔／symlink 正負入口、R1 舊 FAIL／新 PASS、全套 checks 與十 action dry-run 通過。這是外層供件，不是正式部署證明。

R2 審 `e7cf0d5`：兩項 major（journal 多行格式；early 被當成 full），無 blocker／minor，報告 `.tmp/ops23-review-r2.txt`，已記錄 Herdr 2/2，兩項都接受。依上節修正完整 journal 重組與兩階段讀回，另補 source replay、拆行／巢狀 JSON、stderr 分流、截斷／不一致／多 invocation 拒收、早版→full consumer fixture、缺首輪或18:30 finish不跳後輪、保留早版STOP等正負件。新增 full-phase dry-run，原純 dry-run 仍不送 SSH。

當時修正尚未由外層重跑，也尚未受獨立審查，現有兩輪已用完。後續 Assistant 已加第三輪，`6084033` 外層 checks PASS、R3 無 findings 並記錄3/3。11/18 首次真 stage 的新停點與後續放行條件如下；歷史 checks／review 不代表新修正已通過。

## 11/18 首次 stage 停止與同點續作

12:44 inspect 收據 `20261118T044404Z-658a9e15` 核 `expectedBaseline=true`、`policyAbsent=true`；backup `20261118T044448Z-b2c4f162` 成功建立 `/opt/jcv-imap/backups/ops23-20261118T124450+0800-55302c7d`，runtime 未變。12:45 stage `20261118T044526Z-5376c4ee` 回 `candidate_gate_paths`、`mutationStarted=true`、`runtimeChanged=false`、`withdrawalRequired=false`。首敗 intent 與 incoming 全部保留，不重試舊工具、不重 backup。

根因候選為新 `lecture/新手投資講座/industry-map/ledger/recompute-2027.mjs` 未在 OPS-11 舊 ledger 精確清單；該檔 SHA 固定為 `336526a92946047751f6728c17842105338f5a397766ab802585dc97613d97c8`。包內 daily 及規則需要它，不能刪檔或另換 tar。完整拒收清單必須以本次 backup 的 `control-15` 原件確認，預期 helper 14044 bytes、SHA `ef5a6f0c7f50f36fe7ad19720ec22be8e6bca0ac66222ac10159cc9b72c4c581`。多於此一新增拒收路徑就保留清單並交 Assistant／P4，不擴大例外。

舊 host-checks 只驗封閉包、symlink 入口與 bindings；transport dry-run 不執行 native stage，因此漏了正式 helper 的 scope。新 `offline.py` 必須傳 `--root-helper <該原件的本機匯出>` 與 `--backup-receipt-directory <本次真 backup 外層收據>`，先核匯出 bytes 與備份 SHA，再保存原 helper／首敗三路徑 patch／新四路徑 patch 的完整拒收清單；只有預期首敗一條、新版零條，以及真 `verify_manifest()` 通過才往下。這些仍只是離線證據，不是正式 stage 成功。

同點續作只在 current／root controls 仍是基線、候選 release／accepted 尚不存在時開放。舊 `stage-intent.json` 必須精確等於舊三路徑或新四路徑預定控制 SHA，否則停。原檔不覆寫，每次另寫私有 `stage-attempt-<id>/` intent 與 incoming 路徑，不清掉首敗程式。生成器明列兼容的舊 backup control SHA `1c7f2e2da5c1d6cfa3a78886cedc965e54e5cb7fa6a41569e994d2efd0e7348a`，新命令使用新 source pin；其他舊控制版本一律拒收。

新修正待 Assistant 外層同輸入修前 FAIL／修後 PASS、完整 project checks、候選及真 helper 離線驗證、固定命令 dry-run，之後以 xhigh 新增一輪 fresh-eyes review。通過並記錄後才用新 pin 在合法窗口續 stage；rollback 也重新生成新 pin 命令。未部署、未安裝政策、尚未證明自然 publisher 或網站恢復。

## 11/18 新季資料經 P4 確認後安裝原政策

13:22 stage、13:23 activate／verify均成功，收據分別為 `20261118T052254Z-411dc8b6`、`20261118T052322Z-eff89f1c`、`20261118T052345Z-522137ee`。正式bindings符合、rollback-ready；政策尚未裝。13:24 assemble `20261118T052410Z-11dc8bf2` 的原工具exitCode0、status PASS、自我驗證兩個accepted=true，但本票因三股全沿用預期回 `ASSEMBLY_REVIEW_REQUIRED`／`stock_changed_requires_assistant_review`。

P4及Assistant在本票確認：6781／2327官方已有2026Q3、不沿用，只有2883沿用2026Q2至12/3，是本人原核准方案A的子集，可以安裝，不需再問本人。原政策 SHA `fdcff67986f2cb9cfe1f2d78e894b20421af586628cf7fc2f1be0fd47e662d64`、原工具收據 SHA `fdef9f4ec705edf7eccf9c1e2ca1639c18a54ff5b30b4a021bb4809764149ade`、assembly ID `5e7d7481df8d`，均固定在本輪工具。decision SHA `4decd8abf425e537d2769801acaf8bd6e0b71e7ba624909993dce9d4117f20c3`，原核准時間不變。

`commands.py` 與 `outer-operate.py install` 新增 `--approve-new-quarter-rows`。生成器只接受原86af控制版本的上述rc2收據，而且內層工具必須exitCode0；native只接受同一ID／政策SHA／收據SHA及這個精確股票組合，其他REJECTED、非零、錯誤reason或profile仍拒收。原operator receipt、政策bytes與status不改寫，不重assemble。確認旗標寫入本票install-intent／安裝收據，讓verify沿同一原件重驗；安裝仍先查同日、input-manifest／site pointer／index集合及來源bytes未變，再做原本的O_EXCL／cmp／SHA／owner讀回。來源變動就停，不能用確認旗標跳過新組裝或擅改新的政策SHA。

四輪已用完，本輪新commit仍須Assistant外層完整checks、原rc2收據的生成器修前拒收／修後生成、明確旗標正負測試與install dry-run，再新增一輪最終xhigh審查並記錄。未放行安裝，目標合法13:44或14:14窗口完成install／verify／rollback-check，等15:10早版與18:30 full。

## 11/18 自然發布仍停止的唯讀補讀

正式政策已在13:44安裝，SHA與原件相同；安裝後verify／rollback-check通過，R5已記在9c1878a。18:44 readbackFull收據 `20261118T104409Z-170b3380` 記18:30 full STOP G-CAL-01／S3；先前15:10／15:40是IMAP_EARLY_NOT_AVAILABLE_EMPTY、16:10／16:40為G-DATA-05。site/current仍 `20261030-2000-df56be70`，地圖未恢復；不以其他reason未出現當所有gate已PASS。全部失敗與前序attempt保存在同一Proof，依Assistant指示先不ready。

Assistant/P4要求本票固定 `probe` 唯讀補讀，不修P4、不重跑publisher或組裝：三個指定attempt的start／finish逐檔固定SHA；可選同ID的failure檔不存在就標缺席。只投影message、cause.message、code、subcase與原producer的缺席原因，不輸出研究全文。從封閉候選manifest核judgment 2026-10-09-c原件SHA，只取20代表與PB peer2882，共21代號。

依不可變索引查16:10的TWSE／TPEx收盤原件，只列關鍵股「漲跌(+/-)」「漲跌價差」，另列TPEx實際使用的「漲跌」；HTML／X符號原值保留，欄不存在不把陣列最後一格冒充它。18:30只列官方來源的marketStatus、stat／status／date原值與raw／index／compressed SHA，並列目前runs/input-manifest.json的evaluationDate與SHA。索引有直接report endpoint就明列直接證據，只有fetchedAt落在attempt start～finish就明標時間關聯；沒有保存的來源不取最新raw替代。市場狀態欄缺席保持缺席，不自行填complete。raw gzip解開後重算SHA與長度，不連外補抓；目前input-manifest若讀取期間改變則照實標記，不能冒稱當次不可變欄位。

入口沿原固定SSH／source pin／shared-context139／正式metadata，只執行common＋probe，不呼叫control／publisher／Node／systemctl、不取鎖、不落正式檔。正式CLI只准固定restore point與三個attempt，沒有任意路徑／code／日期參數；輸出僅選定欄位與校驗SHA。外層checks通過後可先唯讀補讀，最終commit在ready前仍須Assistant新增第六輪fresh-eyes審查。診斷若須改P4、來源資料或其他政策，交P4另票，不在此probe修正。
