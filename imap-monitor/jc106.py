#!/usr/bin/env python3
"""OPS-41／JC-106 監看包切換：由 imap-backup/outer-operate.py 以 stdin 送到正式機跑，不落檔。

只換 /opt/jcv-imap-monitor/current 指標與重啟 reader；unit、帳號、sender（維持停用）、outbox、
monitor.flock、發布主程式、帳本與 P3 都不改。INSPECT／OLD／NEW／ASSETS／ARCHIVE／ACTION／POINT 由外層注入。
"""
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

ROOT = Path('/opt/jcv-imap-monitor')
STATE, HEARTBEAT = Path('/var/lib/jcv-imap-monitor'), Path('/var/lib/jcv-imap-monitor-heartbeat')
SYSTEM = Path('/etc/systemd/system')
LOCK = Path('/opt/jcv-imap/.deployment.lock')
SOCKET = Path('/run/jcv-imap-reader/reader.sock')
NODE = '/opt/jcv-imap/runtime/bin/node'
READER, MAIN, MAIN_TIMER, BEAT, BEAT_TIMER = ('jcv-imap-reader.service', 'jcv-imap-monitor.service', 'jcv-imap-monitor.timer',
                                              'jcv-imap-monitor-heartbeat.service', 'jcv-imap-monitor-heartbeat.timer')
TIMERS, POLLS = [MAIN_TIMER, BEAT_TIMER], [MAIN, BEAT]
OLD_TAR, OLD_MANIFEST = ('f22e38ab7308a11ada603a58f006d8028a2d61992fb11af23e4ee782318e994f',
                         'bde444035e44aad56eeea9c9023ac1788b5a93a0155d492f0478641e88420c87')
NEW_TAR, NEW_MANIFEST = ('a9eb8d72f4e86b0e736f71a8eff06c431d543d7d4561d5a64917cd17ad36e7ae',
                         '4c7b1fbd058536809be1adbd21751fb115f150d6c5b2eda0328db5a4262cb8e5')
PRODUCERS = ['jcv-imap.service', 'jcv-imap-watchdog.service']
IDENTITY_FIELDS = ['id', 'type', 'text', 'createdAt', 'firstAttemptId', 'attemptId', 'startedAt']
# 只讀舊程式能不能吃現在的 outbox 副本；reader 一律失敗、sender 停用、只寫副本。
COMPAT = ("const {productionMonitor}=await import(process.argv[1]);"
          "const r=await productionMonitor({root:process.argv[2],mode:'disabled',"
          "reader:async()=>{throw Error('COMPAT_ONLY')},watchHeartbeat:process.argv[3]||null});"
          "console.log(JSON.stringify({status:r.status}));")


class Busy(RuntimeError):
    pass


def require(value, code):
    if not value:
        raise RuntimeError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def run(*argv, codes=(0,), timeout=240):
    result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    require(codes is None or result.returncode in codes, 'command_failed:' + ':'.join(argv[:3]) + ':' + str(result.returncode))
    return result.stdout


def show(unit, prop):
    return run('systemctl', 'show', unit, '--value', '--property=' + prop).strip()


def pointer():
    path = ROOT / 'current'
    meta = path.lstat()
    require(stat.S_ISLNK(meta.st_mode) and meta.st_uid == 0, 'current_not_root_symlink')
    target = os.readlink(path)
    return {str(ROOT / 'releases' / OLD_TAR): 'old', str(ROOT / 'releases' / NEW_TAR): 'new'}.get(target, 'foreign')


def check_units():
    """unit 必須還是 OPS-17 受審版：sender 停用、沒有 drop-in、沒有 live flags。"""
    for name, raw in ASSETS.items():
        path = SYSTEM / name
        meta = path.lstat()
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == 0 and path.read_bytes() == raw, 'installed_unit_drift:' + name)
        require(not Path(str(path) + '.d').exists(), 'unreviewed_dropin:' + name)
        require(not show(name, 'DropInPaths') and show(name, 'FragmentPath') == str(path), 'effective_unit_override:' + name)
        if name.endswith('.service'):
            entry = show(name, 'ExecStart')
            require('--enable-live-socket' not in entry and '--deployment-approved' not in entry, 'sender_must_stay_disabled')


