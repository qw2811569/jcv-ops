# podcast-login：課程地圖與持倉看板共用的 podcast 帳密

本人 12/12 要求：產業地圖（課程站）和持倉看板（PD）都用帳號 `podcast` 加本人自己設的一組密碼。
工單：`/Volumes/JCV-Projects/tools/briefs/simple-login-podcast-20261212/BRIEF.md`。

## 檔案
- `set_podcast_password.py`：放在 mac-mini 的總入口。從 stdin 讀一行密碼，先交給 PD，再交給課程各自的設定小程式（路徑寫在 `TARGETS`）。
  - 課程那邊一定要裝好；PD 的小程式還沒裝時印「略過」，不算失敗，等它裝好後整個重跑一次。
  - PD 失敗會停在 PD。PD 或課程寫入失敗時，入口會檢查能否還原 PD，並回報兩邊的狀態。
  - 密碼不進命令列參數、環境變數、檔案或輸出。
- `macbook-set-password.sh`：HA 在 MacBook 跑。用 macOS 隱藏輸入框請本人打兩次密碼，兩次一樣才經 ssh 的 stdin 交給總入口；HA 只看到結果行。
- `release.py`：CD 用的不可變 release 工具（同 ha-pending）。

## 上線
CD 元件 `podcast-login`，runtime 在 `/Volumes/JCV-Projects/runtime/jcv-ops/podcast-login`。第一次上線前要先建好這個資料夾：`mkdir -m 755 /Volumes/JCV-Projects/runtime/jcv-ops/podcast-login`，由 cd-puller 的執行帳號（本帳號）建。`deploy/cd.json` 屬於要手動放行的路徑：合併後要更新 registry 的 contract pin，並執行 `approve-gate`。

啟用和回滾都執行這輪已通過 `approve-gate` 的 `{source_dir}/macmini/podcast-login/release.py`。它會核對目標 release 的 `SHA256SUMS` 和檔案清單，通過才切換 `current`。上一版使用相同的 release 檔案清單，可用同一工具驗證後切回。

上線後在 mac-mini 讀回（兩個指令都不讀 stdin，也不改任何帳密檔）：
```sh
/usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/podcast-login/current/set_podcast_password.py --self-test
/usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/podcast-login/current/set_podcast_password.py --status
```

## 本人設密碼（HA 在 MacBook 照跑）
先在課程或 PD 那邊把各自的設定小程式裝好（`--status` 顯示「已裝」），再執行：
```sh
d=$(mktemp -d) && { scp mac-mini:/Volumes/JCV-Projects/runtime/jcv-ops/podcast-login/current/macbook-set-password.sh "$d/set.sh" && sh "$d/set.sh"; rc=$?; rm -rf "$d"; (exit $rc); }
```
會跳出兩次密碼框，請本人輸入。腳本放在 `mktemp -d` 建的私人資料夾，而且只有 scp 成功才會執行，不會跑到舊檔或別人放的檔。
兩邊都設好後會依序看到 `PD OK`、`課程 OK`，接著是 PD 登入驗收結果。PD 還沒裝時會先顯示「PD 略過」。PD 裝好後再跑一次，兩邊就會換成同一組新密碼。

