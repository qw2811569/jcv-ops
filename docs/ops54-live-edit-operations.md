# OPS-54 操作卡：live-edit 連接器、Funnel 443 公開路由、每日 live 同步

給 HA 在 mac-mini（一般使用者帳號）執行。本卡與 PR 只含程式、範本與離線 fixture 測試；**沒有任何實機安裝、相容性或上線收據**，以下各項實測結果都「待 HA」。

## 啟用門檻（兩條獨立）

- **入口＋課程（courses）**：OPS-54 PR 通過獨立複核並合併；P4 #154 的課程 origin 已審過並由 HA 部署在 `127.0.0.1:18201`。缺一就不部署本卡。
- **自媒體（self-media）**：P5 #117（或之後的新 SHA）通過複核前維持 **HOLD**——config 的 `repos.self-media.enabled` 保持 `false`、不安裝 P5 adapter、不建 `~/app/jcv-live/self-media`、不首推、不日同步。HOLD 不影響入口與課程啟用；`check-config` 對停用的 repo 不檢查 adapter。
- P4／P5 若換 head，先對回最終審過版。
- 時段：不要在 12/4 15:00–16:30（台北）安裝、重啟或跑重工作。

## 安全底線

- Funnel 443 的**唯一**目的地是本案路由 `127.0.0.1:18200`。`18080` 是 PD 靜態服務，不是共用入口。
- `18080`、`18081`、`3000`、`8088`、`8443` 不得作 Funnel 目的地或路由上游，也不探測（不 `curl`、`lsof`、`nc`）；程式載入設定時就拒絕。
- 不動 Funnel 8443（Q002）、Podcast、IMAP、PD。**不手打** `tailscale funnel … on/off`、`reset`；443 只經 `deploy.py funnel-on／funnel-off`，它們先讀即時狀態、確認歸屬才動，事後再核對，讀不到或不是本案就不動並回非 0。
- 秘密：MCP token 只在 `~/.config/jcv-live-edit/mcp-token`（0600），不 `cat` 到對話、收據、log、截圖；收據只寫路徑。`tailscale serve status --json` 原始輸出含 Q002 秘密路徑，只存 0700 備份資料夾、不貼出；比對用 `deploy.py` 的指紋摘要。
- 每個指令後看真實退出碼（`echo "exit=$?"`）；非 0 就停在該步回報代碼，不往下做。

## 0. 固定名稱與位置

| 項目 | 值 |
|---|---|
| 公開 origin | `https://mac-mini.taila0e378.ts.net/`（Funnel 443） |
| 程式 | `~/.local/share/jcv-live-edit/app/`（`$SHA` 的 `live-edit/*.py`，不含 tests） |
| 設定 | `~/.config/jcv-live-edit/config.json`、`routes.json`（0600） |
| MCP token 檔 | `~/.config/jcv-live-edit/mcp-token`（0600；connector 與 router 讀同一檔） |
| 狀態 | `~/.local/state/jcv-live-edit/`（鎖、`sync-status.json`） |
| 記錄 | `~/Library/Logs/jcv-live-edit/{mcp,router,sync}.{out,err}.log`（不含網址、參數、內容） |
| adapter | `~/.local/share/jcv-live-edit/adapters/courses/`（P4 已審 SHA 匯出；入口 `live-edit/adapter.py`）。self-media 在 HOLD 期間不裝 |
| 內容 git | `~/app/jcv-live/courses`（P4 助理建立）；`~/app/jcv-live/self-media` 等 P5 放行 |
| launchd label | `com.jcv.live-edit.mcp`、`com.jcv.live-edit.router`、`com.jcv.live-edit.sync` |
| loopback 映射 | Funnel 443 → `127.0.0.1:18200`（router）；核准課程路徑／方法 → **原 path** 轉 P4 唯一課程 origin `127.0.0.1:18201`（879x、舊路徑映射與課程授權都在 P4 內）；確切 `/mcp/<token>` → 連接器 `127.0.0.1:18209`。其餘一律 404：根 `/api/*`、pen control／action、兩個 `host.html`（P4 尚無受控主持頁） |

程式強制：router 只聽 `127.0.0.1:18200`；`courses` 上游只能是 `127.0.0.1:18201`、`mcp` 只能是 `127.0.0.1:18209`；連接器只聽 `127.0.0.1:18209`；主持／控制頁與 API（`host.html`、`pen-game-control`、`/pen-game/control|action`）不能設成公開；內容根互不重疊，adapter、interpreter、token、routes、config、state 都不能在內容根內。

