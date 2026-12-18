#!/usr/bin/env python3
"""OPS-33：核對 Git 來源、出件指紋及目的地。寫入僅由 deliver 子命令啟動。"""
import argparse
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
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
from urllib.parse import quote, urlencode
from uuid import uuid4

RENDERER = 'shared-context/shared-context.py'
A_FILES = ('A.tar', 'A.SHA256SUMS', 'A.transport.sha256')
B_FILES = ('B.tar.age', 'B.transport.sha256')
FILES = A_FILES + B_FILES
POLL_SECONDS = 3
CLOSEOUT_SECONDS = 30
ADMIN_CHANGES = {
    'repo.access', 'repo.archived', 'repo.unarchived', 'repo.destroy', 'repo.rename', 'repo.transfer',
    'repo.add_member', 'repo.remove_member', 'repo.update_member',
    'team.add_repository', 'team.remove_repository', 'team.update_repository_permission',
    'repo.add_deploy_key', 'repo.remove_deploy_key',
}
POLICY_CHANGES = ('repository_visibility_change.', 'members_can_delete_repos.',
                  'org.update_default_repository_permission', 'org.add_member', 'org.update_member',
                  'integration_installation.')


class Refused(ValueError):
    pass


class ObservationUnavailable(Refused):
    pass


class UploadCutoff(Refused):
    pass


def pin_matches(value, size=64):
    return isinstance(value, str) and re.fullmatch(f'[0-9a-f]{{{size}}}', value)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def sha256_stream(stream):
    """兩支工具各自部署，與 ci-runner/manage.py 保持相同的分塊讀法。"""
    digest = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        digest.update(chunk)
    return digest.hexdigest()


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
    digest = sha256_stream(stream)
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
    return sha(raw)


def run_bytes(argv, timeout=15, **kwargs):
    return subprocess.check_output(argv, stderr=subprocess.DEVNULL, timeout=timeout, **kwargs)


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
    return actual


def check_restored(repo, receipt_path, receipt_pin, root, renderer, commit):
    root = root.resolve(strict=True)
    actual = verify_renderer(repo, receipt_path, receipt_pin, root / 'state.json', renderer, commit)
    source = read_bytes(renderer)
    if sha(source) != actual['rendererSha256']:
        raise Refused('renderer 在還原檢查前變動')
    # 載入剛核過的 bytes，並讓 check 讀同一個離線 root。
    argv = sys.argv
    try:
        sys.argv = [str(renderer), '--root', str(root), 'check']
        exec(compile(source, str(renderer), 'exec'), {'__name__': '__main__', '__file__': str(renderer)})
    finally:
        sys.argv = argv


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
    for key in ('orgId', 'uploaderId', 'auditorId'):
        if not positive_id(evidence.get(key)) or evidence[key] != freeze.get(key):
            raise Refused('凍結收據缺少服務端組織、出件者或稽核者身分')
    if (freeze['uploaderId'] == freeze['auditorId'] or evidence.get('ownerFreezeThroughReadback') is not True
            or evidence.get('soleReleaseWriter') != freeze['uploaderId']):
        raise Refused('需單一出件者與不同身分的唯讀稽核者，主責須凍結到讀回完成')


def endpoint_budget(deadline, now, error=Refused):
    seconds = (deadline - now()).total_seconds()
    if seconds <= 0:
        raise error('凍結窗口已到，停止在途上傳')
    return min(seconds, 10)


