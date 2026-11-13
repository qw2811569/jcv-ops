# 各 repo 公開可行性與 Actions 額度評估

**目前沒有 repo 可直接公開：P1、P3 建議只評估另建純程式 repo；P4、RS 不建議公開原庫；OPS 清理後才可考慮公開；P2 不需要。**
**本人現在不用改設定；這份只讀報告可供決定下一張清理或分拆工單，改公開、改寫歷史與 force push 都須另外核准。**

查詢／掃描日期：**2026-11-13（Asia/Taipei）**。本次只修改本報告；沒有改 repo 可見度、Actions 設定、變數、ruleset、來源檔或歷史，沒有測試秘密是否有效、操作 VM 或使用付費雲端資源。

## 結論與可免計的分鐘

| Repo | 結論 | 主要理由 | 已 hosted／全部 hosted 同速月模型 |
| --- | --- | --- | ---: |
| P1 `portfolio-dashboard`（舊稱 `test`） | **C：另建純程式 repo** | 目前仍有持倉 checkpoint，歷史又混合資料、憑證候選與維運資訊；不適合整庫公開。 | 227／18,929 |
| P3 `jcv-podcast` | **C：另建純程式 repo** | 節目材料、研究輸入與工具同庫；稿件公開狀態及原始資料再散布權未逐件證明。 | 22／2,440 |
| P4 `jcv-courses` | **D：不建議公開原庫** | 教材本身就是產品，另有 owner-trades、研究原件與 frozen-inputs；保密／授權代價高於本案可證明的 CI 收益。 | 33／892 |
| RS `jcv-self-media` | **D：不建議公開原庫** | 研究正本、原始資料、圖片及歷史內容是主要資產；原本已 hosted，省額度空間小。 | 74／74 |
| OPS `jcv-ops` | **B：清理後可考慮公開** | 規則未命中憑證候選，但目前及歷史有操作帳號 email、主機／project／網路資訊；先處理內容與 commit 身分資料。 | 15／15 |
| P2 `jcv-agent-bridge` | **不需要** | 已封存、不跑 CI，本張不掃描或搬遷。 | 不納入 |
| 五個目標 repo 合計 | **沒有 A：可直接公開** | 公開原庫與分拆純程式庫是不同決策。 | **371／22,350** |

