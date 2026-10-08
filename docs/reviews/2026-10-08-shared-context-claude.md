# 共用環境接線最終複查：Claude Code 實際審查（F1–F6）

```json
{
  "canary_source": "本次收到的 inline 共享 envelope；另以 shared-context.py check 實跑對照，結果相同",
  "revision": 2,
  "stateSha256": "be863d76b3f9a5463a470cfd2ee9ad57e596dd6e21ef38a9d30b24bd6836226a",
  "vms": {
    "development": {"name": "jcv-code-dev", "project": "serious-courage-498515-g0", "vcpu": 12, "ramGiB": 32, "diskGiB": 250, "diskType": "pd-balanced"},
    "staging":     {"name": "jcv-staging", "project": "jcv-code-dev-20261005", "vcpu": 4, "ramGiB": 16, "diskGiB": 150, "diskType": "pd-balanced"},
    "production":  {"name": "jcv-dev", "project": "jcv-dev-joyce-20260605", "vcpu": 8, "ramGiB": 16, "diskGiB": 50, "diskType": "pd-balanced"}
  },
  "piWorkerHasShell": false,
  "piWorkerNote": "共享頁原文：目前無 shell／安裝／部署／再派工，由主責實跑驗收；--no-context-files，facts 由 wrapper 注入",
  "verdict": "READY"
}
```

審查者：Claude Code（claude-opus-5-5），本 session 沒有派 agent，也沒有做 cloud 或產品變更。
physical cwd=/home/chenkuichen/app/jcv-agent-bridge；hostname=jcv-code-dev.asia-east1-b.c.serious-courage-498515-g0.internal。
`check` 在審查開始和結束各跑一次，兩次都是 PASS，revision 2，SHA 同上。revision 從上一輪的 1 升到 2；三台 VM 的 vCPU、RAM、disk 和上一輪相同，沒有被改動。

## 結論：READY

F1 到 F6 依當下原始檔逐條核對，全部關閉。沒有找到「可重現、會導致錯環境、錯規格，或繞過 provider 前拒絕」的問題。下面列的四點是維護面的風險，都屬於 fail-closed（出錯時擋下，不會放行）或只影響相容性，不擋 READY。

## 逐條核對

- **F1／F3 關閉。** P1 `test/scripts/launch-codex.sh:184-204` 和 P5 `test-research/scripts/launch-codex.sh` 的 brief 檔、inline、stdin 三種輸入，現在都先收成 `body`，再由 `compose_agent_brief_text` 寫成暫存檔 `$temp_dir/brief.md`，最後才 `codex exec ... - < brief.md`。compose 是一個在 `set -e` 底下的獨立指令，失敗時 shell 直接結束，所以 provider 不會被啟動，原本 pipe 兩端同時起跑的問題已經不存在。remote 路徑 `bridge-remote-dispatch.sh:75`（P1、P5）和 P2 的 `:77` 都用 `brief="$(compose...)"` 搭配 `set -e`，一樣是先組好才 POST。P1 原有的 identity opt-in（`:135-182`，寫檔後才啟動）、`-m`／effort／`--ephemeral`／`-o`、redaction、`--remote-vm` 都還在。P5 的 git diff 只動 `launch-codex.sh` 和 `compose-agent-brief.sh`，三份 composer 的 byte 完全相同。
- **F2 關閉。** `validate_state` 和 `checked` 全部改用 `require`，只要條件不成立就 `raise ValueError`，檔案裡已經沒有任何 `assert`。evidence 只讀一次（`:72`），同一份 bytes 同時拿去算 SHA 和 `json.loads`，所以兩次讀取之間被換檔（TOCTOU）的空隙也一併消失。測試 log 有 `test_optimized_python_still_rejects_tampering`。
- **F4 關閉。** `strip_previous`（`:142`）只會剝掉開頭那個完整的 envelope；剝完之後，正文裡只要還出現 `\nBEGIN\n` 就拒絕。preamble 改版時，舊 preamble 會擋在 envelope 前面，所以不算開頭，一定走到拒絕。envelope 不完整也拒絕。
- **F5 關閉。** runtime 那一行（`:161`）現在寫明是「本次 launcher：physical cwd」，並註明 worker 的執行目錄和 write scope 以 execution root／manifest 為準。
- **F6 關閉。**
  - `render`（`:202`）：state 的 SHA 變了但 revision 沒增加，就拒絕。
  - `write_atomic`：會 flush、fsync，並在 `finally` 裡清掉暫存檔。
  - 模板直接寫正體字，原本的 `.replace` 已經移除。
  - `~/.config/jcv-development/shared-context.py` 現在是一般檔案（regular file），SHA 和 P2 `scripts/shared-context.py` 相同（`93622b9a…`）。
  - native 收據在 `~/.config/jcv-development/evidence/`，SHA 和 `migration/` 的原始檔相同（`0e94b014…`）；state 另外留了 `originPath`。
  - `~/.config/jcv-shared-context-required` 放在 profile 目錄外面。composer 在 `:43` 看到這個 marker 時一定走 loader，loader 不存在就 return 3，所以整個 profile 被移走也不會靜默降級。沒有 profile、也沒有 marker 的 portable clone 維持原本行為。
