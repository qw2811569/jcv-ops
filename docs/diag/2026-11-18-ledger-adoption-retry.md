# 帳本採用重試唯讀查核

正式機是否缺少末端 fixture，以及它是否解釋每天的採用重試失敗，尚待 Assistant 執行本票 probe；目前只有靜態推論與開發機測試，不能據此定案。本人不用操作，Assistant 挑選不影響 OPS-23 的時段代跑。

## 範圍與證據來源

沿用 JC-71 文件 `docs/specs/imap/2026-11-17-ledger-adoption-retry-diagnosis.md` 的「維運下一步」1–6。P4 原始碼固定 `3b0a86db66401162299c3823e4683941f4f2048e`；`ops24-references.json.in` 僅記 22 個參照的路徑與 SHA，包含 c／b／a／legacy judgment、approval／supersedes、review／proposal、owner-rulings、rubric、registration 與末端 fixture。adoptionKey 依原 `canonicalJson` 與 c approval 推得，用於唯讀事件比對，不產生採用。

本工作樹與 `/home/chenkuichen/app/jcv-ops` 均無 `CLAUDE.md`／`AGENTS.md`，已查明而非跳過。先讀共用 `AI_CONTEXT.md`；Assistant t1h0 回覆 2026-11-18 00:13 台北的外層 check 為 exit 0、PASS、revision 139、state SHA `bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba`。這是 Assistant 的回報，不是 worker 親跑。

codebase-memory 未有適用的 jcv-ops 索引；P4 索引停在 10/08，三個關鍵檔的 coverage freshness 為 `not_tracked`，所以直接讀來源及 Git 固定版本，未重建索引。

## 唯讀入口

`outer-probe-adoption-retry.py` 只在開發機由 Assistant 執行，寫入本工作樹 `.tmp/ops24-native/<時間>-<隨機值>/`。先驗 client／reader／參照清單 SHA 與 shared-context，再使用 OPS-11／OPS-23 相同的固定 SSH 身分、known hosts、HostKeyAlias、StrictHostKeyChecking 及 metadata 三項核對；遠端 Python 只存在記憶體，不安裝檔案。

- pending 先驗 307825 bytes／SHA 前綴 `e044b42e`；完整 SHA 只進私有原件 `stdout.txt`。不符便停止，不沿用同一筆假設。只傳 schema／頂層欄位名／保存 root／日期與兩份 bytes 的 SHA、JSON／object 一致性布林值。
- 使用 pending 保存的 root，保留原路徑及 resolvedPath，額外記 current 的目的地作比較，從不拿 current 取代保存 root。優先查末端 fixture 的存在、排程帳號核心讀權限及 SHA。
- 若末端完整，逐一比對凍結參照 SHA；若末端缺失，其餘參照只列存在與讀權限，`referenceHashesChecked=false`，不冒充完整簽核檢查。保存 root 的 bundle manifest 另記 sourceCommit 與是否列 fixture。
- 排程身分固定為 unit 的 `jcv-imap`。權限檢查以子程序降低 UID／GID／groups，再由 kernel 驗 ACL；正式 bytes 由 root 用 `O_NOATIME` 讀取。這證明檔案權限，不重建 systemd namespace，不宣稱完整執行驗收。
- 只讀非秘密 config 三個路徑與 unit Environment 的同名白名單。另只在記憶體解析 `ExecStart`，核固定命令與 wrapper SHA：原 3b0a86d wrapper 沒有傳 `--ledger-root`，使用 runtime 預設位置；OPS-11 wrapper 有傳，使用環境設定。daily 依 CLI 與 WorkingDirectory 判定。命令或 wrapper 不符時，`sameLedger=null`，不能宣稱實際讀同一帳本。列 `.writer`、目錄 owner／mode、可用 bytes／inodes；完整 Environment、ExecStart、研究內容與 exception message／stack 均不輸出。
- flat 與 `events/` 的 adoption／adoption-intent／outbox-completed 分開掃描，只回傳對應 key 的檔案 SHA、檔名 hash 相符與讀權限；`scanComplete=false` 時不能當作事件不存在。

第一輪 `4b06682` 獨立審查發現三項 major，全部接受：環境值相同不能替代實際 consumer 路徑、不同 outbox 可共用 adoptionKey、後段失敗不應丟失前段收據。修正後 intent／completed 只比指定 outboxKey，adoption 才比 adoptionKey；root／terminal／references／manifest／ledger 逐階段保存，停止時記 `stage`。新增回歸案例先跑為兩項失敗，再以相同案例修後通過；另加入舊 wrapper／新 wrapper／命令覆寫／未知的路徑案例，合計 15 項全過。原件 `.tmp/ops24/r1-before.log` 與 `r1-after.log` 都是合成測試，不是正式缺檔證明。第二輪與正式查核結果待補。

不跑 capture／daily／publisher，不 import 產品模組，不取部署／run lock，不新增、刪除或改寫正式檔案。使用 O_NOATIME，來源不支援時停止，不降級到可能改 atime 的讀法。`.writer` 存在只記錄，絕不移除。撤回本工具不需操作正式機。

## Assistant 執行與收據

Assistant 已協調 OPS-23 操作時段與自然排程，probe 另需明示 `--ops23-idle-until`。該值代表 Assistant 確認 OPS-23 在此之前不操作，必須是帶時區 ISO 時間，距執行當下 100–300 秒。工具會拒絕跨入 watchdog `:04–:06`／`:34–:36`、00:00–00:19、平日 15:00–16:44、週六 09:50–10:34，以及 18:30／20:00／22:40 前後兩分鐘的讀取；遠端最長 85 秒，前後都核對服務未執行與設定不變。它不停止任何排程，也不能自行證明其他操作員閒置，這點由 Assistant 協調。

在本票工作樹執行，三個 SHA 用交付時實際值，禁止自行忽略 drift：

```sh
python3 -B imap-ledger/outer-probe-adoption-retry.py --expected-reader-sha <已核SHA> --expected-policy-sha <已核SHA> --expected-client-sha <已核SHA> --ops23-idle-until <Assistant確認的ISO時間>
```

預期 exit 0、status=READ_ONLY、productionChanged=false；收據路徑由 CLI 回報。`stdout.txt` 是正式唯讀元資料原件，`transport.json` 綁 reader／policy／client、shared-context、stdout／stderr SHA 與 SSH exit。exit 75 表示安全時段或服務忙碌，維持 working 等下一時段；其他失敗保留原收據，不能當成功或改動正式環境。

## 驗證與未證明

本機執行 `python3 -B imap-ledger/test_adoption_probe.py`，測試全部使用明示的 `TEST-SYNTHETIC` 暫存資料，測試結果不作正式缺檔證明。專案入口為 `python3 -B scripts/check.py`；sandbox 已過語法，但 Node child 測試失敗，完整外層結果待補。

尚未證明：正式 pending 是否仍同筆、保存 root 指向、fixture 存在／SHA、每天失敗的正式原因、採用恢復、修法、下一包部署、自然日報原因碼。取得正式收據後才寫給 P4 的結論，不補登、不修復、不 ready 成為已證明。
