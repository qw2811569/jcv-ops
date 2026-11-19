# OPS-26 正式機唯讀探針

Assistant 可用既有正式機入口查 18:30 完整版的 1589 停更原因。本人不用操作。正式原件與摘要依 OPS-11 規則只給 P4，保留在私有終端與工作樹的 `.tmp/` 收據，不貼到 proof、Git 或其他空間。

## Assistant 外層代跑

在開發機上從含本變更的 `jcv-ops` 工作樹根目錄執行。先代跑共用環境檢查，預期 JSON 的 `status` 為 `PASS`，且 revision 和 SHA 都與操作入口釘住的版本相符。

```sh
python3 /home/chenkuichen/.config/jcv-development/shared-context.py check
```

用私有終端在台北時間每小時 :14–:26 或 :44–:56 開始，例如 18:44。入口會再檢查共用環境、避開 watchdog 和自然 publisher（含前後十分鐘）並確認兩個服務閒置。預設取 2026-11-19 的 18:30 自然完整版，股票代號預設 1589。要查 11/20 的同場次，可在命令尾加 `--date 2026-11-20`。要改查股票，可加 `--stock-code` 和四位數代號。

```sh
python3 -B imap-carry/outer-operate.py probe-universe-removal --control-manifest imap-carry/ops26-control.manifest --expected-control-sha fab14a13e45396cfd466b32b0f6fb43d55f803d6680de90d3b6a68afebebf890
```

- 成功時 exit 0。末行 JSON 的 `status` 是 `REMOTE_RESULT_RECORDED`，`nativeStatus` 是 `READONLY_UNIVERSE_REMOVAL_RECORDED`。末行的 `directory` 內有 0600 的 `probe.json`，逐位元組保留 P4 探針的原生 JSON。前一行列出場次交易日、基準交易日及原列、兩市場有無該股票，以及 TWSE 下市表每份候選的原列和逐列比對結果。
- 時段不符或 publisher、watchdog 仍忙時，exit 75，末行的 `status` 或 `nativeStatus` 是 `WAIT_WINDOW`。等下一個可用時段。
- 其他失敗會以 exit 2 停止。若找不到完整場次、同一時段出現多個完整版或收據對不起來，保留停點與收據，確認原因後再試。探針的 `unknown` 會原樣保留，例如歷史場次的基準可能已經無法從目前的 `site/status.json` 辨識。不要用最新資料推回指定場次。

入口使用固定 SSH、既有 `sudo -n /usr/bin/python3` 和正式 VM metadata 身分核對。由 `git -C /home/chenkuichen/app/jcv-courses archive` 從 `968123e648c455639fadaecc30a411d4dbf00726` 取探針、`industry-map/lib` 和 `industry-map/pipeline`，在開發端及正式端比對相同的 SHA256。正式端只把封包解到本次的 0700 暫存目錄，使用既有 Node runtime 讀取 `/var/lib/jcv-imap`，結束時移除本次目錄。Node 只取得暫存程式與資料根的讀取權限。

## 離線驗證

```sh
python3 -B scripts/check.py
python3 -B imap-carry/test_universe_removal.py --pinned-p4
```

第二條用真 P4 封包讀合成資料。測試包含日期與 scope 選取、排程擋下、封包 SHA 不符即停、原生 JSON 收據完整性，以及資料檔內容、權限與修改時間比對。代跑命令也可加 `--dry-run`，預期 `PREPARED_NOT_DISPATCHED`，只核開發端封包。
