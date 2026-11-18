# 其他 repo 的交接

## P1 Assistant

2026-11-18 最終方向：正式工具與現役都使用 v2 私有 `/tmp`，保留 CPU8-11／400%／12G、第二個 P1、各2 workers、drain 與安全清理。P1 run44164695982（head e9b8405ad80367ba3255509da80385b2fbebeb10）三個 job 全綠，verify-local134327893524在1833完整成功；這是本票完整 CI 收據。v3 run44238031012 的 static root-cleanup.test.py 有2項 realpath／alias 字串比對失敗，外層已回退 v2、restore labels、六服務active／六runner online、隔離DENIED；不能把探針成功當完整v3成功。工具現在預設也是v2；相同現役unit的upgrade回 already at revision，不改檔或重建slice，舊v3只作輸入辨識。新提交仍待第七輪與外層完整checks，現役已是相同v2 bytes，不需為交付再重套。歷史alias及意向先保留；README有可選的空目錄清理指令，本票不執行；v4非symlink短root設計另做。

R6 設計與第二次失敗（歷史）：CPU／2-worker 重跑 run 44097043307 已無 timeout，Vitest 63 分鐘在 90 分預算內；但 release-cwd-app-compat 的硬連結跨資料碟／根碟失敗 EXDEV，當時完整 CI 仍紅。Assistant t1h0 授權 TMPDIR 改 `/mnt/data/ght/p1`、第二實例 `/mnt/data/ght/p2`，均 16 bytes 的 root 固定 alias，指向各自 runner root 內 `_tmp-ops22`（ghrunner 0700），與 `_work` 同裝置且同可寫掛載範圍；service 保留單一 ReadWritePaths=自身 root，避免另一個 bind mount 仍造成 EXDEV；PrivateTmp 保留給直接使用 /tmp 的程式。正式 service、config、清理、purge／destroy 一併管理短路徑與 ownership，CPU8-11／400%／12G／P1各2 worker 不變。第六輪與新 exact checks 通過後，外層當時沿舊版 README 的 v3 重套流程排空停止→升級→真 ghrunner 硬連結與 Unix socket probe→恢復，先開 tmp-load 新採樣再通知 P1 重跑；worker 不修改 P1。P1 自架 workflow 已明設 VITEST_MAX_WORKERS=2，會覆蓋服務繼承值；未來若調成 3，P1 與外層須同步改兩邊並讀回實際 job 環境。前兩個失敗 run 不改寫成成功。

