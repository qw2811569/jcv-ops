# OPS-38 正式產業地圖監看與通知

## 11/27 起：由 MacBook 執行

Home Assistant 在 MacBook 的 `jcv-ops` checkout 執行。先等 OPS-49 的同一版通過 Codex、Claude 審查與 CI，再用已核對指紋的 checkout。OPS-49 只交付程式，不部署。正式機應仍指向 JC-106 的 `/opt/jcv-imap-monitor/releases/a9eb8d72f4e86b0e736f71a8eff06c431d543d7d4561d5a64917cd17ad36e7ae`。OPS-49 的備份在 `/opt/jcv-imap-monitor/backups/ops38-sender-jc106-v1`，不要拿 JC-106 換版用的 `/opt/jcv-imap-monitor/backups/jc106-v1` 來回退通知。

### 上線前

- 先按 JP-98 在正式機裝好 P3 broker。確認 `/run/jcv-imap-alert/sender.sock` 可由 `imap-alert-callers` 使用，且 `{"action":"check"}` 回 `status=ready`、`available=true`。`check` 只驗設定，不會傳 Telegram。
- 本人與 Home Assistant 在正式機放置 `/home/chenkuichen/app/jcv-podcast/podcast/data/production-notify/telegram-channel.json`，設 `enabled: true`，`env_file` 指向 P3 可讀的 0600 env 檔絕對路徑。env 檔放 `TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`，使用現有 Podcast 告警的同一個聊天室。憑證不進 repo、不貼進工單或收據。
- 先跑下表的第 1 至 3 步。第 4 步之前，由 Home Assistant 依 JP-98 的方式，經正式 broker 實送一則**經本人核准的測試訊息**，用獨立測試 ID，文字標明測試。本人確認手機在既有 Podcast 聊天室收到後才啟用。未收到就停，不製造 STOP、不拿舊事件試送，也不要用新 ID 盲目重送。
- 執行端沿用 OPS-41 的 SSH 門檻：檢查 `~/.ssh/google_compute_engine`、`~/.ssh/google_compute_known_hosts` 存在，連線時仍須讓正式機驗金鑰、讓 MacBook 核對固定的主機金鑰。目前只在獲准的 MacBook 放這組檔案。程式會擋非 macOS，但不靠可改名的主機名稱綁定硬體；不能把這組檔案複製到其他機器執行。
- `activate` 取得兩把 outbox 鎖後，先記下切換時間 `incidentCutoffUnixMs`。要送通知，事件入列及下表的事故起點（或更早的保守界線）都須嚴格晚於切換時間。舊事故晚入列也不補送；起點不明只留在 outbox。這個限制預設生效，與是否帶 `--deployment-approved-new-events-only` 無關。
- 兩個監看只在記憶體套用受審的通知規則，不改 JC-106 release。若 broker 未掛上或連線明確遭拒，主監看和心跳照跑，已證明為新事故的待送事件按原退避重試。若送出後失去回覆，記為未確認，不自動重送。

### 六步操作

在 repo 根目錄貼下面的設定。指紋須和通過審查的 PR 一致，不要用本機算出的其他值替代。

```sh
pin='697900abd8e59748343613627159f08995a2161017bdbe3cbaa0139680b60123'
ops38() {
  python3 -B imap-monitor/sender/operate.py "$1" --expected-control-sha "$pin"
}
```

一次只跑一條，核對狀態再往下。每步會留下 repo 內 `.tmp/ops38-sender-receipts/` 的收據。

六步若回 `WAIT_WINDOW`／exit 75 且 `mutationStarted=false`，等安全時窗、鎖釋放或自然輪詢完成，再用同一指紋重跑原步驟。逾時斷線且無完整收據時，不當作 exit 75。

