# OPS-41 操作卡：P4 每日備份搬正式機、裝 JC-106 監看修正、開發機排程退役

需求權威：`/home/chenkuichen/.local/share/jcv-p4-handoff-20261125/ops-dev-services-and-jc106.md`。
本頁正本在 repo `docs/deploy/ops41-p4-move.md`；`.tmp/ops-p4-move/RUNBOOK.md` 是同一份的副本。
正式機步驟由 app Assistant（t1h0）代跑。每步一條指令，對到「預期」才走下一步，對不到就照「失敗」那一格做。

## 0. 本人要做的事（約 5 分鐘，做完才能跑 B 段）

正式機要推備份上 GitHub，需要一把新金鑰。先選一個，兩個都可以，差在金鑰外洩時別人能碰到什麼：

| | 甲（建議）：新開一個只放備份的私有 repo | 乙：沿用 `jcv-courses` 的 `data/imap-daily` 分支 |
|---|---|---|
| 金鑰能碰到 | 只有備份 | 整個 P4 repo 的所有分支，包含 CI 設定（這個 repo 掛著 MacBook 的 CI runner） |
| 為什麼 | 帳號是 GitHub Free，私有 repo 不能限制「只能推某個分支」（2026-11-25 查 API 回 403 `Upgrade to GitHub Pro`），所以要限就得分開放 | P4 交接檔原本的寫法 |
| 代價 | P4 的 `docs/data/imap-prediction-ledger/README.md` 寫「帳本只能進私人 jcv-courses」，要請 t64 加一句也准這個 repo。舊備份歷史原封搬過去，commit 編號不變 | 不用改任何規則 |

在開發機的終端機（或對話框前面加 `!`）照貼。**金鑰在正式機上產生，私鑰不離開正式機，畫面只會出現可公開的那一半。**

```sh
P() { ssh -F /dev/null -i ~/.ssh/google_compute_engine -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o HostKeyAlias=compute.6713727124463636319 -o UserKnownHostsFile=$HOME/.ssh/google_compute_known_hosts -o GlobalKnownHostsFile=/dev/null chenkuichen@34.80.207.76 "$@"; }
# 甲才要這兩行；選乙就跳過
gh repo create qw2811569/jcv-imap-backup --private
gh api -X PUT repos/qw2811569/jcv-imap-backup/actions/permissions -F enabled=false
# 甲乙都要
P 'sudo -n sh -c "set -e; umask 077; mkdir -p /etc/jcv-imap-backup; test ! -e /etc/jcv-imap-backup/deploy_key; ssh-keygen -q -t ed25519 -N \"\" -C jcv-dev-imap-backup -f /etc/jcv-imap-backup/deploy_key"'
P 'sudo -n cat /etc/jcv-imap-backup/deploy_key.pub'
```

最後一行會印出一串 `ssh-ed25519 AAAA… jcv-dev-imap-backup`。複製它，打開下面的網頁，Title 填 `jcv-dev-imap-backup`，貼上，**勾 Allow write access**，按 Add key：

- 甲：<https://github.com/qw2811569/jcv-imap-backup/settings/keys/new>
- 乙：<https://github.com/qw2811569/jcv-courses/settings/keys/new>

要用網頁加，不要用 `gh repo deploy-key add`：gh 加的金鑰綁在開發機的登入上，日後開發機的 gh 登出，金鑰會一起失效，備份就斷了。

然後告訴 t1h0 選甲還是乙，以及三個授權：①正式機裝備份（B 段）②正式機裝 JC-106（C 段）③開發機退役（D 段）。

要收回金鑰：同一個網頁按 Delete，再跑 `P 'sudo -n rm /etc/jcv-imap-backup/deploy_key /etc/jcv-imap-backup/deploy_key.pub'`。

## A. 開發機前置（不碰正式機）

每開一個新的終端機都先貼這段（`T` 照本人選的填）：

```sh
cd /home/chenkuichen/app/jcv-ops
C=58928c015296d2478ef9d82abbb342952e25cda1ddc099224c17fff7ff87b0f2
T=dedicated      # 甲=dedicated，乙=courses
OP="python3 -B imap-backup/outer-operate.py"
```

| 步 | 指令 | 預期 | 失敗 |
|---|---|---|---|
| A1 | `python3 /home/chenkuichen/.config/jcv-development/shared-context.py check` | `"status": "PASS"` | 停，先處理共用環境 |
| A2 | `git -C /home/chenkuichen/app/jcv-ops pull --ff-only` | `Fast-forward` 或 `Already up to date` | 有人改過這個工作樹就停，不要強蓋 |
| A3 | `$OP control-sha` | 印出的值等於上面的 `C` | 不同就停：程式跟審過的不是同一份 |
| A4 | `python3 -B imap-backup/test_control.py` | 最後一行 `OK` | 停，貼輸出回報 |

