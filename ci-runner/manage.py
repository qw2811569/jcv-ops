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
TMP_BASE = Path('/mnt/data/ght')
TMP_CODES = {'portfolio-dashboard': 'p1', 'portfolio-dashboard-2': 'p2',
             'jcv-ops': 'op', 'jcv-self-media': 'rs', 'jcv-courses': 'p4', 'jcv-podcast': 'p3'}
CONTROL = BASE / '_control'
UNITS = Path('/etc/systemd/system')
USER = 'ghrunner'
OWNER = 'qw2811569'
REPOS = ('portfolio-dashboard', 'jcv-ops', 'jcv-self-media', 'jcv-courses', 'jcv-podcast')
INSTANCES = (*REPOS, 'portfolio-dashboard-2')
VERSION = '2.338.2'
SHA256 = 'baebf204307bac6193480852732f0aba2ae97b6c5597c244f4d5558390147c40'
ARCHIVE = f'actions-runner-linux-x64-{VERSION}.tar.gz'
URL = f'https://github.com/actions/runner/releases/download/v{VERSION}/{ARCHIVE}'
SLICE = 'jcv-code-dev-ci.slice'
ALLOWED_CPUS = '8-11'
VITEST_MAX_WORKERS = 2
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


def repository(instance):
    need(instance in INSTANCES, '未知 runner 實例')
    return 'portfolio-dashboard' if instance == 'portfolio-dashboard-2' else instance


def labels(repo):
    repo = repository(repo)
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


def slice_text(legacy=False, previous=False):
    return '''# OPS-21-v1
[Unit]
Description=Shared development CI budget
[Slice]
CPUAccounting=yes
MemoryAccounting=yes
CPUQuota=400%
CPU_SET
MemoryMax=MEMORY_LIMIT
TasksMax=4096
'''.replace('CPU_SET\n', '' if legacy or previous else f'AllowedCPUs={ALLOWED_CPUS}\n').replace(
        'MEMORY_LIMIT', '8G' if legacy else '12G').replace(
        '# OPS-21-v1', '# OPS-21-v1' if legacy else '# OPS-22-v1' if previous else '# OPS-22-v2')


def job_tmp(repo):
    repository(repo)
    path = TMP_BASE / TMP_CODES[repo]
    need(len(os.fsencode(path)) <= 20, 'TMPDIR 超過 20 bytes')
    return path


def job_tmp_target(repo):
    repository(repo)
    return BASE / repo / '_tmp-ops22'


def service_text(repo, legacy=False, previous=False, workers=None, before_data_tmp=False):
    root = BASE / repo
    historical = legacy or previous or before_data_tmp
    temporary = root / 'tmp' if legacy else Path('/tmp') if historical else job_tmp(repo)
    workers = VITEST_MAX_WORKERS if workers is None else workers
    # 只識別已授權的 2／3-worker 完整版本，調整常數後仍可從已安裝版升級。
    need(workers in (2, 3), 'P1 Vitest workers 只支援 2 或 3；其他值須另行驗證')
    vitest = (f'Environment="VITEST_MAX_WORKERS={workers}"\n'
              if not legacy and not previous and repository(repo) == 'portfolio-dashboard' else '')
    return f'''# OPS-21-v1
[Unit]
Description=GitHub runner {OWNER}/{repository(repo)} on jcv-code-dev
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
Environment="TMPDIR={temporary}" "XDG_CACHE_HOME={root}/home/.cache"
Environment="NPM_CONFIG_CACHE={root}/home/.npm" "PIP_CACHE_DIR={root}/home/.cache/pip"
Environment="ACTIONS_RUNNER_DISABLE_UPDATE=1"
{vitest}Restart=on-failure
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
'''.replace('# OPS-21-v1', '# OPS-21-v1' if legacy else '# OPS-22-v1' if previous
           else '# OPS-22-v2' if before_data_tmp else '# OPS-22-v3')


def metadata(key):
    request = urllib.request.Request(
        'http://metadata.google.internal/computeMetadata/v1/' + key,
        headers={'Metadata-Flavor': 'Google'})
    # 不把 metadata 請求送到任何 proxy。
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5) as response:
        return response.read().decode().strip()


