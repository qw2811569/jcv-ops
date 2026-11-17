# 帳本採用重試唯讀查核

正式 release 確實缺少末端 fixture，另外還缺七個採用相依原件；這支持「封包缺件使重試失敗」，但尚不能判定 fixture 是實際先觸發的那一個錯誤。本人不用操作；P4 可依下列缺件清單開修法票，本票沒有修復或重跑 writer。

## 正式查核結果與給 P4 的結論

Assistant t1h0 在 2026-11-18 台北 00:44:06、00:47:51、00:50:11 完成三次唯讀查核，均為 SSH exit 0、`READ_ONLY`、`productionChanged=false`。worker 獨立核過 transport／stdout／stderr SHA，最後一輪的 client／reader／policy 與提交來源相符；三輪 pending 完整指紋、保存 root、fixture、其餘參照、manifest 與事件清單完全一致。三輪執行均避開已協調的 OPS-23 操作與排程時段。

- pending 仍是 `307825` bytes、SHA 前綴 `e044b42e`，完整 SHA 只在私有 `stdout.txt`。schema 是 `imap.ledger-adoption-pending/v1`；頂層五欄為 `asOfDate/input/now/repositoryRoot/schema`。`asOfDate/evaluationDate/runDate` 皆為 `2026-11-17`，保存 now 為 `2026-11-17T07:10:01.491Z`。排程帳號可讀，judgment／rubric 都是有效 JSON，bytes 與 object 相符。
- judgment SHA 為 `52f78cfe2105177691e7e1c4b1fed60dd1893e2ed7bcca95fd253ca0ef6c4c9c`，rubric SHA 為 `a8dedafa389b69bcbd1ef42ac447cb53c6d47ad6c929b8d7f28a77dddd78e633`，與 JC-71 靜態來源吻合。
- 保存 root 與實際目的地都是 `/opt/jcv-imap/releases/07ae0af658019b68c1a71082d4f614be99e1356bc520128795545ace2e00d5d1`；存在、root:root／0755，排程帳號可 traversable／readable。查核當下 current 也指向同一目的地；probe 始終用保存 root。
- 保存 root 的 manifest SHA 為 `d95c8432cb0380ad955f0ae3b3753a7d94099db25cb9dda4adb1ee05821f0917`，sourceCommit 是 `3b0a86db66401162299c3823e4683941f4f2048e`，與 07ae 開發候選 manifest 相同；正式 manifest 沒列 fixture。fixture 的實際結果是 `exists=false/readable=false/ENOENT/sha256=null/hashMatch=null`。預期 SHA 是 `9bd643e023503f021b927fbdde22b43f59ca1c133c34ebb0cb401b8e5a5a2889`；缺檔不能說成 SHA 不符。

以下八個路徑在同一保存 root 都不存在；以 `IMAP/` 代表 `lecture/新手投資講座/industry-map/`，僅為表格縮短路徑。

| 缺件路徑 | 正式結果 |
| --- | --- |
| `IMAP/test/fixtures/legacy-929-assembled-input.json` | ENOENT，SHA 無法計算 |
| `IMAP/research/judgment/2026-10-08-legacy929.json` | ENOENT，SHA 無法計算 |
| `IMAP/research/approvals/2026-10-09-a.json` | ENOENT，SHA 無法計算 |
| `IMAP/research/approvals/2026-10-09-a-dates-v2.json` | ENOENT，SHA 無法計算 |
| `IMAP/research/legacy-929/pipeline/score-rubric.json` | ENOENT，SHA 無法計算 |
| `IMAP/research/proposals/2026-10-09-headlines.json` | ENOENT，SHA 無法計算 |
| `IMAP/research/reviews/2026-10-09-headlines-codex-review.md` | ENOENT，SHA 無法計算 |
| `docs/specs/imap/reviews/2026-10-09-p2-claude-review.md` | ENOENT，SHA 無法計算 |

其餘 14 個固定參照存在且排程帳號可讀，包含 c／b／a judgment、c approval、b 及其日期後版 approval、owner-rulings、negval／periodend proposal、rubric-v2 review、兩份 rubric 與 registration。因末端缺失，依本票順序沒有進一步計算它們的正式 SHA，`referenceHashesChecked=false`；不能把存在當作所有簽核與祖先驗證已通過。

第三輪證明 `/bin/bash /opt/jcv-imap/bin/run-production.sh live` 使用已核 wrapper（SHA `9e34f4cc664775f4c8c76503297322f22ecb28afdab0afc52f7cf2867512aa2d`），daily 的固定命令與 WorkingDirectory 也吻合。兩者實際設定帳本均為 `/var/lib/jcv-imap/prediction-ledger`，`sameLedger=true`。目錄為 UID/GID 998、0700，排程帳號可讀；`.writer` 不存在。00:50 查核的可用空間約 45.04 GiB，未做寫入測試。flat 與 `events/` 下 adoption／adoption-intent／outbox-completed 六個目錄均不存在，掃描完成且沒有對應事件；沒有把匯出備份當 runtime。

