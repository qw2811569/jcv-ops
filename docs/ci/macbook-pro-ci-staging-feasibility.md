> **OPS-39 試跑已退役（OPS-45）**；下文是 2026-11-21 的評估紀錄，不是現行操作指引。

CI／測試環境放 MacBook Pro：五個 repo 裡 0 個可直接搬、4 個要改、1 個不建議整庫搬；建議作法是先在筆電用 Linux 虛擬機試跑 OPS，GitHub 託管 runner 保留做備援；本人現在不用動設定，等產品主線告一段落，只要決定是否在新機做這一次試跑，以及願意留多少備援預算。

盤點日為 2026-11-21，時間以台北為準。「可直接搬」指可保留現有檢查內容、路由和執行條件，換機即可接手。「要改」至少有 runner 標籤、ARM 套件或 GitHub 路由要補。「不建議整庫搬」指 P1 可以分批試，但筆電單機接不了它的全部檢查與主線值守。這份研究沿工作區 APP-43 的 U1 和 APP-44 第三節，延續 OPS-21／22 的 Linux 資源與排空證據、OPS-29 的 Mac mini 開發邊界、OPS-30 的舊喚醒停用交接。11/21 重新評估 MacBook Pro 上的 CI 與測試環境，Mac mini 仍只做開發。退場和部署要等各自驗收。

## 五庫能不能跑

GitHub 上五庫同屬一個個人帳號，皆為 private。2026-11-21 五庫預設分支均回 `protected: false`，required status checks、branch rules、rulesets 三類唯讀端點均回 HTTP 403，理由是 private repo 須升級 Pro 或改公開。當天可見資料沒有 GitHub 在預設分支強制的清單，403 也無法讀出 ruleset 內容。表中的必驗工作依 repo 的合併工具、workflow 條件及 APP-43 交接。不能由這張表推定 GitHub 原生會攔合併。五庫都讀到 `CI_HOSTED_AVAILABLE`，以 GitHub Actions 的不分大小寫字串比較重查，五庫皆不等於 `true`。只存比較結果，查詢端點、UTC 起訖及 OPS fork 政策讀回見 JSON 的 `configurationRecheck`。 [GitHub 表達式比較規則][gh-expr]RS 的預設分支固定 hosted，值對這兩支 workflow 無作用。原始收據保留在[用量 JSON](macbook-pro-ci-usage.json)。 [GitHub 分支保護的方案限制][gh-protected]

| Repo | 換機判斷 | 必驗工作、相依及要改的地方 |
|---|---|---|
| P1 持倉看板 | 不建議整庫放筆電。Linux VM 可先試正常 CI，hosted 留作主線備援 | 合併工具自行要求 GitHub Actions 同一個 PR 提交的 `pr-scope` 與最新、真正成功的 `verify-local`。正常 PR 先跑 `detect-paths`，`ci:merge-ready` 重新貼標籤才觸發完整工作，依路徑加跑 Bridge 子樹及視覺檢查。完整測試用 `/proc` 查 Vite 3002 清理、Node/npm 原生套件、Chromium。視覺另跑 WebKit 和 Linux 套件預檢。取消 canary 要 root watcher 收據、staging bootstrap 綁專用身分與 Linux 隔離。兩條都要保留獨立驗收。主線值守還要本機 PID、systemd InvocationID、flock 和心跳，須另案依 U1 移出開發機，不能由換 runner 代替。 |
| P3 韭菜之聲 | 要改。Linux ARM64 先驗 `fast` 與 `app-python313` | 預設分支的 `fast` 在標籤／審查事件可能叫 `merge-syntax`，Python 3.13 工作由 `fast` 判定是否要跑。Node、Python、Chromium 和瀏覽器系統函式庫要齊，冷快取須過當版 timeout。另對實際 release 分支與 Friday／native 工作查原件，不能把預設分支一個綠燈當成整條發布線。正式 Notion／Drive、ASR、手機真登入按原驗收線。 |
| P4 課程 | 要改。Linux ARM64 跑輕檢查，再接產業地圖 | `quick-checks` 會測路徑並執行 OPS fixture。`imap-tests` 在相關改動才會跑。Ubuntu hosted 會裝 Chromium 系統套件，自架只下載瀏覽器，所以要先把套件放進乾淨映像。另驗 `feat/imap-v34`／`feat/imap-v35-stability` 路由和分支實測，hosted 25 分鐘、自架 30 分鐘。地圖的 HTTPS、等鎖及回退用另台測試 VM。 |
| RS 研究 | 要改。預設分支先留 hosted，挑可信工作做 ARM 比對 | 預設分支的 `forecast-registry`、`test` 和 main push `forecast-registry-main` 都固定 `ubuntu-latest`。研究分支有用變數切換的版本。先驗固定來源、`verify:research`、卡圖 RGBA 解碼和 `ffmpeg -version`，把目前只在 hosted 跑的 apt 依賴移進 Linux VM 映像。RS11 研究考場另有 Linux `/proc`、沙箱與固定路徑，不能混入一般 CI 或因 macOS 原生放寬隔離。 |
| OPS 維運 | 要改。最適合第一個試跑 | `check.yml / check` 跑 Python 3.12、Node 22 與 `python3 -B scripts/check.py`。普通檢查走隔離資料，部署與 runner 管理仍依 Linux。部分 fixture 會模擬 systemd、x64 安裝路徑，綠燈只證明這份檢查。先給這個 job 一個專用 ARM 標籤，保持其他 PR／push 的原路由。 |

GitHub 預設分支的固定 SHA、分支標籤與工作時間見附表。P1 [CI 入口與合併規則][p1-workflow]、[OPS-21／22 的資源與排空](../../ci-runner/README.md)、[OPS-29 開發安裝包](../../macmini/README.md)及 [OPS-30 舊喚醒交接](../../ci-control/ops30-ci-wake.md)提供邊界。APP-43 是舊證據，現行路由以本次固定版本 YAML 為準。

五庫預設分支逐 job 看過 `services:`，沒有宣告 Docker service。若後續新增 Docker container action 或 service，GitHub 要 Linux 和 Docker，原生 macOS 承接不了。舊 CI 包鎖過 `linux-x64` runner 和 Node 發行檔，ARM 試跑換官方 Linux ARM64 runner、Node、Python 及瀏覽器。對 lockfile 裡的原生模組、任何只供 x86 的下載檔、Playwright 套件預檢及系統安裝腳本逐件驗。Rosetta 只能先拿來試單一 Intel 使用者程式，Linux ARM 核心與 x86 核心模組不通用。APP-39 launcher、APP-41 reviewer 檢查若仍要用 bubblewrap 和 AppArmor，就留在受審 Linux 路徑，實機重驗拒讀、無網、只讀掛載、鎖與失敗退出。macOS 能用原生唯讀審查也要有自己的證據。 [GitHub runner 作業系統規則][gh-self] · [Playwright 支援平台][pw] · [Apple 的 Linux Rosetta 說明][apple-rosetta]

## 舊測試機誰在用

`jcv-staging` 最後留存規格為 4 vCPU／16 GiB／150 GiB balanced，測完關機。P4 有真實 HTTPS、早版／完整版兩輪瀏覽器、離線回放和部署／回退證據。P2 橋接曾有共機健康讀回，已退役。P1 曾做 `staging-ci-1307` 的 runner bootstrap 原生驗收，並規劃 staging 佇列和部署，這些歷史收據不能證明一般 P1 開發今天依賴該 VM。P3 也曾在 10/18 的 `jcv-staging` 安裝手機沙盒並完成隔離 fixture 驗收，重啟窗口讀到 VM 運行，但本人登入和選稿都未驗。現在環境頁標為停服，D1 真機驗收仍待做。原生收據為 `p3-phone-stopped-20261018-093641-538245-native.json`，SHA256 `877613c4f461d36076bc04cb55b64a0556b32e4786188a22cc6c81a619659a87`，看 `p3SandboxNative.scope` 及原生重啟窗口的 `actualOwnerLoginPerformed`／`actualOwnerDecisionPerformed`。RS／OPS 未找到長駐在舊 VM 的使用證據。OPS-35 已解除計費，11/21 清單回空，逐機讀取遭拒，兩顆磁碟的現況和約 30 天的提醒都要視為未證實。 [OPS-35 原生讀回](../env/2026-11-21-ci-project-billing-disabled.md) · [P1 bootstrap 收據入口][p1-staging] · [P4 原生測試操作卡][p4-staging] · [P3 D1 舊計畫][p3-staging]

