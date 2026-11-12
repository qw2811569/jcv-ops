# 收錄來源與判斷

本次收錄以正在安裝位置的原件為準。40 個程式、測試與說明檔逐檔比對來源及 repo 副本的 SHA-256 相同；新 repo 的 shared-context 測試因路徑與責任邊界調整而另外列明，沒有宣稱它和 P2 測試相同。

## P2 歷史

來源是 `qw2811569/jcv-agent-bridge` 遠端預設分支 `migration/standalone-20261007` 的 `fc44b3ab22459ce4d18b447a140d5cfe296655b9`。在 APP-15 的獨立暫時 clone 使用 git-filter-repo，只取以下四條路徑：

- `scripts/shared-context.py`
- `scripts/shared-context.test.py`
- `docs/reviews/2026-10-08-shared-context.md`
- `docs/reviews/2026-10-08-shared-context-claude.md`

brief 前段列出 `migration/shared-context-20261008-receipt.json`，後段明定任何 receipts 不收，所以該 receipt 不帶入任何歷史。保留原 P2 repo 作為舊原件來源；沒有改寫 P2 主工作樹或遠端。新 repo 有五筆與這四條路徑相關的提交，保留作者、時間、訊息與修改順序，SHA 因過濾而改變：

| P2 原提交 | jcv-ops 過濾後提交 |
|---|---|
| `50e516b28c4b787c3fb7b6a33fa0ba215af12665` | `355c1254d0f32b5bb5b856b7222adf7d777efa48` |
| `53192adb721d071bcf52f19238e2a90a2d2616cf` | `6957399cea10482928ff1b9d4e91950aae3bac85` |
| `798c49603938df59e2ee0a83489d326261811e63` | `6dfc9e61f7e001a41e984eaad28374ef5347de67` |
| `9acc8fb62743a85a825859c0d1e11b3d7f483bf2` | `e486a97f8bad01aaf3d4e5b0f8efa7d5eb203b6b` |
| `fc44b3ab22459ce4d18b447a140d5cfe296655b9` | `49f9dfce69c4aeae0b7d52369c1624ab5c98fcec` |

隨後只在新 repo 把兩支 Python 檔移到 `shared-context/`。產生器的現役 SHA 與 P2 最新遠端相同：`cdb11527ed1824be72b3bf854747ef08b24d975733d68bf856dc7ed2224a692b`，所以沒有需要另行安裝的差異。

P2 本機主工作樹較舊且有未提交修改，產生器的 SHA 是 `d73349f9f10b024a9669989edd902df8a12fce3d99808ca05610979ef6ae3cef`；它和最新遠端／安裝版不同，未用來覆蓋任一來源。其差異來自尚未取得最新拆頁驗證、Herdr 路由及 P5 退役變更，完整唯讀 diff 保留在本任務 proof。

## 測試調整

原測試直接帶入新 repo 時缺少 P2 的 `scripts/lib/compose-agent-brief.sh` 與 launchers，因此失敗。新測試改用同目錄的產生器與隔離 preamble，直接執行 `compose` CLI；保留環境事實、refresh、拆頁與 SHA 漂移、revision、重派內容和負件的 21 個案例。

移出新 repo 測試範圍的四個案例是 P2 的 launcher 載入策略與提供者輸入整合，包括 managed-host 缺 loader 時的 shell 入口拒絕。原件仍在前述 Git 歷史；不是略過或假造通過。原有 autosync／maintenance 測試保持原 bytes；預設只跑不依賴現役 profile 或外部 checkout 的案例，其餘至少做語法檢查。

## CI 驗收雜湊

`CI_ACCEPTANCE.md` 約 693–698 行是 2026-10-26 恢復原控制程式的歷史快照。`wake.py` 後來因本人授權調整每月警告與解除 200h 限制；最新錨點是 `acceptance.controllerSha256`（約 2399 行）與 `ci200hRemoval20261101.shaAfter`（約 2695 行）。以下四檔對上各自目前有效的錨點：

| 檔案 | SHA-256 | 驗收來源 |
|---|---|---|
| `wake.py` | `a5e62e2f7510408a210fdd94b6628bab442dd3e658c85da0cf935cf4e747e3c6` | `acceptance.controllerSha256 + ci200hRemoval20261101.shaAfter` |
| `guest-control.py` | `72e6d0e8d149cffa9341175fae4c742d27a2f4b1d0c8106c097dc654b06d6efb` | `acceptance.ciRecovery20261025.controllerSha256` |
| `register-runner.sh` | `e5ef934c047359518ad7989fe218113a61944338073e61b07b784626e6a7f7b8` | `acceptance.ciRecovery20261025.controllerSha256` |
| `git-cache.py` | `0e8256609604e432cecfd8297e0d66345e2096217884087b4b4df8f75c15b22a` | `acceptance.ciRecovery20261025.controllerSha256` |

其他 CI 檔和安裝位置逐檔相同，見 source-files.tsv。驗收頁中的 `*-bundle` SHA 是整包 VM metadata 的指紋，和單一 Python／shell 檔的 SHA 不同；本次沒有讀寫 CI VM 或重新驗 metadata bundle，不把逐檔相符當成 bundle 或 CI 功能再驗收。

`p1-parallel/` 僅有 `__pycache__`，沒有原始碼，不建立空目錄或反編譯補件。`per-repo-20261017-g1/p2-hold.json` 是執行控制狀態，也不收。

## 執行資料排除

只選 `.py`、`.sh`、`.mjs` 與說明 `.md`；明確排除 before、before-install、backups、evidence、attempts 與 Python 快取等目錄。maintenance 的舊 `AI_CONTEXT.md` 是生成頁而不是說明原始碼，所以不收。`prepare-receipt.py` 是程式，可以收；它產出的 receipt 不收。

沒有複製 state、status、bundle、hold、各種 JSON 收據、log、lock、control-key、serial-known-hosts、monthly-spend-warning.json、`.env` 或任何秘密。`.gitignore` 也擋住常見執行資料與秘密檔名。Git 全歷史掃描與最後推送證據放在 Herdr proof，避免把新的驗收輸出再提交進 repo。
