# P3／P4 共用 CI 環境頁更新結果

**共用頁已更新，正式機也已透過既有 autosync 同步；兩處都明寫 P3／P4 專用機 lane 已停用、CI 改用 GitHub hosted，公開期間禁止恢復。**
**本人不需要操作機器；本張交由 Herdr 驗收，其他公開前待辦仍依 OPS-8 另案處理。**

2026-11-14，OPS-9。依本人「4.同意」授權，完成 [OPS-8 的另案三步順序](p3-p4-public-prereqs.md)。lane 是某個 repo 的 CI 派工路徑；GitHub hosted 是 GitHub 提供的執行機。這次更新共用資料，沒有切公開，也沒有操作 CI 控制器、runner、VM、timer 或 service。

## 更新與正式讀回

開工完整讀取 OPS-8 報告及安裝位置的 `autosync/shared-context-autosync-report.md`，確認 physical cwd 為 OPS-9 工作樹；native metadata 為開發機 `jcv-code-dev`／`serious-courage-498515-g0`／instance `8145180930410995598`。開工 `shared-context.py check` 通過。

| 階段 | revision | state SHA256 | 開發 check／正式 autosync CLI check |
| --- | --- | --- | --- |
| 修改前 | 131 | `e4639a4f45b450d0519a0470f17542f846c8d2dc8c0b28e3df180541dae20f70` | 開發 PASS；原 autosync 的既有讀回相同，不冒充本輪同步 |
| 第一步 `refresh-ci` | 132 | `74afd6bb241ac5d2467a229e2aa37ac71054b05a439c607ff1baa7048f02ce9b` | 兩端 PASS；自然 autosync 2026-11-14 05:15:06 +0800 |
| 第二步 `refresh-layout` | 133 | `daad1d7a2e2596a82030da55b8c98dcf197d02a691c31fb9c6e5e97bdaa0343f` | 兩端 PASS；自然 autosync 2026-11-14 05:16:32 +0800 |

正式身分由 autosync 核對為 `jcv-dev`／`jcv-dev-joyce-20260605`／instance `6713727124463636319`。兩輪正式 `cliCheck` 的 revision／state SHA 均與對應開發版完全相同。第一輪傳輸的 61 個 session、第二輪的 62 個 session 都有關閉且 exit 0 的收據；兩輪各核對 74 個非秘密封包檔案。沒有手動連正式機改檔、沒有強制同步或回退。

第一步將新的 CI snapshot 交給已安裝的 `refresh-ci`，更新 `dedicatedCi.vm.purpose` 與目前配置。舊 acceptance 完整原樣放入 `acceptance.historicalWitnesses`，舊 purpose 放入 `historicalVmPurpose`；明寫只供追溯，不列現役，原收據與負件保留。

等第一步正式同步後，以 revision 132 的 state 原件及 SHA 作為第二步 baseline，產生 `SHARED_CONTEXT_LAYOUT_NATIVE` 收據，`migratedCiReceipt` 指向第一步收據及其 SHA。`refresh-layout` 只改 `vmSummaries.ci` 的摘要；其他三個摘要和 `dedicatedCi` 逐值相同。工具另更新 revision、layout 出處、前一頁指紋及產生頁面的 hash，沒有手改產生頁或 state。

## 當下 native 證據

2026-11-14 05:13:55 +0800 完成唯讀查詢；GitHub 回應在記憶體白名單投影，不讀秘密值。

| 項目 | P3 | P4 |
| --- | --- | --- |
| Repo | `qw2811569/jcv-podcast` | `qw2811569/jcv-courses` |
| runner 登記 | 0 | 0 |
| `CI_HOSTED_AVAILABLE` | `true` | `true` |
| 該布林的建立／更新時間（Asia/Taipei） | 2026-11-14 04:09:26 | 2026-11-14 02:12:48 |
| 專用機路徑 | 已停用 | 已停用 |

本輪核對三個 host wake 入口及三個 host register 副本的指紋與 OPS-8 repo 來源相同；安裝來源拒絕測試通過。host 是開發機控制端，guest 是 CI VM 內的程式；guest wrapper 未重新部署，不能把 host 測試當成 guest 驗收。

另以明確 account／project／zone 執行唯讀 `gcloud describe`，核對 CI VM instance、machine type、disk 與網路欄位。VM 仍為 `jcv-ci-1`、`t2d-standard-8`、8 vCPU／32 GiB／100 GiB `pd-balanced`、`RUNNING`、無 service account，網路名稱 `jcv-ci-net`。當下外部 IP 是 `34.81.0.127`，原共用頁為 `34.81.169.191`，所以隨 native snapshot 更正；本張沒有改 IP 或 VM。這不構成本輪防火牆／網路隔離驗收。

## 兩處直接讀回原文

`AI_CONTEXT.md` 的 CI 列：