分鐘引用 [OPS-3 用量表](ci-hosted-fallback.md#用量結論)（[PR #5](https://github.com/qw2811569/jcv-ops/pull/5)）：視窗是 2026-10-14 12:31:23 UTC 至 2026-11-13 12:31:23 UTC，共 30 天。逐 job 向上取整，右欄包含原 self-hosted 工作按相同速度換算，**不是帳單、實際省下的分鐘或分拆後的承諾**。本張未切換，所以本次實際節省為 **0 分鐘**。

若全部適合搬的工作改在公開 repo 的標準 GitHub runner 執行，可免扣相應的私有計算額度；22,350 是包含 native 工作的整體情境數，不能全數承諾。原已 hosted 的 371 分鐘才是目前已觀測 hosted 基線；P1／P3／P4 的實際可搬範圍仍受 OPS-3 的路由合約、資源與 native 驗收限制。分拆只搬部分測試時，須重算那部分分鐘；P3 現行 `fast`＋`app-python313` 的歷史同名 job 模型是 1,579 分鐘，剩餘不能直接當成可搬的工作。

## 掃描範圍與可重現邊界

開工 `shared-context.py check`：**PASS，revision 131**；physical cwd 是 OPS-4 工作樹，host 為開發機。先由既有 clone 在本任務 `.tmp/ops-4/` 建立 mirror，再於 mirror fetch 所有遠端 branch／tag；沒有在來源工作樹 checkout、reset、清理或寫檔。P1 的遠端現名已用 GitHub metadata 確認為 `qw2811569/portfolio-dashboard`。

| Repo | 預設分支／固定 SHA | 遠端 refs | 歷史 commit | 歷史 blob | 目前路徑 |
| --- | --- | --- | --- | --- | --- |
| P1 | `main` / `60096585310c0e77eb618b0dcac139e624b6315a` | 1,040 | 6,586 | 22,566 | 3,447 |
| P3 | `migration/podcast-standalone-20261007` / `8ceef5a87eb070ff410f29fe7e4caf4b7f58f08a` | 255 | 1,090 | 16,758 | 4,877 |
| P4 | `migration/standalone-20261007` / `e55638463c54b8548b508a1f4b9151305f2a6329` | 84 | 398 | 8,620 | 8,493 |
| RS | `main` / `d14bc92630b8f1e51bea39521ed0e80eb0b9e878` | 34 | 427 | 7,537 | 1,852 |
| OPS | `main` / `127eeaddf2c48fb5b0d4ebdd72db541a69486dc2` | 3 | 18 | 95 | 63 |

表中「目前」是 fetch 當下的**遠端預設分支已提交內容**；歷史涵蓋所有遠端分支與 tag 可達的所有 blob（Git 儲存的檔案內容版本），包含已刪除、改名及舊分支檔案。另掃本機保留 refs 的聯集，總共 **9,821 個 commit／60,842 個 blob**（跨 repo 相同內容分開計算）；本機獨有的命中另列於 proof 收據，不冒充已在 GitHub 曝光的內容。遠端 heads／tags 與 `ls-remote` 清單逐項比對，差異 **0**；完整性檢查缺失物件 **0**。RS 原本缺少 3,829 個物件，已在 scratch 完整 fetch 後補齊，沒有把 partial clone 當完整掃描。

沒有 `gitleaks`／`trufflehog`，所以用本任務自寫規則在記憶體讀取每個 blob 及 commit body（另對全部 blob 補掃姓名／帳戶欄位、市話與身分格式）：涵蓋 GitHub、Google OAuth／API key、Slack、AWS、Notion、sk 類 key、JWT、私鑰、credential literal、`.env`／credential 路徑，以及 email、台灣手機／市話／身分格式、姓名／帳戶欄位候選、財務資料路徑、來源／素材／稿件路徑與基礎設施格式。秘密比對只保存路徑、blob、commit、類型及範圍，**不保存或輸出命中原文、不登入驗證有效性**。規則與九個人工合成正負控制結果留在 proof；它們只驗證掃描器規則，不代替真實 corpus 掃描。

PDF 以本任務隔離的 parser 在記憶體抽文字，Office 檔解開 XML 掃描；沒有 OCR、解密、執行巨集或向外部服務傳檔。二進位原始 bytes 仍掃憑證格式；個資／IP 格式以文字及可抽取文字為準。附件、圖片中的字、壓縮包、資料庫及其他無法解讀的內容不能因此宣稱乾淨。

此表是全部本機＋遠端 refs 聯集的抽取收據，同一 blob 不重複抽取；不是檔案路徑數，也不是遠端曝光表。

| Repo | PDF 有文字 | PDF 無文字 | PDF 失敗 | Office 成功 | Office 失敗 | 二進位 blob |
| --- | --- | --- | --- | --- | --- | --- |
| P1 | 4 | 0 | 0 | 7 | 0 | 909 |
| P3 | 44 | 3 | 0 | 15 | 0 | 1397 |
| P4 | 75 | 0 | 0 | 1 | 0 | 1519 |
| RS | 94 | 3 | 0 | 15 | 0 | 1099 |
| OPS | 0 | 0 | 0 | 0 | 0 | 0 |

來源工作樹的未提交內容不會因改公開而自動上傳，因此不算入曝光件數；開工時 P1 有 1 筆、P3 有 275 筆 porcelain 狀態項目，其他來源 repo 為 0。來源 HEAD、index hash 與狀態清單前後比對皆一致，結果見 proof；本張只在自己的工作樹及 scratch 寫檔。

## 各類曝光件數與嚴重度

下表每格是 **目前預設分支／全部遠端歷史**的「不同 blob 命中數」。同內容多處出現只算一件，內容改版另算；一件可同時屬多類，所以不能把欄位相加。歷史包含目前，不能把兩個數字相加。這些是**需審查的候選件數**：email 可能是公開作者、手機格式可能是數字誤判、財務路徑可能是 fixture，素材路徑也不等於侵權；逐件授權、真實性及發布狀態尚未確認。

| Repo | 秘密候選 | 個人／財務候選 | 授權待核素材 | 發布待核內容 | 基礎設施候選 |
| --- | --- | --- | --- | --- | --- |
| P1 | 9／43 | 69／424 | 201／1,365 | 57／216 | 244／2,187 |
| P3 | 10／183 | 206／651 | 690／1,838 | 1,071／2,995 | 121／1,469 |
| P4 | 34／37 | 266／291 | 5,310／5,751 | 1,399／1,429 | 581／748 |
| RS | 5／34 | 35／205 | 1,240／4,086 | 572／2,082 | 7／96 |
| OPS | 0／0 | 9／25 | 0／0 | 0／0 | 42／65 |

秘密欄是明確憑證格式與較寬 credential literal／檔名規則的去重聯集，並非有效秘密的數量。**所有憑證候選是否仍有效均為 unknown**；憑證前綴／結構規則與較寬規則分列如下。即使為 0，也只代表本輪規則未命中，不能當成沒有秘密的保證。測試檔內的 JWT／sk 字串、來源網頁的 API 設定、URL 中碰巧符合格式的文字都可能命中；不能據此斷言是本人的有效秘密。P1 的歷史另命中實際私鑰結構，路徑與 commit 列在下表，仍不測試其用途或有效性。

| Repo | 憑證前綴／結構規則：目前／歷史 | 較寬規則：目前／歷史 | 命中類型（不含值） |
| --- | --- | --- | --- |
| P1 | 2／11 | 8／37 | API key with sk prefix、JWT、credential file path、credential literal candidate、private key |
| P3 | 2／3 | 8／181 | API key with sk prefix、JWT、credential literal candidate |
| P4 | 11／11 | 33／36 | API key with sk prefix、Google API key、JWT、credential literal candidate |
| RS | 5／9 | 0／27 | API key with sk prefix、Google API key、JWT、credential literal candidate |
| OPS | 0／0 | 0／0 | 本輪規則未命中 |

commit 的作者／提交者 metadata 與訊息也會公開，另按 commit 計數，**不混入 blob 表**：

| Repo | 個資格式 commit | 憑證格式 commit | credential literal commit | 基礎設施格式 commit |
| --- | --- | --- | --- | --- |
| P1 | 5197 | 0 | 1 | 180 |
| P3 | 857 | 0 | 0 | 2 |
| P4 | 348 | 0 | 0 | 1 |
| RS | 391 | 0 | 0 | 1 |
| OPS | 9 | 0 | 0 | 0 |

代表證據只列檔案路徑、含該 blob 的 commit 與類型；不重印任何個資、秘密值、付費內容或未發布稿件原文。

| Repo | 類型 | 代表路徑 | 含該內容的 commit |
| --- | --- | --- | --- |
| P1 | 秘密格式候選；有效性 unknown | `.anythingllm-storage/comkey/ipc-priv.pem` | `cbde5d13060d751052b53def0627fcdd5cd21061` |
| P1 | 個人／財務候選 | `checkpoints/20260326-124913-holdings-stable/state/holdings.json` | `60096585310c0e77eb618b0dcac139e624b6315a` |
| P1 | 再散布權待核 | `docs/design-handoff/2026-05-05設計交接檔/screenshots/desktop/12-log.jpg` | `60096585310c0e77eb618b0dcac139e624b6315a` |
| P1 | 發布狀態待核 | `docs/archive/2026-Q2/research-history/gemini-vm-migration-blindspot.md` | `60096585310c0e77eb618b0dcac139e624b6315a` |
| P1 | 基礎設施候選 | `deploy/actions-runner/staging-ci-reconcile.py` | `60096585310c0e77eb618b0dcac139e624b6315a` |
| P3 | 秘密格式候選；有效性 unknown | `podcast/ep62/上週大小事開獎/raw/news-ardentec-price-20261008.html` | `c99698ecbd2de85d07a20343d539cd49085731c3` |
| P3 | 個人／財務候選 | `podcast/holdings-disclosure-ledger.json` | `2b745b8f00da9817a71586bf9738a1cd3f6b4f01` |
| P3 | 再散布權待核 | `podcast/ep58/上週大小事開獎/raw/forward-20261003/finmind-TaiwanStockFinancialStatements-2327-2025-01-01-2026-10-03.json` | `8ceef5a87eb070ff410f29fe7e4caf4b7f58f08a` |
| P3 | 發布狀態待核 | `podcast/ep61/cowork/staged/broadcast-script.md` | `c99698ecbd2de85d07a20343d539cd49085731c3` |
| P3 | 基礎設施候選 | `deploy/blocked-data-mirror.md` | `a9a70e04bb0f99211ee2213a98da4f7448492206` |
| P4 | 秘密格式候選；有效性 unknown | `lecture/新手投資講座/industry-map/archive/legacy-929/q4-selection-20260917/proof-extension/r93-external-target-refresh/valuation-followup/raw/3491-cmoney-forum-fubon-2000.html` | `e55638463c54b8548b508a1f4b9151305f2a6329` |
| P4 | 個人／財務候選 | `lecture/新手投資講座/assets/market-charts/owner-trades.json` | `e55638463c54b8548b508a1f4b9151305f2a6329` |
| P4 | 再散布權待核 | `docs/specs/imap/earnings/2026-10-20-batch1/raw/2330-mops-deck.pdf` | `e55638463c54b8548b508a1f4b9151305f2a6329` |
| P4 | 發布狀態待核 | `lecture/新手投資講座/9月29日-新版課程敘事與遊戲v2共識稿.md` | `e55638463c54b8548b508a1f4b9151305f2a6329` |
| P4 | 基礎設施候選 | `migration/industry-map/o1-production-20261009/run-production.sh` | `e55638463c54b8548b508a1f4b9151305f2a6329` |
| RS | 秘密格式候選；有效性 unknown | `stock-reports/2026-07-19-wafer-silicon-sector/corpus/pipeline/sources.jsonl` | `d14bc92630b8f1e51bea39521ed0e80eb0b9e878` |
| RS | 個人／財務候選 | `podcast/holdings-disclosure-ledger.json` | `b19eea0420e6db6cd44fede1972b0abbd82ddc4d` |
| RS | 再散布權待核 | `stock-reports/2026-09-15-wave-candidates/corpus/market-wide/q4-selection-20260917/proof-extension/r90-q4-audit/group-a/2344-2026q2-conference.pdf` | `0a2b256beb67b519a8c05fd369912b2da8ebef20` |
| RS | 發布狀態待核 | `stock-reports/2026-09-15-wave-candidates/corpus/evidence-closure/industry-a.md` | `d14bc92630b8f1e51bea39521ed0e80eb0b9e878` |
| RS | 基礎設施候選 | `docs/archives/mac-local/2026-10-12/README.md` | `43b38b01b6261aeb222a83f849cba92c583514a2` |
| OPS | 個人／財務候選 | `ci-control/wake.py` | `127eeaddf2c48fb5b0d4ebdd72db541a69486dc2` |
| OPS | 基礎設施候選 | `docs/dev-resize-recovery.md` | `366a52cf280484ba646a1963238aaa0bcde392b8` |

嚴重度與必要處理如下：

| Repo | 秘密 | 個人與財務 | 第三方／付費內容 | 未公開內容 | 內部基礎設施 |
| --- | --- | --- | --- | --- | --- |
| P1 | **擋公開**：歷史候選未逐件排除；真秘密須由保管者另案撤銷／輪替 | **擋公開**：目前 checkpoint 的 holdings 是含 `qty`／`cost` 等欄位的 21 筆紀錄；不發布其值 | **公開前要清**：來源快取、圖片與研究／備份材料先核權利 | **公開前要清**：研究／設計資料先核已發布版本 | **公開前要清**：部署與操作資訊移出公開內容 |
| P3 | **擋公開**：憑證格式／literal 候選待核對 | **擋公開**：持倉揭露 ledger、對帳材料及 email 候選待核對 | **擋公開**：FinMind raw、原始財報及圖片的再散布權未證明 | **擋公開**：逐集稿件與研究材料沒有逐件可公開收據 | **公開前要清**：runtime／部署文件去識別 |
| P4 | **擋公開**：歷史候選待核對 | **擋公開**：`owner-trades.json`、email 及財務候選待核對 | **擋公開**：教材、PDF、圖片及 frozen-inputs 需保留／取得發布權 | **擋公開**：課程與研究草稿無完整發布核對 | **公開前要清**：部署、審查與操作收據去識別 |
| RS | **擋公開**：歷史候選待核對 | **擋公開**：持倉揭露、對帳及個資候選待核對 | **擋公開**：研究 corpus 與備份分支原件未核再散布權 | **擋公開**：研究正本與歷史稿件無逐件公開核准 | **公開前要清**：歷史操作文件去識別 |
| OPS | 規則未命中；仍須保留重掃門檻 | **公開前要清**：操作帳號 email 與 commit 身分資料 | 本輪未命中素材類；純自有程式可接受，但發布前仍要確認授權 | 本輪未命中節目／課程類；操作文件的公開範圍要核准 | **公開前要清**：主機／project／IP／操作手冊；本人可逐項決定可接受的公開資訊 |

上述「未公開」件數是發布狀態**待核對的內容集合**，不是斷言所有舊節目尚未播出、所有課程尚未發布；公開節目也不自動授權把底層 raw、個資與研究原件一併散布。公開網站上可讀到的財報也不自動等於有權把原件打包再散布。

## 分拆或清理的可行性與維護成本

**C 方案一律另建乾淨歷史的新 repo，只選入已審查程式、原創合成 fixture 與必要依賴清單。** 不把整庫 fork、完整舊歷史、真實 holdings、課程／節目稿、raw、付費資料、私有憑證或私有 artifact 搬過去；公開 CI 不持有讀取私有庫的 token。程式授權與 commit 作者公開身分也須先定案。這裡是可行性判斷，沒有實作分拆或驗收分拆 CI。

| Repo | 可拆的候選邊界 | 不能算進公開 CI 的部分 | 相對目前的維護成本與判斷 |
| --- | --- | --- | --- |
| P1（C） | `src/`、`api/_lib/` 的純邏輯與必要測試，依來源相依逐項縮小白名單 | 真實 checkpoint／Blob 備份、FinMind raw、部署、native canary，以及未去識別 fixture／視覺基準 | **高**：`npm` 檢查、docs／fixture／路由 hash 合約互相連動；多一份發布／同步與來源 SHA 核對流程。收益潛力最高，但須先用小模組實跑再量分鐘，不能承諾 18,929 全免。 |
| P3（C） | `podcast/tools/`、`podcast/app-tools/` 中可獨立離線測的模組；只帶經審查方法檔與合成輸入 | 節目、研究 raw、真音訊、Notion／正式製作、native systemd／cgroup 驗收 | **中至高**：現行 CI 會讀方法檔、repo 測試及 Git 歷史；拆後需固定介面與 fixture，另維護私有製作線的整合驗證。可先評估兩個離線 job，但 1,579 分鐘也不是已證明的分拆收益。 |
| P4（D） | 若日後有產品需求，可另拆不含教材的遊戲／IMAP 純引擎 | 目前 `lecture/` 5,796 檔與 `frozen-inputs/` 107 檔、教學答案、owner trades、研究及 native 收據 | **高**：引擎、教材與真實 frozen inputs 混合；要另外重做可公開 fixture 及素材授權，892 分鐘模型不足以證明值得。 |
| RS（D） | 若日後要提供開源工具，可另拆 `research/scripts/` 中純 validator | `stock-reports/`、研究 ledger／corpus、原始報告與私人內容 | **中至高**：validator 目前依賴研究樹與來源契約；為 74 分鐘另維護同步、fixture 及驗收收據，成本未經試行量測，不建議以省分鐘為理由公開正本。 |
| OPS（B） | 整庫程式可望開放，先將環境 facts／帳號改為設定介面，文件使用匿名範例 | 目前與舊版操作帳號、主機／project／網路資訊及未核准歷史 | **低至中**：庫小且已有離線檢查，但舊版也要處理。只修改目前版本不能消除歷史；若選保留同一 repo，移除舊值就涉及**改寫歷史＋force push，須本人另行核准**。也可另案新建乾淨庫，原私有庫保留。 |

分出 repo 的綠燈不會自動成為原私有 repo 的 required check；下一張工單須證明收據對應同一份程式／來源 SHA，並保留原庫整合檢查，不能把公開庫 fixture 的成功當成私有產品、正式製作或 native 驗收通過。維護成本是根據相依關係的定性判斷，沒有工時試行資料。

## 公開 repo 與 self-hosted runner 的邊界

公開 repo 讓陌生人可 fork 並送 PR；PR 可改程式、安裝腳本乃至 workflow。即使 fork 的 `GITHUB_TOKEN` 是唯讀、取不到 repo secrets，程式仍可能讀 VM 上的檔案、接觸網路／其他工作或留下影響。GitHub 官方建議幾乎不要在公開 repo 使用 self-hosted runner；ephemeral registration（每次臨時註冊執行器）也不等於每次都拿到乾淨、無資料的 VM。[官方 runner 安全指引](https://docs.github.com/en/actions/reference/security/secure-use#hardening-for-self-hosted-runners)

逐一讀取遠端所有 branch／tag tip 的 workflow：P1 **109**、P3 **50**、P4 **13**、RS **9**、OPS **1** 個不同「路徑＋blob」版本，YAML 解析失敗 **0**。這不等於所有版本都會自動執行；表列目前預設分支與仍存在分支上的風險入口，不把舊分支當成已退役。

| Repo／workflow 與 job | 目前或分支上的事件／路由 | 公開前必要處理（本張未做） |
| --- | --- | --- |
| P1 `ci.yml`：`detect-paths`、`verify-local`、`verify-agent-bridge` | `pull_request`／push／dispatch；PR 的 detect 依變數，heavy 仍可到 VM，且 checkout PR head | 外部 PR 全改 GitHub 標準 runner；同步核准 heavy 路由合約、依賴與資源驗收；不能只開 `CI_HOSTED_AVAILABLE` 就宣稱完成。 |
| P1 `pr-scope.yml / pr-scope`、`visual-canonical-gate.yml / canonical-visual` | PR 可到 VM；visual 明確 checkout PR head | PR 用 GitHub runner；visual 先補 OS dependencies 及原基準驗收。job 裡後做 trusted-base 檢查不足以保護已分派的 VM。 |
| P1 `ci-hosted-fallback.yml / recover` | `workflow_run`，可能源自 PR；self-hosted | 限可信來源、固定受保護程式版本，核對 recover 腳本不執行 PR head／不信任 PR artifact；不能因為是 `workflow_run` 就視為安全。 |
| P1 `backlog-sentinel.yml / backlog-tracker`、`nightly-health.yml / health`、`weekly-health.yml / health` | protected push／schedule／dispatch 候選，仍用 VM | 能搬的純檢查改 hosted；若保留 VM，限制可信 branch／actor 及固定來源，重核目前保護設定。 |
| P1 `ci-queue-slo.yml / queue-slo`、`ci-runner-bootstrap.yml / runner-bootstrap`、`runner-cancel-canary.yml / runner-cancel-victim, runner-cancel-successor` | schedule／手動／reusable；bootstrap 與 canary 驗指定 runner | native 留私有、可信事件且明確授權的入口；不可讓 fork／任意 ref 呼叫 VM。`runner-canary-preflight` 本來已 hosted，不需搬。 |
| P3 `podcast-ci.yml / fast, app-python313` | PR／push／dispatch；依變數可落到 VM | PR 固定 hosted，核對六分鐘時限與瀏覽器依賴；VM 只保留私有可信 native 工作。 |
| P3 分支 `friday-operator-ci.yml / friday-operator`、`podcast-desktop-preflight-native.yml / native-supplemental` | 舊分支仍有 PR 事件與 self-hosted，沒有 job 級可信事件條件 | 去除公開 PR 的 VM 路由；native 只留私有可信人工／受保護來源，hosted 離線測試不能替代它。 |
| P4 `p4-ci.yml / quick-checks, imap-tests`、`imap-market-migration.yml / imap-tests` | PR 到 VM；前者只有手動選項可 hosted，後者對舊目標分支 | PR 改 hosted 並補 Chromium dependencies；逐一處理舊目標分支，不能只改預設分支。 |
| P4 分支 `p4-refdata-shadow.yml / offline-tests` | `feat/imap-v351` PR／分支 push 到 VM | 同樣改 hosted 或限私有可信入口；確認舊分支是否仍用，不能假設不存在。 |
| RS `ci.yml / forecast-registry, test`、`forecast-registry.yml / forecast-registry-main`；OPS `check.yml / check` | 預設分支與本輪全部遠端 tip 均未見 self-hosted 路由 | 已在 GitHub runner；維持最小 token 權限，重新檢查公開後的 fork 核准政策及 workflow 的寫入能力。 |

只在 workflow 加一個「同 repo PR」或作者白名單判斷不構成完整安全邊界，因為可變更的 PR workflow／程式可能繞過它。若公開庫仍能使用 VM，須在 runner 存取／派工控制層阻止不可信 workflow，並把 native 入口留在私有、受保護的可信流程；不能把核准 fork 執行當成隔離保證。這些是公開前條件，沒有在本張改動或驗收。

本輪五庫的 Actions API 都回 `enabled=true`、`allowed_actions=all`、`sha_pinning_required=false`；預設 workflow token 為 `read`，不允許它核准 PR review。這只描述預設值，job 仍可能另外宣告寫入權限。fork contributor approval 的唯讀 API 五庫皆回 **HTTP 422 Validation Failed**，所以**目前及改公開後實際會採用哪種核准政策仍為 unknown**；本輪沒有為了讀值去變更可見度或設定。

## GitHub 官方規則（2026-11-13 查詢）

- **公開不代表一切無限制**：公開 repo 的**標準** GitHub-hosted runner 計算用量免費，不扣 included compute usage；larger runner（另選的較大型 runner）即使公開也要計費。免費計算分鐘不表示 storage、cache 或其他服務都無費用。[Actions 計費](https://docs.github.com/en/billing/concepts/product-billing/github-actions)、[runner 費率](https://docs.github.com/en/billing/reference/actions-runner-pricing)
- **並行與時限仍在**：標準 hosted 同時 job 上限 Free **20**、Pro **40**，兩者 macOS 子上限皆 **5**；單 job 最多 **6 小時**，整個 workflow 最多 **35 天**（含等待／核准），各 workflow 自訂的更短 timeout 仍生效。這些是方案級限制，不是本帳號目前已核准的實測配額。[Actions limits](https://docs.github.com/en/actions/reference/limits)
- **私有免費額度按 owner 共用**：官方目前用金額表示 included compute usage，Free 每帳期 **US$12**、Pro **US$18**；以標準私有 Linux x64 **US$0.006／分鐘**折算才是 **2,000／3,000 分鐘**，不是每個 repo 各領一份；其他符合條件的計算用量也可能共扣。Free／Pro 的 artifact 儲存量分別是 **500 MB／1 GB**，cache 免費量另計每 repo **10 GB**。本帳號方案、實際帳期餘額及 storage 用量未讀回。[方案包含量](https://docs.github.com/en/billing/concepts/product-billing/github-actions#included-compute-usage-and-storage)、[逐 job 取整與費率](https://docs.github.com/en/billing/reference/actions-runner-pricing)
- **fork 核准政策**：公開庫可要求「GitHub 新手且首次貢獻」、「所有首次貢獻」或「所有外部貢獻者」先核准；官方預設是首次貢獻者。本案若另案公開，應先核對並採所有外部貢獻者核准，再配合 hosted／私有 native 邊界；首次 PR 合併後可能不再受首次貢獻政策擋住。`pull_request_target` 在 base context 執行，會繞過這項 fork 核准政策，所以不得 checkout／執行不可信 PR code；`workflow_run` 也須防止不可信產物進入高權限流程。等待核准超過 **30 天**會失敗。[repo Actions 設定](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository#controlling-changes-from-forks-to-workflows-in-public-repositories)、[核准 fork run](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/approve-runs-from-forks)、[安全指引](https://docs.github.com/en/actions/reference/security/secure-use)
- **公開是不可保證收回的發布**：完整可達歷史、程式與對話會變得可讀；官方特別說明 Actions 歷史及 log 也會對所有人可見，改回私有後外界的 public forks 不會跟著變私有。不能只掃目前檔案或事後刪檔就宣稱收回。[變更可見度的後果](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility)

搜尋與官方頁抓取均使用 Moli 1.1.19；Brave／Yahoo 可用，DuckDuckGo 遇 CAPTCHA，沒有繞過驗證。GitHub connector 對 RS／OPS metadata 回 404，所以這兩庫與 connector 未提供的 Actions 設定讀取使用現有 authenticated `gh api`；沒有申請新權限或顯示憑證。

## 交件與尚未證明

- 本次 `python3 -B scripts/check.py`：**PASS**；`git diff --check` 與交件文件的秘密／個資值掃描結果保存在 proof。proof 包含每庫結論、曝光計數、分鐘來源、掃描器及版本化收據；不含命中原文。
- 沒有逐件證明憑證是否有效、email／電話是否為真、素材再散布權、稿件是否已播出／發表；候選數不是確認違規／洩密數，0 也不是安全保證。
- 未全面掃描 GitHub issues、PR／review 討論、Actions logs／artifacts、Release 附件、LFS 實體物件、未廣告或已刪遠端 refs、reflog／不可達物件、外部備份及 submodule repository。改公開前必須另案覆核這些發布面；本報告不給任何原庫直接公開許可。
- 未做圖片／掃描 PDF 的 OCR、加密檔解密、任意壓縮包／資料庫展開；抽字失敗或沒有文字的檔案保留為未證明，未略過後宣稱乾淨。
- 未變更可見度、設定或歷史，未撤銷／輪替秘密，未實作分拆、runner 改線、hosted canary 或正式／native 驗收。公開方案收益與分拆工時尚未量測，22,350 分鐘不是節省保證。
- 本張的 PR 合併只納入這份評估文件；不授權任何 repo 公開、資料搬遷、歷史改寫或正式環境操作。