| 步驟 | 指令 | 預期 | 沒達到預期時 |
| --- | --- | --- | --- |
| 1. 檢查 | `ops38 inspect` | `SENDER_PREFLIGHT_READ_ONLY`。確認 JC-106、原有 unit、timer 與 broker。 | broker 不在會回 `approved_broker_socket_unavailable:install_JP98_first`；介面存在但未就緒會回 `approved_broker_check_not_ready`。請 P3 查設定後重跑。其他差異先停，不寫入。 |
| 2. 備份基準 | `ops38 backup` | `SENDER_BASELINE_BACKED_UP`。備份基準，不改通知設定。兩份 outbox 原件到啟用時才備份。 | 目錄已存在、寫入失敗或斷線，保留收據回報。不刪原目錄，不跳到 stage。 |
| 3. 備妥 drop-in | `ops38 stage` | `SENDER_CANDIDATE_STAGED`。只寫本案備份目錄，沒有安裝到 systemd。 | 部分寫入或斷線可用同一指紋重跑；只接受內容與權限正確的檔案。若回漂移錯誤，保留現場並停下，不覆蓋。 |
| 4. 啟用 | `ops38 activate` | `SENDER_ENABLED_AWAIT_NATURAL_POLL`。兩份 outbox 已備份及排除舊佇列，兩個 timer 繼續運作。 | `WAIT_WINDOW` 且 `mutationStarted=false` 可換時段重試。寫入後失敗或連線中斷時不可重跑 activate，照下方回復說明。 |
| 5. 讀回 | `ops38 verify` | `SENDER_LIVE_POLL_CONFIRMED`。兩個服務各有一輪正常的自然輪詢、broker 就緒，且沒有新事件待送或未確認；本輪可為零則。 | 不要手動啟動監看。其他狀態依下段處理。 |
| 6. 確認可回復 | `ops38 rollback-check` | `SENDER_ROLLBACK_CHECKED_READ_ONLY`。核對本案 drop-in、回復意圖與 outbox 備份，不依賴 broker。 | 中斷在 outbox 替換前可能回 `SENDER_INTERRUPTED_ACTIVATION_CHECKED_READ_ONLY`，仍可按下段處理。若有其他設定漂移，停下回報，不手動刪檔。 |

### 判讀通知收據

- `verify` 等兩個服務空閒、拿到兩把 outbox 鎖才讀 unit、journal 與 outbox。journal 和 outbox 的輪詢 ID 須一致，較新的失敗輪詢不能沿用前一輪成功的結果。讀回期間若有新輪詢，依 `WAIT_WINDOW` 說明重試。
- `historicalHeld` 是保留但不補送的舊事件；`timeUnprovenHeld` 是起點無法證明而未送的事件。兩者不算新通知失敗。
- `SENDER_NEW_DELIVERY_PENDING`／exit 3：留收據。看 `brokerReady` 與 `newPending`。請 P3 處理未就緒的 broker，待下次自然輪詢後再 verify；不要手動補送。
- `SENDER_NEW_DELIVERY_UNCONFIRMED`／exit 2：留收據，核對 `newUnconfirmed` 與 `latestPollUnconfirmed`。請本人確認手機、請 P3 對 broker 收據；不要用新 ID 重送。跑 `rollback-check` 評估是否回退。其他讀回失敗也先保留收據、查回復點。

### JC-106 各類告警的事故起點

下表以封存包 `scripts/imap/production-monitor.mjs` 的 15 種告警為準。每種告警只用自己的來源，不借用同輪其他告警的時間。首次發現、寫入 outbox 或觀察到恢復的時間都不能代替事故起點。

