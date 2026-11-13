# Pi 獨立審查公開換免費 CI 計畫

**結論：改用其他方案。P1／P3／P4 先維持私有，採 E（減少重複 CI）＋限額 GitHub hosted 備援，再依實跑結果選 C（私有付費 hosted）或 B（Spot）。不建議為了暫時省 CI 費公開任何原庫。** 本人現在不必切可見度；可以先批准量測與有預算上限的搬遷試行。理由是公開損失不可逆，而目前查到的成本差，尚不足以證明值得交換持倉、稿件、素材與歷史的永久曝光。

審查者：Pi；查詢日期：2026-11-14，Asia/Taipei。這是獨立唯讀審查，未閱讀其他 `public-plan-review-*.md`，未改程式、設定、runner、可見度或 VM，未觸發雲端測試或購買服務。開工 `shared-context.py check` 為 PASS，revision 131；工作位置是 OPS-7 工作樹，主機是開發機。

## 一、草案的順序與內容不宜原樣執行

### 公開前的內容門檻不能只留給 P4

草案已知 P1 有含 `qty`／`cost` 的持倉 checkpoint，P3 有持倉 ledger、逐集稿件及原始資料。這些都不會因為「沒有真憑證」或修改描述就消失。[OPS-4](../repo-public-assessment.md) 的建議仍是 P1／P3 另建純程式庫、P4 不公開原庫；草案第 3 步卻把 P1／P3 當可直接公開，沒有補上逐件發布與授權核准的證據。

P4 單獨再問是對的，但是 P1／P3 必須套用同樣的門檻。本人可以決定公開自己的程式或持倉，卻不能以一句公開指示代替第三方素材再散布權。這裡的障礙是尚未證明可發布，不是聲稱已確認侵權。

GitHub 官方明載，改公開會使 Actions 歷史與 logs 對外可見；改回私有，既有 public forks 仍維持公開。[可見度後果](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility) 因此「先公開、成熟後私有」只改變未來存取權，不能恢復原本的保密狀態。即使完全不選開源授權，也不能阻止別人讀取或保留公開內容。中性描述不能保證別人不知道產品用途。

如果未來仍要公開，審查範圍還須包含全部可達分支／tag 歷史、commit 身分、issues／PR 討論、Actions logs／artifacts、Release 附件、LFS 與素材授權。刪除目前檔案或只重掃秘密都不足。P1 的歷史 IPC 私鑰即使不是外部服務憑證，仍須另證明其信任範圍已退役；本輪沒有讀取或驗證私鑰。

### 刪除 runner 登記不能保證 VM 永遠不再接工作

這是草案第 2 步的具體缺口：`ci-control/wake.py` 的 `main()` 會對 queued job 按需開機，並在無 runner 登記時重新取得 registration token、呼叫 `serial('register', token)`。`per-repo-20261017-g1/p3-wake.py` 與 `p4-wake.py` 的 `admit()` 也會重新登記。一次性刪除 GitHub 上的 runner，並沒有停掉這條自動恢復路徑。

本輪 `systemctl --user show jcv-ci-wake.timer` 回 `ActiveState=active`。現役 `wake.py` SHA-256 為 `a5e62e2f7510408a210fdd94b6628bab442dd3e658c85da0cf935cf4e747e3c6`，與 CI 驗收原件一致；repo 副本則另擴充了未完成 run 的查詢狀態，不能冒稱兩份完全相同。上述開機／重新登記行為兩份都有。

