# GitHub hosted CI 備援盤點與操作卡

**全部改走 GitHub 免費額度不夠用：近 30 天已執行工作的同速折算約需 22,350 分鐘，Free 2,000／Pro 3,000 分鐘都不足。本人現在不用動手切換；之後只在核對帳期餘額、完成各 repo 的開關與審查後，分批啟用有限備援。**

本報告是 OPS-3 的唯讀盤點與候選接線建議，未執行切換。方案與當期餘額為 **unknown**；不可把下表當成帳單或「還剩多少免費分鐘」。

## 用量結論

量測視窗：**2026-10-14 12:31:23 UTC 至 2026-11-13 12:31:23 UTC**，即台北時間 10/14 20:31:23 至 11/13 20:31:23，整整 30 天；以此期間建立的 run 為母體。全量讀取五個 repo 的 **2,830 個 run、2,883 個 attempt、4,387 筆去重 job**。attempt 是同一 run 的重跑次數，job 的執行秒數要逐筆加總，不能用整條流程的起迄時間（會混入排隊或低估平行工作）。

| Repo | run | 已分派且完成 job | 已 hosted 分鐘 | self-hosted 同速折算分鐘 | 全部 hosted 同速分鐘 |
| --- | --- | --- | --- | --- | --- |
| P1 | 2,250 | 1,974 | 227 | 18,702 | 18,929 |
| P3 | 386 | 424 | 22 | 2,418 | 2,440 |
| P4 | 153 | 211 | 33 | 859 | 892 |
| RS | 26 | 49 | 74 | 0 | 74 |
| OPS | 15 | 15 | 15 | 0 | 15 |
| 合計 | 2,830 | 2,673 | 371 | 21,979 | 22,350 |

這 2,673 個已分派工作合計 **1,240,994 秒＝20,683.23 實際工作分鐘**；按每個 job 個別向上取整，才是表中的 **22,350 分鐘**。成功、失敗與已實際開跑的取消工作都算，重跑也算；另有 **879 個 skipped、835 個未分派**，沒有把 placeholder `started_at` 或等待 runner 的時間當成執行分鐘。截點沒有已分派但未完成、負時長、未知 runner 池或零秒的已完成 job；已完成 job 的第一個實際 step 與 job 開始時間差均未超過 60 秒。這是 metadata 時間核對，並非 GitHub 帳單回讀。

同一帳號其他 private repo 也共用額度。本輪另外讀取其餘五個可見 repo 的同窗 run：`jcv-agent-bridge` 有 115 個 run、92 個實際完成 job，已 hosted **229 分鐘**（另有 self-hosted 19 分鐘，P2 不在本次搬遷範圍）；`merge-policy-witness-20261025` 只有 1 個 run、2 個未執行 job；`gpt-ai-assistant`、`ig-ops`、`kuei` 均無同窗 run。因此已觀測的帳號 hosted 基線為 **600 分鐘＝五個目標 repo 的 371＋P2 的 229**，並非只看 RS／OPS 的 89 分鐘。其他產品或更早建立 run 的重跑不在此基線內。

### 與免費方案比較

