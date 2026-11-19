# OPS-26 正式機唯讀探針

Assistant 可用既有正式機入口查 18:30 完整版的 1589 停更原因。本人不用操作。正式原件與摘要依 OPS-11 規則只給 P4，保留在私有終端與工作樹的 `.tmp/` 收據，不貼到 proof、Git 或其他空間。

## Assistant 外層代跑

在開發機上從含本變更的 `jcv-ops` 工作樹根目錄執行。先代跑共用環境檢查，預期 JSON 的 `status` 為 `PASS`，且 revision 和 SHA 都與操作入口釘住的版本相符。

```sh
python3 /home/chenkuichen/.config/jcv-development/shared-context.py check
```

用私有終端在台北時間每小時 :14–:26 或 :44–:56 開始，例如 18:44。入口會再檢查共用環境、避開 watchdog 和自然 publisher（含前後十分鐘）並確認兩個服務閒置。預設取 2026-11-19 的 18:30 自然完整版，股票代號預設 1589。要查 11/20 的同場次，可在命令尾加 `--date 2026-11-20`。要改查股票，可加 `--stock-code` 和四位數代號。

```sh
python3 -B imap-carry/outer-operate-ops26.py probe-universe-removal --control-manifest imap-carry/ops26-control.manifest --expected-control-sha 3942871a7f76b93273111bc043ef69bdd1d0d1f7950850d6d3188d64bf189ecc
```

- 成功時 exit 0。末行 JSON 的 `status` 是 `REMOTE_RESULT_RECORDED`，`nativeStatus` 是 `READONLY_UNIVERSE_REMOVAL_RECORDED`。末行的 `directory` 內有 0600 的 `probe.json`，逐位元組保留 P4 探針的原生 JSON。前一行列出場次交易日、基準交易日及原列、兩市場有無該股票，以及 TWSE 下市表每份候選的原列和逐列比對結果。
- 時段不符或 publisher、watchdog 仍忙時，exit 75，末行的 `status` 或 `nativeStatus` 是 `WAIT_WINDOW`。等下一個可用時段。
- 其他失敗會以 exit 2 停止。若找不到完整場次、同一時段出現多個完整版或收據對不起來，保留停點與收據，確認原因後再試。

OPS-26 有自己的入口，因為 OPS-25 封存的讀回與回退命令綁定了共用 `outer-operate.py` 的原始 SHA。新入口沿用既有固定 SSH、`sudo -n /usr/bin/python3` 和正式 VM metadata 身分核對。由 `git -C /home/chenkuichen/app/jcv-courses archive` 從 `968123e648c455639fadaecc30a411d4dbf00726` 取探針、`industry-map/lib` 和 `industry-map/pipeline`，在開發端及正式端比對相同的 SHA256。正式端只把封包解到本次的 0700 暫存目錄，使用既有 Node runtime 讀取 `/var/lib/jcv-imap`，結束時移除本次目錄。Node 只取得暫存程式與資料根的讀取權限。

正式的 `/var/lib/jcv-imap/site` 指向 `/srv/jcv-imap/site`。P4 探針會拒讀這條符號連結，所以 OPS 先讀實體站台的 `status.json`。時間與停止原因都對到指定場次時，才把基準版號交給探針驗證，並在私有收據保存這份狀態的 SHA。

若後續場次已改寫狀態，入口可用歷史同場讀回。預設查本工作樹的 `.tmp/ops26-baseline-readbacks/<日期>/`，也可加 `--baseline-readback <原件目錄>`。目錄若有 OPS-25 的 `transport.json` 和 `stdout.txt`，入口會核 control manifest、stdout SHA、正式身分與唯讀狀態。11/19 的原件可查 OPS-25 18:44 讀回 `20261119T104421Z-dbc22c0a`。

本票已在 `.tmp/ops26-baseline-readbacks/2026-11-19/ops25-proof-excerpt.json` 保存 OPS-25 Proof v3 的 18:44 摘要原文。摘要有完整場次 ID、finish SHA 和當時的站台基準。這份特定摘要由程式鎖定 SHA，只在原件未提供時使用。若換工作樹，請保留原文與檔名並放入相同的私有目錄，或以 `--baseline-readback` 指向現有目錄。正式端會拿備妥的證據核對 attempt ID、finish 路徑與 SHA，並確認讀回在該場結束後、下一場開始前。證據對到同場才會採用。如果當場狀態已覆寫，原件和這份摘要也都缺，基準會保留 `unknown`。

## 離線驗證

```sh
python3 -B scripts/check.py
python3 -B imap-carry/test_universe_removal.py --pinned-p4
```

第二條用真 P4 封包讀合成資料。測試包含日期與 scope 選取、正式站台的符號連結配置、後一場覆寫站台狀態後的同場讀回、排程擋下、封包 SHA 不符即停，以及原生 JSON 與資料檔完整性。代跑命令也可加 `--dry-run`，預期 `PREPARED_NOT_DISPATCHED`。這只驗開發端封包及選擇提供的讀回原件，正式端的 attempt 與 SHA 綁定等正式代跑時才會核。
