# DEPRECATED（已退役）— `ci-control/`

> **狀態**：已退役（2026-12-08，W2-1）。請勿再於任何主機執行或部署本目錄內的程式。

## 退役原因

- 舊 GCP CI 專案（`jcv-code-dev-20261005`）已於 2026-11-21 解除帳單，對應 GCP VM（`jcv-dev`、`jcv-code-dev`）亦已停機。
- 自架 runner 控制與按需喚醒機制已停止使用；現役 CI 說明請見 [`macbook-ci/README.md`](../macbook-ci/README.md)。

## 為何保留原檔案

- 本目錄內既有的 `.py`、`.sh`、`.md` 原始檔依 [`docs/source-files.tsv`](../docs/source-files.tsv) 維持逐位元組不變（供歷史 SHA-256 追溯與 `scripts/check.py` 離線單元測試執行）。
- 嚴禁執行 `wake.py`、`guest-control.py`、`p4-wake.py`、`register-runner.sh` 或部署到任何新主機。
