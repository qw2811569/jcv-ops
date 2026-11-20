# 開發機停機前的 OPS／RS／APP 保全清單

OPS／RS／APP 不在 Git 的東西共 182,847 項、約 13.136 GB。必保 17 項（0.001490 GB），私密 68,510 項，可重建 1,487 項（0.135 GB 不用搬）。11/27 要本人核准 3 件。

「不在 Git」以本輪未核到同版 Git 為準，一項是去除硬連結重複後的一個普通檔案。其中待核 112,079 項、敏感 571 項，另外已核 Git 同版 5,700 項、其他專案 10,300 項。

11/27 開始保全，11/29 在 Mac 的新目錄試還原。11/27 需要本人核准三件事。

1. 甲類原件可進哪個**私有** GitHub repo／Release，誰可下載，以及哪份非秘密選檔清單可上傳。
2. 乙類的加密接收者、存放處和保留期限。包含內部研究原件、Herdr 匯出、私密收據和工作區設定。
3. 混有其他專案、授權資料或舊設定的內容由各主責認領，再請本人確認允許保全的確切檔案。檔案狀態不明時先留原處，必要資料缺選檔或回讀證據時不放行停機。

本輪 APP-43 計畫 SHA-256 是 `b621c977cdcd30fc4b90ad082404dff7ef06568c10c86776cc6d10090d6c1f11`。來源為 APP-43 `/home/chenkuichen/app/.tmp/APP-migrate/PLAN.md` 的 U4 與逐日表。CI 依計畫中 11/20 本人後續裁示由 MacBook Pro 自架 runner 承接，Mac mini 做一般開發。停機、刪除磁碟與帳務另外核准。本輪的讀取範圍是 jcv-code-dev，未連線正式機。OPS 工作樹與主 checkout 均無 `CLAUDE.md`／`AGENTS.md`，沿任務與工作區入口。共用環境檢查由 Assistant 在開發機外層代跑，11/20 18:31 exit 0，PASS，revision 139，state SHA-256 為 `bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba`。

## 怎麼看清單

- 甲進核准的私有 GitHub repo／Release，乙進核准的加密副本，丙有明確重建或同版取回證據，丁是可在主責確認後丟棄的工作暫存。甲乙原件失去來源磁碟就可能丟失。丁只提處置，原處保留。
- 「待核」暫不算進甲乙丙丁，等主責確認個別檔案的保留類別，常見於完整家目錄副本、瀏覽器截圖或對話原始資料，停機前若仍有讀者就須處理。「敏感」只登記路徑和檔案資訊，處置為「敏感，不保全內容，由本人在新端重新登入」。共用資料裡的 P1／P3／P4 項目交各主責，表中有交叉歸屬。
- 這裡的「停機會丟」指沒有驗實的獨立同版可還原，關機後讀不到，退場或刪碟會永久失去。jcv-code-dev 的來源涵蓋根碟與 `/mnt/data`，兩者都要核准保留或退役。
- 「已查 Git」比對 GitHub 當時可見 branch 所指的本機 Git tree 檔案內容。Release 有下載時應比對的服務端 SHA-256，這輪只取資料索引。GitHub 的舊 tag、資產名、部署收據或提交編號本身不足以證明另一份原件存在。報告以目前查得的同版為準，未查到的記未知。丙類有 1,482 個旁邊還有 Python 原始碼的編譯快取，以及 5 個符合既有 Release 服務端 SHA-256 的檔案。這五檔是相同的舊版 `original-7322426.tar`，對應 P4 Release `imap-prod-bundle-20261030` 的 `pipeline-code-r2.tar`。11/29 用還原後的原始碼重建一個快取，並由有權限的主責從該 Release 下載此資產，核 SHA-256 `7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291`。

資料在 2026-11-20 台北時間 18:46:37 至 18:48:31 取樣，19:01:11 補核 8 個變動檔。未核到 Git 同版的檔案合計邏輯大小 13.136 GB，實占 13.595 GB。乙類 5.477 GB，丁類 183 項／2.10 MB，待核 7.498 GB，敏感 22.54 MB。

表中「表觀／實占」用 GNU `du --apparent-size -x -s -B1` 與 `du -x -s -B1`，包含目錄和連結本身，同一 inode 的硬連結跨來源只計一次，symlink 不跟到目標。證明摘要的合計則由逐檔 metadata 加總，排除另案及 Git 同版，並排除目錄和 symlink。兩種數字的計算範圍不同。表中最後修改時間取當時該組最新一筆檔案／連結的 mtime，精確值在 JSON。

甲乙共 68,526 檔現算 SHA-256（4.656 GB）。另有 1 檔達 50 MB（822.27 MB），清冊記大小及 mtime，保全時再雜湊。敏感及待核只查 metadata。硬連結別名 577 個，symlink 4,335 個，均未當成第二份檔案計入數量。

GitHub API 這輪核對 OPS 5 個 branch、RS 30 個 branch 及 P4 交付 branch。OPS／RS 都是私有 repo。OPS 可見的 Release 為 0，RS 為 3，P4 為 8。用來比對的 Git tree 均可在本機讀取，當輪未 fetch。逐檔記錄命中的 branch、commit 和路徑，其餘副本仍待證明。

