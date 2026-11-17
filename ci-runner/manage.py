#!/usr/bin/python3
"""OPS-21 開發機 runner。預設只列計畫；--apply 只由外層 Assistant 執行。"""
import argparse
import datetime as dt
import grp
import hashlib
import json
import os
from pathlib import Path
import platform
import pwd
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.request

BASE = Path('/mnt/data/gh-runner')
CONTROL = BASE / '_control'
UNITS = Path('/etc/systemd/system')
USER = 'ghrunner'
OWNER = 'qw2811569'
REPOS = ('portfolio-dashboard', 'jcv-ops', 'jcv-self-media', 'jcv-courses', 'jcv-podcast')
VERSION = '2.338.2'
SHA256 = 'baebf204307bac6193480852732f0aba2ae97b6c5597c244f4d5558390147c40'
ARCHIVE = f'actions-runner-linux-x64-{VERSION}.tar.gz'
URL = f'https://github.com/actions/runner/releases/download/v{VERSION}/{ARCHIVE}'
SLICE = 'jcv-code-dev-ci.slice'
PATH = '/opt/gh-runner-tools/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'
MARKER = 'OPS-21-v1'


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def run(argv, **kwargs):
    return subprocess.run(list(map(str, argv)), check=True, text=True,
                          capture_output=True, **kwargs).stdout.strip()


def labels(repo):
    result = ['self-hosted', 'linux', 'x64', 'jcv-code-dev-ci']
    if repo == 'jcv-podcast':
        result += ['jcv-ci-1', 'jcv-podcast']
    if repo == 'jcv-courses':
        result += ['jcv-ci-1', 'p4']
    return result


def name(repo):
    return f'jcv-code-dev-ci-{repo}'


def unit(repo):
    return f'jcv-code-dev-ci@{repo}.service'


def slice_text():
    return '''# OPS-21-v1
[Unit]
Description=Shared development CI budget
[Slice]
CPUAccounting=yes
MemoryAccounting=yes
CPUQuota=400%
MemoryMax=8G
TasksMax=4096
'''


def service_text(repo):
    root = BASE / repo
    return f'''# OPS-21-v1
[Unit]
Description=GitHub runner {OWNER}/{repo} on jcv-code-dev
Wants=network-online.target
After=network-online.target
RequiresMountsFor={BASE}
[Service]
User={USER}
Group={USER}
WorkingDirectory={root}
ExecStart={root}/run.sh
Slice={SLICE}
Nice=10
UMask=0077
Environment="HOME={root}/home" "PATH={PATH}"
Environment="RUNNER_TOOL_CACHE={root}/_work/_tool" "AGENT_TOOLSDIRECTORY={root}/_work/_tool"
Environment="TMPDIR={root}/tmp" "XDG_CACHE_HOME={root}/home/.cache"
Environment="NPM_CONFIG_CACHE={root}/home/.npm" "PIP_CACHE_DIR={root}/home/.cache/pip"
Environment="ACTIONS_RUNNER_DISABLE_UPDATE=1"
Restart=on-failure
RestartSec=10
KillMode=control-group
TimeoutStopSec=120
NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths={root}
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
[Install]
WantedBy=multi-user.target
'''


def metadata(key):
    request = urllib.request.Request(
        'http://metadata.google.internal/computeMetadata/v1/' + key,
        headers={'Metadata-Flavor': 'Google'})
    # 不把 metadata 請求送到任何 proxy。
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5) as response:
        return response.read().decode().strip()


def host_gate():
    need(os.geteuid() == 0, 'apply 需外層 sudo；worker 不執行')
    need(platform.system() == 'Linux' and platform.machine() == 'x86_64', '只支援 Linux x64')
    need(socket.gethostname().split('.')[0] == 'jcv-code-dev', '拒絕非開發機 hostname')
    need(metadata('instance/name') == 'jcv-code-dev', 'metadata instance 不符')
    need(metadata('project/project-id') == 'serious-courage-498515-g0', 'metadata project 不符')
    need(Path('/mnt/data').is_mount() and Path('/mnt/data').stat().st_dev != Path('/').stat().st_dev,
         '/mnt/data 必須是獨立已掛載資料碟')
    need(not BASE.is_symlink(), 'base 不得是 symlink')


def owned():
    need((CONTROL / 'owner').read_text().strip() == MARKER, '缺少 OPS-21 ownership marker')
    for path in (BASE, CONTROL, CONTROL / 'owner'):
        info = path.lstat()
        need(not path.is_symlink() and info.st_uid == 0 and not info.st_mode & 0o022,
             'control 路徑權限漂移')


