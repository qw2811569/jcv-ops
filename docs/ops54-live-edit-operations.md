# OPS-54 操作卡：live-edit 連接器與 Funnel 443 公開路由

給 HA 在 mac-mini（一般使用者帳號）執行。本卡與 PR 只含程式、範本與離線 fixture 測試；**沒有任何實機安裝、相容性或上線收據**，以下各項實測結果都「待 HA」。

## 啟用門檻（兩條獨立）

- **入口＋課程（courses）**：OPS-54 PR 通過獨立複核並合併；P4 #154 的課程 origin 已審過並由 HA 部署在 `127.0.0.1:18201`。缺一就不部署本卡。
- **課程 publish**：P4 adapter 依「Ops→P4 publish 可信交接 v1」（共用契約）驗證 Ops 交來的鎖 fd、回本次 `release_id`。HA 12/3 06:0x 裁決以三方隔離收據（Ops `83294989`＋#153 `09c3fe42`＋#154 `d4f8f5fc`）視為已驗；安裝時只用 HA 指定的固定 P4 版本，版本不符就把 `targets.publish`／`qr` 留空，課程只開放內容讀改與 `build`。
- **自媒體（self-media）**：P5 #117（或之後的新 SHA）通過複核前維持 **HOLD**——config 的 `repos.self-media.enabled` 保持 `false`、不安裝 P5 adapter、不建 `~/app/jcv-live/self-media`。HOLD 不影響入口與課程啟用；`check-config` 對停用的 repo 不檢查 adapter。
- 本版**沒有**自動推 GitHub `live`：沒有同步程式、排程、plist 或設定。兩 repo 助理需要時，自己從正式內容 git（`~/app/jcv-live/<repo>`）手動取回；Ops 不替任何 repo 推送或改正式資料。
- P4／P5 若換 head，先對回最終審過版。
- 時段：不要在 12/4 15:00–16:30（台北）安裝、重啟或跑重工作。

## 安全底線

- Funnel 443 的**唯一**目的地是本案路由 `127.0.0.1:18200`。`18080` 是 PD 靜態服務，不是共用入口。
- `18080`、`18081`、`3000`、`8088`、`8443` 不得作 Funnel 目的地或路由上游，也不探測（不 `curl`、`lsof`、`nc`）；程式載入設定時就拒絕。
- 不動 Funnel 8443（Q002）、Podcast、IMAP、PD。程式、安裝器、launchd、回退流程都**不會**切換 Funnel；443 的開與關只由 HA 依第 4、8 節手動執行，各一行指令並寫進收據。歸屬不明就停；不關別人的 443、不 `reset`。
- 秘密：MCP token 只在 `~/.config/jcv-live-edit/mcp-token`（0600），不 `cat` 到對話、收據、log、截圖；收據只寫路徑。`tailscale serve status --json` 原始輸出含 Q002 秘密路徑，只存 0700 備份資料夾、不貼出；比對用 `deploy.py` 的指紋摘要。
- 每個指令後看真實退出碼（`echo "exit=$?"`）；非 0 就停在該步回報代碼，不往下做。

## 0. 固定名稱與位置

| 項目 | 值 |
|---|---|
| 公開 origin | `https://mac-mini.taila0e378.ts.net/`（Funnel 443） |
| 程式 | `/Volumes/JCV-Projects/runtime/live-edit/ops-app/`（`$SHA` 的 `live-edit/*.py`，不含 tests） |
| 設定 | `~/.config/jcv-live-edit/config.json`、`routes.json`（0600） |
| MCP token 檔 | `~/.config/jcv-live-edit/mcp-token`（0600；connector 與 router 讀同一檔） |
| interpreter | config `server.python`：`realpath /opt/homebrew/bin/python3` 的結果（已解析絕對路徑）。launchd、驗證、adapter 都用它；Homebrew 升級 Python 後路徑會變，服務會拒絕啟動，需更新 config 並重產 plist |
| 狀態 | `~/.local/state/jcv-live-edit/`（全域鎖 `locks/global.lock`） |
| 記錄 | `~/Library/Logs/jcv-live-edit/{mcp,router}.{out,err}.log`（不含網址、參數、內容） |
| adapter | `~/.local/share/jcv-live-edit/adapters/courses/`（P4 已審 SHA 匯出；入口 `live-edit/adapter.py`）。self-media 在 HOLD 期間不裝 |
| 內容 git | `~/app/jcv-live/courses`（P4 助理建立）；`~/app/jcv-live/self-media` 等 P5 放行 |
| launchd label | `com.jcv.live-edit.mcp`、`com.jcv.live-edit.router`（本版只有這兩個） |
| loopback 映射 | Funnel 443 → `127.0.0.1:18200`（router）；核准課程路徑／方法 → **原 path** 轉 P4 唯一課程 origin `127.0.0.1:18201`（879x、舊路徑映射與課程授權都在 P4 內）；確切 `/mcp/<token>` → 連接器 `127.0.0.1:18209`。其餘一律 404：根 `/api/*`、pen control／action、兩個 `host.html`（P4 尚無受控主持頁） |

