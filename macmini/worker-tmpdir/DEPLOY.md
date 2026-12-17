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

完整的 `scripts/check.py` 只在隔離的 CI checkout 執行。確認核准版本的 CI 有跑 zsh 與假 HOME 的安裝測試。正式 checkout 不跑測試，不建立 `.tmp`。

```sh
OPS_REPO="/Volumes/JCV-Projects/app/jcv-ops"
/bin/zsh -fn "$OPS_REPO/macmini/worker-tmpdir/worker-tmpdir.zsh"
/bin/bash -n "$OPS_REPO/macmini/worker-tmpdir/install.sh"
/bin/bash "$OPS_REPO/macmini/worker-tmpdir/install.sh" --check
ls -la /Volumes/JCV-Projects/cache/tmp
```

- 先確認 `ssd_mount=mounted`。首次安裝預期 `STATUS=NOT_INSTALLED`。從 JO-12 升級預期 `STATUS=DRIFT`、`script=drift`、`zshenv_block=match`，兩種情形結束碼皆為 `2`。核對舊腳本確實是核准的已安裝版，其他差異先停下查明。
- 一般 `Volumes-JCV-Projects-app-<小寫 repo>#<票號>` 沿用原名。其他前綴、含大寫、結尾像雜湊的短名及過長的名稱，以完整鍵算雜湊。舊目錄只列不刪、不搬、不合併。若有舊版不同鍵曾共用同名目錄，先確認沒有其他鍵還在使用，再開新版終端。
- 首次使用無標記目錄會獨占建立 `.herdr-task`，內容是完整鍵。既有標記不同或無法確認時，三個暫存變數都維持原值。不要刪除或重寫標記來強制接管。

## 三、安裝或升級

直接用新版升級，不必先退回舊版。兩個變更命令共用 `~/.jcv-worker-tmpdir.lock`。若遇鎖就停下，確認另一個操作已結束。異常中斷時先檢查備份和現況，不可直接清鎖重跑。

```sh
/bin/bash "$OPS_REPO/macmini/worker-tmpdir/install.sh" --apply
/bin/bash "$OPS_REPO/macmini/worker-tmpdir/install.sh" --check
ls -l "$HOME/.local/share/jcv-worker-tmpdir/worker-tmpdir.zsh"
```

預期首次為 `STATUS=APPLIED script_changed=1 zshenv_changed=1`，標記相同的升級為 `zshenv_changed=0`。檢查應回傳 `0`，顯示 `STATUS=INSTALLED` 和 `ssd_mount=mounted`。內容未變會回報 `STATUS=ALREADY_INSTALLED`，保留前次還原點。

每次有變更時，先在 `~/.local/share/jcv-worker-tmpdir/backups/apply-<時間>-<隨機碼>/` 備份腳本與啟動檔，原先不存在的用 `.absent` 記錄。確認兩份備份與待換檔都備妥才換檔，最後更新 `backups/last-apply.json`。不沿用或覆寫舊版 `zshenv.orig*`。換檔報錯時會還原已更換的檔案。斷電或強制終止無法保證自動還原。

### prod-watch

請先確認正式的 `current/prod_watch.py` 已包含本次通知修正。外部設定不會被自動覆寫。JO-12 已有下列項目就沿用，不要重複新增。Telegram 和桌面通知只報數量與總容量，名稱保留在本機報告。

如缺少該項，由 t8 先備份再補入 `hygiene.temp_roots`，保留其他設定。

```sh
PROD_CFG="/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json"
BACKUP_DIR="$HOME/.local/share/jcv-worker-tmpdir/backups"
CFG_COPY=$(mktemp "$BACKUP_DIR/prod-watch-config.XXXXXXXX") && cp "$PROD_CFG" "$CFG_COPY" && echo "$CFG_COPY"
```

```json
{
  "name": "worker-tmpdir",
  "path": "/Volumes/JCV-Projects/cache/tmp",
  "min_idle_hours": 72,
  "min_mib": 500,
  "exclude": []
}
```

