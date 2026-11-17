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
CONFIG_ENTRY = '''import os,re,sys
token=sys.stdin.readline(512).strip()
if not re.fullmatch(r'[A-Za-z0-9_\\-]{10,255}', token):
 sys.exit(2)
env={key:os.environ[key] for key in ('PATH','HOME','LANG','TMPDIR','XDG_CACHE_HOME')}
env['ACTIONS_RUNNER_INPUT_TOKEN']=token
os.execve('./config.sh',['./config.sh',*sys.argv[1:]],env)
'''


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def read_json(path):
    # Runner 的 .runner 可能帶 UTF-8 BOM；解碼時接受它，保存的原始 bytes 不改。
    value = path.read_text(encoding='utf-8-sig')
    result = json.loads(value)
    need(isinstance(result, dict), 'JSON 設定必須是 object；保留資料，不補完成旗標')
    return result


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


def runtime():
    """root 保護的官方原件；config 不能使用 CI job 留下的程式。"""
    target = BASE / ('_runtime-' + VERSION)
    anchor = target / '.ops21-runtime'
    if not target.exists():
        staging = CONTROL / 'runtime-stage'
        need(not staging.exists(), '可信 runtime stage 已存在；保留失敗原件，不覆蓋')
        staging.mkdir(mode=0o755)
        with tarfile.open(archive()) as package:
            package.extractall(staging, filter='data')
        for path in [staging, *staging.rglob('*')]:
            os.chown(path, 0, 0, follow_symlinks=False)
            if not path.is_symlink():
                path.chmod(path.stat().st_mode & 0o755)
        safe_write(staging / '.ops21-runtime', VERSION + '\n' + SHA256 + '\n')
        staging.rename(target)
    need(not target.is_symlink() and anchor.read_text() == VERSION + '\n' + SHA256 + '\n',
         '可信 runtime 不完整；停止，不從 job 目錄補檔')
    for path in [target, *target.rglob('*')]:
        info = path.lstat()
        need(info.st_uid == 0 and (path.is_symlink() or not info.st_mode & 0o022),
             '可信 runtime 權限漂移')
        need(path.resolve().is_relative_to(target), '可信 runtime symlink 跳脫')
    safe_write(BASE / '_config-entry.py', CONFIG_ENTRY)
    return target


def empty_cgroup(path):
    if path.exists():
        need((path / 'cgroup.procs').is_file(), '無法讀取 cgroup 程序名單')
        for file in [path / 'cgroup.procs', *path.glob('**/cgroup.procs')]:
            need(not file.read_text().strip(), 'cgroup 還有程序；保留資料')


