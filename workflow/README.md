# 共用 Herdr 規則的維護來源

jcv-ops 維護 `AGENTS.shared.md`、`review-policy.md` 與產生工具；P1／P3／P4 的入口仍讀既有共用區塊，review-policy 依 `~/.config/jcv-workflow/installation.json` 的 `sourceRoot` 尋找。

這次從 JAB-5 固定 Git commit 原樣搬入三個檔案，逐檔 SHA-256 與 blob 見 `source-files.tsv`。正文內的 P2 名稱、歷史路徑、Pi 收據 pointer，以及生成區塊的 P2 來源註解都保留原文；它們記錄來源歷史，不表示 P2 仍是維護入口。舊 policy 提到的歷史 receipts 未搬入，不冒稱那些歷史證據在新來源下可讀。

原產生器 `scripts/sync-work-order-rules.mjs` 保持 bytes 相等；本票只使用 `commonRules()`、`hash()`、`renderRules()`。**不執行它的 CLI、`--apply` 或 `installCommand()`**：它們仍有舊派工安裝功能，也會嘗試同步 P2／P5。本票沒有搬入專案設定或舊工單控制程式。

唯讀驗收六份現役入口：

```sh
node scripts/audit-workflow-rules.mjs
node scripts/audit-workflow-rules.mjs --installation /home/chenkuichen/.config/jcv-workflow/installation.json
python3 -B scripts/check.py
```

`AGENTS.shared.md` 原始 bytes 的 SHA 與生成標記的 SHA 不同：原工具對正文做 `trimEnd()`，再算標記 hash。驗收器同時查來源檔 pin、正文、包裝與整份入口 bytes。P3 的 `begin v1` 包裝沒有宣告 hash，工具核算其正文並與固定來源生成結果比對，不假造不存在的 hash 註解；區塊以外文字原樣保留。

先提交本票允許的來源檔案，再 dry-run 匯出與切換：

```sh
python3 scripts/install-workflow-source.py
# 把 dry-run 回報的 beforeSha256 填入下行；開發機外不得套用。
python3 scripts/install-workflow-source.py --apply --expected-config-sha <beforeSha256>
```

工具只從 jcv-ops HEAD 匯出明列檔案至 `~/.config/jcv-workflow/sources/jcv-ops/<commit>/`，不依賴任務工作樹；讀入的來源必須與提交相同。匯出物不可手改；更新必須另提新 commit。既有匯出漂移、入口漂移、非開發主機、設定 SHA 不符、symlink 或還原時後續修改都會拒絕。

套用前先備份 installation；只更新 `sourceRoot` 與對應 `ruleSha256`，保留其他欄位。`switch.json` 留完整前後 SHA、匯出 SHA 與六份入口驗收。復原先 dry-run，再套用：

```sh
python3 scripts/install-workflow-source.py --restore <switch.json>
python3 scripts/install-workflow-source.py --restore <switch.json> --apply
```

完整邊界、來源讀者、切換與清理前提見 [遷移計畫](../docs/herdr-source-migration.md)。舊 P2 worktree 保留；規則搬遷不代表可刪舊 CLI 仍使用的工作樹。
