## 共用 Herdr 任務規則

規則版本：JCV-HERDR-20261127-v2。載入驗證碼：HERDR-20261127。
本段由 P2 `workflow/AGENTS.shared.md` 產生，勿在各 repo 手改。

- 各 repo 由 `asst-<repo>`（Pi 套 Claude）派工，執行者用 Pi 套 Codex 施工，Codex 只讀審查。同一來源不重複派工。
- 沿用既有 issue／施工清單與授權範圍。任務附目標、必要背景、程式位置、驗收、依賴及短續做紀錄；只存結論與證據位置，不複製聊天歷史、不另行重企畫產品。
- 一個執行者同時一張任務，在該票獨立分支／worktree 施工；不得回退他人修改或擴大寫入範圍。跨 repo 配合交由對方的 `asst-<repo>` 另行派工。
- 審查依 `~/.config/jcv-workflow/installation.json` 的 sourceRoot 下 `workflow/review-policy.md`（JCV-REVIEW-20261104-v1）分級：有效 L1/L2 在原必要同 head checks／證據完整時免逐票 AI review；L3 保留一次合格獨立 review。未知或影響不明從嚴，施工者不得自行降級；原指定 Claude／跨模型／領域門保留，同模型獨立 review 不算跨模型簽字。
- 執行者交付需 commit、PR、實跑測試、proof 及短續做紀錄，最後一行回報 `DONE <PR 網址>`，不自行合併。審查只對相同 head SHA 有效，修訂後重驗；免審不免 CI／native／原負件及其他原驗收門。
- 本人授權助理依流程自動合併：先跑 `gh pr update-branch <N>`；若更新失敗（如衝突、權限不足），或無法確認 PR 的 head 已包含最新 `main`，就停止，不合併。確認追上 `main` 後，只採用同一個 head SHA 的 CI 與審查結果；若 head 變更，重跑完整 CI 並重審。合併前再確認該 head 仍包含最新 `main`，且 CI 全綠、審查 0 blocker、0 major 並通過原驗收門，才跑 `gh pr merge <N> --squash --match-head-commit <sha>`。最多兩輪審查；第 2 輪仍有 blocker 或 major 就停止，交本人決定。不得自行部署、force push、關閉原驗收門或擴大 scope。缺依賴一次列明，沿用已授權範圍，不反覆要求同一批准。