程式強制：router 只聽 `127.0.0.1:18200`；`courses` 上游只能是 `127.0.0.1:18201`、`mcp` 只能是 `127.0.0.1:18209`；連接器只聽 `127.0.0.1:18209`；主持／控制頁與 API（`host.html`、`pen-game-control`、`/pen-game/control|action`）不能設成公開；內容根互不重疊，adapter、interpreter、token、routes、config、state 都不能在內容根內。

LaunchAgent 跑在使用者 GUI 工作階段（`gui/<uid>`）：重開後要**該帳號登入**（自動登入）才會起來。Funnel `--bg` 設定由 tailscaled 保存，重開後仍在；router 沒起來時公開路徑回 502。

執行模型：全服務一把全域鎖，內容修改、`undo`、build／publish／qr 同步執行；另一件進行中就回 `busy_try_later`（什麼都沒做），不排隊、不背景執行、不自動重試，也沒有跨重啟去重。build／publish 的時間上限是 adapter 逾時（courses 600 秒、self-media 900 秒），router 對 MCP 的上游等待需大於此值；客戶端若先斷線或結果不明，先用 `history` 與公開頁確認，**不要盲目重發**。

## 1. 唯讀預檢

```sh
export PATH=/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin
TS=$(command -v tailscale); echo "$TS"          # 必須是絕對路徑
SHA=<合併 commit>
BK=~/Backups/ops54-$(date +%Y%m%d-%H%M%S); mkdir -m 700 -p "$BK"
STAGE="$BK/stage"; mkdir -m 700 "$STAGE"
git -C /Volumes/JCV-Projects/app/jcv-ops archive "$SHA" live-edit | tar -x -C "$STAGE"

# 1a 本案位置必須都還不存在（拒覆蓋未知現況）
for p in /Volumes/JCV-Projects/runtime/live-edit/ops-app ~/.local/share/jcv-live-edit ~/.config/jcv-live-edit ~/.local/state/jcv-live-edit \
         ~/Library/LaunchAgents/com.jcv.live-edit.{mcp,router,sync}.plist; do
  [ -e "$p" ] && echo "EXISTS $p"; done
for l in mcp router sync; do launchctl print gui/$(id -u)/com.jcv.live-edit.$l >/dev/null 2>&1 && echo "LOADED $l"; done

# 1b Tailscale CLI 語法（第 4 節手動用；要看到 --https 與 --bg）
"$TS" version; "$TS" funnel --help 2>&1 | grep -E -- '--https|--bg'

# 1c 保全原配置：命令成功且輸出非空才算數
"$TS" serve status --json > "$BK/serve-before.json"; rc=$?; chmod 600 "$BK/serve-before.json"
echo "status exit=$rc"; [ "$rc" -eq 0 ] && [ -s "$BK/serve-before.json" ] || echo "STOP: status unreadable"
python3 -B "$STAGE/live-edit/deploy.py" preflight --serve-json "$BK/serve-before.json" \
  --port 127.0.0.1:18200 --port 127.0.0.1:18209 > "$BK/preflight-before.txt"; echo "exit=$?"; cat "$BK/preflight-before.txt"
```

`preflight` 要 exit 0、`"safe_to_add_443": true`、`"state": "free"`、兩個本案埠 `free`；記下 `fingerprints`（含 `8443`）。exit 3（443 已有設定、讀不到／空輸入、格式不明、18200／18209 被占用）就停。

```sh
# 1d P4 課程 origin（只查 18201；不查 879x 或 PD／Q002）
/usr/sbin/lsof -nP -iTCP:18201 -sTCP:LISTEN >/dev/null && echo "18201 listening" || echo "STOP: 18201 not listening"
curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: mac-mini.taila0e378.ts.net' \
  http://127.0.0.1:18201/invest-class/game-929/real-v2/player.html            # P4 探針，應 200
```