若另案公開，必須先在控制器／runner 存取層撤掉公開庫使用 VM 的能力，再確認沒有待接或執行中工作，並證明舊分支、變數遺失／false、手動覆寫與 fallback 都不能重新落到 VM。公開 PR 固定 hosted；native 工作留在私有、固定受保護來源。外部貢獻者核准只是額外守門，並非隔離；`workflow_run` 也可能承接 PR 的不可信輸入，不能只按事件名稱當可信。[GitHub self-hosted 安全指引](https://docs.github.com/en/actions/reference/security/secure-use#hardening-for-self-hosted-runners)

### Hosted 成功與停機要依實際工作清單驗收

保留草案第 1 步的路由準備，但不能要求每個 job 都搬：OPS-3 已列出 P1 bootstrap／取消清理驗收，以及 P3 systemd／cgroup native 工作不能用 hosted 代替。舊目標分支也要處理；「push main」並非 P3／P4 現行預設分支的通用寫法。

先用私有 repo 的有限額度驗 hosted，確認原本應跑的 job、測試數與 gate 均未跳過，才撤舊路由。不能先刪 runner，讓尚未搬完的 required check 卡住。停機前還要交代 P1 recover／queue-slo、手動 native 工作及其他使用者的去向。控制器仍能按需喚醒時，手動關機一次不等於停止費用；本輪沒有執行這些操作。

## 二、成本與資源證據

### CI 專用機近期開機時數

唯讀解析開發機 `~/.local/share/jcv-ci-control/controller-receipts.jsonl`，讀取當時共 32,567 筆 JSON，解析失敗 0 筆；其中 11 月有 12,653 筆。最後一筆帶 `hours` 的紀錄在 **2026-11-13 17:31:50 UTC**，即台北 11/14 01:31:50，記錄本 UTC 月累積 **169.821 小時**。

再唯讀取 `wake.py` 使用的 `/home/chenkuichen/app/test/.tmp/gcp-spend/config.json`，只抽 CI VM 的 `running` 時窗。以 **2026-11-13 17:34:09 UTC** 為截點，把各時窗裁到 11/1 00:00 UTC 後加總：

| 項目 | 本輪結果與解讀 |
| --- | --- |
| 本 UTC 月累積開機 | 169.873 小時，47 個與本月相交的時窗，彼此無重疊 |
| 同期間經過時間 | 305.569 小時；開機占比約 55.6% |
| 30 天線性情境 | 169.873 ÷ 305.569 × 720 ≈ 400.26 小時；不是整月實測或預測保證 |

這是控制器以 native start／stop 時間維護的運行估計，**不是 GCP 帳單**。本月紀錄中有 3,631 次 `command failed: gcloud rc=1` 與 50 次 `TimeoutExpired`；沒有追查原始錯誤或計費稽核，所以漏記時窗與估計誤差仍為 unknown，不能把 169.873 當精確計費時數。`jcv-ci-wake.service` journal 顯示控制器週期執行，但 dev 的 service 執行時間不能拿來當 CI VM 開機時間。本輪未執行 `wake.py --status`，因為該入口也會寫計費估計設定。

`CI_ACCEPTANCE.md` 的 200 小時限制已於 11/1 裁示移除，236.5 小時只是每 UTC 月一次警告，並不自動停機。不能靠舊額度限制保證費用上限。

### 官方 GCP 價格

2026-11-14 查官方 [General-purpose pricing](https://cloud.google.com/products/compute/pricing/general-purpose#tau-t2d-machine-types) 與 [Spot VMs pricing](https://cloud.google.com/spot-vms/pricing)。兩頁都在 **Tau T2D standard machine types** 表，實際將地區從 Iowa 切到 **Taiwan (asia-east1)**，選 Hourly，再讀 `t2d-standard-8`，不是拿預設美國價格套台灣。

| 同型 8 vCPU／32 GiB，只算運算 | 官方 USD／小時 | 本期 169.873 小時情境 | 30 天 400.26 小時情境 | 全開 720 小時情境 |
| --- | ---: | ---: | ---: | ---: |
| 一般，Default，無承諾折扣 | 0.391328 | 66.48 | 156.63 | 281.76 |
| Spot，Current Spot pricing | 0.234672 | 39.86 | 93.93 | 168.96 |

本次該區同型 Spot 比一般運算價低約 **40.0%**，不是把官方「最高 91%」折扣直接套用。Spot 價格可每日變動，亦可能隨時被停止或刪除、無容量可開；重跑時間與等待需另算。[Spot 特性與限制](https://docs.cloud.google.com/compute/docs/instances/spot)

以上未含 100 GiB `pd-balanced`、IP、網路、稅、抵免及個別折扣。停機仍保留磁碟等資源，不能說停機後總成本為零。**每月實付與剩餘抵免均為 unknown**；三百美元接近全月開機的運算情境，但現有紀錄未證明每月真的付三百。

### 官方 GitHub 費率與限制

2026-11-14 重新查 [Actions 計費](https://docs.github.com/en/billing/concepts/product-billing/github-actions)、[runner pricing](https://docs.github.com/en/billing/reference/actions-runner-pricing)、[limits](https://docs.github.com/en/actions/reference/limits) 及 [runner 規格](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)：

- 公開 repo 的標準 hosted runner 運算免費，但 larger runner 仍收費，storage／cache 亦有各自額度，不能稱一切無限制。
- 私有標準 Linux x64 2-core 為 **US$0.006／分鐘**，逐 job 向上取整。Free／Pro 的 included compute usage 分別 **US$12／18**，只用此 SKU 才相當於 2,000／3,000 分鐘，按 owner 共用，不是每庫一份。
- 標準 hosted 並行上限 Free **20**、Pro **40**，是帳號跨庫總量；macOS 子上限均為 5。單 job 最長 6 小時，workflow 最長 35 天，repo 自訂更短 timeout 仍適用。
- 公開標準 Ubuntu x64 為 **4 CPU／16 GB／14 GB SSD**，私有同標籤為 **2 CPU／8 GB／14 GB SSD**；目前 CI VM 是 **8 vCPU／32 GiB／100 GiB 磁碟**，其中 P1 原配置限 CPU 0–5／24 GiB。搬過去會改變資源，不應保證同速；將來公開轉私有，甚至會讓同標籤 CPU／RAM 減半。

沿用 [OPS-3](../ci-hosted-fallback.md) 的固定 30 天同速模型，不重新冒稱已測 hosted：

| 全部工作折算，尚含不能直接搬的 native 工作 | 分鐘 | Free 超額運算費 | Pro 超額運算費 |
| --- | ---: | ---: | ---: |
| 五個目標 repo | 22,350 | US$122.10 | US$116.10 |
| 再加其他庫已知 hosted 基線 | 22,579 | US$123.47 | US$117.47 |
| self-hosted 部分搬後慢 1.5 倍，五庫情境 | 32,502 | US$183.01 | US$177.01 |
| self-hosted 部分搬後慢 2 倍，五庫情境 | 42,671 | US$244.03 | US$238.03 |

公式為 `max(0, 分鐘 × 0.006 − included compute usage)`，假設該份額度未被其他服務吃掉；不含方案訂閱、storage 與搬不走的 VM。全量情境不是可直接實現的報價，只顯示「私有 hosted 必然比三百美元貴」不成立。不同觀測視窗的 VM 與 job 模型不能當同一工作量的精確成本比較。實際方案、帳期剩餘額度、付費預算、hosted 冷快取速度都為 unknown。

## 三、替代方案 A–E 的取捨

| 方案 | 本輪判斷與可核對理由 |
| --- | --- |
| A，開發機接 CI | 不作預設。12 vCPU／32 GiB 是全機容量，還要供 agent 與開發；不能把它當額外空出的 CI 資源。直接用開發帳號接 PR 也失去專用機的無 SA、網路與跨工作隔離。增加隔離與 CPU／RAM 限制後的吞吐 unknown，零新增 VM 運算費不等於零代價。若短期救援，須另案以隔離環境、單 job 並行及可接受排隊時間驗收。 |
| B，Spot 或縮機 | Spot 值得試，當次同型每小時省 US$0.156656；400.26 小時情境省約 US$62.70 運算費。但若為相同成功工作耗時增加到原本約 1.67 倍，就會吃掉這個差額，還未算等待。長約 55 分鐘的 P1 工作會有中斷損失；須限制重試、驗 cleanup 與 on-demand 退路，不自動無上限重跑。縮成 4 vCPU／16 GiB 會容不下原 P1 CPU 0–5／24 GiB 配置，不能只改機型，時數未必減半。 |
| C，私有付費 hosted | 比整庫公開更值得先量測。五庫同速費約 US$116–122，低於草案三百的假設，卻不是已確認低於 VM 實付。若慢 1.5 倍便到約 US$177–183；以冷快取 canary 與每月硬預算決定。任何付費都須本人另行核准，本輪不執行。native 工作仍需私有專用路徑。 |
| D，乾淨歷史純程式公開庫 | 只有本人真的願意永久發布那批程式時才選。白名單帶原創程式、合成 fixture、固定來源 SHA，不帶舊歷史或私有庫讀取 token。分拆 CI 不能代替私有整合驗收，分鐘收益與同步工時 unknown，不承諾 22,350 全免。 |
| E，減量 | 應立即規劃。P1 占五庫模型 18,929／22,350，約 84.7%；只把該庫用量減少 25% 的假設，就少約 4,732 分鐘，按 Linux 單價約 US$28.39 毛額。這是假設敏感度，不是已達成節省。先取消被新提交取代的舊 PR run、避免重複 push／PR 工作、依相依關係切測試與改善快取；不能關 required gate，也不能把原本合法的失敗測試略過。 |

立即可行的組合是 **E＋私有有限 hosted 備援＋既有按需 VM 保底**，先不製造公開與分拆負擔。OPS-3 的帳號已知 hosted 基線是 600 分鐘；只新增 P1 輕工作 656 分鐘，合計約 1,256，低於 Free 2,000 的模型容量，但仍要核對當期餘額。這只能解除輕工作的等待，不能宣稱 P1 heavy 已不卡。

等量測完成，若私有 hosted 的成功率、時限與費用可接受，將一般 PR 工作逐庫搬 C，native 留私有按需環境；若 hosted 太慢或 native 比重高，再試 B。這比先不可逆公開，再處理資料與回私有的問題，更符合「便宜、不卡開發、日後保密」三個目標。沒有實跑與帳單前，不能宣稱 B 或 C 已是數學上的最低價。

## 四、建議的最終步驟

1. **先不公開三個原庫。** 由本人確認月費上限、GitHub 方案／當期餘額與 GCP 抵免。用相同 30 天視窗補 VM lifecycle／帳單與成功 CI 用量，不把 journal 的 controller CPU 時間當 VM 費用。
2. **完成路由準備與 E 減量。** 維持原測試與 required checks；逐一列出一般 hosted、私有 native、復原／觀測工作及現役分支。P1 仍走原路由合約與合併審查，不能只改變數。
3. **在私有狀態先驗一個 repo。** 使用當期可用 included compute 的有限 canary，跑真正會觸發完整工作的新 PR，記下 workflow／head SHA、runner、冷暖時間、磁碟／RAM、測試數、失敗與排隊情況；P1 heavy 要獨立驗。不碰正式製作線，也不為求綠燈放寬 gate。
4. **本人看量測再選 C 或 B。** C 設硬預算、artifact retention 與餘額不足的停手方式；B 先另案試中斷／重跑／cleanup 與容量不足退路。兩者都不自動花超出核准的錢。預算警報不等於硬停，現有 236.5 小時警告也不是硬停。
5. **確認接手完成才退出舊路徑。** 排空舊工作，保全失敗回復；若要讓 VM 長期停機，先核對所有使用者與 native 工作去向，撤除對應 wake／重註冊能力，驗證不會被殘留需求喚醒。不能全機停機而漏掉其他庫。
6. **公開另作產品發布決策。** 本人若願意永久發布，才評估 D，逐庫核可內容、權利、作者身分與維護成本；三庫同標準，P4 不例外也不被迫跟進。需要的私有整合檢查仍保留。
7. **若仍走公開後私有，回私有前先驗小資源 runner。** 證明 2 CPU／8 GB 與免費共用額度足夠，或預先核准其他私有路由；不要成熟後才發現回不去原成本／速度。已散布內容不列為可回復項目。

## 依據、檢查與未確定事項

本輪讀取草案 `/home/chenkuichen/app/.tmp/public-plan/plan.md`，SHA-256 `d3bcaf1e75ed5e9585d02752a783ac9e7bb5da2e8de60eba7ca5aa123cb29d87`；核對其引用的 OPS-3、OPS-4、`~/.config/jcv-development/CI_ACCEPTANCE.md` 與 `ci-control/` 來源，並唯讀抽取現役控制器紀錄與時窗。沒有讀其他審查報告，亦未重新全面掃描產品庫；秘密候選排除狀態引用草案，不能當成本輪重新確認。

網頁研究使用 Moli 1.1.19：五次搜尋，Brave 兩次、Yahoo 兩次、DuckDuckGo 一次，並讀官方頁。GCP 新價目頁最初 10 秒 `done` 逾時，改用 30 秒 `domcontentloaded` 成功；頁面預設 Iowa，另用本任務 Herdr browser 的實際地區選單讀回 Taiwan 兩個價格。沒有以搜尋摘要、第三方最低價或預設地區代替官方台灣報價。研究副本與唯讀摘要留在本任務 `.tmp/ops-7/`，不提交。

檢查：`python3 -B scripts/check.py` PASS；提交前另做 `git diff --check`、交付檔案的秘密／個資格式掃描與純文件差異核對。沒有 `gitleaks`／`trufflehog`，採本機規則掃描，不能宣稱涵蓋所有秘密類型。

仍為 unknown：真實帳單與折抵、GitHub 方案及餘額、VM 時窗誤差、全部素材再散布權與歷史公開範圍、hosted 新路由效能與穩定性、Spot 當地可用容量／重試率、分拆工時及私有整合成本。這份報告及其合併均不授權公開、付費、改寫歷史、停機或部署。