def host_gate(require_root=True):
    if require_root:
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


def root_directory(path, mode, create=False):
    need(not path.is_symlink(), '短 TMPDIR 管理路徑是 symlink；不接管')
    if not path.exists():
        need(create, '短 TMPDIR 管理路徑缺失')
        path.mkdir(mode=mode)
        path.chmod(mode)
    info = path.stat()
    need(path.is_dir() and info.st_uid == 0 and info.st_gid == 0
         and info.st_mode & 0o7777 == mode, '短 TMPDIR 管理路徑權限漂移；不接管')


def managed_job_tmp(repo, create=False, missing_ok=False):
    """短 alias 指向自身可寫 root 內的目錄，避免跨 ReadWritePaths 掛載點。"""
    path = job_tmp(repo)
    target = job_tmp_target(repo)
    catalog = CONTROL / 'short-tmp'
    owner = catalog / 'owner'
    marker = catalog / repo
    need(not catalog.is_symlink(), '短 TMPDIR 控制目錄是 symlink；不接管')
    need(TMP_BASE.parent == BASE.parent and not TMP_BASE.parent.is_symlink(), '短 TMPDIR parent 漂移')
    if not owner.exists():
        need(not TMP_BASE.exists() and not TMP_BASE.is_symlink(), '既有短 TMPDIR namespace 無 ownership；不接管')
        if not create:
            need(not catalog.exists(), '短 TMPDIR 意向不完整；保留原件')
            return None
        root_directory(catalog, 0o700, create=True)
        safe_write(owner, 'OPS-22-short-tmp-alias-v1\n' + str(TMP_BASE) + '\n')
    else:
        root_directory(catalog, 0o700)
        safe_write(owner, 'OPS-22-short-tmp-alias-v1\n' + str(TMP_BASE) + '\n')
    root_directory(TMP_BASE, 0o755, create=create)
    if not marker.exists():
        need(not path.exists() and not path.is_symlink() and not target.exists() and not target.is_symlink(),
             '既有短 TMPDIR 無實例 ownership；不接管')
        if not create:
            return None
        safe_write(marker, str(path) + '\n' + str(target) + '\n')
    else:
        safe_write(marker, str(path) + '\n' + str(target) + '\n')
    linked = path.exists() or path.is_symlink()
    if linked:
        need(path.is_symlink() and path.lstat().st_uid == 0 and path.readlink() == target,
             '短 TMPDIR 必須是 root 擁有且目標完全相符的已知 symlink；不接管')
    else:
        need(create or missing_ok, '已管理的短 TMPDIR alias 缺失；先閒置重套')
    record = account()
    root = BASE / repo
    need(root.is_dir() and not root.is_symlink(), '實例 root 漂移；不建立短 TMPDIR')
    need(not target.is_symlink(), '短 TMPDIR 實體目錄是 symlink；不接管')
    if not target.exists():
        need(create or missing_ok, '已管理的短 TMPDIR 實體目錄缺失；先閒置重套')
        if create:
            target.mkdir(mode=0o700)
            target.chmod(0o700)
            os.chown(target, record.pw_uid, record.pw_gid)
    if not target.exists():
        return path  # 只供已確認遠端消失的 purge 接續中斷；其他呼叫不放行缺失。
    info = target.stat()
    # 意向已保存後，若中斷在 mkdir 與 chown 之間，只接續空的 root 0700 目錄。
    if create and info.st_uid == 0 and info.st_mode & 0o7777 == 0o700 and not any(target.iterdir()):
        os.chown(target, record.pw_uid, record.pw_gid)
        info = target.stat()
    need(target.is_dir() and info.st_uid == record.pw_uid and info.st_gid == record.pw_gid
         and info.st_mode & 0o7777 == 0o700, '短 TMPDIR owner／mode 漂移；不接管')
    need(info.st_dev == BASE.stat().st_dev, '短 TMPDIR 不在 runner 資料碟')
    work = BASE / repo / '_work'
    if work.exists() or work.is_symlink():
        need(work.is_dir() and not work.is_symlink() and work.stat().st_dev == info.st_dev,
             '短 TMPDIR 與 _work 不是同一檔案系統，或 _work 路徑漂移')
    if not linked and create:
        path.symlink_to(target, target_is_directory=True)
    return path


