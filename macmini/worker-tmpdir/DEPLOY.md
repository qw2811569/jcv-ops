# mac-mini 施工終端暫存（TMPDIR）導向 SSD 部署手冊（交 HA）

**本手冊由 HA（t8）在 mac-mini 以一般帳號執行，全程不用 `sudo`、不新增或修改 LaunchAgent、不修改 Herdr 或 `~/.config/herdr-*`。**

> **重要生效範圍**：本設定**只對安裝之後新開的**施工終端有效；安裝前已啟動的終端會維持原本的 `TMPDIR`，不需也不要中斷既有終端。

---

## 一、架構與安全界線

1. **只對 Herdr 施工終端生效**：
   - 僅在 `HERDR_BROWSER_TASK` 存在且格式正確（`<slug>#<數字票號>`，只允許 `[A-Za-z0-9._-]` 與純數字票號，無 `..` 或控制字元）時設定 `TMPDIR`、`TMP`、`TEMP`。
   - 一般終端、排程、登入 shell、SSH 非施工會話完全維持原本行為，不改動 `TMPDIR`。
2. **SSD 目標與掛載防護**：
   - 目錄位置：`/Volumes/JCV-Projects/cache/tmp/<repo>-<票號>/`（例如 `/Volumes/JCV-Projects/cache/tmp/jcv-podcast-37/`），權限 `0700`。
   - 整段路徑固定不超過 **60 字元**（配合 macOS Unix domain socket 約 104 字元上限）；過長時截短 repo 名並附加 8 碼確定性短雜湊避免撞名。
   - 載入時以 `zsh/stat` 的 `zstat` 比對 `/Volumes/JCV-Projects` 與 `/Volumes` 的裝置號（`st_dev`），**確認是獨立掛載的檔案系統才動作**；SSD 未掛載時**絕不建立 `/Volumes/JCV-Projects`**，直接靜默退回原本 `TMPDIR`。
   - 目錄若已存在但為 symlink、非目錄、跨越不同檔案系統、或非本人擁有，一律不用，靜默退回原本 `TMPDIR`。
3. **安裝位置不指向工作樹**：
   - `install.sh --apply` 會將 `worker-tmpdir.zsh` 複製為一般檔案至 `~/.local/share/jcv-worker-tmpdir/worker-tmpdir.zsh`，並在 `~/.zshenv` 加上標記區段（`# >>> jcv-worker-tmpdir >>>` ... `# <<< jcv-worker-tmpdir <<<`），不建立任何指向 repo 或 worktree 的 symlink。

---

## 二、前置檢查（唯讀）

假設 `/Volumes/JCV-Projects/app/jcv-ops` 已更新至核准 PR 合併後的 `main` commit：

```sh
OPS_REPO="/Volumes/JCV-Projects/app/jcv-ops"
/bin/zsh -n "$OPS_REPO/macmini/worker-tmpdir/worker-tmpdir.zsh"
/bin/bash -n "$OPS_REPO/macmini/worker-tmpdir/install.sh"
/usr/bin/python3 -B "$OPS_REPO/macmini/worker-tmpdir/test_worker_tmpdir.py" -v
/bin/bash "$OPS_REPO/macmini/worker-tmpdir/install.sh" --check
```

確認：
1. `test_worker_tmpdir.py` 全數通過（`OK`）。
2. `install.sh --check` 顯示 `STATUS=NOT_INSTALLED`、`ssd_mount=mounted (/Volumes/JCV-Projects)`，結束碼為 `2`。
3. `~/.zshenv` 目前尚未包含 `jcv-worker-tmpdir` 標記區段，且不是 symlink。

---

## 三、安裝步驟

1. 執行冪等安裝（自動先備份原 `~/.zshenv` 至 `~/.local/share/jcv-worker-tmpdir/backups/`）：
   ```sh
   /bin/bash "$OPS_REPO/macmini/worker-tmpdir/install.sh" --apply
   ```
   預期輸出：`STATUS=APPLIED script_changed=1 zshenv_changed=1`（重複執行應輸出 `STATUS=ALREADY_INSTALLED`）。

2. 立即唯讀檢查與檢視檔案類型（確認非工作樹 symlink）：
   ```sh
   /bin/bash "$OPS_REPO/macmini/worker-tmpdir/install.sh" --check
   ls -l "$HOME/.local/share/jcv-worker-tmpdir/worker-tmpdir.zsh"
   ```
   預期：`install.sh --check` 結束碼為 `0`，輸出 `STATUS=INSTALLED`、`script=match`、`zshenv_block=match`、`ssd_mount=mounted`。

