# 停用中的 CI project：資料去留盤點

**已找到同份的程式、舊行情和歷史證據不用動；另有 3 組資料尚未證實有同份副本，不能直接判定兩顆磁碟都可以放棄。** Canary charter 另有 1 項磁碟歸屬待核，未計入這 3 組。本人目前不需重開 CI 或付款；先保留以下最小清單，在 **約 2026-12-10 前**決定是否另案保全。

## 本人最新裁示與結論界線

2026-11-16 01:3x，Assistant t2d 轉達本人原話：「那個ci就等我找到新的帳號前就停機啊」。因此 **CI project 維持停機直到本人找到新帳號，不建議重開、不建議付款**。本報告依此收斂為資料是否唯一、刪除損失及最小待搬清單；先前 brief 的付費快照比較不作本次建議。

本輪沒有開機、掛載磁碟、搬資料、建快照、刪資源、改帳單或 IAM，也沒有接觸正式機。磁碟沒有讀取檔案內容，故下列「唯一候選」只表示在已查來源中缺少同份副本證明，**不是已證實仍在磁碟上、也不是已證實別處完全沒有**。尚未證實唯一，不等於已證實沒有唯一資料。

若後續證實下列待核原件都已有同份，或本人決定不留它們，結論就是 **「不用動」**，繼續停機；本報告本身不是搬移、付款或刪除授權。

## 哪些不用動，哪些可能會失去

staging／CI 分別指 `jcv-staging` 150 GiB 與 `jcv-ci-1` 100 GiB boot disk。這是從歷史收據推定的內容，並非今日完整 disk inventory。

