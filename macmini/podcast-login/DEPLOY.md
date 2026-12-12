# podcast-login：課程地圖與持倉看板共用的 podcast 帳密

本人 12/12 要求：產業地圖（課程站）和持倉看板（PD）都用帳號 `podcast` 加本人自己設的一組密碼。
工單：`/Volumes/JCV-Projects/tools/briefs/simple-login-podcast-20261212/BRIEF.md`。

## 檔案
- `set_podcast_password.py`：放在 mac-mini 的總入口。從 stdin 讀一行密碼，依序交給課程、PD 各自的設定小程式（路徑寫在 `TARGETS`），每邊印一行結果。
  - 課程那邊一定要裝好；PD 的小程式還沒裝時印「略過」，不算失敗，等它裝好後整個重跑一次。
  - 某邊失敗：後面的不跑，免得兩邊密碼不一樣。
  - 密碼不進命令列參數、環境變數、檔案或輸出。
- `macbook-set-password.sh`：HA 在 MacBook 跑。用 macOS 隱藏輸入框請本人打兩次密碼，兩次一樣才經 ssh 的 stdin 交給總入口；HA 只看到結果行。
- `release.py`：CD 用的不可變 release 工具（同 ha-pending）。

## 上線
CD 元件 `podcast-login`，runtime 在 `/Volumes/JCV-Projects/runtime/jcv-ops/podcast-login`。第一次上線前要先建好這個資料夾：`mkdir -m 755 /Volumes/JCV-Projects/runtime/jcv-ops/podcast-login`，由 cd-puller 的執行帳號（本帳號）建。`deploy/cd.json` 屬於要手動放行的路徑：合併後要更新 registry 的 contract pin，並執行 `approve-gate`。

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
跑完應該看到 `課程 OK`；PD 還沒裝時會多一行「PD 略過」。PD 裝好以後再跑一次，兩邊就會換成同一組新密碼。

## 總入口的安全檢查
- 設定程式要用真實路徑（跟過 `current` 連結）檢查：檔案本身、它上面的每一層資料夾，都只能由本帳號或 root 擁有，而且群組和其他人都不能寫（root 擁有、有 sticky bit 的 /tmp 例外）。通過檢查後，執行的就是剛剛檢查的那個真實檔案。課程 release 目前整包都是群組可寫，安裝新 release 時要先 `chmod -R go-w`，不然總入口會拒絕。
- 開始寫入之前，兩邊都先檢查一遍；只要有一邊是壞的（不是單純還沒裝），全部都不改。
- 同時只能跑一次：鎖在 `~/.local/state/jcv-podcast-login.lock`。
- 設定程式的 stdout 和 stderr 一律不轉印，只回報結束碼。
- 設定程式本身不可以是連結，只有上層的 `current` 可以；macOS 上檔案和每層資料夾都不可以有允許寫入的 ACL。
- 還沒解決的情況：課程寫入成功、PD 寫入時才失敗或逾時，兩邊密碼會暫時不同。兩邊的設定程式都不支援復原，所以結果會多一行「注意：課程 已經是新密碼…」，照著用同一個密碼再跑一次就會補齊；這段時間講者／主持台等其他帳號照常能用；已改好的那一邊，podcast 只認新密碼。
- CD 的 healthcheck 只跑 `--self-test`（用替身），不碰真的帳密檔。原因：總入口要比課程新版早上線，課程裝好之前用 `--status` 當 healthcheck，必定失敗。`--status` 只讀不寫；課程那邊不能用時結束碼是 1，PD 單純還沒裝不算。課程裝好後由 t8 跑 `--status`，結束碼 0 才算驗收。
- 只有路徑上名為 `current` 的那一層可以是連結，而且必須指進同一層的 `releases/`。
- 設定程式執行時會繼承鎖，所以即使總入口中途被砍，下一次也要等設定程式結束才能開始。
- preflight、prepare、activate 都會拒絕 runtime、`releases/` 或它們上面任何一層被其他人可寫（含 ACL）。
- 寫入任何一邊之前，兩邊的設定程式都會先讀出來編譯一次；`current` 指向不存在的版本算壞掉，不算還沒裝。
- 設定程式逾時會連同它啟動的子程序一起停掉（整個程序群組）。
- 課程 release 的權限：t10 已把課程安裝那一行改成 umask 022，並設定 `tar.umask=0022`，所以新版一裝好就不會群組可寫。裝完由 t8 跑 `--status`，結束碼要是 0。

## 退回
- 程式：CD rollback 指回上一版；這是第一版，沒有上一版，要停用就刪掉 `podcast-login/current` 連結。
- 帳密：照各邊自己的退回步驟。課程：用 `site-tool.mjs credential-remove --realm podcast --user podcast` 刪掉 podcast 那一筆；PD：刪 `~/.config/jcv/portfolio-dashboard/login-podcast.scrypt`。退回後舊帳密照常能用。

## 審查留下的後續（Codex 第 5 輪，沒在這張 PR 修）
- **兩邊分階段提交或補償回復**：課程寫成功、PD 一直失敗時，兩邊的 podcast 密碼會不同。要根治，兩邊的設定程式都得支援「先準備、再一起生效」或「失敗時回復」，這要改課程和 PD 的程式，不在這張 PR 範圍。現況：結果行會明寫哪一邊已經是新密碼；PD 目前還沒裝，今晚不會發生。等 PD-31 裝上、要接 PD 時，再開單處理。
- **CD 在雜湊驗證前就執行候選 release 裡的 `release.py`**：prod-watch、ha-pending 也是同樣做法，屬於 cd-puller 整體的設計。候選 release 是 prepare 從同一個、CI 綠過的 commit 產生的。要改就三個元件一起改，另開單。
