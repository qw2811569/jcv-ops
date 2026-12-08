# DEPRECATED（已退役）— `tools/dev-boot.py`

> **狀態**：`tools/dev-boot.py` 已於 2026-12-08（W2-1）標記退役。預設執行會直接拒絕並回傳 exit `2`。

## 退役原因

- `tools/dev-boot.py` 綁定已停機的 Linux GCP VM（讀取 `/proc`、`systemctl --user`、`metadata.google.internal` 與 `/home/chenkuichen`），僅適用於歷史 `APP-26` 雲端開發機復原。
- 正式主機已轉移至 mac-mini（`/Volumes/JCV-Projects/runtime/`）；mac-mini 巡檢與 SSD 掛載請使用 [`macmini/prod-watch/`](../macmini/prod-watch/) 與 [`macmini/mount/`](../macmini/mount/)。
- 同目錄的 `tools/dev-cache-clean.py` 列於 `docs/source-files.tsv` 維持原件不變。
