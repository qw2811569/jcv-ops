# 安裝來源與版本查核

2026-11-20 從 `jcv-code-dev` 唯讀盤點。版本是當天的開發機讀值，Mac 裝箱以官方支援為準。有發行檔代表可取用 Apple Silicon 版本，安裝、登入和工作流仍待本人在實機驗證。

| 工具 | 開發機上查到的來源及版本 | Apple Silicon 裝法 |
| --- | --- | --- |
| Xcode Command Line Tools、Homebrew | 開發機是 Linux。 | Apple 的 `xcode-select --install`，再跑 Homebrew 官方安裝器。 [Apple 說明](https://developer.apple.com/documentation/xcode/installing-the-command-line-tools) · [Homebrew 安裝說明](https://docs.brew.sh/Installation) |
| Bash、Git、jq、ripgrep | Ubuntu 套件 `bash 5.2.21-2ubuntu4`、`git 1:2.43.0-1ubuntu7.4`、`jq 1.7.1-3ubuntu0.24.04.2`、`ripgrep 14.1.0-1`。 | 使用 Homebrew 的公式，由 `Brewfile` 一起裝。 [Homebrew Bundle](https://docs.brew.sh/Brew-Bundle-and-Brewfile) |
| GitHub CLI | `/usr/bin/gh`，dpkg 套件和 `gh --version` 都是 2.95.0。 | `brew install gh`。 [GitHub CLI 安裝說明](https://github.com/cli/cli#installation) · [Homebrew gh](https://formulae.brew.sh/formula/gh) |
| Node、npm、版本管理 | Node v24.13.1 放在 `~/.local/share/node-v24.13.1-linux-x64/bin/node`，路徑是 Linux x64 的解包目錄。npm 11.8.0 由 `~/.local/bin/npm` 指向 `~/.local/lib/node_modules/npm`。PATH、常用版本管理器目錄與 dpkg 都沒有找到現用的 Node 版本管理器。 | `brew install fnm`，再用 fnm 安裝 Node 20、22、24.13.1。 [fnm 安裝說明](https://github.com/Schniz/fnm#homebrew) · [Node v24.13.1 ARM64 發行檔](https://nodejs.org/dist/v24.13.1/) |
| Python | `/usr/bin/python3` 指向 `/usr/bin/python3.12`。CLI 為 Python 3.12.3，dpkg 的 `python3.12` 為 `3.12.3-1ubuntu0.17`。 | jcv-ops 正式程式固定用 `/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14`。掛載 SSD 的工具仍用系統 Python。Brewfile 另裝 `python@3.13`，供新機安裝時檢查 Shepherdr。有套件依賴就依 repo 用該版本建 venv，也就是專案自己的 Python 套件環境。 [Homebrew Python 3.12](https://formulae.brew.sh/formula/python@3.12) · [Homebrew Python 3.13](https://formulae.brew.sh/formula/python@3.13) |
| Claude Code | `~/.local/bin/claude` 指向 `~/.local/share/claude/versions/2.1.328`，CLI 為 2.1.328。 | Anthropic 文件列 macOS ARM64，可用 `brew install --cask claude-code`。 [Claude Code 安裝說明](https://code.claude.com/docs/en/setup) |
| Codex | npm 套件 `@openai/codex`，`~/.local/bin/codex` 指向該套件的 JS 入口。套件及 CLI 為 0.167.2。 | OpenAI 列有 `codex-aarch64-apple-darwin.tar.gz`，也支援 `brew install --cask codex`。 [Codex CLI](https://github.com/openai/codex#quickstart) |
| Pi | npm 套件 `@earendil-works/pi-coding-agent`，`~/.local/bin/pi` 指向該套件的 JS 入口。套件及 CLI 為 1.5.2，Node 要 ≥22.19.0。 | Pi 支援 macOS ARM64，可用官方的 npm 裝法 `npm install -g --ignore-scripts @earendil-works/pi-coding-agent`。這裡把 npm 工具裝到 `~/.local/bin`。 [Pi 上游說明](https://github.com/earendil-works/pi#quick-start) |
| Moli | `~/.local/bin/moli` 是 Linux x86-64 ELF，CLI 為 1.1.19。開發機的 Moli skill 指向上游 release 安裝器，本輪能核對 CLI 與發行檔，無法從這個單一 binary 還原當初下載命令。 | 同版官方安裝器有 Darwin arm64 分支，GitHub release 有 `moli-aarch64-apple-darwin.tar.gz`。腳本同時固定安裝器和發行檔目錄為 v1.1.19。 [Moli v1.1.19](https://github.com/lexmount/moli/releases/tag/v1.1.19) |
| Herdr Core、`hc` | `~/.local/bin/hc` 指向同目錄的 `herdr-core`，是 Linux x86-64 ELF。讀到 `hc 0.1.20`，上游發行位址也見該 binary 字串。 | Herdr 官方有 macOS aarch64 版。腳本固定 Core 安裝器的官方 Git 提交與下載內容 SHA256，只在缺少 Core 時執行。若只是少了 `hc`，補上指向現有 Core 的命令入口。 [參照的官方安裝器](https://github.com/herdrdev/herdr-core/blob/142356e417f73941723a395720aae3aa42ec43d1/distribution/install.sh) |
| Herdr App | 這台開發機只從 PATH 找到 Core 與 Shepherdr helpers，沒有讀到 `herdr-app` 的版本。 | 官方有 Apple Silicon App。Mac 安裝器把 App 放進 `~/Applications`，另在 `~/.local/bin` 建入口。安裝器固定官方 Git 提交與下載內容 SHA256。 [Herdr 下載頁](https://herdr.dev/download/) · [參照的官方安裝器](https://github.com/herdrdev/herdr-app/blob/4cff5791364ab77532c0a6965019fe7bc3df1ce4/distribution/install.sh) |
| Shepherdr、`herdr-task`、`herdr-artifact` | `~/.local/bin/herdr-task` 是 Python zipapp，`herdr-artifact` 是連往 `~/.local/share/herdr/artifacts/bin/herdr-artifact` 的 Python 腳本。兩支的 `--version` 都回 `1`，這是 CLI 自報的數字，無法據此判定本機 Shepherdr 整套的發行版本。上游查到 `v3.1.44`。 | 上游支援 macOS。固定 v3.1.44 的提交 `20bb479325dcdc2e61e90e44d2c718454014194d`，用官方安裝器安裝 helpers、問答卡 hooks 和唯一允許的背景服務 `dev.shepherdr.service`。先在暫存家目錄執行上游的 Bun 網頁建置命令，再讓官方安裝器沿用已建好的網頁。 [v3.1.44 發行頁](https://github.com/eliasstravik/shepherdr/releases/tag/v3.1.44) · [上游安裝程式](https://github.com/eliasstravik/shepherdr/blob/v3.1.44/bin/shepherdr#L594) |
| Bun | 用於 Shepherdr 網頁與背景服務。 | Bun 官方列有 macOS ARM64 版本，透過 `brew install oven-sh/bun/bun` 安裝。 [Bun 安裝說明](https://bun.com/docs/installation) |
| gcloud | 開發機入口為 Snap 的 `/snap/bin/gcloud`，套件中繼資料版本為 594.0.0。 | Google 提供 `google-cloud-cli-darwin-arm.tar.gz`，本人按官方步驟安裝和登入。 [Google Cloud CLI 安裝說明](https://cloud.google.com/sdk/docs/install-sdk#mac) |

## Repo 版本依據

遠端 URL 由五個本機 `git remote get-url origin` 讀出，預設分支用共用環境 revision 139 和 GitHub repo metadata 交叉核對，記在 [repos.tsv](repos.tsv)。P1、P3、P4 以原有三條中文 symlink 為準。共用環境檢查由 Assistant 於 2026-11-20 16:08（台北）在開發機外層執行，回報 exit 0、revision 139、state SHA256 `bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba`。

| Repo | 讀到的版本來源 |
| --- | --- |
| P1 | `.github/workflows/ci.yml` 用 Node 20，`ci-hosted-fallback.yml` 用 22。 |
| P3 | `package.json` 要 Node ≥22，`podcast-ci.yml` 用 24.13.1 和 Python 3.12，另一個工作用 Python 3.13。 |
| P4 | `package.json` 要 Node ≥22，`p4-ci.yml` 和 `imap-market-migration.yml` 用 Node 24。 |
| RS | `package.json` 要 Node ≥22，`ci.yml` 用 22。 `.python-version` 的 3.9.6 隨 ASE／Innolux 舊研究重播提交加入，RS 的 Node CI 未把它設成 Python 要求。重播那份舊研究前另按它的來源核對 Python。 |
| OPS | `.github/workflows/check.yml` 用 Node 22，分別跑 Python 3.14（`check`）和 3.9（`check-3.9`）。CD 要求兩項都通過。 |

P1、P3、P4、RS 的 npm 鎖檔格式都是 v3。Node 20 留給 P1 的舊 CI 對照，日常開發用 Node 24.13.1。Herdr 的 shell 安裝器固定到上表的查核版本，App／Core 發行包由官方清單選定，再由安裝器驗證下載內容。

Shepherdr 背景服務檢查會比對安裝後的 `service/main.ts`。固定版本原件的 SHA256 是 `c2c0e25fab7704288830ff01ea7c5ec9cf8a0402e9da316da7139d7315f93a80`。 [上游 service/main.ts](https://github.com/eliasstravik/shepherdr/blob/20bb479325dcdc2e61e90e44d2c718454014194d/service/main.ts)