LaunchAgent 跑在使用者 GUI 工作階段（`gui/<uid>`）：重開後要**該帳號登入**（自動登入）才會起來。Funnel `--bg` 設定由 tailscaled 保存，重開後仍在；router 沒起來時公開路徑回 502。

## 1. 唯讀預檢

```sh
export PATH=/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin
TS=$(command -v tailscale); echo "$TS"          # 必須是絕對路徑
SHA=<合併 commit>
BK=~/Backups/ops54-$(date +%Y%m%d-%H%M%S); mkdir -m 700 -p "$BK"
STAGE="$BK/stage"; mkdir -m 700 "$STAGE"
git -C /Volumes/JCV-Projects/app/jcv-ops archive "$SHA" live-edit | tar -x -C "$STAGE"

# 1a 本案位置必須都還不存在（拒覆蓋未知現況）
for p in ~/.local/share/jcv-live-edit ~/.config/jcv-live-edit ~/.local/state/jcv-live-edit \
         ~/Library/LaunchAgents/com.jcv.live-edit.{mcp,router,sync}.plist; do
  [ -e "$p" ] && echo "EXISTS $p"; done
for l in mcp router sync; do launchctl print gui/$(id -u)/com.jcv.live-edit.$l >/dev/null 2>&1 && echo "LOADED $l"; done

# 1b Tailscale CLI 語法（要看到 --https 與 --bg）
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
APP=~/.local/share/jcv-live-edit/app; CONF=~/.config/jcv-live-edit
mkdir -m 700 -p "$APP" "$CONF" ~/.local/state/jcv-live-edit ~/Library/Logs/jcv-live-edit
cp -n "$STAGE"/live-edit/{store,mcp_server,public_router,daily_sync,deploy}.py "$APP/"
cp -n "$STAGE/live-edit/templates/config.json.example" "$CONF/config.json"
cp -n "$STAGE/live-edit/templates/routes.json.example" "$CONF/routes.json"
chmod 600 "$CONF"/*.json
python3 -B "$APP/deploy.py" init-token "$CONF/mcp-token"     # 只印路徑
```

編輯 `config.json`：

- `server` 保持 `127.0.0.1:18209`、`routes_file` 指 `routes.json`、`allowed_origins` 保持 claude.ai／chatgpt.com／chat.openai.com（有 Origin 的請求只收這些；沒有 Origin 的伺服器呼叫照常）。
- `repos.courses.adapter` 指向 P4 已審 SHA 匯出後的 `live-edit/adapter.py`；`targets` 照 P4 `LIVE-GUIDE.md` 填。`qr` 寫成「target → 精確公開路徑」，該路徑必須是 `routes.json` 已開放的 GET，否則該 target 一律 `target_not_public`、不生成 QR。
- `repos.self-media.enabled` 保持 `false`（P5 HOLD）。放行後再改 `true`、裝 adapter；`adapter_path_env` 保持 `/usr/bin:/bin`（P5 adapter 自找固定 Node）。
- `sync.repos.*.enabled` 首次安裝保持 `false`（第 6 節）。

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

## 3. LaunchAgent

```sh
AG="$BK/agents"
python3 -B "$APP/deploy.py" render-launchd --python /opt/homebrew/bin/python3 --install-dir "$APP" \
  --config "$CONF/config.json" --routes "$CONF/routes.json" --log-dir ~/Library/Logs/jcv-live-edit --out "$AG"
python3 -B "$APP/deploy.py" check-plists "$AG" --install-dir "$APP"; echo "exit=$?"   # 要 plists OK
for l in mcp router sync; do cp -n "$AG/com.jcv.live-edit.$l.plist" ~/Library/LaunchAgents/; done
for l in mcp router sync; do launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jcv.live-edit.$l.plist; done
```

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
python3 -B "$APP/deploy.py" smoke-mcp "$CONF/config.json"; echo "exit=$?"   # 兩步 200、tools 14；不印 token
tail -n 5 ~/Library/Logs/jcv-live-edit/router.err.log                    # 只有 route/method/status/ms
```

## 4. 開 Funnel 443（只經工具）

```sh
python3 -B "$APP/deploy.py" funnel-on --tailscale "$TS" > "$BK/funnel-on.txt"; echo "exit=$?"; cat "$BK/funnel-on.txt"
```

`funnel-on` 自己即時讀狀態：命令成功、非空、可解析、443 確定空、18200 已在聽，才執行 `funnel --bg --https=443 http://127.0.0.1:18200`；接著再讀一次，核對 443 只有 `/` → 18200 且 Funnel 已開、8443 等其他埠指紋不變。

