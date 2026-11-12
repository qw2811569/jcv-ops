#!/usr/bin/env python3
"""APP-26 開機入口與唯讀自檢；不操作 VM，也不讀取憑證。"""
import argparse
import datetime
import json
from pathlib import Path
import subprocess
import time
import urllib.request

HOME = Path('/home/chenkuichen')
ROOT = HOME / 'app/.tmp/APP-26'
TASK = str(HOME / '.local/bin/herdr-task')
HC = str(HOME / '.local/bin/hc')
PROFILE = HOME / '.config/jcv-development'
SA = 'jcv-ci-controller@serious-courage-498515-g0.iam.gserviceaccount.com'
REQUIRED_TIMERS = ('jcv-ci-wake.timer', 'jcv-shared-context-autosync.timer',
                   'jcv-dev-cache-clean.timer', 'codex-p3-deploy-preflight-narrow-r2b.timer',
                   'jcv-herdr-recovery.timer')


def run(argv, timeout=45):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)


def checked(argv, timeout=45):
    result = run(argv, timeout)
    if result.returncode:
        raise RuntimeError('command failed: ' + ' '.join(argv[:4]))
    return result.stdout.strip()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def boot_id():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def unit_value(unit, prop):
    return checked(['systemctl', '--user', 'show', unit, '-p', prop, '--value'])


def metadata(name):
    request = urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/' + name,
                                     headers={'Metadata-Flavor': 'Google'})
    # Only identity/profile endpoints, never the token endpoint.
    with urllib.request.urlopen(request, timeout=8) as response:
        return response.read().decode().strip()


def terminals():
    rows = json.loads(checked([HC, 'ls', '--json']))['terminals']
    selected = []
    for row in rows:
        if '/' in row['address']:
            continue
        detail = json.loads(checked([HC, 'get', row['address'], '--json']))
        labels = detail.get('labels') or {}
        if labels.get('herdr.role') == 'coordinator' or labels.get('herdr.task'):
            record = json.loads(labels.get('herdr.resume', 'null'))
            selected.append({key: detail.get(key) for key in ('address', 'name', 'keep', 'state')}
                            | {'role': labels.get('herdr.role'), 'task': labels.get('herdr.task'),
                               'session': (record or {}).get('session'),
                               'foreground': (detail.get('foreground') or {}).get('name'),
                               'agentRunning': (detail.get('foreground') or {}).get('name') in ('claude', 'codex', 'pi'),
                               'resumeLogExists': bool(record and Path(record.get('log', '')).is_file())})
    return selected


