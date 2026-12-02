# live-edit（OPS-54）

課程／自媒體正式內容的 AI 修改連接器與 443 公開路由。全部 Python 標準函式庫，只聽 loopback。安裝與現場驗收由 HA 照 [操作卡](../docs/ops54-live-edit-operations.md) 執行；Funnel 443 的開關由 HA 手動，程式不切換。本目錄沒有任何實機收據。

| 檔案 | 作用 |
|---|---|
| `store.py` | 內容操作層：路徑規則、隔離 git、**單一全域鎖（非阻塞，忙就回 `busy_try_later`）**、每次修改一個 commit、受信 adapter 同步呼叫 |
| `lock_handoff.py` | Ops→P4 publish 可信交接（契約 v1 參考實作）：持鎖方 `stamp`／`clear`，adapter 端 `verify_inherited_lock` |
| `mcp_server.py` | `127.0.0.1:18209`（不可占 18200／18201），無狀態 Streamable HTTP MCP（`POST /mcp/<token>`），工具 `guide/list/search/read/replace/write/move/delete/history/undo/build/publish/qr` |
| `public_router.py` | Funnel 443 唯一目的地 `127.0.0.1:18200`：逐「精確路徑＋方法」原 path 轉 P4 唯一課程 origin `127.0.0.1:18201`，只轉確切 `/mcp/<token>` 到連接器，其餘 404；拒絕 PD／Q002 埠作上游 |
| `deploy.py` | `init-token`、`add-login`、`render-launchd`（mcp、router 兩個 LaunchAgent）、`check-plists`、`check-config`、`smoke-mcp`、`preflight`、`funnel-status`（唯讀） |
| `templates/` | `config.json.example`、`routes.json.example`（與 P4 `d4947cf7` 外層表逐項一致） |
| `tests/` | 純 fixture 離線測試；`scripts/check.py` 會跑 |

## 規則摘要

- repo ID 固定 `courses`、`self-media`；自媒體永遠私有。`enabled:false` 的 repo 不載入（P5 HOLD）。
- 可讀寫只限內容根；拒絕 `..`、絕對路徑、symlink、`.git*`、`.github`、`.env*`、金鑰／憑證類檔名。
- git 不讀系統／全域設定、hooks 指到空目錄、禁止網路協定；內容 git 的本地設定只接受白名單鍵。
- 全服務一把全域鎖：內容修改、`undo`、build／publish／qr 都要非阻塞取得，取不到回 `busy_try_later`，不排隊、不背景執行、不自動重試。讀取（guide/list/search/read/history）不取鎖。
- 一次請求只做一件事：JSON-RPC batch 在派發前整批拒絕。
- 修改前要乾淨工作樹；失敗回到交易起點 commit，只清本次觸及的路徑。`move` 只准**已追蹤的一般檔**（目錄在任何變更前就拒絕），做法是 `git mv`＋commit，失敗用 `git restore` 還原；確認不了就回 `move_restore_unconfirmed` 並停寫。
- `guide` 對有 publish／qr 的 repo 會顯示 `PUBLISH RULES`：發布出錯先開網頁（或掃 QR）核對，不盲目重試；回退＝沒人改稿時 undo → build → publish → 讀回。symlink／gitlink 不得進 commit（含 `undo`）。
- 唯一 interpreter：`server.python`（已解析絕對路徑）。launchd、設定驗證、adapter 執行都用它；服務啟動時若實際 interpreter 不同就拒絕。
- build／publish／qr 都由 Ops 父程序持同一把全域鎖，直到 adapter 整個程序群組結束、commit／失敗收尾完成才放。只有 `publish` 把鎖交給子程序：JSON 附 `lock_fd`、`pass_fds=(lock_fd,)`；`build`／`qr` 只送 `version/op/target/content_root` 四欄、不繼承任何 fd（對齊 P4 #153 `09c3fe42`）。逾時結束整個群組；仍有存活者就保留鎖並停寫。
- `publish` 回 adapter 給的 `release_id` 原值；adapter 回成功卻沒有有效版號時，回 `release_id_missing`（可能已發布、內容已 commit）。回退＝`undo` 到目標步驟後再 `publish`。
- 本版**沒有**自動推 GitHub `live` 的功能；兩 repo 助理需要時手動從正式內容 git 取回。
- 記錄：MCP 只記工具名、repo、結果代碼、耗時；路由只記 route ID、方法、狀態碼、耗時。

## 本機測試

```sh
python3 -B live-edit/tests/test_live_edit.py
python3 -B live-edit/tests/test_public_router.py
python3 -B live-edit/tests/test_deploy.py
```
