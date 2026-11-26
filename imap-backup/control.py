#!/usr/bin/env python3
"""OPS-41 正式機控制器：由 Assistant 經 outer-operate.py 以 stdin 送到正式機跑，不安裝在正式機。

FILES（受審 bytes）與 ACTION／TARGET 由外層注入。只動自己的帳號、目錄、三個 unit 與 timer；
不啟停、不改 IMAP 主程式、監看、帳本匯出與任何既有檔案。
"""
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request

IDENTITY = {'instance/name': 'jcv-dev', 'project/project-id': 'jcv-dev-joyce-20260605',
            'instance/id': '6713727124463636319'}
USER = 'jcv-imap-backup'
PROGRAM, CONFIG, STATE = Path('/opt/jcv-imap-backup'), Path('/etc/jcv-imap-backup'), Path('/var/lib/jcv-imap-backup')
SYSTEM = Path('/etc/systemd/system')
KEY = CONFIG / 'deploy_key'
COLLECT, SERVICE, TIMER = ('p4-imap-daily-backup-collect.service', 'p4-imap-daily-backup.service', 'p4-imap-daily-backup.timer')
UNITS = [COLLECT, SERVICE, TIMER]
COLLECT_HANDOFF_US = 1_000_000
# 兩個受控 unit 的 TimeoutStartSec 不包含等依賴排隊的時間。network-online 沒有本案設定的
# job timeout，另給 5 分鐘排隊預算。timer 到 collect 最多 1 秒，另留 4 秒供輪詢及排程抖動。
COLLECT_START_SEC = 3 * 60
PUSH_START_SEC = 10 * 60
NETWORK_QUEUE_SEC = 5 * 60
PUSH_HANDOFF_US = NETWORK_QUEUE_SEC * 1_000_000
VERIFY_WAIT_SEC = COLLECT_START_SEC + PUSH_START_SEC + NETWORK_QUEUE_SEC + COLLECT_HANDOFF_US // 1_000_000 + 4
STDOUT_GRACE_US = 30_000_000  # PID 1 和 stdout 分開入 journal；給忙碌的 journald 短暫收錄餘裕。
JOURNAL_RETRY_SEC = 6  # 審查重現 stdout 晚 5 秒入 journal，多留 1 秒後只重讀一次。
SOURCE_WARNING = ('systemd 249 無法從歷史 journal 證明啟動來源；排程紀錄缺失且手動啟動落在判讀時間窗內，'
                  '可能被誤認為排程。排程前後各 10 分鐘內不要手動跑 B5／B6。')
TARGETS = {'courses': 'git@github.com:qw2811569/jcv-courses.git',
           'dedicated': 'git@github.com:qw2811569/jcv-imap-backup.git'}
GATE = Path('/opt/jcv-imap/bin/imap-reader-gate.py')
GATE_SHA = '4bbd543e5818944b65a75c49644ed4111ef821bb0a0438e5b6ba568db8b3edba'
EXPORTS, SITE = Path('/var/lib/jcv-imap/ledger-exports'), Path('/srv/jcv-imap/site')


def require(value, code):
    if not value:
        raise RuntimeError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def run(*argv, codes=(0,), timeout=700):
    result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    require(codes is None or result.returncode in codes, 'command_failed:' + ':'.join(argv[:3]) + ':' + str(result.returncode))
    return result


def show(unit, *props):
    text = run('systemctl', 'show', unit, '--no-pager', '--property=' + ','.join(props)).stdout
    return dict(line.split('=', 1) for line in text.splitlines() if '=' in line)


def identity():
    require(os.geteuid() == 0, 'root_required')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for suffix, expected in IDENTITY.items():
        request = urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/' + suffix,
                                         headers={'Metadata-Flavor': 'Google'})
        with opener.open(request, timeout=5) as response:
            require(response.read().decode() == expected, 'wrong_host')


