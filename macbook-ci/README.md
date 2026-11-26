# 這是什麼
這是一個在 MacBook Pro 上運行的 GitHub Actions CI 環境，透過 Lima 虛擬機實作。

# 架構
- **虛擬機 (VM)**: 使用 Lima 2.3.0 VZ Linux (Ubuntu 24.04 ARM64)。
- **配置**: 8 CPU, 8 GiB RAM, 60 GiB 磁碟。原本 16 GiB，但 VM 內平常只用約 1 GiB，其餘被拿去當檔案快取；加上本機 Gemma 模型約 16 GB，32 GB 的 Mac 被吃滿、swap 用到 24 GB。2026-11-23 降為 8 GiB 後，Gemma 產生速度由 36 提高到 52 tok/s。
- **啟動方式**: 透過 launchd agent `io.lima-vm.autostart.jcv-mac-ci` 在登入時自動啟動。
- **環境**: `LIMA_HOME=~/ci-mac/lima`，使用 `~/ci-mac/tool/bin/limactl` 管理。
- **網路與存取**: VM 與 Mac 之間無資料夾掛載 (folder mounts) 與回環網路 (loopback)，因此 CI 無法直接存取 Mac 本機檔案。
- **時區**: `Asia/Taipei` (與舊開發機一致，確保 `jcv-courses` 測試正常)。
- **工具**: 系統已預裝 `ffmpeg`。

# Runner 一覽
所有 Runner 版本均為 `actions runner 2.338.2 linux-arm64`。

| Runner 名稱 | 標籤 (Labels) | 路徑 |
| :--- | :--- | :--- |
| `jcv-mac-ci-jcv-ops` | `self-hosted`, `jcv-mac-ci` | `/home/runner/actions-runner` |
| `jcv-mac-ci-jcv-courses` | `jcv-code-dev-ci`, `jcv-ci-1`, `p4`, `jcv-mac-ci` | `/home/runner/runner-jcv-mac-ci-jcv-courses` |
| `jcv-mac-ci-jcv-podcast` | `jcv-code-dev-ci`, `jcv-ci-1`, `jcv-podcast`, `jcv-mac-ci` | `/home/runner/runner-jcv-mac-ci-jcv-podcast` |
| `jcv-mac-ci-jcv-self-media` | `jcv-code-dev-ci`, `jcv-mac-ci` | `/home/runner/runner-jcv-mac-ci-jcv-self-media` |
| `jcv-mac-ci-portfolio-dashboard` | `jcv-code-dev-ci`, `jcv-mac-ci` | `/home/runner/runner-jcv-mac-ci-portfolio-dashboard` |
| `jcv-mac-ci-portfolio-dashboard-2` | `jcv-code-dev-ci`, `jcv-mac-ci` | `/home/runner/runner-jcv-mac-ci-portfolio-dashboard-2` |
| `jcv-mac-ci-jcv-agent-bridge` | `jcv-code-dev-ci`, `jcv-mac-ci` | `/home/runner/runner-jcv-mac-ci-jcv-agent-bridge` |

# 日常操作
先在 Mac 終端機設定（每次開新視窗都要）：

```
export LIMA_HOME=~/ci-mac/lima
export PATH=~/ci-mac/tool/bin:$PATH
```

- **列出所有虛擬機**: `limactl list`
- **進入虛擬機終端**: `limactl shell jcv-mac-ci`
- **檢查 Runner 狀態**: 在 VM 內執行 `systemctl list-units 'actions.runner*'`
- **Runner 服務名稱規則**: `actions.runner.qw2811569-<repo>.<runner 名稱>.service`
- **重啟 Runner**: 在 VM 內執行 `sudo systemctl restart <unit>` (例如 `sudo systemctl restart actions.runner.qw2811569-jcv-ops.jcv-mac-ci-jcv-ops.service`)
- **建立新 Runner**: `~/ci-mac/add-runner.sh <repo> <runner 完整名稱> <標籤,逗號分隔>`，例如 `~/ci-mac/add-runner.sh jcv-ops jcv-mac-ci-jcv-ops-2 jcv-mac-ci`

