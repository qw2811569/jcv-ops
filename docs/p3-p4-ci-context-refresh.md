# P3／P4 共用 CI 環境頁更新結果

**共用頁已依本人最新「都先不公開」裁示更新，正式機也已透過既有 autosync 同步；P3／P4 維持私有 hosted，CI 專用機 lane 停用中，要恢復需另案。**
**本人不需要操作機器；本張交由 Herdr 驗收，兩庫維持私有。**

2026-11-14，OPS-9。原先依「4.同意」完成 [OPS-8 的三步順序](p3-p4-public-prereqs.md)，更新至 revision 133 並正式同步。之後收到本人最新裁示，另產新收據、再依相同兩步流程完成 revision 134／135。最新裁示優先，前次已被取代的收據完整保留、不覆寫。lane 是某個 repo 的 CI 派工路徑；GitHub hosted 是 GitHub 提供的執行機。

目前兩處均使用以下說法，前次公開期間相關措辭已從兩份現行頁面全文移除：

> P3／P4 改用 GitHub hosted（私有 repo）；CI 專用機 lane 停用中，要恢復需另案

本張只更新非秘密共用資料及兩份結果文件，沒有變更 repo 可見度、CI 控制器、runner、VM、timer 或 service。

## 更新與正式讀回

開工完整讀取 OPS-8 報告與安裝位置的 `autosync/shared-context-autosync-report.md`，開工 `shared-context.py check` PASS。physical cwd 為 OPS-9 工作樹；native metadata 為開發機 `jcv-code-dev`／`serious-courage-498515-g0`／instance `8145180930410995598`。

| 階段 | revision | state SHA256 | 開發 check／正式 autosync CLI check |
| --- | --- | --- | --- |
| 最初開工 | 131 | `e4639a4f45b450d0519a0470f17542f846c8d2dc8c0b28e3df180541dae20f70` | 開發 PASS；原 autosync 既有讀回相同 |
| 原授權第一步 | 132 | `74afd6bb241ac5d2467a229e2aa37ac71054b05a439c607ff1baa7048f02ce9b` | 兩端 PASS；2026-11-14 05:15:06 +0800 |
| 原授權第二步／本次修正前 | 133 | `daad1d7a2e2596a82030da55b8c98dcf197d02a691c31fb9c6e5e97bdaa0343f` | 兩端 PASS；2026-11-14 05:16:32 +0800 |
| 最新裁示第一步 refresh-ci | 134 | `0dcb389be925c9bcc350f2490257ed0215114f242f6487def1c275b9696d3637` | 兩端 PASS；2026-11-14(Sat) 05:24:00 +0800 |
| 最新裁示第二步 refresh-layout | 135 | `6587a1ba15f9d6e03c10341bbecc0abdab1bfa3c943eafb14d5ade8652aacb89` | 兩端 PASS；2026-11-14(Sat) 05:25:21 +0800 |

最新兩輪各核對 78 個非秘密封包檔案、65 個傳輸 session；全部 session 都有關閉且 exit 0 收據。正式身分由 autosync 核對為 `jcv-dev`／`jcv-dev-joyce-20260605`／instance `6713727124463636319`；每一步正式 `cliCheck` 的 revision／state SHA 都與對應開發版完全相同。全部使用既有 timer 自然同步，沒有手動連正式機改檔、強制同步或回退。

第一步 `refresh-ci` 更新 `dedicatedCi.vm.purpose` 與 `acceptance.currentLaneConfiguration`。最初的 acceptance 與 purpose 完整原樣保存在 `historicalWitnesses`／`historicalVmPurpose`，只供追溯、不列現役；前次文案的輸入收據另以 `supersededPolicyReceipt` 指向原件，沒有把被取代的現行配置嵌回閱讀頁。

等 revision 134 正式同步後，第二步以該 state 原件及 SHA 作為 baseline，建立 `SHARED_CONTEXT_LAYOUT_NATIVE` 收據；`migratedCiReceipt` 綁定第一步完整路徑及 SHA。`refresh-layout` 只改 `vmSummaries.ci` 摘要；其他三個摘要及 `dedicatedCi` 逐值相同。工具另更新 revision、layout 出處、前一頁指紋與產生頁 hash，沒有手改產生頁或 state。

## 當下 native 證據

最新唯讀原生讀回時間：`2026-11-13T21:23:11.051219+00:00`（UTC，Asia/Taipei 加八小時）。GitHub 回應在記憶體白名單投影，不讀秘密值。

| 項目 | P3 | P4 |
| --- | --- | --- |
| Repo | `qw2811569/jcv-podcast` | `qw2811569/jcv-courses` |
| visibility | private | private |
| runner 登記 | 0 | 0 |
| `CI_HOSTED_AVAILABLE` | `true` | `true` |
| 該布林的建立／更新時間（Asia/Taipei） | 2026-11-14 04:09:26 | 2026-11-14 02:12:48 |
| 專用機路徑 | 停用中，恢復需另案 | 停用中，恢復需另案 |

本輪核對三個 host wake 入口及三個 host register 副本的指紋與 OPS-8 repo 來源相同；安裝來源拒絕測試通過。host 是開發機控制端，guest 是 CI VM 內的程式；guest wrapper 未重新部署，不能把 host 測試當成 guest 驗收。