| exit | 意思 | 下一步 |
|---|---|---|
| 0 | `enabled` | 外網驗證 |
| 3 | 讀不到／未知／443 不空／入口沒在聽，**沒有動 Funnel** | 回報 `reason`，停 |
| 4 | 開啟命令失敗，狀態未知 | 跑 `funnel-status` 回報；不要手打 off |
| 5 | 開了但事後核對不符（多出 handler、其他埠變了、讀不到） | `launchctl bootout gui/$(id -u)/com.jcv.live-edit.router`，交 HA 人工處理；**不要 off** |

外網驗證（手機關 Wi-Fi 用行動網路）：

- 200：`/invest-class/game-929/real-v2/player.html`、`/invest-class/game-929/player.html`、`/invest-class/materials/pen-market-game.html`、`/invest-class/api/pen-game/state`、`/invest-class/materials/brochure-2026-09-20.pdf`（GET 與 HEAD）。
- 404：`/`、`/invest-class/`、`/api/pen-game/state`、`/api/`、`/mcp/`、兩個 `host.html`、`/invest-class/materials/pen-game-control.html`、`/industry-map/`、私稿或自媒體路徑。
- 匿名被 P4 拒絕：`/invest-class/presenter-sync/deck.html`、`/invest-class/game-929/real-v2/api/host`；帶 P4 認證可用。
- 錯方法：`curl -X POST .../invest-class/game-929/api/state` → 405；`curl -I .../invest-class/presenter-sync/deck.html` → 405。

## 5. 連接器（HA 代本人）

由 token 檔內容組出 `https://mac-mini.taila0e378.ts.net/mcp/<token 檔內容>`，直接貼進客戶端，不經對話或收據：

- claude.ai：Settings → Connectors → Add custom connector，貼網址，不設 OAuth。
- ChatGPT：Settings → Connectors（開發者模式）→ Create，貼網址，Authentication 選 **No authentication**。

兩邊各測：`guide courses` → `search` → `replace` 測試字 → `history` → `undo` 該 commit；`build`／`publish` 超過 20 秒會先回 `job_id`，用 `job` 查結果，**不要重按**（同一工作進行中或同版本已成功時，重呼叫只回同一個結果，不重複發布）。

`publish` 回傳：`urls` 只列外層 18200 實際開放的落點；`not_public` 是 P4 有產物但公開站沒開的路徑（不給網址）；`release_id`＋`public_rollback` 說明公開站回退要用 P4 的 release 回退，內容 git `undo` 不會撤回公開站。

換 token（外洩或撤銷；router 與 MCP 都要重載）：

```sh
launchctl bootout gui/$(id -u)/com.jcv.live-edit.router; launchctl bootout gui/$(id -u)/com.jcv.live-edit.mcp
mv "$CONF/mcp-token" "$BK/mcp-token.old"                      # 舊檔留作驗證，不讀值
python3 -B "$APP/deploy.py" init-token "$CONF/mcp-token"
for l in mcp router; do launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jcv.live-edit.$l.plist; done
python3 -B "$APP/deploy.py" smoke-mcp "$CONF/config.json"; echo "exit=$?"                       # 新端點 200、tools 14
python3 -B "$APP/deploy.py" smoke-mcp "$CONF/config.json" --token-file "$BK/mcp-token.old" --expect-rejected; echo "exit=$?"  # 舊端點 404
```

兩個都 exit 0 後，在兩家客戶端換新網址。不要從 log 找 token（log 不含）。

## 6. 每日 live 同步（確認 mapping 後才開）

1. 與 P4（及放行後的 P5）確認：目的 GitHub repo（各自一個）、私有、初始內容樹適合該 repo；遠端 `live` 若已存在且不相容，不覆蓋。
2. 加專用 remote：`git -C ~/app/jcv-live/courses remote add live-github git@github.com:<owner>/<repo>.git`。只接受 `git@github.com:`、`ssh://git@github.com/`、`https://github.com/` 三種形狀；URL 與 config `remote_url` 一字不差，`owner/repo` 必須等於 `github_repo`；不要設 `pushurl`。
3. config 填 `remote_url`、`github_repo`；首次建立遠端 `live` 時暫設 `allow_create_live: true`，建好改回 false；`exclude_globs` 填不應進該遠端的路徑；`enabled: true`。self-media 在 HOLD 期間不開。
4. 手動跑一次：`python3 -B "$APP/daily_sync.py" --config "$CONF/config.json" --repo courses; echo "exit=$?"`，結果 `pushed` 或 `up_to_date` 才算好。
5. 推送前的保護：git 實際會用的 fetch／push URL（含全域 `insteadOf`／`pushInsteadOf` 改寫）必須等於設定 URL；這次新增可達的每個 commit 樹（含 merge 中間樹）都不得含秘密、symlink／gitlink 或 `exclude_globs`。
6. 告警代碼：`mapping_unclear`、`mapping_mismatch`、`effective_url_mismatch`、`remote_not_private`、`visibility_unknown`、`private_path_not_for_remote`、`forbidden_path_in_history`、`live_missing`、`diverged`、`remote_unreachable`、`push_rejected`、`git_config_untrusted`。全部只保留本地提交、不推、不刪；看 `~/.local/state/jcv-live-edit/sync-status.json`。