def private_bytes(path, limit=8_000_000):
    """root 讀監看帳號的檔案：不跟符號連結，只收該帳號自己的 0600 一般檔（沿 OPS-17）。"""
    uid = pwd.getpwnam('jcv-imap-monitor').pw_uid
    parent = path.parent.lstat()
    require(stat.S_ISDIR(parent.st_mode) and parent.st_uid == uid and stat.S_IMODE(parent.st_mode) == 0o700, 'private_state_directory')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        meta = os.fstat(stream.fileno())
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == uid and stat.S_IMODE(meta.st_mode) == 0o600
                and meta.st_size <= limit, 'private_state_file')
        return stream.read(limit + 1)


def outbox(directory):
    raw = private_bytes(directory / 'outbox.json')
    return raw, json.loads(raw)


def events(state):
    return [{key: e.get(key) for key in IDENTITY_FIELDS} for e in state['outbox']]


def state_report():
    result = {}
    for directory in [STATE, HEARTBEAT]:
        raw, state = outbox(directory)
        delivered = [e['id'] for e in state['outbox'] if e['state'] in {'sent', 'mock-sent', 'dispatching', 'unconfirmed'}]
        require(not delivered, 'unexpected_delivery')
        result[str(directory)] = {'sha256': sha(raw), 'checkedAt': state['checkedAt'], 'active': state['active'], 'events': len(state['outbox']),
                                  'stops': [{k: e.get(k) for k in ['id', 'firstAttemptId', 'state', 'stopObservation']}
                                            for e in state['outbox'] if e['type'] == 'consecutive-stops'][-6:]}
    result['heartbeat'] = json.loads(private_bytes(STATE / 'heartbeat.json', 4096))
    return result


def tree(which):
    package, manifest, tar = (NEW, NEW_MANIFEST, NEW_TAR) if which == 'new' else (OLD, OLD_MANIFEST, OLD_TAR)
    package['MANIFEST_SHA'], package['TAR_SHA'] = manifest, tar
    return package['verify_tree'](ROOT / 'releases' / tar)


def timer_facts():
    return {name: {'ActiveState': show(name, 'ActiveState'), 'UnitFileState': show(name, 'UnitFileState'),
                   'Next': show(name, 'NextElapseUSecRealtime')} for name in TIMERS}


def compat(which, label):
    """在副本上讓指定版本讀目前兩份 outbox；原件不動。"""
    program = ROOT / 'releases' / (NEW_TAR if which == 'new' else OLD_TAR) / 'scripts/imap/production-monitor.mjs'
    account = pwd.getpwnam('jcv-imap-monitor')
    results = {}
    with tempfile.TemporaryDirectory(prefix='jc106-compat-') as temporary:
        base = Path(temporary)
        os.chown(base, account.pw_uid, account.pw_gid)
        for source in [STATE, HEARTBEAT]:
            copy = base / source.name
            copy.mkdir(mode=0o700)
            for name in ['outbox.json', 'heartbeat.json']:
                if name == 'outbox.json' or source == STATE:
                    (copy / name).write_bytes(private_bytes(source / name))
                    os.chmod(copy / name, 0o600)
                    os.chown(copy / name, account.pw_uid, account.pw_gid)
            os.chown(copy, account.pw_uid, account.pw_gid)
        for source in [STATE, HEARTBEAT]:
            watch = [str(base / STATE.name)] if source == HEARTBEAT else ['']
            text = run('runuser', '-u', 'jcv-imap-monitor', '--', NODE, '--input-type=module', '-e', COMPAT,
                       program.as_uri(), str(base / source.name), *watch, codes=(0,), timeout=60)
            require(json.loads(text.splitlines()[-1])['status'] == 'checked', 'compat_failed:' + label)
            before, after = events(outbox(source)[1]), events(outbox(base / source.name)[1])
            require(after[:len(before)] == before, 'compat_changed_events:' + label)
            results[source.name] = {'events': len(before), 'readBy': which}
    return results


def inspect():
    check_units()
    current = pointer()
    require(current in {'old', 'new'}, 'current_is_foreign')
    candidate = ROOT / 'releases' / NEW_TAR
    return {'status': 'READ_ONLY', 'current': current, 'oldRelease': tree('old'),
            'newReleaseStaged': tree('new') if candidate.exists() else None, 'timers': timer_facts(),
            'reader': {p: show(READER, p) for p in ['ActiveState', 'MainPID']}, 'state': state_report(),
            'senderBroker': Path('/run/jcv-imap-alert').exists(), 'node': run(NODE, '--version').strip()}