def purge_job_tmp(repo):
    path = managed_job_tmp(repo, missing_ok=True)
    if path is None:
        return
    # 全服務已停止；先拒絕跨裝置內容，再用 fd-safe rmtree，不跟隨 job 的 symlink。
    target = job_tmp_target(repo)
    if target.exists():
        device = target.stat().st_dev
        need(all(p.lstat().st_dev == device for p in [target, *target.rglob('*')]), '短 TMPDIR 內有跨裝置項目；不刪')
    need(shutil.rmtree.avoids_symlink_attacks, '平台沒有 fd-safe rmtree')
    path.unlink(missing_ok=True)
    if target.exists():
        shutil.rmtree(target)
    (CONTROL / 'short-tmp' / repo).unlink()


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
            'TMPDIR': str(job_tmp(repo)), 'XDG_CACHE_HOME': str(root / 'home/.cache')}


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
    managed_job_tmp(repo, create=True)
    temporary = job_tmp_target(repo)
    writable = str(root) if temporary.is_relative_to(root) else f'{root} {temporary}'
    trusted = runtime()
    config_unit = f'jcv-code-dev-ci-config-{repo}.service'
    run(['systemctl', 'start', SLICE])
    cg = run(['systemctl', 'show', SLICE, '-p', 'ControlGroup', '--value'])
    need(cg.startswith('/') and '..' not in Path(cg).parts, 'slice cgroup 路徑不符')
    properties = [f'User={USER}', f'Group={USER}', f'WorkingDirectory={root}', f'Slice={SLICE}',
                  'Nice=10', 'UMask=0077', 'KillMode=control-group', 'TimeoutStopSec=30',
                  'RuntimeMaxSec=300', 'NoNewPrivileges=yes', 'CapabilityBoundingSet=',
                  'ProtectHome=yes', 'ProtectSystem=strict', f'ReadWritePaths={writable}',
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
    env.update(HOME=str(root / 'home'), XDG_CACHE_HOME=str(root / 'home/.cache'))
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
    managed_job_tmp(repo, create=True)
    token = read_token()
    try:
        as_config(repo, root, ['--unattended', '--url', f'https://github.com/{OWNER}/{repository(repo)}',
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
    stopped_service(unit(repo))


def stopped_service(service):
    result = subprocess.run(['systemctl', 'show', service, '-p', 'LoadState', '-p', 'ActiveState',
                             '-p', 'ControlGroup'], capture_output=True, text=True)
    props = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    need(props.get('LoadState') in ('loaded', 'not-found'), '無法確認服務載入狀態')
    need(result.returncode == 0 or props['LoadState'] == 'not-found', '服務狀態查詢失敗')
    need(props.get('ActiveState') in ('inactive', 'failed'), '服務尚未停止')
    cg = props.get('ControlGroup')
    if cg:
        empty_cgroup(Path('/sys/fs/cgroup') / cg.lstrip('/'))
    else:
        empty_cgroup(Path('/sys/fs/cgroup/jcv.slice/jcv-code.slice/jcv-code-dev.slice') / SLICE / service)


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
        # 不以舊 busy 快照直接停 listener；外層必須先 drain 排空並停止服務。
        stopped(repo)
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
    stopped_service(f'jcv-code-dev-ci-config-{repo}.service')
    removal = BASE / '_removal' / repo
    if removal.exists():
        need(not removal.is_symlink(), '卸載暫存路徑漂移')
        need(not any(removal.iterdir()), '失敗卸載暫存仍有原件；先外層檢查，不自動刪')
    service = UNITS / unit(repo)
    if service.exists():
        safe_write(service, service_text(repo))
    # 先確認兩邊皆可安全移除，再動實例原件。
    purge_job_tmp(repo)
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
    need(confirmed, '先由外層核對五庫六實例 GitHub runner 均消失，再加 --github-empty-confirmed')
    need(not list(CONTROL.glob('*.json')), '尚有實例未 remove')
    allowed = {'_control', '_runtime-' + VERSION, '_config-entry.py', '_cleanup-ops22.py',
               '_cleanup-ops22-v3.py', '_removal'}
    need(set(p.name for p in BASE.iterdir()) <= allowed, 'base 有未知資料；不刪除')
    need(not (BASE / '_removal').exists() or not any((BASE / '_removal').iterdir()), '仍有卸載暫存；不刪除')
    for repo in INSTANCES:
        need(not (UNITS / unit(repo)).exists(), '仍有實例服務檔')
        stopped(repo)
        stopped_service(f'jcv-code-dev-ci-config-{repo}.service')
    catalog = CONTROL / 'short-tmp'
    temporary_namespace = catalog.exists() or catalog.is_symlink() or TMP_BASE.exists() or TMP_BASE.is_symlink()
    if temporary_namespace:
        root_directory(catalog, 0o700)
        owner = catalog / 'owner'
        need(owner.is_file() and not owner.is_symlink(), '短 TMPDIR ownership 缺失；不接管')
        safe_write(owner, 'OPS-22-short-tmp-alias-v1\n' + str(TMP_BASE) + '\n')
        need(set(p.name for p in catalog.iterdir()) == {'owner'}, '短 TMPDIR 尚未 purge 或有未知資料')
        if TMP_BASE.exists() or TMP_BASE.is_symlink():
            root_directory(TMP_BASE, 0o755)
            need(not any(TMP_BASE.iterdir()), '短 TMPDIR 有未知資料；不刪除')
    safe_write(UNITS / SLICE, slice_text())
    run(['systemctl', 'stop', SLICE])
    (UNITS / SLICE).unlink()
    run(['systemctl', 'daemon-reload'])
    if temporary_namespace:
        if TMP_BASE.exists():
            TMP_BASE.rmdir()
        (catalog / 'owner').unlink()
        catalog.rmdir()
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
               '-p', 'AllowedCPUs', '-p', 'EffectiveCPUs',
               '-p', 'CPUUsageNSec', '-p', 'MemoryCurrent', '-p', 'TasksCurrent']))
    print(json.dumps({'rootFreeBytes': shutil.disk_usage('/').free,
                      'dataFreeBytes': shutil.disk_usage('/mnt/data').free}))
    for repo in INSTANCES:
        if (CONTROL / (repo + '.json')).exists():
            state = read_json(CONTROL / (repo + '.json'))
            print('runner_identity=' + json.dumps({key: state.get(key) for key in ('name', 'runnerId', 'version')}))
            temporary = managed_job_tmp(repo)
            if temporary is not None:
                info = temporary.stat()
                print('job_tmp=' + json.dumps({'instance': repo, 'path': str(temporary),
                      'target': str(job_tmp_target(repo)),
                      'pathBytes': len(os.fsencode(temporary)), 'uid': info.st_uid, 'gid': info.st_gid,
                      'mode': oct(info.st_mode & 0o7777), 'device': info.st_dev,
                      'sameWorkDevice': info.st_dev == (BASE / repo / '_work').stat().st_dev}))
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
                     '-p', 'AllowedCPUs', '-p', 'EffectiveCPUs',
                     '-p', 'CPUQuotaPerSecUSec', '-p', 'MemoryMax', '-p', 'ControlGroup'])
        cg = run(['systemctl', 'show', SLICE, '-p', 'ControlGroup', '--value'])
        cpu_stat = Path('/sys/fs/cgroup') / cg.lstrip('/') / 'cpu.stat' if cg else None
        print(json.dumps({'at': dt.datetime.now(dt.timezone.utc).isoformat(),
                          'load': os.getloadavg(), 'slice': usage,
                          'cpuStat': cpu_stat.read_text() if cpu_stat and cpu_stat.exists() else None,
                          'memoryEvents': (Path('/sys/fs/cgroup') / cg.lstrip('/') / 'memory.events').read_text() if cg else None,
                          'effectiveCpus': (Path('/sys/fs/cgroup') / cg.lstrip('/') / 'cpuset.cpus.effective').read_text().strip() if cg else None,
                          'rootFreeBytes': shutil.disk_usage('/').free,
                          'dataFreeBytes': shutil.disk_usage('/mnt/data').free}), flush=True)
        if tick < seconds // 5:
            time.sleep(5)