持久收據為 `/home/chenkuichen/.local/share/jcv-ops-receipts/retention-20261120/inventory.json`、`/home/chenkuichen/.local/share/jcv-ops-receipts/retention-20261120/SHA256SUMS`。每筆含 owner、類別、路徑、檔案大小、實占、mtime、雜湊處置及有證據時的 Git／Release 來源；工作樹 HEAD、未追蹤狀態、掃描例外、各根目錄 du 也在原始 JSON。逐檔清冊與 SHA 清單留在持久區。

取樣時有 8 檔正在更新，重試後 8 檔都取得 SHA，甲乙小於 50 MB 的檔案全數有 SHA。11/27 仍要以當天封版重新核對。表內目錄 du 是首輪取樣，兩組已補核的最新 mtime 用補核值。

| 路徑與用途 | 讀者 | 檔案數 | 表觀／實占 | 最後修改（台北） | 分類（檔案數） |
| --- | --- | ---: | ---: | --- | --- |
| 候選保全區的 ops23／25／28 handoff、ops28 receipts、ops26 基準；部署、回退、驗收指紋與負件 | OPS＋P4 | 249 | 1.10 MB／1.81 MB | 2026-11-20 18:44 | 乙 231、Git 同版 18 |
| ~/.local/share/jcv-imap-candidates-* 內其餘候選、回退包、重建與 proof；程式候選、凍結輸入、manifest、離線重建與比較 | OPS＋P4 | 26,716 | 1.359 GB／1.443 GB | 2026-11-20 05:55 | 乙 21,256、丙 5、待核 53、Git 同版 5,402 |
| ~/.local/share/jcv-ops-receipts/ops30-20261120/；舊 CI 喚醒停用、回退與負件收據 | OPS | 6 | 2.0 KB／28.7 KB | 2026-11-20 18:29 | 甲 6 |
| ~/.local/share/jcv-ci-control/ 程式、per-repo 歷史入口；CI 控制原始程式及每 repo 入口 | OPS＋P1／P3／P4 | 21 | 119.2 KB／188.4 KB | 2026-11-14 02:44 | 甲 1、丙 3、Git 同版 17 |
| ~/.local/share/jcv-ci-control/ receipts、告警、known hosts、backups、p1-parallel；舊控制器稽核、告警與回退記錄 | OPS＋P1／P3／P4 | 18 | 46.79 MB／46.90 MB | 2026-11-20 18:27 | 乙 9、丙 2、丁 1、Git 同版 6 |
| ~/.local/share/jcv-ci-control/control-key；舊控制器 SSH 身分 | OPS | 1 | 419 B／4.1 KB | 2026-10-13 19:06 | 敏感 1 |
| ~/.config/systemd/ops30-ci-wake-backup/；保留停用前 timer 與 baseline 當回退證據 | OPS | 2 | 202 B／12.3 KB | 2026-11-20 18:27 | 甲 2 |
| ~/.config/jcv-development/ state、AI_CONTEXT、HISTORY、CI_ACCEPTANCE、renderer 等；維護 revision、render 與 CI 收據依賴 | 共用 OPS／APP | 7 | 403.8 KB／417.8 KB | 2026-11-16 02:01 | 甲 6、Git 同版 1 |
| ~/.config/jcv-development/evidence/；雲端原生證據與負件；含共用頁 check 必要收據 | 共用＋P1／P3／P4 | 527 | 50.41 MB／51.72 MB | 2026-11-20 18:17 | 甲 2、乙 505、丙 5、丁 1、Git 同版 14 |
| ~/.config/jcv-development/autosync/；讀取同步版本、負件與回退 | 共用＋P1／P3／P4 | 341 | 126.17 MB／127.57 MB | 2026-11-16 02:01 | 乙 23、丁 1、待核 307、Git 同版 10 |
| ~/.config/jcv-development/ 的維護、舊版本、工具、登入復原索引；環境工具、登入指引與過去版本 | 共用＋P1／P3／P4 | 51 | 1.02 MB／1.18 MB | 2026-11-14 21:02 | 乙 30、丙 3、丁 2、敏感 2、Git 同版 14 |
| jcv-ops 主 checkout 與現存工作樹的 .tmp/；OPS-23／26 操作收據、ledger inbox 與未追蹤證據 | OPS＋P4 | 298 | 51.24 MB／52.28 MB | 2026-11-20 02:14 | 乙 238、Git 同版 60 |
| 本票工作樹的 .tmp/；本票資料走持久收據區；工作樹內若有既存收據仍盤點 | OPS | 0 | 0 B／4.1 KB | 無 | 未見原件 |
| jcv-self-media/.tmp/feedback-intake/；收件原文、候選、拒收及核實佇列 | RS | 25 | 34.4 KB／102.4 KB | 2026-11-19 05:54 | 乙 25 |
| jcv-self-media/.tmp/ 的 incoming、autorun 及現存研究工作樹 .tmp/；未追蹤 pilot 原文、候選和工作樹暫存 | RS | 8 | 25.6 KB／45.1 KB | 2026-11-19 05:54 | 乙 8 |
| ~/.local/share/jcv-rs51-handoff-20261120/；RS-51 原交接資料、採用者需核版本及授權 | RS＋P4 讀者 | 7 | 1.59 MB／1.62 MB | 2026-11-20 12:15 | 乙 7 |
| ~/.local/state/jcv-finmind-research/；FinMind 取樣帳、配額與讀回稽核 | RS | 3 | 11.5 KB／20.5 KB | 2026-11-11 02:41 | 乙 2、待核 1 |
| /mnt/data/jcv-imap-research/；原始供應商快照、失敗兩輪、授權研究資料與調用收據 | RS＋P4 讀者 | 11,504 | 2.852 GB／2.878 GB | 2026-10-14 13:12 | 乙 11,496、丁 4、待核 3、Git 同版 1 |
| /mnt/data/jcv-archive/rs32-20261116/；RS-32 財報原件與 RS-34 讀者驗收 | RS＋P4 讀者 | 338 | 84.36 MB／85.04 MB | 2026-11-16 21:48 | 乙 300、Git 同版 38 |
| app/.tmp/ 的 rs29、harness-v2、harness-r1-private、harness-audit；研究 prompt、失敗比較、完整證據與非公開決策 | RS＋APP | 2,637 | 316.26 MB／326.53 MB | 2026-11-16 03:02 | 乙 883、丁 14、敏感 25、待核 1,691、Git 同版 24 |
| jcv-self-media/ 研究程式旁的四個 __pycache__/；Python 編譯快取 | RS | 19 | 323.0 KB／380.9 KB | 2026-11-19 16:00 | 丙 19 |
| app/PLAN.md、app/.tmp/APP-migrate/；跨 repo 調度、決定、時程及盤點輸入 | APP | 5 | 177.0 KB／200.7 KB | 2026-11-20 18:27 | 乙 5 |
| app/.tmp/ 的其餘 APP／OPS 資料與混有其他專案的檔案；任務原件、冷備份、舊 proof、skill 驗證與回退 | APP＋OPS／RS、混 P1／P3／P4 | 118,462 | 8.118 GB／8.591 GB | 2026-11-20 19:00 | 乙 10,579、丙 1,064、丁 136、敏感 499、待核 106,126、Git 同版 58 |
| ~/.local/share/shepherdr/tasks、~/.local/state/{shepherdr,herdr-core/default}、Herdr 設定；任務狀態、審查、機器路由、對話及設定 | APP／OPS／RS；部分其他專案 | 3,740 | 394.89 MB／402.06 MB | 2026-11-20 19:01 | 乙 35、丁 16、敏感 36、待核 3,636、另案 17 |
| ~/.local/share/{shepherdr,herdr}/artifacts/、app/APP-17-proof/；舊驗收卡及版本化附件；用 recipe 對來源版本 | APP／OPS／RS；部分其他專案 | 14,127 | 540.40 MB／584.34 MB | 2026-11-20 17:25 | 乙 4,501、丁 7、敏感 2、待核 16、另案 9,571、Git 同版 30 |
| ~/.local/share/shepherdr/{secrets,agent-browser}/；Herdr 秘密儲存與瀏覽器工作階段 | APP 共用 | 3 | 18.44 MB／18.46 MB | 2026-11-17 06:23 | 敏感 3 |
| ~/.local/share/shepherdr/worktree-tmp-archive/ 的 P3／P4 舊工作樹；跨 repo 工具底下的 P3／P4 工作樹舊 .tmp | P3／P4 | 712 | 83.25 MB／85.32 MB | 2026-11-18 23:18 | 另案 712 |
| Claude workspace memory、~/.claude/CLAUDE.md、~/.codex/AGENTS.md、工作區入口與 jcv-workflow/；跨 repo 路由規則與 Claude 工作區記憶 | APP 共用 | 60 | 366.8 KB／585.7 KB | 2026-11-20 03:29 | 乙 51、丁 1、敏感 1、Git 同版 7 |
| ~/.local/share/jcv-skill-launcher/、~/.local/state/jcv-launcher-deny-read/；launcher current 指標、版目錄、角色 profiles、回退 pins 與驗收 | APP 共用 | 18,867 | 144.96 MB／227.58 MB | 2026-11-19 11:56 | 乙 18,254、丙 386、待核 227 |
| ~/.local/share/{jcv-portable-settings,jcv-plugins}/；既有可攜設定原件與受限 plugin 來源、還原設定 | APP 共用 | 93 | 246.9 KB／770.0 KB | 2026-11-15 22:09 | 乙 72、敏感 2、待核 19 |

