# APP-26 開發機換型與 CI 無金鑰認證

第一次外部換型因全球 CPU 配額不足而失敗，救援已把 `jcv-code-dev` 恢復成 12 vCPU／32 GiB／無 SA 並成功開機。本人最新指示「不用送申請」，所以換型擱置、不安排停機。原本已同意的 16 vCPU／24 GiB＋CI 帳號尚未套用；本輪只修復原報告與事前檢查。實跑收據保留在開發機 `.tmp/APP-26/`，不進 Git。

## 費用與配額

2026-11-13 查 [官方 E2 custom 定價](https://cloud.google.com/products/compute/pricing/general-purpose#e2-custom-vcpus-and-memory)，實際選 Taiwan (`asia-east1`)：CPU 每 vCPU-hour US$0.02290217、記憶體每 GiB-hour US$0.003069707，均為按用量計價的 custom 單價。每月以 730 小時比較：

| 機型 | 每小時 | 每月運算費 |
| --- | ---: | ---: |
| 12 vCPU／32 GiB | US$0.373056664 | US$272.33 |
| 16 vCPU／24 GiB | US$0.440107688 | US$321.28 |
| 增額 | US$0.067051024 | **US$48.95** |

31 天共 744 小時的增額約 US$49.89，也低於本人 US$60 上限。不假設承諾折扣或帳戶議價；原有磁碟、保留 IP、網路費沒有納入運算費小計，稅與匯率未估。

同日 native region 查詢：`CPUS limit=32 usage=12`；`E2_CPUS limit=8 usage=0`。[官方配額表](https://cloud.google.com/compute/resource-usage#cpu_quota) 列 E2 與 N1 共用 `CPUS`；換型後使用量為 16，不是把另一台 16 核相加。machine-types API 回讀目標 `guestCpus=16 memoryMb=24576`；這不保證停開機當下的實體容量。

**前一階段漏查了另一項獨立上限。** 本輪 `compute project-info describe` 回讀 `CPUS_ALL_REGIONS limit=12 usage=12`；區域上限 32 足夠，不能推論全球上限足夠。04:38 的 start operation 明確回 `QUOTA_EXCEEDED`、`CPUS_ALL_REGIONS` 全球上限 12，所以 start 未成功；operation 的 `status=DONE` 只表示作業結束，必須同時檢查 `error`。新版 preflight 會同時核全球與區域兩項，以 `目前 usage - 原 VM 12 + 目標 16` 算換型後用量，缺資料或任一不足都在 stop 前拒絕。

## 第一次實跑、申請停止與教訓

GCP native operation 收據（時間均為 2026-11-13 Asia/Taipei）：

| 時間 | 真實結果 |
| --- | --- |
| 04:37–04:38 | stop 完成，換型與掛 SA 完成 |
| 04:38:16–04:38:22 | start 失敗，HTTP 403／`QUOTA_EXCEEDED`，全球 CPU 上限 12 |
| 04:43:26–04:43:43 | 外部救援改回原機型、撤 SA、start 成功 |
| 04:44 後 | user 開機入口恢復 core／scheduler，四個 Assistant 原 terminal 已接回；部分 worker 仍是 bash，需其 Assistant `herdr-task switch/resume` |

原 404 FAIL 報告已保存在 `evidence/first-reboot/`，不以新報告覆蓋負件。新版報告的 `recoveryStatus=PASS` 只代表服務復原；`resizeStatus=NOT_APPLIED` 表示換型與掛帳號未套用，整體顯示 `RECOVERED_TARGET_PENDING`。metadata 無 SA 的 404 記 INFO，其他 HTTP 錯誤仍失敗；不讓這個預期的空身分阻止後面的 timer／Assistant 檢查。worker shell 恢復列資訊，不算工作續跑成功。

曾依 Assistant 04:47 續令嘗試 Cloud Quotas `preferences create`，目標 24；API 以 `INVALID_ARGUMENT` 拒絕，因相同 service／quota／空維度已有 preference，所以 **新申請未建立**。本人隨後指示「不用送申請」，已停止，沒有再送 update，也沒有撤回或變更任何舊 preference。既有紀錄是 `jcv-code-dev-total-cpu-20261005`，本輪唯讀查到 `preferredValue=16`、`grantedValue=12`，`stateDetail` 為暫不能授予 16、只授 12，最後更新時間 2026-10-12；不是本次申請獲准。API 亦標示 `NOT_ENOUGH_USAGE_HISTORY`。查詢與 create 失敗原件保留在 evidence，流程依據為 [官方 Cloud Quotas CLI 文件](https://cloud.google.com/docs/quotas/gcloud-cli-examples)。

這次教訓：不能只查區域 quota 就宣告可停機，也不能把機型可查當成可啟動。下次必須在改動前同時查 project/global、region 與當前用量，並再次確認維護截止時間；任何配額不足先停在唯讀階段。真正的復原收據也必須分開記錄「VM RUNNING」「Assistant 已接回」「worker 工作續跑」，不能用空的 revive 錯誤清單推論全部恢復。

## 帳號與權限

準備階段已建立 `jcv-ci-controller@serious-courage-498515-g0.iam.gserviceaccount.com`，不建金鑰；在 CI project 建自訂角色 `jcvCiInstanceWake`，**只在 `jcv-ci-1` instance 綁定**，只含 `compute.instances.get`、`compute.instances.start`。兩個 project 的該身分 project bindings 查詢皆為空，user-managed keys 清單為空。

現役 `~/.local/share/jcv-ci-control/wake.py` 只有 describe、start 兩類 GCP 指令；各 lane 沿用父 controller，guest 閒置關機不靠 GCP stop 權限。開機後才把 controller 切到獨立 `CLOUDSDK_CONFIG` 與 metadata 身分，並把 start 改為 `--async`，沿既有下輪 describe 追蹤，避免加 operation 讀取權限。repo 的 OPS-1 另有尚未安裝差異，安裝時只改認證與 async，不順便更新 guest 或需求探索。

## 開機復原

`loginctl` 已是 `Linger=yes`，SSH 由已啟用的 `ssh.socket` 接入。外部 IP 是保留位址 `jcv-code-dev-ip` 的 `34.81.197.227`。

安裝檔案對應：

| repo 原始碼 | 現役位置 |
| --- | --- |
| `tools/dev-boot.py` | `~/.config/jcv-development/tools/dev-boot.py` |
| `maintenance/systemd/jcv-herdr-recovery.service` | `~/.config/systemd/user/jcv-herdr-recovery.service` |
| `maintenance/systemd/jcv-herdr-recovery.timer` | 同名 user unit |
| `maintenance/systemd/jcv-post-boot-check.service` | 同名 user unit |

復原 service／timer 都 enabled。service 先執行 `hc server start`，再 `herdr-task scheduler --ensure`、`herdr-task tick --folder /home/chenkuichen/app`；timer 每輪結束約一分鐘後補查。`hc` 的 kept terminal 在重開後只恢復成 shell；真正續接是現役工具 `herdr_task/tick.py` 的 `revive_pass`，依 `herdr.resume` 中的原 session id／log 續跑，不另建工作。`restore-spaces` 只是 dry run，不能拿來當已自動復原的證據。

自檢在復原入口與 timers.target 後跑，最多等 Assistant 程序啟動一分鐘；比較停機前 enabled units、active timers、四個 Assistant 的原 terminal、CPU、記憶體、VM id、metadata SA、linger 與 shared-context。報告寫 `.tmp/APP-26/post-boot-report.md`／JSON，服務復原失敗呼叫 `herdr-task alert`；目標規格未套用另外標 PENDING。復原入口也另存每個 boot 的首份收據，避免一分鐘後空的 revive 結果蓋掉第一輪。

快照命令（停機協調結束後再跑一次，才是最後基線）：

```bash
python3 -B /home/chenkuichen/.config/jcv-development/tools/dev-boot.py snapshot
```

準備時發現 `p4-stability-cont.timer`／service 是 transient，每小時 :40 呼叫既有 `cont.sh`，重開會消失。app Assistant 協調後於 04:28 回覆 P1／P3／P4 均已停在安全點，P4 已自行停用這份排程、不需保留；本輪 native 回讀 inactive，最後快照已排除它。沒有代替 P4 修改業務排程。

本人確認使用電腦上的 Herdr 桌面 App 透過 SSH 連線；VM 無法讀到該端設定與原碼，所以自動重試列為未證明。**開機後若 App 沒自動連上，關掉 App 重開一次即可，IP 不變。**

## 外部操作與救援

完整腳本正本在 `maintenance/app26-cloudshell.sh`，外部副本在 `/home/chenkuichen/app/.tmp/APP-26/cloudshell.sh`。換型目前擱置，本輪不執行停機。未來另有窗口時，必須明確傳入含時區的 `--deadline`；腳本在唯讀檢查前及 stop 前再驗一次截止時間，核原 VM id／機型／無 SA／固定 IP、全球及區域 CPU 配額都足夠，才依序 stop → TERMINATED → 換型 → 掛 SA → start → RUNNING → native readback。`--preflight-only` 只做唯讀查詢後退出，允許在開發機驗證 gate，不會啟動看守或 VM 操作。

```bash
bash /home/chenkuichen/app/.tmp/APP-26/cloudshell.sh --deadline 2026-11-13T06:30:00+08:00 --preflight-only
```

上例只是第一次窗口的參數格式；不能沿用過期時間，也不表示已安排新窗口。本輪真實執行唯讀 gate 的輸出是全球 limit 12／換型需 16 → BLOCKED、區域 limit 32／需 16 → PASS，exit 1，尚未 stop。

主流程總時限 15 分鐘；有 EXIT 救援與 Cloud Shell 端獨立背景看守，錯誤時在 VM 已關機的情況回復原機型、卸 SA、再開機。救援以鎖避免兩個看守同時變更；回退、start 或等待失敗都回傳非零，必須再確認 `RUNNING` 才能標記 complete／停止看守。救援未完成會保留錯誤與看守；背景看守在第一個 15 分鐘到期後嘗試救援，失敗每隔 60 秒再試，直到確認開機或外部執行環境終止。Cloud Shell 必須保持運作；GCP 容量、網路與 SSH/App 的實際恢復時間仍待實測，不能從腳本推論一定在半小時內成功。

第一輪獨立審查在 `366a52c` 確認原 `rescue` 的 `set +e` 會被最後成功的 describe 掩蓋，`finish` 也無條件結束看守，列為 major。已用同一組隔離 stub 重現修前失敗、修後通過：涵蓋 start 失敗、wait 失敗、狀態仍為 TERMINATED、finish 不得標記完成，以及背景看守再次重試。這些測例沒有呼叫 GCP、沒有真的停機或睡 15 分鐘；第二輪會審最終修正。原第一輪報告保留在 evidence。

卡住時從 VM 外一行開機：

```bash
gcloud compute instances start jcv-code-dev --zone asia-east1-b --account joyce.lee@cctech-support.com --project serious-courage-498515-g0 --quiet
```

外部完整回退（只在 VM 已 TERMINATED 時；再停一次須由 Assistant 協調）：

```bash
gcloud compute instances set-machine-type jcv-code-dev --machine-type=e2-custom-12-32768 --zone asia-east1-b --account joyce.lee@cctech-support.com --project serious-courage-498515-g0 --quiet
gcloud compute instances set-service-account jcv-code-dev --no-service-account --no-scopes --zone asia-east1-b --account joyce.lee@cctech-support.com --project serious-courage-498515-g0 --quiet
gcloud compute instances start jcv-code-dev --zone asia-east1-b --account joyce.lee@cctech-support.com --project serious-courage-498515-g0 --quiet
```

## 本機設定回退

原始 controller 與 unit 備份及每檔 SHA 在 `.tmp/APP-26/backups/manifest.json`。準備階段 controller 尚未切換。新增開機檔若需撤回，先停用新增 unit，再依 manifest 恢復原件；本次三個 unit 與 boot script 原先不存在，所以移除新增檔即可，不碰 Herdr 對話或任務資料：

```bash
systemctl --user disable --now jcv-herdr-recovery.timer jcv-herdr-recovery.service jcv-post-boot-check.service
rm /home/chenkuichen/.config/systemd/user/jcv-herdr-recovery.timer /home/chenkuichen/.config/systemd/user/jcv-herdr-recovery.service /home/chenkuichen/.config/systemd/user/jcv-post-boot-check.service /home/chenkuichen/.config/jcv-development/tools/dev-boot.py
systemctl --user daemon-reload
```

撤回 runtime 權限只移除這一筆 CI instance binding，不覆寫整份 IAM policy；SA／自訂角色留存待本人另決定，不自動刪除：

```bash
gcloud compute instances remove-iam-policy-binding jcv-ci-1 --zone asia-east1-b --member=serviceAccount:jcv-ci-controller@serious-courage-498515-g0.iam.gserviceaccount.com --role=projects/jcv-code-dev-20261005/roles/jcvCiInstanceWake --account joyce.lee@cctech-support.com --project jcv-code-dev-20261005
```

## 尚未證明

新機型／SA 成功套用、桌面 App 自動重試、所有進行中工作自動續跑、CI 新身分三輪 timer 與冷喚醒、無個人帳號的實機驗證、兩端新 revision／SHA 一致，均未完成。第一次救援開機與 Assistant 接回已有證據，但 worker 未全部自動續跑；不能將它稱為原換型任務完成。本人已暫停換型，沒有自動重試或配額申請待執行。

Codex 0.167.2 的指定互動唯讀 reviewer 已親跑：讀檔 exit 0；唯一受控寫入 exit 1、`OSError: [Errno 30] Read-only file system`，寫入對照檔雜湊未變。這是更新後沙箱實測，不是本任務程式碼複審；沒有變更 AppArmor profile 或 sysctl。