def installed():
    result = []
    for instance in INSTANCES:
        state = CONTROL / (instance + '.json')
        if state.exists():
            value = read_json(state)
            need(value.get('marker') == MARKER and value.get('name') == name(instance)
                 and type(value.get('runnerId')) is int and value['runnerId'] > 0,
                 '實例註冊未完成或身份漂移；保留原件')
            result.append((instance, value))
    need(set(p.name for p in CONTROL.glob('*.json')) == {i + '.json' for i, _ in result},
         '有未知實例狀態；不操作')
    return result


def idle_gate(instances, drained=False):
    need(not sys.stdin.isatty(), '需把本次 idle.py 的 stdout pipe stdin')
    data = json.loads(sys.stdin.read(1024 * 1024))
    observed = dt.datetime.fromisoformat(data['at'])
    age = (dt.datetime.now(dt.timezone.utc) - observed).total_seconds()
    need(0 <= age <= 60, 'idle 快照超過 60 秒或時間不符；重新讀取')
    for instance, state in instances:
        matches = [r for r in data['runners'] if r.get('repo') == repository(instance)
                   and (r.get('name') == name(instance) or r.get('id') == state['runnerId'])]
        need(len(matches) == 1, '遠端 runner ID／名稱缺少或重複；不操作')
        runner = matches[0]
        need(runner['id'] == state['runnerId'] and runner['name'] == name(instance)
             and runner.get('busy') is False and runner.get('status') in ('online', 'offline')
             and {label['name'].lower() for label in runner['labels']} ==
             ({'self-hosted', 'linux', 'x64'} if drained else set(labels(instance))),
             'runner busy 或身份／標籤漂移；不操作')


