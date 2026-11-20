#!/usr/bin/env python3
"""OPS-31 基準的分群選檔候選。只讀既有收據與檔案 metadata，不開來源。"""
import argparse
from collections import Counter
from datetime import datetime
import json
import os
from pathlib import Path
import re

from transfer import json_object, pin_matches, read_bytes, sha

INVENTORY_PIN = '68d84027d9a0c9d8ddd48a052f074dc527999cdf6dbcec996d7bbe47b1cd24b8'
SUMS_PIN = '3415bc45bc8cd88ae6a48ee102363ae4ab3b61e554b536e23eed8d47a0acda1d'
ROLLBACK_PIN = '34c5ddaf74e9b6abbdfb189fd81838550390fb4e751e9b86803ceae51e22decf'
ROLLBACK = 'app/.tmp/APP-skills/apply/backup-20261116T195057Z'

# A/B 提候選，C 需驗重建，D 需主責確認；W/X 只交主責，S 永遠只留 metadata。
RULES = {
    'app-probe-cache': ('D', 'APP', 'APP-G 測試 profile 內已核同版的 CE cache',
                        'APP-G/run_outer_behavior_phase.py 的 verify_home 與 Codex gate 對 APP-27 restricted-1/2 做逐檔 SHA 比對'),
    'app-probe-marketplace': ('W', 'APP', 'APP-G marketplace 副本缺全群同版證據',
                              '隔離 runbook 能證明用途；只有 CE cache 有同版比對，APP 須補 marketplace commit／清單'),
    'app-probe-remote': ('W', 'APP', 'APP-G Codex 探測留下的插件來源及本機 cache',
                         'APP-G 原生行為測試夾有遠端 feature 探測；主責核原始版本、授權與需要留的材料'),
    'app-probe-git': ('W', 'APP', 'APP-G 測試 home 內的 Git 物件、ref 與 metadata',
                      'OPS-31 路徑只辨出 Git 結構，無法判定 Git 物件已由遠端同版保存'),
    'app-probe-original': ('W', 'APP', 'APP-G 測試原始設定與可能含登入或執行訊息的資料',
                           '依 APP-G runbook 核受審輸出與短收據，再選可讀匯出；原始 profile 不送'),
    'rollback-primary': ('B', 'APP', '技能回退原件，有 APP-37 逐檔 SHA；限原始程式與依賴候選',
                         'APP-skills/apply/REPORT.md；manifest SHA 固定，gstack 可另外用 bun.lock 驗依賴，但精確回退依原 SHA'),
    'rollback-mirror': ('C', 'APP', '回退的另一份技能路徑，同 SHA 已有首選保全路徑',
                        'APP-37 manifest 兩路徑同 SHA、OPS-31 大小相同；從首選 B 檔重建路徑後逐檔核 SHA'),
    'rollback-review': ('W', 'APP', '技能備份內的舊 runtime 或設定，需選擇可讀且可保的欄位',
                        'APP-skills/apply/REPORT.md 明列整份回退備份不可公開；按 manifest 選原件'),
    'browser-cache': ('D', 'APP', '舊瀏覽器的磁碟或編譯快取，可於舊工作階段結束後略過',
                      'APP-43 U4 排除 browser profile；只辨 Cache、Code Cache、GPUCache 等確切路徑'),
    'browser-p1': ('W', 'P1', 'P1 舊瀏覽器工作階段，確認哪些 proof 已由 Herdr 匯出',
                   'Herdr 瀏覽器 task 路徑 test-*；APP-43 U4 排除原始 profile'),
    'browser-p3': ('W', 'P3', 'P3 舊瀏覽器工作階段，確認哪些 proof 已由 Herdr 匯出',
                   'Herdr 瀏覽器 task 路徑 app-jcv-podcast-*；APP-43 U4 排除原始 profile'),
    'browser-p4': ('W', 'P4', 'P4 舊瀏覽器工作階段，確認哪些 proof 已由 Herdr 匯出',
                   'Herdr 瀏覽器 task 路徑 app-jcv-courses-*；APP-43 U4 排除原始 profile'),
    'herdr-export': ('W', 'APP', '共用 Herdr 對話、問答及舊程序狀態，待主責匯出必要決定與 proof',
                     'APP-43 U4 只保可讀匯出和來源版本；不開舊程序或瀏覽器 profile'),
    'artifact-owner': ('W', 'APP＋P1／P3／P4', '舊 proof 附件先核 recipe 版本、專案及去敏',
                       'OPS-31 artifact 索引缺歸屬或已標可能敏感；先對回原任務再選'),
    'rs-helper-cache': ('W', 'RS', '研究隔離 helper 的 plugin cache 與內建 skills',
                        'RS-13 私密重建說明保留 helper 證據；欠逐群的同版插件和 CLI 來源鎖定'),
    'rs-original': ('W', 'RS', '研究負件、臨時 Git 與執行原始資料，待核必要私密原件',
                    'harness-r1/README.md 與 plan-frozen.md；Git 已有結論，不能取代原始軌跡或未公開 Git'),
    'rs-provider': ('W', 'RS', '供應商原始請求帳或本機設定，可能夾帶憑證',
                    'OPS-31 供應商資料規則；由 RS 提去敏匯出，原檔維持僅 metadata'),
    'autosync-transport': ('B', 'OPS', '共用環境同步的傳輸驗收收據候選',
                           'autosync/sync.py 寫入 transport.json，autosync/shared-context-autosync-report.md 讀取；主責須逐批去敏才勾選'),
    'autosync-raw': ('W', 'OPS', '共用環境同步的原始 task 或 operator log',
                     'autosync/sync.py 生產 task、operator 留原始記錄；挑負件與必要稽核的去敏匯出'),
    'p4-imap': ('X', 'P4', 'P4 IMAP 的出件候選、舊課程與相關依賴',
                'OPS-25／28、APP-43 U4 的 jcv-imap-candidates-*；P4 與 OPS 共同核原件與既有出件 SHA'),
    'launcher-review': ('W', 'APP', '角色 launcher 舊輸入、before 狀態及可攜設定',
                        'APP-39／41 launcher 設定依原版 profile 及收據回建；先核權限與去敏'),
    'app-mixed': ('W', 'APP', '舊實驗、封包及混合歷史，缺同版取回或保留授權',
                  'APP-43 U4 與 OPS-31 原分群；主責按下列子目錄核來源與去敏'),
}


