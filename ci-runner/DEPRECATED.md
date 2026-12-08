# DEPRECATED（已退役）— `ci-runner/`

> **狀態**：已退役（2026-12-08，W2-1）。請勿再於任何主機安裝、啟用或執行本目錄的 Linux systemd runner 工具。

## 退役原因

- 目標主機 `jcv-code-dev`（Linux GCP VM）已於 2026-11-25 停機，對應 Linux systemd slice／service 自架 CI runner 架構已退役。
- 現役自架與託管 CI 說明請見 [`macbook-ci/README.md`](../macbook-ci/README.md)。

## 保留說明

- 本目錄保留歷史設計、維運紀錄與離線單元測試（供 `scripts/check.py` 繼續驗證歷史測試案例）；請勿在 mac-mini 或新主機執行 `manage.py`、`drain.py`、`cleanup.py`。
