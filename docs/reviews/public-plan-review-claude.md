# 獨立審查：P1／P3／P4 先公開換免費 CI、之後再私有（claude）

**結論：改用其他方案。三個原庫維持私有、不切公開；草案第 1 步（讓每個 job 能在 GitHub 機器跑）照做，但改成在私有狀態下把 P3／P4 搬到 GitHub 免費額度，P1 重工作留在 VM 並改 Spot、減量。另外有一件比公開更急、草案沒寫的事：依本機花費模型，CI 專用機所在帳單的 US$300 額度約 2026-11-15 晚上用完；如果那是沒升級的試用帳戶，整個 project（CI 機＋測試機）會被停，30 天後刪除。本人要先看真實帳單。**

審查者：Claude（OPS-6），2026-11-14（Asia/Taipei）。只讀審查：沒有改任何 repo、設定、可見度、變數、runner 或 VM，沒有花錢，沒有讀其他審查者的報告。

## 為什麼不照草案

1. **錢沒有草案以為的多，省錢的地方也不在公開。** 過去 30 天 CI 專用機實際開機 **395.4 小時**，用台灣一般價折算約 **US$167／30 天**。US$300 大約是 24 小時全開（720 小時）的價錢，或是本機模型每個帳單設的額度上限，不是實測月費。
2. **P3、P4 公開幾乎不省錢。** 過去 30 天只由 P3／P4 叫醒 CI 機的開機時段合計最多 **64.2 小時**，一般價約 **US$25**。這兩個 repo 的工作量本來就塞得進 GitHub 私有免費額度（或只超幾美元），不用公開也能搬走。
3. **真正花錢的是 P1，偏偏 P1 最不能公開，而且公開了也不能馬上關機。** P1 叫醒的時段約 301 小時（佔 76%），主要是 `verify-local` 重工作。P1 的歷史有真實持倉 checkpoint（21 筆含 qty／cost）、一把私鑰、5,197 個帶個資格式 metadata 的 commit。重工作還被 P1 自己的路由合約擋住（`heavyAdmission === 'disabled'`），也沒在 4 vCPU／14 GB 磁碟的 GitHub 機器實測過；另有幾個 native job 本來就只能在 VM 跑。
4. **公開收不回。** 改回私有只能停止「之後」的曝光：公開期間被 fork、爬走、存檔的內容收不回，GitHub 也說改回私有後外面的公開 fork 不會跟著變私有。改描述藏不住用途，因為 repo 名稱（portfolio-dashboard、jcv-podcast、jcv-courses）、中文路徑（持倉、新手投資講座）、commit 訊息和程式本身都看得出來。
5. **草案的安全步驟有一個洞。** CI 機的叫醒程式只看 job 標籤和 `queued` 狀態，不看事件、來源 fork 或作者（已核對實際安裝版 `~/.local/share/jcv-ci-control/wake.py` 的 `demand()` 和 `per-repo-20261017-g1/p3-wake.py`、`p4-wake.py`）。runner 是有需求時才臨時註冊，所以「移除 runner 註冊」沒有實際作用。外人 PR 只要在自己那份 workflow 寫 `runs-on: [self-hosted, jcv-dev]`，一旦被核准，叫醒程式就會開機並註冊 runner。PD-22 寫在 repo 裡的「公開安全不變式」檢查只能防自己寫錯，因為 fork PR 可以連檢查一起改掉。

## 證據與數字

### CI 專用機實際開機時數（唯讀算出）

來源：dev VM 上 `jcv-ci-wake.timer` 每次執行時，`wake.py` 的 `spend()` 會把 GCP native 的 `lastStartTimestamp`／`lastStopTimestamp` 寫進 `/home/chenkuichen/app/test/.tmp/gcp-spend/config.json`，jcv-ci-1 共有 112 段開機紀錄。觸發原因用 `~/.local/share/jcv-ci-control/controller-receipts.jsonl` 裡的 `start` 事件（附帶當時排隊 job 的標籤）對到開機段（誤差 10 分鐘內）。截點是 2026-11-13 17:43 UTC，最後一段當時還開著，算到截點為止。這是本機紀錄換算，不是 GCP 帳單。