def eligible_skill(path):
    parts = path.split('/')
    if len(parts) < 3 or not (
        parts[0] in {'.agents', '.claude', '.codex'} and parts[1] == 'skills'
        or parts[:3] == ['.codex', 'plugins', 'cache']
    ):
        return False
    return not any(
        part in {'.git', '.venv', '.env', '.npmrc', '.netrc', '.ssh', '.aws',
                 '.config', '.tmp', 'sessions', 'cookies'}
        or re.search(r'credential|secret|auth|token|password|login', part, re.IGNORECASE)
        for part in parts[2:]
    )


def classify(row, home, all_rows, rollback, rollback_at):
    path = row['path']
    relative = path.removeprefix(home + '/')
    group = row['group']
    if group == 'app-tmp':
        if relative.startswith('app/.tmp/APP-G/revision-2/'):
            case_path = relative.removeprefix('app/.tmp/APP-G/revision-2/')
            if '/.git/' in case_path or case_path.startswith('.git/'):
                return 'app-probe-git', {}
            if re.match(r'behavior-round-1/profiles/(?:codex|claude)-(?:before|after)-[^/]+/'
                        r'plugins/cache/jcv-app27-restricted/compound-engineering/3\.38\.1-jcv\.[12]/', case_path):
                return 'app-probe-cache', {}
            if '/plugins/marketplaces/' in case_path:
                return 'app-probe-marketplace', {}
            if '/.tmp/plugins/' in case_path or '/plugins/cache/' in case_path:
                return 'app-probe-remote', {}
            return 'app-probe-original', {}
        prefix = f'{ROLLBACK}/files{home}/'
        if relative.startswith(prefix):
            skill = relative.removeprefix(prefix)
            original = f'{home}/{skill}'
            pin = rollback.get(original)
            if eligible_skill(skill) and pin and datetime.fromisoformat(row['mtime']) <= rollback_at:
                mirror = skill.replace('.claude/skills/', '.agents/skills/', 1)
                counterpart = all_rows.get(f'{home}/{prefix}{mirror}')
                if (skill.startswith('.claude/skills/') and counterpart and counterpart['category'] == 'W'
                        and counterpart['unique_file'] and row['bytes'] == counterpart['bytes']
                        and rollback.get(f'{home}/{mirror}') == pin
                        and datetime.fromisoformat(counterpart['mtime']) <= rollback_at):
                    return 'rollback-mirror', {'expectedSha256': pin, 'restoreFrom': counterpart['path']}
                return 'rollback-primary', {'expectedSha256': pin}
            return 'rollback-review', {}
        return 'app-mixed', {'subgroup': relative.split('/')[2]}
    if group == 'app-herdr-state':
        browser = relative.removeprefix('.local/state/shepherdr/browser/')
        if browser != relative:
            task, _, inner = browser.partition('/')
            if inner.startswith(('Default/Cache/', 'Default/Code Cache/', 'Default/GPUCache/',
                                 'GPUPersistentCache/', 'ShaderCache/', 'GrShaderCache/')):
                return 'browser-cache', {}
            for prefix, owner in (('test-', 'p1'), ('app-test-', 'p1'),
                                  ('app-jcv-podcast-', 'p3'), ('app-jcv-courses-', 'p4')):
                if re.fullmatch(prefix + r'[0-9]+', task):
                    return f'browser-{owner}', {'subgroup': task}
        return 'herdr-export', {}
    if group == 'app-herdr-artifacts':
        return 'artifact-owner', {}
    if group == 'ops-context-autosync':
        return ('autosync-transport' if re.fullmatch(
            r'\.config/jcv-development/autosync/attempts/[a-f0-9]{32}/transport\.json', relative
        ) else 'autosync-raw'), {}
    if group == 'rs-app-tmp':
        if re.match(r'app/\.tmp/harness-r1-private/rs13-20261113-rebuild/helper-homes/[^/]+/'
                    r'(?:plugins/cache|skills/\.system)/', relative):
            return 'rs-helper-cache', {}
        return 'rs-original', {}
    if group in {'rs-provider-state', 'rs-licensed-raw'}:
        return 'rs-provider', {}
    if group == 'ops-candidates':
        return 'p4-imap', {}
    if group in {'app-launcher-extra', 'app-launcher'}:
        return 'launcher-review', {}
    raise ValueError(f'未知待核群組 {group}')