| 項目 | 在哪顆磁碟／位置 | 別處有沒有 | 丟了影響 | 建議 |
|---|---|---|---|---|
| P2 首批測試服務程式 | staging：`/opt/jcv-agent-bridge-test/releases/7a8df3cffe0f3c25` | **有同份**：開發機原始 candidate.tar.gz，完整 SHA 符合部署收據，見 A | 同版程式仍可重建；P2 已退役 | **不用動**，留既有包 |
| **U1：P2 測試 runtime**，task／lease／DB 與 guest 原始收據 | staging：`/var/lib/jcv-agent-bridge-test/` | 有本機整合及重啟收據；部署包明記 `runtimeCopied=false`，**未證同份 runtime** | 可能失去當時任務持久化、整合狀態的原件；不是仍在使用的正式 P2 資料證明 | **唯一候選**，僅有追溯價值，優先順序低於 U2 |
| P4 v3.2 既有程式與 v3.5 測試候選 | staging：`/opt/jcv-imap-staging/releases/`；10/27 收尾回到 v3.2 | **有同份**：開發機 tar 本輪 SHA 通過；GitHub Release 資產 digest 相同，見 B | 同版程式仍可取回，不代表其資料／設定也已備份 | **不用動** |
| P4 v3.5 驗收與失敗原件 | staging 歷史測試產物 | **有本機封存包**，本輪 SHA 符合收據，見 B；未證內含全部 raw/cache | 已封存的驗收證據仍在 | **不用動**，不要把證據 tar 當全資料備份 |
| P4 舊封存行情 27 份 raw | staging：`/var/lib/jcv-imap-staging/raw/` 歷史基線 | **有同份**：本機 cache.tar 的 27 檔／5,114,391 bytes、完整清單及解壓內容 digest 均符合歷史收據，見 C | 這一批舊行情不會因 disk 刪除而唯一失去 | **不用動**，不重搬這 27 份 |
| **U2：P4 其餘重播資料及非秘密回復設定**，索引、運算、發布版本、state、後續 raw/cache | staging：`/var/lib/jcv-imap-staging/`、`/srv/jcv-imap-staging/site/`、ops／nginx／systemd 設定 | **部分有**：同個 cache 包只有 139 份索引，歷史收據有 328 份，另外 189 份未證同份；10/27 收據記 1,160 檔 raw/cache 保全，未作完整副本比對。舊 helper 有本機同 SHA，nginx 設定 hash 則不同 | 可能失去精確歷史重播、發布版本關係與復原設定；有 source 不一定重現同一輸出 | **唯一候選，最優先核對**；只留缺副本的資料及關係，不整包搬 cache |
| P3 手機測試沙盒／獨立路由／登入設定 | staging；現行 guest 路徑與清單未取得 | 有 10/17 cred-sync 交接；交接指向的原收據目前未在該路徑找到。P3 repo 仍有主程式，**未證完整沙盒副本** | 舊手機測試入口可能失去；不能推論別的 project 上的正式節目或 writer 資料會失去 | 列未證實，不列為已知重要唯一資料；不搬帳密／cookie／session |
| wake／guest／register／git-cache 控制來源 | host 在**開發機**，guest 部署在 CI | **有本機來源**：17 份均存在，13 份等於 repo 現版 SHA，4 份是不同版本，見 D | 原始碼仍在，但不能拿候選新版冒稱已安裝版 | **不用動**，留原件及版本對照 |
| P2／P3／P4 runner／network／control unit 與 bundle | CI：`/opt/jcv-pN-ci/`、`/etc/systemd/system/` | **有歷史同份**：開發機 10/24 的 21 份 bundle 全符合當時 metadata 收據；未讀今日有效設定 | 可還原該代來源，後續客製仍未知 | 這 21 份**不用動**；本 repo 舊 audit 說未取得 unit，已由本輪找到歷史原件補足 |
| **U3：P1 runner 與後續 guest 客製非秘密設定**，root unit／drop-in／隔離與 cleanup 設定及重要收據 | CI：`/etc/systemd/system/jcv-ci-runner.service`、其 `.d/`、`/opt/jcv-ci/`、`/var/lib/jcv-ci/` 中的選取檔案 | 有控制來源及舊 P1 證據 Release；**未證目前同份 unit／有效設定完整副本** | 若未來換帳號恢復 P1 CI，可能需重建隔離與清理契約；不能拿 P4 unit 代用 | **唯一候選**；僅核對非秘密設定／版本／owner/mode，執行器與工作 cache 不搬 |
| Canary charter／protected PID 清單 | **實體 host／磁碟歸屬未證實**；變數路徑為 `/etc/jcv-runner-cleanup/charters/campaign-dc8e2238eb3700fe4b39802d23a917fa.json` | workflow 只有消費邏輯，未找到已驗同份 charter。該 workflow 指定 `[self-hosted, jcv-dev]`，**label 不能證明它在 CI 或正式機**；PID 值收集時遮蔽 | 若確在本案磁碟且無副本，可能失去舊取消清理演練的授權／身分綁定原件 | **先核歸屬，暫不列 CI 唯一資料或搬移項目**；不為查它碰正式機，不拿另一份 ci-month-cap charter 代替 |
| git object cache、runner binaries、依賴、瀏覽器、scratch | CI／staging | 已提交來源及依賴可重取；未證今日是否另有未 push 工作 | 通常是重新下載時間；未知未提交工作不被此推論排除 | 可重建部分**不用動**；不把未知工作說成不存在 |
| 固定 IP、SA、自訂 role | **project 控制面，不在 disk 裡存資料** | 本輪已留 address／SA／role／project policy 清單 | 失去 IP 是舊網址失效，不是檔案損失；SA／IAM／metadata 也不會靠搬 disk 檔案完整保留 | **不搬 IP 或 key，不改 IAM**；留非秘密識別收據即可 |

## 要留時的最小待核／搬移清單

現在只有清單，**沒有執行搬移，也不要求先重開 CI**。日後若另案獲准，先核來源確實屬本案磁碟、檔案存在、用途、大小與 SHA；已有同份的排除，只保留剩餘的重要原件。取得檔案的方法及任何磁碟掛載等資源變更，仍需屆時依範圍另行決定，不能直接執行本報告。