跨專案例子包括 CI 控制的 P1 平行 lane、P3／P4 的 per-repo 腳本，環境 evidence 的 P3／P4 native 原件、APP-migrate 的 P1／P3／P4 盤點輸入，以及 Herdr 的其他專案附件。Herdr 專屬附件已按索引歸類，排除的專屬資料仍列 metadata，供主責認領。在共享目錄僅憑名稱查到的資料仍需主責複核，例如 `APP-14` 內的 P1 工作樹退役證據和 APP-19 的 P2 退役資料。

## 仍需要原件的讀者

### OPS

- P4 帳本部署主責以 `ops25-handoff/`、`ops28-handoff/` 的 handoff／control manifest、restore point 與操作收據核既有決策、固定程式和回退目標。`ops28-handoff-v4/` 保留上一版交接，`ops28-receipts/` 保留正式原始回應與失敗，`ops26-baseline-readbacks/` 保留先前基準。OPS-25 文件記有 11/19 已讀回的 handoff SHA 與權限，OPS-28 文件釘當時部署與修正後的清單。作業命令只作離線查驗，這次及還原演練都不重跑部署。來源為 [OPS-25](../deploy/ops25-jc84.md)、[OPS-28](../deploy/ops28-jc93.md) 與 [OPS-26](../../imap-carry/ops26-handoff.md)。
- `jc84-33a720c/`、`jc93-a08f985/` 與相鄰重建目錄有不同版本的程式包、frozen inputs 和失敗結果。只知道 source commit 時，仍需核 tar、manifest、逐檔內容與收件例外。P4 Release 有十月的程式包，不能替代十一月原交接或正式回應。涉及付款資料、用戶內容或授權原件的檔案留乙。主責若要把已裁定非秘密的程式單獨列甲，需交付原 SHA、明確來源及收件者。
- `ops30-20261120/` 是 OPS-30 的停用前、停用後、否定檢查及來源收據。另存 `ops30-ci-wake-backup/{timer,baseline}` 才能對照以前生效的檔案和狀態。CI 控制程式可以用 Git 的同版取回，歷史的 controller receipts、費用告警狀態及各專案分支的稽核，得靠原件或已驗過的副本。舊 `control-key` 是敏感項，接手時按新環境規則重建認證。參見 [OPS-30](../../ci-control/ops30-ci-wake.md) 與 [wake.py](../../ci-control/wake.py)。
- 共用環境讀者要同版的 `state.json`、`AI_CONTEXT.md`、`HISTORY.md`、`CI_ACCEPTANCE.md`、`shared-context.py`，以及 check 實際逐層讀取的 74 份原件。已逐筆比對清冊 SHA，74 份都和 revision 139 的期望值相同。包含 OPS-15 主環境與專用 CI 收據 2 份、staging CI 主收據與所指原件 20 份、staging 復原 21 份、專用 CI 主收據所指原件 28 份、拆頁收據及其前版頁與基準 3 份。這 74 份中有 72 份在乙類；下方命令會沿當天 state 重新展開，不能只挑兩份甲類。三張 Markdown 可由同版 state／renderer 產生，仍一起保全，因為這樣可直接重現現行交接。autosync 的程式可逐檔核 Git，該次成功／失敗、before-install 與 transport 原件仍需個別處理。相對位置與絕對路徑綁定都須跟測試副本一起核，禁止執行 refresh、autosync 或正式 apply。參見 [共用環境檢查](../../shared-context/shared-context.py) 與 [autosync 報告](../../autosync/shared-context-autosync-report.md)。
- 主 checkout 的 `.tmp/` 實際有 `ops-ledger-inbox-receipts`、`ops26-operation-receipts`、`ops23-operation-receipts`。已移除的 Herdr 工作樹找不出殘留資料時，改追持久 handoff、GitHub／Release 或負件收據。沒有找到一份可讀原件，不能把已合併的程式當作保全。

