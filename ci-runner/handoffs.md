# 其他 repo 的交接

## P1 Assistant

OPS-21 只在 `qw2811569/portfolio-dashboard` 登記專屬 runner `jcv-code-dev-ci-portfolio-dashboard`，共同標籤只有 `self-hosted`、`linux`、`x64`、`jcv-code-dev-ci`。這台是已付費的開發機，不是正式機 `jcv-dev`；不掛 `jcv-dev` 或 P3／P4 的相容標籤，不修改 P1 repo。

依 P1 Assistant 在 2026-11-17 的最新更正，操作順序固定為：

1. OPS 外層先完成 P1 實例安裝、在線與隔離 readback。
2. Assistant 外層執行以下變數設定，不由 worker 執行。
3. P1 另開票改九支 workflow 的路由為 `jcv-code-dev-ci`，包含 `ci.yml` 的 `detect-paths` 輸出 pool，不只字面 `runs-on`。
4. P1 改標籤 PR 在新 runner 跑綠，才合併。
5. 本人 repin `ci.yml`，也就是把正式認可的 workflow 版本指到新 commit。

```bash
gh variable set CI_HOSTED_AVAILABLE --repo qw2811569/portfolio-dashboard --body false
gh variable get CI_HOSTED_AVAILABLE --repo qw2811569/portfolio-dashboard
```

P1 提供的九支檔案是 `ci.yml`、`pr-scope.yml`、`backlog-sentinel.yml`、`ci-hosted-fallback.yml`、`ci-queue-slo.yml`、`nightly-health.yml`、`weekly-health.yml`、`visual-canonical-gate.yml`、`runner-cancel-canary.yml`。P1 需核對 fallback/controller 產出的 pool 與檔內預設，避免舊 `jcv-ci-1` 或 `jcv-dev` 仍被輸出。

本次唯讀查看 P1 `.github/workflows/runner-cancel-canary.yml`，兩個無條件 `[self-hosted, jcv-dev]` job 分別是 `runner-cancel-victim`（第 130 行起）與 `runner-cancel-successor`（第 184 行起）。前者在通過 preflight 且 role=victim 時派出 successor，利用同一 campaign 的 concurrency 測試取消流程；後者 role=successor 承接與留證。檔內明寫 `Destructive live canary`，不是一般 lint／build。**是否保持停用、改用什麼隔離與授權，由 P1 判斷，不做全檔機械替換後直接 dispatch。**

驗收使用 OPS 的 `receipt.py portfolio-dashboard <RUN_ID> --expect-sha <SHA>` 與主機採樣。P1 沒改路由前，runner 在線仍不等於 P1 CI 已恢復；本票不可宣稱已驗。

## 給 RS 另開票的 brief

目標：GitHub hosted 共用免費額度已耗盡，將 jcv-self-media 的 CI 路由改成 `CI_HOSTED_AVAILABLE=true` 用 hosted，否則 `["self-hosted","jcv-code-dev-ci"]`。OPS-21 另行在本庫註冊 `jcv-code-dev-ci-jcv-self-media`，不掛正式機標籤。只改 `.github/workflows/ci.yml` 與 `.github/workflows/forecast-registry.yml`，可直接套 OPS 的 `ci-runner/rs-self-hosted.patch`；保留所有測試與 corpus gates，不弱化 witness。

無 sudo 的 ghrunner 不能執行原來無條件的 `sudo apt-get install ffmpeg`，所以 patch 讓 apt 步驟只在 hosted 執行；自架分支沿用下一步真正的 `ffmpeg -version` witness，缺少就紅。系統 ffmpeg 由 OPS 外層預裝，不能給 runner sudo，也不能借本人家目錄。舊「只跑 hosted」註解一併改成現在的規則。

先核對 patch base（2026-11-17 本次唯讀工作樹快照），用 `git apply --check <OPS工作樹>/ci-runner/rs-self-hosted.patch`；上游檔案已改就人工重建同範圍 diff，不強套。這條 check 不寫檔；本票只在暫存副本實際驗證，不操作 RS 工作樹。RS 自己完成測試／審查後，由外層推到遠端、設變數 false 並 dispatch `ci.yml`，exact SHA 自架 job 全綠才驗收。`forecast-registry.yml` 是 main push 事件，也要在合併後有實際 job 收據。不要改 repo 可見性或帳單。

交付：兩支 workflow patch、原本專案檢查、自架 runner 名稱／label／job URL／耗時；未驗項目明列，不能把「OPS runner 在線」當 RS 測試通過。建議 12/1 先確認實際額度與負載，再決定是否切回 hosted，不自動翻開關。
