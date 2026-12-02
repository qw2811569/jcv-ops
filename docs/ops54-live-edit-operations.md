# OPS-54 操作卡：live-edit 連接器、Funnel 443 公開路由、每日 live 同步

給 HA 在 mac-mini（一般使用者帳號）執行。本卡與 PR 只含程式、範本與離線 fixture 測試；**沒有任何實機安裝、相容性或上線收據**，以下各項實測結果都「待 HA」。

- 部署前提：P4 #154（課程 origin 18201）與 P5 #117（自媒體 adapter）都已審過並由 HA 部署／安裝；仍在審時**不要部署本卡**。P4／P5 若換 head，先對回最終審過版。

- 時段：不要在 12/4 15:00–16:30（台北）安裝、重啟或跑重工作。
- 前提：OPS-54 PR 已通過 CI 與獨立審查並合併；記下合併後 commit `$SHA`。
- 公開入口（HA 12/3 更正）：Funnel 443 的**唯一**目的地是本案路由 `127.0.0.1:18200`。`18080` 是 PD 靜態服務，不是共用入口。
- 禁止：`18080`、`18081`、`3000`、`8088` 不得作 Funnel 目的地或路由上游，也不對它們做任何探測（`curl`、`lsof`、`nc` 都不做）；程式在載入設定時就拒絕這些埠與 8443。
- 不動：Funnel 8443（Q002）、Podcast、IMAP、PD。不用 `tailscale funnel reset`、`tailscale serve reset`。
- 秘密：MCP token 只在 `~/.config/jcv-live-edit/mcp-token`（0600）。不要 `cat` 到對話、收據、log 或截圖；收據只寫路徑。`tailscale serve status --json` 的原始輸出含 Q002 秘密路徑，只存進 0700 備份資料夾，不貼出；要比對時用 `deploy.py preflight` 的指紋摘要。

## 0. 固定名稱與位置

| 項目 | 值 |
|---|---|
| 公開 origin | `https://mac-mini.taila0e378.ts.net/`（Funnel 443） |
| 程式 | `~/.local/share/jcv-live-edit/app/`（`$SHA` 的 `live-edit/*.py`，不含 tests） |
| 設定 | `~/.config/jcv-live-edit/config.json`、`routes.json`（0600） |
| MCP token 檔 | `~/.config/jcv-live-edit/mcp-token`（0600，由 `deploy.py init-token` 產生） |
| 路由登入帳號檔（選用，範本未使用） | `~/.config/jcv-live-edit/logins`（0600，只存 PBKDF2 雜湊）；課程授權預設全由 P4 origin 處理 |
| 狀態 | `~/.local/state/jcv-live-edit/`（鎖、`sync-status.json`） |
| 記錄 | `~/Library/Logs/jcv-live-edit/{mcp,router,sync}.{out,err}.log`（不含網址、參數、內容） |
| adapter | `~/.local/share/jcv-live-edit/adapters/{courses,self-media}/`（各 repo 已審 SHA 的匯出；入口 `live-edit/adapter.py`） |
| 內容 git | `~/app/jcv-live/courses`、`~/app/jcv-live/self-media`（由 courses／self-media 助理建立） |
| launchd label | `com.jcv.live-edit.mcp`、`com.jcv.live-edit.router`、`com.jcv.live-edit.sync` |
| loopback 映射 | Funnel 443 → `127.0.0.1:18200`（router，唯一目的地）；核准課程路徑／方法 → **原 path** 轉 P4 唯一課程 origin `127.0.0.1:18201`（含 `GET /invest-class/api/pen-game/state`；舊路徑映射與 879x 只在 P4 內部，Ops 不直連、不改寫、不 fallback）；確切 `/mcp/<token>` → 獨立連接器 `127.0.0.1:18209`（不經 18201）。其餘一律 404，根 `/api/*` 與 pen control／action 不公開 |

