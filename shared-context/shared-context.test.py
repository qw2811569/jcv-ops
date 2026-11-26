#!/usr/bin/env python3
"""共享 facts 的派工交付／刷新／拒絕驗收；只使用隔離 fixture 與 CLI 替身。"""
from pathlib import Path
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parent.parent
LOADER = Path(__file__).with_name('shared-context.py')
BEGIN = '<!-- JCV_SHARED_CONTEXT_BEGIN -->'
END = '<!-- JCV_SHARED_CONTEXT_END -->'

class SharedContextTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='shared-context-test-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / 'profile'
        self.root.mkdir()
        (self.root / 'shared-context.py').symlink_to(LOADER)
        self.home = self.base / 'home'
        self.home.mkdir()
        self.cwd = self.base / 'workspace'
        self.cwd.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), JCV_SHARED_CONTEXT_ROOT=str(self.root))
        self.native = {
            'status': 'PASS', 'nativeSnapshotCheckedAt': '2026-10-08T07:00:00+00:00',
            'billingAccount': 'fixture-billing', 'billingOwnerAccount': 'billing@example.test',
            'billingLinkedProjects': ['fixture-dev', 'fixture-stage', 'fixture-prod'],
            'stagingUnitTests': 3, 'stagingAcceptance': {'status': 'PASS'},
            'productionResize': {'status': 'PASS_FIXTURE', 'afterHealth': {'httpStatus': 200}},
            'projects': [], 'vms': [],
        }
        for name, project, role, cpu in [('dev-vm', 'fixture-dev', 'development', 12),
                                         ('stage-vm', 'fixture-stage', 'staging', 4),
                                         ('prod-vm', 'fixture-prod', 'production', 8)]:
            self.native['vms'].append(dict(name=name, project=project, vcpu=cpu,
                memoryGiB=16, bootDiskGiB=50, bootDiskType='pd-balanced',
                machineType=f'fixture-{cpu}', externalIp='192.0.2.1', internalIp='10.0.0.1',
                instanceId=f'fixture-{name}', status='RUNNING'))
            self.native['projects'].append(dict(projectId=project, ownerAccount='owner@example.test',
                billingEnabled=True, nativeComputeCount=1, indexedInstanceCount=None))
        self.receipt = self.base / 'native.json'
        self.write_json(self.receipt, self.native)
        self.state = dict(schemaVersion=1, revision=1,
            verifiedAt=self.native['nativeSnapshotCheckedAt'],
            evidence=dict(path=str(self.receipt), sha256=self.sha(self.receipt)),
            accounts=dict(projectManager='owner@example.test'),
            projects=self.native['projects'],
            billing=dict(account=self.native['billingAccount'], manager=self.native['billingOwnerAccount'],
                linkedProjects=self.native['billingLinkedProjects']),
            acceptance=dict(stagingUnitTests=3, stagingStatus='PASS', productionStatus='PASS_FIXTURE',
                productionBridgeHttpStatus=200),
            vms=[dict(vm, role=role, purpose='隔離 fixture') for vm, role in
                zip(self.native['vms'], ['development', 'staging', 'production'])],
            repos=[dict(id=f'P{i}', path=str(self.cwd), alias=str(self.cwd), purpose='fixture')
                for i in range(1, 6)], handoff='fixture-handoff', architecture='fixture-diagram')
        self.write_json(self.root / 'state.json', self.state)
        self.assertEqual(self.cli('render').returncode, 0)

    @staticmethod
    def write_json(path, value):
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n')

    @staticmethod
    def sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def cli(self, *args, body=None, cwd=None):
        return subprocess.run([sys.executable, str(LOADER), '--root', str(self.root), *args],
            input=body, cwd=cwd or self.cwd, env=self.env, capture_output=True, text=True, timeout=15)

    def compose(self, body, cwd=None):
        # 直接驗本 repo 的 compose CLI；P2 launcher 的載入策略由 P2 測試負責。
        preamble = self.base / 'preamble.md'
        preamble.write_text('禁手算 epoch\n')
        return self.cli('compose', '--preamble', str(preamble), body=body, cwd=cwd)

    def test_herdr_repo_routes_render_without_new_state_fields(self):
        page = (self.root / 'AI_CONTEXT.md').read_text()
        self.assertIn('| ID | Herdr prefix | 預設分支 | 工作樹與中文入口 | 職責 |', page)
        routes = [('P1', 'PD', 'main'), ('P2', '—', 'migration/standalone-20261007'),
                  ('P3', 'JP', 'migration/podcast-standalone-20261007'),
                  ('P4', 'JC', 'migration/standalone-20261007'), ('P5', 'PD', 'main')]
        for repo_id, prefix, branch in routes:
            with self.subTest(repo=repo_id):
                self.assertIn(f'| {repo_id} | {prefix} | {branch} | {self.cwd}；{self.cwd} | fixture |', page)
        self.assertNotIn('P5 在 Herdr 共用 P1 任務庫', page)
        self.assertNotIn('將退役', page)
        self.assertIn('歷史驗收快照（不是即時服務狀態）', page)
        self.assertIn('正式 P2 cutover 不再列為待辦', page)
        self.assertIn('不證明正式 Bridge 已停', page)
        self.assertIn('歷史架構圖卡（2026-10-08；封存 repo、Herdr 改版前）', page)
        self.assertEqual(json.loads((self.root / 'state.json').read_text()), self.state)
        self.assertEqual(self.cli('check').returncode, 0)

    def test_herdr_dispatch_replaces_interactive_wrapper_policy(self):
        page = self.cli('emit').stdout
        for text in ['Herdr 是唯一互動派工入口。', '預設 worker＝codex、reviewer＝codex',
                     '讀者中文內容定稿、跨模型最後複審、各 space Assistant', '每項寫理由',
                     '主責不變：Codex＝launcher、VM、CI、部署整合。',
                     'launch-*.sh 只給產品程式（P3 製作線等）與 Herdr 外批次用。',
                     '秘密用 herdr-secret 名字取用。',
                     'Herdr 用 `--argv` 啟動 pi（不載 MCP／extension）',
                     'brief 列准改檔案，reviewer＝codex 核對 diff 只動清單內檔案。',
                     'Codex／Pi 派工若使用同模型，不能當成獨立跨模型簽字',
                     '要跨模型簽字的任務才 `--reviewer claude`']:
            with self.subTest(text=text):
                self.assertIn(text, page)
        self.assertEqual(page.count('Qwen 已停用。'), 1)
        for obsolete in ['不得直接繞 wrapper', '目前無 shell', 'Pi worker 使用 --no-context-files']:
            self.assertNotIn(obsolete, page)

    def test_retired_p5_and_research_canonical_render_without_old_worktree(self):
        missing = self.base / 'missing-research-worktree'
        self.assertFalse(missing.exists())
        # 舊格式也只驗資料；repo path 不需要存在。
        self.state['repos'][-1].update(path=str(missing), alias=str(missing))
        self.state['revision'] += 1
        self.write_json(self.root / 'state.json', self.state)
        self.assertEqual(self.cli('render').returncode, 0)
        self.assertEqual(self.cli('check').returncode, 0)

        self.state['repos'][-1] = dict(id='P5', status='retired', path=None, alias=None,
            purpose='已退役（2026-11-12），研究正本在 /home/chenkuichen/app/jcv-self-media（Herdr prefix RS）')
        self.state['repos'].append(dict(id='RS', path='/home/chenkuichen/app/jcv-self-media',
            alias='/home/chenkuichen/app/jcv-self-media', purpose='研究正本'))
        self.state['revision'] += 1
        self.write_json(self.root / 'state.json', self.state)
        result = self.cli('render')
        self.assertEqual(result.returncode, 0, result.stderr)
        page = self.cli('emit').stdout
        self.assertIn('| P5 | — | — | — | 已退役（2026-11-12）', page)
        self.assertIn('| RS | RS | main | /home/chenkuichen/app/jcv-self-media', page)
        self.assertNotIn(str(missing), page)
        self.assertNotIn('P5 在 Herdr 共用 P1 任務庫', page)
        self.assertNotIn('將退役', page)
        self.assertEqual(self.cli('check').returncode, 0)
        self.assertFalse(missing.exists())

        # 入口數量變更仍必須拒絕重複或遺失的 repo。
        self.state['repos'][-1]['id'] = 'P4'
        self.write_json(self.root / 'state.json', self.state)
        self.assertNotEqual(self.cli('render').returncode, 0)

    def test_retired_p2_drops_deleted_checkout_and_keeps_github_history(self):
        url = 'https://github.com/qw2811569/jcv-agent-bridge/blob/migration/standalone-20261007/docs/reviews/2026-10-08-gcp-architecture.md'
        retired = dict(id='P2', status='retired', path=None, alias=None,
            purpose='已退役；本機資料夾 2026-11-24 已刪；歷史在 GitHub')
        self.state['repos'][1] = retired
        self.state['architecture'] = url
        self.state['revision'] += 1
        self.write_json(self.root / 'state.json', self.state)
        result = self.cli('render')
        self.assertEqual(result.returncode, 0, result.stderr)
        page = self.cli('emit').stdout
        self.assertIn('| P2 | — | — | — | 已退役；本機資料夾 2026-11-24 已刪', page)
        self.assertIn('改版前）：' + url, page)
        self.assertNotIn('None', page)
        self.assertEqual(self.cli('check').returncode, 0)

        # 退役列仍不得留本機路徑；P2／P5 以外的 repo 不得標退役。
        good = (self.root / 'AI_CONTEXT.md').read_bytes()
        self.state['revision'] += 1
        for index, row in [(1, dict(retired, path=str(self.cwd))), (1, dict(retired, alias=str(self.cwd))),
                           (0, dict(retired, id='P1')), (2, dict(retired, id='P3')), (3, dict(retired, id='P4'))]:
            with self.subTest(row=row):
                state = json.loads(json.dumps(self.state))
                state['repos'][index] = row
                self.write_json(self.root / 'state.json', state)
                refused = self.cli('render')
                self.assertEqual(refused.returncode, 3)
                self.assertIn('退役', refused.stderr)
                self.assertEqual((self.root / 'AI_CONTEXT.md').read_bytes(), good)

    def test_herdr_handoff_preserves_environment_receipts_and_acceptance(self):
        page = (self.root / 'AI_CONTEXT.md').read_text()
        self.assertIn('一件事一個 Herdr 任務；交接寫在 ready 的 details 與 proof，不另寫交接檔（環境變更照 AI_CONTEXT 寫收據與交接）。', page)
        self.assertNotIn('同一任務可在原對話接續', page)
        self.assertIn('測試 VM 3 tests 與真 systemd 重啟／task 持久化，驗收 PASS', page)
        self.assertIn('範圍 PASS_FIXTURE', page)
        self.assertIn(f'- native 證據：{self.receipt}', page)
        self.assertIn('誰以 native receipt 執行 refresh，再跑 check', page)

    def test_refresh_renders_unavailable_inventory_on_the_project_and_billing_rows(self):
        billing_note = '保留帳單：已確認 fixture-stage 解除連結，完整關聯清單未取得'
        vm_note = 'VM 清單回 0 筆，停計費使逐台查詢被拒，VM 現況未確認'
        self.native['billingLinkedProjects'] = []
        self.native['billingLinkedProjectsNote'] = billing_note
        self.native['projects'][1].update(billingEnabled=False, billingAccountName='',
                                          nativeComputeCount=None, nativeComputeQueryNote=vm_note)
        next_receipt = self.base / 'native-billing.json'
        self.write_json(next_receipt, self.native)
        result = self.cli('refresh', '--receipt', str(next_receipt))
        self.assertEqual(result.returncode, 0, result.stderr)
        page = (self.root / 'AI_CONTEXT.md').read_text()
        self.assertIn(f'- {billing_note}。', page)
        self.assertIn(f'- fixture-stage：owner@example.test；計費 未啟用；帳單 ``；{vm_note}。', page)
        self.assertNotIn('native VM 0', page)
        self.assertEqual(self.cli('check').returncode, 0)

        state = json.loads((self.root / 'state.json').read_text())
        state['billing']['linkedProjectsNote'] = '缺少收據的說法'
        self.write_json(self.root / 'state.json', state)
        self.assertEqual(self.cli('check').returncode, 3)

    def enable_layout(self):
        self.ci_source = self.base / 'ci-native-source.json'
        self.write_json(self.ci_source, {'fixture': '隔離 CI 原始證據'})
        self.ci_receipt = self.base / 'ci-native.json'
        ci_vm = dict(name='jcv-ci-1', project='jcv-code-dev-20261005', role='ci',
            instanceId='955611109486997079', machineType='t2d-standard-8', vcpu=8,
            memoryGiB=32, bootDiskGiB=100, bootDiskType='pd-balanced', status='RUNNING',
            noServiceAccount=True, network='jcv-ci-net', externalIp='192.0.2.4',
            internalIp='10.0.0.4', purpose='隔離 CI fixture')
        self.write_json(self.ci_receipt, dict(status='PASS', scope='CI_VM_NATIVE_SNAPSHOT',
            vm=ci_vm, acceptance={'status': 'PASS_FIXTURE', 'notProven': ['正式環境未操作']},
            checkedAt=self.native['nativeSnapshotCheckedAt'],
            nativeEvidence=[dict(path=str(self.ci_source), sha256=self.sha(self.ci_source))]))
        result = self.cli('refresh-ci', '--receipt', str(self.ci_receipt))
        self.assertEqual(result.returncode, 0, result.stderr)
        baseline = self.base / 'layout-baseline.json'
        shutil.copyfile(self.root / 'state.json', baseline)
        self.previous_page = self.base / 'previous-page.md'
        shutil.copyfile(self.root / 'AI_CONTEXT.md', self.previous_page)
        self.layout_receipt = self.base / 'layout-native.json'
        self.layout_native = dict(status='PASS', scope='SHARED_CONTEXT_LAYOUT_NATIVE',
            host=dict(name='jcv-code-dev', project='serious-courage-498515-g0',
                instanceId='8145180930410995598'),
            baseline=dict(path=str(baseline), sha256=self.sha(baseline), revision=2),
            previousPage=dict(path=str(self.previous_page), sha256=self.sha(self.previous_page)),
            vmSummaries={role: f'隔離 {role} 摘要' for role in ['development', 'staging', 'production', 'ci']},
            migratedCiReceipt=dict(path=str(self.ci_receipt), sha256=self.sha(self.ci_receipt)))
        self.write_json(self.layout_receipt, self.layout_native)
        result = self.cli('refresh-layout', '--receipt', str(self.layout_receipt))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.cli('check').returncode, 0)

    def profile_bytes(self):
        return {name: (self.root / name).read_bytes()
            for name in ['state.json', 'AI_CONTEXT.md', 'HISTORY.md', 'CI_ACCEPTANCE.md']}

    def test_layout_pages_pass_clean_and_reject_each_tampered_page(self):
        self.enable_layout()
        for optimize in ['0', '1']:
            self.env['PYTHONOPTIMIZE'] = optimize
            for name in ['HISTORY.md', 'CI_ACCEPTANCE.md', 'AI_CONTEXT.md']:
                with self.subTest(page=name, optimize=optimize):
                    path = self.root / name
                    original = path.read_bytes()
                    self.assertEqual(self.cli('check').returncode, 0)
                    path.write_bytes(original + b'\nunauthorized page change\n')
                    result = self.cli('check')
                    self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                    self.assertIn('fail-closed', result.stderr)
                    self.assertNotIn('PASS', result.stdout)
                    self.assertEqual(self.cli('emit').returncode, 3)
                    self.assertEqual(self.compose('正文').returncode, 3)
                    path.write_bytes(original)
                    self.assertEqual(self.cli('check').returncode, 0)

    def test_layout_detail_pages_must_exist_as_regular_files(self):
        self.enable_layout()
        for name in ['HISTORY.md', 'CI_ACCEPTANCE.md']:
            with self.subTest(page=name):
                path = self.root / name
                original = path.read_bytes()
                path.unlink()
                self.assertEqual(self.cli('check').returncode, 3)
                target = self.base / name
                target.write_bytes(original)
                path.symlink_to(target)
                result = self.cli('check')
                self.assertEqual(result.returncode, 3)
                self.assertIn('非 regular file', result.stderr)
                path.unlink()
                path.write_bytes(original)
                self.assertEqual(self.cli('check').returncode, 0)

    def test_layout_rejects_state_hash_and_provenance_drift(self):
        self.enable_layout()
        before = self.profile_bytes()
        state = json.loads(before['state.json'])
        state['contextLayout']['files']['HISTORY.md'] = '0' * 64
        self.write_json(self.root / 'state.json', state)
        result = self.cli('check')
        self.assertEqual(result.returncode, 3)
        self.assertIn('拆頁 hash 未符合 state', result.stderr)
        (self.root / 'state.json').write_bytes(before['state.json'])
        baseline = Path(self.layout_native['baseline']['path'])
        for path, error in [(self.layout_receipt, 'layout receipt 漂移'),
                            (self.previous_page, '舊閱讀頁原件漂移'),
                            (baseline, 'layout baseline 漂移')]:
            with self.subTest(source=path.name):
                original = path.read_bytes()
                path.write_bytes(original + b'\n')
                result = self.cli('check')
                self.assertEqual(result.returncode, 3)
                self.assertIn(error, result.stderr)
                path.write_bytes(original)
        self.assertEqual(self.cli('check').returncode, 0)
        self.assertEqual(self.profile_bytes(), before)

    def test_dedicated_ci_receipt_and_native_source_drift_are_rejected(self):
        self.enable_layout()
        for path, error in [(self.ci_receipt, 'Dedicated CI native receipt 漂移'),
                            (self.ci_source, 'Dedicated CI native source 漂移')]:
            with self.subTest(source=path.name):
                original = path.read_bytes()
                path.write_bytes(original + b'\n')
                result = self.cli('check')
                self.assertEqual(result.returncode, 3)
                self.assertIn(error, result.stderr)
                path.write_bytes(original)
        self.assertEqual(self.cli('check').returncode, 0)

    def test_invalid_ci_refresh_preserves_all_previous_pages(self):
        self.enable_layout()
        before = self.profile_bytes()
        invalid = json.loads(self.ci_receipt.read_text())
        invalid['vm']['noServiceAccount'] = False
        receipt = self.base / 'invalid-ci.json'
        self.write_json(receipt, invalid)
        self.assertEqual(self.cli('refresh-ci', '--receipt', str(receipt)).returncode, 3)
        self.assertEqual(self.profile_bytes(), before)
        self.assertEqual(self.cli('check').returncode, 0)

    def test_layout_refresh_rejects_stale_baseline_without_writing(self):
        self.enable_layout()
        before = self.profile_bytes()
        result = self.cli('refresh-layout', '--receipt', str(self.layout_receipt))
        self.assertEqual(result.returncode, 3)
        self.assertIn('baseline 已前進', result.stderr)
        self.assertEqual(self.profile_bytes(), before)

    def test_refresh_updates_purpose_handoff_and_reseals_layout(self):
        self.enable_layout()
        before = self.profile_bytes()
        handoff = self.base / 'handoff.md'
        handoff.write_text('隔離 fixture 交接')
        self.native['handoff'] = str(handoff)
        for vm in self.native['vms']:
            vm['purpose'] = '更新後的 fixture 用途'
        receipt = self.base / 'updated-native.json'
        self.write_json(receipt, self.native)
        result = self.cli('refresh', '--receipt', str(receipt))
        self.assertEqual(result.returncode, 0, result.stderr)
        state = json.loads((self.root / 'state.json').read_text())
        self.assertEqual(state['revision'], 4)
        self.assertEqual(state['handoff'], str(handoff))
        self.assertTrue(all(vm['purpose'] == '更新後的 fixture 用途' for vm in state['vms']))
        self.assertNotEqual((self.root / 'HISTORY.md').read_bytes(), before['HISTORY.md'])
        self.assertEqual((self.root / 'CI_ACCEPTANCE.md').read_bytes(), before['CI_ACCEPTANCE.md'])
        self.assertEqual(self.cli('check').returncode, 0)
        state['vms'][0]['purpose'] = '無來源的用途'
        self.write_json(self.root / 'state.json', state)
        result = self.cli('check')
        self.assertEqual(result.returncode, 3)
        self.assertIn('用途與操作界線不符', result.stderr)

    def test_layout_render_keeps_revision_guard_and_reseals_details(self):
        self.enable_layout()
        state = json.loads((self.root / 'state.json').read_text())
        state['repos'][0]['purpose'] = '更新後的 fixture 路由'
        self.write_json(self.root / 'state.json', state)
        before = self.profile_bytes()
        result = self.cli('render')
        self.assertEqual(result.returncode, 3)
        self.assertIn('必須先增加 revision', result.stderr)
        self.assertEqual(self.profile_bytes(), before)
        state['revision'] += 1
        self.write_json(self.root / 'state.json', state)
        result = self.cli('render')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.cli('check').returncode, 0)
        for name, sha in json.loads((self.root / 'state.json').read_text())['contextLayout']['files'].items():
            self.assertEqual(self.sha(self.root / name), sha)

    def test_compose_delivers_same_version_and_preserves_body(self):
        body = '# 本文哨兵\n引用全 agent 資料誠實鐵律不代表已注入\n$() `literal`\n尾文'
        result = self.compose(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(self.sha(self.root / 'state.json'), result.stdout)
        self.assertIn('| 正式 | prod-vm / fixture-prod | fixture-8；8 vCPU', result.stdout)
        self.assertTrue(result.stdout.endswith(body))
        self.assertEqual(result.stdout.count(BEGIN), 1)
        self.assertIn(f'physical cwd={self.cwd}', result.stdout)

    def test_refresh_replaces_cached_context_and_runtime_identity(self):
        old = self.compose('正文保留').stdout
        self.native['vms'][2].update(vcpu=16, memoryGiB=32, machineType='fixture-16')
        self.native['nativeSnapshotCheckedAt'] = '2026-10-08T07:01:00+00:00'
        next_receipt = self.base / 'next.json'
        self.write_json(next_receipt, self.native)
        refresh = self.cli('refresh', '--receipt', str(next_receipt))
        self.assertEqual(refresh.returncode, 0, refresh.stderr)
        new_cwd = self.base / 'other-workspace'
        new_cwd.mkdir()
        result = self.compose(old, cwd=new_cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count(BEGIN), 1)
        self.assertEqual(result.stdout.count('禁手算 epoch'), 1)
        self.assertIn('revision 2', result.stdout)
        self.assertIn('正式 16 vCPU／32 GiB RAM', result.stdout)
        self.assertNotIn('fixture-8；8 vCPU', result.stdout)
        self.assertNotIn(f'physical cwd={self.cwd}', result.stdout)
        self.assertIn(f'physical cwd={new_cwd}', result.stdout)
        self.assertTrue(result.stdout.endswith('正文保留'))

    def test_incomplete_cached_packet_is_rejected(self):
        result = self.compose(BEGIN+'\n沒有 END，不可吞掉正文')
        self.assertEqual(result.returncode, 3)
        self.assertIn('封包不完整', result.stderr)

    def test_changed_old_preamble_cannot_keep_stale_envelope(self):
        old = self.compose('正文').stdout.replace('禁手算 epoch', '舊版規則', 1)
        result = self.compose(old)
        self.assertEqual(result.returncode, 3)
        self.assertIn('請用原始 brief 重派', result.stderr)

    def test_stale_reading_page_is_rejected(self):
        with (self.root / 'AI_CONTEXT.md').open('a') as stream:
            stream.write('無來源的更新')
        result = self.cli('check')
        self.assertEqual(result.returncode, 3)
        self.assertIn('不是目前 state', result.stderr)

    def test_optimized_python_still_rejects_tampering(self):
        (self.root / 'AI_CONTEXT.md').write_text('竄改頁面')
        self.env['PYTHONOPTIMIZE'] = '1'
        self.assertEqual(self.cli('check').returncode, 3)
        self.assertEqual(self.compose('正文').returncode, 3)

    def test_manual_routing_change_requires_revision_increase(self):
        self.state['repos'][0]['purpose'] = '新的 fixture 路由'
        self.write_json(self.root/'state.json', self.state)
        result = self.cli('render')
        self.assertEqual(result.returncode, 3)
        self.assertIn('必須先增加 revision', result.stderr)
        self.state['revision'] += 1
        self.write_json(self.root/'state.json', self.state)
        self.assertEqual(self.cli('render').returncode, 0)
        self.assertEqual(self.cli('check').returncode, 0)

    def test_invalid_refresh_preserves_both_previous_artifacts(self):
        before = [(self.root / name).read_bytes() for name in ['state.json', 'AI_CONTEXT.md']]
        self.native['vms'][2]['bootDiskGiB'] = 0
        invalid = self.base / 'invalid.json'
        self.write_json(invalid, self.native)
        result = self.cli('refresh', '--receipt', str(invalid))
        self.assertEqual(result.returncode, 3)
        self.assertEqual(before, [(self.root / name).read_bytes() for name in ['state.json', 'AI_CONTEXT.md']])
        self.assertEqual(self.cli('check').returncode, 0)

    def test_evidence_change_is_rejected(self):
        with self.receipt.open('a') as stream:
            stream.write('\n')
        result = self.compose('正文')
        self.assertEqual(result.returncode, 3)
        self.assertIn('驗收來源變更', result.stderr)





if __name__ == '__main__':
    unittest.main(verbosity=2)
