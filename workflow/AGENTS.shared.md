## 共用 Herdr 任務規則

規則版本：JCV-HERDR-20261111-v1。載入驗證碼：HERDR-20261111。
本段由 P2 `workflow/AGENTS.shared.md` 產生，勿在各 repo 手改。

- Herdr 是唯一互動派工入口；指揮中心只留 Telegram 手機下單。停止 `jcv-work-order take`，同一來源不重複派工。
- 沿用既有 issue／施工清單與授權範圍。任務附目標、必要背景、程式位置、驗收、依賴及短續做紀錄；只存結論與證據位置，不複製聊天歷史、不另行重企畫產品。
- 一個開發 AI 同時一張任務，在該票獨立分支／worktree 施工；不得回退他人修改或擴大寫入範圍。跨 repo 配合用對方 folder 的 Herdr 任務，或 `herdr-task tell-assistant` 給對方 space。
- 審查依 `~/.config/jcv-workflow/installation.json` 的 sourceRoot 下 `workflow/review-policy.md`（JCV-REVIEW-20261104-v1）分級：有效 L1/L2 在原必要同 head checks／證據完整時免逐票 AI review；L3 保留一次合格獨立 review。未知或影響不明從嚴，施工者不得自行降級；原指定 Claude／跨模型／領域門保留，同模型獨立 review 不算跨模型簽字。
- 交付需 commit、PR、實跑測試、proof 及短續做紀錄，以 `herdr-task ready` 交本人驗收。審查只對相同 head SHA 有效，修訂後重驗；免審不免 CI／native／原負件及人工合併部署。
- 不自行合併、部署、force push、關閉原驗收門或擴大 scope。缺依賴一次列明，沿用已授權範圍，不反覆要求同一批准。