以明確 account／project／zone 執行唯讀 `gcloud describe`，核對 CI VM instance、machine type、disk 與網路欄位。VM 仍為 `jcv-ci-1`、`t2d-standard-8`、8 vCPU／32 GiB／100 GiB `pd-balanced`、`RUNNING`、無 service account，網路名稱 `jcv-ci-net`。當下外部 IP 是 `34.81.0.127`，最初共用頁為 `34.81.169.191`，所以隨 native snapshot 更正；本張沒有改 IP 或 VM，亦未重新驗收網路隔離。

## 兩處直接讀回原文

`AI_CONTEXT.md` 的 CI 列：

```text
| CI | jcv-ci-1 / jcv-code-dev-20261005 | t2d-standard-8；8 vCPU / 32 GiB / 100 GiB pd-balanced | RUNNING；外部 34.81.0.127／內部 10.44.0.2 | P1／P2 保留 repo 隔離 ephemeral runner 路由；按需 wake／全機 Worker idle30。P3／P4 改用 GitHub hosted（私有 repo）；CI 專用機 lane 停用中，要恢復需另案。歷史驗收不列現役；目前配置與負件見 CI_ACCEPTANCE.md。 完整紀錄：`~/.config/jcv-development/CI_ACCEPTANCE.md`。 |
```

`CI_ACCEPTANCE.md` 的 `vm.purpose`：

```text
P1／P2 保留專用 CI 的 repo 隔離 ephemeral runner 路由，沿既有按需 wake／全機 Worker idle30。P3／P4 改用 GitHub hosted（私有 repo）；CI 專用機 lane 停用中，要恢復需另案。本輪 P3／P4 runner 登記各 0、CI_HOSTED_AVAILABLE=true；guest wrapper 未重新部署，阻擋來自 host wake 入口。歷史驗收另存、不列現役；本輪未重驗 P1／P2、完整 CI、網路隔離或正式服務。
```

同頁 `acceptance.currentLaneConfiguration.P3P4` 直接讀回的目前配置欄位原值：

```json
{
  "dedicatedVmLane": "DISABLED",
  "ciExecution": "GitHub hosted（私有 repo）",
  "policy": "CI 專用機 lane 停用中，要恢復需另案",
  "ownerRuling": "本人最新裁定都先不公開；P3／P4 維持私有 hosted，VM lane 維持停用。",
  "disabledSince": "2026-11-14T02:18:32+08:00",
  "hostWakeEntrypointsDisabled": true,
  "guestWrappersRedeployed": false
}
```

這是直接讀取開發端產生頁的原文與欄位；正式端由既有 autosync 真正 CLI `check` 驗證相同 state 與產生頁。沒有另外登入正式機讀檔。完整配置（包括兩庫 private、runner 清單、布林設定）見 `readback-after.json`。

## 收據與驗證位置

最新原件穩定目錄：

```text
/home/chenkuichen/.config/jcv-development/evidence/ops9-p3-p4-hosted-20261114-private/
```

兩份輸入收據的完整絕對路徑與 SHA：

```text
/home/chenkuichen/.config/jcv-development/evidence/ops9-p3-p4-hosted-20261114-private/ci-native-snapshot.json
SHA256 5940036568bb28b05d29eb77fcc20e8b306a43039c85b86927c6dda7eaa902ef
/home/chenkuichen/.config/jcv-development/evidence/ops9-p3-p4-hosted-20261114-private/layout-native-receipt.json
SHA256 b6ec2a6055903751ecb8d375997ef13d6539643607b2b07b588c7da3e075f16a
```

| 檔案 | 用途 |
| --- | --- |
| `before-state.json`／`before-AI_CONTEXT.md`／`before-CI_ACCEPTANCE.md` | 最新裁示施工前 revision 133 原件 |
| `step1-state.json`／`step1-AI_CONTEXT.md` | 第二步 baseline revision 134 與 previousPage 原件 |
| `native-readback.json`／`controller-fingerprints.json`／`installed-lane-tests.txt` | 本輪 native 投影、host 程式指紋與安裝來源離線拒絕測試 |
| `step1-check.json`／`step2-check.json` | 每一步開發端真正 CLI check |
| `step1-autosync.json`／`step2-autosync.json` | 正式身分、CLI check、revision／SHA 與傳輸原件路徑 |
| `readback-before.json`／`readback-after.json` | 同一套最新政策檢查：修正前 FAIL（5／10）、修正後全 PASS（10／10） |
| `after-state.json`／`after-AI_CONTEXT.md`／`after-CI_ACCEPTANCE.md` | 更新後原件 |
| `final-validation.json` | 收據 hash、同步、兩頁原文、scope 比對與未證明項目 |

第一次 revision 131 → 133 的完整原件保留在相鄰的 `ops9-p3-p4-hosted-20261114/` 目錄，供歷史追溯，現行政策以 `-private` 新收據為準。原件與 recipe proof 不進 Git；repo 只提交這份結果及 OPS-8 的後續結果連結。

專案檢查 `python3 -B scripts/check.py` exit 0，最後為 `jcv-ops checks PASS`；包含語法、離線 CI 控制、shared-context 與 autosync 檢查。此次後續改動只涉及文案與收據，沒有改程式，所以沿用同一工作階段已完成的專案檢查，另重跑兩步真 refresh／check、最新文字檢查與安裝來源拒絕測試。主控制器及其餘已封存 host 程式指紋在更新後完全相同。

## Not proven

- 未觸發或重新驗收完整產品 GitHub hosted CI；本輪證明私有狀態、布林設定、runner 清單與共用說明一致。
- 未重新部署或驗收 CI guest wrapper。
- 未重新驗收 P1／P2、正式服務、網路隔離、計費或效能；歷史 PASS 保持原有時間與界線。