# 常見問題
- **Checkout 逾時**: 由於 Mac 連向 GitHub 的網路較慢 (~1-2 MB/s)，大型專案已預先在 `~/ci-mac/seed` 進行 clone 並複製到 Runner 的 `_work` 資料夾。若 Runner 的 `_work` 被刪除，應使用 seed 資料夾進行重建 (re-seed) 以避免 checkout 逾時。
- **時區問題**: VM 時區固定為 `Asia/Taipei`。
- **權限**: Runner 使用者在 VM 內擁有 `passwordless sudo` 權限，可用於執行 `apt` 或 `playwright install --with-deps`。

# 這個資料夾的檔案
- `setup-vm.sh`、`add-runner.sh`：建 VM、註冊 runner（VM 設定取自 `macbook-pilot/lima.yml`，原本從 `/Users/Shared/ops39-kit.*` 讀，重建時改指到本 repo 的 `macbook-pilot/`）。
- `watch-runs.sh`、`wait-run.sh`：等 CI 跑完並列出每個 job 的結果與 runner。
- `sync-dev-data.sh`、`sync-mnt-data-tar.sh`、`rsync-excludes.txt`、`home-filter.args`、`build-index.py`：把開發機資料增量複製到 Mac 的 `~/jcv-archive`（可中斷、重跑即續傳），並產生 `INDEX.md` 索引。順序：家目錄的憑證與工具設定（`~/.ssh`、`~/.gnupg`、`~/.config`、`~/.claude`、`~/.codex` 等）→ `~/app`（不含 .git、worktree）→ `~/.local` 資料 → `/mnt/data` → `~/app` 的 `.tmp`。原始 AI 對話紀錄不複製（精華已抽到 `/mnt/data/conversation-digest`，隨 `/mnt/data` 一起複製）。macOS 內建 openrsync 開 `-z` 長時間傳輸會卡死，所以不壓縮；`/mnt/data` 約 10 萬個小檔，逐檔 rsync 太慢（約 70KB/s），改由 `sync-mnt-data-tar.sh` 用 ssh + tar + zstd 整包串流（第一次 16GB 約 22 分鐘；之後只傳上次成功後有變動的檔案，用 `~/jcv-archive/.mnt-data-last-sync` 記時間，`FULL=1` 強制整包；`/mnt/data/ollama` 可重新下載，排除）；`lost+found` 只有 root 可讀，排除。**憑證會一起複製**（只排除 node_modules 與快取），所以 `~/jcv-archive` 必須維持 `chmod 700`，不可上傳或分享。
- `daily-sync.sh`、`install-daily-sync.sh`：每天 03:30 由 launchd 自動跑一次 `sync-dev-data.sh`（Mac 睡著就醒來後補跑）。若上一輪或它的備份子程序仍在執行，會保留鎖、記錄原因並以 `75` 結束；如果是殘留鎖（含舊版空鎖），會記錄並移除，再繼續備份。紀錄在 `~/jcv-archive/logs/`，保留 30 天。新 Mac 先手動完整同步一次，再跑 `install-daily-sync.sh`。開發機上的測試用 socket 檔（`oracle/socket`、`root.sock`）無法複製，已排除。
- `jcv-backup-refs.sh`：在開發機上執行，把沒推上 GitHub 的分支、stash、未提交變動推到各 repo 的 `refs/backup/...`（不改任何分支，跳過疑似密碼與 >20MB 檔）。還原：`git fetch origin 'refs/backup/<名稱>/*:refs/remotes/backup/*'`。

升級 `daily-sync.sh` 前，請等舊版備份及其子程序全部結束，再將新版複製到 `~/jcv-archive/daily-sync.sh`。舊版仍在跑時不要手動啟動新版：新版無法分辨舊版仍持有的空鎖和殘留空鎖。