def account():
    record = pwd.getpwnam(USER)
    need(record.pw_uid != 0 and record.pw_shell == '/usr/sbin/nologin'
         and record.pw_dir == str(BASE), 'ghrunner 不是本票建立的系統帳號')
    need(record.pw_gid == grp.getgrnam(USER).gr_gid, 'ghrunner primary group 不符')
    need(os.getgrouplist(USER, record.pw_gid) == [record.pw_gid], 'ghrunner 不得有補充群組')
    return record


def safe_write(path, content):
    if path.exists() or path.is_symlink():
        need(not path.is_symlink() and path.stat().st_uid == 0
             and not path.stat().st_mode & 0o022 and path.read_text() == content,
             f'拒絕覆寫既有或漂移檔：{path.name}')
    else:
        path.write_text(content)
        path.chmod(0o644)


def prepare():
    if BASE.exists():
        owned()
        account()
    else:
        try:
            pwd.getpwnam(USER)
        except KeyError:
            pass
        else:
            raise RuntimeError('ghrunner 已存在但無 ownership marker；停止，不借用帳號')
        need(shutil.disk_usage('/mnt/data').free >= 15 * 1024**3, '資料碟至少需剩 15 GiB')
        BASE.mkdir(mode=0o755)
        CONTROL.mkdir(mode=0o700)
        (CONTROL / 'owner').write_text(MARKER + '\n')
        run(['useradd', '--system', '--user-group', '--home-dir', BASE,
             '--no-create-home', '--shell', '/usr/sbin/nologin', USER])
        account()
    safe_write(UNITS / SLICE, slice_text())
    run(['systemctl', 'daemon-reload'])
    print('prepare PASS；尚未註冊或啟動 runner')


def user_env(repo):
    root = BASE / repo
    return {'PATH': PATH, 'HOME': str(root / 'home'), 'LANG': 'C.UTF-8',
            'TMPDIR': str(root / 'tmp'), 'XDG_CACHE_HOME': str(root / 'home/.cache')}


