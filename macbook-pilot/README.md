> **已退役（OPS-45）**：請勿照下方歷史步驟派工；試跑 workflow 已移除，Lima 設定仍供 [`macbook-ci` 重建 VM](../macbook-ci/README.md) 使用。

# 在 MacBook Pro 上試跑一次 OPS check

在新筆電照 0 到 6 共七段操作，預留約 45 分鐘。第一次要下載 Ubuntu 映像和試跑工具，網路慢時會多花時間。先用 GitHub 的 Ubuntu 24.04 x64 跑一遍當基準，再讓筆電裡的 Ubuntu 24.04 ARM64 跑同一份檢查。現役 CI 照原工作流及原設定執行。

請等這票合併，由 Assistant 給你 **main 上含這份試跑包的完整提交 SHA** 再開始。SHA 是 Git 版本的指紋。兩邊跑的內容會對到同一個 SHA。以下是本人操作說明，Mac 端的步驟仍待真機驗證。

| 段落 | 在哪個帳號操作 | GitHub 登入 | 管理員／`sudo` | 付費 |
|---|---|---|---|---|
| 0 讀規格 | 平常的 Mac 帳號 | 不需要 | 不需要 | 無 |
| 1 建試跑帳號 | 平常的 Mac 管理員帳號 | 不需要 | 系統設定會要求管理員授權 | 無 |
| 2 下載受審版本、跑 hosted | 平常的 Mac 帳號 | 需要 repo 管理權 | 初裝 Apple 命令列工具或 GitHub CLI 時可能要求授權 | 用帳期內免費額度 |
| 3 準備和檢查虛擬機 | `ops39pilot`。測試服務另在平常的帳號啟動 | 不需要 | Mac 的 `sudo` 只用來開測試用的 443 埠。安裝 Ubuntu 套件用 guest 裡的 `sudo` | 無 |
| 4 登記和派工 | `ops39pilot` 啟動 runner，平常的帳號派工 | 平常的帳號需要 repo 管理權 | Mac 管理員用 `sudo` 交付唯讀確認檔。guest 的 `sudo` 負責切到無 sudo 的 runner 帳號 | 自架運算無費用 |
| 5 取收據 | 平常帳號取 GitHub 收據。`ops39pilot` 讀效能 | 取收據要登入 | 不需要 | 無 |
| 6 收尾 | 平常的帳號取消或讀回 GitHub，`ops39pilot` 停機。兩邊可獨立做 | 確認登記和 CI 時需要 | 刪確認檔用 `sudo`。刪 Mac 帳號需要管理員授權 | 無 |

任一步顯示錯誤，先留住畫面上的錯誤訊息。如果已建 VM 或已送 GitHub 工作，照第 6 段停止和讀回。遇到付款、額度不足、權限不足、VPN 或隔離對照失敗就暫停，先留原設定。插電、開蓋，在自己管理的私人網路操作。關閉 VPN 和遠端入口才開始，確認 Mac 沒有透過路由器對外公開服務。整輪保持同一條網路。

## 0．讀筆電規格

這台 MacBook 已實測 macOS 27.0（26A8425）、`arm64`、32 GiB。根碟 926 GiB，當時剩 691 GiB，高於本檔建議保留的 250 GiB。**這輪用 4 vCPU／12 GiB 的 CI VM，一次跑一個 job。** 貼下列命令確認試跑當天的數字。

在平常的「終端機」貼上。

```bash
sw_vers
uname -m
sysctl -n hw.memsize
df -h /
```

`uname -m` 應顯示 `arm64`。`hw.memsize` 是 byte，拿輸出和這張表比。可用的 SSD 空間請看 `df` 的 `Avail`。第一次只做表裡的 CI VM，三檔都用 60 GiB 虛擬磁碟。剩餘空間沿用 OPS-36 的建議，包含 Mac 主機和更新餘裕。