可見性用 `gh repo view <owner/repo> --json visibility`，`gh` 需已登入；查不到一律不推。

## 7. HA 實機收據欄位（寫到 `tools/prod-requests/` 回覆）

- 安裝 commit `$SHA`、P4 adapter 來源 SHA；self-media 狀態（HOLD／已放行 SHA）。
- `funnel-on` 的 exit 與 `result`；`preflight-before` 與 `funnel-on` 的 8443／其他埠指紋是否一致。
- 公開課程網址（實測可開清單）與 404／匿名拒絕／405 抽測結果。
- launchd label 三個與 `launchctl print` 狀態（running／last exit）。
- token 檔**路徑**（不是值）。
- claude.ai、ChatGPT 各自的實際測試步驟與結果（含一次 `job` 查詢）。
- 多支手機同時掃 QR 遊玩一次（人數、v2／第一版、有無錯誤）。
- 需登入頁：匿名被拒、帶認證可開；私稿與自媒體路徑 404。
- 日同步：哪些 repo enabled、第一次結果代碼。
- 回退是否演練（若有）與 `funnel-off` 的 exit。

## 8. 回退（只撤本案）

```sh
# 8a 關公開入口：工具先驗即時狀態「443 仍只有本案」才 off，事後核對 443 已撤、其他埠不變
python3 -B "$APP/deploy.py" funnel-off --tailscale "$TS" > "$BK/funnel-off.txt"; echo "exit=$?"; cat "$BK/funnel-off.txt"

# 8b 停服務並移走 plist（不刪，移到備份）
for l in sync router mcp; do launchctl bootout gui/$(id -u)/com.jcv.live-edit.$l 2>/dev/null; \
  mv ~/Library/LaunchAgents/com.jcv.live-edit.$l.plist "$BK/" 2>/dev/null; done
```

- `funnel-off` exit 3（讀不到狀態，或 443 不再只有本案）：**沒有執行 off**。只做 8b 停 router（公開路徑變 502），把 `funnel-off.txt` 交 HA 人工處理；不要手打 off 或 reset。
- exit 4／5：off 命令失敗或事後核對不符；同樣停 router、交 HA。
- 內容 git、設定、token 檔保留不刪（要撤銷連接器就把 token 檔移到 `$BK` 並重載兩個服務）。
- 只撤 MCP、保留遊戲公開：只 `bootout com.jcv.live-edit.mcp`；router 對確切端點回 502，其他 `/mcp/` 路徑仍 404。
- 只撤某條公開路由：把 `routes.json` 該路由 `access` 改 `closed`（全部課程一起撤：`upstreams.courses` 設 `null`），`launchctl kickstart -k gui/$(id -u)/com.jcv.live-edit.router`。
- 公開站內容回退：用 P4 release 回退（`publish` 回的 `release_id`）；內容 git `undo` 只改內容，不撤公開站。

## 未驗證的部署前提（待 HA／跨 repo）

- Funnel 轉送時的 `Host` 標頭是否為公開主機名（router 只接受設定的主機；若全部 421，回報即可）。
- tailscaled 自身是否記錄請求路徑（本案程式不記；Tailscale 端未實測）。
- `tailscale serve status --json` 在無設定時的實際輸出（工具只接受成功且非空的 JSON；若是空輸出會停在 exit 3，回報即可）。
- P4 origin 對每條核准路徑的實際授權與內部映射：雙真入口隔離驗由 P4 另交（本 PR 是雙層 fixture，只模擬 P4）。
- 兩個客戶端對無狀態 Streamable HTTP（JSON 回應、無 SSE）與 `job` 流程的實際相容性；多手機同時遊玩。
- 18200／18209 在安裝當下仍空（以 1c 為準）；18201 由 P4 部署。
