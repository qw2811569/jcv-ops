# P3／P4 改公開前的安全前置與切換操作卡

**依本人最新裁定，P3／P4 都先不公開，維持私有 hosted；CI 專用機 lane 停用中，要恢復需另案。OPS-9 已依此說法更新共用頁並正式同步。**
**本人現在不用操作 VM 或設定；兩庫維持私有，以下公開操作卡只保留歷史方案，若重啟須另案。**

共用環境先依「4.同意」更新至 revision 133，再依最新「都先不公開」裁示重跑兩步至 revision 135；兩處原文及逐步 autosync 收據見 [OPS-9 結果](p3-p4-ci-context-refresh.md)。以下保留 OPS-8 當時的操作與驗收界線；其中先前的公開選擇已由最新私有裁示取代。

查核日期：2026-11-14（Asia/Taipei）；OPS-8。P1 不在公開或變更範圍。本張已安裝 P3／P4 拒絕入口；下文所有 GitHub 設定、清理、可見度及回退指令均是**未執行的操作卡**。本報告／PR 合併不等於公開核准。

## 已完成的 VM 邊界

lane 是某個 repo 專用的 CI 派工路徑；host 指開發機控制端，guest 指 CI VM 裡的程式。本次關閉的是開發 VM 上的控制器入口，而不是只改公開庫裡可被 PR 修改的 workflow。

- `ci-control/per-repo-20261017-g1/{p3,p4}-wake.py`：`matches()` 永遠 false；`demand()`、`guarded_demand()` 永遠回空，不查 GitHub。即使直接傳入 jobs，`admit()` 也不取得 registration token（短效 runner 登記憑證）、不呼叫 serial、不登記。
- 舊 `ci-control/p4-wake.py` 同樣固定拒絕，保留舊 P1 優先介面的 false／true 回傳語意；`serial()` 直接拋出 `VM lane disabled`。
- 三個 P3／P4 `*-register.sh` 是開發端的 guest 指紋錨點（供控制器比對的檔案）及未來部署範本；直接執行這些 host 副本會在讀 stdin／執行 `config.sh` 前回傳 2。**它們不是 CI guest 正在執行的 wrapper**。guest 的 `/opt/jcv-p3-ci/p3-register.sh`、`/opt/jcv-p4-ci/p4-register.sh` 未部署，仍可能在收到有效 token 後登記；現役阻擋來自 host wake 入口不 mint／不傳送 token 與 GitHub 登記已清空。若只還原舊 wake 檔而保留新的 host wrapper，舊控制器的 guest 指紋核對也會不符而拒絕。repo 版與開發端六檔相同。
- 主 `wake.py` 仍載入這些模組，但 P3／P4 不會增加需求；變數遺失、false、舊分支、手動指定 self-hosted、偽造事件／actor／ref 均無法重新開啟。結果是工作可能排隊失敗，**不自動回 VM**。
- P1 的 repo 來源與現役 `wake.py`、`guest-control.py`、`register-runner.sh` 均未修改；P2 也未改。現役主 `wake.py` SHA-256 仍為 `a5e62e2f7510408a210fdd94b6628bab442dd3e658c85da0cf935cf4e747e3c6`。沒有順便安裝 OPS-1 的 P1 demand／cleanup 差異。

2026-11-14 02:18:32 +08:00，在既有 `wake.lock` 排他鎖內完成備份及六檔原子替換；沒有改 timer、service、VM 或正式機。既有已載入程式先完成，鎖釋放後下一輪載入停用版。備份只含這六個非秘密程式及指紋，不含 key、state、token：

```text
~/.local/share/jcv-ci-control/backups/ops8-public-lanes-20261114/
```

**Runner 最終讀回：2026-11-14 02:27:31 +08:00，P3＝0、P4＝0。** P3 開始就是 0；P4 runner `jcv-ci-1-p4`／ID `216` 在等待期間完成工作並由 ephemeral 機制自行註銷。這次沒有剩餘登記可刪，所以實際 DELETE 請求為 **0**，沒有捏造 API 刪除成功收據；舊 runner 的前後清單已保留。處理範圍只針對 `qw2811569/jcv-podcast`、`qw2811569/jcv-courses`，不刪 VM 或其他 repo 的 runner。已在執行中的工作先自然完成；不取消、不強制停止。逐次原生 GitHub API 收據見 Proof 的 `runner-removal.json`。複審後僅補清三個 host wrapper 的註解，於同一鎖內更新 host 副本；`installation.json` 的 `commentClarificationAt` 與最終指紋另有記錄，原始備份保持不變。

