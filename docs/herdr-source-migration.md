# OPS-13 共用規則來源遷移

## 目標與邊界

依本人 2026-11-14 題 1 選 A，把共用 Herdr 規則、review-policy 與原產生器放進 jcv-ops 維護；規則文字與 P1／P3／P4 入口完全不改。依據為 `/home/chenkuichen/app/.tmp/prompt-audit/final.md` §4 M09、§6、§7 題 1，以及 P1 `docs/decisions/2026-11-13-herdr-workflow.md`。

固定來源為 P2 JAB-5 merge commit `03c75a14dc03e0fe7d7412c2d7e20b9991b65ee4` 的 `workflow/AGENTS.shared.md`、`workflow/review-policy.md`、`scripts/sync-work-order-rules.mjs`。必須逐 byte 相等；不從目前 P2 髒工作樹取件。現用 review-policy 另外與 installation 指向的檔案比對。

不改三個消費 repo、不解封 P2、不刪工作樹、不改服務、不碰正式機或憑證。此為 L3，由 Herdr 啟動 Claude 唯讀跨模型複審；最多兩輪，major 以上必修。外層設定 ready 後自動合併，本 worker 不自行 merge。

## 已查明的 producer／consumer

- 原 `commonRules()` 讀取來源後做 `trimEnd()`，再算 SHA-256；檔案原始 bytes 的 SHA 與生成標記內的 SHA 因此不同，兩者都要驗。
- 原 `renderRules()` 保留區塊外文字，產生 `generated from qw2811569/jcv-agent-bridge:...` 註解。這是保留的歷史來源標記，本票不改。
- P1／P4 的兩份入口有標準 begin 與 hash 註解；P3 兩份入口使用 `begin v1`、無 hash 註解，但正文與固定來源一致。驗收保留兩種既有包裝，不能用原 CLI 對 P3 append 第二個區塊。
- 六份現役入口以 `installation.json.sourceRoot/workflow/review-policy.md` 供 AI 按需讀規範。安裝來源的原同步器只寫 installation，不讀它；原 CLI、service 與 Pi 工具的 `SOURCE_ROOT` 由程式位置推導，不能把同名欄位當成此 installation 的讀者。
- P2 主 checkout 的 `AGENTS.md`／`CLAUDE.md` 與既有 release `f3178cfc18dc` 的兩份入口也會讓 AI 讀相同的 policy pointer。它們是已辨識的讀者，但不在本票六份 Herdr 區塊的更新或產生驗收範圍；本票沒有改它們。policy bytes 保持不變，沒有用 Herdr 正文取代其舊 WO-v7／v8 正文。
- 原 installation 的 `ruleSha256=bd10cf6e2e632942b6d5e4cc6968333e673883cbb9d72a0c9f8f34bf8da6a515` 是舊來源 WO-v7 的值，原本便與六份 Herdr 區塊的 `0c642bcb72affdef683db23e78d77895ddf773cf5fb42b4238598c4fec385209` 不同。本票切換時把 metadata 校準成後者；這不是改規則。還原備份會忠實回到原本的 sourceRoot 與舊 hash，不會順便修舊來源。
- 讀者盤點範圍：P1／P3／P4 的現役入口與受追蹤程式、P2 主 checkout 與設定指向的舊工作樹、已安裝 release `f3178cfc18dc` 的 scripts／workflow／入口、`~/.local/bin`、`~/.config/jcv-workflow`、user systemd 與 Herdr core 的文字程式。歷史 docs／備份不算執行讀者；不宣稱掃過其他帳號、主機、全部封存工作樹或二進位。
- `~/.local/bin/jcv-work-order` 的查詢走既有唯讀 release；其收尾分支經 `retirement-jab8/jcv-work-order.original` 仍直接呼叫舊 P2 工作樹。Assistant（t2d）已確認收尾 CLI 留另案，本票只解除共用規則／policy 的相依，不宣稱可刪整個舊工作樹。

## 實作單位與驗收

