#!/usr/bin/env python3
"""OPS-33：核對 Git 來源、出件指紋及目的地。寫入僅由 deliver 子命令啟動。"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from urllib.parse import quote

RENDERER = 'shared-context/shared-context.py'
A_FILES = ('A.tar', 'A.SHA256SUMS', 'A.transport.sha256')
B_FILES = ('B.tar.age', 'B.transport.sha256')
FILES = A_FILES + B_FILES
POLL_SECONDS = 3


class Refused(ValueError):
    pass


def pin_matches(value, size=64):
    return isinstance(value, str) and re.fullmatch(f'[0-9a-f]{{{size}}}', value)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def json_object(raw):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise Refused('JSON 欄位重複')
        return obj

    value = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise Refused('收據需為 JSON object')
    return value


@contextmanager
def regular_file(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise Refused('需要普通檔案')
        yield stream


def read_bytes(path):
    with regular_file(path) as stream:
        return stream.read()


def fingerprint(path):
    with regular_file(path) as stream:
        return fingerprint_stream(stream)


def fingerprint_stream(stream):
    before = os.fstat(stream.fileno())
    digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    after = os.fstat(stream.fileno())
    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
        after.st_size, after.st_mtime_ns, after.st_ctime_ns
    ):
        raise Refused('檔案在雜湊時變動')
    return {'size': after.st_size, 'sha256': digest}


def pinned_json(path, pin):
    raw = read_bytes(path)
    if not pin_matches(pin) or sha(raw) != pin:
        raise Refused('收據 SHA-256 與獨立記錄不符')
    return json_object(raw)


def write_receipt(path, receipt):
    raw = (json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode()
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    sync_directory(path.parent)
    print(sha(raw))


def run_bytes(argv, **kwargs):
    return subprocess.check_output(argv, stderr=subprocess.DEVNULL, timeout=15, **kwargs)


def renderer_receipt(repo, commit, state_path, state_pin, renderer_path):
    if not pin_matches(commit, 40) or not pin_matches(state_pin):
        raise Refused('需要完整 renderer Git commit 與 state SHA-256')
    git = ['git', '--no-replace-objects', '-C', str(repo)]
    env = {**os.environ, 'GIT_NO_LAZY_FETCH': '1', 'GIT_TERMINAL_PROMPT': '0'}
    if run_bytes([*git, 'cat-file', '-t', commit], env=env) != b'commit\n':
        raise Refused('renderer 來源須為 Git commit')
    source = run_bytes([*git, 'show', f'{commit}:{RENDERER}'], env=env)
    renderer_pin = sha(source)
    if fingerprint(renderer_path)['sha256'] != renderer_pin:
        raise Refused('renderer 與同一 commit 的檔案 SHA-256 不符')
    if fingerprint(state_path)['sha256'] != state_pin:
        raise Refused('state SHA-256 不符')
    return {'rendererCommit': commit, 'rendererSha256': renderer_pin, 'stateSha256': state_pin}


def verify_renderer(repo, receipt_path, receipt_pin, state, renderer, expected_commit):
    expected = pinned_json(receipt_path, receipt_pin)
    if expected.get('rendererCommit') != expected_commit:
        raise Refused('renderer commit 與出件紀錄不符')
    actual = renderer_receipt(repo, expected_commit, state, expected['stateSha256'], renderer)
    if actual != expected:
        raise Refused('renderer 或 state 與出件版本不符')


def positive_id(value):
    return type(value) is int and value > 0


def approval_fields(approved):
    if (
        not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+', approved['githubRepo'])
        or approved['githubRepo'].split('/')[1] in {'.', '..'}
        or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', approved['tag'])
        or not positive_id(approved['githubId'])
        or not positive_id(approved['releaseId'])
    ):
        raise Refused('GitHub、repo ID、Release ID 或標籤不符格式')
    return approved


def freeze_time(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', value):
        raise Refused('目的地凍結期間需為 UTC 時間')
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def check_freeze(approved, now):
    freeze = approved['freeze']
    if (
        freeze.get('enforced') is not True
        or not isinstance(freeze.get('owner'), str) or not freeze['owner'].strip()
        or not pin_matches(freeze.get('evidenceSha256'))
        or not freeze_time(freeze['start']) <= now() < freeze_time(freeze['end'])
    ):
        raise Refused('repo 主責未證明目的地凍結，或已超出核准窗口')


def verify_freeze_evidence(pack, approved):
    freeze = approved['freeze']
    evidence = pinned_json(pack / 'destination-freeze.json', freeze['evidenceSha256'])
    if not all(evidence.get(key) == approved[key] for key in ('githubRepo', 'githubId', 'releaseId', 'tag')):
        raise Refused('凍結收據與核准的 repo 或 Release 不符')
    if not all(evidence.get(key) == freeze[key] for key in ('owner', 'start', 'end')):
        raise Refused('凍結收據的主責或窗口不符')
    for key in ('visibilityControls', 'repoAndReleaseControls', 'soleWriterControls'):
        if not isinstance(evidence.get(key), str) or not evidence[key].strip():
            raise Refused('凍結收據缺少權限限制或單一寫入者證據')


class GitHub:
    """固定 github.com，所有狀態與回讀只走原生 GET。"""

    def get(self, endpoint, paginate=False):
        argv = ['gh', 'api', '--hostname', 'github.com', '--method', 'GET', endpoint,
                '--header', 'X-GitHub-Api-Version: 2026-03-10']
        if paginate:
            argv.extend(['--paginate', '--slurp'])
        try:
            return json.loads(run_bytes(argv))
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise Refused('GitHub GET 失敗，目的地狀態未知') from exc

    def snapshot(self, approved):
        repo = approved['githubRepo']
        release = self.get(f'repos/{repo}/releases/{approved["releaseId"]}')
        if (
            not isinstance(release, dict)
            or release.get('id') != approved['releaseId']
            or release.get('tag_name') != approved['tag']
            or release.get('draft') is not False
        ):
            raise Refused('Release ID、標籤或發佈狀態已變')
        # 以 repo 狀態作最後一筆讀取，縮短啟動上傳前的間隔。
        live = self.get(f'repos/{repo}')
        if (
            not isinstance(live, dict)
            or live.get('id') != approved['githubId']
            or live.get('full_name') != repo
            or live.get('private') is not True
            or live.get('visibility') != 'private'
            or live.get('archived') is not False
        ):
            raise Refused('GitHub repo ID、名稱、私有狀態或封存狀態已變')

    def assets(self, approved):
        name = approved['githubRepo']
        release_id = approved['releaseId']
        pages = self.get(f'repos/{name}/releases/{release_id}/assets?per_page=100', paginate=True)
        if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
            raise Refused('Release 附件索引不完整')
        assets = {}
        for page in pages:
            for row in page:
                if not isinstance(row, dict) or not isinstance(row.get('name'), str) or row['name'] in assets:
                    raise Refused('Release 附件索引有無效或重複名稱')
                assets[row['name']] = row
        return assets

    def start_upload(self, approved, source, payload_fd, lock_fd):
        repo = approved['githubRepo']
        release_id = approved['releaseId']
        endpoint = f'https://uploads.github.com/repos/{repo}/releases/{release_id}/assets?name={quote(source.name)}'
        return subprocess.Popen(
            ['gh', 'api', '--hostname', 'github.com', '--method', 'POST', endpoint,
             '--header', 'Content-Type: application/octet-stream',
             '--header', 'X-GitHub-Api-Version: 2026-03-10', '--input', f'/proc/self/fd/{payload_fd}'],
            pass_fds=(payload_fd, lock_fd),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )


def remote_present(assets, name, expected):
    if name not in assets:
        return False
    row = assets[name]
    if (
        row.get('state') != 'uploaded'
        or type(row.get('size')) is not int
        or row['size'] != expected['size']
        or row.get('digest') != 'sha256:' + expected['sha256']
        or not positive_id(row.get('id'))
    ):
        raise Refused(f'Release 附件 {name} 已存在，但狀態、大小或 SHA-256 不符')
    return True


def file_present(path, expected):
    try:
        current = fingerprint(path)
    except FileNotFoundError:
        return False
    if current != expected:
        raise Refused(f'{path.name} 已存在，但大小或 SHA-256 不符')
    return True


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def storage_destination(approved):
    declared = Path(approved['storagePath'])
    if not declared.is_absolute() or declared.resolve(strict=True) != declared:
        raise Refused('加密出口須為核准的實體掛載路徑')
    source = run_bytes(['findmnt', '-n', '-T', str(declared), '-o', 'SOURCE']).decode().strip()
    if not source or source != approved['storageSource']:
        raise Refused('加密出口的掛載來源已變')
    destination = declared / approved['tag']
    if destination.is_symlink() or (destination.exists() and not destination.is_dir()):
        raise Refused('加密出口批次路徑無效')
    return destination


def deliver_ciphertext(source, target, expected, check_storage):
    check_storage()
    if file_present(target, expected):
        return
    target.parent.mkdir(mode=0o700, exist_ok=True)
    sync_directory(target.parent.parent)
    with regular_file(source) as payload, tempfile.NamedTemporaryFile(
        mode='wb', dir=target.parent, prefix=f'.{target.name}.partial-', delete=False,
    ) as temporary:
        shutil.copyfileobj(payload, temporary)
        temporary.flush()
        os.fsync(temporary.fileno())
    partial = Path(temporary.name)
    if fingerprint(partial) != expected:
        raise Refused('加密副本暫存大小或 SHA-256 不符')
    check_storage()
    # 同一掛載點以原子方式建立正式名稱，既有檔案永遠不覆蓋。
    try:
        os.link(partial, target, follow_symlinks=False)
    except FileExistsError:
        if not file_present(target, expected):
            raise Refused('加密副本在出件時變動')
    sync_directory(target.parent)
    partial.unlink()
    if not file_present(target, expected):
        raise Refused('加密副本完成後讀回缺件')


def watch_upload(github, approved, source, payload_fd, lock_fd, guard):
    process = github.start_upload(approved, source, payload_fd, lock_fd)
    try:
        while True:
            try:
                return process.wait(timeout=POLL_SECONDS)
            except subprocess.TimeoutExpired:
                guard()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def deliver(pack, approved, manifest, github, destination_for=storage_destination,
            now=lambda: datetime.now(timezone.utc)):
    files = manifest['files']
    hold = pack / 'delivery.hold.json'
    with os.fdopen(os.open(pack / 'delivery.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(hold):
            raise Refused('此批已有停止收據，交主責查核，禁止重傳')

        def guard():
            try:
                check_freeze(approved, now)
                github.snapshot(approved)
                check_freeze(approved, now)
            except Refused as exc:
                write_receipt(hold, {'status': 'HOLD', 'reason': str(exc),
                                     'time': now().isoformat(), 'repoId': approved['githubId'],
                                     'releaseId': approved['releaseId']})
                raise

        def check_storage():
            if destination_for(approved) != destination:
                raise Refused('加密出口在出件時變動')

        destination = destination_for(approved)
        for name in FILES:
            if not file_present(pack / name, files[name]):
                raise Refused(f'本批封包缺件 {name}')
        guard()
        # 先驗兩個目的地上所有已存在的檔案，再開始補缺。
        assets = github.assets(approved)
        for name in A_FILES:
            remote_present(assets, name, files[name])
        for name in B_FILES:
            file_present(destination / name, files[name])
        for name in B_FILES:
            deliver_ciphertext(pack / name, destination / name, files[name], check_storage)
        for name in A_FILES:
            if remote_present(github.assets(approved), name, files[name]):
                continue
            with regular_file(pack / name) as payload:
                if fingerprint_stream(payload) != files[name]:
                    raise Refused(f'本批封包內容已變 {name}')
                # 查到確實缺件後，再緊貼真正的 POST 讀一次 repo。
                guard()
                try:
                    result = watch_upload(github, approved, pack / name, payload.fileno(), lock.fileno(), guard)
                finally:
                    if not os.path.lexists(hold):
                        guard()
            exists = remote_present(github.assets(approved), name, files[name])
            if result or not exists:
                raise Refused(f'{name} 上傳未正常完成。續跑先重查兩端，再補缺件')
        assets = github.assets(approved)
        if not all(remote_present(assets, name, files[name]) for name in A_FILES):
            raise Refused('Release 最終讀回缺件')
        check_storage()
        if not all(file_present(destination / name, files[name]) for name in B_FILES):
            raise Refused('加密副本最終讀回缺件')
        guard()
        return {
            'githubRepo': approved['githubRepo'], 'githubId': approved['githubId'],
            'releaseId': approved['releaseId'], 'tag': approved['tag'], 'storagePath': str(destination),
            'githubAssets': {name: {**files[name], 'id': assets[name]['id']} for name in A_FILES},
            'ciphertextFiles': {name: files[name] for name in B_FILES}, 'verifiedAt': now().isoformat(),
        }


def transport_manifest(pack, delivery_pin, renderer_pin):
    if not pin_matches(delivery_pin) or not pin_matches(renderer_pin):
        raise Refused('需要核准出件及 renderer 收據 SHA-256')
    pinned_json(pack / 'renderer.json', renderer_pin)
    return {
        'deliveryApprovalSha256': delivery_pin,
        'rendererReceiptSha256': renderer_pin,
        'files': {name: fingerprint(pack / name) for name in FILES},
    }


def check_transport(manifest):
    files = manifest['files']
    if not isinstance(files, dict) or files.keys() != set(FILES):
        raise Refused('出件清單檔名缺件或超出核准範圍')
    for row in files.values():
        if (not isinstance(row, dict) or row.keys() != {'size', 'sha256'}
                or type(row['size']) is not int or row['size'] <= 0 or not pin_matches(row['sha256'])):
            raise Refused('出件清單缺少有效的大小或 SHA-256')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='action', required=True)
    for action in ('pin-renderer', 'verify-renderer'):
        command = subs.add_parser(action)
        for option in ('repo', 'state', 'renderer', 'receipt'):
            command.add_argument('--' + option, type=Path, required=True)
        command.add_argument('--commit', required=True)
        command.add_argument('--state-pin' if action == 'pin-renderer' else '--receipt-pin', required=True)
    for action in ('pin-transport', 'deliver'):
        command = subs.add_parser(action)
        command.add_argument('--pack', type=Path, required=True)
        command.add_argument('--delivery-pin', required=True)
        if action == 'pin-transport':
            command.add_argument('--renderer-pin', required=True)
        else:
            command.add_argument('--transport-pin', required=True)
    args = parser.parse_args()
    try:
        if args.action == 'pin-renderer':
            write_receipt(args.receipt, renderer_receipt(
                args.repo, args.commit, args.state, args.state_pin, args.renderer))
        elif args.action == 'verify-renderer':
            verify_renderer(args.repo, args.receipt, args.receipt_pin, args.state, args.renderer, args.commit)
            print('PASS：renderer commit、renderer SHA-256、state SHA-256 一致')
        else:
            pack = args.pack.resolve(strict=True)
            approved = approval_fields(pinned_json(pack / 'delivery.approved.json', args.delivery_pin))
            if args.action == 'pin-transport':
                write_receipt(pack / 'transport.json', transport_manifest(pack, args.delivery_pin, args.renderer_pin))
            else:
                manifest = pinned_json(pack / 'transport.json', args.transport_pin)
                check_transport(manifest)
                if manifest.get('deliveryApprovalSha256') != args.delivery_pin:
                    raise Refused('封包與目的地核准收據未配對')
                pinned_json(pack / 'renderer.json', manifest['rendererReceiptSha256'])
                verify_freeze_evidence(pack, approved)
                # SIGTERM 走與 Ctrl-C 相同的收尾，讓子程序停止並執行最後讀回。
                signal.signal(signal.SIGTERM, signal.default_int_handler)
                readback = deliver(pack, approved, manifest, GitHub())
                print(json.dumps({'status': 'PASS', **readback}, ensure_ascii=False))
    except KeyboardInterrupt:
        parser.exit(130, '保全中斷。保留同一批次，下次先核驗兩端。\n')
    except (ValueError, OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'保全停止：{exc}\n')


if __name__ == '__main__':
    main()