3. **手動補齊正式 `prod-watch` `config.json`（必做）**：
   正式機 `prod-watch` 的外部設定檔位於 `/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json`（不會被自動覆寫）。請先比對差異，再手動於 `hygiene.temp_roots` 陣列補上以下項目（72 小時閒置、500 MiB 門檻；每個第一層目錄剛好對應一張票，現有 `prod_watch.py` 可直接巡檢，不需改程式）：

   ```sh
   PROD_CFG="/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json"
   cp -p "$PROD_CFG" "$HOME/.local/share/jcv-worker-tmpdir/backups/prod-watch-config.json.pre-worker-tmpdir"
   ```

   在 `"hygiene": { ... "temp_roots": [ ... ] }` 內新增：

   ```json
      {
        "name": "worker-tmpdir",
        "path": "/Volumes/JCV-Projects/cache/tmp",
        "min_idle_hours": 72,
        "min_mib": 500,
        "exclude": []
      }
   ```

   補完後驗證 JSON 語法與唯讀巡檢設定：
   ```sh
   /usr/bin/python3 -m json.tool "$PROD_CFG" >/dev/null && echo JSON_OK
   /opt/homebrew/bin/python3 -B /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/current/prod_watch.py --config "$PROD_CFG" --check
   ```

---

## 四、驗收步驟

1. **一般終端（無 `HERDR_BROWSER_TASK`）維持原本 `TMPDIR`**：
   ```sh
   env -u HERDR_BROWSER_TASK /bin/zsh -lic 'print -r -- "TMPDIR=${TMPDIR:-<unset>} TMP=${TMP:-<unset>} TEMP=${TEMP:-<unset>}"'
   ```
   預期：`TMPDIR` 仍為原本系統暫存（如 `/var/folders/.../T/`），不應出現 `/Volumes/JCV-Projects/cache/tmp/`。

2. **模擬新開的施工終端（有 `HERDR_BROWSER_TASK`）導向 SSD**：
   ```sh
   env HERDR_BROWSER_TASK='Volumes-JCV-Projects-app-jcv-ops#999' /bin/zsh -lic 'print -r -- "TMPDIR=$TMPDIR TMP=$TMP TEMP=$TEMP"'
   stat -f '%Sp %Su %N' /Volumes/JCV-Projects/cache/tmp/jcv-ops-999
   rmdir /Volumes/JCV-Projects/cache/tmp/jcv-ops-999
   ```
   預期：`TMPDIR`、`TMP`、`TEMP` 皆為 `/Volumes/JCV-Projects/cache/tmp/jcv-ops-999/`，權限 `drwx------`（`0700`），且與 `stat` 顯示相同（未遮蔽系統 `stat`），`zsh` 啟動過程無任何多餘輸出。

3. **實機新開施工終端驗證**：安裝後另開一個 Herdr 施工終端，確認 `printenv HERDR_BROWSER_TASK` 與 `printenv TMPDIR` 符合預期（指到 `/Volumes/JCV-Projects/cache/tmp/<repo>-<票號>/`）。

4. **確認 `zsh` 啟動延遲（比較非施工 vs 施工終端，增量應低於 20 ms）**：
   ```sh
   /usr/bin/python3 -B -c '
   import os, statistics, subprocess, time
   def bench(env):
       subprocess.run(["/bin/zsh", "-lic", "true"], env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
       vals = []
       for _ in range(10):
           t0 = time.perf_counter_ns()
           subprocess.run(["/bin/zsh", "-lic", "true"], env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
           vals.append((time.perf_counter_ns() - t0) / 1e6)
       return statistics.median(vals)
   non_worker = {k: v for k, v in os.environ.items() if k != "HERDR_BROWSER_TASK"}
   worker = {**non_worker, "HERDR_BROWSER_TASK": "Volumes-JCV-Projects-app-jcv-ops#999"}
   t_base = bench(non_worker)
   t_work = bench(worker)
   print(f"non-worker median={t_base:.2f}ms, worker median={t_work:.2f}ms, delta={t_work - t_base:.2f}ms")
   '
   rmdir /Volumes/JCV-Projects/cache/tmp/jcv-ops-999 2>/dev/null || true
   ```

---

## 五、退回步驟（Rollback）

若需完整還原：

1. 執行退回腳本，移除 `~/.zshenv` 標記區段並刪除已安裝的 `worker-tmpdir.zsh`：
   ```sh
   /bin/bash "$OPS_REPO/macmini/worker-tmpdir/install.sh" --rollback
   /bin/bash "$OPS_REPO/macmini/worker-tmpdir/install.sh" --check
   ```
   預期：`--rollback` 輸出 `STATUS=ROLLED_BACK`，`--check` 回到 `STATUS=NOT_INSTALLED`（結束碼 `2`）。

2. 若安裝前 `~/.zshenv` 原本存在，確認逐 byte 與備份完全一致：
   ```sh
   cmp -s "$HOME/.zshenv" "$HOME/.local/share/jcv-worker-tmpdir/backups/zshenv.orig" && echo BYTE_IDENTICAL
   ```

3. 如需一併退回 `prod-watch` 設定，還原備份的 `/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json`（並請勿隨意刪除仍在執行中的其他終端暫存）。
