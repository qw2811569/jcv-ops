# RS 主線沿用現有自架 runner

`main` 的 `forecast-registry`、`test` 和 `forecast-registry-main` 仍固定跑 GitHub。研究分支已實際用自架。主線可沿用原有 `jcv-code-dev-ci` runner，保留 `CI_HOSTED_AVAILABLE=true` 及 fork PR 的 hosted 路由。唯讀查到 RS 專用 runner 上線且標籤相符，private fork PR workflows 當時停用。基準是 `main` 的 `d14bc92630b8f1e51bea39521ed0e80eb0b9e878`，自架路由參考研究分支的 `d84ceb4`。 [研究分支原件](https://github.com/qw2811569/jcv-self-media/commit/d84ceb478db56030819cd9ba84a78e718f77f330)

若本月用雲端的同等工作量重現，約 **227 分鐘／月**，以 164 分鐘乘上 30 日再除以觀測約 21.7 日。實際要扣掉 fork、明示 hosted 和任何仍應在雲端走的工作。11/18 起 RS 五庫盤點樣本實際 0 分鐘，短期可驗證增量為 0。該時段已有 21 個 RS run，主要反映研究工作走另一分支，不能證明 main 已搬。

風險是開發機離線時，main 的 PR 和 push 工作會等自架。驗收先用可信任帳號的同庫 PR，實跑 `forecast-registry`、`test`、`ffmpeg -version`、RGBA 卡圖回歸及 `verify:research`。再核對實際合併後 main push 的 `forecast-registry-main`。若另有堆疊 PR，也要驗中間層有同名檢查。FFmpeg 缺件必須紅燈，由 owner 沿既有受審準備程序補齊。遇到 runner 離線或檢查失敗時，先回退 YAML 並重跑需要的確切提交。切回 hosted 仍受共同免費餘額限制。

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
@@ -74,6 +74,7 @@
       # 本機 macOS 有 ffmpeg 所以一直是綠的，ubuntu runner 沒有，於是同一支測試本機綠 CI 紅。
       # 修法是把 decoder 裝給驗證者，不是把測試 skip 掉——skip 等於把那一關的牙拔掉。
       - name: 'Install ffmpeg（卡圖 RGBA decoder，check-card-source-alignment 需要）'
+        if: runner.environment == 'github-hosted'
         run: sudo apt-get update -qq && sudo apt-get install -y -qq ffmpeg
 
       - name: 'witness: ffmpeg 真的在（缺了就該紅在這裡，不是紅在測試裡）'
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
