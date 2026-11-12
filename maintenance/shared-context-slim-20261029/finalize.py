from pathlib import Path
from datetime import datetime
import fcntl,hashlib,json,subprocess
R=Path('/home/chenkuichen/.config/jcv-development');B=Path(__file__).resolve().parent
local=json.loads((B/'local-acceptance.json').read_bytes());sync=json.loads((R/'autosync/status.json').read_bytes())
state_raw=(R/'state.json').read_bytes();state=json.loads(state_raw);sha=hashlib.sha256(state_raw).hexdigest()
assert sync['status']=='PASS' and sync['revision']==state['revision']==local['revision'] and sync['stateSha256']==sha==local['stateSha256']
assert sync['result']['identity']=={'name':'jcv-dev','project':'jcv-dev-joyce-20260605','instanceId':'6713727124463636319'}
for k in ['check','cliCheck']:
 assert sync['result'][k]['status']=='PASS' and sync['result'][k]['revision']==state['revision'] and sync['result'][k]['stateSha256']==sha
for name in ['shared-context.py','autosync/sync.py','autosync/remote-apply.py']:assert (R/name).read_bytes()==(B/name).read_bytes()
transport=json.loads(Path(sync['result']['transportReceipt']).read_bytes());assert all(v['closedObserved'] and v['exitCode']==0 for v in transport['receipts'])
now=datetime.now().astimezone().strftime('%Y-%m-%d(%a) %H:%M:%S %z')
acceptance={**local,'status':'PASS_SHARED_CONTEXT_SLIM_AND_AUTOSYNC','at':now,'autosync':sync,'transportAllClosedExit0':True,'activeAutosyncWarning':False,'scope':'Presentation, integrity checking, existing autosync only; no VM/CI/service changes or repo CLAUDE.md/AGENTS.md changes.'}
(B/'final-acceptance.json').write_text(json.dumps(acceptance,ensure_ascii=False,indent=2)+'\n')
percent=100*(1-local['afterCharacters']/local['beforeCharacters'])
report=f'''# 共用環境頁瘦身驗收

完成：{now}。`PASS_SHARED_CONTEXT_SLIM_AND_AUTOSYNC`。

常駐頁由 **{local['beforeCharacters']:,} → {local['afterCharacters']:,} 字元**，縮減 {percent:.2f}%，低於 20,000。原始歷史與數字均保留；四台 VM 的角色／狀態／IP／資源／操作界線、repo 路由、AI 分工與帳號／project 留在常駐頁。這些 VM facts 仍使用原 native 快照，這次沒有重新驗收服務或 CI 功能。

- revision：**{state['revision']}**（原 111）。
- state SHA256：`{sha}`。
- 開發與正式 `jcv-dev` 的 candidate check、交換後 check、獨立 CLI check 均 PASS；revision／SHA 相同。
- autosync 於 {sync['at']} PASS；既有 `dependency outside nonsecret allowlist` 告警解除，未刪歷史 WARNING。

## 變更清單

| 檔案（相對 ~/.config/jcv-development/） | 變更 |
|---|---|
| `shared-context.py` | 新增決定性拆頁、state 綁 hash、check 驗拆頁、20,000 字元上限與 receipt 驅動的 `refresh-layout`；既有 refresh／refresh-ci／render 自動更新拆頁與 hash；保留 legacy render |
| `state.json` | revision 112；新增 contextLayout 摘要／舊頁原件／receipt／兩拆頁 hash；CI facts、acceptance、checkedAt 不變，僅 evidence 指向 profile 內同來源搬遷收據 |
| `AI_CONTEXT.md` | 短摘要與按需讀取路徑 |
| `CI_ACCEPTANCE.md` | 完整 dedicatedCi JSON（含全部負件／歷史／界線），{local['files']['CI_ACCEPTANCE.md']['characters']:,} 字元 |
| `HISTORY.md` | 其餘完整 state 與 VM 原始 purpose／重複歷史，{local['files']['HISTORY.md']['characters']:,} 字元 |
| `autosync/sync.py` | 封包帶入 state 綁定的拆頁、layout receipt、舊 state／頁原件；原非秘密來源白名單保留 |
| `autosync/remote-apply.py` | 兩拆頁加入 mutable generation，跟 state／page／tool 同批原子交換；原 receipt 衝突保護不變 |
| `evidence/shared-context-slim-20261029/` | 原 state／閱讀頁完整 bytes、CI 必要來源原樣複製與搬遷 snapshot、layout native receipt；13 份必要收據納入 autosync，原路徑原件不改；初稿 receipt 另保留未引用 |
| `maintenance/shared-context-slim-20261029/` | 三個程式修改前備份、候選、測試、安裝與驗收原件；不複製 repo |
| `autosync/shared-context-autosync-report.md` | 追加本次拆頁與同步結果 |

`state.json` 仍保有原本的完整業務欄位，不是用截斷或省略取代歷史。HISTORY 與 CI_ACCEPTANCE 可重組所有舊 state 欄位；revision 與 evidence 路徑變動前的 exact state、原閱讀頁另受 hash 保護並同步，避免遺失舊 renderer 的固定文案。兩拆頁 hash 不把自身 manifest 再寫入拆頁，避免循環 hash。

## 驗證

33 tests PASS：拆頁與原件 14、兩拆頁原子替換／回退 4、安裝後既有 autosync 15。覆蓋 legacy bytes、所有舊欄位重建、主要環境 facts、render 決定性、compose 只帶短頁、拆頁 tamper／缺檔／symlink／transport 重算 hash 後仍拒絕、refresh／refresh-ci 與人工升版 render、重送 receipt 拒絕、超長頁拒絕、收據衝突與交換後中斷／回退。正式 profile 的一般與 `-O` check 均 PASS，render 重跑四檔 bytes 不變。

實際封包 60 檔；所有檔案在正式切換後均由 receiver 逐檔 hash 讀回驗證。正式原 revision 109 → 112；正式 VM identity 是 jcv-dev／jcv-dev-joyce-20260605／6713727124463636319。保留原正式世代 `{sync['result']['backup']}`；不把舊世代當成新的環境權威。

- [完整最終驗收](final-acceptance.json)
- [本機驗收](local-acceptance.json)
- [封包檔案與 hash](bundle-verification.json)
- [正式傳輸原件]({sync['result']['transportReceipt']})
- [14 項測試](tests-slim.log)、[4 項拆頁交換測試](tests-detail-mirror.log)、[安裝後 15 項 autosync 測試](tests-installed-autosync.log)
- native layout receipt：`{R}/evidence/shared-context-slim-20261029/layout-native-receipt-v2.json`。

後續照原 `refresh --receipt`／`refresh-ci --receipt`；`render` 會更新拆頁與 state hash，人工改 state 仍須先升 revision。需改摘要時用新的原生 layout receipt 與 `refresh-layout --receipt`，必須綁當前 baseline 且不得改 CI vm／acceptance／checkedAt。autosync 每分鐘沿既有通道同步，仍以兩端 check 相同及 status PASS 才可報完成。
'''
(B/'report.md').write_text(report)
# Append within the shared coordination lock; preserve other agents' ongoing work.
coord=Path('/home/chenkuichen/app/test/.tmp/session-coordination.md')
line=f'{now} codex:shared-context-slim DONE chars={local["beforeCharacters"]}->{local["afterCharacters"]} revision={state["revision"]} stateSha256={sha} dev/prod-check=PASS autosync=PASS WARNING-cleared tests=33; report={B}/report.md'
with coord.open('a') as f:
 fcntl.flock(f,fcntl.LOCK_EX);f.write('\n- '+line+'\n');f.flush()
