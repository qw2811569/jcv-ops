# 共用環境資料交付

開發 VM 上四個產品 repo 與研究 worktree 已接到同一份共享資料。實際 Claude Code 完成入口修改與三輪複審，最終 READY；Codex 完成中央資料、全域入口、派工注入與實測。

唯一維護資料為 [/home/chenkuichen/.config/jcv-development/state.json](/home/chenkuichen/.config/jcv-development/state.json)，模型閱讀頁為 [AI_CONTEXT.md](/home/chenkuichen/.config/jcv-development/AI_CONTEXT.md)。規格、project、帳號、repo 路由、AI 分工、驗收界線都從此頁讀取；各 repo 只保留指標與自己的領域規則。

```mermaid
flowchart LR
  S[中央 state.json 與 native 證據] --> V[shared-context.py 驗證及產生]
  V --> C[同一份 AI_CONTEXT.md]
  C --> R[持倉 / Bridge / Podcast / 課程 / 研究 worktree]
  C --> I[Codex / Claude / Pi / Gemini 全域入口]
  C --> B[派工 launcher 注入當前版本]
  B --> W[實際模型輸入；含 Pi 檔案 worker]
```

目前 revision 2，state SHA256 為 `be863d76b3f9a5463a470cfd2ee9ad57e596dd6e21ef38a9d30b24bd6836226a`。雲端 facts 仍是閱讀頁標示時間的 native 驗收快照；進行雲端操作前另查 live metadata／IAM／IP／配額。

- 五個工作區、九個實體／中文入口，逐一 `check`，回報相同 revision 與 SHA。
- 四種真 launcher 將共享內容交給 CLI 替身，核對實際 stdin／prompt；Pi 使用正式檔案工具交付副本，沒有寫原工作樹。這是派工機械驗收。
- 真實 Claude 回答共享版本、三台 VM 的 project／CPU／RAM／磁碟與 Pi 權限，與原始驗收及 `check` 相同；[Claude 最終報告](2026-10-08-shared-context-claude.md) 為跨模型證據。
- 缺頁、舊頁、來源 SHA 漂移、Python optimization、無效 refresh 都拒絕；managed profile 整個移走也不降級。P1／P5 Codex 的 file／inline／stdin 三種輸入皆先驗證再啟動 provider。
- 重派完整舊 brief 會替換共享內容及 launcher cwd；preamble 已改版或封包不完整時拒絕，改用原始 brief。

驗收：`npm test` 為 27 files／167 tests 通過；`npm run test:launchers` 通過（Pi 22 通過、1 個不適用的正式 host 分支跳過；preamble 12、redaction 51、共享環境 13 通過）；P1 `check:claude-md-size` 142 行，通過 200 行上限。來源與已安裝 helper 的 SHA 相同。各入口寫入前的原文均保留備份；P1/P5 備份撞名已恢復並逐檔比對原 SHA。

共同維護由完成環境變更的人負責：將新 native 收據放到共享目錄 `evidence/` 的新檔名，保留原收據，再依 [維護步驟](/home/chenkuichen/.config/jcv-development/README.md) 執行 `refresh`／`check`。repo 路由等人工變更須增加 revision，再 `render`／`check`。helper 與證據已安裝為穩定檔案，不依賴 P2 工作樹 symlink；helper 原始碼仍由 P2 維護。

本輪只落地開發 VM。Mac、測試 VM、正式 VM 的 profile 尚未安裝，未更動其服務。既有對話不會自動重讀舊快照，繼續前需讀中央頁並跑 `check`；新派工已自動注入。Pi MCP 只收到 caller prompt，需要環境 facts 時由 caller 附 `emit` 輸出。CLI 選項直接 passthrough 的舊 Codex wrapper 用法會拒絕，改用 brief／stdin／inline 與既有派工設定；診斷 help/version、identity、remote、model、ephemeral、redaction 保留。

完整版本與驗收收據：[shared-context-20261008-receipt.json](../../migration/shared-context-20261008-receipt.json)。本輪沒有 commit／merge／部署，也沒有修改產品程式、金融或 Podcast 資料、queue、排程、credentials。