`outer-operate.py` 只連正式機、只送 `C` 綁定的那份程式，走 stdin 不在正式機落檔；每次的收據在 `.tmp/ops-p4-move/receipts/`。

## B. 每日備份搬到正式機

正式機會多出：帳號 `jcv-imap-backup`；`/opt/jcv-imap-backup/`（程式）；`/etc/jcv-imap-backup/`（設定與金鑰，只有 root 看得到）；`/var/lib/jcv-imap-backup/`；三個 unit：

- `p4-imap-daily-backup.timer`：每天 17:05、23:20（台北），關機錯過會補跑。
- `p4-imap-daily-backup-collect.service`：唯讀收集。專用帳號、沒有網路、只看得到網站資料和帳本匯出兩處，寫不進去。
- `p4-imap-daily-backup.service`：推 GitHub。有網路但看不到正式資料，程式寫死只推 `data/imap-daily`。

17:05 剛好是 watchdog 的 :05，不用避開：備份只讀不上鎖，讀到一半資料換了會自己重讀，五次都對不上才算失敗；開發機版同一時刻已經跑了六週。

| 步 | 指令 | 預期 | 失敗 → 怎麼辦 |
|---|---|---|---|
| B1 | `$OP backup inspect --target $T --expected-control-sha $C` | `"status": "READY"`，`blockers` 空的。這步只讀 | `BLOCKED`：看 `blockers`，見下方對照表。正式機沒有任何變更，不用回退 |
| B2（只有甲） | `git -C /mnt/data/worktrees/jcv-courses-data fetch -q origin data/imap-daily && git -C /mnt/data/worktrees/jcv-courses-data push https://github.com/qw2811569/jcv-imap-backup.git refs/remotes/origin/data/imap-daily:refs/heads/data/imap-daily` | `* [new branch] … -> data/imap-daily` | 第 0 段的 repo 沒建好；建好再跑。只寫新 repo，不影響舊的 |
| B3 | `$OP backup install --target $T --expected-control-sha $C` | `"status": "INSTALLED_TIMER_OFF"` | `STOP`：看 `reasonCode`；跑 B-回退 |
| B4 | `$OP backup run --target $T --expected-control-sha $C` | `"status": "RUN_OK_PUSHED"`，`output` 有 `ledger backed up N:` 和 `remote verified <40碼>`。當天這一版若開發機已備份過，每日那行是 `no change (…)`，正常 | `RUN_FAILED`：看 `output`，見對照表。修好再跑一次就好，不會重複 |
| B5 | `$OP backup run --target $T --expected-control-sha $C` | `"status": "RUN_OK_NO_CHANGE"`。若剛好跨過 :05／:35，watchdog 改了 `status.json` 的時間，會是 `RUN_OK_PUSHED`，再跑一次即可 | 同 B4 |
| B6 | `python3 -B imap-backup/check-remote.py --target $T` | `"status": "PASS"`。它從 GitHub 重新下載，核五個檔的格式與指紋、帳本每一批跟開發機收件匣逐檔相同 | `FAIL`：不要往下走（不要 enable、不要退役開發機），貼輸出回報；跑 B-回退 |
| B7 | `$OP backup enable --target $T --expected-control-sha $C` | `"status": "RUNNING"`，`NextElapseUSecRealtime` 是今天或明天的 17:05／23:20 | `STOP run_before_enable`：回 B4。其他 `STOP` 跑 B-回退 |
| B8（下一個 17:05 或 23:20 之後） | `$OP backup verify --target $T --expected-control-sha $C` | `"status": "RUNNING"`，`LastTriggerUSec` 是剛才那場，`commits` 最上面是當天的 `data(imap): backup …`（作者 `jcv-imap-backup`） | `STOP last_run_not_verified`：跑 B4 看原因；修不好跑 B-回退 |

**B-回退**：`$OP backup rollback --target $T --expected-control-sha $C`，預期 `"status": "ROLLED_BACK"`，三個 unit 都是 `not-found`。會停掉並移除 unit 與程式，保留 `/var/lib/jcv-imap-backup`（裡面可能有還沒推的 commit）、金鑰和帳號。已經推上 GitHub 的 commit 不用動。若開發機那支已停，接著跑 D1 的回退。

