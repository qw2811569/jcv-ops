# 開發機自架 CI runner

這套工具把 CI 放在已付費的 `jcv-code-dev`，不新增 VM，也不使用 GitHub hosted 分鐘。**程式交付不等於已上線**；要有本次 runner／job／主機收據才可說 CI 恢復。本人不用提供或貼出 token；系統操作由 Assistant 外層代跑。

自架 runner 的計算時間依[GitHub 官方計費說明](https://docs.github.com/en/billing/concepts/product-billing/github-actions)免費、不減少帳號內含的計算額度；但 `actions/upload-artifact` 與 `actions/cache` 使用的儲存額度另計，自架仍會消耗。這套工具不改付款、spending limit 或儲存設定，也不保證既有 artifact／cache 儲存免費。驗收須查看 job 是否因儲存額度失敗；若有就留失敗收據、交外層判斷，不能加付款、放大額度、刪既有原件或略過上傳來換綠燈。

## 計畫與邊界

本票決策見根目錄 `PLAN.md` 的 OPS-22 條目，下面的 OPS-22 段落是當次升級入口。OPS-21 是已合併的起點，其安裝與歷史失敗收據保留供查核。只改本 repo 的任務路徑，不執行正式機操作、不開 `jcv-ci-1`、不動帳單、不改 repo 可見性。

- P1 兩個實例，其他四庫各一個；一個實例同時只接一個 job。兩個 P1 共用標籤，不保證短 job 一定分到第二個，兩者都在跑長 job 時仍會排隊。
- 六個服務共同進 `jcv-code-dev-ci.slice`。slice 是 systemd 的共同資源容器，`CPUQuota=400%` 代表整組最多用約四核 CPU；開發機有十二核，保留其餘計算容量給開發。`MemoryMax=12G` 是整組硬上限，從 8G 放寬是因 OPS-21 外層 30 分鐘採樣最高 8171 MiB、`memory.events max=3484`、`oom_kill=0`，已碰到舊上限；這是 brief 提供的舊收據，不是本票新量測。全機約 31 GiB、平常可用約 22 GiB，增加 4 GiB 仍保留開發空間，但超量仍可能讓 job 被 OOM 終止。`Nice=10` 讓 CI 的 CPU 優先度低於一般開發程序。
- `AllowedCPUs=8-11` 把整組 CI 限在四顆邏輯 CPU；CI 不使用 0–7，讓互動工作仍有這八顆可用，其他程式的 CPU 範圍不改。CPU quota 限制的是 CPU 時間，不會讓 `os.cpus().length` 從全機十二核變四，也不保證全機 load average 小於四；cpuset 才限制可執行範圍。兩個 P1 服務另設 `VITEST_MAX_WORKERS=2`，由 `manage.py` 同名固定常數產生，其他 repo 不設。兩個重 job 同時跑時，Vitest 合計最多四個 worker；仍與其他 CI 工作共用四核配額。
- P1 必須先讀 `VITEST_MAX_WORKERS`，未設才用 `os.availableParallelism()`；舊 `os.cpus()` 不受 cpuset 限制，不能拿它決定並行度。[Node 22 官方說明](https://github.com/nodejs/node/blob/v22.x/doc/api/os.md#oscpus)也要求改用 availableParallelism。Assistant t1h0 回報首個完整 run 44046028791 的 Vitest 為 15 files failed／1015 passed／3 skipped，主要為 test／hook timeout，並判讀十二個 forks 擠進四核配額是原因；當時記憶體取樣峰值 8759 MiB／12288、OOM kill 增量零。這是原生失敗與外層根因判讀，不能當完整綠燈。`sample` 同時留全機 load 與 slice 計數，不能把其他工作的負載算成 CI，也不把 CPU 限制當成磁碟／網路上限。
- `ghrunner` 是專用系統帳號，nologin、無補充群組、無 sudo。服務額外用 `ProtectHome=yes`、`NoNewPrivileges=yes`、唯讀系統及固定可寫實例目錄。五庫共用帳號，這不是容器或每庫不同 UID 的隔離；只接本人信任的私有 repo 程式。
- runner、`_work`、HOME 與工具快取在 `/mnt/data/gh-runner/<instance>/`。TMPDIR 改用資料碟 `/mnt/data/ght/<代號>`，目前每條 16 bytes，工具限制不超過 20 bytes，避免 Unix socket 的 Linux 108 bytes 上限。短路徑是 root 擁有、固定指向該實例 `/mnt/data/gh-runner/<instance>/_tmp-ops22` 的 symlink；實體目錄獨立、ghrunner 0700，與 `_work` 同裝置。父目錄 `/mnt/data/ght` 為 root 0755，ghrunner 不能替換這個 alias。service 保留唯一 ReadWritePaths=自身 runner root，短路徑解析後也在這個範圍，不額外把 TMPDIR 做成另一個 bind mount；config 卸載暫存另只放行自己的實體 TMPDIR。`PrivateTmp=yes` 保留，直接使用 `/tmp` 的程式仍有私有根碟暫存，停止服務後由 systemd 移除；TMPDIR 現在寫資料碟，不會隨停服務自動清除，改由下述閒置清理處理。根碟低於 15 GiB 時，外層先停止接新 job、等已接工作結束，再停服務清理；資料碟仍以 20 GiB 為安全值。
- root 管理狀態及初次註冊設定備份放 `_control/`，job 讀不到。註冊／移除使用由官方 archive 產生、root 保護的 `_runtime-2.338.2` 程式，以唯讀 bind mount 掛進專用工作目錄；job 無法改寫或 rename 換掉執行中的程式。這兩種 config 操作也在相同 slice、Nice、檔案系統隔離及 KillMode=control-group 下執行，結束後確認無殘留程序。不使用舊的 `ci-control/` 喚醒機制。

| repo | runner 名稱 | labels（除共同的 self-hosted、linux、x64、jcv-code-dev-ci） |
| --- | --- | --- |
| portfolio-dashboard | jcv-code-dev-ci-portfolio-dashboard | 無 |
| portfolio-dashboard（第二實例） | jcv-code-dev-ci-portfolio-dashboard-2 | 同第一實例 |
| jcv-ops | jcv-code-dev-ci-jcv-ops | 無 |
| jcv-self-media | jcv-code-dev-ci-jcv-self-media | 無 |
| jcv-courses | jcv-code-dev-ci-jcv-courses | jcv-ci-1、p4 |
| jcv-podcast | jcv-code-dev-ci-jcv-podcast | jcv-ci-1、jcv-podcast |

`jcv-ci-1` 在這裡只是相容既有 workflow 的 label，並未開啟那台機器。**任何實例都不掛 `jcv-dev`**。P1 的路由與變數順序見 [handoffs.md](handoffs.md)。

CLI 的位置參數是實例 ID。第二個 P1 用 `portfolio-dashboard-2`：目錄 `/mnt/data/gh-runner/portfolio-dashboard-2`、unit `jcv-code-dev-ci@portfolio-dashboard-2.service`、控制狀態 `_control/portfolio-dashboard-2.json`、初次註冊備份 `_control/registered/portfolio-dashboard-2/`；遠端 repo 仍是 `qw2811569/portfolio-dashboard`。`remove`／`purge` 各別作用，`inspect`／`destroy` 涵蓋六實例，舊五實例不用改名或搬憑證。

| 實例 | TMPDIR |
| --- | --- |
| portfolio-dashboard | /mnt/data/ght/p1 |
| portfolio-dashboard-2 | /mnt/data/ght/p2 |
| jcv-ops | /mnt/data/ght/op |
| jcv-self-media | /mnt/data/ght/rs |
| jcv-courses | /mnt/data/ght/p4 |
| jcv-podcast | /mnt/data/ght/p3 |

短目錄 ownership／建立意向留在 root 保護的 `_control/short-tmp/`。工具先記意向再建立，重試不清內容；未知既有 namespace／實例目錄、任意 symlink、owner／mode 或裝置漂移都拒絕，不接管；唯一例外是有 root 意向紀錄、root 擁有且 readlink 目標與實例實體目錄完全相符的固定 alias。若建立中斷，保留原件與意向交外層核對；只會自動接續已有意向、空的 root 0700 實例目錄之 chown。`remove` 保留短目錄供核對；確認遠端消失後 `purge` 才清對應短目錄與意向。`destroy` 要求全部已 purge、namespace 空且只剩已知 owner 紀錄，有未知資料就停，不刪其他目錄。資料碟掛載仍必須通過 host gate。

## OPS-22 外層固定操作

本節全部由 Assistant 外層執行；worker 不執行 sudo、GitHub 寫入、安裝或重啟。只在 reviewed commit 上操作。Assistant 已提供本票 shared-context `PASS`（revision 139、state SHA `bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba`），這是外層回報，不冒稱 worker 執行；操作時若來源已更新，外層先重跑下列 check。各命令失敗即停，不加 `|| true`。

```bash
cd /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-22-ci-p1-tmpdir
set -euo pipefail
set +x
git status --short
git rev-parse HEAD
python3 /home/chenkuichen/.config/jcv-development/shared-context.py check
python3 -B ci-runner/test_manage.py
python3 -B ci-runner/test_cleanup.py
python3 -B ci-runner/test_drain.py
python3 -B scripts/check.py
mkdir -p .tmp/ops22-proof/native
```

不能只讀一次 busy=false 就停服務，因為查完後仍可能接到新 job。先用 `drain.py` 停止接單：保存原 labels → 清空全部自訂 labels → 逐一讀回 → 等既有 job 完成、沒有 Runner.Worker 並連續靜止 30 秒，最後才允許 stop。drain 不停止服務、不取消 job，也不修改 workflow；原來排隊的工作繼續等。

這個做法有明確前提：**所有可能派到這些 runner 的自架路由，都必須要求至少一個自訂 label**，不能只寫 self-hosted／linux／x64。Assistant t1h0 在本票核對五庫預設分支與 RS `research/entry-20261112`，確認都符合，並明確授權暫時移除／恢復 labels；P1 舊路由要求 jcv-dev／jcv-ci-1、bootstrap 要求 jcv-staging-ci-1307-20261009，P3／P4 要求相容標籤，OPS／RS 要求 jcv-code-dev-ci。這是當次外層核對，不是 worker 親查，也不是未來保證。以後路由有改就先重驗；若有只靠預設 labels 的 job，停止維護，不使用這個 drain。操作期間不要有其他管理者平行安裝／啟停／更改 labels。

先挑 P1 沒有兩小時 verify-local 在跑的時段。每次維護用新的 `--state` 路徑，檔案只有公開 runner metadata 與原 labels、不含 token，必須保留到恢復成功。首次升級用以下固定檔名；同次部分失敗可沿原檔重試 pause，不重拍已清空的清單覆蓋原件。

```bash
python3 -B ci-runner/idle.py > .tmp/ops22-proof/native/idle-before-stop.json
python3 -m json.tool .tmp/ops22-proof/native/idle-before-stop.json
python3 -B ci-runner/drain.py pause --state .tmp/ops22-proof/native/upgrade-labels.json
# 上條只有預覽；確認原清單與路由前提後，才由外層寫 GitHub。
python3 -B ci-runner/drain.py pause --state .tmp/ops22-proof/native/upgrade-labels.json --apply
python3 -B ci-runner/drain.py wait --state .tmp/ops22-proof/native/upgrade-labels.json --timeout 7200
```

目前只有 OPS-21 五實例時，先停這五個。已裝第二實例的後續維護則加上 `jcv-code-dev-ci@portfolio-dashboard-2.service`；不要對不存在的第二服務執行會回非零的 stop。

```bash
sudo -n systemctl stop jcv-code-dev-ci@portfolio-dashboard.service jcv-code-dev-ci@jcv-ops.service jcv-code-dev-ci@jcv-self-media.service jcv-code-dev-ci@jcv-courses.service jcv-code-dev-ci@jcv-podcast.service
systemctl show jcv-code-dev-ci@portfolio-dashboard.service jcv-code-dev-ci@jcv-ops.service jcv-code-dev-ci@jcv-self-media.service jcv-code-dev-ci@jcv-courses.service jcv-code-dev-ci@jcv-podcast.service -p ActiveState -p ControlGroup
```

所有服務停止後，核對既有臨時 drop-in **恰為下列內容**、root 擁有、0644、非 symlink。不存在表示外層已移除，跳過這一小段；有未知內容就停，不刪其他 drop-in。固定順序是移除臨時 drop-in → 套正式設定 → 閒置後重啟。

```bash
sudo -n stat -c '%u:%a %n' /etc/systemd/system/jcv-code-dev-ci@portfolio-dashboard.service.d/ops21-tmpdir.conf
sudo -n cat /etc/systemd/system/jcv-code-dev-ci@portfolio-dashboard.service.d/ops21-tmpdir.conf
# 預期 root 0644，內容只有 [Service] 與 Environment=TMPDIR=/tmp。
sudo -n test ! -L /etc/systemd/system/jcv-code-dev-ci@portfolio-dashboard.service.d/ops21-tmpdir.conf
sudo -n rm -- /etc/systemd/system/jcv-code-dev-ci@portfolio-dashboard.service.d/ops21-tmpdir.conf
sudo -n systemctl daemon-reload
set -o pipefail
python3 -B ci-runner/idle.py | sudo -n python3 -I ci-runner/manage.py upgrade --apply
```

`upgrade` 要求 60 秒內 API 快照中的 busy=false、ID／名稱符合初次註冊狀態，且 labels 只有 self-hosted／linux／x64，表示仍保持停止接單；全部六實例及 config unit 已停止且 cgroup 空。只接受完整 OPS-21、OPS-22 v1（12G／私有 /tmp）、v2（加 CPU 範圍與 P1 workers）或 v3（資料碟短 TMPDIR）服務內容；P1 v2／v3 只識別已知的 2／3-worker 版本，未知欄位或值拒絕。slice 仍為 v2。也核對實際 FragmentPath／DropInPaths，包含 template、前綴與 runtime 的有效 drop-in。所有 unit 前提通過後，先建立／驗證每個已安裝實例的短目錄，再改 unit。原件存 `_control/ops22-unit-backup/<來源完整內容的 SHA-256>/<unit>`，第一次平面備份保持原樣。它重建空 slice、不啟動 runner，也不建立工具外的 drop-in；ghrunner 無 sudo、ProtectHome、NoNewPrivileges、唯讀系統均保留。

升級後先保持停止接單及停止服務，直接跑以下五實例清理；此時沿用 upgrade-labels.json，不再次 pause 或拍攝已清空的原清單。清理政策見下節。預設兩碟都足夠會 skipped，若本票要真清理，外層先依 live 資料碟數字選較高的 --min-free-gib，兩條清理命令用相同值並留理由。

```bash
df -B1 / /mnt/data > .tmp/ops22-proof/native/disk-after-upgrade-stop.txt
python3 -B ci-runner/idle.py | sudo -n python3 -I ci-runner/manage.py cleanup --apply > .tmp/ops22-proof/native/cleanup-dry-run.txt
python3 -B ci-runner/idle.py | sudo -n python3 -I ci-runner/manage.py cleanup --apply --delete > .tmp/ops22-proof/native/cleanup-delete.txt
df -B1 / /mnt/data > .tmp/ops22-proof/native/disk-after-cleanup.txt
```

磁碟足夠後才恢復原 labels，讀回成功再安裝第二實例、啟動原服務。升級或清理失敗就保持停止，不跳到重啟；要放棄維護時，外層先核對設定可回復、磁碟足夠，再恢復 labels。label 恢復失敗時仍保留原清單，不猜值、不取消排隊工作：

```bash
python3 -B ci-runner/drain.py restore --state .tmp/ops22-proof/native/upgrade-labels.json
python3 -B ci-runner/drain.py restore --state .tmp/ops22-proof/native/upgrade-labels.json --apply
python3 -B ci-runner/idle.py > .tmp/ops22-proof/native/labels-restored.json
```

如果自動恢復被未知 labels 擋住，先人工核對原檔中的 repo／id／labels 與 live ID 完全相同，再對該 ID 用下列固定形狀手動恢復。原檔裡 labels 的 type=custom 才放入 body；例子是 P1，`<ID>` 必須換當次原檔 ID。P3 原清單為 jcv-code-dev-ci、jcv-ci-1、jcv-podcast；P4 為 jcv-code-dev-ci、jcv-ci-1、p4；OPS／RS 與 P1 同為 jcv-code-dev-ci。若原檔和例子不同，以原檔為依據並先查明漂移原因，不能直接覆蓋。

```bash
gh api --method PUT repos/qw2811569/portfolio-dashboard/actions/runners/<ID>/labels --input - <<'OPS22_LABELS'
{"labels":["jcv-code-dev-ci"]}
OPS22_LABELS
gh api repos/qw2811569/portfolio-dashboard/actions/runners/<ID> --jq '{id,name,status,busy,labels}'
```

如果 upgrade 失敗，服務保持停止，先存錯誤與 unit hash 交外層核對，不手補註冊旗標；需要還原時，外層核備份為原 unit 的完整內容後，把本次改動的 unit 從 `_control/ops22-unit-backup/` 還原，再 daemon-reload／重建空 slice。回到 8G 與長 TMPDIR 會帶回舊問題，P1 仍需原先的私有 `/tmp` drop-in 才可運作；不能直接把故障設定當成功回退。新增第二實例的回退則走本文 remove → 遠端 ID／名稱消失 → purge，不影響第一實例。

### 安裝第二個 P1，然後讀回

外層先查 P1 private=true、第二個名稱不存在；不使用 `--replace`。同一 shell 保留 `set +x`、`pipefail`。

```bash
gh api repos/qw2811569/portfolio-dashboard --jq .private
gh api --paginate repos/qw2811569/portfolio-dashboard/actions/runners --jq '.runners[] | {id,name,status,busy,labels:[.labels[].name]}'
python3 -B ci-runner/manage.py install portfolio-dashboard-2
set +x
set -o pipefail
gh api -X POST repos/qw2811569/portfolio-dashboard/actions/runners/registration-token --jq .token | sudo -n python3 -I ci-runner/manage.py install portfolio-dashboard-2 --apply
sudo -n systemctl start jcv-code-dev-ci@portfolio-dashboard.service jcv-code-dev-ci@jcv-ops.service jcv-code-dev-ci@jcv-self-media.service jcv-code-dev-ci@jcv-courses.service jcv-code-dev-ci@jcv-podcast.service
sudo -n python3 -I ci-runner/manage.py inspect --apply > .tmp/ops22-proof/native/inspect.txt
systemctl show jcv-code-dev-ci.slice -p MemoryMax -p CPUQuotaPerSecUSec -p AllowedCPUs -p EffectiveCPUs
systemctl show jcv-code-dev-ci@portfolio-dashboard.service jcv-code-dev-ci@portfolio-dashboard-2.service -p Environment -p PrivateTmp -p User -p Slice
systemctl cat jcv-code-dev-ci@portfolio-dashboard.service
```

預期 `MemoryMax=12884901888`、`CPUQuotaPerSecUSec=4s`、`AllowedCPUs=8-11`、`EffectiveCPUs=8-11`；P1 的 TMPDIR 分別為 `/mnt/data/ght/p1`、`/mnt/data/ght/p2`，兩服務 `VITEST_MAX_WORKERS=2`、`PrivateTmp=yes`、`User=ghrunner`、共同 slice，且臨時 drop-in 已不存在。第二實例安裝完成會自動啟動。若安裝中斷就保留失敗原件，依既有解除／重裝流程，不覆寫第一個實例。

### 已有六實例時重套 CPU 與 P1 worker 設定

首輪原生完整 CI 失敗後，Assistant 已授權這個補充升級；只在新提交審過且完整 checks 通過後執行。不重新安裝或註冊任何 runner，不覆寫前一輪收據。重驗前述路由前提後，用新的 `cpu-labels.json` 保存原 labels，按相同步驟排空；這段不需要再刪已不存在的臨時 drop-in。

```bash
set -euo pipefail
set +x
python3 -B ci-runner/drain.py pause --state .tmp/ops22-proof/native/cpu-labels.json
python3 -B ci-runner/drain.py pause --state .tmp/ops22-proof/native/cpu-labels.json --apply
python3 -B ci-runner/drain.py wait --state .tmp/ops22-proof/native/cpu-labels.json --timeout 7200
sudo -n systemctl stop jcv-code-dev-ci@portfolio-dashboard.service jcv-code-dev-ci@portfolio-dashboard-2.service jcv-code-dev-ci@jcv-ops.service jcv-code-dev-ci@jcv-self-media.service jcv-code-dev-ci@jcv-courses.service jcv-code-dev-ci@jcv-podcast.service
systemctl show jcv-code-dev-ci@portfolio-dashboard.service jcv-code-dev-ci@portfolio-dashboard-2.service jcv-code-dev-ci@jcv-ops.service jcv-code-dev-ci@jcv-self-media.service jcv-code-dev-ci@jcv-courses.service jcv-code-dev-ci@jcv-podcast.service -p ActiveState -p ControlGroup
python3 -B ci-runner/idle.py | sudo -n python3 -I ci-runner/manage.py upgrade --apply
systemctl show jcv-code-dev-ci.slice -p MemoryMax -p CPUQuotaPerSecUSec -p AllowedCPUs -p EffectiveCPUs
test "$(systemctl show jcv-code-dev-ci.slice -p EffectiveCPUs --value)" = 8-11
systemctl show jcv-code-dev-ci@portfolio-dashboard.service jcv-code-dev-ci@portfolio-dashboard-2.service -p Environment -p PrivateTmp -p User -p Slice -p DropInPaths
# 在共同 slice 裡用 ghrunner 真身分驗 Node，而非在互動 shell 猜可用核數。
sudo -n systemd-run --wait --pipe --collect --unit=jcv-code-dev-ci-capacity-probe --property=Slice=jcv-code-dev-ci.slice --property=User=ghrunner --property=Group=ghrunner --property=NoNewPrivileges=yes --property=ProtectHome=yes --property=ProtectSystem=strict --property=PrivateTmp=yes --property=ProtectControlGroups=yes --property=CapabilityBoundingSet= /opt/gh-runner-tools/bin/node -e 'const os=require("node:os"); console.log(JSON.stringify({logicalCpus:os.cpus().length,availableParallelism:os.availableParallelism()})); if(os.availableParallelism()!==4) process.exit(1)'
df -B1 / /mnt/data
```

`AllowedCPUs` 只在 cgroup v2 有效，且可能受 parent 限制；`EffectiveCPUs` 與 probe 的 `availableParallelism=4` 才是實際驗收。來源是本機 `systemd.resource-control(5)` 的 AllowedCPUs／EffectiveCPUs 說明。兩個 P1 的 Environment 必須都含目前常數值，其他四個服務不得新增此變數。上述任一檢查失敗就保持停止接單；根碟／資料碟仍需各至少 15／20 GiB，低於安全值先走清理。全部通過後才恢復原 labels 與啟動：

```bash
python3 -B ci-runner/drain.py restore --state .tmp/ops22-proof/native/cpu-labels.json
python3 -B ci-runner/drain.py restore --state .tmp/ops22-proof/native/cpu-labels.json --apply
sudo -n systemctl start jcv-code-dev-ci@portfolio-dashboard.service jcv-code-dev-ci@portfolio-dashboard-2.service jcv-code-dev-ci@jcv-ops.service jcv-code-dev-ci@jcv-self-media.service jcv-code-dev-ci@jcv-courses.service jcv-code-dev-ci@jcv-podcast.service
sudo -n python3 -I ci-runner/manage.py inspect --apply > .tmp/ops22-proof/native/cpu-inspect.txt
```

接著由 P1 重跑新 exact SHA；新採樣放 `.tmp/ops22-proof/native/cpu-load.jsonl`，需要續段就用 `cpu-load-2.jsonl`，不要覆蓋首輪失敗的 load。slice 已重建，計數可能歸零，不能把前後兩輪串算增量。

**worker 數調整：** Assistant 轉述 hosted 四核 Vitest 約 51 分鐘、P1 步驟預算 90 分鐘；兩個 worker 估 60–80 分鐘，這是估計，尚未由本次重跑證明。若實測接近 90 分鐘，由外層與 P1 核對後，把 `manage.py` 頂部唯一的 `VITEST_MAX_WORKERS = 2` 改成 `3`；P1 的自架 workflow 目前也明設 2，會覆蓋服務繼承值，因此 P1 任務須同步調整並讀回新 job 的實際值，本工具不代改 P1。接著執行三組單元測試及 `scripts/check.py`、提交並重新審查，再以新 state 路徑重走本節 drain→stop→upgrade→讀回→restore→start；不要手補環境 drop-in，也不改 CPU quota 或測試時限。工具識別既有 2／3-worker 完整 bytes，改這個常數即可重套。改成 3 時兩個重 job 合計最多六個 worker，仍共用四核，必須重驗逾時與資源。若要回復前值，同樣修改常數、驗證及排空重套；原生回退效果不能由本機測試代替。

### 已有六實例時重套資料碟短 TMPDIR

Linux 的硬連結要求同一個掛載範圍，只有 st_dev 相等仍不夠；systemd 會為獨立 ReadWritePaths 建立 bind mount。來源為本機 link(2) EXDEV 說明與 [systemd v255 namespace.c](https://github.com/systemd/systemd/blob/v255/src/core/namespace.c#L1537)。因此使用 root 保護的短 alias 指向自身原有可寫 root 內的目錄，service 不增加另一個 ReadWritePaths。硬連結 probe 刻意像 P1 一樣 realpath 暫存；Unix socket 使用短 TMPDIR 字串。若程式自行把 socket 的路徑 realpath，字串仍可能變長，所以實際 socket probe 與 P1 完整重跑都必須通過。

CPU／2-worker 重跑 run `44097043307` 的 Vitest 已無逾時，63 分鐘在 90 分鐘預算內；但 1 file failed／1030 passed／3 skipped，唯一失敗是 `release-cwd-app-compat.test.mjs` 從資料碟 node_modules 硬連結到根碟 `/tmp/portfolio-vitest` 時 `EXDEV`。這是 Assistant t1h0 當時的原生失敗回報。R6 改用同資料碟短路徑 alias，CPU／workers／12G 均不變；原 `/tmp` 選擇的失敗收據保留。以下全部交外層，須對應提交的完整 checks 與審查通過後才執行，先重驗前述 label 路由前提。

2026-11-18 原生進度：P1 修正跨碟測試後，head `e9b8405ad80367ba3255509da80385b2fbebeb10` 的 [verify-local 完整成功](https://github.com/qw2811569/portfolio-dashboard/actions/runs/44164695982/job/134327893524)，同 run 其餘兩個 job 也成功；這是在 v2 私有 `/tmp` 下的結果。外層再依本節重套 v3，兩個 P1 的真硬連結與 71-byte Unix socket probe 均成功、六服務 active、隔離檢查 DENIED；這些探針不代替 v3 完整 CI，工作與採樣結果另記本票 proof。

```bash
cd /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-22-ci-p1-tmpdir
set -euo pipefail
set +x
df -B1 / /mnt/data > .tmp/ops22-proof/native/tmp-disk-before-stop.txt
python3 -B ci-runner/drain.py pause --state .tmp/ops22-proof/native/tmp-labels.json
python3 -B ci-runner/drain.py pause --state .tmp/ops22-proof/native/tmp-labels.json --apply
python3 -B ci-runner/drain.py wait --state .tmp/ops22-proof/native/tmp-labels.json --timeout 7200
sudo -n systemctl stop jcv-code-dev-ci@portfolio-dashboard.service jcv-code-dev-ci@portfolio-dashboard-2.service jcv-code-dev-ci@jcv-ops.service jcv-code-dev-ci@jcv-self-media.service jcv-code-dev-ci@jcv-courses.service jcv-code-dev-ci@jcv-podcast.service
systemctl show jcv-code-dev-ci@portfolio-dashboard.service jcv-code-dev-ci@portfolio-dashboard-2.service jcv-code-dev-ci@jcv-ops.service jcv-code-dev-ci@jcv-self-media.service jcv-code-dev-ci@jcv-courses.service jcv-code-dev-ci@jcv-podcast.service -p ActiveState -p ControlGroup
python3 -B ci-runner/idle.py | sudo -n python3 -I ci-runner/manage.py upgrade --apply
systemctl show jcv-code-dev-ci@portfolio-dashboard.service jcv-code-dev-ci@portfolio-dashboard-2.service -p Environment -p ReadWritePaths -p PrivateTmp -p User -p Slice -p DropInPaths
systemctl show jcv-code-dev-ci.slice -p MemoryMax -p CPUQuotaPerSecUSec -p AllowedCPUs -p EffectiveCPUs
stat -c '%u:%g %a %n' /mnt/data/ght
ls -ld /mnt/data/ght/{p1,p2,op,rs,p4,p3}
sudo -n stat -L -c '%u:%g %a %d %n' /mnt/data/ght/{p1,p2,op,rs,p4,p3}
sudo -n stat -L -c '%u:%g %a %d %n' /mnt/data/gh-runner/{portfolio-dashboard,portfolio-dashboard-2,jcv-ops,jcv-self-media,jcv-courses,jcv-podcast}/_work
df -B1 / /mnt/data > .tmp/ops22-proof/native/tmp-disk-after-stop.txt
```

`stat -L` 會沿 alias 走進 ghrunner 的 0700 runner root，所以兩行權限／裝置讀回由外層使用 `sudo -n`；一般使用者會 Permission denied，應保留目錄權限。

先核六服務已停止、upgrade PASS；六短路徑的實體目錄均 ghrunner 0700、父目錄 root 0755、各 alias root 擁有且精確指向自身 runner root 的 `_tmp-ops22`，裝置號與相應 `_work` 相同。P1 環境必須對應自己的短路徑，ReadWritePaths 仍只有自身 runner root，PrivateTmp=yes、DropInPaths 空、CPU8-11／400%／12G／兩 P1 各2 workers 均保持。再以真 ghrunner、共同 slice 與服務同樣的可寫範圍，對兩個 P1 各驗一次硬連結與三層 Unix socket；probe 只用唯一的暫存樹，結束自動移除：

```bash
for instance in portfolio-dashboard portfolio-dashboard-2; do
  if [ "$instance" = portfolio-dashboard ]; then code=p1; else code=p2; fi
  sudo -n systemd-run --wait --pipe --collect --unit="jcv-code-dev-ci-tmp-probe-$instance" --property=Slice=jcv-code-dev-ci.slice --property=User=ghrunner --property=Group=ghrunner --property=NoNewPrivileges=yes --property=ProtectHome=yes --property=ProtectSystem=strict --property=PrivateTmp=yes --property=ProtectControlGroups=yes --property=CapabilityBoundingSet= "--property=ReadWritePaths=/mnt/data/gh-runner/$instance" "--setenv=TMPDIR=/mnt/data/ght/$code" /usr/bin/python3 -I -c '
import json,os,socket,sys,tempfile
from pathlib import Path
t=Path(os.environ["TMPDIR"]); w=Path(sys.argv[1])
assert os.getuid()!=0 and t.stat().st_uid==os.getuid()
assert t.is_symlink() and t.lstat().st_uid==0 and t.readlink()==w.parent/"_tmp-ops22"
assert t.stat().st_mode & 0o7777 == 0o700 and len(os.fsencode(t))<=20
assert t.stat().st_dev==w.stat().st_dev
with tempfile.TemporaryDirectory(prefix=".ops22-",dir=w) as left,tempfile.TemporaryDirectory(prefix="s-",dir=t) as right:
    src=Path(left)/"package-lock.fixture"; src.write_text("fixture")
    dst=Path(right).resolve()/"hardlink"; os.link(src,dst)
    assert src.stat().st_ino==dst.stat().st_ino
    sock=Path(right)/("a"*20)/("b"*20)/"s"; sock.parent.mkdir(parents=True)
    assert len(os.fsencode(sock))<108
    with socket.socket(socket.AF_UNIX) as probe: probe.bind(str(sock))
    print(json.dumps({"uid":os.getuid(),"TMPDIR":str(t),"target":str(t.resolve()),"pathBytes":len(os.fsencode(t)),"tmpDevice":t.stat().st_dev,"workDevice":w.stat().st_dev,"hardlinkSameInode":True,"socketPathBytes":len(os.fsencode(sock)),"unixSocketBind":True,"availableCpus":len(os.sched_getaffinity(0))}))
' "/mnt/data/gh-runner/$instance/_work" | tee ".tmp/ops22-proof/native/tmp-probe-$instance.txt"
done
```

兩次 probe 都成功且根碟／資料碟各至少 15／20 GiB，才恢復；任一失敗保持停止接單。若空間不足先走閒置清理，不直接 start。新 state 不覆寫前一輪 cpu-labels 或 upgrade-labels。單元測試中的真 Unix socket bind 若被沙箱 EPERM 擋住，仍須外層完整 suite 與這兩次真 probe，不能用 skipped 換綠燈。

```bash
python3 -B ci-runner/drain.py restore --state .tmp/ops22-proof/native/tmp-labels.json
python3 -B ci-runner/drain.py restore --state .tmp/ops22-proof/native/tmp-labels.json --apply
python3 -B ci-runner/idle.py > .tmp/ops22-proof/native/tmp-labels-restored.json
sudo -n systemctl start jcv-code-dev-ci@portfolio-dashboard.service jcv-code-dev-ci@portfolio-dashboard-2.service jcv-code-dev-ci@jcv-ops.service jcv-code-dev-ci@jcv-self-media.service jcv-code-dev-ci@jcv-courses.service jcv-code-dev-ci@jcv-podcast.service
sudo -n python3 -I ci-runner/manage.py inspect --apply > .tmp/ops22-proof/native/tmp-inspect.txt
```

外層先開 `sample --seconds 3600` 存 `tmp-load.jsonl`，未結束時依序續 `tmp-load-2.jsonl`，再由 P1 重跑新 exact SHA。採樣需涵蓋 verify-local 完成；前兩次失敗與 load／cpu-load 保留，不跨重建合併計數。回退至 v2 的 /tmp 會帶回跨裝置硬連結失敗，不能當成成功回退；若必須還原，維持停止接單並交外層核定。短目錄未卸載前不手刪意向紀錄。

### 閒置後清理

本票提供手動固定命令，沒有啟用 timer。後續每次維護先重驗上述路由前提，再 pause／wait；全部排空後才停止**已安裝的全部六服務**，再讀新的 idle 快照送進清理。這樣 listener 不會在查 busy 與 stop 之間接新 job。清理不會替操作者停止忙碌服務，也不刪共用 `/tmp`；停止服務時 systemd 只清私有 `/tmp`，資料碟 TMPDIR 仍保留。停服務前後的根碟數字要各留一次，才能量出這部分。

- 預設資料碟可用低於 20 GiB **或**根碟低於 15 GiB 才掃描。兩者都足夠就明報 skipped，不假裝已刪除。`--min-free-gib` 可按外層當次預算調高資料碟門檻（20..100 GiB），不能降到安全值以下；根碟門檻固定 15 GiB。
- 立即可清的範圍只有 `_work/_temp/*` 與該 repo 的 `_work/<repo>`，包含已結束 job 的 checkout、node_modules 和 build。下一次 job 重新 checkout／安裝；不清整個 `_work`，不清未知工作目錄。
- R6 另清該實例已管理短 TMPDIR 的子項目，視為已結束 job 的暫存，無須等待 cache 的 14 天期限；保留 0700 根目錄、其他實例與含保護名稱的項目。dry-run 沒有可寫範圍，真清理只加該短目錄，不放行整個 `/mnt/data/ght`。root 保護的清理入口改用 `_cleanup-ops22-v3.py`，不覆寫已裝的舊 helper，舊 helper 留到 destroy。
- `_work/_tool/<tool>/<version>`、`_work/_actions/<owner>/<repo>` 及 HOME 下 `.npm`、`.cache/pip`、`.cache/ms-playwright`，只有整個候選樹的所有項目距最後存取／修改／metadata 變更都超過 14 天才可清。`--days` 只接受 7..365。這很保守：某檔案最近用過，就保留整組；不靠建立時間猜「未使用」。noatime／nodiratime 或無可靠 atime 設定時保留全部 cache。O_NOATIME 讀目錄避免 dry-run 自己延後期限；不讀檔案內容。
- 實際刪除程式用 `User=ghrunner`、共同 slice、Nice、唯讀系統及固定可寫範圍。HOME cache 根是掛載點，所以保留根目錄，只刪到期內容，回報 delete-contents。候選根目錄／parent symlink、跨磁碟或不可讀項目保留；checkout 內的 symlink 只解除連結，不追到目標。任何樹含 `.credentials*`、`.runner` 或 `_control` 就保留整棵。實例根目錄、憑證、註冊備份、控制區與根保護工具都不在清理範圍。

以下先留停服務前的數字，再按前節停六實例、核 cgroup；每條 pipe 都重新取得 API 快照。`--apply` 讓外層真的執行受限掃描，**沒有 `--delete` 就不刪工作／cache**。完全不帶 `--apply` 的 `cleanup` 仍只列靜態計畫。

```bash
df -B1 / /mnt/data > .tmp/ops22-proof/native/disk-before-stop.txt
set -euo pipefail
python3 -B ci-runner/drain.py pause --state .tmp/ops22-proof/native/cleanup-labels.json --apply
python3 -B ci-runner/drain.py wait --state .tmp/ops22-proof/native/cleanup-labels.json --timeout 7200
sudo -n systemctl stop jcv-code-dev-ci@portfolio-dashboard.service jcv-code-dev-ci@portfolio-dashboard-2.service jcv-code-dev-ci@jcv-ops.service jcv-code-dev-ci@jcv-self-media.service jcv-code-dev-ci@jcv-courses.service jcv-code-dev-ci@jcv-podcast.service
df -B1 / /mnt/data > .tmp/ops22-proof/native/disk-after-stop.txt
set -o pipefail
python3 -B ci-runner/idle.py | sudo -n python3 -I ci-runner/manage.py cleanup --apply > .tmp/ops22-proof/native/cleanup-dry-run.txt
# 核對 would-delete 範圍、保留項目與門檻後，才真清理。
python3 -B ci-runner/idle.py | sudo -n python3 -I ci-runner/manage.py cleanup --apply --delete > .tmp/ops22-proof/native/cleanup-delete.txt
df -B1 / /mnt/data > .tmp/ops22-proof/native/disk-after-cleanup.txt
# 真清理回傳成功且 resumeAllowed=true 才往下；升級時沿用 upgrade-labels.json。
python3 -B ci-runner/drain.py restore --state .tmp/ops22-proof/native/cleanup-labels.json --apply
sudo -n systemctl start jcv-code-dev-ci@portfolio-dashboard.service jcv-code-dev-ci@portfolio-dashboard-2.service jcv-code-dev-ci@jcv-ops.service jcv-code-dev-ci@jcv-self-media.service jcv-code-dev-ci@jcv-courses.service jcv-code-dev-ci@jcv-podcast.service
```

若當次兩碟都高於門檻，預設真跑只會 skipped。驗收需要真刪除時，外層可依 live 資料碟可用量選較高的 `--min-free-gib`，dry-run 和真清理用同一值，並把理由與值放進收據；不要降低 cache 天數或造測試垃圾充數。清後根碟仍低於 15 GiB 或資料碟低於 20 GiB，會回 resumeAllowed=false 並非零退出，**保持服務停止，不恢復 labels／接單**。這個安全值不因為為了驗收調高觸發門檻而改變。skipped 表示兩碟本來就足夠，仍應在重新接單前讀回 df。清理無法還原可重建的 checkout／cache，刪除前要看 dry-run；來源與憑證保留。掃描時的保留報 keep-unsafe-or-unreadable，刪除中途出錯則報 delete-failed-may-be-partial；子程序非零、管理工具保留這份 JSON，並回 cleanupFailed=true／resumeAllowed=false 後非零退出，即使磁碟已回到安全值也不恢復接單。

### OPS-22 原生驗收

先啟動 `sample`，再由 P1 Assistant 在既有授權流程安排兩個真 job。不得為了驗收觸發 destructive canary，也不改 P1 workflow。本工具只增加容量，不承諾短 job 永不排隊。

```bash
python3 -B ci-runner/manage.py sample --seconds 1800 > .tmp/ops22-proof/native/load.jsonl
```

另一個外層 terminal 在兩個 job 同時執行時，讀回 P1 API（名稱、runner ID、busy、labels），必須兩個指定實例同時 `busy=true`；並收這兩個 job 的 ID、runner_name、started_at／completed_at，證明時間重疊。記錄 P1 CI 的 exact SHA、`verify-local` job 為 completed/success、完整 job URL 與最終 exit。`receipt.py` 已接受 P1 兩個實例，但仍不接受 skipped 代替完整 workflow；若 P1 workflow 正常有其他 skipped job，另留 verify-local 的原生 API 結果，不能把 receipt FAIL 改寫為 PASS。

`sample` 每五秒留 MemoryCurrent、12G 上限、AllowedCPUs／EffectiveCPUs、cgroup 的 cpuset.cpus.effective、cpu.stat、memory.events，以及根碟／資料碟可用 bytes。報最大記憶體相對 12288 MiB 的差距、`max`／`oom_kill` 首末差值，不只看總計；觸頂或取樣未涵蓋重負載就明說。舊 8G 採樣不能冒充這次 12G 實測。proof 第一句說現在 CI 實際在哪裡跑、是否已升級；本機測試、外層原生結果、尚未證明分開。缺雙 busy、verify-local、採樣或真清理前後磁碟數字就維持 Working，因為 ready 會自動合併。

## 外層管理但工具未管理

| 元件 | 管理位置與界線 | 更新期限 |
| --- | --- | --- |
| Node 22.23.5 | 外層驗官方 SHA 後裝在 `/opt/gh-runner-tools/node-v22.23.5-linux-x64`，root 擁有；node／npm／npx symlink 在 `/opt/gh-runner-tools/bin`。manage 不下載、升版或刪除此 Node。 | Node 22 EOL `2027-04-30` 前換受支援版本，期間追安全修補；此日期依本票與 OPS-21 原件。 |
| P1 sudo adapter 與套件白名單 | `/opt/jcv-ci/sudo-deps-check.py`、`/opt/jcv-ci/packages.json`、`/opt/gh-runner-tools/bin/sudo`；安裝／readback 沿 [handoffs.md](handoffs.md#adapter-不需要-sudoers)。它只查已裝套件，不提權、不跑 apt，也不替換真 sudo。manage 不管理這三檔或 OS 套件。 | P1 Playwright／套件白名單更新前核來源 SHA、預裝聯集與正負案例，不能拿舊白名單假過；沒有固定 EOL 日期。 |
| actions/runner pin | manage 管理 v2.338.2 與 SHA，但不自動升版。 | 官方新版發布後 63 天內由外層另票更新 pin／SHA；重大安全更新可能立即拒派。來源及 Node 排程連結見下節。 |

## 版本與秘密

固定 `actions/runner v2.338.2`，官方 linux-x64 archive SHA256：

```text
baebf204307bac6193480852732f0aba2ae97b6c5597c244f4d5558390147c40
```

來源：[GitHub 官方 release](https://github.com/actions/runner/releases/tag/v2.338.2)，2026-11-17 本次以 Moli 讀回，與外層 `gh api` 的 `BEGIN SHA linux-x64` 相符。下載、cache 再用時都驗 hash，解壓用 Python `tarfile` 的 `data` filter 擋路徑跳脫。關閉自動更新是為了釘版本；GitHub 要求禁用自動更新的 runner 在新版本發布後 63 天內更新，重大安全更新可立即拒派，見[官方更新要求](https://docs.github.com/en/actions/hosting-your-own-runners/managing-self-hosted-runners/autoscaling-with-self-hosted-runners#runner-software-updates-on-self-hosted-runners)。到期前另票更新 pin 與 hash，不靠舊 runner 一直跑。

Assistant 補充的原生環境變更：P1 `pr-scope` 未用 setup-node，首次 run `44031098918` 因 `node: command not found` 失敗；外層以 nodejs.org `SHASUMS256.txt` 驗證官方 Node `22.23.5` archive 後，裝到 `/opt/gh-runner-tools/node-v22.23.5-linux-x64`（root:root、go-w），將 node／npm／npx symlink 放 `/opt/gh-runner-tools/bin`，並以 ghrunner 驗得 `v22.23.5`／npm `10.9.9`。Node 不適用 runner 的 63 天規定；依[Node 官方排程](https://github.com/nodejs/Release/blob/main/schedule.json)，Node 22 維護期至 `2027-04-30`，到期前換受支援版本，期間持續追蹤安全修補。

註冊／移除 token 只能由 `gh api --jq .token` 直接 pipe stdin。工具經 stdin fd 把 token 餵給 transient systemd unit，unit 內受保護的入口才放入 `ACTIONS_RUNNER_INPUT_TOKEN` 環境；不放 argv 或 systemd Environment property、不印 config 輸出、不存 token 檔；不用 `tee`、`set -x` 或 command substitution。runner 自己的 `.credentials*` 是持久連線憑證，必須留在權限受限的資料碟，不能貼出或當 proof 上傳。外層不要開這些檔案，`_control/registered/` 的註冊備份也不得貼出或收進 proof。備份在第一個 job 啟動前取得，卸載只用這份設定，不信任 job 可改寫的 `.runner` 或 `.credentials*`。

## OPS-21 歷史操作與首次安裝

以下保留 OPS-21 的交接與回復流程；工作樹路徑、8G 舊收據與該票的三庫門檻都屬歷史。OPS-22 的既有安裝升級、六實例清理與 ready 門檻以本文前面的 OPS-22 段落為準，不在已安裝主機重跑首次 prepare 來覆寫 unit。

以下都在本票工作樹執行，**worker 不執行 sudo、GitHub 寫入或安裝**。先核對 reviewed commit，固定於該版本，不拿未審工作檔安裝；命令失敗即停並留 exit code，不加 `|| true` 讓流程假通過。本文中的 `<SHA>`、`<RUN_ID>`、`<REMOTE_DEFAULT_BRANCH>` 是外層查出的真值，不能原樣執行。

```bash
cd /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-21-ci-runner-repo-ci
git status --short
git rev-parse HEAD
python3 /home/chenkuichen/.config/jcv-development/shared-context.py check
python3 -B ci-runner/manage.py prepare
python3 -B ci-runner/manage.py install jcv-podcast
python3 -B ci-runner/manage.py remove jcv-podcast
python3 -B ci-runner/manage.py purge jcv-podcast
python3 -B ci-runner/manage.py destroy
python3 -B scripts/check.py
```

沒有 `--apply` 時所有管理 action 都只列 JSON，不讀 stdin、不存檔、不註冊。`sample` 是獨立唯讀觀測入口。shared-context 在 worker 因鎖檔唯讀 exit 3，外層本次已提供 revision 139／state SHA `bf7e7fffc494317493b09fc732270e21fac74889465cb899cdafd282db0daaba` 的 PASS；這是外層收據，不是 worker 親跑成功。真正安裝當下仍重跑。

準備帳號與共用 slice，檢查權限及工具：

```bash
sudo -n python3 -I ci-runner/manage.py prepare --apply
sudo -n python3 -I ci-runner/manage.py inspect --apply
sudo -n python3 -I ci-runner/manage.py tools --apply
```

`inspect` 以 ghrunner 的真 UID、清空群組讀取本人家目錄及 gh／gcloud／Codex／.env 路徑，要求 `DENIED`；再檢查不可用 sudo。若此步失敗，**不得註冊或啟動**。slice 尚未啟動時其計數可為零；第一次 runner 起來後必須再讀。

已讀工作流的需求：P3 Node `24.13.1`、Python `3.12` 與另一 job 的 `3.13`；P4 Node `24`、系統 Python3、Chromium 的 OS 依賴與中文字型；OPS Python `3.12`、Node `22`；RS Node `22`、Python3、ffmpeg；P1 由 P1 核對。`tools` 用乾淨 PATH 在 ghrunner 下列版本與 `MISSING`，不借用本人 `~/.local/`。workflow 的 setup-python／setup-node 可將缺的版本安裝到各實例 `_work/_tool`；要用真 job 證明，不把工具存在當已驗。系統工具缺少時由外層安裝到 `/usr` 或獨立 `/opt/gh-runner-tools/`，禁止裝進本人家目錄；工具不會自動執行 apt。

常見 Ubuntu 24.04 套件候選（先核對本機 OS／已裝版本，只裝實際缺項）：`git curl ca-certificates libicu74 libssl3t64 zlib1g liblttng-ust1t64 libkrb5-3`；Chromium 常需 `libnss3 libatk1.0-0t64 libatk-bridge2.0-0t64 libcups2t64 libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 libasound2t64 libpango-1.0-0 libcairo2 fonts-noto-cjk`；RS 另需 `ffmpeg`。實際依已鎖 Playwright 版本與當機套件為準，無 docker／podman 不是本票安裝項。

## Assistant 補充的 P1 上線前條件

P1 的 39 個 WebKit 新增依賴已含在 72 個核准聯集套件，本次逐一 dpkg-query 為 72 已裝／0 缺，APT simulation 為 0 新裝／0 升級／0 移除，因此目前不實裝、不增加根碟套件用量。固定外層模擬／實裝式、來源 SHA、根碟用量與 sudo adapter 的安裝／正負驗收都在 [P1 交接補充](handoffs.md#assistant-補充p1-chromiumwebkit-預裝與-sudo-adapter)。adapter 只檢查預裝，無須 sudoers；保留真 `/usr/bin/sudo` 拒絕檢查。P1 此節完成前先不上線，P3／P4／OPS 可先安裝及驗收。

## OPS-21 首次安裝五個實例

先由外層確認五庫仍是 private，runner 清單沒有同名；不要用 `--replace` 搶既有實例。以下是外層專用指令，registration token 不顯示於輸出；`set +x` 和 `pipefail` 必須在同一個外層 shell 生效。

```bash
set +x
set -o pipefail
gh api -X POST repos/qw2811569/jcv-podcast/actions/runners/registration-token --jq .token | sudo -n python3 -I ci-runner/manage.py install jcv-podcast --apply
gh api -X POST repos/qw2811569/jcv-courses/actions/runners/registration-token --jq .token | sudo -n python3 -I ci-runner/manage.py install jcv-courses --apply
gh api -X POST repos/qw2811569/jcv-ops/actions/runners/registration-token --jq .token | sudo -n python3 -I ci-runner/manage.py install jcv-ops --apply
gh api -X POST repos/qw2811569/jcv-self-media/actions/runners/registration-token --jq .token | sudo -n python3 -I ci-runner/manage.py install jcv-self-media --apply
# P1 完成上節預裝／adapter 驗收後才執行，不擋上面三庫驗收。
gh api -X POST repos/qw2811569/portfolio-dashboard/actions/runners/registration-token --jq .token | sudo -n python3 -I ci-runner/manage.py install portfolio-dashboard --apply
sudo -n python3 -I ci-runner/manage.py inspect --apply
```

同名遠端 runner 檢查範例，五庫各查；不把 `0` 以外的結果當空：

```bash
gh api repos/qw2811569/jcv-podcast --jq .private
gh api --paginate repos/qw2811569/jcv-podcast/actions/runners --jq '.runners[] | {id,name,status,busy,labels:[.labels[].name]}'
```

安裝後服務若失敗，保留狀態、先查 `systemctl status jcv-code-dev-ci@<repo>.service`，不要 dump `.credentials` 或把整份 `_diag` 貼到公開 log。外層可查無秘密的 listener 錯誤；仍不通就按回退清理，不能略過 SHA／帳號／主機 gate。

## 驗真 job 與切開關

全部命令由外層執行，收據只寫本工作樹 `.tmp/ops21-proof/`，不得 commit。先建立目錄；用另一個外層 terminal 在 dispatch **之前**啟動採樣，持續到 job 結束。需要更長時再開下一段，不能事後補樣本：

```bash
mkdir -p .tmp/ops21-proof
python3 -B ci-runner/manage.py sample --seconds 1800 > .tmp/ops21-proof/load.jsonl
```

同時保存 `inspect --apply`、`tools --apply`、`systemctl cat jcv-code-dev-ci.slice` 及五個 service 的真輸出。OPS-21 當時 `CPUQuotaPerSecUSec=4s`、`MemoryMax=8589934592`；OPS-22 改為 `12884901888`。每服務必須 `User=ghrunner`、`Nice=10`、`Slice=jcv-code-dev-ci.slice`。採樣內 `cpuStat` 的使用量增量與相隔秒數可算平均 CPU 核數；quota 的短時間排程誤差和主機其他工作要分開解讀。

GitHub dispatch 接受 branch/tag，不以 `<SHA>` 冒充 ref。外層可建立一個只指向已核准 commit 的臨時 ref `ops21-ci-proof`，不改 repo 檔案；先確認同名 ref 不存在，存在就停：

```bash
gh api repos/qw2811569/jcv-podcast/commits/<REMOTE_DEFAULT_BRANCH> --jq .sha
gh api -X POST repos/qw2811569/jcv-podcast/git/refs -f ref=refs/heads/ops21-ci-proof -f sha=<SHA>
```

P3 順序例外已由 Assistant 於本次同意：現有 dispatch 沒有 override，hosted 又已被拒，故 runner 在線且 inspect 通過後可暫設 false。先讀原值，預期 `true`；成功保留 false，失敗還原 true，留失敗收據：

```bash
gh variable get CI_HOSTED_AVAILABLE --repo qw2811569/jcv-podcast
gh variable set CI_HOSTED_AVAILABLE --repo qw2811569/jcv-podcast --body false
gh workflow run podcast-ci.yml --repo qw2811569/jcv-podcast --ref ops21-ci-proof
gh run list --repo qw2811569/jcv-podcast --branch ops21-ci-proof --event workflow_dispatch --limit 5
gh run watch <RUN_ID> --repo qw2811569/jcv-podcast --exit-status
python3 -B ci-runner/receipt.py jcv-podcast <RUN_ID> --expect-sha <SHA> > .tmp/ops21-proof/p3.json
```

P4 同樣從已核 SHA 建臨時 ref，dispatch 已有 `runner=self-hosted`，先綠才改變數；`imap-tests` 也要真的執行成功：

```bash
gh workflow run p4-ci.yml --repo qw2811569/jcv-courses --ref ops21-ci-proof -f runner=self-hosted
gh run watch <RUN_ID> --repo qw2811569/jcv-courses --exit-status
python3 -B ci-runner/receipt.py jcv-courses <RUN_ID> --expect-sha <SHA> > .tmp/ops21-proof/p4.json
gh variable set CI_HOSTED_AVAILABLE --repo qw2811569/jcv-courses --body false
```

OPS 需要外層在審查通過後將本票 branch 推到遠端才能測修改後的 workflow；worker 不 push，也**不能先 ready 讓 Herdr 自動合併再補驗收**。外層推送已審 SHA 後才從該 branch dispatch，固定 `--expect-sha` 為 reviewed commit：

```bash
gh variable set CI_HOSTED_AVAILABLE --repo qw2811569/jcv-ops --body false
gh workflow run check.yml --repo qw2811569/jcv-ops --ref task/21-ci-runner-repo-ci
gh run watch <RUN_ID> --repo qw2811569/jcv-ops --exit-status
python3 -B ci-runner/receipt.py jcv-ops <RUN_ID> --expect-sha <SHA> > .tmp/ops21-proof/ops.json
```

`receipt.py` 只讀 API，要求 workflow 與實際 job 都 success、SHA 相符、job runner ID／name 與現在線上的專屬實例相符、label 完全符合白名單。P3 固定驗 podcast-ci.yml 的 `fast`、`app-python313`；P4 固定驗 p4-ci.yml 的 `quick-checks`、`imap-tests`；OPS 固定驗 check.yml 的 `check`。必要 job 缺少或任何 job skipped 都回 FAIL，不能用另一個綠燈掩蓋。hosted 綠燈、排隊或錯 SHA 也不能替代。收據包含每個 job URL、秒數及時間，需與 load 樣本重疊。RS 與 P1 要在各自改標籤票完成後照同法驗證；本票最低門檻是 P3、P4、OPS，但仍保留 P1／RS 的未證明狀態。

建議 12/1 不自動切回 hosted；先確認免費額度確實重置與開發負載，再由各 repo 決定是否設 true，避免立刻耗完同一帳號的共用分鐘。

## 本次 BOM 失敗與半完成狀態恢復

Assistant 外層本次回報：prepare、家目錄／憑證路徑拒讀、sudo 拒絕及共同 slice 設定已通過；P3／P4／OPS 註冊後安裝失敗，三個遠端 runner offline，本機沒有實例 service，備份沒有 complete、state 沒有 runnerId。根因是官方 `.runner` 帶 UTF-8 BOM，舊版 `json.loads(read_text())` 拒絕。現在統一以 `utf-8-sig` 解碼 JSON；原始設定與憑證 bytes 不改，BOM 也不放寬名稱、正整數 ID 或完成旗標的驗證。這些是外層回報的原生結果，原始 command log 與當次執行 SHA 仍須由外層補存，不能當成三庫 CI 已跑綠。

選擇完整解除後重裝，**不手補 complete／runnerId，也不新增跳過驗證的 resume**。因為這三個實例尚未建立服務、沒有執行 job，解除已核對的 offline runner 並重裝可重新走完整註冊驗證，避免把半套備份直接宣告完成。原失敗 log、公開 runner metadata 與 exit code 先留存；不要封存 `.credentials*` 或整個 registered 目錄。這次清半套不是正常 `config.sh remove` 的回退演練，健康實例之後仍須另做一次真移除／重建。

以下只由 Assistant 外層在修正版本審查通過後執行，只涵蓋 P3／P4／OPS。要求 service 檔不存在、ActiveState=inactive、ControlGroup 空、同名遠端僅一個且 offline／busy=false；任一步不符就停，不取消未知 job。所有 ID 都來自當次 API，不從未完成 state 猜測；它們是公開操作 metadata，不是 token。`set -euo pipefail` 在同一控制 shell 生效。gh 2.95 不支援同時使用 `--slurp` 與 `--jq`，所以分頁結果改由 pipe 餵給外層既有的 `jq -r`；保留 pipefail，API 失敗時不可繼續刪除或 purge。

```bash
set -euo pipefail
mkdir -p .tmp/ops21-proof/native
for ops21_repo in jcv-podcast jcv-courses jcv-ops; do
  ops21_unit="jcv-code-dev-ci@${ops21_repo}.service"
  test ! -e "/etc/systemd/system/$ops21_unit"
  test ! -L "/etc/systemd/system/$ops21_unit"
  ops21_active=$(systemctl show "$ops21_unit" -p ActiveState --value)
  test "$ops21_active" = inactive
  ops21_cgroup=$(systemctl show "$ops21_unit" -p ControlGroup --value)
  test -z "$ops21_cgroup"
  ops21_runner_id=$(gh api --paginate --slurp "repos/qw2811569/$ops21_repo/actions/runners" | jq -r "[.[].runners[] | select(.name == \"jcv-code-dev-ci-$ops21_repo\")] | if length == 1 and .[0].busy == false and .[0].status == \"offline\" then .[0].id else error(\"expected one offline idle OPS-21 runner\") end")
  [[ "$ops21_runner_id" =~ ^[1-9][0-9]*$ ]]
  gh api "repos/qw2811569/$ops21_repo/actions/runners/$ops21_runner_id" --jq "if .id == $ops21_runner_id and .name == \"jcv-code-dev-ci-$ops21_repo\" and .status == \"offline\" and .busy == false then {id,name,status,busy,labels:[.labels[].name]} else error(\"runner identity or state changed\") end" > ".tmp/ops21-proof/native/half-$ops21_repo-before.json"
  gh api -X DELETE "repos/qw2811569/$ops21_repo/actions/runners/$ops21_runner_id"
  ops21_remaining=$(gh api --paginate --slurp "repos/qw2811569/$ops21_repo/actions/runners" | jq -r "[.[].runners[] | select(.id == $ops21_runner_id or .name == \"jcv-code-dev-ci-$ops21_repo\")] | length")
  test "$ops21_remaining" = 0
  printf 'repo=%s removedId=%s remaining=%s\n' "$ops21_repo" "$ops21_runner_id" "$ops21_remaining" >> .tmp/ops21-proof/native/half-recovery.txt
  sudo -n python3 -I ci-runner/manage.py purge "$ops21_repo" --apply --github-empty-confirmed
  test ! -e "/mnt/data/gh-runner/$ops21_repo"
  test ! -e "/mnt/data/gh-runner/_control/$ops21_repo.json"
  test ! -e "/mnt/data/gh-runner/_control/registered/$ops21_repo"
done
```

三庫都確認消失並清理後，以原安裝段落的三條 registration-token → install 命令重新註冊，token 仍只經 stdin。再跑 `inspect --apply`、`tools --apply`，保存新 runnerId 與服務 active 的讀回。開始負載採樣後，才依前節固定 SHA dispatch，收三庫 job URL 與 elapsed；P4 的 imap-tests、P3 的 app-python313 都不可 skipped。Node／npm／Python3.13 本次原生 tools 回報 MISSING，須以 setup-node／setup-python 及實際 job 證明補齊，不借本人家目錄。P1／RS 未完成的部分維持原 handoff，不混入這次三庫清理。

## 回退與實際演練

OPS-21 曾要求在單一實例真移除、重新註冊及重跑綠燈。OPS-22 的 remove 也必須先沿本票 drain 流程停止接單、等排空，再由外層停該服務；不能只憑一次 busy=false 就呼叫 stop。`remove` 現在先拒絕仍活動的服務，只停用已停止的服務，再核空 cgroup，用受保護的官方程式及初次註冊備份執行 `config.sh remove`，同樣以 ghrunner、共同 slice 和服務隔離執行；token 只經 stdin。此步**保留原本實例和管理狀態**，因為 config exit 0 與本機設定消失都不代表 GitHub 已解除。外層核對 runner ID 及名稱均消失後，才執行 `purge`，也就是真正清掉本機檔案；沒有明示確認時 purge 會拒絕。remove token 與 registration token 是不同 API。以下歷史例子執行前必須已 drain 並停止該服務。

單一實例移除後，恢復其他實例必須明示 `--removed-instance`，不編輯原收據、不因舊 ID 的 404 留下其他庫停止接單。工具先用完整 API 清單確認舊 ID 已消失；若同名新實例已重新註冊，還要讀回其 labels 已是原清單，才略過舊 ID、恢復其餘所有實例。舊 ID 仍存在或新 labels 不符就拒絕，不能拿這個選項略過仍存在的實例。以下是移除 OPS 的例子；移除第二個 P1 時換成 portfolio-dashboard-2。新註冊實例沿 install 入口取得原標籤，不寫回舊 ID。

```bash
python3 -B ci-runner/drain.py restore --state .tmp/ops22-proof/native/cleanup-labels.json --removed-instance jcv-ops
python3 -B ci-runner/drain.py restore --state .tmp/ops22-proof/native/cleanup-labels.json --removed-instance jcv-ops --apply
python3 -B ci-runner/idle.py
```

OPS-21 臨時設定的歷史：外層因 Unix socket 路徑超長，另裝 root 0644 的 `/etc/systemd/system/jcv-code-dev-ci@portfolio-dashboard.service.d/ops21-tmpdir.conf`，設定 `Environment=TMPDIR=/tmp`。OPS-22 v1 曾正式採用 /tmp，之後因 P1 硬連結跨裝置失敗而於 v3 改成資料碟短目錄；既有 drop-in 的核對與移除仍走前面的固定升級入口，不長期保留工具外設定。

```bash
python3 -B ci-runner/manage.py remove jcv-ops
gh api -X POST repos/qw2811569/jcv-ops/actions/runners/remove-token --jq .token | sudo -n python3 -I ci-runner/manage.py remove jcv-ops --apply
gh api --paginate --slurp repos/qw2811569/jcv-ops/actions/runners | jq -r '[.[].runners[] | select(.name == "jcv-code-dev-ci-jcv-ops" or .id == <ORIGINAL_RUNNER_ID>)] | length'
# 只有上一條成功且結果為 0 才執行下一條；ID 由安裝後 inspect 的 runner_identity 留存。
sudo -n python3 -I ci-runner/manage.py purge jcv-ops --apply --github-empty-confirmed
test ! -e /mnt/data/gh-runner/jcv-ops
systemctl is-active jcv-code-dev-ci@jcv-ops.service
```

預期遠端計數 `0`、目錄不存在、服務 `inactive`。本次原生演練刪除 unit 後，`is-active` 印 `inactive`、exit `4`；仍載入但未啟動的 unit 可回 `3`。須獨立記錄輸出、exit code 與 unit 是否存在，不能只因非零就誤判解除失敗，也不能把非零本身當已解除。保留移除前／後 ID 與輸出，再沿安裝入口重建；新 ID 應不同，驗新 job 綠，不能只證明服務重啟。

若初次註冊在寫 `.runner`／備份前中斷，remove 不執行 job 留下的程式，也不刪原件；外層先按名稱查遠端，必要時對核實的 ID 用 `gh api -X DELETE repos/qw2811569/<repo>/actions/runners/<ID>` 移除，再核清單及 purge。若可信 config unit 失敗，原實例、備份、`_removal/<repo>` 都保留，外層先確認 config cgroup 已空並保存非秘密錯誤；不要盲刪暫存重跑。

完整回退則先停止新增派工、對五庫的全部已安裝實例（OPS-22 包含 `portfolio-dashboard-2`）逐一 remove → 遠端讀回 ID／名稱消失 → purge，再執行：

```bash
python3 -B ci-runner/manage.py destroy
sudo -n python3 -I ci-runner/manage.py destroy --apply --github-empty-confirmed
getent passwd ghrunner
test ! -e /mnt/data/gh-runner
```

最後 `getent` 預期查無帳號；不自動把 hosted 開回去，因為目前額度用完仍會被拒。要切回 hosted 時由外層記錄各庫原值後設 true；P1 規則照 P1 的決定。臨時 `ops21-ci-proof` ref 也由外層在收據保存後刪除，不刪其他 branch。

## OPS-21 ready 前的歷史門檻

- 已完成本機 dry-run、正負測試與全專案 `python3 -B scripts/check.py`，不能代替原生驗收。
- 外層附五庫 runner 清單；P3／P4／OPS 至少各一份 `receipt.py` PASS 的真 job URL。
- 外層附 ghrunner 的 `home_read=DENIED`、`credential_paths_read=DENIED`、sudo 拒絕、共同 slice 設定與 job 期間實測。
- 外層附一次單實例真正 unregister、遠端消失、目錄移除、重建與新綠燈。
- proof 第一行說明「實際在哪台跑、是否新增費用」，未上線就明說還沒上線。列 P1／RS 尚未切換、skipped、回退未實演等真實缺口。缺最低門檻時維持 Working，不 ready；ready 會自動合併。
- 一個 recipe artifact 收納以上收據，手機／桌面預覽都確認後才 `ready --proof`。不要把憑證檔、token 或完整 runner diag 收進 proof。