| JC-106 告警 | 判定依據 |
| --- | --- |
| `single-failure` | 已驗證的單場 STOP 開始收據；只有 status 計數時，須能對到該輪 STOP 的開始與完成收據、失敗時間與原因，且計數為 1。 |
| `consecutive-stops` | 已驗證連續 STOP 序列的第一場開始時間，不用最後一場。 |
| `attempt-unfinished` | 該次排程的開始收據，不用 30 分鐘後發現未完成的時間。 |
| `stale-release` | 目前發布地圖之後首個缺少的交易日，保守取台北 00:00。 |
| `stale-full` | 最近一份可驗證完整版之後首個缺少的交易日，保守取台北 00:00；找不到完整版就不送。 |
| `missing-early` | 現行地圖及可驗證完整版中，較新資料日之後首個缺少的交易日，台北 16:45。 |
| `missing-full` | 最近可驗證完整版之後首個缺少的交易日，台北 19:30；找不到完整版就不送。 |
| `deadline-missed` | status 仍為 normal 且有已到期的明確期限時，保守用該次期限前的最後成功時間。若 status 已 stale 或 stopped，不能用 watchdog 寫入時間當事故起點，留存不送。 |
| `daily-budget-low` | 有當日用量紀錄時，保守取該台北日 00:00；不拿其他日的額度紀錄推算。 |
| `monitor-heartbeat-missed` | 最後一份可驗證的心跳時間；缺少或讀不到心跳時不送。 |
| `consecutive-failures` | status 只有累計數和最後一次失敗，不能證明整串起點，留存不送。 |
| `early-mismatch` | status 的比對旗標沒有可信的首次不符時間，留存不送。 |
| `reader-unavailable` | 當輪讀取失敗無法證明中斷何時開始，留存不送。 |
| `account-quota-low` | 最近一次額度快照無法證明首次低於門檻的時間，留存不送。 |
| `quota-unverified` | 舊的額度紀錄無法證明未驗證狀態何時開始，留存不送。 |
| `recovered` | 沿用本次連續異常期間保留的最早來源時間，包括被 JC-106 合併而未另行入列的異常。只要有任一來源在切換前或起點不明，這次恢復也不送。 |

### 回復

若啟用失敗回 `recovery=disabled_monitor_restored`，已撤除通知設定並讀回原 unit 和 timer，不要再跑 activate。若回 `rollback_check_required`、SSH 斷線或未取得完整收據，先跑 `ops38 rollback-check`。若檢查顯示啟用尚未寫入意圖或已回復，先回報確認，不手動補檔。

取得回復授權且 `rollback-check` 通過後，貼 `ops38 rollback`，預期 `SENDER_DISABLED_RESTORED`。回復只移除本案 drop-in 及可辨識的暫存殘檔，再重載；保留現有 outbox、事件 ID 及兩個 timer。若重載或讀回逾時，不能當作已回復；再跑 `ops38 rollback-check`，通過才重跑 rollback。已啟動的一輪仍可能完成最後一次發送。以收據及下一輪自然輪詢確認通知已停用，不還原舊 outbox，不切回 JC-53。

## 歷史紀錄（11/22 盤點與舊草稿，請勿照跑）

11/19 到 11/21 共 7 場完整版 STOP，監看留下足以對回其中 6 場的事件。11/21 週六 10:00 是同一次事故的第 4 場，彙總沒有追加該場。11/20 22:40 的 `G-DATA-05` 被寫成「未記錄」。建議等 P3 的通知轉送服務就緒後用 Telegram。正式機當次未開發送，也沒有轉送入口。

**上線包是候選草稿，啟用票須重審，不可直接執行。** OPS-38 交付正式讀回、P4 修法與通知管道建議。等 P3 入口就緒後另開啟用票，由該票重新確認候選、收件人及正式操作授權。

## 正式讀回

Assistant 在台北時間 11/22 01:14:22 代跑。開發機共用環境檢查回 `PASS`，revision 143，state SHA256 `a3740b12bc2b29526af3c7f5032d0f034dd7e81e8b73d1f7cbd70619bf5e9f49`。正式輸出 `OPS38_STOP_HISTORY_READ_ONLY`、`mutationStarted=false`、exit 0，正式身分為 `jcv-dev`。收據留在原工作樹的 `.tmp/ops38-operation-receipts/20261121T171422Z-47746bff/`。核對 `transport.json`、`stdout.txt` 與 `stderr.txt` 指紋。stdout SHA256 為 `f3908c3ebdf45a7c3414413c695c6b29341036ba8953ffa7665cfcc98f7893cc`。監看 outbox 最後檢查是台北 11/22 01:10:01，晚於週六場約 15 小時。以下場次均為台北時間。

11/22 01:50:47，Assistant 以加入日曆排程與上次觸發時間檢查的版本第二次唯讀，收據 `.tmp/ops38-operation-receipts/20261121T175047Z-85e6651f/`，exit 0、`mutationStarted=false`。場次和監看事件與第一次相同。下方命令已更新為單次讀取 timer 屬性的版本，這版在開發機驗過解析，正式機尚未重跑。

