#!/usr/bin/python3
"""外層暫停接單及恢復 labels；不取消 job、不停止服務。預設不寫 GitHub。"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import manage
from idle import collect
from receipt import api, pages

DEFAULT_LABELS = {'self-hosted', 'linux', 'x64'}


def label_names(runner):
    return {item['name'].lower() for item in runner['labels']}


def validate_state(state):
    manage.need(state.get('marker') == 'OPS-22-drain-v1', '不是本工具的 drain 收據')
    entries = state['runners']
    names = [r['name'] for r in entries]
    manage.need(len(names) == len(set(names)) and 5 <= len(names) <= 6, 'drain 實例名單不完整或重複')
    manage.need({manage.name(i) for i in manage.REPOS} <= set(names), '缺少原有五實例')
    for runner in entries:
        instance = runner['name'].removeprefix('jcv-code-dev-ci-')
        manage.need(instance in manage.INSTANCES and runner['repo'] == manage.repository(instance)
                    and type(runner['id']) is int and runner['id'] > 0
                    and label_names(runner) == set(manage.labels(instance)), 'drain 身份／原 labels 不符')
    return entries


def read_state(path):
    manage.need(path.is_file() and not path.is_symlink(), '缺少原 labels 收據；不猜恢復值')
    state = json.loads(path.read_text())
    validate_state(state)
    return state


def current(saved):
    runner = api(f'repos/{manage.OWNER}/{saved["repo"]}/actions/runners/{saved["id"]}')
    manage.need(runner['id'] == saved['id'] and runner['name'] == saved['name'], 'runner ID／名稱漂移；停止')
    return runner


def set_custom(saved, labels):
    subprocess.run(['gh', 'api', '--method', 'PUT',
                    f'repos/{manage.OWNER}/{saved["repo"]}/actions/runners/{saved["id"]}/labels',
                    '--input', '-'], input=json.dumps({'labels': labels}), text=True,
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def pause(path, apply):
    if path.exists() or path.is_symlink():
        state = read_state(path)
        live = collect()['runners']
        manage.need({(r['repo'], r['id'], r['name']) for r in live} ==
                    {(r['repo'], r['id'], r['name']) for r in state['runners']},
                    '實例名單改變，不能沿用舊 drain 收據')
    else:
        state = {'marker': 'OPS-22-drain-v1', **collect()}
        validate_state(state)
        if apply:
            # 必須先保存原清單才可改第一個 label。重試沿用同一檔，不覆蓋它。
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as stream:
                json.dump(state, stream, indent=2)
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
    for saved in state['runners']:
        runner = current(saved)
        manage.need(label_names(runner) in (label_names(saved), DEFAULT_LABELS),
                    '出現未知自訂 labels；保留原件，不覆蓋')
        if apply:
            # 自訂 labels 清空後，已核對的五庫路由都不再派到此 runner；已接 job 繼續。
            set_custom(saved, [])
            manage.need(label_names(current(saved)) == DEFAULT_LABELS, '暫停接單讀回失敗；不停止服務')
    print(json.dumps({'action': 'paused' if apply else 'would-pause', 'state': str(path),
                      'runners': [r['name'] for r in state['runners']]}))


def workers_present(saved):
    instance = saved['name'].removeprefix('jcv-code-dev-ci-')
    cg = manage.run(['systemctl', 'show', manage.unit(instance), '-p', 'ControlGroup', '--value'])
    if not cg:
        return False
    manage.need(cg.startswith('/') and '..' not in Path(cg).parts, 'cgroup 路徑不符')
    root = Path('/sys/fs/cgroup') / cg.lstrip('/')
    for procs in [root / 'cgroup.procs', *root.glob('**/cgroup.procs')]:
        for pid in procs.read_text().split():
            try:
                if (Path('/proc') / pid / 'comm').read_text().strip() == 'Runner.Worker':
                    return True
            except FileNotFoundError:
                pass  # 程序剛退出；其他讀取錯誤仍中止，不猜成空。
    return False


def wait_idle(path, timeout=7200, quiet_seconds=30):
    state = read_state(path)
    deadline = time.monotonic() + timeout
    quiet_since = None
    while time.monotonic() <= deadline:
        busy = []
        for saved in state['runners']:
            runner = current(saved)
            manage.need(label_names(runner) == DEFAULT_LABELS, '自訂 labels 已恢復或漂移；不能停服務')
            if runner.get('busy') is not False or workers_present(saved):
                busy.append(saved['name'])
        now = time.monotonic()
        if busy:
            quiet_since = None
        elif quiet_since is None:
            quiet_since = now
        if quiet_since is not None and now - quiet_since >= quiet_seconds:
            print('drain PASS；全部無自訂 labels、busy=false、無 Runner.Worker，連續靜止 30 秒；現在才可停服務')
            return
        print(json.dumps({'at': dt.datetime.now(dt.timezone.utc).isoformat(), 'waiting': busy,
                          'quietSeconds': 0 if quiet_since is None else now - quiet_since}), flush=True)
        time.sleep(5)
    raise RuntimeError('drain 等待逾時；不取消 job、不停止服務，保留原 labels 收據')


def restore(path, apply, removed=()):
    entries = read_state(path)['runners']
    by_instance = {r['name'].removeprefix('jcv-code-dev-ci-'): r for r in entries}
    manage.need(set(removed) <= set(by_instance), '移除目標不在原收據；不猜 runner 身份')
    # 排除只能用於遠端已確認消失的舊 ID；同名新實例必須已帶回原 labels。
    for instance in removed:
        saved = by_instance[instance]
        live = pages(f'repos/{manage.OWNER}/{saved["repo"]}/actions/runners', 'runners')
        manage.need(not any(r['id'] == saved['id'] for r in live), '舊 runner ID 仍存在；不能排除還原')
        replacement = [r for r in live if r['name'] == saved['name']]
        manage.need(not replacement or (len(replacement) == 1 and
                    label_names(replacement[0]) == label_names(saved)),
                    '同名新實例未帶回原 labels；先完成新實例驗收')
    for saved in entries:
        instance = saved['name'].removeprefix('jcv-code-dev-ci-')
        if instance in removed:
            print(json.dumps({'confirmedRemovedId': saved['id'], 'instance': instance}))
            continue
        runner = current(saved)
        manage.need(label_names(runner) in (DEFAULT_LABELS, label_names(saved)),
                    '恢復前 labels 漂移；不覆蓋')
        if apply:
            labels = [label['name'] for label in saved['labels']
                      if label['name'].lower() not in DEFAULT_LABELS]
            set_custom(saved, labels)
            manage.need(label_names(current(saved)) == label_names(saved), '恢復 labels 讀回失敗；保留收據')
    print('restore PASS' if apply else 'would restore original labels; no GitHub writes')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('pause', 'wait', 'restore'))
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--timeout', type=int, default=7200)
    parser.add_argument('--removed-instance', choices=manage.INSTANCES, action='append', default=[],
                        help='只供 restore：舊 ID 已解除的實例；先由 API 核實才略過，保留原收據')
    args = parser.parse_args()
    manage.need(30 <= args.timeout <= 14400, 'timeout 需為 30..14400 秒')
    manage.need(not args.removed_instance or args.action == 'restore', '--removed-instance 只能搭配 restore')
    if args.apply or args.action == 'wait':
        # gh 使用外層本人登入，不 sudo；主機／project／資料碟仍沿管理工具的 gate。
        manage.host_gate(require_root=False)
    if args.action == 'wait':
        wait_idle(args.state, args.timeout)
    elif args.action == 'restore':
        restore(args.state, args.apply, args.removed_instance)
    else:
        pause(args.state, args.apply)


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError):
        print('FAIL: drain 中止；不取消 job、不停止服務，保留原 labels 收據；依 README 恢復。', file=sys.stderr)
        sys.exit(1)