### RS

- Git 中已有 `research/experiments/2026-11-harness-r1/` 的失敗收據與 stop 記錄、`research/improvement/pilot-v2/` 的部分交接與候選檢查，以及 portable 各版來源收據。完整來件、原 prompt、失敗比較、採用決定、模型軌跡或資料授權則需查實體原件。`app/.tmp/harness-r1-private` 等目錄保存了 Git 上摘要沒帶的證據。候選、負件與採用紀錄分開保留，恢復時維持候選狀態。
- `jcv-self-media/.tmp/feedback-intake/` 由 portable `intake.py` 寫入。核實者靠同一收據 ID 的收件原件、receipt 和候選對回來源；疑似秘密、個資或未經掃描的隔離原件只登記 metadata。 `.tmp/incoming/` 是 11/19 的跨平台候選輸入，不能用已發布的包回生。 `.tmp/autorun/` 也列入查核。相關依據為 `research/improvement/portable/INTAKE.md` 與 `research/improvement/pilot-v2/`。
- `~/.local/share/jcv-rs51-handoff-20261120/` 有 11/20 的交接原件與 `SHA256SUMS`。資料碟 `/mnt/data/jcv-archive/rs32-20261116/` 的 `financial-extracted-final/` 是 RS-34 選取三份固定財報原件的來源，`research/docs/imap/rotation/README.md` 與同目錄 `input-manifest.json` 是接手查證入口。`/mnt/data/jcv-imap-research/` 是早期 IMAP 研究樣本、供應商資料、重跑比較與收據。原版供應商資料及授權範圍得分開核，新 API 查詢無法回生舊 bytes。P4 消費交付的版本與應收原件由 P4 主責認領。
- RS checkout 是 partial clone，也就是有些 Git 較舊物件按需取回。直接比對 GitHub 指到的可見 tree，避免錯把本地未發布分支當安全副本。重建參照 `research/REPRODUCIBILITY.md`、`research/requirements.lock.txt` 和 `package-lock.json`。研究原始輸入另看個別 `raw-inputs.lock.json`，僅在上游存在且離線回讀相同版本時才可列丙。

### APP

