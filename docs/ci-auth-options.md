# CI 無金鑰登入：三條方案比較

建議選方案二：另排開發機維護窗口，掛上專屬 service account（給程式用的雲端帳號），沿用目前 controller，讓它從 metadata 取得會自動更新的短效憑證。這條路的程式改動最少，也沒有新增常駐服務月費；代價是開發機需要一次維護停機。

本人現在只需看完比較，再決定是否另開實施任務。**這份文件只做評估；沒有部署、建立 GCP 資源、改 IAM、開關 VM、改 controller 或更換任何秘密。CI 仍使用原本的個人 gcloud 登入。**

## 比較口徑與已查明的現況

資料與官方費率查於 2026-11-12。以下金額均為 **USD／月、未稅的新增 controller 成本**，不是整份雲端帳單；既有開發／CI VM、磁碟及固定 IP 費用三案共用，未重複計入。若錯誤重試令 CI 多開機，額外 VM 費用另算，沒有一案能據此保證帳單上限。

- 金鑰政策 `iam.disableServiceAccountKeyCreation` 有效值為 `enforced=true`，所以三案都不建 GCP service account 私鑰。
- 開發機 `jcv-code-dev` 在 **serious-courage-498515-g0**，目前沒有掛 service account；CI `jcv-ci-1` 在 **jcv-code-dev-20261005**。
- CI project 的 `iam.disableCrossProjectServiceAccountUsage` 有效值也是 `enforced=true`。因此「在 CI project 建帳號，再掛到開發機」受阻；方案二改成 **在開發機 project 建帳號**，再把它的 CI 權限綁到另一個 project 的單一 CI instance。跨 project 掛載帳號和跨 project 授權存取是兩回事；此設計不要求修改組織政策。[官方掛載規則](https://cloud.google.com/iam/docs/attach-service-accounts)
- 原生查詢確認開發機外部 IP `34.81.197.227` 是已保留且使用中的 `jcv-code-dev-ip`。不刪 VM、不解除地址的正常停開機，不必另建 IP；維護前仍須重新核對。
- 現役 controller 不只開機：它還查四個 repo 的工作、清理過期 runner 註冊、產生臨時註冊 token，透過 serial SSH 交給各 guest。`wake.py` 的 HOLD、鎖、收據、月時數與通知狀態都在本機。方案一／三必須處理這整條路，不能把「start API 成功」當作 CI 已恢復。
- GitHub API 只回傳登入者 `qw2811569`，未提供 plan；**實際 plan、各免費額度已用多少、GCP 現有預算／抵扣均為 unknown**。以下分別算額度可用與已耗盡，沒有宣稱目前帳戶還有免費額度。

| 方案 | 每月新增費用概要 | 需要停什麼 | 改動量與主要取捨 |
| --- | --- | --- | --- |
| 一：GitHub OIDC／WIF | 每五分鐘輪詢，2-core 約 **$33.93–$51.93＋其他項**；Free 額度全剩時約 $39.93。1-core slim 候選約 **$0.09–$17.37＋其他項**，相容性未驗證 | 不停 VM；切換時短暫暫停舊 controller | 大；排程最密五分鐘且可能延遲；完整控制狀態需搬離本機 |
| 二：開發機掛帳號 | **$0 新增雲端服務費**；沿用已付費開發機與現有秘密。額度用完仍無新服務單價 | 停整台開發機；**規劃預留 20–30 分鐘，未實測** | 最小；維持約一分鐘＋本輪執行時間的原 timer，仍依賴開發機在線 |
| 三：Scheduler＋Run／Functions | 每分鐘、2 秒計費時間例，核心小計約 **$0.68–$3.13＋其他項**；10 秒例約 **$6.73–$11.85＋其他項** | 不停 VM；切換時短暫暫停舊 controller | 最大；能脫離開發機，但新增遠端狀態、秘密、建置與執行服務 |

表中的「其他項」包括 state 物件儲存、網路流量；方案三另有建置、映像儲存與記錄。這些實際用量未知，費率及算法列於下方，**小計不是完整報價或費用上限**。停機時間與改動量是本輪原始碼推估，沒有做實施計時。

## 三案共用的最小 CI 權限

現役 `wake.py:203,227` 呼叫 `gcloud compute instances describe`，`:226` 呼叫 `instances start`；每個指令都已有明確 `--account`、`--project` 與 zone。其餘 guest／lane 程式未呼叫 gcloud；閒置關機由 guest 的 `systemctl poweroff` 執行。

候選 runtime 自訂角色只含 `compute.instances.get`、`compute.instances.start`，**只綁 `jcv-ci-1` instance**。把同步 start 改為 `--async`，沿既有 describe／下輪生命週期檢查追蹤，避免 gcloud 預設等待 `zoneOperations.wait` 所需的 `compute.zoneOperations.get` 擴大至 operation 資源。此最小權限組合尚未實機驗證；不先加 stop、metadata 寫入、Owner、Editor 或 Instance Admin。[get](https://cloud.google.com/compute/docs/reference/rest/v1/instances/get)、[start](https://cloud.google.com/compute/docs/reference/rest/v1/instances/start)、[wait](https://cloud.google.com/compute/docs/reference/rest/v1/zoneOperations/wait)

以下列 runtime 權限和一次性管理權限，避免把部署者的權限全部交給 controller。

## 方案一：喚醒邏輯搬到 GitHub 託管 runner

OIDC（工作執行時簽發的身分證明）透過 Workload Identity Federation，簡稱 WIF（用外部身分換取 Google Cloud 短效憑證），登入專屬 SA。不是把個人 gcloud 憑證搬進 GitHub。[官方流程](https://cloud.google.com/iam/docs/workload-identity-federation-with-deployment-pipelines)

- **費用與免費內外：** 私人 repo 以一個中央輪詢 workflow、每五分鐘一次、30 天共 **8,640 次**估算。每個 job 即使不足一分鐘也向上計一分鐘；Linux 2-core 每分鐘 $0.006，毛額 $51.84。剩餘 compute credit 若為 Free 的完整 $12，為 $39.84；Pro／Team 完整 $18，為 $33.84；額度耗盡為 $51.84。再加參考 state 操作 $0.089856，得到表中小計。若驗證 Linux 1-core slim 可跑 gcloud／SSH，單價 $0.002，毛額 $17.28；同三種額度情境為 $5.28／$0／$17.28，再加 state 約 $0.09。免費額度是帳戶共用的金額，不能每個 repo 重算；job 超過一分鐘會再向上計費。31 天的輪詢次數改為 8,928，依公式重算。[費率與進位](https://docs.github.com/en/billing/reference/actions-runner-pricing)、[共用 compute credit](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
- **停機與延遲：** 不停開發機、CI VM 或正式機。遷移前先保存舊 controller 狀態，切換時停止舊 timer，確認單一控制者後啟用新流程；暫停長度取決於狀態轉移與回讀，未實測。GitHub `schedule` 最密五分鐘，且可能延遲、丟棄排程；本方案不能保證一分鐘內叫醒。若保留現行 start 後 return 的路徑，還需再等下一輪才做 runner 註冊，不能把 VM 啟動完成當作工作立即開跑。可另設每個 repo 的事件先喚醒、五分鐘排程補漏，但需要改各 repo workflow，未把此未實作優化當成現成能力。[排程限制](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)
- **IAM：** 中央 workflow 只有 `id-token: write`、所需的 `contents: read`；WIF trust 固定 numeric owner／repo ID、受保護分支與指定 workflow，不能信任任意 fork／PR 身分。對專屬 SA 只授 `roles/iam.workloadIdentityUser` 給該受限外部主體，SA 只取得上述 CI instance 權限，以及下述狀態物件權限。建 WIF pool/provider、建立 SA／角色及設定綁定的管理權限只給實施者，不給 runtime；一般 WIF impersonation 不額外先授廣泛 Token Creator。
- **秘密：** Google Cloud 登入不用長期金鑰，但完整 controller 仍需跨四個 repo 的 GitHub 授權與 serial SSH 私鑰。建議未來使用專屬 GitHub App（只安裝四個 repo；`Actions: read`、`Administration: write`），App 私鑰和**新建、專用**的 serial SSH 私鑰放中央 repo 的 Actions secrets；App ID、installation ID、host key pins 可作非秘密設定。新 SSH 公鑰的 instance metadata 安裝屬另一個需授權的管理步驟，runtime 不獲 metadata 寫權。**不讀取或搬走現有私鑰／個人 gh 憑證。** 內建 `GITHUB_TOKEN` 不能據此假設具有四個 repo 的 runner 管理權；註冊 API 要求 Administration write，註冊 token 一小時到期，只在記憶體與 SSH stdin 使用。[註冊權限](https://docs.github.com/en/rest/actions/self-hosted-runners#create-a-registration-token-for-a-repository)
- **改動量：** 新 workflow／WIF／App 整合；絕對路徑改為設定；打包 gcloud、gh、SSH、guest source pins；把 HOLD／收據／時數狀態搬至持久存放處。參考設計用一個私有 `asia-east1` Standard GCS 狀態物件，設定 generation 條件寫入與有期限的 lease（跨執行鎖）；workflow `concurrency` 只是輔助，不把每輪會消失的 `flock` 當作永久鎖。不將 runtime state 寫回 jcv-ops 原始碼 repo。狀態授權限縮到該物件的 get/create/delete，不給 bucket 管理或全站 Storage Admin。
- **失效後果：** GitHub Actions 停機、額度用盡被封鎖、排程遺失、OIDC trust 改變、App／SSH 秘密撤銷，都可能令新 CI 工作卡住；CI VM 已執行中的 Worker 可繼續，但新註冊不能保證。忽略 HOLD／競爭重複註冊會破壞原有安全界線，所以狀態不可讀／鎖不明時須停止 admission、保存失敗，不當成 no-demand 繼續。
- **回退：** 暫停新 workflow 和新 admission，等本輪 lease 收尾；保全新狀態並與舊 HOLD／當前 runner 對帳，再恢復備份 controller 和原 timer。回退到個人 gcloud 的到期風險會回來。撤銷新 WIF／CI 綁定和新 SSH 公鑰前確認無使用者；新 bucket 與歷史證據先保留，刪資源另行授權。

## 方案二：維護時段在開發機掛 SA，沿 metadata 自動更新憑證

- **費用與免費內外：** 新 SA 與 IAM API 沒有月費，metadata 憑證不需要 Secret Manager、WIF、Scheduler 或新運算服務。既有開發 VM 保持原機型／磁碟／IP，因此新增服務費為 **$0**，不依賴剩餘免費額度；既有 VM 與 CI 原本的帳單照常，不宣稱停機省下多少。[IAM 費率](https://cloud.google.com/iam/pricing)
- **停機與停多久：** 先在開發機 project `serious-courage-498515-g0` 建專屬 SA，跨 project 只綁 CI instance；再經本人另行核准的維護窗口停 **jcv-code-dev 整台**、掛 SA 與 `cloud-platform` scope、啟動及回讀。預留 **20–30 分鐘窗口**供保存互動工作、停開機與復原檢查；這是規劃估計，實際停機秒數／失敗時長未知。所有開發機上的 Herdr／agent／shell 與本機 timer（包括 autosync、CI controller）都會中斷，必須先確認能恢復；不能假設所有 session 都會自動回來。正式機、staging、CI VM 不需停；CI 正在跑的工作通常可繼續，但開發機離線期間的新 admission 等待恢復。[掛載需停 VM](https://cloud.google.com/compute/docs/instances/change-service-account)
- **IAM：** runtime 只有共用的 CI instance get/start；不給 project 級 VM 管理角色。實施者才需要在開發 project 建 SA、對該 SA 的 `iam.serviceAccounts.actAs`，對開發 VM 的 get／stop／start／setServiceAccount，以及 CI project 的自訂角色建立與目標 instance IAM 讀寫。`cloud-platform` scope 是 token 能呼叫 API 的範圍，不等於 Owner／Editor；實際可操作的資源仍由那兩個 instance 權限限制。不要把 SA 建在 CI project 再跨 project 掛載，不修改組織政策。[scopes 與自動認證](https://cloud.google.com/compute/docs/access/create-enable-service-accounts-for-instances)
- **秘密：** GCP 沒有私鑰；controller 的獨立 `CLOUDSDK_CONFIG` 使用 VM metadata 身分，由 gcloud 自動更新短效 token，所有指令仍指定 SA email 與 CI project。**不再使用 activate-service-account 的 key file，也不以個人登入作 impersonation 底層。** 原本 `gh` 登入和 `control-key` 留在原端、原路徑，不讀值、不搬移。這只解決個人 gcloud 重新驗證；GitHub 原有憑證日後若失效，仍會影響查工作與註冊，不能稱為全部秘密都免維護。後續可另評估 GitHub App，不是這次最小修補的必需改動。
- **改動量：** 最小：變更 wake.py 的帳號與 gcloud 環境、start 的 `--async`，在 service 明確設獨立 config；保留鎖、HOLD、spend、serial、guest pins 與各 lane 邏輯。metadata token 可由開發機上其他可連 metadata 的程式取得，不能視為只有這支 timer 能使用；因而 SA 更要只具 CI 單機權限，不能給它建立資源、改 IAM 或讀其他秘密的能力。
- **失效後果：** 開發機關機、metadata 憑證不可用、SA 被停用、CI IAM 被改或原 gh／SSH 授權失效時，新的 CI 工作仍會等待。它移除了個人 gcloud 定期 reauth 的依賴，沒有移除開發機單點依賴。需要保留現有告警與失敗收據；不能因一輪 gcloud 成功就宣稱四條 lane 完成。
- **回退：** 修改前依原 brief 備份 controller、unit override、config 與非秘密指紋；業務回退先恢復原帳號／config／controller，重啟原 timer。**這樣會留下 VM 上的 SA 掛載**；若要完整回到「未掛 SA」，須另一次維護停機，detach SA、啟動回讀，之後撤銷專屬 CI 綁定。回退同樣會恢復個人登入到期風險；保留備份與失敗證據。

## 方案三：Cloud Scheduler 呼叫 Cloud Run／Functions，自帶 SA

- **費用與免費內外：** 參考設計為 **Cloud Run service 的 request-based billing**（收到 HTTP 請求時才計運算費），`asia-east1`、1 vCPU／512 MiB、min instances=0；不是每分鐘啟動一個有不同最低計費的 Cloud Run Job，也不設常駐背景 loop。每分鐘觸發一次，30 天 43,200 次。Cloud Run functions 新一代走相同 Run service 計費；第一代 Functions 使用另外的費率，**不把下表硬套第一代**。[Run 費率與 functions 界線](https://cloud.google.com/run/pricing)、[Functions 費率入口](https://cloud.google.com/functions/pricing)
- **停機與停多久：** 不停任何 VM。先在旁路完成唯讀影子驗證，保留原 timer；正式切換時才暫停舊 admission，搬最後狀態並啟用新排程。切換長度與新服務冷啟動未實測，不承諾零間隙。排程每分鐘觸發也不代表每分鐘成功完成，超時與重試需要去重。
- **IAM：** 分開兩個 SA。Scheduler 呼叫者只在這一個 Run service 具 `roles/run.invoker`，用 OIDC ID token；Run runtime SA 只具 CI instance get/start、指定兩個秘密的 `roles/secretmanager.secretAccessor` 和指定狀態物件的 get/create/delete。Cloud Scheduler service agent 的既定 `roles/cloudscheduler.serviceAgent` 保留，不將它的角色給 runtime。實施者才持有建立／部署 Run、Scheduler、SA、secret、state bucket、artifact／build 的管理權及對指定 SA 的 actAs；需要哪些 API 先確認，這輪沒有啟用。[Scheduler 認證](https://cloud.google.com/scheduler/docs/http-target-auth)
- **秘密：** GitHub App 私鑰與新專用 serial SSH 私鑰放 **Secret Manager 兩個 secret，各一個 active version**；只讓 Run SA 讀指定 secret，禁止公開 Run endpoint、禁止輸出 token。App ID、installation ID、known-host pins 與 guest source pins 放非秘密設定。GitHub 與 SSH 權限、有效期與原鑰不搬移原則同方案一；GCP SA 憑證由服務自帶，不建立私鑰。
- **改動量：** 最大：把整個 controller 包成可重試的 HTTP tick，設定超時、單一 admission、lease、HOLD、外部收據與時數；原本本機的檔案／`flock` 改成持久狀態和 generation 條件寫入。Run 的容器檔案系統會隨 instance 消失，不能用 `/tmp` 存永久 HOLD 或把 max instances=1 當成完整互斥保證。需容器打包 gh／gcloud／SSH、secret 注入、revision 發布／監控；不可只移 start 而漏掉註冊及 pins。[容器檔案系統規則](https://cloud.google.com/run/docs/container-contract#file_system)
- **失效後果：** 開發機離線時仍可控制 CI；但 Scheduler／Run／Secret Manager／state／GitHub 任一必要環節故障或配額耗盡，新工作仍會卡住。重試若無 lease 可能重複註冊、持續喚醒而增加 CI 帳單；因此無法確認狀態時要停止 admission。min instances=0 可避免空閒常駐費，但不能保證整體零費用或服務可用性。
- **回退：** 先暫停 Scheduler，等／終止新 admission 並保全最後 state；確認沒有兩個控制者後回復舊 timer 與狀態。若只是新 revision 壞掉，可先切回已驗證的 Run revision；完整退回原架構則撤銷新 runtime 的 CI 權限，保留秘密／映像／bucket 及歷史收據待決定，不自動刪除。注意 Scheduler 暫停後仍可能計 job 費，保留映像／secret 也可能有費用；回退不等於帳單歸零。

### 方案三的可重算月費

**共同假設：** 不併發、每輪兩次 Secret Manager 讀取（App key＋SSH key，不假設跨冷啟動快取），以及 state 一次讀取＋兩次寫入（讀狀態、取得 lease、提交並釋放）。用量不含重試；下表秒數是**包含冷啟動等所有 billed time 的情境假設**，不是現役 controller benchmark。

| 計費秒／輪 | Run 有完整剩餘免費額度／已用完 | 加上 Scheduler、兩秘密、state 操作後的小計：有額度／已用完 |
| --- | --- | --- |
| 2 秒，樂觀例 | $0／$2.20 | **$0.68／$3.13** |
| 10 秒，對照例 | $6.05／$10.93 | **$6.73／$11.85** |
| 60 秒，慢輪詢例 | $60.23／$65.47 | **$60.91／$66.39** |

本機現役 timer 是每輪結束再等約 60 秒；每分鐘固定觸發的雲端模型名義上最多 43,200 次／30 天，與原 timer 的實際完成輪數並不相等。原始碼含多次 GitHub API 與 serial 等待，所以 **2 秒不能當成預期保證**；多次重試、較長輪詢都會再增加費用。

- **Run：** 每月 CPU 180,000 vCPU-seconds、記憶體 360,000 GiB-seconds、HTTP 200 萬次免費；以 Taiwan 所在價格組的 on-demand 單價 CPU $0.000024／秒、RAM $0.0000025／GiB-second、HTTP $0.40／百萬次計。免費額度是 billing account 共用，不能因新 project 再算一份。公式為 `max(N*t-Qcpu,0)*0.000024 + max(N*t*0.5-Qmem,0)*0.0000025 + max(N-Qreq,0)*0.40/1e6`。[官方定價](https://cloud.google.com/run/pricing)
- **Scheduler：** billing account 前三個 job 免費；額度用完，一個 job 約 $0.10／31 天，不按 43,200 次各收 $0.10。暫停仍算 job。[官方定價](https://cloud.google.com/scheduler/pricing)
- **Secret Manager：** 前六個 active versions、10,000 次讀取免費。兩版本若額度耗盡約 $0.12／月；86,400 次讀取有剩餘免費額度時 $0.2292，全部額度已用時 $0.2592。若已暖機快取會較低，輪替重疊版本與副本數可能增加費用。[官方定價](https://cloud.google.com/secret-manager/pricing)
- **state：** 參考設計是 Taiwan 單區域、flat namespace Standard GCS；每 1,000 次寫入 $0.005、讀取 $0.0004。因此兩寫一讀 `N*(2*0.005+0.0004)/1000`，43,200 次為 **$0.44928**，8,640 次為 **$0.089856**。GCS Always Free 只適用指定美國區域，**不適用 Taiwan**。這只是其中一種持久鎖設計的報價，改設計需重算；物件實際儲存量、soft delete／歷史版本累積及網路費另算，不宣稱 state 完全免費。runtime 只可碰指定物件，不得讀取整個既有 bucket。[官方儲存與操作費率](https://cloud.google.com/storage/pricing)
- **其他費用算法：** 來源部署會用 Cloud Build 與 Artifact Registry，並非包含在 Run 免費額度裡。預設 e2-standard-2 建置前 2,500 分鐘／billing account 的促銷額度內免費，超出 $0.006／分鐘；Artifact Registry 前 0.5 GiB／billing account 免費，超出約 $0.10／GiB-month。Cloud Logging 一般記錄前 50 GiB／project／月免費，超出 $0.50／GiB，超過預設保留期另收。實際 build 分鐘、映像、記錄與 egress bytes 未測量，所以完整總額為 `表列小計 + state 儲存 + max(buildMinutes-Qbuild,0)*0.006 + max(imageGiB-Qimage,0)*0.10 + max(logGiB-Qlog,0)*0.50 + 實際網路與額外保留費`，不是固定月租。HTTP 直連不額外加入 Pub/Sub／Eventarc／VPC connector；未來若使用它們須另估。[Build](https://cloud.google.com/build/pricing)、[Artifact Registry](https://cloud.google.com/artifact-registry/pricing)、[Logging](https://cloud.google.com/logging/pricing)、[Run 網路說明](https://cloud.google.com/run/pricing#networking)

## 建議與實施前的接受條件

**首選方案二。** 目前要解決的是個人 gcloud 定期重新驗證；保留本機 controller 可同時保留四條 lane 的互斥、HOLD、source pins、spend 與回退資料，不必為了登入另建一整套遠端狀態與秘密服務。它沒有新增服務月費，維護窗口的影響也能事先告知。代價是所有開發工作要停一次，以及未來仍依賴開發機；若本人認定不能接受這個單點，才優先選方案三，另給明確的月費上限與重構驗收範圍。方案一適合能容忍五分鐘以上的補漏節奏、且願意管理 Actions 額度與四個 repo workflow 的情境；不能因 WIF 本身免金鑰，就把託管 runner 輪詢當免費。

這次**不因文件建議而取得實施授權**。本人選定後，下一張實施任務才建立資源／安排窗口，並至少要求：

1. 備份 controller、timer／config／狀態與完整回退指令；只允許單一 admission，保留所有既有 HOLD。
2. 證明不再依賴個人 gcloud；只在暫時 config 模擬個人未登入，不真的登出本人。
3. 新身分三輪自然 timer／排程成功，包含真實冷喚醒、四個 repo 的註冊路徑，以及至少一個完整 CI 工作；冷啟動實驗和 CI 運轉本身可能產生既有 VM 費，須在實施授權內界定。
4. 驗證權限正件及負件（能 get/start 目標、不能管理別台／改 metadata／改 IAM）；失敗不得用加 Editor 解決。
5. 依 native receipt 執行 refresh-ci、check、autosync，核兩端新 revision／SHA；文件變更不能當作已換帳號。

## 本輪驗證與 Not proven

本輪只有官方頁面現抓、native **唯讀**政策／VM／固定 IP 查詢、原始碼閱讀、成本公式重算、文件與 repo 檢查。原件與完整數學輸出保存於 APP-16 proof；秘密未讀取或展示。共用環境在續作開工 check 為 PASS、revision 131，這是 APP-15 後的新現況，**不是本票部署或同步的成果**。

未證明：實際 GitHub plan／剩餘免費額度；各候選在本帳戶是否可成功部署；WIF trust／metadata 身分／Run IAM 的完整正反驗證；新秘密建立與輪替；1-core slim 相容性；雲端輪詢實際 billed time、月費與停機時間；全部狀態轉移／去重／四 lane serial 路徑；三輪排程、真冷喚醒和完整 CI；新帳號的 refresh-ci／兩端同步。**原始事故風險仍在，任何方案都尚未實施。**