此邊界針對本次核對的控制器與登記入口；不保證未來管理者手動換回舊檔、另寫控制器或手動登記仍安全。公開期間不得恢復舊入口；空 runner 清單本身不能代替入口拒絕測試。CI guest 裡既有程式未重新部署，正式機未連線；藉由不再 mint／傳送 token，加上 GitHub 登記清空，撤去它們接 P3／P4 工作的路徑。

## 測試與現役證據的界線

```sh
python3 -B scripts/check.py
python3 -B ci-control/test_public_lanes.py
CI_CONTROL_TEST_ROOT=/home/chenkuichen/.local/share/jcv-ci-control \
  python3 -B ci-control/test_public_lanes.py
```

同一套拒絕測試在修改前來源失敗、修改後來源及安裝來源通過：涵蓋三個入口、五種事件與五種未完成 run 狀態、fork／actor／ref 偽造、直接 admission／serial、host wrapper 副本；後者不證明 guest wrapper 已部署。整合案例以真 `wake.py::main()` 搭配隔離替身證明：只有 P3／P4 需求時，停止／運行中的 VM 都不會收到 start 或 registration；有 P1 需求時仍 start／register。原 P1／P2 discovery 與 guest cleanup 測試繼續跑。

這些是控制邏輯的離線測試，不是對真 VM 送惡意工作。本張沒有啟停 VM、建立 fork PR、觸發產品 hosted run 或讀 registration token。現役安裝指紋、timer 自然週期的摘要、GitHub runner 讀回是另外的 native 證據，不能與 fixture 混稱。開工與安裝後共用環境 `check` 都 PASS、revision 131；**OPS-8 結案時，`refresh-ci` 與 `refresh-layout` 兩步均待另行授權；後續已由 OPS-9 完成**，因為兩步都會經既有 autosync 寫到正式機，OPS-8 本張禁止碰正式機。`refresh-ci` 只更新 `dedicatedCi`／`CI_ACCEPTANCE.md`；`AI_CONTEXT.md` 的 CI 列優先使用 `state.contextLayout.vmSummaries.ci`，必須接著用 `refresh-layout` 更新，不能只看 revision 增加就放行。

另案執行順序如下（OPS-8 本張未執行；OPS-9 已依當時 native 狀態產生新收據，循此順序完成）：

1. 先產生新的 CI native receipt，用 `shared-context.py refresh-ci --receipt <新的絕對路徑>` 更新 `dedicatedCi.vm.purpose` 與 `CI_ACCEPTANCE.md` 的目前 lane 配置。依本人最新裁示，記入「P3／P4 改用 GitHub hosted（私有 repo）；CI 專用機 lane 停用中，要恢復需另案」。歷史收據可保留，但不能再列為現役。
2. 以第一步完成後的最新 revision／state SHA 當 baseline，產生 `scope=SHARED_CONTEXT_LAYOUT_NATIVE` 的 layout receipt，將第一步的新 CI 收據及其 SHA 放入 `migratedCiReceipt`，只更新 `vmSummaries.ci`，不再改 CI 事實；再執行 `shared-context.py refresh-layout --receipt <新的絕對路徑>`。
3. 兩步都要完成既有 `check`／autosync 回讀；**另外直接讀 `AI_CONTEXT.md` 的 CI 列與 `CI_ACCEPTANCE.md` 的目前配置，確認兩處都不再把 P3／P4 當成在用的專用機 lane，且都明寫「GitHub hosted（私有 repo）」及「停用中，要恢復需另案」**。只有新 revision／SHA 或 check PASS 不算此 gate 通過。

`docs/source-files.tsv` 保留原始收錄基線，六檔未重寫基線 SHA，所以 `drift-check.py` 會顯示「兩邊都改」。這是已知狀態；repo／現役是否相同應對照本次 `installation.json` 與 `native-final-readback.json`，不是兩側衝突。

## 非程式內容盤點

以下為這次 authenticated `gh api` 全部分頁的存量快照，非「已判定沒有秘密」。API 回應在記憶體做白名單投影：不保存 deploy key 公鑰、webhook config、secret／一般 variable 值、討論原文或 log 簽名網址。只有明確指定的非秘密 `CI_HOSTED_AVAILABLE` 布林被核對。完整 ID、URL、附件大小、到期時間與討論 body 指紋保留於 Proof；清點期間新工作仍可能加入，切換前須重跑差異盤點。

