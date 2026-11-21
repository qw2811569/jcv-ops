# OPS-35 測試與 CI 共用 project 停計費後的共用頁更新

開發機的共用環境頁已從 revision 139 升到 142。`jcv-code-dev-20261005` 已停計費，開發機與正式機的 project 仍由原帳單計費。本人目前不用操作。日後若要再使用測試或 CI project，須先重綁付款。依本人保留提醒，兩顆磁碟約 30 天後可能被 Google 刪除，實際期限與磁碟現況尚未證實。

## GCP 本輪讀回

本人在 2026-11-21 核准解除帳單。Assistant 17:58 讀回 `billingEnabled=false`、`billingAccountName` 為空。該次變更的 `SHA256SUMS` 六份原件皆通過核對。OPS-35 在台北時間 18:04 與 18:07 另跑固定的唯讀收集器，以下是 Joyce 帳號讀回的四個 `ACTIVE` project。

| Project | 計費 | VM 清單 |
| --- | --- | --- |
| `jcv-code-dev-20261005` | `false`，帳單欄空白 | 清單回 `[]`。逐台查 `jcv-staging`、`jcv-ci-1` 均因停計費被拒。 |
| `serious-courage-498515-g0` | `true`，原帳單 `01701D-7478B9-04DD61` | `jcv-code-dev` `RUNNING`，instance ID 與先前相同。 |
| `jcv-dev-joyce-20260605` | `true`，原帳單 `01A029-27C58D-AC44BC` | `jcv-dev` `RUNNING`，instance ID 與先前相同。 |
| `cctech-support.com:api-project-244678950730` | `false`，帳單欄空白 | Compute API 未啟用，VM 清單與索引均未取得。現役 renderer 將未知索引值顯示為 `None`。 |

測試／CI 的磁碟清單回 `[]` 並帶 CLI 警告。VM 表的 `TERMINATED`、停機時間和 IP 標為停計費前快照。是否仍有 VM 或磁碟、能否在重綁後恢復，均未查實。`bold-camera-506109-b3`、`proven-verve-511404-g0` 的既有帳號憑證不可用，收據保留失敗，舊數字未納入本輪四個 project。保留帳單的全量關聯清單也未取得，管理帳號憑證不可用，Joyce 帳號缺權限。共用頁只移除原本追蹤、且已證實解除的 project 關聯。

## 共用頁更新與檢查

沿用 [OPS-15 的更新入口](2026-11-15-ci-staging-terminated.md)，使用既有產生器的 `refresh`、`refresh-ci`、`refresh-layout`。產生器、歷史驗收時間、原 VM 規格及開發／正式的 VM 記錄維持原樣。OPS-35 沒有啟停 VM、修改帳單或 IAM，也沒有操作 VM 磁碟、IP 或服務。

同一支頁面核對程式對照四筆 GCP 計費讀回。修前的 revision 139 只有測試／CI project 不符，exit 1。新版四筆都相符，exit 0。隔離候選依序通過三步更新與 `check`，其收據絕對路徑與現役不同，因此 state 檔案指紋也不同。

worker 沙箱的現役 `check` 因 `.shared-context.lock` 唯讀而 exit 3。Assistant 外層先跑現役 `check`，取得 revision 139 PASS，再用固定入口核對來源 SHA256、加鎖重做穩定路徑候選。現役套用時逐步比對候選結果。`refresh-profile.py` 的核對值為 `a01cd7cdb28d413deaf8c58b5c3bb943c64e07db8048d580796ca65f419e961f`。以下命令是本次執行紀錄。入口固定在 revision 139，現役已升版後會拒絕重播。

```sh
python3 -B .tmp/ops35/refresh-profile.py apply 7226f7c5753ab4b75d09141751bb83568ef0c0a1ffead0fefcff3f7a3bd965e6 aaaf4cbfc2e318ced21b067d05b6a7d358be2e404469ca807be716073a796133
```

`refresh`、`refresh-ci`、`refresh-layout` 分別通過 revision 140、141、142。開發端解鎖後另跑原生 `check`，exit 0，revision 142，state SHA256 `90b6dbb7da973286e70458abff5dbf9151e6fac50393e7fceec8c12b4a10dcb5`。

現役收據位於 `~/.config/jcv-development/evidence/ops35-ci-project-20261121-7226f7c5753a/`。`collection-native.json` 與 `focused-native.json` 的 SHA256 為上列固定命令的兩個引數。原件及執行輸出留在穩定收據目錄或工作樹 `.tmp/ops35/`，Git 只記此交接文件。

`python3 -B scripts/check.py` 在 worker 沙箱的 Node 測試子程序失敗。外層重跑 exit 0，末行為 `jcv-ops checks PASS`。`shellcheck` 因未安裝由既有測試跳過。

## 正式機自然同步

台北時間 18:11:16，開發端 `jcv-shared-context-autosync.timer` 讀回為 `active`，觸發既有同步。18:11:42 autosync attempt 858 回報 `PASS`，正式機身分為 `jcv-dev`／`jcv-dev-joyce-20260605`。正式端原生 `cliCheck` 的 revision 142 與 state SHA256 `90b6dbb7da973286e70458abff5dbf9151e6fac50393e7fceec8c12b4a10dcb5` 和開發端相同，協調檔也記下兩端一致與告警解除。核對使用既有同步收據，未另起同步、登入正式機或操作其服務。

同步收據快照位於 `.tmp/ops35/autosync-status-142.json`，SHA256 `732189d2ef5d06cf58f91972c4eda6ef708b5c391e2b722c591ac777d14f07b1`。證據範圍為共用頁同步、project 計費與上述 VM 查詢。本輪未驗收 CI 工作、其他服務或磁碟保留期限。