## 2. 安裝（只新增本案檔案）

```sh
APP=/Volumes/JCV-Projects/runtime/live-edit/ops-app; CONF=~/.config/jcv-live-edit
mkdir -m 700 -p "$APP" "$CONF" ~/.local/state/jcv-live-edit ~/Library/Logs/jcv-live-edit
cp -n "$STAGE"/live-edit/{store,lock_handoff,mcp_server,public_router,deploy}.py "$APP/"
cp -n "$STAGE/live-edit/templates/config.json.example" "$CONF/config.json"
cp -n "$STAGE/live-edit/templates/routes.json.example" "$CONF/routes.json"
chmod 600 "$CONF"/*.json
python3 -B "$APP/deploy.py" init-token "$CONF/mcp-token"     # 只印路徑
```

編輯 `config.json`：

- `server.python` 填 `python3 -c 'import os;print(os.path.realpath("/opt/homebrew/bin/python3"))'` 的輸出（必須是已解析的絕對路徑）。
- `server` 保持 `127.0.0.1:18209`、`routes_file` 指 `routes.json`、`allowed_origins` 保持 claude.ai／chatgpt.com／chat.openai.com（有 Origin 的請求只收這些；沒有 Origin 的伺服器呼叫照常）。
- `repos.courses.adapter` 指向 P4 已審 SHA 匯出後的 `live-edit/adapter.py`（不再有 `adapter_python`，一律用 `server.python`）；`targets` 照 P4 `LIVE-GUIDE.md` 填；P4 尚未交付可信交接版時 `publish`／`qr` 留空。`qr` 寫成「target → 精確公開路徑」，該路徑必須是 `routes.json` 已開放的 GET，否則該 target 一律 `target_not_public`、不生成 QR。
- `repos.self-media.enabled` 保持 `false`（P5 HOLD）。放行後再改 `true`、裝 adapter；`adapter_path_env` 保持 `/usr/bin:/bin`（P5 adapter 自找固定 Node）。
- 不要加 `sync` 區段（本版不支援；`check-config` 會報錯）。

`routes.json` 原則上不用改。`/industry-map/` 是 `closed`，P4 確認核可副本與登入就緒才改 `app`；9/29 延伸頁等 P4 受信逐檔清單到了再逐條加。授權：主持 API、講者、玩家一律原樣轉給 P4 origin 驗，Cookie／Authorization／Host／Origin 原樣轉送。

```sh
python3 -B "$APP/deploy.py" check-config "$CONF/config.json"; echo "exit=$?"     # 要 config OK
python3 -B "$APP/public_router.py" --config "$CONF/routes.json" --check | tee "$BK/routes-summary.txt"
```

`routes-summary.txt` 逐行對 `tools/handoff/live-edit-ops-contract-20261203.md` 的 Courses 路由表；MCP 只顯示 `/mcp/<secret>`。再用 P4 已部署 SHA 的外層表機器比對，exit 必須 0（任何差異就停）：

```sh
P4SHA=<P4 已部署 commit>
git -C /Volumes/JCV-Projects/app/jcv-courses show "$P4SHA":scripts/course-live/site/outer-routes.json > "$BK/p4-outer-routes.json"
python3 -B "$STAGE/live-edit/tests/compare_p4_routes.py" "$CONF/routes.json" "$BK/p4-outer-routes.json" > "$BK/p4-diff.txt"; echo "exit=$?"; cat "$BK/p4-diff.txt"
```

本 PR 範本已與 P4 `d4947cf7` 的表逐 path＋method 一致（快照 `live-edit/tests/p4-outer-routes-d4947cf7.json.snapshot`）：含招生 PDF `/invest-class/materials/brochure-2026-09-20.pdf` 的 GET／HEAD 公開；講者 `deck.html`、`notes.html` 只 GET（P4 原程式不處理 HEAD）。

### 更新程式

上面第 2 節的 `cp -n` 遇到已存在的舊檔會直接跳過並回 exit 0，所以巡檢 `manual-installs` 報 `live-edit` 內容不同時，**不要照第 2 節重跑 `cp -n`**，請改用以下步驟（先用 `$BK/stage/live-edit/` 的新程式檢查設定，通過才覆蓋正式程式並重啟，任何一步失敗就會停）：

