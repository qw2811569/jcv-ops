#!/usr/bin/env python3
"""P4 IMAP 每日備份（正式機版）。collect 只讀不連網；push 只推固定分支、讀不到正式資料。

兩段以 STATE/outbox 交接：collect 寫、push 讀後改名，所以 push 不會重用舊的收集結果。
"""
from datetime import date
import ctypes
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import time

STATE = Path('/var/lib/jcv-imap-backup')
GATE = Path('/opt/jcv-imap/bin/imap-reader-gate.py')
EXPORTS = Path('/var/lib/jcv-imap/ledger-exports')
KNOWN_HOSTS = Path('/opt/jcv-imap-backup/known_hosts')
BRANCH = 'data/imap-daily'
REMOTES = {'git@github.com:qw2811569/jcv-courses.git', 'git@github.com:qw2811569/jcv-imap-backup.git'}
FILES = ['status', 'latest', 'packet', 'release']
RELEASE = re.compile(r'202[0-9]{5}-[0-9]{4}-[a-f0-9]{8}')
BATCH = re.compile(r'batch-\d{8}T\d{6}\+0800-[a-f0-9]{8}')
EVENT = re.compile(r'(?:[a-z][a-z0-9-]*/){1,3}[a-f0-9]{64}\.json')
MAX_FILE, MAX_BATCH, MAX_ENTRIES = 16 * 1024 * 1024, 128 * 1024 * 1024, 40000


def require(value, code):
    if not value:
        raise RuntimeError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def reason(error):
    text = str(error)
    return text if isinstance(error, RuntimeError) and re.fullmatch(r'[a-z0-9_:.-]{1,120}', text) else type(error).__name__


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'duplicate_json_key')
        result[key] = value
    return result


