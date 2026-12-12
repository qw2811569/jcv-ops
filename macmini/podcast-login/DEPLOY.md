# podcast-login：課程地圖與持倉看板共用的 podcast 帳密

本人 12/12 要求：產業地圖（課程站）和持倉看板（PD）都用帳號 `podcast` 加本人自己設的一組密碼。
工單：`/Volumes/JCV-Projects/tools/briefs/simple-login-podcast-20261212/BRIEF.md`。

## 檔案
- `set_podcast_password.py`：放在 mac-mini 的總入口。從 stdin 讀一行密碼，依序交給課程、PD 各自的設定小程式（路徑寫在 `TARGETS`），每邊印一行結果。
  - 某邊的小程式還沒裝：印「略過」，不算失敗，等它裝好後整個重跑一次。
  - 某邊失敗：後面的不跑，免得兩邊密碼不一樣。
  - 密碼不進命令列參數、環境變數、檔案或輸出。
- `macbook-set-password.sh`：HA 在 MacBook 跑。用 macOS 隱藏輸入框請本人打兩次密碼，兩次一樣才經 ssh 的 stdin 交給總入口；HA 只看到結果行。
- `release.py`：CD 用的不可變 release 工具（同 ha-pending）。

## 上線
CD 元件 `podcast-login`，runtime 在 `/Volumes/JCV-Projects/runtime/jcv-ops/podcast-login`。`deploy/cd.json` 屬於要手動放行的路徑：合併後要更新 registry 的 contract pin，並執行 `approve-gate`。

上線後在 mac-mini 讀回（兩個指令都不讀 stdin，也不改任何帳密檔）：
```sh
/usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/podcast-login/current/set_podcast_password.py --self-test
/usr/bin/python3 -I -B /Volumes/JCV-Projects/runtime/jcv-ops/podcast-login/current/set_podcast_password.py --status
```

## 本人設密碼（HA 在 MacBook 照跑）
先在課程或 PD 那邊把各自的設定小程式裝好（`--status` 顯示「已裝」），再執行：
```sh
scp mac-mini:/Volumes/JCV-Projects/runtime/jcv-ops/podcast-login/current/macbook-set-password.sh /tmp/podcast-set.sh
sh /tmp/podcast-set.sh        # 會跳出兩次密碼框，請本人輸入
```
跑完應該看到 `課程 OK`；PD 還沒裝時會多一行「PD 略過」。PD 裝好以後再跑一次，兩邊就會換成同一組新密碼。

## 退回
- 程式：CD rollback 指回上一版；這是第一版，沒有上一版，要停用就刪掉 `podcast-login/current` 連結。
- 帳密：照各邊自己的退回步驟。課程：用 `site-tool.mjs credential-remove --realm industry-map --user podcast` 刪掉 podcast 那一筆；PD：刪 `~/.config/jcv/portfolio-dashboard/login-podcast.scrypt`。退回後舊帳密照常能用。