```sh
SHA="<目標 commit>"
APP=/Volumes/JCV-Projects/runtime/live-edit/ops-app
BK="$HOME/Backups/ops54-update-$(date +%Y%m%d-%H%M%S)"
: "${SHA:?}" "${APP:?}" "${BK:?}" &&
mkdir -m 700 -p "$BK/old" "$BK/stage" &&
cp "$APP/store.py" "$APP/lock_handoff.py" "$APP/mcp_server.py" "$APP/public_router.py" "$APP/deploy.py" "$BK/old/" &&
git -C /Volumes/JCV-Projects/app/jcv-ops archive "$SHA" live-edit | tar -x -C "$BK/stage" &&
python3 -B "$BK/stage/live-edit/deploy.py" check-config "$HOME/.config/jcv-live-edit/config.json" &&
python3 -B "$BK/stage/live-edit/public_router.py" --config "$HOME/.config/jcv-live-edit/routes.json" --check &&
cp "$BK/stage/live-edit/store.py" "$BK/stage/live-edit/lock_handoff.py" "$BK/stage/live-edit/mcp_server.py" "$BK/stage/live-edit/public_router.py" "$BK/stage/live-edit/deploy.py" "$APP/" &&
launchctl kickstart -k "gui/$(id -u)/com.jcv.live-edit.mcp" &&
launchctl kickstart -k "gui/$(id -u)/com.jcv.live-edit.router" &&
/usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/current/ops_prod_check.py | grep -o '{[^{}]*"manual-installs"[^{}]*}'
```

若覆蓋或重啟後需要退回，用備份還原五個程式檔並重啟：

```sh
: "${BK:?}" "${APP:?}" &&
cp "$BK/old/store.py" "$BK/old/lock_handoff.py" "$BK/old/mcp_server.py" "$BK/old/public_router.py" "$BK/old/deploy.py" "$APP/" &&
launchctl kickstart -k "gui/$(id -u)/com.jcv.live-edit.mcp" &&
launchctl kickstart -k "gui/$(id -u)/com.jcv.live-edit.router"
```

## 3. LaunchAgent（兩個：mcp、router）

```sh
AG="$BK/agents"
python3 -B "$APP/deploy.py" render-launchd --install-dir "$APP" \
  --config "$CONF/config.json" --routes "$CONF/routes.json" --log-dir ~/Library/Logs/jcv-live-edit --out "$AG"
python3 -B "$APP/deploy.py" check-plists "$AG" --install-dir "$APP" --config "$CONF/config.json"; echo "exit=$?"   # 要 plists OK
for l in mcp router; do cp -n "$AG/com.jcv.live-edit.$l.plist" ~/Library/LaunchAgents/; done
for l in mcp router; do launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jcv.live-edit.$l.plist; done
```

`render-launchd` 的 interpreter 取自 `server.python`，`check-plists --config` 核對兩個 plist 的 `ProgramArguments[0]` 與它一致；MCP 服務啟動時也核對實際 interpreter，不同就拒絕。

本機驗證（尚未開 Funnel）：

```sh
curl -s http://127.0.0.1:18209/healthz                                   # {"ok":true}
H='Host: mac-mini.taila0e378.ts.net'
for p in / /invest-class/ /api/pen-game/state /api/ /mcp/ /mcp/not-the-token /private/notes.md /self-media/ \
         /invest-class/materials/pen-game-control.html /invest-class/api/pen-game/control /industry-map/ \
         /invest-class/game-929/host.html /invest-class/game-929/real-v2/host.html; do
  printf '%s %s\n' "$(curl -s -o /dev/null -w '%{http_code}' -H "$H" "http://127.0.0.1:18200$p")" "$p"; done   # 全部 404
curl -s -o /dev/null -w '%{http_code}\n' -H "$H" http://127.0.0.1:18200/invest-class/game-929/real-v2/player.html  # 200
curl -s -o /dev/null -w '%{http_code}\n' -H "$H" http://127.0.0.1:18200/invest-class/api/pen-game/state           # 200
curl -s -o /dev/null -w '%{http_code}\n' -H "$H" http://127.0.0.1:18200/invest-class/materials/brochure-2026-09-20.pdf  # 200
curl -s -o /dev/null -w '%{http_code}\n' -I -H "$H" http://127.0.0.1:18200/invest-class/presenter-sync/deck.html   # HEAD：405（不送 P4）
curl -s -o /dev/null -w '%{http_code}\n' -H "$H" http://127.0.0.1:18200/invest-class/game-929/real-v2/api/host    # 匿名：P4 拒絕
python3 -B "$APP/deploy.py" smoke-mcp "$CONF/config.json"; echo "exit=$?"   # 兩步 200、tools 13；不印 token
tail -n 5 ~/Library/Logs/jcv-live-edit/router.err.log                    # 只有 route/method/status/ms
```