def make_catalog(inventory, rollback_manifest, home):
    all_rows = {row['path']: row for row in inventory['entries']}
    if len(all_rows) != len(inventory['entries']):
        raise ValueError('OPS-31 清冊路徑重複')
    rollback = {r['path']: r['sha256'] for r in rollback_manifest['entries']
                if r.get('exists') is True and r.get('symlink') is None and pin_matches(r.get('sha256'))}
    rollback_at = datetime.fromisoformat(rollback_manifest['at_utc'])
    selections, sensitive = [], []
    links = Counter()
    for row in inventory['entries']:
        if row['category'] not in {'W', 'S'}:
            continue
        if row['kind'] != 'file' or not row['unique_file']:
            links[row['category']] += 1
            continue
        meta = {key: row[key] for key in ('path', 'group', 'kind', 'bytes', 'allocated', 'mode', 'mtime')}
        if row['category'] == 'S':
            sensitive.append(meta)
            continue
        rule, extras = classify(row, home, all_rows, rollback, rollback_at)
        category, owner, _, _ = RULES[rule]
        selections.append({**meta, 'proposed': category, 'owner': owner, 'rule': rule, **extras})
    return selections, sensitive, links


def summarize(rows, sensitive, links):
    counts = Counter(r['proposed'] for r in rows)
    by_rule = {}
    for row in rows:
        rule = row['rule']
        if rule not in by_rule:
            category, owner, reason, evidence = RULES[rule]
            by_rule[rule] = dict(proposed=category, owner=owner, reason=reason, evidence=evidence,
                                 files=0, bytes=0, firstMtime=row['mtime'], lastMtime=row['mtime'])
        data = by_rule[rule]
        data['files'] += 1
        data['bytes'] += row['bytes']
        data['firstMtime'] = min(data['firstMtime'], row['mtime'])
        data['lastMtime'] = max(data['lastMtime'], row['mtime'])
    external = Counter(r['owner'] for r in rows if r['proposed'] == 'W'
                       and r['owner'] in {'P1', 'P3', 'P4', 'APP＋P1／P3／P4'})
    return {
        'counts': dict(counts), 'ownerQuestions': dict(external), 'sensitiveMetadataOnly': len(sensitive),
        'linksExcluded': dict(links), 'groups': by_rule,
        'mixedSubgroups': dict(Counter(r['subgroup'] for r in rows if r['rule'] == 'app-mixed')),
    }


def verified(path, pin):
    raw = read_bytes(path)
    if sha(raw) != pin:
        raise ValueError(f'{path.name} SHA-256 與封版來源不符')
    return raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--home', type=Path, default=Path.home())
    parser.add_argument('--output', type=Path, help='全新持久目錄。省略時只輸出群組統計。')
    args = parser.parse_args()
    try:
        inventory = json_object(verified(args.baseline / 'inventory.json', INVENTORY_PIN))
        verified(args.baseline / 'SHA256SUMS', SUMS_PIN)
        rollback = json_object(verified(args.home / ROLLBACK / 'manifest.json', ROLLBACK_PIN))
        rows, sensitive, links = make_catalog(inventory, rollback, str(args.home))
        if (inventory['schema'], len(rows), len(sensitive)) != ('ops31-retention-v1', 112079, 571):
            raise ValueError('清冊版本或分母不符')
        summary = summarize(rows, sensitive, links)
        summary['inputs'] = {'inventorySha256': INVENTORY_PIN, 'sumsSha256': SUMS_PIN,
                             'rollbackManifestSha256': ROLLBACK_PIN}
        if args.output:
            os.umask(0o077)
            args.output.mkdir(mode=0o700)
            digests = []
            for name, entries in (('selection.jsonl', rows), ('sensitive-metadata.jsonl', sensitive)):
                raw = ''.join(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n'
                              for row in entries).encode()
                with (args.output / name).open('xb') as stream:
                    stream.write(raw)
                digests.append(f'{sha(raw)}  {name}\n')
            raw = (json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode()
            with (args.output / 'summary.json').open('xb') as stream:
                stream.write(raw)
            digests.append(f'{sha(raw)}  summary.json\n')
            with (args.output / 'SHA256SUMS').open('x') as stream:
                stream.writelines(digests)
        print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'清冊停止：{exc}\n')


if __name__ == '__main__':
    main()
