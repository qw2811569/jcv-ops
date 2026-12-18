# JCV 維運工具

共用 Herdr 規則與 review-policy 的維護入口見 [workflow/README.md](workflow/README.md)；遷移只搬原件，不改各 repo 已安裝的規則文字。該頁的 `--installation` 驗收指令在來源切換後才應 PASS；切換前後收據、讀者與還原限制見 [遷移紀錄](docs/herdr-source-migration.md)。檢查仍用 `python3 -B scripts/check.py`。

維運工具的原始碼現在集中在私人 [qw2811569/jcv-ops](https://github.com/qw2811569/jcv-ops)，之後 P2 封存仍可維護。維運服務仍使用原有位置的工具與 timer（定時執行工作）；共用 Herdr 規則另外依下列入口使用固定版本來源。

| 目錄 | 放什麼 | 狀態 / 安裝位置 |
|---|---|---|
| `macmini/mount/` | mac-mini 外接 SSD 掛載腳本（Telegram 告警＋`jcv-imap-recovery` 紀錄）、部署手冊與隔離測試 | 現役（內碟 `~/.local/libexec/jcv/mount-jcv-projects.sh`） |
| `macmini/toolchains/` | SSD 固定版 Node 工具鏈唯讀／冪等建置腳本與跨專案 Node＋Python 換版 Checklist | 現役（`/Volumes/JCV-Projects/runtime/_toolchains/node-v24.13.1`） |
| `macmini/prod-watch/` | mac-mini 正式機唯讀健康巡檢、Telegram 告警與部署手冊 | 現役（`/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/`） |
| `macmini/cd-puller/` | mac-mini 拉取式 CD 通用部署引擎、契約驗證器、試點 wrapper 與操作卡（CD-0） | 已交付程式與離線測試（待 48 小時 `--dry-run` 與 CD-1、CD-2、CD-4、CD-5 導入；CD-3 已註銷） |
| `shared-context/` | 環境說明產生器與獨立測試 | `~/.config/jcv-development/shared-context.py` |
| `autosync/` | （舊 Linux GCP 時期）開發機自動同步、正式端接收器、operator 與測試 | **已退役（Deprecated）**：詳見 [`autosync/DEPRECATED.md`](autosync/DEPRECATED.md)（原 `~/.config/jcv-development/autosync/`） |
| `tools/` | `dev-cache-clean.py`（快取維護）與已退役的 `dev-boot.py`（Linux GCP 開機復原） | `dev-boot.py` **已退役（Deprecated）**：詳見 [`tools/DEPRECATED.md`](tools/DEPRECATED.md) |
| `maintenance/` | 既有環境說明拆頁工具、測試及歷史說明 | `~/.config/jcv-development/maintenance/` |
| `ci-control/` | （舊 Linux GCP 時期）CI 按需喚醒、guest 控制及 runner 登記程式 | **已退役（Deprecated）**：詳見 [`ci-control/DEPRECATED.md`](ci-control/DEPRECATED.md)（原 `~/.local/share/jcv-ci-control/`） |
| `ci-runner/` | （舊 Linux GCP `jcv-code-dev` 時期）Linux systemd 自架 runner 管理工具 | **已退役（Deprecated）**：詳見 [`ci-runner/DEPRECATED.md`](ci-runner/DEPRECATED.md) |
| `workflow/` | 共用 Herdr 規則與 review-policy 原件 | `~/.config/jcv-workflow/sources/jcv-ops/<commit>/` |
| `docs/` | 原始審查文件、歷史對照與收錄清單 | 只供閱讀，不安裝 |

`maintenance/` 是歷史維護程式，含有當時的絕對路徑與輸入假設，不能直接重跑。`p1-parallel/` 來源只剩 Python 快取，沒有原始碼可收；沒有把快取當成程式還原。

## 開發與檢查

使用 Python 3.14（仍相容 3.9）、Bash 與 Node.js 22。以下檢查只在暫存目錄使用隔離測試資料，不需要 GCP、GitHub 登入或機器上的環境 profile：

```sh
python3 -B scripts/check.py
```

它會檢查所有 Python、shell、JavaScript 程式的語法，跑 `ci-control/test_ci_control.py` 的離線需求偵測／清理測試、`shared-context/shared-context.test.py` 的環境產生器測試，以及 autosync 的原子交換／衝突拒絕／重試測試。CI 控制測試使用假的 GitHub 回應及暫存 cgroup／scratch；P3／P4 拒絕測試另載入無副作用的 lane 模組，並隔離主控制器的雲端、serial 呼叫。GitHub Actions 使用 `ubuntu-latest` 託管 runner，不接 `jcv-ci-1`。

唯讀比對 repo 與現役檔：`python3 -B scripts/drift-check.py`；加 `--json` 輸出機器可讀結果。
依 `docs/source-files.tsv` 的路徑與 SHA-256（檔案指紋）判斷一致、單側／兩側已改或檔案不見，不展開萬用字元、不安裝或寫檔。
全部一致回傳 0，有走樣或檔案無法讀取回傳 1，表格讀不到或格式錯誤回傳 2；兩邊都不見時優先列 repo 檔不見，JSON 保留兩側狀態。
`scripts/check.py` 只跑暫存資料的 drift 單元測試，不會比對機器上的現役檔，所以沒有現役檔的 GitHub runner 也能執行。

原始 autosync 的 WebSocket 測試仍保留現役絕對路徑，依賴 P1 的 `node_modules/ws`；其他歷史測試需要未納入 Git 的 profile 或 receipts，所以不放進可攜的預設檢查。P2 的 launcher 載入與派工測試由 P2 負責；新 repo 直接測 `compose` CLI 的相同內容、更新與拒絕行為，不假裝驗證各產品的 launcher。

P3／P4 VM lane 已依 OPS-8 永久停用，包含舊 P4 wake 入口；公開庫即使排到 self-hosted 工作，也不會由 host 控制器喚醒或重新登記。開發端登記 wrapper 是指紋錨點／未來部署範本，CI guest wrapper 未重新部署，不能把 host 測試當成 guest 證據。P1／P2 保留原路由。操作與公開前待辦見 [P3／P4 安全前置](docs/p3-p4-public-prereqs.md)。

### PR 是否跟上 base 分支

`up-to-date` 只在 `pull_request` 執行。它抓取當下最新的 base 分支，檢查該版本是否為 PR head 的祖先。落後時先跑 `gh pr update-branch`，再等新 CI 結果。事件資料缺少 PR head SHA 時，檢查直接失敗，不會改用 GitHub 產生的合併提交。

如果 main 在 CI 跑完後才前進，綠燈不會自動變紅。助理合併前仍要抓取最新 main，對即將合併的 PR head SHA 再檢查一次祖先關係。可在有完整 Git 歷史且包含該 PR head 的 checkout 執行：

```sh
bash scripts/check-up-to-date.sh main "$PR_HEAD_SHA"
```

## 從 repo 安裝回原位置

以下是日後獲准更新或復原時的步驟，這次沒有執行安裝：

1. 在開發機確認 physical cwd、repo、host；讀 `~/.config/jcv-development/AI_CONTEXT.md`，並執行 `python3 ~/.config/jcv-development/shared-context.py check`。不在正式機進行開發或安裝。
2. 選定已審查的 commit，跑上述檢查，依 `docs/source-files.tsv` 核對來源。該清單的 SHA-256 是收錄當下的檔案指紋；日後來源若已更新，先查差異，不以舊雜湊覆蓋新程式。
3. 將待替換的現役程式備份到 repo 外，另行保全原有 state、必要驗收原件、憑證、權限與設定。新 clone 不包含這些資料，不能單靠此 repo 重建一台機器。
4. 依上表把選定程式複製回原有位置：`shared-context/shared-context.py` 對應 profile 根目錄的 `shared-context.py`；其餘目錄對應同名安裝目錄。保留原 owner、mode 與父目錄結構；不要把測試或歷史 maintenance 程式當成常駐入口啟動。
5. 只更新這次核准的檔案，不替換整個 profile，也不從 Git 還原 state、秘密或 timer。CI 控制程式仍用既有設定；沒有另一套自動安裝器。
6. 再跑現役 `shared-context.py check`。若更新環境入口，依既有流程增加 revision（環境說明版本），再 `render`、`check`；等待 autosync 的新回報，核對正式端 `cliCheck` 與開發端的 revision／state SHA 相同。不同就保留失敗證據，不手動修正式機。

## 正式機同步怎麼運作

開發端的 `jcv-shared-context-autosync.timer` 每輪結束約一分鐘後再跑 `autosync/sync.py`。它在共用鎖內檢查權威 profile，封裝三個核心檔、兩份拆頁與 `check` 所需的非秘密驗收原件，先核 SHA 與秘密資料，再沿既有 operator 通道傳送；沒有同步整個設定目錄。

正式端先驗身分與全部候選資料，既有 receipt 若是不同 SHA 就拒絕覆寫。完整候選通過後才一次交換世代，再執行真正的 CLI `check`；開發端也重查來源有沒有在傳輸中前進。只有兩端 revision／state SHA 一致才回報 PASS。錯誤留在既有協調檔與 `autosync/status.json`，由原 timer 重試；不回退開發端、不新增正式端 timer、不喚醒 staging。

收錄的 `autosync/shared-context-autosync-report.md` 是歷史說明，當時的 revision、檔數與驗收狀態不代表現在。現況看安裝位置的 `AI_CONTEXT.md`、`CI_ACCEPTANCE.md` 和新 autosync 回報。

operator 仍依賴既有 P1 的套件與秘密檔來源。本次只保存程式，沒有解除這些相依，也沒有更換登入或傳輸方式。秘密只透過既有授權的名字與通道取用，不能提交到 Git。

## 收錄與排除

收錄歷史、安裝版差異與 CI 雜湊錨點見 [來源說明](docs/import.md)；每個原樣收錄檔的安裝位置及 SHA-256 見 [逐檔清單](docs/source-files.tsv)。

`.gitignore` 排除 state、evidence、backups、attempts、receipts、log、lock、Python 快取、`control-key`、`serial-known-hosts`、月費警告、金鑰與 `.env`。這些資料不出現在新 repo 的任何提交中。兩份指定的 P2 審查文件保留原文；其中舊路徑只供追溯，不是新的操作入口。驗收 proof、掃描報告與測試輸出保存在 Herdr artifact，不進提交。

新 repo 已用 Herdr prefix `OPS` 登記。後續修改走分支與 PR（提交前供人審查的變更單）；本次只有建立 repo 的首次 main 推送依本人授權直接進行。