| Repo | 現在需要的測試環境 | 對外連線與非正式憑證 |
|---|---|---|
| P1 | 一般 CI 在 runner 內開 Vite、跑 Chromium／WebKit，暫時直接用工作本機。若主責保留原生 bootstrap 或部署演練，再開隔離 VM。 | Vite 用回路位址。原生演練才需要獨立測試 SSH 身分、內部 TLS 和合成資料。舊 GCP 權限與正式金鑰不帶。 |
| P3 | 例行 CI 用 fixture。需要驗手機、登入、雙稿、回復和測試通知時，才用單獨的 staging release、DB 和目的地。 | 手機真驗走私網和測試帳號。真測試要獨立 Drive 資料夾、測試 Notion 頁或測試通知目的地及各自限權憑證。第一輪用 fixture，不接真對外寫入。 |
| P4 | 最有理由先建 staging。先放合成或受權歷史快照，驗同包 deployment、HTTPS、early/full、等鎖和回退。 | 先在 VM 內把 HTTPS 跑通。手機或 Mac mini 要看再開私網，獨立測試 TLS、Basic Auth／Playwright 測試登入。離線回放不得依賴正式 Telegram、FinMind 金鑰或發通知。 |
| RS | Registry、研究驗證、卡圖靠私有 repo 核准資料或 fixtures。研究考場隔離另驗，目前無共用 staging 服務需求。 | CI 只要現有的私有 repo 讀權。外部研究帳號及私有研究原件按各自授權留在原處。 |
| OPS | 用暫存 fixture 驗管理、封包、回退與拒絕。要驗 systemd、冷啟／取消、磁碟回收時另用可丟棄 guest。 | 預設只需 GitHub、套件站 HTTPS 出站。原生測試使用與正式分開的身分及假 operator 目的地。 |

P4 試跑起點為 2 vCPU／6–8 GiB／60–80 GiB，P3 要演練時先和 P4 錯開，用 2 vCPU／6 GiB／60 GiB 從短合成音檔開始。舊 VM 的 4／16／150 是規格，可用來當同量資料全回放的比照，這兩組縮小值是預算假設。跑同一包 Chromium／HTTPS 兩輪，記尖峰 RSS、可用空間、耗時、結果與回退。資源不足才加。ASR 大模型或長錄音按模型和素材另量。

## Mac 上的三種做法

| 做法 | 能接的工作 | 做不到或仍需驗的事 |
|---|---|---|
| A．Linux ARM64 兩台虛擬機 | CI VM 一次只註冊一個 ephemeral runner，每個工作跑一次就解除。另台 P4 測試 VM 可持續保存受控 release 與資料。P3／P4／RS／OPS 一般工作可逐組試，P1 可試 `pr-scope`、完整普通 CI 和瀏覽器。 | 兩 VM 隨筆電離線。P1 原生 bootstrap、root watcher 與主線值守要各自改或移交。ARM 套件、瀏覽器 build、x86-only 程式及資源待驗，不能靠舊 label 冒認舊 VM。 |
| B．macOS 原生 runner | 限受信任的輕工作，候選為 RS 兩個 registry 工作、OPS `check` 的可攜檢查，先在專用非管理員身分驗 Node、Python 和檔案權限。其餘走 hosted 版或待補驗。 | P1 的 `/proc`／systemd、Linux browser parity、P4 的 Linux 原生演練、AppArmor／bubblewrap 和 Linux Docker services 不能原樣跑。P3 的 Chromium 測試可在 Mac 開發端做，這裡不拿它替代 Ubuntu workflow。原生隔離較弱，先選 A 做試跑。 |
| C．Linux VM 加 GitHub hosted 備援 | 先讓受信任的 OPS 試跑走 Mac，把必驗路由留原已驗路徑，逐一證明每庫 hosted 能在當前提交完整跑。通過後再讓受審 CI 工作優先 Mac，失聯就另開 hosted 工作。 | GitHub 排隊不會跨 runner 標籤換機，沒匹配者超過 24 小時就失敗。Hosted 可接 CI，不會接筆電上的常駐資料庫或 staging URL。GCP 舊 VM 仍停，Mac mini 不代跑。 [GitHub 排隊規則][gh-self] |

### 選 Lima VZ 做首輪

Apple 的 14 吋基本款 M6 有 12 core CPU，官方列 16／24／32 GB 和 1／2／4 TB SSD。48 GB 是下表算容量用的情境，官方這款 M6 沒有這個選項。以本人到手的 `sw_vers`、`uname -m`、`sysctl -n hw.memsize`、`df -h /` 對照。Lima 的 VZ 使用 Apple Virtualization.framework，門檻是 macOS 13+。ARM 上以同架構啟動 Ubuntu，加 Rosetta 的官方條件也包含 ARM 與 macOS 13+。本草稿要求 Lima 2.3 或以上，這版起可切斷預設 user-mode 網路通往 Mac loopback 的捷徑。這證明符合公開架構／版本條件，Lima 未提供本票這台 M6 ＋實裝 macOS 版的驗收收據。若 macOS 27 首輪 VM 開不起來、套件未出 arm64 或休眠恢復不可靠，保留 hosted。 [Apple M6 規格][apple-spec] · [Lima VZ][lima-vz] · [Lima Rosetta][lima-arch]

| 工具 | 個人／內部商用、Linux 與 x86 | 開機與回復 |
|---|---|---|
| Lima／Colima | Lima Apache-2.0、Colima MIT，可免費內部商用。Ubuntu guest 可用 systemd，VZ 可選 Rosetta。直接用 Lima 可明示關閉掛載、轉送與 containerd，這次兩 VM 用 Lima。 | CLI 可手動啟動。Lima 2.2 起的 `limactl autostart` 支援 boot 條件，在 macOS 可用 LaunchDaemon 登入前啟動。在 FileVault 解鎖後才實測專用帳號與 daemon，首輪只手動。 [Lima 自動啟動][lima-auto]Lima 的 `snapshot` 文件限 QEMU／krunkit（實驗性、停機）。VZ 用停機 clone／重建乾淨映像，另備份測試資料和驗還原。 [Lima 授權][lima-license] · [Colima 官方 repo][colima] · [Lima snapshot][lima-snap] · [Lima clone][lima-clone] |
| OrbStack | 私用非商業免費，商用須授權。Linux machine 可用 systemd，Apple Silicon 提供 Rosetta。 | 可以 CLI 操作。有完整 GUI 登入前啟動與指定版本的 VM 快照需求時，缺本輪官方可核證據，先保留為候補。 [授權][orb-license] · [Linux machines][orb-machine] · [CLI][orb-head] |
| UTM | 官網版可免費下載，App Store 版付費。Ubuntu guest 可用 systemd，Apple backend 提供 Rosetta。 | 文件的 headless 模式仍要 UTM 開著。QEMU 支援快照，macOS 27+ Apple backend 提供停止／暫停後快照，需核實安裝的版本。 [UTM 官網][utm] · [授權][utm-license] · [虛擬化][utm-vz] · [Headless][utm-head] · [快照][utm-snap] |
| Tart | 當前授權允許內部使用，限制競爭型再提供。Apple Silicon Linux 可跑 Ubuntu/systemd，能以 clone 製造新 VM。 | CLI 可 headless。獨立帳號開機無登入可用、Linux Rosetta 支援及原生快照在本輪未取得對指定版本的證明，可先用 clone 設計回復。 [Tart 官方授權][tart-license] · [操作手冊][tart-start] |
| Apple `container` | Apache-2.0，Apple Silicon，官方以 macOS 26+ 為主要支援。每個 Linux container 跑在輕量 VM，使用 OCI image。 | 一般 VM 的 systemd、無登入開機流程與整台 staging disk 快照在本輪沒有適用保證。它可作為一次性容器比較，首輪不拿來取代兩台完整 Ubuntu。 [Apple container 官方 repo][container] |

