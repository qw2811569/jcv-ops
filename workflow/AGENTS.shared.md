## 共用 Herdr 任務規則

規則版本：JCV-HERDR-20261127-v2。載入驗證碼：HERDR-20261127。
本段由 P2 `workflow/AGENTS.shared.md` 產生，勿在各 repo 手改。

- 各 repo 由 `asst-<repo>`（Pi 套 Claude）派工，執行者用 Pi 套 Codex 施工，Codex 只讀審查。同一來源不重複派工。
- 沿用既有 issue／施工清單與授權範圍。任務附目標、必要背景、程式位置、驗收、依賴及短續做紀錄；只存結論與證據位置，不複製聊天歷史、不另行重企畫產品。
- 一個執行者同時一張任務，在該票獨立分支／worktree 施工；不得回退他人修改或擴大寫入範圍。跨 repo 配合交由對方的 `asst-<repo>` 另行派工。
- 審查依 `~/.config/jcv-workflow/installation.json` 的 sourceRoot 下 `workflow/review-policy.md`（JCV-REVIEW-20261104-v1）分級：有效 L1/L2 在原必要同 head checks／證據完整時免逐票 AI review；L3 保留一次合格獨立 review。未知或影響不明從嚴，施工者不得自行降級；原指定 Claude／跨模型／領域門保留，同模型獨立 review 不算跨模型簽字。
- 執行者交付需 commit、PR、實跑測試、proof 及短續做紀錄，最後一行回報 `DONE <PR 網址>`，不自行合併。有效 L1/L2 免逐票 Codex 審查；L3 由 Codex 只讀審查，須達 0 blocker、0 major。第 2 輪仍有 blocker 就交本人；若只剩 major（無 blocker），自動進第 3 輪，第 3 輪仍有 blocker 或 major 才交本人。CI 與必要審查只對同一 head SHA 有效；head 變更須重跑完整 CI 並重做必要審查。免審不免 CI／native／原負件或其他原驗收門。
- 本人授權助理在同一 head SHA 的 CI 全綠、通過原驗收門且符合上一條的分級審查要求後自動合併。先跑 `gh pr update-branch <N>`；若更新失敗（如衝突、權限不足），停止、不合併。合併前須立刻重新 fetch 並確認最新 `origin/main` 是該 PR head 的祖先，且同一 head 的 CI up-to-date 檢查為綠，兩項都通過才跑 `gh pr merge <N> --squash --match-head-commit <sha>`；否則先 `gh pr update-branch <N>` 再重新驗證，不得跳過缺少或未通過的檢查。up-to-date 檢查上線前，照 update-branch、確認最新 origin/main 是 head 的祖先、同一 head CI 全綠的流程合併；上線後再加上 up-to-date 檢查必須為綠。已知限制：伺服器端沒有分支保護，從確認到合併之間仍有短暫空窗，`main` 可能前進。不得自行部署、force push、關閉原驗收門或擴大 scope。缺依賴一次列明，沿用已授權範圍，不反覆要求同一批准。
