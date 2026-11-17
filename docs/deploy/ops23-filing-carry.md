# OPS-23：換季缺財報沿用上季部署

目標是恢復產業地圖的自然發布；只有程式切換或政策 dry-run 通過，均不算恢復。正式機操作一律由 Assistant 外層執行，worker 只在本工作樹準備、測試、核收據。

## 已定案的依據與邊界

- 唯一操作卡：P4 `22c282119efe35981dafadc407ddc4b42430f659` 的 `docs/specs/imap/2026-11-17-filing-carry-activation.md` 一至五節。
- 本人已授權部署與安裝政策。P4 Assistant t1h0 本輪確認，主線後續六個 commit 不要求重打包；正式會遇到的 ledger/store.mjs 差異對平鋪帳本無影響，且不在 carry 實作綁定清單。這是 P4 的部署判斷，不是 worker 的正式機讀回。
- 最新指定時段：2026-11-18 09:14 後盡早開始，15:10 自然 publisher 前完成；變更僅在每小時 :14–:26、:44–:56 啟動。實際 timer、writer 與安全餘裕仍須現場核對。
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
- 原始 owner decidedAt 尚待 Assistant 提供，不以部署時間代填。
- 正式前置、部署、政策、自然發布與回退可用性均尚未證明。

## U1 外層唯讀指令

cwd：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-23-jc-62`。

```sh
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-23-jc-62/imap-carry/outer-operate.py inspect --control-manifest /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-23-jc-62/.tmp/ops23-control-481cf6a0d4be3c5f92a27cb7694629e34d893ad7229d5f2b22f55ea3154c35eb.json --expected-control-sha 481cf6a0d4be3c5f92a27cb7694629e34d893ad7229d5f2b22f55ea3154c35eb
```

這條命令只准 Assistant 外層執行。先跑開發端 shared-context check，再用固定 SSH／sudo 唯讀核正式 metadata 與指定非秘密狀態；不讀憑證，不啟停服務、不寫正式檔案，只在本票 `.tmp/ops23-operation-receipts/<時間>-<隨機>/` 保存收據。

預期 transport：`sshExitCode=0`、`REMOTE_RESULT_RECORDED`；`stdout.txt` 是 native `PREFLIGHT_RECORDED_NOT_DEPLOYED`，`expectedBaseline=true`、`policyAbsent=true`、`mutationStarted=false`。Assistant 回傳目錄即可，worker 重開原件核 SHA。即使命令成功，writer 正忙、timer 不符、磁碟不足等仍須核對，不能據此直接部署。

本機 5 項測試已通過：來源 bytes、錯 manifest SHA／重複路徑、來源漂移、防 symlink 讀取與 dry-run 不派送。專案全套檢查在沙箱通過語法，但 Node workflow 子程序 exit 1；外層重跑尚無結果，不當作專案 PASS。