class GitHub:
    """固定 github.com，所有狀態與回讀只走原生 GET。"""

    def __init__(self, audit_env=None, upload_env=None):
        self.audit_env = audit_env
        self.upload_env = upload_env

    def get(self, endpoint, paginate=False, audit=False, timeout=10):
        argv = ['gh', 'api', '--hostname', 'github.com', '--method', 'GET', endpoint,
                '--header', 'X-GitHub-Api-Version: 2026-03-10']
        if paginate:
            argv.extend(['--paginate', '--slurp'])
        try:
            return json.loads(run_bytes(argv, timeout=timeout, env=self.audit_env if audit else self.upload_env))
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise ObservationUnavailable('GitHub GET 失敗，目的地狀態未知') from exc

    def verify_identities(self, approved, budget):
        for audited, key in ((False, 'uploaderId'), (True, 'auditorId')):
            user = self.get('user', audit=audited, timeout=budget())
            if not isinstance(user, dict) or user.get('id') != approved['freeze'][key]:
                raise Refused('GitHub 內容出件或唯讀稽核身分已變')

    def verify_audit(self, approved, budget):
        repo = approved['githubRepo']
        start = freeze_time(approved['freeze']['start'])
        after = int(start.timestamp() * 1000)
        # 查組織層紀錄，讓已移轉或已改名的 repo 仍能用數字 ID 對回。
        query = urlencode({'phrase': f'created:>={start.date().isoformat()}', 'include': 'web', 'per_page': 100})
        org_name = repo.split('/')[0]
        pages = self.get(f'orgs/{org_name}/audit-log?{query}', paginate=True, audit=True, timeout=budget())
        if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
            raise ObservationUnavailable('GitHub 稽核事件索引不完整')
        for page in pages:
            for event in page:
                if not isinstance(event, dict):
                    raise ObservationUnavailable('GitHub 稽核事件資料不完整')
                at = event.get('@timestamp', event.get('created_at'))
                action = event.get('action')
                if type(at) is not int or not isinstance(action, str):
                    raise ObservationUnavailable('GitHub 稽核事件資料缺時間或動作')
                matches = (approved['githubId'] in (event.get('repo_id'), event.get('repository_id'))
                           or repo in (event.get('repo'), event.get('repository')))
                if at >= after and ((matches and action in ADMIN_CHANGES) or action.startswith(POLICY_CHANGES)):
                    raise Refused('GitHub 稽核發現 repo 或組織政策曾變更，禁止續送')

    def paged_rows(self, endpoint, budget, key=None):
        pages = self.get(endpoint, paginate=True, audit=True, timeout=budget())
        if not isinstance(pages, list) or not pages:
            raise ObservationUnavailable('GitHub 權限索引沒有完整分頁')
        rows = []
        for page in pages:
            if key and isinstance(page, dict):
                page = page.get(key)
            if not isinstance(page, list) or not all(isinstance(row, dict) for row in page):
                raise ObservationUnavailable('GitHub 權限索引沒有完整分頁')
            rows.extend(page)
        return rows

    def verify_writers(self, approved, budget):
        repo = approved['githubRepo']
        org_name = repo.split('/')[0]
        uploader, owner = (approved['freeze'][key] for key in ('uploaderId', 'auditorId'))
        admins = self.paged_rows(f'orgs/{org_name}/members?role=admin&per_page=100', budget)
        if [row.get('id') for row in admins] != [owner]:
            raise Refused('GitHub 組織管理員不只有核准鎖窗的主責')
        collaborators = self.paged_rows(f'repos/{repo}/collaborators?affiliation=all&per_page=100', budget)
        writers = set()
        for row in collaborators:
            permissions = row.get('permissions')
            if not isinstance(permissions, dict) or not all(
                type(permissions.get(key)) is bool for key in ('push', 'maintain', 'admin')
            ) or not positive_id(row.get('id')):
                raise ObservationUnavailable('GitHub 協作者沒有完整寫入權資料')
            if permissions['push'] or permissions['maintain'] or permissions['admin']:
                writers.add(row['id'])
        if uploader not in writers or writers - {owner, uploader}:
            raise Refused('GitHub 有非核准的直接寫入者或管理員')
        teams = self.paged_rows(f'repos/{repo}/teams?per_page=100', budget)
        if any(row.get('permission') not in {'pull', 'read', 'triage'} for row in teams):
            raise Refused('GitHub 有能寫入或變更 repo 的團隊')
        keys = self.paged_rows(f'repos/{repo}/keys?per_page=100', budget)
        if any(row.get('read_only') is not True for row in keys):
            raise Refused('GitHub 有能寫入 repo 的 deploy key')
        installed = self.paged_rows(f'orgs/{org_name}/installations?per_page=100', budget, key='installations')
        for row in installed:
            permissions = row.get('permissions')
            if not isinstance(permissions, dict) or any(
                permissions.get(key) not in {None, 'read'} for key in ('contents', 'administration')
            ):
                raise Refused('GitHub 組織有可寫內容或管理 repo 的 App')
        actions = self.get(f'repos/{repo}/actions/permissions', audit=True, timeout=budget())
        if not isinstance(actions, dict) or actions.get('enabled') is not False:
            raise Refused('GitHub Actions 必須已停用，避免平行寫入')

    def snapshot(self, approved, budget):
        repo = approved['githubRepo']
        org = self.get(f'orgs/{repo.split("/")[0]}', audit=True, timeout=budget())
        if (not isinstance(org, dict) or org.get('id') != approved['freeze']['orgId']
                or org.get('members_can_change_repo_visibility') is not False
                or org.get('members_can_delete_repositories') is not False
                or org.get('default_repository_permission') not in {'none', 'read'}):
            raise Refused('GitHub 組織的可見度與刪除／移轉權限尚未鎖定或已變')
        self.verify_writers(approved, budget)
        self.verify_audit(approved, budget)
        release = self.get(f'repos/{repo}/releases/{approved["releaseId"]}', timeout=budget())
        if (
            not isinstance(release, dict)
            or release.get('id') != approved['releaseId']
            or release.get('tag_name') != approved['tag']
            or release.get('draft') is not False
        ):
            raise Refused('Release ID、標籤或發佈狀態已變')
        # 以 repo 狀態作最後一筆讀取，縮短啟動上傳前的間隔。
        live = self.get(f'repos/{repo}', timeout=budget())
        if (
            not isinstance(live, dict)
            or live.get('id') != approved['githubId']
            or live.get('full_name') != repo
            or live.get('private') is not True
            or live.get('visibility') != 'private'
            or live.get('archived') is not False
            or live.get('owner', {}).get('type') != 'Organization'
            or live.get('owner', {}).get('id') != approved['freeze']['orgId']
        ):
            raise Refused('GitHub repo ID、名稱、私有狀態或封存狀態已變')
        permissions = live.get('permissions', {})
        if (permissions.get('admin') is not False or permissions.get('maintain') is not False
                or permissions.get('push') is not True):
            raise Refused('GitHub 出件身分須能寫附件且沒有 repo 管理權')

    def assets(self, approved, timeout=10):
        name = approved['githubRepo']
        release_id = approved['releaseId']
        pages = self.get(f'repos/{name}/releases/{release_id}/assets?per_page=100', paginate=True, timeout=timeout)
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
            env=self.upload_env,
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