唯讀驗證用以下指令。

```sh
PROD_CFG="/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/config.json"
/usr/bin/python3 -I -B -m json.tool "$PROD_CFG" >/dev/null && echo JSON_OK
/opt/homebrew/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/current/prod_watch.py --config "$PROD_CFG" --check-only --fail-on-issue
```

## 四、驗收

一般終端應維持原暫存路徑，實際新開的施工終端應指向 SSD，既有終端不用重開。以下測試用隨機專屬鍵，先獨占建立空目錄。若暫存根目錄尚未建立，先用新開的施工終端確認 SSD 導向正常。任何檢查失敗都停止，保留現場。

```sh
/usr/bin/python3 -I -B - <<'PY'
import os, secrets, stat, statistics, subprocess, time
from pathlib import Path

ssd = Path("/Volumes/JCV-Projects")
root = ssd / "cache/tmp"
assert os.path.ismount(ssd)
for path in (ssd, ssd / "cache", root):
    assert stat.S_ISDIR(path.lstat().st_mode) and path.stat().st_dev == ssd.stat().st_dev
assert root.stat().st_uid == os.getuid()
slug = "verify" + secrets.token_hex(8)
key = "Volumes-JCV-Projects-app-" + slug + "#1"
target = root / (slug + "-1")
target.mkdir(mode=0o700, exist_ok=False)
created = target.lstat()
plain = {k: v for k, v in os.environ.items() if k != "HERDR_BROWSER_TASK"}
worker = {**plain, "HERDR_BROWSER_TASK": key}
def shell(env, command):
    return subprocess.run(["/bin/zsh", "-lic", command], env=env, check=True,
                          capture_output=True, text=True, timeout=10).stdout
probe = 'print -r -- "$TMPDIR" "$TMP" "$TEMP"'
print("一般終端", shell(plain, probe))
assert shell(worker, probe).strip() == " ".join([str(target) + "/"] * 3)
assert stat.S_IMODE(target.stat().st_mode) == 0o700
assert shell(worker, "whence -w stat").strip() == "stat: command"
def bench(env):
    times = []
    for _ in range(10):
        start = time.perf_counter_ns()
        shell(env, "true")
        times.append((time.perf_counter_ns() - start) / 1e6)
    return statistics.median(times)
base, work = bench(plain), bench(worker)
print(f"non-worker={base:.2f}ms worker={work:.2f}ms delta={work-base:.2f}ms")
marker = target / ".herdr-task"
assert os.path.samestat(created, target.lstat())
assert list(target.iterdir()) == [marker] and stat.S_ISREG(marker.lstat().st_mode)
assert marker.read_bytes() == key.encode()
marker.unlink()
target.rmdir()
PY
```

啟動延遲增量應低於 20 ms。不要清理其他票號的目錄。

## 五、退回最近一次安裝

核對 `backups/last-apply.json` 的 `folder`，記下對應備份，再用**新版**退回一次。沒有本版還原點時不能用舊版首次安裝快照推測原狀。

```sh
/bin/bash "$OPS_REPO/macmini/worker-tmpdir/install.sh" --rollback
/bin/bash "$OPS_REPO/macmini/worker-tmpdir/install.sh" --check
```

- 從 JO-12 升級再退回會恢復原腳本和標記，新版檢查預期為 `DRIFT`。用 `cmp` 與本次備份的 `script` 比對。不要再跑一次退回嘗試移除 JO-12。
- 首次安裝再退回預期為 `NOT_INSTALLED`。兩種檢查結束碼均為 `2`。若沒有後續修改，原有啟動檔可與本次備份的 `zshenv` 逐 byte 比對。退回會保留標記外修改、後來建立的空檔，並另存 `pre-rollback-*` 備份。
- 退回不改巡檢設定。只有本次新增設定才需對照 `CFG_COPY` 手動撤回該項，不覆蓋其他變更。保留通知去識別化修正。
