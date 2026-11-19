# OPS-26 正式機唯讀探針

Assistant 可用既有正式機入口查 18:30 完整版的 1589 停更原因。本人不用操作。正式原件與摘要依 OPS-11 規則只給 P4，留在私有終端與本機私有收據目錄。

## Assistant 外層代跑

在開發機上從含本變更的 `jcv-ops` 工作樹根目錄執行。先代跑共用環境檢查，預期 JSON 的 `status` 為 `PASS`，且 revision 和 SHA 都與操作入口釘住的版本相符。

```sh
python3 /home/chenkuichen/.config/jcv-development/shared-context.py check
```

用私有終端在台北時間每小時 :14–:26 或 :44–:56 開始，例如 18:44。入口會再檢查共用環境、避開 watchdog 和自然 publisher（含前後十分鐘）並確認兩個服務閒置。以下查 11/19 的 18:30 自然完整版和 1589，基準版號由入口自動查證。要查其他場次或股票，改 `--date` 或 `--stock-code` 的值。

```sh
python3 -B imap-carry/outer-operate-ops26.py probe-universe-removal \
  --date 2026-11-19 --stock-code 1589 \
  --control-manifest imap-carry/ops26-control.manifest \
  --expected-control-sha a0d7d71d99fc6e368d8ecc03a139e10bdd1fd201fc379c4e481dc1dac12eceb7
```

- 收到合窗結果時 exit 0。末行 JSON 的 `status` 是 `REMOTE_RESULT_RECORDED`，`nativeStatus` 是 `READONLY_UNIVERSE_REMOVAL_RECORDED`。末行的 `directory` 內有 0600 的 `probe.json`，逐位元組保留 P4 探針的原生 JSON。前一行摘要列出基準版號、交易日、原列與 `baseline.rowCodePoints`。後者用十六進位列出 `name` 和 `officialName` 的每個字元。基準或原列讀不到時，對應欄位會是 `unknown`。已驗證的基準沒有該股票時，`row` 是 `null`。
- 時段不符、publisher 或 watchdog 仍忙時，exit 75，末行的 `status` 或 `nativeStatus` 是 `WAIT_WINDOW`。正式端已回傳成功但外層收到時超出該次安全窗，也會 exit 75，末行的 `status` 是 `WAIT_WINDOW`，`reasonCode` 是 `remote_response_outside_window`，原生收據與 `probe.json` 照存。收到後處理跨窗的原因是 `local_recording_outside_window`，最後一份收據寫完時跨窗則是 `transport_recording_outside_window`。等下一個可用時段。
- 其他失敗會以 exit 2 停止。若找不到完整場次、同一時段出現多個完整版或收據對不起來，保留停點與收據，確認原因後再試。

OPS-26 有自己的入口，因為 OPS-25 封存的讀回與回退命令綁定了共用 `outer-operate.py` 的原始 SHA。新入口沿用既有固定 SSH、`sudo -n /usr/bin/python3` 和正式 VM metadata 身分核對。由 `git -C /home/chenkuichen/app/jcv-courses archive` 從 `968123e648c455639fadaecc30a411d4dbf00726` 取探針、`industry-map/lib` 和 `industry-map/pipeline`，在開發端及正式端比對相同的 SHA256。正式端只把封包解到本次的 0700 暫存目錄，使用既有 Node runtime 讀取 `/var/lib/jcv-imap`，結束時移除本次目錄。Node 只取得暫存程式與資料根的讀取權限。

已經從正式收據確認版號時，在同一命令加上 `--baseline-release-id` 和該版號。入口以 P4 探針第四個參數原樣傳遞，`baselineBinding.source` 會記為 `operator-selected`。手選版號由操作方確認適用場次，可與自動模式互查。

自動模式在正式機唯讀查 `/srv/jcv-imap/site/current`。它是指向當前版號的檔案捷徑，發布或回退時會替換這個捷徑。這個捷徑和指向實體站台的 `/var/lib/jcv-imap/site` 都須早於指定場次開跑，且讀取前後保持原樣。較晚的指標或缺件會讓基準留為 `unknown`。例如場次結束後曾回退，再讀到的版號就只能證明回退後的狀態。

入口也會核對實體站台同場 `status.json` 和歷史同場讀回，作為已證明版號的佐證。預設從 `~/.local/share/jcv-imap-candidates-20261116/ops26-baseline-readbacks/<日期>/` 取歷史證據，也可用 `--baseline-readback <原件目錄>` 指向同場原件。入口會核對 OPS-25 原件的控制清單、stdout SHA、正式身分及唯讀狀態。正式端再核對同一場的 attempt ID、finish 路徑及 SHA，讀回時間須介於該場結束與下一場開始之間。

11/19 的原始讀回目錄已移除。已從 OPS-25 Proof v3 還原 18:44 的摘要原文到上述持久目錄的 `2026-11-19/ops25-proof-excerpt.json`。檔案權限為 0400，還原後 SHA-256 對上原鎖定值。缺同場原件時，以這份摘要核對。

## 離線驗證

```sh
python3 -B scripts/check.py
python3 -B imap-carry/test_universe_removal.py --pinned-p4
```

第二條用真 P4 封包讀合成資料。測試包含日期與 scope 選取、正式站台的符號連結配置、後一場覆寫站台狀態後的同場讀回、排程擋下、封包 SHA 不符即停，以及原生 JSON 與資料檔完整性。代跑命令也可加 `--dry-run`，預期 `PREPARED_NOT_DISPATCHED`。這只驗開發端封包及選擇提供的讀回原件，正式端的 attempt 與 SHA 綁定等正式代跑時才會核。
