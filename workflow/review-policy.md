# 工單審查風險分級

版本：JCV-REVIEW-20261127-v2。沿用本人 2026-11-04 訂定的三級分級（Pi 共同制定收據原位於 `receipts/pi-policy-design.json`），依本人 2026-11-27 裁決更新審查與合併流程。派工角色以 `/Volumes/JCV-Projects/tools/PI-WORKFLOW.md` 最上方為準：助理用 Pi 套 Claude，執行者用 Pi 套 Codex，審查由 Codex 只讀執行。

## 規範優先順序

本人本輪分級取代各 repo 對一般程式修改「每票互審／固定跨模型或三方評分」的通用要求。不能把這類舊通用要求重新包成領域門，讓全部 L1/L2 又排審。原 source 對特定資料口徑、對外發稿、權限、正式操作等具名責任的個別簽核仍保留；分類者須記明其來源與適用範圍。

## 三級與最低證據

| 分級 | 適用 | 驗收及 reviewer |
|---|---|---|
| L1 低風險 | 不改執行行為、操作指令、權限或驗收語意的錯字、純文案、純視覺 | 作者核對、原必要同 head checks；視覺附代表性尺寸畫面。免逐票 Codex 審查。 |
| L2 一般風險 | 影響局部、已知、可驗證及可回復，未命中 L3 的普通功能或測試隔離修復 | 原需求依據或修前重現、修後正反例、相關回歸、原必要同 head checks、回復方式。免逐票 Codex 審查。 |
| L3 高風險 | 命中下列硬觸發器，或存在未排除的重大不確定性 | L2 證據加邊界／失敗情境，由獨立 Codex 只讀審查；規範與控制程式變更另加 Claude 審查，原領域門照原規定。 |

分級看實際語意、影響範圍與失敗後果，不看改幾行。revert 不能消除已洩漏秘密、已刪資料或錯誤發布的後果。補測試不自動 L3；改「什麼才算正確」才是關鍵。已知控制核心路徑採保守 L3 下限，其他領域須由 intake 看 source/diff 判斷，不能只信檔名。

## L3 硬觸發器

- auth、secret、權限、租戶／資源／程序隔離。
- 正式入口、正式環境選擇、部署、發布及具操作效力的手冊指令。
- 持久資料完整性、寫入／刪除／migration 語意、核心計算與決策；普通 fixture 或拋棄式暫存輸出不因此一律 L3。
- claim、owner、名額、重試、交付／審查控制或驗收門。
- 改 oracle／預期值的實質要求、刪斷言、豁免／skip、放寬 threshold；擴大訊號、命令或資源操作範圍。

CI 紅須修復或走原有有界失敗流程；不能靠降級抹除負件、縮減原 checks、借用另一個 head 的綠燈或把 unknown 改成成功。必要 native、手機、送達與正式換版證據各自驗，不以 AI 評語代證。

## 誰分類與如何交付

入列前由 intake 管理角色依原 source 與准寫範圍記等級、理由、分類者、授權與證據；施工 worker 不得改 requiredReviews 或自行降級。交付時核實際 diff 仍在該分類範圍；擴大 scope、出現硬觸發器或無法排除影響即升 L3。控制核心路徑的機械檢查只是保守下限，沒有宣稱能自動理解所有業務風險。

有效分級的 L1/L2 且無原指定審查時，才可明列 `requiredReviews: []`。缺分級、未知版本／等級或資料不完整時保留必要審查並拒絕空集合。免審不免 CI、原依賴及其他原驗收門。

執行者交付 commit、PR、實跑測試、驗收證據與短續做紀錄，最後一行回報 `DONE <PR 網址>`，不得自行合併。符合免審條件才記「依分級免審／待合併」，不得把未審寫成已完成審查或 0 blocker、0 major。

舊 Herdr `pending_review` FSM 的 PR 交付與合併流程已由新流程取代。

## 審查與退修

一般 L3 由未參與實作的 Codex 只讀審查，直接核對 source、diff 與原測試依據。同模型的獨立上下文可作一般獨立審查，不得當成跨模型簽字。原領域要求不同模型、Claude、雙簽或特定責任者時，仍須照原規定。

本規範及控制程式變更本身為 L3，除 Codex 只讀審查外，另須 Claude 審查。Pi 共同制定或提供建議不算正式簽核。

舊 Claude paused／autoResume 與 Qwen／native Codex backend 的審查安排已由新流程取代；本次不變更任何 backend 設定。

