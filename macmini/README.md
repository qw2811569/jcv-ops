# Mac mini 開發環境安裝包

照這三步做：①貼這一行 ②依序登入下面這幾個帳號 ③跑 check 看基本工具、GitHub 和專案是否全部 PASS。這套安裝包只做開發準備。這次在 Linux 驗了腳本，**還沒有在真 Mac 上跑過**。

## ① 貼一行安裝

用瀏覽器打開 [jcv-ops](https://github.com/qw2811569/jcv-ops)，從 `main` 按 **Code → Download ZIP**。把 ZIP 解壓到「下載項目」，確認有 `jcv-ops-main/macmini` 資料夾。這一步需要有該 repo 存取權的 GitHub 帳號。

打開 Mac 的「終端機」，貼這一行。

```bash
bash "$HOME/Downloads/jcv-ops-main/macmini/bootstrap.sh" && . "$HOME/Downloads/jcv-ops-main/macmini/activate.sh"
```

Apple 跳出安裝視窗時按「安裝」，等它結束再回終端機按 Enter。Homebrew 若要求 Mac 密碼，在終端機輸入就好，畫面不會顯示字元。Herdr 第一次開啟時，也等視窗出現後回終端機按 Enter。中途若取消或網路斷線，重貼同一行，已裝好的工具會跳過。想先看命令，可以在 `bootstrap.sh` 那段加 `--dry-run`，並省略 `&&` 後面的載入指令。

`activate.sh` 讓目前的終端機找得到工具，並選用 Node 24.13.1。新開視窗時，在步驟③完成之後可貼 `. "$HOME/app/jcv-ops/macmini/activate.sh"`。第一次先用目前這個視窗完成下列步驟。

## ② 帳號由你在 Mac 上登入

**不要從開發機複製任何登入檔或密鑰。** 每個帳號都在 Mac 重新登入。Mac 上的登入只用於你有權限的開發工作。

- **GitHub**　貼 `gh auth login --hostname github.com --git-protocol https --web`，在瀏覽器完成授權。如果詢問是否讓 Git 使用這個登入，選 Yes。
- **Codex**　貼 `codex login`，在瀏覽器用你的 ChatGPT 帳號登入。第一次在 Codex 看到 Shepherdr 問答卡 hook 的信任提示時，確認來源後接受。若 Codex 顯示 hooks 未啟用，貼 `codex features enable hooks` 後重開。
- **Claude Code**　貼 `claude`，按畫面指示登入。已經開到輸入畫面時，可打 `/login`。
- **Pi 的模型供應端**　貼 `pi`，輸入 `/login`，選你有權用的模型供應端並在瀏覽器授權。
- **Google Cloud**　從 [Google Cloud CLI 官方頁](https://cloud.google.com/sdk/docs/install-sdk#mac) 選 macOS ARM64，照頁面解壓、執行 `install.sh`，再貼 `gcloud auth login`。它另行安裝，專案和權限依原工作規則選擇。
- **Google Drive**（有任務需要才登入）　在 Mac 開 [Google Drive](https://drive.google.com/)，選有該資料夾權限的帳號。
- **Notion**（有任務需要才登入）　在 Mac 開 [Notion](https://www.notion.so/login)，進有該頁面權限的工作區。

## ③ 下載專案並核對 PASS

在同一個終端機貼下列命令。它會把五個 repo 下載到 `~/app`，並建立三個原有的中文入口。若已有專案，腳本會保留當前分支和本機修改。

```bash
bash "$HOME/Downloads/jcv-ops-main/macmini/clone-repos.sh" && bash "$HOME/app/jcv-ops/macmini/check.sh"
```

若 `~/app/jcv-ops` 已有較舊的 checkout，可從下載的安裝包跑檢查。

```bash
bash "$HOME/Downloads/jcv-ops-main/macmini/check.sh"
```

`PASS` 旁會顯示版本、分支、記憶體或剩餘磁碟。基本項目出現 `MISSING` 時，依該行補裝、登入或核對分支，再跑一次。GitHub 登入會放在最後查，需要連網。若你已經在做事的分支，請先確認手上的修改，檢查只會回報分支差異。

| 放在哪裡 | GitHub repo | 預設分支 | 中文入口 |
| --- | --- | --- | --- |
| `~/app/test`（持倉看板） | `qw2811569/portfolio-dashboard` | `main` | `~/app/持倉看板` |
| `~/app/jcv-podcast` | `qw2811569/jcv-podcast` | `migration/podcast-standalone-20261007` | `~/app/韭菜之聲` |
| `~/app/jcv-courses` | `qw2811569/jcv-courses-v2` | `migration/standalone-20261007` | `~/app/課程與互動教學` |
| `~/app/jcv-self-media` | `qw2811569/jcv-self-media` | `main` | 直接用原目錄 |
| `~/app/jcv-ops` | `qw2811569/jcv-ops` | `main` | 直接用原目錄 |

P2 已封存，安裝包只下載表內五個專案。

## Herdr 和 Shepherdr 怎麼開

在同一個終端機貼 `herdr-app` 開 Herdr，再按 `Ctrl+Shift+L` 選 Shepherdr 版面。安裝包會走 Shepherdr 官方安裝器，裝好 `herdr-task`、`herdr-artifact`，以及把 Claude Code／Codex 的權限問題送到面板的問答卡設定。

開機登入後，Mac 會自動啟動任務面板的背景服務，Herdr 視窗由你手動打開。Podcast、IMAP 和監控排程留在原處。這個背景服務的名稱是 `dev.shepherdr.service`。`check.sh` 會確認服務已載入和兩套問答卡都有安裝紀錄，並用安裝前的 LaunchAgent 檔名清單找出其他新項目。若你另外裝了會開機啟動的軟體，清單也會顯示它，請依檔名確認來源。

`gcloud` 另行安裝，缺少它時基本檢查仍可通過。Herdr 的實際派工、手機驗收及 task browser 要等你在 Mac 完成第一次小任務才算驗過。 [Shepherdr 3.1.44 安裝說明](https://github.com/eliasstravik/shepherdr/blob/v3.1.44/docs/install.md)

## 已知限制

- Shepherdr 自動安裝只適用新機。這套安裝包已完成的安裝可以重跑並跳過。若已有 Claude Code 設定、Codex 問答卡設定或同名背景服務檔，安裝會先停下來。請保留原檔，依畫面向 Assistant 確認後再補裝。
- Shepherdr 固定使用 3.1.44，檢查會比對版本、官方服務程式指紋和問答卡安裝紀錄。已有其他版本或安裝中途留下檔案時，請依 `MISSING` 或 `WARN` 的提示核對。問答卡能否在登入後出現在面板，仍要在 Mac 試一次。
- 「服務已載入」表示 macOS 已登記這個背景服務。服務是否有回應，要打開 Herdr 跑一次小任務才知道。檔案指紋只比對官方服務程式。若你手動改過背景服務檔內的 `PATH` 或其他設定，還要核對那份設定。
- 若另外安裝並登入 Tailscale，Shepherdr 可能會把自己的網頁分享給該私人網路。要開啟手機驗收前，請先確認分享位置。

## 16 GB 怎麼開工

先開 1 個施工 worker（改檔和跑測試）加 1 個短程唯讀 reviewer（看差異和回報）。瀏覽器、大型 Node build、ASR（語音轉文字）一次只開一組。若活動監視器的記憶體壓力持續黃或紅，先退回一組。平常開新終端機用 Node 24.13.1。要對照 P1 舊流程或 RS／OPS 的 CI，可在該視窗貼 `fnm use 20` 或 `fnm use 22`。版本依據見 [來源與版本](sources.md)。

## 哪些現成指令先留在 Linux

- Mac 家目錄一般在 `/Users`。寫死 `/home/chenkuichen` 或 `/mnt/data` 的入口，需要先確認資料和程式要去哪裡找檔。
- APP-39 的角色入口 `~/.local/share/jcv-skill-launcher/bin/launch` 綁開發機的工具、repo 和角色清單。APP-41 的 `bin/review-check` 用 Linux 的 bubblewrap 把測試關在隔離範圍，AppArmor 會影響它的執行權限。Mac 上先做唯讀審查，需這套隔離的檢查交 Linux 跑。
- macOS 和 Linux 的命令選項有差異。Linux 腳本的 `stat -c`、`date -d`、`sed -i`、`readlink -f` 要對照 Mac 工具的版本和選項。Linux 的 systemd unit、`/proc`、`flock` 也要逐一檢查。Mac 管理常駐服務用 launchd，本機工作維持手動啟動。
- Mac 預設磁碟通常不分檔名大小寫。只差大小寫或 Unicode 字形編碼的路徑，可能變成同一路徑。本輪查了五個 repo 的本機 Git 索引，未找到這兩種撞名。後續分支要各自核對。

| 專案 | 先核這幾個已查到的檔案 |
| --- | --- |
| P1 持倉看板 | `scripts/lib/main-ci-safety.mjs` 讀 Linux 的 `/proc`，也用 `flock`。 `deploy/install-https.sh` 用 `stat -c`，`scripts/vm-atomic-deploy.sh` 用 `readlink -f`。 |
| P3 韭菜之聲 | `deploy/systemd-user/jcv-podcast-drive-feed.service` 綁 Linux 的 Node 路徑與帳號，`deploy/drive-feed-install.md` 的部署例子用 `/mnt/data`。`podcast/tools/drive-cycle.py` 有寫死的正式路徑。 |
| P4 課程 | `scripts/imap/run-development.sh` 和 `scripts/imap/install-development-timers.sh` 綁開發機的路徑，另有 `flock` 或 systemd。 `docs/ops/dev-vm-p4/scheduled/v34-staging/run.sh` 固定在 `/mnt/data`。 |
| RS 研究 | `research/experiments/2026-11-harness-r1/isolation/check-ephemeral.py` 寫死 Linux Codex 路徑。 `research/experiments/2026-11-harness-r1/rs11/full-claude.py` 用 `/proc` 和固定 repo 路徑。 `podcast/tools/post-close-trigger.sh` 已有兩端的日期寫法可參考。 |
| OPS 維運 | `tools/dev-boot.py` 讀 `/proc` 並呼叫 `systemctl`，`autosync/sync.py` 綁舊機家目錄。 `maintenance/systemd/jcv-herdr-recovery.service` 只適用 Linux。 |

上表留作移機點名用。先從一般開發、單元測試和小任務開始，正式服務、排程和 runner 維持原管理方式。