def rename_new(source, target):
    # renameat2(RENAME_NOREPLACE)：目標已存在就失敗，不覆寫。
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def write(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('.' + path.name + '.new')
    with temporary.open('wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


# ---- collect：唯讀 --------------------------------------------------------

def gate(command):
    result = subprocess.run(['/usr/bin/python3', '-IB', str(GATE)], input=(command + '\n').encode(),
                            capture_output=True, timeout=30)
    require(result.returncode == 0, 'reader_denied:' + command.split(' ')[0])
    return result.stdout


def daily(attempts=5, pause=2):
    """四份 JSON 來自同一版才算數；發布或 watchdog 正在改檔就重讀。"""
    last = 'snapshot_racing'
    for attempt in range(attempts):
        if attempt:
            time.sleep(pause)
        try:
            raw = {'status': gate('status'), 'latest': gate('latest')}
            latest = json.loads(raw['latest'])
            day, release = latest['marketTradeDate'], latest['releaseId']
            require(RELEASE.fullmatch(release), 'bad_release_id')
            require(date.fromisoformat(day).isoformat() == day, 'bad_trade_date')
            raw['packet'], raw['release'] = gate('packet ' + release), gate('release ' + release)
            for name in FILES:
                json.loads(raw[name])
            require(sha(raw['packet']) == latest['packetSha256'], 'packet_sha_mismatch')
            if gate('status') == raw['status'] and gate('latest') == raw['latest']:
                return day, release, raw
            last = 'snapshot_racing'
        except (RuntimeError, ValueError, KeyError, TypeError) as error:
            last = reason(error)
    raise RuntimeError('daily_' + re.sub(r'[^a-z0-9_]', '_', last.lower()))


def stamp(info):
    return [info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def snapshot(path, owner):
    """不跟隨符號連結，逐層用目錄 fd 開檔；回傳檔案 bytes、目錄集合與版本章。"""
    files, versions, directories, total = {}, {}, set(), 0

    def walk(parent, name, relative):
        nonlocal total
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            info = os.fstat(fd)
            directory = stat.S_ISDIR(info.st_mode)
            require(directory or stat.S_ISREG(info.st_mode), 'unexpected_file_type')
            require(stat.S_IMODE(info.st_mode) == (0o700 if directory else 0o600), 'private_mode_required')
            require((info.st_uid, info.st_gid) == owner, 'export_owner_mismatch')
            versions[relative] = stamp(info)
            require(len(versions) <= MAX_ENTRIES, 'batch_entry_limit')
            if directory:
                if relative:
                    directories.add(relative)
                for child in sorted(os.listdir(fd)):
                    require(re.fullmatch(r'[A-Za-z0-9_.+-]{1,200}', child), 'unsafe_filename')
                    walk(fd, child, relative + '/' + child if relative else child)
                return
            total += info.st_size
            require(info.st_size <= MAX_FILE and total <= MAX_BATCH, 'batch_size_limit')
            with os.fdopen(fd, 'rb', closefd=False) as stream:
                files[relative] = stream.read(MAX_FILE + 1)
            require(len(files[relative]) == info.st_size, 'source_changed')
        finally:
            os.close(fd)
    walk(None, str(path), '')
    return files, directories, versions


def validate(files, directories):
    """跟開發機 pull-exports.py 同一份契約：封閉清單、每檔 hash、匯出收據相符。"""
    require({'manifest.json', 'receipt.json'} <= files.keys(), 'batch_incomplete')
    manifest = json.loads(files['manifest.json'], object_pairs_hook=unique)
    require(manifest.get('schema') == 'imap.ledger-export/v1', 'manifest_schema')
    date.fromisoformat(manifest['date'])
    require(isinstance(manifest.get('files'), list), 'manifest_files')
    wanted, total = {'manifest.json', 'receipt.json'}, 0
    for row in manifest['files']:
        name, hashed, size = row.get('path'), row.get('sha256'), row.get('bytes')
        require(isinstance(name, str) and EVENT.fullmatch(name), 'manifest_path')
        require(re.fullmatch('[a-f0-9]{64}', hashed or '') and Path(name).stem == hashed, 'event_name_hash')
        path = 'events/' + name
        require(path not in wanted, 'manifest_duplicate_path')
        wanted.add(path)
        require(type(size) is int and path in files and len(files[path]) == size and sha(files[path]) == hashed,
                'event_hash_or_bytes')
        total += size
    require(set(files) == wanted, 'unexpected_files')
    needed = {'events'} | {str(p) for name in wanted for p in PurePosixPath(name).parents if str(p) != '.'}
    require(directories == needed, 'unexpected_directories')
    receipt = json.loads(files['receipt.json'], object_pairs_hook=unique)
    require(receipt.get('manifestSha256') == sha(files['manifest.json'])
            and receipt.get('eventCount') == len(manifest['files'])
            and receipt.get('bytes') == total and receipt.get('sourceStable') is True, 'producer_receipt_mismatch')


def same_tree(path, files):
    found = {}
    for child in path.rglob('*'):
        require(not child.is_symlink(), 'stored_symlink')
        if child.is_file():
            found[child.relative_to(path).as_posix()] = child.read_bytes()
    return found == files


def ledger(target):
    """把已完成的匯出批次抄進 outbox/ledger。單批有問題只拒那一批，不擋其他備份。"""
    result = {'batches': [], 'skipped': [], 'rejected': []}
    root = EXPORTS.lstat()
    require(stat.S_ISDIR(root.st_mode) and stat.S_IMODE(root.st_mode) == 0o700, 'export_root_permissions')
    owner = (root.st_uid, root.st_gid)
    for name in sorted(os.listdir(EXPORTS)):
        if not name.startswith('batch-'):
            if name.startswith(('.pending-', '.partial-')):
                result['skipped'].append({'batch': name, 'reason': 'batch_incomplete'})
            continue
        try:
            require(BATCH.fullmatch(name), 'invalid_batch_name')
            files, directories, before = snapshot(EXPORTS / name, owner)
            require(before == snapshot(EXPORTS / name, owner)[2], 'source_changed')
            validate(files, directories)
            stored = target / name
            if not stored.exists():
                partial = target / ('.partial-' + name)
                shutil.rmtree(partial, ignore_errors=True)
                for path, raw in files.items():
                    write(partial / path, raw)
                rename_new(partial, stored)
            require(same_tree(stored, files), 'same_name_different_bytes')
            result['batches'].append(name)
        except (RuntimeError, OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            result['rejected'].append({'batch': name if BATCH.fullmatch(name) else 'invalid', 'reason': reason(error)})
    return result


def collect():
    outbox = STATE / 'outbox'
    (outbox / 'ledger').mkdir(parents=True, exist_ok=True)
    (outbox / 'collect.json').unlink(missing_ok=True)
    shutil.rmtree(outbox / 'daily', ignore_errors=True)
    summary = {'schema': 'p4.imap-daily-backup-collect/v1', 'daily': None, 'dailyError': None, 'ledgerError': None}
    try:
        day, release, raw = daily()
        for name in FILES:
            write(outbox / 'daily' / (name + '.json'), raw[name])
        summary['daily'] = {'day': day, 'release': release, 'sha256': {n: sha(raw[n]) for n in FILES}}
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        summary['dailyError'] = reason(error)
    try:
        summary['ledger'] = ledger(outbox / 'ledger')
    except (RuntimeError, OSError) as error:
        summary['ledger'] = {'batches': [], 'skipped': [], 'rejected': []}
        summary['ledgerError'] = reason(error)
    write(outbox / 'collect.json', (json.dumps(summary, indent=2) + '\n').encode())
    print(json.dumps({'collect': summary['daily'], 'dailyError': summary['dailyError'], 'ledgerError': summary['ledgerError'],
                      'ledgerBatches': len(summary['ledger']['batches']), 'ledgerRejected': summary['ledger']['rejected']}))
    # 失敗由 push 在推完能推的之後回報；這裡回 0，才不會一壞全停。
    return 0


# ---- push：只推固定分支 ----------------------------------------------------

def environment():
    key = Path(os.environ['CREDENTIALS_DIRECTORY']) / 'deploy_key'
    ssh = ['/usr/bin/ssh', '-F', '/dev/null', '-i', str(key)]
    for option in ['BatchMode=yes', 'IdentitiesOnly=yes', 'IdentityAgent=none', 'StrictHostKeyChecking=yes',
                   'ConnectTimeout=15', 'GlobalKnownHostsFile=/dev/null', 'UserKnownHostsFile=' + str(KNOWN_HOSTS),
                   'ClearAllForwardings=yes', 'UpdateHostKeys=no']:
        ssh += ['-o', option]
    return {'PATH': '/usr/bin:/bin', 'HOME': str(STATE), 'LANG': 'C.UTF-8', 'GIT_CONFIG_GLOBAL': '/dev/null',
            'GIT_CONFIG_NOSYSTEM': '1', 'GIT_TERMINAL_PROMPT': '0', 'GIT_SSH_COMMAND': ' '.join(ssh)}


def git(*args, cwd=None, codes=(0,)):
    result = subprocess.run(['/usr/bin/git', '-c', 'core.hooksPath=/dev/null', '-c', 'gc.autoDetach=false',
                             '-c', 'commit.gpgSign=false', '-c', 'user.name=jcv-imap-backup',
                             '-c', 'user.email=jcv-imap-backup@jcv-dev.invalid', *args],
                            cwd=cwd, env=environment(), capture_output=True, text=True, timeout=180)
    if result.returncode not in codes:
        # git 自己的錯誤訊息不含金鑰內容；保留末行方便判讀。
        sys.stderr.write((result.stderr.strip().splitlines() or [''])[-1][:300] + '\n')
        raise RuntimeError('git_' + re.sub('[^a-z]', '', args[0]) + '_failed')
    return result


class Retired(RuntimeError):
    """本機 clone 已改名留存；這一輪中止，下一輪重新 clone。"""


def retire(repo):
    name = STATE / ('repo.retired-' + time.strftime('%Y%m%dT%H%M%S'))
    while name.exists():
        name = name.with_name(name.name + 'x')
    os.rename(repo, name)


def clean(repo, remote):
    """上一輪中途被砍會留下鎖檔、半場 rebase 與半份檔案。這個 repo 只有本服務在寫，outbox 才是來源，重抄即可。"""
    for lock in (repo / '.git').rglob('*.lock'):
        lock.unlink()
    git('rebase', '--abort', cwd=repo, codes=(0, 1, 128))
    require(git('remote', 'get-url', 'origin', cwd=repo).stdout.strip() == remote, 'remote_changed')
    require(git('symbolic-ref', '--short', 'HEAD', cwd=repo).stdout.strip() == BRANCH, 'branch_mismatch')
    git('reset', '--quiet', '--hard', 'HEAD', cwd=repo)
    git('clean', '--quiet', '-fdx', cwd=repo)
    git('rev-parse', '--verify', '--quiet', 'origin/' + BRANCH + '^{tree}', cwd=repo)
    # 同一檔兩邊都改過就整檔取一份，不逐行拼出兩邊都沒有的內容。
    attributes = repo / '.git/info/attributes'
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_text('* -merge\n')


def repository(remote):
    repo = STATE / 'repo'
    if repo.exists():
        try:
            clean(repo, remote)
        except (RuntimeError, OSError) as error:
            # 換了備份目的地、或 clone 壞到清不乾淨：整份留著（可能有沒推出去的 commit），重新 clone。
            sys.stderr.write('clone retired: ' + reason(error) + '\n')
            retire(repo)
    if not repo.exists():
        fresh = STATE / 'repo.new'
        shutil.rmtree(fresh, ignore_errors=True)
        git('clone', '--quiet', '--single-branch', '--branch', BRANCH, remote, str(fresh))
        clean(fresh, remote)
        rename_new(fresh, repo)
    return repo


def fetch(repo):
    git('fetch', '--quiet', 'origin', '+refs/heads/' + BRANCH + ':refs/remotes/origin/' + BRANCH, cwd=repo)


def integrate(repo):
    """把遠端新 commit 併進來；本機有上次沒推成的 commit 就接在後面，不丟。任何一步不成就留存 clone、不推。"""
    try:
        # 同一版每日檔兩邊都備份過（例如開發機先推）：整檔以本機這次收集為準，另一份仍在 git 歷史。
        git('rebase', '--quiet', '-X', 'theirs', 'origin/' + BRANCH, cwd=repo)
        # 帳本只增不改：接上遠端之後不得動到遠端已有的批次。
        touched = git('diff', '--name-only', '--no-renames', '--diff-filter=MDT', 'origin/' + BRANCH, 'HEAD', '--', 'ledger', cwd=repo).stdout
        added = git('diff', '--name-only', '--no-renames', '--diff-filter=A', 'origin/' + BRANCH, 'HEAD', '--', 'ledger', cwd=repo).stdout
        known = set(git('ls-tree', '--name-only', 'origin/' + BRANCH, 'ledger/', cwd=repo).stdout.splitlines())
        require(not touched.strip() and not any('/'.join(p.split('/')[:2]) in known for p in added.splitlines()),
                'ledger_overwrite_refused')
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        retire(repo)
        raise Retired(reason(error))


def inside(repo, relative):
    path = repo / relative
    for parent in [path, *path.parents]:
        if parent == repo:
            return path
        require(not parent.is_symlink(), 'repository_symlink')
    raise RuntimeError('repository_path')


def commit_daily(repo, outbox, summary):
    day, release = summary['day'], summary['release']
    require(RELEASE.fullmatch(release) and date.fromisoformat(day).isoformat() == day, 'bad_daily_summary')
    relative = f'daily/{day}/{release}'
    target, sums = inside(repo, relative), ''
    for name in FILES:
        raw = (outbox / 'daily' / (name + '.json')).read_bytes()
        require(sha(raw) == summary['sha256'][name], 'outbox_changed')
        write(inside(repo, f'{relative}/{name}.json'), raw)
        sums += f'{sha(raw)}  {name}.json\n'
    write(target / 'SHA256SUMS', sums.encode())
    git('add', '--', relative, cwd=repo)
    if git('diff', '--cached', '--quiet', cwd=repo, codes=(0, 1)).returncode == 0:
        print(f'no change ({day} {release})', flush=True)
        return
    git('commit', '--quiet', '-m', f'data(imap): backup {day} release {release}', cwd=repo)
    print(f'backed up {day} {release}', flush=True)


def commit_ledger(repo, outbox, summary):
    fresh, rejected = [], list(summary['rejected'])
    for name in summary['batches']:
        require(BATCH.fullmatch(name), 'invalid_batch_name')
        source, target = outbox / 'ledger' / name, inside(repo, 'ledger/' + name)
        files = {p.relative_to(source).as_posix(): p.read_bytes() for p in source.rglob('*') if p.is_file()}
        if target.exists():
            if not same_tree(target, files):
                rejected.append({'batch': name, 'reason': 'remote_batch_differs'})
            continue
        for path, raw in files.items():
            write(inside(repo, f'ledger/{name}/{path}'), raw)
        git('add', '--', 'ledger/' + name, cwd=repo)
        fresh.append(name)
    if fresh:
        git('commit', '--quiet', '-m', f'data(imap): ledger {len(fresh)} batch(es) through {fresh[-1]}', cwd=repo)
        print(f'ledger backed up {len(fresh)}: ' + ' '.join(fresh), flush=True)
    else:
        print(f'ledger no change ({len(summary["batches"])} batches)', flush=True)
    return rejected


def publish(repo, attempts=3):
    for attempt in range(attempts):
        ahead = git('rev-list', '--count', 'origin/' + BRANCH + '..HEAD', cwd=repo).stdout.strip()
        result = git('push', '--quiet', 'origin', 'HEAD:refs/heads/' + BRANCH, cwd=repo, codes=(0, 1, 128))
        if result.returncode == 0:
            break
        if attempt == attempts - 1:
            sys.stderr.write((result.stderr.strip().splitlines() or [''])[-1][:300] + '\n')
            raise RuntimeError('git_push_failed')
        time.sleep(3)
        fetch(repo)
        integrate(repo)
    head = git('rev-parse', 'HEAD', cwd=repo).stdout.strip()
    remote = git('ls-remote', 'origin', 'refs/heads/' + BRANCH, cwd=repo).stdout.split()
    require(remote and remote[0] == head, 'remote_readback_mismatch')
    print(f'pushed {ahead} commit(s)', flush=True)
    print(f'remote verified {head}', flush=True)


def push():
    remote = os.environ.get('IMAP_BACKUP_REMOTE', '')
    require(remote in REMOTES, 'remote_not_allowed')
    outbox = STATE / 'outbox'
    summary = json.loads((outbox / 'collect.json').read_bytes())
    require(summary.get('schema') == 'p4.imap-daily-backup-collect/v1', 'collect_schema')
    os.replace(outbox / 'collect.json', outbox / 'last-collect.json')
    problems = [p for p in [summary['dailyError'], summary['ledgerError']] if p]
    repo = repository(remote)
    try:
        fetch(repo)
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        # 只容忍「連不上」：先在本機 commit，下一輪一起推；推送失敗仍會讓本輪回報失敗。
        sys.stderr.write('fetch: ' + reason(error) + '\n')
    integrate(repo)
    if summary['daily']:
        commit_daily(repo, outbox, summary['daily'])
    rejected = commit_ledger(repo, outbox, summary['ledger'])
    publish(repo)
    if rejected:
        problems.append('ledger_rejected')
        print(json.dumps({'ledgerRejected': rejected}), flush=True)
    if problems:
        raise RuntimeError(':'.join(problems))
    return 0


def main(argv):
    require(argv in (['collect'], ['push']), 'usage_collect_or_push')
    os.umask(0o077)
    return {'collect': collect, 'push': push}[argv[0]]()


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as error:
        print(json.dumps({'status': 'FAILED', 'reasonCode': reason(error)}), flush=True)
        sys.exit(1)