def facts(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    kind = ('symlink' if stat.S_ISLNK(info.st_mode) else 'directory' if stat.S_ISDIR(info.st_mode)
            else 'file' if stat.S_ISREG(info.st_mode) else 'other')
    return {'type': kind, 'uid': info.st_uid, 'gid': info.st_gid, 'mode': oct(stat.S_IMODE(info.st_mode)), 'bytes': info.st_size}


def key_ready():
    """只看 metadata；不讀、不印金鑰內容。"""
    row = facts(KEY)
    return bool(row and row['type'] == 'file' and row['uid'] == 0 and row['mode'] == '0o600' and row['bytes'] > 0)


def github_port():
    try:
        with socket.create_connection(('github.com', 22), timeout=10) as sock:
            sock.settimeout(10)
            return sock.recv(64).decode(errors='replace').strip()[:40]
    except OSError as error:
        return 'UNREACHABLE:' + type(error).__name__


def version(*argv):
    try:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
        return (result.stdout or result.stderr).splitlines()[0][:80]
    except (OSError, IndexError):
        return 'MISSING'


def wanted(target):
    files = {PROGRAM / 'imap-backup.py': (FILES['imap-backup.py'], 0o644),
             PROGRAM / 'known_hosts': (FILES['known_hosts.github'], 0o644),
             CONFIG / 'backup.conf': (('IMAP_BACKUP_REMOTE=' + TARGETS[target] + '\n').encode(), 0o644)}
    files.update({SYSTEM / name: (FILES['units/' + name], 0o644) for name in UNITS})
    return files


def drift(target):
    rows = []
    for path, (raw, mode) in wanted(target).items():
        row = facts(path)
        if row is None:
            rows.append(str(path) + ':missing')
        elif row['type'] != 'file' or row['uid'] != 0 or row['mode'] != oct(mode) or path.read_bytes() != raw:
            rows.append(str(path) + ':differs')
    for name in UNITS:
        if Path(str(SYSTEM / name) + '.d').exists():
            rows.append(name + ':unreviewed_dropin')
    return rows


def installed_target():
    path = CONFIG / 'backup.conf'
    if not path.exists():
        return None
    return next((name for name, url in TARGETS.items() if path.read_text() == 'IMAP_BACKUP_REMOTE=' + url + '\n'), 'foreign')


def inspect():
    git = version('/usr/bin/git', '--version')
    gate = sha(GATE.read_bytes()) if GATE.is_file() and not GATE.is_symlink() else None
    exports = facts(EXPORTS)
    batches = sorted(n for n in os.listdir(EXPORTS) if n.startswith('batch-')) if exports else []
    try:
        account = pwd.getpwnam(USER)
        account = {'uid': account.pw_uid, 'home': account.pw_dir, 'shell': account.pw_shell}
    except KeyError:
        account = None
    result = {'versions': {'git': git, 'python': version('/usr/bin/python3', '--version'), 'ssh': version('/usr/bin/ssh', '-V'),
                           'systemd': version('systemctl', '--version')},
              'gateSha256': gate, 'gateExpected': gate == GATE_SHA, 'exports': exports, 'exportBatches': len(batches),
              'lastBatch': batches[-1] if batches else None, 'site': facts(SITE), 'githubSsh': github_port(),
              'hostname': socket.gethostname(), 'keyReady': key_ready(), 'account': account, 'installedTarget': installed_target(),
              'units': {name: show(name, 'LoadState', 'ActiveState', 'UnitFileState') for name in UNITS},
              'paths': {str(p): facts(p) for p in [PROGRAM, CONFIG, STATE]}}
    blockers = []
    if not git.startswith('git version'):
        blockers.append('git_missing')
    if not result['gateExpected']:
        blockers.append('reader_gate_changed')
    if not exports or exports['type'] != 'directory' or exports['mode'] != '0o700':
        blockers.append('ledger_exports_unexpected')
    if not result['githubSsh'].startswith('SSH-2.0'):
        blockers.append('github_port_22_unreachable')
    if not result['keyReady']:
        blockers.append('deploy_key_missing')
    if not result['hostname'].startswith('jcv-dev'):
        blockers.append('hostname_assert_would_fail')
    return {'status': 'READY' if not blockers else 'BLOCKED', 'blockers': blockers, **result}


def account():
    try:
        pwd.getpwnam(USER)
    except KeyError:
        run('useradd', '--system', '--user-group', '--no-create-home', '--home-dir', '/nonexistent',
            '--shell', '/usr/sbin/nologin', USER)
    entry = pwd.getpwnam(USER)
    group = grp.getgrnam(USER)
    require(0 < entry.pw_uid < 1000 and entry.pw_gid == group.gr_gid and entry.pw_dir == '/nonexistent'
            and entry.pw_shell == '/usr/sbin/nologin' and not group.gr_mem, 'foreign_account')
    require(not any(p.pw_uid == entry.pw_uid and p.pw_name != USER for p in pwd.getpwall()), 'shared_uid')
    require(not any(USER in g.gr_mem for g in grp.getgrall()), 'foreign_group_membership')
    return entry


def place(path, raw, mode):
    row = facts(path)
    require(row is None or row['type'] == 'file', 'foreign_path:' + path.name)
    if row and row['uid'] == 0 and row['mode'] == oct(mode) and path.read_bytes() == raw:
        return
    fd, temporary = tempfile.mkstemp(prefix='.ops41-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.chown(temporary, 0, 0)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def directory(path, mode, owner=(0, 0)):
    if not path.exists() and not path.is_symlink():
        path.mkdir(mode=mode)
        os.chown(path, *owner)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and (info.st_uid, info.st_gid) == owner, 'foreign_directory:' + path.name)
    os.chmod(path, mode)


def install(target):
    state = inspect()
    require(state['status'] == 'READY', 'inspect_blocked:' + ','.join(state['blockers']))
    # 只覆寫本案自己的檔；同名但不是本案內容的 unit 一律停。
    for name in UNITS:
        row = facts(SYSTEM / name)
        require(row is None or (row['type'] == 'file' and b'P4 IMAP' in (SYSTEM / name).read_bytes()), 'foreign_unit:' + name)
        require(not Path(str(SYSTEM / name) + '.d').exists(), 'unreviewed_dropin:' + name)
    require(show(TIMER, 'ActiveState')['ActiveState'] != 'active', 'timer_active_disable_first')
    require(installed_target() in (None, target), 'other_target_installed')
    entry = account()
    directory(PROGRAM, 0o755)
    directory(CONFIG, 0o700)
    directory(STATE, 0o700, (entry.pw_uid, entry.pw_gid))
    for path, (raw, mode) in wanted(target).items():
        place(path, raw, mode)
    run('systemd-analyze', 'verify', *[str(SYSTEM / name) for name in UNITS])
    run('systemctl', 'daemon-reload')
    require(not drift(target), 'install_readback')
    return {'status': 'INSTALLED_TIMER_OFF', 'target': target, 'uid': entry.pw_uid,
            'files': {str(p): sha(raw) for p, (raw, _) in wanted(target).items()},
            'timer': show(TIMER, 'ActiveState', 'UnitFileState')}


def journal(unit, *extra):
    # 不靠 systemctl 的 ExecMain*／InvocationID：沒有 timer 引用時 oneshot 跑完會被 systemd 回收，欄位變空。
    return run('journalctl', '--unit=' + unit, '--no-pager', '-o', 'cat', *extra).stdout.splitlines()


def repo_git(*args):
    return run('runuser', '-u', USER, '--', '/usr/bin/git', '-C', str(STATE / 'repo'), *args).stdout


def last_verified_sha(lines):
    rows = [m[1] for line in lines if (m := re.fullmatch(r'remote verified ([0-9a-f]{40})', line))]
    return rows[-1] if rows else None


def last_verified():
    """enable 前確認手動推送過；不用這份不限時間的證據驗收 timer。"""
    verified = last_verified_sha(journal(SERVICE, '-n', '400'))
    return verified and (STATE / 'repo').exists() and verified == repo_git('rev-parse', 'HEAD').strip()


def execute(target):
    require(installed_target() == target and not drift(target), 'not_installed_or_drift')
    require(key_ready(), 'deploy_key_missing')
    since = '@' + str(int(time.time()))
    code = run('systemctl', 'start', SERVICE, codes=None, timeout=900).returncode
    run('journalctl', '--sync', codes=None)
    output = {name: journal(name, '--since=' + since)[-14:] for name in [COLLECT, SERVICE]}
    lines = output[SERVICE]
    good = code == 0 and any(l.startswith('remote verified ') for l in lines)
    quiet = 'pushed 0 commit(s)' in lines
    return {'status': ('RUN_OK_NO_CHANGE' if quiet else 'RUN_OK_PUSHED') if good else 'RUN_FAILED', 'startExit': code, 'output': output}


def enable(target):
    require(installed_target() == target and not drift(target), 'not_installed_or_drift')
    require(last_verified(), 'run_before_enable')
    run('systemctl', 'enable', '--now', TIMER)
    return verify(target)


def systemd_usec(path, interface, prop):
    base = 'org.freedesktop.systemd1'
    try:
        result = run('busctl', 'get-property', base, '/org/freedesktop/systemd1' + path,
                     base + '.' + interface, prop, codes=None, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError('timer_trigger_unavailable') from error
    match = re.fullmatch(r't ([0-9]+)', result.stdout.strip())
    require(result.returncode == 0 and match, 'timer_trigger_unavailable')
    return int(match[1])


def timer_trigger():
    # systemctl show 的人讀日期不含微秒，不能用它作為 journal 界線。
    path = '/unit/' + TIMER.replace('-', '_2d').replace('.', '_2e')
    return tuple(systemd_usec(path, 'Timer', prop) for prop in ('LastTriggerUSec', 'LastTriggerUSecMonotonic'))


def monotonic_stamp(row):
    return int(row['__MONOTONIC_TIMESTAMP'])


def run_journal(unit, trigger, monotonic):
    # 只查當前 boot；CLI 先以整秒縮小範圍，再用 journal 微秒欄位嚴格比較。
    result = run('journalctl', '--unit=' + unit, '--no-pager', '-b', '-o', 'json',
                 '--since=@' + str(trigger // 1_000_000))
    rows = (json.loads(line) for line in result.stdout.splitlines())
    return [row for row in rows if int(row['__REALTIME_TIMESTAMP']) > trigger and monotonic_stamp(row) > monotonic]


def manager_events(rows):
    return [row for row in rows if row.get('_PID') == '1']


def job_failed(rows):
    return any(row.get('JOB_RESULT') not in (None, 'done')
               or row.get('UNIT_RESULT') not in (None, 'success')
               or row.get('EXIT_STATUS') not in (None, '0') for row in rows)


def scheduled_job(events, after, max_gap):
    # 249 不提供歷史觸發來源。只認緊接 timer／collect 的第一個 PID 1 start job；
    # 不往後找成功場次。用 v249 已有的 JOB_ID 配對開始與結束，不用 INVOCATION_ID。
    jobs = [row for row in events if row.get('JOB_TYPE') == 'start']
    require(jobs and 0 <= monotonic_stamp(jobs[0]) - after <= max_gap, 'scheduled_run_not_found')
    start = jobs[0]
    require(start.get('JOB_ID') and 'JOB_RESULT' not in start, 'scheduled_run_not_found')
    end = jobs[1] if len(jobs) > 1 else {}
    if end.get('JOB_ID') != start['JOB_ID'] or 'JOB_RESULT' not in end:
        end = {}
    return start, end


def check_job(events, start, end, state, code):
    rows = [row for row in events if monotonic_stamp(row) >= monotonic_stamp(start)
            and (not end or monotonic_stamp(row) <= monotonic_stamp(end))]
    done = end.get('JOB_RESULT') == 'done'
    require((done or state != 'failed') and not job_failed(rows), code)
    require(done, 'this_run_not_verified')


def push_output(rows, started, finished):
    begin, end = monotonic_stamp(started), monotonic_stamp(finished)
    invocation = finished.get('INVOCATION_ID') or started.get('INVOCATION_ID')
    for row in rows:
        if row.get('_SYSTEMD_UNIT') != SERVICE or not isinstance(row.get('MESSAGE'), str):
            continue
        stamp = monotonic_stamp(row)
        source = row.get('_SYSTEMD_INVOCATION_ID')
        if invocation and source and source != invocation:
            continue
        # 晚到的 stdout 必須帶 journald 附上的本場 invocation；不從下一場的時間猜歸屬。
        if begin <= stamp <= end or (end < stamp <= end + STDOUT_GRACE_US and invocation and source == invocation):
            yield row['MESSAGE']


def verify(target):
    require(installed_target() == target and not drift(target), 'not_installed_or_drift')
    # 補跑時 push job 可能還在等 collect，ActiveState 尚未變為 activating。
    deadline = time.monotonic() + VERIFY_WAIT_SEC
    while True:
        trigger = timer_trigger()
        collect, push = (show(n, 'ActiveState', 'Job') for n in (COLLECT, SERVICE))
        if not any(row['ActiveState'] in ('activating', 'active', 'deactivating')
                   or row.get('Job') not in (None, '', '0') for row in (collect, push)):
            break
        remaining = deadline - time.monotonic()
        require(remaining > 0, 'backup_still_running')
        time.sleep(min(2, remaining))
    # 等補跑結束再讀人讀時間與下次排程。
    timer = show(TIMER, 'ActiveState', 'UnitFileState', 'NextElapseUSecRealtime', 'LastTriggerUSec')
    require(timer['ActiveState'] == 'active' and timer['UnitFileState'] == 'enabled'
            and timer['NextElapseUSecRealtime'] not in ('', '0', 'n/a'), 'timer_not_scheduled')
    realtime, monotonic = trigger
    if not realtime:
        require(timer_trigger() == trigger, 'timer_trigger_changed')
        return {'status': 'WAIT_FIRST_RUN', 'reasonCode': 'no_timer_run_yet', 'target': target, 'timer': timer,
                'triggerSourceWarning': SOURCE_WARNING}

    boot = systemd_usec('', 'Manager', 'UserspaceTimestamp')
    # Persistent stamp 跨 boot 只恢復 realtime；沒有同 boot 的 monotonic 觸發就不能驗收。
    require(boot and monotonic and realtime >= boot, 'trigger_before_boot')
    run('journalctl', '--sync')
    try:
        lines, commits = verify_journal(realtime, monotonic, collect, push)
    except RuntimeError as error:
        if str(error) != 'this_run_not_verified':
            raise
        run('journalctl', '--sync')
        time.sleep(JOURNAL_RETRY_SEC)
        require(timer_trigger() == trigger, 'timer_trigger_changed')
        lines, commits = verify_journal(realtime, monotonic, collect, push)
    require(timer_trigger() == trigger, 'timer_trigger_changed')
    return {'status': 'RUNNING', 'target': target, 'timer': timer, 'lastLines': lines[-8:], 'commits': commits,
            'triggerSourceWarning': SOURCE_WARNING}


def verify_journal(realtime, monotonic, collect, push):
    collect_log, push_log = (run_journal(n, realtime, monotonic) for n in (COLLECT, SERVICE))
    collect_events, push_events = manager_events(collect_log), manager_events(push_log)
    collect_start, collect_end = scheduled_job(collect_events, monotonic, COLLECT_HANDOFF_US)
    dependency = next((row for row in push_events if row.get('JOB_TYPE') == 'start'), {})
    require(not (dependency.get('JOB_RESULT') == 'dependency'
                 and 0 <= monotonic_stamp(dependency) - monotonic_stamp(collect_end or collect_start) <= PUSH_HANDOFF_US),
            'collect_failed')
    check_job(collect_events, collect_start, collect_end, collect['ActiveState'], 'collect_failed')
    started, finished = scheduled_job(push_events, monotonic_stamp(collect_end), PUSH_HANDOFF_US)
    require(not any(row.get('JOB_TYPE') == 'start' and 'JOB_RESULT' not in row
                    and monotonic_stamp(collect_end) < monotonic_stamp(row) <= monotonic_stamp(started)
                    for row in collect_events), 'scheduled_run_not_found')
    check_job(push_events, started, finished, push['ActiveState'], 'push_failed')
    lines = list(push_output(push_log, started, finished))
    verified = last_verified_sha(lines)
    require(verified and (STATE / 'repo').exists(), 'this_run_not_verified')
    commits = repo_git('log', '-3', '--format=%H %an %cI %s', 'HEAD').splitlines()
    require(commits and commits[0].partition(' ')[0] == verified, 'this_run_not_verified')
    return lines, commits


def rollback(target):
    """停掉並移除本案的 unit 與程式；保留帳號、state（含未推的 commit）與金鑰檔。"""
    # 先確認三個 unit 都是本案的才動手；別人的同名 timer 不得先被停掉。
    for name in UNITS:
        row = facts(SYSTEM / name)
        require(row is None or (row['type'] == 'file' and b'P4 IMAP' in (SYSTEM / name).read_bytes()), 'foreign_unit:' + name)
    if (SYSTEM / TIMER).exists():
        run('systemctl', 'disable', '--now', TIMER)
    for name in [SERVICE, COLLECT]:
        if show(name, 'ActiveState')['ActiveState'] in ('activating', 'active'):
            run('systemctl', 'stop', name)
    for name in UNITS:
        (SYSTEM / name).unlink(missing_ok=True)
    run('systemctl', 'daemon-reload')
    run('systemctl', 'reset-failed', *UNITS, codes=None)
    if PROGRAM.exists():
        directory(PROGRAM, 0o755)
        shutil.rmtree(PROGRAM)
    (CONFIG / 'backup.conf').unlink(missing_ok=True)
    return {'status': 'ROLLED_BACK', 'retained': [str(STATE), str(KEY) if KEY.exists() else None, 'account ' + USER],
            'units': {name: show(name, 'LoadState', 'ActiveState') for name in UNITS}}


def main():
    require(TARGET in TARGETS, 'target')
    identity()
    result = {'inspect': lambda _: inspect(), 'install': install, 'run': execute, 'enable': enable,
              'verify': verify, 'rollback': rollback}[ACTION](TARGET)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    # BLOCKED／RUN_FAILED 也要讓 SSH 結束碼非 0，照抄指令的人不會看漏。
    return 0 if result['status'] not in ('BLOCKED', 'RUN_FAILED') else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        text = str(error)
        print(json.dumps({'status': 'STOP', 'reasonCode': text if isinstance(error, RuntimeError) else type(error).__name__}))
        sys.exit(1)