## 總入口的安全檢查
- 設定程式要用真實路徑（跟過 `current` 連結）檢查：檔案本身、它上面的每一層資料夾，都只能由本帳號或 root 擁有，而且群組和其他人都不能寫（root 擁有、有 sticky bit 的 /tmp 例外）。通過檢查後，執行的就是剛剛檢查的那個真實檔案。課程 release 目前整包都是群組可寫，安裝新 release 時要先 `chmod -R go-w`，不然總入口會拒絕。
- 開始寫入之前，兩邊都先檢查一遍；只要有一邊是壞的（不是單純還沒裝），全部都不改。
- 同時只能跑一次：鎖在 `~/.local/state/jcv-podcast-login.lock`。
- 設定程式的 stdout 和 stderr 一律不轉印。入口只接受結束碼 0 和精確的 `OK` 作為成功，失敗時回報結束碼或逾時等簡短原因。
- 設定程式本身不可以是連結，只有上層的 `current` 可以；macOS 上檔案和每層資料夾都不可以有允許寫入的 ACL。
- CD 的 healthcheck 只跑 `--self-test`（用替身），不碰真的帳密檔。原因：總入口要比課程新版早上線，課程裝好之前用 `--status` 當 healthcheck，必定失敗。`--status` 只讀不寫；課程那邊不能用時結束碼是 1，PD 單純還沒裝不算。課程裝好後由 t8 跑 `--status`，結束碼 0 才算驗收。
- 只有路徑上名為 `current` 的那一層可以是連結，而且必須指進同一層的 `releases/`。
- 設定程式執行時會繼承鎖，所以即使總入口中途被砍，下一次也要等設定程式結束才能開始。PD 設定程式（portfolio-dashboard PR #14，已合併）以 `fchmod 0600` 寫入專用密碼檔，所在資料夾權限為 `0700`。它不啟動子程序，所以不會有背景程序拿著繼承的鎖。
- preflight、prepare、activate 都會拒絕 runtime、`releases/` 或它們上面任何一層被其他人可寫（含 ACL）。
- 寫入任何一邊之前，兩邊的設定程式都會先讀出來編譯一次；`current` 指向不存在的版本算壞掉，不算還沒裝。
- 設定程式逾時會連同它啟動的子程序一起停掉（整個程序群組）。
- 課程 release 的權限：t10 已把課程安裝那一行改成 umask 022，並設定 `tar.umask=0022`，所以新版一裝好就不會群組可寫。裝完由 t8 跑 `--status`，結束碼要是 0。

### PD 登入驗收

PD 和課程都設好後，總入口用記憶體裡同一組密碼向本機 `127.0.0.1:3002` 送一次 `POST /api/session/bootstrap`。HTTP 200 且回應為 `{"ok":true}` 時印 `PD 登入 OK`。驗收失敗時印 `PD 登入 FAIL：<原因>`、結束碼為 3，兩邊都保留新密碼。總入口不做錯密碼測試。

PD 換版時，在 PD 卡步驟 4 `reload` 之後、步驟 6 開 Serve 之前跑 MacBook 腳本。舊版 3002 不認 podcast 雜湊檔，提早跑會驗收失敗。

## 寫入失敗時

- 兩邊預檢都通過後，入口在鎖內記下 PD 專用檔 `~/.config/jcv/portfolio-dashboard/login-podcast.json`（PD-32 起，PBKDF2-SHA256，t12 12/12 書面確認）的完整內容或「原本沒有檔案」。快照留在記憶體。入口拒絕 symlink、非一般檔、非本帳號擁有或有任何群組／其他人權限的檔案。PD 未裝時只跑課程，略過這項檢查。
- PD setter 結束後，入口先讀回專用檔。PD 失敗或逾時不跑課程。PD 已寫入但任一邊失敗時，只有專用檔仍符合 PD setter 結束時的內容才會還原。原本沒檔就刪除新檔，有檔則以同目錄的 `0600` 暫存檔寫回、同步後原子替換，再同步目錄並讀回。比對和替換是分開的檔案操作，請避免同時從其他入口改 PD 密碼。
- 課程 setter 結束碼 2 表示寫入前拒絕。其他失敗（含逾時與 stdout 格式錯誤）會顯示「課程狀態不確定（可能已改成新密碼）」。入口不讀課程共用帳密檔。
- 看到「PD 還原失敗」或「PD 狀態不確定」就交 t8。t8 先確認兩邊的 setter 都可用，並確認有沒有其他人正在設定或剛完成變更。排除衝突後請本人透過 MacBook 腳本重新輸入同一組密碼，再分別驗證兩站的 `podcast` 登入。若只有課程狀態不確定，也先驗證再認定兩邊已同步。

## 退回
- 程式：CD rollback 指回上一版；這是第一版，沒有上一版，要停用就刪掉 `podcast-login/current` 連結。
- 帳密：照各邊自己的退回步驟。課程：用 `site-tool.mjs credential-remove --realm podcast --user podcast` 刪掉 podcast 那一筆；PD：刪 `~/.config/jcv/portfolio-dashboard/login-podcast.json`。退回後舊帳密照常能用。