LaunchAgent 跑在使用者 GUI 工作階段（`gui/<uid>`）：mac-mini 重開後要**該帳號登入**（自動登入）才會起來。Funnel 用 `--bg` 設定會由 tailscaled 保存，重開後仍在；router 沒起來時公開路徑回 502。

## 1. 唯讀預檢（任何一步不符就停，回報代碼）

```sh
export PATH=/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin
SHA=<合併 commit>
BK=~/Backups/ops54-$(date +%Y%m%d-%H%M%S); mkdir -m 700 -p "$BK"
STAGE="$BK/stage"; mkdir -m 700 "$STAGE"
git -C /Volumes/JCV-Projects/app/jcv-ops archive "$SHA" live-edit | tar -x -C "$STAGE"

# 1a 本案位置必須都還不存在（拒覆蓋未知現況）
for p in ~/.local/share/jcv-live-edit ~/.config/jcv-live-edit ~/.local/state/jcv-live-edit \
         ~/Library/LaunchAgents/com.jcv.live-edit.{mcp,router,sync}.plist; do
  [ -e "$p" ] && echo "EXISTS $p"; done
for l in mcp router sync; do launchctl print gui/$(id -u)/com.jcv.live-edit.$l >/dev/null 2>&1 && echo "LOADED $l"; done

# 1b Tailscale CLI 支援的語法（要看到 --https 與 --bg）
tailscale version
tailscale funnel --help 2>&1 | grep -E -- '--https|--bg'

# 1c 現有 serve/funnel 設定：原始檔只進備份；摘要不含路徑
tailscale serve status --json > "$BK/serve-before.json"; chmod 600 "$BK/serve-before.json"
python3 -B "$STAGE/live-edit/deploy.py" preflight --serve-json "$BK/serve-before.json" \
  --port 127.0.0.1:18200 --port 127.0.0.1:18209 | tee "$BK/preflight-before.txt"
```

`preflight` 結果必須 `"safe_to_add_443": true`、`"state": "free"`、兩個本案埠 `free`；記下 `fingerprints`（含 `8443`）。退出碼 3（443 已有設定、格式不明、18200／18209 被占用）就停，不要覆蓋。`--port` 只接受本案埠，給 PD／Q002 埠會直接拒絕。

```sh
# 1d P4 課程 origin 已由 HA 依 P4 #154 部署、在 18201 聽（不查 879x，也不碰 PD／Q002 的埠）
/usr/sbin/lsof -nP -iTCP:18201 -sTCP:LISTEN >/dev/null && echo "18201 listening" || echo "18201 NOT listening -> stop"
curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: mac-mini.taila0e378.ts.net' \
  http://127.0.0.1:18201/invest-class/game-929/real-v2/player.html            # P4 探針，應 200
```

18201 沒在聽或探針不符就停；不要把路由改指 879x 或其他埠（程式也會拒絕：`courses` 上游只能是 `127.0.0.1:18201`）。

## 2. 安裝（只新增本案檔案）

```sh
APP=~/.local/share/jcv-live-edit/app; CONF=~/.config/jcv-live-edit
mkdir -m 700 -p "$APP" "$CONF" ~/.local/state/jcv-live-edit ~/Library/Logs/jcv-live-edit
cp -n "$STAGE"/live-edit/{store,mcp_server,public_router,daily_sync,deploy}.py "$APP/"
cp -n "$STAGE/live-edit/templates/config.json.example" "$CONF/config.json"
cp -n "$STAGE/live-edit/templates/routes.json.example" "$CONF/routes.json"
chmod 600 "$CONF"/*.json
python3 -B "$APP/deploy.py" init-token "$CONF/mcp-token"     # 只印路徑
```

編輯 `config.json`：

