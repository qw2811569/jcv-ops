# OPS-21：讓 CI 改在開發機跑

這套工具把 CI 放在已付費的 `jcv-code-dev`，不新增 VM，也不使用 GitHub hosted 分鐘。**程式交付不等於已上線**；要有本次 runner／job／主機收據才可說 CI 恢復。本人不用提供或貼出 token；系統操作由 Assistant 外層代跑。

自架 runner 的計算時間依[GitHub 官方計費說明](https://docs.github.com/en/billing/concepts/product-billing/github-actions)免費、不減少帳號內含的計算額度；但 `actions/upload-artifact` 與 `actions/cache` 使用的儲存額度另計，自架仍會消耗。這套工具不改付款、spending limit 或儲存設定，也不保證既有 artifact／cache 儲存免費。驗收須查看 job 是否因儲存額度失敗；若有就留失敗收據、交外層判斷，不能加付款、放大額度、刪既有原件或略過上傳來換綠燈。

## 計畫與邊界

本票決策見根目錄 `PLAN.md` 的 OPS-21 條目；這裡是同一計畫的操作細節。U1＝專用帳號與共同資源上限，U2＝安裝／回退工具與隔離測試，U3＝本 repo workflow、RS patch、P1 說明與原生驗收。只改本 repo 的任務路徑，不執行正式機操作、不開 `jcv-ci-1`、不動帳單、不改 repo 可見性。

- 每庫一個持續運作的 runner，一個實例同時只接一個 job；不是五個 job 各可用四核。
- 五個服務共同進 `jcv-code-dev-ci.slice`。slice 是 systemd 的共同資源容器，`CPUQuota=400%` 代表整組最多用約四核 CPU；開發機有十二核，保留其餘計算容量給開發。`MemoryMax=8G` 是整組硬上限，超量可能讓 job 被 OOM 終止，不能因此當綠燈。`Nice=10` 讓 CI 的 CPU 優先度低於一般開發程序。
- CPU quota 限制的是 CI 的 CPU 時間，不保證全機 load average 小於四，也不等同磁碟／網路上限。`sample` 同時留全機 load 與 slice 計數，不能把其他工作的負載算成 CI。
- `ghrunner` 是專用系統帳號，nologin、無補充群組、無 sudo。服務額外用 `ProtectHome=yes`、`NoNewPrivileges=yes`、唯讀系統及固定可寫實例目錄。五庫共用帳號，這不是容器或每庫不同 UID 的隔離；只接本人信任的私有 repo 程式。
- runner、`_work`、HOME、工具快取與 TMPDIR 都在 `/mnt/data/gh-runner/<repo>/`。systemd 的私有 `/tmp` 仍由 OS 管理，job 應沿 TMPDIR；不可宣稱根碟零寫入。磁碟不足會停止安裝，不自動清別人的檔案。
- root 管理狀態及初次註冊設定備份放 `_control/`，job 讀不到。註冊／移除使用由官方 archive 產生、root 保護的 `_runtime-2.338.2` 程式，以唯讀 bind mount 掛進專用工作目錄；job 無法改寫或 rename 換掉執行中的程式。這兩種 config 操作也在相同 slice、Nice、檔案系統隔離及 KillMode=control-group 下執行，結束後確認無殘留程序。不使用舊的 `ci-control/` 喚醒機制。

| repo | runner 名稱 | labels（除共同的 self-hosted、linux、x64、jcv-code-dev-ci） |
| --- | --- | --- |
| portfolio-dashboard | jcv-code-dev-ci-portfolio-dashboard | 無 |
| jcv-ops | jcv-code-dev-ci-jcv-ops | 無 |
| jcv-self-media | jcv-code-dev-ci-jcv-self-media | 無 |
| jcv-courses | jcv-code-dev-ci-jcv-courses | jcv-ci-1、p4 |
| jcv-podcast | jcv-code-dev-ci-jcv-podcast | jcv-ci-1、jcv-podcast |

`jcv-ci-1` 在這裡只是相容既有 workflow 的 label，並未開啟那台機器。**任何實例都不掛 `jcv-dev`**。P1 的路由與變數順序見 [handoffs.md](handoffs.md)。

## 版本與秘密

固定 `actions/runner v2.338.2`，官方 linux-x64 archive SHA256：

```text
baebf204307bac6193480852732f0aba2ae97b6c5597c244f4d5558390147c40
```

來源：[GitHub 官方 release](https://github.com/actions/runner/releases/tag/v2.338.2)，2026-11-17 本次以 Moli 讀回，與外層 `gh api` 的 `BEGIN SHA linux-x64` 相符。下載、cache 再用時都驗 hash，解壓用 Python `tarfile` 的 `data` filter 擋路徑跳脫。關閉自動更新是為了釘版本；GitHub 要求禁用自動更新的 runner 在新版本發布後 63 天內更新，重大安全更新可立即拒派，見[官方更新要求](https://docs.github.com/en/actions/hosting-your-own-runners/managing-self-hosted-runners/autoscaling-with-self-hosted-runners#runner-software-updates-on-self-hosted-runners)。到期前另票更新 pin 與 hash，不靠舊 runner 一直跑。

Assistant 補充的原生環境變更：P1 `pr-scope` 未用 setup-node，首次 run `44031098918` 因 `node: command not found` 失敗；外層以 nodejs.org `SHASUMS256.txt` 驗證官方 Node `22.23.5` archive 後，裝到 `/opt/gh-runner-tools/node-v22.23.5-linux-x64`（root:root、go-w），將 node／npm／npx symlink 放 `/opt/gh-runner-tools/bin`，並以 ghrunner 驗得 `v22.23.5`／npm `10.9.9`。Node 不適用 runner 的 63 天規定；依[Node 官方排程](https://github.com/nodejs/Release/blob/main/schedule.json)，Node 22 維護期至 `2027-04-30`，到期前換受支援版本，期間持續追蹤安全修補。

註冊／移除 token 只能由 `gh api --jq .token` 直接 pipe stdin。工具經 stdin fd 把 token 餵給 transient systemd unit，unit 內受保護的入口才放入 `ACTIONS_RUNNER_INPUT_TOKEN` 環境；不放 argv 或 systemd Environment property、不印 config 輸出、不存 token 檔；不用 `tee`、`set -x` 或 command substitution。runner 自己的 `.credentials*` 是持久連線憑證，必須留在權限受限的資料碟，不能貼出或當 proof 上傳。外層不要開這些檔案，`_control/registered/` 的註冊備份也不得貼出或收進 proof。備份在第一個 job 啟動前取得，卸載只用這份設定，不信任 job 可改寫的 `.runner` 或 `.credentials*`。

## 外層執行前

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

## 安裝五個實例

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

同時保存 `inspect --apply`、`tools --apply`、`systemctl cat jcv-code-dev-ci.slice` 及五個 service 的真輸出。活躍時 `CPUQuotaPerSecUSec=4s`、`MemoryMax=8589934592`；每服務必須 `User=ghrunner`、`Nice=10`、`Slice=jcv-code-dev-ci.slice`。採樣內 `cpuStat` 的使用量增量與相隔秒數可算平均 CPU 核數；quota 的短時間排程誤差和主機其他工作要分開解讀。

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

本票要在單一實例真跑一次，建議 OPS 完成綠燈且無工作時移除，再重新註冊並重跑綠燈。先用 GitHub API 看 `busy=false`；如果忙就等 job 完成，不取消別人的 job。`remove` 會停服務、檢查 cgroup 沒剩程序，再用受保護的官方程式及初次註冊備份執行 `config.sh remove`，同樣以 ghrunner、共同 slice 和服務隔離執行；token 只經 stdin。此步**保留原本實例和管理狀態**，因為 config exit 0 與本機設定消失都不代表 GitHub 已解除。外層核對 runner ID 及名稱均消失後，才執行 `purge`，也就是真正清掉本機檔案；沒有明示確認時 purge 會拒絕。remove token 與 registration token 是不同 API。

Assistant 補充的 P1 臨時設定：外層因 Unix socket 路徑超長，另裝 root 0644 的 `/etc/systemd/system/jcv-code-dev-ci@portfolio-dashboard.service.d/ops21-tmpdir.conf`，設定 `Environment=TMPDIR=/tmp`，並於閒置時重啟、讀回主程序環境。`PrivateTmp=yes` 使它使用私有 `/tmp`，但會寫根碟；這個額外 drop-in 不在工具清理範圍。完整回退時，外層在 P1 停止及移除後執行 `sudo -n rm -- /etc/systemd/system/jcv-code-dev-ci@portfolio-dashboard.service.d/ops21-tmpdir.conf`，接著 `sudo -n systemctl daemon-reload`；保留空的 `.d` 目錄即可。將短 TMPDIR 納入工具的正式改進另票處理。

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

完整回退則先停止新增派工、對五庫逐一 remove → 遠端讀回 ID／名稱消失 → purge，再執行：

```bash
python3 -B ci-runner/manage.py destroy
sudo -n python3 -I ci-runner/manage.py destroy --apply --github-empty-confirmed
getent passwd ghrunner
test ! -e /mnt/data/gh-runner
```

最後 `getent` 預期查無帳號；不自動把 hosted 開回去，因為目前額度用完仍會被拒。要切回 hosted 時由外層記錄各庫原值後設 true；P1 規則照 P1 的決定。臨時 `ops21-ci-proof` ref 也由外層在收據保存後刪除，不刪其他 branch。

## ready 前的證據

- 已完成本機 dry-run、正負測試與全專案 `python3 -B scripts/check.py`，不能代替原生驗收。
- 外層附五庫 runner 清單；P3／P4／OPS 至少各一份 `receipt.py` PASS 的真 job URL。
- 外層附 ghrunner 的 `home_read=DENIED`、`credential_paths_read=DENIED`、sudo 拒絕、共同 slice 設定與 job 期間實測。
- 外層附一次單實例真正 unregister、遠端消失、目錄移除、重建與新綠燈。
- proof 第一行說明「實際在哪台跑、是否新增費用」，未上線就明說還沒上線。列 P1／RS 尚未切換、skipped、回退未實演等真實缺口。缺最低門檻時維持 Working，不 ready；ready 會自動合併。
- 一個 recipe artifact 收納以上收據，手機／桌面預覽都確認後才 `ready --proof`。不要把憑證檔、token 或完整 runner diag 收進 proof。