| 訊息 | 意思與處理 |
|---|---|
| `deploy_key_missing` | 第 0 段金鑰還沒放好，或權限不是 root 的 0600 |
| `github_port_22_unreachable` | 正式機連不到 github.com:22。停，回報；不要改防火牆 |
| `git_missing` | 正式機沒有 git。停，回報；裝套件要另外授權 |
| `reader_gate_changed` | 正式機的唯讀讀取程式跟 10/30 的指紋不同。停，回報，要重新核輸出格式 |
| `git_clone_failed`／`git_fetch_failed`／`git_push_failed` | 金鑰沒加到對的 repo、沒勾 Allow write，或網路問題。commit 已留在本機，修好再跑 B4 會一起推 |
| `daily_snapshot_racing`、`daily_packet_sha_mismatch` | 剛好在發布。再跑一次 B4 |
| `ledger_rejected` | 某一批帳本格式或指紋不對，只有那批沒備份，其他都已推。貼 `ledgerRejected` 回報 |
| `remote_batch_differs`、`same_name_different_bytes` | 同名批次內容不同，程式不覆寫。貼輸出回報 |
| `foreign_*`、`unreviewed_dropin` | 正式機上有同名但不是本案的東西。停，回報 |

## C. JC-106 監看安裝包（跟 B 段互不相依，先後都可以）

| 指紋 | 值 | 2026-11-25 核對 |
|---|---|---|
| 來源 commit | `481583b3aebeaafd94f73e09a5aa8b2c476ff58d`（已進主線 `733676c`） | `SOURCE.txt` 相符 |
| `program.tar` | `a9eb8d72f4e86b0e736f71a8eff06c431d543d7d4561d5a64917cd17ad36e7ae`（2,068,480 bytes） | 相符 |
| `program/manifest.json` | `4c7b1fbd058536809be1adbd21751fb115f150d6c5b2eda0328db5a4262cb8e5` | 相符，564 檔，`monitor-package.py verify` PASS |
| 回退目標 tar（OPS-17 現役） | `f22e38ab7308a11ada603a58f006d8028a2d61992fb11af23e4ee782318e994f` | 相符 |
| 回退目標 manifest | `bde444035e44aad56eeea9c9023ac1788b5a93a0155d492f0478641e88420c87` | 相符 |

位置：`/home/chenkuichen/.local/share/jcv-monitor-candidates-20261122/round-5/`（只用 round-5）。兩包比對：不同的檔 8 個（含 manifest），unit 完全相同，所以正式機 unit 不用換，只換 `/opt/jcv-imap-monitor/current` 指標並重啟唯讀服務。**通知發送維持停用**；OPS-38 的啟用草稿綁舊包，啟用要另開票重封。

| 步 | 指令 | 預期 | 失敗 → 怎麼辦 |
|---|---|---|---|
| C1 | `(cd /home/chenkuichen/.local/share/jcv-monitor-candidates-20261122/round-5 && sha256sum -c SHA256SUMS)` | 兩行 `OK` | 停，包被動過 |
| C2 | `$OP jc106 inspect --expected-control-sha $C` | `"status": "READ_ONLY"`、`"current": "old"`、兩個 timer `active`／`enabled` | `STOP`：只讀步驟，沒有變更。`installed_unit_drift`／`unreviewed_dropin`／`sender_must_stay_disabled` 表示監看被改過，停，回報 |
| C3 | `$OP jc106 stage --expected-control-sha $C` | `"status": "STAGED"`、`"files": 564`、`"current": "old"`，`newReadsCurrentOutbox` 兩份都有 | `STOP`：服務沒動；可重跑。多出的 release 目錄留著無害 |
| C4 | `$OP jc106 switch --expected-control-sha $C` | `"status": "SWITCHED_SENDER_DISABLED"`、`"current": "new"`、`"eventsRetained": true` | 結束碼 75 `BUSY_RETRY`：有人在部署或當輪監看沒收尾，排程已還原，過一分鐘重跑。`STOP`：跑 C-回退 |
| C5（等過一個整十分，例如 :10） | `$OP jc106 verify --expected-control-sha $C` | `"status": "RUNNING_JC106_SENDER_DISABLED"`、兩份 `reports` 都 `"sender": "disabled"`、`eventsRetained` 為 `true`。`state` 的 `checkedAt` 晚於 C4 | `STOP`：跑 C-回退 |

C5 的 `stops` 會列出連續 STOP 事件。`stopObservation` 要等唯讀服務讀到「同一個首場起算的連續 STOP」收據才會補上；當下沒有就不是失敗，等有收據那天再對場次與原因碼。

**C-回退**：`$OP jc106 rollback --expected-control-sha $C`，預期 `"status": "ROLLED_BACK_TO_F22E38AB"`、`"current": "old"`。切換前、切到一半、切換後都能跑，可重跑。它先拿 outbox 副本確認舊版讀得懂才動服務，事件、送達紀錄、心跳與鎖檔都保留。之後要再裝一次，C4、C5 加 `--point jc106-v2`（回復點不能重名）。若 `compat_failed`：舊版讀不了現在的狀態，什麼都沒動，停在新版，回報。