| 盤點項目 | P3 | P4 |
| --- | --- | --- |
| 可見度／預設分支 | private／`migration/podcast-standalone-20261007` | private／`migration/standalone-20261007` |
| 盤點起迄（UTC） | 2026-11-13T18:19:37.297575+00:00 ～ 2026-11-13T18:23:53.887520+00:00（台北加 8 小時） | 2026-11-13T18:23:54.455507+00:00 ～ 2026-11-13T18:25:52.544266+00:00（台北加 8 小時） |
| Actions run／GET 200 log archive | 402／402；其餘 0 | 161／161；其餘 0 |
| run／log／artifact 保留期 | 90 日；私有上限 400 日 | 90 日；私有上限 400 日 |
| Actions artifacts（當時 API 存量） | 0 | 0 |
| 已發布 Release／附件／總 bytes | 8／121／8,986,982,191 | 8／21／242,592,528 |
| Draft Release／附件 | 1／6 | 0／0 |
| Issues 本文／PR 本文 | 6／128 | 0／70 |
| 一般 issue＋PR 留言／inline review 留言／review 本文 | 324／55／62（其中 56 有文字） | 69／5／5（其中 5 有文字） |
| Wiki／Pages | has_wiki=false；has_pages=false；Pages API 404 | has_wiki=false；has_pages=false；Pages API 404 |
| Deploy keys／webhooks | 0／0 | 0／0 |
| Repo secret 名稱 | 0，無名稱 | 0，無名稱 |
| Repo variable 名稱 | 0，無名稱 | `CI_HOSTED_AVAILABLE` |
| Actions／預設 token | enabled=true；allowed_actions=all；read；不可 approve PR review | enabled=true；allowed_actions=all；read；不可 approve PR review |
| 私有 fork 目前設定 | 不執行 fork workflow、不送 write token／secrets／variables；require approval=false | 不執行 fork workflow、不送 write token／secrets／variables；require approval=false |
| 公開 fork approval | GET 422，私有庫不適用；unknown | GET 422，私有庫不適用；unknown |
| Branch protection／rulesets | 247 個 branch 全部分頁；全部 protected=false；protection／rulesets API 403（私有方案限制），規則內容 unknown | 76 個 branch 全部分頁；全部 protected=false；protection／rulesets API 403（私有方案限制），規則內容 unknown |

Logs 以每個 run 的 ZIP archive 為一件；不是 log 行數或 job 數。HEAD 探測回 405，不能據此說 log 不存在；改以 GET 最終 HTTP header 檢查可讀性，隨即關閉串流，不保存 archive body。200 代表當時可讀，404 代表當時不可取得（可能到期／刪除／沒有 log），timeout 等列 unknown；不推論內容安全。沒有下載或解開 Release 大型附件、沒有全面審閱 logs／artifacts 內容。

