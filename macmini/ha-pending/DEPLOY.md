# HA-inbox 待裁清單（ha-pending）部署與使用手冊

**本工具本身唯讀。** 每次執行會依設定檔呼叫各 repo 的唯讀檢查程式。各 repo 負責依 `jcv.prod-check/v1` 保證其程式只讀取資料，不讀印憑證、不發通知、不改服務狀態。本工具不修改 `HA-inbox.md`，不新增排程，也不常駐。

## HA 每次醒來執行指令

```sh
/usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/current/ha_pending.py
```

常用旗標：
- `--inbox <路徑>`：改讀指定檔案（預設 `/Volumes/JCV-Projects/tools/handoff/HA-inbox.md`）。
- `--now <ISO 時間>`：固定基準時間（例如 `2026-12-12T12:05:00+08:00`），方便重現與測試。
- `--since <YYYY-MM-DD>`：只檢查該日期（含）之後的請求。
- `--json`：輸出結構化 JSON。
- `--prod-checks <路徑>` 指定正式機檢查設定檔。只使用可信任的設定檔，內容決定會執行哪些程式。
- `--prod-watch-state <路徑>` 指定 `prod-watch-state.json` 路徑（預設 `~/Library/Logs/jiucai-disk-watch/prod-watch-state.json`）。
- `--no-prod-checks` 完全略過正式機檢查與 `prod-watch-state.json` 讀取，不讀設定、不執行指令，JSON 也省略 `prod_checks`。
- `--self-test` 只用內建合成樣本，不讀真實 inbox 或檢查設定，不啟動外部程式。結束碼 `0` 表示通過。

## 正式機異常

t8 維護 `/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/prod-checks.json`。設定放在 release 外，換版或回退時會保留。初次設定可從 [五個 repo 的範例](prod-checks.example.json) 複製，所有檢查預設停用。

```json
{
  "schema": "jcv.ha-pending.prod-checks/v1",
  "repos": [
    {"repo": "demo", "argv": ["/usr/bin/python3", "-I", "-B", "/example/current/check.py"]},
    {"repo": "other", "argv": null}
  ]
}
```

- 新增時，在 `repos` 陣列加一筆。名稱不可重複，須與檢查輸出的 `repo` 相同。啟用時填入該 repo 提供的 `argv`，執行檔用絕對路徑，各參數分開寫。程式應指向正式版 `current`，不要使用開發目錄或夾帶憑證。
- 停用單一 repo 時將 `argv` 改回 `null`。報告會列為「尚未提供檢查」。設定檔缺漏、格式錯誤或清單為空會顯示「正式機檢查設定讀不到」，計一項異常。
- 按設定順序執行，不經 shell。工作目錄為 `/`，標準輸入接 `/dev/null`。只傳入 `HOME`、`PATH=/usr/bin:/bin:/usr/sbin:/sbin`、`TZ=Asia/Taipei`、`LANG=en_US.UTF-8`。
- 每支最多 60 秒，整批共用 300 秒。逾時會終止整個程序群組。總時間耗盡後，剩餘指令標示「未執行（總時間用完）」，計入檢查失敗。
- 每支 stdout 只接受一個 UTF-8 JSON 物件，上限 64 KiB。非零結束碼、超量、空的 `items` 或不合契約會列為檢查失敗。stderr 遮罩後只取末尾 200 字，原因和項目說明各限 200 字。超長診斷若截斷一行，該行殘段一律遮罩。
- 暫停個別檢查項目（選填 `paused`）：在該 repo 項目加上 `"paused": {"items": ["item-1", "item-2"], "reason": "暫停原因", "until": "2027-04-01"}`（或確定不再恢復時 `"until": null`）。三個鍵缺一不可也不能多寫；`items` 須為非空的字串陣列（對應檢查輸出的項目 `id`）；`reason` 須為非空白字串（會經遮罩處理）；`until` 須為 `YYYY-MM-DD` 的真實日期或 `null`。`null` 只用在確定不再恢復的項目；暫時停的照舊填日期。空字串、數字、布林或其他任一格式不符都會報「正式機檢查設定讀不到」。
- `paused` 只用在我們自己停掉的東西，不可以拿來蓋真的故障。列在 `items` 的項目不管回什麼狀態都不計異常、不計待判定、不單獨列行，但同一 repo 的其他項目照常檢查與列報；有實際對到項目時，有日期會印「已暫停 N 項（原因；到日期）：repo｜名稱…」，`until` 為 `null` 時不印「；到 …」（印「已暫停 N 項（原因）：repo｜名稱…」）；`--json` 也會保留原本的 `items` 狀態並附上實際對到的 `paused` id 陣列與 `paused_until`（不恢復時為 `null`）。檢查程式失敗（逾時、壞 JSON、非零結束碼）時，「檢查失敗」照常列出，暫停蓋不掉。
- 有填日期的項目，過了 `until` 不會自己恢復，也不會自動提醒到期；恢復排程後必須手動將 `paused`（或該項目）從 `prod-checks.json` 拿掉。