| 期間 | 開機小時 | 換算每 30 天 |
| --- | ---: | ---: |
| 過去 30 天（與 OPS-3 視窗幾乎相同） | 395.4 | 395.4（約 55% 時間開著） |
| 10 月（UTC，10/13 起） | 246.8 | — |
| 11/1–11/13 | 170.0 | 400 |
| 過去 7 天 | 124.7 | 534（用量在增加） |

| 哪個 repo 的 job 叫醒的（OPS-3 視窗內 83 次冷開機） | 次數 | 該段開機小時 |
| --- | ---: | ---: |
| 只有 P1（`jcv-dev`） | 47 | 240.3 |
| P1 加 P3／P4 一起 | 8 | 60.8 |
| 只有 P3／P4（含 1 次 P2） | 28 | 64.2 |

P3／P4 那 64.2 小時是上限，因為 P1 的 job 可能中途加入、把開機時間拉長。另外有 11 段開機不是叫醒程式觸發的（手動或驗收）。每段開機最後通常會空轉 30 分鐘才關機（`guest-control.py` 寫死 1800 秒）。

### 費用模型（每 30 天，估計值，不是帳單）

價格查詢日 2026-11-14。台灣 asia-east1 的 t2d-standard-8：一般價 **US$0.391328／小時**，Spot **US$0.234672／小時**，便宜 **40.0%**。來源是 [VM 價目](https://cloud.google.com/products/compute/pricing/general-purpose#tau-t2d-machine-types) 和 [Spot 價目](https://cloud.google.com/spot-vms/pricing)：頁面預設顯示 Iowa，台灣價格是從頁面內嵌的各區資料讀出 asia-east1 的月價再除以 730。對照組 Iowa 是 0.337968／0.202784，Spot 比例同樣是 40%；一般價也和本機 config 原本記的數字一致。官方寫明 Spot 價格**每天都可能變**。磁碟 100 GB pd-balanced 約 US$10／月、使用中 IP 每小時 US$0.005，這兩項沿用本機 config，本輪沒有重查。

| 情境 | 小時 | 一般價 | Spot |
| --- | ---: | ---: | ---: |
| 現況：全部 CI 都在 VM（過去 30 天） | 395.4 | **US$166.7** | US$104.8 |
| 用過去 7 天的速度推一個月 | 534 | US$221.8 | US$138.1 |
| 只留 P1 叫醒的時段（P3／P4 搬走後） | 301.1 | US$129.3 | **US$82.2** |
| 24 小時全開 | 720 | US$295.4 | US$182.6 |
| 空轉從 30 分鐘縮到 10 分鐘可省 | 約 31 | 約 US$12 | 約 US$7 |

### CI 機所在帳單的額度（最急）

本機估算器（`/home/chenkuichen/app/test/.tmp/tools/gcp-spend-estimate.py`，純計算、不寫檔；本輪對 config 副本執行）2026-11-14 01:54 的輸出：CI 機和測試機所在 project `jcv-code-dev-20261005` 掛的那個帳單 pool（模型代號 `old-test-ci`）已用約 **US$278–282／300**，剩約 **US$18–22**。用目前每天最多約 US$10.57 推算，**模型預計 2026-11-15 19:20（+0800）用完**。模型自己標明「不是帳單或實際抵免餘額」，帳戶類型也沒有驗證過，所以這裡只能說「依模型」。

如果這是 GCP 試用帳戶：[官方](https://cloud.google.com/free/docs/free-cloud-features) 說 US$300 用完或滿 90 天又沒升級，試用帳單會關閉、project 停止計費、所有資源被停，接著有 30 天寬限期，寬限期內沒升級就**永久刪除**。受影響的是 CI 機和測試機，不只 CI。草案第 4 步假設「一週後關機、停機不刪」，但 CI 機可能撐不過兩天，停機也不保證磁碟會留著。

### GitHub（官方文件，2026-11-14 用 Moli 1.1.19 讀取）

- 公開 repo 用標準 GitHub 機器免費，self-hosted runner 也不收費、不扣額度；larger runner 即使是公開 repo 也要收費。[Actions 計費](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
- 公開 repo 的標準 Linux 機器是 **4 vCPU／16 GB RAM／14 GB SSD**；私有是 **2 vCPU／8 GB／14 GB**。[runner 規格](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
- 私有 Linux 2-core **US$0.006／分鐘**，4-core **US$0.012**，每個 job 的時間向上取整到分鐘。[runner 費率](https://docs.github.com/en/billing/reference/actions-runner-pricing)
- 每月內含額度 Free **US$12**、Pro **US$18**（用標準 Linux 機器折算約 2,000／3,000 分鐘）。同時可跑的 job 數上限 Free **20**、Pro **40**；GitHub 機器單一 job 最長 6 小時。[limits](https://docs.github.com/en/actions/reference/limits)
- Pro 月費：本輪讀到的官方頁沒有列出（那頁的 US$4 是 Team 方案每人月費），**unknown**。本帳號方案、本期剩餘額度、預算停止開關：**unknown**（OPS-3 已說明 API 讀不到）。
- 帳號過去曾因額度不足被拒絕分派 GitHub 機器（PD-22 brief 提到 10-23；P1 `nightly-health.yml` 註解提到 06-18 spending limit），所以要先確認預算設定。

## 回答草案的四個問題

### 1. 順序與內容是不是最佳？漏了什麼？

不是最佳。第 1 步做得對（不曝光，而且私有狀態也用得上）；第 2 步的 fork 核准、第 3 步讓本人最後拍板也對。漏掉或寫錯的地方：

1. **時程衝突**：沒處理 CI 機帳單可能 11/15 用完。PD-22 最快也是 11/15 才合併，所以中間可能出現「CI 機已停、GitHub 路由還沒接好」的空窗。
2. **安全邊界放錯地方**：要擋住外人碰 VM，必須在叫醒程式這一層，讓它不再服務公開 repo（關掉該 repo 的 lane，或加上只接受可信事件、非 fork 的過濾），而且要在切公開之前完成。只靠 workflow 裡的 `if:`、repo 內的檢查或「移除註冊」都擋不住。
3. **沒檢查的曝光面**：公開後，Actions 的歷史 log 和 artifact 也會變成公開。issues、PR 討論、log、Release 附件、LFS 都還沒掃（OPS-4 已列為未證明）；秘密掃描用的是自寫規則，沒跑過 gitleaks／trufflehog 這類專用工具。
4. **第三方資料的再散布權**：FinMind 原始 JSON、財報 PDF、論壇 HTML 等，公開等於把原件重新散布出去，權利沒有確認。
5. **第 4 步關機的前提不夠**：P1 重工作要在 GitHub 機器真的跑綠（磁碟 14 GB、4 vCPU、50 分鐘時間預算都要實測；目前在 VM 上一次約 2,109 秒、記憶體峰值約 6.5 GiB）。P1 那幾個 native job（staging bootstrap、runner-cancel canary、queue-slo、recover）也要明確接受「暫停」。
6. **第 5 步的說法要改**：「改回私有」只代表不再新增曝光，不能寫成可以收回。

### 2. 替代方案比較

| 方案 | 每 30 天費用（估） | 曝光 | 對開發速度 | 判斷 |
| --- | --- | --- | --- | --- |
| 草案：三庫公開 | VM 停機時約 US$10（磁碟），其餘 GitHub 免費 | **收不回**，P1／P3／P4 全部歷史 | 同時可跑 20 個 job，但 P1 重工作在 4 vCPU 上未實測 | 省最多，但風險不可逆，而且省下的主要是 P1，P1 又最不該公開 |
| A. 跑在開發機 | 額外約 US$0（開發機本來就 24 小時開，spend 模型顯示 605 小時連續開機） | 無 | 跟 agent 搶 CPU：審查當下 12 核的 load average 是 8.2–11.4 | P1 重工作的**省錢後備**。要另建 unix 使用者並用 cgroup 限制 CPU／記憶體，不能讓 CI 碰到 agent 的登入憑證 |
| B. VM 改 Spot | 現況 US$104.8；P3／P4 搬走後約 **US$82** | 無 | 被搶占時要重跑（35 分鐘的 job 會白跑）；搶占頻率 unknown | **推薦給 P1 重工作**。比一般價省 40%（不是常聽到的 60–91%；官方寫的是「最高」91%） |
| C. 全部付費買 GitHub 分鐘 | 同速約 US$122；慢 1.5 倍約 US$183；慢 2 倍約 US$244（已扣 Free US$12） | 無 | 可平行 | 不划算。P1 重工作在 2 vCPU／8 GB 機器上記憶體只剩約 1 GB 餘裕，還會慢；換 4-core 光 P1 重工作就約 US$207 |
| D. 另建乾淨歷史的公開純程式 repo | GitHub 免費；要花維護工時 | 只公開挑過的程式 | 只有公開的那部分快 | 長期選項。照 OPS-4，從 P1 一個小模組開始試，先量收益 |
| E. 減少 CI 用量 | 能省多少 unknown；上限是 P1 時段約 301 小時 | 無 | 可能變快（排隊少） | **一定要做**。P1 佔 85% 分鐘數；例如重工作只在準備合併時跑、有新 push 就取消舊的。空轉 30 分鐘縮到 10 分鐘再省約 31 小時 |
| F（新增）. 私有狀態把 P3／P4 搬到 GitHub 機器 | 既有 600＋P4 859＋P3 1,557 ≈ 3,016 分鐘：Free 約超 US$6；Pro 約剛好 | 無 | P3／P4 不用再等 VM 開機 | **推薦**。P3 已接好線，P4 等 JC-39 合併 |
| G（新增）. 把 CI 的 project 改掛別的帳單 | 不變 | 無 | 不中斷 | 只能由本人或 Codex 決定。其他帳單的額度也正被開發機（約 US$10／天）和正式機（約 US$6.5／天）消耗 |

組合起來：**F＋B＋E** 約 US$82–88／30 天，加上 E 減量後會更低（能降多少 unknown）；把 B 換成 A，費用接近 US$0，代價是搶開發機 CPU。和草案相比，一個月大約多花 US$72–78（E 減量後更少），換來不曝光。

### 3. P4 單獨再問對不對？P1、P3 有擋得住的理由嗎？

- **P4**：方向對，但結論應該更直接：**不公開**。教材本身就是產品，裡面還有 owner-trades、私人備課稿、frozen-inputs；而 P4 只佔 892 分鐘，放進私有免費額度就夠，公開沒有任何 CI 好處。
- **P1**：有擋得住的理由。目前和歷史裡有真實持倉（21 筆含 qty／cost）、一把私鑰（即使只是本機 IPC 用）、424 件個人／財務候選、2,187 件基礎設施候選、5,197 個個資格式 commit（OPS-4 的數字）。不先改寫歷史（要 force push，需另外核准）就公開，等於把這些都永久公開。
- **P3**：也擋得住。有持倉揭露 ledger、未播出稿件、FinMind raw 的再散布權問題；而 P3 公開最多只省約 US$25／30 天，還不如直接用私有 hosted。

### 4. 結論與建議的最終步驟

**改用其他方案（維持私有＋草案第 1 步＋F／B／E）**，順序如下：

1. **今天，本人（只有本人能做）**：看 GCP 主控台裡 `jcv-code-dev-20261005` 掛的帳單，確認真實剩餘額度、是否為試用、到期日。同時看 GitHub 方案、本期剩餘額度，並開啟「達到預算就停止」。
2. **依第 1 步的結果處理 CI 機（Codex 主責 VM，另開單、照既有 gate）**：要留就改掛有額度的帳單，同時改 Spot、空轉縮到 10–15 分鐘；不留而且是試用帳戶的話，要在帳戶關閉前決定測試機資料要不要備份（30 天後刪除）。
3. **繼續 PD-22／JP-24／JC-39**，但把「公開安全不變式」定位成防自己寫錯，不是安全邊界。合併後在**私有**狀態下，先 P3、再 P4 設 `CI_HOSTED_AVAILABLE=true`，一次一個 repo，各用一個真 PR 驗收。
4. **P1**：輕工作看第 1 步的預算再決定切不切；重工作留在 VM（Spot）。CI 機如果停掉，就暫時放到開發機（獨立使用者＋cgroup 上限）。P1 主責同時減少重工作的觸發次數。PD-22 的 hosted heavy 只當備援，要用前先實測資源。
5. **不公開三個原庫。** 之後如果還想要免費公開 CI，走 OPS-4 的 C 案。
6. **如果本人了解以上之後仍決定公開（本人有權決定）**，至少要先做到：P4 不公開；P1／P3 先移除持倉檔並改寫歷史，或另建乾淨歷史的新 repo；切換前把叫醒程式對該 repo 的 lane 關掉或加過濾；fork 核准設成「所有外部貢獻者」；用專用工具掃全部歷史，並檢查 issues、PR、Actions log、artifact；確認第三方資料的權利；把 P1 native job 停用或搬到另一個私有 repo；接受曝光不可逆。

## 我不確定的地方

- 帳單的真實剩餘、帳戶類型（是不是試用）、到期日：都是模型或推估，要本人看主控台才算數。如果帳戶其實已升級成付費，第 2 點的急迫性就消失，但費用數字不變。
- 開機時數來自本機控制器紀錄 native 開關機時間，不是 GCP 帳單；如果有不經控制器的開關機，而且剛好落在兩次 timer 之間，可能漏算。
- Spot 在 asia-east1-b 對 t2d 的搶占頻率 unknown；試用帳戶能不能建 Spot，官方限制清單沒提到，但本輪沒有實測。
- P1 重工作在 GitHub 4 vCPU／14 GB 機器上的時間、磁碟、記憶體都沒實測；E 方案實際能減多少要看 P1 主責怎麼改。
- 開發機的 load average 只是審查當下的一次快照，不代表平常的負載。
- GitHub Pro 的月費、本帳號方案：unknown。

## 本次怎麼查的

- 開工 `shared-context.py check`：PASS，revision 131；在開發機 jcv-code-dev 的 OPS-6 工作樹執行。
- 讀了草案全文、`docs/ci-hosted-fallback.md`、`docs/repo-public-assessment.md`、`~/.config/jcv-development/CI_ACCEPTANCE.md`（成本與月時數相關段落）、`ci-control/` 和實際安裝版的叫醒程式、PD-22 brief（只用 `herdr-task show` 讀）。
- 唯讀計算：spend config 的開機段、控制器 receipts 的 `start` 事件、對 config 副本執行估算器。沒有呼叫 gcloud、沒有改任何檔案或設定。
- 網頁一律用 Moli 1.1.19 抓官方頁（GitHub docs、GCP 價目、GCP 試用說明）。GCP 價目頁的地區下拉選單在無頭瀏覽器裡不會更新數字，所以改讀頁面內嵌的各區資料，並用 Iowa 對照組驗證讀法。
- 沒有讀 `docs/reviews/public-plan-review-*` 中其他審查者的報告。
