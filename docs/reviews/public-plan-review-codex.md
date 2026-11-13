# 獨立審查：先公開換免費 CI、之後再私有

**結論：改用其他方案。建議 P1／P3／P4 維持私有，先做 E（減少重複 CI），保留現有按需 VM，並以 C（私有 GitHub-hosted）做有限、可回退的效能與費用比較；通過才搬一般 CI。** 本人現在不用切可見度，也不用操作 VM。接下來應由各 repo 主責完成既有 hosted 搬遷驗收，再依實測與本人核定的預算決定路由。公開原庫會永久放出當時的程式、歷史與材料，改回私有收不回副本；目前證據不足以證明這個代價比維持私有更划算。

審查者：Codex；查詢日期：**2026-11-14，Asia/Taipei**。本報告獨立完成，未讀取其他兩位審查者的報告，未派其他 agent。這是方案審查，合併本文不授權付費、公開、清歷史、變更 runner 或操作 VM。

## 一、草案順序與內容需要改什麼

| 草案項目 | 判斷與證據 | 必要修改 |
| --- | --- | --- |
| 先補 hosted 能力 | **保留，但不能要求每一個 job 都搬。** OPS-3 列出 P1 bootstrap／取消清理 canary、P3 native systemd／cgroup 等工作，驗的是指定機器的真實行為。 | 先分清可攜的一般測試與必須保留的 native 驗收；後者不能換成 hosted fixture 後仍宣稱相同驗收完成。P1 heavy 還有已明文禁止 hosted 的路由合約，需要原主責同步審查。 |
| 刪除 self-hosted runner 登記，再公開 | **不足以形成安全邊界。** `wake.py` 會依 queued job 標籤喚醒 VM，並重新取得 registration token、登記 runner；P3／P4 extension 也會重新登記。來源記錄 event，但目前需求篩選沒有可信 actor／ref 的授權判斷。 | 若日後另案公開，先在公開庫之外的控制／存取層證明不能喚醒或重新登記 self-hosted runner，再清登記。不能只改預設分支 workflow 或看 runners 清單為空。 |
| 要求 fork workflow 核准 | **可以加，但不能代替隔離。** GitHub 官方指出公開庫幾乎不應使用 self-hosted runner；重用硬體的臨時 runner 也仍有風險。 | 公開庫的一般工作固定 hosted；native 入口留在私有可信流程。核對所有仍可執行分支、手動任意 ref、`workflow_run`、`pull_request_target`，不能把「push main」事件名稱本身當可信保證。 |
| P1／P3 直接公開，P4 另問 | **三庫都不能依目前證據直接放行。** 原件對 P1／P3 的建議是另建純程式庫，並非公開原庫；非秘密材料仍待處理，詳第三節。 | 三庫採相同發布門檻。中性描述只改介紹文字，不能遮蔽程式與歷史。 |
| 公開後才設變數、順跑一週後關 CI VM | **應先私有驗證，再決定是否改路由。** 設 true 可能一次開啟多個 job；手動 override、舊分支、recover／queue-slo／native 工作仍可能需要 VM。停 VM 也不會阻止 wake 再次啟動。 | 先核對實際合入的 workflow SHA、完整 PR hosted 成功與資源，再切一組。停機前另驗剩餘需求、排隊／執行中工作、wake 行為、回退與持續磁碟費；「一週經過」不是接受條件。 |
| 成熟後再私有化 | **只能保護之後的版本。** 官方明載 public forks 不會隨原庫改私有。公開和私有標準 Linux 的資源也不同。 | 若要開源，當作永久發布決策；不能拿未來私有化抵銷今天的曝光。回私有前重驗較小 runner、費用、分支保護與 required checks 的可用性。 |

來源：[OPS-3 job 盤點及切換操作卡](../ci-hosted-fallback.md)、[OPS-4 公開與 runner 邊界](../repo-public-assessment.md)、[`wake.py`](../../ci-control/wake.py)、[P3 wake](../../ci-control/per-repo-20261017-g1/p3-wake.py)、[P4 wake](../../ci-control/per-repo-20261017-g1/p4-wake.py)。本輪另唯讀核對安裝版 `wake.py`：SHA-256 為 `a5e62e2f7510408a210fdd94b6628bab442dd3e658c85da0cf935cf4e747e3c6`，與 `CI_ACCEPTANCE.md` 當前錨點一致；repo 版多了未完成 run 狀態的需求搜尋修補，不能把 repo 測試通過當成現役已安裝。