工具成功讀取 inbox 後才會執行檢查。inbox 不存在時仍以結束碼 `2` 返回。正式機異常或檢查失敗不改變原有結束碼，HA 仍可讀取待裁清單。

文字報告先列 `prod-watch` 超過 24 小時未結案告警（逾期未修／未排期／狀態檔或項目異常），再列各 repo 異常項目、檢查失敗、未提供的 repo，最後在 `### 已排期` 列近 7 天 HA-inbox 已有修好日期且尚未到期的告警。全部正常時只顯示一行。日期不適用時以 `—` 表示。JSON 的 `prod_checks.repos` 依設定順序保留各 repo 的 `status`、完整 `items`、`total`、`abnormal` 和 `reason`；`prod_checks.prod_watch_alerts` 保留 `error`、`urgent`、`scheduled`。設定錯誤見 `prod_checks.error`。

### prod-watch 長期告警置頂

- 讀取 `~/Library/Logs/jiucai-disk-watch/prod-watch-state.json` 的 `active_issues`（拒絕 symlink、超量檔與非 `jcv.prod-watch-state/v1` 格式）。狀態檔讀不到、格式錯誤，或單一項目非物件／缺有效 `first_seen_utc`／`first_seen_utc` 位於未來（容許 5 分鐘誤差）或時區轉換溢位，一律列在 `## 正式機異常` 最前面；任何解析例外只影響本段，不會擋住 HA-inbox 待裁清單。
- `first_seen_utc` 超過 24 小時的告警，依最久優先排在「正式機異常」最前面，標示「第 N 天」與遮罩後摘要。
- 檢查 `HA-inbox.md` 近 7 天（含 `--since` 之前的行，排除 `prod-watch`／`agy-watcher`、晚於基準時間超過 1 小時的行，以及最後一欄回覆期限欄）是否有該告警 key（完整邊界比對）後面、下一個告警 key 之前寫了修好日或取消排期：
  - 只認兩種寫法：`修好日 <日期>`、`<日期> 修好`（日期支援 `M/D` 與 `YYYY-MM-DD`，允許空白與半形／全形冒號；不認「修不好」、回覆期限與其他裸日期）。同一串以 `、` 連結的 key 共用後面的修好日。
  - 多行提到同一告警時採最新一行：最新寫 `取消排期` 即回到未排期。
  - 日期未過（`today <= fix_date`，台北時間）：改列 `### 已排期` 並附日期；此時不會顯示「全部正常」。
  - 日期已過仍未解除（`today > fix_date`）：排回「正式機異常」最前面，標示「過期未修（原訂 M/D）」。

---

## jcv-ops 正式機唯讀檢查

HA 每小時呼叫的 argv 如下。檢查只讀本機檔案，不連網、不發通知。

```sh
/usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/current/ops_prod_check.py
```

