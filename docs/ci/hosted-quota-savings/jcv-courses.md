# P4 手動探針可只跑快檢查

在手動觸發時加 `quick_only` 選項，方便維護者只驗 runner 和快檢查。預設為關閉，日常 PR、一般手動驗收和原 IMAP 移轉 workflow 照原樣。基準是 `migration/standalone-20261007` 的 `226cd6fbcc07e50bd0a39ee7296df1b82ad8975d`。

預設省 **0 分鐘／月**。若未來刻意把一次類似 11/13 的 hosted 手動工作當快檢查，該次可少約 **13 分鐘**。把一次成功的 13 分鐘樣本用 20.717 日的觀測期換算 30 日，約 **19 分鐘／月**。樣本兩個工作共 14 分鐘，其中 `quick-checks` 的 1 分鐘仍要跑。另有一筆手動工作早期就紅燈，耗 1 分鐘，未用它估正常耗時。 [成功手動樣本](https://github.com/qw2811569/jcv-courses/actions/runs/43480410851)

風險是有人勾選快檢查後，誤把綠燈當做 IMAP 驗收。只在工作意圖本來就是手動摸底時勾選，地圖、資料或瀏覽器驗收要跑預設完整路徑。驗一個普通 PR、一個碰 IMAP 的 PR，再比較同一提交手動勾與不勾的兩次結果。純文件 PR #96 已證明只執行 `quick-checks`（1 分鐘）。另外四個最後一筆只碰 Markdown 的 PR 整份仍含程式，不適合省掉完整測試。 [純文件 PR](https://github.com/qw2811569/jcv-courses/pull/96)

要回退就移除 `quick_only` 選項及對應條件。

## 套用

在本庫的任務分支，將下面程式碼區塊另存為 patch。先跑 `git apply --check <patch>`，通過後才跑 `git apply <patch>`。固定版本之後有改到同一段時，先由本庫維護者核對再移植。

```diff
diff --git a/.github/workflows/p4-ci.yml b/.github/workflows/p4-ci.yml
--- a/.github/workflows/p4-ci.yml
+++ b/.github/workflows/p4-ci.yml
@@ -10,6 +10,10 @@
         type: choice
         options: [self-hosted, hosted]
         default: self-hosted
+      quick_only:
+        description: Only run quick-checks for a manual runner or setup probe
+        type: boolean
+        default: false
   push:
     branches: [chore/p4-sync-20261015]

@@ -76,7 +80,7 @@

   imap-tests:
     needs: quick-checks
-    if: needs.quick-checks.outputs.imap-changed == 'true'
+    if: ${{ needs.quick-checks.outputs.imap-changed == 'true' && (github.event_name != 'workflow_dispatch' || !inputs.quick_only) }}
     # Fork PRs always use hosted; dispatch overrides the repo variable.
     runs-on: ${{ (github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name != github.repository || github.event_name == 'workflow_dispatch' && github.event.inputs.runner == 'hosted' || github.event_name != 'workflow_dispatch' && vars.CI_HOSTED_AVAILABLE == 'true') && 'ubuntu-24.04' || fromJSON('["self-hosted","jcv-ci-1","p4"]') }}
     # Allow cold hosted OS/browser setup; keep self-hosted under 30 min on the shared 4-core runner.
```
