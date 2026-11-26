#!/usr/bin/env python3
"""共用環境 facts 唯一維護入口；模型派工讀取相同 revision。"""
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import argparse
import fcntl
import hashlib
import json
import os
import re
import socket
import sys
import tempfile
from zoneinfo import ZoneInfo

BEGIN = '<!-- JCV_SHARED_CONTEXT_BEGIN -->'
END = '<!-- JCV_SHARED_CONTEXT_END -->'
DETAIL_FILES = ('CI_ACCEPTANCE.md', 'HISTORY.md')
HERDR_REPO_ROUTES = {
    'P1': ('PD', 'main'),
    'P2': ('—', 'migration/standalone-20261007'),
    'P3': ('JP', 'migration/podcast-standalone-20261007'),
    'P4': ('JC', 'migration/standalone-20261007'),
    'P5': ('PD', 'main'),
    'RS': ('RS', 'main'),
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_atomic(path, text):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, encoding='utf-8', delete=False) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), 0o644)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def require(condition, message='共用資料格式不符合 schema'):
    if not condition:
        raise ValueError(message)


@contextmanager
def locked(root):
    if not root.is_dir():
        raise ValueError('共用目錄不存在；拒絕使用猜測或舊快取')
    with (root / '.shared-context.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def load_state(root):
    raw = (root / 'state.json').read_bytes()
    state = json.loads(raw)
    validate_state(state)
    return state, raw


def detail_pages(state):
    if 'contextLayout' not in state:
        return {}
    history = {key: value for key, value in state.items() if key not in ('dedicatedCi', 'contextLayout')}
    history['contextLayout'] = {key: value for key, value in state['contextLayout'].items() if key != 'files'}
    def page(title, note, value):
        return '# ' + title + '\n\n' + note + '\n由 shared-context.py render 產生；禁止手改。hash 綁定於 state.json 的 contextLayout.files。\n\n```json\n' + json.dumps(value, ensure_ascii=False, indent=2) + '\n```\n'
    return {
        'CI_ACCEPTANCE.md': page('專用 CI 驗收原件與界線', '完整 dedicatedCi；歷史 PASS 不代表本輪驗收，最新限制與負件均保留。', state.get('dedicatedCi')),
        'HISTORY.md': page('共用環境完整欄位與 VM 歷史', '除 dedicatedCi（另見 CI_ACCEPTANCE.md）外完整 state；VM purpose 含原始歷史與重複紀錄。', history),
    }


def seal_details(state):
    if 'contextLayout' in state:
        state['contextLayout']['files'] = {name: digest(value.encode('utf-8')) for name, value in detail_pages(state).items()}


def write_details(root, state):
    for name, value in detail_pages(state).items():
        write_atomic(root/name, value)


def validate_state(state):
    require(state['schemaVersion'] == 1 and isinstance(state['revision'], int))
    require(state['revision'] > 0)
    require(len(state['vms']) == 3)
    require({vm['role'] for vm in state['vms']} == {'development', 'staging', 'production'})
    require(len({vm['name'] for vm in state['vms']}) == 3)
    require(len({vm['project'] for vm in state['vms']}) == 3)
    for vm in state['vms']:
        require(vm['vcpu'] > 0 and vm['memoryGiB'] > 0 and vm['bootDiskGiB'] > 0)
    evidence = Path(state['evidence']['path'])
    require(evidence.is_absolute())
    evidence_bytes = evidence.read_bytes()
    require(digest(evidence_bytes) == state['evidence']['sha256'], '驗收來源變更；請先 refresh 共用資料')
    recorded = json.loads(evidence_bytes)
    require(recorded['status'] == 'PASS')
    require(state['projects'] == recorded['projects'])
    require(state['billing']['linkedProjects'] == recorded['billingLinkedProjects'])
    require(state['billing'].get('linkedProjectsNote') == recorded.get('billingLinkedProjectsNote'))
    require(state['billing']['account'] == recorded['billingAccount'])
    require(state['billing']['manager'] == recorded['billingOwnerAccount'])
    require(state['acceptance']['stagingUnitTests'] == recorded['stagingUnitTests'])
    require(state['acceptance']['stagingStatus'] == recorded['stagingAcceptance']['status'])
    require(state['acceptance']['productionStatus'] == recorded['productionResize']['status'])
    require(state['acceptance']['productionBridgeHttpStatus'] == recorded['productionResize']['afterHealth']['httpStatus'])
    for vm in state['vms']:
        original = next(row for row in recorded['vms'] if row['name'] == vm['name'])
        for key in ['project', 'vcpu', 'memoryGiB', 'bootDiskGiB', 'bootDiskType', 'machineType', 'externalIp', 'internalIp', 'instanceId', 'status']:
            require(vm[key] == original[key], f"共用 VM 欄位未符合 native 驗收：{vm['name']}/{key}")
        if 'purpose' in original:
            require(vm['purpose'] == original['purpose'], f"共用 VM 用途與操作界線不符：{vm['name']}")
    require(state['verifiedAt'] == recorded['nativeSnapshotCheckedAt'], '驗證時間未符合來源')
    if 'imapStaging' in state['acceptance']:
        require(state['acceptance']['imapStaging'] == recorded.get('imapStaging'))
        imap = state['acceptance']['imapStaging']
        require(imap['status'] == 'PASS' and imap['vm'] == 'jcv-staging' and imap['project'] == 'jcv-code-dev-20261005')
        require(imap['finmindCalls'] == 0 and imap['timerEnabled'] is False)
    if 'stagingCiBootstrap' in state['acceptance']:
        ci = state['acceptance']['stagingCiBootstrap']
        require(ci == recorded.get('stagingCiBootstrap'), 'CI 驗收與 native receipt 不符')
        require(ci['status'] == 'PASS' and ci['vm'] == 'jcv-staging' and ci['project'] == 'jcv-code-dev-20261005')
        staging = next(vm for vm in state['vms'] if vm['role'] == 'staging')
        require(str(ci['instanceId']) == str(staging['instanceId']))
        require(ci['label'] == 'jcv-staging-ci-1307-20261009' and re.fullmatch('[0-9a-f]{40}', ci['head']) is not None)
        require(all(type(ci[key]) is int and ci[key] > 0 for key in ['runId', 'jobId', 'runnerId']) and ci['runnerId'] != 21)
        require(ci['factoryInstalled'] is True and ci['p2Unchanged'] is True and ci['ephemeralRunnerRemoved'] is True)
        require(ci['timerEnabled'] is False and ci['generalRoutingEnabled'] is False)
        checked_at = datetime.fromisoformat(ci['checkedAt'])
        require(checked_at.tzinfo is not None and checked_at.utcoffset().total_seconds() == 0)
        proof_path = Path(ci['nativeProof']['path'])
        require(proof_path.is_absolute())
        proof_raw = proof_path.read_bytes()
        require(digest(proof_raw) == ci['nativeProof']['sha256'], 'CI native proof 漂移')
        proof = json.loads(proof_raw)
        require(proof['passed'] is True and bool(proof['checks']) and all(value is True for value in proof['checks'].values()))
        require(proof['summary'] == {key: value for key, value in ci.items() if key != 'nativeProof'})
        require(bool(proof['nativeEvidence']))
        for entry in proof['nativeEvidence']:
            source = Path(entry['path'])
            require(source.is_absolute() and digest(source.read_bytes()) == entry['sha256'], 'CI native 來源漂移')
    if 'stagingRecovery' in state['acceptance']:
        recovery = state['acceptance']['stagingRecovery']
        require(recovery == recorded.get('stagingRecovery'), 'O1 恢復資料與 native receipt 不符')
        staging = next(vm for vm in state['vms'] if vm['role'] == 'staging')
        require(recovery['status'] == 'PASS' and recovery['vm'] == staging['name'] and recovery['project'] == staging['project'])
        require(str(recovery['instanceId']) == str(staging['instanceId']) and recovery['externalIp'] == staging['externalIp'])
        expected_url = 'https://' + staging['externalIp'].replace('.', '-') + '.sslip.io:8443/industry-map/'
        require(recovery['url'] == expected_url and state['acceptance']['imapStaging']['url'] == expected_url, 'O1 端點與目前 VM IP 不符')
        require(recovery['p2HealthBefore'] == 200 and recovery['p2HealthAfter'] == 200 and recovery['p2MainPidUnchanged'] is True)
        require(recovery['timerEnabled'] is False and recovery['tlsHostnameAndIpSanVerified'] is True and recovery['dataInventoryUnchanged'] is True)
        require(recovery['productionTouched'] is False and recovery['billingMutated'] is False and recovery['staticIpReserved'] is False)
        require(datetime.fromisoformat(recovery['checkedAt']).tzinfo is not None)
        require(len(recovery['proofFiles']) > 0)
        for entry in recovery['proofFiles']:
            source = Path(entry['path'])
            require(source.is_absolute() and digest(source.read_bytes()) == entry['sha256'], 'O1 native 來源漂移')
    if 'dedicatedCi' in state:
        validate_dedicated_ci(state['dedicatedCi'])
    if 'contextLayout' in state:
        layout = state['contextLayout']
        require(layout['version'] == 1)
        require(set(layout['vmSummaries']) == {'development', 'staging', 'production', 'ci'})
        require(all(isinstance(v, str) and 0 < len(v) <= 1000 and '\n' not in v and '|' not in v for v in layout['vmSummaries'].values()))
        proof = Path(layout['receipt']['path'])
        require(proof.is_absolute() and digest(proof.read_bytes()) == layout['receipt']['sha256'], 'layout receipt 漂移')
        native = json.loads(proof.read_bytes())
        require(native['status'] == 'PASS' and native['scope'] == 'SHARED_CONTEXT_LAYOUT_NATIVE')
        require(native['host'] == {'name': 'jcv-code-dev', 'project': 'serious-courage-498515-g0', 'instanceId': '8145180930410995598'})
        require(layout['vmSummaries'] == native['vmSummaries'], '摘要與 layout receipt 不符')
        require(layout['previousPage'] == native['previousPage'])
        previous_page = Path(layout['previousPage']['path'])
        require(previous_page.is_absolute() and digest(previous_page.read_bytes()) == layout['previousPage']['sha256'], '舊閱讀頁原件漂移')
        baseline = Path(native['baseline']['path'])
        require(baseline.is_absolute() and digest(baseline.read_bytes()) == native['baseline']['sha256'], 'layout baseline 漂移')
        require(layout['files'] == {name: digest(value.encode('utf-8')) for name, value in detail_pages(state).items()}, '拆頁 hash 未符合 state；請以 refresh 或 render 更新')
    repo_ids = {repo['id'] for repo in state['repos']}
    require(len(state['repos']) == len(repo_ids) and repo_ids in
            ({'P1', 'P2', 'P3', 'P4', 'P5'}, {'P1', 'P2', 'P3', 'P4', 'P5', 'RS'}))
    for repo in state['repos']:
        if repo.get('status') == 'retired':
            require(repo['id'] in ('P2', 'P5') and repo['path'] is None and repo['alias'] is None,
                    '退役 repo 只限 P2／P5，且不得保留工作入口路徑')



def validate_dedicated_ci(ci):
    proof = Path(ci['evidence']['path'])
    require(proof.is_absolute())
    raw = proof.read_bytes()
    require(digest(raw) == ci['evidence']['sha256'], 'Dedicated CI native receipt 漂移')
    recorded = json.loads(raw)
    require(recorded['status'] == 'PASS' and recorded['scope'] == 'CI_VM_NATIVE_SNAPSHOT')
    require(ci['vm'] == recorded['vm'] and ci['acceptance'] == recorded['acceptance'])
    require(ci['checkedAt'] == recorded['checkedAt'])
    require(datetime.fromisoformat(ci['checkedAt']).tzinfo is not None)
    vm = ci['vm']
    require(vm['name'] == 'jcv-ci-1' and vm['project'] == 'jcv-code-dev-20261005')
    require(str(vm['instanceId']) == '955611109486997079')
    require(vm['machineType'] == 't2d-standard-8' and vm['vcpu'] == 8 and vm['memoryGiB'] == 32)
    require(vm['bootDiskGiB'] == 100 and vm['bootDiskType'] == 'pd-balanced')
    require(vm['role'] == 'ci' and vm['status'] in ['RUNNING', 'TERMINATED'])
    require(vm['noServiceAccount'] is True and vm['network'] == 'jcv-ci-net')
    require(recorded['nativeEvidence'])
    for entry in recorded['nativeEvidence']:
        path = Path(entry['path'])
        require(path.is_absolute() and digest(path.read_bytes()) == entry['sha256'], 'Dedicated CI native source 漂移')


def render(state, raw):
    taipei = datetime.fromisoformat(state['verifiedAt']).astimezone(ZoneInfo('Asia/Taipei')).strftime('%Y-%m-%d(%a) %H:%M:%S %Z')
    prod = next(vm for vm in state['vms'] if vm['role'] == 'production')
    billing = state['billing']
    billing_links = billing.get('linkedProjectsNote')
    if billing_links is None:
        billing_links = f"保留帳單已連結：{', '.join(billing['linkedProjects'])}"
    lines = [BEGIN, '# JCV 共用環境與 AI 協作現況', '',
             f"版本：revision {state['revision']}；state SHA256：{digest(raw)}。",
             f"雲端快照驗證：{taipei}（Asia/Taipei）；這是驗收快照，操作前仍查 live metadata／IAM／IP／配額。", '',
             '維護來源：`~/.config/jcv-development/state.json`；本頁由 `shared-context.py render` 產生，禁止在各 repo 另抄規格。',
             '共用資料只管環境 facts、repo 路由與協作入口；各 repo 的領域規則仍由該 repo CLAUDE.md／AGENTS.md 管理。最新使用者指令優先；舊計畫與交接不能覆蓋較新的已驗收現況。', '',
             '## VM 與執行界線', '',
             '| 職責 | VM / project | 機型與容量 | 狀態／IP | 用途與邊界 |',
             '|---|---|---|---|---|']
    roles = {'development': '開發', 'staging': '測試', 'production': '正式'}
    display_vms = list(state['vms'])
    if 'dedicatedCi' in state:
        roles['ci'] = 'CI'
        display_vms.append(state['dedicatedCi']['vm'])
    for vm in display_vms:
        purpose = state.get('contextLayout', {}).get('vmSummaries', {}).get(vm['role'], vm['purpose'])
        if 'contextLayout' in state:
            purpose += ' 完整紀錄：`~/.config/jcv-development/' + ('CI_ACCEPTANCE.md' if vm['role'] == 'ci' else 'HISTORY.md') + '`。'
        lines.append(f"| {roles[vm['role']]} | {vm['name']} / {vm['project']} | {vm['machineType']}；{vm['vcpu']} vCPU / {vm['memoryGiB']:g} GiB / {vm['bootDiskGiB']} GiB {vm['bootDiskType']} | {vm['status']}；外部 {vm['externalIp']}／內部 {vm['internalIp']} | {purpose} |")
    lines += ['', '三台皆在台灣 asia-east1-b。執行前先確認目前 physical cwd／repo／host 與目標 VM；在 jcv-code-dev 直接開發，不 SSH 自己。不得因 jcv-dev 名稱含 dev 就在正式主機做一般 build/test。',
              '測試 VM 共用於整合驗收，各 repo 獨立 release／資料／設定；目前只有 P2 首批服務已驗收，不能當作所有 repo 已部署。', '', '## 帳號與 project', '',
              f"- Project 管理：Joyce `{state['accounts']['projectManager']}`；共 {sum(row['ownerAccount'] == state['accounts']['projectManager'] for row in state['projects'])} 個可見 project。",
              f"- 保留帳單管理：`{state['billing']['manager']}`；帳單 `{state['billing']['account']}`。",
              f"- {billing_links}。bold-camera 依本人指示解除計費但 project 保留；Maps 有其他資源，不當成空 project。",
              f"- 本輪登入帳號可見 {len(state['projects'])} 個 ACTIVE project、{sum(vm['status']=='RUNNING' for vm in state['vms'])} 台 RUNNING VM；不代表整個組織的所有 project。gcloud 明確指定 --account 與 --project，不依賴 active account。",
              '- 帳號可見／IAM Owner、帳單管理與 VM 操作能力分開驗證；登入與 credentials 留各端，不搬 OAuth／service-account keys／PIN／token／原 queue。']
    for project in state['projects']:
        count = project.get('nativeComputeQueryNote')
        if count is None:
            count = f"native VM {project['nativeComputeCount']}" if project['nativeComputeCount'] is not None else f"VM 索引 {project['indexedInstanceCount']}（未啟用 Compute，不冒充 native list）"
        lines.append(f"- {project['projectId']}：{project['ownerAccount']}；計費 {'啟用' if project['billingEnabled'] else '未啟用'}；帳單 `{project.get('billingAccountName', '未驗')}`；{count}。")
    lines += ['', '## Repo 工作入口', '',
              '| ID | Herdr prefix | 預設分支 | 工作樹與中文入口 | 職責 |', '|---|---|---|---|---|']
    for repo in state['repos']:
        if repo.get('status') == 'retired':
            lines.append(f"| {repo['id']} | — | — | — | {repo['purpose']} |")
            continue
        prefix, branch = HERDR_REPO_ROUTES[repo['id']]
        lines.append(f"| {repo['id']} | {prefix} | {branch} | {repo['path']}；{repo['alias']} | {repo['purpose']} |")
    lines += ['', '中文名稱是既有目錄的 symlink，先 realpath；不是第二份程式或資料。P4 frozen-inputs 不是研究 canonical。舊 sm-asrfix 是 retired self-media 的保留工作樹，不拿來取代 P3。',
              '', '## AI 分工與真實入口', '',
              '- Herdr 是唯一互動派工入口。成本優先：預設 worker＝codex、reviewer＝codex；範圍明確的機械工作給 Pi；Claude 只留給非它不可的地方（讀者中文內容定稿、跨模型最後複審、各 space Assistant），每項寫理由。主責不變：Codex＝launcher、VM、CI、部署整合。',
              '- 派工走 Herdr；launch-*.sh 只給產品程式（P3 製作線等）與 Herdr 外批次用。秘密用 herdr-secret 名字取用。',
              '- Pi 接範圍明確的機械任務：Herdr 用 `--argv` 啟動 pi（不載 MCP／extension），brief 列准改檔案，reviewer＝codex 核對 diff 只動清單內檔案。',
              '- Codex／Pi 派工若使用同模型，不能當成獨立跨模型簽字；真跨模型複審用 Claude Code。要跨模型簽字的任務才 `--reviewer claude`。Qwen 已停用。', '', '## 驗收與任務接續', '',
              f"- 歷史驗收快照（不是即時服務狀態）：測試 VM {state['acceptance']['stagingUnitTests']} tests 與真 systemd 重啟／task 持久化，驗收 {state['acceptance']['stagingStatus']}；正式 {prod['vcpu']} vCPU／{prod['memoryGiB']:g} GiB RAM／{prod['bootDiskGiB']} GiB，固定 IP／磁碟保留，Bridge health {state['acceptance']['productionBridgeHttpStatus']}；範圍 {state['acceptance']['productionStatus']}。",
              '- 尚未證明：測試 VM 外部模型 OAuth／live dispatch、CI runner 註冊、P1／Blob 整合、所有 repo 部署、其他正式服務逐一驗收。不得把 file／fixture／單一 health 當成全服務驗收。',
              '- P2 已退役，正式 P2 cutover 不再列為待辦；這不是 cutover 已完成，也不證明正式 Bridge 已停。開發機停服範圍見 APP-19。',
              '- 一件事一個 Herdr 任務；交接寫在 ready 的 details 與 proof，不另寫交接檔（環境變更照 AI_CONTEXT 寫收據與交接）。',
              f"- 最新環境交接：{state['handoff']}",
              f"- 歷史架構圖卡（2026-10-08；封存 repo、Herdr 改版前）：{state['architecture']}",
              f"- native 證據：{state['evidence']['path']}", '',
              '共同維護：誰完成環境變更，誰以 native receipt 執行 refresh，再跑 check；讀者一律用新 revision，不能只改本頁或拿舊派工快取重用。共享資料不含任何秘密。', END]
    if 'contextLayout' in state:
        if 'imapStaging' in state['acceptance']:
            lines = [line.replace('目前只有 P2 首批服務已驗收，不能當作所有 repo 已部署。', 'P2 首批服務與 P4 IMAP 封存資料重播已驗收，不能當作所有 repo 已部署。') for line in lines]
        if 'stagingCiBootstrap' in state['acceptance']:
            lines = [line.replace('CI runner 註冊、', '一般 CI 路由與常駐 runner、') for line in lines]
    if 'imapStaging' in state['acceptance'] and 'contextLayout' not in state:
        imap = state['acceptance']['imapStaging']
        lines = [line.replace('目前只有 P2 首批服務已驗收，不能當作所有 repo 已部署。', 'P2 首批服務與 P4 IMAP 封存資料重播已驗收，不能當作所有 repo 已部署。').replace('目前只有 P2 service 已通過；', 'P2 與 IMAP 重播已通過；') for line in lines]
        index = lines.index('共同維護：誰完成環境變更，誰以 native receipt 執行 refresh，再跑 check；讀者一律用新 revision，不能只改本頁或拿舊派工快取重用。共享資料不含任何秘密。')
        lines[index:index] = [f"- P4 IMAP 歷史重播驗收：{imap['url']}；驗收 {imap['status']}（{imap['checkedAt']}），獨立 8443／測試 Basic Auth／測試自簽 TLS；2026-10-08(Thu) raw/cache 重播 full＋早版、FinMind 0 呼叫、timer disabled，部署／切換／回滾與 HTTP bytes 已驗。P2 health 前後 200；正式未操作。交接：{imap['handoff']}。現行 VM IP 以上方表格為準。", '']
    if 'stagingCiBootstrap' in state['acceptance'] and 'contextLayout' not in state:
        ci = state['acceptance']['stagingCiBootstrap']
        lines = [line.replace('CI runner 註冊、', '一般 CI 路由與常駐 runner、') for line in lines]
        checked_at = datetime.fromisoformat(ci['checkedAt']).astimezone(ZoneInfo('Asia/Taipei')).strftime('%Y-%m-%d(%a) %H:%M:%S CST')
        index = lines.index('共同維護：誰完成環境變更，誰以 native receipt 執行 refresh，再跑 check；讀者一律用新 revision，不能只改本頁或拿舊派工快取重用。共享資料不含任何秘密。')
        lines[index:index] = [f"- Staging CI 限定 bootstrap：{ci['status']}（{checked_at}）；label `{ci['label']}`，HEAD `{ci['head']}`，run {ci['runId']}／job {ci['jobId']}／runner {ci['runnerId']}。ROOT16／full8、新 factory、真 GitHub job／Worker 與 cleanup 已驗；ephemeral runner 已移除，timer disabled／一般路由未啟用，P2 基線不變。正式與舊 runner 21 未操作。交接：{ci['handoff']}。", '']
    if 'stagingRecovery' in state['acceptance'] and 'contextLayout' not in state:
        recovery = state['acceptance']['stagingRecovery']
        index = lines.index('共同維護：誰完成環境變更，誰以 native receipt 執行 refresh，再跑 check；讀者一律用新 revision，不能只改本頁或拿舊派工快取重用。共享資料不含任何秘密。')
        history = '；'.join(f"{row['project']} {row['dateLabel']} 由 {row['actor']} 改綁" for row in recovery['billingHistory'])
        lines[index:index] = [f"- O1 測試機恢復：{recovery['status']}（{recovery['dateLabel']}）；VM 開機 {recovery['vmStartedLabel']}；現行網址 {recovery['url']}。新 TLS／Basic Auth／full 與早版 HTTP bytes／raw/cache 完整性通過；P2 health 前後 200、PID／unit 不變；timer disabled。本次未重播、未重跑歷史 CI／browser 矩陣，正式未操作。交接：{recovery['handoff']}。",
                              f"- 帳單改綁稽核（native cloudbilling AssignResourceToBillingAccount）：{history}；該次歷史帳單 `{recovery['billingAccountName']}`。目前綁定以本頁各 project 帳單欄及最新 native 收據為準。", '']
    if 'dedicatedCi' in state:
        ci = state['dedicatedCi']
        label = datetime.fromisoformat(ci['checkedAt']).astimezone(ZoneInfo('Asia/Taipei')).strftime('%Y-%m-%d(%a) %H:%M:%S %Z')
        lines = [line.replace('三台皆在台灣', '核心三台與專用 CI 皆在台灣') for line in lines]
        index = lines.index(END)
        lines[index:index] = ['', f"- 專用 CI native 快照：{label}；{ci['vm']['status']}；獨立 default-deny 網路、無 SA／ingress。核心三台、project 數及既有服務驗收仍使用頁首快照，未在 CI 刷新時重驗。",
            ('- 專用 CI 驗收範圍：完整收據與逐項界線見 `~/.config/jcv-development/CI_ACCEPTANCE.md`。' if 'contextLayout' in state else '- 專用 CI 驗收範圍：' + json.dumps(ci['acceptance'], ensure_ascii=False) + '。'),
            '- 專用 CI 收據：' + ci['evidence']['path']]
    lines = [line + ' 開發權威 refresh／refresh-ci／升版 render 後，jcv-shared-context-autosync.timer 每分鐘自動同步正式 jcv-dev：只傳非秘密 profile 與 check 必要收據，既有收據異 SHA 即中止不覆寫；完整候選 check 後原子切換，正式 check 的 revision／state SHA 必須相同。失敗不回退開發 refresh，在 /home/chenkuichen/app/test/.tmp/session-coordination.md 留 WARNING 並持續重試；告警解除才可宣稱兩端一致。staging 不自動喚醒或同步；開機操作前由 owner 沿既有 operator 補同一份非秘密封包、核 metadata 與兩端 check／revision／SHA。操作、收據與回退：~/.config/jcv-development/autosync/shared-context-autosync-report.md。' if line == '共同維護：誰完成環境變更，誰以 native receipt 執行 refresh，再跑 check；讀者一律用新 revision，不能只改本頁或拿舊派工快取重用。共享資料不含任何秘密。' else line for line in lines]
    if 'contextLayout' in state:
        index = lines.index('## 驗收與任務接續')
        lines[index:index] = ['## 按需讀取的完整資料', '', '- VM 原始歷史、完整欄位與舊收據來源：`~/.config/jcv-development/HISTORY.md`。', '- CI 完整驗收 JSON、負件與 native 收據：`~/.config/jcv-development/CI_ACCEPTANCE.md`。', '- 兩檔皆由 state 產生並綁 SHA256；check 驗證內容與 hash，autosync 同世代原子切換。', '']
    result = '\n'.join(lines)+'\n'
    if 'contextLayout' in state:
        require(len(result) <= 20000, '常駐頁超過 20000 字元；請更新摘要，勿截斷歷史')
    return result


def checked(root):
    state, raw = load_state(root)
    for name, value in detail_pages(state).items():
        path = root/name
        require(path.is_file() and not path.is_symlink(), '拆頁缺失或非 regular file：' + name)
        contents = path.read_bytes()
        require(digest(contents) == state['contextLayout']['files'][name] and contents == value.encode('utf-8'), '拆頁內容漂移：' + name)
    expected = render(state, raw)
    require((root / 'AI_CONTEXT.md').read_text() == expected, '共用閱讀頁不是目前 state 的產物；請 render，不用舊快取')
    return state, raw, expected


def strip_previous(body):
    while body.startswith(BEGIN+'\n'):
        end = body.find('\n'+END+'\n')
        if end < 0:
            raise ValueError('舊 shared context 封包不完整；拒絕重派')
        body = body[end+len('\n'+END+'\n'):].lstrip('\n')
    require('\n'+BEGIN+'\n' not in body, '共享封包前綴已改版或嵌入正文；請用原始 brief 重派，不沿用舊封包')
    return body


def compose(root, preamble_path):
    preamble = preamble_path.read_text().rstrip('\n')
    body = sys.stdin.read()
    if body == preamble or body.startswith(preamble+'\n'):
        body = body[len(preamble):].lstrip('\n')
    body = strip_previous(body)
    with locked(root):
        state, raw, context = checked(root)
    # Replace runtime identity together with the reusable context on redispatch.
    runtime = f"本次 launcher：physical cwd={Path.cwd().resolve()}；shell hostname={socket.gethostname()}。worker 執行目錄與 write scope 以明確 execution root／manifest 為準；先核對 repo 與 VM metadata，不把共用 facts 當成所在主機身分。"
    context = context.replace('\n'+END+'\n', '\n'+runtime+'\n'+END+'\n')
    lines = [preamble, context.rstrip('\n'), body]
    sys.stdout.write('\n'.join(lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(os.environ.get('JCV_SHARED_CONTEXT_ROOT', Path.home()/'.config/jcv-development')))
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('render'); sub.add_parser('check'); sub.add_parser('emit')
    c = sub.add_parser('compose'); c.add_argument('--preamble', required=True, type=Path)
    c = sub.add_parser('refresh'); c.add_argument('--receipt', required=True, type=Path)
    c = sub.add_parser('refresh-ci'); c.add_argument('--receipt', required=True, type=Path)
    c = sub.add_parser('refresh-layout'); c.add_argument('--receipt', required=True, type=Path)
    args = parser.parse_args(); root = args.root.resolve()
    if args.command == 'compose':
        compose(root, args.preamble)
        return
    with locked(root):
        if args.command == 'refresh-layout':
            state, _ = load_state(root)
            receipt = args.receipt.resolve(); receipt_raw = receipt.read_bytes(); native = json.loads(receipt_raw)
            require(native['status'] == 'PASS' and native['scope'] == 'SHARED_CONTEXT_LAYOUT_NATIVE')
            require(native['baseline']['revision'] == state['revision'] and native['baseline']['sha256'] == digest((root/'state.json').read_bytes()), 'layout baseline 已前進；拒絕覆蓋其他 owner')
            ci_proof = native['migratedCiReceipt']
            require(digest(Path(ci_proof['path']).read_bytes()) == ci_proof['sha256'], '搬遷 CI 收據漂移')
            ci_native = json.loads(Path(ci_proof['path']).read_bytes())
            require(all(state['dedicatedCi'][key] == ci_native[key] for key in ('vm', 'acceptance', 'checkedAt')), 'layout refresh 不得改 CI 環境事實')
            state['dedicatedCi']['evidence'] = ci_proof
            state['contextLayout'] = {'version': 1, 'vmSummaries': native['vmSummaries'], 'previousPage': native['previousPage'], 'receipt': {'path': str(receipt), 'sha256': digest(receipt_raw)}}
            state['revision'] += 1
            seal_details(state)
            validate_state(state)
            next_json = json.dumps(state, ensure_ascii=False, indent=2)+'\n'
            next_page = render(state, next_json.encode())
            write_details(root, state)
            write_atomic(root/'state.json', next_json)
            write_atomic(root/'AI_CONTEXT.md', next_page)
        if args.command == 'refresh-ci':
            state, _ = load_state(root)
            receipt = args.receipt.resolve(); raw = receipt.read_bytes(); native = json.loads(raw)
            ci = {'vm': native['vm'], 'acceptance': native['acceptance'], 'checkedAt': native['checkedAt'],
                  'evidence': {'path': str(receipt), 'sha256': digest(raw)}}
            validate_dedicated_ci(ci)
            state['dedicatedCi'] = ci
            state['revision'] += 1
            seal_details(state)
            validate_state(state)
            next_json = json.dumps(state, ensure_ascii=False, indent=2)+'\n'
            next_page = render(state, next_json.encode())
            write_details(root, state)
            write_atomic(root/'state.json', next_json)
            write_atomic(root/'AI_CONTEXT.md', next_page)
        if args.command == 'refresh':
            state = json.loads((root/'state.json').read_text())
            receipt = args.receipt.resolve(); raw = receipt.read_bytes(); verified = json.loads(raw)
            require(verified['status'] == 'PASS' and len(verified['vms']) == 3)
            by_name = {vm['name']:vm for vm in verified['vms']}
            for vm in state['vms']:
                incoming = by_name[vm['name']]
                for key in ['project','vcpu','memoryGiB','bootDiskGiB','bootDiskType','machineType','externalIp','internalIp','instanceId','status']:
                    vm[key] = incoming[key]
                if 'purpose' in incoming:
                    vm['purpose'] = incoming['purpose']
            state['projects'] = verified['projects']
            state['billing'] = {'account':verified['billingAccount'], 'manager':verified['billingOwnerAccount'], 'linkedProjects':verified['billingLinkedProjects']}
            if 'billingLinkedProjectsNote' in verified:
                state['billing']['linkedProjectsNote'] = verified['billingLinkedProjectsNote']
            state['acceptance'] = {'stagingUnitTests':verified['stagingUnitTests'], 'stagingStatus':verified['stagingAcceptance']['status'], 'productionStatus':verified['productionResize']['status'], 'productionBridgeHttpStatus':verified['productionResize']['afterHealth']['httpStatus']}
            if 'imapStaging' in verified:
                state['acceptance']['imapStaging'] = verified['imapStaging']
            if 'stagingCiBootstrap' in verified:
                state['acceptance']['stagingCiBootstrap'] = verified['stagingCiBootstrap']
            if 'stagingRecovery' in verified:
                state['acceptance']['stagingRecovery'] = verified['stagingRecovery']
            state['revision'] += 1
            state['verifiedAt'] = verified['nativeSnapshotCheckedAt']
            state['evidence'] = {'path':str(receipt),'sha256':digest(raw)}
            if 'handoff' in verified:
                require(Path(verified['handoff']).is_absolute() and Path(verified['handoff']).is_file(), '交接檔必須存在且使用絕對路徑')
                state['handoff'] = verified['handoff']
            # Validate both artifacts before committing any part of a refresh.
            seal_details(state)
            validate_state(state)
            next_json = json.dumps(state,ensure_ascii=False,indent=2)+'\n'
            next_page = render(state,next_json.encode())
            write_details(root, state)
            write_atomic(root/'state.json', next_json)
            write_atomic(root/'AI_CONTEXT.md', next_page)
        if args.command == 'render':
            raw = (root/'state.json').read_bytes()
            state = json.loads(raw)
            if (root/'AI_CONTEXT.md').exists():
                previous = re.search(r'版本：revision (\d+)；state SHA256：([0-9a-f]{64})', (root/'AI_CONTEXT.md').read_text())
                if previous and previous.group(2) != digest(raw):
                    require(state['revision'] > int(previous.group(1)), '人工變更 state 必須先增加 revision，再 render')
            seal_details(state)
            validate_state(state)
            if 'contextLayout' in state:
                raw = (json.dumps(state, ensure_ascii=False, indent=2)+'\n').encode('utf-8')
            page = render(state, raw)
            write_details(root, state)
            if raw != (root/'state.json').read_bytes():
                write_atomic(root/'state.json', raw.decode('utf-8'))
            write_atomic(root/'AI_CONTEXT.md', page)
        state, raw, text = checked(root)
        if args.command == 'emit': sys.stdout.write(text)
        else: print(json.dumps({'status':'PASS','revision':state['revision'],'stateSha256':digest(raw),'root':str(root),'verifiedAt':state['verifiedAt']},ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except (AssertionError,ValueError,OSError,KeyError,StopIteration) as error:
        print('shared-context: fail-closed: '+str(error),file=sys.stderr)
        sys.exit(3)