stdout 回傳一個 `jcv.prod-check/v1` JSON。檢查完成回傳 0，異常看各項的 `status`。
自媒體的正式機檢查從 `/Volumes/JCV-Projects/runtime/jcv-ops/state/macbook-monitors/deploy-drift.json` 讀取 `macbook_versions.rk.current`（小寫 40 碼 SHA，無法取得時為 `null`）和 `received_at`（回報接收時間）。不傳送連結路徑。
`prod-watch` 涵蓋巡檢與告警流程，無法確認 Telegram 實際送達。
`transcripts` 只比對已有 `published.mp3` 的最大集數和該集文字檔。逐字稿流程可能先產生文字再寫入音檔。
若 MacBook 排程停了，新集音檔也可能沒有寫入，本項即使顯示 `ok` 也只能證明上一集有逐字稿或仍在寬限期。
`imap-backup` 依最後一個 `runId` 判斷。執行中尚未寫入 `RUN_OK` 時也會告警，不含 `runId` 的 `FAILED` 只歸到尚未成功的最後一輪，不會改寫先前的成功結果。

`imap-recovery-mount` 每次檢查 `/Volumes/jcv-imap-recovery`。該路徑是目錄且 `st_dev` 與 `/Volumes` 不同時回報 `ok`，否則回報 `log_error`，提示本人用密碼掛上。測試可用 `--paths` 的 `volumes` 替換 `/Volumes`。`mount_state` 保留相容性，巡檢不再讀取狀態檔。

`podcast-drive-login` 只用 `lstat` 讀取 `~/.config/jcv/podcast-drive/oauth.json` 的修改時間（**絕不開啟、讀取或雜湊檔案內容**），並改看真的連過雲端的結果，不再用滿 5 天／7 天到期判斷。檔案不存在或非一般檔案（例如捷徑、目錄）列為 `empty`；修改時間位於未來超過 5 分鐘列為 `log_error`。連線證據取兩者中時間最新的那個（未來超過 5 分鐘的時間不算數）：（一）`~/.local/state/jcv-podcast/drive-feed/batch-receipts/<集>/*.json`（只取 `schema`、`mode`、`checked_at_utc`、`listing.source`、`listing.direct_files`；最多看修改時間最新的 20 個檔、每檔上限 2 MiB；`schema` 必須為 `drive-batch-receipt/v1`、`mode` 為 `live`、`listing.source` 為 `drive-api`、`checked_at_utc` 須含日期、時間與時區、且 `direct_files` 為大於 0 的整數才算真的連上，壞檔或超限檔跳過）；收據資料夾不存在、不是目錄或讀不到時列為 `empty` 並寫明 `batch-receipts`。（二）選填的 `~/.local/state/jcv-podcast/drive-login-probe.json`（`{"schema":"jcv.drive-login-probe/v1","checked_at_utc":"…","ok":true|false,"reason":"短字串"}`）；沒有這個檔屬正常、不報錯。最新一次連上在 8 天內列為 `ok`（寫「最近一次真的連上：<時間>」）；超過 8 天沒有任何一次連上列為 `stale`；探測結果為 `ok: false` 列為 `log_error`（同一秒以失敗優先）並附上經 `safe_summary` 遮罩的 `reason`。若 `oauth.json` 修改時間比最新一次連上還新（剛重新登入過），狀態不變，文字補「登入檔之後換過，還沒連過」。

`prod-schedule-paths` 以 `plistlib` 讀取 `~/Library/LaunchAgents/*.plist`（只讀 `Label`、`Program`、`ProgramArguments`、`WorkingDirectory`，並檢查 `.plist` 本身與路徑參數經 `realpath` 解析後的目標，**不讀也不輸出 `EnvironmentVariables`**）。路徑會先正規化 `..`、`//` 並支援 `--set=ROOT=/路徑` 與 `:` 串接值；原字串或解析後任一指向 `/Volumes/JCV-Projects/app/` 或 `.worktrees/`，或出現非豁免的無法解析／格式錯誤 plist，即列為 `log_error` 並顯示 Label 與路徑；目錄讀不到或沒有任何 `.plist` 列為 `empty`。已知第三方非標準 plist 與例外理由集中列在 `ops_prod_check.py` 的 `SCHEDULE_PARSE_EXCEPTIONS`、`SCHEDULE_PATH_EXCEPTIONS`（2026-12-23 盤點 65 份：無正式排程指向 `/Volumes/JCV-Projects/app/` 或 `.worktrees/`）。