| 單位 | 檔案／責任 | 前提與正件 | 負件／復原 |
| --- | --- | --- | --- |
| U1 原件與來源證明 | `workflow/AGENTS.shared.md`、`workflow/review-policy.md`、`workflow/source-files.tsv`、`scripts/sync-work-order-rules.mjs` | Git 固定 SHA 取件；記錄 blob 與 SHA-256；現用 policy bytes 一致 | 任一 byte 漂移都拒絕；不接受改 oracle 或改規則 |
| U2 唯讀產生驗收 | `scripts/audit-workflow-rules.mjs`、`scripts/test_workflow_rules.mjs` | 沿用固定產生函式；六份入口正文／標記／完整檔案 hash 比對；前後不寫消費 repo | 缺／重複／倒置標記、正文或 hash 漂移、錯誤 installation 均拒絕；fixture 驗證不寫入 |
| U3 開發機來源切換 | `scripts/install-workflow-source.py`、`scripts/test_workflow_source.py` | 已提交的 jcv-ops 原件匯出至 `~/.config/jcv-workflow/sources/jcv-ops/<commit>/`；先備份 installation，再只改 sourceRoot 與對應 ruleSha256；切後重新讀回與驗證 | 任一 pin、消費端或既有版本漂移就停；原子換檔；restore 檢查目前／備份 SHA，拒絕蓋掉後續修改 |
| U4 交付 | 本文件、`workflow/README.md`、repo README／PLAN／checks | 全套專案檢查、原件比對、切換收據、Claude 同 head review、recipe proof 的手機與桌面預覽、PR | 有必要檢查失敗或未解 major 就不 ready；收據／proof 不提交 |

採固定 commit 匯出目錄，是為了不讓開發機設定依賴會被 Herdr 回收的任務工作樹，也不在 main 尚未合併時指向不存在的檔案。維護來源仍是 jcv-ops，匯出物不是第二個手改來源。未來更新規則必須另票走新 commit 與複審；本票原始產生器的 `--apply`／`installCommand()` 不使用，因為它會改消費 repo 與舊派工 CLI。

匯出目錄記的是來源提交，不保證該提交會直接出現在 squash merge 後的 main 歷史；追溯時連同本票 PR、來源提交及收據中的逐檔 SHA 核對。本票實際安裝版本是 `46c51d3417a88ab00cc567c29169f3e024ac31e6`；後續收尾只補文件，沒有更動七個匯出檔案。合併後的 main SHA 由 Herdr／PR 紀錄對照，本文件不預填尚未發生的合併結果。

`verifySources()` 的執行時 manifest 與來源位於同一目錄，是一致性檢查，不是防止同一使用者同時改動 manifest 與 policy 的簽章。獨立錨點是固定 JAB-5 Git blob、測試寫死的三個 SHA，以及安裝／本次讀回對已提交 bytes 的逐檔比對；不把單獨一次 `--installation` PASS 說成完整防竄改證明。

## 執行順序與回退

1. 開工 check：沙箱內因 `.shared-context.lock` 唯讀失敗；Assistant（t2d）外層代跑回報 PASS，revision 135、state SHA `6587a1ba15f9d6e03c10341bbecc0abdab1bfa3c943eafb14d5ade8652aacb89`。於 2026-11-14 19:06:12 +08:00 記錄接收；原執行時間未提供，不冒稱 worker 親跑 PASS。本人指示不再提權重跑該 check。
2. 完成 U1／U2 與隔離測試，先保存六份消費入口及原 installation 指紋。P2 舊工作樹只讀，不解封。
3. 完成 U3，先跑 dry-run 與全套 checks，提交後才用已提交 bytes 匯出。本人後續指示由外層執行需寫沙箱外或跑 Node 的步驟；worker 不再送核准卡。等核准卡的時間不算指令真正開始執行後的五分鐘上限，這是 Assistant（t2d）更正後的口徑。
4. 切後經 installation 真實讀回 policy 與六份區塊，與切前 whole-file SHA 比對，保存實際收據。失敗則按 receipt 還原 installation；不藉此改消費 repo。
5. 復原使用 `python3 scripts/install-workflow-source.py --restore <switch.json>`；先省略 `--apply` 驗證，確認 current／backup SHA 與 receipt 相符，再加 `--apply` 原子還原。後續有人改過設定就拒絕，不強制覆寫。
6. 舊工作樹本票一律保留。另案清理至少要查明所有直接 CLI／service／排程／帳本相依，解除仍保留的收尾入口並取得另案授權；本票只證明規則讀取已斷鏈。

`node scripts/audit-workflow-rules.mjs` 驗的是本 checkout 的來源；加 `--installation` 的指令在本票切換後才應 PASS。切換前舊來源缺 `source-files.tsv` 的 ENOENT 已留作負件，不能拿它宣稱舊 policy 不存在或內容錯誤。

## 開發機執行收據（2026-11-15）

完整 `python3 -B scripts/check.py` 由 Assistant（t2d）在外層代跑，`exitCode=0`，受測提交為 `46c51d3417a88ab00cc567c29169f3e024ac31e6`，結尾為 `jcv-ops checks PASS`；log SHA-256 為 `0a4e4618d9d4119412ff30246ec961a71bf46da2daab2b62c2e946e90a20e6c1`。worker 在沙箱內核對 `checks.json`、實際 log SHA、提交與七個匯出檔案的已提交 bytes，沒有冒稱親自完成外層執行。