- 工作區根 `/home/chenkuichen/app/PLAN.md` 和 `.tmp/APP-migrate/PLAN.md` 是不同文件。根目錄雖有名為 `.git` 的目錄，`git rev-parse --show-toplevel` 失敗，原件須保留，且 `APP-migrate/inputs/` 要跟當天的計畫對回。其他 `.tmp` 有 APP-19 的退役冷備份、APP-14／26 的負件與 worktree 記錄、APP-27／35／37／39／41 的 skill 候選與還原依據。三個特別大的待核來源是 `APP-skills/apply/backup-20261116T195057Z/` 的家目錄副本、`APP-G/revision-2/` 的角色測試設定，以及 `APP-27/backup/` 的舊封包。含整份舊設定、家目錄或其他專案資料的預設待核，不能把它整包列入允許清單。
- Herdr 任務與審查在 `~/.local/share/shepherdr/tasks/`，各 repo 與整個 workspace 均有索引。artifacts 在 `~/.local/share/shepherdr/artifacts/`，有各版 `recipe.json` 與附件，`~/.local/share/herdr/artifacts/` 有工具入口。配對「任務、受審 commit、審查結論、proof ID、版本」才可查回既往決定。先匯出可讀資料與 proof，重裝新端的 Core／App／Shepherdr 可依 OPS 的 [macmini/sources.md](../../macmini/sources.md) 選同版。舊隊列、排程、程序或機器路由不直接還原上線。原始終端與瀏覽器資料可能夾帶憑證，保留經挑選的可讀匯出。
- Claude workspace memory 與全域 `CLAUDE.md`／`AGENTS.md` 保存裁示；APP-39／41 launcher 的 `bin/`、版本、`current` 指標、回退與讀回收據要配對。x86 Linux runtime 或舊生成設定不能直接套 Mac。目前 `current` 指向 `releases/app41-v1-e1a1ea6df2fe4f43`，生成的角色目錄有指向舊機 plugin cache 的絕對連結。請主責核對原插件版本與授權，按目的端重新裝來源、產生設定和連結，然後查新 worker／reviewer 的角色、權限與 skill catalog。憑證、OAuth、Herdr secret store 和瀏覽器 profile 由本人在新端重新登入。

## 11/27 保全命令草稿

> **⚠ 尚不可執行：須先補完下列三項並經本人核准**

1. 每次上傳前重查 GitHub repo ID、私有可見度與封存狀態。repo 主責須維持核准設定到上傳完成。核對不符或無法維持就停止出件。
2. 出件收據須記錄當天 renderer 的完整 GitHub commit、檔案 SHA-256 與 state SHA。Mac 取回該版 renderer 後先核 SHA，再執行隔離檢查。
3. 補齊部分出件失敗的續跑步驟。若乙類已送達而甲類失敗，先用原傳輸指紋核乙類密文，再讀回 GitHub Release 和附件狀態，只補送確認缺失的甲類檔案。

本人核准三件事後，各主責先補測 11/20 後新增、變動、移除或歸屬不明的項目。用低 I/O 優先序讀取，同一檔案仍有寫入者時，等穩定時段或用原工具的一致性匯出。Herdr 優先匯出可讀的任務、審查、proof 多版及來源版本，舊 queue 不帶到新端啟用。

```sh
# 開發機。盤點路徑、現用工作樹與同版來源
baseline="$HOME/.local/share/jcv-ops-receipts/retention-20261120"
hostname
findmnt -T "$baseline"
findmnt -T /mnt/data/jcv-archive/rs32-20261116
python3 "$HOME/.config/jcv-development/shared-context.py" check
git -C "$HOME/app/jcv-ops" worktree list --porcelain
git -C "$HOME/app/jcv-self-media" worktree list --porcelain
git -C "$HOME/app/jcv-ops" ls-remote --heads --tags origin
git -C "$HOME/app/jcv-self-media" ls-remote --heads --tags origin
nice -n 10 ionice -c 3 find "$HOME"/.local/share/jcv-imap-candidates-* \
  "$HOME/app/.tmp" "$HOME/app/jcv-self-media/.tmp" "$HOME/.local/share/shepherdr/worktrees" \
  /mnt/data/jcv-archive -xdev -maxdepth 2 -type d -print
sha256sum -- "$baseline/inventory.json" "$baseline/SHA256SUMS"
```

在新的受限目錄重新產 `inventory.json` 和 `SHA256SUMS`。下方 `receipt` 要指向這份 11/27 封版清冊。保全名單有兩個 JSON，`A.approved.json` 與 `B.approved.json`。每份為 `{"files": {"相對於根目錄的普通檔案路徑": "64 位 SHA-256"}}`。本人核准選檔、內容 SHA 和目的地時，同時在獨立收據記下這兩份 JSON 的 SHA，分別填入 `A_APPROVAL_PIN`、`B_APPROVAL_PIN`。本人也核准一份獨立送件收據 `delivery.approved.json`，記 `githubRepo`（GitHub.com 的 owner/repo）、`githubId`（GitHub API 的數字 ID）、`tag`、`ageRecipient`、`storagePath`（加密副本的已掛載目的地真實路徑）與 `storageSource`（`findmnt` 讀到的儲存來源）。把該收據的 SHA 另存為 `DELIVERY_APPROVAL_PIN`，封包操作人用來核對實際出件去向。若本人選的是其他型態的私密儲存，該出口需同樣以服務原生身分核對核准的目的地。大檔先產 SHA，再送本人核准。硬連結別名與 symlink 不當作第二份檔案，需還原的關係另列在受限清冊，由主責在新端重建。

混在同目錄的 P1／P3／P4 專屬資料交各主責，選檔時排除。乙類名單也必須包含 11/20 基準與 11/27 封版各自的 `inventory.json` 和 `SHA256SUMS`，共四檔。這些索引含私密路徑與雜湊，一律跟乙類加密送出。主責把必要的共用環境檔也列入同批。下面的 helper 由同版 state 展開所有檢查相依，內容限 `jcv-development` 目錄中的已核准普通檔案；如新 revision 指到範圍外先停，交該主責確認。