## 4. 開 Funnel 443（HA 手動，一行）

先用唯讀摘要確認 443 空、8443 等其他埠指紋與 1c 相同：

```sh
python3 -B "$APP/deploy.py" funnel-status --tailscale "$TS" > "$BK/funnel-before.txt"; echo "exit=$?"; cat "$BK/funnel-before.txt"
```

exit 0、`"state": "free"`、指紋與 `preflight-before` 相同，才由 HA 手動執行（寫進收據）：

```sh
"$TS" funnel --bg --https=443 http://127.0.0.1:18200; echo "exit=$?"
python3 -B "$APP/deploy.py" funnel-status --tailscale "$TS" > "$BK/funnel-after.txt"; echo "exit=$?"; cat "$BK/funnel-after.txt"
```

`funnel-after` 要 exit 0、`"443_only_ours": true`、`443_check` 為 `443 -> 127.0.0.1:18200 only`，其他埠指紋不變。任何一項不符：先 `launchctl bootout gui/$(id -u)/com.jcv.live-edit.router`（公開路徑變 502），把兩份摘要交 HA 判斷；**不要**在歸屬不明時 off 或 reset。

外網驗證（手機關 Wi-Fi 用行動網路）：

- 200：`/invest-class/game-929/real-v2/player.html`、`/invest-class/game-929/player.html`、`/invest-class/materials/pen-market-game.html`、`/invest-class/api/pen-game/state`、`/invest-class/materials/brochure-2026-09-20.pdf`（GET 與 HEAD）。
- 404：`/`、`/invest-class/`、`/api/pen-game/state`、`/api/`、`/mcp/`、兩個 `host.html`、`/invest-class/materials/pen-game-control.html`、`/industry-map/`、私稿或自媒體路徑。
- 匿名被 P4 拒絕：`/invest-class/presenter-sync/deck.html`、`/invest-class/game-929/real-v2/api/host`；帶 P4 認證可用。
- 錯方法：`curl -X POST .../invest-class/game-929/api/state` → 405；`curl -I .../invest-class/presenter-sync/deck.html` → 405。

## 5. 連接器（HA 代本人）

由 token 檔內容組出 `https://mac-mini.taila0e378.ts.net/mcp/<token 檔內容>`，直接貼進客戶端，不經對話或收據：

- claude.ai：Settings → Connectors → Add custom connector，貼網址，不設 OAuth。
- ChatGPT：Settings → Connectors（開發者模式）→ Create，貼網址，Authentication 選 **No authentication**。

兩邊各測：`guide courses` → `search` → `replace` 測試字 → `history` → `undo` 該 commit。修改／build／publish 碰到 `busy_try_later` 表示另一件正在跑、這次什麼都沒做，稍後再試即可。

一次請求只做一件事：JSON-RPC batch（陣列）一律在派發前整批拒絕（400，`batch requests are not supported`），不會執行其中任何一筆。`move` 只能改名／搬移**已追蹤的一般檔**，目錄一律拒絕（`move_regular_files_only`）。

`publish`（P4 交付可信交接版之後才開）：

- 回 `release_id`（P4 真實產生器給的原值）、`urls`（只列 18200 實際開放的落點）、`not_public`（P4 有產物但公開站沒開的路徑，不給網址）。
- **發布回任何錯誤**（含 `release_id_missing`、`publish_result_unknown`、逾時、`internal_error`、一般 adapter 錯誤）：先開公開網頁（或用 `qr` 掃到網頁）核對目前內容與版本，再決定要不要重發；**不要直接重試**。這條也寫在 AI 開工時 `guide` 回傳的文字裡（courses 有 publish／qr target 時顯示 `PUBLISH RULES`），AI 看得到。
- **回退**（不新增回退 API）：在沒有人改稿的時段做——
  1. `undo mode=restore` 把整個內容退回目標步驟（或 `undo` 撤單一步），記下回傳的 commit；
  2. 對要回退的落點逐一 `build` 所需 target，確認 build 後內容 HEAD 就是第 1 步的 commit（`history` 第一筆）、P4 收據的來源 commit 相符；
  3. `publish`；
  4. 開網頁讀回內容是舊版、記下新的 `release_id`。
  內容 git 退回本身不改已發布網站。QR 只指固定的已核准網址。

