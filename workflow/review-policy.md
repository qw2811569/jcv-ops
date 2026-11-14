# 工單審查風險分級

版本：JCV-REVIEW-20261104-v1。依本人 2026-11-04「跟 Pi 制定分級，Claude 回來前後都照規範，不是每個都互審」制定；Pi 共同制定收據見本票 receipts/pi-policy-design.json。這是長期規範，Claude 恢復後不回到全部互審。

## 規範優先順序

本人本輪分級取代各 repo 對一般程式修改「每票互審／固定跨模型或三方評分」的通用要求。不能把這類舊通用要求重新包成領域門，讓全部 L1/L2 又排審。原 source 對特定資料口徑、對外發稿、權限、正式操作等具名責任的個別簽核仍保留；分類者須記明其來源與適用範圍。

## 三級與最低證據

| 分級 | 適用 | 驗收及 reviewer |
|---|---|---|
| L1 低風險 | 不改執行行為、操作指令、權限或驗收語意的錯字、純文案、純視覺 | 作者核對、原必要同 head checks；視覺附代表性尺寸畫面。免額外 AI review。 |
| L2 一般風險 | 影響局部、已知、可驗證及可回復，未命中 L3 的普通功能或測試隔離修復 | 原需求依據或修前重現、修後正反例、相關回歸、原必要同 head checks、回復方式。免逐票 AI review。 |
| L3 高風險 | 命中下列硬觸發器，或存在未排除的重大不確定性 | L2 證據加邊界／失敗情境，以及一位合格獨立 reviewer；原領域門另照原規定。 |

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

有效新分級的 L1/L2 才可明列 requiredReviews: []。缺分級、未知版本／等級或資料不完整時保留必要審查並拒絕空集合。L3 至少一位 reviewer，原領域明列的 reviewer 是下限。CI/checks、人工 merge／部署及原依賴不因免審取消。

L1/L2 交付仍用既有 pending_review FSM，頁面說「依分級免 AI 複審／待合併」；沒有 reviewer 不寫成「已完成審查」。這個狀態不自動合併、不占施工名額。

## Reviewer 與 Claude 前後

一般 L3 由一位未參與該票實作的合格 reviewer 直接讀 source、diff、原測試依據；同模型的獨立上下文可作一般獨立 code review，但不得標成跨模型簽字。原領域明列不同模型、Claude、雙簽或特定責任者時照原門，不能用一般 review 抵掉。

Claude paused 且 autoResume=false 時，日期到期也不喚醒或接收新的核准；只有明確恢復 availability 後才照原門執行。L1/L2 在暫停前後均免逐票 reviewer，Claude 回來不補全量互審。Qwen 與 native Codex backend 狀態不因本規範變動。

一位 reviewer 足夠，不再找人審 reviewer。reviewer 若下場改碼，其修改不能自己簽核。退修只核新 head 修正與受影響範圍；保留原有界重試，爭議交原 owner 裁示，不無限換 AI 重問。審查身分／作者獨立性須有具名收據，本版 helper 不把任意 role 字串當身分證明。

L2 每累積五張交付，由管理者抽一張作非阻塞抽查；沒有可用 reviewer 就記待抽查，不阻塞其他合格 L2、不為此啟常駐模型。事故關聯或未排除風險即針對該範圍補救／升級，不追溯讓全部 L2 排隊。此為管理規範，本版沒有新增抽查排程器。

## 舊票遷移

先核原 source、精確 head／diff、原要求來源、原負件及領域門。同 head 已有未解 changes_requested，不得以降級、免審或換 reviewer 消除阻擋；沿原票修復、換新 head 並實測後才可重新分類。僅通用預設 reviewer 且符合 L1/L2，才可由非施工者提出解除；特別指定／領域門保留，缺件仍待審。不能由工單標題猜測，也不能把「全都填 claude」當成全部可免。

沿 classify-review ID FILE 固定交易，比對 expectedHeadSha 與 expectedRequiredReviews，保留舊新值／分類者／authority／evidence／時間的 reviewPolicyHistory；原 source、delivery、tests、reviews、attempt、retries 與 metrics 不變。不得直接改 SQLite、重開票重置額度或一鍵清空。原 strict native 負件仍阻擋原任務恢復。分類建議清單不等於已套用。

本次規範及控制程式變更本身為 L3，仍保留原 Claude 審查；Pi 共同制定／source advisory 不冒該正式簽核。

## 判例

| 變更 | 分級 |
|---|---|
| 錯字、純手機 CSS | L1；操作指令或互動／重要控制受影響時重新分級。 |
| 問答輪詢 stale 修復 | L2；涉及跨使用者隔離、ownership、重複副作用則 L3。 |
| fixture 誤用真主機狀態 | L2 僅限修隔離且 oracle／防護不變；掩蓋真問題或改主機選擇則 L3。 |
| 停止程序整組訊號 | L3；須驗 ownership、PID reuse、子程序與無關任務不受影響。 |
| 改防護讓原檢查可跑 | L3；須驗真正禁止情境仍拒絕、允許範圍未擴張。 |

CI 返工補充：原本免審的票或 scope 擴大時，固定程式先升 L3、保留原 reviewer 下限並暫加 Claude，標記等待新 head 重新分類；這個暫加角色不變成領域永久下限。新 head checks 完整通過後，管理者可核當前 diff/evidence，以 owner_reclassification 交易回到合格 L1/L2，無須另開互審；不得刪原明示 mandatoryReviews。