### 筆電離線時怎麼改派

先做手動保底。OPS 試跑用新標籤和只准手動觸發的 job，原本 workflow 及必要檢查依既定路由跑。準備退舊開發機前，先對照基礎套件、工作時限、軟體安全檢查及免費額度，逐庫做同提交 hosted 實跑。P1 的 `CI_HOSTED_AVAILABLE=true` 可把新事件的大多數現役 job 切到 `ubuntu-24.04`，連 heavy 都一起切。手動 `runner=hosted` 在變數非 true 時只保證 light `detect-paths`。固定的取消 canary／bootstrap 另驗。現役 recovery 已受 `source_run`、label 與觸發條件限制。它不能補完整 PR 檢查。P1 主責先凍結當前 PR head／base。開關讀回為 hosted 後，如原工作仍卡在 Mac，先取消卡住的舊 run，讀回已終止。用既有 `pr:ci` 重貼標籤，觸發同 head 的完整 `verify-local`。另外只改 PR 內文的備援註記，保留原 scope 宣告、head 與 base，觸發 `edited` 事件的 `pr-scope`。後者未訂閱 `labeled`。兩個新工作都要在同一 head 由 GitHub Actions 實跑成功，再用既有合併工具讀回。若 branch 或提交漂移，重走這兩步。 [P1 pr-scope 事件定義][p1-pr-scope]P3 的 `force_hosted`、P4 的 `runner=hosted` 適合明示試跑，兩庫還要各有一個正常 PR 事件驗收。RS 預設分支已固定 hosted。OPS 要另外證明 hosted PR 和 push。改變數、dispatch 或加標籤均屬後續票。 [P1 workflow 說明][p1-workflow] · [GitHub 變數讀取時點][gh-vars] · [GitHub rerun 語意][gh-rerun]

要自動改派時，交下一票實作並從一個非必要 OPS job 開始。由筆電外的控制工作，依受審事件記錄 workflow 版本、PR head／base、要測的 checkout tree 和 job 名。用 GitHub API 查 runner 是否有預期的專用標籤、online 且非 busy，再查筆電新鮮可用信號。無資料、逾時、busy 或 owner 排空，直接啟一條**明示 hosted** 的同版本工作。長期路由需由 Mac 專用帳號的受審管理程式，僅在可接單時從乾淨基礎映像開 guest，向機外管理端取當次 token，保留一個待接名額。工作收尾後回收 guest，再按實測容量準備下一個。ephemeral runner 沒有已註冊的供給時走 hosted。若已選 Mac，暫定 5 分鐘沒有實際開始，或主機失聯而中斷，控制端只重試一次。先取消該獨立 Mac worker run、讀回終局，確認舊工作不能再部署或寫狀態，再派 hosted worker。確實的測試失敗留為失敗。只在基礎設施故障時改派。同一個 PR 有新 head 就失效舊任務。切換使用同一發布版本的測試並驗實際 checkout/tree，不能只看 workflow dispatch 的 branch 名。既有排隊工作不會被改變數移走，rerun 是否重求變數仍應用實機驗。採用新 run 和明示的 runner 輸入，可重現每次的選擇。 [GitHub 路由與 60 秒重新排隊][gh-self] · [GitHub rerun 保留 SHA／ref][gh-rerun]

要接必驗工作，P1 主責必須把結果接回自己合併工具，或在方案有分支規則時用一個固定 GitHub Actions check。候選做法是 PR 工作的固定 verdict job 驗被獨立觸發的 worker 回執，包含來源事件、兩個 SHA、同一受審版本、實跑各 job 和最終結論。控制端以 `repo + PR + head/base + job` 去重，僅接受已知來源的 runner 收據。找不到回執、skip、有兩個結果、逾時、權限／帳務拒絕，都停在未通過。若 GitHub Actions 額度用盡，hosted 內的控制 job 也可能起不來，所以 APP-43 的外部唯讀監看與通知仍應獨立於 Actions。P1 的主線值守仍依 APP-43 U1。備援開關保留作整庫切 hosted 的緊急控制，平時逐 job 的選機與回退由明確的路由負責。

P1 接入 Mac 前，要一併改隊列監看。現行 `check-ci-queue-slo.mjs` 只統計 self-hosted `verify-local`。`runnerPool()` 先看 requested labels 有無 `self-hosted`，再核實際 group。Mac 若使用僅自訂 label 的配置，排隊時會被當 hosted，已分派後 group 不符又會變 unknown。沿 U1 保留舊池的歷史序列，新增 Mac／hosted 的標籤與實際 group 對照，用 job 建立時間、相依完成時間和真開始時間量各池。新三組驗收要包含 Mac 可用、hosted 改派、無 runner 或帳務擋住，另試 API 不可查時的告警。缺資料回無法量測，通知由不依賴 Actions 計費的機外端負責。沒有以上收據前不撤最後已驗的路徑。 [P1 現行判定與取樣程式][p1-queue]

### 三檔容量與筆電日常

以下是給 macOS、瀏覽器和本人操作留空間的起始配置，未量過 M6。歷史開發機 OPS-22 讓六個服務合用 4 vCPU／12 GiB，P1 每實例最多 2 個 Vitest worker，曾觸到舊 8 GiB 限額也曾時間不足。首輪記 VM 峰值、記憶體壓力、swap、剩餘磁碟、cold-cache job 耗時及本人操作感受。壓力持續黃／紅、有 OOM、磁碟低於保留量或跑超時就減並行，不能略測換綠燈。 [OPS-22 取樣與資源限制](../../ci-runner/README.md)

| 實體 RAM | CI VM 起點 | Staging VM 起點及可同跑者 | 安裝前建議可用 SSD |
|---|---|---|---|
| 24 GB | 3 vCPU／8 GiB，最多 1 個輕工作 | 2 vCPU／6 GiB，可同時做短 staging。P1 重測需關 staging 或交 hosted | 220 GiB，含約 50 GiB 主機和更新餘裕 |
| 32 GB | 4 vCPU／12 GiB，先限 1 個 CI job | 2 vCPU／8 GiB，可同時跑 1 個 staging。P1 重工作加 staging 要量完才能開，先用兩個 Vitest worker | 250 GiB，含約 60 GiB 餘裕 |
| 48 GB（容量比較） | 整組約 6–8 vCPU／20 GiB。試 1 重＋1 輕，第二個工作要另一個乾淨 runner VM | 3–4 vCPU／10–12 GiB，可加 1 個 staging。兩個重 job 要另測，不列日常容量 | 400 GiB，含第二 VM、停機 clone 和約 80 GiB 餘裕 |

在家試跑時插電、開蓋、有穩定網路與散熱空間。macOS 有插電且螢幕關閉時避免自動睡眠的設定，關蓋接外接顯示器是另一種硬體條件，須拿到實機證明才排工作。合蓋、帶出門、切電池、指標太熱、換 Wi-Fi 或要更新時先排空，沒有開始的工作交 hosted。完成更新／冷重啟後先確認 FileVault 已解鎖、兩 VM 啟動、runner 可接單和 staging 健康，再恢復接單。FileVault 保持開啟。本人只有這台筆電時，預設閉蓋或出門就視為 staging 暫停，Mac mini 從 GitHub 看上次收據。 [Apple 睡眠設定][apple-sleep] · [Apple FileVault][apple-fv]

## 安全與遠端交付