- **共用頁內容誠實。** `emit` 的輸出和 AI_CONTEXT.md 逐 byte 相同。「已完成」只列測試 VM 167 tests／systemd 和正式 VM resize／health 200；CI runner、OAuth／live dispatch、正式 P2 cutover、其他正式服務都明確列在「尚未證明」。
- **測試 log。** `shared-context-tests-final.log` 13 項全部 OK。這只證明 consumer 端的機械行為（例如 stub CLI 有收到 payload、組不起來時 provider 沒啟動），不能當成外部 model 驗收。外部 model 的部分，就是本檔開頭的 canary：內容取自實際收到的 envelope，和 `check` 的結果一致。

## 不擋 READY 的維護風險（建議 Codex 排入）

1. **refresh 沒有把收據複製進 profile。** `scripts/shared-context.py:193` 是 `state['evidence'] = {'path':str(receipt),...}`：直接記下呼叫者給的路徑，還會丟掉 `originPath`。如果下一次 refresh 傳的是工作樹或 `/tmp` 裡的收據，F6 修掉的「依賴不穩定路徑」就會回來；檔案一旦消失，所有派工都會 fail-closed 停擺（安全，但會停）。修法：refresh 先把收據複製到 `root/evidence/<檔名>`，path 記複製後的位置，原路徑寫進 `originPath`。
2. **render 的 revision 檢查可以被繞過。** `:202` 的檢查只在 AI_CONTEXT.md 存在、而且 regex 對得上時才跑。如果先刪掉閱讀頁再 render，同一個 revision 就能換掉內容。影響有限，因為封包和 check 都用 SHA 判斷，不會把舊內容當成新內容；只是 revision 這個給人看的編號會失真。修法：閱讀頁不存在或解析失敗時，要求 state 裡另外記錄的 `previousSha256`，或者直接拒絕。
3. **P1／P5 Codex wrapper 不再接受 CLI 選項。** `test/scripts/launch-codex.sh:186-187`、`test-research/scripts/launch-codex.sh:81-82`：第一個參數以 `-` 開頭時（例如 `-C dir "prompt"`）會 exit 2。這是 fail-closed，不會繞過 compose；但舊呼叫端如果依賴 passthrough，會直接壞掉。需要的話，在 README 或錯誤訊息寫明可以改用 `CODEX_DISPATCH_*` 環境變數。
4. **兩份原始檔備份撞名。** `.tmp/shared-context-20261008/launcher-fix-baseline.json` 裡，P1 和 P5 的備份都指向 `before/app-launch-codex.sh`。目前那個檔案的 SHA 是 P5 原始版（`93e82177…`），P1 原始版（`3428800d…`）被覆蓋了。P1 原始版和 git HEAD 相同，可以用 `git -C /home/chenkuichen/app/test show HEAD:scripts/launch-codex.sh` 取回，所以沒有資料遺失，只是備份清單寫錯。修法：備份檔名加上 repo 前綴。

另外，`JCV_SHARED_CONTEXT_ROOT` 在 marker 存在時仍然可以覆寫 root。這要有人刻意設定環境變數才會發生，不是會意外選錯環境的路徑，所以只記錄、不列為問題。

## 範圍與後續

- READY 只涵蓋**開發 VM（jcv-code-dev）上的 dev scope**：P1／P2／P3／P4 四個產品 repo，加上 P5 worktree 的入口與 launcher 接線。
- 測試 VM、正式 VM、Mac 控制端都**還沒有安裝**共用 profile，也沒有 required marker，所以那些 host 上的 launcher 仍走舊路徑。本檔不宣稱它們已同步。
- 既有的長對話和舊派工 brief 裡的共享內容是 revision 1 的快取，**必須重新讀共用頁**（或重跑 `check`），改用 revision 2。用舊 brief 重派時，如果 preamble 和現行版本相同，舊封包會被自動換新；如果 preamble 已改版，會被拒絕，必須用原始 brief 重派。
- 這輪我沒有跑 `npm test`、`test:launchers`，也沒有重跑 shared-context 測試，只讀了 Codex 產出的 final log 和原始檔。我只寫了本檔，沒有讀任何秘密。