| Mac 記憶體 | `hw.memsize` | 本次 CI VM | 建議可用 SSD |
|---|---:|---|---:|
| 24 GB | 25769803776 | 3 vCPU／8 GiB，一次一個 job | 220 GiB |
| **32 GB（這台 MacBook）** | 34359738368 | **4 vCPU／12 GiB，一次一個 job** | 250 GiB |
| 48 GB（OPS-36 的容量比較） | 51539607552 | 6 vCPU／20 GiB。首次仍只跑一個 job | 400 GiB |

包內腳本會再讀一次規格並套用表列數字。若到手機器是 16 GB 或表外規格，把這四行輸出回傳 Assistant，先確認配置。選型與限制見 [OPS-36](../docs/ci/macbook-pro-ci-staging-feasibility.md)。

## 1．建獨立的標準 Mac 帳號

平常的 Mac 管理員開「系統設定 → 使用者與群組 → 加入使用者」，選 **標準**。帳號名稱填 `ops39pilot`。密碼在系統視窗自行設定。第一次登入時略過 Apple 帳號及 iCloud，Keychain 保持本機，不開 iCloud 同步。別把原帳號的 SSH 設定、瀏覽器或登入檔搬過去。

回到平常的帳號，用這行核對。輸出應有 `ops39pilot`，`groups` 裡應沒有 `admin`。

```bash
id ops39pilot
```

## 2．準備固定版本，先跑 GitHub 基準