- 首次試跑只在確認所有有寫入權限者可信、private fork workflow 不會排到本機的 repo 做。若這兩項無法驗證，先建單一管理者的獨立私有試跑 repo，以受審版本攜入相同 OPS job。GitHub 官方建議自架 runner 幾乎只用在 private repo，private 仍有有權寫入者、fork 及殘留工作風險。P3／P4 的現行路由涵蓋 fork PR 走 hosted，RS 預設分支所有工作都走 hosted。OPS 本輪 API 讀到 private fork PR workflows 停用，後續在試跑前重讀，P1／RS 研究分支逐條驗或維持 fork 禁用。對 fork PR 走 hosted、最小 `contents: read`、無非必要 secret，`pull_request_target` 不 checkout 或執行 fork 程式。自架 job 的標籤只是分派條件，私庫有寫權的人也能修改 workflow 指定標籤。 [GitHub secure use][gh-secure] · [GitHub runner labels][gh-label]
- Mac 建立獨立的標準帳號，停用 iCloud／Keychain 同步，runner 在 Linux guest 的獨立無 sudo 使用者下執行。停用 macOS HOME、剪貼簿、Docker socket、憑證及資料夾分享。CI guest 要明示關閉 host loopback 與自動轉送，並用 guest 內 root 管的出站規則擋 Mac LAN、staging 管理口及其他私人網段。僅關閉轉送擋不住 guest 主動連 Mac。證明 runner 帳號拒連本機和區網後才註冊。每 job 以唯讀基礎映像建立乾淨 guest，收 log 到 guest 外核准位置，結束後銷毀當次 guest，因為 GitHub 的 ephemeral 只解除註冊。工具映像貼版本與 SHA256，定期追 runner 更新要求。 [Lima user-mode 網路][lima-net] · [GitHub 自架安全與單次 runner][gh-self]
- 一次性註冊 token 只經本人 GitHub Settings 取得，一小時失效，不寫檔、log 或 shell history。手動試點不持久保存 PAT。要自動擴量才讓只管指定 repo 的 GitHub App／外部管理程式發短效 token，App 私鑰留機外的密鑰儲存，runner guest 只能拿一次性註冊資料。workflow 用 GitHub 一次性的 `GITHUB_TOKEN` 和最少權限。staging 專用的 TLS、測試帳號、read-only 取件授權交 staging 端獨立保存，與正式憑證分開。GitHub Environment 的私庫功能有方案限制，未驗可用前用單一可信寫者的獨立私庫與本機接收者限制，不能把一個 job 的 `if` 當權限隔離。 [GitHub 註冊 token API][gh-token] · [GitHub Environments 與方案][gh-env]

Mac mini 把候選提交放到 GitHub 私庫，先走既有 CI。通過後，受權人從 GitHub 選同一 SHA 的 staging 部署，由 GitHub workflow 打包並上傳有 manifest 的私有 artifact。批准的接收者在 MacBook Pro 的 staging VM 取件。建議先用人工批准的 staging 專用讀取程式，核 repo、workflow run/job、SHA、SHA256、允許目錄和前一版，再原子切換並做 HTTPS／版本／回退讀回。每次部署前由受權的 Mac mini 操作者建立新的 UUID 拿來當部署嘗試號，連同待部署 SHA、包 SHA256、原 run/job ID、測試環境與有效期寫進該私有 Release 的部署請求。Mac mini 保留自己送出的嘗試號。staging guest 從已核准的請求讀取它，拒絕重複使用、過期或包指紋不符的請求，用新的嘗試專屬目錄執行。只有讀完本次實際狀態與驗收結果後，guest 才用暫存檔原子寫入該目錄的 `staging-result.json`。其中必填 `deploymentAttemptId`、來源 SHA、包 SHA256、原 GitHub run/job、release 指標、驗收與回退結果。若中途失敗且沒有當次回執，結果仍是待驗。取件身分維持唯讀，回執不放帳密、金鑰與原始日誌。

首輪由有該私庫 Release 寫權的維護者在 MacBook Pro 透過既有 guest 管理通道取回 `staging-result.json`。他核對 SHA、包 SHA256、讀回結果和附件自己的 SHA256，將它上傳到對應提交的私有 Release，使用「原 run ID＋部署嘗試 ID」區分附件，保留已存在的收據。Mac mini 的開發者用私庫讀權從該 Release 下載回執，先把回執內的 `deploymentAttemptId` 對回自己送出的請求，再把包 SHA256 和來源 SHA 對回原 Actions run。檔名符合但內文嘗試號不符、同包的舊回執或本次回執缺席，都留待驗。試穩後，可由專用部署 workflow 在 MacBook 的 staging runner 內取件、驗證並用 GitHub 該 job 的 artifact 和 `GITHUB_STEP_SUMMARY` 回傳，跟一般 PR runner 分開，只有批准的包能部署。兩種方式都先驗 Mac mini 能讀回同一個提交和部署結果。全程不經 `jcv-code-dev`，staging 管理埠不放上公網。筆電離線時顯示待部署，醒來重查同一批准仍有效才取一次。Hosted CI 綠燈無法替代真 staging 結果。

首輪的回執核對與失敗對照見下方試跑大綱。

只有要親手看手機頁或下遠端 shell 時才上私網。可比較 Tailscale：Mac mini 到 staging VM，只授核准人 SSH／HTTPS，MFA、短期身分和存取規則鎖指定 VM，禁止連 CI VM 或 Mac 主機帳號。直接開公網 SSH／443 會多維護暴露面和憑證，本案沒有這個需要。個人方案和商用方案依當下授權判斷，費用模型先採用 GitHub 取件、因此不計 Tailscale。筆電睡眠或 FileVault 待解鎖時，私網也不能讓 guest 憑空上線。 [Tailscale SSH][tailscale] · [Tailscale 方案][tailscale-price]

## 近 30 天用量與費用

以 GitHub GET 逐筆讀台北時間 **10/22 22:00 至 11/21 22:00** 內建立的 **2,796 個 run、4,495 筆 job**。分頁讀取每次重跑，按 job ID 去重。計入有 runner 且在截點前完成的 2,605 筆工作，包含已執行的失敗和取消。另有 1,095 筆 skipped、795 筆未分派，兩者不算執行時間。截點前沒有未分類的已完成 runner、零秒或負時長。區間外建立的 run 即使在窗內重跑，也不納入。截點時尚未完成的工作同樣排除。算出來的是 job metadata 時間，和帳單可能有差。

| Repo | Run | 跑完的 job | 執行分鐘加總 | Hosted 取整分鐘 | 自架同速取整分鐘 | 全部託管同速 |
|---|---:|---:|---:|---:|---:|---:|
| P1 | 2,019 | 1,576 | 19,580.92 | 1,138 | 19,508 | 20,646 |
| P3 | 397 | 468 | 1,884.95 | 211 | 1,890 | 2,101 |
| P4 | 165 | 267 | 1,630.77 | 312 | 1,465 | 1,777 |
| RS | 79 | 159 | 184.87 | 164 | 119 | 283 |
| OPS | 136 | 135 | 87.08 | 81 | 78 | 159 |
| 合計 | 2,796 | 2,605 | 23,368.58 | 1,906 | 23,060 | 24,966 |

GitHub 官方 2025-12 先公告私庫自架 runner 原訂 2026-03-01 起每分鐘 US$0.002，後在公告更新寫明延後並重評。2026-11-21 的官方計費文件仍寫 self-hosted 運算免費且不扣共用額度，沒有新生效日期。標準 hosted Linux x64 US$0.006／分鐘、Linux ARM64 US$0.005、macOS US$0.062，每個 job 各自向上取整。Free 每帳期 US$12、Pro US$18 的共用計算額度，若全用 x64 Linux 約 2,000／3,000 分鐘。這是 repo owner 共用，其他產品也可能耗用。Free／Pro artifact 額度分別 500 MB／1 GB，cache 每 repo 10 GB。超額儲存可另外計費。 [原始公告及延後][gh-dec] · [官方計費][gh-bill] · [runner 費率][gh-price]