`drive-backup` 檢查 `~/Library/Logs/jcv-drive-backup/last.json` 與 `~/Library/LaunchAgents/local.jcv.drive-backup.plist`。兩者都不存在時回報 `ok` 並註明「不適用（尚未安裝）」；排程已裝但缺收據或收據異常／非一般檔案列為 `empty`；`result` 為 `running` 且開始超過 6 小時（可能中斷或卡住）列為 `log_error`，6 小時內列為 `ok`；收據時間位於未來超過 5 分鐘或 `ok` 非 `true` 列為 `log_error`；成功但任何一包的 `skipped_secrets` 或 `skipped_large` 非空時列為 `log_error`（「備份成功，但有 N 個檔沒收進去，檔名在收據」；已超過 8 天則列 `stale` 並接在後面）；超過 8 天未成功備份列為 `stale`。不看 `over_limit`、`backup_count` 與 `vanished`。

`drive-backup-pd`（「PD 每日雲端備份」）檢查 `~/Library/Logs/jcv-drive-backup/pd-daily.json` 與 `~/Library/LaunchAgents/local.jcv.drive-backup-pd-daily.plist`，共用同一個檢查函式：成功要在 26 小時內（超過列 `stale`），執行中超過 2 小時列 `log_error`；成功時會另外檢查 `over_limit`（份數超過上限）、`backup_count` 為 `null`（份數沒數到），以及各包 `packages[*]` 內的 `skipped_secrets` 與 `skipped_large` 合計（有檔沒收進去），多項同時成立會全部寫出來（超過 26 小時時一律列 `stale` 並接在後面）；正常且有 `backup_count` 時顯示「最近一次備份成功，已留 N 份」。不看 `vanished`。

`cd-puller` 採兩層檢查：先看現在是不是還卡著，再看近 7 天收據的舊異常解除了沒。（一）現況（不受 7 天收據視窗限制）：依檔案順序讀 `cd-puller.log` 有效輪次（`ok` 為 `true`、非 `dry_run`）記錄各 repo 最後看到的 `sha`（沒帶 `sha` 的輪次如 `LOCK_BUSY` 或連線失敗沿用前值；頂層沒有 `status` 的正常跑完輪次會把未列在 `repos` 的 repo 從追蹤移除，停用的 repo 不會永久告警；元件已經暫停的，要先 `unpause` 才會消）；若最後一個正常輪次的元件回報（含 `skipped_components`）出現 `RELEASE_EXISTS_REFUSED` 即報「換版被拒 <元件>」；若該 `sha` 不等於 `state.json` 的 `last_completed_sha` 且仍在該 repo 的 `manual_gate_shas` 或 `blocked_shas` 中即回報；`state.json` 的 `components` 內 `paused` 為 `true` 的元件亦一律回報（`state.json` 讀不到或格式異常時退回只看收據，不中斷檢查）。（二）近 7 天收據：repo 級閘門一旦被證明通過就持久解除，不會因後續輪次出現 `WAIT_CI`、`WAIT_WINDOW`、`LOCK_BUSY` 或連線失敗而重報。解除證據包含：`cd-puller.log` 任一有效輪次對同 repo 回報 `NO_CHANGE`、`NO_MATCHING_COMPONENTS`、`DEFERRED_SINGLE_COMPONENT_LIMIT` 或帶 `component` 的元件級回報（例如 `WAIT_WINDOW`；須 `ok` 為 `true`、非 `dry_run`、時間未超前超過 5 分鐘，且嚴格晚於閘門，同一秒算閘門贏）；同 repo 任一張嚴格晚於閘門的 `DEPLOYED` 或 `NO_CHANGE` 收據；或 `state.json` 同 repo 的 `last_completed_sha`／`approved_gate_sha` 等於該 repo 級 `MANUAL_GATE` 收據的 `sha`（補齊手動執行未寫入 log 及放行後等時間窗的情境）。較晚出現的新閘門仍照常回報。