def watch_upload(github, approved, source, payload_fd, lock_fd, observe, upload_budget):
    upload_budget()
    process = github.start_upload(approved, source, payload_fd, lock_fd)
    try:
        while True:
            try:
                return process.wait(timeout=min(POLL_SECONDS, upload_budget()))
            except subprocess.TimeoutExpired:
                observe()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def validate_resume(inflight, approved, resume, now):
    if resume is None:
        raise Refused('有未完成的上傳收據。先唯讀查兩端，再由主責提供續跑核准')
    checkpoint = json_object(read_bytes(inflight))
    inflight_pin = fingerprint(inflight)['sha256']
    freeze = approved['freeze']
    if (resume.get('inflightSha256') != inflight_pin
            or resume.get('freezeEvidenceSha256') != freeze['evidenceSha256']
            or resume.get('owner') != freeze['owner'] or resume.get('controlsStayedInForce') is not True
            or not pin_matches(resume.get('auditEvidenceSha256'))):
        raise Refused('續跑核准與在途收據或稽核窗口不符')
    readback = pinned_json(inflight.parent / 'resume-readback.json', resume['readbackSha256'])
    verified = datetime.fromisoformat(readback['verifiedAt'])
    audited = freeze_time(resume['auditThrough'])
    if (readback.get('status') != 'READ_ONLY' or readback.get('unsettledUploadSha256') != inflight_pin
            or any(readback.get(key) != approved[key] for key in ('githubId', 'releaseId', 'tag'))
            or not freeze_time(checkpoint['startedAt']) < verified <= audited <= now() < freeze_time(freeze['end'])):
        raise Refused('續跑稽核要涵蓋本次停止後的獨立讀回，且在同一凍結窗口')
    evidence = pinned_json(inflight.parent / 'resume-audit.json', resume['auditEvidenceSha256'])
    if (evidence.get('inflightSha256') != resume['inflightSha256']
            or evidence.get('owner') != freeze['owner'] or evidence.get('inFlightRequests') != 0
            or evidence.get('auditThrough') != resume['auditThrough']
            or evidence.get('controlsStayedInForce') is not True):
        raise Refused('主責稽核收據未證明同一批凍結連續且已無在途請求')