def snapshot(root):
    units = json.loads(checked(['systemctl', '--user', 'list-unit-files', '--type=service',
                               '--type=timer', '--state=enabled', '--output=json', '--no-pager']))
    active = json.loads(checked(['systemctl', '--user', 'list-units', '--type=timer',
                                '--state=active', '--output=json', '--no-pager']))
    result = {'at': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'bootId': boot_id(),
              'enabledUnits': [row['unit_file'] for row in units],
              'activeTimers': [row['unit'] for row in active], 'terminals': terminals(),
              'requiredTimers': list(REQUIRED_TIMERS)}
    write_json(root / 'pre-boot-snapshot.json', result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def recover(root):
    # The native core restores kept terminals as shells. Native tick resumes each original session.
    checked([HC, 'server', 'start'])
    scheduler = json.loads(checked([TASK, 'scheduler', '--ensure', '--json'], timeout=90))
    if not scheduler.get('running'):
        raise RuntimeError('Herdr scheduler did not start')
    tick = json.loads(checked([TASK, 'tick', '--folder', str(HOME / 'app'), '--json'], timeout=120))
    result = {'at': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'bootId': boot_id(),
              'scheduler': scheduler, 'revived': tick.get('revived', []),
              'reviveError': tick.get('revive_error'), 'reviveFailed': tick.get('revive_failed', [])}
    write_json(root / 'recovery-last.json', result)
    if result['reviveError'] or result['reviveFailed']:
        raise RuntimeError('Herdr native revive reported failure')
    print(json.dumps(result, ensure_ascii=False))


def evaluate(before, current):
    rows = []
    def add(name, good, detail):
        rows.append({'name': name, 'pass': bool(good), 'detail': str(detail)})
    add('本次重開機', before['bootId'] != current['bootId'], current['bootId'])
    add('CPU', current['cpus'] == 16, f"{current['cpus']}，預期 16")
    add('記憶體', 23 <= current['memoryGiB'] <= 24.5,
        f"{current['memoryGiB']:.2f} GiB，預期約 24 GiB")
    add('VM 身分', current['instanceId'] == '8145180930410995598', current['instanceId'])
    add('機型', current['machineType'].split('/')[-1] == 'e2-custom-16-24576', current['machineType'])
    add('metadata 帳號', current['serviceAccount'] == SA, current['serviceAccount'])
    add('linger', current['linger'] == 'yes', current['linger'])
    for name, state in current['enabledUnits'].items():
        add('開機啟用 ' + name, state == 'enabled', state)
    for name, state in current['activeTimers'].items():
        add('排程啟動 ' + name, state == 'active', state)
    add('shared-context', current['context'].get('status') == 'PASS',
        json.dumps(current['context'], ensure_ascii=False))
    old_assistants = {r['address'] for r in before['terminals'] if r['role'] == 'coordinator'}
    live_assistants = {r['address'] for r in current['terminals']
                       if r['role'] == 'coordinator' and r['state'] == 'live' and r['resumeLogExists'] and r['agentRunning']}
    add('Assistant 保留原 terminal', old_assistants <= live_assistants,
        '缺少：' + ', '.join(sorted(old_assistants - live_assistants)))
    add('Herdr scheduler', current['schedulerRunning'], current['schedulerRunning'])
    return rows


def check(root):
    before = json.loads((root / 'pre-boot-snapshot.json').read_text())
    rows, current = [], {}
    try:
        enabled = sorted(set(before['enabledUnits']) | set(before['requiredTimers']) |
                         {'jcv-post-boot-check.service', 'jcv-herdr-recovery.service'})
        timers = sorted(set(before['activeTimers']) | set(before['requiredTimers']))
        mem = next(line.split()[1] for line in Path('/proc/meminfo').read_text().splitlines()
                   if line.startswith('MemTotal:'))
        context_result = run(['python3', str(PROFILE / 'shared-context.py'), 'check'])
        try:
            context = json.loads(context_result.stdout)
        except ValueError:
            context = {'status': 'FAIL', 'exit': context_result.returncode}
        scheduler = json.loads(checked([HC, 'get', 'herdr-automations', '--json']))
        scheduler_words = (scheduler.get('foreground') or {}).get('argv') or scheduler.get('argv') or []
        old_assistants = {row['address'] for row in before['terminals'] if row['role'] == 'coordinator'}
        live = terminals()
        deadline = time.monotonic() + 60
        while old_assistants - {row['address'] for row in live if row['agentRunning']} and time.monotonic() < deadline:
            time.sleep(3)
            live = terminals()
        current = {'bootId': boot_id(), 'cpus': int(checked(['nproc'])),
                   'memoryGiB': int(mem) / 1024 ** 2,
                   'instanceId': metadata('instance/id'), 'machineType': metadata('instance/machine-type'),
                   'serviceAccount': metadata('instance/service-accounts/default/email'),
                   'linger': checked(['loginctl', 'show-user', 'chenkuichen', '-p', 'Linger', '--value']),
                   'enabledUnits': {name: unit_value(name, 'UnitFileState') for name in enabled},
                   'activeTimers': {name: unit_value(name, 'ActiveState') for name in timers},
                   'context': context, 'terminals': live,
                   'schedulerRunning': scheduler.get('state') == 'live' and 'scheduler' in ' '.join(scheduler_words)}
        rows = evaluate(before, current)
    except Exception as error:
        rows.append({'name': '自檢執行', 'pass': False, 'detail': type(error).__name__ + ': ' + str(error)})
    good = bool(rows) and all(row['pass'] for row in rows)
    at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    report = {'at': at, 'status': 'PASS' if good else 'FAIL', 'checks': rows, 'native': current}
    write_json(root / 'post-boot-report.json', report)
    lines = ['# APP-26 開機自檢', '', f"結果：{report['status']}；時間：{at}", '',
             '| 檢查 | 結果 | 實際值 |', '| --- | --- | --- |']
    for row in rows:
        detail = row['detail'].replace('|', '\\|').replace('\n', ' ')
        lines.append(f"| {row['name']} | {'PASS' if row['pass'] else 'FAIL'} | {detail} |")
    lines += ['', '未證明：用戶端實際重連、所有工作完成、CI 新身分三輪成功、環境說明兩端更新。', '']
    (root / 'post-boot-report.md').write_text('\n'.join(lines))
    print('\n'.join(lines))
    if not good:
        failed = '、'.join(row['name'] for row in rows if not row['pass'])
        run([TASK, 'alert', 'APP-26 開機自檢失敗', '--body', failed + '；詳見 post-boot-report.md'])
    return 0 if good else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('snapshot', 'recover', 'check'))
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args()
    args.root.mkdir(parents=True, exist_ok=True)
    if args.action == 'snapshot':
        snapshot(args.root)
    elif args.action == 'recover':
        recover(args.root)
    else:
        return check(args.root)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