def stage():
    check_units()
    require(pointer() == 'old', 'current_is_not_f22e38ab')
    tree('old')
    NEW['MANIFEST_SHA'], NEW['TAR_SHA'] = NEW_MANIFEST, NEW_TAR
    candidate = ROOT / 'releases' / NEW_TAR
    if not candidate.exists():
        # 先解到旁邊再改名：中斷只留下 .staging，不會有半份 release。
        staging = ROOT / 'releases' / '.jc106-staging'
        if staging.exists():
            shutil.rmtree(staging)
        NEW['unpack'](ARCHIVE, staging)
        os.rename(staging, candidate)
    return {'status': 'STAGED', 'candidate': str(candidate), 'verification': tree('new'), 'current': pointer(),
            'newReadsCurrentOutbox': compat('new', 'stage')}


def point_path():
    require(re.fullmatch(r'jc106-[a-z0-9]{1,20}', POINT), 'point_name')
    return ROOT / 'backups' / POINT


def save(point, name, raw):
    fd = os.open(point / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)
        os.fsync(stream.fileno())


def wait_idle(limit=240):
    deadline = time.monotonic() + limit
    while True:
        busy = [n for n in POLLS if show(n, 'MainPID') not in {'', '0'} or show(n, 'ControlPID') not in {'', '0'}]
        if not busy:
            return
        if time.monotonic() >= deadline:
            raise Busy('poll_still_running:' + ','.join(busy))
        time.sleep(2)


def producers_idle():
    # 發布中切換，新版第一輪會讀到一半在變的檔案，記成 reader-unavailable 而被判失敗。
    busy = [n for n in PRODUCERS if show(n, 'MainPID') not in {'', '0'} or show(n, 'ControlPID') not in {'', '0'}]
    if busy:
        raise Busy('producer_running:' + ','.join(busy))


def quiesce():
    """停兩個排程的下一次觸發並等當輪收尾；等不到就把排程還原，不留停擺狀態。"""
    try:
        run('systemctl', 'stop', *TIMERS)
        wait_idle()
    except Exception:
        run('systemctl', 'start', *TIMERS, codes=None)
        raise


def poll_once(which, attempts=3, pause=15):
    """主監看先跑、心跳後跑。讀到正在變的檔案會暫時 reader-unavailable，重跑幾次再判。"""
    started = datetime.now(timezone.utc)
    for attempt in range(attempts):
        if attempt:
            time.sleep(pause)
        run('systemctl', 'start', MAIN)
        state = state_report()
        if 'reader-unavailable' not in state[str(STATE)]['active']:
            break
    beat = datetime.fromisoformat(state['heartbeat']['checkedAt'].replace('Z', '+00:00'))
    require(beat >= started, 'heartbeat_not_written_by_this_release')
    run('systemctl', 'start', BEAT)
    state = state_report()
    state['readerUnavailable'] = 'reader-unavailable' in state[str(STATE)]['active']
    # 退回現役版不因主流程剛好在寫檔而算失敗，只如實標出；換新版才嚴格。
    require(which == 'old' or not state['readerUnavailable'], 'reader_unavailable')
    return state


def move(which, prepare=None):
    """前提：已 quiesce。換指標後先 reader、主監看，心跳與排程最後。

    任何一步失敗：指標在現役版就把 reader 與排程開回來；指標在新版則停在原地等 rollback。
    """
    try:
        if prepare:
            prepare()
        run('systemctl', 'stop', READER)
        require(show(READER, 'MainPID') in {'', '0'}, 'reader_still_running')
        if SOCKET.exists():
            # 正常停止會自己移除；殘留 socket 會讓新 reader 拒絕啟動。
            require(stat.S_ISSOCK(SOCKET.lstat().st_mode), 'reader_socket_type')
            SOCKET.unlink()
        temporary = ROOT / '.jc106-current'
        if temporary.is_symlink():
            temporary.unlink()
        temporary.symlink_to(ROOT / 'releases' / (NEW_TAR if which == 'new' else OLD_TAR))
        os.replace(temporary, ROOT / 'current')
        require(pointer() == which, 'pointer_readback')
        run('systemctl', 'start', READER)
        deadline = time.monotonic() + 15
        while not (SOCKET.exists() and stat.S_IMODE(SOCKET.lstat().st_mode) == 0o660):
            require(show(READER, 'ActiveState') == 'active' and time.monotonic() < deadline, 'reader_not_ready')
            time.sleep(0.2)
        state = poll_once(which)
    except Exception:
        if pointer() == 'old':
            run('systemctl', 'start', READER, codes=None)
            run('systemctl', 'start', *TIMERS, codes=None)
        raise
    run('systemctl', 'start', *TIMERS)
    return state


