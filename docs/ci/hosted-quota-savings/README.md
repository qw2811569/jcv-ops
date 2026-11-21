# 本月 GitHub 雲端 CI 用量與省法

本月實際用量為 **1,906 分鐘（約 95.3%）**。五庫按 11 月平均速度估到月底會用 **2,761 分鐘**，但五庫自 11/18 UTC 起合計 **0 分鐘**。如果剩下的日子仍走自架，月底這五庫就停在 1,906。只按五庫的已完成工作算，Free 額度約剩 **94 分鐘**。請本人在 Billing 核一次帳期和可用餘額，其他操作由各庫維護者處理。

## 五庫實跑分鐘

GitHub 資料截在 **2026-11-21 17:12:58 UTC**，即台北 11/22 01:12:58。OPS-36 的 30 日視窗也量到 1,906 分鐘。兩次視窗不同，這次逐筆重查後的合計剛好相同。新視窗涵蓋 1,633 個 workflow run、2,760 筆 job，其中 380 筆由 GitHub 雲端 runner 執行。自架工作有 1,335 筆，按雲端額度計為 0 分鐘。 [OPS-36 原始口徑](../macbook-pro-ci-staging-feasibility.md) · [OPS-36 用量資料](../macbook-pro-ci-usage.json)

| repo | 11/01 起 | 11/15 起 | 11/18 起 | 11/20 起 |
| --- | ---: | ---: | ---: | ---: |
| P1 持倉看板 | 1,138 | 1,138 | 0 | 0 |
| P4 課程 | 312 | 197 | 0 | 0 |
| P3 韭菜之聲 | 211 | 52 | 0 | 0 |
| RS 研究 | 164 | 29 | 0 | 0 |
| OPS 維運 | 81 | 26 | 0 | 0 |
| **合計** | **1,906** | **1,442** | **0** | **0** |

切點均為當日 00:00 UTC。11/15 起的分段按 job 開始時間算，按 run 建立時間重切也得到同樣的 1,442 分鐘。11/18 起五庫仍有 333 個 run，表示仍有觸發工作。11/20 起 P1 有 19 個 run，雲端仍是 0 分鐘。P1 的 1,138 分鐘實際集中在 **11/15 的 140 分鐘**和 **11/16 的 998 分鐘**，包括固定走 hosted 的 `charter-owner-ledger-lint` 2 分鐘。這次數字更正了「1,138 分鐘在 11/15 前」的初步推測。P1 開發機若停用、同等作業全部搬到雲端，按 OPS-36 的 30 日基準約 **20,646 分鐘／月**。即使不算其他庫，也達 Free 估算額度的 10.3 倍。近期自架降量暫時把額度守住，搬回雲端的長期風險仍在。

### 各 workflow 和 job

下表只列本月有 hosted 分鐘的工作。其他 workflow 或 job 的已量到 hosted 分鐘為 0。

| repo | workflow | job 計費分鐘 | 小計 |
| --- | --- | --- | ---: |
| P1 | `ci.yml` | `verify-local` 1,062、`detect-paths` 21、`verify-agent-bridge` 12 | 1,095 |
| P1 | `visual-canonical-gate.yml` | `daily-waiting` 14、`detect-paths` 9 | 23 |
| P1 | `pr-scope.yml` | `pr-scope` 9 | 9 |
| P1 | `backlog-sentinel.yml` | `backlog-tracker` 3 | 3 |
| P1 | `charter-owner-ledger-lint.yml` | `lint` 2 | 2 |
| P1 | `nightly-health.yml` | `health` 2 | 2 |
| P1 | `weekly-health.yml` | `health` 2 | 2 |
| P1 | `ci-queue-slo.yml` | `queue-slo` 2 | 2 |
| P4 | `p4-ci.yml` | `imap-tests` 283、`quick-checks` 29 | 312 |
| P3 | `podcast-ci.yml` | `fast` 181、`app-python313` 28、`merge-syntax` 2 | 211 |
| RS | `ci.yml` | `test` 110、`forecast-registry` 53 | 163 |
| RS | `forecast-registry.yml` | `forecast-registry-main` 1 | 1 |
| OPS | `check.yml` | `check` 81 | 81 |

## 哪些時間可以省