`manual-installs` 離線呼叫單一 `/usr/bin/git`（逾時 10 秒、`protocol.allow=never`、不讀使用者 git 設定）從 CD bare mirror（`/Volumes/JCV-Projects/runtime/_cd/mirrors/qw2811569__jcv-ops.git`）讀取目標版本檔案（有 `approved_gate_sha` 且 `cd-puller.log` 最後看到的 `sha` 尚未退回 `last_completed_sha` 時比對 `approved_gate_sha`，否則比對 `last_completed_sha`），逐 byte 比對不走自動換版、採逐檔原樣複製的人工安裝程式：`cd-puller`（4 檔）、`imap-backup`（`macos-backup.py`）、`mount`（`mount-jcv-projects.sh`）、`tool-cache`（`tool-cache.zsh`）、`worker-tmpdir`（`worker-tmpdir.zsh`）、`drive-backup`（`drive_backup.py`，排程 plist 與 runtime 目錄**兩者皆不存在**時才顯示「不適用（尚未安裝）」）與 `live-edit`（`store.py`、`lock_handoff.py`、`mcp_server.py`、`public_router.py`、`deploy.py`，安裝於 `/Volumes/JCV-Projects/runtime/live-edit/ops-app`）。全部相同列為 `ok`（顯示「與已放行的 `<sha>` 相同」或「與 CD 完成版 `<sha>` 相同」）；內容不同、檔案不見、無法讀取或 mirror 缺少該檔（顯示「mirror 讀不到這個檔（檔案壞掉，或 main 已刪掉）」）列為 `stale`（不設寬限時間，訊息寫「要和已放行的 `<sha>` 一樣」或「要和 CD 完成版 `<sha>` 一樣」，repo 確實卡在閘門時補「；最新版還在等放行，也可能是先裝了」，沒卡閘門但最後看到的 `sha` 不等於比對對象時補「；main 有更新的版本還沒換完，也可能是先裝了」，僅列元件、檔名與已知短 SHA，不印檔案內容）；缺少有效 SHA、讀不到 mirror、commit 不存在或 git 逾時列為 `empty`（無法比對），不影響其他項目。不列入比對的項目：安裝後會被改寫的設定檔與 `~/.zshenv` 標記區段、main 無對應檔的 `macmini/toolchains` Node 工具鏈、`macmini/linux-test/linux-test`（開發工具，不影響正式機），以及排程 plist（`cd-puller`、`imap-backup`、`drive-backup`、`drive-backup-pd-daily`；複製檔案本身不等於重新載入 launchd，且實測正式機的 `cd-puller`、`imap-backup` plist 與 main 邏輯內容相同但因格式轉換造成位元組不同，逐 byte 比對會誤報）。

多問題前綴與截斷：`cd-puller`、`manual-installs`、`prod-schedule-paths`、`drive-backup`、`drive-backup-pd` 有兩個以上問題時，說明文字開頭會寫「共 N 個問題：」（狀態判斷不變；只有一個問題時文字與原本相同）。`item()` 將 `detail` 限制在 200 字，超過時末尾會寫「…另有未顯示」。