def retained(point):
    """切換前的每個事件：ID、原文、型別、時間都還在，順序不變。"""
    if not point.exists():
        return None
    for directory in [STATE, HEARTBEAT]:
        before = events(json.loads((point / (directory.name + '.outbox.json')).read_bytes()))
        after = events(outbox(directory)[1])
        require(after[:len(before)] == before, 'event_lost_or_rewritten:' + directory.name)
    return True


def switch():
    check_units()
    require(pointer() == 'old', 'current_is_not_f22e38ab')
    tree('old')
    tree('new')
    timers = timer_facts()
    require(all(t['ActiveState'] == 'active' and t['UnitFileState'] == 'enabled' for t in timers.values()), 'timers_not_running_before')
    compat('new', 'switch')
    point = point_path()
    require(not point.exists(), 'restore_point_exists_use_another_point')
    producers_idle()
    quiesce()

    def baseline():
        # 先寫在旁邊再改名：回復點要嘛完整、要嘛不存在。
        partial = point.with_name('.' + point.name)
        if partial.exists():
            shutil.rmtree(partial)
        partial.mkdir(mode=0o700)
        for directory in [STATE, HEARTBEAT]:
            save(partial, directory.name + '.outbox.json', outbox(directory)[0])
        save(partial, 'baseline.txt', (json.dumps({'timers': timers, 'current': 'old'}) + '\n').encode())
        os.rename(partial, point)
    state = move('new', baseline)
    return {'status': 'SWITCHED_SENDER_DISABLED', 'restorePoint': str(point), 'current': pointer(), 'eventsRetained': retained(point),
            'timers': timer_facts(), 'state': state}


def verify():
    check_units()
    require(pointer() == 'new', 'current_is_not_jc106')
    wait_idle()
    kept = retained(point_path())
    require(kept, 'restore_point_missing')
    result = {'status': 'RUNNING_JC106_SENDER_DISABLED', 'release': tree('new'), 'eventsRetained': kept, 'timers': timer_facts()}
    require(all(t['ActiveState'] == 'active' and t['UnitFileState'] == 'enabled' and t['Next'] not in {'', '0', 'n/a'}
                for t in result['timers'].values()), 'timer_not_scheduled')
    result['state'] = state_report()
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(result['state']['heartbeat']['checkedAt'].replace('Z', '+00:00'))).total_seconds()
    require(0 <= age < 900, 'heartbeat_not_fresh')
    reports = {}
    for name in POLLS:
        require(show(name, 'Result') == 'success', 'poll_failed:' + name)
        rows = []
        for line in run('journalctl', '--unit=' + name, '--no-pager', '-o', 'cat', '-n', '24').splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get('status') == 'checked':
                rows.append(row)
        require(rows and rows[-1].get('sender') == 'disabled', 'disabled_report_missing:' + name)
        reports[name] = {'sender': rows[-1]['sender']}
    return {**result, 'reports': reports}


def rollback():
    """從切換前、切到一半或切換後都能回到 f22e38ab；事件與狀態一律保留。"""
    check_units()
    require(pointer() in {'old', 'new'}, 'current_is_foreign')
    tree('old')
    # 副本相容檢查不動任何服務；舊版讀不了現在的 outbox 就停在原地。
    checked = compat('old', 'rollback')
    quiesce()
    state = move('old')
    return {'status': 'ROLLED_BACK_TO_F22E38AB', 'current': pointer(), 'oldReadsOutbox': checked,
            'eventsRetained': retained(point_path()), 'timers': timer_facts(), 'state': state}


def main():
    INSPECT['identity']()
    fd = os.open(LOCK, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        # 跟其他部署互斥；不佔 producer 的 run.lock，主流程照跑。
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(json.dumps({'inspect': inspect, 'stage': stage, 'switch': switch, 'verify': verify, 'rollback': rollback}[ACTION](),
                         ensure_ascii=False, indent=2))
    finally:
        os.close(fd)


if __name__ == '__main__':
    try:
        main()
    except (Busy, BlockingIOError) as error:
        print(json.dumps({'status': 'BUSY_RETRY', 'reasonCode': str(error) if isinstance(error, Busy) else 'deployment_lock_busy'}))
        sys.exit(75)
    except Exception as error:
        result = {'status': 'STOP', 'reasonCode': str(error) if isinstance(error, RuntimeError) else type(error).__name__}
        try:
            # 停在哪裡要看得出來：指標在哪一版、排程與 reader 有沒有在跑。
            result.update(current=pointer(), timers=timer_facts(), reader=show(READER, 'ActiveState'))
        except Exception:
            result['currentState'] = 'unreadable'
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(1)