- `server.port` 保持 `18209`（程式拒絕 18200、18201 與 PD／Q002 埠）。
- `repos.*.adapter`：指向各 repo 已審 SHA 匯出後的 `live-edit/adapter.py`（放在內容樹外；程式會拒絕內容樹內的 adapter）。
- `repos.*.targets`：課程照 P4 `LIVE-GUIDE.md` 填；自媒體範本已依 P5 #117 填 6 個 build target（只 build、`public_paths` 必須空，否則整筆回滾）。
- `adapter_path_env` 保持 `/usr/bin:/bin`：P5 受信 adapter 自行解析固定 Node，Ops 不擴大 PATH。
- `sync.repos.*`：見第 6 節；首次安裝保持 `enabled: false`。

`routes.json` 原則上**不用改**：`listen` 固定 `127.0.0.1:18200`、`courses` 固定 `127.0.0.1:18201`、`mcp` 為 `127.0.0.1:18209`、`mcp_token_file` 指向上面的 token 檔（路由只拿來比對確切端點，不記錄）。`/industry-map/` 在範本是 `closed`，P4 確認核可副本與登入就緒後才改 `app`；9/29 延伸頁等 P4 受信逐檔清單到了再逐條加。程式會拒絕：前綴路由、`/`、不在 `/invest-class/`／`/industry-map/` 底下的公開路徑（含根 `/api/*`）、`upstream_path` 改寫、`courses`／`mcp` 以外的上游名稱、`courses` 不是 `127.0.0.1:18201`、MCP 用 18200／18201、18080／18081／3000／8088／8443、18200 以外的監聽埠。

授權：主持（`host.html`、`api/host*`）、講者（presenter-sync）、玩家（`api/me`、下單等）一律原樣轉給 P4 origin，由 P4 驗；Cookie／Authorization 原樣轉送。pen-game control／action 不在公開清單（404）。路由層 Basic 登入仍保留為選用工具，範本未使用。

核對：

```sh
python3 -B "$APP/deploy.py" check-config "$CONF/config.json"      # 要 config OK
python3 -B "$APP/public_router.py" --config "$CONF/routes.json" --check | tee "$BK/routes-summary.txt"
```

`routes-summary.txt` 逐行對 `tools/handoff/live-edit-ops-contract-20261203.md` 的 Courses 路由表（路徑、方法、權限、上游）；MCP 只顯示 `/mcp/<secret>`，摘要裡不應出現 18080／18081／3000／8088／8443。

## 3. LaunchAgent

```sh
AG="$BK/agents"
python3 -B "$APP/deploy.py" render-launchd --python /opt/homebrew/bin/python3 --install-dir "$APP" \
  --config "$CONF/config.json" --routes "$CONF/routes.json" --log-dir ~/Library/Logs/jcv-live-edit --out "$AG"
python3 -B "$APP/deploy.py" check-plists "$AG" --install-dir "$APP"          # 要 plists OK
for l in mcp router sync; do cp -n "$AG/com.jcv.live-edit.$l.plist" ~/Library/LaunchAgents/; done
for l in mcp router sync; do launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jcv.live-edit.$l.plist; done
```

`render-launchd` 的 `--install-dir` 等路徑需展開成絕對路徑（shell 會展開 `~`）。sync 是每日 23:30 的排程工作，`RunAtLoad` 為 false。

本機驗證（尚未開 Funnel）：

```sh
curl -s http://127.0.0.1:18209/healthz                                   # {"ok":true}
H='Host: mac-mini.taila0e378.ts.net'
for p in / /invest-class/ /api/pen-game/state /api/ /mcp/ /mcp/not-the-token /private/notes.md /self-media/ \
         /invest-class/materials/pen-game-control.html /invest-class/api/pen-game/control /industry-map/; do
  printf '%s %s\n' "$(curl -s -o /dev/null -w '%{http_code}' -H "$H" "http://127.0.0.1:18200$p")" "$p"; done   # 全部 404
curl -s -o /dev/null -w '%{http_code}\n' -H "$H" http://127.0.0.1:18200/invest-class/game-929/host.html       # 匿名：P4 拒絕（401/403）
curl -s -o /dev/null -w '%{http_code}\n' -H "$H" http://127.0.0.1:18200/invest-class/game-929/real-v2/player.html  # 上游有跑時 200
curl -s -o /dev/null -w '%{http_code}\n' -H "$H" http://127.0.0.1:18200/invest-class/api/pen-game/state           # 上游有跑時 200
python3 -B "$APP/deploy.py" smoke-mcp "$CONF/config.json"                # 兩步 200、tools 13；不印 token
tail -n 5 ~/Library/Logs/jcv-live-edit/router.err.log                    # 只有 route/method/status/ms
```