def quiescent():
    owned()
    account()
    instances = installed()
    need(instances, '沒有已註冊實例')
    idle_gate(instances, drained=True)
    # 包含未安裝的第二實例，避免狀態檔遺失卻仍有服務在執行。
    for instance in INSTANCES:
        stopped(instance)
        config = f'jcv-code-dev-ci-config-{instance}.service'
        stopped_service(config)
    return instances


def managed_unit(path, current, *previous):
    need(path.is_file() and not path.is_symlink(), 'unit 缺失或是 symlink；不覆寫')
    info = path.stat()
    need(info.st_uid == 0 and not info.st_mode & 0o022
         and path.read_text() in (current, *previous), 'unit 不是已知 OPS-21／OPS-22 內容；不覆寫')
    dropins = path.with_name(path.name + '.d')
    need(not dropins.is_symlink() and (not dropins.exists() or not any(dropins.iterdir())),
         '仍有 drop-in；先核對並移除已知 ops21-tmpdir.conf，不刪未知設定')
    effective = run(['systemctl', 'show', path.name, '-p', 'FragmentPath', '-p', 'DropInPaths'])
    properties = dict(line.split('=', 1) for line in effective.splitlines() if '=' in line)
    need(properties.get('FragmentPath') == str(path) and properties.get('DropInPaths') == '',
         '有效 unit 來源不符或仍有 template／prefix／runtime drop-in；不覆寫')