| 場次 | 發布 STOP 原因 | 監看記下的內容 |
| --- | --- | --- |
| 11/19 18:30 | `G-DATA-03` | 單場事件，18:40 建立，原因相符 |
| 11/19 20:00 | `G-DATA-03` | 單場事件，20:10 建立，原因相符 |
| 11/19 22:40 | `G-DATA-03` | 22:50 建立當天 3 場的彙總，原因相符 |
| 11/20 18:30 | `G-CAL-01` | 單場事件，18:40 建立，原因相符 |
| 11/20 20:00 | `G-CAL-01` | 單場事件，20:10 建立，原因相符 |
| 11/20 22:40 | `G-DATA-05` | 22:50 建立當天 3 場的彙總，原因寫成「未記錄」 |
| 11/21 10:00 | `G-DATA-05` | 沒有新事件，11/20 的彙總仍只寫 3 場 |

單場走 attempt ID。彙總以第一場 attempt ID、建立時間與當時的 STOP 場數對回同一段連續排程。上述 6 筆正式事件都有實際 STOP 作為依據。11/19、11/20 的早版各發布過一次，隔開兩段連續 STOP。11/20 的三場既有 OPS-28／32 自然排程 journal 讀回也能核對到相同 attempt 和原因。11/02 到 11/18 的留存紀錄裡，41 場完整版有 40 場 STOP，22 場是 `G-DATA-03`、18 場是 `G-CAL-01`，只有 11/18 22:40 成功發布。

### 交 P4 的修法建議

JC-53 用第一場 STOP 的 attempt ID 代表同一事故。事故建立後，場次和文字不改。週六那場接在週五晚上的事故後面，既有 outbox 沒有可核對的第 4 場。建議 P4 保留原事件 ID、原文字與送達狀態，在同一事故另存觀察到的 attempt ID、最新場次與原因，讓唯讀巡檢能讀到後續 STOP。驗收用「週五 3 場、週六再 1 場」重播。彙總仍用原 ID，重跑不補送，事故紀錄能對回 4 場。原先逐場產生的單場事件也保留。若要讓人知道後續整天仍失敗，可由 P4 另定每個發布日最多一則尚未恢復提醒。

11/20 22:40 的原因碼有在發布收據裡。正式監看包的 `monitor-health.mjs` 安全清單缺 `G-DATA-05`，所以通知文字顯示「未記錄」。建議 P4 補已知原因碼和必要的安全細節，驗 `G-DATA-05` 正件仍顯示原碼，任意訊息與秘密仍不會外傳。11/21 週六同樣是 `G-DATA-05`，只憑這個碼無法確認兩場是同一檔或同一來源問題。此次只讀 P4。

### 固定唯讀命令

Assistant 先用開發機外層跑共用環境檢查。PASS 要與當下 `AI_CONTEXT.md` 的 revision 和 state SHA 相符。worker 沙箱同一指令回 `Read-only file system`，原因是共用鎖無法寫入。

```sh
python3 /home/chenkuichen/.config/jcv-development/shared-context.py check
```

下列命令從本票審查版本的 repo root 執行。外層只用固定 SSH 目的機，確認 instance、project、instance ID；不碰 broker socket，不觸發發布或監看。正式讀取服務盤點、不可變的 start／finish 收據和監看 outbox，收據只在開發機落檔。

```sh
python3 -B imap-monitor/build-control.py --inspect --stop-history
python3 -B imap-monitor/outer-operate.py inspect --stop-history --expected-control-sha 1b0061f416235821ad55494ac476bed0d223687970f251858d10a0de677a48c0
```

第一行印出的清單 SHA 必須相符。第二行預期最後非空行 JSON 的 `status=OPS38_STOP_HISTORY_READ_ONLY`、`mutationStarted=false`，程序 exit 0。其他狀態先看原件。台北時間只在 :14–:26、:44–:56 開始，並留足操作時間。避開 watchdog :05／:35、平日 15:10、15:40、16:10、16:40、18:30、20:00、22:40 及週末 10:00 前後各 8 分鐘。程式一次讀取同一個 timer 的上次及下次觸發，包含匯出排程啟用 15 分鐘後的補跑。讀完再查正式服務，若時間太近或服務正在跑，`WAIT_WINDOW`／75 到下一個窗口再跑。

## 通知送到哪裡