## 4. 開 Funnel 443

只有第 1 節 `state: free` 時才做：

```sh
tailscale funnel --bg --https=443 http://127.0.0.1:18200
tailscale serve status --json > "$BK/serve-after.json"; chmod 600 "$BK/serve-after.json"
python3 -B "$APP/deploy.py" preflight --serve-json "$BK/serve-after.json" --expect-443 --allow-busy \
  --port 127.0.0.1:18200 --port 127.0.0.1:18209 | tee "$BK/preflight-after.txt"
```

`preflight-after` 退出碼要 0，`443_check` 要是 `443 -> 127.0.0.1:18200 only`（443 只有 `/` 一條、目的地正是 18200、Funnel 已開）；`fingerprints` 裡 8443 及其他既有埠的值必須與 `preflight-before` **完全相同**。任何一項不符就立刻走第 8 節回退並回報。

外網驗證（手機關 Wi-Fi 用行動網路）：

- 200：`/invest-class/game-929/real-v2/player.html`、`/invest-class/game-929/player.html`、`/invest-class/materials/pen-market-game.html`、`/invest-class/api/pen-game/state`。
- 404：`/`、`/invest-class/`、`/api/pen-game/state`、`/api/`、`/mcp/`、`/invest-class/materials/pen-game-control.html`、`/industry-map/`（資料未備）、任一私稿或自媒體路徑。
- 匿名被 P4 拒絕（401/403）：`/invest-class/presenter-sync/deck.html`、`/invest-class/game-929/host.html`、`/invest-class/game-929/real-v2/api/host`；用 P4 給的講者／主持入口登入後可開。
- 錯方法：`curl -X POST .../invest-class/game-929/api/state` → 405。

## 5. 加連接器（HA 代本人）

由 token 檔內容組出 `https://mac-mini.taila0e378.ts.net/mcp/<token 檔內容>`，直接貼進客戶端，不經對話或收據：

- claude.ai：Settings → Connectors → Add custom connector，貼網址，不設 OAuth。
- ChatGPT：Settings → Connectors（開發者模式）→ Create，貼網址，Authentication 選 **No authentication**。

兩邊各測：`guide courses` → `search` 一個詞 → `replace` 一個測試字 → `history` → `undo` 該 commit；確認內容回到原狀且 `git -C ~/app/jcv-live/courses log` 多兩個 commit。測試前後 `check-config` 都要 OK。

換 token（外洩或要撤銷）：`launchctl bootout gui/$(id -u)/com.jcv.live-edit.mcp`，把舊 token 檔移到 `$BK`，`init-token` 產生新檔，再 `bootstrap` 並在兩個客戶端換網址。

## 6. 每日 live 同步（確認 mapping 後才開）