```sh
# Bash。BACKUP_SCRATCH 指向容量足夠且本人核准的受限磁碟。
set -euo pipefail
umask 077
df -h "$BACKUP_SCRATCH"
pack="$(mktemp -d "$BACKUP_SCRATCH/ops31.XXXXXXXX")"
# 由保全主責將核准的兩份選檔清單及 delivery.approved.json 放入 "$pack"。
# STATE_PIN 取當天外層 check，RENDERER_COMMIT 和 RENDERER_PIN 取同版 Git 原件與檔案 SHA。
git -C "$HOME/app/jcv-ops" show "${RENDERER_COMMIT}:shared-context/shared-context.py" > "$pack/shared-context.py"
nice -n 10 ionice -c 3 python3 - "$pack" "$baseline" "$receipt" "$STATE_PIN" \
  "$A_APPROVAL_PIN" "$B_APPROVAL_PIN" "$RENDERER_PIN" <<'PYCODE'
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

pack, baseline, receipt = map(Path, sys.argv[1:4])
state_pin, a_pin, b_pin, renderer_pin = sys.argv[4:]
if not baseline.is_absolute() or not receipt.is_absolute() or baseline == receipt:
    raise SystemExit('需要不同的基準與封版清冊目錄')
catalogs = {str(root / name)[1:] for root in (baseline, receipt)
            for name in ('inventory.json', 'SHA256SUMS')}
inventory = json.loads((receipt / 'inventory.json').read_bytes())
rows = {r['path'][1:]: r for r in inventory['entries']}
if len(rows) != len(inventory['entries']):
    raise SystemExit('清冊路徑重複')

def approved(cls, pin):
    raw = (pack / f'{cls}.approved.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != pin:
        raise SystemExit(f'{cls} 類核准清單指紋不符')
    return json.loads(raw)['files']

a, b = approved('A', a_pin), approved('B', b_pin)
if not a or not catalogs <= b.keys() or a.keys() & b.keys():
    raise SystemExit('清單缺甲類、缺任一天的清冊，或甲乙路徑重複')
for cls, files in (('A', a), ('B', b)):
    for name, pin in files.items():
        if any(p in ('', '.', '..') for p in name.split('/')) or not re.fullmatch('[a-f0-9]{64}', pin):
            raise SystemExit('清單有越界路徑或無效 SHA')
        if cls == 'B' and name in catalogs:
            continue
        row = rows.get(name)
        if not row or row['category'] != cls or not row['unique_file']:
            raise SystemExit('選檔和當日清冊類別不符')
        if row['sha256'] != pin:
            raise SystemExit('選檔 SHA 與當日封版清冊不符')

def open_source(name):
    dirs = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open('/', dirs)
    parts = name.split('/')
    try:
        for part in parts[:-1]:
            next_fd = os.open(part, dirs, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return os.fdopen(os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb')
    finally:
        os.close(fd)

def checksum_line(name, pin):
    raw = os.fsencode(name)
    if any(mark in raw for mark in (b'\\', b'\r', b'\n')):
        escaped = raw.replace(b'\\', b'\\\\').replace(b'\r', b'\\r').replace(b'\n', b'\\n')
        return b'\\' + pin.encode() + b'  ' + escaped + b'\n'
    return pin.encode() + b'  ' + raw + b'\n'

def freeze(cls, files):
    root = pack / f'files-{cls}'
    root.mkdir()
    for name, pin in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with open_source(name) as source:
            st = os.fstat(source.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise SystemExit('來源已換成非普通檔案')
            digest = hashlib.sha256()
            with path.open('xb') as output:
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    output.write(chunk)
                os.fchmod(output.fileno(), 0o500 if st.st_mode & 0o111 else 0o400)
            if digest.hexdigest() != pin:
                raise SystemExit('來源已和核准版本不同，整批停送')
    (pack / f'{cls}.paths0').write_bytes(b''.join(os.fsencode(p) + b'\0' for p in files))
    (pack / f'{cls}.SHA256SUMS').write_bytes(
        b''.join(checksum_line(name, pin) for name, pin in files.items())
    )

freeze('A', a)
freeze('B', b)

# 實際檢查會透過三份收據再讀原件。只解析已核准暫存區。
context = Path.home() / '.config/jcv-development'
def frozen_context(name, sha):
    path = Path(name)
    if not path.is_absolute() or not path.is_relative_to(context):
        raise SystemExit('共用環境出現範圍外相依')
    key = str(path)[1:]
    cls = 'A' if key in a else 'B'
    selected = a if cls == 'A' else b
    if selected.get(key) != sha:
        raise SystemExit('共用環境相依檔缺件或 SHA 不符')
    return pack / f'files-{cls}' / key

state_raw = frozen_context(context/'state.json', state_pin).read_bytes()
state = json.loads(state_raw)
acceptance = state['acceptance']
layout = state['contextLayout']
staging_ci = acceptance['stagingCiBootstrap']['nativeProof']
dedicated_ci = state['dedicatedCi']['evidence']

def proof_doc(ref):
    return json.loads(frozen_context(ref['path'], ref['sha256']).read_bytes())

refs = [state['evidence'], staging_ci, dedicated_ci, layout['previousPage'], layout['receipt'],
        proof_doc(layout['receipt'])['baseline']]
refs += proof_doc(staging_ci)['nativeEvidence'] + acceptance['stagingRecovery']['proofFiles']
refs += proof_doc(dedicated_ci)['nativeEvidence']
for ref in refs:
    frozen_context(ref['path'], ref['sha256'])
for name, sha in layout['files'].items():
    frozen_context(context/name, sha)
page = context/'AI_CONTEXT.md'
page_key = str(page)[1:]
page_pin = a.get(page_key) or b.get(page_key)
if not page_pin:
    raise SystemExit('共用閱讀頁缺件')
renderer = pack/'shared-context.py'
renderer_raw = renderer.read_bytes()
if hashlib.sha256(renderer_raw).hexdigest() != renderer_pin:
    raise SystemExit('renderer 與同版 Git 原件的 SHA 不符')
namespace = {'__name__': 'offline_retention_renderer'}
exec(compile(renderer_raw, str(renderer), 'exec'), namespace)
if namespace['render'](state, state_raw).encode('utf-8') != frozen_context(page, page_pin).read_bytes():
    raise SystemExit('封版共用閱讀頁和同版 state 的輸出不同，整批停送')
(pack/'context-required.json').write_text(json.dumps({
    'revision': state['revision'], 'stateSha256': state_pin,
    'required': {ref['path']: ref['sha256'] for ref in refs}
}, ensure_ascii=False) + '\n')
PYCODE

for class in A B; do
  (
    cd "$pack/files-$class"
    nice -n 10 ionice -c 3 sha256sum --check --strict "$pack/$class.SHA256SUMS"
    nice -n 10 ionice -c 3 tar --create --file="$pack/$class.tar" \
      --no-recursion --null --verbatim-files-from --files-from="$pack/$class.paths0"
    nice -n 10 ionice -c 3 tar --compare --file="$pack/$class.tar"
    nice -n 10 ionice -c 3 sha256sum --check --strict "$pack/$class.SHA256SUMS"
  )
done

# 在已掛載的加密目的地工作，確認 GitHub 及加密儲存都符合獨立核准收據。
(
  cd -- "$B_DEST"
  python3 - "$pack/delivery.approved.json" "$DELIVERY_APPROVAL_PIN" \
    "$GH_REPO" "$TAG" "$AGE_RECIPIENT" <<'PYCODE'
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

file, pin, repo, tag, recipient = sys.argv[1:]
raw = Path(file).read_bytes()
if hashlib.sha256(raw).hexdigest() != pin:
    raise SystemExit('送件核准收據的 SHA 不符')
approved = json.loads(raw)
if (repo, tag, recipient) != (approved['githubRepo'], approved['tag'], approved['ageRecipient']):
    raise SystemExit('GitHub、標籤或 AGE 接收者與核准收據不符')
if not re.fullmatch(r'[A-Za-z0-9._-]+/[A-Za-z0-9._-]+', repo):
    raise SystemExit('需要 GitHub.com 的 owner/repo')
if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', tag):
    raise SystemExit('標籤須為受限的新目錄名稱')
live = json.loads(subprocess.check_output(['gh','api','--hostname','github.com',f'repos/{repo}']))
if (live['id'], live['full_name'], live['visibility'], live['archived']) != (
        approved['githubId'], repo, 'private', False):
    raise SystemExit('GitHub repo ID、名稱、可見度或封存狀態和核准不符')
source = subprocess.check_output(['findmnt','-n','-T','.', '-o','SOURCE'],text=True).strip()
if (str(Path.cwd()), source) != (approved['storagePath'], approved['storageSource']):
    raise SystemExit('加密副本的實際目錄或儲存來源與核准不符')
PYCODE

  # 本人核准二。接收者和實際儲存已核對，只出密文及傳輸清單。
  tar -C "$pack" -cf - B.tar B.SHA256SUMS B.approved.json context-required.json | \
    age -r "$AGE_RECIPIENT" -o "$pack/B.tar.age"
  (cd "$pack" && sha256sum -- A.tar A.SHA256SUMS > A.transport.sha256)
  (cd "$pack" && sha256sum -- B.tar.age > B.transport.sha256)
  (cd "$pack" && sha256sum -- A.transport.sha256 B.transport.sha256)
  # 主責另存上列兩份傳輸清單的 SHA。
  mkdir -- "$TAG"
  cp -- "$pack/B.tar.age" "$pack/B.transport.sha256" "$TAG/"
  (cd "$TAG" && sha256sum --check --strict B.transport.sha256)

  # 本人核准一。指到上面剛核對的 GitHub.com 私有 repo。
  gh release create "$TAG" --repo "github.com/$GH_REPO" --title "$TAG" \
    "$pack/A.tar" "$pack/A.SHA256SUMS" "$pack/A.transport.sha256"
)
```

