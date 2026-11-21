# RS 主線沿用現有自架 runner

`main` 的 `forecast-registry`、`test` 和 `forecast-registry-main` 仍固定跑 GitHub。研究分支已實際用自架。主線可沿用原有 `jcv-code-dev-ci` runner，保留 `CI_HOSTED_AVAILABLE=true` 及 fork PR 的 hosted 路由。唯讀查到 RS 專用 runner 上線且標籤相符，private fork PR workflows 當時停用。基準是 `main` 的 `d14bc92630b8f1e51bea39521ed0e80eb0b9e878`，自架路由參考研究分支的 `d84ceb4`。 [研究分支原件](https://github.com/qw2811569/jcv-self-media/commit/d84ceb478db56030819cd9ba84a78e718f77f330)

若同等的主線工作量重現，約 **10 分鐘／月**。GitHub 回報本月 `main` 有 #48、#49 兩個 PR，同提交各用 3 分鐘，加上 `main` push 的 1 分鐘，共 7 分鐘。以 7 乘 30 日再除以觀測 20.717 日。全庫 164 分鐘中的另外 157 分鐘不拿來估這份 main 補丁。11/18 起 RS 有 21 個 run，實際用 0 雲端分鐘，近期可驗證增量為 0。 [PR #48](https://github.com/qw2811569/jcv-self-media/pull/48) · [PR #49](https://github.com/qw2811569/jcv-self-media/pull/49) · [main push](https://github.com/qw2811569/jcv-self-media/actions/runs/43116662981)

風險是開發機離線時，main 的 PR 和 push 工作會等自架。驗收先用可信任帳號的同庫 PR，實跑 `forecast-registry`、`test`、`ffmpeg -version`、`ffprobe -version`、RGBA 卡圖回歸及 `verify:research`。再核對實際合併後 main push 的 `forecast-registry-main`。若另有堆疊 PR，也要驗中間層有同名檢查。缺 `ffmpeg` 或 `ffprobe` 都必須紅燈，由 owner 沿既有受審準備程序補齊。遇到 runner 離線或檢查失敗時，先回退 YAML 並重跑需要的確切提交。切回 hosted 仍受共同免費餘額限制。

## 套用

在本庫的任務分支，將下面程式碼區塊另存為 patch。先跑 `git apply --check <patch>`，通過後才跑 `git apply <patch>`。固定版本之後有改到同一段時，先由本庫維護者核對再移植。

```diff
diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml
--- a/.github/workflows/ci.yml
+++ b/.github/workflows/ci.yml
@@ -42,7 +42,7 @@

 jobs:
   forecast-registry:
-    runs-on: ubuntu-latest
+    runs-on: ${{ (vars.CI_HOSTED_AVAILABLE == 'true' || (github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name != github.repository)) && 'ubuntu-latest' || fromJSON('["self-hosted","jcv-code-dev-ci"]') }}
     steps:
       - name: Checkout
         uses: actions/checkout@v4
@@ -55,7 +55,7 @@
           python3 .claude/skills/decision-calibration/scripts/check_registry_commits.py

   test:
-    runs-on: ubuntu-latest
+    runs-on: ${{ (vars.CI_HOSTED_AVAILABLE == 'true' || (github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name != github.repository)) && 'ubuntu-latest' || fromJSON('["self-hosted","jcv-code-dev-ci"]') }}
     steps:
       - name: Checkout
         uses: actions/checkout@v4
@@ -74,10 +74,13 @@
       # 本機 macOS 有 ffmpeg 所以一直是綠的，ubuntu runner 沒有，於是同一支測試本機綠 CI 紅。
       # 修法是把 decoder 裝給驗證者，不是把測試 skip 掉——skip 等於把那一關的牙拔掉。
       - name: 'Install ffmpeg（卡圖 RGBA decoder，check-card-source-alignment 需要）'
+        if: runner.environment == 'github-hosted'
         run: sudo apt-get update -qq && sudo apt-get install -y -qq ffmpeg

       - name: 'witness: ffmpeg 真的在（缺了就該紅在這裡，不是紅在測試裡）'
-        run: ffmpeg -version | head -1
+        run: |
+          ffmpeg -version
+          ffprobe -version

       - name: Install dependencies
         run: npm ci
diff --git a/.github/workflows/forecast-registry.yml b/.github/workflows/forecast-registry.yml
--- a/.github/workflows/forecast-registry.yml
+++ b/.github/workflows/forecast-registry.yml
@@ -9,7 +9,7 @@

 jobs:
   forecast-registry-main:
-    runs-on: ubuntu-latest
+    runs-on: ${{ vars.CI_HOSTED_AVAILABLE == 'true' && 'ubuntu-latest' || fromJSON('["self-hosted","jcv-code-dev-ci"]') }}
     steps:
       - name: Checkout full history
         uses: actions/checkout@v4
```