| 目的地 | 成本與秘密 | 誰看得到 | 離線與重複 |
| --- | --- | --- | --- |
| P3 既有 Telegram broker（建議） | 沿用同主機服務和原 Telegram 設定，這案不新增秘密或服務費。P3 主責確認原服務能提供正式入口 | P3 現有收件人，由 P3 主責確認。手機是否收到要另有實收回覆 | 監看持久保存事件，broker 依固定 ID 認領，限制每小時 6 次、每天 30 次。明確忙碌或限速可再試。已認領、送達不明、失去回覆等保留未確認，等人核對 |
| 私有 repo 的 GitHub issue | GitHub Free 私有 repo 可用 Issues。自動建單要有該 repo 的 Issues 寫入授權。正式監看帳號目前未證明有既有授權，此票不新增 | 有 repo 讀取權的人。Assistant 可在巡檢時查看，提醒速度取決於巡檢和個人訂閱 | 若日後另案做，把待送記在本機，issue 內帶穩定事件 ID。建立請求若丟回覆，先查已存在的同 ID issue，確認未建立才重試；Issues 端沒有這案可用的原生去重鍵 |

P3 路徑沿目前 repo 的 `podcast/tools/serve-imap-alert.mjs`、`send-imap-alert.mjs` 和 JC-53 的 `2026-11-15-production-monitor-handoff.md`。正式唯讀顯示 broker socket 不存在。應由 P3 主責確認已核准的服務版本、master 通知設定及現有收件人，再提供 `check` 回覆。這項回覆只查設定，仍須真人確認手機收到。GitHub 先保留給 Assistant 人工追蹤，還沒有寫入接線。參照 [GitHub 方案](https://docs.github.com/en/get-started/learning-about-github/githubs-plans#github-free-for-personal-accounts) 和 [GitHub 建立 issue API](https://docs.github.com/en/rest/issues/issues#create-an-issue)。兩種路徑若都依賴正式機主動送出，整台機器停機時都收不到。

等啟用票確認 P3 入口可用，再請本人決定是否送給原 Telegram 收件人。建議保留舊告警紀錄，先不補送，以免開啟時一次收到過往事故。切換後監看首次入列的事件可送出，其中可能有剛完成但前一輪還沒看到的 STOP。已經有彙總事件的舊事故會繼續用原 ID，可能要等新事故或另行核准的測試訊息才會推到手機。

## 候選草稿與離線驗收

候選是 `imap-monitor/sender/` 的兩份 systemd drop-in（只覆寫既有服務的啟動設定），以及封存來源的 `ops38-control.manifest`。固定沿用 OPS-17 的 JC-53 程式包 `f22e38ab7308a11ada603a58f006d8028a2d61992fb11af23e4ee782318e994f`，不替換發布程式、帳本、P3 broker 或網路權限。主監看仍只有 reader 和 broker 的 Unix socket 路徑，獨立心跳只有 broker。測試目的地是開發機臨時 Unix socket，與正式 broker 路徑不同。以下指令跑實際封存包的偵測、Unix RPC 和 outbox，測試注入合成的發布收據與本機假 broker，過程不使用憑證。

```sh
python3 -B imap-monitor/sender/offline-check.py
python3 -B imap-monitor/sender/test_control.py
python3 -B scripts/check.py
```

離線測到三場 STOP 在同一輪首次出現時，送一則彙總。逐場出現時，依現役規則先送兩則單場，再送一則彙總，各自有不同 ID。兩種情況重跑都不重送同一 ID。健康心跳收零則。測試也確認切換前剛完成、切換後才入列的 STOP 可送。目的地明確拒絕、尚未認領時，監看等 10 分鐘後用同 ID 重試。若網路或 socket 斷線且無法知道對方是否已收，監看留 `unconfirmed`，即「通知狀態未確認」，不盲目補送。正式機須由 Assistant 巡檢未確認事件與 broker 可用性。測試用本機收送成功，正式 systemd 生效、Telegram 實送及手機實收仍須另外查證。

## 啟用票待辦

- 先由 P3 主責確認正式轉送入口已存在、預定收件人和 `check` 回覆。重新核對共用環境與正式安全時段。
- 重新審查候選草稿和控制清單，驗證啟用、必要監看與回復。特別核對設定載入或讀回逾時、鎖競爭、保留待送清單與失敗後復原。比對正式機的原始收據，完成核准測試訊息及手機實收。

### 正式六步草稿

**候選草稿，啟用票須重審，不可直接執行。** 下列命令留作啟用票審查材料。若 P3 入口缺失，或 `check` 未回 `ready`／`available=true`，草稿的第一步會停止。啟用票核准的版本才可逐條執行。每步都要驗 exit 0 與表中的最後非空 JSON 行。收據寫開發機 `.tmp/ops38-sender-receipts/`。

```sh
pin=e1942ecbf3f5fa9e62c69559bb8d8ec2121dae8567b1e11b16db27d10d3215c9
# python3 -B imap-monitor/sender/operate.py inspect --expected-control-sha "$pin" --deployment-approved-new-events-only
# python3 -B imap-monitor/sender/operate.py backup --expected-control-sha "$pin" --deployment-approved-new-events-only
# python3 -B imap-monitor/sender/operate.py stage --expected-control-sha "$pin" --deployment-approved-new-events-only
# python3 -B imap-monitor/sender/operate.py activate --expected-control-sha "$pin" --deployment-approved-new-events-only
# python3 -B imap-monitor/sender/operate.py verify --expected-control-sha "$pin" --deployment-approved-new-events-only
# python3 -B imap-monitor/sender/operate.py rollback-check --expected-control-sha "$pin" --deployment-approved-new-events-only
```

| 步驟 | 預期末行的 `status` | 現場結果 |
| --- | --- | --- |
| inspect | `SENDER_PREFLIGHT_READ_ONLY` | 核現役監看、有效權限、套件和原 P3 入口。以監看帳號連 socket，僅查設定 |
| backup | `SENDER_BASELINE_BACKED_UP` | 封存固定回復點 `/opt/jcv-imap-monitor/backups/ops38-sender-v1` 的保護指紋 |
| stage | `SENDER_CANDIDATE_STAGED` | 在回復點放兩份候選設定，核清單指紋。排程照常 |
| activate | `SENDER_ENABLED_AWAIT_NATURAL_POLL` | 取得兩個監看既有的待送清單鎖。備份並核對兩份 outbox，標記已入列的待送事件，再啟用兩份通知設定。排程照常 |
| verify | `SENDER_LIVE_POLL_CONFIRMED` | 等兩個監看都自然跑一輪。核正式套件、實際生效設定、broker 回覆、最新 journal 與是否還有通知未確認 |
| rollback-check | `SENDER_ROLLBACK_CHECKED_READ_ONLY` | 核原監看設定、完整原始 outbox 備份與回復點，確認可撤回的檔案只屬本案 |

啟用前如果有監看正在跑，或其中一份待送清單鎖已被占用，這步回 `WAIT_WINDOW`，不寫啟用意圖也不更新清單。啟用與自動回復期間保持兩個 timer 運作，碰到鎖的當輪監看依既有規則跳過，下一輪仍會照排程啟動。若啟用中途失敗，自動回復會嘗試撤掉通知設定並讀回兩個排程，期間仍持有清單鎖。`STOP`／2 的 `recovery=disabled_monitor_restored` 表示原設定及排程已讀回。`rollback_check_required` 或連線中斷時，先用 `rollback-check` 查正式現場，勿重跑 `activate`。若尚未換過 outbox 且備份中斷，預期 `SENDER_INTERRUPTED_ACTIVATION_CHECKED_READ_ONLY`、`backupStatus=interrupted_before_outbox_replacement`。只有完整備份通過雜湊才回正常 `SENDER_ROLLBACK_CHECKED_READ_ONLY`。

啟用票也須重審回復草稿。取得正式回復授權後，先新跑一次 `rollback-check`，再以同一清單 SHA 走 `rollback`，預期 `SENDER_DISABLED_RESTORED`。回復撤除兩份通知設定，兩個 timer 照常。接下來的新一輪使用原本的關閉通知設定。已在跑的一輪可能照先前設定送出最後一則。送過的 ID、活躍事故及目前 outbox 都保留。用正式回復收據和下一次自然監看查證。OPS-17 的舊驗收要求從未送出或未確認，已不適合驗切換後的保留狀態。
