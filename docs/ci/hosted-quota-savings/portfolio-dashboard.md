# P1 手動檢查預設用自架

PD-23 的省法已做，無需再改。一般 PR 留 `pr-scope`，只有重貼 `ci:merge-ready` 才跑完整的 `verify-local`。主線每個提交保留檢查結果，條件相同時可沿用已驗過的 PR 檔案樹。這份選用 diff 只把手動觸發的預設從 hosted 移回 self-hosted，維護者仍可明選 hosted。基準是 `main` 的 `19ad32590e58f5ca2f71c2069ac8a3ffb16357f6`。 [PD-23 合併原件](https://github.com/qw2811569/portfolio-dashboard/pull/1751)

估計可證明 **0 分鐘／月**。本月沒有 hosted 的手動 `detect-paths` 樣本，11/18 起 P1 已量到 0 分鐘。有一筆原本誤用 hosted 的手動探針時，按本月 21 次 hosted `ci.yml / detect-paths` 的實跑時間，約少 1 分鐘。若 `CI_HOSTED_AVAILABLE=true`，變數仍優先走 hosted。

風險是開發機離線時，手動預設工作會等自架 runner。需要故意走雲端時選 `runner=hosted`，仍受額度限制。驗收比較兩個手動選項，確認一般 PR 的 `pr-scope`、貼標後同一提交的 `verify-local` 和 main 的檢查照常。失敗就回退這兩處預設值／選項順序。開發機若關掉，按 OPS-36 的 30 天工作量把 P1 全部換成同速 Linux 雲端，約 **20,646 分鐘／月**，約 Free 額度 10.3 倍。新流程的實際耗時尚未在雲端重測。

## 套用

在本庫的任務分支，將下面程式碼區塊另存為 patch。先跑 `git apply --check <patch>`，通過後才跑 `git apply <patch>`。固定版本之後有改到同一段時，先由本庫維護者核對再移植。

```diff
diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml
--- a/.github/workflows/ci.yml
+++ b/.github/workflows/ci.yml
@@ -22,11 +22,11 @@
       runner:
         description: '未啟用 CI_HOSTED_AVAILABLE 時只覆寫 detect-paths；啟用時所有一般 job 都用 hosted。'
         required: false
-        default: hosted
+        default: self-hosted
         type: choice
         options:
+          - self-hosted
           - hosted
-          - self-hosted
 
       raw_number_closure:
         description: '明確要求 #941 全 C closure 驗證；PR-1 pending 時預期失敗'
```