```text
| CI | jcv-ci-1 / jcv-code-dev-20261005 | t2d-standard-8；8 vCPU / 32 GiB / 100 GiB pd-balanced | RUNNING；外部 34.81.0.127／內部 10.44.0.2 | P1／P2 保留 repo 隔離 ephemeral runner 路由；按需 wake／全機 Worker idle30。P3／P4 專用機 lane 已停用，CI 改用 GitHub hosted（GitHub 提供的執行機）；公開期間禁止恢復。歷史驗收不列現役；目前配置與負件見 CI_ACCEPTANCE.md。 完整紀錄：`~/.config/jcv-development/CI_ACCEPTANCE.md`。 |
```

`CI_ACCEPTANCE.md` 的 `vm.purpose`：

```text
P1／P2 保留專用 CI 的 repo 隔離 ephemeral runner 路由，沿既有按需 wake／全機 Worker idle30。P3／P4 專用機 lane 已於 2026-11-14 02:18（Asia/Taipei）停用，CI 改用 GitHub hosted（GitHub 提供的執行機）；公開期間禁止恢復。本輪 P3／P4 runner 登記各 0、CI_HOSTED_AVAILABLE=true；guest wrapper 未重新部署，阻擋來自 host wake 入口。歷史驗收另存、不列現役；本輪未重驗 P1／P2、完整 CI、網路隔離或正式服務。
```

同頁 `acceptance.currentLaneConfiguration.P3P4` 直接讀回的目前配置欄位原值：

```json
{
  "dedicatedVmLane": "DISABLED",
  "ciExecution": "GitHub hosted（GitHub 提供的執行機）",
  "policy": "公開期間禁止恢復",
  "disabledSince": "2026-11-14T02:18:32+08:00",
  "hostWakeEntrypointsDisabled": true,
  "guestWrappersRedeployed": false
}
```

這是直接讀取開發端產生頁的原文與欄位；正式端由既有 autosync 的真正 CLI `check` 驗證相同 state 與產生頁。沒有另外登入正式機讀檔。完整目前配置（包括本輪 GitHub 讀回）見 `readback-after.json`，不把舊的歷史 PASS 列為目前配置。

## 收據與驗證位置

本輪原件的穩定目錄：

```text
/home/chenkuichen/.config/jcv-development/evidence/ops9-p3-p4-hosted-20261114/
```

| 檔案 | 用途／SHA256 |
| --- | --- |
| `ci-native-snapshot.json` | 第一步收據；`2d634f2ec5598606fce826bb090da9d760a0f43e13666d07004238270e371f5b` |
| `layout-native-receipt.json` | 第二步收據；`47092ede7c7eb0ebfed496e66dc7c7fb6416a5b4be4f3cf119d48f45c246d65d` |
| `before-state.json`／`before-AI_CONTEXT.md`／`before-CI_ACCEPTANCE.md` | 修改前原件 |
| `step1-state.json`／`step1-AI_CONTEXT.md` | 第二步 baseline 與 previousPage 原件 |
| `native-readback.json`／`controller-fingerprints.json`／`installed-lane-tests.txt` | 本輪 native 投影、host 程式指紋及安裝來源的離線拒絕測試 |
| `step1-check.json`／`step2-check.json` | 每一步開發端真正 CLI check |
| `step1-autosync.json`／`step2-autosync.json` | 每一步正式身分、CLI check、revision／SHA 與傳輸原件路徑 |
| `readback-before.json`／`readback-after.json` | 同一套八項直接文字／配置檢查：更新前 FAIL，更新後全 PASS |
| `after-state.json`／`after-AI_CONTEXT.md`／`after-CI_ACCEPTANCE.md` | 更新後頁面與 state 原件 |
| `final-validation.json` | 收據 hash、兩輪同步、兩頁原文、scope 比對與未證明項目 |

兩份輸入收據的完整絕對路徑為上述目錄加檔名；layout 的 `migratedCiReceipt` 已綁定第一步完整路徑與 SHA。原件與 recipe proof 不進 Git；repo 只提交這份說明及 OPS-8 的後續結果連結。

專案檢查 `python3 -B scripts/check.py` exit 0，最後為 `jcv-ops checks PASS`；包含語法、離線 CI 控制、shared-context 與 autosync 檢查。另對安裝來源執行 `CI_CONTROL_TEST_ROOT=/home/chenkuichen/.local/share/jcv-ci-control python3 -B ci-control/test_public_lanes.py` 通過。主控制器及其餘已封存 host 程式指紋在更新後完全相同。

## Not proven

- 未觸發或重新驗收完整產品 GitHub hosted CI；本輪證明布林設定、runner 清單與共用說明一致。
- 未重新部署或驗收 CI guest wrapper。
- 未切公開，沒有完成 OPS-8 其餘內容清理、公開權限或雲端測試 gate。
- 未重新驗收 P1／P2、正式服務、網路隔離、計費或效能；歷史 PASS 保持原有時間與界線。