保留期變更只影響新物件，不能清掉既有歷史。[GitHub 保留期說明](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository#configuring-the-retention-period-for-checks-workflow-runs-commit-statuses-artifacts-and-logs-in-your-repository)。改公開會讓 Actions 歷史與 logs 可見；secret 值、deploy key 與 webhook 管理資料不會因此成為公開頁面，但它們的授權與執行效果仍需審查；variables 不應當作秘密儲存。[可見度後果](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility)。

### Releases 的逐組公開面

| Repo／Release tag（ID） | 狀態 | 附件數／bytes |
| --- | --- | --- |
| jcv-podcast／`untagged-96d5ac133dc18e2963be`（421481666） | draft | 6／1,407,354,677 |
| jcv-podcast／`skills-research-reports-20261101`（430553192） | published | 3／9,982,600 |
| jcv-podcast／`p3-archive-tmp-20261102`（431354160） | published | 6／3,140,344,943 |
| jcv-podcast／`codex72-official-evidence-20261101`（430595577） | published | 6／40,190,091 |
| jcv-podcast／`p3-archive-main-untracked-20261029`（427096950） | published | 91／4,385,420,299 |
| jcv-podcast／`uncommitted-snapshot-20261015`（413970282） | published | 2／215,894,659 |
| jcv-podcast／`p3-valuation-v1-ep64-20261016`（414219790） | published | 5／50,367,438 |
| jcv-podcast／`p3-backup-runtime-20261015`（413704572） | published | 5／713,215,714 |
| jcv-podcast／`p3-backup-history-20261015`（413719253） | published | 3／431,566,447 |
| jcv-courses／`imap-prod-bundle-20261030`（443083960） | published | 1／21,288,960 |
| jcv-courses／`imap-artifacts-20261028-r030`（426267692） | published | 2／21,278,818 |
| jcv-courses／`imap-artifacts-20261024`（422424381） | published | 4／39,854,306 |
| jcv-courses／`imap-artifacts-20261023`（421449654） | published | 2／19,906,660 |
| jcv-courses／`imap-artifacts-20261022`（420258363） | published | 2／19,906,659 |
| jcv-courses／`imap-artifacts-20261018`（415957766） | published | 2／19,794,017 |
| jcv-courses／`uncommitted-snapshot-20261015`（413970621） | published | 2／3,721 |
| jcv-courses／`imap-artifacts-20261015`（413689285） | published | 6／100,559,387 |

已發布 Release 在 repo 公開後可被外界讀取；draft 只對有 push access 的使用者列出，不能把 draft 附件算成已發布，亦不可日後誤按發布。[GitHub Release API](https://docs.github.com/en/rest/releases/releases#list-releases)。表中的用途判斷依 tag／檔名，是候選分類，附件內部是否含秘密、個資、runtime state、原始研究或第三方材料**尚未證明**。

### 待本人另外核准的刪除／設定清單

本張**沒有執行以下清理**，也不把公開指示解釋成刪除授權。本人可逐列決定「保留並接受公開」或「先保全、另案清理」，有未知內容的備份先保持私有。

| 項目 | 建議與理由 | 公開前需留下的收據 |
| --- | --- | --- |
| 兩庫仍可讀的歷史 Actions logs／run，及盤點後新增 artifact | 不需要公開的歷史 run／log／artifact 建議另案核准刪除；可能含內部路徑、輸入摘要及錯誤時的未遮罩內容。保留新 hosted canary 作驗收後，舊 run 逐 ID 決定。 | 核准的 run／artifact ID、必要私人備份與刪後 404／清單差異；縮保留期不算已清。 |
| P3 已發布的備份、封存與 raw Release 附件 | 建議全部先保全到本人核准的私人備份位置，下載核 SHA 後才另案刪原公開候選；尤其 history bundle、runtime state、uncommitted、tmp 封存不能當一般程式發布。原本用 GitHub 當備份，不能直接刪掉唯一副本。 | 表列 Release／asset ID 的逐件核准；私人備份完整性／SHA 與刪後清單。刪 Release 不代表相關 tag／Git history 一起消失。 |
| P4 已發布的 IMAP bundle、artifact 封存與 snapshot 附件 | 建議先私人保全再另案核准刪除或逐件接受公開；21 件附件約 243 MB，檔名顯示有 production bundle／資料封存，不能由 CI 程式可公開推論附件內容也可公開。 | 8 組 Release／21 個 asset ID 逐件核准、私人備份 SHA、刪後讀回。 |
| P3 draft 備份 | 維持 draft，不發布；是否移存／刪除另批，避免日後誤公開。 | draft=true 讀回及備份保管決定。 |
| 兩庫 issue／PR 本文、一般留言、review 與 inline 留言 | Proof 列出有內部路徑、材料或 credential 名稱關鍵字的候選 ID；先逐件人工核對，再另案核准刪除或遮罩。命中不等於洩密，未命中也不保證安全；編輯歷史／引用／通知副本可能仍在。 | 逐 ID 公開／遮罩／刪除決定；需要時向 GitHub 支援處理敏感歷史。 |
| Wiki／Pages | 現況 feature disabled；維持關閉。不能由旗標推論從來沒有 wiki Git history 或既存 Pages 副本。 | 切換前再讀 flags／Pages API；若要啟用，另審內容與部署權限。 |
| Deploy keys／webhooks／secrets／variables | 本輪完整清單見上表；未發現不等於日後不會新增。切換前重列名稱／ID，任何新增的寫入、部署或私有庫讀取權限都先審。 | 名稱／ID 差異與用途核准，不印值。 |
| Actions、token 權限、描述與 topics | 採下一節候選指令；不把中性描述當隱藏用途。 | 設定前後 GET、workflow 權限審核、fork 事件核准讀回。 |
| Branch protection／rulesets | 兩庫 API 的 403 原文為 `Upgrade to GitHub Pro or make this repository public to enable this feature.`，不是換帳號權限就會好。本輪 branch flags 全為 false。先核准要保留的檢查清單；公開後在 Actions 仍 disabled 的階段讀回／另依核准清單設定規則，完成前不啟用 Actions。不為讀規則升級付費方案。 | 受保護分支、required checks 與管理員繞過設定的 native 回讀。 |

原 Git 可達歷史、README、路徑與素材再散布權仍有 [OPS-4](repo-public-assessment.md) 的待核內容；本次新增非程式清單沒有撤銷那些限制。三份審查為 [Codex](reviews/public-plan-review-codex.md)、[Claude](reviews/public-plan-review-claude.md)、[Pi](reviews/public-plan-review-pi.md)。本人的公開選擇已知，但本張沒有逐件證明所有素材可再散布，也沒有重掃所有產品歷史。

## GitHub 設定候選：寫好，尚未套用

每次只選一個 repo；下列 `repo` 只允許 P3／P4，**不含 P1**。先保存現況讀回，遇到 API 錯誤就停止，不換成較寬鬆政策。

```sh
repo=qw2811569/jcv-podcast
# P4 另一次才改為：repo=qw2811569/jcv-courses
case "$repo" in qw2811569/jcv-podcast|qw2811569/jcv-courses) ;; *) exit 2 ;; esac

# 私有階段可準備的最小預設權限；本張沒有執行。
gh api --method PUT "repos/$repo/actions/permissions/workflow" \
  -f default_workflow_permissions=read -F can_approve_pull_request_reviews=false
# 私有 fork 維持停用：不送寫入 token、不送 secrets／variables；回私有時也不放寬。
gh api --method PUT "repos/$repo/actions/permissions/fork-pr-workflows-private-repos" \
  -F run_workflows_from_fork_pull_requests=false -F send_write_tokens_to_workflows=false \
  -F send_secrets_and_variables=false -F require_approval_for_fork_pr_workflows=true

# 中性描述與 topics，不處理 README 或歷史。
gh api --method PATCH "repos/$repo" -f description='Experimental software workspace.'
printf '%s\n' '{"names":["software","automation","tools"]}' | \
  gh api --method PUT "repos/$repo/topics" --input -

# 可另核准將未來 retention 改成較短，例如 14 日；不清既有資料。
# gh api --method PUT "repos/$repo/actions/permissions/artifact-and-log-retention" -F days=14
```

公開 fork 政策的 GET 在兩個私有 repo 都實際回 **HTTP 422**：`Fork PR approval is not allowed for private repositories.` 所以要在切換時先關 Actions，再改公開、設政策、讀回，最後才恢復。最嚴的 GitHub 原生選項是 `all_external_contributors`（所有外部貢獻者）；它不是所有 repo 成員 fork 的人工核准開關，`pull_request_target` 也會繞過這項政策。**若要求連成員 fork 的每個 job 都須人工核准，就必須另補受保護 environment 等 job gate，未補前不啟用這類入口。**

普通公開 fork `pull_request` 不應取得 repo secrets，token 維持唯讀；但 `pull_request_target`／`workflow_run`、reusable workflow、workflow 自訂 `permissions: write-*` 或上傳產物的後續高權限 consumer 都須另審，不能靠 repo 預設 read 或核准一次就保證安全。逐一核對仍可執行的 branch／tag 與手動 ref；無法證明不會執行不可信輸入的高權限入口就保持停用。[官方 Actions 設定](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository)、[REST 欄位與型別](https://docs.github.com/en/rest/actions/permissions)。

中性描述仍遮不住 `jcv-podcast`、`jcv-courses`、README、`podcast/`、`lecture/新手投資講座/`、commit 與素材；**不能承諾別人看不出用途**。

## 切換操作卡：由 Assistant 於本人最後確認後執行

### 切公開前，任一未過就停

1. **P3 JP-24 兩條仍使用的 base 與 P4 JC-39 已合併**：用 GitHub `merged=true`、實際 merge SHA 及分支 workflow 讀回確認，不只看 Herdr Done。P3 的 release／其他現役 base、P4 舊 migration／shadow 分支也需各自決定接線或停用；native 工作若仍需真 VM，改由另案私有可信入口承接，公開庫不能恢復本次停用的 lane。
2. 各 repo 已經另案核准設 **`CI_HOSTED_AVAILABLE=true`**，採合併後版本建立的新 hosted run 全綠；P3 `fast`＋`app-python313`、P4 `quick-checks`＋適當 IMAP 路徑的 `imap-tests`／現役 migration 工作都真正執行，不能只有 skipped、preflight 或 force-hosted dispatch。留 run／job ID、head／workflow SHA、attempt、GitHub runner image、完整測試與 skip、時限／資源證據。不自動啟用付費或 larger runner。
3. 第 2 步的六個 installed SHA 與本次候選一致，拒絕測試仍過；兩庫 runners 全部分頁為 0，queued／running 工作清單已處理，沒有正在執行的 P3／P4 self-hosted job。**另案授權並依序完成 `refresh-ci`、`refresh-layout`：前者更新 CI 詳情，後者以新的 CI 收據與最新 baseline 更新 `vmSummaries.ci`；直接讀回 AI_CONTEXT 的 CI 列與 CI_ACCEPTANCE 目前配置，兩處都須明寫 P3／P4 已停用、公開期間禁止恢復**。兩步都會同步正式機，故本張未做；新 revision／check／autosync 回讀不能取代上述文字驗收。P1 不受本次影響。只查詢，不執行 live `wake.py --status`（它仍會寫記帳設定）。
4. 第 3 步所有**本人核准**的清理已完成並有刪後讀回；保留項逐件接受公開，原 Git history／素材權利待核亦已處理。重新盤點清點後新增的 run、附件、issue／PR。
5. token 唯讀、fork 不給 secrets 的讀回符合前節；已核准切換後要保留的 required checks；私有方案 403 已記錄，須在公開後、Actions 仍 disabled 的階段讀回／處理規則，完成前不恢復 Actions。高權限 workflow 全 refs 審核完成；所有成員 fork 入口若沒有人工核准 gate 就先停用。
6. 本人確認這次是不可收回的發布；由 Assistant 記錄核准的 repo／時間／內容範圍再執行，一庫通過才處理另一庫。

本輪最後核對（2026-11-13T18:30:20.820384+00:00，UTC）：

| 前置 | P3 | P4 |
| --- | --- | --- |
| 變更合併 | [JP-24／PR #134](https://github.com/qw2811569/jcv-podcast/pull/134) merged=false；仍待合併與其他現役 base 確認 | [JC-39／PR #70](https://github.com/qw2811569/jcv-courses/pull/70) merged=true，merge SHA `d64aedded541817bc095704b06f77f5d2708a56e` |
| `CI_HOSTED_AVAILABLE` | API 404，未設 | 已讀回 true（這是既存設定，本張沒有寫） |
| 合併後 hosted | 尚未符合 | [run 43480410851](https://github.com/qw2811569/jcv-courses/actions/runs/43480410851)，同 merge SHA、attempt 1、workflow_dispatch、completed/success；`quick-checks`、`imap-tests` 均 success、labels ubuntu-24.04、runner group GitHub Actions |

P4 兩個 job 綠燈只證明這次 dispatch 的執行；未驗明 dispatch 輸入是否刻意選 hosted，也未用新 PR 證明變數路由或所有舊分支。不能把它直接當成所有分支／變數路由 gate 已通過。Proof 的 `gate-readback.json` 有逐 step success／skip 摘要；P3／P4 都尚未取得完整的公開前放行收據。

### 執行切換（本張未執行）

在 **jcv-ops 工作樹**的終端機執行，`.tmp/` 已被 gitignore；延用上一節已選定且核對的 `repo`。每庫使用獨立收據資料夾，重試同一庫時先選另一個空的 attempt 資料夾並保留舊件，不刪除或覆寫舊快照。下列每一步成功並讀回才進下一步；任何錯誤保留 Actions 關閉、停止切換，不自動重試或恢復較寬權限。

```sh
set -euo pipefail
# 非秘密設定快照依 repo 分開；碰到既存快照就退出。
switch_dir=".tmp/public-switch/${repo#*/}"
mkdir -p "$switch_dir"
test ! -e "$switch_dir/actions-before.json" || exit 2
# 先由主責依核准清單寫好 approved-bases.txt，一行一個現役 base，不能只放 default 漏掉其他 base。
test -s "$switch_dir/approved-bases.txt" || exit 2
gh api "repos/$repo/actions/permissions" > "$switch_dir/actions-before.json"
python3 - "$repo" "$switch_dir" <<'PYSET'
import json, pathlib, subprocess, sys
root = pathlib.Path(sys.argv[2])
before = json.loads((root/'actions-before.json').read_text())
restore = {key: before[key] for key in ('enabled', 'allowed_actions', 'sha_pinning_required')}
(root/'actions-restore.json').write_text(json.dumps(restore)+'\n')
if before['allowed_actions'] == 'selected':
    selected = subprocess.check_output(['gh', 'api', 'repos/'+sys.argv[1]+'/actions/permissions/selected-actions'])
    (root/'selected-before.json').write_bytes(selected)
PYSET
# 本流程不改 selected-actions 清單，不能把 selected 覆寫成 all。
# 關閉 Actions，封住 private -> public -> approval 設定之間的空窗。
gh api --method PUT "repos/$repo/actions/permissions" -F enabled=false
gh api "repos/$repo/actions/permissions" --jq '.enabled'  # 必須 false
# 必須另查現有 queued／in_progress run：關閉不等於取消已在跑的工作。
# 完成全部前置並得到本人最後確認後才可執行：
gh repo edit "$repo" --visibility public --accept-visibility-change-consequences
gh api "repos/$repo" --jq '{full_name,visibility}'  # 必須是目標 repo、public

gh api --method PUT "repos/$repo/actions/permissions/fork-pr-contributor-approval" \
  -f approval_policy=all_external_contributors
gh api "repos/$repo/actions/permissions/fork-pr-contributor-approval"
gh api "repos/$repo/actions/permissions/workflow"
# 必須 all_external_contributors／read／can_approve_pull_request_reviews=false。
# 私有時受方案限制的規則在此階段讀回，並依已核准清單處理；未完成就停。
python3 - "$repo" "$switch_dir" <<'PYSET'
import pathlib, subprocess, sys
from urllib.parse import quote
root = pathlib.Path(sys.argv[2])
bases = [row.strip() for row in (root/'approved-bases.txt').read_text().splitlines()
         if row.strip() and not row.lstrip().startswith('#')]
if not bases:
    raise SystemExit('STOP: no approved base branches')
for branch in bases:
    subprocess.check_call(['gh', 'api', 'repos/'+sys.argv[1]+'/branches/'+quote(branch, safe='')+'/protection'])
subprocess.check_call(['gh', 'api', 'repos/'+sys.argv[1]+'/rulesets'])
PYSET
# 回 404／沒有規則也不能冒稱受保護；留 Actions 關閉，依核准清單補齊再讀回。
# 若任何核准或 secrets 邊界尚未符合，Actions 維持 disabled。
# 精確恢復切換前 enabled／allowed_actions／sha_pinning_required；原本 disabled 就維持它。
python3 - "$repo" "$switch_dir" <<'PYSET'
import json, pathlib, subprocess, sys
root = pathlib.Path(sys.argv[2])
expected = json.loads((root/'actions-restore.json').read_text())
try:
    subprocess.check_call(['gh', 'api', '--method', 'PUT', 'repos/'+sys.argv[1]+'/actions/permissions', '--input', str(root/'actions-restore.json')])
    actual = json.loads(subprocess.check_output(['gh', 'api', 'repos/'+sys.argv[1]+'/actions/permissions']))
    (root/'actions-after.json').write_text(json.dumps(actual)+'\n')
    assert all(actual[key] == value for key, value in expected.items())
    if expected['allowed_actions'] == 'selected':
        selected = json.loads(subprocess.check_output(['gh', 'api', 'repos/'+sys.argv[1]+'/actions/permissions/selected-actions']))
        assert selected == json.loads((root/'selected-before.json').read_text())
except Exception:
    subprocess.check_call(['gh', 'api', '--method', 'PUT', 'repos/'+sys.argv[1]+'/actions/permissions', '-F', 'enabled=false'])
    raise SystemExit('STOP: Actions permissions differ; requested disabled again')
PYSET
```

**未實跑的相容性 gate：** Actions disabled 時能否 PUT fork approval 本張尚未證明。如果 PUT 被拒，不能先打開 Actions 來試；保持 disabled，立即沿下一節改回 private 並讀回，停止發布、另案查相容性。已短暫公開的內容仍可能被抓取，不能稱這能收回副本。

切完驗證：用未登入視角核對 repo／README／Releases 的實際可讀範圍符合核准清單；用管理端讀回 Actions、approval、token、topics／description、branch rules；兩庫 runner 仍為 0。首次新 hosted run 檢查每個應跑 job 的 GitHub runner 與測試輸出，包含權限最小化後沒有跳測；第一個真外部 fork PR 應停在需要核准，核准後只能用 hosted 且沒有 secrets。此 fork 與公開後 hosted 實跑都尚未證明；不為驗證而自動把私有材料另複製到 fork。

### 改回私有與控制器回退（未執行）

```sh
# 同樣只對已核准目標執行；先暫停 Actions，再切私有、重新驗設定與成本。
gh api --method PUT "repos/$repo/actions/permissions" -F enabled=false
gh repo edit "$repo" --visibility private --accept-visibility-change-consequences
gh api "repos/$repo" --jq '{full_name,visibility}'
```

回私有後標準 hosted 資源／免費額度可能較少；先驗路由、用量及 required checks 再恢復 Actions。P3／P4 VM lane **繼續停用**，不能把 `CI_HOSTED_AVAILABLE=false` 當成安全回退；它只會使舊 self-hosted 工作排隊，不能自動重開 VM lane。已被 fork／下載／爬取的程式、附件、討論、log 仍可留在外界；public forks 不會隨原庫變私有。[官方可見度限制](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility)。

只有另行核准、**兩庫都已驗為 private**、沒有不可信工作、且確定要恢復舊私有 CI 時，才用下列六檔回退；這會撤銷本次拒絕邊界，公開期間禁止執行。它檢查現役與備份指紋，遇到他人新修改就拒絕覆蓋；不還原 state／key、不操作 VM：

```sh
python3 - <<'PY'
import fcntl, hashlib, json, os, pathlib, shutil, subprocess
live = pathlib.Path.home()/'.local/share/jcv-ci-control'
backup = live/'backups/ops8-public-lanes-20261114'
receipt = json.loads((backup/'installation.json').read_text())
for repo in ('qw2811569/jcv-podcast', 'qw2811569/jcv-courses'):
    data = json.loads(subprocess.check_output(['gh', 'api', 'repos/'+repo]))
    if data['visibility'] != 'private':
        raise SystemExit('STOP: both repositories must be private')
with (live/'wake.lock').open('a') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    for name in receipt['changed']:
        if hashlib.sha256((live/name).read_bytes()).hexdigest() != receipt['after'][name]:
            raise SystemExit('STOP: installed source changed')
        if hashlib.sha256((backup/name).read_bytes()).hexdigest() != receipt['before'][name]:
            raise SystemExit('STOP: backup changed')
    for name in receipt['changed']:
        target = live/name
        temporary = target.with_name(target.name+'.ops8-rollback')
        if temporary.exists():
            raise SystemExit('STOP: rollback temporary file exists')
        shutil.copy2(backup/name, temporary)
        os.replace(temporary, target)
print('Restored six private-only entrypoints; VM not operated')
PY
```

回退指令只完成靜態核對，沒有實跑回退，因為實跑會重新開啟本張要求關閉的能力。回退後仍需重新測試及 native 驗收，不能沿用本次拒絕測試的綠燈。

提交前檢查：`python3 -B scripts/check.py` 全部通過；`git diff --check` 通過。交付差異使用本機規則掃描憑證格式與明文 credential literal，收據只留路徑／行號／類型；本機沒有 `gitleaks`／`trufflehog`，這是限定範圍掃描，不能當成 P3／P4 全部歷史已無秘密。

## 已知待決與 Not proven

依 Assistant 最後追加裁示，本輪只審 `72f9b1d` 之後的新差異，不重開先前審查。`72f9b1d` 已修正 R2 指出的兩步環境更新、分庫快照及所有現役 base 讀回，但這些文案未在追加輪次重新逐段複審；其實際操作與相容性也未執行，保留為公開前待核對項目。Ready 僅交付本次安全前置與盤點材料，不能當作可直接公開或已完成共用環境更新的許可。


- P3／P4 已可公開、公開後 fork 核准／無 secrets 的實際行為、公開後 hosted 4 CPU／16 GB 的真實測試；本張不切可見度或套候選設定。
- `CI_HOSTED_AVAILABLE=true` 的完整合併後 hosted run；既有變數未設或 dispatch 綠燈不是此 gate。
- `refresh-ci` 與 `refresh-layout` **兩步都待另行授權**：都會自動同步正式機，本張沒有執行。依序更新 CI 詳情與 `vmSummaries.ci` 後，直接確認 AI_CONTEXT 的 CI 列及 CI_ACCEPTANCE 目前配置均明寫 P3／P4 已停用、公開期間禁止恢復；只有 revision／check／autosync 通過不算。
- API 403（私有方案限制）的 branch protection／rulesets；所有 branch flags 為 false，不是已受保護。公開後 Actions disabled 階段仍須讀回／處理。私有階段回 422 的公開 fork approval 不能算已設好。
- Actions disabled 時 PUT fork approval 的相容性；失敗備案是保持 disabled、立即回 private，不能先重開 Actions。
- 全部 logs／Release 壓縮包／圖片／歷史討論的敏感內容與第三方發布權；本輪只盤存量與候選，沒有內容安全簽字或刪除核准。
- 未廣告 refs、LFS／外部附件／引用／通知／既存 fork 的完整性、wiki 關閉前的歷史；不把 disabled 旗標或空清單當全歷史沒有內容。
- Commit comments、Discussions／has_discussions、environments 與其 secrets／variables、Dependabot／Codespaces secrets、Packages 的存量與發布效果未盤點；本表僅涵蓋 brief 指定面向，不能稱所有 GitHub 內容皆已清查。
- CI guest wrapper 仍是舊版，收到有效 token 仍可能登記；host wrapper 測試不等於 guest 部署證明。真 VM 惡意工作／CI guest 再部署／回退重開 lane；沒有開關 VM、花錢或碰正式機。