給 P4：07ae 正式 release 已證明缺 fixture，且採用相依清單合計八個缺件；pending 保存 root 沒失效，judgment／rubric 的指紋與日期也吻合。因此問題應以「保存 release 的採用相依不完整」承接，不能只按「漏一個 test fixture」結案。完整祖先鏈必然不能在這個 root 走完，但這次沒有執行 checkApproval／captureAdoption，也沒有取得原始 exception，所以實際最先失敗的檔案、其他簽核語意與修復後恢復採用仍未證明。缺件清單及原件收據可供 P4 開後續修法票；本票不改 P4、不補檔、不補登。

三輪內部原件位於本工作樹 `.tmp/ops24-native/`，不提交；各列目錄都有 `transport.json/stdout.txt/stderr.txt`。

| 原件目錄 | stdout SHA256 |
| --- | --- |
| `20261117T164405Z-07ba373e` | `f3767bd0ea47e794259ad5690f90a11f45bc83cd3038fc069502e495aa7a3a06` |
| `20261117T164750Z-a4449a4d` | `188684ed4e2e0ebfe24e0f08c1b6048cdb66f6084195adb579fa7e5df4f8e3d2` |
| `20261117T165010Z-014b3023` | `2d2ef9f1cbad01fa4f893ef64e29f8ee5cdf49c6ed251885b53a01b448a3eb6b` |

worker 去除完整 pending SHA 的獨立比對收據為 `.tmp/ops24/native-final-safe-readback.json`。前兩輪 publisher 命令保守回報 unknown，最後一輪補核明確 Bash 入口後才確認同一帳本，原失敗／未知收據全部保留。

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

第一輪 `4b06682` 獨立審查發現三項 major，全部接受：環境值相同不能替代實際 consumer 路徑、不同 outbox 可共用 adoptionKey、後段失敗不應丟失前段收據。修正後 intent／completed 只比指定 outboxKey，adoption 才比 adoptionKey；root／terminal／references／manifest／ledger 逐階段保存，停止時記 `stage`。新增回歸案例先跑為兩項失敗，再以相同案例修後通過；另加入舊 wrapper／新 wrapper／Bash 入口／命令覆寫／未知的路徑案例，合計 15 項全過。原件 `.tmp/ops24/r1-before.log` 與 `r1-after.log` 都是合成測試，不是正式缺檔證明。最後 fresh-eyes 結果依 Herdr 對最終提交的 reviewed 紀錄，不在受審文件預填通過。

不跑 capture／daily／publisher，不 import 產品模組，不取部署／run lock，不新增、刪除或改寫正式檔案。使用 O_NOATIME，來源不支援時停止，不降級到可能改 atime 的讀法。`.writer` 存在只記錄，絕不移除。撤回本工具不需操作正式機。

## Assistant 執行與收據

Assistant 已協調 OPS-23 操作時段與自然排程，probe 另需明示 `--ops23-idle-until`。該值代表 Assistant 確認 OPS-23 在此之前不操作，必須是帶時區 ISO 時間，距執行當下 100–300 秒。工具會拒絕跨入 watchdog `:04–:06`／`:34–:36`、00:00–00:19、平日 15:00–16:44、週六 09:50–10:34，以及 18:30／20:00／22:40 前後兩分鐘的讀取；遠端最長 85 秒，前後都核對服務未執行與設定不變。它不停止任何排程，也不能自行證明其他操作員閒置，這點由 Assistant 協調。

在本票工作樹執行，三個 SHA 用交付時實際值，禁止自行忽略 drift：

```sh
python3 -B imap-ledger/outer-probe-adoption-retry.py --expected-reader-sha <已核SHA> --expected-policy-sha <已核SHA> --expected-client-sha <已核SHA> --ops23-idle-until <Assistant確認的ISO時間>
```

預期 exit 0、status=READ_ONLY、productionChanged=false；收據路徑由 CLI 回報。`stdout.txt` 是正式唯讀元資料原件，`transport.json` 綁 reader／policy／client、shared-context、stdout／stderr SHA 與 SSH exit。exit 75 表示安全時段或服務忙碌，維持 working 等下一時段；其他失敗保留原收據，不能當成功或改動正式環境。

## 驗證與未證明

本機執行 `python3 -B imap-ledger/test_adoption_probe.py`，測試全部使用明示的 `TEST-SYNTHETIC` 暫存資料，測試結果不作正式缺檔證明。專案入口為 `python3 -B scripts/check.py`；sandbox 已過語法，但 Node child 測試失敗；外層完整重跑通過，R1 修正後亦通過，最終程式版本另保留 `.tmp/ops24/checks-final.log`。

尚未證明：原始 exception 與實際最先失敗的檔案、仍存在參照的正式 SHA／完整簽核語意、systemd namespace 下的完整執行、根因修復、採用恢復、下一包部署、自然日報原因碼。沒有執行任何 writer 或把唯讀成功當成採用成功。