五庫現有 hosted 池已達 Free 的 95.3%。按 Free 全額且無其他消耗，約只剩 94 分鐘。GitHub 回覆的保護功能具 Free 限制，帳號 GET 未給 plan，billing API HTTP 404 且 CLI 指出身份缺 `user` scope。以 Free 作保守規劃並列 Pro，既有方案、帳期已用餘額和是否能超額付款要本人登入 Billing 唯讀確認。沒增加 token scope，沒把同一帳期或其他庫用量補成零。

| 30 天同速情境 | Hosted x64 等量分鐘 | 免費額度用完後估計 Free／Pro | 筆電增量電費示例 |
|---|---:|---:|---:|
| A．Mac 接手已觀察自架工作。原本 hosted 保留 | 1,906 | US$0.00／0.00 | 約 US$2.56 |
| B．原生 Mac 只接 OPS `check` 和 RS registry，其他同速交 hosted | 24,727 | US$136.36／130.36 | 約 US$0.13 |
| C．原有 hosted 保留，自架量四分之一改派 hosted | 7,671 | US$34.03／28.03 | 約 US$1.95 |
| 參考．全部走 hosted 同速 | 24,966 | US$137.80／131.80 | staging 仍跑時約 US$0.12 |

A 保留原 hosted 量，B 用原始表逐 job 扣 239 分鐘，C 是 1,906＋23,060×25%。若可搬工作改派 10%／50%，C 在同一 Free 假設下約 US$13.27／68.62。模型把曾跑的 Linux 運算當同速需求，包含歷史工作。無法搬的原生工作仍須另驗或退役。Hosted 速度、冷快取、控制工作和失敗重跑都會改變帳單。若每個歷史 run 都加一個短於一分鐘的 hosted 控制工作，最低另加 2,796 分鐘、約 US$16.78，應只對需要分流的工作付這筆。電費示例只算 Mac 運算期間多 45 W、staging 每月 40 小時多 20 W、電價 US$0.15/kWh，用實際工作秒數乘比例，未計待機、設備折舊、儲存、Pro 訂費、稅或實際台灣電價。有專用主機和額度收據後重估。

若重開舊 GCP 測試／CI 配置，台灣 `asia-east1` 公開 SKU 的 E2 core／RAM 單價為 US$0.02525538／0.00338514（每 vCPU／GiB 小時），T2D core／RAM 為 US$0.031844／0.004268。照舊規格相乘，staging `e2-standard-4` 是 US$0.15518376／小時，CI `t2d-standard-8` 是 US$0.391328／小時。台灣 balanced 磁碟為 US$0.000136986／GiB 小時，150＋100 GiB 在平均月 730 小時約 US$25。若 staging 固定 IPv4 仍掛在 VM，即使停機也約 US$3.65／月。CI 假設用執行時才分配的標準 IPv4，每小時 US$0.005。 [E2 CPU][gcp-e2-cpu] · [E2 RAM][gcp-e2-ram] · [T2D CPU][gcp-t2d-cpu] · [T2D RAM][gcp-t2d-ram] · [磁碟][gcp-disk] · [IP][gcp-ip]

| GCP 情境 | 平均月估計 |
|---|---:|
| 只重建 P4 staging，40 小時、150 GiB 與固定 IP | US$24.86 |
| staging 40 小時＋CI 430 小時，250 GiB 與上述 IP | US$205.28 |
| 兩台都開滿 730 小時，250 GiB 與兩個 IP | US$431.25 |

近 30 天自架工作合計約 361.4 job 小時。430 是把它當單工、加約 19% 開機和等單時間的試算。平行、冷快取與平台速度都會改變 VM 小時。以上依公開按需價，不扣抵免，也不含流量、快照、稅或任何 hosted 超額。依 OPS-35，重綁計費、確認原磁碟或另建皆要其他票批准，現有帳單與資產狀態未讀到。Free 的 A／B／C 模型加上筆電增量電費分別約 US$2.56／136.49／35.98，與 GCP 並列比較。Mac 路徑的 staging 會隨筆電離線，先決定是否能接受停測，再比較費用。

## 後續試跑與驗收大綱

等產品主線告一段落、本人核准，才另開試跑票。可照貼的命令由試跑票撰寫並審查。首輪只比較 **OPS `check.yml / check` 的原測試內容**，不啟動 staging，也不接秘密。另開只接受人工觸發的工作，使用試跑私庫的專用標籤 `ops36-m6-check`，保留既有 PR／push 路由。GitHub 託管的 Linux x64 與 Mac 上的 Linux ARM64 跑同一份專案提交與測試。 [GitHub 手動派工][gh-workflow-run] · [GitHub 自架標籤][gh-label]

| 步驟與負責人 | 成功證據 | 失敗時怎麼退 | 本人登入或付費 |
|---|---|---|---|
| 1．維護者準備受審的人工觸發工作，先跑 GitHub hosted 基準。 | GitHub 讀回同一受審 workflow 與專案提交，`scripts/check.py` exit 0。記下 run／job ID、測試及 fixture 數量、環境、時間和記憶體。 | 保留第一個失敗結果，先修試跑設計。既有 PR／push 照原路由。 | 本人或授權維護者登入 GitHub。先讀當期免費餘額，若不足由本人批准付費額度，否則暫停。 |
| 2．本人或受權管理員在 Mac 建一個標準 macOS 使用者，依官方方式安裝 Homebrew、Lima 2.3 或以上。由專用帳號建 Lima VZ 的 Ubuntu ARM64 基礎 VM 和單次 clone。 | 記實裝 macOS／Lima 版本、CPU、RAM、可用磁碟及 guest 的 `aarch64`／systemd。下列網路正負件全過，才核准註冊。 | 缺 ARM 套件、網路無法隔離、還原失敗或壓力過大，就停 guest、保留讀回，續用 hosted。 | 安裝與建帳號需要管理員登入。試跑用 Lima 無授權費。 |
| 3．GitHub repo 管理者取得短效註冊 token。維護者在已通過隔離的 clone，讓 Linux 非管理員使用者啟一個 Linux ARM64 ephemeral runner，也就是只接一次工作的執行器。 | GitHub 顯示當輪 runner ID、專用標籤及在線狀態。派工後核對該 ID、版本、實際 checkout、測試及 fixture 數量，冷啟跑完以現有 10 分鐘 job 時限為首輪門檻。另記 Mac 記憶體壓力與本人操作是否卡頓。 | 停 listener、取消該次 run 並讀回終局。確認舊工作不能再執行後，同版本轉 hosted。第一次失敗保留，功能測試真的失敗仍是失敗。 | 本人或授權 repo 管理者登入 GitHub。 |
| 4．維護者演練真的離線、一次預期失敗，以及闔蓋、喚醒、更新後重啟和排空。 | runner 停止後，Mac 工作確實候領。取消後 hosted 同版本實跑。預期失敗得到紅燈，額度不足或無可用 runner 留待驗。重新開機後先驗隔離，下一個工作取得新 guest。 | 停接新試跑工作。hosted 可用時回 hosted，若也不可用，必要檢查與合併等待。 | 本人或授權維護者登入 GitHub。由本人安排可重開筆電的時間。 |
| 5．OPS 通過後才分開試 P3、RS、P4，最後碰 P1。P4 由主責核准後先在第二台 VM 試 staging。 | P3 驗正常 PR 的 `fast` 與實跑的 Python 3.13。RS 驗 PR／main registry 和 FFmpeg。P4 驗受信任 PR、明示 hosted、相關路徑實跑 IMAP，以及 staging 的 HTTPS 兩輪、回執與回退。P1 驗 light、完整標籤、視覺、main push／值守和故意失敗確實擋住合併。 | 各庫回復原變數和已驗 runner，保留失敗收據，重觸發當前提交。P1 主責重核 watcher 並依既有程序重設主線。Staging 還原上一版並停止新部署。 | 各 repo 授權維護者操作。P4 首輪用測試資料。若後續要驗登入流程，另外申請測試帳號。 |