GitHub 官方目前以共用「included compute usage」金額表示免費計算額度：Free 每帳期 US$12、Pro US$18；標準 private Linux x64 是 US$0.006／分鐘，因此純用這種機器分別相當於 **2,000／3,000 分鐘**。額度按 repo 擁有者共用，不是每個 repo 各領一份；cloud sandbox 與 Copilot code review 等也可能從同一份計算額度扣除。[官方計費規則](https://docs.github.com/en/billing/concepts/product-billing/github-actions)、[逐 job 取整與 runner 費率](https://docs.github.com/en/billing/reference/actions-runner-pricing)

| 同速、同活動量的五個 repo 估計 | 30 天分鐘 | 與 Free 2,000 比 | 與 Pro 3,000 比 |
| --- | --- | --- | --- |
| 全部已執行工作折算 | 22,350 | 多 20,350；約 11.18 倍 | 多 19,350；約 7.45 倍 |
| 加其他 repo 已 hosted 的已知基線 | 22,579 | 多 20,579 | 多 19,579 |
| 只取現行 default branch 仍有的 workflow 檔名 | 21,675 | 仍超過 | 仍超過 |
| 再排除 P1 recover／queue-slo 的 75 分鐘 | 21,600 | 仍超過 | 仍超過 |

後兩列只是按**檔名**篩歷史資料，不保證該檔案過去與今天跑相同內容；也沒有加 P2 的 229 分鐘。不能因某檔案不在 default branch，就宣稱分支 workflow 已退役。P3 舊 `friday-operator-ci.yml` 643 分鐘、native desktop preflight 7 分鐘，以及 P4 分支 `p4-refdata-shadow.yml` 25 分鐘，合計 675 分鐘已另外識別，未從原始實測表偷偷刪掉。

| 對尚在 self-hosted 工作的速度假設 | 五個 repo 每 30 天折算分鐘 |
| --- | --- |
| 與歷史同速 | 22,350 |
| 每個 self-hosted job 到 hosted 慢 1.5 倍 | 32,502 |
| 慢 2 倍 | 42,671 |

以上逐 job 重新乘倍率與向上取整，已 hosted 的工作保持原時長；不是把整個總數直接乘倍率。同速且活動均勻的 31 天月另約 **23,095 分鐘**。未分派工作沒有可信執行時間，故未補造分鐘；hosted 可能改變速度、取消率、冷快取與重試數，因此沒有可保證的上限，也沒有用量低於免費額度的證明。

### 可重算的方法與限制

透過 `gh api` 以每日 UTC created 區間列 run，每頁 100 筆；區間碰到 1,000 筆 API 搜尋上限即再切半。以 run ID 去重，接著逐 run 取 `jobs?filter=all&per_page=100` 並完整分頁，以 job ID 去重保留所有 attempt。先排除 skipped／無分派，再算 `completed_at - started_at`，只計截點內已完成的分派 job；runner 標籤／runner_group_name／runner_name 分開辨識 hosted 與 self-hosted，最後逐 job `ceil(seconds / 60)` 加總。

```sh
# 示例：對同一固定 UTC 視窗逐日分頁，不能把每頁只有 100 筆當成全量。
gh api 'repos/qw2811569/portfolio-dashboard/actions/runs?created=2026-10-14T12%3A31%3A23Z..2026-10-15T12%3A31%3A23Z&per_page=100&page=1'
gh api 'repos/qw2811569/portfolio-dashboard/actions/runs/RUN_ID/jobs?filter=all&per_page=100' --paginate
```

這是「視窗內建立的 run」cohort（同一批觀測對象），不是帳期內所有被計費工作；視窗外建立但視窗內重跑的 run 可能遺漏，已刪除 run 也無法回收。歷史 self-hosted 只是同速估算，原本不能在 hosted 證明的 native 驗收也保留在完整總表，後文明列不可直接搬的原因。未量 storage 費用；Free 的 artifact／Packages 共用 500 MB、Pro 1 GB，cache 另有每 repo 10 GB 的免費量；compute 夠也不表示 storage 免付費。[官方儲存與共用額度](https://docs.github.com/en/billing/concepts/product-billing/github-actions#included-compute-usage-and-storage)

逐 job 收據、逐 workflow 加總、固定視窗、來源副本、重算程式與檢查輸出收在同一份 Proof artifact；本機原件位於本任務 `.tmp/ops3-evidence/`。`job-times.csv` 含每筆 job URL、run／attempt、head SHA、runner、起迄、分類與取整分鐘，足以逐筆回查。

## 只能部分改走 GitHub 時，先搬哪些

**先保留既有 hosted 額度，再搬 P1 的兩個 PR 輕工作；準備完成才加 P1 visual、P4，P3 採短期備援，P1 heavy 最後。** 下面依「能解除 PR 哪一段等待、同速分鐘、現有準備程度」排序；如果眼前卡住的是較後列的必要 job，就只處理該 PR 所需的組合，不必把前面各列全部打開。

這份表沿用同一個 30 天視窗，數字是歷史同速月模型。**同一個 repo 變數不能逐 job 選擇**：P1 若已合入後文的完整候選 diff，設 true 會連 heavy 一起開，不能照輕工作預算操作。部分切換須先由 repo 主責核對 workflow SHA，採用「只有所選 job 響應 `CI_HOSTED_AVAILABLE`、其餘保持原路由」的分階段版本；P1 仍走自己的合併隊伍。這次只提供排序，沒有變更 workflow 或設定。

| 優先 | 搬遷單位與理由 | 同速分鐘／月；其中新增 hosted 分鐘 | 同窗 PR job 嘗試／未分派 | 執行前提與停手條件 |
| --- | --- | --- | --- | --- |
| 0：先預留 | RS／OPS 原本已 hosted，另保留帳號其他已觀測 hosted 工作；不為省 CI VM 去重搬它們 | 既有帳號基線 **600**，內含 RS／OPS **89**；不是額外再加 89 | 不拿它們替代 P1／P3／P4 的必要 PR 檢查 | 先看當期實際餘額與硬性預算；600 是歷史模型，不能當本月剩餘。 |
| 1：先搬 | P1 `pr-scope`＋**PR 事件的** `detect-paths`；小成本且 PR 觸發最頻繁 | **883；新增 656**。分別為 451＋432，其中新增 336＋320 | **1,210／331**；兩個 job 分別 680／233、530／98 | 現有變數綁定這兩個 PR 路由，不能各自切；保留 heavy 固定 self-hosted，先驗一個新 PR。883 不含 push 的 detect，若另納入 push，再加其歷史 73 分鐘。 |
| 2：準備好才加 | P1 `daily-waiting`／`canonical-visual`；月分鐘比 P4 主流程少，且 PR 觸發較多 | **391；新增 391** | **231／42** | 先完成 hosted OS 套件／雙瀏覽器比對與 P1 路由合約審查；沒完成就跳過本列。只加 visual，不把完整 heavy diff 一起開。 |
| 3：次選整組 | P4 主流程 `quick-checks`＋依路徑觸發的 `imap-tests`；先讓 PR admission 與離線 IMAP 檢查有備援 | 主流程 **577；新增 544**。若舊 migration／shadow 分支仍現役，整個 P4 預留 **892；新增 859** | 主流程 **197／22**；連分支為 **240／24** | 同一變數會開已採用新路由的各 job；先核對現役分支，確認只有主流程才可用 577 模型，否則用 892。不能為省分鐘略過 IMAP 檢查。 |
| 4：限短期 | P3 現行 `fast`＋`app-python313`；備援準備較少，但整月成本高於前面組合 | **1,579；新增 1,557**，只篩現行 job 名稱 | **440／96** | 兩個 job 同開；不單搬便宜的 app-python313，因為它要先等 fast 成功。優先處理眼前 PR，量過一次冷快取後再決定備援天數。歷史同檔案的其他 job 不在這 1,579 中。 |
| 5：最後或暫緩 | P1 `verify-local`＋`verify-agent-bridge`；真正耗時的必要重工作 | **17,273；新增 17,273**，其中 verify-local 為 16,970 | **1,057／275** | 單這組已遠超 Free／Pro；沒有資源 canary 與足夠剩餘預算就停在 VM／暫緩合併，不把輕工作改綠當整條 PR 通過。 |
| 不排在 PR 前 | P1 backlog、nightly／weekly health；雖然單支可很便宜，卻不直接解除 PR 前置等待 | 合計 **234；新增 234**（172＋56＋6） | **0／0** | 額度緊時先留給 PR 所需工作；原生 bootstrap、取消清理驗證、recover／queue-slo 仍依前文獨立角色保留。 |

「PR job 嘗試」含不同 job、重跑及被取消的工作，同一個 PR 會重複出現，**不是獨立 PR 數或真實擋合併次數**。例如 P1 輕工作的 331 個未分派中有 323 個取消，P1 heavy 的 275 個全是取消；可能被新提交取代，不能一律歸因於 CI VM 缺額度。本輪追加的三個 repo branch-rules 唯讀查詢均回 HTTP 403，因此實際 required checks 與「最常擋 PR」的精確排行仍是 **unknown**；這裡用可核對的 PR 觸發頻率與未分派數作優先線索，操作時仍須看眼前 PR 真正缺哪個 check，不加權限猜規則。

可快速比較的月模型：既有 600＋P1 輕工作新增 656＝**1,256**；再加 visual＝**1,647**。只新增完整 P4 為 600＋859＝**1,459**；P1 輕工作加完整 P4 為 **2,115**，已超 Free 2,000，但低於 Pro 3,000。這些不是可花的餘額；例如 1,647 已高於 Free 的建議 80% 出手線 1,600，所以不能據此開整月而不預留重試。切前以「當期實際剩餘 ≥ 下一個完整 PR 的量測預估＋重試保留」為準，先切一組、驗一次、再決定下一組。

排序的逐 job 統計與組合加總另存 `priority-data.json`／`priority-summary.json`，連同三份未取得規則的 403 收據保留在 proof；沒有將未知欄位補成零或把有限靜態模型當成 hosted 驗收。

## 盤點範圍與資料版本

這次只讀 GitHub API、固定版本來源與官方文件；唯一交付的受追蹤檔案是本報告。沒有設定 repo 變數、修改其他 repo、操作 VM／runner、擴張登入權限或觸發測試工作流。報告中的命令與 diff 都是之後開單的候選內容，**本次沒有執行切換**。

開工 `shared-context.py check` 為 PASS，revision 131。physical cwd 是 OPS-3 工作樹，host 是開發機 `jcv-code-dev`；CI 專用機為 `jcv-ci-1 / jcv-code-dev-20261005`。共用環境頁的 VM／帳單快照不是本輪 GCP 餘額證明，本輪沒有讀 GCP 抵免餘額。

P1 正確 GitHub repo 是 `qw2811569/portfolio-dashboard`；舊名稱 `qw2811569/test` 目前回 HTTP 404。本報告以 API 當次 default branch 的固定 SHA 為準，與任務提供的舊盤點有兩項差異：P3 有 **2 個** job；P1 還有一個專門的 staging bootstrap job。P1 的 `[self-hosted,jcv-dev]` 是匹配標籤，不能只看名稱就認定它一定跑在 CI 專用機。三個 repo 當次 runners API 均為空；ephemeral runner（每次工作臨時登記的執行器）閒置時可以沒有登記項目，這不代表機器已關閉或 runner 已移除。

| Repo | default branch | 固定來源 SHA |
| --- | --- | --- |
| P1 | main | [`60096585310c0e77eb618b0dcac139e624b6315a`](https://github.com/qw2811569/portfolio-dashboard/tree/60096585310c0e77eb618b0dcac139e624b6315a/.github/workflows) |
| P3 | migration/podcast-standalone-20261007 | [`fc15f652a69323405c9b5d63848ccc761d61dacc`](https://github.com/qw2811569/jcv-podcast/tree/fc15f652a69323405c9b5d63848ccc761d61dacc/.github/workflows) |
| P4 | migration/standalone-20261007 | [`e55638463c54b8548b508a1f4b9151305f2a6329`](https://github.com/qw2811569/jcv-courses/tree/e55638463c54b8548b508a1f4b9151305f2a6329/.github/workflows) |
| RS | main | [`d14bc92630b8f1e51bea39521ed0e80eb0b9e878`](https://github.com/qw2811569/jcv-self-media/tree/d14bc92630b8f1e51bea39521ed0e80eb0b9e878/.github/workflows) |
| OPS | main | [`eb24f3e0c7beae417a8c8a24d2f8d61d7ddbd5ac`](https://github.com/qw2811569/jcv-ops/tree/eb24f3e0c7beae417a8c8a24d2f8d61d7ddbd5ac/.github/workflows) |


三個 repo 的 variables API 都成功讀取，均沒有 `CI_HOSTED_AVAILABLE`。下列「目前路由」指這份 workflow 在變數未設時的選擇；實際分派歷史另見用量收據。

## 每個 job 能否搬到 GitHub 機器

「可準備」是來源檢查沒有發現必須依賴 VM 私有檔、特定硬體或 VM 專用秘密；不等於本輪已在 hosted 實跑。「需配套」表示改 `runs-on` 一行仍不足。`GITHUB_TOKEN` 是 GitHub 每個 job 自動提供的授權，hosted 也能按 workflow 的 permissions 取得；本輪沒有讀取任何 token 值。

### P1：11 個 workflow、16 個 job 定義

其中 1 個定義是呼叫 reusable workflow（可重用的另一份工作流程），本身不另外佔一台 runner；其餘 15 個才是執行 job。下表完整列出，7 個固定 `jcv-dev`、1 個固定 `jcv-ci-1`、1 個固定 staging bootstrap，不把它們混稱成同一種工作。

| Workflow / job | 目前路由 | 判斷、原因與替代做法 |
| --- | --- | --- |
| `ci.yml / detect-paths` | PR 依變數；push 固定 `self-hosted,jcv-dev`；dispatch 依 `inputs.runner` | 可準備。只用 paths-filter／事件資料；須讓變數也涵蓋 push，保留明確 dispatch override。 |
| `ci.yml / verify-local` | 固定 pool 輸出導向 `self-hosted,jcv-dev` | 需配套。checkout、npm、離線測試與本機瀏覽器沒有 workflow 級外部秘密輸入，但 guard 明文禁止 hosted heavy；須改核准的路由合約，量測 hosted 記憶體與各 step 時限，不能只改 pool。 |
| `ci.yml / verify-agent-bridge` | 同上；依路徑條件執行 | 需配套。測 repo 內舊 Bridge 子樹，不需要部署 P2；同樣被路由合約鎖住，須保留測試與條件。 |
| `pr-scope.yml / pr-scope` | 變數 true 才 `ubuntu-latest` | 已有開關。checkout、Git 物件與 PR metadata 都由 GitHub 提供；保留原判定與 trusted base gate。 |
| `backlog-sentinel.yml / backlog-tracker` | `self-hosted,jcv-dev` | 可準備。只需 repo、Node/npm、測試 fixture（測試用固定資料）。 |
| `nightly-health.yml / health` | `self-hosted,jcv-dev` | 可準備。只需 repo、npm、Node LTS；`lts/*` 版本會變，搬遷驗收須記錄版本。 |
| `weekly-health.yml / health` | `self-hosted,jcv-dev` | 可準備。與 nightly 同類；目前有 report-only 步驟，不可拿全部 warn-only 的綠燈代替完整測試。 |
| `charter-owner-ledger-lint.yml / lint` | `ubuntu-latest` | 已 hosted，不需變更。只讀 repo ledger。 |
| `visual-canonical-gate.yml / canonical-visual`，顯示名 `daily-waiting` | `self-hosted,jcv-ci-1` | 需配套。`ci-webkit-package-preflight.py` 要求既有 72 個核准 OS 套件，缺套件會先報 `WEBKIT_BOOTSTRAP_REQUIRED`，後面的 Playwright 安裝到不了。替代是在可丟棄的 hosted VM 安裝相依套件、保留 base/head 雙瀏覽器比對；self-hosted 仍跑原 native preflight。 |
| `ci-hosted-fallback.yml / recover` | `self-hosted,jcv-dev` | 不直接搬。用途是 GitHub hosted 拒絕分派後回到 self-hosted；搬進同一個已無免費額度的池會一起失效。保留作復原控制，或另案交給既有外部監看者處理，不能宣稱此開關讓 CI VM 完全無需求。 |
| `ci-queue-slo.yml / queue-slo` | `self-hosted,jcv-dev` | 不直接搬。既有腳本只量 self-hosted `verify-local` 排隊；hosted 額度耗盡也要能觀察，而全改 hosted 後沒有 self-hosted 樣本會 exit 2。替代是另案把量測來源／指標分開，hosted 期間明示「self-hosted 無樣本」，保留外部告警；不得把量不到當達標。 |
| `ci-queue-slo.yml / runner-bootstrap` | `uses: ./.github/workflows/ci-runner-bootstrap.yml` | 呼叫者，不直接分派；只在 `limit=bootstrap-1a` 手動分支呼叫。 |
| `ci-runner-bootstrap.yml / runner-bootstrap` | `self-hosted,jcv-staging-ci-1307-20261009` | 不能搬。驗專用 runner、固定 UID 997 與原生隔離行為；GitHub runner 不能證明 staging bootstrap。保留手動專用驗收，若需純軟體測試，另拆 hosted 離線 job，不能冒充 native 驗收。 |
| `runner-cancel-canary.yml / runner-canary-preflight` | `ubuntu-latest` | 已 hosted；只驗手動輸入，沒有理由改成 VM。 |
| `runner-cancel-canary.yml / runner-cancel-victim` | `self-hosted,jcv-dev` | 不能搬。是破壞性取消／root watcher 清理驗證，需要 `JCV_RUNNER_HOOK_NODE`、核准 charter 檔與外部 root 證據。保留獨立明確授權的手動驗收；hosted 最多另跑純驗證器。 |
| `runner-cancel-canary.yml / runner-cancel-successor` | `self-hosted,jcv-dev` | 不能搬。同一個 canary campaign 的後續清理驗證，要核對 CI 主機證據；不能把 hosted VM 自己銷毀當成原本 root 清理已通過。 |

P1 的 `scripts/check-ci-development-routing.mjs` 會逐檔比對 `config/ci-runner-migration.json` 的 hash／路由清冊，還明文要求 `heavyAdmission === 'disabled'`，且測試會拒絕把 heavy pool 改成 hosted。這是已存在的審查邊界，**不是缺少變數而已**。P1 後續單必須走自己的合併隊伍，取得 hosted heavy 的審查與真實 canary，再同步更新政策、檢查器與正負測試。

### P3：1 個 workflow、2 個 job

| Workflow / job | 目前路由 | 判斷、原因與替代做法 |
| --- | --- | --- |
| `podcast-ci.yml / fast` | 變數 true 才 `ubuntu-latest`，否則 `self-hosted,jcv-ci-1,jcv-podcast` | 已有開關。固定 Node 24.13.1／Python 3.12、repo 內方法檔、離線 fixture 與 Chromium；全 Git 歷史由 checkout 取得。這不是正式音訊／ASR／Notion 製作線。搬遷後須重驗 6 分鐘上限、Chromium 相依套件與原測試數。 |
| `podcast-ci.yml / app-python313` | 同上，`needs: fast` | 已有開關。固定 Python 3.13／Node 24.13.1，只跑離線 dev-channel fixture。它依賴前一個 job 成功，不能只看到本 job skipped 就說切換成功。 |

沒有在這兩個 workflow job 發現 VM 專用秘密輸入；這個結論只涵蓋 CI job 及列明的離線入口，不延伸成 P3 正式製作線不需要秘密或私有資料。

### P4：2 個 workflow、3 個 job

| Workflow / job | 目前路由 | 判斷、原因與替代做法 |
| --- | --- | --- |
| `p4-ci.yml / quick-checks` | PR／push `self-hosted,jcv-ci-1,p4`；只有 dispatch 選 hosted 才 `ubuntu-24.04` | 可準備。測 admission/bootstrap 的 stub（假外部回應），不會安裝真正 runner；遊戲測試與 frozen-inputs 均在 repo。補 PR／push 的變數分支。 |
| `p4-ci.yml / imap-tests` | 同上；`needs: quick-checks`，僅 IMAP 變更才跑 | 需小配套。離線 IMAP／monitor fixtures、repo 內歷史 receipt 與本機 Chromium，不需正式監看秘密。hosted 先安裝 Chromium OS dependencies；self-hosted 保留既有無特權安裝。 |
| `imap-market-migration.yml / imap-tests` | 固定 `self-hosted,jcv-ci-1,p4`；PR 只對 `feat/imap-v34`／`feat/imap-v35-stability` | 同上；補變數路由及 hosted Chromium OS dependencies。只合到 default branch 不一定改到舊目標分支採用的 workflow，須由 P4 主責確認兩個目標分支是否仍現役，再用該分支 PR 驗收。 |

RS 的 `ci.yml / forecast-registry`、`ci.yml / test`、`forecast-registry.yml / forecast-registry-main`，以及 OPS 的 `check.yml / check` 都已用 `ubuntu-latest`。不用補切換，但它們的用量與免費儲存額度仍要預留。


## API 仍登記為 active、但不在 default branch 的工作

本輪額外追查全部 workflow API 清單，P1 有 24 項、P3 有 4 項、P4 有 4 項。`active` 表示 API 的登記狀態，**不證明檔案仍在現行 default branch 或有人正在用**；下表逐項列出其最新 run 所採用的來源，沒有把這些分支／歷史工作漏成「不存在」。來源 SHA／run URL 隨副本保留於 Proof。

| Repo | Workflow / 全部 job | 最新來源路由 | 判斷與替代 |
| --- | --- | --- | --- |
| P1 | [chips-replay.yml](https://github.com/qw2811569/portfolio-dashboard/blob/dcbb289bc799f460749b37a4ab63f1e247d7ee51/.github/workflows/chips-replay.yml) / `replay` | ubuntu-24.04 | 已 hosted；無須補 VM→hosted 開關。不重新觸發 fixture／回放，保留它原本的負件判定。 |
| P1 | [chips-window-replay.yml](https://github.com/qw2811569/portfolio-dashboard/blob/878aebeb57fc0d44e78cb459c33fbe34de60e7dd/.github/workflows/chips-window-replay.yml) / `replay` | ubuntu-24.04 | 已 hosted；無須補 VM→hosted 開關。不重新觸發 fixture／回放，保留它原本的負件判定。 |
| P1 | [ci-budget-fixture-cold-cleanup.yml](https://github.com/qw2811569/portfolio-dashboard/blob/5d3e8a90504d416ef373f6e333e25d042f11feb0/.github/workflows/ci-budget-fixture-cold-cleanup.yml) / `detect-paths`、`verify-local` | ubuntu-latest | 已 hosted；無須補 VM→hosted 開關。不重新觸發 fixture／回放，保留它原本的負件判定。 |
| P1 | [ci-budget-fixture-head-mismatch.yml](https://github.com/qw2811569/portfolio-dashboard/blob/5d3e8a90504d416ef373f6e333e25d042f11feb0/.github/workflows/ci-budget-fixture-head-mismatch.yml) / `detect-paths`、`verify-local` | ubuntu-latest | 已 hosted；無須補 VM→hosted 開關。不重新觸發 fixture／回放，保留它原本的負件判定。 |
| P1 | [ci-budget-fixture-missing-filter.yml](https://github.com/qw2811569/portfolio-dashboard/blob/ffda2261d9114dffe71afc002496fea5d844b325/.github/workflows/ci-budget-fixture-missing-filter.yml) / `detect-paths`、`verify-local` | ubuntu-latest | 已 hosted；無須補 VM→hosted 開關。不重新觸發 fixture／回放，保留它原本的負件判定。 |
| P1 | [ci-budget-fixture-no-actions.yml](https://github.com/qw2811569/portfolio-dashboard/blob/ffda2261d9114dffe71afc002496fea5d844b325/.github/workflows/ci-budget-fixture-no-actions.yml) / `detect-paths`、`verify-local` | ubuntu-latest | 已 hosted；無須補 VM→hosted 開關。不重新觸發 fixture／回放，保留它原本的負件判定。 |
| P1 | [ci-budget-fixture-pass.yml](https://github.com/qw2811569/portfolio-dashboard/blob/ffda2261d9114dffe71afc002496fea5d844b325/.github/workflows/ci-budget-fixture-pass.yml) / `detect-paths`、`verify-local` | ubuntu-latest | 已 hosted；無須補 VM→hosted 開關。不重新觸發 fixture／回放，保留它原本的負件判定。 |
| P1 | [ci-budget-fixture-skip.yml](https://github.com/qw2811569/portfolio-dashboard/blob/ffda2261d9114dffe71afc002496fea5d844b325/.github/workflows/ci-budget-fixture-skip.yml) / `detect-paths`、`verify-local` | ubuntu-latest | 已 hosted；無須補 VM→hosted 開關。不重新觸發 fixture／回放，保留它原本的負件判定。 |
| P1 | [ci-budget-fixture-slow-api.yml](https://github.com/qw2811569/portfolio-dashboard/blob/5d3e8a90504d416ef373f6e333e25d042f11feb0/.github/workflows/ci-budget-fixture-slow-api.yml) / `detect-paths`、`verify-local` | ubuntu-latest | 已 hosted；無須補 VM→hosted 開關。不重新觸發 fixture／回放，保留它原本的負件判定。 |
| P1 | [ci-budget-fixture-timeout.yml](https://github.com/qw2811569/portfolio-dashboard/blob/ffda2261d9114dffe71afc002496fea5d844b325/.github/workflows/ci-budget-fixture-timeout.yml) / `detect-paths`、`verify-local` | ubuntu-latest | 已 hosted；無須補 VM→hosted 開關。不重新觸發 fixture／回放，保留它原本的負件判定。 |
| P1 | [ci-dev-server-fixture.yml](https://github.com/qw2811569/portfolio-dashboard/blob/9adf0c2d91c29447f83bcf00e4cfa1321b326d50/.github/workflows/ci-dev-server-fixture.yml) / `old-leak`、`new-clean`、`term-ignore`、`readiness-timeout`、`exit-before-ready`、`start-skipped`、`stuck-state-read`、`verdict` | ubuntu-latest | 已 hosted；無須補 VM→hosted 開關。不重新觸發 fixture／回放，保留它原本的負件判定。 |
| P1 | [keep-releases-replay.yml](https://github.com/qw2811569/portfolio-dashboard/blob/caf05bb12969817faedd7d111957810302a2c27f/.github/workflows/keep-releases-replay.yml) / `replay` | ubuntu-22.04 | 已 hosted；無須補 VM→hosted 開關。不重新觸發 fixture／回放，保留它原本的負件判定。 |
| P1 | [staging-ci-pr-reference-canary.yml](https://github.com/qw2811569/portfolio-dashboard/blob/c736219b7dcbc962c5b3411fde91c7974d040d35/.github/workflows/staging-ci-pr-reference-canary.yml) / `observe-reference` | ./.github/workflows/staging-ci-pr-reference-canary-job.yml | 呼叫同 SHA 的 staging-ci-pr-reference-canary-job.yml / observe；callee 是 ubuntu-latest，不消耗 self-hosted。 |
| P3 | [friday-operator-ci.yml](https://github.com/qw2811569/jcv-podcast/blob/f121923dbff2d12d067d3d3b47c8538159008307/.github/workflows/friday-operator-ci.yml) / `friday-operator` | ['self-hosted', 'jcv-ci-1', 'jcv-podcast'] | 不可直接搬：要 jcvp3ci、systemd DBus、cgroup／root-owned 單元與 native 交易證據；保留原生驗收，純離線契約另拆 hosted。 |
| P3 | [podcast-desktop-preflight-native.yml](https://github.com/qw2811569/jcv-podcast/blob/d9ae13abf0f626c6f0cd2ef06d909d077d922e11/.github/workflows/podcast-desktop-preflight-native.yml) / `native-supplemental` | ['self-hosted', 'jcv-ci-1', 'jcv-podcast'] | 不可直接搬：要 jcv-p3-ci-runner.service／cgroup 真讀回；保留 native supplemental 角色，不冒充 hosted。 |
| P3 | [podcast-desktop-preflight.yml](https://github.com/qw2811569/jcv-podcast/blob/14a933e76e84c4115870e50f22d35fdccfac7fb5/.github/workflows/podcast-desktop-preflight.yml) / `focused-contracts` | ubuntu-latest | 已 hosted；無須補 VM→hosted 開關。不重新觸發 fixture／回放，保留它原本的負件判定。 |
| P4 | [imap-hosted-pilot.yml](https://github.com/qw2811569/jcv-courses/blob/78b12e26caf2a2acfac50daacf8d52829e5c82b0/.github/workflows/imap-hosted-pilot.yml) / `webkit` | ubuntu-latest | 已 hosted 的冷快取 WebKit 試行；需獨立量磁碟／180 格矩陣，不能拿舊 pilot 取代當次 canary。 |
| P4 | [p4-refdata-shadow.yml](https://github.com/qw2811569/jcv-courses/blob/a90a6c6e4d07171677ba92e0b3e196748d26308d/.github/workflows/p4-refdata-shadow.yml) / `offline-tests` | ['self-hosted', 'jcv-ci-1', 'p4'] | 可準備：離線 tests、Chromium、repo inputs；仍現役時補與 P4 主流程相同變數分支及僅 hosted 的 install-deps。 |

P4 若確認 `p4-refdata-shadow.yml` 分支仍要維護，額外候選 diff 如下；其餘上表已 hosted 的工作不改路由，native 工作不硬加會破壞驗收意義的開關：

```diff
--- a/.github/workflows/p4-refdata-shadow.yml
+++ b/.github/workflows/p4-refdata-shadow.yml
@@
-    runs-on: [self-hosted, jcv-ci-1, p4]
+    runs-on: ${{ vars.CI_HOSTED_AVAILABLE == 'true' && 'ubuntu-24.04' || fromJSON('["self-hosted","jcv-ci-1","p4"]') }}
@@
-      - run: npx --no-install playwright install chromium
+      - name: Install Chromium OS dependencies on disposable hosted VM
+        if: runner.environment == 'github-hosted'
+        run: npx --no-install playwright install-deps chromium
+      - run: npx --no-install playwright install chromium
```

此額外片段以最新分支來源提出，未包含在前述 13 份 default workflow patch 套用檢查或 396 個路由組合檢查內。

## 報告內的候選 diff

以下從上列 SHA 產生，只在本任務 `.tmp` 複本驗證 patch 能套用及 YAML 能解析；沒有套到 P1／P3／P4。它們是具體接線建議，**不是可以跳過配套合約、直接合併的完整實作**。

共同語意：GitHub 的 `== 'true'` 字串比較不分大小寫，所以 `true`、`TRUE`、`TrUe` 都會開 hosted；未設、`false`、`FALSE` 或其他不相等的值保持原路由。操作卡統一寫小寫 `true`／`false`。[官方 expressions 比較規則](https://docs.github.com/en/actions/reference/workflows-and-actions/expressions#operators) 原本的手動選項保留：P1 未設變數時 dispatch 的 hosted 仍只影響 detect；P4 dispatch 明確選 self-hosted 仍優先，避免 repo 變數破壞人的當次選擇。PR／push 才依 repo 變數一致切換。

### P1：一般工作路由與 visual 的 OS 配套

保留 recover、queue-slo、bootstrap、原生取消 canary 的既有角色。heavy 直接計算路由，不再依賴那個固定 self-hosted 的 pool 輸出；因此 detect 失敗也不會因輸出缺失偷偷回 CI VM，原本 required-check 的失敗守門仍要保留。

```diff
--- a/.github/workflows/backlog-sentinel.yml
+++ b/.github/workflows/backlog-sentinel.yml
@@ -14,7 +14,7 @@
 jobs:
   backlog-tracker:
     name: backlog-tracker
-    runs-on: [self-hosted, jcv-dev]
+    runs-on: ${{ vars.CI_HOSTED_AVAILABLE == 'true' && 'ubuntu-latest' || fromJSON('["self-hosted","jcv-dev"]') }}
     timeout-minutes: 10
     env:
       TZ: Asia/Taipei
--- a/.github/workflows/nightly-health.yml
+++ b/.github/workflows/nightly-health.yml
@@ -10,7 +10,7 @@
     # 2026-06-18: moved off GitHub-hosted ubuntu-latest (blocked by the
     # account spending limit → perpetual false-red on main) onto the same
     # self-hosted jcv-dev runner verify-local uses. Report-only workflow.
-    runs-on: [self-hosted, jcv-dev]
+    runs-on: ${{ vars.CI_HOSTED_AVAILABLE == 'true' && 'ubuntu-latest' || fromJSON('["self-hosted","jcv-dev"]') }}
     steps:
       - uses: actions/checkout@v4
         with:
--- a/.github/workflows/weekly-health.yml
+++ b/.github/workflows/weekly-health.yml
@@ -11,7 +11,7 @@
     # 2026-06-18: moved off GitHub-hosted ubuntu-latest (blocked by the
     # account spending limit → perpetual false-red on main) onto the same
     # self-hosted jcv-dev runner verify-local uses. Report-only workflow.
-    runs-on: [self-hosted, jcv-dev]
+    runs-on: ${{ vars.CI_HOSTED_AVAILABLE == 'true' && 'ubuntu-latest' || fromJSON('["self-hosted","jcv-dev"]') }}
     steps:
       - uses: actions/checkout@v4
         with:
--- a/.github/workflows/ci.yml
+++ b/.github/workflows/ci.yml
@@ -103,13 +103,12 @@
     # CI_HOSTED_AVAILABLE=true opts into hosted; dispatch runner remains an explicit override.
     # pull_request uses the PR merge workflow, so a routing PR can run its own changed route.
     # workflow_dispatch is also available on branches that predate this variable switch.
-    runs-on: ${{ (github.event_name == 'workflow_dispatch' && inputs.runner == 'hosted' || github.event_name == 'pull_request' && vars.CI_HOSTED_AVAILABLE == 'true') && 'ubuntu-latest' || fromJSON('["self-hosted","jcv-dev"]') }}
+    runs-on: ${{ (github.event_name == 'workflow_dispatch' && inputs.runner == 'hosted' || github.event_name != 'workflow_dispatch' && vars.CI_HOSTED_AVAILABLE == 'true') && 'ubuntu-latest' || fromJSON('["self-hosted","jcv-dev"]') }}
     timeout-minutes: 10
     permissions:
       contents: read
       pull-requests: read
     outputs:
-      pool: ${{ steps.pool.outputs.pool }}
       dashboard: ${{ github.event_name == 'workflow_dispatch' && 'true' || github.event_name == 'push' && 'true' || steps.filter.outputs.dashboard }}
       app-changed: ${{ github.event_name == 'workflow_dispatch' && 'true' || github.event_name == 'push' && 'true' || steps.filter.outputs.app-changed }}
       tests-changed: ${{ github.event_name == 'workflow_dispatch' && 'true' || github.event_name == 'push' && 'true' || steps.filter.outputs.tests-changed }}
@@ -117,12 +116,6 @@
       a11y-e2e: ${{ github.event_name == 'workflow_dispatch' && 'true' || github.event_name == 'push' && 'true' || steps.filter.outputs.a11y-e2e }}
       backlog-tracker: ${{ github.event_name == 'workflow_dispatch' && 'true' || github.event_name == 'push' && 'true' || steps.filter.outputs.backlog-tracker }}
     steps:
-      # No checkout or inventory scan: hosted heavy admission is deferred.
-      - name: Select shared heavy pool
-        id: pool
-        run: |
-          printf 'pool=["self-hosted","jcv-dev"]\n' >> "$GITHUB_OUTPUT"
-
       - name: Path filter
         if: github.event_name == 'pull_request'
         uses: dorny/paths-filter@v3
@@ -384,8 +377,8 @@
     # 拆出去之後 `pr-scope` **確實**是一個非 required 的 job（GitHub 的 ruleset
     # 在本方案改不了）。補的是 `scripts/merge-pr.mjs` 的 `LOCAL_REQUIRED_CHECKS`
     # 下限——只覆蓋走 `npm run pr:merge` 的合併，擋不住網頁的 Merge 按鈕。
-    # Heavy stays on the shared pool while runner21 is retained; hosted admission is disabled.
-    runs-on: ${{ fromJSON(needs.detect-paths.outputs.pool || '["self-hosted","jcv-dev"]') }}
+    # Hosted is opt-in; an explicit self-hosted dispatch keeps its override.
+    runs-on: ${{ vars.CI_HOSTED_AVAILABLE == 'true' && !(github.event_name == 'workflow_dispatch' && inputs.runner == 'self-hosted') && 'ubuntu-latest' || fromJSON('["self-hosted","jcv-dev"]') }}
     # 時間預算（docs/decisions/2026-10-04-ci-step-budgets.md；.tmp/ci-time-budget R1–R4）：
     # 50m 是 2026-07-29 #902 從 30m 調上來的「backstop」，2026-10-04 兩次被加總越線
     # （run 37175991563、37178653738：每一步都成功、總和超過 50m 被系統取消）。
@@ -765,7 +758,7 @@
     if: needs.detect-paths.outputs.agent-bridge == 'true'
     # Legacy in-tree Bridge check retains its required work when path-filtered on;
     # the standalone P2 owner manages the separate repo's CI. Dispatch is full lane.
-    runs-on: ${{ fromJSON(needs.detect-paths.outputs.pool || '["self-hosted","jcv-dev"]') }}
+    runs-on: ${{ vars.CI_HOSTED_AVAILABLE == 'true' && !(github.event_name == 'workflow_dispatch' && inputs.runner == 'self-hosted') && 'ubuntu-latest' || fromJSON('["self-hosted","jcv-dev"]') }}
     timeout-minutes: 15
     env:
       TZ: Asia/Taipei
--- a/.github/workflows/visual-canonical-gate.yml
+++ b/.github/workflows/visual-canonical-gate.yml
@@ -32,7 +32,7 @@
   canonical-visual:
     name: daily-waiting
     # Root bootstrap owns OS packages; the job can only verify preinstalled dependencies.
-    runs-on: [self-hosted, jcv-ci-1]
+    runs-on: ${{ vars.CI_HOSTED_AVAILABLE == 'true' && 'ubuntu-24.04' || fromJSON('["self-hosted","jcv-ci-1"]') }}
     timeout-minutes: 30
     env:
       TZ: Asia/Taipei
@@ -48,7 +48,14 @@
           persist-credentials: false

       - name: Record native OS package plan before installation
+        if: runner.environment == 'self-hosted'
         run: python3 scripts/ci-webkit-package-preflight.py
+
+      - name: Record disposable hosted OS package baseline
+        if: runner.environment == 'github-hosted'
+        run: |
+          mkdir -p .tmp/visual-regression
+          dpkg-query -W > .tmp/visual-regression/dpkg-freeze-before.txt

       - name: Setup Node
         uses: actions/setup-node@v4
```

P1 開單時必須與上面 diff **同一單**處理這些已查到的消費者，不能只重寫 hash 讓它變綠：

| 檔案 | 具體配套與驗收 |
| --- | --- |
| `config/ci-runner-migration.json` | 保留 staging bootstrap／runner21 邊界；新增經審查的 `CI_HOSTED_AVAILABLE` heavy 路由政策，逐項更新 `baselineRoutes` 與受影響 workflow digests，保留 native 工作原路由。記錄 canary／資源證據，再由 P1 核准 `heavyAdmission` 的新狀態。 |
| `scripts/check-ci-development-routing.mjs` | 第 50–84 行目前拒絕 hosted admission、要求固定 pool；改成驗證新政策與兩個 heavy job 的相同選擇式；既有 bootstrap、fallback trusted checkout／permissions、native canary 的限制繼續驗，不能刪整個 guard。 |
| `tests/scripts/check-ci-development-routing.test.mjs` | 更新「hosted admission cannot be restored」舊契約，增加變數未設／false／true、PR／push／dispatch self-hosted override、detect 失敗沒有 pool、未核准政策拒絕 hosted、native 路由被偷改仍拒絕等行為測試；保留原 bootstrap／權限負件。 |
| `scripts/check-self-hosted-checkout-depth.mjs` 及相關 wiring tests | 讀取變數表達式後，仍應只約束 self-hosted checkout 分支；由 P1 跑完整 static/tests/build，不能假設只改 routing checker 就沒有其他依賴。 |
| workflow 的舊註解／dispatch description／失敗提示 | 同步說清新 heavy 開關與明確 override；原有「hosted admission disabled」或「heavy 永遠 self-hosted」不得繼續誤導。 |

標準 private Linux 只有 **2 CPU、8 GB RAM、14 GB SSD**，CI VM 的環境頁基準是 **8 vCPU、32 GiB RAM、100 GiB 磁碟**；磁碟容量還不等於工作目錄實際可用空間。不能用同速折算宣稱效能足夠。P1 必須量 checkout/npm 雙 build／Playwright 的磁碟、峰值記憶體與每個 step 時限；不得改大預算或跳過 gate 來湊綠燈。[GitHub runner 規格](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#standard-github-hosted-runners-for-private-repositories)

### P3：目前不需補 diff

兩個 job 都已使用同一選擇式；保留即可。若 hosted canary 發現 Chromium OS 缺套件，另加僅 `runner.environment == 'github-hosted'` 的 `npx --no-install playwright install-deps chromium` 步驟，不在未測之前宣稱一定缺套件或改 CI VM。

```yaml
runs-on: ${{ vars.CI_HOSTED_AVAILABLE == 'true' && 'ubuntu-latest' || fromJSON('["self-hosted","jcv-ci-1","jcv-podcast"]') }}
```

### P4：補齊三個 job

```diff
--- a/.github/workflows/p4-ci.yml
+++ b/.github/workflows/p4-ci.yml
@@ -22,8 +22,8 @@

 jobs:
   quick-checks:
-    # Hosted is opt-in for a manual dispatch only; PRs never auto-fallback.
-    runs-on: ${{ github.event_name == 'workflow_dispatch' && inputs.runner == 'hosted' && 'ubuntu-24.04' || fromJSON('["self-hosted","jcv-ci-1","p4"]') }}
+    # Hosted is opt-in by repo variable; dispatch keeps its explicit override.
+    runs-on: ${{ (github.event_name == 'workflow_dispatch' && inputs.runner == 'hosted' || github.event_name != 'workflow_dispatch' && vars.CI_HOSTED_AVAILABLE == 'true') && 'ubuntu-24.04' || fromJSON('["self-hosted","jcv-ci-1","p4"]') }}
     outputs:
       imap-changed: ${{ steps.changes.outputs.imap }}
     timeout-minutes: 5
@@ -75,8 +75,8 @@
   imap-tests:
     needs: quick-checks
     if: needs.quick-checks.outputs.imap-changed == 'true'
-    # Hosted is opt-in for a manual dispatch only; PRs never auto-fallback.
-    runs-on: ${{ github.event_name == 'workflow_dispatch' && inputs.runner == 'hosted' && 'ubuntu-24.04' || fromJSON('["self-hosted","jcv-ci-1","p4"]') }}
+    # Hosted is opt-in by repo variable; dispatch keeps its explicit override.
+    runs-on: ${{ (github.event_name == 'workflow_dispatch' && inputs.runner == 'hosted' || github.event_name != 'workflow_dispatch' && vars.CI_HOSTED_AVAILABLE == 'true') && 'ubuntu-24.04' || fromJSON('["self-hosted","jcv-ci-1","p4"]') }}
     # Preserve the v3.5 integration workflow's budget for the larger offline suite.
     timeout-minutes: 15
     env:
@@ -94,6 +94,9 @@
           cache: npm
       - name: Install locked dependencies without lifecycle scripts
         run: npm ci --ignore-scripts --no-audit --no-fund
+      - name: Install Chromium OS dependencies on disposable hosted VM
+        if: runner.environment == 'github-hosted'
+        run: npx --no-install playwright install-deps chromium
       - name: Install Chromium only
         run: npx --no-install playwright install chromium
       - name: Check historical boundary receipts before tests
--- a/.github/workflows/imap-market-migration.yml
+++ b/.github/workflows/imap-market-migration.yml
@@ -13,7 +13,7 @@

 jobs:
   imap-tests:
-    runs-on: [self-hosted, jcv-ci-1, p4]
+    runs-on: ${{ vars.CI_HOSTED_AVAILABLE == 'true' && 'ubuntu-24.04' || fromJSON('["self-hosted","jcv-ci-1","p4"]') }}
     timeout-minutes: 15
     env:
       PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD: '1'
@@ -29,6 +29,9 @@
           node-version: '24'
           cache: npm
       - run: npm ci --ignore-scripts --no-audit --no-fund
+      - name: Install Chromium OS dependencies on disposable hosted VM
+        if: runner.environment == 'github-hosted'
+        run: npx --no-install playwright install-deps chromium
       - run: npx --no-install playwright install chromium
       - run: npm test
       - name: Full offline IMAP suite including browser checks on CI
```

P4 主責仍須核對 admission 測試沒有把固定 workflow 文字當不可變合約，並實跑 games／frozen-inputs／IMAP 正負件；本輪只驗候選 patch 結構。上述新增 OS dependency 安裝只在 GitHub 的可丟棄 VM 執行，沒有授權 CI 專用機一般 sudo。

## 切換操作卡（之後由各 repo 主責執行）

### 切之前

1. 本人先在 [GitHub Billing and licensing](https://github.com/settings/billing) 確認方案、這個帳期還剩多少共用計算額度，以及 [Budgets and alerts](https://github.com/settings/billing/budgets) 的停止條件。`gh api user` 的 plan 欄位是 null；帳單 API 回 HTTP 404 並明示需要 `user` scope，所以本報告的方案是 **unknown／需本人看**，沒有執行加權限。
2. 由各 repo Assistant 完成自己的開單、測試與合併；P1 走原合併隊伍。P3 路由已齊，仍要實跑 canary；P1／P4 不能在只有本報告時就設變數。
3. 記下 repo／workflow SHA、變數是否原本存在及值（這是非秘密布林設定）、當前 queued／running run ID、免費餘額與停止付費的預算狀態。確認 GCP 抵免仍足夠才允許回 VM；不夠時排隊暫停等下個 GitHub 帳期，不能自動換成另一種付費。
4. 確認使用者已設適合的 Actions 硬性預算與「Stop usage when budget limit is reached」；只有 email alert 不會停止花費。不要因為有免費額度就假設超量會自動停，artifact／Packages 儲存和 cache 也有自己的限額。[官方預算設定](https://docs.github.com/en/billing/how-tos/set-up-budgets)

### 開 hosted

以下三行是未來的設定指令，**本輪一行也沒執行**。每次只切一個 repo，驗收後才決定下一個，不要一次全開。

```sh
gh variable set CI_HOSTED_AVAILABLE --repo qw2811569/portfolio-dashboard --body true
gh variable set CI_HOSTED_AVAILABLE --repo qw2811569/jcv-podcast --body true
gh variable set CI_HOSTED_AVAILABLE --repo qw2811569/jcv-courses --body true
```

readback：

```sh
gh variable get CI_HOSTED_AVAILABLE --repo qw2811569/portfolio-dashboard
gh variable get CI_HOSTED_AVAILABLE --repo qw2811569/jcv-podcast
gh variable get CI_HOSTED_AVAILABLE --repo qw2811569/jcv-courses
```

### 驗證一個 PR 真的跑在 GitHub 且通過

由各 repo 主責在採用新 workflow 的分支送一個範圍合適的 PR：P1 要能觸發完整 static/tests/build 與 visual；P3 觸發 `podcast-ci.yml` 的 paths；P4 必須碰 IMAP 守備路徑才會執行 `imap-tests`。只是文件 PR 很可能跳過重工作，不能當切換完成。

以 repo 與 PR 的新 head SHA 篩選本次 `pull_request` run，確保不是看舊的或 push／dispatch 綠燈：

```sh
repo=qw2811569/jcv-courses
pr=REPLACE_WITH_PR_NUMBER
head_sha=$(gh pr view "$pr" --repo "$repo" --json headRefOid --jq .headRefOid)
gh api "repos/$repo/actions/runs?event=pull_request&head_sha=$head_sha&per_page=100" \
  --jq '.workflow_runs[] | {id,path,head_sha,event,run_attempt,status,conclusion,html_url}'
run_id=REPLACE_WITH_RUN_ID
gh api "repos/$repo/actions/runs/$run_id/jobs?filter=latest&per_page=100" --paginate \
  --jq '.jobs[] | {name,status,conclusion,runner_name,runner_group_name,labels,started_at,completed_at,steps:[.steps[] | {name,status,conclusion}]}'
```

接受條件：預期要跑的 job 都是 completed／success，labels 是 `ubuntu-latest` 或 `ubuntu-24.04`，沒有 `self-hosted`，且 `runner_group_name`／`runner_name` 明確是 GitHub Actions；Setup job log 也記錄 hosted image。逐步確認原本的測試、建置與雙瀏覽器比較真的執行，零測試、skipped、沒有 runner、只跑 preflight 都不算。P1 對應 `verify-local`／`verify-agent-bridge` 的 paths 需要各自適合的 PR；不應為了驗收而把 unrelated job 的 paths guard 全拔掉。保留 URL、job ID、head SHA、workflow SHA、attempt、runner、時間、exit／skip 數與餘額前後對照。

### 切回

設 `false` 可直接關閉變數路由；原本未設時也可刪除恢復原狀。以下擇一對目標 repo 執行；不要用批次迴圈盲目處理三個 repo。

```sh
repo=qw2811569/jcv-courses
gh variable set CI_HOSTED_AVAILABLE --repo "$repo" --body false
# 若原本未設，且已確認不需保留明確 false，可改用：
gh variable delete CI_HOSTED_AVAILABLE --repo "$repo"
```

切回只影響之後按新設定求值的工作，不保證把已排隊或正在執行的工作搬走。主責先列出舊 run、依核准範圍取消再建立新的 PR run，**不要假設 re-run 舊 attempt 必然採用新的 workflow 版本／路由**。P1 保留的手動 hosted override、P4 dispatch 選 hosted，以及原本就 hosted 的 lint／preflight／RS／OPS，均不會被這個變數關閉。不能把 false 當全帳號的付費急停。

### GitHub 免費額度快用完

在帳期內使用達到約 80% 或剩餘小於「下一個完整 PR 預估＋重試保留」時，就停止新增 hosted 重工作；90%／100% 官方提醒是後一道訊號，不是這份操作卡的出手時機。主責應先檢視 queued／in-progress、確認硬性預算，再由本人決定回尚有 GCP 抵免的 CI VM、減少非必要排程，或等下個帳期。減排程不能偷關 required tests；跨服務免費額度都不夠時應暫緩 CI／合併，不能自動付費、啟動 larger runner 或加購方案。

本輪資料顯示全量長期改 hosted 不是免費可持續方案；較可行的是對低用量 repo 分批做有上限的短期備援，優先保留 RS／OPS 原有用量與正式合併 gate。任何實際切換、排程調整、預算設定與 VM 操作仍由後續明確任務執行。

## 本輪驗證與尚未證明

已完成：固定版本 workflow 全 job 盤點、完整 run/job 分頁讀取、attempt 去重／逐 job 向上取整、官方費率與資源規格核對、repo 離線檢查、候選 patch 在本任務複本的套用／YAML 解析。原始收據與 proof 保留於本任務，不把 proof 檔案提交進 Git。路由檢查已依 GitHub 不分大小寫的字串語意重算 396 組；先前 264 組使用 Python 大小寫敏感比較的收據已撤回，另存 `proposal-checks-rejected.txt` 保留錯誤證據。此檢查只是針對候選選擇式的有限靜態模型，不是 GitHub Actions 引擎或 hosted 實跑。

尚未證明：

- 實際 GitHub 方案、目前帳期剩餘額度、已生效的硬性付費預算與 storage 使用量；需要本人在帳單頁確認。
- GCP 抵免餘額、可安全切回 VM 的日期與費用；沒有查帳單或操作雲端。
- P1／P3／P4 新路由的 hosted 成功率、冷快取、實際資源峰值、每步時間預算；只讀歷史紀錄與候選 diff 不構成新的 hosted canary。
- 全部工作完全離開 CI VM：P1 復原／觀測與 native 驗收刻意保留原角色。
- 正式 P3 音訊、ASR、Notion、正式 P4 監看與部署，不在這份 CI 備援驗收內。
- 未分派／截點未完成工作會產生的後續分鐘、視窗以前建立但在視窗內重跑的舊 run，以及未來活動量；估算不能當 GitHub 帳單總額。

## 已知待決

- **本人核對帳單**：方案、當期共用額度餘量、storage 與硬性預算仍 unknown；月模型不能取代帳單餘額，也沒有查 GCP 抵免餘額。
- **各 repo 主責決定分階段路由**：P1／P4 同一變數會影響多個 job；需確認實際合入的版本與現役分支，不能拿部分切換的分鐘套到完整 diff。P1 heavy、visual 的政策與資源配套仍未實跑。
- **PR 阻擋排行待補證**：branch-rules API 回 403，未取得 required checks；現有表是觸發／未分派頻率，不是實際被擋 PR 的統計。未分派取消也不能直接當成 CI 額度耗盡。
- **真實 hosted canary 待後續切換單驗收**：歷史名稱／配置會變、冷快取速度未知，不能保證 883／1,579 等篩選模型就是未來整月分鐘。最後一輪審查若仍有未決意見，保留在交件 proof 與 Ready details 的「已知待決」，不擴張成這次切換實作。

## 收據索引

| 收據 | SHA-256 |
| --- | --- |
| `window.json` | f4b09ab444808ac1aeb9219d6982f9e986fd8b4e2009c93c3c10e29bafe3c506 |
| `job-times.csv` | 2a8a0debba336a3c3fcfc698ea4298b11e2c00201856c4cf0a83aa363758d4bd |
| `workflow-times.csv` | ab39a8b14b5838825541adb5e84dfafb5c566dd57417a451db40022b284c4d0d |
| `summary.json` | adfa34206af957e3597a3bb6d3383380108cad4af3078e4b6ed5f7eab4e653f6 |
| `collection.txt` | b5867711ad5ecbc2e7ed83b9c64110e0609b7549320b3ab07f6484b274f49f6c |
| `checks.txt` | bfe1b8f43d86969b15a7c0efb65f00872b893d1057667fd46143dd6455b513d7 |
| `proposal-checks.txt` | 2f21db5eb252242f3c26b758916a0cbcfccf0b4c8073f8b8fb0cb471ea22b27a |

新增部分切換排序收據：

| 收據 | SHA-256 |
| --- | --- |
| `priority-data.json` | 0024ae1878e6f34c2925759b0dfdf30a16f0ca21d94e0eacf43f20393f7d4101 |
| `priority-summary.json` | 37e010f8fd49cd0be3197a0de4368cc2c2236fc180774673fdb4bd1049be01b4 |

逐 workflow 已完成工作分鐘（同樣包含分支／歷史工作，0 分鐘列表示沒有實際分派）：

| Repo | Workflow | 已完成 job | 同速分鐘 | 其中已 hosted |
| --- | --- | --- | --- | --- |
| P1 | backlog-sentinel.yml | 150 | 172 | 0 |
| P1 | ci-hosted-fallback.yml | 72 | 72 | 0 |
| P1 | ci-queue-slo.yml | 3 | 3 | 0 |
| P1 | ci.yml | 1082 | 17778 | 112 |
| P1 | nightly-health.yml | 28 | 56 | 0 |
| P1 | pr-scope.yml | 447 | 451 | 115 |
| P1 | visual-canonical-gate.yml | 189 | 391 | 0 |
| P1 | weekly-health.yml | 3 | 6 | 0 |
| P3 | friday-operator-ci.yml | 30 | 643 | 0 |
| P3 | podcast-ci.yml | 393 | 1790 | 22 |
| P3 | podcast-desktop-preflight-native.yml | 1 | 7 | 0 |
| P3 | podcast-desktop-preflight.yml | 0 | 0 | 0 |
| P4 | imap-market-migration.yml | 39 | 290 | 0 |
| P4 | p4-ci.yml | 170 | 577 | 33 |
| P4 | p4-refdata-shadow.yml | 2 | 25 | 0 |
| RS | ci.yml | 48 | 73 | 73 |
| RS | forecast-registry.yml | 1 | 1 | 1 |
| OPS | check.yml | 15 | 15 | 15 |
