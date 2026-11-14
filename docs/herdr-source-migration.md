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
- 讀者盤點範圍：P1／P3／P4 的現役入口與受追蹤程式、P2 主 checkout 與設定指向的舊工作樹、已安裝 release `f3178cfc18dc` 的 scripts／workflow／入口、`~/.local/bin`、`~/.config/jcv-workflow`、user systemd 與 Herdr core 的文字程式。歷史 docs／備份不算執行讀者；不宣稱掃過其他帳號、主機、全部封存工作樹或二進位。
- `~/.local/bin/jcv-work-order` 的查詢走既有唯讀 release；其收尾分支經 `retirement-jab8/jcv-work-order.original` 仍直接呼叫舊 P2 工作樹。這與 installation 無關；處置範圍已送本人確認，未獲授權前不改 CLI，也不宣稱可刪整個舊工作樹。

## 實作單位與驗收

| 單位 | 檔案／責任 | 前提與正件 | 負件／復原 |
| --- | --- | --- | --- |
| U1 原件與來源證明 | `workflow/AGENTS.shared.md`、`workflow/review-policy.md`、`workflow/source-files.tsv`、`scripts/sync-work-order-rules.mjs` | Git 固定 SHA 取件；記錄 blob 與 SHA-256；現用 policy bytes 一致 | 任一 byte 漂移都拒絕；不接受改 oracle 或改規則 |
| U2 唯讀產生驗收 | `scripts/audit-workflow-rules.mjs`、`scripts/test_workflow_rules.mjs` | 沿用固定產生函式；六份入口正文／標記／完整檔案 hash 比對；前後不寫消費 repo | 缺／重複／倒置標記、正文或 hash 漂移、錯誤 installation 均拒絕；fixture 驗證不寫入 |
| U3 開發機來源切換 | `scripts/install-workflow-source.py`、`scripts/test_workflow_source.py` | 已提交的 jcv-ops 原件匯出至 `~/.config/jcv-workflow/sources/jcv-ops/<commit>/`；先備份 installation，再只改 sourceRoot 與對應 ruleSha256；切後重新讀回與驗證 | 任一 pin、消費端或既有版本漂移就停；原子換檔；restore 檢查目前／備份 SHA，拒絕蓋掉後續修改 |
| U4 交付 | 本文件、`workflow/README.md`、repo README／PLAN／checks | 全套專案檢查、原件比對、切換收據、Claude 同 head review、recipe proof 的手機與桌面預覽、PR | 有必要檢查失敗或未解 major 就不 ready；收據／proof 不提交 |

採固定 commit 匯出目錄，是為了不讓開發機設定依賴會被 Herdr 回收的任務工作樹，也不在 main 尚未合併時指向不存在的檔案。維護來源仍是 jcv-ops，匯出物不是第二個手改來源。未來更新規則必須另票走新 commit 與複審；本票原始產生器的 `--apply`／`installCommand()` 不使用，因為它會改消費 repo 與舊派工 CLI。

## 執行順序與回退

1. 開工 check：沙箱內因 `.shared-context.lock` 唯讀失敗；Assistant（t2d）外層代跑回報 PASS，revision 135、state SHA `6587a1ba15f9d6e03c10341bbecc0abdab1bfa3c943eafb14d5ade8652aacb89`。於 2026-11-14 19:06:12 +08:00 記錄接收；原執行時間未提供，不冒稱 worker 親跑 PASS。本人指示不再提權重跑該 check。
2. 完成 U1／U2 與隔離測試，先保存六份消費入口及原 installation 指紋。P2 舊工作樹只讀，不解封。
3. 完成 U3，先跑 dry-run 與全套 checks，提交後才用已提交 bytes 匯出。沙箱外切換須送 Herdr 權限核准。
4. 切後經 installation 真實讀回 policy 與六份區塊，與切前 whole-file SHA 比對，保存實際收據。失敗則按 receipt 還原 installation；不藉此改消費 repo。
5. 復原使用 `python3 scripts/install-workflow-source.py --restore <switch.json>`；先省略 `--apply` 驗證，確認 current／backup SHA 與 receipt 相符，再加 `--apply` 原子還原。後續有人改過設定就拒絕，不強制覆寫。
6. 舊工作樹本票一律保留。另案清理至少要查明所有直接 CLI／service／排程／帳本相依，解除仍保留的收尾入口並取得另案授權；本票只證明規則讀取已斷鏈。

## 完成條件與未證明

檢查入口為 `python3 -B scripts/check.py`，含本票 Node／Python 隔離正負件。原 Git 原件比對、現役六份檔案不變、開發機 installation 切換及還原可用性各自留收據。測試不等於跨模型簽字；外層代跑不等於 worker 親跑；規則搬遷不等於舊派工系統全面移除。

尚未證明正式機有相同設定、其他帳號／主機所有讀者已盤清、模型行為或成本改善、舊工作樹可安全刪除。本票不為這些項目操作正式機或啟動模型實驗。