| 優先 | 只核對／保留什麼 | 明確不包含 | 刪除後的損失 |
|---|---|---|---|
| 1：U2 | P4 尚缺副本的 indices／state／manifest、必要計算原件；site 的 release manifests、current／previous 關係與必要發布 payload；後續 raw/cache 只留未重複且有來源鏈者；非秘密 helper／unit／nginx 設定及 owner/mode 清單 | 已比對的 27 份 raw、已有 tar 的 code、可重建 browser／套件、帳密檔與 TLS private key | 精確歷史重播／發布／還原關係可能不能重建 |
| 2：U3 | P1 root unit 及 drop-in、必要隔離／cleanup 非秘密設定；guest 實際來源相對本機原件的差異、重要 native receipts、版本與 owner/mode 清單 | runner binaries、git mirror、scratch、registration token、control key、OAuth／service-account key | 新帳號恢復 CI 時可能需重新設計或驗證原隔離契約 |
| 3：U1 | 若本人仍要追溯退役 P2，只留測試 task／lease／DB 的一致資料組及必要原始收據；先排除秘密與重複收據 | 整份 P2 repo、既有 candidate.tar.gz、帳密／原始認證 queue | 失去已退役測試服務當時的持久化狀態原件 |

開發機 `/mnt/data` 本輪可用 **46,813,208,576 bytes（43.6 GiB）**；需保留安全餘裕，待搬檔案的實際大小**尚未量到**，所以不能承諾裝得下，也不建議為此先擴容。這是小範圍檔案保留清單，不是搬兩顆共 250 GiB 的 disk image。Canary 須先證明歸屬，P3 舊入口若有本人另指定的重要內容，也須先列清單才算，均不默默擴大搬移範圍。

## 截止日與「約 30 天後刪除」的意思

**工作期限先抓約 2026-12-10 前**，是依最新裁示給本人決定及留出執行餘裕，**不是 Google 保證資源存活到那天**。CI 繼續停止；找到新帳號也不等於自動授權搬移或重開。如果未保全而 disk 被刪，會失去的就是表內尚未有同份證據的原件；已比對的本機／GitHub 副本仍在。

| 來源 | 本輪原生最後停機時間，台北 | 原 brief「停機＋30 天」推估 |
|---|---|---|
| staging | 2026-11-12 19:13:47 | 2026-12-12 19:13:47 |
| CI | 2026-11-15 06:20:44 | 2026-12-15 06:20:44 |

上述加 30 天只是**本人裁示的風險推估**。Moli 於 **2026-11-16** 讀取 Google 官方文件後，確認以下區別：