GitHub 只接核准的甲類，私密清冊只放在乙類密文內。Release 另存 tag、資產名稱與 SHA 回條。超過單檔限制時按已核准清單分包，逐包出雜湊。乙類明文只在核准的受限磁碟暫存。任何檔案內容漂移、缺件、授權未定或依賴跨出 scope 時，保留原件與未上傳封包，交主責重核後再出件。

## 11/29 還原演練命令草稿

在 Mac 的全新隔離目錄驗證，最好由未拿過原件的接手者操作。不能依賴開發機或還原後還指回舊機的連結。GitHub、加密目的地和解密身份依 11/27 核准範圍登入或取用。兩個 `*_TRANSPORT_PIN` 填 11/27 另存的核准指紋。要證明哪一份檔可恢復，必須用「從目的地拿回來」的 bytes 做驗證。

```sh
# Mac：備妥 gh、age 與 GNU coreutils/tar，本段各命令使用 GNU 版本的選項
umask 077
set -eu
df -h "$RESTORE_SCRATCH"
restore="$(mktemp -d "$RESTORE_SCRATCH/ops31.XXXXXXXX")"
mkdir "$restore/a" "$restore/b" "$restore/inner"
gh release download "$TAG" --repo "github.com/$GH_REPO" --dir "$restore" --pattern 'A.*'
(cd "$restore" && printf '%s  A.transport.sha256\n' "$A_TRANSPORT_PIN" | gsha256sum --check --strict)
(cd "$restore" && gsha256sum --check --strict A.transport.sha256)
gtar -tf "$restore/A.tar"  # 核 archive 的路徑清單後才解開
gtar --extract --file="$restore/A.tar" --directory="$restore/a" --no-same-owner
(cd "$restore/a" && gsha256sum --check --strict "$restore/A.SHA256SUMS")

# 依送件核准收據，在 Mac 取回該儲存來源的 "$TAG" 目錄下兩個 B 檔，放入 "$restore"。
(cd "$restore" && printf '%s  B.transport.sha256\n' "$B_TRANSPORT_PIN" | gsha256sum --check --strict)
(cd "$restore" && gsha256sum --check --strict B.transport.sha256)
age -d -i "$AGE_IDENTITY_FILE" -o "$restore/B.inner.tar" "$restore/B.tar.age"
gtar -tf "$restore/B.inner.tar"
gtar --extract --file="$restore/B.inner.tar" --directory="$restore/inner" --no-same-owner
gtar -tf "$restore/inner/B.tar"  # 空路徑、絕對路徑、越界／未核項均拒絕解開
gtar --extract --file="$restore/inner/B.tar" --directory="$restore/b" --no-same-owner
(cd "$restore/b" && gsha256sum --check --strict "$restore/inner/B.SHA256SUMS")

# 在離線副本對照所有環境相依與兩天的清冊。兩個來源目錄填原機絕對路徑。
python3 - "$restore" "$BASELINE_SOURCE" "$SEALED_SOURCE" "$B_APPROVAL_PIN" <<'PYCODE'
import hashlib
import json
from pathlib import Path
import sys

restore, baseline, sealed = map(Path, sys.argv[1:4])
pin = sys.argv[4]
raw = (restore/'inner/B.approved.json').read_bytes()
if hashlib.sha256(raw).hexdigest() != pin or baseline == sealed:
    raise SystemExit('乙類核准清單不符或來源日期重複')
files = json.loads(raw)['files']
for root in (baseline, sealed):
    for name in ('inventory.json', 'SHA256SUMS'):
        path = root / name
        digest = files[str(path)[1:]]
        if hashlib.sha256((restore/'b'/path.relative_to('/')).read_bytes()).hexdigest() != digest:
            raise SystemExit('清冊 SHA 不符')

context = json.loads((restore/'inner/context-required.json').read_bytes())
for name, digest in context['required'].items():
    rel = Path(name).relative_to('/')
    candidates = [restore/cls/rel for cls in ('a','b') if (restore/cls/rel).is_file()]
    if len(candidates) != 1 or hashlib.sha256(candidates[0].read_bytes()).hexdigest() != digest:
        raise SystemExit('共用環境相依 SHA 不符或缺件')
print('清冊與共用環境相依 SHA 相符', context['revision'], context['stateSha256'])
PYCODE
```