handoff=Path('/home/chenkuichen/app/test/.tmp/codex-handoffs/2026-10-29-shared-context-slim.md')
lines=[
 '# 共用環境頁瘦身 DONE',
 f'- 完成：{now}；常駐頁 {local["beforeCharacters"]:,} → {local["afterCharacters"]:,} 字元（-{percent:.2f}%）。',
 f'- revision {state["revision"]}；state SHA256 `{sha}`。',
 '- 變更：shared-context.py、state.json、AI_CONTEXT.md、CI_ACCEPTANCE.md、HISTORY.md、autosync/sync.py、autosync/remote-apply.py；全在 ~/.config/jcv-development/。',
 '- 完整 CI JSON／VM 歷史已拆頁，hash 綁 state；舊 state／閱讀頁與 CI 原件均保留並同步，無刪資訊。',
 f'- jcv-dev autosync {sync["at"]} PASS；兩端 candidate／CLI check revision／SHA 相同，原白名單 WARNING 已解除。',
 '- 33 tests PASS；含決定性、全舊欄位重建、tamper／缺檔拒絕、真正 receiver 與原子回退；一般／-O check PASS。',
 f'- 完整變更與驗收：{B}/report.md；final-acceptance.json。',
 '- 本人裁示：Codex-12 brief（2026-10-29）共用環境 CI 長收據交 Codex 維護；未改 repo 入口或 VM／CI／正式服務。',
 '- 未完待辦：無；後續沿原 refresh／refresh-ci／render 與 autosync；本任務結案，其他工作另開對話。']
assert len(lines)<=10;handoff.parent.mkdir(parents=True,exist_ok=True);handoff.write_text('\n'.join(lines)+'\n')
with (R/'autosync/shared-context-autosync-report.md').open('a') as f:
 f.write(f'\n\n## 2026-10-29 Codex-12：常駐頁拆分\n\n常駐頁 {local["beforeCharacters"]:,} → {local["afterCharacters"]:,} 字元；revision {state["revision"]}／SHA `{sha}`。兩拆頁 CI_ACCEPTANCE.md、HISTORY.md 受 state hash 與 check 驗證，跟三 core 同世代原子替換；本次封包 60 檔。最新 CI 暫存原件已原樣搬到 profile evidence，舊 allowlist 告警解除。正式獨立 CLI check 與權威相符，autosync {sync["at"]} PASS。以上數字取代前文歷史的三個可變核心／61 檔快照；既有 receipt 不覆寫與原子切換語意保留。完整原件：`{B}/report.md`、`{B}/final-acceptance.json`。\n')
print(json.dumps({'status':acceptance['status'],'report':str(B/'report.md'),'handoff':str(handoff),'handoffLines':len(lines),'coordinationLine':line},ensure_ascii=False))
