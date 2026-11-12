# CI 控制程式 C1–C3 查證與安裝草稿

C1 部分成立、C3 部分成立，已在 repo 修正可重現的漏掃與清理問題；C2 在已取得的 P4 歷史 unit 不成立，其餘 lane 依本人裁示暫緩。安裝需要另案核准，本次沒有更新現役檔或操作 CI 機。

查證基準是 `main` 的 `16a4e57`；以下舊行號皆指該提交，新修正可由本分支 diff 對照。共用環境 revision 131 的 `check` 通過；`CI_ACCEPTANCE.md` 的 controller SHA 與 `perRepoRunners` 只作歷史界線，不當成本輪實機驗證。

## C1：部分成立

controller（查需求並叫醒 CI 的控制程式）先掃 run（一次 workflow 執行），再逐頁查其 latest jobs（該次最新執行嘗試的工作）。真正的需求仍須是 `queued` job，而且 runner labels（工作指定的執行器標籤）符合該 lane；不是看到 `pending`／`waiting` 的 run 就開機。

| 舊來源與行號 | 查證結果 |
|---|---|
| `ci-control/wake.py:73–90` | 只掃 `queued`、`in_progress` run；第 85 行只收 `queued` 且符合 P1 labels 的 job。漏 `pending`、`waiting`、`requested` 的探索。 |
| `ci-control/p4-wake.py:23–41`、`:18–20` | 同樣只掃兩種 run 狀態，再用 `matches()` 選 queued job。 |
| `ci-control/per-repo-20261017-g1/p2-wake.py:23–41` | 已掃 `queued`、`in_progress`、`pending`、`waiting`，只漏 `requested`。 |
| `ci-control/per-repo-20261017-g1/p3-wake.py:23–41` | 同上。 |
| `ci-control/per-repo-20261017-g1/p4-wake.py:23–41` | 同上。 |
| `ci-control/wake.py:13–19`、`:214–226` | 主入口實際載入的是 `per-repo-20261017-g1` 三支 wake；頂層 `p4-wake.py` 是另一份相容入口，不能混為主入口目前使用的版本。 |

GitHub 官方依據：