切換時監看會停一兩分鐘，發布主程式、網站、帳本照常跑。

## D. 開發機退役（B7 通過後才做 D1、D2；D3、D4 隨時可做）

| 步 | 指令 | 預期 | 回退 |
|---|---|---|---|
| D1 | `systemctl --user disable --now p4-imap-daily-backup.timer` | `Removed …/timers.target.wants/p4-imap-daily-backup.timer` | 先跑 B-回退，再 `systemctl --user enable --now p4-imap-daily-backup.timer`（會立刻補跑一次，推回 jcv-courses，正常） |
| D2a | `systemctl --user disable --now jcv-imap-ledger-inbox.timer` | `Removed …jcv-imap-ledger-inbox.timer` | `systemctl --user enable --now jcv-imap-ledger-inbox.timer` |
| D2b | `mkdir -p .tmp/ops-p4-move/inbox && tar --sort=name --owner=0 --group=0 --numeric-owner --exclude=.pull.lock -C ~/.local/share -czf .tmp/ops-p4-move/inbox/jcv-imap-ledger-inbox-20261125.tar.gz jcv-imap-ledger-inbox && (cd .tmp/ops-p4-move/inbox && sha256sum *.tar.gz > SHA256SUMS && cat SHA256SUMS)` | 印出一行 SHA256，檔案約 0.6 MB（原 6.8 MB） | 刪掉重做；收件匣原件不動 |
| D2c | 甲：`gh release create imap-ledger-inbox-20261125 -R qw2811569/jcv-imap-backup --target data/imap-daily --title "IMAP ledger inbox 20261125" --notes "OPS-41" .tmp/ops-p4-move/inbox/*.tar.gz .tmp/ops-p4-move/inbox/SHA256SUMS`；乙把 `-R` 改成 `qw2811569/jcv-courses` | 印出 release 網址 | `gh release delete imap-ledger-inbox-20261125 -R <同一個> --cleanup-tag --yes` |
| D2d | `rm -rf .tmp/ops-p4-move/back && gh release download imap-ledger-inbox-20261125 -R qw2811569/jcv-imap-backup -D .tmp/ops-p4-move/back && (cd .tmp/ops-p4-move/back && sha256sum -c SHA256SUMS)`（乙改 `-R`） | `jcv-imap-ledger-inbox-20261125.tar.gz: OK` | 不 OK 就刪 release 重做 D2b |
| D3 | `systemctl --user disable --now jcv-imap-monitor.timer` | `Removed …jcv-imap-monitor.timer`（這支是模擬版，正式機監看不受影響） | `systemctl --user enable --now jcv-imap-monitor.timer` |
| D4 | `systemctl --user disable --now imap-early-report-20261013.timer p4-deploy-v33-20261015.timer p4-v34-staging-20261016.timer p4-earnings-batch1-20261019.timer` | 四行 `Removed …` | 都是十月的一次性排程，不用回退；要的話 `enable` 同名 |
| D5 | `systemctl --user list-timers --all --no-pager '*imap*' 'p4-*'` | `0 timers listed.` | 還有就看是哪一支，回對應步驟 |

unit 檔案保留在 `~/.config/systemd/user/`，只停用不刪。

## E. 交 P4（t64）知道的事

- **帳本收件的來源換地方**：以後從備份分支的 `ledger/batch-…/` 拿，原檔 bytes 不變。git 不存空目錄，也不保留 0600 權限，餵 `ledger-export-intake.mjs --inbox` 前先補：`for b in ledger/batch-*; do mkdir -p $b/events; done; find ledger -type d -exec chmod 700 {} +; find ledger -type f -exec chmod 600 {} +`。2026-11-25 用這個做法把 16 批餵給 P4 收件工具，結果與原收件匣只差收件時間。
- **舊備份有一筆本來就壞**：`daily/2026-10-20/20261020-1510-342031b8/` 的 `status.json` 是 0 bytes、`packet.json` 斷在 81,920 bytes（10/21 23:20 寫到一半，隔天被一起 commit 進 `2f00a15`）。完整原件在 `33c55df`，要不要補由 P4 決定。新版先寫暫存檔再改名，不會再發生。
- 每日備份失敗目前沒有主動通知（開發機版也沒有）；要看就跑 B8。

## F. 沒有證明的

- 正式機的 git 版本、能不能連 github.com:22、帳本匯出目前的目錄狀態：沒連過正式機，由 B1 當場讀。
- 真的 GitHub 金鑰與真的推送：開發機只對真分支做過 `--dry-run`，真推是 B4。
- 正式機的 JC-106 切換：開發機用真 systemd、OPS-17 真 unit、兩版真監看包、合成資料演練過切換、驗證、回退與負例，不等於正式資料。
- 17:05／23:20 自然觸發：由 B8 驗。