### 試跑票必須做到

- **代理與主機隔離。** 不掛載 macOS 家目錄、金鑰或私人檔案，不開主機服務轉送。關閉 Lima 的 `propagateProxyEnv` 與 `hostLoopback`，並以空值覆寫 Lima 從 Mac 帶入 FTP／HTTP／HTTPS／NO_PROXY 的八個大小寫變數。用安裝 APT 套件的同一個 sudo 身分讀生效設定，並查 guest 登入環境、系統環境和 runner 啟動環境。固定、分主機、兩種自動偵測欄位 `Proxy-Auto-Detect`／`ProxyAutoDetect` 都要覆核。讀取失敗或仍有代理就停在下載套件及註冊之前，證據只記判定。 [Homebrew][brew] · [Lima 2.3.0 代理來源][lima-proxy-source] · [Lima 預設設定][lima-template] · [Ubuntu APT 代理][apt-proxy]
- **回路位址（loopback）與私人網段負件。** 註冊前先讀回當次 clone 的生效設定，確認 VZ 預設 user-mode 網路和 `hostLoopback: false`。在 Mac 本機確認只聽 `127.0.0.1:18091` 的測試服務當下可達。套 guest 出站限制前讀回既有規則，確認沒有規則先擋住測試。用實際 runner 身分從 guest 連 Lima 的主機端點 `192.168.5.2:18091`，確認同一服務遭拒，且同一身分當下仍能連 GitHub HTTPS。上述條件齊全才算 Lima 的回路限制通過。另做網段測試，用防火牆原本允許的 TCP 443，以同一個 guest、身分、受控端點及仍監聽的服務比對，套規則前可達、套用後應遭拒，GitHub 與套件站 HTTPS 仍可達。要讓 staging 與 CI 共存，另證明受權管理端可達 staging，而 CI runner 遭拒。若拓撲原本不可達，只能證明整體隔離。若 Mac 或 staging 另有 CI guest 可達的公開入口，也要驗證封鎖或改用隔離測試網路。所有負件只測本人控制的測試服務。對照無法成立、應拒連卻成功或原因不明，都先停。重開機或換 clone 後要重做。 [Lima user-mode 網路][lima-net] · [Ubuntu nftables][nft]
- **每個工作用新的 ephemeral guest。** 從無註冊狀態或憑證的停機基礎 VM，用新的 UUID 建 clone。clone 失敗就停，不啟舊機。不接 fork PR 或不可信寫者的工作。核對官方 runner 下載 SHA256，短效 token 以不顯示的方式只傳入當次註冊環境，避免落檔、進歷史或進 log。每個專用標籤同時只准有一台 runner。完工後讀回該 runner ID 已清除並回收 guest。離線殘留要先讀回 ID，經核准移除確屬本輪的登記，或等自動清除。殘留未清時暫走 hosted，等讀回 ID 消失再使用該標籤。 [Lima clone][lima-clone] · [GitHub 新增 runner][gh-add] · [官方 runner 下載][gh-releases] · [GitHub 移除 runner][gh-remove]
- **同一個受審的版本。** 維護者在試跑私庫以固定 tag 指向受審 workflow 提交。Hosted 基準、Mac 實跑、預期失敗與離線回退一律用同一個 tag。每次派工前讀回 tag 的完整 commit。工作內核對 `GITHUB_WORKFLOW_SHA`、實際 checkout SHA 與 tree，並從 GitHub 讀回該次 run 的 head SHA 和結論。任何漂移或缺回執都不算成功。 [GitHub workflow 版本欄位][gh-vars]
- **Staging 回執要對應本次部署。** Mac mini 每次部署產生新的 `deploymentAttemptId`。在獨立 staging VM 先驗套件指紋、來源 SHA 和原 run，再在當次獨立目錄一次交出完整回執，避免讀到寫了一半的結果。由 MacBook 受權維護者把回執上傳到同一核准的私有 GitHub Release。Mac mini 讀回並核對回執指紋、內文 ID、來源、套件與原 run。缺本次結果就待驗，保留既有回執。驗兩個負件。先用同一包送第二次並在它寫出回執前停止，確定舊回執無法讓第二次通過。再把第一次回執改為第二次預期檔名，確定內文 ID 不符仍被拒。另驗還原前版與資料、讀回 URL 及版本，並確認測試資料與正式秘密隔開。 [GitHub CLI 上傳][gh-release-put] · [GitHub CLI 下載][gh-release-get]

本人只需決定兩件事。

1. 是否等主線告一段落後，在到手筆電跑一次 OPS 專用試點。建議只批准這一次，先量真機規格與隔離，現役 CI 照常。
2. 筆電離線時要不要有付費備援。建議先保留 hosted 並設支出上限，從當期實際餘額起算。額度不足時暫停低優先 CI 或合併。需要付費額度或 Pro 的私庫保護，再由本人登入 GitHub 核准。

## 查證界線

本輪只做來源與 GitHub GET 盤點、官方文件查價及研究交付。任務工作樹及主 repo 未找到 CLAUDE.md／AGENTS.md 檔案，讀工作區 CLAUDE.md、任務指示、共用環境頁及 CI_ACCEPTANCE.md 作業。Assistant 外層代跑 `python3 /home/chenkuichen/.config/jcv-development/shared-context.py check`，回報 exit 0、PASS、revision 143、state SHA256 `a3740b12bc2b29526af3c7f5032d0f034dd7e81e8b73d1f7cbd70619bf5e9f49`。我核對與環境頁相符。Mac 真機、runner 註冊、設定變更、備援與部署、當期帳單、舊磁碟內容均未驗。查閱外部連結的日期均為 2026-11-21。GitHub 原始用量取台北 10/22 22:00 到 11/21 22:00 半開區間，詳細欄位與重算規則在 [原始 JSON](macbook-pro-ci-usage.json)。

## 附表　每支 workflow 的路由與時長

固定來源為 API 讀到的預設分支 SHA，另讀四個常用分支。表中的「工作流」時間是同一 run attempt 第一個實跑 job 開始至最後一個實跑 job 結束，可能含兩個 job 之間的等待。「Job」平均與最長只算執行秒數。工作流同路徑的舊版及分支樣本一併計入，不能拿單行歷史數字推算新版或新硬體性能。可從原始 JSON 按 job 名、run、attempt 和實際 runner 重算。

- `U24` 是 `ubuntu-24.04`，`U` 是 `ubuntu-latest`。
- `S1` 是 `[self-hosted, jcv-code-dev-ci]`，`S3` 是 `[self-hosted, jcv-ci-1, jcv-podcast]`，`S4` 是 `[self-hosted, jcv-ci-1, p4]`。標籤 `jcv-ci-1` 在歷史上也掛在開發機，不能單靠標籤辨識實體。
- `SB` 是 `[self-hosted, jcv-staging-ci-1307-20261009]`。自架不是本票已建立的 Mac runner。
- `H` 是 repo 變數 `CI_HOSTED_AVAILABLE` 按 GitHub 字串比較規則等於 `true`，不分大小寫。