- [停止 VM](https://cloud.google.com/compute/docs/instances/stop-start-instance)：停止會保留磁碟／設定，剩餘 disk／external IP 仍可能計費；沒有查到 VM 一停止就一律 30 天刪碟的承諾。
- [Free Trial 結束](https://cloud.google.com/free/docs/free-cloud-features#free-trial-ends)：未升級 trial 額度用完或到期後資源停止／標記刪除，30 天恢復期從 **trial 結束**起算，恢復也非保證；不是從手動停機日起算。
- [關帳](https://cloud.google.com/billing/docs/how-to/close-or-reopen-billing-account)、[停用 billing](https://cloud.google.com/billing/docs/how-to/modify-project#disable_billing_for_a_project)、[付款／暫停問題](https://cloud.google.com/billing/docs/how-to/resolve-issues)：可能停止或刪除資源，先前及停止生效前使用費仍可能入帳；未取得欠費後 disk／IP 各自的固定刪除時程。本案不建議付款或改帳單。

本輪 project 仍是 `billingEnabled=true`，連結 `01C88D-763F59-546A80`；**沒有帳戶型別、抵免餘額／到期、實際 suspension 或刪除通知證據**。因此不能斷言已進入 30 天倒數，也不能說停機或不付款後所有成本立即為零。

## 同份判定的證據

**A — P2 原包。** `jcv-agent-bridge/migration/vm-operations-20261008-receipt.json` 記測試 release；其 `.tmp/test-vm-20261008/bundle-receipt.json` 對應開發機原包。原包本輪 13,699,996 bytes、SHA256 `7a8df3cffe0f3c2580d604007024cb965a31a1bc9ffd8b6e188b53a289c5f3ad`，符合收據 `archiveSha256`。bundle manifest 為 `e818bb5739c4af4526f62b4074a5fc6daa925a95ec20cbb153216bc1d4ae57a8`；manifest 和 tar 是不同資料，不互相比作同一 SHA。

**B — P4 程式與驗收原件。** 開發機 `~/.local/share/jcv-imap-page-v32-candidate-resume2-20261010/code.tar` 本輪 SHA256 `fee08f273dc6f747af8d958e34482b6d32822f777639128c491575dfbf6de965`，19,763,200 bytes；GitHub [v3.2 Release](https://github.com/qw2811569/jcv-courses/releases/tag/imap-artifacts-20261015) 資產 digest 相同。v3.5 候選 `~/.local/share/jcv-imap-v35-candidate-r1-20261027/code.tar` 為 21,278,720 bytes、SHA256 `f87b42c5114e9f991b6bd64d077c82c902f4d10591987f8d1bb6885de37d9672`，[r030 Release](https://github.com/qw2811569/jcv-courses/releases/tag/imap-artifacts-20261028-r030) 資產 digest 相同。`~/.local/share/jcv-imap-v35-r1-continuation-20261027/evidence.tar.gz` 本輪 SHA256 `d598f1b00d1aee992a6898f46d8b9a2ee714861161b5fec0bdb115464c14c4b4`，231,946,197 bytes，符合 10/27 收尾報告。**本輪 remote 證明限 API digest，未重新下載 GitHub 附件驗 bytes**。

**C — P4 raw／索引與設定的正負證據。** `~/.local/share/jcv-imap-staging-setup-20261010/cache.tar` 本輪 SHA256 `0e9f9dbe30855767abd204fec0f124303b4862f59bbfbf42d2088cf89270f252`。以歷史 `evidence/staging-recovery-o1-20261013/remote-snapshot.py` 的算法重算：27 份 raw 的 inventory SHA256 `c9feaad440e4656003770134cc123a2902ab8122418b3d1cea2e0064201a9074`、解壓內容 digest 清單 SHA256 `420d85fcc17d75bcc8246fbcb278e522aed8c7883291f3415b95a88f2cc2f68e`，均符合該目錄 `before.json`。索引數量／SHA 不相同。開發機同套 ops 的 `staging-admin.py` SHA `9b8e4e246d7a58891d04a8ed81aa991c90edc8b664f10153fd8753e6d6264b58` 符合 10/27 收據舊 helper；nginx source 與歷史 effective config 的 SHA 不同，所以不能把整套設定都算同份。後續來源 P1 `.tmp/p4-v35-staging-finalize-20261027/2026-10-27-v35-candidate-r1.md` 記 raw/cache 1,160 檔、current 回 v3.2、原 full `20261009-1808-68032391`／early `20261008-1520-123da95d`；不是今日 disk readback。

**D — CI 原始碼／units。** `docs/source-files.tsv` 指向的 17 份開發機原件均在；`guest-control.py`、`p4-guest.py`、`per-repo-20261017-g1/p2-wake.py`、`wake.py` 與 repo 現版不同，不能混版。P1 `.tmp/ci-p2-startup-20261024/{p2,p3,p4}-bundle/` 的 21 份全符合 `bundle-live-source-match.json`。P2／P3／P4 runner unit SHA 依序為 `d0cf488ad4fe630e90e0b9cfb5d3a78e0af73a5a5ca16b4fe112440ad758c8dd`、`f604009b2473c477d8725f285dd3f05f40b163128b887577347f00c74d24a47e`、`011f91685db3bdfe6f62795ddeece73b6c1a771a511afa49207d537e3b4bd10a`。本 repo [ci-control-audit](../ci-control-audit.md)、[P3/P4 前置盤點](../p3-p4-public-prereqs.md) 提供來源及 lane 界線，不能據此斷言所有 guest 設定已備份。

**GitHub 備份範圍。** 本輪成功分頁讀五庫 Release／Actions artifact 索引。P1 [r3 封存](https://github.com/qw2811569/portfolio-dashboard/releases/tag/evidence-archive-20261022-r3) 的 `p1-df55c6cc16.tar.zst.part-0001`（1,907 bytes）digest `f393e87e3aec87930920fd0a13f264d10a8b9faca831ac1138e9d216afcfabd8`、`p1-d497c0c80b.tar.zst.part-0001`（35,981 bytes）digest `70ec9272eebd8a24fd1ac9ea1b63a0358705fafe102ef70202452527c7ef2831`，均符合本機 `.archived.txt` 指標；小型歷史證據包不是整顆 disk image，原封存還有排除／隔離項目。P1 有 161 份未 expired 的 artifact，最早到期 2026-11-18 02:14:39 台北，早於本案期限；不當長期備份。其餘 P2／P3／P4／ops artifacts 均為 0；Release 資產分別為 2／127／21／0，有名稱不代表已驗包含 staging 全部內容。

## 原生查詢收據及未證實

- 2026-11-16 01:05 台北：兩 VM 均 TERMINATED、未附 SA；兩顆 zonal pd-balanced 磁碟 READY 且附掛。兩台 `autoDelete=true`，所以**日後不能未核對就只刪 instance**。staging 固定 IP `35.206.209.228` 仍 `IN_USE`，CI 已無 external IP；address 本身不儲存業務檔案。
- snapshots、私人 images、forwarding rules、backend services、routers、VPN tunnels、reservations、commitments、resource policies、Storage buckets 的指定 native list 均成功空清單；不是全 project 已完整枚舉。global Logging `_Default`／`_Required` buckets 存在；有 1 個啟用的 Compute default SA 及 `jcvCiInstanceWake` 自訂 role。
- Cloud Asset 總表與以 Asset 查 BigQuery 均因 API 未啟用失敗；**沒有啟用 API**。BigQuery API 本身有啟用，但 dataset／reservation 及其他服務資料仍未知，不能說都沒有資料或費用。完整 25 個 enabled APIs、錯誤及原件均保留。
- 外層共用環境 check PASS：revision 136、state SHA256 `28704946120cef55250b49e6f0af47a219a2ef69b6b8ae01691b5a44bb43f7b5`；共用頁舊 CI RUNNING 不作現在狀態。查詢均指定 `--account=joyce.lee@cctech-support.com --project=jcv-code-dev-20261005`。
- `scripts/collect-ci-retention.py` 由 Assistant 代跑 49 條指令，47 成功、2 失敗。原件 `.tmp/ops16-external-20261115/manifest.json` SHA256 `582e6a0abe98536490979fdf8f13af9f7552609e5cdcc4a6c3bc3264ab554f45`；本輪 49 份 stdout 全部 hash 相符。Moli 6 次三引擎搜尋、9 次官方頁抓取，讀取日均 11/16；官方頁抓取皆成功。
- 本機比對原件 `.tmp/ops16-local-{source,unit,cache}-comparison.json`。專案檢查由 Assistant 在沙箱外執行 `python3 -B scripts/check.py` exit 0，原件 `.tmp/ops16-checks-external.log` 尾行 `jcv-ops checks PASS`；尾端 13 tests 是單一 autosync suite，不是全專案總數。先前沙箱內只過 Syntax 後失敗的負收據仍保留。

**未證實清單（同步列入 proof）：**

- 今日 disk 完整檔案內容、U1–U3 是否仍存在／真正唯一、未 push 工作、可搬資料量；canary 的實體 host／磁碟歸屬；P3 沙盒全量內容。
- 所有 GitHub 附件 bytes、完整 Git／runtime 歷史及 artifact 到期後可用性；當前 effective guest 設定、SA key、自訂 role permissions與所有層級 IAM。
- 帳戶型別、抵免餘額／到期、實際 billing suspension、disk／IP 確切刪除或停止計費日；12/10 是工作期限，並非官方保證。
- Cloud Asset／BigQuery／其他 API 的完整資料及用量、非 global log buckets；本報告不據此宣稱 project 沒有其他資料或費用。
- 任何搬移、開機、掛載、快照、付款、跨帳號保存、還原或刪除；**本案只交判斷材料，CI 繼續停機**。

## 建議

**維持停機、不付款，已找到同份的項目不用動。** 約 **12/10 前**只決定是否要保留 U2 的精確重播關係、U3 的 CI 客製設定，以及仍有價值的 U1 退役測試狀態；未核對前不安排搬移。若這三組最後都有同份，或本人均決定放棄，就直接「不用動」。不為尚未證實的缺口建議先重開、擴容或付費保留。