換 token（外洩或撤銷；router 與 MCP 都要重載）：

```sh
launchctl bootout gui/$(id -u)/com.jcv.live-edit.router; launchctl bootout gui/$(id -u)/com.jcv.live-edit.mcp
mv "$CONF/mcp-token" "$BK/mcp-token.old"                      # 舊檔留作驗證，不讀值
python3 -B "$APP/deploy.py" init-token "$CONF/mcp-token"
for l in mcp router; do launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jcv.live-edit.$l.plist; done
python3 -B "$APP/deploy.py" smoke-mcp "$CONF/config.json"; echo "exit=$?"                       # 新端點 200、tools 13
python3 -B "$APP/deploy.py" smoke-mcp "$CONF/config.json" --token-file "$BK/mcp-token.old" --expect-rejected; echo "exit=$?"  # 舊端點 404
```

## 6. 正式內容取回（無自動推送）

本版不提供自動推 GitHub `live`。每次成功修改仍自動 commit 在 `~/app/jcv-live/<repo>`，可用 `history`／`undo`。兩 repo 助理需要時自行從該內容 git 手動取回（例如在開發機 `git fetch` 該路徑）；Ops 與 HA 不替任何 repo 推送或改正式資料。

## 7. HA 實機收據欄位（寫到 `tools/prod-requests/` 回覆）

- 安裝 commit `$SHA`、`server.python` 實際路徑、P4 adapter 來源 SHA（或「publish 未開」）；self-media 狀態（HOLD／已放行 SHA）。
- 手動開 443 的那一行與 exit；`funnel-before`／`funnel-after` 的 `443_only_ours` 與 8443／其他埠指紋是否一致。
- 公開課程網址（實測可開清單）與 404／匿名拒絕／405 抽測結果。
- launchd label 兩個與 `launchctl print` 狀態（running／last exit）。
- token 檔**路徑**（不是值）。
- claude.ai、ChatGPT 各自的實際測試步驟與結果（含一次 `busy_try_later` 觀察，若有）。
- publish 開啟後：一次真實 `release_id`、回退演練（undo→publish）的新 `release_id`。
- 多支手機同時掃 QR 遊玩一次（人數、v2／第一版、有無錯誤）。
- 需登入頁：匿名被拒、帶認證可開；私稿與自媒體路徑 404。

## 8. 回退（只撤本案）

### 8a 唯讀核對（只讀，不改任何東西）

```sh
python3 -B "$APP/deploy.py" funnel-status --tailscale "$TS" > "$BK/funnel-rollback.txt"; echo "exit=$?"; cat "$BK/funnel-rollback.txt"
```

繼續 8b 的條件：exit 0、`"state": "occupied"`、`"443_only_ours": true`、`443_check` 為 `443 -> 127.0.0.1:18200 only`，且 8443 與其他埠指紋和安裝前相同。任何一項不符就**停**：不做 8b，直接跳 8c 停 router（公開路徑變 502），把摘要交 HA。不關別人的 443、不 reset、不動 8443。

### 8b HA 手動關 443（獨立步驟，寫進收據）

這個區塊自己會再讀一次狀態，不符就不執行 off：

```sh
python3 -B "$APP/deploy.py" funnel-status --tailscale "$TS" > "$BK/funnel-before-off.txt"; rc=$?
if [ "$rc" -eq 0 ] && grep -q '"443_only_ours": true' "$BK/funnel-before-off.txt"; then
  "$TS" funnel --https=443 off; echo "off exit=$?"
else
  echo "STOP: status exit=$rc 或 443 不是只屬本案；不執行 off，改做 8c 並交 HA"
fi
```

之後再跑一次 8a，確認 `"state": "free"`、其他埠指紋不變。

### 8c 停服務並移走 plist（不刪，移到備份）

```sh
for l in router mcp; do launchctl bootout gui/$(id -u)/com.jcv.live-edit.$l 2>/dev/null; \
  mv ~/Library/LaunchAgents/com.jcv.live-edit.$l.plist "$BK/" 2>/dev/null; done
```