審查只對同一個 head SHA 有效，head 變更須重審。退修時核對新 head 的修正與受影響範圍；審查者不得簽核自己的修改。審查身分與作者獨立性須有具名收據，不能以任意 role 字串當作證明。

- 第 2 輪後仍有 blocker，停止並交本人決定。
- 第 2 輪後沒有 blocker、只剩 major，退修後自動進第 3 輪，不用再問本人。
- 第 3 輪後仍有 blocker 或 major，停止並交本人決定；不換 reviewer 重問或重置輪次。原有界重試及爭議處理仍適用。

交本人決定只限第 2 輪後仍有 blocker，或第 3 輪後仍有 blocker 或 major。Claude 等必要審查門尚未通過時，仍不得合併，須等審查門通過，不因等待而交本人。

L2 每累積五張交付，由管理者抽一張作非阻塞抽查；沒有可用 reviewer 就記待抽查，不影響合格 L2 合併，也不為此啟動常駐模型。發現事故關聯或未排除的風險，針對受影響範圍補救或升級，不追溯要求全部 L2 排審。

## PR 合併

只有助理獲授權依下列流程合併。有效 L1/L2 免逐票 Codex 審查，同 head 的 CI 全綠且原驗收門通過後由助理合併。L3 另須同 head 的 Codex 審查達 0 blocker、0 major，且通過 Claude（若適用）及其他原指定審查門。

1. 助理先執行 `gh pr update-branch <N>`。更新失敗（例如衝突、權限不足）就停止，不合併。
2. 只採用該 head SHA 的完整 CI、必要證據及適用的審查結果。head 一旦變更，重跑完整 CI，並重做該級必要審查；L1/L2 仍免逐票 Codex 審查。
3. 合併前立刻重新 fetch，確認最新 base 分支（多數 repo 是 `origin/main`）是該 PR head SHA 的祖先，且同一 head 的 CI 全綠、適用審查與原驗收門均通過。若該 repo 的 CI 已有 up-to-date 檢查，同一 head 的這項檢查也必須為綠。不得跳過任何已有但缺少結果或未通過的檢查。
4. 上述條件都通過才執行 `gh pr merge <N> --squash --match-head-commit <sha>`；否則不合併，先執行 `gh pr update-branch <N>`，更新成功後再驗證。

伺服器端沒有分支保護，從確認到合併之間，base 分支仍可能前進。

合併授權不含部署、force push、關閉驗收門或擴大 scope；原部署門仍須保留。

## 舊票遷移

先核原 source、精確 head／diff、原要求來源、原負件及領域門。同 head 已有未解 changes_requested，不得以降級、免審或換 reviewer 消除阻擋；沿原票修復、換新 head 並實測後才可重新分類。僅通用預設 reviewer 且符合 L1/L2，才可由非施工者提出解除；特別指定／領域門保留，缺件仍待審。不能由工單標題猜測，也不能把「全都填 claude」當成全部可免。

僅仍由舊工單控制程式管理的舊票沿用 `classify-review ID FILE` 固定交易，比對 `expectedHeadSha` 與 `expectedRequiredReviews`，保留舊新值／分類者／authority／evidence／時間的 `reviewPolicyHistory`；原 source、delivery、tests、reviews、attempt、retries 與 metrics 不變。不得直接改 SQLite、重開票重置額度或一鍵清空。原 strict native 負件仍阻擋原任務恢復。分類建議清單不等於已套用。

## 判例

| 變更 | 分級 |
|---|---|
| 錯字、純手機 CSS | L1；操作指令或互動／重要控制受影響時重新分級。 |
| 問答輪詢 stale 修復 | L2；涉及跨使用者隔離、ownership、重複副作用則 L3。 |
| fixture 誤用真主機狀態 | L2 僅限修隔離且 oracle／防護不變；掩蓋真問題或改主機選擇則 L3。 |
| 停止程序整組訊號 | L3；須驗 ownership、PID reuse、子程序與無關任務不受影響。 |
| 改防護讓原檢查可跑 | L3；須驗真正禁止情境仍拒絕、允許範圍未擴張。 |

CI 返工補充：原免審票返工或 diff 超出原分類範圍時，先按 L3 管理，保留原審查下限，等待新 head 重新分類；不得據此擴大授權 scope。新 head checks 完整通過後，管理者才可核對當前 diff 與證據，將符合條件的票重新分類為 L1/L2；不得刪除原指定審查，仍命中 L3 就按 L3 審查。

仍由舊工單控制程式管理的舊票，保留 CI 返工暫加 Claude 與 `owner_reclassification` 交易；暫加的 Claude 不成為領域永久下限，原明示 `mandatoryReviews` 不得刪除。
