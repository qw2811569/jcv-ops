# OPS-12：P2 退役共用環境收據

E 組已安裝並經既有 autosync 同步正式機；開發與正式端同為 revision（共用環境版本）136，state SHA-256（檔案指紋）相同。P2 停止新互動任務，但保留歷史分支、路徑與產品 launcher 界線；本案沒有驗證正式 Bridge 停服或 cutover 完成。

## 來源與開工

- 權威：本人 2026-11-14「全部照建議」、提示詞稽核 final.md E1–E11／E1i–E4i；稽核檔 SHA `10dab3e2e91b7337cd12480755cd01972082df8b40aab1d3a81df40d0433bf53`。所有相關舊行逐行 MATCH。
- 來源 [PR #13](https://github.com/qw2811569/jcv-ops/pull/13)，head `cd598fbf1db07b473254d7e49437fd5ac1a537bc`，合併 `38d20aba39ae07f152798f831cda2af5bcfc82ff`。Claude 第一輪 blocker 0／major 0／minor 5，完成複審與 CI 後才安裝。
- 開工 check 由 **Assistant t2d 外層代跑**提供 PASS：revision 135、state SHA `6587a1ba15f9d6e03c10341bbecc0abdab1bfa3c943eafb14d5ade8652aacb89`。本任務登錄時間 2026-11-14 11:06:13 UTC；精確代跑執行時間未提供。worker 沙箱第一次因 lock 無法寫入而 exit 3，不冒充 worker 親跑 PASS，後續未單獨為 check 提權。
- physical cwd 是本任務工作樹，host 為 jcv-code-dev；安裝沿用 README 的「最新 state、增加 revision、render、check」，未呼叫 refresh 或重播 VM／billing 收據。

## 安裝與兩端讀回

| 項目 | 實際結果 |
|---|---|
| 安裝時間 | 2026-11-14T13:02:45.326172+00:00 |
| revision | 135 → 136 |
| 安裝後程式 SHA | `0aaaf8610e414fb609b7da86d2e8ee3eebb4393fd48ff1dac6f1f268e457103d` |
| 開發 CLI render／check | 均 exit 0／PASS，revision 136 |
| 兩端 state SHA | `28704946120cef55250b49e6f0af47a219a2ef69b6b8ae01691b5a44bb43f7b5` |
| autosync 完成 | 2026-11-14(Sat) 21:03:51 +0800 |
| 收據讀回時間 | 2026-11-14T13:04:15.164794+00:00 |
| 正式端 | `jcv-dev`／`jcv-dev-joyce-20260605` |
| 正式 CLI check | PASS，revision 136，與開發同 SHA |
| 同步封包 fingerprint | `7c916a93fbab09dcd6e81ca9f76c0d53139ea73ac8554d87e0048ce819b49c72` |
| 同步範圍 | 78 檔；本機依實際檔案重算 fingerprint 相同，含新版 shared-context.py |

正式 CLI 結果來自既有 `autosync/status.json` 的 `result.cliCheck`，並核對正式身分。代理只讀本機既有收據，未手動連正式機、未手動執行同步、未回退或硬推。`verifiedAt` 仍是歷史 native facts 的驗證時間，不冒充本次重驗 VM／帳單或服務。

state 實際差異只有 `revision`、`repos[P2].purpose`、`contextLayout.files.HISTORY.md`；P2 prefix 由來源路由改為「—」，沒有加入 P2 `status=retired`。其他 repo 欄位、P2 path／alias、acceptance、VM 資料與 architecture 保留；`CI_ACCEPTANCE.md` bytes 相同。程式 owner／mode 保留。

生成頁 E8–E11 逐行讀回：

```text
| P2 | — | migration/standalone-20261007 | /home/chenkuichen/app/jcv-agent-bridge；/home/chenkuichen/app/AI協作橋接 | 已於 2026-11 退役並封存唯讀（JAB-15），不開新 P2 互動任務、不 push；本機資料夾保留供既有消費者借用。該 repo 舊 take、自動掃單、續領及指揮中心互動派工入口已停用，改走 Herdr；產品領域驗收與產品程式 launcher 不因此取消。APP-19 只停開發機舊服務，正式 Bridge 現況未在本案驗證。維運工具原始碼在 /home/chenkuichen/app/jcv-ops（qw2811569/jcv-ops） |
- 歷史驗收快照（不是即時服務狀態）：測試 VM 167 tests 與真 systemd 重啟／task 持久化，驗收 PASS；正式 8 vCPU／16 GiB RAM／100 GiB，固定 IP／磁碟保留，Bridge health 200；範圍 PASS_COMPUTE_RESIZE_BRIDGE_HEALTH_CHECKED。
- 尚未證明：測試 VM 外部模型 OAuth／live dispatch、一般 CI 路由與常駐 runner、P1／Blob 整合、所有 repo 部署、其他正式服務逐一驗收。不得把 file／fixture／單一 health 當成全服務驗收。
- P2 已退役，正式 P2 cutover 不再列為待辦；這不是 cutover 已完成，也不證明正式 Bridge 已停。開發機停服範圍見 APP-19。
- 歷史架構圖卡（2026-10-08；封存 repo、Herdr 改版前）：/home/chenkuichen/app/jcv-agent-bridge/docs/reviews/2026-10-08-gcp-architecture.md
```

## 驗證

- 同一個退役規格測試：舊來源 exit 1（2 處失敗）→ 新來源 exit 0。
- `python3 -B scripts/check.py` exit 0；6 個測試套件共 72 tests PASS，語法檢查 Python 38／shell 6／JavaScript 2 檔。Claude reviewer 另親跑專案檢查 PASS。
- 精確 head 的 [push CI](https://github.com/qw2811569/jcv-ops/actions/runs/43592744406/job/132440740287)、[PR CI](https://github.com/qw2811569/jcv-ops/actions/runs/43593156265/job/132441974240) 均 completed／success。
- 隔離 preview 及實際安裝的 E8–E11 增刪完全吻合；提高 revision 後加入 P2 `status=retired` 仍由原 schema 拒絕（exit 3）。隔離安裝／還原演練 PASS，還原演練保留模擬的他人後續欄位並繼續升版；這些演練不冒充現役操作。
- `docs/source-files.tsv` 的 SHA 是歷史收錄指紋，依 README 保留。shared-context.py 的歷史 SHA 為 `cdb11527ed1824be72b3bf854747ef08b24d975733d68bf856dc7ed2224a692b`，repo／現役現在同為 `0aaaf8610e414fb609b7da86d2e8ee3eebb4393fd48ff1dac6f1f268e457103d`，因此相對歷史清單「兩邊都改」屬預期；新版程式由上方同步 fingerprint 一併綁定。

第一輪 minor 的處理：E7 內容逐字一致，插入位置較示例早一行，仍在同一 test；負向字串斷言與架構日期動態化超出核准原文，未增補。安裝以同一把共用鎖保護，先增加 revision 再發布生成頁；歷史清單與同步 fingerprint 已記錄。最終提交的複審結果另記 Herdr reviewed、PR 收據與 proof。

## 備份與還原指令

備份目錄：`/home/chenkuichen/.config/jcv-development/backups/ops12-20261114T130245Z`。五份原件均在任何替換前完成備份並核 SHA；`sha256.json` 同存該目錄。來源與 state 的原始副本不進 Git。

| 備份檔 | SHA-256 |
|---|---|
| `shared-context.py` | `cdb11527ed1824be72b3bf854747ef08b24d975733d68bf856dc7ed2224a692b` |
| `state.json` | `6587a1ba15f9d6e03c10341bbecc0abdab1bfa3c943eafb14d5ade8652aacb89` |
| `AI_CONTEXT.md` | `c2ef849e5e5d8b3699b31ed9fb07efec9e4ff7f928a72fbada96d1a91d7b11cf` |
| `HISTORY.md` | `3cc60719f6b8c7f566c8dad3dfa8b68fd2ef28e5b68881e24ef9bd47a3183963` |
| `CI_ACCEPTANCE.md` | `f0f49c049e14731e298baff3100570e015d5f85d69fee95b2aa33469cf03b6a6` |

<details>
<summary>另行授權回復本案時的指令（本案未在現役執行還原）</summary>

只回復本案程式與 P2 purpose，從當下最新 state 增加 revision；不把舊 state 整包覆蓋回去。若新版程式或 P2 用途已被他人修改，指令會停止。執行後仍等既有 autosync，核對兩端 revision／state SHA；失敗保留現場，不硬推正式端。

```sh
python3 -B - '/home/chenkuichen/.config/jcv-development/backups/ops12-20261114T130245Z' <<'PY'
from pathlib import Path
import hashlib, json, os, runpy, socket, stat, subprocess, sys
root = Path('/home/chenkuichen/.config/jcv-development')
backup = Path(sys.argv[1]).resolve()
sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
assert socket.gethostname().split('.')[0] == 'jcv-code-dev'
assert backup.parent == root/'backups'
assert sha(root/'shared-context.py') == '0aaaf8610e414fb609b7da86d2e8ee3eebb4393fd48ff1dac6f1f268e457103d'
assert sha(backup/'shared-context.py') == 'cdb11527ed1824be72b3bf854747ef08b24d975733d68bf856dc7ed2224a692b'
assert sha(backup/'state.json') == '6587a1ba15f9d6e03c10341bbecc0abdab1bfa3c943eafb14d5ade8652aacb89'
live = runpy.run_path(str(root/'shared-context.py'))
old = runpy.run_path(str(backup/'shared-context.py'))
def put(path, text):
    info = path.stat()
    assert info.st_uid == os.getuid()
    old['write_atomic'](path, text)
    os.chown(path, info.st_uid, info.st_gid)
    os.chmod(path, stat.S_IMODE(info.st_mode))
with live['locked'](root):
    assert sha(root/'shared-context.py') == '0aaaf8610e414fb609b7da86d2e8ee3eebb4393fd48ff1dac6f1f268e457103d'
    state, _, _ = live['checked'](root)
    p2 = next(row for row in state['repos'] if row['id'] == 'P2')
    assert p2['purpose'] == '已於 2026-11 退役並封存唯讀（JAB-15），不開新 P2 互動任務、不 push；本機資料夾保留供既有消費者借用。該 repo 舊 take、自動掃單、續領及指揮中心互動派工入口已停用，改走 Herdr；產品領域驗收與產品程式 launcher 不因此取消。APP-19 只停開發機舊服務，正式 Bridge 現況未在本案驗證。維運工具原始碼在 /home/chenkuichen/app/jcv-ops（qw2811569/jcv-ops）'
    saved = json.loads((backup/'state.json').read_bytes())
    p2['purpose'] = next(row['purpose'] for row in saved['repos'] if row['id'] == 'P2')
    state['revision'] += 1
    old['seal_details'](state)
    old['validate_state'](state)
    raw = json.dumps(state, ensure_ascii=False, indent=2)+'\n'
    page = old['render'](state, raw.encode())
    put(root/'shared-context.py', (backup/'shared-context.py').read_text())
    for name, text in old['detail_pages'](state).items():
        put(root/name, text)
    put(root/'state.json', raw)
    put(root/'AI_CONTEXT.md', page)
    old['checked'](root)
for command in ('render', 'check'):
    subprocess.run([sys.executable, '-B', str(root/'shared-context.py'), '--root', str(root), command], check=True)
PY
```

</details>

## 尚未證明

- 正式 Bridge 已停服、正式 P2 cutover 完成，及其他 repo／服務的逐一驗收。
- 本輪沒有重驗 VM、billing、OAuth 或 live dispatch；歷史 health 200 與驗收數字仍是舊快照。
- 現役還原未執行；只有隔離演練通過。