以下都在**平常的 Mac 帳號**做。這台已裝 Xcode CLT 和 `gh` 2.88.1。Git 一律用 `/usr/bin/git`，因為目前 `PATH` 最前面是 `~/.blameprompt/bin/git` 包裝器。`gh repo clone` 也會先從 `/usr/bin` 找 Git。確認 Git、Python 3.9 以上和 `gh` 都能印出版本。若換機後才需要安裝 `gh`，可從官方版本頁下載 Mac 的簽署套件。 [GitHub CLI 官方版本頁](https://github.com/cli/cli/releases/latest)

```bash
/usr/bin/git --version
python3 --version
gh --version
PATH="/usr/bin:$PATH" gh auth login --hostname github.com --git-protocol https --web
```

用有 jcv-ops 管理權的帳號完成瀏覽器授權。需要讓 Git 用同一個登入時選 Yes。GitHub 登入留在平常的 Mac 帳號。

先在 GitHub Billing 確認還有至少 **20 分鐘標準 Linux 託管的免費額度**、超額支出維持 US$0。這給基準工作最多 10 分鐘，也留 10 分鐘給既有 push 檢查。建立 tag 可能觸發原本的 push 檢查，仍照它的既有路由。有其他工作同時用額度時，先預留足夠的免費餘額。若 GitHub 顯示會收費或免費用量無法確認，停在這裡。 [GitHub Actions 計費說明](https://docs.github.com/en/billing/concepts/product-billing/github-actions)

第一次先在 [OPS-39 Actions 頁](https://github.com/qw2811569/jcv-ops/actions/workflows/ops36-pilot.yml) 建立空白派工紀錄。按 **Run workflow**，分支保留 **main**、目標保留 **hosted**，`expected_sha`、`expected_tree`、`request_id` 三欄都填 `init`，`runner_name` 留空，再按 **Run workflow**。等這筆紀錄結束。工作只接受固定 tag，這筆在 `main` 會顯示 `skipped`，不配置執行器。已有一筆結束的紀錄就跳過這步。

貼下面這段，按提示輸入 Assistant 給的合併後完整 SHA。請確認終端機列出的 repo 寫入者都是可信維護者，已約好這段期間不派其他試跑工作、不改路由或 runner 標籤。輸入 `YES` 後才會建立一個新的 tag。tag 是指向這個固定版本的名字。腳本只建一次，兩個工作都用它。

```bash
(
  set -euo pipefail
  printf '輸入 Assistant 給的合併後完整 SHA：'
  IFS= read -r ops39_sha
  [[ "$ops39_sha" =~ ^[0-9a-f]{40}$ ]]
  PATH="/usr/bin:$PATH" gh repo clone qw2811569/jcv-ops "$HOME/ops39-source"
  cd "$HOME/ops39-source"
  /usr/bin/git switch --detach "$ops39_sha"
  python3 -B macbook-pilot/control.py prepare "$ops39_sha"
  ops39_kit=$(mktemp -d /Users/Shared/ops39-kit.XXXXXX)
  /usr/bin/git archive "$ops39_sha" macbook-pilot | tar -xf - -C "$ops39_kit"
  chmod 755 "$ops39_kit"
  printf '這是試跑包的位置，請記下：%s\n' "$ops39_kit"
  python3 -B macbook-pilot/control.py hosted
)
```

預期顯示固定 tag、`hosted run ID`、GitHub 網址和試跑包位置。打開工作網址，等它顯示成功，再貼下面這段。預期有 `"verified": true`，表示基準已實跑，而且 workflow、checkout 和檢查輸出都對到指定提交。保留這個基準 run ID。出現失敗就保存第一筆，這次先不啟動 runner。

```bash
cd "$HOME/ops39-source"
python3 -B macbook-pilot/control.py baseline
```

## 3．建 Ubuntu 虛擬機，驗證隔離

在 **`ops39pilot`** 登入後開終端機。輸入上段印出的 `/Users/Shared/ops39-kit.…` 路徑。虛擬機工具採用固定的 Lima 2.3.0，符合 OPS-36 的 2.3 版下限。它裝在這個帳號下，不用在 Mac 上安裝管理服務。基礎 VM 下載 Ubuntu ARM64，安裝 OPS 檢查需要的基礎工具後停機。每輪用新 UUID 複製一台，UUID 是這輪的唯一名稱。

```bash
(
  set -euo pipefail
  printf '輸入剛才印出的試跑包位置：'
  IFS= read -r ops39_kit
  [[ "$ops39_kit" == /Users/Shared/ops39-kit.* ]]
  [[ ! -e "$HOME/ops39-kit" ]]
  cp -R "$ops39_kit/macbook-pilot" "$HOME/ops39-kit"
  bash "$HOME/ops39-kit/vm.sh" base
  bash "$HOME/ops39-kit/vm.sh" clone
)
```

預期看到 Lima 下載指紋比對成功、`PASS Ubuntu ARM64`、`PASS Lima VZ ARM64` 和本輪 VM／runner 名稱 `ops39-…`。如果 macOS 問終端機能否使用「本機網路」，允許它連到你的測試服務。基礎 VM 保持停機並由 Lima 標成受保護。兩台 VM 都沒有掛 Mac 目錄或共用 SSH agent。管理用 SSH 只聽在 Mac 的 `127.0.0.1`。

切回**平常的 Mac 管理員帳號**，在終端機開下面的暫時測試服務。它只回傳本輪測試 ID，沒有檔案或帳密。若 443 已有程式使用，停在這裡，原服務照常使用。

```bash
(
  set -euo pipefail
  cd "$HOME/ops39-source"
  ops39_if=$(route -n get default | awk '/interface:/ {print $2}')
  ops39_ip=$(ipconfig getifaddr "$ops39_if")
  sudo /usr/bin/python3 -IB macbook-pilot/probe.py serve "$ops39_ip"
)
```

它會印出 `測試服務已就緒`、IP 和 ID。開著這個視窗，再切到 **`ops39pilot`**。把剛才的 IP 和 ID 分別貼到提示裡。

```bash
printf '輸入測試服務的 IP：'
IFS= read -r ops39_ip
printf '輸入測試服務的 ID：'
IFS= read -r ops39_probe
bash "$HOME/ops39-kit/vm.sh" network "$ops39_ip" "$ops39_probe"
```

看到以下讀回才進第 4 段。此時回平常的帳號，在開測試服務的視窗按 Ctrl+C 結束。

- Lima 生效設定顯示 `hostLoopback: false`。Mac 能連自己的 `127.0.0.1:18091`，沒有防火牆限制時，runner 帳號已無法透過 Lima 的 `192.168.5.2:18091` 連進來。
- 同一個 runner 帳號一開始能連 Mac 的區網 IPv4 埠 443，套 guest 防火牆後被拒絕。拒絕規則的封包計數增加，Mac 本機在前後仍能連到同一個測試服務。
- GitHub 和 Ubuntu 套件站的 HTTPS 前後皆可達。guest 不放行私人網段、IPv6 或主機的 DNS，使用外部的公開 DNS。APT 在安裝前用同一個 guest sudo 身分檢查固定、逐主機與兩種自動代理欄位。Lima 登入、系統及 runner 環境也查代理，輸出只顯示判定。
- runner 壓縮檔 SHA256 對上官方值。若 runner 版本過舊遭 GitHub 拒絕，先停止，請 Assistant 重核官方版本與指紋。

只有看到最後的 `PASS 網路對照與 runner 下載完成` 才繼續。如果 443 一開始就連不到，這輪沒有「套規則才擋住」的證據。換網、重開機或換 VM 後不能沿用剛才的 PASS。 [Lima user-mode 網路](https://lima-vm.io/docs/config/network/user/) · [Lima 2.3.0](https://github.com/lima-vm/lima/releases/tag/v2.3.0) · [官方 Linux ARM64 runner 指紋](https://github.com/actions/runner/releases/tag/v2.338.2)

## 4．先派 Mac 工作，讀回登記後才接單

第 3 段隔離檢查全過後，在**平常的 Mac 帳號**貼這段，輸入剛才的完整 clone 名稱。工具會核對 GitHub 基準、現役 CI 和目前排隊的試跑工作，然後只為本輪名字派出一筆工作。預期得到 `mac run ID` 和 GitHub 網址。

```bash
cd "$HOME/ops39-source"
printf '輸入本輪 ops39-… clone 名稱：'
IFS= read -r ops39_name
python3 -B macbook-pilot/control.py mac "$ops39_name"
```

工作會先在 GitHub 等候。貼下面這段核對只有這筆工作在等，標籤對得上同一台 clone。若網頁有 run，但程式說 job 還沒進入待領狀態，等幾秒重跑 `pre-register`，派工命令留給原先那一次。

```bash
cd "$HOME/ops39-source"
python3 -B macbook-pilot/control.py pre-register
```

看到「可登記」及本輪 run ID 後，讓兩個 Mac 帳號都保持登入。留在平常帳號的桌面，另開終端機貼下面這行，輸入 `ops39pilot` 的 Mac 密碼。這會把終端機切成標準帳號。

```bash
/usr/bin/su -l ops39pilot
```

接著在同一個視窗貼下面這段，輸入 `pre-register` 顯示「可登記」後面的完整 clone 名稱。它必須對上目前的 VM，才會出現輸入短效 token 的提示。

```bash
printf '輸入 pre-register 顯示可以登記的 clone 名稱：'
IFS= read -r ops39_name
bash "$HOME/ops39-kit/vm.sh" register "$ops39_name"
```

看到提示後，開 [jcv-ops 的 Actions runner 管理頁](https://github.com/qw2811569/jcv-ops/settings/actions/runners)，按 **New self-hosted runner → Linux → ARM64**。只把畫面上 `config.sh` 指令中 `--token` 後面的值貼進提示，按 Enter。網頁的指令本身不用執行。輸入不會顯示，token 只經管線進入當次註冊程式的環境，用完即丟。清掉剪貼簿中的 token。

預期看到 `已登記 ops39-…` 和 GitHub 核發的數字 ID。此時 runner 會先保持離線。用**平常的 Mac 管理員帳號**另開終端機，輸入這個 ID。程式會從 GitHub 讀回同一個 ID、名稱和標籤。讀回成功後才用 `sudo` 交付專用帳號可讀的確認檔。檔內只有 run、clone 和 runner 的登記資訊，沒有 token。

```bash
(
  set -euo pipefail
  cd "$HOME/ops39-source"
  printf '輸入 guest 顯示的 GitHub runner ID：'
  IFS= read -r ops39_runner_id
  python3 -B macbook-pilot/control.py confirm-runner "$ops39_runner_id"
  ops39_confirmation=$(sudo /usr/bin/mktemp /private/tmp/ops39-confirm.XXXXXXXX)
  if ! sudo /usr/bin/install -o root -g wheel -m 444 \
      "$HOME/.ops39-control/runner.json" "$ops39_confirmation"; then
    sudo /bin/rm -f "$ops39_confirmation"
    exit 1
  fi
  printf '請記下確認檔位置：%s\n' "$ops39_confirmation"
)
```

看到「請記下確認檔位置」後，回**剛才切到 `ops39pilot` 的終端機**。它已記住前面輸入的 clone 名稱。貼這段並輸入確認檔位置。啟動程式會查確認檔的擁有者、讀取權限、派工和 clone，再和 guest 內的登記 ID 核對。通過後才會上線接單。

```bash
printf '輸入管理員印出的確認檔位置：'
IFS= read -r ops39_confirmation
caffeinate -i bash "$HOME/ops39-kit/vm.sh" runner "$ops39_name" "$ops39_confirmation"
```

GitHub 只應顯示一個以 `ops36-m6-check-` 開頭、末尾是本輪 clone 名稱的標籤。標籤是 GitHub 選執行器時用的名稱。這台執行器跑完一個 job 就會解除登記。runner 視窗留到工作結束，再輸入 `exit` 回平常帳號。

在原本的 run 網址看結果。工作上限為 10 分鐘。若派工提示不明、工作等不到或失敗，先記下 run ID 和結果，再走第 6 段。故意觸發失敗、闔蓋喚醒、更新後重啟和跨 repo 搬遷留待後續真機驗收。

## 5．拿回兩邊的時間與結果

Mac 工作跑的時候，在 `ops39pilot` 另開終端機貼下面這行。可在工作快結束時再讀一次。把 swap 和剩餘磁碟當作當下取樣，另在「活動監視器 → 記憶體」看壓力圖最高是綠、黃還是紅，記一行操作有沒有卡。若壓力維持黃／紅、出現記憶體不足或明顯卡住，就走收尾。這次用一個 job 試規格，不用靠減少檢查來縮時間。

```bash
bash "$HOME/ops39-kit/vm.sh" metrics
```

等 GitHub 上兩個工作都結束，在**平常的 Mac 帳號**跑下面這段。取收據只做 GitHub GET 讀取。不要貼原始 job log。

```bash
cd "$HOME/ops39-source"
python3 -B macbook-pilot/control.py receipt
```

將終端機的 JSON 貼回聊天，另附第 0 段的規格、第 3 段的 PASS 和記憶體觀察。收據有兩邊的 run／job ID、標籤、排隊與執行秒數、測試數、結果、記憶體取樣值及版本。Mac 的 `machine` 應為 `aarch64`。結尾 `"verified": true` 才表示兩邊用相同版本、同一組檢查通過。若看到 `false` 或讀回失敗，保留輸出與 run ID，仍可照下一段收尾。

## 6．停機、確認原 CI、刪除本輪資料

無論試跑成功或失敗，先回平常帳號開測試服務的視窗按 Ctrl+C，讓 Mac 停止監聽 443 和 18091。若還沒開測試服務，直接做下一步。

到**平常的 Mac 帳號**，打開已記下的 run 頁面。若要中止且仍在排隊或執行，在 GitHub 取消本輪 run，等它顯示結束。取消和 VM 停機可以各自做。若 GitHub 暫時連不到，先按下方步驟停本機，連線恢復後查 run 終局，再刪除。若派工請求中斷或本機收據讀取失敗，到 [Actions](https://github.com/qw2811569/jcv-ops/actions) 找到程式在送出前印的完整標題 `OPS-39 hosted …` 或 `OPS-39 mac …`，核對 tag 後從網址取 run ID。貼這段補回收據，這一步只對 GitHub 做讀取。程式會先核對本輪派工，再補寫完整資料，原本寫到一半的檔案也會保留。

```bash
cd "$HOME/ops39-source"
printf '輸入遺失回應的 hosted 或 mac：'
IFS= read -r ops39_lane
printf '輸入 Actions 網址末尾的 run ID：'
IFS= read -r ops39_run
python3 -B macbook-pilot/control.py recover "$ops39_lane" "$ops39_run"
```

若繼續試跑，hosted 回第 2 段查 `baseline`，mac 回第 4 段查 `pre-register`，兩種都沿同一筆 run。找不到本輪的標題就暫停派工與登記，保留畫面請 Assistant 核對。

如果 runner 視窗仍在工作，按 Ctrl+C，再在 **`ops39pilot`** 貼下面這行。它只處理本輪的 clone。請先讓上一個 VM 操作退出。Lima 若顯示 `Broken` 或卡在啟動，腳本會用本輪 VM 的強制停機，再重新讀取狀態。若 clone 只建了目錄、設定還沒寫入，程式會先查啟動紀錄和 Lima 程序，再把半建目錄移出 Lima 管理位置留證。看到 `PASS … 已停止` 或確認 VM 未啟動而目錄已保留，才做後續清理。若仍無法判斷停機，保留 VM 和錯誤訊息。

```bash
bash "$HOME/ops39-kit/vm.sh" stop
```

若基礎 VM 建到一半就失敗，改用這行停止本票的基礎 VM，等看到它已停止再刪。

```bash
bash "$HOME/ops39-kit/vm.sh" stop-base
```

若已經跑過 `prepare`，在平常的帳號執行下面這段。它會讀取本輪派工記下的 clone 名稱，還沒建 clone 就核對沒有試跑 runner。

```bash
cd "$HOME/ops39-source"
python3 -B macbook-pilot/control.py close
```

預期顯示現役 CI 檔案、workflow 啟用狀態、路由開關、fork 設定和原 runner 登記與試跑前一致。若本輪 runner 已離線但還留在清單，程式以退出碼 3 表示待清理。記下印出的 ID，等 GitHub 自動清理後再跑一次 `close`。如果顯示還在線或仍有工作，先確認 VM 已停與 GitHub run 的終局。保留現役 runner。 [GitHub 一次性 runner](https://docs.github.com/en/actions/reference/runners/self-hosted-runners) · [GitHub 清理登記說明](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/remove-runners)

已確認 GitHub run 結束、runner 已刪除或已離線待自動清理後，在 **`ops39pilot`** 貼下面這行。它只刪本輪停機的 clone 和基礎 VM。預期清單沒有兩台試跑 VM。

```bash
bash "$HOME/ops39-kit/vm.sh" delete
```

如果第 4 段已印出確認檔位置，用**平常的 Mac 管理員帳號**貼這段，輸入同一個位置，移除本輪確認檔。

```bash
printf '輸入本輪確認檔位置：'
IFS= read -r ops39_confirmation
if [[ "$ops39_confirmation" =~ ^/private/tmp/ops39-confirm[.][A-Za-z0-9]{8}$ ]]; then
  sudo /bin/rm -f "$ops39_confirmation"
fi
```

登出 `ops39pilot`。平常的管理員回「系統設定 → 使用者與群組」，選 `ops39pilot`，選刪除使用者及其家目錄。保留平常帳號裡的收據和 GitHub tag，供核對兩邊測的是哪一版。`/Users/Shared` 的試跑包資料夾只含這份工具，可用 Finder 丟到垃圾桶。

本票開發端的共用環境檢查因鎖檔在沙箱內唯讀，由 Assistant 外層代跑 `python3 /home/chenkuichen/.config/jcv-development/shared-context.py check`。
