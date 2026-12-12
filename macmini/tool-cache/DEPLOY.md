# mac-mini 工具快取導向 SSD 部署手冊（交 HA）

由 HA（t8）在 mac-mini 以一般帳號執行。

## 一、生效範圍

安裝後新開的 zsh 會從 `~/.zshenv` 載入設定，包括一般終端、Claude Code、Codex、Herdr 施工終端和 SSH 登入。既有程序保留原環境，launchd 正式排程也不會讀取 `~/.zshenv`。JO-12 繼續管理 `TMPDIR`。

zsh 會比對 `/Volumes/JCV-Projects` 和 `/Volumes` 的裝置號。SSD 未掛載時會沿用工具原有的快取位置，並且不會建立掛載點。快取根目錄需為本人擁有、權限 `0700` 的一般目錄。已有設定的變數（含空字串）會保留。Playwright 瀏覽器仍使用 `/Volumes/JCV-Projects/cache/ms-playwright`。

Codex 的 `workspace-write` 沙箱本來就無法寫入 `~/.npm`。移到 SSD 之後，快取目錄仍在沙箱可寫範圍之外。

## 二、前置檢查（唯讀）

假設 `/Volumes/JCV-Projects/app/jcv-ops` 已更新至核准的版本。

```sh
OPS_REPO="/Volumes/JCV-Projects/app/jcv-ops"
TOOL_CACHE="$OPS_REPO/macmini/tool-cache"
/bin/zsh -n "$TOOL_CACHE/tool-cache.zsh"
/bin/bash -n "$TOOL_CACHE/install.sh"
/usr/bin/python3 -B "$TOOL_CACHE/test_tool_cache.py" -v
/bin/bash "$TOOL_CACHE/install.sh" --check
```

初次安裝預期看到 `STATUS=NOT_INSTALLED`（結束碼 `2`）和 `ssd_mount=mounted`。確認 `ms-playwright_link=match`，並從 `lima_link`、`legacy` 查看原快取位置和大小。`--check` 會用新開的 `zsh -c` 讀回每個變數，這個診斷 shell 的 JO-15 片段只讀取現有目錄。使用者自訂的 `~/.zshenv` 也會執行。

## 三、安裝

1. 停止 Lima 相關工作和程序，再執行安裝。

   ```sh
   /bin/bash "$TOOL_CACHE/install.sh" --apply
   ```

   安裝程式會在修改前備份既有 `~/.zshenv` 到 `~/.local/share/jcv-tool-cache/backups/`，將片段複製為一般檔案，並把標記區段放在 JO-12 區段後方。沒有 JO-12 區段時會放在檔尾。

2. 如果 `~/Library/Caches/lima` 原本是目錄，安裝程式會在同一層改名為 `lima.pre-jo15-<時間>`，印出路徑與大小，再將原路徑連到 SSD 上的空目錄。原資料會留在內碟，供 JO-15b 白名單或 t8 另行處理。若顯示 `lima_link=skipped`，先看輸出的原因。Lima 程序結束後可重跑同一指令。指向其他位置的既有連結保留原狀。

## 四、讀回驗證

先讓一般新開的 zsh 建立各工具需要的目錄，再執行唯讀檢查。

```sh
/bin/zsh -c 'print -r -- "$XDG_CACHE_HOME" "$npm_config_cache" "$PLAYWRIGHT_BROWSERS_PATH"'
/bin/bash "$TOOL_CACHE/install.sh" --check
```

環境變數會列出實際值及 `ssd=yes` 或 `ssd=no`。軟連結也會分別回報。完成時應看到 `STATUS=INSTALLED`（`0`）。`STATUS=PARTIAL`（`1`）表示安裝只完成一部分或有異常，像是 SSD 未掛載、Lima 尚未遷移或使用者指定了 SSD 以外的快取目錄。

## 五、退回

```sh
/bin/bash "$TOOL_CACHE/install.sh" --remove
```

`--remove` 會備份 `~/.zshenv`，移除 JO-15 標記和已複製的片段。Lima 連結及資料會保留，指令會列出對應的手動還原命令。

需要還原 Lima 時，先停止相關程序。把下列 `BACKUP` 改成 `--apply` 列出的實際路徑。如果列出多份，先確認要還原哪一份。

```sh
LIMA="$HOME/Library/Caches/lima"
BACKUP="$HOME/Library/Caches/lima.pre-jo15-<時間>"
if [ -L "$LIMA" ] && [ "$(readlink "$LIMA")" = /Volumes/JCV-Projects/cache/tool/lima ] &&
   [ -d "$BACKUP" ] && [ ! -L "$BACKUP" ]; then
  unlink "$LIMA" && mv "$BACKUP" "$LIMA"
fi
```

## 六、新工具裝之前先看它的快取放哪

先查工具文件的快取目錄及環境變數，並用工具本身的查詢命令在新 zsh 驗證，例如 `npm config get cache`、`python3 -m pip cache dir`、`go env GOCACHE`。也可用 `du -sh` 比對舊位置和 SSD 的大小。需要新增環境變數時，在 `tool-cache.zsh` 的 `targets` 加入變數及子目錄，並更新 `install.sh` 的 `VARIABLES` 與 `test_tool_cache.py` 的 `TARGETS`，讓安裝檢查和測試一起驗證。存放程式、憑證或 token 的家目錄應留在原處。