跨日後 P1 `CLAUDE.md` 曾由別案變動，所以保留 11/14 原快照，於 11/15 15:34:59 +08:00 重取切換前快照；用新快照與切後比對。沒有覆寫別案變動，也沒有拿跨日舊 SHA 充當此次切換的基線。

本人親自在外層執行安裝，Assistant（t2d）轉交輸出；worker 於 11/15 15:55:55 +08:00 在沙箱內重新讀取原生檔案，核對如下：

| 項目 | 實際讀回 |
| --- | --- |
| 安裝來源 | `~/.config/jcv-workflow/sources/jcv-ops/46c51d3417a88ab00cc567c29169f3e024ac31e6/` |
| 安裝前設定 SHA | `63921354a329b4b39723c05934003e555785008fc2cb6977aab15834ff183c9d` |
| 安裝後設定 SHA | `6845fefba9322dba8d3afe994a545382087669dc55a439e635236edb41e26746` |
| 原生備份／收據 | `~/.config/jcv-workflow/backups/workflow-source-20261115T074328.338469Z-1313650/installation.json`、同目錄 `switch.json` |
| 原生 switch 收據 SHA | `c274acdd46ee7b67ab748f91babb693a36219b4003ec856a0c9cc8299720d1b5` |
| 消費入口 | P1／P3／P4 六份完整檔案 SHA 與新快照全部相同；原生切換前後 audit 也相同 |
| 匯出檔案 | 七份檔案與來源提交 bytes 全部相同，包含兩份規則與固定產生器 |
| 保護範圍 | 六份入口、兩份 CLI 入口、舊 policy 共九份檔案不變 |
| 還原 | 沙箱內 `--restore <switch.json>` dry-run PASS，備份 SHA 相符；沒有執行原生 `--restore --apply` |

完整檢查、切換前後快照、原生收據與 SHA 隨本票 proof 保存；`~/.config/jcv-workflow` 的備份保留，不依賴任務工作樹。

## Claude 首輪複審與處置

受審提交為 `46c51d3417a88ab00cc567c29169f3e024ac31e6`，reviewer 為未參與實作的 Claude（Herdr child `ops-13-review`）。報告無 blocker／major，八項皆 minor；reviewer 自述另跑完整 checks exit 0。下表保留每項處置，不把後續文件補充當成它已審過的新提交。

| minor | 處置與理由 |
| --- | --- |
| 設定已換、收據仍是 prepared 時工具無法還原 | 保留限制；本票沒有改已安裝工具。`--restore` 只支援 installed 收據；中斷狀態須保留備份與當前 SHA 交 owner 處理，不強制覆寫，不宣稱此路徑已驗證。 |
| 實際還原不另寫稽核收據 | 保留工具限制；本票只做原生還原 dry-run，將輸出留在 proof。真實還原及其留痕未證明。 |
| 舊 ruleSha256 說明與 P2／release 讀者漏列 | 採納，補入 producer／consumer；P2／release 是已知讀者，但不擴成可寫目標。 |
| squash merge 後來源提交追溯 | 採納，明列來源提交與 main／PR 的分別；本票收尾不更動七個匯出檔。 |
| 同目錄 manifest 不能單獨防竄改 | 採納，明列一致性檢查的信任邊界與獨立 Git／測試錨點。 |
| --installation 切換前因缺 manifest 失敗 | 採納，在本文件與 repo README 明列切換後才應 PASS；保留實際切前負件。 |
| v1 漂移及部分 concurrent／prepared 分支未測 | 保留明確缺口；既有整份檔案比對與正負件不刪減，不將這些未測分支列為已證明，也不為搬遷增加已安裝程式變更。 |
| PLAN 檔案範圍漏列 | 採納，補齊原產生器、check 入口、README 與 PLAN。 |

## 完成條件與未證明

檢查入口為 `python3 -B scripts/check.py`，含本票 Node／Python 隔離正負件。原 Git 原件比對、現役六份檔案不變、開發機 installation 切換及還原可用性各自留收據。測試不等於跨模型簽字；外層代跑不等於 worker 親跑；規則搬遷不等於舊派工系統全面移除。

尚未證明正式機有相同設定、其他帳號／主機所有讀者已盤清、模型行為或成本改善、舊工作樹可安全刪除。本票不為這些項目操作正式機或啟動模型實驗。