官方依據：[runner 安全](https://docs.github.com/en/actions/reference/security/secure-use#hardening-for-self-hosted-runners)、[可見度變更的後果](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility)。

## 二、實際用量與替代方案 A–E

### 同一個 30 天內，CI VM 記帳約開機 395.34 小時

本輪在開發 VM 唯讀查看控制器紀錄與它維護的開機區間，沒有連 CI guest 或正式機，也沒有執行 `wake.py`。`jcv-ci-wake.timer` 當次為 active；`CI_ACCEPTANCE.md` 的 200 小時限制已撤除，236.5 小時是提醒，**不是停止付費或關機上限**。

為了與 OPS-3 比較，固定視窗為 **2026-10-14 12:31:23 UTC 至 2026-11-13 12:31:23 UTC**。將控制器的 112 個已記錄開機區間各自裁到這個視窗，再加總交集，得到 **395.33585 小時／720 小時，約 54.9%**；記錄區間未見重疊。同一計帳來源在 11/13 17:31:50 UTC 的控制器收據累計值為 **11 月 169.82115 小時**，不是完整月份數字。

來源是 `~/.local/share/jcv-ci-control/controller-receipts.jsonl`，以及 `wake.py::spend()` 維護的 `/home/chenkuichen/app/test/.tmp/gcp-spend/config.json` 中 CI VM 的 `running` 區間。前者本輪解析 12,795 筆帶 `hours` 樣本，10 月及 11 月各自未見累計值倒退。計法是 `sum(max(0, min(stop, window_end) - max(start, window_start)))`，以秒加總後除以 3,600；不是把多個並行 job 的時間當成 VM 開機時間。

**這是控制器記帳估值，不是 GCP 帳單。** 控制器離線時可能漏掉中間生命週期，VM 進入 STOPPING 與記錄 stop 的時間也未必相同；本輪未用 Cloud Audit Logs 或 Billing export 全量對帳。實際費用、抵免餘額、稅、磁碟、IP、網路與議價折扣均為 **unknown**。

### 官方價格與規格

以下均於 **2026-11-14** 讀取官方頁。GCP 兩張表都實際選取 **Taiwan (asia-east1)**、**Hourly**，沒有使用頁面預設的 Iowa 價格。

| 項目 | 本輪核得值 | 對本案的意義 |
| --- | --- | --- |
| 標準 GitHub-hosted、公開 repo | 計算用量免費；larger runner 仍計費 | 免費不表示儲存、並行、時限與資源無限制。 |
| 標準私有 Linux x64 | **US$0.006／job 分鐘**，每個 job 個別向上取整 | 不是按整個 workflow 經過時間計費。 |
| Free／Pro 包含額度 | **US$12／18 每帳期**，純用上述機型相當於 **2,000／3,000 分鐘** | 按 owner 共用，其他符合條件產品也可能共扣；本人的方案與當期餘額 unknown。 |
| 標準 hosted 同時 job 上限 | Free **20**、Pro **40**，跨同帳號 repos；單 job 最多 **6 小時** | 是官方方案上限，並非本帳號已實測容量；workflow 自訂的短 timeout 仍有效。 |
| 公開／私有標準 Linux | 公開 **4 CPU／16 GB RAM**；私有 **2 CPU／8 GB RAM**；兩者標示 SSD **14 GB** | 不能假設公開跑得過，之後私有也同速跑得過。 |
| GCP `t2d-standard-8` 一般 | **8 vCPU／32 GiB；US$0.391328／小時** | 720 小時連續運轉為 **US$281.76**，可解釋約三百美元的「整月常開」量級，但不是目前帳單。 |
| 同機型 Spot | **US$0.234672／小時** | 當次比一般牌價低約 **40.0%**，不是直接套用廣告的最高折扣；價格會變、容量及中斷率 unknown。 |

GitHub 來源：[計費與包含額度](https://docs.github.com/en/billing/concepts/product-billing/github-actions)、[逐 job 取整及費率](https://docs.github.com/en/billing/reference/actions-runner-pricing)、[並行與時限](https://docs.github.com/en/actions/reference/limits)、[公開／私有 runner 規格](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)。GCP 來源：[一般機型價格，Tau T2D 表](https://cloud.google.com/products/compute/pricing/general-purpose)、[Spot 價格，Tau T2D 表](https://cloud.google.com/spot-vms/pricing)、[計費時間定義](https://cloud.google.com/products/compute/pricing)、[Spot 中斷與容量限制](https://docs.cloud.google.com/compute/docs/instances/spot)。

### 同速模型下，私有付費 hosted 已值得試，不必先公開

OPS-3 的五庫同速模型是 **22,350 分鐘**；加其他 repo 已觀測 hosted 229 分鐘後，同 owner 模型為 **22,579 分鐘**。後者才適合拿來估共用額度。這些是 OPS-3 原件的歷史量測，本輪沒有重新抓取全部 GitHub job。

| 情境 | 計算費模型，USD／同一個 30 天 |
| --- | ---: |
| 現有一般 CI VM：395.33585 小時 × 0.391328 | **154.71** |
| 同時數改 Spot，先假設沒有重跑／額外開機 | **92.77** |
| 全部工作同速改私有 hosted：22,579 × 0.006 | 毛額 **135.47**；Free 包含額度全可用時 **123.47**；Pro **117.47** |
| 原 self-hosted 工作到 hosted 慢 1.5 倍；沿用 OPS-3 逐 job 重算，加 229 分鐘 | **32,731 分鐘**；Free **184.39**／Pro **178.39** |
| 同上，慢 2 倍 | **42,900 分鐘**；Free **245.40**／Pro **239.40** |

表中沒有計入 GitHub 方案訂閱費、額外 storage、VM 磁碟／IP／網路、維護工時，以及 hosted 搬不走的 native 工作費。若包含額度被其他產品用掉，不能再全額扣除。Spot 欄是定價情境，不是中斷後的實測總成本。全量 hosted 欄保留 native 工作的歷史分鐘作比較，**不是宣稱全部可搬或 VM 已可關閉**。

因此，在同速且包含額度可用的前提下，C 比現有 VM 計算費模型少約 **US$31.23–37.23／30 天**；但慢到 1.5 倍就失去這項優勢。以同速模型、只比計算費，Free／Pro 對應的一般 VM 損益時數約為 **315.53／300.19 小時**；低於它時一般 VM 反而便宜。不能把 US$300 固定月費當成現況，也不能把 US$117–123 當成 hosted 承諾價格。

### A–E 的取捨與推薦順序

| 方案 | 本案可核對的利弊 | 建議 |
| --- | --- | --- |
| **A：CI 搬開發 VM** | 已付費開發機是 12 vCPU／32 GiB。現有 CI 邊界為 P1 CPU 0–5／24 GiB，額外 lane 共用 CPU 6–7／6 GiB；原樣搬會吃掉多數資源與隔離空間。實際 contention、額外磁碟／網路費、完成速度 unknown。開發機也持有更多工作資料與授權。 | **不當預設。** 若只是少量可信輕工作、另有資源及隔離驗收，可作短期應急；不能直接稱零成本，也不能把公開 PR 放到開發機。 |
| **B：Spot／縮型** | 同時數 Spot 計算模型約 US$92.77，但會被中斷，P1 長工作可能整輪重跑且恢復容量無保證。一般 `t2d-standard-4` 台灣表價為 US$0.195664／小時、4 vCPU／16 GiB，但目前 controller 固定機型／instance ID，單元也指定 CPU 0–7 與記憶體邊界。 | **第二順位試行。** 若 C 的私有 2 CPU／8 GB 不足，再比較 Spot 的端到端完成時間、重跑與恢復。改 Spot 或縮型都需新任務與真實驗收；若重建 VM，舊 identity pin 會拒絕，不能只改機型或帳面乘折扣。 |
| **C：私有付費 hosted** | 同速費用可低於目前按需 VM，還可平行多個 job；但單 job 較小，冷快取、磁碟、超時、失敗率未知。`CI_ACCEPTANCE.md` 一次舊 P1 canary 的記憶體峰值約 6.99 GB，不能據此保證 8 GB hosted 足夠。 | **優先量測的替代方案。** 延續 PD-22／JP-24／JC-39 的可攜改動，私有先驗。用完整必要 PR 的實際分鐘、排隊及總完成時間決策；付費上限須本人另定，本任務不開付款。 |
| **D：另建純程式公開庫** | 可避開原歷史，但必須白名單匯出、合成 fixture、對應來源 SHA，私有整合檢查仍要保留。同步工時與可免計分鐘 unknown；不能把私有 checkout token 帶進公開 CI 來繞回原問題。 | **保留為產品開源決策。** 若有獨立開源價值才做，先小模組試行；不是眼前省費的必要前置。 |
| **E：減少 CI 用量** | P1 heavy 歷史模型 **17,273／22,350 分鐘，約 77.3%**，是最大改善點。假設減掉其中 20%，相當於約 3,455 個同速分鐘、US$20.73 的 hosted 毛額；這只是情境，尚無實測節省。 | **立即優先。** 找過時提交的重複 run、可合併的重複安裝／建置、無關路徑與非必要排程，保留原 required tests、路徑合約和 native 驗收；不能靠跳測或放寬 timeout 製造節省。 |

若本人要求額外計算費先為零，OPS-3 已有較小的私有備援組合：既有帳號 600＋P1 輕工作新增 656＝**1,256 分鐘**；再加 visual 為 **1,647**。但 P1 輕工作加完整 P4 是 **2,115**，已超過 Free 的 2,000；P3 現行兩個 job 的歷史模型另需 **1,579**，所以三庫全搬不能靠私有免費額度。這些仍須以當期餘額及實際採用版本覆核，尤其 P1 一個變數可能把 heavy 一起打開。來源：[OPS-3 部分切換優先表](../ci-hosted-fallback.md#只能部分改走-github-時先搬哪些)。

## 三、P4 應單獨確認，但 P1／P3 也有擋公開的理由

**P4 單獨確認的方向正確；錯的是把另外兩庫視為已可直接公開。** 三庫都應由本人在看到具體發布清單及不可收回範圍後決定，而不是只確認是否願意讓程式被看見。

- **P1：** OPS-4 已列目前持倉 checkpoint 含 `qty`／`cost`，另有歷史、素材與內部文件。草案稱目前憑證候選為測試值，以及歷史私鑰是本機 IPC 用途；本輪未重做該逐件核對，也不把本機 IPC 私鑰等同外部服務秘密。即使採信核對，仍未解決非秘密資料與歷史發布問題。
- **P3：** 持倉揭露 ledger、研究 raw、逐集材料與稿件同庫；節目已播出也不等於底層原始材料全部適合再發布。發布狀態與再散布許可未逐件證明。這些理由獨立於是否有有效憑證。
- **P4：** 私人備課稿、`owner-trades.json`、`notes-private.json`、教材及 `frozen-inputs/` 混合。三庫中它的完整歷史同速模型僅 **892 分鐘**，以目前私有 Linux 費率毛額約 **US$5.35／30 天**；不是可保證的 VM 節省額，卻不足以單靠成本理由支持整庫曝光。

上述是回原件確認「發布門檻尚未通過」，不是本輪再次全庫掃描後確認每件資料皆敏感或侵權。本報告不重印持倉、帳號、個資或素材原文。來源：[OPS-4 代表路徑、嚴重度及分拆邊界](../repo-public-assessment.md)。

若本人另案選公開，必須逐庫涵蓋全部可達歷史、分支／tag、issues／PR／review、Actions logs／artifacts、Release／LFS 及素材發布權；目前檔案重掃與改描述都不足。可另建乾淨歷史的程式庫，保留原私有庫，不必先改寫或破壞原歷史。官方明載 Actions 歷史及 logs 會在公開後可見，public forks 之後仍公開。[可見度規則](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility)

## 四、建議的最終步驟與停止條件

1. **三庫維持私有；先保留現有按需 CI。** 接受 hosted 可攜性工作繼續，但把「公開」從省費前置條件移除；不為這份報告新增常開 VM 或移 CI 到開發機。
2. **補齊成本決策輸入。** 由本人或有權限的既有管道確認 GitHub 方案／帳期餘額／可停止超量的預算，以及 GCP 實際 CI 成本與抵免；兩者未確認前不自動增加付費。用本文同窗開機估值作比較基線。
3. **先做 E，再只開當期額度容得下的完整輕工作組合。** P1 heavy 是優先改善對象；重算節省與必要檢查清單，不能用輕工作綠燈代替整個 PR 通過。
4. **在私有 repo 各驗一個能觸發必要工作的 hosted PR，再觀察一週。** P1 必須涵蓋 heavy／visual 與其原路由合約，P3 兩個 job 及短 timeout，P4 包含 IMAP 路徑與瀏覽器相依。保留 head／workflow SHA、job／attempt、runner image、完整測試／skip、逐 step 時間、磁碟及記憶體、排隊及 PR 總完成時間、實際計費。歷史 default 以外仍使用的分支也要覆蓋；不能用文件 PR 或 dispatch 的綠燈替代。
5. **依實測選 C 或留 VM。** 只有必要工作完整通過、未放寬原接受條件，且計入重跑、storage 與剩餘 native VM 後的月模型落在本人核定上限，才逐庫搬。若 hosted 慢到 1.5 倍附近，先前表格已顯示計算費可能高於現有 VM；此時留按需 VM，另案試 B，不為了免費公開原庫。
6. **確定一般工作離開後，另案處理 VM 收尾與回退。** 盤點 recover／queue-slo、native、舊分支與待執行工作；調整或保留各自的可信入口，證明停機後不會被舊需求再喚醒。回退須能恢復指定路由、取得新工作綠燈與成本可用性；不能只把變數設 false 就宣稱恢復。停止 VM 後仍要計持續磁碟等費用。本輪不執行。
7. **將 D 留給永久發布決策。** 若之後仍想開源，先建立已審查的純程式白名單與乾淨歷史、移除公開庫通往 self-hosted 的能力，私有先驗證，再逐庫由本人確認發布。未通過任何一項就保持私有，不把日後私有化當補救。

## 本輪證據、限制與 unknown

- 已完整讀取草案、OPS-3／OPS-4、`CI_ACCEPTANCE.md` 及 `ci-control/` 來源；指定原件與工作樹 `ci-control/` 比對無差異。開工 `shared-context.py check` 為 **PASS，revision 131**。`codebase-memory` 未有本 repo 索引，coverage 查詢也回未索引，所以改直接讀來源，沒有建立索引或宣稱完整圖譜驗證。
- 搜尋使用 Moli 1.1.19：Brave／Yahoo 有結果，DuckDuckGo 路線有回 CAPTCHA 的查詢，未繞過。GitHub 官方頁由 Moli 取得；GCP Spot 首次 timeout，重試成功；一般機型價目頁兩次 10 秒 timeout，改用本任務瀏覽器取得。兩張 GCP 表皆以瀏覽器選台灣，並保存選項與對應價格的 readback。GitHub connector 對 OPS metadata 回 404，不能把它當成 repo 不存在。
- 僅在本任務 `.tmp/ops5-evidence/` 留非秘密摘要／網頁收據，不把原始控制器 log、完整計費設定或證據檔提交。開機區間快照 `running-windows.json` 的 SHA-256 為 `abbc69aef90078d990be9824025d9357ab7e4ad8d01372cd3bf986c4672c0130`；同窗重算為 395.33585 小時。
- 草案 SHA-256：`d3bcaf1e75ed5e9585d02752a783ac9e7bb5da2e8de60eba7ca5aa123cb29d87`。OPS-3／OPS-4 以本分支基底 `aaaaa395bbcae503c5358ce19a101b142ab07e48` 的已合併原件為準；`CI_ACCEPTANCE.md` 本輪指紋為 `8300fb2455209a76a7c61caa65e1ad4c769dde95a906a79276ace7a058282bd7`，其 native 快照日期不是本輪 live 驗收日期。
- **unknown：** 實際 GitHub／GCP 帳單與抵免、方案／付費停止設定、當期 storage、新 hosted 路由是否已全部合入與完整成功、目前所有 required checks／fork 核准政策、Spot 容量／中斷率／恢復成本、縮型及開發機競爭效能、分拆工時、所有材料發布權。本輪未重新驗收 PD-22／JP-24／JC-39，也未把草案中的進度當完成。
- 本輪 repo 標準離線檢查 `python3 -B scripts/check.py` 通過；另對交付文件做限定規則秘密／個資值掃描及 `git diff --check`。本機沒有 `gitleaks`／`trufflehog`，限定規則掃描不等於已證明產品庫可公開。唯一交付變更是本文；沒有改任何產品程式、環境設定、可見度、runner、VM 或正式服務。