- OPS 要用同版 restore point／control manifest 驗證 tar 與收據，並打開一個有失敗結果的 receipt。逐檔 SHA 相符後再核對受審 commit。環境驗收先用復原的 `context-required.json` 對甲、乙解出的所有原件逐檔核 SHA，再用 Git 同版取回 renderer。因為收據有 Linux 絕對路徑，Mac 請用隔離 Linux 環境重建原目錄，接著執行 `python3 -B shared-context.py --root /home/chenkuichen/.config/jcv-development check`，核結果的 revision 和 state SHA 等於出件紀錄。保留原 state bytes，所有服務與 autosync 保持停用。
- RS 選 `financial-extracted-final/` 實際被 RS-34 讀到的三份財報原件。用 RS-34 同版 `input-manifest.json` 核路徑和逐檔 SHA，再照 RS-34 `research/docs/imap/rotation/README.md` 第 7 節替換 `--archive` 指到恢復目錄，讓同版腳本只讀原件並寫入全新的 `--output` 目錄。三份讀回一致才算離線必要原件演練成功。另核一份非公開候選及其負件，確定候選未升格。
- 清冊也要由接手人從乙類目的地回讀。依解密的 `B.approved.json` 找兩個日期的 `inventory.json` 與 `SHA256SUMS`，共四份，核對 SHA 後由 JSON 讀得到敏感、待核、Git 同版及另案的分類。保全前另存的指紋要吻合。
- APP 由接手人根據匯出的任務與審查資料查到 APP-43／OPS-30／一張 RS 任務及其 proof。在另一端用同版 recipe 讀附件，記下任務 ID、版本、SHA 和文字是否可見。Launcher 只查設定與來源版本，重立 `current` 相對指標前先比對核准的 release 目錄，不在本次演練開啟排程或復活舊隊列。
- 負件使用隔離目錄中的另一份驗收清單，把一條預期 SHA 改成異值，或指向一份缺件的測試位置，確認驗證回非零。對任何驗證失敗保留命令輸出，寫清缺件、主責與下次時段，保持舊端原件可讀。錯密碼或錯身份須解密失敗且不展開，檢查不可拿同機源資料補一個假成功。

APP-43 的正式時段、MacBook Pro runner、受控重啟、帳務、停機及刪碟另按各主責驗收。本票只交付唯讀盤點及操作草稿。
