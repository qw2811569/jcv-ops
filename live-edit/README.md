# live-edit（OPS-54）

課程／自媒體正式內容的 AI 修改連接器、443 公開路由與每日 `live` 同步。全部 Python 標準函式庫，只聽 loopback。安裝、切換與現場驗收由 HA 照 [操作卡](../docs/ops54-live-edit-operations.md) 執行；本目錄沒有任何實機收據。

| 檔案 | 作用 |
|---|---|
| `store.py` | 內容操作層：路徑規則、隔離 git、每 repo 序列化、每次修改一個 commit、受信 adapter 呼叫 |
| `mcp_server.py` | `127.0.0.1:18209`（不可占 18200／18201），無狀態 Streamable HTTP MCP（`POST /mcp/<token>`），工具 `guide/list/search/read/replace/write/move/delete/history/undo/build/publish/qr/job`（長工作回 job_id，重試不重複執行） |
| `public_router.py` | Funnel 443 唯一目的地 `127.0.0.1:18200`：逐「精確路徑＋方法」原 path 轉 P4 唯一課程 origin `127.0.0.1:18201`（不直連 879x、不改寫、不 fallback），只轉確切 `/mcp/<token>` 到連接器，其餘 404；拒絕 PD／Q002 埠（18080、18081、3000、8088、8443）作上游 |
| `daily_sync.py` | 各內容 git 只 fast-forward 推到自己 GitHub repo 的 `refs/heads/live` |
| `deploy.py` | `init-token`、`add-login`、`render-launchd`、`check-plists`、`check-config`、`smoke-mcp`、`preflight`、`funnel-on／funnel-off／funnel-status`（即時狀態可讀且歸屬確定才動 443） |
| `templates/` | `config.json.example`（連接器＋同步）、`routes.json.example`（依 Courses 路由表） |
| `tests/` | 純 fixture 離線測試；`scripts/check.py` 會跑 |

## 規則摘要

- repo ID 固定 `courses`、`self-media`。自媒體永遠私有：設定成公開或給 publish／qr target 會拒絕啟動。
- 可讀寫只限內容根；拒絕 `..`、絕對路徑、symlink、`.git*`、`.github`、`.env*`、金鑰／憑證類檔名。
- git 不讀系統／全域設定、hooks 指到空目錄、禁止網路協定；內容 git 的本地設定只接受白名單鍵（擋 `filter.*`、`core.fsmonitor`、`include.*` 等）。
- 修改前要乾淨工作樹；任何失敗 reset 回交易起點 commit（含撤掉未承認的 commit），回不去就凍結寫入。symlink／gitlink 不得進 commit（含 `undo`）。`undo` 用新 commit 退回（`revert` 單一步或 `restore` 回到某步），不改寫歷史。
- build／publish／qr 只呼叫設定裡的固定 interpreter＋`<repo>/live-edit/adapter.py`（契約 v1，stdin 一個 JSON），target 必須在 Ops 設定的白名單；客戶端不能給命令或路徑。
- 記錄：MCP 只記工具名、repo、結果代碼、耗時；路由只記 route ID、方法、狀態碼、耗時。不記網址、query、參數或內容。

## 本機測試

```sh
python3 -B live-edit/tests/test_live_edit.py
python3 -B live-edit/tests/test_public_router.py
python3 -B live-edit/tests/test_sync_deploy.py
```