def utc_stamp(value):
    return value.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def deliver(pack, approved, manifest, github, destination_for=storage_destination,
            now=lambda: datetime.now(timezone.utc), *, verify_only=False, resume=None):
    files = manifest['files']
    freeze = approved['freeze']
    end = freeze_time(freeze['end'])
    cutoff = end - timedelta(seconds=CLOSEOUT_SECONDS)
    closeout_budget = lambda: endpoint_budget(end, now)
    upload_budget = lambda: endpoint_budget(cutoff, now, UploadCutoff)
    hold = pack / 'delivery.hold.json'
    inflight = pack / 'delivery.inflight.json'
    lock_path = pack / 'delivery.lock'
    if verify_only:
        lock_context = regular_file(lock_path) if os.path.lexists(lock_path) else nullcontext()
    else:
        lock_context = os.fdopen(os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600))
    with lock_context as lock:
        if lock is not None:
            mode = fcntl.LOCK_SH if verify_only else fcntl.LOCK_EX
            fcntl.flock(lock, mode | fcntl.LOCK_NB)
        if os.path.lexists(hold) and not verify_only:
            raise Refused('此批已有停止收據，交主責查核，禁止重傳')

        def record_stop(error, closeout=None):
            if verify_only:
                return
            paused = isinstance(error, ObservationUnavailable)
            receipt = pack / f'delivery.pause-{uuid4().hex}.json' if paused else hold
            write_receipt(receipt, {'status': 'PAUSED' if paused else 'HOLD', 'reason': str(error),
                                     'time': now().isoformat(), 'repoId': approved['githubId'],
                                     'releaseId': approved['releaseId'], 'closeout': closeout})

        def observe(budget):
            check_freeze(approved, now)
            github.snapshot(approved, budget)
            budget()

        def check_storage():
            if destination_for(approved) != destination:
                raise Refused('加密出口在出件時變動')

        def preflight():
            github.verify_identities(approved, closeout_budget)
            observe(closeout_budget)
            return github.assets(approved, timeout=closeout_budget())

        def readback(assets):
            return {
                'githubRepo': approved['githubRepo'], 'githubId': approved['githubId'],
                'releaseId': approved['releaseId'], 'tag': approved['tag'], 'storagePath': str(destination),
                'githubAssets': {
                    name: {**files[name], 'id': assets[name]['id']} for name in A_FILES
                    if remote_present(assets, name, files[name])
                },
                'ciphertextFiles': {name: files[name] for name in B_FILES
                                    if file_present(destination / name, files[name])},
                'unsettledUploadSha256': fingerprint(inflight)['sha256'] if os.path.lexists(inflight) else None,
                'verifiedAt': now().isoformat(),
            }

        destination = destination_for(approved)
        for name in FILES:
            if not file_present(pack / name, files[name]):
                raise Refused(f'本批封包缺件 {name}')
        try:
            assets = preflight()
        except Refused as error:
            record_stop(error)
            raise
        seen = readback(assets)
        if verify_only:
            observe(closeout_budget)
            return {'status': 'READ_ONLY', **seen}
        if os.path.lexists(inflight):
            validate_resume(inflight, approved, resume, now)
            # 保留原在途收據。續跑前先完成兩端讀回和當次原生稽核。
            inflight.rename(pack / f'delivery.reconciled-{uuid4().hex}.json')
            sync_directory(pack)

        for name in B_FILES:
            deliver_ciphertext(pack / name, destination / name, files[name], check_storage)
        for name in A_FILES:
            try:
                assets = github.assets(approved, timeout=closeout_budget())
            except ObservationUnavailable as error:
                record_stop(error)
                raise
            if remote_present(assets, name, files[name]):
                continue
            with regular_file(pack / name) as payload:
                if fingerprint_stream(payload) != files[name]:
                    raise Refused(f'本批封包內容已變 {name}')
                try:
                    observe(upload_budget)
                    write_receipt(inflight, {'asset': name, 'startedAt': utc_stamp(now())})
                    result = watch_upload(github, approved, pack / name, payload.fileno(),
                                          lock.fileno(), lambda: observe(upload_budget), upload_budget)
                    observe(closeout_budget)
                    assets = github.assets(approved, timeout=closeout_budget())
                    exists = remote_present(assets, name, files[name])
                    if not exists:
                        raise ObservationUnavailable(f'{name} 已嘗試送件，尚未確認是否已送達')
                    inflight.unlink()
                    sync_directory(pack)
                except UploadCutoff as error:
                    # 已停止上傳，保留最後 30 秒給純讀回；不因讀回成功而解除 HOLD。
                    try:
                        closeout = {'status': 'READ_ONLY', **readback(preflight())}
                        observe(closeout_budget)
                    except (OSError, Refused, KeyError, TypeError) as unavailable:
                        closeout = {'status': 'UNKNOWN', 'reason': str(unavailable)}
                    record_stop(error, closeout)
                    raise
                except (Refused, KeyboardInterrupt) as error:
                    # 使用者中斷時收據沿用，仍須先查凍結視窗及已送達項。
                    if isinstance(error, Refused):
                        record_stop(error)
                    raise
            if result:
                raise Refused(f'{name} 上傳未正常完成。續跑先重查兩端，再補缺件')
        try:
            assets = github.assets(approved, timeout=closeout_budget())
            check_storage()
            seen = readback(assets)
            observe(closeout_budget)
        except Refused as error:
            record_stop(error)
            raise
        if set(seen['githubAssets']) != set(A_FILES) or set(seen['ciphertextFiles']) != set(B_FILES):
            raise Refused('目的地最終讀回缺件')
        return {'status': 'PASS', **seen}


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