def upgrade():
    instances = quiescent()
    targets = [(UNITS / SLICE, slice_text(), slice_text(legacy=True), slice_text(previous=True))]
    targets.extend((UNITS / unit(i), service_text(i), service_text(i, legacy=True),
                    service_text(i, previous=True), service_text(i, workers=2), service_text(i, workers=3),
                    service_text(i, workers=2, before_data_tmp=True), service_text(i, workers=3, before_data_tmp=True))
                   for i, _ in instances)
    # 所有前提先驗完，才寫任何 unit；舊內容留在 root 管理區供外層回退。
    for path, current, *previous in targets:
        managed_unit(path, current, *previous)
    cg = run(['systemctl', 'show', SLICE, '-p', 'ControlGroup', '--value'])
    if cg:
        need(cg.startswith('/') and '..' not in Path(cg).parts, 'slice cgroup 路徑不符')
        empty_cgroup(Path('/sys/fs/cgroup') / cg.lstrip('/'))
    for instance, _ in instances:
        managed_job_tmp(instance, create=True)
    backup = CONTROL / 'ops22-unit-backup'
    backup.mkdir(mode=0o700, exist_ok=True)
    need(not backup.is_symlink(), '備份目錄是 symlink；不覆寫')
    for path, current, *_ in targets:
        before = path.read_text()
        if before != current:
            source_backup = backup / hashlib.sha256(before.encode()).hexdigest()
            need(not source_backup.is_symlink(), '版本備份目錄是 symlink；不覆寫')
            source_backup.mkdir(mode=0o700, exist_ok=True)
            safe_write(source_backup / path.name, before)
            temporary = path.with_name(path.name + '.ops22-next')
            need(not temporary.exists() and not temporary.is_symlink(), '升級暫存已存在；保留原件')
            temporary.write_text(current)
            temporary.chmod(0o644)
            temporary.replace(path)
    # daemon-reload 不保證既有 slice 的限制即時更新；空 slice 停後重建，不留額外 drop-in。
    run(['systemctl', 'stop', SLICE])
    run(['systemctl', 'daemon-reload'])
    run(['systemctl', 'start', SLICE])
    print('upgrade PASS；服務仍停止，外層核對後再啟動')