- [List workflow runs for a repository](https://docs.github.com/en/rest/actions/workflow-runs#list-workflow-runs-for-a-repository)：`status` 查詢同時接受狀態與結論，未完成狀態包含 `queued`、`in_progress`、`waiting`、`pending`、`requested`；完成狀態是 `completed`。`success`、`failure`、`cancelled` 等是結論，不能因查詢參數把兩者混為一談。GitHub Actions 可設定後三種特殊狀態。
- [GitHub 官方 OpenAPI 的 job 與 check-run schema](https://github.com/github/rest-api-description/blob/main/descriptions/api.github.com/api.github.com.json)：兩者 `status` 都列 `queued`、`in_progress`、`completed`、`waiting`、`requested`、`pending`。`workflow-run.status` 在 schema 是可為 null 的字串，沒有封閉 enum；本次以 runs endpoint 列出的狀態作掃描集合，不宣稱未來只會有這些字串。
- [List jobs for a workflow run](https://docs.github.com/en/rest/actions/workflow-jobs#list-jobs-for-a-workflow-run)：`filter=latest` 指最新一次執行嘗試；run 與 job 狀態是不同欄位。
- [Control workflow concurrency](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)：`pending` 也可能是在等同一 concurrency group 的其他工作結束，不一定是在等 runner。

修正五支 wake，探索全部五種已知未完成 run 狀態，保留 job 的 queued 與 labels 限制。**風險推論**：若漏掃的 run 裡已有符合 labels 的 queued job，舊版會漏掉這個叫醒需求；假資料已重現此條件。但本次沒有向產品 repo 查真實 run，也沒有證明 `pending`／`waiting` 一定包含可執行的 job。只有等待核准／concurrency 的 job、執行中／已完成的 job、其他 labels 都不應叫醒 CI。

## C2：P4 不成立；其餘 lane 依裁示暫緩

本 repo 沒有 runner 的 `.service` 原件或 bootstrap／bundle 產生器，因此不能從收錄的 Python／shell 檔宣稱現役 unit 缺少兩個設定。這是來源缺口，不能靠 unit 檔未收錄就推定 guest 也沒設定。

已核對 brief 指定的 P4 提交 [`389f7a1`](https://github.com/qw2811569/jcv-courses/commit/389f7a1c57ffa31037d31ec5cbd0b2fcfc3037a7)：

- [scripts/ci/jcv-p4-ci-runner.service:39–41](https://github.com/qw2811569/jcv-courses/blob/389f7a1c57ffa31037d31ec5cbd0b2fcfc3037a7/scripts/ci/jcv-p4-ci-runner.service#L39)：保留 `ProtectProc=invisible`，已改成 `ProcSubset=all` 並加入 `ProtectKernelTunables=yes`。所以「P4 該提交的 unit 缺兩設定」不成立；其他 lane 與實機是否載入這版尚未證明。
- [scripts/ci/p4-install.sh:18–33](https://github.com/qw2811569/jcv-courses/blob/389f7a1c57ffa31037d31ec5cbd0b2fcfc3037a7/scripts/ci/p4-install.sh#L18)：由既有 root bootstrap 呼叫，從 `/opt/jcv-p4-ci/` 複製 `.service` 到 `/etc/systemd/system/`，再 daemon-reload、啟用與重啟 P4 network/control；不是 register script 產生 unit。
- [scripts/ci/jcv-p4-ci-control.service:6](https://github.com/qw2811569/jcv-courses/blob/389f7a1c57ffa31037d31ec5cbd0b2fcfc3037a7/scripts/ci/jcv-p4-ci-control.service#L6)：`ExecStart` 指向 `/opt/jcv-p4-ci/p4-guest.py`。這只證明該提交的部署設計，不能證明今日 guest 使用哪個 bundle。
- 本 repo `ci-control/register-runner.sh:8–13`、`p4-register.sh:8–12` 與三支 `per-repo-20261017-g1/*-register.sh:8–12` 只執行 runner 的 `config.sh`。guest 的 `register()` 呼叫這些固定 wrapper，再啟動既有 service；沒有在這裡產生 runner unit。
- `ci-control/p4-guest.py` 的 `audit()` 與三支 per-repo guest 的 `audit()` 讀取 `/opt/jcv-pN-ci/jcv-pN-ci-runner.service`，把選定設定傳給暫時 audit service。這是讀取者，不是部署產生器。

本人 2026-11-12 裁示：C2 暫緩，不盲修；其餘 lane 的 unit 只存在 `jcv-ci-1` 上，repo 沒有來源，本任務不能連 CI 機。**其餘 lane 的 runner unit 未取得，C2 只驗到 P4**，且只驗到指定提交的原始碼，沒有證明實機載入狀態。因此本次不修改 unit、不新增假造 unit 的測試，也不以此阻擋 C1／C3 的 PR 複審與交付。

## C3：部分成立

`cgroup` 是 systemd 為服務集中管理的程序群組；`MainPID=0` 只表示沒有主程序，不能代表群組內沒有其他程序。

| 舊來源與行號 | 查證結果 |
|---|---|
| `ci-control/guest-control.py:139–170` | `clean()` 先 stop，卻忽略 stop 回傳碼；僅查 active 與 MainPID，未查 `ControlGroup/cgroup.procs`，接著刪 scratch 與 runner 設定／憑證。成立。 |
| `ci-control/p4-guest.py:52–68` | 有查 stop 回傳碼、active 與 MainPID，但同樣沒確認 `cgroup.procs`，成立。 |
| `ci-control/per-repo-20261017-g1/p2-guest.py:65–83` | 已讀 `ControlGroup`，檔案存在且仍有 PID 時拒絕清理；「完全沒查」不成立。 |
| `ci-control/per-repo-20261017-g1/p3-guest.py:66–84` | 同上。 |
| `ci-control/per-repo-20261017-g1/p4-guest.py:65–83` | 同上。 |

修正主 guest 與頂層 P4 guest：stop／MainPID／ControlGroup 查詢失敗即拒絕；仍有程序、cgroup 無法讀取也不刪 scratch／憑證。群組已移除或 inactive service 的 ControlGroup 為空時允許清理，與既有 per-repo 行為一致。沒有重寫已存在的 per-repo 清理邏輯。

## 測試

`python3 -B ci-control/test_ci_control.py` 以 AST（Python 語法樹）抽出真正的函式本體執行，避免 import 入口時載入現役路徑、查使用者或開 serial；subprocess、GitHub 回應、cgroup 路徑均為測試替身，scratch／虛構憑證檔只在暫存目錄建立。

同一測試修正前有 20 個失敗子案例，修正後 8 項測試通過。涵蓋五種 run 狀態、job 狀態與標籤負件、run/job 分頁；五個 guest 的殘留 PID 拒絕、空／已移除群組成功、active/MainPID 拒絕、不可讀群組拒絕，以及新 guard 的 stop／query 失敗拒絕。已接入 `python3 -B scripts/check.py`，連同原環境與 autosync 測試通過。原始輸出另存 Herdr proof，不提交至 Git。

## 安裝說明草稿：只供後續核准，不可直接執行

1. 另案取得安裝窗口。先跑共用環境 `check`、確認實機與本 PR 的來源／SHA，保全現役程式的 owner、mode、原 metadata 指紋與既有非秘密部署收據；秘密只留原管道，不讀值、不寫入 repo 或 proof。`docs/source-files.tsv` 保留收錄當時 SHA，不改寫成修補後的歷史。
2. 日後安裝時，**先在 CI 機唯讀列出各 lane unit 的 `ProcSubset`／`ProtectKernelTunables` 再決定**。可對 `jcv-ci-runner.service`、`jcv-p2-ci-runner.service`、`jcv-p3-ci-runner.service`、`jcv-p4-ci-runner.service` 執行 `systemctl show`，僅選 `-p Id -p ProcSubset -p ProtectKernelTunables -p FragmentPath -p DropInPaths`；保留有效設定與來源位置，確認是否已正確後才另案決定要不要修 C2，不預設全部 unit 都缺設定。本任務沒有執行這一步。
3. 本地檔案對照：`ci-control/wake.py`、`p4-wake.py`、`guest-control.py`、`p4-guest.py` 分別對應 `~/.local/share/jcv-ci-control/` 同名檔；三支 `ci-control/per-repo-20261017-g1/pN-wake.py` 對應該現役子目錄的同名檔。測試、README、audit 文件不安裝。register scripts 未變更。
4. guest 端先補齊**當前**部署產生器，確認 P1 control service 的 `ExecStart` 與固定 wrapper 位置；本 repo 尚不能確認 P1 guest 的實際程式目標路徑。P4 歷史設計使用 `/opt/jcv-p4-ci/p4-guest.py`，但 controller 主入口目前 pin 的是 per-repo 版本，不能把頂層 P4 舊版覆蓋到主用 per-repo guest。
5. 用現有部署入口同步更新獲准的 guest payload 與 controller 來源，維持控制程式的 SHA 比對。P1 `wake.py:63–65`、`:244–245` 會比對 guest 與 register wrapper；P2–P4 也有各自比對，且 P2 包含 P3 transport 的 SHA。不能只複製開發端 guest 原件，讓下一輪 timer 因 guest SHA 不同而進入 HOLD（停止接新工作）。
6. 必須在更新前由既有控制流程停止 admission（暫停接新工作）、確認各 runner／Worker／cgroup 都空，再依已查清的 bootstrap／bundle 方式更新 guest 與持久來源；這一段需要另案授權操作 timer、service 與 CI 機。不得重跑整份歷史 `p4-install.sh`，因為它還會改 network、帳戶與 service。本次缺少產生器，所以不提供猜測的 metadata 更新命令。
7. 後續驗證：repo 離線檢查；更新前後的非秘密來源 SHA 與 guest readback；各 lane 的有效 unit 設定；真 sandbox 內程序啟動時間可讀、kernel tunables 保護不退化；殘留程序負件不清理，群組空後才清理；四 lane 自然 queued job／冷喚醒／完整 Actions 與清理收據。不得以本次假資料測試代替這些實機證據。
8. 回退時先再次停止 admission 並確認全機清空；按安裝前備份原子還原同一代 controller 檔、guest payload／持久來源與相應 unit／drop-in，再做來源 readback 與必要的 daemon-reload／control service 載入驗證。既有 HOLD、秘密、state、計費與登入設定保留；來源不符或負件失敗就維持停止接新工作，另案排查。

## 未證明

- 其餘 lane 的 runner unit 未取得，C2 只驗到 P4；P4 也只驗到指定提交的原始碼，沒有證明實機載入狀態。
- 其餘 lane 的有效 unit 設定、真正部署產生器與 P1 guest 目標路徑留待日後安裝時唯讀確認。
- 沒有在真 CI 機驗證、沒有操作 VM／timer／service／登入，沒有更新任何現役檔。
- 沒有證明任何既有卡住 PR 的實際原因，也沒證明特定 pending／waiting run 當時已有 queued job。
- 沒有證明 guest 的 cgroup 與 filesystem 在真實併發情況下的所有行為，或安裝／回退草稿已可執行。
- 本輪 jcv-ops 的 Actions 綠燈僅代表 GitHub 託管 runner 的 repo 檢查，不能代表 jcv-ci-1 完成實機驗收。
