# APP-26 開發機換型與 CI 無金鑰認證

本人於 2026-11-13 同意 `jcv-code-dev` 改為 `e2-custom-16-24576`，同一次停機掛 CI 專屬帳號。本文件記錄準備與執行界線；**準備完成不代表已換型、已重開成功或已切換 CI。** 實跑收據保留在開發機 `.tmp/APP-26/`，不進 Git。

## 費用與配額

2026-11-13 查 [官方 E2 custom 定價](https://cloud.google.com/products/compute/pricing/general-purpose#e2-custom-vcpus-and-memory)，實際選 Taiwan (`asia-east1`)：CPU 每 vCPU-hour US$0.02290217、記憶體每 GiB-hour US$0.003069707，均為按用量計價的 custom 單價。每月以 730 小時比較：

| 機型 | 每小時 | 每月運算費 |
| --- | ---: | ---: |
| 12 vCPU／32 GiB | US$0.373056664 | US$272.33 |
| 16 vCPU／24 GiB | US$0.440107688 | US$321.28 |
| 增額 | US$0.067051024 | **US$48.95** |

31 天共 744 小時的增額約 US$49.89，也低於本人 US$60 上限。不假設承諾折扣或帳戶議價；原有磁碟、保留 IP、網路費沒有納入運算費小計，稅與匯率未估。

同日 native region 查詢：`CPUS limit=32 usage=12`；`E2_CPUS limit=8 usage=0`。[官方配額表](https://cloud.google.com/compute/resource-usage#cpu_quota) 列 E2 與 N1 共用 `CPUS`；換型後使用量為 16，不是把另一台 16 核相加。machine-types API 回讀目標 `guestCpus=16 memoryMb=24576`；這不保證停開機當下的實體容量。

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

自檢在復原入口與 timers.target 後跑，最多等 Assistant 程序啟動一分鐘；比較停機前 enabled units、active timers、四個 Assistant 的原 terminal、CPU、記憶體、VM id、metadata SA、linger 與 shared-context。報告寫 `.tmp/APP-26/post-boot-report.md`／JSON，任何失敗呼叫 `herdr-task alert`。實際重開前不執行這份自檢，因為當前硬體仍是舊規格。

快照命令（停機協調結束後再跑一次，才是最後基線）：

```bash
python3 -B /home/chenkuichen/.config/jcv-development/tools/dev-boot.py snapshot
```

準備時發現 `p4-stability-cont.timer`／service 是 transient，每小時 :40 呼叫既有 `cont.sh`，重開會消失。app Assistant 協調後於 04:28 回覆 P1／P3／P4 均已停在安全點，P4 已自行停用這份排程、不需保留；本輪 native 回讀 inactive，最後快照已排除它。沒有代替 P4 修改業務排程。

本人確認使用電腦上的 Herdr 桌面 App 透過 SSH 連線；VM 無法讀到該端設定與原碼，所以自動重試列為未證明。**開機後若 App 沒自動連上，關掉 App 重開一次即可，IP 不變。**

## 外部操作與救援

完整腳本正本在 `maintenance/app26-cloudshell.sh`，交外部執行的副本在 `/home/chenkuichen/app/.tmp/APP-26/cloudshell.sh`。worker **不得執行**。Assistant 協調其他工作安全收尾、核對準備完成後，在 Google Cloud Shell 貼上全文。腳本只接受 11/13 06:30 前的本次窗口，先核原 VM id／機型／無 SA／固定 IP，才依序 stop → TERMINATED → 換型 → 掛 SA → start → RUNNING → native readback。

主流程總時限 15 分鐘；有 EXIT 救援與 Cloud Shell 端獨立背景看守，錯誤時在 VM 已關機的情況回復原機型、卸 SA、再開機。救援以鎖避免兩個看守同時變更。Cloud Shell 必須保持運作；GCP 容量、網路與 SSH/App 的實際恢復時間仍待實測，不能從腳本推論一定在半小時內成功。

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

真正停開機與新機型／SA 回讀、半小時內復原、桌面 App 自動重試、所有進行中工作續接、CI 新身分三輪 timer 與冷喚醒、無個人帳號的實機驗證、兩端新 revision／SHA 一致，都必須在 Assistant 觸發的開機後續作補證。局部測試、unit enabled、目前 recovery 一次成功，均不能代替上述結果。