def cleanup(days, min_free_gib, delete):
    instances = quiescent()
    before = {'rootFreeBytes': shutil.disk_usage('/').free,
              'dataFreeBytes': shutil.disk_usage('/mnt/data').free}
    need(7 <= days <= 365 and 20 <= min_free_gib <= 100, '清理門檻超出範圍；資料碟觸發值需為 20..100 GiB')
    print(json.dumps({'mode': 'delete' if delete else 'dry-run', 'before': before,
                      'cacheDays': days, 'dataMinFreeGiB': min_free_gib, 'rootMinFreeGiB': 15}), flush=True)
    if before['dataFreeBytes'] >= min_free_gib * 1024**3 and before['rootFreeBytes'] >= 15 * 1024**3:
        print('cleanup skipped；兩顆磁碟都高於門檻')
        return
    options = run(['findmnt', '--noheadings', '--output', 'OPTIONS', '--target', BASE]).split(',')
    cache_atime = not {'noatime', 'nodiratime'}.intersection(options) and bool({'relatime', 'strictatime'}.intersection(options))
    entry = BASE / '_cleanup-ops22-v3.py'
    safe_write(entry, Path(__file__).with_name('cleanup.py').read_text())
    failed = False
    for instance, _ in instances:
        root = BASE / instance
        need(root.is_dir() and not root.is_symlink(), '實例 root 漂移；不清理')
        temporary = managed_job_tmp(instance)
        args = ['systemd-run', '--quiet', '--wait', '--pipe', '--collect', '--service-type=exec',
                '--unit=jcv-code-dev-ci-cleanup-' + instance,
                f'--property=User={USER}', f'--property=Group={USER}', f'--property=Slice={SLICE}',
                '--property=Nice=10', '--property=UMask=0077', '--property=NoNewPrivileges=yes',
                '--property=CapabilityBoundingSet=', '--property=ProtectHome=yes',
                '--property=ProtectSystem=strict', '--property=PrivateTmp=yes',
                '--property=PrivateDevices=yes', '--property=ProtectControlGroups=yes',
                '--property=ProtectKernelTunables=yes', '--property=ProtectKernelModules=yes',
                '--property=RestrictSUIDSGID=yes', '--property=KillMode=control-group',
                '--property=RuntimeMaxSec=1800', '--property=TimeoutStopSec=30']
        # dry-run 的 mount namespace 完全唯讀；真清理也只放行已知工作／快取樹。
        if delete:
            args += ['--property=ReadWritePaths=' + ' '.join('-' + str(root / p) for p in
                      ('_work', 'home/.npm', 'home/.cache/pip', 'home/.cache/ms-playwright'))
                      + (f' {job_tmp_target(instance)}' if temporary is not None else '')]
        args += ['/usr/bin/python3', '-I', entry, root, repository(instance), '--days', str(days)]
        if temporary is not None:
            args += ['--job-tmp', job_tmp_target(instance)]
        if cache_atime:
            args += ['--cache-atime']
        if delete:
            args += ['--delete']
        for candidate in INSTANCES:
            stopped(candidate)
        try:
            output = run(args, env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'})
        except subprocess.CalledProcessError as error:
            # 只有 root 保護的 cleanup 入口輸出；保留部分刪除 JSON，不能丟掉失敗再恢復接單。
            print((error.stdout or '').strip(), flush=True)
            failed = True
            break
        print(output, flush=True)
    after = {'rootFreeBytes': shutil.disk_usage('/').free,
             'dataFreeBytes': shutil.disk_usage('/mnt/data').free}
    resume_allowed = not failed and after['rootFreeBytes'] >= 15 * 1024**3 and after['dataFreeBytes'] >= 20 * 1024**3
    print(json.dumps({'after': after, 'cacheAtimeUsable': cache_atime,
                      'cleanupFailed': failed, 'resumeAllowed': resume_allowed}), flush=True)
    need(not failed, '清理失敗，可能已部分刪除；保持 runner 停止，不恢復接單')
    need(not delete or resume_allowed, '磁碟仍低於根碟 15 GiB／資料碟 20 GiB；保持 runner 停止，不恢復接單')


def plan(action, repo):
    print(json.dumps({'mode': 'dry-run; no writes, no token read', 'action': action, 'repo': repo,
                      'host': 'jcv-code-dev', 'base': str(BASE), 'version': VERSION, 'sha256': SHA256,
                      'slice': {'CPUQuota': '400%', 'AllowedCPUs': ALLOWED_CPUS, 'MemoryMax': '12G', 'Nice': 10},
                      'p1VitestMaxWorkers': VITEST_MAX_WORKERS,
                      'tmpdir': 'root-owned short alias into own writable runner root; PrivateTmp=yes for /tmp',
                      'instances': [{'instance': r, 'repo': repository(r), 'name': name(r),
                                     'directory': str(BASE / r), 'tmpdir': str(job_tmp(r)),
                                     'tmpTarget': str(job_tmp_target(r)),
                                     'unit': unit(r), 'labels': labels(r)}
                                    for r in ([repo] if repo else INSTANCES)]}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'install', 'remove', 'purge', 'destroy', 'inspect', 'tools', 'sample', 'upgrade', 'cleanup'])
    parser.add_argument('repo', choices=INSTANCES, nargs='?', help='實例 ID；P1 可選 portfolio-dashboard-2')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--github-empty-confirmed', action='store_true')
    parser.add_argument('--seconds', type=int, default=300)
    parser.add_argument('--days', type=int, default=14)
    parser.add_argument('--min-free-gib', type=int, default=20)
    parser.add_argument('--delete', action='store_true', help='只供 cleanup：明示真刪除；否則只預覽')
    args = parser.parse_args()
    need((args.action in ('install', 'remove', 'purge')) == (args.repo is not None), '只有 install/remove/purge 需要 repo')
    need(5 <= args.seconds <= 3600, 'sample 秒數需為 5..3600')
    need(not args.delete or (args.action == 'cleanup' and args.apply), '--delete 只能搭配 cleanup --apply')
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
        elif args.action == 'cleanup':
            cleanup(args.days, args.min_free_gib, args.delete)
        elif args.repo:
            {'install': install, 'remove': remove}[args.action](args.repo)
        else:
            {'prepare': prepare, 'inspect': inspect, 'tools': tools, 'upgrade': upgrade}[args.action]()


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