1. 與 courses／self-media 助理確認：目的 GitHub repo（各自一個）、私有、初始內容樹適合該 repo；自媒體 `live` 若已存在且不相容，不覆蓋。
2. 在各內容 git 加專用 remote：`git -C ~/app/jcv-live/courses remote add live-github <確認的 URL>`（URL 與 config `remote_url` 一字不差；不要設 `pushurl`）。
3. config 填 `remote_url`、`github_repo`；首次建立遠端 `live` 時暫設 `allow_create_live: true`，建好後改回 false；`exclude_globs` 填不應進該遠端的路徑；`enabled: true`。
4. 手動跑一次：`python3 -B "$APP/daily_sync.py" --config "$CONF/config.json" --repo courses`；結果 `pushed` 或 `up_to_date` 才算好。
5. 告警代碼：`mapping_unclear`、`mapping_mismatch`、`remote_not_private`、`visibility_unknown`、`private_path_not_for_remote`、`forbidden_path_in_history`、`live_missing`、`diverged`、`remote_unreachable`、`push_rejected`、`git_config_untrusted`。全部都只保留本地提交、不推、不刪；看 `~/.local/state/jcv-live-edit/sync-status.json`。

可見性用 `gh repo view <repo> --json visibility`，mac-mini 的 `gh` 需已登入；查不到時一律不推。

## 7. HA 實機收據欄位（寫到 `tools/prod-requests/` 回覆）

- 安裝 commit `$SHA`、adapter 來源 SHA（courses／self-media）。
- 公開課程網址（實測可開的清單）與 404／401／405 抽測結果。
- launchd label 三個與 `launchctl print` 狀態（running／last exit）。
- token 檔**路徑**（不是值）；登入帳號檔路徑（若有）。
- `preflight-after` 的 `443_check` 結果；`preflight-before`／`preflight-after` 的 8443 與其他埠指紋是否一致。
- claude.ai、ChatGPT 各自的實際測試步驟與結果。
- 多支手機同時掃 QR 遊玩一次（人數、v2／第一版、有無錯誤）。
- 需登入頁：匿名被拒、登入可開；私稿與自媒體路徑 404。
- 日同步：哪些 repo enabled、第一次結果代碼。
- 回退步驟是否演練（若有）。

## 8. 回退（只撤本案）

```sh
# 8a 先關公開入口：只在第 1 節 443 原本 free、現在 443 只有本案時適用
tailscale funnel --https=443 off
tailscale serve status --json > "$BK/serve-rollback.json"; chmod 600 "$BK/serve-rollback.json"
python3 -B "$APP/deploy.py" preflight --serve-json "$BK/serve-rollback.json" --allow-busy   # state free；8443 指紋同 before

# 8b 停服務並移走 plist（不刪，移到備份）
for l in sync router mcp; do launchctl bootout gui/$(id -u)/com.jcv.live-edit.$l 2>/dev/null; \
  mv ~/Library/LaunchAgents/com.jcv.live-edit.$l.plist "$BK/" 2>/dev/null; done
```

- 若 443 在安裝前就不是 free，本案根本不該安裝；不要用 `off` 或 reset 去動別人的設定。
- 內容 git、設定、token 檔保留不刪（要撤銷連接器就把 token 檔移到 `$BK`）。
- 只撤 MCP、保留遊戲公開：只 `bootout com.jcv.live-edit.mcp`；router 對確切端點回 502，其他 `/mcp/` 路徑仍 404。
- 只撤某條公開路由：把 `routes.json` 該路由的 `access` 改 `closed`（全部課程路徑一起撤：`upstreams.courses` 設 `null`）後 `launchctl kickstart -k gui/$(id -u)/com.jcv.live-edit.router`。

## 未驗證的部署前提（待 HA）

- Tailscale Funnel 轉送時的 `Host` 標頭是否為公開主機名（router 只接受設定的主機；若全部 421，回報即可，可在 `routes.json` 加 `accept_hosts`）。
- tailscaled 自身是否記錄請求路徑（本案程式不記；Tailscale 端未實測）。
- 課程各上游埠、登入／房間驗證在真實服務上的行為；多手機同時遊玩。
- 兩個客戶端對無狀態 Streamable HTTP（JSON 回應、無 SSE）的實際相容性。
- 18200／18209 在安裝當下仍空（以 1c 的 `preflight` 為準）；18201 由 P4 部署。
- P4 origin 對每條核准路徑的實際授權與內部映射（fixture 只模擬 P4 行為）。
