# P3 輕檢查省掉 npm 快取準備

P3 已能讓文件只跑語法，也已分開一般 PR 的 `fast` 和標籤／審查用的 `merge-syntax`。只在會跑 `npm ci` 的 `fast` 啟用 npm 快取。先用原本的 Python 3.12 分類路徑，再照原本 Node 版本做語法檢查。基準是 `migration/podcast-standalone-20261007` 的 `f8aa2aad9d2d22b9106ea047bb3cd53d9a931561`。

估計 **0 計費分鐘／月**。本月找到 3 筆實跑語法、沒有 npm 安裝的 hosted 工作，整筆分別 30、30、31 秒，各算 1 分鐘。這三筆的 Node 設定含收尾共 23 秒，即使省掉其中一部分也不會低於 1 分鐘，不把秒數當額度。同期另外有 3 個 run 重跑一次，共用 12 分鐘。幾次重跑涵蓋不同檢查，不能從重跑次數判定可安全刪掉。 [語法工作樣本](https://github.com/qw2811569/jcv-podcast/actions/runs/43487102058/job/132139587221)

風險是完整工作若失去 npm 快取會變慢。驗收用一個純文件 PR、一個程式 PR、一個合併標籤事件，核對 `fast`、`merge-syntax` 及 `app-python313` 的名稱與是否實跑，並在完整工作確認 npm 快取仍啟用。發行分支若要採用，用該分支實際 YAML、timeout 與回件另外驗收。出現差異就回退 patch。

## 套用

在本庫的任務分支，將下面程式碼區塊另存為 patch。先跑 `git apply --check <patch>`，通過後才跑 `git apply <patch>`。固定版本之後有改到同一段時，先由本庫維護者核對再移植。

```diff
diff --git a/.github/workflows/podcast-ci.yml b/.github/workflows/podcast-ci.yml
--- a/.github/workflows/podcast-ci.yml
+++ b/.github/workflows/podcast-ci.yml
@@ -43,16 +43,16 @@
           # Fetch while checkout owns authentication; keep credentials unpersisted.
           fetch-depth: 0
           persist-credentials: false
-      - uses: actions/setup-node@v4
-        with:
-          node-version: '24.13.1'
-          cache: npm
       - uses: actions/setup-python@v5
         with:
           python-version: '3.12'
       - name: Classify changed paths and merge readiness
         id: scope
         run: python3 scripts/ci/ci_scope.py --paths-file "$RUNNER_TEMP/p3-ci-paths.json"
+      - uses: actions/setup-node@v4
+        with:
+          node-version: '24.13.1'
+          cache: ${{ steps.scope.outputs.full_fast == 'true' && 'npm' || '' }}
       - name: Lightweight syntax without producers
         run: python3 scripts/ci/check_changed_syntax.py "$RUNNER_TEMP/p3-ci-paths.json"
       - name: Configure hosted calendar display timezone
```