def as_config(repo, root, argv, token):
    trusted = runtime()
    config_unit = f'jcv-code-dev-ci-config-{repo}.service'
    run(['systemctl', 'start', SLICE])
    cg = run(['systemctl', 'show', SLICE, '-p', 'ControlGroup', '--value'])
    need(cg.startswith('/') and '..' not in Path(cg).parts, 'slice cgroup 路徑不符')
    properties = [f'User={USER}', f'Group={USER}', f'WorkingDirectory={root}', f'Slice={SLICE}',
                  'Nice=10', 'UMask=0077', 'KillMode=control-group', 'TimeoutStopSec=30',
                  'RuntimeMaxSec=300', 'NoNewPrivileges=yes', 'CapabilityBoundingSet=',
                  'ProtectHome=yes', 'ProtectSystem=strict', f'ReadWritePaths={root}',
                  'PrivateTmp=yes', 'PrivateDevices=yes', 'ProtectKernelTunables=yes',
                  'ProtectKernelModules=yes', 'ProtectControlGroups=yes', 'RestrictSUIDSGID=yes']
    # 對每個官方程式的頂層 entry 做唯讀 bind mount，連 rename/unlink 換掉程式也不行。
    properties.append('BindReadOnlyPaths=' + ' '.join(
        f'{path}:{root / path.name}' for path in sorted(trusted.iterdir())
        if path.name not in {'.ops21-runtime', '_diag', '_work'}))
    args = ['systemd-run', '--quiet', '--wait', '--pipe', '--collect', '--service-type=exec',
            '--unit=' + config_unit]
    for prop in properties:
        args += ['--property=' + prop]
    env = user_env(repo)
    env.update(HOME=str(root / 'home'), TMPDIR=str(root / 'tmp'), XDG_CACHE_HOME=str(root / 'home/.cache'))
    args += ['--setenv=' + key + '=' + value for key, value in env.items()]
    args += ['/usr/bin/python3', '-I', str(BASE / '_config-entry.py'), *map(str, argv)]
    # token 只經 stdin fd 進入 unit，不放 argv、systemd Environment property 或磁碟。
    result = subprocess.run(args, input=token + '\n', text=True,
                            env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    empty_cgroup(Path('/sys/fs/cgroup') / cg.lstrip('/') / config_unit)
    need(result.returncode == 0, '可信 config unit 失敗；保留實例與管理狀態，不刪資料')
    print('config_cgroup_clean=PASS')


def save_registration(repo):
    source = BASE / repo
    target = CONTROL / 'registered' / repo
    target.mkdir(parents=True, mode=0o700)
    for filename in ('.runner', '.credentials', '.credentials_rsaparams'):
        path = source / filename
        if filename == '.credentials_rsaparams' and not path.exists():
            continue
        need(path.is_file() and not path.is_symlink() and path.stat().st_size < 1024**2,
             '註冊設定缺失或不是 regular file；保留實例，不啟動')
        copy = target / filename
        copy.write_bytes(path.read_bytes())
        copy.chmod(0o600)
    registration = read_json(target / '.runner')
    need(registration.get('agentName') == name(repo) and type(registration.get('agentId')) is int
         and registration['agentId'] > 0, '註冊 runner 身份不符')
    safe_write(target / 'complete', MARKER + '\n')
    state = CONTROL / (repo + '.json')
    state.write_text(json.dumps({'marker': MARKER, 'version': VERSION, 'name': name(repo),
                                 'runnerId': registration['agentId']}))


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
    root.chmod(0o700)
    token = read_token()
    try:
        as_config(repo, root, ['--unattended', '--url', f'https://github.com/{OWNER}/{repo}',
                       '--name', name(repo), '--labels', ','.join(labels(repo)),
                       '--work', '_work', '--disableupdate'], token)
    finally:
        del token
    save_registration(repo)
    # job 寫得動的 runner 目錄不能提供 root 可執行內容；systemd 固定 User=ghrunner。
    safe_write(UNITS / unit(repo), service_text(repo))
    run(['systemctl', 'daemon-reload'])
    run(['systemctl', 'enable', '--now', unit(repo)])
    print(f'installed {name(repo)} labels={",".join(labels(repo))}')


def stopped(repo):
    result = subprocess.run(['systemctl', 'show', unit(repo), '-p', 'LoadState', '-p', 'ActiveState',
                             '-p', 'ControlGroup'], capture_output=True, text=True)
    props = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    need(props.get('LoadState') in ('loaded', 'not-found'), '無法確認服務載入狀態')
    need(result.returncode == 0 or props['LoadState'] == 'not-found', '服務狀態查詢失敗')
    need(props.get('ActiveState') in ('inactive', 'failed'), '服務尚未停止')
    cg = props.get('ControlGroup')
    if cg:
        empty_cgroup(Path('/sys/fs/cgroup') / cg.lstrip('/'))
    else:
        empty_cgroup(Path('/sys/fs/cgroup/jcv.slice/jcv-code.slice/jcv-code-dev.slice') / SLICE / unit(repo))


def remove(repo):
    owned()
    account()
    root = BASE / repo
    state = CONTROL / (repo + '.json')
    need(state.exists() and read_json(state).get('marker') == MARKER,
         '沒有本票實例 ownership；拒絕移除')
    need(root.is_dir() and not root.is_symlink(), '實例路徑不符')
    service = UNITS / unit(repo)
    if service.exists():
        safe_write(service, service_text(repo))
        run(['systemctl', 'disable', '--now', unit(repo)])
    stopped(repo)
    backup = CONTROL / 'registered' / repo
    if (backup / 'complete').is_file():
        removal = BASE / '_removal' / repo
        need(not removal.exists() and not removal.is_symlink(), '前次可信卸載暫存仍在；保留原件，交外層核對')
        removal.mkdir(parents=True, mode=0o700)
        record = account()
        for directory in (removal, removal / 'home', removal / 'tmp'):
            directory.mkdir(exist_ok=True)
            os.chown(directory, record.pw_uid, record.pw_gid)
        for filename in ('.runner', '.credentials', '.credentials_rsaparams'):
            if (backup / filename).exists():
                destination = removal / filename
                destination.write_bytes((backup / filename).read_bytes())
                destination.chmod(0o600)
                os.chown(destination, record.pw_uid, record.pw_gid)
        token = read_token()
        try:
            as_config(repo, removal, ['remove', '--unattended'], token)
        finally:
            del token
        need(not (removal / '.runner').exists(), '可信 config remove 尚未清除設定；不刪原件')
        shutil.rmtree(removal)
    else:
        raise RuntimeError('缺少完整初次註冊備份；未執行 unregister，不刪原件。外層先核對遠端 runner ID／名稱')
    print(f'unregister attempted {name(repo)}；原件保留，外層確認 runner ID 與名稱均從 GitHub 消失後才 purge')


def purge(repo, confirmed):
    owned()
    account()
    need(confirmed, '外層先查 GitHub runner ID 與名稱均消失，再加 --github-empty-confirmed；不刪原件')
    state = CONTROL / (repo + '.json')
    need(state.exists() and read_json(state).get('marker') == MARKER, '無本票實例狀態')
    root = BASE / repo
    need(root.is_dir() and not root.is_symlink(), '實例路徑不符')
    stopped(repo)
    removal = BASE / '_removal' / repo
    if removal.exists():
        need(not removal.is_symlink(), '卸載暫存路徑漂移')
        need(not any(removal.iterdir()), '失敗卸載暫存仍有原件；先外層檢查，不自動刪')
    service = UNITS / unit(repo)
    if service.exists():
        safe_write(service, service_text(repo))
    service.unlink(missing_ok=True)
    run(['systemctl', 'daemon-reload'])
    shutil.rmtree(root)
    backup = CONTROL / 'registered' / repo
    if backup.exists():
        shutil.rmtree(backup)
    if removal.exists():
        removal.rmdir()
    state.unlink()
    print(f'purged {name(repo)} after outer GitHub absence confirmation')


def destroy(confirmed):
    owned()
    account()
    need(confirmed, '先由外層核對五庫 GitHub runner 均消失，再加 --github-empty-confirmed')
    need(not list(CONTROL.glob('*.json')), '尚有實例未 remove')
    allowed = {'_control', '_runtime-' + VERSION, '_config-entry.py', '_removal'}
    need(set(p.name for p in BASE.iterdir()) <= allowed, 'base 有未知資料；不刪除')
    need(not (BASE / '_removal').exists() or not any((BASE / '_removal').iterdir()), '仍有卸載暫存；不刪除')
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
            state = read_json(CONTROL / (repo + '.json'))
            print('runner_identity=' + json.dumps({key: state.get(key) for key in ('name', 'runnerId', 'version')}))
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
    parser.add_argument('action', choices=['prepare', 'install', 'remove', 'purge', 'destroy', 'inspect', 'tools', 'sample'])
    parser.add_argument('repo', choices=REPOS, nargs='?')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--github-empty-confirmed', action='store_true')
    parser.add_argument('--seconds', type=int, default=300)
    args = parser.parse_args()
    need((args.action in ('install', 'remove', 'purge')) == (args.repo is not None), '只有 install/remove/purge 需要 repo')
    need(5 <= args.seconds <= 3600, 'sample 秒數需為 5..3600')
    if args.action == 'sample':
        sample(args.seconds)
    elif not args.apply:
        plan(args.action, args.repo)
    else:
        host_gate()
        if args.action == 'destroy':
            destroy(args.github_empty_confirmed)
        elif args.action == 'purge':
            purge(args.repo, args.github_empty_confirmed)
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