| 情形 | 本月查到的分鐘 | 判斷 |
| --- | ---: | --- |
| 同提交、同分支、同工作同時有 PR 和 push | **28** | 全在 OPS。重複部分只算 push 工作，PR 會驗合併後的檔案樹。另有 3 分鐘的任務分支 push 未找到同提交的 hosted PR，因此未計入確認可省的 28 分鐘。 [同一提交的 push](https://github.com/qw2811569/jcv-ops/actions/runs/43428267499) · [同一提交的 PR](https://github.com/qw2811569/jcv-ops/actions/runs/43428359179) |
| 新提交進來時舊 PR 工作仍在燒時間 | **0** | 按同庫、workflow 和 head 分支比對不同 SHA 的 PR run，未找到新 run 建立後仍在執行的舊 hosted 首次工作。OPS 沿用原本的排隊方式，這項不認列節省。P1、P3、P4、RS 一般 PR 已有 `concurrency`。 |
| 文件提交跑完整套件 | **OPS 42** | 找到 27 分鐘 push、15 分鐘 PR 的提交，相對第一個父提交僅改 Markdown 文件或說明。這個判斷只涵蓋該提交，同一個 PR 仍可能含程式。42 分鐘內有和重複 push 重疊的部分。OPS 保留 PR 和主線檢查，不疊加為節省。P4 查到一個整份純文件的 PR，只花 1 分鐘快檢查。另四個文件結尾的 PR 含程式，完整檢查花的 49 分鐘維持。 [P4 純文件 PR](https://github.com/qw2811569/jcv-courses/pull/96) · [P4 有程式的對照](https://github.com/qw2811569/jcv-courses/pull/87) |
| 重跑 | **12** | P3 有 3 個 run 各重跑一次，第二輪 6 個 hosted job 共 12 分鐘，沒有第三輪及之後的 hosted 工作。重跑結果有成功，單靠紀錄無法確認可省。 [P3 重跑樣本](https://github.com/qw2811569/jcv-podcast/actions/runs/43486816563/attempts/2) |
| 排程 | **6** | 全在 P1，`nightly-health`、`weekly-health`、`ci-queue-slo` 各 2 分鐘。這些工作會查健康或等單時間，近期已走自架，頻率維持。 |
| 開雲端機器只做路徑分流 | **30** | P1 的 `ci.yml / detect-paths` 21 分鐘，視覺 gate 同名工作 9 分鐘，共 30 次。只算這兩個工作，不含執行測試或驗 PR 描述的工作。近期已走自架。 |

## OPS 改了什麼

`task/**` 分支有 PR 時由 PR 跑 `check`。這類分支的 push 不另開一輪；主線、其他分支、tag push 和手動觸發仍有工作。PR 排隊方式沿用舊版。離線查到 Herdr 在同提交的舊工作剛取消、下一個還沒開始時可能短暫判紅，因此本次只處理重複觸發。工作名稱、runner 路由和檢查內容沿用舊版。只拿確認重複的 28 分鐘推到 30 日，若雲端工作回到本月混合頻率，約可少 **41 分鐘／月**。11/18 起 OPS 已在自架用 0 雲端分鐘，所以目前能量到的額度淨省為 **0 分鐘**。要回退時還原這次 `check.yml` 的觸發設定。

本機把舊版和新版 YAML 交給已安裝的 Herdr 判斷，兩者都預期 PR 出現檢查。用 GitHub 曾實跑的 OPS `check` 紅燈和綠燈各一筆，逐筆放入離線的開啟 PR 情境。新版收到紅燈會退回代理人修正；綠燈可通過這段判斷。外層審核拒絕推送獨立測試分支，指定真實 CI 使用 Herdr `ready` 建出的 PR。這次無法在獨立 GitHub PR 製造紅燈。GitHub 回報 `main` 的分支保護未啟用，這裡驗的是 Herdr 擋合併的程式。 [紅燈工作](https://github.com/qw2811569/jcv-ops/actions/runs/44082468624/job/134036269267) · [綠燈工作](https://github.com/qw2811569/jcv-ops/actions/runs/44921551076/job/136898469534)

## 給四庫維護者

四個 diff 都已在各自的固定版本副本上跑過 `git apply --check`。四庫目前觀察到的增量為 0。若歷史工作量重現，RS 主線已確認有 7 分鐘落在補丁範圍，約少 10 分鐘／月。P4 若有同樣頻率的手動工作適合改只跑快檢查，可再少約 19 分鐘／月。合計約 **10～29 分鐘／月**，須視工作量、runner 和操作者選項。

| repo | 做法 | 按舊有 hosted 量估每月可省 |
| --- | --- | ---: |
| [P1](portfolio-dashboard.md) | 保留 PD-23，手動觸發預設走自架 | 0 分鐘，避免未來手動選錯時先開一台 hosted |
| [P3](jcv-podcast.md) | 語法檢查略過 npm 快取準備 | 0 計費分鐘，短工作各仍為最低 1 分鐘 |
| [P4](jcv-courses.md) | 手動探針可選只跑快檢查 | 0 或約 19 分鐘，視手動選項與工作量 |
| [RS](jcv-self-media.md) | 主線工作沿用已有自架 runner | 約 10 分鐘，按確認屬 main 的 7 分鐘換算 |

## 盤點和帳單怎麼核

在 OPS repo 內手動執行，五庫約需查 1,700 次 GitHub API。第一行在納入的工作達 80% 或 90% 時標警告，也明示這個數字只涵蓋本月建立的 run。加 `--json` 可看每庫、每個 workflow 和 job，也能核對用來加總的 run。指令透過現有 `gh` 身分使用 GET，僅輸出到終端，沒有排程或安裝步驟。

```sh
python3 -B ci-usage/hosted-month.py
python3 -B ci-usage/hosted-month.py --json
```

跟 OPS-36 一樣，從本月 1 日 00:00 UTC 按 3 日切片查 run，GitHub 某段碰到 1,000 筆上限時再分割。每個 run 的 jobs 用 `filter=all` 逐頁讀，按 job ID 去重，所以重跑會各算一次。有 runner、在截點前完成的工作逐個向上進位，失敗也算。五庫本次已完成的標準 hosted 都是 Linux x64，每分鐘約 US$0.006，Free 帳期內共 US$12 可用，本次等值約 US$11.44。這個額度還可能被同帳號其他庫、Copilot 或雲端沙盒用掉。 [GitHub Actions 計費](https://docs.github.com/en/billing/concepts/product-billing/github-actions) · [runner 費率及每工作進位](https://docs.github.com/en/billing/reference/actions-runner-pricing)

本表不含 self-hosted、無 runner、略過、截點仍在跑，或上一個月建立的 run 在本月重跑。以 OPS-36 原件對 10/22 至 10/31 能見的 run 查是否有 11 月已完成的 hosted 工作，該批查到 0 分鐘。更早 run、刪掉的 run，以及截點以後的用量須用帳單校正。月底 2,761 的算式是 `ceil(1,906 × 30 日 ÷ 20.717 日)`，這條線把 11/15、11/16 的尖峰也算進去。

帳單的 `GET /users/qw2811569/settings/billing/usage` 回 HTTP 404，GitHub CLI 說缺 `user` scope。本票沿官方計量產品從每月 1 日 UTC 起算，帳號當期餘額仍由本人核對。開 [GitHub Billing](https://github.com/settings/billing)，看 **Overview → Actions** 的本期 **Included compute usage** 已用與剩餘額。再到 **Usage／Metered usage**，選本帳期、產品 **Actions**，用 SKU 分組看 Linux **`actions_linux` 的計費數量**。若要對照其他庫或其他商品，再清掉 repo 篩選看同帳號合計。請回傳帳期起訖和已用／剩餘額，帳單已扣折抵後的淨金額可能是 US$0，所以用額度與計費數量對帳。 [GitHub Billing 用量頁操作](https://docs.github.com/en/billing/how-tos/products/view-productlicense-use) · [GitHub 計量產品帳期](https://docs.github.com/en/billing/concepts/billing-cycles)

共用環境頁 revision 143。沙箱內 `.shared-context.lock` 唯讀，由 Assistant 外層代跑 `python3 /home/chenkuichen/.config/jcv-development/shared-context.py check`，回報 exit 0、PASS、revision 143，state SHA256 `a3740b12bc2b29526af3c7f5032d0f034dd7e81e8b73d1f7cbd70619bf5e9f49`。
