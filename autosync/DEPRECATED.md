# DEPRECATED（已退役）— `autosync/`

> **狀態**：已退役（2026-12-08，W2-1）。請勿再於任何主機執行或部署本目錄內的程式。

## 退役原因

- 本目錄為舊 Linux GCP VM 架構時期的 `shared-context` 自動同步工具（目標主機 `jcv-dev`、`jcv-code-dev`、`34.80.207.76` 已停機，且內含硬編碼的 `/home/chenkuichen`、GCP metadata 與舊開發機路徑）。
- 所有正式服務已收斂至 **mac-mini**（`/Volumes/JCV-Projects/runtime/`）；現役 mac-mini 維運工具位於 [`macmini/`](../macmini/)。

## 為何保留原檔案

- 本目錄內既有的 `.py`、`.mjs`、`.md` 原始檔依 [`docs/source-files.tsv`](../docs/source-files.tsv) 維持逐位元組不變（供歷史 SHA-256 追溯與 `scripts/check.py` 離線單元測試執行）。
- 嚴禁執行 `sync.py`、`remote-apply.py`、`operator.mjs` 或將其掛入任何排程／開機流程。