`band-check`（「外接碟檢查：正式碟」）與 `band-check-archive`（「外接碟檢查：封存碟」）分別唯讀檢查 `~/Library/Logs/jiucai-disk-watch/bands.json` 中 `JCV-Projects.sparsebundle` 與 `JCV-Archive.sparsebundle` 各自的壞段與查成日期，共用 `bands-handled.json` 與同目錄 `bands.*.bad`：台北 12:00 以後須查成當天、12:00 以前須查成昨天。`bands.json` 讀不到或格式不對（即使如此仍會一併回報現存的 `bands.*.bad`）、`bands-handled.json` 讀不懂、`bands.*.bad` 或無法掃描 `.bad` 檔時，兩格都會報。`bands-handled.json` 的說明文字分三類：沒有說明（或空白／不在該映像檔底下）視為新壞段（`log_error`，寫「新出現 N 段（段名…）」，若有已知待處理段會在後面補「另有 M 段已知、等處理」並叫 t8）；說明以「未解決：」開頭代表已看過、還在等決定（只剩這類時列 `stale`，寫「M 段已知、等處理（段名…）」，不會蓋住新壞段）；其他非空白說明代表已處理完，不算壞段。核對過哪一個才搬哪一個：`mkdir -p ~/Library/Logs/jiucai-disk-watch/handled && mv ~/Library/Logs/jiucai-disk-watch/bands.<數字>.bad ~/Library/Logs/jiucai-disk-watch/handled/`。處理完壞段或標記已知待決定時，貼上以下指令更新 `bands-handled.json`（保留舊內容、先寫暫存檔再改名；已看過但還沒修好時，`NOTE` 請以 `未解決：` 開頭，例如 `NOTE="未解決：等確認影響範圍"`）：
```sh
BUNDLE="/Volumes/T7 Shield/JCV-Archive.sparsebundle" BAND="段名" NOTE="處理說明" /usr/bin/python3 - <<'PY'
import json, os, pathlib, sys
d0 = pathlib.Path("~/Library/Logs/jiucai-disk-watch").expanduser(); p = d0 / "bands-handled.json"
b, band, note = os.environ["BUNDLE"], os.environ["BAND"], os.environ["NOTE"]
bad = json.loads((d0 / "bands.json").read_bytes()).get("bundles", {}).get(b, {}).get("bad", [])
if not isinstance(bad, list) or band not in bad: sys.exit(f"未寫入：{band} 不在 {b} 的 bad 中")
d = json.loads(p.read_bytes()) if p.exists() else {"schema": "jcv.bands-handled/v1", "bundles": {}}
d.setdefault("schema", "jcv.bands-handled/v1"); d.setdefault("bundles", {}).setdefault(b, {})[band] = note
tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp"); tmp.write_text(json.dumps(d, indent=2) + "\n", "utf-8"); os.replace(tmp, p)
PY
```

**離線測試警告**　`--paths` 未指定的鍵會讀取正式路徑。測試時務必傳入涵蓋 `PATHS` 全部鍵的 JSON 物件或 JSON 檔案。
可用 `--now` 固定 ISO 時間，省略時區時採台北時間。

## 不可變 Release 架構與 CD 契約

`ha-pending` 納管於 repo 根目錄契約 [`deploy/cd.json`](../../deploy/cd.json)：

- **Component ID**：`ha-pending`
- **Runtime 根目錄**：`/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending`
- **Path filters**：`["macmini/ha-pending/**"]`
- **不可變程式目錄**：`/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/releases/<sha>/`（由 `current` symlink 原子切換），僅含：
  - `ha_pending.py`
  - `ops_prod_check.py`
  - `ops_prod_versions.py`（唯讀版本查詢）
  - `ops_heartbeat.py`（只供 MacBook 透過 SSH 寫回報）與 `monitor_summary.py`（摘要遮罩）
  - `release.py`（`preflight` / `prepare` / `activate` / `verify`，僅用 `/usr/bin/python3 -I -B` 標準函式庫）
  - `SHA256SUMS`
- **Healthcheck**：`/usr/bin/python3 -I -B {current_link}/ha_pending.py --self-test`（只測內建樣本，不碰真實 `HA-inbox.md`）
- **人工放行說明**：`deploy/cd.json` 屬於 `manual_gate_paths`，PR 合併後由主控（t8）在 mac-mini 執行 `cd_puller.py approve-contract` 放行並建立 runtime 目錄。

---

## 初次部署／手動操作步驟（備案，交 t8 / HA）