def github_client():
    upload_env = dict(os.environ)
    audit_token = upload_env.pop('RETENTION_AUDIT_TOKEN', None)
    if not audit_token or not upload_env.get('GH_TOKEN'):
        raise Refused('需以具名秘密注入兩組不同權限的 GitHub 認證')
    upload_env.pop('GITHUB_TOKEN', None)
    return GitHub({**upload_env, 'GH_TOKEN': audit_token}, upload_env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='action', required=True)
    for action in ('pin-renderer', 'verify-renderer', 'check-restored'):
        command = subs.add_parser(action)
        for option in ('repo', 'root' if action == 'check-restored' else 'state', 'renderer', 'receipt'):
            command.add_argument('--' + option, type=Path, required=True)
        command.add_argument('--commit', required=True)
        command.add_argument('--state-pin' if action == 'pin-renderer' else '--receipt-pin', required=True)
    for action in ('pin-transport', 'verify-delivery', 'deliver'):
        command = subs.add_parser(action)
        command.add_argument('--pack', type=Path, required=True)
        command.add_argument('--delivery-pin', required=True)
        if action == 'pin-transport':
            command.add_argument('--renderer-pin', required=True)
        else:
            command.add_argument('--transport-pin', required=True)
            if action == 'deliver':
                command.add_argument('--resume-pin')
    args = parser.parse_args()
    try:
        if args.action == 'pin-renderer':
            print(write_receipt(args.receipt, renderer_receipt(
                args.repo, args.commit, args.state, args.state_pin, args.renderer)))
        elif args.action == 'verify-renderer':
            verify_renderer(args.repo, args.receipt, args.receipt_pin, args.state, args.renderer, args.commit)
            print('PASS：renderer commit、renderer SHA-256、state SHA-256 一致')
        elif args.action == 'check-restored':
            check_restored(args.repo, args.receipt, args.receipt_pin, args.root, args.renderer, args.commit)
        else:
            pack = args.pack.resolve(strict=True)
            approved = approval_fields(pinned_json(pack / 'delivery.approved.json', args.delivery_pin))
            if args.action == 'pin-transport':
                print(write_receipt(pack / 'transport.json', transport_manifest(pack, args.delivery_pin, args.renderer_pin)))
            else:
                manifest = pinned_json(pack / 'transport.json', args.transport_pin)
                check_transport(manifest)
                if manifest.get('deliveryApprovalSha256') != args.delivery_pin:
                    raise Refused('封包與目的地核准收據未配對')
                pinned_json(pack / 'renderer.json', manifest['rendererReceiptSha256'])
                verify_freeze_evidence(pack, approved)
                # SIGTERM 走與 Ctrl-C 相同的收尾，讓子程序停止並執行最後讀回。
                signal.signal(signal.SIGTERM, signal.default_int_handler)
                resume_pin = getattr(args, 'resume_pin', None)
                resume = pinned_json(pack / 'resume.approved.json', resume_pin) if resume_pin else None
                readback = deliver(pack, approved, manifest, github_client(),
                                   verify_only=args.action == 'verify-delivery', resume=resume)
                print(json.dumps(readback, ensure_ascii=False))
    except KeyboardInterrupt:
        parser.exit(130, '保全中斷。保留同一批次，下次先核驗兩端。\n')
    except (ValueError, OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'保全停止：{exc}\n')


if __name__ == '__main__':
    main()