def as_user(repo, argv, token=None):
    env = user_env(repo)
    if token is not None:
        env['ACTIONS_RUNNER_INPUT_TOKEN'] = token
    # 不傳 argv token、不繼承外層 GH_TOKEN／gcloud／Codex 環境、不回印 config 輸出。
    result = subprocess.run(['runuser', '-u', USER, '--preserve-environment', '--', *map(str, argv)],
                            cwd=BASE / repo, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    need(result.returncode == 0, 'runner 程序失敗；輸出已抑制，保留實例供檢查，不刪資料')


def read_token():
    need(not sys.stdin.isatty(), 'token 必須由外層 gh api 直接 pipe stdin')
    token = sys.stdin.readline(512).strip()
    need(re.fullmatch(r'[A-Za-z0-9_\-]{10,255}', token) is not None, 'stdin token 格式不符')
    return token


def archive():
    cached = CONTROL / ARCHIVE
    if not cached.exists():
        part = cached.with_suffix('.part')
        try:
            with urllib.request.urlopen(URL, timeout=60) as source, part.open('wb') as target:
                shutil.copyfileobj(source, target)
            with part.open('rb') as stream:
                need(hashlib.file_digest(stream, 'sha256').hexdigest() == SHA256,
                     '官方 runner SHA256 不符；不解壓、不註冊')
            part.rename(cached)
        finally:
            part.unlink(missing_ok=True)
    with cached.open('rb') as stream:
        need(hashlib.file_digest(stream, 'sha256').hexdigest() == SHA256, 'cache SHA256 不符')
    return cached


def install(repo):
    owned()
    record = account()
    root = BASE / repo
    state = CONTROL / (repo + '.json')
    need(not root.exists() and not root.is_symlink() and not state.exists(),
         '實例或狀態已存在；不覆蓋、不 --replace，先完成 remove')
    need(shutil.disk_usage(BASE).free >= 10 * 1024**3, '資料碟剩餘低於 10 GiB；停止安裝')
    cached = archive()
    root.mkdir(mode=0o700)
    # 先記錄 ownership；config 失敗仍可用 remove 清理，不自動抹掉失敗原件。
    state.write_text(json.dumps({'marker': MARKER, 'version': VERSION, 'name': name(repo)}))
    with tarfile.open(cached) as package:
        package.extractall(root, filter='data')
    for directory in ('home', 'tmp', '_work', '_work/_tool'):
        (root / directory).mkdir(parents=True, exist_ok=True)
    for path in [root, *root.rglob('*')]:
        os.chown(path, record.pw_uid, record.pw_gid, follow_symlinks=False)
    token = read_token()
    try:
        as_user(repo, [root / 'config.sh', '--unattended', '--url', f'https://github.com/{OWNER}/{repo}',
                       '--name', name(repo), '--labels', ','.join(labels(repo)),
                       '--work', '_work', '--disableupdate'], token)
    finally:
        del token
    # job 寫得動的 runner 目錄不能提供 root 可執行內容；systemd 固定 User=ghrunner。
    safe_write(UNITS / unit(repo), service_text(repo))
    run(['systemctl', 'daemon-reload'])
    run(['systemctl', 'enable', '--now', unit(repo)])
    print(f'installed {name(repo)} labels={",".join(labels(repo))}')


def stopped(repo):
    result = subprocess.run(['systemctl', 'is-active', unit(repo)], capture_output=True, text=True)
    need(result.stdout.strip() in ('inactive', 'failed', 'unknown', ''), '服務尚未停止')
    cg = run(['systemctl', 'show', unit(repo), '-p', 'ControlGroup', '--value'])
    if cg:
        for file in (Path('/sys/fs/cgroup') / cg.lstrip('/')).rglob('cgroup.procs'):
            need(not file.read_text().strip(), '服務 cgroup 還有程序；保留資料')


def remove(repo):
    owned()
    account()
    root = BASE / repo
    state = CONTROL / (repo + '.json')
    need(state.exists() and json.loads(state.read_text()).get('marker') == MARKER,
         '沒有本票實例 ownership；拒絕移除')
    need(root.is_dir() and not root.is_symlink(), '實例路徑不符')
    service = UNITS / unit(repo)
    if service.exists():
        safe_write(service, service_text(repo))
        run(['systemctl', 'disable', '--now', unit(repo)])
    stopped(repo)
    if (root / '.runner').exists():
        token = read_token()
        try:
            as_user(repo, [root / 'config.sh', 'remove', '--unattended'], token)
        finally:
            del token
        need(not (root / '.runner').exists(), 'config remove 尚未清除註冊；不刪資料')
    # 遠端 GitHub 消失由外層 gh readback 核對；destroy 另有明示確認。
    service.unlink(missing_ok=True)
    run(['systemctl', 'daemon-reload'])
    shutil.rmtree(root)
    state.unlink()
    print(f'removed {name(repo)}；外層仍需核對 GitHub runner 已消失')


def destroy(confirmed):
    owned()
    account()
    need(confirmed, '先由外層核對五庫 GitHub runner 均消失，再加 --github-empty-confirmed')
    need(not list(CONTROL.glob('*.json')), '尚有實例未 remove')
    need(set(p.name for p in BASE.iterdir()) == {'_control'}, 'base 有未知資料；不刪除')
    for repo in REPOS:
        need(not (UNITS / unit(repo)).exists(), '仍有實例服務檔')
        stopped(repo)
    safe_write(UNITS / SLICE, slice_text())
    run(['systemctl', 'stop', SLICE])
    (UNITS / SLICE).unlink()
    run(['systemctl', 'daemon-reload'])
    run(['userdel', USER])
    shutil.rmtree(BASE)
    print('destroy PASS；帳號、服務與資料目錄已移除')


def inspect():
    owned()
    record = account()
    probe = '''import json,os
p='/home/chenkuichen'
assert not os.access(p,os.R_OK|os.X_OK)
try:
 os.listdir(p)
except PermissionError:
 print('home_read=DENIED')
else:
 raise SystemExit('FAIL: home readable')
for p in ['/home/chenkuichen/.config/gh','/home/chenkuichen/.config/gcloud','/home/chenkuichen/.codex','/home/chenkuichen/app/test/.env']:
 assert not os.access(p,os.R_OK), 'private path readable'
print('credential_paths_read=DENIED')
'''
    output = run(['setpriv', f'--reuid={record.pw_uid}', f'--regid={record.pw_gid}',
                  '--clear-groups', '/usr/bin/python3', '-I', '-c', probe],
                 env={'PATH': PATH, 'HOME': str(BASE)})
    sudo_probe = subprocess.run(['runuser', '-u', USER, '--', 'sudo', '-n', '-l'],
                                capture_output=True, text=True)
    need(sudo_probe.returncode != 0, 'ghrunner 能取得 sudo 清單；停止啟用並檢查 sudoers')
    print(output)
    print('sudo_noninteractive=DENIED groups=' + ','.join(map(str, os.getgrouplist(USER, record.pw_gid))))
    print(run(['systemctl', 'show', SLICE, '-p', 'CPUQuotaPerSecUSec', '-p', 'MemoryMax',
               '-p', 'CPUUsageNSec', '-p', 'MemoryCurrent', '-p', 'TasksCurrent']))
    for repo in REPOS:
        if (CONTROL / (repo + '.json')).exists():
            print(name(repo) + ' ' + run(['systemctl', 'show', unit(repo), '-p', 'ActiveState',
                                         '-p', 'User', '-p', 'Nice', '-p', 'Slice', '-p', 'ControlGroup']))


def tools():
    record = account()
    probe = '''import json,shutil,subprocess
names=['git','node','npm','python3','python3.12','python3.13','ffmpeg','curl','tar']
for name in names:
 p=shutil.which(name)
 if not p:
  print(name+' MISSING'); continue
 r=subprocess.run([p,'-version' if name=='ffmpeg' else '--version'],capture_output=True,text=True)
 print(name+' '+p+' '+(r.stdout or r.stderr).splitlines()[0])
'''
    print(run(['setpriv', f'--reuid={record.pw_uid}', f'--regid={record.pw_gid}', '--clear-groups',
               '/usr/bin/python3', '-I', '-c', probe], env={'PATH': PATH, 'HOME': str(BASE)}))


def sample(seconds):
    # 每個樣本都是即時讀取；外層將 stdout 留存，與 job 起訖時間比對。
    for tick in range(seconds // 5 + 1):
        usage = run(['systemctl', 'show', SLICE, '-p', 'CPUUsageNSec', '-p', 'MemoryCurrent',
                     '-p', 'CPUQuotaPerSecUSec', '-p', 'MemoryMax', '-p', 'ControlGroup'])
        cg = run(['systemctl', 'show', SLICE, '-p', 'ControlGroup', '--value'])
        cpu_stat = Path('/sys/fs/cgroup') / cg.lstrip('/') / 'cpu.stat' if cg else None
        print(json.dumps({'at': dt.datetime.now(dt.timezone.utc).isoformat(),
                          'load': os.getloadavg(), 'slice': usage,
                          'cpuStat': cpu_stat.read_text() if cpu_stat and cpu_stat.exists() else None,
                          'dataFreeBytes': shutil.disk_usage('/mnt/data').free}), flush=True)
        if tick < seconds // 5:
            time.sleep(5)


def plan(action, repo):
    print(json.dumps({'mode': 'dry-run; no writes, no token read', 'action': action, 'repo': repo,
                      'host': 'jcv-code-dev', 'base': str(BASE), 'version': VERSION, 'sha256': SHA256,
                      'slice': {'CPUQuota': '400%', 'MemoryMax': '8G', 'Nice': 10},
                      'instances': [{'repo': r, 'name': name(r), 'labels': labels(r)}
                                    for r in ([repo] if repo else REPOS)]}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'install', 'remove', 'destroy', 'inspect', 'tools', 'sample'])
    parser.add_argument('repo', choices=REPOS, nargs='?')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--github-empty-confirmed', action='store_true')
    parser.add_argument('--seconds', type=int, default=300)
    args = parser.parse_args()
    need((args.action in ('install', 'remove')) == (args.repo is not None), '只有 install/remove 需要 repo')
    need(5 <= args.seconds <= 3600, 'sample 秒數需為 5..3600')
    if args.action == 'sample':
        sample(args.seconds)
    elif not args.apply:
        plan(args.action, args.repo)
    else:
        host_gate()
        if args.action == 'destroy':
            destroy(args.github_empty_confirmed)
        elif args.repo:
            {'install': install, 'remove': remove}[args.action](args.repo)
        else:
            {'prepare': prepare, 'inspect': inspect, 'tools': tools}[args.action]()


if __name__ == '__main__':
    try:
        main()
    except RuntimeError as error:
        print('FAIL: ' + str(error), file=sys.stderr)
        sys.exit(1)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, tarfile.TarError):
        # 不印外部 subprocess exception／stdout／stderr，以免註冊輸出帶入 token。
        print('FAIL: 操作中止；不輸出程序或憑證內容。請核對 preflight、狀態與 README。', file=sys.stderr)
        sys.exit(1)