| Repo／workflow（預設分支） | Job 與 `runs-on` | 工作流 n / 平均 / 最長（分） | Job n / 平均 / 最長（分） |
|---|---|---:|---:|
| P1 [`backlog-sentinel.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/.github/workflows/backlog-sentinel.yml) | `backlog-tracker` H→U24，否則 S1 | 112 / 0.45 / 8.05 | 112 / 0.45 / 8.05 |
| P1 [`charter-owner-ledger-lint.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/.github/workflows/charter-owner-ledger-lint.yml) | `lint` U24 | 2 / 0.68 / 0.70 | 2 / 0.68 / 0.70 |
| P1 [`ci-hosted-fallback.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/.github/workflows/ci-hosted-fallback.yml) | `recover` 表達式 H→U24，否則 S1。現行 job 條件排除 H=true | 45 / 0.33 / 0.57 | 45 / 0.33 / 0.57 |
| P1 [`ci-queue-slo.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/.github/workflows/ci-queue-slo.yml) | `queue-slo` H→U24，否則 S1。手動 bootstrap 分支呼叫 reusable workflow | 4 / 0.78 / 1.53 | 4 / 0.78 / 1.53 |
| P1 [`ci-runner-bootstrap.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/.github/workflows/ci-runner-bootstrap.yml) | `runner-bootstrap` 固定 SB | 無樣本 | 無樣本 |
| P1 [`ci.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/.github/workflows/ci.yml) | `detect-paths` H 或手動 hosted→U24，否則 S1。`verify-local`、`verify-agent-bridge` H→U24，否則取 detect 輸出 pool 或 S1 | 433 / 87.24 / 917.00 | 876 / 21.81 / 160.65 |
| P1 [`nightly-health.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/.github/workflows/nightly-health.yml) | `health` H→U24，否則 S1 | 28 / 1.24 / 2.28 | 28 / 1.24 / 2.28 |
| P1 [`pr-scope.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/.github/workflows/pr-scope.yml) | `pr-scope` H→U24，否則 S1 | 323 / 0.24 / 1.08 | 323 / 0.24 / 1.08 |
| P1 [`runner-cancel-canary.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/.github/workflows/runner-cancel-canary.yml) | `runner-canary-preflight` U24，`runner-cancel-victim`、`runner-cancel-successor` 固定 S1 | 無樣本 | 無樣本 |
| P1 [`visual-canonical-gate.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/.github/workflows/visual-canonical-gate.yml) | 路徑檢查及 `canonical-visual`（顯示名 `daily-waiting` 或 deferred）H→U24，否則 S1 | 171 / 1.71 / 4.43 | 182 / 1.60 / 3.98 |
| P1 [`weekly-health.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/.github/workflows/weekly-health.yml) | `health` H→U24，否則 S1 | 4 / 1.14 / 1.35 | 4 / 1.14 / 1.35 |
| P3 [`podcast-ci.yml`](https://github.com/qw2811569/jcv-podcast/blob/f8aa2aad9d2d22b9106ea047bb3cd53d9a931561/.github/workflows/podcast-ci.yml) | `fast`／部分事件名 `merge-syntax`、`app-python313`，H、`force_hosted` 或 fork→U，其他 S3 | 306 / 7.62 / 684.20 | 443 / 2.91 / 19.08 |
| P4 [`imap-market-migration.yml`](https://github.com/qw2811569/jcv-courses/blob/226cd6fbcc07e50bd0a39ee7296df1b82ad8975d/.github/workflows/imap-market-migration.yml) | `imap-tests`，fork／手動 hosted／非手動且 H→U24，其他 S4 | 20 / 9.36 / 12.62 | 20 / 9.36 / 12.62 |
| P4 [`p4-ci.yml`](https://github.com/qw2811569/jcv-courses/blob/226cd6fbcc07e50bd0a39ee7296df1b82ad8975d/.github/workflows/p4-ci.yml) | `quick-checks`、`imap-tests`，fork／手動 hosted／非手動且 H→U24，其他 S4 | 141 / 11.65 / 86.60 | 245 / 5.79 / 30.28 |
| RS [`ci.yml`](https://github.com/qw2811569/jcv-self-media/blob/d14bc92630b8f1e51bea39521ed0e80eb0b9e878/.github/workflows/ci.yml) | `forecast-registry`、`test` 固定 U | 79 / 2.17 / 8.53 | 158 / 1.17 / 5.70 |
| RS [`forecast-registry.yml`](https://github.com/qw2811569/jcv-self-media/blob/d14bc92630b8f1e51bea39521ed0e80eb0b9e878/.github/workflows/forecast-registry.yml) | `forecast-registry-main` 固定 U | 1 / 0.35 / 0.35 | 1 / 0.35 / 0.35 |
| OPS [`check.yml`](https://github.com/qw2811569/jcv-ops/blob/5cf2a409a6d24e8d93720b27ca281593636b3f4d/.github/workflows/check.yml) | `check` H→U，否則 S1 | 135 / 0.65 / 1.75 | 135 / 0.65 / 1.75 |

常用分支另讀 GitHub branch head，P3 release `4a1aa20b` 保留同路由，兩個 job 上限均 20 分鐘。P3 預設分支 `f8aa2aad` 兩個都為 6 分鐘。P4 `feat/imap-v34` `41f9dd5d` 當前 tree 無 workflow 檔，`feat/imap-v35-stability` `d91b4f82` 的 `imap-market-migration.yml` 固定 S4、上限 15 分鐘。預設分支已有 hosted 路由，是否適用這兩個舊 target 的 PR 需驗同 head 的真觸發。RS `research/entry-20261112` `0fe5992a` 的三個 job 都是 H→U、否則 S1。以上四分支也都讀到 `protected: false`。分支完整 SHA 和各 YAML 定義在 JSON 的 `additionalBranches`。

### API 仍登記 active、預設分支無檔的工作

這些路由按本機 Git 歷史最後能讀到的版本列，API 的 active 欄位不保證今天能觸發或是正式必驗。JSON 留每個歷史來源 SHA。由各 repo 主責確認還在使用的分支，再在該 ref 重驗。

| Repo／歷史 workflow | Job 與來源版本路由 | 工作流 n / 平均 / 最長（分） | Job n / 平均 / 最長（分） |
|---|---|---:|---:|
| P1 [`chips-replay.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/dcbb289bc799f460749b37a4ab63f1e247d7ee51/.github/workflows/chips-replay.yml) | `replay` U24 | 無樣本 | 無樣本 |
| P1 [`chips-window-replay.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/878aebeb57fc0d44e78cb459c33fbe34de60e7dd/.github/workflows/chips-window-replay.yml) | `replay` U24 | 無樣本 | 無樣本 |
| P1 [`ci-budget-fixture-cold-cleanup.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/5d3e8a90504d416ef373f6e333e25d042f11feb0/.github/workflows/ci-budget-fixture-cold-cleanup.yml) | `detect-paths`、`verify-local` U | 無樣本 | 無樣本 |
| P1 [`ci-budget-fixture-head-mismatch.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/5d3e8a90504d416ef373f6e333e25d042f11feb0/.github/workflows/ci-budget-fixture-head-mismatch.yml) | `detect-paths`、`verify-local` U | 無樣本 | 無樣本 |
| P1 [`ci-budget-fixture-missing-filter.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/ffda2261d9114dffe71afc002496fea5d844b325/.github/workflows/ci-budget-fixture-missing-filter.yml) | `detect-paths`、`verify-local` U | 無樣本 | 無樣本 |
| P1 [`ci-budget-fixture-no-actions.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/ffda2261d9114dffe71afc002496fea5d844b325/.github/workflows/ci-budget-fixture-no-actions.yml) | `detect-paths`、`verify-local` U | 無樣本 | 無樣本 |
| P1 [`ci-budget-fixture-pass.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/ffda2261d9114dffe71afc002496fea5d844b325/.github/workflows/ci-budget-fixture-pass.yml) | `detect-paths`、`verify-local` U | 無樣本 | 無樣本 |
| P1 [`ci-budget-fixture-skip.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/ffda2261d9114dffe71afc002496fea5d844b325/.github/workflows/ci-budget-fixture-skip.yml) | `detect-paths`、`verify-local` U | 無樣本 | 無樣本 |
| P1 [`ci-budget-fixture-slow-api.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/5d3e8a90504d416ef373f6e333e25d042f11feb0/.github/workflows/ci-budget-fixture-slow-api.yml) | `detect-paths`、`verify-local` U | 無樣本 | 無樣本 |
| P1 [`ci-budget-fixture-timeout.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/ffda2261d9114dffe71afc002496fea5d844b325/.github/workflows/ci-budget-fixture-timeout.yml) | `detect-paths`、`verify-local` U | 無樣本 | 無樣本 |
| P1 [`ci-dev-server-fixture.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/9adf0c2d91c29447f83bcf00e4cfa1321b326d50/.github/workflows/ci-dev-server-fixture.yml) | `old-leak`、`new-clean`、`term-ignore`、`readiness-timeout`、`exit-before-ready`、`start-skipped`、`stuck-state-read`、`verdict` U | 無樣本 | 無樣本 |
| P1 [`keep-releases-replay.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/caf05bb12969817faedd7d111957810302a2c27f/.github/workflows/keep-releases-replay.yml) | `replay` `ubuntu-22.04` | 無樣本 | 無樣本 |
| P1 [`staging-ci-pr-reference-canary.yml`](https://github.com/qw2811569/portfolio-dashboard/blob/c736219b7dcbc962c5b3411fde91c7974d040d35/.github/workflows/staging-ci-pr-reference-canary.yml) | `observe-reference` 呼叫 reusable，內層固定 U | 無樣本 | 無樣本 |
| P3 [`friday-operator-ci.yml`](https://github.com/qw2811569/jcv-podcast/blob/6ce2643f76ad7a552969269794a337748928c21c/.github/workflows/friday-operator-ci.yml) | `friday-operator` S3 | 24 / 24.61 / 29.22 | 24 / 24.61 / 29.22 |
| P3 [`podcast-desktop-preflight-native.yml`](https://github.com/qw2811569/jcv-podcast/blob/6ce2643f76ad7a552969269794a337748928c21c/.github/workflows/podcast-desktop-preflight-native.yml) | `native-supplemental` S3 | 1 / 6.12 / 6.12 | 1 / 6.12 / 6.12 |
| P3 [`podcast-desktop-preflight.yml`](https://github.com/qw2811569/jcv-podcast/blob/6ce2643f76ad7a552969269794a337748928c21c/.github/workflows/podcast-desktop-preflight.yml) | `focused-contracts` U | 無樣本 | 無樣本 |
| P4 [`imap-hosted-pilot.yml`](https://github.com/qw2811569/jcv-courses/blob/0ee4c20b3402ff0790db35049dd30ca2d457a561/.github/workflows/imap-hosted-pilot.yml) | `webkit` U | 無樣本 | 無樣本 |
| P4 [`p4-refdata-shadow.yml`](https://github.com/qw2811569/jcv-courses/blob/a90a6c6e4d07171677ba92e0b3e196748d26308d/.github/workflows/p4-refdata-shadow.yml) | `offline-tests` S4 | 2 / 12.13 / 17.63 | 2 / 12.13 / 17.63 |

[gh-protected]: https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches
[gh-self]: https://docs.github.com/en/actions/reference/runners/self-hosted-runners
[gh-secure]: https://docs.github.com/en/actions/reference/security/secure-use
[gh-env]: https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments
[gh-expr]: https://docs.github.com/en/actions/reference/workflows-and-actions/expressions
[gh-remove]: https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/remove-runners
[gh-vars]: https://docs.github.com/en/actions/reference/workflows-and-actions/variables
[gh-workflow-run]: https://cli.github.com/manual/gh_workflow_run
[gh-release-put]: https://cli.github.com/manual/gh_release_upload
[gh-release-get]: https://cli.github.com/manual/gh_release_download
[gh-rerun]: https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs
[gh-token]: https://docs.github.com/en/rest/actions/self-hosted-runners#create-a-registration-token-for-a-repository
[gh-label]: https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/apply-labels
[gh-add]: https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/add-runners
[gh-releases]: https://github.com/actions/runner/releases
[gh-price]: https://docs.github.com/en/billing/reference/actions-runner-pricing
[gh-bill]: https://docs.github.com/en/billing/concepts/product-billing/github-actions
[gh-dec]: https://github.blog/changelog/2025-12-16-coming-soon-simpler-pricing-and-a-better-experience-for-github-actions/#update
[apple-spec]: https://www.apple.com/macbook-pro/specs/
[apple-fv]: https://support.apple.com/guide/mac-help/protect-data-on-your-mac-with-filevault-mh11785/mac
[apple-sleep]: https://support.apple.com/guide/mac-help/set-sleep-and-wake-settings-mchle41a6ccd/mac
[apple-rosetta]: https://developer.apple.com/documentation/virtualization/running-intel-binaries-in-linux-vms-with-rosetta
[lima-auto]: https://lima-vm.io/docs/usage/autostart/
[lima-net]: https://lima-vm.io/docs/config/network/user/
[nft]: https://manpages.ubuntu.com/manpages/noble/en/man8/nft.8.html
[apt-proxy]: https://manpages.ubuntu.com/manpages/noble/en/man1/apt-transport-http.1.html
[lima-vz]: https://lima-vm.io/docs/config/vmtype/vz/
[lima-arch]: https://lima-vm.io/docs/config/multi-arch/#rosetta
[lima-proxy-source]: https://raw.githubusercontent.com/lima-vm/lima/v2.3.0/pkg/cidata/cidata.go
[lima-template]: https://raw.githubusercontent.com/lima-vm/lima/master/templates/default.yaml
[lima-clone]: https://lima-vm.io/docs/reference/limactl_clone/
[lima-snap]: https://lima-vm.io/docs/config/snapshots/
[lima-license]: https://github.com/lima-vm/lima/blob/master/LICENSE
[colima]: https://github.com/abiosoft/colima
[orb-license]: https://docs.orbstack.dev/licensing
[orb-head]: https://docs.orbstack.dev/headless
[orb-machine]: https://docs.orbstack.dev/machines/
[utm]: https://mac.getutm.app/
[utm-license]: https://mac.getutm.app/licenses/
[utm-vz]: https://docs.getutm.app/settings-apple/virtualization/
[utm-head]: https://docs.getutm.app/advanced/headless/
[utm-snap]: https://docs.getutm.app/advanced/snapshots/
[tart-license]: https://github.com/cirruslabs/tart/blob/main/LICENSE
[tart-start]: https://tart.run/quick-start/
[container]: https://github.com/apple/container
[brew]: https://brew.sh/
[pw]: https://playwright.dev/docs/intro
[tailscale]: https://tailscale.com/docs/features/tailscale-ssh
[tailscale-price]: https://tailscale.com/pricing
[gcp-e2-cpu]: https://cloud.google.com/skus/?currency=USD&filter=92C8-7C92-6AEF
[gcp-e2-ram]: https://cloud.google.com/skus/?currency=USD&filter=FD4D-A383-8DAB
[gcp-t2d-cpu]: https://cloud.google.com/skus/?currency=USD&filter=B70B-A9A7-97BC
[gcp-t2d-ram]: https://cloud.google.com/skus/?currency=USD&filter=73AA-471D-8CE5
[gcp-disk]: https://cloud.google.com/compute/disks-image-pricing
[gcp-ip]: https://cloud.google.com/vpc/pricing#ipaddress
[p1-pr-scope]: https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/.github/workflows/pr-scope.yml
[p1-queue]: https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/scripts/check-ci-queue-slo.mjs
[p1-workflow]: https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/.github/README-workflows.md
[p1-staging]: https://github.com/qw2811569/portfolio-dashboard/blob/19ad32590e58f5ca2f71c2069ac8a3ffb16357f6/docs/decisions/2026-10-09-staging-ci-bootstrap-1307.md
[p3-staging]: https://github.com/qw2811569/jcv-podcast/blob/f8aa2aad9d2d22b9106ea047bb3cd53d9a931561/docs/superpowers/plans/2026-10-20-p3-completion.md
[p4-staging]: https://github.com/qw2811569/jcv-courses/blob/226cd6fbcc07e50bd0a39ee7296df1b82ad8975d/docs/ops/dev-vm-p4/scheduled/v34-staging/brief.md