> **注意**：`ha-pending` 不在 `manual_gate_paths` 內。正常路徑是由 t8 在 mac-mini 執行 `cd_puller.py approve-contract` 放行 `deploy/cd.json` 後，由 `local.jcv.cd-puller` 自動完成首次佈署與後續換版。**以下手動 `bootstrap` 步驟僅於 CD 停用或失敗時作為備案使用；CD 啟用中請勿手動執行，避免與 CD 重疊。**

確認 `jcv-ops` 已合併至最新 `main` 後：

```sh
OPS_REPO=/Volumes/JCV-Projects/app/jcv-ops
RUNTIME_ROOT=/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending
COMMIT=$(git -C "$OPS_REPO" rev-parse HEAD)
SHORT_SHA=$(git -C "$OPS_REPO" rev-parse --short=12 HEAD)
BOOT_DIR="$RUNTIME_ROOT/releases/bootstrap-$SHORT_SHA"

mkdir -p "$RUNTIME_ROOT/releases"

# 1. 離線單元測試與自我檢查
/usr/bin/python3 -I -B "$OPS_REPO/macmini/ha-pending/ha_pending.py" --self-test
/usr/bin/python3 -I -B "$OPS_REPO/macmini/ha-pending/test_ha_pending.py" -v

# 2. preflight -> prepare -> activate -> healthcheck
/usr/bin/python3 -I -B "$OPS_REPO/macmini/ha-pending/release.py" preflight \
  --source-dir "$OPS_REPO" --runtime-root "$RUNTIME_ROOT"

/usr/bin/python3 -I -B "$OPS_REPO/macmini/ha-pending/release.py" prepare \
  --source-dir "$OPS_REPO" --release-dir "$BOOT_DIR" --sha "$COMMIT"

/usr/bin/python3 -I -B "$BOOT_DIR/release.py" activate \
  --target "$BOOT_DIR" --link "$RUNTIME_ROOT/current"

/usr/bin/python3 -I -B "$RUNTIME_ROOT/current/ha_pending.py" --self-test
```

## 回退

若需回退至前一版 release `<prev_release_dir>`：

```sh
/usr/bin/python3 -I -B "<prev_release_dir>/release.py" activate \
  --target "<prev_release_dir>" \
  --link /Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/current
```

## Podcast 產出

啟用 jcv-podcast 的 argv 時，另讀 `~/Library/Logs/jiucai-disk-watch/grid.json`。超過 45 分鐘、資料損壞或檢查器失敗時列為讀取異常。排程與產出分列，逐集項目以 `grid-epN-項次` 辨識。只計 `ok` 為正常，`missing`、`late` 為異常，`not_due`、`undefined` 為待判定。沒有異常但仍待判定的 repo 顯示 `pending`。不適用的格子只保留在 grid。巡檢多加格子時，清單照樣顯示，不用跟著改。

已播完或已處理的舊缺項只在 `ha_pending.py` 呈現層熄燈（不動 `grid.json` 與巡檢通知）：
- 播出前格子（1–9、12–14、19、20）：同時滿足 `air_date` 早於台北今天，且該集第 15 格（逐字稿）為 `ok` 時熄燈；缺任一條件（含無效或缺 `air_date`）照舊亮。
- 第 10 格（自動選股名單）：不因播完熄燈。只有在 `/Volumes/JCV-Projects/runtime/jcv-podcast/podcast/data/strategy-evaluation/research-mainline-shadow-index.json`（一般檔案、非捷徑、格式有效）查到 `owner_corrections` 有該集，或該集在 `entries` 的 `sequence` 落於已完成 `reviews` 區間（`start_sequence`..`end_sequence` 且含有效 `review_ref`）時熄燈；讀不到、格式錯誤或查無此集一律照舊亮。
- 播出後格子（11、15–18）與標記 `read_error`、`check_error` 的格子一律照舊亮。
- 熄燈的格子不計異常也不計待判定，在報告最後附加一行「已播完、當時有缺，不用補：EPxx N 項…」（沒有則不印）；`--json` 保留既有欄位名稱，另於 repo 物件加 `suppressed` 清單、於被熄燈的項目加 `suppressed_reason`。