### 其他回退與變更規則

- 內容 git、設定、token 檔保留不刪（要撤銷連接器就把 token 檔移到 `$BK` 並重載兩個服務）。
- 只撤 MCP、保留遊戲公開：只 `bootout com.jcv.live-edit.mcp`；router 對確切端點回 502，其他 `/mcp/` 路徑仍 404。
- **改路由表（撤或加路由）後，MCP 與 router 兩個服務都要從同一份設定重啟並核對**（MCP 啟動時快取公開清單與 QR 可用性，只重啟 router 會讓連接器仍給舊網址／QR）：

  ```sh
  launchctl bootout gui/$(id -u)/com.jcv.live-edit.mcp      # 改表期間先停 MCP，不讓它給舊網址
  # 編輯 "$CONF/routes.json"：該路由 access 改 closed（全部課程一起撤：upstreams.courses 設 null）
  python3 -B "$APP/public_router.py" --config "$CONF/routes.json" --check; echo "exit=$?"
  launchctl kickstart -k gui/$(id -u)/com.jcv.live-edit.router
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jcv.live-edit.mcp.plist
  python3 -B "$APP/deploy.py" check-config "$CONF/config.json"; echo "exit=$?"
  python3 -B "$APP/deploy.py" smoke-mcp "$CONF/config.json"; echo "exit=$?"
  ```

  核對：撤掉的路徑經 18200 回 404；若它是某個 `qr` target 的落點，該 target 會回 `target_not_public`；`publish` 回覆的 `urls` 不再含它。
- 公開站內容回退：照第 5 節「回退」四步（沒人改稿的時段：undo → build → publish → 讀回網頁與新 release_id）。
- 若 MCP 回 `adapter_still_running`：發布子程序逾時後仍有存活者，服務保留全域鎖並停寫。由 HA 查明並結束該程序後，`launchctl kickstart -k gui/$(id -u)/com.jcv.live-edit.mcp`。

## 已知風險（不加自動復原；發生時停寫交 HA）

- **極端情況：子程序在結束程序群組後仍存活，或子程序／磁碟出現非預期 I/O 錯誤**（R3 第 2 項）。例如程序卡在核心 I/O、磁碟滿或檔案系統錯誤。
  - 可能後果：Ops 的收尾（git reset／clean）可能與仍在寫內容的程序重疊，或在不能確認群組已結束時就放鎖。
  - 症狀：MCP 回 `adapter_still_running`、`repo_needs_attention`、`move_restore_unconfirmed` 或 `internal_error`；`git -C ~/app/jcv-live/<repo> status` 不乾淨；`ps -g <pgid>` 仍有 adapter 子程序；系統 log 有磁碟或 I/O 錯誤。
  - 操作：停止使用連接器 → `launchctl bootout gui/$(id -u)/com.jcv.live-edit.mcp` → 由 HA 確認 adapter 子程序全部結束、磁碟正常 → 以 `git status`／`history` 核對內容（必要時 `git restore` 到最後一個已知 commit，不刪 git 管不到的檔）→ 重新 `bootstrap` MCP。若涉及 publish，再照第 5 節開網頁核對版本。
  - 正常完成與一般逾時（群組已被結束）不受影響，見測試 `test_m3_timeout_kills_whole_group_before_releasing_lock`。

## 未驗證的部署前提（待 HA／跨 repo）

- **P4 publish 可信交接與 release_id**：依 HA 12/3 06:0x 裁決，三方隔離收據（Ops `83294989`＋#153 `09c3fe42`＋#154 `d4f8f5fc`）已驗過持鎖發布與真實 release_id，本前提視為已滿足（該收據不在本 PR 內重跑）。正式啟用仍以 HA 安裝的固定版本為準。
- Funnel 轉送時的 `Host` 標頭、tailscaled 自身是否記錄請求路徑、Funnel 對長時間同步請求（build／publish 最長約 10–15 分鐘）的等待上限。
- `tailscale serve status --json` 在無設定時的實際輸出（`funnel-status` 只接受成功且非空的 JSON；空輸出回 exit 3）。
- P4 origin 對每條核准路徑的實際授權與內部映射：雙真入口隔離驗由 P4 另交。
- 兩個客戶端對無狀態 Streamable HTTP 的實際相容性與 Origin；多手機同時遊玩。
- 18200／18209 在安裝當下仍空（以 1c 為準）；18201 由 P4 部署。
