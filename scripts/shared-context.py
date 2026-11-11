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
HERDR_REPO_ROUTES = {
    'P1': ('PD', 'main'),
    'P2': ('JAB', 'migration/standalone-20261007'),
    'P3': ('JP', 'migration/podcast-standalone-20261007'),
    'P4': ('JC', 'migration/standalone-20261007'),
    'P5': ('PD', 'main'),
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
    require(state['verifiedAt'] == recorded['nativeSnapshotCheckedAt'], '驗證時間未符合來源')
    require(len(state['repos']) == 5 and len({repo['id'] for repo in state['repos']}) == 5)


def render(state, raw):
    taipei = datetime.fromisoformat(state['verifiedAt']).astimezone(ZoneInfo('Asia/Taipei')).strftime('%Y-%m-%d %H:%M:%S %Z')
    prod = next(vm for vm in state['vms'] if vm['role'] == 'production')
    lines = [BEGIN, '# JCV 共用環境與 AI 協作現況', '',
             f"版本：revision {state['revision']}；state SHA256：{digest(raw)}。",
             f"雲端快照驗證：{taipei}（Asia/Taipei）；這是驗收快照，操作前仍查 live metadata／IAM／IP／配額。", '',
             '維護來源：`~/.config/jcv-development/state.json`；本頁由 `shared-context.py render` 產生，禁止在各 repo 另抄規格。',
             '共用資料只管環境 facts、repo 路由與協作入口；各 repo 的領域規則仍由該 repo CLAUDE.md／AGENTS.md 管理。最新使用者指令優先；舊計畫與交接不能覆蓋較新的已驗收現況。', '',
             '## VM 與執行界線', '',
             '| 職責 | VM / project | 機型與容量 | 用途與邊界 |',
             '|---|---|---|---|']
    roles = {'development': '開發', 'staging': '測試', 'production': '正式'}
    for vm in state['vms']:
        lines.append(f"| {roles[vm['role']]} | {vm['name']} / {vm['project']} | {vm['machineType']}；{vm['vcpu']} vCPU / {vm['memoryGiB']:g} GiB / {vm['bootDiskGiB']} GiB {vm['bootDiskType']} | {vm['purpose']} |")
    lines += ['', '三台皆在台灣 asia-east1-b。執行前先確認目前 physical cwd／repo／host 與目標 VM；在 jcv-code-dev 直接開發，不 SSH 自己。不得因 jcv-dev 名稱含 dev 就在正式主機做一般 build/test。',
              '測試 VM 共用於整合驗收，各 repo 獨立 release／資料／設定；目前只有 P2 首批服務已驗收，不能當作所有 repo 已部署。', '', '## 帳號與 project', '',
              f"- Project 管理：Joyce `{state['accounts']['projectManager']}`；共 {sum(row['ownerAccount'] == state['accounts']['projectManager'] for row in state['projects'])} 個可見 project。",
              f"- 原帳單管理：Jessie `{state['billing']['manager']}`；帳單 `{state['billing']['account']}`。",
              f"- 原帳單已連結：{', '.join(state['billing']['linkedProjects'])}。bold-camera 依本人指示解除計費但 project 保留；Maps 有其他資源，不當成空 project。",
              f"- 本輪登入帳號可見 {len(state['projects'])} 個 ACTIVE project、{sum(vm['status']=='RUNNING' for vm in state['vms'])} 台 RUNNING VM；不代表整個組織的所有 project。gcloud 明確指定 --account 與 --project，不依賴 active account。",
              '- 帳號可見／IAM Owner、帳單管理與 VM 操作能力分開驗證；登入與 credentials 留各端，不搬 OAuth／service-account keys／PIN／token／原 queue。']
    for project in state['projects']:
        count = f"native VM {project['nativeComputeCount']}" if project['nativeComputeCount'] is not None else f"VM 索引 {project['indexedInstanceCount']}（未啟用 Compute，不冒充 native list）"
        lines.append(f"- {project['projectId']}：{project['ownerAccount']}；計費 {'啟用' if project['billingEnabled'] else '未啟用'}；{count}。")
    lines += ['', '## Repo 工作入口', '',
              '| ID | Herdr prefix | 預設分支 | 工作樹與中文入口 | 職責 |', '|---|---|---|---|---|']
    for repo in state['repos']:
        prefix, branch = HERDR_REPO_ROUTES[repo['id']]
        lines.append(f"| {repo['id']} | {prefix} | {branch} | {repo['path']}；{repo['alias']} | {repo['purpose']} |")
    lines += ['', '中文名稱是既有目錄的 symlink，先 realpath；不是第二份程式或資料。P5 是 P1 Git worktree 的研究工作區，依本人方案 A 將退役，研究歸 jcv-self-media；P4 frozen-inputs 不是研究 canonical。舊 sm-asrfix 是 retired self-media 的保留工作樹，不拿來取代 P3。',
              'P5 在 Herdr 共用 P1 任務庫（PD），worktree 預設從 P1 main 開。', '', '## AI 分工與真實入口', '',
              '- Herdr 是唯一互動派工入口。成本優先：預設 worker＝codex、reviewer＝codex；範圍明確的機械工作給 Pi；Claude 只留給非它不可的地方（讀者中文內容定稿、跨模型最後複審、各 space Assistant），每項寫理由。主責不變：Codex＝launcher、VM、CI、部署整合。',
              '- 派工走 Herdr；launch-*.sh 只給產品程式（P3 製作線等）與 Herdr 外批次用。秘密用 herdr-secret 名字取用。',
              '- Pi 接範圍明確的機械任務：Herdr 用 `--argv` 啟動 pi（不載 MCP／extension），brief 列准改檔案，reviewer＝codex 核對 diff 只動清單內檔案。',
              '- Codex／Pi 派工若使用同模型，不能當成獨立跨模型簽字；真跨模型複審用 Claude Code。要跨模型簽字的任務才 `--reviewer claude`。Qwen 已停用。', '', '## 驗收與任務接續', '',
              f"- 已完成：測試 VM {state['acceptance']['stagingUnitTests']} tests 與真 systemd 重啟／task 持久化，驗收 {state['acceptance']['stagingStatus']}；正式 {prod['vcpu']} vCPU／{prod['memoryGiB']:g} GiB RAM／{prod['bootDiskGiB']} GiB，固定 IP／磁碟保留，Bridge health {state['acceptance']['productionBridgeHttpStatus']}；範圍 {state['acceptance']['productionStatus']}。",
              '- 尚未證明：測試 VM 外部模型 OAuth／live dispatch、CI runner 註冊、P1／Blob 整合、所有 repo 部署、正式 P2 cutover、其他正式服務逐一驗收。不得把 file／fixture／單一 health 當成全服務驗收。',
              '- 一件事一個 Herdr 任務；交接寫在 ready 的 details 與 proof，不另寫交接檔（環境變更照 AI_CONTEXT 寫收據與交接）。',
              f"- 最新環境交接：{state['handoff']}",
              f"- 詳細現況圖卡：{state['architecture']}",
              f"- native 證據：{state['evidence']['path']}", '',
              '共同維護：誰完成環境變更，誰以 native receipt 執行 refresh，再跑 check；讀者一律用新 revision，不能只改本頁或拿舊派工快取重用。共享資料不含任何秘密。', END]
    return '\n'.join(lines)+'\n'


def checked(root):
    state, raw = load_state(root)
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
    args = parser.parse_args(); root = args.root.resolve()
    if args.command == 'compose':
        compose(root, args.preamble)
        return
    with locked(root):
        if args.command == 'refresh':
            state = json.loads((root/'state.json').read_text())
            receipt = args.receipt.resolve(); raw = receipt.read_bytes(); verified = json.loads(raw)
            require(verified['status'] == 'PASS' and len(verified['vms']) == 3)
            by_name = {vm['name']:vm for vm in verified['vms']}
            for vm in state['vms']:
                incoming = by_name[vm['name']]
                for key in ['project','vcpu','memoryGiB','bootDiskGiB','bootDiskType','machineType','externalIp','internalIp','instanceId','status']:
                    vm[key] = incoming[key]
            state['projects'] = verified['projects']
            state['billing'] = {'account':verified['billingAccount'], 'manager':verified['billingOwnerAccount'], 'linkedProjects':verified['billingLinkedProjects']}
            state['acceptance'] = {'stagingUnitTests':verified['stagingUnitTests'], 'stagingStatus':verified['stagingAcceptance']['status'], 'productionStatus':verified['productionResize']['status'], 'productionBridgeHttpStatus':verified['productionResize']['afterHealth']['httpStatus']}
            state['revision'] += 1
            state['verifiedAt'] = verified['nativeSnapshotCheckedAt']
            state['evidence'] = {'path':str(receipt),'sha256':digest(raw)}
            # Validate both artifacts before committing any part of a refresh.
            validate_state(state)
            next_json = json.dumps(state,ensure_ascii=False,indent=2)+'\n'
            next_page = render(state,next_json.encode())
            write_atomic(root/'state.json', next_json)
            write_atomic(root/'AI_CONTEXT.md', next_page)
        if args.command in ['render', 'refresh']:
            state, raw = load_state(root)
            if args.command == 'render' and (root/'AI_CONTEXT.md').exists():
                previous = re.search(r'版本：revision (\d+)；state SHA256：([0-9a-f]{64})', (root/'AI_CONTEXT.md').read_text())
                if previous and previous.group(2) != digest(raw):
                    require(state['revision'] > int(previous.group(1)), '人工變更 state 必須先增加 revision，再 render')
            write_atomic(root/'AI_CONTEXT.md',render(state,raw))
        state, raw, text = checked(root)
        if args.command == 'emit': sys.stdout.write(text)
        else: print(json.dumps({'status':'PASS','revision':state['revision'],'stateSha256':digest(raw),'root':str(root),'verifiedAt':state['verifiedAt']},ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except (AssertionError,ValueError,OSError,KeyError,StopIteration) as error:
        print('shared-context: fail-closed: '+str(error),file=sys.stderr)
        sys.exit(3)