OPS-22 目前工具新增第二個 `jcv-code-dev-ci-portfolio-dashboard-2`，遠端仍登記在同一 repo、使用相同 labels；不改 P1 workflow。兩實例的目錄、服務與註冊狀態獨立，資源共用 400% CPU／12G slice。既有服務升級、臨時 TMPDIR drop-in 移除、根碟 15 GiB／資料碟 20 GiB 門檻、閒置後清理與原生驗收固定命令都在 [README 的 OPS-22 入口](README.md#ops-22-外層固定操作)。請依既有授權安排兩個真 job，同時讀回兩實例 busy=true，並保留 exact SHA 的 verify-local completed/success、job URL、執行時間及 runner ID。工具候選與本機測試通過都不代表已上線，實際完成狀態看本票 proof。

本次首個完整 verify-local（run 44046028791）在 Vitest 失敗；Assistant t1h0 讀 log 判讀為 `os.cpus().length=12` 開過多 forks、共用四核配額而逾時，不當成 TMPDIR 或記憶體修正已失效。後續明確授權：slice 固定 `AllowedCPUs=8-11`，P1 兩服務各有 `VITEST_MAX_WORKERS=2`；P1 自行在 PR #1768 實作先讀該環境值、否則用 `os.availableParallelism()`。cpuset 不能讓舊 `os.cpus().length` 自動變成可用 worker 數。外層先依 README 排空、重套、讀回四核與兩個環境值，再通知 P1 用新 exact SHA 重跑；不在這個 repo 代改 P1。兩個長 job 各兩 worker 合計四個；單 job 可能較慢。若接近 P1 的 90 分鐘 Vitest 預算，依 README 調整管理工具常數至 3 並重新驗證，不能直接手補 drop-in。完整綠燈與新採樣仍是 ready 前門檻。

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

## Assistant 補充：P1 Chromium／WebKit 預裝與 sudo adapter

此項由 OPS Assistant 轉達 P1 Assistant 的需求（2026-11-17），不是新增本人裁示，不擋 P3／P4／OPS 上線。P1 本身先完成此節再上線；本票不改 P1 檔案。唯讀來源是 P1 `docs/runbooks/visual-regression-gate.md`、`config/ci-runner-migration.json`、`config/ci-webkit-packages.json`、`scripts/ci-webkit-package-preflight.py`，另核本 repo 的 `ci-control/sudo-deps-check.py` 及本機 P1 Playwright `dependencies.js` 的實際呼叫。

本機 P1 正本快照為 `c8575b21c7e0dbec4b9d92148a21d79d34f747be`。其 workflow／migration 檔仍有歷史 label 與 bootstrap 狀態；PD-35 的新路由由 P1 另票核對，不把這份舊快照說成已讀到 PD-35 候選。索引是 10/5 舊版且五個來源路徑沒有新鮮 coverage，因此本次直接讀來源，未建立或更新索引。

P1 提到的 39 個 WebKit 新增依賴已包含在目前 72 個 Chromium＋WebKit 聯集白名單。2026-11-17 12:43 台北的逐一 `dpkg-query` 實查為 **72 要求／72 已裝／0 缺件**；同一固定 72 名稱的 `apt-get -s --no-upgrade install -y --no-install-recommends` exit 0，結果 `0 upgraded, 0 newly installed, 0 to remove and 28 not upgraded.`。不更新 indexes、不安裝或升級那 28 個套件。manifest SHA256 必須仍是 `de2fd5e992fd78faefcdc398b1b8cd6beffc47e68f5bd5d6e4fcef450fb2c3f2`。

本次根碟可用 `30,017,806,336` bytes（約 28.0 GiB，brief 的約 29G 為先前快照），資料碟可用 `45,917,696,000` bytes；因缺件 0，套件安裝預期新增用量為 0。本次沒有實裝，所以沒有實裝後差值；外層執行前仍記錄 `df -B1`。若 live simulation 出現任何新增、升級、移除或與本次不同的 plan，停止 P1 的套件操作並留收據，不把舊 CI 機的 231 套交易套到開發機。P3／P4／OPS 不必等待 P1。

固定外層命令如下；本次只跑 `-s`，**因缺件 0，不執行實裝式**。確有缺件時先由外層核定新的固定交易與磁碟預算，再將同一命令的 `-s` 移除才是實裝；不能在 job 內執行。

```bash
ops21_p1_packages=(
  fonts-freefont-ttf fonts-ipafont-gothic fonts-liberation fonts-noto-color-emoji fonts-tlwg-loma-otf fonts-unifont
  fonts-wqy-zenhei gstreamer1.0-libav gstreamer1.0-plugins-bad gstreamer1.0-plugins-base gstreamer1.0-plugins-good libasound2t64
  libatk-bridge2.0-0t64 libatk1.0-0t64 libatomic1 libatspi2.0-0t64 libavif16 libcairo-gobject2
  libcairo2 libcups2t64 libdbus-1-3 libdrm2 libenchant-2-2 libepoxy0
  libevent-2.1-7t64 libflite1 libfontconfig1 libfreetype6 libgbm1 libgdk-pixbuf-2.0-0
  libgles2 libglib2.0-0t64 libgstreamer-gl1.0-0 libgstreamer-plugins-bad1.0-0 libgstreamer-plugins-base1.0-0 libgstreamer1.0-0
  libgtk-4-1 libharfbuzz-icu0 libharfbuzz0b libhyphen0 libicu74 libjpeg-turbo8
  liblcms2-2 libmanette-0.2-0 libnspr4 libnss3 libopus0 libpango-1.0-0
  libpangocairo-1.0-0 libpng16-16t64 libsecret-1-0 libvpx9 libwayland-client0 libwayland-egl1
  libwayland-server0 libwebp7 libwebpdemux2 libwoff1 libx11-6 libx264-164
  libxcb1 libxcomposite1 libxdamage1 libxext6 libxfixes3 libxkbcommon0
  libxml2 libxrandr2 libxslt1.1 xfonts-cyrillic xfonts-scalable xvfb
)
df -B1 / /mnt/data
sudo -n /usr/bin/apt-get -s --no-upgrade install -y --no-install-recommends "${ops21_p1_packages[@]}"
```

實裝式（本次不要執行）：

```bash
sudo -n /usr/bin/apt-get --no-upgrade install -y --no-install-recommends "${ops21_p1_packages[@]}"
df -B1 / /mnt/data
```

### adapter 不需要 sudoers

Playwright 的 `transformCommandsForRoot()` 在非 root 下尋找 PATH 裡的 `sudo`，然後呼叫 `sudo -- sh -c 'apt-get update && apt-get install -y --no-install-recommends ...'`。本 repo 保留的 adapter 只解析這個固定形狀、核對 72 名稱白名單，再對每個名稱執行 `/usr/bin/dpkg-query`。它不執行傳入的 shell、不執行 apt-get、不呼叫真 sudo，也不變成 root；不需要、也不要新增 sudoers 條目。`NoNewPrivileges=yes` 與 ghrunner 無 sudo 的設計維持。

目前 runner 的 PATH 已以 `/opt/gh-runner-tools/bin` 開頭，但尚未安裝 adapter。外層須把既有受審 adapter 與固定 manifest 放到家目錄以外的 root 保護位置，再以 root 擁有的 `sudo` 替身接上 PATH；不替換 `/usr/bin/sudo`。先讀回 `/opt/jcv-ci`、`/opt/gh-runner-tools` 及所有 parent 的真 owner／mode，要求 root 擁有、ghrunner 與其他非 root 無寫入權。若目錄有未知原件或非 root 可改寫，停止，不自動 chown／覆蓋。缺的目錄才用 `install -d -o root -g root -m 0755` 建立。現有 helper、manifest 或 shim 任一存在時先比對來源，不覆寫不同內容。

來源指紋：adapter SHA256 `d9980e06ef6a865fd00f296e8c7cbe94dc132039e835bbfce839705f1d86867d`；manifest SHA256 如上。先核對來源與空目的地，才由外層執行以下安裝，不在 worker 執行：

```bash
set -e
sha256sum -c <<'OPS21_HASH'
d9980e06ef6a865fd00f296e8c7cbe94dc132039e835bbfce839705f1d86867d  ci-control/sudo-deps-check.py
de2fd5e992fd78faefcdc398b1b8cd6beffc47e68f5bd5d6e4fcef450fb2c3f2  /home/chenkuichen/app/test/config/ci-webkit-packages.json
OPS21_HASH
for ops21_dir in /opt /opt/jcv-ci /opt/gh-runner-tools /opt/gh-runner-tools/bin; do
  test ! -L "$ops21_dir"
  if [ ! -e "$ops21_dir" ]; then
    sudo -n install -d -o root -g root -m 0755 "$ops21_dir"
  fi
  test -d "$ops21_dir"
  test ! -L "$ops21_dir"
  stat -c '%u %g %a %n' "$ops21_dir"
  test "$(stat -c '%u:%a' "$ops21_dir")" = 0:755
done
test ! -e /opt/jcv-ci/sudo-deps-check.py
test ! -L /opt/jcv-ci/sudo-deps-check.py
test ! -e /opt/jcv-ci/packages.json
test ! -L /opt/jcv-ci/packages.json
test ! -e /opt/gh-runner-tools/bin/sudo
test ! -L /opt/gh-runner-tools/bin/sudo
sudo -n install -o root -g root -m 0755 ci-control/sudo-deps-check.py /opt/jcv-ci/sudo-deps-check.py
sudo -n install -o root -g root -m 0644 /home/chenkuichen/app/test/config/ci-webkit-packages.json /opt/jcv-ci/packages.json
sudo -n install -o root -g root -m 0755 /dev/stdin /opt/gh-runner-tools/bin/sudo <<'OPS21_SHIM'
#!/bin/sh
exec /usr/bin/python3 -I /opt/jcv-ci/sudo-deps-check.py "$@"
OPS21_SHIM
sudo -n stat -c '%u %g %a %n' /opt/jcv-ci/sudo-deps-check.py /opt/jcv-ci/packages.json /opt/gh-runner-tools/bin/sudo
```

上述 block 失敗即停；已存在目錄只接受 root 0755，不改其 owner／mode，缺的才建立，任何 symlink（含 dangling symlink）都拒絕。PATH 前綴是五個 runner 共用，但此替身始終不提權，其他 repo 也無法透過它做 root 操作。下列四條由外層各用獨立命令呼叫、以 ghrunner 真 UID 驗收，不共用上一段的 `set -e`；成功與拒絕都要分別留原始 exit code：

```bash
sudo -n -u ghrunner /opt/gh-runner-tools/bin/sudo -- sh -c 'apt-get update && apt-get install -y --no-install-recommends libgtk-4-1 libwoff1'
sudo -n -u ghrunner /opt/gh-runner-tools/bin/sudo id
sudo -n -u ghrunner /opt/gh-runner-tools/bin/sudo -- sh -c 'apt-get update && apt-get install -y --no-install-recommends ops21-unapproved-package'
sudo -n -u ghrunner /usr/bin/sudo -n -l
```

第一條預期 exit 0，輸出 `no root job privileges`；後三條預期非零。最後一條特別指定真 `/usr/bin/sudo`，避免被 PATH 替身影響。仍須跑 `manage.py inspect --apply` 的家目錄 DENIED 與共同 slice，並由 P1 自己驗證新 label 的 daily-waiting job。OS 套件齊全與 adapter 靜態可接上，都不等於 P1 視覺 freeze、兩 browser 比較或 CI 已通過。本票原生三庫驗收可先走，這裡只有唯讀套件收據，adapter 安裝／ghrunner 實跑與 P1 job 尚待證明。
