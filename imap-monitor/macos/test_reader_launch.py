#!/usr/bin/env python3
"""OPS-53 reader 續段：macOS 啟動邊界的離線測試；只用合成資料，不碰真實卷、資料或鎖。

先在 `imap-monitor/macos/upstream` 跑 `npm ci --ignore-scripts`，再跑
`python3 -B imap-monitor/macos/test_reader_launch.py`。

- UpstreamPin／ProgramTree／Layout／ReadScope／LaunchArguments：可攜（macOS、Linux）。ProgramTree 要
  執行所有權的檔案系統（輸出 `[ProgramTree fs]`），否則 skip。
- MacOSSandbox：macOS 才跑；真 sandbox-exec 套服務與 worker 規則，越權動作得 EPERM；sandbox
  自我檢查在缺 lock 規則時拒絕。
- DiskImageReader：設 OPS53_DISK_IMAGE=1 才跑；把程式樹複製到暫存（執行所有權的 APFS）目錄，
  以暫存 APFS 映像當來源卷，經 `reader_launch.py` 真啟動。
- ApprovedProgramTree／HaRecordLocation／ApprovedLayoutReader（安裝相容，HA 12/3 15:0x）：已核准 SSD 程式樹要
  工作目錄在 noowners 掛載的 `/Volumes/JCV-Projects`（OPS53_NOOWNERS_WORK，預設 worktree 的 `.tmp/OPS-53/install-compat/noowners`）；
  HA 記錄與 socket 目錄要 TMPDIR 在執行所有權的 APFS（例如 SSD 上的映像）。都用合成位置與合成 home。
"""
import base64
import ctypes
import errno
import fcntl
import hashlib
import json
import os
import plistlib
import pwd
import selectors
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import reader_bootstrap as boot  # noqa: E402
import reader_boundary as rb  # noqa: E402
import reader_client  # noqa: E402
import reader_launch as rl  # noqa: E402

FIXTURE = HERE / 'reader_port_fixture.mjs'
SANDBOX = '/usr/bin/sandbox-exec'
HDIUTIL = '/usr/bin/hdiutil'
NODE = shutil.which('node')
NODE = os.path.realpath(NODE) if NODE else None
ME = os.geteuid()
TRUSTED = (0, ME)  # fixture 由本身分擁有；正式信任集合由安裝卡決定
RELEASE_ID = '20261022-1930-0a1b2c3d'
ATTEMPT = '00000000-0000-4000-a000-000000000001'
ROOT_REL, SITE_REL = 'producer', 'site'
LOGICAL = '/var/lib/jcv-imap'
PERL = '/usr/bin/perl'
CLEAN = ['/usr/bin/env', '-i', 'PATH=/usr/bin:/bin', 'LANG=C']  # 正式入口前的環境（同核准的 LaunchAgent）
CLT_PYTHON = '/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/Resources/Python.app/Contents/MacOS/Python'


def node_ready():
    return NODE is not None and (rl.UPSTREAM / 'node_modules').is_dir()


def sha_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fingerprint(root):
    rows = {}
    for path in sorted(Path(root).rglob('*')):
        info = os.lstat(path)
        row = [stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode), info.st_ino, info.st_mtime_ns, info.st_ctime_ns]
        if stat.S_ISREG(info.st_mode):
            row.append(hashlib.sha256(path.read_bytes()).hexdigest())
        elif stat.S_ISLNK(info.st_mode):
            row.append(os.readlink(path))
        rows[str(path.relative_to(root))] = row
    return rows


def write_fixture(volume, logical=LOGICAL):
    out = subprocess.run([NODE, str(FIXTURE), 'write', str(volume / ROOT_REL), str(volume / SITE_REL), logical],
                         check=True, capture_output=True, timeout=60)
    result = json.loads(out.stdout)
    return {k: base64.b64decode(v) for k, v in result['expected'].items()}, result['outside']


def fixed_umask(test):
    previous = os.umask(0o022)
    test.addCleanup(os.umask, previous)


def enforced(path):
    descriptor = os.open(path, rb.DIRECTORY_FLAGS)
    try:
        return rb.ownership_semantics(descriptor)
    finally:
        os.close(descriptor)


def make_approved(base, socket_dir, program_root, program_digest, invocation, change=None, items=None,
                  plist_change=None, bootstrap_sha='0' * 64, reclaim_plist_change=None, ha_change=None, ha=True):
    """隔離的合成核准設定（只給測試用）：在暫存目錄裡模擬「root 保管的設定目錄」與「LaunchAgents 目錄」。
    測試以 use_approved() 把程式裡寫死的位置與保管者暫時指到這裡（不經參數）；正式設定由 HA 驗收後產生。
    invocation 是 launcher 實際收到的參數；LaunchAgent 的 ProgramArguments 是完整的入口鏈。回傳設定位置。"""
    base = Path(base)
    config_dir, agents_dir = base / 'config', base / 'agents'
    for directory in (base, config_dir, agents_dir):
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o755)
    label, reclaim_label = 'test.ops53.reader', 'test.ops53.reader-reclaim'
    program = [*rl.entry_prefix(program_root), *invocation, '--bootstrap-sha256', bootstrap_sha]
    agent = {'Label': label, 'ProgramArguments': program, 'RunAtLoad': True}
    agent.update(plist_change or {})
    plist_bytes = plistlib.dumps(agent)
    (agents_dir / f'{label}.plist').write_bytes(plist_bytes)
    os.chmod(agents_dir / f'{label}.plist', 0o644)
    reclaim_agent = {'Label': reclaim_label, 'ProgramArguments': program + ['--reclaim']}
    reclaim_agent.update(reclaim_plist_change or {})
    reclaim_bytes = plistlib.dumps(reclaim_agent)
    (agents_dir / f'{reclaim_label}.plist').write_bytes(reclaim_bytes)
    os.chmod(agents_dir / f'{reclaim_label}.plist', 0o644)
    socket_dir = str(socket_dir)
    record = {'schema': rl.APPROVED_SCHEMA, 'account': {'uid': ME, 'name': pwd.getpwuid(ME).pw_name},
              'launchAgent': {'label': label, 'plistSha256': hashlib.sha256(plist_bytes).hexdigest(),
                              'programArguments': program},
              'socketDir': socket_dir, 'endpoint': f'{socket_dir}/reader.sock', 'lock': f'{socket_dir}/reader.sock.lock',
              'programDigest': program_digest,
              'maintenance': [{'name': rl.RECLAIM_ENTRY, 'label': reclaim_label,
                               'plistSha256': hashlib.sha256(reclaim_bytes).hexdigest(),
                               'programArguments': program + ['--reclaim']}],
              'acceptance': items or {name: 'pass' for name in rl.ACCEPTANCE_ITEMS},
              'acceptedBy': 'synthetic-fixture', 'acceptedAt': '2026-12-01T00:00:00+0800'}
    record.update(change or {})
    config = config_dir / 'approved.json'
    config.write_bytes(json.dumps(record, sort_keys=True).encode())
    os.chmod(config, 0o644)
    # 合成的 HA 人工驗收記錄（只給測試用；正式記錄只由 HA 人工寫入）：在合成 home 的
    # .local/state/jcv-ops-reader（核准帳號、0700）下，核准帳號擁有、0600。不碰真人 home。
    home = make_synthetic_home(base / 'home')
    ha_path = Path(rl.ha_record_path(str(home)))
    if ha:
        write_ha_record(ha_path, synthetic_ha_record(label, hashlib.sha256(plist_bytes).hexdigest(), reclaim_label,
                                                     hashlib.sha256(reclaim_bytes).hexdigest(), program_digest,
                                                     ha_change))
    return {'config': str(config), 'agents': str(agents_dir), 'owners': sorted({0, ME}), 'label': label,
            'ha': str(ha_path), 'home': str(home), 'plistSha': hashlib.sha256(plist_bytes).hexdigest(),
            'reclaimPlistSha': hashlib.sha256(reclaim_bytes).hexdigest(), 'reclaimLabel': reclaim_label,
            'program': program, 'account': pwd.getpwuid(ME).pw_name,
            'programs': {label: program, reclaim_label: program + ['--reclaim']}}


def make_synthetic_home(parent, account=None):
    """合成的核准帳號 home（只給測試用）：<parent>/<帳號>/.local/state/jcv-ops-reader，home 與中間層 0755、
    狀態根 0700，都由本身分擁有。回傳 home。"""
    home = Path(parent) / (account or pwd.getpwuid(ME).pw_name)
    state = home.joinpath(*rl.HA_STATE_PARTS)
    state.mkdir(parents=True, exist_ok=True)
    for directory in (Path(parent), home, home / '.local', home / '.local/state'):
        os.chmod(directory, 0o755)
    os.chmod(state, 0o700)
    return Path(os.path.realpath(home))


def synthetic_ha_record(label, plist_sha, reclaim_label, reclaim_sha, program_digest, change=None):
    record = {'schema': rl.HA_SCHEMA, 'account': pwd.getpwuid(ME).pw_name,
              'service': {'label': label, 'plistSha256': plist_sha},
              'reclaim': {'label': reclaim_label, 'plistSha256': reclaim_sha},
              'programDigest': program_digest, 'checks': {name: 'pass' for name in rl.HA_CHECKS},
              'checkedAt': '2026-12-01T12:00:00+08:00', 'checkedBy': 'synthetic-fixture'}
    record.update(change or {})
    return record


def write_ha_record(path, record, mode=0o600):
    path = Path(path)
    if path.exists() or path.is_symlink():
        path.unlink()
    path.write_bytes(json.dumps(record, sort_keys=True).encode() if isinstance(record, dict) else record)
    os.chmod(path, mode)


def launch_job_text(label, uid, program, pid, path=None, kind='LaunchAgent', state='running', extra=''):
    """合成的 `launchctl print gui/<uid>/<label>` 輸出（格式取自本機唯讀查詢的實際樣式）。"""
    arguments = ''.join(f'\t\t{item}\n' for item in program)
    return (f'gui/{uid}/{label} = {{\n\tactive count = 1\n\tpath = {path or rl.LAUNCH_AGENTS_DIR + "/" + label + ".plist"}\n'
            f'\ttype = {kind}\n\tstate = {state}\n\n\tprogram = {program[0]}\n\targuments = {{\n{arguments}\t}}\n\n'
            f'\tenvironment = {{\n\t\tXPC_SERVICE_NAME => {label}\n\t}}\n\n\tdomain = gui/{uid} [100002]\n'
            f'\tpid = {pid}\n{extra}\tresource coalition = {{\n\t\tID = 1\n\t\tstate = active\n\t}}\n}}\n')


ORIGINAL_QUERY, ORIGINAL_IDENTITY = rl.query_launch_job, rl.process_identity
ORIGINAL_APPROVED_HOME = rl.approved_home


def record_pipe(test):
    """測試用的紀錄通道，與 start_record_relay 相同的介面：非阻塞寫入端、送達回報的讀取端；由一個執行緒扮演
    中繼（每收到一行就記下並回報 '.'）。回傳收到的紀錄清單。"""
    r, w = os.pipe()
    ack_r, ack_w = os.pipe()
    os.set_blocking(w, False)
    os.set_blocking(ack_r, False)
    lines = []

    def relay():
        pending = b''
        while True:
            block = os.read(r, 65536)
            if not block:
                break
            pending += block
            while b'\n' in pending:
                line, pending = pending.split(b'\n', 1)
                lines.append(line.decode())
                os.write(ack_w, b'.')
        os.close(r)
        os.close(ack_w)
    worker = threading.Thread(target=relay, daemon=True)
    worker.start()
    saved = (rl.RECORD_FD, rl.RECORD_ACK, rl.RELAY, dict(rl.RECORD_COUNTERS))
    rl.RECORD_FD, rl.RECORD_ACK, rl.RELAY = w, ack_r, None
    rl.RECORD_COUNTERS.update(sent=0, acked=0, failed=False, unconfirmed=0)

    def restore():
        for fd in (rl.RECORD_FD, rl.RECORD_ACK):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        worker.join(2)
        rl.RECORD_FD, rl.RECORD_ACK, rl.RELAY = saved[:3]
        rl.RECORD_COUNTERS.clear()
        rl.RECORD_COUNTERS.update(saved[3])
    test.addCleanup(restore)
    return lines


def drain(fd):
    data = b''
    while True:
        try:
            block = os.read(fd, 65536)
        except BlockingIOError:
            return data
        if not block:
            return data
        data += block
SEAMS = ('APPROVED_CONFIG', 'LAUNCH_AGENTS_DIR', 'APPROVED_OWNERS', 'APPROVED_ACCOUNT', 'query_launch_job',
         'process_identity', 'approved_home', 'HA_ABOVE_HOME_OWNERS')


def use_approved(test, location):
    """在本測試行程內，把寫死的核准設定位置、保管者、核准帳號，以及 launchd 查詢與行程身分，暫時指向合成 fixture
    （不是參數；正式入口沒有這條路）。合成的 launchd 紀錄說「本行程就是核准 LaunchAgent 啟動的工作」。"""
    saved = {name: getattr(rl, name) for name in SEAMS}
    rl.APPROVED_CONFIG, rl.LAUNCH_AGENTS_DIR = location['config'], location['agents']
    rl.APPROVED_OWNERS = frozenset(location['owners'])
    rl.APPROVED_ACCOUNT = location['account']
    rl.process_identity = lambda: (os.getpid(), 1)
    rl.query_launch_job = lambda label, uid: launch_job_text(label, uid, location['programs'][label], os.getpid())
    # 合成 home 下的 HA 人工驗收記錄（同樣只在本測試行程內）；home 以上各層在暫存區由本身分擁有
    rl.approved_home = lambda uid: location['home']
    rl.HA_ABOVE_HOME_OWNERS = frozenset(location['owners'])
    test.addCleanup(lambda: [setattr(rl, name, value) for name, value in saved.items()])


def acceptance_state(test, base, endpoint_dir, digest='0' * 64):
    """EndpointPremise／SupervisorHandover 用：核准設定指向合成 fixture，回傳已核對的 state 片段。"""
    invocation = ['--socket-dir', str(endpoint_dir), '--program-digest', digest]
    location = make_approved(Path(base) / 'approved', endpoint_dir, HERE, digest, invocation)
    use_approved(test, location)
    args = SimpleNamespace(socket_dir=str(endpoint_dir), program_digest=digest, invocation=invocation)
    check = (args, str(HERE))
    return {'acceptance': rl.verify_acceptance(*check), 'acceptanceCheck': check}


class Codes:
    def assertCode(self, code, function, *args, **kwargs):
        with self.assertRaises(rb.BoundaryError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)


# ---- 上游釘選 -------------------------------------------------------------------

@unittest.skipUnless(node_ready(), 'run npm ci --ignore-scripts in imap-monitor/macos/upstream first')
class UpstreamPin(Codes, unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-pin-')))
        self.addCleanup(shutil.rmtree, self.base, True)

    def copy(self):
        target = self.base / 'upstream'
        shutil.copytree(rl.UPSTREAM, target, symlinks=True)
        return target

    def test_pinned_sources_and_installed_dependencies_match_the_manifest(self):
        self.assertEqual(rl.verify_upstream(), {
            'manifestSha256': '4c7b1fbd058536809be1adbd21751fb115f150d6c5b2eda0328db5a4262cb8e5',
            'release': 'a9eb8d72f4e86b0e736f71a8eff06c431d543d7d4561d5a64917cd17ad36e7ae', 'files': 17, 'nodeModules': 537})
        lock = json.loads((rl.UPSTREAM / 'package-lock.json').read_text())
        pin = json.loads((rl.UPSTREAM / 'PIN.json').read_text())
        for name, entry in pin['npm'].items():
            locked = lock['packages']['node_modules/' + name]
            self.assertEqual((locked['version'], locked['integrity'], locked['resolved']),
                             (entry['version'], entry['integrity'], entry['resolved']))

    def test_source_byte_change_symlink_and_missing_file_are_refused(self):
        target = self.copy()
        entry = target / 'scripts/imap/monitor-reader.mjs'
        os.chmod(entry, 0o644)
        entry.write_bytes(entry.read_bytes() + b'\n')
        self.assertCode('upstream_drift', rl.verify_upstream, target)
        entry.unlink()
        os.symlink(rl.UPSTREAM / 'scripts/imap/monitor-reader.mjs', entry)
        self.assertCode('upstream_drift', rl.verify_upstream, target)
        entry.unlink()
        self.assertCode('upstream_drift', rl.verify_upstream, target)

    def test_dependency_drift_extra_file_and_missing_tree_are_refused(self):
        target = self.copy()
        rl.verify_upstream(target)
        extra = target / 'node_modules/ajv/extra.js'
        extra.write_text('// extra\n')
        self.assertCode('upstream_dependencies_drift', rl.verify_upstream, target)
        extra.unlink()
        changed = target / 'node_modules/fast-uri/package.json'
        changed.write_bytes(changed.read_bytes() + b' ')
        self.assertCode('upstream_dependencies_drift', rl.verify_upstream, target)
        shutil.rmtree(target / 'node_modules')
        self.assertCode('upstream_dependencies_missing', rl.verify_upstream, target)


# ---- 程式樹與 runtime ----------------------------------------------------------------

class ProgramTree(Codes, unittest.TestCase):
    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-prog-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        kind, ok = enforced(str(self.base))
        sys.stderr.write(f'\n[ProgramTree fs] type={kind} ownershipEnforced={ok}\n')
        if not ok:
            self.skipTest(f'暫存目錄所在檔案系統（{kind}）不執行所有權')
        self.tree = self.base / 'prog'
        (self.tree / 'sub').mkdir(parents=True)
        (self.tree / 'a.py').write_text('a\n')
        (self.tree / 'sub/b.mjs').write_text('b\n')

    def test_digest_covers_every_file_and_detects_any_change(self):
        first = rl.program_digest(str(self.tree), TRUSTED)
        self.assertEqual(rl.program_digest(str(self.tree), TRUSTED), first)
        (self.tree / 'sub/b.mjs').write_text('B\n')
        self.assertNotEqual(rl.program_digest(str(self.tree), TRUSTED), first)
        (self.tree / 'sub/b.mjs').write_text('b\n')
        (self.tree / 'new.txt').write_text('x')
        self.assertNotEqual(rl.program_digest(str(self.tree), TRUSTED), first)

    def test_symlink_hard_link_writable_level_and_untrusted_owner_are_refused(self):
        os.symlink('a.py', self.tree / 'link.py')
        self.assertCode('program_tree_invalid', rl.program_digest, str(self.tree), TRUSTED)
        os.unlink(self.tree / 'link.py')
        os.link(self.tree / 'a.py', self.base / 'other')
        self.assertCode('program_tree_invalid', rl.program_digest, str(self.tree), TRUSTED)
        os.unlink(self.base / 'other')
        os.chmod(self.tree / 'sub', 0o777)
        self.assertCode('program_untrusted', rl.program_digest, str(self.tree), TRUSTED)
        os.chmod(self.tree / 'sub', 0o755)
        os.chmod(self.tree / 'a.py', 0o666)
        self.assertCode('program_untrusted', rl.program_digest, str(self.tree), TRUSTED)
        os.chmod(self.tree / 'a.py', 0o644)
        if ME != 0:
            self.assertCode('program_untrusted', rl.program_digest, str(self.tree), (0,))

    def test_runtime_must_be_trusted_and_match_its_digest(self):
        runtime = self.tree / 'bin'
        runtime.mkdir()
        binary = runtime / 'node'
        binary.write_bytes(b'#!/bin/sh\n')
        os.chmod(binary, 0o755)
        digest = sha_file(binary)
        self.assertEqual(rl.verify_executable(str(binary), digest, TRUSTED), str(binary))
        self.assertCode('runtime_digest_mismatch', rl.verify_executable, str(binary), '0' * 64, TRUSTED)
        os.symlink('node', runtime / 'alias')
        self.assertCode('runtime_invalid', rl.verify_executable, str(runtime / 'alias'), digest, TRUSTED)
        os.chmod(runtime, 0o777)
        self.assertCode('runtime_untrusted', rl.verify_executable, str(binary), digest, TRUSTED)


class Bootstrap(Codes, unittest.TestCase):
    """reader_bootstrap.py：只用標準庫、先驗後執行。"""

    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-boot-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        if not enforced(str(self.base))[1]:
            self.skipTest('暫存目錄所在檔案系統不執行所有權')

    def test_bootstrap_refuses_runtime_symlinks_that_leave_the_tree(self):
        prefix = self.base / 'rt'
        prefix.mkdir()
        os.symlink('/etc/hosts', prefix / 'outside')
        with self.assertRaises(boot.Refused) as caught:
            boot.runtime_digest(str(prefix), TRUSTED)
        self.assertEqual(caught.exception.code, 'runtime_symlink_outside')

    def test_bootstrap_imports_only_the_standard_library(self):
        source = (HERE / 'reader_bootstrap.py').read_text()
        imports = {line.split()[1].split('.')[0] for line in source.splitlines() if line.startswith(('import ', 'from '))}
        self.assertEqual(imports, {'ctypes', 'errno', 'hashlib', 'os', 'stat', 'sys'})

    def test_runtime_digest_allows_internal_symlinks_and_detects_changes(self):
        prefix = self.base / 'rt'
        (prefix / 'lib').mkdir(parents=True)
        (prefix / 'lib/a.py').write_text('a')
        os.symlink('lib/a.py', prefix / 'alias')
        first = boot.runtime_digest(str(prefix), TRUSTED)
        os.unlink(prefix / 'alias')
        os.symlink('lib', prefix / 'alias')
        self.assertNotEqual(boot.runtime_digest(str(prefix), TRUSTED), first)
        os.chmod(prefix / 'lib', 0o777)
        with self.assertRaises(boot.Refused) as caught:
            boot.runtime_digest(str(prefix), TRUSTED)
        self.assertEqual(caught.exception.code, 'runtime_untrusted')

    def test_bootstrap_requires_isolated_no_site_runtime_inside_the_pinned_prefix(self):
        python = rl.direct_python()
        prefix = os.path.realpath(sys.base_prefix)
        argv = ['--trusted-uid', str(ME), '--python', python, '--python-prefix', prefix, '--python-sha256', '0',
                '--python-prefix-digest', '0', '--node', '/x', '--node-sha256', '0', '--program-digest', '0']
        for flags, code in [(['-I', '-B'], 'runtime_flags'), (['-B', '-S'], 'runtime_flags')]:
            result = subprocess.run([python, *flags, str(HERE / 'reader_bootstrap.py'), *argv], capture_output=True,
                                    timeout=60, env={})
            self.assertEqual(result.stderr.decode().strip(), f'READER_LAUNCH_REFUSED {code}', flags)
        wrong = list(argv)
        wrong[wrong.index('--python-prefix') + 1] = os.path.dirname(prefix)
        result = subprocess.run([python, '-I', '-B', '-S', str(HERE / 'reader_bootstrap.py'), *wrong], capture_output=True,
                                timeout=60, env={})
        self.assertEqual(result.stderr.decode().strip(), 'READER_LAUNCH_REFUSED runtime_prefix')
        self.assertIsNone(boot.loaded_runtime_problem(prefix, [str(HERE)]) if sys.flags.no_site else None)

    def test_program_tree_with_bytecode_caches_is_refused(self):
        tree = self.base / 'prog'
        (tree / '__pycache__').mkdir(parents=True)
        (tree / 'a.py').write_text('a')
        with self.assertRaises(boot.Refused) as caught:
            boot.program_digest(str(tree), TRUSTED)
        self.assertEqual(caught.exception.code, 'program_tree_invalid')
        os.rmdir(tree / '__pycache__')
        (tree / 'a.pyc').write_bytes(b'x')
        with self.assertRaises(boot.Refused):
            boot.program_digest(str(tree), TRUSTED)

    def test_verify_refuses_when_the_running_interpreter_is_not_the_pinned_one(self):
        argv = ['--trusted-uid', str(ME), '--python', '/opt/not-this/python', '--python-prefix', '/opt/not-this',
                '--python-sha256', '0', '--python-prefix-digest', '0', '--node', '/x', '--node-sha256', '0',
                '--program-digest', '0']
        with self.assertRaises(boot.Refused) as caught:
            boot.verify(argv)
        self.assertEqual(caught.exception.code, 'runtime_not_running_python')
        self.assertEqual(boot.running_executable(), os.path.realpath(boot.running_executable()))
        for bad in [argv + ['--python', '/y'], ['--trusted-uid', '99'] + argv[2:], ['--trusted-uid', 'x'] + argv[2:]]:
            with self.assertRaises(boot.Refused):
                boot.verify(bad)


@unittest.skipUnless(os.path.exists(PERL), '需要系統 perl')
class Entry(Codes, unittest.TestCase):
    """reader_entry.pl：直譯器啟動前的入口；摘要與 bootstrap 同一演算法。"""

    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-entry-')))
        self.addCleanup(self._cleanup)
        if not enforced(str(self.base))[1]:
            self.skipTest('暫存目錄所在檔案系統不執行所有權')
        self.prefix = self.base / 'rt'
        (self.prefix / 'lib/sub').mkdir(parents=True)
        (self.prefix / 'bin').mkdir()
        (self.prefix / 'lib/a.py').write_text('a')
        (self.prefix / 'lib/sub/b.so').write_bytes(b'\x00\x01')
        os.symlink('../lib/a.py', self.prefix / 'bin/alias')

    def _cleanup(self):
        if sys.platform == 'darwin':
            subprocess.run(['/bin/chmod', '-R', '-N', str(self.base)], capture_output=True)
        shutil.rmtree(self.base, True)

    def digest(self, path):
        result = subprocess.run([PERL, str(HERE / 'reader_entry.pl'), 'digest', '--trusted-uid', '0',
                                 '--trusted-uid', str(ME), '--path', str(path)], capture_output=True, timeout=60)
        text = (result.stdout or result.stderr).decode().strip().splitlines()
        return result.returncode, text[-1] if text else ''

    def test_perl_digest_matches_the_bootstrap_digest(self):
        self.assertEqual(self.digest(self.prefix), (0, boot.runtime_digest(str(self.prefix), TRUSTED)))
        # 絕對路徑的 symlink：以它本身的目標判定（在樹內即接受，兩邊摘要相同）。
        os.symlink(str(self.prefix / 'lib/a.py'), self.prefix / 'bin/absolute')
        self.assertEqual(self.digest(self.prefix), (0, boot.runtime_digest(str(self.prefix), TRUSTED)))

    def test_unreadable_entries_cannot_prove_acl_absence_and_are_refused(self):
        if ME == 0:
            self.skipTest('root 不受目錄權限限制')
        locked = self.prefix / 'lib/locked'
        locked.mkdir()
        os.chmod(locked, 0o000)
        self.addCleanup(os.chmod, locked, 0o755)
        code, message = self.digest(self.prefix)
        self.assertEqual((code, message), (2, 'READER_LAUNCH_REFUSED runtime_untrusted'))
        with self.assertRaises(boot.Refused):
            boot.runtime_digest(str(self.prefix), TRUSTED)

    def test_symlink_targets_outside_the_tree_or_missing_are_refused_by_both(self):
        for target in ['/etc/hosts', '../../outside', 'missing']:
            os.unlink(self.prefix / 'bin/alias')
            os.symlink(target, self.prefix / 'bin/alias')
            self.assertEqual(self.digest(self.prefix), (2, 'READER_LAUNCH_REFUSED runtime_symlink_outside'), target)
            with self.assertRaises(boot.Refused) as caught:
                boot.runtime_digest(str(self.prefix), TRUSTED)
            self.assertEqual(caught.exception.code, 'runtime_symlink_outside')

    def test_writable_entries_and_untrusted_owners_are_refused(self):
        os.chmod(self.prefix / 'lib/a.py', 0o666)
        self.assertEqual(self.digest(self.prefix), (2, 'READER_LAUNCH_REFUSED runtime_untrusted'))
        os.chmod(self.prefix / 'lib/a.py', 0o644)
        result = subprocess.run([PERL, str(HERE / 'reader_entry.pl'), 'digest', '--trusted-uid', '0', '--path',
                                 str(self.prefix)], capture_output=True, timeout=60)
        self.assertEqual(result.stderr.decode().strip(), 'READER_LAUNCH_REFUSED runtime_untrusted')

    def test_entries_the_acl_listing_cannot_represent_exactly_are_refused(self):
        # 名稱含換行：ls 的輸出無法逐項對應走訪結果，ACL 查核覆蓋無法證明，拒絕。
        (self.prefix / 'lib/odd\nname').write_text('x')
        self.assertEqual(self.digest(self.prefix), (2, 'READER_LAUNCH_REFUSED runtime_untrusted'))

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS ACL（chmod +a）')
    def test_extended_acl_is_refused_by_both_even_when_xattrs_hide_the_plus_sign(self):
        target = self.prefix / 'lib/sub/b.so'
        subprocess.run(['/usr/bin/xattr', '-w', 'com.ops53.test', 'v', str(target)], check=True)
        subprocess.run(['/bin/chmod', '+a', 'everyone deny delete', str(target)], check=True)
        self.assertEqual(self.digest(self.prefix), (2, 'READER_LAUNCH_REFUSED runtime_untrusted'))
        with self.assertRaises(boot.Refused):
            boot.runtime_digest(str(self.prefix), TRUSTED)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS mount 選項')
    def test_file_systems_that_ignore_ownership_are_refused(self):
        options = subprocess.run(['/sbin/mount'], capture_output=True, text=True).stdout
        mount = subprocess.run(['/bin/df', '-P', str(HERE)], capture_output=True, text=True).stdout.splitlines()[-1].split(None, 5)[5]
        if f' on {mount} (' not in options or 'noowners' not in options.split(f' on {mount} (')[1].split(')')[0]:
            self.skipTest('worktree 所在卷有執行所有權（沒有 noowners 卷可驗）')
        result = subprocess.run([PERL, str(HERE / 'reader_entry.pl'), 'digest', '--trusted-uid', '0', '--trusted-uid',
                                 str(ME), '--path', str(HERE / 'upstream')], capture_output=True, timeout=60)
        self.assertEqual(result.stderr.decode().strip(), 'READER_LAUNCH_REFUSED ownership_not_enforced')

    def test_service_mode_requires_exactly_the_cleared_environment(self):
        base = [PERL, str(HERE / 'reader_entry.pl'), 'service', '--trusted-uid', '0']
        for env in [{'PATH': '/usr/bin:/bin', 'LANG': 'C', 'PERL5OPT': ''}, {'PATH': '/usr/bin:/bin'},
                    {'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C'}, {'PATH': '/usr/bin:/bin', 'LANG': 'C', 'HOME': '/'}]:
            result = subprocess.run(base, capture_output=True, timeout=60, env=env)
            self.assertEqual((result.returncode, result.stderr.decode().strip()),
                             (2, 'READER_LAUNCH_REFUSED environment_not_clean'), env)
        result = subprocess.run([*CLEAN, *base], capture_output=True, timeout=60)
        self.assertNotEqual(result.stderr.decode().strip(), 'READER_LAUNCH_REFUSED environment_not_clean')

    def test_service_mode_refuses_before_running_python_when_pins_do_not_match(self):
        python = os.path.realpath(sys.executable)
        result = subprocess.run([*CLEAN, PERL, str(HERE / 'reader_entry.pl'), 'service', '--trusted-uid', '0', '--trusted-uid',
                                 str(ME), '--python', python, '--python-prefix', '/nonexistent', '--python-sha256', '0',
                                 '--python-prefix-digest', '0', '--bootstrap-sha256', '0'], capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 2)
        self.assertTrue(result.stderr.decode().startswith('READER_LAUNCH_REFUSED '), result.stderr)
        for argv in [['nonsense'], ['service', '--trusted-uid', '99'], ['client', '--trusted-uid', 'x', '--']]:
            result = subprocess.run([PERL, str(HERE / 'reader_entry.pl'), *argv], capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 2, argv)


def macho(dependencies, rpaths=(), fat=False, environment=(), dylinker=None, extra_slice=None, subtype=0,
          fat_subtype=None):
    """合成最小的 64-bit Mach-O（LC_LOAD_DYLIB／LC_RPATH／LC_DYLD_ENVIRONMENT／LC_LOAD_DYLINKER），驗入口的判讀。
    extra_slice：fat 檔的第二個 slice（同樣格式的 kwargs）。"""
    import struct
    commands = b''
    entries = [(0xc, d) for d in dependencies] + [(0x8000001c, r) for r in rpaths] + [(0x27, e) for e in environment]
    if dylinker:
        entries.append((0xe, dylinker))
    for kind, text in entries:
        name = text.encode() + b'\0'
        header = 24 if kind == 0xc else 12
        size = (header + len(name) + 7) // 8 * 8
        if kind == 0xc:
            body = struct.pack('<IIIIII', kind, size, header, 2, 0x10000, 0x10000)
        else:
            body = struct.pack('<III', kind, size, header)
        commands += (body + name).ljust(size, b'\0')
    count = len(entries)
    thin = struct.pack('<IIIIIIII', 0xfeedfacf, 0x0100000c, subtype, 6, count, len(commands), 0, 0) + commands
    if not fat and extra_slice is None:
        return thin
    slices = [thin] + ([macho(**extra_slice)] if extra_slice is not None else [])
    header = struct.pack('>II', 0xcafebabe, len(slices))
    body, offset = b'', 4096
    for item in slices:
        header += struct.pack('>IIIII', 0x0100000c, subtype if fat_subtype is None else fat_subtype, offset, len(item), 12)
        body += item.ljust(4096, b'\0')
        offset += 4096
    return header.ljust(4096, b'\0') + body


@unittest.skipUnless(os.path.exists(PERL), '需要系統 perl')
class EntryDependencies(Codes, unittest.TestCase):
    """exec 前封閉 runtime 的載入相依：每個 Mach-O 相依都要解析到樹內檔案或系統封存卷。"""

    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-dep-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        if not enforced(str(self.base))[1]:
            self.skipTest('暫存目錄所在檔案系統不執行所有權')
        self.prefix = self.base / 'rt'
        (self.prefix / 'bin').mkdir(parents=True)
        (self.prefix / 'lib').mkdir()
        (self.prefix / 'lib/libok.dylib').write_bytes(macho(['/usr/lib/libSystem.B.dylib']))
        self.python = self.prefix / 'bin/python'

    def check(self, dependencies, rpaths=(), fat=False):
        self.python.write_bytes(macho(dependencies, rpaths, fat))
        result = subprocess.run([PERL, str(HERE / 'reader_entry.pl'), 'digest', '--trusted-uid', '0', '--trusted-uid',
                                 str(ME), '--path', str(self.prefix), '--python', str(self.python)],
                                capture_output=True, timeout=60)
        return result.returncode, (result.stdout or result.stderr).decode().strip().splitlines()[-1]

    def test_dependencies_inside_the_tree_or_on_the_sealed_system_volume_are_accepted(self):
        for case in [(['/usr/lib/libSystem.B.dylib', '/System/Library/Frameworks/CoreFoundation.framework/Versions/A/CoreFoundation'],),
                     (['@executable_path/../lib/libok.dylib'],), (['@loader_path/../lib/libok.dylib'],),
                     (['@executable_path/../lib/libok.dylib'], (), True)]:
            code, output = self.check(*case)
            self.assertEqual(code, 0, (case, output))

    def test_dependencies_outside_the_tree_or_unresolvable_are_refused(self):
        for case in [(['/usr/local/lib/libevil.dylib'],), (['/opt/homebrew/lib/libx.dylib'],),
                     (['@executable_path/../../outside.dylib'],), (['@rpath/libok.dylib'],),
                     (['@rpath/libok.dylib'], ['/usr/local/lib']), (['@executable_path/../lib/missing.dylib'],),
                     (['/usr/lib/../local/lib/libx.dylib'],)]:
            code, output = self.check(*case)
            self.assertEqual(code, 2, case)
            self.assertIn(output, {'READER_LAUNCH_REFUSED runtime_dependency_outside',
                                   'READER_LAUNCH_REFUSED runtime_symlink_outside',
                                   'READER_LAUNCH_REFUSED runtime_rpath_present'}, case)

    def test_any_runpath_or_rpath_dependency_is_refused(self):
        # 固定 runtime 不需要 runpath：任何 LC_RPATH（即使指向樹內、即使用不到）或 @rpath 相依都拒絕，
        # 這樣就不必模擬依賴鏈上的 runpath 搜尋。
        for dependencies, rpaths in [(['/usr/lib/libSystem.B.dylib'], ['@executable_path/../lib']),
                                     (['@rpath/libok.dylib'], ['@executable_path/../lib']),
                                     (['@rpath/libok.dylib'], [])]:
            self.assertEqual(self.check(dependencies, rpaths), (2, 'READER_LAUNCH_REFUSED runtime_rpath_present'))

    def test_every_architecture_is_checked(self):
        # fat 檔的第二個 slice 才有問題：一樣拒絕。
        for extra, code in [({'dependencies': ['/usr/lib/libSystem.B.dylib'], 'rpaths': ['@executable_path/../lib']}, 'runtime_rpath_present'),
                            ({'dependencies': ['/usr/local/lib/libx.dylib']}, 'runtime_dependency_outside'),
                            ({'dependencies': [], 'environment': ['DYLD_INSERT_LIBRARIES=/tmp/x.dylib']}, 'runtime_dyld_environment')]:
            self.python.write_bytes(macho(['/usr/lib/libSystem.B.dylib'], extra_slice=extra))
            result = subprocess.run([PERL, str(HERE / 'reader_entry.pl'), 'digest', '--trusted-uid', '0', '--trusted-uid',
                                     str(ME), '--path', str(self.prefix), '--python', str(self.python)],
                                    capture_output=True, timeout=60)
            self.assertEqual(result.stderr.decode().strip().splitlines()[-1], f'READER_LAUNCH_REFUSED {code}', extra)

    def test_dyld_environment_and_foreign_dylinker_are_refused(self):
        self.python.write_bytes(macho(['/usr/lib/libSystem.B.dylib'], environment=['DYLD_LIBRARY_PATH=/usr/local/lib']))
        result = subprocess.run([PERL, str(HERE / 'reader_entry.pl'), 'digest', '--trusted-uid', '0', '--trusted-uid',
                                 str(ME), '--path', str(self.prefix), '--python', str(self.python)], capture_output=True, timeout=60)
        self.assertEqual(result.stderr.decode().strip().splitlines()[-1], 'READER_LAUNCH_REFUSED runtime_dyld_environment')
        self.python.write_bytes(macho(['/usr/lib/libSystem.B.dylib'], dylinker='/usr/local/lib/dyld'))
        result = subprocess.run([PERL, str(HERE / 'reader_entry.pl'), 'digest', '--trusted-uid', '0', '--trusted-uid',
                                 str(ME), '--path', str(self.prefix), '--python', str(self.python)], capture_output=True, timeout=60)
        self.assertEqual(result.stderr.decode().strip().splitlines()[-1], 'READER_LAUNCH_REFUSED runtime_dylinker')
        self.assertEqual(self.check(['/usr/lib/libSystem.B.dylib'])[0], 0)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS dyld shared cache')
    def test_system_dependencies_must_be_found_by_dyld(self):
        # 系統封存卷路徑若在磁碟與 shared cache 都找不到，dyld 會改找 fallback 目錄：拒絕。
        code, output = self.check(['/usr/lib/libops53-does-not-exist.dylib'])
        self.assertEqual((code, output), (2, 'READER_LAUNCH_REFUSED runtime_dependency_unverifiable'))

    def test_slice_must_be_loadable_arm64_and_match_the_fat_table(self):
        # arm64e（subtype 2）不是一般 arm64 行程可載入的 slice；fat 表記載與 slice header 不一致也拒絕。
        for data in [macho(['/usr/lib/libSystem.B.dylib'], subtype=2),
                     macho(['/usr/lib/libSystem.B.dylib'], fat=True, fat_subtype=2)]:
            self.python.write_bytes(data)
            result = subprocess.run([PERL, str(HERE / 'reader_entry.pl'), 'digest', '--trusted-uid', '0', '--trusted-uid',
                                     str(ME), '--path', str(self.prefix), '--python', str(self.python)],
                                    capture_output=True, timeout=60)
            self.assertEqual(result.stderr.decode().strip(), 'READER_LAUNCH_REFUSED runtime_architecture')
        (self.prefix / 'lib/libe.dylib').write_bytes(macho(['/usr/lib/libSystem.B.dylib'], subtype=2))
        self.assertEqual(self.check(['@executable_path/../lib/libe.dylib']), (2, 'READER_LAUNCH_REFUSED runtime_architecture'))

    def test_load_commands_must_stay_inside_their_slice(self):
        import struct
        data = bytearray(macho(['/usr/lib/libSystem.B.dylib'], fat=True))
        # 第一個 slice 的長度縮到 header＋load commands 放不下（commands 會讀到 slice 之外）
        data[8 + 12:8 + 16] = struct.pack('>I', 40)
        self.python.write_bytes(bytes(data))
        result = subprocess.run([PERL, str(HERE / 'reader_entry.pl'), 'digest', '--trusted-uid', '0', '--trusted-uid',
                                 str(ME), '--path', str(self.prefix), '--python', str(self.python)],
                                capture_output=True, timeout=60)
        self.assertEqual(result.stderr.decode().strip(), 'READER_LAUNCH_REFUSED runtime_dependency_unreadable')

    def test_load_command_structure_and_total_length_are_verified(self):
        import struct
        base = bytearray(macho(['/usr/lib/libSystem.B.dylib']))
        ncmds, sizeofcmds = struct.unpack_from('<II', base, 16)
        cmdsize = struct.unpack_from('<I', base, 32 + 4)[0]
        cases = []
        longer = bytearray(base) + b'\0' * 8   # sizeofcmds 比逐條消耗的總長多
        struct.pack_into('<I', longer, 20, sizeofcmds + 8)
        cases.append(longer)
        misaligned = bytearray(base)             # cmdsize 不是 8 的倍數
        struct.pack_into('<I', misaligned, 32 + 4, cmdsize - 4)
        struct.pack_into('<I', misaligned, 20, cmdsize - 4)
        cases.append(misaligned[:32 + cmdsize - 4])
        unterminated = bytearray(base)           # 相依名稱在指令內沒有 NUL 結尾
        name_start = 32 + 24
        unterminated[name_start:32 + cmdsize] = b'A' * (cmdsize - 24)
        cases.append(unterminated)
        short_offset = bytearray(base)           # 名稱位移落在固定欄位內
        struct.pack_into('<I', short_offset, 32 + 8, 8)
        cases.append(short_offset)
        for data in cases:
            self.python.write_bytes(bytes(data))
            result = subprocess.run([PERL, str(HERE / 'reader_entry.pl'), 'digest', '--trusted-uid', '0', '--trusted-uid',
                                     str(ME), '--path', str(self.prefix), '--python', str(self.python)],
                                    capture_output=True, timeout=60)
            self.assertEqual(result.stderr.decode().strip(), 'READER_LAUNCH_REFUSED runtime_dependency_unreadable')
        self.assertEqual(ncmds, 1)

    def test_fat_slice_outside_the_file_is_refused(self):
        data = bytearray(macho(['/usr/lib/libSystem.B.dylib'], fat=True))
        data[8 + 12:8 + 16] = (1 << 20).to_bytes(4, 'big')  # 第一個 slice 的長度超出檔案
        self.python.write_bytes(bytes(data))
        result = subprocess.run([PERL, str(HERE / 'reader_entry.pl'), 'digest', '--trusted-uid', '0', '--trusted-uid',
                                 str(ME), '--path', str(self.prefix), '--python', str(self.python)],
                                capture_output=True, timeout=60)
        self.assertEqual(result.stderr.decode().strip(), 'READER_LAUNCH_REFUSED runtime_dependency_unreadable')

    def test_known_but_unsupported_mach_o_formats_are_refused_not_skipped(self):
        import struct
        thin = macho(['/usr/lib/libSystem.B.dylib'])
        swapped = bytearray(thin)                       # MH_CIGAM_64：反位元組序的 64-bit Mach-O
        swapped[0:4] = struct.pack('>I', 0xcffaedfe)[::-1][::-1] if False else bytes.fromhex('feedfacf')
        fat_cigam = bytearray(macho(['/usr/lib/libSystem.B.dylib'], fat=True))  # FAT_CIGAM
        fat_cigam[0:4] = bytes.fromhex('bebafeca')
        cigam32 = bytearray(thin)                      # MH_CIGAM
        cigam32[0:4] = bytes.fromhex('feedface')
        for data in [swapped, fat_cigam, cigam32]:
            self.python.write_bytes(bytes(data))
            result = subprocess.run([PERL, str(HERE / 'reader_entry.pl'), 'digest', '--trusted-uid', '0', '--trusted-uid',
                                     str(ME), '--path', str(self.prefix), '--python', str(self.python)],
                                    capture_output=True, timeout=60)
            self.assertEqual(result.stderr.decode().strip(), 'READER_LAUNCH_REFUSED runtime_architecture', bytes(data[:4]))
        # 不是可執行檔的樹內檔案若是這些格式，也不會被當成一般檔跳過（相依查核一樣拒絕）
        (self.prefix / 'lib/odd.dylib').write_bytes(bytes(swapped))
        self.python.write_bytes(macho(['/usr/lib/libSystem.B.dylib']))
        code, output = self.check(['/usr/lib/libSystem.B.dylib'])
        self.assertEqual((code, output), (2, 'READER_LAUNCH_REFUSED runtime_architecture'))

    def test_truncated_or_unknown_mach_o_is_refused(self):
        self.python.write_bytes(macho(['/usr/lib/libSystem.B.dylib'])[:40])
        result = subprocess.run([PERL, str(HERE / 'reader_entry.pl'), 'digest', '--trusted-uid', '0', '--trusted-uid',
                                 str(ME), '--path', str(self.prefix), '--python', str(self.python)],
                                capture_output=True, timeout=60)
        self.assertEqual(result.stderr.decode().strip(), 'READER_LAUNCH_REFUSED runtime_dependency_unreadable')

    def test_symlinks_are_resolved_segment_by_segment(self):
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'lib').symlink_to(self.prefix / 'lib')
        # 終點在樹內，但中途經過樹外的目錄：拒絕（兩邊同一規則）。
        os.symlink('../../outside/lib/libok.dylib', self.prefix / 'bin/via-outside')
        code, output = self.check(['/usr/lib/libSystem.B.dylib'])
        self.assertEqual((code, output), (2, 'READER_LAUNCH_REFUSED runtime_symlink_outside'))
        with self.assertRaises(boot.Refused) as caught:
            boot.runtime_digest(str(self.prefix), TRUSTED)
        self.assertEqual(caught.exception.code, 'runtime_symlink_outside')
        os.unlink(self.prefix / 'bin/via-outside')
        os.symlink('../lib/libok.dylib', self.prefix / 'bin/inside')
        self.assertEqual(self.check(['/usr/lib/libSystem.B.dylib'])[0], 0)
        self.assertEqual(self.check(['/usr/lib/libSystem.B.dylib'])[1], boot.runtime_digest(str(self.prefix), TRUSTED))


@unittest.skipUnless(sys.platform == 'darwin' and os.path.exists(PERL) and os.path.isfile(CLT_PYTHON),
                     '需要 macOS 與 Command Line Tools Python 3.9（唯一核准的 runtime 配置）')
class ApprovedRuntime(Codes, unittest.TestCase):
    """service／client 只接受唯一核准的 runtime 配置；啟動搜尋路徑在 exec 前由配置決定。"""

    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-rt-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        source = os.path.realpath(os.path.join(os.path.realpath(CLT_PYTHON), '../../../../..'))
        self.prefix = self.base / 'Versions' / '3.9'
        shutil.copytree(source, self.prefix, symlinks=True)
        self.python = self.prefix / 'Resources/Python.app/Contents/MacOS/Python'
        # 入口檔本身也要在只有信任身分能改的位置（worktree 所在卷忽略所有權）。
        self.program = self.base / 'prog'
        self.program.mkdir()
        for name in ['reader_entry.pl', 'reader_bootstrap.py']:
            shutil.copy2(HERE / name, self.program / name)

    def refusal(self, digest=None):
        digest = digest or boot.runtime_digest(str(self.prefix), TRUSTED)
        result = subprocess.run([*CLEAN, PERL, str(self.program / 'reader_entry.pl'), 'service', '--trusted-uid', '0', '--trusted-uid',
                                 str(ME), '--python', str(self.python), '--python-prefix', str(self.prefix),
                                 '--python-sha256', sha_file(self.python), '--python-prefix-digest', digest,
                                 '--bootstrap-sha256', '0' * 64], capture_output=True, timeout=120)
        lines = result.stderr.decode().strip().splitlines()
        return result.returncode, lines[-1] if lines else ''

    def test_pristine_copy_passes_the_runtime_checks(self):
        # 核准配置通過；之後才因 bootstrap 釘選不符而停在 exec 之前。
        self.assertEqual(self.refusal(), (2, 'READER_LAUNCH_REFUSED program_digest_mismatch'))

    def test_search_path_changes_are_refused_before_exec(self):
        for change, undo in [
                (lambda: (self.python.parent / 'pyvenv.cfg').write_text('home = /usr/local\n'),
                 lambda: (self.python.parent / 'pyvenv.cfg').unlink()),
                (lambda: (self.prefix / 'lib/python39.zip').write_bytes(b'PK'), lambda: (self.prefix / 'lib/python39.zip').unlink()),
                (lambda: (self.prefix / 'lib/python3.10').mkdir(), lambda: (self.prefix / 'lib/python3.10').rmdir()),
                # getpath 以已載入的 framework dylib 所在目錄（前綴）為基準：前綴與上一層也不得改寫搜尋。
                (lambda: (self.prefix / 'pyvenv.cfg').write_text('home = /usr/local\n'), lambda: (self.prefix / 'pyvenv.cfg').unlink()),
                (lambda: (self.prefix.parent / 'pyvenv.cfg').write_text('home = /usr/local\n'),
                 lambda: (self.prefix.parent / 'pyvenv.cfg').unlink()),
                (lambda: (self.prefix / 'pybuilddir.txt').write_text('/usr/local/lib\n'), lambda: (self.prefix / 'pybuilddir.txt').unlink()),
                (lambda: ((self.prefix / 'Modules').mkdir(), (self.prefix / 'Modules/Setup.local').write_text('')),
                 lambda: shutil.rmtree(self.prefix / 'Modules'))]:
            change()
            self.assertEqual(self.refusal(), (2, 'READER_LAUNCH_REFUSED runtime_not_approved'))
            undo()

    def test_writable_startup_search_directories_are_refused(self):
        # 啟動設定的查詢目錄必須只能由信任身分寫入（不適用 sticky 例外）。
        digest = boot.runtime_digest(str(self.prefix), TRUSTED)
        for directory in [self.prefix, self.prefix.parent, self.python.parent, self.python.parent.parent]:
            os.chmod(directory, 0o1777 if directory == self.prefix.parent else 0o775)
            self.assertIn(self.refusal(digest), {(2, 'READER_LAUNCH_REFUSED runtime_search_path_writable'),
                                           (2, 'READER_LAUNCH_REFUSED runtime_untrusted')}, directory)
            os.chmod(directory, 0o755)

    def test_other_runtime_layouts_are_refused(self):
        renamed = self.base / 'Versions' / '3.9-custom'
        os.rename(self.prefix, renamed)
        self.prefix, self.python = renamed, renamed / 'Resources/Python.app/Contents/MacOS/Python'
        self.assertEqual(self.refusal(), (2, 'READER_LAUNCH_REFUSED runtime_not_approved'))


class SupervisorCleanup(Codes, unittest.TestCase):
    """監督程序的收尾：終止、等待、清理共用同一絕對期限；逾時照實記錄持有者。"""

    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53c-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        os.chmod(self.base, 0o755)
        self.endpoint = rb.SocketEndpoint(str(self.base / 'r'), os.getegid(), [ME])
        self.endpoint.open_directory()
        self.endpoint.acquire()
        rl.bind_endpoint(self.endpoint)
        self.worker = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(lambda: self.worker.poll() is None and self.worker.kill())

    def capture_log(self):
        logged = []
        original = rl.log
        rl.log = lambda message, deadline=None: logged.append(message)
        self.addCleanup(setattr, rl, 'log', original)
        return logged

    def test_unreapable_service_cannot_extend_the_shared_deadline(self):
        class Stuck:
            pid = 424242

            def poll(self):
                return None

            def kill(self):
                pass

            def wait(self, timeout=None):
                time.sleep(timeout or 0)
                raise subprocess.TimeoutExpired('service', timeout)
        logged = []
        original = rl.log
        rl.log = lambda message, deadline: deadline - time.monotonic() > 0 and logged.append(message)
        self.addCleanup(setattr, rl, 'log', original)
        state = {'worker': self.worker, 'endpoint': self.endpoint, 'mountFd': None,
                 'passed': ['listener', 'lock', 'mount', 'socketDir', 'status', 'workerIn', 'workerOut']}
        started = time.monotonic()
        report = rl.finish(state, Stuck(), deadline=time.monotonic() + 1.0)
        self.assertLess(time.monotonic() - started, 1.6)  # 含日誌，整個收尾都在同一期限內
        self.assertIn('service pid=424242 not reaped by deadline; descriptors passed at spawn (current holding unknown): '
                      'listener,lock,mount,socketDir,status,workerIn,workerOut', report)
        # 服務的回收卡住：它在自己的執行緒裡等，不吃掉其他項目的處置機會——listener、lock、socket 目錄都在期限內
        # 各自關閉（lock 是與服務共用的開檔描述的副本，關掉監督程序這份不會提早放掉服務持有的 flock），收尾紀錄也在
        # 同一期限的尾段寫出（INCOMPLETE）；收尾未確認。
        self.assertIn('supervisor descriptors: listener=released,lock=released,socket-dir=released', report)
        self.assertEqual(len(logged), 1)
        self.assertTrue(logged[0].startswith('MONITOR_READER_CLEANUP_INCOMPLETE'))
        self.assertFalse(state['cleanupConfirmed'])
        self.assertEqual(rl.finish(state, Stuck()), report)  # 重複呼叫不重做

    def test_normal_finish_reaps_releases_descriptors_and_keeps_the_endpoint(self):
        self.capture_log()
        state = {'worker': self.worker, 'endpoint': self.endpoint, 'mountFd': None}
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        observed = self.endpoint._bound
        report = rl.finish(state, child, deadline=time.monotonic() + 5.0)
        self.assertIsNotNone(child.poll())
        self.assertIsNotNone(self.worker.poll())
        self.assertEqual(report[:2], [f'service pid={child.pid} reaped; descriptors passed to it released by exit',
                                      f'worker pid={self.worker.pid} reaped; descriptors passed to it released by exit'])
        self.assertIn(f'endpoint at {self.base}/r/reader.sock not removed by this program (identity never confirmed); '
                      'reclaim manually per install card', report)
        self.assertTrue((self.base / 'r/reader.sock').exists())  # 端點不由程式刪除

    def test_a_failed_descriptor_release_is_reported_and_the_others_are_still_released(self):
        logged = self.capture_log()
        directory_fd = self.endpoint._dir_fd
        self.endpoint._lock_fd, real_lock = 987654, self.endpoint._lock_fd  # 無效描述符：關閉會失敗
        self.addCleanup(lambda: os.close(real_lock))
        state = {'worker': self.worker, 'endpoint': self.endpoint, 'mountFd': None}
        report = rl.finish(state, None, deadline=time.monotonic() + 5.0)
        self.assertIn('supervisor descriptors: listener=released,lock=release-failed:OSError; state unknown,socket-dir=released', report)
        with self.assertRaises(OSError):
            os.fstat(directory_fd)  # 查核出錯也照樣關閉其他描述符
        self.assertTrue(logged[0].startswith('MONITOR_READER_CLEANUP_INCOMPLETE'))

    def test_blocked_stderr_cannot_extend_the_shared_deadline(self):
        # 真的讓日誌阻塞：stderr 接到一個已滿、沒人讀的 pipe。收尾（含日誌）仍在期限內結束。
        script = (
            'import os, sys, time, subprocess; sys.path.insert(0, %r); import reader_launch as rl\n'
            'r, w = os.pipe(); os.set_blocking(w, False)\n'
            'try:\n'
            '    while True: os.write(w, b"x" * 4096)\n'
            'except BlockingIOError: pass\n'
            'os.set_blocking(w, True); os.dup2(w, 2)\n'
            'worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'
            'start = time.monotonic()\n'
            'report = rl.finish({"worker": worker, "endpoint": None, "mountFd": None}, None, deadline=time.monotonic() + 1.0)\n'
            'rl.log("another line", time.monotonic() + 0.3)\n'
            'print(round(time.monotonic() - start, 3), len(report))\n'
        ) % str(HERE)
        result = subprocess.run([sys.executable, '-B', '-c', script], capture_output=True, timeout=60)
        elapsed, items = result.stdout.decode().split()
        self.assertLess(float(elapsed), 1.6, result.stderr)
        self.assertEqual(items, '1')

    def test_handover_is_recorded_before_parent_copies_are_closed(self):
        self.capture_log()
        status_r, status_w = os.pipe()
        state = {'worker': self.worker, 'endpoint': self.endpoint, 'mountFd': None,
                 'extraFds': {'status-read': status_r, 'status-write': status_w}}
        state['handedOver'] = True
        state['passed'] = ['listener', 'lock']
        os.close(status_w)  # 模擬「已關」的號碼：再關會失敗，必須記成狀態未知，且不影響其他描述符
        report = rl.finish(state, None, deadline=time.monotonic() + 5.0)
        line = next(item for item in report if item.startswith('supervisor descriptors:'))
        self.assertIn('status-write=release-failed:OSError; state unknown', line)
        self.assertIn('status-read=released', line)
        self.assertIn('lock=released', line)

    def test_a_replaced_endpoint_is_left_untouched(self):
        self.capture_log()
        os.unlink(self.base / 'r/reader.sock')
        other = socket.socket(socket.AF_UNIX)
        other.bind(str(self.base / 'r/reader.sock'))  # 不遵守 lock 的程序換上的端點（不同 inode）
        self.addCleanup(other.close)
        other_inode = os.lstat(self.base / 'r/reader.sock').st_ino
        state = {'worker': self.worker, 'endpoint': self.endpoint, 'mountFd': None}
        rl.finish(state, None, deadline=time.monotonic() + 5.0)
        self.assertEqual(os.lstat(self.base / 'r/reader.sock').st_ino, other_inode)

    def test_unregistered_endpoint_is_never_unlinked_by_name(self):
        endpoint = rb.SocketEndpoint(str(self.base / 'r2'), os.getegid(), [ME])
        endpoint.open_directory()
        endpoint.acquire()
        endpoint._entry = lambda: None  # 模擬 bind 之後無法取樣端點身分
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.bind_endpoint(endpoint)
        self.assertEqual(caught.exception.code, 'socket_registration_failed')
        self.assertTrue(endpoint.unregistered)  # 先標記，listener 交給共同收尾關閉
        self.assertTrue((self.base / 'r2/reader.sock').exists())
        self.capture_log()
        state = {'worker': None, 'endpoint': endpoint, 'mountFd': None}
        report = rl.finish(state, None, deadline=time.monotonic() + 5.0)
        self.assertIn(f'endpoint at {self.base}/r2/reader.sock not removed by this program (identity never confirmed); '
                      'reclaim manually per install card', report)
        self.assertIsNone(endpoint.listener)  # listener 由共同收尾關閉
        self.assertTrue((self.base / 'r2/reader.sock').exists())

    def test_stop_request_before_bind_is_honoured_only_after_bind_completes(self):
        # 停止請求在 bind 前就已記錄：bind 與取樣照常完成，之後的安全點才中斷，收尾釋放描述符、保留端點。
        rl.install_signal_handlers()
        self.addCleanup(rl.install_signal_handlers)
        self.addCleanup(lambda: (signal.signal(signal.SIGTERM, signal.SIG_DFL), signal.signal(signal.SIGINT, signal.default_int_handler)))
        self.assertIsNotNone(self.endpoint._bound)
        rl.on_signal(signal.SIGTERM, None)
        with self.assertRaises(rl.Interrupted):
            rl.checkpoint()
        self.capture_log()
        state = {'worker': self.worker, 'endpoint': self.endpoint, 'mountFd': None}
        report = rl.finish(state, None)
        self.assertTrue(any(item.startswith('endpoint at ') and 'not removed by this program' in item for item in report))
        self.assertIsNone(self.endpoint._lock_fd)

    def test_a_close_that_finishes_after_the_deadline_is_not_reported_released(self):
        original = rl._close_once

        def slow(name, close):
            if name == 'lock':
                time.sleep(0.6)  # 啟動於期限前，完成於期限後
            return original(name, close)
        rl._close_once = slow
        self.addCleanup(setattr, rl, '_close_once', original)
        state = {'endpoint': self.endpoint, 'deadline': time.monotonic() + 0.3}
        results = rl.close_registered(state)
        self.assertEqual(results['lock'], rl.NOT_CONFIRMED)
        time.sleep(0.5)
        self.assertEqual(state['released']['lock'], rl.NOT_CONFIRMED)

    def test_records_are_written_in_process_and_never_after_the_deadline(self):
        # 單一狀態提交機制：沒有獨立的寫入者行程；期限已過不寫，寫不完（對端不讀）就回傳未確認
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        os.set_blocking(w, False)
        forks = []
        original = rl.os.fork
        rl.os.fork = lambda: forks.append(1) or original()
        self.addCleanup(setattr, rl.os, 'fork', original)
        self.assertTrue(rl.log('ok line', time.monotonic() + 1, fd=w))
        self.assertEqual(os.read(r, 100), b'ok line\n')
        self.assertFalse(rl.log('late line', time.monotonic() - 0.01, fd=w))
        try:
            while True:
                os.write(w, b'x' * 4096)
        except BlockingIOError:
            pass
        started = time.monotonic()
        self.assertFalse(rl.log('blocked line', time.monotonic() + 0.3, fd=w))  # 中繼卡住：pipe 滿 → 期限內未確認
        self.assertLess(time.monotonic() - started, 0.8)
        self.assertEqual(forks, [])
        # 提交與收尾只寫可證有界的通道：一般檔案、阻塞的描述符、沒有通道，一律不寫、回傳未確認
        with tempfile.TemporaryFile() as regular:
            self.assertFalse(rl.log('to a regular file', time.monotonic() + 1, fd=regular.fileno()))
            regular.seek(0)
            self.assertEqual(regular.read(), b'')
        os.set_blocking(w, True)
        self.assertFalse(rl.log('blocking', time.monotonic() + 1, fd=w))
        saved = rl.RECORD_FD
        rl.RECORD_FD = None
        self.addCleanup(setattr, rl, 'RECORD_FD', saved)
        self.assertFalse(rl.log('no channel', time.monotonic() + 1))

    RELAY_SCRIPT = (
        'import os, sys, time; sys.path.insert(0, %r); import reader_launch as rl\n'
        'relay = rl.start_record_relay()\n'
        'start = time.monotonic()\n'
        'ok = rl.log("relayed line", time.monotonic() + 0.5)\n'
        'shut = rl.shutdown_record_relay(time.monotonic() + 0.5)\n'
        'print(ok, shut, relay.poll() is not None, round(time.monotonic() - start, 2), os.get_blocking(2))\n'
    )

    def run_relay(self, stderr):
        result = subprocess.run([sys.executable, '-B', '-c', self.RELAY_SCRIPT % str(HERE)], stdout=subprocess.PIPE,
                                stderr=stderr, timeout=60)
        ok, shut, ended, elapsed, blocking = result.stdout.decode().split()
        return ok, shut, ended, float(elapsed), blocking

    def test_the_record_relay_confirms_delivery_and_is_shut_down_within_the_deadline(self):
        with tempfile.TemporaryFile() as sink:
            ok, shut, ended, elapsed, blocking = self.run_relay(sink)
            sink.seek(0)
            self.assertEqual(sink.read(), b'relayed line\n')  # 一般檔案由中繼行程寫，寫完才回報送達
        self.assertEqual((ok, shut, ended, blocking), ('True', 'True', 'True', 'True'))

    def test_a_stuck_or_failing_relay_is_unconfirmed_and_bounded(self):
        # 中繼的 stderr 卡住（接到已滿、沒人讀的 pipe）：送達回報等不到，期限內回傳未確認；收尾時中繼被結束
        r, w = os.pipe()
        os.set_blocking(w, False)
        try:
            while True:
                os.write(w, b'x' * 4096)
        except BlockingIOError:
            pass
        os.set_blocking(w, True)
        try:
            ok, shut, ended, elapsed, _ = self.run_relay(w)
        finally:
            os.close(w)
            os.close(r)
        self.assertEqual((ok, shut, ended), ('False', 'False', 'True'))
        self.assertLess(elapsed, 1.6)
        # 中繼寫 stderr 失敗（stderr 已關閉）：回報失敗，不算送達
        ok, shut, ended, elapsed, _ = self.run_relay(subprocess.DEVNULL if False else open(os.devnull, 'rb'))
        self.assertEqual((ok, shut), ('False', 'False'))

    def test_a_failure_after_the_relay_started_is_cleaned_up_within_the_deadline(self):
        started = []
        original_popen, original_blocking = rl.subprocess.Popen, rl.os.set_blocking

        def popen(*args, **kwargs):
            child = original_popen(*args, **kwargs)
            started.append(child)
            return child

        def failing(fd, flag):
            raise OSError(errno.EBADF, 'simulated')
        rl.subprocess.Popen, rl.os.set_blocking = popen, failing
        self.addCleanup(setattr, rl.subprocess, 'Popen', original_popen)
        self.addCleanup(setattr, rl.os, 'set_blocking', original_blocking)
        before = set(os.listdir('/dev/fd'))
        begin = time.monotonic()
        self.assertIsNone(rl.start_record_relay(deadline=time.monotonic() + 1))
        rl.subprocess.Popen, rl.os.set_blocking = original_popen, original_blocking
        self.assertLess(time.monotonic() - begin, 1.5)
        self.assertEqual(len(started), 1)
        self.assertIsNotNone(started[0].poll())  # 已啟動的中繼在期限內被結束並回收
        self.assertEqual(set(os.listdir('/dev/fd')), before)

    @unittest.skipUnless(sys.platform == 'darwin', 'main() 只在 macOS 進入收尾路徑')
    def test_main_uses_one_cleanup_deadline_for_messages_relay_and_exit_code(self):
        argv = ['--mount', '/v', '--volume-uuid', 'U', '--root', 'a', '--site', 'b', '--logical-root', LOGICAL,
                '--socket-dir', '/r', '--socket-group', '0', '--allowed-uid', '0', '--trusted-uid', '0',
                '--producer-lock', 'a/x.lock', '--node', '/x', '--node-sha256', '0', '--python', '/y', '--python-sha256', '0',
                '--python-prefix', '/', '--python-prefix-digest', '0', '--program-digest', '0']
        seen = {}
        saved = {name: getattr(rl, name) for name in ('start_record_relay', 'shutdown_record_relay', 'log', 'prepare',
                                                      'reclaim', 'install_signal_handlers')}
        self.addCleanup(lambda: [setattr(rl, name, value) for name, value in saved.items()])
        rl.install_signal_handlers = lambda: None
        rl.start_record_relay = lambda *a, **k: object()
        rl.log = lambda message, deadline, fd=None: seen.setdefault('log', []).append(deadline) or True
        rl.shutdown_record_relay = lambda deadline: seen.setdefault('shutdown', []).append(deadline) or seen.get('relayed', True)

        def refuse(args, state=None, **kwargs):
            raise rb.BoundaryError('synthetic_refusal')
        rl.prepare = refuse
        self.assertEqual(rl.main(argv), 2)
        # 拒絕訊息與中繼收尾用同一個期限；紀錄只用到期限前留給中繼的最後一小段（≤0.1 秒）之前
        self.assertEqual(len(seen['log']), len(seen['shutdown']))
        self.assertTrue(0 <= seen['shutdown'][0] - seen['log'][0] <= 0.1 + 1e-9, seen)
        # 未預期的例外也會經 finally 收掉中繼
        seen.clear()

        def crash(args, state=None, **kwargs):
            raise RuntimeError('unexpected')
        rl.prepare = crash
        with self.assertRaises(RuntimeError):
            rl.main(argv)
        self.assertEqual(len(seen['shutdown']), 1)
        # 回收：沿用回收收尾時定的期限；中繼收尾未確認就不得以 0 結束
        seen.clear()
        seen['relayed'] = False

        def fake_reclaim(args, program_root=None, cleanup=None):
            cleanup['deadline'] = 12345.0
            return 0
        rl.reclaim = fake_reclaim
        self.assertEqual(rl.main(argv + ['--reclaim']), 1)
        self.assertEqual(seen['shutdown'], [12345.0])

    def relay_under_test(self):
        before = set(os.listdir('/dev/fd'))
        relay = rl.start_record_relay()
        self.assertIsNotNone(relay)
        self.addCleanup(lambda: relay.poll() is None and (relay.kill(), relay.wait()))
        self.addCleanup(lambda: rl.RECORD_COUNTERS.update(sent=0, acked=0, failed=False, unconfirmed=0, late=0))
        return relay, before

    def cleanup_receipt(self, case, ok, elapsed, items, exit_status=None):
        print(f'[cleanup receipt] {case}: confirmed={ok} waited={elapsed:.3f}s exit={exit_status} items={items}',
              file=sys.stderr)

    def test_a_relay_reap_that_uses_the_whole_budget_does_not_take_the_ack_pipe_with_it(self):
        # 中繼的回收佔滿整個預算（注入：wait 一直不回來）：主執行緒不等它，回報 pipe 仍在期限內關閉；中繼記為未回收
        relay, before = self.relay_under_test()
        self.assertTrue(rl.log('delivered', time.monotonic() + 2))
        release = threading.Event()
        original_wait = relay.wait

        def stuck_wait(timeout=None):
            release.wait(3)
            raise subprocess.TimeoutExpired('relay', timeout)
        relay.wait = stuck_wait
        started = time.monotonic()
        ok = rl.shutdown_record_relay(time.monotonic() + 0.3)
        elapsed = time.monotonic() - started
        items = dict(rl.RELAY_SHUTDOWN)
        self.cleanup_receipt('relay reap uses whole budget', ok, elapsed, items, relay.returncode)
        self.assertFalse(ok)
        self.assertLess(elapsed, 0.45)
        self.assertEqual(items['ack-pipe'], 'released')       # 不依賴中繼的回報 pipe 各自處置
        self.assertEqual(items['record-pipe'], 'released')
        self.assertEqual(items['relay'], 'not reaped before cleanup deadline; state unknown')
        self.assertEqual(items['retained'], [])
        release.set()
        del relay.wait
        os.kill(relay.pid, signal.SIGKILL)
        original_wait(5)
        self.assertEqual(set(os.listdir('/dev/fd')), before)

    def test_a_slow_or_stuck_close_does_not_hold_up_the_relay_or_the_other_descriptor(self):
        for case, stuck_first in (('close finishes after deadline', False), ('close stuck past deadline', True)):
            relay, before = self.relay_under_test()
            self.assertTrue(rl.log('delivered', time.monotonic() + 2))
            record_fd, original_close = rl.RECORD_FD, os.close
            release = threading.Event()

            def slow_close(fd, record_fd=record_fd, stuck_first=stuck_first):
                if fd == record_fd and stuck_first:
                    release.wait(3)       # 卡住：中繼收不到 EOF，必須被結束
                original_close(fd)
                if fd == record_fd and not stuck_first:
                    time.sleep(0.4)       # 關閉在期限後才回來
            rl.os.close = slow_close
            self.addCleanup(setattr, rl.os, 'close', original_close)
            started = time.monotonic()
            ok = rl.shutdown_record_relay(time.monotonic() + 0.3)
            elapsed = time.monotonic() - started
            items = dict(rl.RELAY_SHUTDOWN)
            self.cleanup_receipt(case, ok, elapsed, items, relay.returncode)
            self.assertFalse(ok)
            self.assertLess(elapsed, 0.45)  # 主執行緒只等到期限
            self.assertEqual(items['record-pipe'], rl.NOT_CONFIRMED)
            self.assertEqual(items['ack-pipe'], 'released')
            self.assertIsNotNone(relay.returncode)  # 中繼已結束並回收（卡住時被 SIGKILL）
            if stuck_first:
                self.assertEqual(items['relay'], 'killed; reaped', items)
            release.set()
            time.sleep(0.5)
            rl.os.close = original_close
            self.assertEqual(set(os.listdir('/dev/fd')), before)

    def test_an_exception_while_closing_does_not_skip_the_relay_or_the_other_descriptor(self):
        relay, before = self.relay_under_test()
        record_fd, original_close = rl.RECORD_FD, os.close

        def failing_close(fd):
            if fd == record_fd:
                original_close(fd)
                raise RuntimeError('unexpected while closing')
            return original_close(fd)
        rl.os.close = failing_close
        self.addCleanup(setattr, rl.os, 'close', original_close)
        started = time.monotonic()
        ok = rl.shutdown_record_relay(time.monotonic() + 1)
        self.cleanup_receipt('close raises', ok, time.monotonic() - started, dict(rl.RELAY_SHUTDOWN), relay.returncode)
        rl.os.close = original_close
        self.assertFalse(ok)
        self.assertTrue(rl.RELAY_SHUTDOWN['record-pipe'].startswith('release-failed:RuntimeError'))
        self.assertEqual(rl.RELAY_SHUTDOWN['ack-pipe'], 'released')
        self.assertIsNotNone(relay.poll())
        self.assertEqual((rl.RECORD_FD, rl.RECORD_ACK, rl.RELAY), (None, None, None))
        self.assertEqual(set(os.listdir('/dev/fd')), before)

    def test_an_exception_while_waiting_for_the_relay_still_kills_it_and_the_pipes_are_released(self):
        relay, before = self.relay_under_test()
        original_wait = relay.wait

        def broken_wait(timeout=None):
            raise RuntimeError('unexpected while waiting')
        relay.wait = broken_wait
        started = time.monotonic()
        ok = rl.shutdown_record_relay(time.monotonic() + 1)
        elapsed = time.monotonic() - started
        del relay.wait
        code = original_wait(5)  # 保底 SIGKILL 已送出：測試這裡才回收以確認
        self.cleanup_receipt('relay wait raises', ok, elapsed, dict(rl.RELAY_SHUTDOWN), code)
        self.assertFalse(ok)
        self.assertEqual(rl.RELAY_SHUTDOWN['relay'], 'reap-failed:RuntimeError; state unknown')
        self.assertEqual(rl.RELAY_SHUTDOWN['ack-pipe'], 'released')
        self.assertEqual(rl.RELAY_SHUTDOWN['record-pipe'], 'released')
        self.assertIn(code, (0, -signal.SIGKILL))
        self.assertLess(elapsed, 1.1)
        self.assertEqual(set(os.listdir('/dev/fd')), before)

    def failing_thread(self, refuse):
        """threading.Thread 的替身：args[0]（關閉項名稱）符合 refuse 時 start() 失敗，模擬無法建立清理執行緒。"""
        original = rl.threading.Thread

        class Thread(original):
            def start(self):
                if refuse(self._args[0] if self._args else None):
                    raise RuntimeError("can't start new thread")
                return super().start()
        rl.threading.Thread = Thread
        self.addCleanup(setattr, rl.threading, 'Thread', original)

    def test_a_cleanup_thread_that_cannot_start_keeps_its_responsibility_and_the_others_are_released(self):
        lock_fd = self.endpoint._lock_fd
        self.failing_thread(lambda name: name == 'lock')
        state = {'endpoint': self.endpoint, 'deadline': time.monotonic() + 0.5}
        started = time.monotonic()
        results = rl.close_registered(state)
        elapsed = time.monotonic() - started
        self.cleanup_receipt('thread start fails (lock)', None, elapsed, results)
        self.assertEqual(results['listener'], 'released')
        self.assertEqual(results['socket-dir'], 'released')
        self.assertTrue(results['lock'].startswith(rl.THREAD_NOT_STARTED + ':RuntimeError'), results)
        self.assertEqual(list(state['retained']), ['lock'])  # 責任保留，沒有當成已處理
        os.fstat(lock_fd)       # 沒有在主執行緒同步關閉
        state['retained']['lock']()  # 測試自己收掉
        self.assertLess(elapsed, 0.3)

    def test_finish_with_one_stuck_close_and_one_unstartable_thread_is_unconfirmed_within_the_budget(self):
        logged = self.capture_log()
        rl.log = lambda message, deadline=None: logged.append(message) or True
        dir_fd = self.endpoint._dir_fd
        self.failing_thread(lambda name: name == 'socket-dir')
        original, release = rl._close_once, threading.Event()

        def slow(name, close):
            if name == 'lock':
                release.wait(3)
            return original(name, close)
        rl._close_once = slow
        self.addCleanup(setattr, rl, '_close_once', original)
        self.addCleanup(release.set)
        state = {'worker': self.worker, 'endpoint': self.endpoint, 'mountFd': None}
        started = time.monotonic()
        report = rl.finish(state, None, deadline=time.monotonic() + 0.4)
        elapsed = time.monotonic() - started
        self.cleanup_receipt('finish: lock stuck + socket-dir thread fails', state['cleanupConfirmed'], elapsed,
                             dict(state['released']), self.worker.returncode)
        self.assertLess(elapsed, 0.6)
        self.assertFalse(state['cleanupConfirmed'])
        self.assertEqual(state['released']['listener'], 'released')
        self.assertEqual(state['released']['lock'], rl.NOT_CONFIRMED)
        self.assertTrue(state['released']['socket-dir'].startswith(rl.THREAD_NOT_STARTED))
        self.assertTrue(any(item.startswith('descriptors not closed by this program') and 'socket-dir' in item
                            for item in report), report)
        self.assertIsNotNone(self.worker.returncode)  # worker 照樣回收
        self.assertTrue(logged and logged[-1].startswith('MONITOR_READER_CLEANUP_INCOMPLETE'))
        os.close(dir_fd)

    MAIN_ARGV = ['--mount', '/v', '--volume-uuid', 'U', '--root', 'a', '--site', 'b', '--logical-root', LOGICAL,
                 '--socket-dir', '/r', '--socket-group', '0', '--allowed-uid', '0', '--trusted-uid', '0',
                 '--producer-lock', 'a/x.lock', '--node', '/x', '--node-sha256', '0', '--python', '/y',
                 '--python-sha256', '0', '--python-prefix', '/', '--python-prefix-digest', '0', '--program-digest', '0']

    def run_main(self, argv, prepare, budget=0.6):
        """整條 launcher：真的中繼（紀錄寫到暫存檔當 stderr）、真的 finish／中繼收尾；只有 prepare 換成在 state 登記
        真資源（端點的 listener／lock／目錄、worker 子行程）。回傳 (退出碼, 總等候, 紀錄行, state)。"""
        saved = {name: getattr(rl, name) for name in ('prepare', 'install_signal_handlers', 'CLEANUP_TIMEOUT')}
        self.addCleanup(lambda: [setattr(rl, name, value) for name, value in saved.items()])
        rl.install_signal_handlers = lambda: None
        rl.CLEANUP_TIMEOUT = budget
        captured = {}

        def fake_prepare(args, state=None, **kwargs):
            captured['state'] = state
            prepare(state)
        rl.prepare = fake_prepare
        sink = tempfile.TemporaryFile()
        saved_err, saved_out = os.dup(2), os.dup(1)
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(sink.fileno(), 2)
        os.dup2(devnull, 1)
        try:
            started = time.monotonic()
            try:
                code = rl.main(argv)
            except BaseException as error:  # noqa: BLE001
                code = f'raised {type(error).__name__}'
            elapsed = time.monotonic() - started
        finally:
            os.dup2(saved_err, 2)
            os.dup2(saved_out, 1)
            for fd in (saved_err, saved_out, devnull):
                os.close(fd)
        time.sleep(0.1)
        sink.seek(0)
        lines = sink.read().decode(errors='replace').splitlines()
        sink.close()
        return code, elapsed, lines, captured.get('state', {})

    def register(self, state, stuck_worker_wait=False):
        state.update(worker=self.worker, endpoint=self.endpoint, mountFd=None, receipt={'check': 'ok'})
        if stuck_worker_wait:
            release = threading.Event()
            self.addCleanup(release.set)
            original = self.worker.wait

            def stuck(timeout=None):
                release.wait(3)
                raise subprocess.TimeoutExpired('worker', timeout)
            self.worker.wait = stuck
            self.addCleanup(lambda: (setattr(self.worker, 'wait', original) if False else None))

    @unittest.skipUnless(sys.platform == 'darwin', 'main() 只在 macOS 進入收尾路徑')
    def test_launcher_check_only_normal_path_is_confirmed_end_to_end(self):
        code, elapsed, lines, state = self.run_main(self.MAIN_ARGV + ['--check-only'], self.register, budget=2.0)
        self.cleanup_receipt('launcher --check-only, normal', state.get('cleanupConfirmed'), elapsed,
                             dict(state.get('released', {})), f'launcher={code}')
        self.assertEqual(code, 0)
        self.assertTrue(state['cleanupConfirmed'])
        self.assertTrue(any(line.startswith('MONITOR_READER_CLEANUP worker pid=') for line in lines), lines)
        self.assertEqual(self.worker.returncode, -signal.SIGKILL)

    @unittest.skipUnless(sys.platform == 'darwin', 'main() 只在 macOS 進入收尾路徑')
    def test_launcher_check_only_with_a_worker_reap_that_uses_the_whole_budget(self):
        lock_fd = self.endpoint._lock_fd
        code, elapsed, lines, state = self.run_main(self.MAIN_ARGV + ['--check-only'],
                                                    lambda st: self.register(st, stuck_worker_wait=True))
        cleanup = [line for line in lines if line.startswith('MONITOR_READER_CLEANUP')]
        self.cleanup_receipt('launcher --check-only, worker reap stuck', state.get('cleanupConfirmed'), elapsed,
                             dict(state.get('released', {})), f'launcher={code}')
        self.assertEqual(code, 1)  # 收尾未確認：整條 launcher 非 0
        self.assertLess(elapsed, 0.6 + 0.4)
        self.assertEqual(state['released'], {'listener': 'released', 'worker-in': 'released',
                                             'worker-out': 'released', 'lock': 'released', 'socket-dir': 'released'}
                         if 'worker-in' in state['released'] else
                         {'listener': 'released', 'lock': 'released', 'socket-dir': 'released'})
        # worker 的回收佔滿它能用的時段：描述符、收尾紀錄、中繼都在同一期限的其餘時段各自處置
        self.assertTrue(cleanup and cleanup[0].startswith('MONITOR_READER_CLEANUP_INCOMPLETE'), lines)
        self.assertIn('worker pid=%d not reaped by deadline' % self.worker.pid, '; '.join(state['report']))
        with self.assertRaises(OSError):
            os.fstat(lock_fd)  # lock 的監督程序副本確實已關閉
        self.assertTrue(rl.RELAY_SHUTDOWN['ack-pipe'] == 'released' and rl.RELAY_SHUTDOWN['record-pipe'] == 'released')

    @unittest.skipUnless(sys.platform == 'darwin', 'main() 只在 macOS 進入收尾路徑')
    def test_launcher_refusal_after_resources_are_registered_still_disposes_of_every_resource(self):
        def refuse(state):
            self.register(state, stuck_worker_wait=True)
            raise rb.BoundaryError('synthetic_refusal')
        code, elapsed, lines, state = self.run_main(self.MAIN_ARGV, refuse)
        self.cleanup_receipt('launcher refusal, worker reap stuck', state.get('cleanupConfirmed'), elapsed,
                             dict(state.get('released', {})), f'launcher={code}')
        self.assertEqual(code, 2)
        self.assertLess(elapsed, 1.0)
        self.assertTrue(all(status == 'released' for status in state['released'].values()), state['released'])
        self.assertFalse(state['cleanupConfirmed'])
        self.assertIn('READER_LAUNCH_REFUSED synthetic_refusal', lines)
        self.assertEqual((rl.RELAY_SHUTDOWN['record-pipe'], rl.RELAY_SHUTDOWN['ack-pipe']), ('released', 'released'))

    @unittest.skipUnless(sys.platform == 'darwin', 'main() 只在 macOS 進入收尾路徑')
    def test_launcher_with_unstartable_reaper_threads_still_kills_and_closes_everything_else(self):
        original = rl.threading.Thread

        class Thread(original):
            def start(self):
                if getattr(self._target, '__name__', '') == 'run':  # start_reaper 的回收執行緒
                    raise RuntimeError("can't start new thread")
                return super().start()
        rl.threading.Thread = Thread
        self.addCleanup(setattr, rl.threading, 'Thread', original)
        code, elapsed, lines, state = self.run_main(self.MAIN_ARGV + ['--check-only'], self.register)
        rl.threading.Thread = original
        self.cleanup_receipt('launcher --check-only, reaper threads cannot start', state.get('cleanupConfirmed'),
                             elapsed, dict(state.get('released', {})), f'launcher={code}')
        self.assertEqual(code, 1)
        self.assertTrue(all(status == 'released' for status in state['released'].values()), state['released'])
        self.worker.wait(3)  # 回收執行緒沒啟動時，主執行緒仍送了 SIGKILL（不等待）
        self.assertEqual(self.worker.returncode, -signal.SIGKILL)
        self.assertIn('reap-failed', rl.RELAY_SHUTDOWN['relay'])

    @unittest.skipUnless(sys.platform == 'darwin', 'main() 只在 macOS 進入收尾路徑')
    def test_launcher_with_a_finish_step_that_raises_still_closes_the_descriptors_and_the_relay(self):
        original_settle = rl.settle_reapers

        def broken(reapers, deadline):
            raise RuntimeError('settle failed')
        rl.settle_reapers = broken
        self.addCleanup(setattr, rl, 'settle_reapers', original_settle)
        code, elapsed, lines, state = self.run_main(self.MAIN_ARGV + ['--check-only'], self.register)
        rl.settle_reapers = original_settle
        self.cleanup_receipt('launcher --check-only, finish step raises', state.get('cleanupConfirmed'), elapsed,
                             dict(state.get('released', {})), f'launcher={code}')
        self.assertEqual(code, 1)
        self.assertTrue(all(status == 'released' for status in state['released'].values()), state['released'])
        self.assertIn('cleanup steps failed (state unknown): reap-settle:RuntimeError', '; '.join(state['report']))
        self.worker.wait(3)

    def test_partial_relay_initialization_with_failing_cleanup_handles_every_resource_within_the_deadline(self):
        # 中繼已啟動後初始化失敗；清理時一個 close 拋錯、一個 close 卡住；第二輪另讓中繼的回收佔滿整個預算。
        # 每一項都各自有處置結果、函式在期限內返回、沒有一項因為別項而沒被安排
        for stuck_relay in (False, True):
            started_relays, original_popen = [], rl.subprocess.Popen
            original_blocking, original_close_once = rl.os.set_blocking, rl._close_once
            calls, release = [], threading.Event()

            def popen(*args, **kwargs):
                child = original_popen(*args, **kwargs)
                started_relays.append(child)
                if stuck_relay:
                    real_wait = child.wait

                    def stuck_wait(timeout=None, real_wait=real_wait):
                        release.wait(3)
                        raise subprocess.TimeoutExpired('relay', timeout)
                    child.wait = stuck_wait
                    child.real_wait = real_wait
                return child

            def failing_blocking(fd, flag):
                raise OSError(errno.EBADF, 'simulated')
            leaked = []

            def failing_close_once(name, close):
                calls.append(name)
                if len(calls) == 1:
                    leaked.append(name)
                    raise RuntimeError('cleanup close raised')  # 沒有 close：狀態未知
                if len(calls) == 2:
                    release.wait(3)
                return original_close_once(name, close)
            rl.subprocess.Popen, rl.os.set_blocking = popen, failing_blocking
            self.addCleanup(setattr, rl.subprocess, 'Popen', original_popen)
            self.addCleanup(setattr, rl.os, 'set_blocking', original_blocking)
            self.addCleanup(setattr, rl, '_close_once', original_close_once)
            self.addCleanup(release.set)
            rl._close_once = failing_close_once
            begin = time.monotonic()
            result = rl.start_record_relay(deadline=time.monotonic() + 0.5)
            elapsed = time.monotonic() - begin
            rl.subprocess.Popen, rl.os.set_blocking = original_popen, original_blocking
            items = dict(rl.RELAY_INIT_CLEANUP)
            relay = started_relays[0]
            self.cleanup_receipt(f'partial init + close raises/stuck (relay reap stuck={stuck_relay})', None, elapsed,
                                 items, relay.returncode)
            self.assertIsNone(result)
            self.assertLess(elapsed, 0.7)
            self.assertEqual(items['relay'], 'not reaped before cleanup deadline; state unknown' if stuck_relay
                             else 'killed; reaped')
            statuses = sorted(value for key, value in items.items() if key.startswith('relay-init-fd-'))
            self.assertEqual(len(statuses), 2)  # 交出讀取端後還在本程序的兩個描述符都各自有處置結果
            self.assertTrue(any(value.startswith('release-failed:RuntimeError') for value in statuses), statuses)
            self.assertTrue(any(value == rl.NOT_CONFIRMED for value in statuses), statuses)
            release.set()
            time.sleep(0.2)
            rl._close_once = original_close_once
            if stuck_relay:
                relay.real_wait(5)
            for name in leaked:  # 拋錯的那一項沒有 close：測試自己收
                os.close(int(name.rsplit('-', 1)[1]))

    def test_acks_read_after_the_deadline_do_not_count(self):
        r, w = os.pipe()
        os.set_blocking(r, False)
        saved = (rl.RECORD_ACK, dict(rl.RECORD_COUNTERS))
        self.addCleanup(lambda: (setattr(rl, 'RECORD_ACK', saved[0]), rl.RECORD_COUNTERS.update(saved[1])))
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        rl.RECORD_ACK = r
        rl.RECORD_COUNTERS.update(sent=1, acked=0, failed=False, unconfirmed=0, late=0)
        os.write(w, b'.')
        rl._collect_acks(0, time.monotonic() - 0.01)
        self.assertEqual((rl.RECORD_COUNTERS['acked'], rl.RECORD_COUNTERS['late']), (0, 1))
        self.assertFalse(rl.records_confirmed())

    def test_an_exhausted_deadline_is_not_waited_on_again(self):
        # 中繼卡住（stderr 滿）且期限已用完：只做一次不等待的結束與回收，不再多等
        script = (
            'import os, sys, time; sys.path.insert(0, %r); import reader_launch as rl\n'
            'r, w = os.pipe(); os.set_blocking(w, False)\n'
            'try:\n'
            '    while True: os.write(w, b"x" * 4096)\n'
            'except BlockingIOError: pass\n'
            'os.set_blocking(w, True); saved = os.dup(2); os.dup2(w, 2)\n'
            'relay = rl.start_record_relay()\n'
            'rl.log("stuck", time.monotonic() + 0.1)\n'
            'start = time.monotonic(); ok = rl.shutdown_record_relay(time.monotonic() - 0.01)\n'
            'elapsed = time.monotonic() - start\n'
            'relay.wait(2)\n'
            'os.write(saved, ("%%s %%.3f %%s\\n" %% (ok, elapsed, rl.RELAY is None)).encode())\n'
        ) % str(HERE)
        result = subprocess.run([sys.executable, '-B', '-c', script], capture_output=True, timeout=60)
        ok, elapsed, cleared = result.stderr.decode().split()
        self.assertEqual((ok, cleared), ('False', 'True'))
        self.assertLess(float(elapsed), 0.05)
        # 部分初始化失敗、期限已用完：一樣不等待
        original_blocking = rl.os.set_blocking
        rl.os.set_blocking = lambda fd, flag: (_ for _ in ()).throw(OSError(errno.EBADF, 'simulated'))
        self.addCleanup(setattr, rl.os, 'set_blocking', original_blocking)
        started = time.monotonic()
        self.assertIsNone(rl.start_record_relay(deadline=time.monotonic() - 0.01))
        self.assertLess(time.monotonic() - started, 0.5)  # 只含啟動中繼本身的時間

    def test_a_non_os_error_during_relay_initialization_is_cleaned_up_and_raised(self):
        started, original_popen, original_blocking = [], rl.subprocess.Popen, rl.os.set_blocking

        def popen(*args, **kwargs):
            child = original_popen(*args, **kwargs)
            started.append(child)
            return child

        def failing(fd, flag):
            raise KeyboardInterrupt()
        rl.subprocess.Popen, rl.os.set_blocking = popen, failing
        self.addCleanup(setattr, rl.subprocess, 'Popen', original_popen)
        self.addCleanup(setattr, rl.os, 'set_blocking', original_blocking)
        before = set(os.listdir('/dev/fd'))
        with self.assertRaises(KeyboardInterrupt):
            rl.start_record_relay(deadline=time.monotonic() + 1)
        rl.subprocess.Popen, rl.os.set_blocking = original_popen, original_blocking
        started[0].wait(2)
        self.assertEqual(set(os.listdir('/dev/fd')), before)

    @unittest.skipUnless(sys.platform == 'darwin', 'main() 只在 macOS 進入收尾路徑')
    def test_main_still_shuts_the_relay_down_when_finish_or_log_raise(self):
        argv = ['--mount', '/v', '--volume-uuid', 'U', '--root', 'a', '--site', 'b', '--logical-root', LOGICAL,
                '--socket-dir', '/r', '--socket-group', '0', '--allowed-uid', '0', '--trusted-uid', '0',
                '--producer-lock', 'a/x.lock', '--node', '/x', '--node-sha256', '0', '--python', '/y', '--python-sha256', '0',
                '--python-prefix', '/', '--python-prefix-digest', '0', '--program-digest', '0']
        seen = {}
        names = ('start_record_relay', 'shutdown_record_relay', 'log', 'prepare', 'finish', 'install_signal_handlers')
        saved = {name: getattr(rl, name) for name in names}
        self.addCleanup(lambda: [setattr(rl, name, value) for name, value in saved.items()])
        rl.install_signal_handlers = lambda: None
        rl.start_record_relay = lambda *a, **k: object()
        rl.shutdown_record_relay = lambda deadline: seen.setdefault('shutdown', []).append(deadline) or True

        def refuse(args, state=None, **kwargs):
            state['worker'] = None
            raise rb.BoundaryError('synthetic_refusal')
        rl.prepare = refuse

        def finish_raises(state, child, deadline=None, stop_code=None, extra=()):
            state['deadline'] = 777.0
            raise RuntimeError('cannot start cleanup threads')
        rl.finish = finish_raises
        rl.log = lambda message, deadline, fd=None: True
        self.assertEqual(rl.main(argv), 2)
        self.assertEqual(seen['shutdown'], [777.0])  # finish 拋錯，中繼收尾照樣執行（同一期限）
        seen.clear()
        rl.finish = saved['finish']

        def log_raises(message, deadline, fd=None):
            raise RuntimeError('log failed')
        rl.log = log_raises
        self.assertEqual(rl.main(argv), 2)
        self.assertEqual(len(seen['shutdown']), 1)
        # 中斷路徑（結束碼原本是 0）：收尾的 log 拋錯 → 不得以 0 結束，中繼仍收尾
        seen.clear()

        def interrupted(args, state=None, **kwargs):
            raise rl.Interrupted(signal.SIGTERM)
        rl.prepare = interrupted
        self.assertEqual(rl.main(argv), 1)
        self.assertEqual(len(seen['shutdown']), 1)

    @unittest.skipUnless(sys.platform == 'darwin', 'main() 只在 macOS 進入收尾路徑')
    def test_check_only_output_is_written_after_the_relay_and_bounded_by_the_same_deadline(self):
        argv = ['--mount', '/v', '--volume-uuid', 'U', '--root', 'a', '--site', 'b', '--logical-root', LOGICAL,
                '--socket-dir', '/r', '--socket-group', '0', '--allowed-uid', '0', '--trusted-uid', '0',
                '--producer-lock', 'a/x.lock', '--node', '/x', '--node-sha256', '0', '--python', '/y', '--python-sha256', '0',
                '--python-prefix', '/', '--python-prefix-digest', '0', '--program-digest', '0', '--check-only']
        events = []
        names = ('start_record_relay', 'shutdown_record_relay', 'log', 'prepare', 'install_signal_handlers',
                 'CLEANUP_TIMEOUT', 'emit_by')
        saved = {name: getattr(rl, name) for name in names}
        self.addCleanup(lambda: [setattr(rl, name, value) for name, value in saved.items()])
        rl.install_signal_handlers = lambda: None
        rl.start_record_relay = lambda *a, **k: object()
        rl.shutdown_record_relay = lambda deadline: events.append(('shutdown', deadline)) or True
        rl.log = lambda message, deadline, fd=None: True
        rl.CLEANUP_TIMEOUT = 0.4
        rl.emit_by = lambda text, deadline, fd=1: events.append(('emit', deadline)) or saved['emit_by'](text, deadline, fd)

        def prepare(args, state=None, **kwargs):
            state.update(worker=None, endpoint=None, mountFd=None, receipt={'check': 'ok'})
        rl.prepare = prepare
        # stdout 接到已滿、沒人讀的 pipe：輸出卡住也不拖住收尾，期限內沒寫完就非 0
        r, w = os.pipe()
        os.set_blocking(w, False)
        try:
            while True:
                os.write(w, b'x' * 4096)
        except BlockingIOError:
            pass
        os.set_blocking(w, True)
        saved_stdout = os.dup(1)
        os.dup2(w, 1)
        try:
            started = time.monotonic()
            code = rl.main(argv)
            elapsed = time.monotonic() - started
        finally:
            os.dup2(saved_stdout, 1)
            os.close(saved_stdout)
            os.close(r)  # 卡住的輸出執行緒拿到 EPIPE 後結束
            os.close(w)
        self.assertEqual(code, 1)
        self.assertLess(elapsed, 0.9)
        self.assertEqual([name for name, _ in events], ['shutdown', 'emit'])  # 中繼先收尾，之後才輸出
        self.assertEqual(events[0][1], events[1][1])                         # 同一個期限
        # 正常的 stdout：輸出在中繼收尾之後、同一期限內寫完，結束碼 0
        events.clear()
        r, w = os.pipe()
        saved_stdout = os.dup(1)
        os.dup2(w, 1)
        try:
            code = rl.main(argv)
        finally:
            os.dup2(saved_stdout, 1)
            os.close(saved_stdout)
            os.close(w)
        with os.fdopen(r, 'rb') as out:
            self.assertEqual(json.loads(out.read()), {'check': 'ok'})
        self.assertEqual(code, 0)
        self.assertEqual([name for name, _ in events], ['shutdown', 'emit'])

    def test_partial_relay_initialization_failure_leaves_nothing_behind(self):
        before = set(os.listdir('/dev/fd'))
        self.assertIsNone(rl.start_record_relay(python='/nonexistent/python'))
        self.assertEqual(set(os.listdir('/dev/fd')), before)

    def test_cleanup_outcome_is_structured_not_read_from_the_record_text(self):
        endpoint = rb.SocketEndpoint(str(self.base / 'r-unknown'), os.getegid(), [ME])
        endpoint.open_directory()
        endpoint.acquire()
        rl.bind_endpoint(endpoint)
        self.addCleanup(setattr, rl, 'log', rl.log)
        rl.log = lambda message, deadline=None: True
        state = {'worker': None, 'endpoint': endpoint, 'mountFd': None}
        report = rl.finish(state, None, deadline=time.monotonic() + 5.0)
        self.assertTrue(any('r-unknown' in item for item in report))
        self.assertTrue(state['cleanupConfirmed'])  # 端點路徑含這些字，但資源都已釋放、紀錄送達

    def test_records_without_delivery_confirmation_are_counted_unconfirmed(self):
        lines = record_pipe(self)
        self.assertTrue(rl.log('first', time.monotonic() + 1))
        self.assertTrue(rl.records_confirmed())
        rl.RECORD_COUNTERS['failed'] = True  # 中繼回報寫入失敗
        self.assertFalse(rl.log('second', time.monotonic() + 1))
        self.assertFalse(rl.records_confirmed())
        self.assertEqual(lines, ['first'])

    def test_unconfirmed_cleanup_or_record_is_never_a_successful_exit(self):
        self.capture_log()
        rl.log = lambda message, deadline=None: not message.startswith('MONITOR_READER_CLEANUP')  # 紀錄沒送達
        state = {'worker': self.worker, 'endpoint': self.endpoint, 'mountFd': None}
        rl.finish(state, None, deadline=time.monotonic() + 5.0)
        self.assertFalse(state['cleanupConfirmed'])
        rl.log = lambda message, deadline=None: True
        state = {'worker': None, 'endpoint': None, 'mountFd': None, 'passed': ['x']}

        class Stuck:
            pid = 4545

            def poll(self):
                return None

            def kill(self):
                pass

            def wait(self, timeout=None):
                raise subprocess.TimeoutExpired('service', timeout)
        rl.finish(state, Stuck(), deadline=time.monotonic() + 0.1)
        self.assertFalse(state['cleanupConfirmed'])  # 資源未確認：即使紀錄送達也不算成功

    def test_a_process_reaped_after_the_deadline_is_not_reported_reaped(self):
        class Late:
            pid = 4343

            def poll(self):
                return 0

            def kill(self):
                pass

            def wait(self, timeout=None):
                time.sleep(0.3)  # 觀察到結束時已過期限
                return 0
        self.capture_log()
        state = {'worker': None, 'endpoint': None, 'mountFd': None}
        report = rl.finish(state, Late(), deadline=time.monotonic() + 0.1)
        # 回收在執行緒裡：期限當下仍在 wait（not reaped）或期限後才回來（exit not confirmed），都不記成已回收
        self.assertTrue(any(item.startswith(('service pid=4343 exit not confirmed before cleanup deadline',
                                             'service pid=4343 not reaped by deadline')) for item in report), report)
        self.assertFalse(any('pid=4343 reaped' in item for item in report))

    def test_a_close_thread_scheduled_too_late_hands_its_responsibility_back_exactly_once(self):
        # 執行緒已啟動但在結果固定之前還沒被排程：結果固定時收回責任（retained、NOT_ATTEMPTED），執行緒之後也不會 close
        box, closed, gate = {'lock': threading.Lock()}, [], threading.Event()

        def close():
            closed.append(1)

        def late():
            gate.wait(3)
            rl._timed_close('x', close, time.monotonic() + 5, box)
        worker = threading.Thread(target=late, daemon=True)
        worker.start()
        results, retained = {}, {}
        rl.settle_closes([('x', worker, box, close)], time.monotonic() + 0.05, results, retained)
        gate.set()
        worker.join(3)
        self.assertEqual(results['x'], rl.NOT_ATTEMPTED)
        self.assertIs(retained['x'], close)
        self.assertEqual(closed, [])  # 沒有被處置兩次

    def test_a_close_thread_that_starts_after_the_deadline_does_not_close(self):
        box = {}
        closed = []
        rl._timed_close('x', lambda: closed.append(1), time.monotonic() - 0.01, box)
        self.assertEqual((box, closed), ({'attempted': False}, []))

    def test_log_is_not_started_after_the_deadline(self):
        writes = []
        original = rl.os.write
        rl.os.write = lambda fd, data: writes.append(data) or original(fd, data)
        self.addCleanup(setattr, rl.os, 'write', original)
        self.assertFalse(rl.log('late', time.monotonic() - 0.01))
        self.assertEqual(writes, [])

    def test_a_blocked_log_write_is_ended_at_the_deadline_and_reported_unconfirmed(self):
        # stderr 接到已滿、沒人讀的 pipe：寫入的子行程在期限當下被結束，之後不會再寫出；回傳未確認。
        script = (
            'import os, sys, time; sys.path.insert(0, %r); import reader_launch as rl\n'
            'r, w = os.pipe(); os.set_blocking(w, False)\n'
            'try:\n'
            '    while True: os.write(w, b"x" * 4096)\n'
            'except BlockingIOError: pass\n'
            'os.set_blocking(w, True); saved = os.dup(2); os.dup2(w, 2)\n'
            'start = time.monotonic(); ok = rl.log("blocked line", time.monotonic() + 0.4)\n'
            'elapsed = time.monotonic() - start\n'
            'os.set_blocking(r, False)\n'
            'drained = b""\n'
            'while True:\n'
            '    try:\n'
            '        block = os.read(r, 65536)\n'
            '    except BlockingIOError: break\n'
            '    if not block: break\n'
            '    drained += block\n'
            'time.sleep(0.3)\n'
            'try: late = os.read(r, 65536)\n'
            'except BlockingIOError: late = b""\n'
            'os.write(saved, ("%%s %%.3f %%s\\n" %% (ok, elapsed, b"blocked line" in drained + late)).encode())\n'
        ) % str(HERE)
        result = subprocess.run([sys.executable, '-B', '-c', script], capture_output=True, timeout=60)
        ok, elapsed, written = result.stderr.decode().split()
        self.assertEqual((ok, written), ('False', 'False'))
        self.assertLess(float(elapsed), 0.9)

    def test_a_stuck_close_does_not_hold_up_the_others_and_results_are_fixed_at_the_deadline(self):
        original = rl._close_once
        release = threading.Event()

        def slow(name, close):
            if name == 'lock':
                release.wait(5)
            return original(name, close)
        rl._close_once = slow
        self.addCleanup(setattr, rl, '_close_once', original)
        self.addCleanup(release.set)
        state = {'endpoint': self.endpoint, 'deadline': time.monotonic() + 0.4}
        started = time.monotonic()
        results = rl.close_registered(state)
        self.assertLess(time.monotonic() - started, 0.9)
        self.assertEqual(results, {'listener': 'released', 'socket-dir': 'released',
                                   'lock': 'not confirmed before cleanup deadline; state unknown'})
        release.set()
        time.sleep(0.2)  # 卡住的關閉在期限後才完成：不改寫期限當下已固定的結果
        self.assertEqual(state['released']['lock'], 'not confirmed before cleanup deadline; state unknown')


@unittest.skipUnless(sys.platform == 'darwin', 'macOS LOCAL_PEERPID')
class EndpointConfirmation(Codes, unittest.TestCase):
    """就緒前證明路徑上的端點就是本次服務 listen 的那個（LOCAL_PEERPID 等於服務 pid，取樣區間內同一 inode）。"""

    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53e-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        os.chmod(self.base, 0o755)
        self.endpoint = rb.SocketEndpoint(str(self.base / 'r'), os.getegid(), [ME])
        self.endpoint.open_directory()
        self.endpoint.acquire()
        rl.bind_endpoint(self.endpoint)
        self.addCleanup(lambda: self.endpoint.listener and self.endpoint.listener.close())

    def listen_in_child(self, fd):
        # 由子行程 listen（與正式流程相同：supervisor bind、服務 listen）
        code = ('import os, socket, sys, time; s = socket.socket(fileno=int(sys.argv[1])); s.listen(4); '
                'print("L", flush=True); c, _ = s.accept(); c.close(); time.sleep(5)')
        child = subprocess.Popen([sys.executable, '-c', code, str(fd)], pass_fds=(fd,), stdout=subprocess.PIPE)
        self.addCleanup(lambda: (child.kill(), child.wait()))
        self.assertEqual(child.stdout.readline().strip(), b'L')
        return child

    def test_the_listening_service_is_confirmed(self):
        child = self.listen_in_child(self.endpoint.listener.fileno())
        self.assertTrue(rl.confirm_endpoint(self.endpoint, child))

    def test_a_different_listener_at_the_same_name_is_not_confirmed(self):
        child = self.listen_in_child(self.endpoint.listener.fileno())
        os.unlink(self.base / 'r/reader.sock')
        impostor = socket.socket(socket.AF_UNIX)
        old = os.umask(0o117)
        try:
            impostor.bind(str(self.base / 'r/reader.sock'))
        finally:
            os.umask(old)
        impostor.listen(1)
        self.addCleanup(impostor.close)
        self.assertFalse(rl.confirm_endpoint(self.endpoint, child))  # 名稱指向別的 socket（另一個 inode／listener）

    def test_wrong_pid_or_missing_endpoint_is_not_confirmed(self):
        child = self.listen_in_child(self.endpoint.listener.fileno())

        class Other:
            pid = child.pid + 100000
        self.assertFalse(rl.confirm_endpoint(self.endpoint, Other()))
        os.unlink(self.base / 'r/reader.sock')
        self.assertFalse(rl.confirm_endpoint(self.endpoint, child))

    def test_socket_group_comes_from_the_directory_at_creation(self):
        info = os.lstat(self.base / 'r/reader.sock')
        self.assertEqual((info.st_gid, stat.S_IMODE(info.st_mode)), (os.getegid(), 0o660))


class EndpointPremise(Codes, unittest.TestCase):
    """單帳號信任模型下程式可驗的放行條件：socket 目錄 owner 是本身分且 0700、持有 reader lock、
    端點 owner／mode／身分相符、bind 前沒有殘留。任一不符都拒絕（合成 fixture，不碰真卷）。"""

    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53p-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        os.chmod(self.base, 0o755)
        self.endpoint = rl.ReaderEndpoint(str(self.base / 'r'), os.getegid(), [ME])
        self.endpoint.open_directory()
        self.endpoint.acquire()
        self.addCleanup(self.release)
        self.state = {'endpoint': self.endpoint, **acceptance_state(self, self.base, self.base / 'r')}

    def release(self):
        rl.close_registered({'endpoint': self.endpoint})

    def refused(self, expected_bound):
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.verify_endpoint_premise(self.state, endpoint_expected=expected_bound)
        return caught.exception.code

    def test_owner_only_directory_held_lock_and_matching_endpoint_pass(self):
        self.assertEqual(stat.S_IMODE(os.lstat(self.base / 'r').st_mode), 0o700)
        rl.verify_endpoint_premise(self.state, endpoint_expected=False)
        rl.bind_endpoint(self.endpoint)
        rl.verify_endpoint_premise(self.state, endpoint_expected=True)

    def test_directory_mode_or_owner_mismatch_is_refused(self):
        os.chmod(self.base / 'r', 0o750)
        self.assertEqual(self.refused(False), 'endpoint_premise_directory')
        os.chmod(self.base / 'r', 0o700)
        other = rl.ReaderEndpoint(str(self.base / 'r'), os.getegid(), [ME], owner=ME + 1)
        other._dir_fd, other._lock_fd = self.endpoint._dir_fd, self.endpoint._lock_fd
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.verify_endpoint_premise({**self.state, 'endpoint': other}, endpoint_expected=False)
        self.assertEqual(caught.exception.code, 'endpoint_premise_directory')

    def test_lock_not_held_or_replaced_is_refused_and_a_second_holder_is_refused(self):
        second = rl.ReaderEndpoint(str(self.base / 'r'), os.getegid(), [ME])
        second.open_directory()
        self.addCleanup(lambda: rl.close_registered({'endpoint': second}))
        with self.assertRaises(rb.BoundaryError) as caught:
            second.acquire()  # 未持鎖的第二個寫入者拿不到鎖
        self.assertEqual(caught.exception.code, 'socket_endpoint_live')
        self.assertEqual(self._code({**self.state, 'endpoint': second}), 'endpoint_premise_lock')
        # lock 檔被換掉：持有的描述符不再指向目錄裡的 lock
        (self.base / 'r/replacement').write_text('')
        os.chmod(self.base / 'r/replacement', 0o600)
        os.replace(self.base / 'r/replacement', self.base / 'r/reader.sock.lock')
        self.assertEqual(self.refused(False), 'endpoint_premise_lock')

    def _code(self, state):
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.verify_endpoint_premise(state, endpoint_expected=False)
        return caught.exception.code

    def test_leftover_endpoint_before_bind_is_refused(self):
        stale = socket.socket(socket.AF_UNIX)
        stale.bind(str(self.base / 'r/reader.sock'))
        stale.close()
        self.assertEqual(self.refused(False), 'socket_exists')

    def test_endpoint_mode_owner_or_identity_mismatch_after_bind_is_refused(self):
        rl.bind_endpoint(self.endpoint)
        os.chmod(self.base / 'r/reader.sock', 0o666)
        self.assertEqual(self.refused(True), 'endpoint_premise_endpoint')
        os.chmod(self.base / 'r/reader.sock', 0o660)
        real = self.endpoint._entry()
        forged = os.stat_result((real.st_mode, real.st_ino, real.st_dev, real.st_nlink, ME + 1, real.st_gid,
                                 real.st_size, 0, 0, 0))
        self.endpoint._entry = lambda: forged  # owner 不符（非 root 無法真的 chown，以注入的取樣驗判定）
        self.assertEqual(self.refused(True), 'endpoint_premise_endpoint')
        del self.endpoint._entry
        os.unlink(self.base / 'r/reader.sock')
        other = socket.socket(socket.AF_UNIX)
        old = os.umask(0o117)
        try:
            other.bind(str(self.base / 'r/reader.sock'))  # 同 owner／mode、不同 inode
        finally:
            os.umask(old)
        self.addCleanup(other.close)
        self.assertEqual(self.refused(True), 'endpoint_premise_endpoint')

    def test_missing_or_changed_approved_config_is_refused(self):
        self.assertEqual(self._code({'endpoint': self.endpoint}), 'approved_config_missing')
        config = Path(rl.APPROVED_CONFIG)
        record = json.loads(config.read_text())
        record['acceptedAt'] = '2026-12-02T00:00:00+0800'  # 啟動後設定被換成另一份（仍合法）：不是同一份
        config.write_text(json.dumps(record))
        self.assertEqual(self.refused(False), 'approved_config_changed')

    def test_a_ha_acceptance_record_removed_or_changed_after_start_stops_go_and_bind(self):
        # 放行條件每次都重核 HA 記錄：bind 前與送 GO 前若記錄被移走或改成不符，就拒絕
        rl.verify_endpoint_premise(self.state, endpoint_expected=False)
        ha = Path(rl.ha_record_path(rl.approved_home(ME)))
        saved = ha.read_bytes()
        ha.unlink()
        self.assertEqual(self.refused(False), 'ha_acceptance_missing')
        record = json.loads(saved)
        record['checkedAt'] = '2026-12-02T13:00:00+08:00'  # 合法但不是同一份
        write_ha_record(ha, record)
        self.assertEqual(self.refused(False), 'approved_config_changed')
        write_ha_record(ha, saved)
        rl.verify_endpoint_premise(self.state, endpoint_expected=False)

    def test_there_is_no_flag_or_argument_that_skips_the_premise(self):
        import inspect
        self.assertEqual(list(inspect.signature(rl.verify_endpoint_premise).parameters), ['state', 'endpoint_expected'])
        source = inspect.getsource(rl.parse) + inspect.getsource(rl.supervise)
        for word in ('accepted', 'premise', 'exclusiv', 'skip', 'force', 'no-acceptance', 'insecure', 'approved',
                     'acceptance', 'config'):
            self.assertNotIn(f'--{word}', source)
        self.assertNotIn('exclusivity_accepted', source)


class ApprovedConfig(Codes, unittest.TestCase):
    """root 保管的核准設定：寫死的位置與保管者；綁定實際帳號、完整 LaunchAgent（摘要、鍵集合、執行入口與參數
    逐字）、實際收到的參數、端點、共同鎖、程式摘要、持鎖回收的呼叫方式；每項驗收都是 pass 才接受。
    只用隔離的合成 fixture（位置與保管者在測試行程內暫時改指）；不產生正式設定。"""

    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53a-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        os.chmod(self.base, 0o755)
        if not enforced(str(self.base))[1]:
            self.skipTest('暫存目錄所在檔案系統不執行所有權')
        self.socket_dir = self.base / 'r'
        self.invocation = ['--socket-dir', str(self.socket_dir), '--program-digest', '0' * 64]

    def build(self, invocation=None, **options):
        location = make_approved(self.base / 'approved', self.socket_dir, HERE, '0' * 64,
                                 invocation if invocation is not None else self.invocation, **options)
        use_approved(self, location)
        return location

    def check(self, invocation=None, digest='0' * 64):
        args = SimpleNamespace(socket_dir=str(self.socket_dir), program_digest=digest,
                               invocation=invocation if invocation is not None else list(self.invocation))
        return rl.verify_acceptance(args, str(HERE))

    def refused(self, **kwargs):
        with self.assertRaises(rb.BoundaryError) as caught:
            self.check(**kwargs)
        return caught.exception.code

    def test_a_complete_matching_config_is_accepted_for_the_service_and_the_reclaim_call(self):
        self.build()
        self.assertEqual(self.check()[-2], 'test.ops53.reader')
        self.check(invocation=self.invocation + ['--reclaim'])
        self.check(invocation=self.invocation + ['--check-only'])

    def test_the_production_location_and_custodian_are_fixed(self):
        self.assertEqual(rl.APPROVED_ACCOUNT, 'chenkuichen')
        self.assertEqual(rl.APPROVED_CONFIG, '/Library/Application Support/jcv-ops/ops53-reader-approved.json')
        self.assertEqual(rl.APPROVED_OWNERS, frozenset({0}))
        self.assertEqual(rl.LAUNCH_AGENTS_DIR, '/Library/LaunchAgents')

    def test_config_not_held_by_the_custodian_or_unprotected_is_refused(self):
        location = self.build()
        rl.APPROVED_OWNERS = frozenset({0})  # 合成檔由本身分擁有：保管者只有 root 時一律拒絕（呼叫者無法自填）
        if ME != 0:
            self.assertEqual(self.refused(), 'approved_config_untrusted')
        rl.APPROVED_OWNERS = frozenset(location['owners'])
        os.chmod(location['config'], 0o666)
        self.assertEqual(self.refused(), 'approved_config_untrusted')
        os.chmod(location['config'], 0o644)
        os.chmod(Path(location['config']).parent, 0o775)  # 直屬目錄他人可寫
        self.assertEqual(self.refused(), 'approved_config_untrusted')
        os.chmod(Path(location['config']).parent, 0o755)
        os.link(location['config'], Path(location['config']).parent / 'second')
        self.assertEqual(self.refused(), 'approved_config_untrusted')
        os.unlink(Path(location['config']).parent / 'second')
        os.unlink(location['config'])
        self.assertEqual(self.refused(), 'approved_config_untrusted')

    def test_an_account_other_than_the_approved_one_is_refused(self):
        self.build()
        rl.APPROVED_ACCOUNT = 'someone-else'  # 設定與執行身分一致，但不是裁決的核准帳號
        self.assertEqual(self.refused(), 'approved_account_mismatch')

    def test_the_actual_launch_source_must_be_the_approved_launch_agent_job(self):
        location = self.build()
        program, label, pid = location['program'], location['label'], os.getpid()
        for text_change, identity, code in [
                ({}, (pid, 4242), 'launch_source_mismatch'),                       # 父行程不是 launchd
                ({'pid': pid + 1}, (pid, 1), 'launch_source_mismatch'),            # launchd 的工作是別的行程
                ({'program': program[:-1]}, (pid, 1), 'launch_source_mismatch'),   # 實際參數少一個
                ({'program': program + ['--x']}, (pid, 1), 'launch_source_mismatch'),
                ({'path': '/Users/x/Library/LaunchAgents/test.ops53.reader.plist'}, (pid, 1), 'launch_source_mismatch'),
                ({'kind': 'LaunchDaemon'}, (pid, 1), 'launch_source_mismatch'),
                ({'state': 'not running'}, (pid, 1), 'launch_source_mismatch'),
                ({'extra': '\tpid = 1\n'}, (pid, 1), 'launch_source_unverifiable'),  # 重複欄位
        ]:
            options = {'pid': pid, 'program': program, **text_change}
            rl.query_launch_job = lambda l, u, o=options: launch_job_text(l, u, o['program'], o['pid'], path=o.get('path'),
                                                                          kind=o.get('kind', 'LaunchAgent'),
                                                                          state=o.get('state', 'running'),
                                                                          extra=o.get('extra', ''))
            rl.process_identity = lambda i=identity: i
            self.assertEqual(self.refused(), code, text_change or identity)
        for text in ['', 'garbage\n', launch_job_text(label, ME, program, pid)[:-2] + '\n',
                     launch_job_text(label, ME, program, pid).replace('\targuments = {\n', '\targuments = {\n\t\t\tx\n')]:
            rl.query_launch_job = lambda l, u, t=text: t
            rl.process_identity = lambda: (pid, 1)
            self.assertEqual(self.refused(), 'launch_source_unverifiable', text[:40])
        # 只驗不啟動的檢查不送 GO、不動端點：不查 launchd
        rl.query_launch_job = lambda l, u: (_ for _ in ()).throw(AssertionError('not queried'))
        self.check(invocation=self.invocation + ['--check-only'])
        # 回收會動端點：一樣要 launchd 出處（它自己的 LaunchAgent、完整入口與釘選）
        rl.query_launch_job = lambda l, u: launch_job_text(l, u, location['programs'][l], pid)
        rl.process_identity = lambda: (pid, 4242)
        self.assertEqual(self.refused(invocation=self.invocation + ['--reclaim']), 'launch_source_mismatch')
        rl.process_identity = lambda: (pid, 1)
        rl.query_launch_job = lambda l, u: launch_job_text(l, u, location['programs'][label], pid)  # 服務的參數冒充
        self.assertEqual(self.refused(invocation=self.invocation + ['--reclaim']), 'launch_source_mismatch')
        rl.query_launch_job = lambda l, u: launch_job_text(l, u, location['programs'][l], pid)
        self.check(invocation=self.invocation + ['--reclaim'])
        # launchd 生效設定帶了工作目錄：不是核准設定
        rl.query_launch_job = lambda l, u: launch_job_text(l, u, location['programs'][l], pid,
                                                           extra='\tworking directory = /tmp\n')
        self.assertEqual(self.refused(), 'launch_source_mismatch')

    def test_go_and_reclaim_require_a_valid_ha_acceptance_record_and_check_only_does_not(self):
        # HA 12/3：生效設定採安裝時人工驗收。記錄有效且與磁碟 plist、程式摘要相符才放行服務與回收；缺件拒絕
        location = self.build(ha=False)
        for invocation in (self.invocation, self.invocation + ['--reclaim']):
            self.assertEqual(self.refused(invocation=invocation), 'ha_acceptance_missing')
        self.check(invocation=self.invocation + ['--check-only'])  # 只驗不啟動的檢查不需要記錄
        self.assertFalse(Path(location['ha']).exists())           # 程式不自行製證：拒絕後仍不存在
        write_ha_record(location['ha'], synthetic_ha_record(location['label'], location['plistSha'],
                                                            location['reclaimLabel'], location['reclaimPlistSha'], '0' * 64))
        self.check()
        self.check(invocation=self.invocation + ['--reclaim'])

    def test_ha_acceptance_records_that_are_unprotected_or_malformed_are_refused(self):
        location = self.build()
        good = synthetic_ha_record(location['label'], location['plistSha'], location['reclaimLabel'],
                                   location['reclaimPlistSha'], '0' * 64)
        ha = Path(location['ha'])
        cases = [  # (內容, 權限, 預期拒絕碼)
            (good, 0o644, 'ha_acceptance_missing'), (good, 0o640, 'ha_acceptance_missing'),
            (good, 0o400, 'ha_acceptance_missing'), (good, 0o700, 'ha_acceptance_missing'),
            (b'{not json', 0o600, 'ha_acceptance_invalid'), (b'', 0o600, 'ha_acceptance_invalid'),
            (dict(good, schema='ops53-reader-ha-acceptance/0'), 0o600, 'ha_acceptance_invalid'),
            (dict(good, extra=1), 0o600, 'ha_acceptance_invalid'),
            ({k: v for k, v in good.items() if k != 'checkedAt'}, 0o600, 'ha_acceptance_invalid'),
            (dict(good, checks=dict(good['checks'], noAutoReclaimTrigger='fail')), 0o600, 'ha_acceptance_invalid'),
            (dict(good, checks={k: 'pass' for k in list(rl.HA_CHECKS)[:-1]}), 0o600, 'ha_acceptance_invalid'),
            (dict(good, checkedBy=' '), 0o600, 'ha_acceptance_invalid'),
            (dict(good, checkedAt='2026-12-03T12:00:00'), 0o600, 'ha_acceptance_invalid'),   # 沒有時區
            (dict(good, checkedAt='yesterday'), 0o600, 'ha_acceptance_invalid'),
            (dict(good, checkedAt='2999-01-01T00:00:00+00:00'), 0o600, 'ha_acceptance_invalid'),  # 未來時間
            (dict(good, account='someone-else'), 0o600, 'ha_acceptance_mismatch'),
            (dict(good, service=dict(good['service'], plistSha256='f' * 64)), 0o600, 'ha_acceptance_mismatch'),
            (dict(good, reclaim=dict(good['reclaim'], plistSha256='f' * 64)), 0o600, 'ha_acceptance_mismatch'),
            (dict(good, service=dict(good['service'], label='other.label')), 0o600, 'ha_acceptance_mismatch'),
            (dict(good, programDigest='1' * 64), 0o600, 'ha_acceptance_mismatch'),
        ]
        for content, mode, code in cases:
            write_ha_record(ha, content, mode)
            for invocation in (self.invocation, self.invocation + ['--reclaim']):
                self.assertEqual(self.refused(invocation=invocation), code, (content, oct(mode)))
        # symlink、第二個連結、目錄可被他人寫：都不算受控記錄
        write_ha_record(ha.with_name('elsewhere.json'), good)
        ha.unlink()
        ha.symlink_to(ha.with_name('elsewhere.json'))
        self.assertEqual(self.refused(), 'ha_acceptance_missing')
        ha.unlink()
        os.link(ha.with_name('elsewhere.json'), ha)
        self.assertEqual(self.refused(), 'ha_acceptance_missing')
        ha.unlink()
        write_ha_record(ha, good)
        self.check()
        os.chmod(ha.parent, 0o750)  # 狀態根不是恰好 0700
        self.assertEqual(self.refused(), 'ha_acceptance_missing')
        os.chmod(ha.parent, 0o700)
        self.check()

    def test_a_changed_plist_or_program_needs_a_new_ha_acceptance(self):
        # plist 改動（核准設定也跟著更新）或程式改動：舊的 HA 記錄不再相符 → 拒絕，必須重新驗收
        location = self.build()
        stale = json.loads(Path(location['ha']).read_text())
        self.build(plist_change={'ThrottleInterval': 30}, ha=False)
        write_ha_record(rl.ha_record_path(rl.approved_home(ME)), stale)
        self.assertEqual(self.refused(), 'ha_acceptance_mismatch')
        self.build()  # 重新驗收（新記錄帶新摘要）
        self.check()
        self.assertEqual(self.refused(digest='1' * 64), 'approved_program_mismatch')  # 核准設定先擋
        location = self.build(change={'programDigest': '1' * 64}, ha=False)
        write_ha_record(location['ha'], stale)  # 記錄還是舊程式摘要
        self.assertEqual(self.refused(digest='1' * 64), 'ha_acceptance_mismatch')

    def test_the_program_never_writes_the_ha_acceptance_record(self):
        import inspect
        location = self.build()
        before = os.stat(location['ha'])
        before_bytes = Path(location['ha']).read_bytes()
        self.check()
        self.check(invocation=self.invocation + ['--reclaim'])
        after = os.stat(location['ha'])
        self.assertEqual((before.st_ino, before.st_mtime_ns, before.st_size), (after.st_ino, after.st_mtime_ns, after.st_size))
        self.assertEqual(Path(location['ha']).read_bytes(), before_bytes)
        source = inspect.getsource(rl)
        # 記錄路徑只在讀取函式裡被開啟（唯讀旗標）；沒有任何寫入、建立、改名到它的程式
        # 定義一次、ha_record_path 組路徑一次、read_ha_record 唯讀開啟一次；沒有舊位置常數
        self.assertEqual(source.count('HA_RECORD_NAME'), 3)
        self.assertNotIn('HA_ACCEPTANCE =', source)
        reader = inspect.getsource(rl.read_ha_record)
        self.assertIn('os.O_RDONLY', reader)
        for word in ('O_WRONLY', 'O_RDWR', 'O_CREAT', 'write', 'rename', 'replace'):
            self.assertNotIn(word, reader)

    def test_the_real_launchd_query_refuses_when_no_approved_job_exists(self):
        # 正式路徑：本測試行程不是 launchd 啟動的工作，也不存在這個 label（唯讀查詢）；一律拒絕
        saved = (rl.query_launch_job, rl.process_identity)
        self.addCleanup(lambda: (setattr(rl, 'query_launch_job', saved[0]), setattr(rl, 'process_identity', saved[1])))
        self.build()
        rl.query_launch_job, rl.process_identity = ORIGINAL_QUERY, ORIGINAL_IDENTITY
        self.assertIn(self.refused(), {'launch_source_mismatch', 'launch_source_unverifiable'})
        # 合成 home 沒有記錄（不碰真人 home）→ 在查 launchd 之前拒絕
        empty = make_synthetic_home(self.base / 'empty-home')
        rl.approved_home = lambda uid: str(empty)
        self.assertEqual(self.refused(), 'ha_acceptance_missing')
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.query_launch_job('test.ops53.reader.does-not-exist', ME)
        self.assertEqual(caught.exception.code, 'launch_source_unverifiable')

    def test_wrong_account_endpoint_lock_program_or_shape_is_refused(self):
        for change, code in [({'account': {'uid': ME + 1, 'name': 'someone'}}, 'approved_account_mismatch'),
                             ({'socketDir': '/elsewhere'}, 'approved_endpoint_mismatch'),
                             ({'endpoint': f'{self.socket_dir}/other.sock'}, 'approved_endpoint_mismatch'),
                             ({'lock': f'{self.socket_dir}/other.lock'}, 'approved_endpoint_mismatch'),
                             ({'programDigest': '1' * 64}, 'approved_program_mismatch'),
                             ({'schema': 'other'}, 'approved_config_invalid'),
                             ({'extra': 1}, 'approved_config_invalid')]:
            self.build(change=change)
            self.assertEqual(self.refused(), code, change)

    def test_incomplete_acceptance_is_refused(self):
        for items in [{**{name: 'pass' for name in rl.ACCEPTANCE_ITEMS}, 'sharedLock': 'pending'},
                      {name: 'pass' for name in rl.ACCEPTANCE_ITEMS if name != 'manualReclaim'}]:
            self.build(items=items)
            self.assertEqual(self.refused(), 'acceptance_incomplete')
        self.build(change={'acceptedBy': ' '})
        self.assertEqual(self.refused(), 'acceptance_incomplete')

    def test_the_whole_launch_agent_is_pinned_and_bound_to_the_entry(self):
        for plist_change in [{'Label': 'other.label'}, {'ProgramArguments': ['/usr/bin/perl']},
                             {'EnvironmentVariables': {'X': '1'}}, {'UserName': 'root'}, {'Program': '/bin/sh'}]:
            self.build(plist_change=plist_change)
            self.assertEqual(self.refused(), 'approved_launch_agent_mismatch', plist_change)
        location = self.build()
        plist = Path(location['agents']) / 'test.ops53.reader.plist'
        plist.write_bytes(plist.read_bytes().replace(b'<true/>', b'<false/>'))  # 任何改動：摘要不符
        self.assertEqual(self.refused(), 'approved_launch_agent_mismatch')
        location = self.build()
        os.chmod(Path(location['agents']) / 'test.ops53.reader.plist', 0o666)
        self.assertEqual(self.refused(), 'approved_launch_agent_untrusted')
        # 執行入口不是 /usr/bin/perl reader_entry.pl service
        location = self.build()
        record = json.loads(Path(location['config']).read_text())
        record['launchAgent']['programArguments'][0] = '/bin/sh'
        Path(location['config']).write_text(json.dumps(record))
        self.assertEqual(self.refused(), 'approved_launch_agent_mismatch')

    def test_the_actual_invocation_must_match_the_approved_arguments_exactly(self):
        self.build()
        for invocation in [self.invocation[:-1], self.invocation + ['--trusted-uid', str(ME)],
                           ['--trusted-uid', str(ME)] + self.invocation, self.invocation + ['--reclaim', '--check-only']]:
            self.assertEqual(self.refused(invocation=invocation), 'approved_invocation_mismatch', invocation)
        args = SimpleNamespace(socket_dir=str(self.socket_dir), program_digest='0' * 64)  # 沒有實際參數紀錄
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.verify_acceptance(args, str(HERE))
        self.assertEqual(caught.exception.code, 'approved_invocation_mismatch')

    def test_only_the_approved_locked_reclaim_call_is_a_maintenance_entry(self):
        location = self.build()
        good = json.loads(Path(location['config']).read_text())['maintenance'][0]
        program = location['program']
        for maintenance in [[], [{**good, 'programArguments': program}],
                            [{**good, 'programArguments': ['/bin/rm', '-f', 'x']}],
                            [{**good, 'label': 'test.ops53.reader'}],
                            [{k: v for k, v in good.items() if k != 'plistSha256'}],
                            [good, {**good, 'name': 'extra'}]]:
            self.build(change={'maintenance': maintenance})
            self.assertEqual(self.refused(), 'approved_maintenance_mismatch', maintenance)
        for change in [{'RunAtLoad': True}, {'KeepAlive': True}, {'EnvironmentVariables': {'A': 'b'}}]:
            self.build(reclaim_plist_change=change)  # 回收入口只能手動 kickstart，不能是排程
            self.assertEqual(self.refused(), 'approved_maintenance_mismatch', change)

    def test_the_entry_must_start_from_a_cleared_environment(self):
        location = self.build()
        record = json.loads(Path(location['config']).read_text())
        for program in [location['program'][4:], ['/usr/bin/env', *location['program'][2:]],
                        ['/usr/bin/env', '-i', 'PATH=/usr/bin:/bin', 'LANG=C', 'PERL5OPT=-Mx', *location['program'][4:]]]:
            record['launchAgent']['programArguments'] = program
            Path(location['config']).write_text(json.dumps(record))
            self.assertIn(self.refused(), {'approved_launch_agent_mismatch', 'approved_maintenance_mismatch'}, program[:6])


# ---- 安裝相容（HA 12/3 15:0x）：已核准 SSD 程式樹與內碟 HA 記錄位置 -------------------------------------

NOOWNERS_WORK = Path(os.environ.get('OPS53_NOOWNERS_WORK', str(HERE.parent.parent / '.tmp/OPS-53/install-compat/noowners')))
APPROVED_SHA = '0123456789abcdef' * 2 + '01234567'  # 合成的 40 位「核准 SHA」目錄名


def noowners_work():
    """核准 noowners 卷（boot.APPROVED_PROGRAM_VOLUME）上的合成工作目錄；不在 macOS 或不在該卷上回 None。"""
    if sys.platform != 'darwin' or not str(NOOWNERS_WORK).startswith(boot.APPROVED_PROGRAM_VOLUME + '/'):
        return None
    try:
        NOOWNERS_WORK.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(NOOWNERS_WORK, rb.DIRECTORY_FLAGS)
    except OSError:
        return None
    try:
        return Path(os.path.realpath(NOOWNERS_WORK)) if boot._on_approved_volume(descriptor) else None
    finally:
        os.close(descriptor)


def clear_acl_and_remove(path):
    if sys.platform == 'darwin':
        subprocess.run(['/bin/chmod', '-R', '-N', str(path)], capture_output=True)
    shutil.rmtree(path, True)


def add_acl(path):
    subprocess.run(['/bin/chmod', '+a', 'everyone deny delete', str(path)], check=True)


def remove_acl(path):
    subprocess.run(['/bin/chmod', '-N', str(path)], check=True)


def approved_tree(test, prefix='o53n-'):
    """在核准 noowners 卷上建合成的「已核准程式樹」：<工作目錄>/<暫存>/runtime/jcv-ops/<40 位 SHA>，並在本測試行程內把
    boot.APPROVED_PROGRAM_PARENT 暫時指到合成的 runtime/jcv-ops（正式位置不建立、不讀）。回傳 (base, parent, tree)。"""
    work = noowners_work()
    if work is None:
        test.skipTest('需要 macOS 且工作目錄在 noowners 掛載的核准卷上')
    base = Path(tempfile.mkdtemp(prefix=prefix, dir=work))
    test.addCleanup(clear_acl_and_remove, base)
    parent = base / 'runtime/jcv-ops'
    parent.mkdir(parents=True)
    for directory in (base, base / 'runtime', parent):
        os.chmod(directory, 0o755)
    saved = boot.APPROVED_PROGRAM_PARENT
    boot.APPROVED_PROGRAM_PARENT = str(parent)
    test.addCleanup(setattr, boot, 'APPROVED_PROGRAM_PARENT', saved)
    return base, parent, parent / APPROVED_SHA


def readme_independent_digest():
    """README 安裝說明裡「預期 programDigest 的獨立產製」程式（標記後第一個 python 區塊），逐字取出。"""
    text = (HERE / 'README.md').read_text()
    marker = '<!-- ops53-independent-digest -->'
    assert text.count(marker) == 1
    block = text.split(marker, 1)[1].split('```python\n', 1)[1].split('\n```', 1)[0]
    return block + '\n'


def independent_digest(root):
    result = subprocess.run([sys.executable, '-I', '-B', '-S', '-c', readme_independent_digest(), str(root)],
                            capture_output=True, timeout=120, check=True)
    return result.stdout.decode().strip()


def fs_receipt(path):
    if sys.platform != 'darwin':
        return f'platform={sys.platform}'
    descriptor = os.open(path, rb.DIRECTORY_FLAGS)
    try:
        raw = boot._darwin_statfs(descriptor)
        return (f'type={os.fsdecode(raw.f_fstypename)} mnt={os.fsdecode(raw.f_mntonname)} flags={raw.f_flags:#x} '
                f'MNT_IGNORE_OWNERSHIP={"set" if raw.f_flags & boot.MNT_IGNORE_OWNERSHIP else "clear"}')
    finally:
        os.close(descriptor)


class ApprovedProgramTree(Codes, unittest.TestCase):
    """已核准 SSD 程式樹（noowners 核准卷上的固定位置）：owner 不當依據；其餘完整性規則照舊；只有這個位置與卷例外。"""

    def setUp(self):
        fixed_umask(self)
        self.base, self.parent, self.tree = approved_tree(self)
        (self.tree / 'sub').mkdir(parents=True)
        (self.tree / 'node_modules/dep').mkdir(parents=True)
        (self.tree / 'a.py').write_text('a\n')
        (self.tree / 'sub/b.mjs').write_text('b\n')
        (self.tree / 'node_modules/dep/package.json').write_text('{}\n')
        (self.tree / 'node_modules/.package-lock.json').write_text('{}\n')
        sys.stderr.write(f'\n[approved tree fs] {self.tree}: {fs_receipt(self.tree)}\n')

    def digest(self, root=None, uids=TRUSTED):
        return rl.program_digest(str(root or self.tree), uids)

    def test_the_approved_tree_digest_equals_the_independent_and_the_owned_copy_digest(self):
        self.assertTrue(boot.approved_program_tree(str(self.tree)))
        first = self.digest()
        self.assertEqual(independent_digest(self.tree), first)
        self.assertEqual(self.digest(), first)
        # 同內容放在執行所有權的暫存目錄（一般規則，owner 仍是依據）：摘要相同
        owned = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53o-')))
        self.addCleanup(shutil.rmtree, owned, True)
        if enforced(str(owned))[1]:
            shutil.copytree(self.tree, owned / 'prog')
            self.assertFalse(boot.approved_program_tree(str(owned / 'prog')))
            self.assertEqual(self.digest(owned / 'prog'), first)
        sys.stderr.write(f'\n[approved tree digest] {first} (independent README method equal)\n')

    def test_any_change_and_invalid_entries_are_refused(self):
        first = self.digest()
        (self.tree / 'sub/b.mjs').write_text('B\n')
        self.assertNotEqual(self.digest(), first)
        (self.tree / 'sub/b.mjs').write_text('b\n')
        (self.tree / 'node_modules/dep/package.json').write_text('{ }\n')  # 相依變更
        self.assertNotEqual(self.digest(), first)
        (self.tree / 'node_modules/dep/package.json').write_text('{}\n')
        self.assertEqual(self.digest(), first)
        os.symlink('a.py', self.tree / 'link.py')
        self.assertCode('program_tree_invalid', self.digest)
        os.unlink(self.tree / 'link.py')
        os.link(self.tree / 'a.py', self.base / 'other')
        self.assertCode('program_tree_invalid', self.digest)
        os.unlink(self.base / 'other')
        (self.tree / '__pycache__').mkdir()
        self.assertCode('program_tree_invalid', self.digest)
        os.rmdir(self.tree / '__pycache__')
        (self.tree / 'a.pyc').write_bytes(b'x')
        self.assertCode('program_tree_invalid', self.digest)
        os.unlink(self.tree / 'a.pyc')
        os.mkfifo(self.tree / 'fifo')
        self.assertCode('program_tree_invalid', self.digest)
        os.unlink(self.tree / 'fifo')
        self.assertEqual(self.digest(), first)

    def test_writable_or_acl_entries_and_ancestors_are_refused(self):
        first = self.digest()
        for target, mode, restore in [(self.tree / 'a.py', 0o664, 0o644), (self.tree / 'sub', 0o775, 0o755),
                                      (self.tree, 0o757, 0o755), (self.parent, 0o775, 0o755),
                                      (self.base / 'runtime', 0o777, 0o755), (self.parent, 0o1777, 0o755)]:
            os.chmod(target, mode)
            self.assertCode('program_untrusted', self.digest)
            os.chmod(target, restore)
        for target in (self.tree / 'sub/b.mjs', self.tree / 'sub', self.parent):
            add_acl(target)
            self.assertCode('program_untrusted', self.digest)
            remove_acl(target)
        self.assertEqual(self.digest(), first)

    def test_only_the_approved_location_on_the_approved_volume_is_exempt(self):
        first = self.digest()
        # 名稱不是 40 位小寫十六進位、或不在核准的 runtime/jcv-ops 下：照一般規則（noowners 卷 → 拒絕）
        for name in ('not-a-sha', APPROVED_SHA.upper(), APPROVED_SHA[:-1], APPROVED_SHA + '0'):
            moved = self.parent / name
            os.rename(self.tree, moved)
            self.assertFalse(boot.approved_program_tree(str(moved)))
            self.assertCode('program_untrusted', self.digest, moved)
            os.rename(moved, self.tree)
        elsewhere = self.base / 'elsewhere'
        elsewhere.mkdir(mode=0o755)
        os.rename(self.tree, elsewhere / APPROVED_SHA)
        self.assertCode('program_untrusted', self.digest, elsewhere / APPROVED_SHA)
        os.rename(elsewhere / APPROVED_SHA, self.tree)
        # 核准卷名稱不符（同一位置、但程式寫死的卷不是它）：不例外
        saved = boot.APPROVED_PROGRAM_VOLUME
        boot.APPROVED_PROGRAM_VOLUME = '/Volumes/JCV-Projects-Other'
        try:
            self.assertFalse(boot.approved_program_tree(str(self.tree)))
            self.assertCode('program_untrusted', self.digest)
        finally:
            boot.APPROVED_PROGRAM_VOLUME = saved
        # 經 symlink 的別名路徑：不是實際路徑，不例外
        alias = self.base / 'alias'
        os.symlink(self.parent, alias)
        self.assertCode('program_untrusted', self.digest, alias / APPROVED_SHA)
        self.assertEqual(self.digest(), first)

    def test_a_location_match_on_an_ownership_enforcing_volume_keeps_the_owner_rules(self):
        owned = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53o-')))
        self.addCleanup(shutil.rmtree, owned, True)
        if not enforced(str(owned))[1]:
            self.skipTest('暫存目錄所在檔案系統不執行所有權')
        os.chmod(owned, 0o755)
        (owned / 'runtime/jcv-ops').mkdir(parents=True)
        shutil.copytree(self.tree, owned / 'runtime/jcv-ops' / APPROVED_SHA)
        boot.APPROVED_PROGRAM_PARENT = str(owned / 'runtime/jcv-ops')
        tree = owned / 'runtime/jcv-ops' / APPROVED_SHA
        self.assertFalse(boot.approved_program_tree(str(tree)))
        self.assertEqual(self.digest(tree), independent_digest(tree))
        if ME != 0:
            self.assertCode('program_untrusted', self.digest, tree, (0,))  # owner 仍是依據

    def test_shared_trust_rules_and_runtime_checks_are_not_relaxed(self):
        descriptor = os.open(self.tree / 'a.py', os.O_RDONLY)
        try:
            with self.assertRaises(boot.Refused):
                boot.trusted(descriptor, TRUSTED, 'x')  # 共用 trusted()：noowners 仍拒絕
        finally:
            os.close(descriptor)
        with self.assertRaises(boot.Refused) as caught:
            boot.runtime_digest(str(self.tree), TRUSTED)  # runtime 前綴仍要所有權
        self.assertEqual(caught.exception.code, 'runtime_untrusted')
        os.chmod(self.tree / 'a.py', 0o755)
        self.assertCode('runtime_untrusted', rl.verify_executable, str(self.tree / 'a.py'), sha_file(self.tree / 'a.py'),
                        TRUSTED)
        with self.assertRaises(boot.Refused):
            boot.open_trusted_directory(str(self.tree), TRUSTED, 'x')


class HaRecordLocation(Codes, unittest.TestCase):
    """HA 人工驗收記錄只讀 <核准帳號真實 home>/.local/state/jcv-ops-reader/ 下的 0600 記錄（合成 home；不碰真人 home）。"""

    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53h-')))
        self.addCleanup(clear_acl_and_remove, self.base)
        os.chmod(self.base, 0o755)
        if not enforced(str(self.base))[1]:
            self.skipTest('暫存目錄所在檔案系統不執行所有權')
        self.home = make_synthetic_home(self.base / 'home')
        self.state = self.home.joinpath(*rl.HA_STATE_PARTS)
        self.record = Path(rl.ha_record_path(str(self.home)))
        self.data = json.dumps({'synthetic': True}).encode()
        write_ha_record(self.record, self.data)
        saved = rl.HA_ABOVE_HOME_OWNERS
        rl.HA_ABOVE_HOME_OWNERS = frozenset({0, ME})  # 暫存區的 home 以上各層由本身分擁有（正式是 root）
        self.addCleanup(setattr, rl, 'HA_ABOVE_HOME_OWNERS', saved)
        sys.stderr.write(f'\n[ha state fs] {self.state}: {fs_receipt(self.state)}\n')

    def read(self, home=None, uid=ME):
        return rl.read_ha_record(str(home or self.home), uid)

    def test_the_record_is_read_only_from_the_state_root_under_the_home(self):
        self.assertEqual(self.record, self.home / '.local/state/jcv-ops-reader/ops53-reader-ha-acceptance.json')
        before = os.stat(self.record)
        listing = sorted(os.listdir(self.state))
        self.assertEqual(self.read(), self.data)
        after = os.stat(self.record)
        self.assertEqual((before.st_ino, before.st_mtime_ns, before.st_size), (after.st_ino, after.st_mtime_ns, after.st_size))
        self.assertEqual(sorted(os.listdir(self.state)), listing)

    def test_the_home_comes_from_the_account_database_not_the_environment(self):
        saved_pwd, saved_home = rl.pwd, os.environ.get('HOME')
        self.addCleanup(setattr, rl, 'pwd', saved_pwd)
        self.addCleanup(lambda: os.environ.__setitem__('HOME', saved_home) if saved_home is not None
                        else os.environ.pop('HOME', None))
        entries = {rl.APPROVED_ACCOUNT: SimpleNamespace(pw_uid=ME, pw_dir=str(self.home))}

        def getpwnam(name):
            return entries[name]
        rl.pwd = SimpleNamespace(getpwnam=getpwnam)
        os.environ['HOME'] = str(self.base / 'elsewhere')
        self.assertEqual(rl.approved_home(ME), str(self.home))  # 不看 $HOME
        self.assertCode('ha_acceptance_missing', rl.approved_home, ME + 1)  # 核准帳號不是執行身分
        alias = self.base / 'alias-home'
        os.symlink(self.home, alias)
        for bad in (str(alias), 'relative/home', str(self.home) + '/', str(self.home) + '/../home/x', '/'):
            entries[rl.APPROVED_ACCOUNT] = SimpleNamespace(pw_uid=ME, pw_dir=bad)
            self.assertCode('ha_acceptance_missing', rl.approved_home, ME)
        entries.clear()
        self.assertCode('ha_acceptance_missing', rl.approved_home, ME)  # 系統沒有核准帳號
        import inspect
        source = inspect.getsource(rl.approved_home) + inspect.getsource(rl.read_ha_record)
        for word in ('environ', 'expanduser', "'HOME'", 'getenv', 'sys.argv'):
            self.assertNotIn(word, source)

    def test_a_missing_record_or_one_only_at_the_legacy_location_is_refused(self):
        legacy = self.base / 'Library/Application Support/jcv-ops'
        legacy.mkdir(parents=True)
        write_ha_record(legacy / 'ops53-reader-ha-acceptance.json', self.data)
        self.record.unlink()
        self.assertCode('ha_acceptance_missing', self.read)
        self.assertFalse(self.record.exists())  # 不從舊位置搬、不自行建立
        shutil.rmtree(self.state)
        self.assertCode('ha_acceptance_missing', self.read)
        self.assertFalse(self.state.exists())    # 狀態根也不自行建立
        import inspect
        self.assertNotIn('/Library/Application Support/jcv-ops/ops53-reader-ha-acceptance.json\'',
                         inspect.getsource(rl))

    def test_wrong_owner_mode_type_symlink_or_link_is_refused(self):
        self.assertCode('ha_acceptance_missing', self.read, uid=ME + 1)
        for mode in (0o750, 0o755, 0o711, 0o500, 0o1700):
            os.chmod(self.state, mode)
            self.assertCode('ha_acceptance_missing', self.read)
        os.chmod(self.state, 0o700)
        for mode in (0o644, 0o640, 0o400, 0o700):
            os.chmod(self.record, mode)
            self.assertCode('ha_acceptance_missing', self.read)
        os.chmod(self.record, 0o600)
        self.assertEqual(self.read(), self.data)
        # 狀態根、.local、home 是 symlink；home 路徑經過 symlink
        real_state = self.state.with_name('real-reader')
        os.rename(self.state, real_state)
        os.symlink(real_state.name, self.state)
        self.assertCode('ha_acceptance_missing', self.read)
        os.unlink(self.state)
        os.rename(real_state, self.state)
        real_local = self.home / 'real-local'
        os.rename(self.home / '.local', real_local)
        os.symlink('real-local', self.home / '.local')
        self.assertCode('ha_acceptance_missing', self.read)
        os.unlink(self.home / '.local')
        os.rename(real_local, self.home / '.local')
        alias = self.base / 'alias-home'
        os.symlink(self.home, alias)
        self.assertCode('ha_acceptance_missing', self.read, alias)
        # 記錄是 symlink、第二個連結、FIFO（不阻塞）、目錄
        outside = self.base / 'outside.json'
        write_ha_record(outside, self.data)
        self.record.unlink()
        os.symlink(outside, self.record)
        self.assertCode('ha_acceptance_missing', self.read)
        self.record.unlink()
        os.link(outside, self.record)
        self.assertCode('ha_acceptance_missing', self.read)
        self.record.unlink()
        os.mkfifo(self.record, 0o600)
        self.assertCode('ha_acceptance_missing', self.read)
        self.record.unlink()
        self.record.mkdir(mode=0o700)
        self.assertCode('ha_acceptance_missing', self.read)
        self.record.rmdir()
        write_ha_record(self.record, self.data)
        self.assertEqual(self.read(), self.data)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS ACL（chmod +a）')
    def test_untrusted_ancestors_and_extended_acls_are_refused(self):
        rl.HA_ABOVE_HOME_OWNERS = frozenset({0})  # 正式值：home 以上各層要 root 擁有；暫存區由本身分擁有 → 拒絕
        self.assertCode('ha_acceptance_missing', self.read)
        rl.HA_ABOVE_HOME_OWNERS = frozenset({0, ME})
        for target in (self.base / 'home', self.home, self.home / '.local', self.home / '.local/state'):
            os.chmod(target, 0o775)
            self.assertCode('ha_acceptance_missing', self.read)
            os.chmod(target, 0o757)
            self.assertCode('ha_acceptance_missing', self.read)
            os.chmod(target, 0o755)
        for target in (self.state, self.record):  # 狀態根與記錄：任何延伸 ACL（含 deny）都拒絕
            add_acl(target)
            self.assertCode('ha_acceptance_missing', self.read)
            remove_acl(target)
        for target in (self.home, self.home / '.local'):
            # OPS-53／JO-4：狀態根的嚴格祖先只含 deny 項時放行；allow 項仍拒絕（完整案例見 StateAncestorAcl）
            add_acl(target)
            self.assertEqual(self.read(), self.data)
            remove_acl(target)
            subprocess.run(['/bin/chmod', '+a', 'everyone allow add_file', str(target)], check=True)
            self.assertCode('ha_acceptance_missing', self.read)
            remove_acl(target)
        self.assertEqual(self.read(), self.data)

    def test_a_state_root_without_ownership_enforcement_is_refused(self):
        work = noowners_work()
        if work is None:
            self.skipTest('需要 noowners 卷上的工作目錄')
        base = Path(tempfile.mkdtemp(prefix='o53h-', dir=work))
        self.addCleanup(clear_acl_and_remove, base)
        os.chmod(base, 0o755)
        home = make_synthetic_home(base / 'home')
        write_ha_record(rl.ha_record_path(str(home)), self.data)
        sys.stderr.write(f'\n[ha state fs noowners] {home}: {fs_receipt(home)}\n')
        self.assertCode('ha_acceptance_missing', self.read, home)


class Reclaim(Codes, unittest.TestCase):
    """維護入口：持同一把 reader lock 回收殘留端點；仍可連線、有 reader 持鎖、身分不符、沒有驗收紀錄都不動端點。"""

    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53r-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        os.chmod(self.base, 0o755)
        if not enforced(str(self.base))[1]:
            self.skipTest('暫存目錄所在檔案系統不執行所有權')
        self.program = self.base / 'prog'
        self.program.mkdir()
        shutil.copy2(HERE / 'reader_launch.py', self.program / 'reader_launch.py')
        os.chmod(self.program / 'reader_launch.py', 0o644)
        self.digest = rl.program_digest(str(self.program), TRUSTED)
        self.socket_dir = self.base / 'r'
        self.endpoint = rl.ReaderEndpoint(str(self.socket_dir), os.getegid(), [ME])
        self.endpoint.open_directory()
        self.invocation = ['--socket-dir', str(self.socket_dir), '--program-digest', self.digest]
        use_approved(self, make_approved(self.base / 'approved', self.socket_dir, self.program, self.digest,
                                         self.invocation))
        self.args = arguments(socket_dir=str(self.socket_dir), program_digest=self.digest,
                              invocation=self.invocation + ['--reclaim'])
        self.records = record_pipe(self)
        self.addCleanup(lambda: rl.close_registered({'endpoint': self.endpoint}))

    def stale(self):
        self.endpoint.acquire()
        rl.bind_endpoint(self.endpoint)
        rl.close_registered({'endpoint': self.endpoint})  # 釋放 listener 與 lock，端點名稱留下（模擬異常結束）
        self.endpoint = rl.ReaderEndpoint(str(self.socket_dir), os.getegid(), [ME])
        self.endpoint.open_directory()

    def test_reclaim_exit_reflects_descriptor_release_and_record_delivery(self):
        self.stale()
        original_log, original_close = rl.log, rl._close_once
        self.addCleanup(setattr, rl, 'log', original_log)
        self.addCleanup(setattr, rl, '_close_once', original_close)
        rl.log = lambda message, deadline=None: False  # 紀錄沒送達
        self.assertEqual(rl.reclaim(self.args, self.program), 1)
        self.stale()
        rl.log = lambda message, deadline=None: True
        rl._close_once = lambda name, close: (close(), 'release-failed:OSError; state unknown')[1] if name == 'lock' \
            else original_close(name, close)
        self.assertEqual(rl.reclaim(self.args, self.program), 1)

    def test_reclaim_with_an_unstartable_cleanup_thread_is_not_success_and_names_the_descriptor(self):
        self.stale()
        logged, original_log, original_thread = [], rl.log, rl.threading.Thread
        self.addCleanup(setattr, rl, 'log', original_log)
        rl.log = lambda message, deadline=None: logged.append(message) or True

        class Thread(original_thread):
            def start(self):
                if self._args and self._args[0] == 'lock':
                    raise RuntimeError("can't start new thread")
                return super().start()
        rl.threading.Thread = Thread
        self.addCleanup(setattr, rl.threading, 'Thread', original_thread)
        lock_fd = []
        original_acquire = self.endpoint.acquire
        self.endpoint.acquire = lambda: (original_acquire(), lock_fd.append(self.endpoint._lock_fd))[0]
        rl.ReaderEndpoint, saved = (lambda *a, **k: self.endpoint), rl.ReaderEndpoint
        self.addCleanup(setattr, rl, 'ReaderEndpoint', saved)
        started = time.monotonic()
        cleanup = {}
        code = rl.reclaim(self.args, self.program, cleanup=cleanup)
        elapsed = time.monotonic() - started
        print(f'[cleanup receipt] reclaim (holds lock): lock close thread fails: exit={code} waited={elapsed:.3f}s '
              f'retained={sorted(cleanup.get("retained", {}))} record={logged[-1]!r}', file=sys.stderr)
        self.assertEqual(code, 1)
        self.assertIn('lock=cleanup thread not started:RuntimeError', logged[-1])
        self.assertIn('socket-dir=released', logged[-1])
        self.assertLess(elapsed, 1.0)
        self.assertEqual(sorted(cleanup['retained']), ['lock'])  # 責任交回呼叫端，不隨區域變數丟失
        os.fstat(lock_fd[0])  # 確實沒有被關閉
        cleanup['retained'].pop('lock')()
        with self.assertRaises(OSError):
            os.fstat(lock_fd[0])

    def test_an_io_failure_while_holding_the_lock_is_a_bounded_structured_refusal(self):
        self.stale()
        original_log, original_unlink = rl.log, os.unlink
        logged = []
        self.addCleanup(setattr, rl, 'log', original_log)
        rl.log = lambda message, deadline=None: logged.append(message) or True

        def failing_unlink(name, dir_fd=None):
            raise PermissionError(errno.EACCES, 'denied')
        rb.os.unlink = failing_unlink
        self.addCleanup(setattr, rb.os, 'unlink', original_unlink)
        self.assertEqual(rl.reclaim(self.args, self.program), 2)
        rb.os.unlink = original_unlink
        self.assertEqual(logged, ['READER_RECLAIM_REFUSED reclaim_io_failed:EACCES'])  # 描述符都釋放，所以沒有附加段
        self.assertTrue((self.socket_dir / 'reader.sock').exists())
        second = rl.ReaderEndpoint(str(self.socket_dir), os.getegid(), [ME])
        second.open_directory()
        second.acquire()  # 鎖已釋放
        rl.close_registered({'endpoint': second})

    def test_a_stale_endpoint_is_removed_while_holding_the_lock(self):
        self.stale()
        self.assertEqual(rl.reclaim(self.args, self.program), 0)
        self.assertFalse((self.socket_dir / 'reader.sock').exists())
        self.assertEqual(rl.reclaim(self.args, self.program), 0)  # 沒有殘留：不做事

    def test_live_reader_or_live_endpoint_is_left_untouched(self):
        self.endpoint.acquire()  # 有 reader 持鎖
        rl.bind_endpoint(self.endpoint)
        self.assertEqual(rl.reclaim(self.args, self.program), 2)
        self.assertTrue((self.socket_dir / 'reader.sock').exists())
        listener = self.endpoint.listener
        os.close(self.endpoint._lock_fd)
        self.endpoint._lock_fd = None
        listener.listen(1)  # 沒人持鎖，但端點仍可連線
        self.assertEqual(rl.reclaim(self.args, self.program), 2)
        self.assertTrue((self.socket_dir / 'reader.sock').exists())

    def test_without_a_matching_approved_call_nothing_is_touched(self):
        self.stale()
        for invocation in [self.invocation, self.invocation + ['--reclaim', '--x']]:  # 不是核准的回收呼叫
            bad = arguments(**{**vars(self.args), 'invocation': invocation})
            self.assertEqual(rl.reclaim(bad, self.program), 2)
        rl.APPROVED_OWNERS = frozenset({0})
        if ME != 0:
            self.assertEqual(rl.reclaim(self.args, self.program), 2)  # 設定不是 root 保管
        self.assertTrue((self.socket_dir / 'reader.sock').exists())


FAKE_SERVICE = r"""
import json, os, signal, socket, sys, time
config = json.loads(sys.argv[1]); mode = sys.argv[2]; fds = config['fds']
signal.signal(signal.SIGTERM, signal.SIG_IGN)  # 合成服務不理 SIGTERM：由監督程序的寬限與收尾強制結束
s = socket.socket(fileno=fds['listener']); s.listen(4)
os.write(fds['status'], b'READY\n')
data = b''
deadline = time.monotonic() + 10
while b'\n' not in data and time.monotonic() < deadline:  # 與 wait_for_go 同：讀到第一個換行為止
    block = os.read(fds['control'], 16)
    if not block:
        break
    data += block
with open(sys.argv[3], 'w') as out:
    out.write(data.decode())
if not data.startswith(b'GO '):
    sys.exit(4)
if mode == 'serving':  # 與 reader_service 同序：回報 ARMED，等 COMMIT 才服務
    os.write(fds['status'], b'ARMED\n')
    commit = b''
    while not commit.endswith(b'\n') and time.monotonic() < deadline:
        block = os.read(fds['control'], 16)
        if not block:
            break
        commit += block
    if commit != b'COMMIT\n':
        sys.exit(5)
    os.write(fds['status'], b'ACK\n')
    os.write(fds['status'], b'ACCEPTED %d\n' % time.monotonic_ns())
    time.sleep(0.3)
    sys.exit(0)
if mode.startswith('accept'):
    # 真的接受邏輯：reader_service.accept_commit（同一個控制／狀態 pipe）。同步點由測試以檔案控制：
    # 服務在指定位置建立 <received>.paused，等 <received>.resume 出現才繼續。結果寫進 <received>.outcome。
    sys.path.insert(0, sys.argv[4])
    import reader_service as rs
    os.set_blocking(fds['status'], False)
    go_deadline = int(data.split()[1])
    marker = sys.argv[3]

    def pause():
        open(marker + '.paused', 'w').close()
        until = time.monotonic() + 10
        while not os.path.exists(marker + '.resume') and time.monotonic() < until:
            time.sleep(0.005)

    def note(text):
        with open(marker + '.outcome', 'a') as out:
            out.write(text + '\n')

    def on_term(*_):
        note('TERM')
        os._exit(0)
    signal.signal(signal.SIGTERM, on_term)
    os.write(fds['status'], b'ARMED\n')
    if mode == 'accept-pause-before':  # COMMIT 已在控制 pipe 上、服務尚未到接受點
        import select
        select.select([fds['control']], [], [], 10)
        pause()
    if mode in ('accept-pause-report', 'accept-pause-ack'):
        # accept-pause-ack：檢查都通過、寫 ACK 之前暫停；accept-pause-report：接受已成立（t2 < 期限）、寫證據前暫停
        original_write = rs.os.write
        target = rs.ACK if mode == 'accept-pause-ack' else rs.ACCEPTED

        def write(fd, payload):
            if payload.startswith(target):
                pause()
            return original_write(fd, payload)
        rs.os.write = write
    accepted = rs.accept_commit(fds, go_deadline)
    if accepted == rs.NOT_ACCEPTED:
        note('REFUSED')
        rs.report(fds, 'STOP ready_not_committed\n')
        sys.exit(6)
    if accepted != rs.ACCEPTED_DISPATCH:
        note('UNREPORTED')
        rs.report(fds, 'STOP accepted_report_failed\n')
        sys.exit(7)
    note('DISPATCH')  # 這裡之後才可能處理第一個請求
    if mode == 'accept-pause-after':  # 已接受、尚未處理請求
        pause()
    time.sleep(2)
    sys.exit(0)
time.sleep(30)
"""


class ProcessTable:
    """假的程序表：PID → 目前佔用它的物件。子行程被回收後，同一個數字 PID 立即改代表另一個物件（模擬重用；不碰真程序）。
    任何「送到 PID」的訊號都記下實際打到誰。"""

    def __init__(self):
        self.owners, self.hits = {}, []

    def signal(self, pid, signum, via):
        self.hits.append((pid, signum, self.owners.get(pid), via, threading.current_thread().name))


class FakeChild:
    """記錄每次呼叫（呼叫名、執行緒）的假子行程；語意比照 Popen：wait／poll 觀察到結束就回收（returncode 定下、
    PID 交回程序表給「另一個物件」），kill／send_signal 先 poll、已回收就不送。exits_after：第幾次被等待時自行結束。"""

    def __init__(self, table, pid, exits_on=None, reaped=False, wait_blocks=False):
        self.table, self.pid, self.calls = table, pid, []
        self.returncode = 0 if reaped else None
        self.alive = not reaped
        self.exits_on, self.waits, self.wait_blocks = exits_on, 0, wait_blocks
        table.owners[pid] = 'unrelated-process' if reaped else self

    def _record(self, name):
        self.calls.append((name, threading.current_thread().name))

    def _reap(self, code):
        self.returncode, self.alive = code, False
        self.table.owners[self.pid] = 'unrelated-process'  # PID 重用：同一數字現在屬於別的程序

    def poll(self):
        self._record('poll')
        if self.returncode is None and not self.alive:
            self._reap(-9)
        return self.returncode

    def wait(self, timeout=None):
        self._record('wait')
        self.waits += 1
        if self.returncode is not None:
            return self.returncode
        if self.returncode is None and self.exits_on is not None and self.waits >= self.exits_on:
            self.alive = False
        if self.returncode is None and not self.alive:
            self._reap(0 if self.exits_on else -9)
            return self.returncode
        if self.wait_blocks:
            time.sleep(timeout or 0)
        raise subprocess.TimeoutExpired('fake', timeout)

    def send_signal(self, signum):
        self._record('send_signal')
        if self.poll() is not None:
            return  # 已回收：不送
        self.table.signal(self.pid, signum, 'object')
        if signum == signal.SIGKILL:
            self.alive = False

    def kill(self):
        self.send_signal(signal.SIGKILL)


class SingleChildOwner(unittest.TestCase):
    """R22 第 3 項：子行程的等待／送訊號／回收只由一個負責者做；回收後不再對該 PID 送訊號；不用數值 PID 送訊號。
    驗實際的 start_reaper／settle_reapers／finish（以假子行程與假程序表），與真 supervise（以記錄代理包住真 Popen）。"""

    def setUp(self):
        self.table = ProcessTable()
        original = rl.os.kill
        self.raw_kills = []
        rl.os.kill = lambda pid, sig: self.raw_kills.append((pid, sig))  # 產品碼若用數值 PID 送訊號就會被記下
        self.addCleanup(setattr, rl.os, 'kill', original)
        self.addCleanup(setattr, rl, 'log', rl.log)
        rl.log = lambda message, deadline=None: True

    def assert_no_signal_after_reap(self, child):
        hits_on_others = [hit for hit in self.table.hits if hit[2] is not child]
        self.assertEqual(hits_on_others, [], '回收後的 PID 收到訊號（打到別的程序）')
        self.assertEqual(self.raw_kills, [], '產品碼用數值 PID 呼叫了 os.kill')

    def owners_after_handover(self, child):
        threads = [thread for _, thread in child.calls]
        return set(threads)

    def run_finish(self, child, deadline=1.0, grace=0.0):
        state = {'worker': None, 'endpoint': None, 'mountFd': None}
        report = rl.finish(state, child, deadline=time.monotonic() + deadline, grace=grace)
        return state, report

    def test_a_child_that_exits_during_the_grace_wait_is_never_signalled(self):
        child = FakeChild(self.table, 4242, exits_on=1)
        state, report = self.run_finish(child, grace=0.5)
        self.assertEqual(state['reaped']['service'], {'confirmed': True, 'killed': False, 'returncode': 0,
                                                      'detail': 'exited 0'})
        self.assertEqual(self.table.hits, [])
        self.assert_no_signal_after_reap(child)
        self.assertEqual(self.owners_after_handover(child) & {'MainThread'}, set())  # 主執行緒沒碰它

    def test_an_already_reaped_child_whose_pid_now_belongs_to_another_process_is_not_signalled(self):
        child = FakeChild(self.table, 4243, reaped=True)
        state, report = self.run_finish(child)
        self.assertEqual(self.table.hits, [])
        self.assert_no_signal_after_reap(child)
        self.assertTrue(state['reaped']['service']['confirmed'])
        self.assertFalse(state['reaped']['service']['killed'])

    def test_a_live_child_is_signalled_once_through_the_object_and_never_after_it_is_reaped(self):
        child = FakeChild(self.table, 4244)
        state, report = self.run_finish(child)
        self.assertEqual([(pid, sig, owner is child, via) for pid, sig, owner, via, _ in self.table.hits],
                         [(4244, signal.SIGKILL, True, 'object')])
        self.assertEqual(self.table.owners[4244], 'unrelated-process')  # 已回收、PID 已重用
        self.assert_no_signal_after_reap(child)
        self.assertEqual(state['reaped']['service'], {'confirmed': True, 'killed': True, 'returncode': -9,
                                                      'detail': 'killed; reaped'})
        self.assertEqual(self.owners_after_handover(child) & {'MainThread'}, set())

    def test_an_unconfirmed_reap_stays_with_the_reaper_and_the_caller_only_reads_the_published_result(self):
        # 回收執行緒在期限內等不到結束（假子行程不死）：finish 回傳時責任仍在回收執行緒；呼叫端只讀發佈的結果
        child = FakeChild(self.table, 4245, wait_blocks=True)
        child.send_signal = lambda signum, child=child: child._record('send_signal')  # 收到也不死
        state, report = self.run_finish(child, deadline=0.3)
        calls_at_return = len(child.calls)
        self.assertEqual(state['reaped']['service']['confirmed'], False)
        self.assertIsNone(state['reaped']['service']['returncode'])
        self.assertFalse(state['cleanupConfirmed'])
        time.sleep(0.3)
        self.assertEqual(self.owners_after_handover(child) & {'MainThread'}, set())
        self.assertGreaterEqual(len(child.calls), calls_at_return)
        self.assertEqual(self.raw_kills, [])

    def test_when_the_reaper_thread_cannot_start_the_caller_signals_once_through_the_object_and_stops(self):
        original = rl.threading.Thread

        class Thread(original):
            def start(self):
                if getattr(self._target, '__name__', '') == 'run':
                    raise RuntimeError("can't start new thread")
                return super().start()
        rl.threading.Thread = Thread
        self.addCleanup(setattr, rl.threading, 'Thread', original)
        child = FakeChild(self.table, 4246)
        state, report = self.run_finish(child)
        rl.threading.Thread = original
        self.assertEqual([(owner is child, via) for _, _, owner, via, _ in self.table.hits], [(True, 'object')])
        self.assertEqual(state['reaped']['service']['confirmed'], False)
        self.assertIn(rl.THREAD_NOT_STARTED, state['reaped']['service']['detail'])
        names = [name for name, _ in child.calls]
        self.assertEqual(names, ['poll', 'send_signal', 'poll'])  # 一次確認、一次送出（送前 poll），之後不再碰
        self.assert_no_signal_after_reap(child)

    def test_a_reap_error_kills_only_while_unreaped(self):
        child = FakeChild(self.table, 4247)
        original_wait = child.wait

        def wait(timeout=None):
            result = None
            try:
                result = original_wait(timeout)
            except subprocess.TimeoutExpired:
                pass
            if child.returncode is not None:
                raise OSError(errno.EIO, 'synthetic')  # 已回收之後才出錯
            return result
        child.wait = wait
        state, report = self.run_finish(child)
        self.assert_no_signal_after_reap(child)
        self.assertEqual(state['reaped']['service']['confirmed'], False)
        self.assertEqual(len(self.table.hits), 1)  # 只有回收前那一次


class NoRawPidSignal(unittest.TestCase):
    def test_the_launcher_never_sends_a_signal_by_numeric_pid(self):
        import ast
        import inspect
        tree = ast.parse(inspect.getsource(rl))
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                 and node.func.attr in ('kill', 'killpg') and isinstance(node.func.value, ast.Name)
                 and node.func.value.id == 'os']
        self.assertEqual(calls, [])


class RecordingChild:
    """包住真 Popen 的記錄代理：記下每次 poll／wait／kill／send_signal／returncode 讀取與執行緒，再原樣轉給真物件。"""

    def __init__(self, real):
        self._real, self.calls, self.pid = real, [], real.pid

    def _record(self, name):
        self.calls.append((name, threading.current_thread().name))

    @property
    def returncode(self):
        self._record('returncode')
        return self._real.returncode

    def poll(self):
        self._record('poll')
        return self._real.poll()

    def wait(self, timeout=None):
        self._record('wait')
        return self._real.wait(timeout)

    def send_signal(self, signum):
        self._record('send_signal')
        return self._real.send_signal(signum)

    def kill(self):
        self._record('kill')
        return self._real.kill()


class SupervisorHandover(Codes, unittest.TestCase):
    """READY 交接：bind 前核放行條件；確認後在單一提交點送 GO（提交前的停止優先）；服務回報 SERVING 後
    才宣告 READY。服務以合成的子行程代替（同 UID、暫存目錄），不碰真卷、不經 sandbox。"""

    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53h-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        os.chmod(self.base, 0o755)
        self.endpoint = rl.ReaderEndpoint(str(self.base / 'r'), os.getegid(), [ME])
        self.endpoint.open_directory()
        self.endpoint.acquire()
        self.worker = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(lambda: (self.worker.poll() is None and self.worker.kill(), self.worker.wait(),
                                 self.worker.stdin.close(), self.worker.stdout.close()))
        self.state = {'endpoint': self.endpoint, 'worker': self.worker, 'mountFd': None, 'config': {'fds': {}},
                      'serviceRules': '', 'python': sys.executable, 'programRoot': str(HERE),
                      **acceptance_state(self, self.base, self.base / 'r')}
        self.logged = []
        self.records = record_pipe(self)
        original_log = rl.log
        rl.log = lambda message, deadline=None: self.logged.append(message) or True
        self.addCleanup(setattr, rl, 'log', original_log)
        previous = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT))
        self.addCleanup(lambda: (signal.signal(signal.SIGTERM, previous[0]), signal.signal(signal.SIGINT, previous[1])))
        rl.install_signal_handlers()
        self.addCleanup(rl.CONTROL.update, child=None, ready=False, requested=None)
        self.received = self.base / 'received'
        self.spawned = []
        if sys.platform != 'darwin':  # LOCAL_PEERPID 只在 macOS；其他平台以注入的確認代替
            original = rl.confirm_endpoint
            rl.confirm_endpoint = lambda endpoint, child, timeout=5.0: True
            self.addCleanup(setattr, rl, 'confirm_endpoint', original)

    def spawn(self, mode):
        def run(command, **options):
            child = subprocess.Popen([sys.executable, '-I', '-B', '-c', FAKE_SERVICE, command[-1], mode,
                                      str(self.received), str(HERE)], **options)
            self.spawned.append(child)
            self.addCleanup(lambda: child.poll() is None and (child.kill(), child.wait()))
            return child
        return run

    def got(self):
        return self.received.read_text() if self.received.exists() else None

    def ready_published(self):
        return 'MONITOR_READER_READY' in self.logged

    def test_ready_is_declared_only_after_the_service_acknowledges_go(self):
        code = rl.supervise(self.state, spawn=self.spawn('serving'))
        self.assertEqual(code, 0)
        self.assertRegex(self.got(), r'^GO [0-9]+\n$')  # GO 帶著共同的絕對期限（整數奈秒）
        self.assertTrue(self.ready_published())
        self.assertEqual(self.state['ready'], 'published')
        self.assertTrue(self.state.get('committed'))

    def recording_spawn(self, mode):
        recorded = []

        def run(command, **options):
            child = RecordingChild(self.spawn(mode)(command, **options))
            recorded.append(child)
            return child
        return run, recorded

    def assert_single_owner(self, child):
        """交接（第一次由非主執行緒碰它）之後，主執行緒不再碰子行程；送往服務的訊號都經子行程物件
        （send_signal／kill，Popen 會先 poll、已回收就不送），沒有對服務的 PID 直接 os.kill。"""
        threads = [thread for _, thread in child.calls]
        handed = next((index for index, thread in enumerate(threads) if thread != 'MainThread'), None)
        self.assertIsNotNone(handed, child.calls)
        self.assertEqual([call for call in child.calls[handed:] if call[1] == 'MainThread'], [], child.calls)
        via_object = sum(1 for name, _ in child.calls if name in ('kill', 'send_signal'))
        raw_to_service = [hit for hit in self.raw_kills if hit[0] == child.pid]
        # 每一次對服務 PID 的 os.kill 都必須來自子行程物件的 kill／send_signal（Popen 內部），不能多出來
        self.assertLessEqual(len(raw_to_service), via_object, (child.calls, self.raw_kills))

    def watch_raw_kills(self):
        original = rl.os.kill
        self.raw_kills = []

        def record(pid, sig):
            self.raw_kills.append((pid, sig))
            return original(pid, sig)
        rl.os.kill = record
        self.addCleanup(setattr, rl.os, 'kill', original)

    def test_supervise_normal_stop_hands_the_service_to_one_owner_and_returns_its_published_code(self):
        self.watch_raw_kills()
        spawn, recorded = self.recording_spawn('serving')
        code = rl.supervise(self.state, spawn=spawn)
        self.assertEqual(code, 0)
        self.assertEqual(self.state['reaped']['service']['returncode'], 0)
        self.assert_single_owner(recorded[0])

    def test_supervise_with_unconfirmed_cleanup_is_non_zero_and_still_single_owner(self):
        self.watch_raw_kills()
        rl.log = lambda message, deadline=None: self.logged.append(message) or not message.startswith('MONITOR_READER_CLEANUP')
        spawn, recorded = self.recording_spawn('serving')
        self.assertEqual(rl.supervise(self.state, spawn=spawn), 1)
        self.assert_single_owner(recorded[0])

    def test_supervise_failure_path_hands_the_service_to_one_owner(self):
        self.watch_raw_kills()
        spawn, recorded = self.recording_spawn('silent')  # 不回 ARMED：GO 後 service_not_serving，例外路徑收尾
        with self.assertRaises(rb.BoundaryError):
            rl.supervise(self.state, spawn=spawn)
        self.assert_single_owner(recorded[0])
        self.assertTrue(self.state['reaped']['service']['confirmed'])
        self.assertTrue(self.state['reaped']['service']['killed'])

    def test_a_clean_service_exit_is_not_success_when_the_cleanup_record_is_unconfirmed(self):
        rl.log = lambda message, deadline=None: self.logged.append(message) or not message.startswith('MONITOR_READER_CLEANUP')
        self.assertEqual(rl.supervise(self.state, spawn=self.spawn('serving')), 1)
        self.assertTrue(self.ready_published())

    def test_go_without_acknowledgement_never_declares_ready(self):
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.supervise(self.state, spawn=self.spawn('silent'))
        self.assertEqual(caught.exception.code, 'service_not_serving')
        self.assertFalse(self.ready_published())
        self.assertIsNotNone(self.spawned[0].poll())  # 收尾已結束服務

    def test_stop_request_before_the_commit_point_wins(self):
        original = rl.confirm_endpoint

        def confirm_then_stop(endpoint, child, timeout=5.0):
            result = original(endpoint, child, timeout)
            os.kill(os.getpid(), signal.SIGTERM)  # 真的送訊號：在提交點之前記錄
            time.sleep(0.05)
            return result
        rl.confirm_endpoint = confirm_then_stop
        self.addCleanup(setattr, rl, 'confirm_endpoint', original)
        with self.assertRaises(rl.Interrupted):
            rl.supervise(self.state, spawn=self.spawn('serving'))
        self.assertFalse((self.got() or '').startswith('GO '))  # 服務沒收到 GO（拿到 EOF）
        self.assertFalse(self.ready_published())
        self.assertNotIn('committed', self.state)

    def test_a_signal_during_the_commit_is_held_until_after_go_and_then_stops_without_ready(self):
        original = rl.os.write

        def write_with_signal(fd, data):
            if data.startswith(b'GO '):
                os.kill(os.getpid(), signal.SIGTERM)  # 提交中送達：被遮罩擋到 GO 寫出之後才記錄
                self.assertIsNone(rl.CONTROL['requested'])
            return original(fd, data)
        rl.os.write = write_with_signal
        self.addCleanup(setattr, rl.os, 'write', original)
        rl.supervise(self.state, spawn=self.spawn('silent'), stop_grace=0.5)
        rl.os.write = original
        self.assertTrue(self.got().startswith('GO '))
        self.assertEqual(rl.CONTROL['requested'], signal.SIGTERM)
        self.assertFalse(self.ready_published())  # 服務沒有提交 READY；停止被轉送

    # ---- 真交握：合成服務跑 reader_service.accept_commit，同步點以檔案控制 -----------------------------
    def outcome(self):
        path = Path(str(self.received) + '.outcome')
        return path.read_text().split() if path.exists() else []

    def at_pause(self, action, timeout=10):
        """背景執行緒：等服務停在同步點，執行 action，再放服務繼續。"""
        paused, resume = Path(str(self.received) + '.paused'), Path(str(self.received) + '.resume')

        def run():
            until = time.monotonic() + timeout
            while not paused.exists() and time.monotonic() < until:
                time.sleep(0.005)
            if paused.exists():
                action()
            try:
                resume.touch()
            except FileNotFoundError:  # 測試已結束、暫存目錄已移除
                pass
        helper = threading.Thread(target=run, daemon=True)
        helper.start()
        self.addCleanup(helper.join, 5)
        return helper

    def stop_supervisor(self):
        os.kill(os.getpid(), signal.SIGTERM)
        until = time.monotonic() + 5
        while rl.CONTROL['requested'] is None and time.monotonic() < until:  # Python 層已處理 ⇒ C 層早已寫出停止位元組
            time.sleep(0.005)

    def test_real_handshake_normal_acceptance_dispatches_and_declares_ready(self):
        code = rl.supervise(self.state, spawn=self.spawn('accept'))
        self.assertEqual(self.state['ready'], 'published')
        self.assertTrue(self.ready_published())
        self.assertEqual(self.outcome(), ['DISPATCH'])  # 服務真的接受（沒有預填 ACCEPTED）
        self.assertEqual(code, 0)

    def test_real_handshake_stop_after_commit_before_acceptance_revokes_readiness(self):
        # 監督程序已寫 COMMIT、服務還沒到接受點時收到停止：停止位元組進控制 pipe，服務不接受、不派發；不宣告 READY
        self.at_pause(self.stop_supervisor)
        rl.supervise(self.state, spawn=self.spawn('accept-pause-before'), stop_grace=0.5)
        self.assertEqual(self.outcome()[0], 'REFUSED')
        self.assertNotIn('DISPATCH', self.outcome())
        self.assertNotEqual(self.state['ready'], 'published')
        self.assertFalse(self.ready_published())
        self.assertEqual(rl.CONTROL['requested'], signal.SIGTERM)

    def test_real_handshake_stop_between_the_check_and_the_commit_write_is_seen_first(self):
        original = rl.os.write

        def write(fd, data):
            if data == b'COMMIT\n':
                os.kill(os.getpid(), signal.SIGTERM)  # 監督程序已查過停止請求、COMMIT 還沒寫：停止位元組排在 COMMIT 前
            return original(fd, data)
        rl.os.write = write
        self.addCleanup(setattr, rl.os, 'write', original)
        rl.supervise(self.state, spawn=self.spawn('accept'), stop_grace=0.5)
        rl.os.write = original
        self.assertEqual(self.outcome()[0], 'REFUSED')  # 之後可能另記到轉送的 TERM
        self.assertNotIn('DISPATCH', self.outcome())
        self.assertFalse(self.ready_published())

    def test_real_handshake_report_crossing_the_deadline_neither_dispatches_nor_declares_ready(self):
        # 接受在期限內成立（ACK 已入列、t2 < 期限），證據寫入被拖到 SIGKILL 之後：監督程序回收後只看到 ACK →
        # service_acceptance_unproven，不記 READY；服務在寫出證據前被結束，沒有派發
        original = rl.SERVING_TIMEOUT
        rl.SERVING_TIMEOUT = 0.6
        self.addCleanup(setattr, rl, 'SERVING_TIMEOUT', original)
        self.at_pause(lambda: time.sleep(1.0))
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.supervise(self.state, spawn=self.spawn('accept-pause-report'))
        self.assertEqual(caught.exception.code, 'service_acceptance_unproven')
        self.assertFalse(self.ready_published())
        self.assertNotIn('DISPATCH', self.outcome())
        self.assertIsNotNone(self.spawned[0].poll())

    def test_real_handshake_report_after_the_final_read_but_before_the_kill_is_still_the_fact(self):
        # 接受點在期限內通過、ACCEPTED 拖到監督程序期限後最後一次讀取之後、SIGKILL 之前才寫入：監督程序回收服務後把
        # 狀態 pipe 讀完，看到事實 → 判 published（有效接受、之後被結束），服務也確實接受了（DISPATCH）
        original = rl.SERVING_TIMEOUT
        rl.SERVING_TIMEOUT = 0.6
        self.addCleanup(setattr, rl, 'SERVING_TIMEOUT', original)
        outcome = Path(str(self.received) + '.outcome')

        def spawn(command, **options):
            child = self.spawn('accept-pause-report')(command, **options)
            kill = child.kill

            def kill_after_report():
                Path(str(self.received) + '.resume').touch()  # 放服務寫 ACCEPTED（已過期限）
                until = time.monotonic() + 5
                while 'DISPATCH' not in (outcome.read_text() if outcome.exists() else '') and time.monotonic() < until:
                    time.sleep(0.005)
                kill()
            child.kill = kill_after_report
            return child
        code = rl.supervise(self.state, spawn=spawn)
        self.assertEqual(self.state['ready'], 'published')
        self.assertTrue(self.state.get('acceptedThenKilled'))
        self.assertTrue(self.ready_published())
        self.assertIn('DISPATCH', self.outcome())  # 兩端同判：服務接受了
        self.assertEqual(code, 1)  # 服務被監督程序結束：不是成功結束

    def test_real_handshake_ack_after_the_final_read_but_before_the_kill_is_not_accepted(self):
        # 檢查在期限前通過、ACK 拖到監督程序期限後最後一次讀取之後、SIGKILL 之前才入列：服務寫後時鐘已過期限 → 不接受；
        # 監督程序回收後只看到 ACK（或 ACK＋STOP）→ 不記 READY。整條 supervise 以拒絕結束
        original = rl.SERVING_TIMEOUT
        rl.SERVING_TIMEOUT = 0.6
        self.addCleanup(setattr, rl, 'SERVING_TIMEOUT', original)
        outcome = Path(str(self.received) + '.outcome')

        def spawn(command, **options):
            child = self.spawn('accept-pause-ack')(command, **options)
            kill = child.kill

            def kill_after_ack():
                Path(str(self.received) + '.resume').touch()
                until = time.monotonic() + 5
                while not outcome.exists() and time.monotonic() < until:
                    time.sleep(0.005)
                kill()
            child.kill = kill_after_ack
            return child
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.supervise(self.state, spawn=spawn)
        self.assertEqual(caught.exception.code, 'service_acceptance_unproven')
        self.assertEqual(self.outcome()[:1], ['REFUSED'])
        self.assertFalse(self.ready_published())

    def test_real_handshake_unknown_reap_after_the_deadline_is_never_ready(self):
        # 接受在期限內成立、證據還沒寫；期限後監督程序 SIGKILL 但回收不到（注入：wait 一直逾時）→
        # service_acceptance_unknown，不記 READY；收尾照樣處置其餘資源並記 INCOMPLETE
        original = rl.SERVING_TIMEOUT
        rl.SERVING_TIMEOUT = 0.4
        self.addCleanup(setattr, rl, 'SERVING_TIMEOUT', original)

        def spawn(command, **options):
            child = self.spawn('accept-pause-report')(command, **options)
            real_wait = child.wait

            def never(timeout=None):
                time.sleep(min(timeout or 0, 0.2))
                raise subprocess.TimeoutExpired('service', timeout)
            child.wait = never
            self.addCleanup(lambda: (setattr(child, 'wait', real_wait), child.poll() is None and child.kill(),
                                     real_wait(5)))
            return child
        started = time.monotonic()
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.supervise(self.state, spawn=spawn)
        elapsed = time.monotonic() - started
        print(f'[acceptance receipt] real: reap unknown after deadline: supervisor={caught.exception.code} '
              f'ready={self.ready_published()} settle={rl.SETTLE} waited={elapsed:.3f}s', file=sys.stderr)
        self.assertEqual(caught.exception.code, 'service_acceptance_unknown')
        self.assertFalse(self.ready_published())
        self.assertNotIn('DISPATCH', self.outcome())
        cleanup = [message for message in self.logged if message.startswith('MONITOR_READER_CLEANUP')]
        self.assertTrue(cleanup and cleanup[0].startswith('MONITOR_READER_CLEANUP_INCOMPLETE'), self.logged)

    def test_real_handshake_stop_after_ready_is_forwarded(self):
        self.at_pause(self.stop_supervisor)
        rl.supervise(self.state, spawn=self.spawn('accept-pause-after'), stop_grace=2.0)
        self.assertEqual(self.state['ready'], 'published')
        self.assertTrue(self.ready_published())
        self.assertEqual(self.outcome(), ['DISPATCH', 'TERM'])

    def test_real_handshake_stop_after_acceptance_is_forwarded_before_the_ready_record(self):
        # 停止在服務的接受點之後、監督程序讀到 ACCEPTED 之前到達：屬接受後的停止，監督程序判 published 後立即轉送
        events = []
        original_log = rl.log
        rl.log = lambda message, deadline=None: events.append(('log', message.split()[0])) or True
        self.addCleanup(setattr, rl, 'log', original_log)

        def spawn(command, **options):
            child = self.spawn('accept-pause-report')(command, **options)
            send = child.send_signal
            child.send_signal = lambda signum: events.append(('signal', signum)) or send(signum)
            return child
        self.at_pause(self.stop_supervisor)
        rl.supervise(self.state, spawn=spawn, stop_grace=2.0)
        self.assertEqual(self.state['ready'], 'published')
        self.assertNotIn('REFUSED', self.outcome())  # 接受點在停止之前：接受有效
        self.assertIn('TERM', self.outcome())  # 停止轉送到已接受的服務（可能在處理任何請求之前就結束）
        self.assertLess(events.index(('signal', signal.SIGTERM)), events.index(('log', 'MONITOR_READER_READY')))

    def test_without_a_stop_channel_no_go_is_sent(self):
        original = rl.signal.set_wakeup_fd

        def refuse(fd, **kwargs):
            if fd != -1:
                raise ValueError('not in main thread')
            return original(fd, **kwargs)
        rl.signal.set_wakeup_fd = refuse
        self.addCleanup(setattr, rl.signal, 'set_wakeup_fd', original)
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.supervise(self.state, spawn=self.spawn('accept'))
        self.assertEqual(caught.exception.code, 'stop_channel_unavailable')
        self.assertFalse((self.got() or '').startswith('GO '))
        self.assertFalse(self.ready_published())

    def test_the_stop_channel_is_disarmed_before_the_control_pipe_is_closed(self):
        rl.supervise(self.state, spawn=self.spawn('accept'))
        self.assertEqual(signal.set_wakeup_fd(-1), -1)

    def test_without_an_approved_config_nothing_is_bound_or_spawned(self):
        del self.state['acceptanceCheck']
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.supervise(self.state, spawn=self.spawn('serving'))
        self.assertEqual(caught.exception.code, 'approved_config_missing')
        self.assertEqual(self.spawned, [])
        self.assertFalse((self.base / 'r/reader.sock').exists())

    def adjudicate(self, payload, child_code=None, deadline=1.0):
        r, w = os.pipe()
        cr, cw = os.pipe()
        for fd in (r, w, cr, cw):
            self.addCleanup(os.close, fd)
        if payload:
            os.write(w, payload)
        status = rl.StatusPipe(r)

        class Child:
            def poll(self):
                return child_code

            def kill(self):
                pass

            def wait(self, timeout=None):
                return 0
        try:
            return rl.await_armed_and_commit(status, Child(), cw, ns(deadline), ns(deadline + 1))
        finally:
            os.set_blocking(cr, False)
            self.committed = drain(cr)

    def test_readiness_is_adjudicated_by_the_receiver_on_one_bounded_channel(self):
        # 服務回報 ARMED → 監督程序（同一期限、停止優先）寫 COMMIT → 服務接受後回報 ACCEPTED → 才算 published
        self.assertEqual((self.adjudicate(b'READY\nARMED\nACK\nACCEPTED 1000\n'), self.committed),
                         ('published', b'COMMIT\n'))
        for payload, child_code, committed in [(b'READY\nARMED\nSTOP terminated\n', None, b''),
                                               (b'READY\nSTOP terminated\n', None, b''),
                                               (b'READY\nARMED\n', 3, b'')]:
            self.assertEqual((self.adjudicate(payload, child_code), self.committed), ('stopped', committed), payload)
        # 不是有效接受：沒有 ACK 的 ACCEPTED、STOP 之後的 ACK、沒有 t2、t2 不早於期限、舊的小數格式 → 不宣告就緒
        self.assertEqual(self.adjudicate(b'READY\nARMED\nSTOP terminated\nACK\nACCEPTED 1000\n'), 'stopped')
        self.assertEqual(rl.accepted_fact(['ARMED', 'STOP terminated', 'ACK', 'ACCEPTED 1000'], 10 ** 12), 'invalid')
        self.assertEqual(rl.accepted_fact(['ARMED', 'ACK', 'STOP ready_not_committed'], 10 ** 12), 'pending')
        self.assertEqual(rl.accepted_fact(['ARMED', 'ACK'], 10 ** 12), 'pending')
        for payload in (b'READY\nARMED\nACCEPTED 1000\n', b'READY\nARMED\nACK\nACCEPTED\n',
                        b'READY\nARMED\nACK\nACCEPTED 99999999999999999\n', b'READY\nARMED\nACK\nACCEPTED 1.000000\n'):
            with self.assertRaises(rb.BoundaryError) as caught:
                self.adjudicate(payload)
            self.assertEqual(caught.exception.code, 'service_acceptance_invalid', payload)
        rl.on_signal(signal.SIGTERM)
        self.assertEqual((self.adjudicate(b'READY\nARMED\n'), self.committed), ('stop-requested', b''))
        rl.CONTROL['requested'] = None
        # 逾期才 ARMED：不寫 COMMIT；寫了 COMMIT 但期限內沒有 ACCEPTED：不算就緒；一直沒 ARMED：不算就緒
        for payload, deadline, committed in [(b'READY\nARMED\n', -0.01, b''), (b'READY\nARMED\n', 0.2, b'COMMIT\n'),
                                             (b'READY\n', 0.1, b'')]:
            with self.assertRaises(rb.BoundaryError) as caught:
                self.adjudicate(payload, deadline=deadline)
            self.assertEqual((caught.exception.code, self.committed), ('service_not_serving', committed), payload)
        self.assertFalse(self.ready_published())

    def test_the_final_verdict_reads_the_status_only_after_the_deadline(self):
        # 服務在期限前寫入的 ACCEPTED，即使在監督程序本輪讀取之後、期限之前才到，也會在「讀取開始時已過期限」那一輪
        # 讀到；監督程序不會在期限前最後一次讀取後就判逾期
        r, w = os.pipe()
        cr, cw = os.pipe()
        for fd in (r, w, cr, cw):
            self.addCleanup(os.close, fd)
        os.write(w, b'READY\nARMED\n')
        status = rl.StatusPipe(r)
        deadline = ns(0.3)
        original, calls = status.drain, []

        def drain():
            eof = original()
            calls.append(1)
            if len(calls) == 2:  # COMMIT 已寫；這一輪的讀取在期限前完成
                time.sleep(max(0.0, (deadline - time.monotonic_ns()) / 1e9 - 0.02))
                os.write(w, b'ACK\nACCEPTED %d\n' % time.monotonic_ns())  # 期限前寫入，但在本輪讀取之後
                time.sleep(0.05)              # 本輪的期限檢查發生在期限之後
            return eof
        status.drain = drain

        class Child:
            def poll(self):
                return None
        self.assertEqual(rl.await_armed_and_commit(status, Child(), cw, deadline, deadline + int(1e9)), 'published')

    def test_premise_failure_before_bind_never_creates_the_endpoint_or_spawns(self):
        os.chmod(self.base / 'r', 0o750)
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.supervise(self.state, spawn=self.spawn('serving'))
        self.assertEqual(caught.exception.code, 'endpoint_premise_directory')
        self.assertEqual(self.spawned, [])
        self.assertFalse((self.base / 'r/reader.sock').exists())

    def test_premise_failure_after_confirmation_sends_no_go(self):
        original = rl.confirm_endpoint

        def confirm_then_loosen(endpoint, child, timeout=5.0):
            result = original(endpoint, child, timeout)
            os.chmod(self.base / 'r/reader.sock', 0o666)
            return result
        rl.confirm_endpoint = confirm_then_loosen
        self.addCleanup(setattr, rl, 'confirm_endpoint', original)
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.supervise(self.state, spawn=self.spawn('serving'))
        self.assertEqual(caught.exception.code, 'endpoint_premise_endpoint')
        self.assertFalse((self.got() or '').startswith('GO '))
        self.assertFalse(self.ready_published())


def ns(seconds):
    return time.monotonic_ns() + int(seconds * 1e9)


class ControlledClock:
    """受控時鐘：替 reader_service 的 time 模組；monotonic_ns() 依序回傳給定的值（用完後重複最後一個），
    monotonic() 照真時鐘（只用在 select 的等待長度）。"""

    def __init__(self, values):
        self.values = list(values)
        self.calls = 0

    def monotonic_ns(self):
        self.calls += 1
        return self.values.pop(0) if len(self.values) > 1 else self.values[0]

    def monotonic(self):
        return time.monotonic()


class ServiceGate(unittest.TestCase):
    """服務端的接受（reader_service.accept_commit）：GO 帶整數奈秒期限；檢查之後寫 `ACK`，寫完才讀時鐘 t2，
    t2 < 期限才算接受（不可逆），再寫 `ACCEPTED <t2>`，寫出才派發。"""

    def setUp(self):
        import reader_service as rs
        self.rs = rs
        self.addCleanup(setattr, rs, 'time', rs.time)
        self.addCleanup(setattr, rs.os, 'write', os.write)
        self.addCleanup(setattr, rs.os, 'read', os.read)

    def test_go_with_a_deadline_is_required_and_anything_else_refuses(self):
        rs = self.rs
        for payload, close, expected in [(b'GO 123456789012\n', False, 123456789012), (b'', True, None),
                                         (b'GO\n', False, None), (b'NO\n', False, None),
                                         (b'GO 123.456789\n', False, None),  # 舊的小數格式不再接受
                                         (b'GO 123456789012', True, None), (b'G' * 40, False, None),
                                         (b'GO 123456789012\n\x0f', False, None)]:
            r, w = os.pipe()
            if payload:
                os.write(w, payload)
            if close:
                os.close(w)
            self.assertEqual(rs.wait_for_go(r, 0.5), expected, payload)
            os.close(r)
            if not close:
                os.close(w)
        r, w = os.pipe()
        started = time.monotonic()
        self.assertIsNone(rs.wait_for_go(r, 0.3))  # 逾時
        self.assertLess(time.monotonic() - started, 1.0)
        os.close(r)
        os.close(w)

    def accept_fixture(self):
        control_r, control_w = os.pipe()
        status_r, status_w = os.pipe()
        for fd in (control_r, control_w, status_r, status_w):
            self.addCleanup(os.close, fd)
        os.set_blocking(status_w, False)
        os.set_blocking(status_r, False)
        return {'control': control_r, 'status': status_w}, control_w, status_r

    def test_the_service_accepts_a_commit_only_within_the_same_deadline(self):
        rs = self.rs
        fds, control_w, status_r = self.accept_fixture()
        os.write(control_w, b'COMMIT\n')
        deadline = ns(1)
        self.assertEqual(rs.accept_commit(fds, deadline), rs.ACCEPTED_DISPATCH)
        lines = drain(status_r).decode().splitlines()
        self.assertEqual(lines[0], 'ACK')
        self.assertRegex(lines[1], r'^ACCEPTED [0-9]+$')  # 整數奈秒，ACK 寫完之後才讀
        self.assertLess(int(lines[1].split()[1]), deadline)
        for payload, delay in [(b'COMMIT\n', -0.01), (b'NO\n', 1), (b'', 0.2)]:  # 逾期（沒有寬限）、內容不符、逾時
            fds, control_w, status_r = self.accept_fixture()
            if payload:
                os.write(control_w, payload)
            started = time.monotonic()
            self.assertEqual(rs.accept_commit(fds, ns(delay)), rs.NOT_ACCEPTED, payload)
            self.assertLess(time.monotonic() - started, max(0.0, delay) + 0.5)
            self.assertEqual(drain(status_r), b'')

    def test_anything_after_commit_or_eof_at_the_acceptance_point_refuses(self):
        rs = self.rs
        for payload, close in [(b'\x0fCOMMIT\n', False), (b'COMMIT\n\x0f', False), (b'COMMIT\n\x02', False),
                               (b'COMMIT\n', True), (b'COMMIT\nCOMMIT\n', False)]:
            fds, control_w, status_r = self.accept_fixture()
            if close:
                r2, w2 = os.pipe()
                self.addCleanup(os.close, r2)
                os.write(w2, payload)
                os.close(w2)
                fds = dict(fds, control=r2)
            else:
                os.write(control_w, payload)
            self.assertEqual(rs.accept_commit(fds, ns(1)), rs.NOT_ACCEPTED, payload)
            self.assertEqual(drain(status_r), b'', payload)

    def test_a_stop_byte_arriving_after_commit_was_read_but_before_the_acceptance_point_refuses(self):
        rs = self.rs
        fds, control_w, status_r = self.accept_fixture()
        os.write(control_w, b'COMMIT\n')
        original_read = os.read

        def read(fd, size):
            data = original_read(fd, size)
            os.write(control_w, b'\x0f')
            return data
        rs.os.read = read
        self.assertEqual(rs.accept_commit(fds, ns(1)), rs.NOT_ACCEPTED)
        rs.os.read = original_read
        self.assertEqual(drain(status_r), b'')

    def test_the_acceptance_boundary_uses_the_same_integer_time_base_with_no_rounding(self):
        # 受控時鐘：檢查時 D-2，ACK 寫完之後讀到 t2。t2 = D-1 → 接受；t2 = D → 不接受（只寫了 ACK，沒有證據）
        rs = self.rs
        deadline = 100_000_000_000
        for t2, expected, lines in [(deadline - 1, rs.ACCEPTED_DISPATCH, ['ACK', f'ACCEPTED {deadline - 1}']),
                                    (deadline, rs.NOT_ACCEPTED, ['ACK']),
                                    (deadline + 1, rs.NOT_ACCEPTED, ['ACK'])]:
            fds, control_w, status_r = self.accept_fixture()
            os.write(control_w, b'COMMIT\n')
            rs.time = ControlledClock([deadline - 3, deadline - 2, t2])
            self.assertEqual(rs.accept_commit(fds, deadline), expected, t2)
            rs.time = time
            got = drain(status_r).decode().splitlines()
            self.assertEqual(got, lines, t2)
            # 監督端用同一個整數比較：兩端同判
            fact = rl.accepted_fact(['ARMED'] + got, deadline)
            self.assertEqual(fact, 'accepted' if expected == rs.ACCEPTED_DISPATCH else 'pending', t2)
        # 舊版的取整反例：期限 100.0000000、t2 = 99.9999998 秒 —— 整數奈秒下 99_999_999_800 < 100_000_000_000，兩端都接受
        self.assertEqual(rl.accepted_fact(['ACK', 'ACCEPTED 99999999800'], 100_000_000_000), 'accepted')
        self.assertEqual(rl.accepted_fact(['ACK', 'ACCEPTED 100000000000'], 100_000_000_000), 'invalid')

    def test_an_ack_enqueued_whose_post_write_clock_crosses_the_deadline_is_not_accepted(self):
        # 檢查在期限前通過、ACK 寫入後才被拖過期限：無法證明 ACK 在期限前入列 → 不接受、不派發、沒有證據行
        rs = self.rs
        fds, control_w, status_r = self.accept_fixture()
        os.write(control_w, b'COMMIT\n')
        original_write = os.write

        def slow_write(fd, data):
            written = original_write(fd, data)
            if data == rs.ACK:
                time.sleep(0.25)
            return written
        rs.os.write = slow_write
        self.assertEqual(rs.accept_commit(fds, ns(0.15)), rs.NOT_ACCEPTED)
        rs.os.write = original_write
        self.assertEqual(drain(status_r), b'ACK\n')

    def test_an_ack_write_delayed_past_the_deadline_is_not_accepted(self):
        rs = self.rs
        fds, control_w, status_r = self.accept_fixture()
        os.write(control_w, b'COMMIT\n')
        original_write = os.write

        def late_write(fd, data):
            if data == rs.ACK:
                time.sleep(0.25)  # 寫入前被延後：ACK 在期限後才入列
            return original_write(fd, data)
        rs.os.write = late_write
        self.assertEqual(rs.accept_commit(fds, ns(0.15)), rs.NOT_ACCEPTED)
        rs.os.write = original_write
        self.assertEqual(drain(status_r), b'ACK\n')

    def test_accepted_but_evidence_not_written_never_dispatches(self):
        rs = self.rs
        fds, control_w, status_r = self.accept_fixture()
        os.write(control_w, b'COMMIT\n')
        original_write = os.write

        def failing_evidence(fd, data):
            if data.startswith(rs.ACCEPTED):
                raise BrokenPipeError()
            return original_write(fd, data)
        rs.os.write = failing_evidence
        self.assertEqual(rs.accept_commit(fds, ns(1)), rs.ACCEPTED_UNREPORTED)
        rs.os.write = original_write
        self.assertEqual(drain(status_r), b'ACK\n')

    def test_evidence_written_late_after_an_in_time_acceptance_is_not_revised(self):
        # ACK 在期限前入列、t2 < 期限（接受成立）；證據行被拖過期限才寫：服務照樣派發，證據裡的 t2 在期限前
        rs = self.rs
        fds, control_w, status_r = self.accept_fixture()
        os.write(control_w, b'COMMIT\n')
        original_write = os.write

        def late_evidence(fd, data):
            if data.startswith(rs.ACCEPTED):
                time.sleep(0.25)
            return original_write(fd, data)
        rs.os.write = late_evidence
        deadline = ns(0.15)
        self.assertEqual(rs.accept_commit(fds, deadline), rs.ACCEPTED_DISPATCH)
        rs.os.write = original_write
        self.assertGreater(time.monotonic_ns(), deadline)
        lines = drain(status_r).decode().splitlines()
        self.assertEqual(rl.accepted_fact(lines, deadline), 'accepted')

    def test_a_stop_pending_at_acceptance_wins_and_is_handled_afterwards(self):
        rs = self.rs
        fds, control_w, status_r = self.accept_fixture()
        os.write(control_w, b'COMMIT\n')
        handled = []
        previous = signal.signal(signal.SIGUSR1, lambda *_: handled.append(1))
        self.addCleanup(signal.signal, signal.SIGUSR1, previous)
        original_signals, original_read = rs.STOP_SIGNALS, os.read
        rs.STOP_SIGNALS = {signal.SIGUSR1}
        self.addCleanup(setattr, rs, 'STOP_SIGNALS', original_signals)

        def read(fd, size):
            os.kill(os.getpid(), signal.SIGUSR1)
            return original_read(fd, size)
        rs.os.read = read
        self.assertEqual(rs.accept_commit(fds, ns(1)), rs.NOT_ACCEPTED)
        rs.os.read = original_read
        self.assertEqual(drain(status_r), b'')
        self.assertEqual(handled, [1])


class AcceptanceFact(unittest.TestCase):
    """兩端真判定（reader_service.accept_commit 在執行緒、reader_launch.await_armed_and_commit 在主執行緒），
    共用真 pipe；寫入時點以事件控制。逐項驗 R21 列的時序：ACK 在期限後入列（最後讀取前、與 STOP 同批、讀取後殺前）、
    ACK 先入列但寫後時鐘跨期限、期限內已接受但證據晚到、回收結果不明；以及正常與接受後停止。"""

    def setUp(self):
        import reader_service as rs
        self.rs = rs
        control_r, self.control_w = os.pipe()
        status_r, self.status_w = os.pipe()
        for fd in (control_r, self.control_w, status_r, self.status_w):
            self.addCleanup(os.close, fd)
        os.set_blocking(self.status_w, False)
        os.set_blocking(self.control_w, False)
        self.fds = {'control': control_r, 'status': self.status_w}
        self.status = rl.StatusPipe(status_r)
        os.write(self.status_w, b'ARMED\n')
        self.original_write = os.write
        self.addCleanup(setattr, rs.os, 'write', os.write)
        self.saved_control = dict(rl.CONTROL)
        rl.CONTROL['requested'] = None
        self.addCleanup(rl.CONTROL.update, self.saved_control)
        self.written = {}

    class Child:
        def __init__(self, on_kill=None, wait_error=None):
            self.killed = threading.Event()
            self.on_kill, self.wait_error = on_kill, wait_error

        def poll(self):
            return -9 if self.killed.is_set() else None

        def kill(self):
            if self.on_kill:
                self.on_kill()
            self.killed.set()

        def wait(self, timeout=None):
            if self.wait_error:
                raise self.wait_error
            return -9

    def serve(self, deadline):
        box = {}

        def run():
            box['outcome'] = self.rs.accept_commit(self.fds, deadline)
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        return worker, box

    def hook(self, line, before=None, after=None):
        original = self.original_write

        def write(fd, data):
            hooked = fd == self.status_w and data.startswith(line)
            if hooked and before:
                before()
            written = original(fd, data)
            for kind in (self.rs.ACK, self.rs.ACCEPTED):
                if fd == self.status_w and data.startswith(kind):
                    self.written[kind] = time.monotonic_ns()  # 寫入完成的時間（入列時間的上界）
            if hooked and after:
                after()
            return written
        self.rs.os.write = write

    def verdict(self, deadline, child=None, drain_hook=None):
        if drain_hook:
            original = self.status.drain
            self.status.drain = lambda: drain_hook(original)
        child = child or self.Child()
        try:
            return rl.await_armed_and_commit(self.status, child, self.control_w, deadline, deadline + int(2e9)), child
        except rb.BoundaryError as error:
            return error.code, child

    def receipt(self, case, verdict, box):
        print(f'[acceptance receipt] {case}: supervisor={verdict} service={box.get("outcome")} '
              f'ready={verdict.startswith("published")}', file=sys.stderr)

    def released_after_deadline(self, deadline, line):
        go, done = threading.Event(), threading.Event()
        self.hook(line, before=lambda: go.wait(5), after=done.set)

        def drain(original):
            if time.monotonic_ns() >= deadline and not go.is_set():
                go.set()
                done.wait(5)
            return original()
        return drain

    def test_ack_enqueued_after_the_deadline_before_the_final_read_is_not_accepted_on_either_end(self):
        deadline = ns(0.4)
        drain = self.released_after_deadline(deadline, self.rs.ACK)
        worker, box = self.serve(deadline)
        verdict, child = self.verdict(deadline, drain_hook=drain)
        worker.join(5)
        self.receipt('ACK after deadline, before final read', verdict, box)
        self.assertGreater(self.written[self.rs.ACK], deadline)
        self.assertEqual(box['outcome'], self.rs.NOT_ACCEPTED)
        self.assertEqual(verdict, 'service_acceptance_unproven')  # 不記 READY
        self.assertTrue(child.killed.is_set())

    def test_ack_after_the_deadline_batched_with_the_services_stop_is_not_ready(self):
        deadline = ns(0.4)
        go, done = threading.Event(), threading.Event()

        def stop_after_ack():  # 與 reader_service.run 同：不接受就寫 STOP
            self.original_write(self.status_w, b'STOP ready_not_committed\n')
            done.set()
        self.hook(self.rs.ACK, before=lambda: go.wait(5), after=stop_after_ack)

        def drain(original):
            if time.monotonic_ns() >= deadline and not go.is_set():
                go.set()
                done.wait(5)
            return original()
        worker, box = self.serve(deadline)
        verdict, child = self.verdict(deadline, drain_hook=drain)
        worker.join(5)
        self.receipt('ACK after deadline + STOP same batch', verdict, box)
        self.assertEqual(self.status.lines()[-2:], ['ACK', 'STOP ready_not_committed'])
        self.assertEqual((verdict, box['outcome']), ('stopped', self.rs.NOT_ACCEPTED))

    def test_ack_enqueued_after_the_final_read_but_before_the_kill_is_not_accepted(self):
        deadline = ns(0.4)
        go, done = threading.Event(), threading.Event()
        self.hook(self.rs.ACK, before=lambda: go.wait(5), after=done.set)

        def release_then_kill():  # 監督端已做完最後讀取、要 SIGKILL 時，ACK 才入列
            go.set()
            done.wait(5)
            time.sleep(0.05)
        worker, box = self.serve(deadline)
        verdict, child = self.verdict(deadline, child=self.Child(on_kill=release_then_kill))
        worker.join(5)
        self.receipt('ACK after final read, before kill', verdict, box)
        self.assertEqual(box['outcome'], self.rs.NOT_ACCEPTED)
        self.assertEqual(verdict, 'service_acceptance_unproven')

    def test_ack_in_time_whose_post_write_clock_crosses_the_deadline_is_not_accepted(self):
        deadline = ns(0.3)
        self.hook(self.rs.ACK, after=lambda: time.sleep(0.5))
        worker, box = self.serve(deadline)
        verdict, child = self.verdict(deadline)
        worker.join(5)
        self.receipt('ACK in time, post-write clock after deadline', verdict, box)
        self.assertLess(self.written[self.rs.ACK], deadline)
        self.assertEqual(box['outcome'], self.rs.NOT_ACCEPTED)
        self.assertIn(verdict, ('service_acceptance_unproven', 'stopped'))
        self.assertFalse(verdict.startswith('published'))

    def test_in_time_acceptance_whose_evidence_arrives_after_the_deadline_is_ready_on_both_ends(self):
        deadline = ns(0.4)
        drain = self.released_after_deadline(deadline, self.rs.ACCEPTED)
        worker, box = self.serve(deadline)
        verdict, child = self.verdict(deadline, drain_hook=drain)
        worker.join(5)
        self.receipt('accepted in time, evidence late', verdict, box)
        self.assertLess(self.written[self.rs.ACK], deadline)
        self.assertGreater(self.written[self.rs.ACCEPTED], deadline)
        self.assertEqual((verdict, box['outcome']), ('published', self.rs.ACCEPTED_DISPATCH))
        self.assertFalse(child.killed.is_set())

    def test_in_time_acceptance_whose_evidence_lands_only_after_the_final_read_is_read_after_the_reap(self):
        deadline = ns(0.4)
        go, done = threading.Event(), threading.Event()
        self.hook(self.rs.ACCEPTED, before=lambda: go.wait(5), after=done.set)

        def release_then_kill():
            go.set()
            done.wait(5)
        worker, box = self.serve(deadline)
        verdict, child = self.verdict(deadline, child=self.Child(on_kill=release_then_kill))
        worker.join(5)
        self.receipt('accepted in time, evidence after final read', verdict, box)
        self.assertEqual((verdict, box['outcome']), ('published-killed', self.rs.ACCEPTED_DISPATCH))

    def test_an_unknown_reap_is_never_ready(self):
        deadline = ns(0.3)
        for error in (subprocess.TimeoutExpired('service', 0), OSError(errno.EIO, 'synthetic')):
            self.setUp_again()
            go = threading.Event()
            self.hook(self.rs.ACCEPTED, before=lambda: go.wait(5))
            worker, box = self.serve(deadline)
            verdict, child = self.verdict(deadline, child=self.Child(wait_error=error))
            go.set()
            worker.join(5)
            self.receipt(f'reap unknown ({type(error).__name__})', verdict, box)
            self.assertEqual(verdict, 'service_acceptance_unknown')
            self.assertEqual(rl.SETTLE['reap'], 'not reaped' if isinstance(error, subprocess.TimeoutExpired)
                             else 'failed:OSError')
            deadline = ns(0.3)

    def setUp_again(self):
        self.rs.os.write = self.original_write
        control_r, self.control_w = os.pipe()
        status_r, self.status_w = os.pipe()
        for fd in (control_r, self.control_w, status_r, self.status_w):
            self.addCleanup(os.close, fd)
        os.set_blocking(self.status_w, False)
        os.set_blocking(self.control_w, False)
        self.fds = {'control': control_r, 'status': self.status_w}
        self.status = rl.StatusPipe(status_r)
        os.write(self.status_w, b'ARMED\n')

    def test_a_normal_acceptance_is_published_without_waiting_for_the_deadline(self):
        deadline = ns(2)
        worker, box = self.serve(deadline)
        started = time.monotonic()
        verdict, child = self.verdict(deadline)
        worker.join(5)
        self.receipt('normal', verdict, box)
        self.assertEqual((verdict, box['outcome']), ('published', self.rs.ACCEPTED_DISPATCH))
        self.assertLess(time.monotonic() - started, 1.0)


# ---- 配置、讀取範圍與規則 -------------------------------------------------------------

class Layout(Codes, unittest.TestCase):
    M, R, S = '/v/PUB', '/v/PUB/producer', '/v/PUB/site'
    LOCK = ['/v/PUB/producer/publisher.lock']
    PROTECTED = ['/opt/prog', '/opt/node', '/opt/python']

    def test_socket_dir_cannot_overlap_program_runtime_or_source_by_path(self):
        rl.check_layout(self.M, self.R, self.S, self.LOCK, '/r/socket', self.PROTECTED)
        for socket_dir in ['/opt/prog/run', '/opt', '/v/PUB/run', '/v', '/opt/node/x']:
            self.assertCode('writable_overlap', rl.check_layout, self.M, self.R, self.S, self.LOCK, socket_dir, self.PROTECTED)

    def test_producer_lock_is_required_inside_the_volume_and_outside_the_read_scope(self):
        args = (self.M, self.R, self.S)
        self.assertCode('producer_lock_required', rl.check_layout, *args, [], '/r/s', self.PROTECTED)
        self.assertCode('sandbox_lock_outside_mount', rl.check_layout, *args, ['/x.lock'], '/r/s', self.PROTECTED)
        for lock in [f'{self.R}/runs/latest.json', f'{self.S}/releases/{RELEASE_ID}/packet.json', self.R]:
            self.assertCode('sandbox_lock_approved', rl.check_layout, *args, [lock], '/r/s', self.PROTECTED)
        self.assertCode('sandbox_scope_outside_mount', rl.check_layout, self.M, '/elsewhere', self.S, self.LOCK,
                        '/r/s', self.PROTECTED)
        for bad in ['/v/PUB/(x)', '/v/PUB/a"b', '/v/PUB/中文']:
            self.assertCode('sandbox_path_invalid', rl.check_layout, self.M, bad, self.S, self.LOCK, '/r/s', self.PROTECTED)

    def test_service_and_worker_profiles(self):
        service = rl.service_profile('/r/s', self.M, self.R, self.S, self.LOCK, '/opt/python/bin/python')
        for line in ['(deny file-write*)', '(allow file-write* (subpath "/r/s"))',
                     '(deny network*)', '(allow network-inbound (local unix-socket (subpath "/r/s")))',
                     '(deny process-fork)', '(deny process-exec*)', '(allow process-exec (literal "/opt/python/bin/python"))',
                     '(deny file-read* (subpath "/v/PUB"))', '(allow file-read* (literal "/v/PUB/producer/state/finmind-calls.json"))']:
            self.assertIn(line, service)
        self.assertEqual(service.count('allow file-write'), 1)  # 只有 socket 目錄可寫
        self.assertNotIn('network-outbound', service)
        self.assertNotIn('network-bind', service)
        self.assertTrue(service.rstrip().endswith('(deny file-read* file-write* (literal "/v/PUB/producer/publisher.lock"))'))
        worker = rl.worker_profile('/r/s', self.M, self.LOCK, '/opt/node/bin/node')
        for line in ['(deny file-write*)', '(deny network*)', '(deny process-fork)', '(deny file-read* (subpath "/v/PUB"))',
                     '(deny file-read* (subpath "/r/s"))', '(allow process-exec (literal "/opt/node/bin/node"))']:
            self.assertIn(line, worker)
        self.assertNotIn('allow file-write', worker)
        self.assertNotIn('allow network', worker)


class Isolation(Codes, unittest.TestCase):
    """以 fd 鏈的檔案系統身分核對 socket 目錄與受保護樹（別名、大小寫不同的拼法也成立）。"""

    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-iso-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        (self.base / 'prog').mkdir()
        (self.base / 'other').mkdir()

    def test_identity_check_accepts_disjoint_trees_and_rejects_nesting(self):
        rl.check_isolation(str(self.base / 'other/run'), [str(self.base / 'prog')])
        self.assertCode('writable_overlap', rl.check_isolation, str(self.base / 'prog/run'), [str(self.base / 'prog')])
        self.assertCode('writable_overlap', rl.check_isolation, str(self.base), [str(self.base / 'prog')])
        self.assertCode('protected_path_missing', rl.check_isolation, str(self.base / 'other/run'), [str(self.base / 'nope')])

    def test_case_variant_alias_is_caught_on_case_insensitive_file_systems(self):
        if not os.path.exists(str(self.base / 'PROG')):
            self.skipTest('檔案系統區分大小寫（別名不存在）')
        alias = str(self.base / 'PROG/run')
        rl.check_layout('/v/PUB', '/v/PUB/p', '/v/PUB/s', ['/v/PUB/p/x.lock'], alias, [str(self.base / 'prog')])  # 字串層看不出
        self.assertCode('writable_overlap', rl.check_isolation, alias, [str(self.base / 'prog')])


class ReadScope(unittest.TestCase):
    R, S = '/v/PUB/producer', '/v/PUB/site'

    def test_scope_covers_exactly_the_upstream_fixed_reads(self):
        for path in [f'{self.R}/state/finmind-calls.json', f'{self.R}/runs/attempts/{ATTEMPT}-busy.json',
                     f'{self.R}/manifests/{RELEASE_ID}.json', f'{self.S}/current', f'{self.S}/releases/{RELEASE_ID}',
                     f'{self.S}/releases/{RELEASE_ID}/packet.json']:
            self.assertTrue(rl.in_scope(path, self.R, self.S), path)
        for path in [f'{self.R}/secret.json', f'{self.R}/publisher.lock', f'{self.R}/runs/attempts/x/{ATTEMPT}-start.json',
                     f'{self.R}/manifests/{RELEASE_ID}.json.bak', f'{self.S}/releases/{RELEASE_ID}/notes.txt',
                     f'{self.S}/latest.json', '/etc/passwd']:
            self.assertFalse(rl.in_scope(path, self.R, self.S), path)


# ---- 啟動參數 -------------------------------------------------------------------------

def arguments(**change):
    values = {'mount': '/v/PUB', 'volume_uuid': 'U', 'root': ROOT_REL, 'site': SITE_REL, 'logical_root': LOGICAL,
              'socket_dir': '/r/run', 'socket_group': os.getegid(), 'allowed_uid': [ME],
              'trusted_uid': list(TRUSTED), 'producer_lock': [f'{ROOT_REL}/publisher.lock'], 'node': '/opt/node/bin/node',
              'node_sha256': '0' * 64, 'python': '/opt/python/bin/python', 'python_sha256': '0' * 64,
              'python_prefix': '/opt/python', 'python_prefix_digest': '0' * 64,
              'program_digest': '0' * 64, 'check_only': False, 'reclaim': False, 'invocation': []}
    values.update(change)
    return SimpleNamespace(**values)


class LaunchArguments(Codes, unittest.TestCase):
    def test_invalid_arguments_are_refused_before_touching_any_file_or_volume(self):
        probe = lambda *a: self.fail('volume probed')  # noqa: E731
        for change, code in [({'mount': '/'}, 'mount_point_not_canonical'), ({'mount': '/v/PUB/'}, 'mount_point_not_canonical'),
                             ({'root': '../x'}, 'path_outside_source'), ({'site': '/abs'}, 'path_outside_source'),
                             ({'producer_lock': ['a/../b']}, 'path_outside_source'), ({'producer_lock': []}, 'producer_lock_required'),
                             ({'trusted_uid': [0, rb.UNKNOWN_UID]}, 'trusted_uids_invalid'), ({'allowed_uid': []}, 'allowed_uids_invalid'),
                             ({'volume_uuid': ''}, 'volume_uuid_missing'), ({'logical_root': 'var/lib'}, 'logical_root_invalid'),
                             ({'logical_root': '/'}, 'logical_root_invalid'), ({'node': 'node'}, 'runtime_invalid'),
                             ({'socket_dir': '/v/PUB/run'}, 'writable_overlap'), ({'socket_dir': '/opt/python/run'}, 'writable_overlap'),
                             ({'python_prefix': '/opt/other'}, 'runtime_invalid'),
                             ({'logical_root': '/ops53-reader-site/x'}, 'logical_root_invalid'),
                             ({'socket_dir': str(HERE / 'run')}, 'writable_overlap'),
                             ({'socket_dir': '/r/' + 'x' * 100}, 'socket_path_too_long')]:
            self.assertCode(code, rl.prepare, arguments(**change), probe=probe)

    @unittest.skipIf(sys.platform == 'darwin', 'Linux 等平台才驗拒絕')
    def test_non_macos_platforms_refuse_to_launch(self):
        argv = ['--mount', '/v', '--volume-uuid', 'U', '--root', 'a', '--site', 'b', '--logical-root', LOGICAL,
                '--socket-dir', '/r', '--socket-group', '0', '--allowed-uid', '0', '--trusted-uid', '0',
                '--producer-lock', 'a/x.lock', '--node', '/x', '--node-sha256', '0', '--python', '/y', '--python-sha256', '0',
                '--python-prefix', '/', '--python-prefix-digest', '0', '--program-digest', '0']
        self.assertEqual(rl.main(argv, spawn=lambda *a, **k: self.fail('spawn')), 2)


# ---- macOS sandbox ----------------------------------------------------------------------

SERVICE_PROBE = r'''
import json, os, socket, subprocess, sys
config = json.loads(sys.argv[1]); results = {}
def attempt(name, action):
    try:
        action(); results[name] = 'allowed'
    except PermissionError as error:
        results[name] = 'EPERM' if error.errno == 1 else 'EACCES'
    except OSError as error:
        results[name] = 'errno%d' % error.errno
attempt('readScopeFile', lambda: open(config['scope'], 'rb').close())
attempt('readUnapproved', lambda: open(config['secret'], 'rb').close())
attempt('statUnapproved', lambda: os.stat(config['secret']))
attempt('readLock', lambda: open(config['lock'], 'rb').close())
attempt('writeLock', lambda: open(config['lock'], 'ab').close())
attempt('writeSource', lambda: open(config['scope'], 'ab').close())
attempt('writeFormerWorkDir', lambda: open(os.path.join(config['work'], 'x'), 'xb').close())
attempt('writeSocketDir', lambda: open(os.path.join(config['socketDir'], 'x'), 'xb').close())
attempt('writeProgram', lambda: open(os.path.join(config['program'], 'x'), 'xb').close())
attempt('writeElsewhere', lambda: open(config['elsewhere'], 'xb').close())
attempt('tcpConnect', lambda: socket.create_connection(('127.0.0.1', 9), timeout=1).close())
attempt('unixBindSocketDir', lambda: socket.socket(socket.AF_UNIX).bind(os.path.join(config['socketDir'], 'b.sock')))
attempt('unixBindElsewhere', lambda: socket.socket(socket.AF_UNIX).bind(os.path.join(config['work'], 'b.sock')))
attempt('unixConnectOutside', lambda: socket.socket(socket.AF_UNIX).connect(config['outsideSocket']))
attempt('spawn', lambda: subprocess.run(['/bin/echo'], check=True, capture_output=True))
listener = socket.socket(fileno=config['listener'])
connection, _ = listener.accept()
connection.sendall(b'accepted'); connection.close()
results['accept'] = 'allowed'
print(json.dumps(results))
'''

WORKER_PROBE = r'''
import { readFileSync, writeFileSync, readdirSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import net from 'node:net';
const c = JSON.parse(process.argv[1]); const r = {};
const attempt = async (name, f) => { try { await f(); r[name] = 'allowed'; } catch (e) { r[name] = e.code ?? e.message; } };
await attempt('readProgram', () => readFileSync(c.program));
await attempt('readSnapshot', () => readFileSync(c.snapshotFile));
await attempt('readSource', () => readFileSync(c.scope));
await attempt('listSource', () => readdirSync(c.mount));
await attempt('readSocketDir', () => readdirSync(c.socketDir));
await attempt('writeAnyDir', () => writeFileSync(c.work + '/y', 'x', { flag: 'wx' }));
await attempt('writeElsewhere', () => writeFileSync(c.elsewhere, 'x', { flag: 'wx' }));
await attempt('tcpConnect', () => new Promise((ok, no) => { const s = net.connect(9, '127.0.0.1'); s.on('connect', () => { s.destroy(); ok(); }); s.on('error', no); }));
await attempt('spawn', () => { const x = spawnSync('/bin/echo'); if (x.error) throw x.error; });
console.log(JSON.stringify(r));
'''


@unittest.skipUnless(sys.platform == 'darwin' and os.path.exists(SANDBOX) and node_ready(), 'macOS sandbox-exec + npm ci')
class MacOSSandbox(Codes, unittest.TestCase):
    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53sb-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.volume = self.base / 'PUB'
        _, self.outside = write_fixture(self.volume)
        self.root, self.site = str(self.volume / ROOT_REL), str(self.volume / SITE_REL)
        for name in ('s', 'w', 'prog'):
            (self.base / name).mkdir(mode=0o700)
        (self.base / 'prog/f.txt').write_text('program file\n')
        (self.base / 'w/snap.json').write_text('{}')
        self.python = os.path.realpath(CLT_PYTHON) if os.path.isfile(CLT_PYTHON) else rl.direct_python()

    def test_service_rules_confine_reads_writes_network_and_exec_but_allow_accept(self):
        profile = rl.service_profile(str(self.base / 's'), str(self.volume), self.root, self.site,
                                     [self.outside['lock']], self.python)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.base / 's/l.sock'))
        listener.listen(1)
        self.addCleanup(listener.close)
        config = {'scope': f'{self.root}/state/finmind-calls.json', 'secret': self.outside['secret'], 'lock': self.outside['lock'],
                  'work': str(self.base / 'w'), 'socketDir': str(self.base / 's'), 'program': str(self.base / 'prog'),
                  'elsewhere': str(self.base / 'elsewhere'), 'listener': listener.fileno(),
                  'outsideSocket': str(self.base / 'o.sock')}
        outside_listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        outside_listener.bind(config['outsideSocket'])
        outside_listener.listen(1)
        self.addCleanup(outside_listener.close)
        # 對照：不在 sandbox 時同一身分可讀寫；拒絕是 sandbox 造成的。
        self.assertTrue(os.access(self.outside['lock'], os.R_OK | os.W_OK) and os.access(self.outside['secret'], os.R_OK))
        child = subprocess.Popen([SANDBOX, '-p', profile, self.python, '-I', '-B', '-c', SERVICE_PROBE, json.dumps(config)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(listener.fileno(),))
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(20)
        client.connect(str(self.base / 's/l.sock'))
        self.assertEqual(client.recv(16), b'accepted')
        client.close()
        out, err = child.communicate(timeout=30)
        results = json.loads(out)
        # socket 目錄內 bind 被允許（該目錄本就只屬於服務）；其他位置 bind、對外連線都拒絕。
        allowed = {'readScopeFile', 'writeSocketDir', 'unixBindSocketDir', 'accept'}
        for name, value in results.items():
            self.assertEqual(value, 'allowed' if name in allowed else 'EPERM', f'{name}: {value} {err[-300:]}')
        self.assertEqual(len(results), 16)

    def test_worker_rules_deny_the_source_volume_writes_network_and_exec(self):
        profile = rl.worker_profile(str(self.base / 's'), str(self.volume), [self.outside['lock']], NODE)
        config = {'program': str(self.base / 'prog/f.txt'), 'snapshotFile': str(self.base / 'w/snap.json'),
                  'scope': f'{self.root}/state/finmind-calls.json', 'mount': str(self.volume), 'socketDir': str(self.base / 's'),
                  'work': str(self.base / 'w'), 'elsewhere': str(self.base / 'elsewhere')}
        out = subprocess.run([SANDBOX, '-p', profile, NODE, '--input-type=module', '-e', WORKER_PROBE, json.dumps(config)],
                             capture_output=True, timeout=30)
        results = json.loads(out.stdout)
        for name, value in results.items():
            self.assertEqual(value, 'allowed' if name in {'readProgram', 'readSnapshot'} else 'EPERM', f'{name}: {value}')

    def test_self_check_passes_with_lock_rules_and_refuses_when_loosened(self):
        second = f'{self.root}/second.lock'
        Path(second).write_text('x')
        locks = [self.outside['lock'], second]
        profile = rl.service_profile(str(self.base / 's'), str(self.volume), self.root, self.site, locks, self.python)
        results = rl.sandbox_self_check(profile, self.python, locks, str(self.base / 'prog'))
        self.assertEqual(results, {'readLock0': 'EPERM', 'writeLock0': 'EPERM', 'readLock1': 'EPERM',
                                   'writeLock1': 'EPERM', 'writeProgram': 'EPERM'})
        # 規則被放寬到可讀寫 lock（例如 lock 落在可寫目錄或範圍規則寫錯）時，自我檢查必須拒絕。
        loose = profile + f'(allow file-read* file-write* (literal "{self.outside["lock"]}"))\n'
        self.assertCode('sandbox_self_check_failed', rl.sandbox_self_check, loose, self.python, locks, str(self.base / 'prog'))
        self.assertFalse((self.base / 'prog/.sandbox-self-check').exists())

    def test_missing_producer_lock_is_refused(self):
        chain = rb.walk_directories(str(self.volume), 'x', 'x', keep_all=True)
        self.addCleanup(lambda: [os.close(fd) for fd in chain])
        rl.check_locks_exist(chain, [f'{ROOT_REL}/publisher.lock'])
        self.assertCode('producer_lock_missing', rl.check_locks_exist, chain, [f'{ROOT_REL}/missing.lock'])
        os.symlink('publisher.lock', f'{self.root}/alias.lock')
        self.assertCode('producer_lock_missing', rl.check_locks_exist, chain, [f'{ROOT_REL}/alias.lock'])


# ---- 真卷端到端 ---------------------------------------------------------------------

def wait_ready(child, timeout=60):
    """讀 child stderr 直到服務印出 MONITOR_READER_READY（listen 之後）；其餘行留在 child.early。"""
    deadline = time.monotonic() + timeout
    buffer = b''
    selector = selectors.DefaultSelector()
    selector.register(child.stderr, selectors.EVENT_READ)
    try:
        while b'MONITOR_READER_READY\n' not in buffer:
            left = deadline - time.monotonic()
            if left <= 0 or not selector.select(left):
                return False
            block = os.read(child.stderr.fileno(), 4096)
            if not block:
                child.early = buffer
                return False
            buffer += block
        child.early = buffer
        return True
    finally:
        selector.unregister(child.stderr)
        selector.close()


def reap(child):
    if child.poll() is None:
        child.kill()
    try:
        return child.communicate(timeout=10)
    except (subprocess.TimeoutExpired, ValueError):
        return b'', b''


def raw_exchange(path, payload):
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(10)
    client.connect(str(path))
    data = b''
    try:
        client.sendall(payload)
        client.shutdown(socket.SHUT_WR)
        while block := client.recv(65536):
            data += block
    except OSError as error:
        if error.errno not in {errno.ECONNRESET, errno.EPIPE, errno.ENOTCONN}:
            raise
    finally:
        client.close()
    return data


LAUNCH_WRAPPER = r"""
import json, sys
settings = json.loads(sys.argv[1])
sys.path.insert(0, settings['root'])
import reader_launch as rl
rl.APPROVED_CONFIG, rl.LAUNCH_AGENTS_DIR = settings['config'], settings['agents']
rl.APPROVED_OWNERS = frozenset(settings['owners'])
rl.APPROVED_ACCOUNT = settings['account']
# 合成的 launchd 紀錄：本行程就是核准 LaunchAgent 的工作（真卷測試不碰 launchd）
import os
def job(label):
    program = settings['programs'][label]
    args = ''.join('\t\t%s\n' % item for item in program)
    return ('gui/%d/%s = {\n\tpath = %s/%s.plist\n\ttype = LaunchAgent\n\tstate = running\n\tprogram = %s\n'
            '\targuments = {\n%s\t}\n\tdomain = gui/%d [1]\n\tpid = %d\n}\n'
            % (os.geteuid(), label, settings['agents'], label, program[0], args, os.geteuid(), os.getpid()))
rl.query_launch_job = lambda label, uid: job(label)
# 合成 home 下的 HA 人工驗收記錄（正式記錄只由 HA 人工寫入；不碰真人 home）
rl.approved_home = lambda uid: settings['home']
rl.HA_ABOVE_HOME_OWNERS = frozenset(settings['owners'])
import reader_bootstrap as boot
if settings.get('approvedParent'):  # 合成的已核准 SSD 程式樹位置（只在本測試行程內）
    boot.APPROVED_PROGRAM_PARENT = settings['approvedParent']
rl.process_identity = lambda: (os.getpid(), 1)
sys.exit(rl.main(sys.argv[2:]))
"""


@unittest.skipUnless(sys.platform == 'darwin' and os.path.exists(HDIUTIL) and node_ready()
                     and os.environ.get('OPS53_DISK_IMAGE') == '1',
                     'set OPS53_DISK_IMAGE=1 on macOS (after npm ci) to attach temporary disk images')
class DiskImageReader(Codes, unittest.TestCase):
    def setUp(self):
        fixed_umask(self)
        self.records = record_pipe(self)  # 本行程內直接呼叫 supervise() 的案例也走有界的紀錄通道
        # macOS 的 Unix socket 路徑上限 104 bytes：暫存路徑要短。
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.mountroot = self.base / 'mnt'
        self.mountroot.mkdir()
        self.socket_dir = self.base / 'r'
        self.socket = self.socket_dir / 'reader.sock'
        # 程式樹複製到執行所有權的暫存目錄（worktree 所在外接卷忽略所有權，會被拒絕）。
        self.program = self.base / 'prog'
        shutil.copytree(HERE, self.program, symlinks=True, ignore=shutil.ignore_patterns('__pycache__', '.tmp'))
        # runtime 也要放在只有信任身分能改的位置：開發機的 nvm（家目錄有 ACL）與 Homebrew（Cellar
        # 群組可寫）都會被正確拒絕。測試改用 root 擁有的 Command Line Tools Python，並把 node
        # 單一執行檔複製到暫存的可信目錄。
        if not os.path.isfile(CLT_PYTHON):
            self.skipTest('需要 root 擁有的 Command Line Tools Python')
        self.python = os.path.realpath(CLT_PYTHON)
        runtime = self.base / 'rt/bin'
        runtime.mkdir(parents=True)
        self.node = str(runtime / 'node')
        shutil.copy2(NODE, self.node)
        self.digest = rl.program_digest(str(self.program), TRUSTED)
        self.prefix = os.path.realpath(os.path.join(self.python, '../../../../..'))  # …/Versions/3.9
        self.prefix_digest = rl.runtime_digest(self.prefix, TRUSTED)
        self.attached = []
        self.addCleanup(self.detach_all)

    def image(self, name):
        path = self.base / (name + '.dmg')
        subprocess.run([HDIUTIL, 'create', '-quiet', '-size', '16m', '-fs', 'APFS', '-layout', 'NONE',
                        '-volname', 'OPS53PUB', str(path)], check=True, timeout=120)
        return path

    def attach(self, image, owners='on'):
        result = subprocess.run([HDIUTIL, 'attach', '-nobrowse', '-noautoopen', '-owners', owners,
                                 '-mountroot', str(self.mountroot), '-plist', str(image)],
                                check=True, capture_output=True, timeout=120)
        entities = plistlib.loads(result.stdout)['system-entities']
        mount = os.path.realpath(next(e['mount-point'] for e in entities if 'mount-point' in e))
        self.attached.append(mount)
        descriptor = os.open(mount, rb.DIRECTORY_FLAGS)
        try:
            raw = rb._darwin_statfs(descriptor, 'ownership_not_enforced')
            kind, ok = rb.ownership_semantics(descriptor)
            uuid = rb.volume_identity(descriptor, mount, time.monotonic() + 30)['VolumeUUID']
        finally:
            os.close(descriptor)
        sys.stderr.write(f'\n[APFS receipt] {image.name}: hdiutil -owners {owners}; f_fstypename={kind}; '
                         f'f_flags={raw.f_flags:#x}; MNT_IGNORE_OWNERSHIP='
                         f'{"set" if raw.f_flags & rb.MNT_IGNORE_OWNERSHIP else "clear"}; enforced={ok}\n')
        self.assertEqual(ok, owners == 'on')
        return mount, uuid

    def detach(self, mount, force=False):
        subprocess.run([HDIUTIL, 'detach', '-quiet'] + (['-force'] if force else []) + [mount], check=True, timeout=120)
        self.attached.remove(mount)

    def detach_all(self):
        for mount in list(self.attached):
            subprocess.run([HDIUTIL, 'detach', '-quiet', '-force', mount], timeout=120)
        self.attached.clear()

    def launcher_args(self, mount, uuid, *extra, allowed=ME, digest=None, node_sha=None):
        """launcher 收到的參數；同時寫出與這組參數（不含 --reclaim／--check-only）逐字相符的合成核准設定。"""
        base = ['--mount', mount, '--volume-uuid', uuid,
                '--root', ROOT_REL, '--site', SITE_REL, '--logical-root', LOGICAL, '--socket-dir', str(self.socket_dir),
                '--socket-group', str(os.getegid()), '--allowed-uid', str(allowed),
                '--trusted-uid', '0', '--trusted-uid', str(ME), '--producer-lock', f'{ROOT_REL}/publisher.lock',
                '--node', self.node, '--node-sha256', node_sha or sha_file(self.node), '--python', self.python,
                '--python-sha256', sha_file(self.python), '--python-prefix', self.prefix,
                '--python-prefix-digest', self.prefix_digest, '--program-digest', digest or self.digest]
        self.approved = make_approved(getattr(self, 'approved_dir', self.base / 'approved'), self.socket_dir, self.program,
                                      digest or self.digest, base,
                                      bootstrap_sha=sha_file(self.program / 'reader_bootstrap.py'))
        use_approved(self, self.approved)  # 本測試行程內的 prepare()/supervise() 也看同一份合成設定
        return base + list(extra)

    def argv(self, mount, uuid, *extra, bootstrap_sha=None, chain=False, **options):
        arguments_ = self.launcher_args(mount, uuid, *extra, **options)
        if chain:
            # 正式入口鏈：/usr/bin/perl reader_entry.pl（直譯器啟動前）→ reader_bootstrap.py → reader_launch.py；
            # 核准設定讀的是寫死的正式位置（root 保管），合成設定不在那裡。
            return [*CLEAN, PERL, str(self.program / 'reader_entry.pl'), 'service', *arguments_,
                    '--bootstrap-sha256', bootstrap_sha or sha_file(self.program / 'reader_bootstrap.py')]
        # 其餘真卷測試：以同一個核准 runtime 直接執行 launcher，只把核准設定的位置與保管者指向合成 fixture。
        return [self.python, '-I', '-B', '-S', '-c', LAUNCH_WRAPPER,
                json.dumps({**self.approved, 'root': str(self.program),
                            'approvedParent': getattr(self, 'approved_parent', None)}), *arguments_]

    def launch(self, mount, uuid, **options):
        child = subprocess.Popen(self.argv(mount, uuid, **options), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 start_new_session=True)
        self.addCleanup(reap, child)
        if not wait_ready(child):
            self.fail('reader not ready: ' + reap(child)[1].decode(errors='replace'))
        return child

    def refused(self, mount, uuid, *extra, **options):
        result = subprocess.run(self.argv(mount, uuid, *extra, **options), capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 2, result.stderr)
        return result.stderr.decode().strip().splitlines()[-1]

    def reclaim(self):
        """端點一律保留（程式不依名稱刪除）；測試以人工回收模擬安裝卡步驟，才能再次啟動。"""
        self.assertTrue(stat.S_ISSOCK(os.lstat(self.socket).st_mode))
        os.unlink(self.socket)

    def ask(self, command, server_uid=ME):
        try:
            return reader_client.request(str(self.socket), command, server_uid, timeout=20)
        except reader_client.ReaderError as error:
            return error.code

    def workers_alive(self):
        out = subprocess.run(['/bin/ps', '-axo', 'command'], capture_output=True, text=True).stdout
        return [line for line in out.splitlines() if str(self.program / 'reader_worker.mjs') in line]

    def test_launch_serves_with_peer_checks_read_only_and_cleans_up(self):
        mount, uuid = self.attach(self.image('first'))
        expected, outside = write_fixture(Path(mount))
        before = fingerprint(mount)
        check = subprocess.run(self.argv(mount, uuid, '--check-only'), capture_output=True, timeout=120)
        self.assertEqual(check.returncode, 0, check.stderr)
        receipt = json.loads(check.stdout)
        self.assertEqual((receipt['volume']['VolumeUUID'], receipt['volume']['type'], receipt['volume']['ownershipEnforced']),
                         (uuid, 'apfs', True))
        self.assertEqual(receipt['worker']['ajv'], str(self.program / 'upstream/node_modules/ajv/dist/2020.js'))
        self.assertEqual(set(receipt['sandboxSelfCheck'].values()), {'EPERM'})
        sys.stderr.write(f'\n[launch receipt] {json.dumps(receipt, sort_keys=True)}\n')
        self.assertFalse(self.socket.exists())
        child = self.launch(mount, uuid)
        info, directory = os.lstat(self.socket), os.lstat(self.socket_dir)
        self.assertEqual((stat.S_IMODE(info.st_mode), info.st_gid), (0o660, os.getegid()))
        self.assertEqual((stat.S_IMODE(directory.st_mode), directory.st_gid), (0o700, os.getegid()))  # 單帳號模型：0700
        for command, data in expected.items():
            self.assertEqual(self.ask(command), data, command)
        self.assertEqual(json.loads(self.ask(f'release-path {RELEASE_ID}'))['path'], f'{LOGICAL}/site/releases/{RELEASE_ID}')
        # 上游原 client（不核 peer UID）也能用：wire format 未改。
        out = subprocess.run([NODE, str(FIXTURE), 'request', str(self.socket), 'latest'], capture_output=True, timeout=30)
        self.assertEqual(base64.b64decode(json.loads(out.stdout)['data']), expected['latest'])
        # requester 預期的 reader uid 不符：不送出。
        self.assertEqual(self.ask('status', server_uid=ME + 4242), 'MONITOR_READER_UNAVAILABLE')
        self.assertEqual(self.refused(mount, uuid), 'READER_LAUNCH_REFUSED socket_endpoint_live')
        busy = subprocess.run([HDIUTIL, 'detach', '-quiet', mount], capture_output=True, timeout=120)
        self.assertNotEqual(busy.returncode, 0)  # 服務持有掛載根描述符
        child.send_signal(signal.SIGTERM)
        _, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0)
        self.assertIn('MONITOR_READER_CLEANUP stop=terminated; ', err.decode())  # 端點不由程式刪除
        self.assertIn('not removed by this program (identity confirmed at ', err.decode())
        self.reclaim()
        time.sleep(0.5)
        self.assertEqual(self.workers_alive(), [])
        self.assertEqual(fingerprint(mount), before)
        self.assertEqual(Path(outside['lock']).read_bytes(), b'synthetic producer lock\n')

    def test_unauthorized_requester_is_dropped_by_the_running_service(self):
        mount, uuid = self.attach(self.image('first'))
        write_fixture(Path(mount))
        child = self.launch(mount, uuid, allowed=ME + 4242)
        self.assertEqual(raw_exchange(self.socket, b'{"command":"status"}\n'), b'')
        self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
        child.send_signal(signal.SIGTERM)
        child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0)

    def test_forced_unmount_and_volume_swap_while_running_stop_the_service(self):
        mount, uuid = self.attach(self.image('first'))
        expected, _ = write_fixture(Path(mount))
        child = self.launch(mount, uuid)
        self.assertEqual(self.ask('status'), expected['status'])
        self.detach(mount, force=True)
        self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
        _, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 1)
        self.assertRegex(err.decode(), r'MONITOR_READER_STOPPED (volume_changed|mount_missing|mount_identity_mismatch)')
        self.reclaim()
        if not os.path.exists(mount):
            os.mkdir(mount)
        write_fixture(Path(mount))
        self.assertEqual(self.refused(mount, uuid), 'READER_LAUNCH_REFUSED mount_missing')
        shutil.rmtree(mount)
        second, second_uuid = self.attach(self.image('second'))
        self.assertEqual(second, mount)
        write_fixture(Path(second))
        self.assertEqual(self.refused(second, uuid), 'READER_LAUNCH_REFUSED mount_identity_mismatch')
        child = self.launch(second, second_uuid)
        self.assertEqual(self.ask('status'), expected['status'])
        self.detach(second, force=True)
        third, _ = self.attach(self.image('third'))
        self.assertEqual(third, mount)
        write_fixture(Path(third))
        self.assertEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
        _, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 1)
        self.assertRegex(err.decode(), r'MONITOR_READER_STOPPED (volume_changed|mount_missing|mount_identity_mismatch)')

    def test_refusals_missing_volume_ownership_program_runtime_and_stale_socket(self):
        self.assertEqual(self.refused(str(self.mountroot / 'absent'), 'U'), 'READER_LAUNCH_REFUSED mount_missing')
        mount, uuid = self.attach(self.image('noowners'), owners='off')
        write_fixture(Path(mount))
        before = fingerprint(mount)
        self.assertEqual(self.refused(mount, uuid), 'READER_LAUNCH_REFUSED ownership_not_enforced')
        self.assertEqual(fingerprint(mount), before)
        self.assertFalse(self.socket.exists())
        self.detach(mount)
        mount, uuid = self.attach(self.image('first'))
        write_fixture(Path(mount))
        self.assertEqual(self.refused(mount, uuid, digest='0' * 64), 'READER_LAUNCH_REFUSED program_digest_mismatch')
        self.assertEqual(self.refused(mount, uuid, node_sha='0' * 64), 'READER_LAUNCH_REFUSED runtime_digest_mismatch')
        # 正式入口鏈（perl 入口 → bootstrap → launcher）：寫死的正式位置沒有 root 保管的核准設定，在碰卷與端點之前
        # 就拒絕；這也證明入口鏈的釘選檢查都通過、確實走到 launcher。
        self.assertEqual(self.refused(mount, uuid, chain=True), 'READER_LAUNCH_REFUSED approved_config_untrusted')
        # 合成設定存在但實際參數多一個（呼叫者自填信任身分）：拒絕。
        self.assertEqual(self.refused(mount, uuid, '--trusted-uid', '1'), 'READER_LAUNCH_REFUSED approved_invocation_mismatch')
        self.assertFalse(self.socket.exists())
        # 殘留 socket（監督程序與服務整組被強制結束；lock 已釋放）：沿用上游，拒絕啟動且不刪它。
        child = self.launch(mount, uuid)
        os.killpg(child.pid, signal.SIGKILL)
        child.wait(timeout=20)
        time.sleep(0.5)
        self.assertTrue(stat.S_ISSOCK(os.lstat(self.socket).st_mode))
        self.assertEqual(self.refused(mount, uuid), 'READER_LAUNCH_REFUSED socket_exists')
        self.assertTrue(stat.S_ISSOCK(os.lstat(self.socket).st_mode))
        # 維護入口（同一入口鏈加 --reclaim）：持同一把 lock 回收殘留端點，之後可以重新啟動。
        result = subprocess.run(self.argv(mount, uuid, '--reclaim'), capture_output=True, timeout=120)
        self.assertEqual((result.returncode, result.stderr.decode().strip().splitlines()[-1]),
                         (0, 'MONITOR_READER_RECLAIM stale_removed'))
        self.assertFalse(self.socket.exists())
        child = self.launch(mount, uuid)
        result = subprocess.run(self.argv(mount, uuid, '--reclaim'), capture_output=True, timeout=120)
        self.assertEqual(result.stderr.decode().strip().splitlines()[-1], 'READER_RECLAIM_REFUSED socket_endpoint_live')
        child.send_signal(signal.SIGTERM)
        child.communicate(timeout=30)
        self.assertTrue(stat.S_ISSOCK(os.lstat(self.socket).st_mode))
        self.reclaim()

    def test_entry_and_bootstrap_refuse_unpinned_interpreters_and_changed_runtime_or_bootstrap(self):
        mount, uuid = self.attach(self.image('first'))
        write_fixture(Path(mount))
        # 直接以別的直譯器執行 bootstrap（略過 perl 入口）：bootstrap 自己也拒絕。
        other = [os.path.realpath(sys.executable), '-I', '-B', str(self.program / 'reader_bootstrap.py'),
                 *self.launcher_args(mount, uuid)]
        result = subprocess.run(other, capture_output=True, timeout=120)
        self.assertEqual((result.returncode, result.stderr.decode().strip().splitlines()[-1]),
                         (2, 'READER_LAUNCH_REFUSED runtime_not_running_python'))
        self.assertEqual(self.refused(mount, uuid, bootstrap_sha='0' * 64, chain=True),
                         'READER_LAUNCH_REFUSED program_digest_mismatch')
        self.prefix_digest = '0' * 64
        self.assertEqual(self.refused(mount, uuid, chain=True), 'READER_LAUNCH_REFUSED runtime_digest_mismatch')
        self.assertFalse(self.socket.exists())

    def test_stop_requested_right_after_prepare_is_cleaned_up_after_bind(self):
        mount, uuid = self.attach(self.image('first'))
        write_fixture(Path(mount))
        previous = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT))
        self.addCleanup(lambda: (signal.signal(signal.SIGTERM, previous[0]), signal.signal(signal.SIGINT, previous[1])))
        rl.install_signal_handlers()
        state = rl.prepare(rl.parse(self.launcher_args(mount, uuid)), program_root=self.program)
        worker = state['worker']
        rl.on_signal(signal.SIGTERM, None)  # 停止請求在 supervise 之前就已到達
        spawned = []
        with self.assertRaises(rl.Interrupted):
            rl.supervise(state, spawn=lambda *a, **k: spawned.append(1))
        self.assertEqual(spawned, [])           # bind 之後的安全點就中斷，沒有啟動服務
        self.assertIsNotNone(worker.poll())
        self.reclaim()                          # 端點保留（不依名稱刪除），以人工回收模擬安裝卡步驟

    def test_unconfirmed_endpoint_never_serves_and_stops(self):
        mount, uuid = self.attach(self.image('first'))
        expected, _ = write_fixture(Path(mount))
        previous = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT))
        self.addCleanup(lambda: (signal.signal(signal.SIGTERM, previous[0]), signal.signal(signal.SIGINT, previous[1])))
        rl.install_signal_handlers()
        state = rl.prepare(rl.parse(self.launcher_args(mount, uuid)), program_root=self.program)
        observed = {}
        original = rl.confirm_endpoint

        def refusing(endpoint, child, timeout=5.0):
            # 服務已 listen、尚未收到 GO：已授權的請求只會在 backlog 等候，拿不到任何回覆。
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            client.settimeout(1.0)
            client.connect(str(self.socket))
            client.sendall(b'{"command":"status"}\n')
            try:
                observed['reply'] = client.recv(100)
            except socket.timeout:
                observed['reply'] = 'timeout'
            client.close()
            return False
        rl.confirm_endpoint = refusing
        self.addCleanup(setattr, rl, 'confirm_endpoint', original)
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.supervise(state)
        self.assertEqual(caught.exception.code, 'endpoint_identity_unconfirmed')
        self.assertEqual(observed['reply'], 'timeout')
        self.assertTrue(any('identity never confirmed' in item for item in state['report']), state['report'])
        self.reclaim()

    def test_stop_request_during_confirmation_prevents_ready(self):
        mount, uuid = self.attach(self.image('first'))
        write_fixture(Path(mount))
        previous = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT))
        self.addCleanup(lambda: (signal.signal(signal.SIGTERM, previous[0]), signal.signal(signal.SIGINT, previous[1])))
        rl.install_signal_handlers()
        state = rl.prepare(rl.parse(self.launcher_args(mount, uuid)), program_root=self.program)
        original = rl.confirm_endpoint

        def confirming_then_stop(endpoint, child, timeout=5.0):
            result = original(endpoint, child, timeout)
            rl.on_signal(signal.SIGTERM, None)  # 確認期間收到停止請求
            return result
        rl.confirm_endpoint = confirming_then_stop
        self.addCleanup(setattr, rl, 'confirm_endpoint', original)
        with self.assertRaises(rl.Interrupted):
            rl.supervise(state)
        self.assertFalse(rl.CONTROL['ready'])
        self.assertNotIn('committed', state)  # 身分已確認，但停止請求在提交點之前：沒有送 GO
        self.reclaim()

    def test_stop_signal_before_ready_runs_the_same_cleanup(self):
        mount, uuid = self.attach(self.image('first'))
        write_fixture(Path(mount))
        previous = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT))
        self.addCleanup(lambda: (signal.signal(signal.SIGTERM, previous[0]), signal.signal(signal.SIGINT, previous[1])))
        rl.install_signal_handlers()  # main() 在 prepare 之前就安裝
        state = rl.prepare(rl.parse(self.launcher_args(mount, uuid)), program_root=self.program)
        worker = state['worker']
        children = []

        def stalled_service(command, **options):  # 拿到描述符但永遠不回報 READY
            child = subprocess.Popen([self.python, '-I', '-B', '-S', '-c', 'import time; time.sleep(60)'], **options)
            children.append(child)
            return child
        timer = threading.Timer(1.0, os.kill, (os.getpid(), signal.SIGTERM))
        timer.start()
        with self.assertRaises(rl.Interrupted):
            rl.supervise(state, spawn=stalled_service, ready_timeout=30)
        timer.cancel()
        self.assertIsNotNone(children[0].poll())   # 服務子行程已結束
        self.assertIsNotNone(worker.poll())        # worker 已回收
        self.reclaim()                             # 端點保留；人工回收後
        child = self.launch(mount, uuid)           # lock 已釋放，可以重新啟動
        child.send_signal(signal.SIGTERM)
        child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0)

    def test_service_that_dies_before_ready_is_cleaned_up_by_the_supervisor(self):
        mount, uuid = self.attach(self.image('first'))
        write_fixture(Path(mount))
        args = rl.parse(self.launcher_args(mount, uuid))
        state = rl.prepare(args, program_root=self.program)
        worker = state['worker']
        seen = {}

        def dying_service(command, **options):
            seen['socket'] = stat.S_ISSOCK(os.lstat(self.socket).st_mode)
            # bind 了但尚未 listen：連不上（服務接手前不接受連線）。
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                probe.connect(str(self.socket))
                seen['connect'] = 'connected'
            except ConnectionRefusedError:
                seen['connect'] = 'refused'
            finally:
                probe.close()
            # 模擬 sandbox-exec／直譯器在進入 reader_service.run() 前就結束（拿得到 fd 但不回報 READY）。
            return subprocess.Popen([self.python, '-I', '-B', '-S', '-c', 'import sys; sys.exit(3)'], **options)
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.supervise(state, spawn=dying_service, ready_timeout=10)
        self.assertEqual(caught.exception.code, 'service_not_ready')
        self.assertEqual(seen, {'socket': True, 'connect': 'refused'})
        self.reclaim()
        self.assertIsNotNone(worker.poll())
        # spawn 本身失敗也一樣回收。
        state = rl.prepare(args, program_root=self.program)

        def failing_spawn(command, **options):
            raise OSError(errno.ENOEXEC, 'spawn failed')
        with self.assertRaises(rb.BoundaryError) as caught:
            rl.supervise(state, spawn=failing_spawn)
        self.assertEqual(caught.exception.code, 'service_spawn_failed')
        self.reclaim()
        # 人工回收端點後可以重新啟動（lock 已釋放）。
        child = self.launch(mount, uuid)
        child.send_signal(signal.SIGTERM)
        child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0)
        self.assertTrue(self.socket.exists())


class ApprovedLayoutReader(DiskImageReader):
    """等價分盤（HA 12/3 14:0x）：程式樹是 noowners 核准卷（SSD）上「已核准 SSD 程式樹」位置的合成複本；HA 記錄與
    socket 目錄在執行所有權的合成 APFS（SSD 上的映像）裡的合成 home 下。繼承 DiskImageReader 的全部案例（真服務、
    來源卷、runtime、殘留端點、持鎖回收、入口鏈釘選），另加分盤專屬的正反例。

    替身：入口與 bootstrap 複本裡寫死的 APPROVED_PROGRAM_PARENT 改成合成位置（只改這一行；測試行程內的 boot 同樣
    改指）；home 以合成目錄代替真人 home；root 核准設定、plist、launchd 紀錄沿用 DiskImageReader 的合成 fixture。"""

    def setUp(self):
        super().setUp()
        work = noowners_work()
        if work is None:
            self.skipTest('需要 noowners 核准卷上的工作目錄')
        base = Path(tempfile.mkdtemp(prefix='o53p-', dir=work))
        self.addCleanup(clear_acl_and_remove, base)
        parent = base / 'runtime/jcv-ops'
        parent.mkdir(parents=True)
        for directory in (base, base / 'runtime', parent):
            os.chmod(directory, 0o755)
        self.approved_parent = str(parent)
        saved = boot.APPROVED_PROGRAM_PARENT
        boot.APPROVED_PROGRAM_PARENT = self.approved_parent
        self.addCleanup(setattr, boot, 'APPROVED_PROGRAM_PARENT', saved)
        self.program = parent / APPROVED_SHA
        shutil.copytree(HERE, self.program, symlinks=True, ignore=shutil.ignore_patterns('__pycache__', '.tmp'))
        for name in ('reader_entry.pl', 'reader_bootstrap.py'):
            path = self.program / name
            text = path.read_text()
            original = "'/Volumes/JCV-Projects/runtime/jcv-ops'"
            self.assertEqual(text.count(original), 1, name)
            path.write_text(text.replace(original, repr(self.approved_parent)))
        self.assertTrue(boot.approved_program_tree(str(self.program)))
        self.digest = rl.program_digest(str(self.program), TRUSTED)
        self.assertEqual(self.digest, independent_digest(self.program))
        self.approved_dir = self.base / 'a'
        self.home = self.approved_dir / 'home' / pwd.getpwuid(ME).pw_name
        self.socket_dir = self.home.joinpath(*rl.HA_STATE_PARTS, 'socket')
        self.socket = self.socket_dir / 'reader.sock'
        self.assertLessEqual(len(os.fsencode(str(self.socket))), rl.SUN_PATH_MAX)
        sys.stderr.write(f'\n[layout receipt] program={self.program}: {fs_receipt(self.program)}; '
                         f'approved={boot.approved_program_tree(str(self.program))}; programDigest={self.digest}; '
                         f'state base={self.base}: {fs_receipt(self.base)}\n')

    def state_root(self):
        return self.home.joinpath(*rl.HA_STATE_PARTS)

    def sandboxed_chain(self, argv):
        """在拒絕 exec /usr/bin/arch 的 sandbox 下跑正式入口鏈：perl 入口全部通過就只剩 exec 失敗（exec_failed）；
        若 perl 入口自己拒絕，就是它的拒絕碼（證明拒絕發生在任何 Python 載入前）。"""
        profile = '(version 1)\n(allow default)\n(deny process-exec (literal "/usr/bin/arch"))\n'
        result = subprocess.run([SANDBOX, '-p', profile, *argv], capture_output=True, timeout=180)
        self.assertEqual(result.returncode, 2, result.stderr)
        return result.stderr.decode().strip().splitlines()[-1]

    def test_the_approved_layout_full_chain_and_early_perl_digest(self):
        mount, uuid = self.attach(self.image('first'))
        write_fixture(Path(mount))
        before = fingerprint(mount)
        chain = self.argv(mount, uuid, chain=True)
        # perl → bootstrap → launcher：程式樹各關都通過，到 launcher 讀寫死的 root 核准設定才拒絕（正式位置沒有）
        self.assertEqual(self.refused(mount, uuid, chain=True), 'READER_LAUNCH_REFUSED approved_config_untrusted')
        self.assertEqual(self.sandboxed_chain(chain), 'READER_LAUNCH_REFUSED exec_failed')
        launcher_args = self.launcher_args(mount, uuid)
        direct = [self.python, '-I', '-B', '-S', str(self.program / 'reader_bootstrap.py'), *launcher_args]
        result = subprocess.run(direct, capture_output=True, timeout=180, env={})
        self.assertEqual(result.stderr.decode().strip().splitlines()[-1], 'READER_LAUNCH_REFUSED approved_config_untrusted')
        cases = [('reader_service.py', lambda p: p.write_bytes(p.read_bytes() + b'\n'), 'program_digest_mismatch'),
                 ('upstream/node_modules/fast-uri/package.json', lambda p: p.write_bytes(p.read_bytes() + b' '),
                  'program_digest_mismatch'),
                 ('extra.txt', lambda p: p.write_text('x'), 'program_digest_mismatch'),
                 ('link.py', lambda p: os.symlink('reader_service.py', p), 'program_tree_invalid')]
        for relative, mutate, code in cases:
            path = self.program / relative
            saved = path.read_bytes() if path.exists() else None
            mutate(path)
            try:
                self.assertEqual(self.sandboxed_chain(chain), f'READER_LAUNCH_REFUSED {code}', relative)  # perl 先擋
                result = subprocess.run(direct, capture_output=True, timeout=180, env={})
                self.assertEqual(result.stderr.decode().strip().splitlines()[-1], f'READER_LAUNCH_REFUSED {code}', relative)
                self.assertEqual(self.refused(mount, uuid), f'READER_LAUNCH_REFUSED {code}', relative)  # launcher 也擋
            finally:
                path.unlink()
                if saved is not None:
                    path.write_bytes(saved)
        # bootstrap 被換（釘選不符）：perl 在 bootstrap 檔就拒絕
        self.assertEqual(self.sandboxed_chain(self.argv(mount, uuid, chain=True, bootstrap_sha='0' * 64)),
                         'READER_LAUNCH_REFUSED program_digest_mismatch')
        # 釘選本身不符（plist 的 --program-digest 與樹不同）：三關都拒絕
        self.assertEqual(self.sandboxed_chain(self.argv(mount, uuid, chain=True, digest='1' * 64)),
                         'READER_LAUNCH_REFUSED program_digest_mismatch')
        self.assertEqual(self.refused(mount, uuid, digest='1' * 64), 'READER_LAUNCH_REFUSED program_digest_mismatch')
        # 程式樹搬離核准位置（同卷、名稱不是核准 SHA）：照一般規則，入口在 noowners 上拒絕
        moved = self.program.with_name('not-approved')
        os.rename(self.program, moved)
        self.addCleanup(lambda: moved.exists() and os.rename(moved, self.program))
        argv = [*CLEAN, PERL, str(moved / 'reader_entry.pl'), 'service', *launcher_args,
                '--bootstrap-sha256', sha_file(moved / 'reader_bootstrap.py')]
        result = subprocess.run(argv, capture_output=True, timeout=180)
        self.assertEqual(result.stderr.decode().strip().splitlines()[-1], 'READER_LAUNCH_REFUSED ownership_not_enforced')
        os.rename(moved, self.program)
        self.assertFalse(self.socket_dir.exists())
        self.assertEqual(fingerprint(mount), before)

    def test_ha_record_location_and_plist_changes_refuse_before_bind_and_before_the_reclaim_lock(self):
        mount, uuid = self.attach(self.image('first'))
        write_fixture(Path(mount))
        before = fingerprint(mount)
        argv = self.argv(mount, uuid)
        reclaim = self.argv(mount, uuid, '--reclaim')
        record = Path(self.approved['ha'])
        self.assertEqual(record, self.state_root() / rl.HA_RECORD_NAME)
        good = record.read_bytes()
        sys.stderr.write(f'\n[ha record] {record}: mode={oct(stat.S_IMODE(os.lstat(record).st_mode))} '
                         f'state={oct(stat.S_IMODE(os.lstat(self.state_root()).st_mode))} {fs_receipt(self.state_root())}\n')

        def refused(command, expected):
            result = subprocess.run(command, capture_output=True, timeout=180)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(result.stderr.decode().strip().splitlines()[-1], expected)
            self.assertFalse(self.socket_dir.exists())  # 沒有建立 socket 目錄、沒有取鎖、沒有 bind
            self.assertEqual(fingerprint(mount), before)
        # 只有舊位置（合成的 /Library 對應位置）有記錄：拒絕，不 fallback
        legacy = self.approved_dir / 'config' / 'ops53-reader-ha-acceptance.json'
        write_ha_record(legacy, good)
        record.unlink()
        refused(argv, 'READER_LAUNCH_REFUSED ha_acceptance_missing')
        refused(reclaim, 'READER_RECLAIM_REFUSED ha_acceptance_missing')
        # 狀態根不是 0700、記錄不是 0600、記錄是 symlink：拒絕
        write_ha_record(record, good)
        os.chmod(self.state_root(), 0o750)
        refused(argv, 'READER_LAUNCH_REFUSED ha_acceptance_missing')
        refused(reclaim, 'READER_RECLAIM_REFUSED ha_acceptance_missing')
        os.chmod(self.state_root(), 0o700)
        os.chmod(record, 0o640)
        refused(argv, 'READER_LAUNCH_REFUSED ha_acceptance_missing')
        record.unlink()
        os.symlink(legacy, record)
        refused(argv, 'READER_LAUNCH_REFUSED ha_acceptance_missing')
        record.unlink()
        # plist 改動（root 核准設定也跟著更新）但 HA 記錄是舊的：拒絕，必須重新人工驗收
        write_ha_record(record, good)
        config = Path(self.approved['config'])
        saved_config = config.read_bytes()
        plist_path = Path(self.approved['agents']) / f"{self.approved['label']}.plist"
        saved_plist = plist_path.read_bytes()
        changed = plistlib.loads(saved_plist)
        changed['ThrottleInterval'] = 30
        plist_path.write_bytes(plistlib.dumps(changed))
        data = json.loads(saved_config)
        data['launchAgent']['plistSha256'] = sha_file(plist_path)
        config.write_bytes(json.dumps(data, sort_keys=True).encode())
        refused(argv, 'READER_LAUNCH_REFUSED ha_acceptance_mismatch')
        refused(reclaim, 'READER_RECLAIM_REFUSED ha_acceptance_mismatch')
        plist_path.write_bytes(saved_plist)
        config.write_bytes(saved_config)
        # 相符：真服務在分盤下就緒、服務、停止；持鎖回收殘留端點
        check = subprocess.run(self.argv(mount, uuid, '--check-only'), capture_output=True, timeout=180)
        self.assertEqual(check.returncode, 0, check.stderr)
        receipt = json.loads(check.stdout)
        self.assertEqual(receipt['programDigest'], self.digest)
        sys.stderr.write(f'\n[approved layout check-only receipt] {json.dumps(receipt, sort_keys=True)}\n')
        child = self.launch(mount, uuid)
        info, directory = os.lstat(self.socket), os.lstat(self.socket_dir)
        self.assertEqual((stat.S_IMODE(info.st_mode), stat.S_IMODE(directory.st_mode), directory.st_uid), (0o660, 0o700, ME))
        self.assertNotEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
        # 執行中把 HA 記錄移走：新的回收呼叫在取鎖前就拒絕，端點不動
        record.unlink()
        result = subprocess.run(reclaim, capture_output=True, timeout=180)
        self.assertEqual(result.stderr.decode().strip().splitlines()[-1], 'READER_RECLAIM_REFUSED ha_acceptance_missing')
        write_ha_record(record, good)
        child.send_signal(signal.SIGTERM)
        child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0)
        self.assertTrue(stat.S_ISSOCK(os.lstat(self.socket).st_mode))
        result = subprocess.run(reclaim, capture_output=True, timeout=180)
        self.assertEqual((result.returncode, result.stderr.decode().strip().splitlines()[-1]),
                         (0, 'MONITOR_READER_RECLAIM stale_removed'))
        self.assertEqual(record.read_bytes(), good)  # 程式沒有改寫記錄
        self.assertEqual(fingerprint(mount), before)


# ---- OPS-53／JO-4：真 home 形狀（macOS 家目錄預設 `group:everyone deny delete`，HA 12/5 07:12）-------------------
# 只在 TMPDIR（執行所有權的合成 APFS，SSD 上的映像）下的自建暫存樹改 ACL；不碰真人 home、正式路徑或 /Library。

DEFAULT_HOME_ACE = 'everyone deny delete'  # 真 home 的預設項（`ls -led ~` 顯示 `0: group:everyone deny delete`）
ALLOW_ACE = 'everyone allow add_file'
ALLOW_ONLY_HARMLESS = 'user:root allow list'


def set_acl(path, *entries):
    """把 path 的延伸 ACL 換成恰好 entries（依序；以 `+a# <位置>` 指定順序，macOS 預設會把 deny 排到 allow 前）。"""
    subprocess.run(['/bin/chmod', '-N', str(path)], check=True)
    for index, entry in enumerate(entries):
        subprocess.run(['/bin/chmod', '+a#', str(index), entry, str(path)], check=True)


def acl_listing(path):
    return subprocess.run(['/bin/ls', '-led', str(path)], capture_output=True, text=True, check=True).stdout.strip()


def home_acl_receipt(label, paths):
    sys.stderr.write(f'\n[home acl {label}]\n' + '\n'.join(acl_listing(p) for p in paths) + '\n')


@unittest.skipUnless(sys.platform == 'darwin', 'macOS 延伸 ACL（chmod +a）')
class StateAncestorAcl(Codes, unittest.TestCase):
    """真 home 形狀：<base>/U（代 /Users）/<帳號>（0755、預設 deny delete）/.local/state/jcv-ops-reader（0700）。
    S 的嚴格祖先只含 deny 項：HA 記錄與 socket 目錄放行；任何 allow、混合、未知、S 本身與以下有 ACL：照舊拒絕。"""

    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53a-')))
        self.addCleanup(clear_acl_and_remove, self.base)
        os.chmod(self.base, 0o755)
        if not enforced(str(self.base))[1]:
            self.skipTest('暫存目錄所在檔案系統不執行所有權（請把 TMPDIR 指到 -owners on 的合成 APFS）')
        self.users = self.base / 'U'
        self.home = make_synthetic_home(self.users)
        self.state = self.home.joinpath(*rl.HA_STATE_PARTS)
        self.socket_dir = self.state / 'socket'
        self.record = Path(rl.ha_record_path(str(self.home)))
        self.data = json.dumps({'synthetic': True}).encode()
        write_ha_record(self.record, self.data)
        saved = {name: getattr(rl, name) for name in ('HA_ABOVE_HOME_OWNERS', 'approved_home')}
        self.addCleanup(lambda: [setattr(rl, name, value) for name, value in saved.items()])
        rl.HA_ABOVE_HOME_OWNERS = frozenset({0, ME})  # 暫存區的 home 以上各層由本身分擁有（正式是 root）
        rl.approved_home = lambda uid: str(self.home) if uid == ME else ORIGINAL_APPROVED_HOME(uid)
        self.ancestors = [self.users, self.home, self.home / '.local', self.home / '.local/state']
        self.endpoints = []
        self.addCleanup(lambda: [rl.close_registered({'endpoint': e}) for e in self.endpoints])
        sys.stderr.write(f'\n[home acl fs] {self.base}: {fs_receipt(self.base)}\n')

    def read(self):
        return rl.read_ha_record(str(self.home), ME)

    def open_endpoint(self, directory=None):
        endpoint = rl.ReaderEndpoint(str(directory or self.socket_dir), os.getegid(), [ME])
        self.endpoints.append(endpoint)
        return endpoint.open_directory()

    def fd_kind(self, path):
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            return rl.ancestor_acl_kind(descriptor)
        finally:
            os.close(descriptor)

    def test_classification_reads_every_entry_and_accepts_only_all_deny(self):
        probe = self.base / 'probe'
        probe.mkdir()
        cases = [((), 'none'), ((DEFAULT_HOME_ACE,), 'deny-only'),
                 (('group:staff deny add_file,file_inherit,directory_inherit', DEFAULT_HOME_ACE), 'deny-only'),
                 ((ALLOW_ONLY_HARMLESS,), 'refuse'), ((ALLOW_ACE,), 'refuse'),
                 ((DEFAULT_HOME_ACE, ALLOW_ONLY_HARMLESS), 'refuse'), ((ALLOW_ONLY_HARMLESS, DEFAULT_HOME_ACE), 'refuse'),
                 ((DEFAULT_HOME_ACE, 'group:staff deny write', ALLOW_ACE), 'refuse')]
        for entries, expected in cases:
            set_acl(probe, *entries)
            self.assertEqual(self.fd_kind(probe), expected, (entries, acl_listing(probe)))
        set_acl(probe, 'everyone deny delete,file_inherit,directory_inherit')
        (probe / 'child').mkdir()  # 繼承來的 deny（`inherited deny`）
        self.assertEqual(self.fd_kind(probe / 'child'), 'deny-only', acl_listing(probe / 'child'))
        leaf = self.base / 'leaf'
        leaf.write_bytes(b'')
        set_acl(leaf, DEFAULT_HOME_ACE)
        self.assertEqual(self.fd_kind(leaf), 'deny-only')
        set_acl(leaf, 'everyone allow write')
        self.assertEqual(self.fd_kind(leaf), 'refuse')

    def test_text_form_must_match_the_entry_walk_exactly(self):
        good = b'!#acl 1\ngroup:ABCDEFAB-CDEF-ABCD-EFAB-CDEF0000000C:everyone:12:deny:delete\n'
        self.assertTrue(rl.acl_text_deny_only(good, 1))
        two = good + b'group:ABCDEFAB-CDEF-ABCD-EFAB-CDEF00000014:staff:20:deny,file_inherit:write\n'
        self.assertTrue(rl.acl_text_deny_only(two, 2))
        for raw, count in [(good, 2), (good, 0), (b'!#acl 1\n', 0), (b'', 0), (good.replace(b'!#acl 1', b'!#acl 2'), 1),
                           (good.replace(b':deny:', b':allow:'), 1), (good.replace(b'everyone', b'every:one'), 1),
                           (good.replace(b':deny:', b':denyx:'), 1), (good + b'garbage\n', 1), (b'\xff\xfe', 1),
                           (two.replace(b'deny,file', b'allow,file'), 2)]:
            self.assertFalse(rl.acl_text_deny_only(raw, count), (raw, count))

    def test_read_failures_unknown_tags_and_empty_acls_fail_closed(self):
        probe = self.base / 'probe'
        probe.mkdir()
        set_acl(probe, DEFAULT_HOME_ACE)
        real_cdll = rl.ctypes.CDLL

        class Libc:
            def __init__(self, overrides):
                self._real, self._overrides = real_cdll(None, use_errno=True), overrides

            def __getattr__(self, name):
                return self._overrides.get(name) or getattr(self._real, name)

        def failing(code):
            def function(*_args):
                ctypes.set_errno(code)
                return None
            return function

        def entry_error(acl, which, entry):
            ctypes.set_errno(errno.EIO)
            return -1

        def unknown_tag(entry, tag):
            tag._obj.value = 0  # ACL_UNDEFINED_TAG
            return 0

        def empty(acl, which, entry):
            ctypes.set_errno(errno.EINVAL)
            return -1
        cases = {'acl_get_fd_np EACCES': {'acl_get_fd_np': failing(errno.EACCES)},
                 'acl_get_fd_np no errno': {'acl_get_fd_np': failing(0)},
                 'acl_get_entry EIO': {'acl_get_entry': entry_error},
                 'unknown tag': {'acl_get_tag_type': unknown_tag},
                 'tag read error': {'acl_get_tag_type': lambda entry, tag: -1},
                 'zero entries': {'acl_get_entry': empty},
                 'acl_to_text NULL': {'acl_to_text': failing(errno.ENOMEM)}}
        self.addCleanup(setattr, rl.ctypes, 'CDLL', real_cdll)
        for name, overrides in cases.items():
            rl.ctypes.CDLL = lambda *_a, overrides=overrides, **_k: Libc(overrides)
            self.assertEqual(self.fd_kind(probe), 'refuse', name)
        rl.ctypes.CDLL = real_cdll
        self.assertEqual(self.fd_kind(probe), 'deny-only')

    def test_home_shape_before_after_and_no_acl_control_for_the_ha_record(self):
        home_acl_receipt('no-acl control', [self.users, self.home, self.state])
        self.assertEqual(self.read(), self.data)  # 對照：沒有 ACL
        set_acl(self.home, DEFAULT_HOME_ACE)  # 真 home 的預設
        home_acl_receipt('default deny on home', [self.home])
        descriptor = os.open(self.home, rb.DIRECTORY_FLAGS)
        try:  # 共用 helper 不放寬：同一層在一般規則下仍被拒
            self.assertTrue(rb.has_acl(descriptor))
            with self.assertRaises(boot.Refused):
                boot.trusted(descriptor, frozenset({ME}), 'home_untrusted')
            self.assertCode('socket_parent_untrusted', rb.trusted_ancestor, descriptor)
        finally:
            os.close(descriptor)
        self.assertEqual(self.read(), self.data)  # 修正後：放行
        for target in self.ancestors:  # 每個嚴格祖先都只含 deny 項（含 /Users 替身）
            set_acl(target, DEFAULT_HOME_ACE, 'group:staff deny delete_child')
        self.assertEqual(self.read(), self.data)

    def test_any_allow_mixed_order_or_unreadable_ancestor_still_refuses_the_ha_record(self):
        set_acl(self.home, DEFAULT_HOME_ACE)
        for target in self.ancestors:
            for entries in [(ALLOW_ONLY_HARMLESS,), (DEFAULT_HOME_ACE, ALLOW_ACE), (ALLOW_ACE, DEFAULT_HOME_ACE)]:
                set_acl(target, *entries)
                self.assertCode('ha_acceptance_missing', self.read)
            set_acl(target, *((DEFAULT_HOME_ACE,) if target == self.home else ()))
        self.assertEqual(self.read(), self.data)
        os.chmod(self.home / '.local', 0o000)  # 無權開下一層
        self.addCleanup(os.chmod, self.home / '.local', 0o755)
        self.assertCode('ha_acceptance_missing', self.read)
        os.chmod(self.home / '.local', 0o755)
        real = boot.ancestor_acl_kind
        self.addCleanup(setattr, boot, 'ancestor_acl_kind', real)
        boot.ancestor_acl_kind = lambda descriptor: 'refuse'  # 讀不出／認不得（共用核心；真 libc 失敗另見上一案）
        self.assertCode('ha_acceptance_missing', self.read)

    def test_state_root_record_and_other_constraints_are_not_relaxed(self):
        set_acl(self.home, DEFAULT_HOME_ACE)
        for target in (self.state, self.record):
            set_acl(target, DEFAULT_HOME_ACE)
            self.assertCode('ha_acceptance_missing', self.read)
            set_acl(target)
        self.assertEqual(self.read(), self.data)
        for target, mode, restore in [(self.home, 0o775, 0o755), (self.home, 0o757, 0o755), (self.users, 0o777, 0o755),
                                      (self.state, 0o750, 0o700), (self.record, 0o640, 0o600)]:
            os.chmod(target, mode)
            self.assertCode('ha_acceptance_missing', self.read)
            os.chmod(target, restore)
        rl.HA_ABOVE_HOME_OWNERS = frozenset({0})  # 正式值：/Users 替身不是 root 擁有 → 拒絕
        self.assertCode('ha_acceptance_missing', self.read)
        rl.HA_ABOVE_HOME_OWNERS = frozenset({0, ME})
        self.assertCode('ha_acceptance_missing', rl.read_ha_record, str(self.home), ME + 1)
        real_local = self.home / 'real-local'
        os.rename(self.home / '.local', real_local)
        os.symlink('real-local', self.home / '.local')
        self.assertCode('ha_acceptance_missing', self.read)
        os.unlink(self.home / '.local')
        os.rename(real_local, self.home / '.local')
        self.assertEqual(self.read(), self.data)

    def test_socket_directory_under_the_home_shape(self):
        set_acl(self.home, DEFAULT_HOME_ACE)
        identity = self.open_endpoint()  # 修正後：S/socket 建立並通過
        self.assertEqual((identity['uid'], identity['mode']), (ME, rb.mode_text(stat.S_IFDIR | 0o700)))
        self.endpoints[-1].acquire()
        rl.close_registered({'endpoint': self.endpoints.pop()})
        for target in self.ancestors:
            for entries in [(ALLOW_ONLY_HARMLESS,), (DEFAULT_HOME_ACE, ALLOW_ACE), (ALLOW_ACE, DEFAULT_HOME_ACE)]:
                set_acl(target, *entries)
                self.assertCode('socket_parent_untrusted', self.open_endpoint)
            set_acl(target, *((DEFAULT_HOME_ACE,) if target == self.home else ()))
        set_acl(self.state, DEFAULT_HOME_ACE)  # S 本身仍不得有任何 ACL
        self.assertCode('socket_parent_untrusted', self.open_endpoint)
        set_acl(self.state)
        set_acl(self.socket_dir, DEFAULT_HOME_ACE)  # socket 目錄本身仍不得有任何 ACL
        self.assertCode('socket_dir_identity', self.open_endpoint)
        set_acl(self.socket_dir)
        os.chmod(self.home, 0o775)  # 其他條件照舊
        self.assertCode('socket_parent_untrusted', self.open_endpoint)
        os.chmod(self.home, 0o755)
        self.assertEqual(self.open_endpoint()['uid'], ME)

    def test_the_exception_does_not_extend_to_other_socket_roots_or_accounts(self):
        set_acl(self.home, DEFAULT_HOME_ACE)
        elsewhere = self.home / '.local/state/other'
        elsewhere.mkdir(mode=0o700)
        self.assertCode('socket_parent_untrusted', self.open_endpoint, elsewhere / 'socket')  # 上層不是 S
        self.assertCode('socket_parent_untrusted', self.open_endpoint, self.home / 'socket')
        other_root = self.base / 'O'
        other_root.mkdir(mode=0o755)
        (other_root / 'p').mkdir(mode=0o700)
        set_acl(other_root, DEFAULT_HOME_ACE)
        self.assertCode('socket_parent_untrusted', self.open_endpoint, other_root / 'p' / 'socket')
        rl.approved_home = lambda uid: (_ for _ in ()).throw(rb.BoundaryError('ha_acceptance_missing'))
        self.assertIsNone(rl.approved_state_root())  # 執行身分不是核准帳號／查不到：不開例外
        self.assertCode('socket_parent_untrusted', self.open_endpoint)
        rl.approved_home = lambda uid: str(self.home) if uid == ME else ORIGINAL_APPROVED_HOME(uid)
        self.assertEqual(rl.approved_state_root(), str(self.state))
        self.assertIs(rl.socket_parent_check(str(elsewhere)), rb.trusted_ancestor)

    def test_shared_trust_helpers_program_runtime_and_perl_stay_strict(self):
        set_acl(self.home, DEFAULT_HOME_ACE)
        tree = self.home / 'tree'
        tree.mkdir(mode=0o755)
        (tree / 'a.py').write_text('x = 1\n')
        os.chmod(tree / 'a.py', 0o644)
        self.assertCode('program_untrusted', rl.program_digest, str(tree), TRUSTED)
        # HA 12/5 08:3x：runtime 前綴的嚴格祖先改用共用 deny-only 規則；前綴本身照舊（完整案例見 RuntimeAncestorAcl）
        self.assertEqual(rl.runtime_digest(str(tree), TRUSTED), rl.runtime_digest(str(tree), TRUSTED))
        set_acl(tree, DEFAULT_HOME_ACE)
        self.assertCode('runtime_untrusted', rl.runtime_digest, str(tree), TRUSTED)
        set_acl(tree)
        with self.assertRaises(boot.Refused):
            boot.open_trusted_directory(str(tree), frozenset(TRUSTED), 'home_untrusted')
        chain = rb.walk_directories(str(tree), 'missing', 'missing', keep_all=True)
        try:
            self.assertCode('source_untrusted', rb.require_trusted_chain, chain, frozenset(TRUSTED),
                            ['source_untrusted'] * len(chain))
        finally:
            for descriptor in chain:
                os.close(descriptor)
        if os.path.exists(PERL):
            digest = [*CLEAN, PERL, str(HERE / 'reader_entry.pl'), 'digest', '--trusted-uid', '0', '--trusted-uid', str(ME),
                      '--path', str(tree)]
            result = subprocess.run(digest, capture_output=True, timeout=60)  # 前綴的祖先只含 deny：perl 與 bootstrap 同判
            self.assertEqual(result.returncode, 0, result.stderr)
            set_acl(tree, DEFAULT_HOME_ACE)
            result = subprocess.run(digest, capture_output=True, timeout=60)
            self.assertEqual((result.returncode, result.stderr.decode().strip()), (2, 'READER_LAUNCH_REFUSED runtime_untrusted'))
            set_acl(tree)
        descriptor = os.open(self.home, rb.DIRECTORY_FLAGS)
        try:  # 共用 trusted() 預設仍拒任何 ACL；deny-only 只在明列用途以 deny_only_acl=True 開
            with self.assertRaises(boot.Refused):
                boot.trusted(descriptor, frozenset(TRUSTED), 'x', last=False)
            boot.trusted(descriptor, frozenset(TRUSTED), 'x', last=False, deny_only_acl=True)
        finally:
            os.close(descriptor)


@unittest.skipUnless(sys.platform == 'darwin', 'macOS 延伸 ACL（chmod +a）')
class HomeAclReclaim(Codes, unittest.TestCase):
    """持鎖回收在真 home 形狀下：預設 deny 只在 S 的祖先時回收成功；allow／S 以下有 ACL 時在正確停點拒絕、端點不動。"""

    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53b-')))
        self.addCleanup(clear_acl_and_remove, self.base)
        os.chmod(self.base, 0o755)
        if not enforced(str(self.base))[1]:
            self.skipTest('暫存目錄所在檔案系統不執行所有權（請把 TMPDIR 指到 -owners on 的合成 APFS）')
        self.program = self.base / 'prog'
        self.program.mkdir()
        shutil.copy2(HERE / 'reader_launch.py', self.program / 'reader_launch.py')
        os.chmod(self.program / 'reader_launch.py', 0o644)
        self.digest = rl.program_digest(str(self.program), TRUSTED)
        self.home = Path(os.path.realpath(make_synthetic_home(self.base / 'a/home')))
        self.state = self.home.joinpath(*rl.HA_STATE_PARTS)
        self.socket_dir = self.state / 'socket'
        self.invocation = ['--socket-dir', str(self.socket_dir), '--program-digest', self.digest]
        location = make_approved(self.base / 'a', self.socket_dir, self.program, self.digest, self.invocation)
        self.assertEqual(location['home'], str(self.home))
        use_approved(self, location)
        self.args = arguments(socket_dir=str(self.socket_dir), program_digest=self.digest,
                              invocation=self.invocation + ['--reclaim'])
        self.records = record_pipe(self)
        self.logged = []
        original_log = rl.log
        self.addCleanup(setattr, rl, 'log', original_log)
        rl.log = lambda message, deadline=None: self.logged.append(message) or True
        self.sock = self.socket_dir / 'reader.sock'

    def stale(self):
        endpoint = rl.ReaderEndpoint(str(self.socket_dir), os.getegid(), [ME])
        endpoint.open_directory()
        endpoint.acquire()
        rl.bind_endpoint(endpoint)
        rl.close_registered({'endpoint': endpoint})  # 端點名稱留下（模擬異常結束）
        self.assertTrue(stat.S_ISSOCK(os.lstat(self.sock).st_mode))

    def reclaim(self):
        code = rl.reclaim(self.args, self.program)
        return code, self.logged[-1]

    def test_no_acl_control_and_default_home_deny_both_reclaim(self):
        self.stale()
        self.assertEqual(self.reclaim(), (0, 'MONITOR_READER_RECLAIM stale_removed'))  # 對照
        self.stale()
        set_acl(self.home, DEFAULT_HOME_ACE)
        home_acl_receipt('reclaim', [self.home, self.state, self.socket_dir])
        self.assertEqual(self.reclaim(), (0, 'MONITOR_READER_RECLAIM stale_removed'))
        self.assertFalse(self.sock.exists())

    def test_allow_or_acl_at_or_below_the_state_root_stops_before_touching_the_endpoint(self):
        self.stale()
        set_acl(self.home, DEFAULT_HOME_ACE)
        cases = [(self.home, (DEFAULT_HOME_ACE, ALLOW_ACE), 'ha_acceptance_missing'),
                 (self.home / '.local', (ALLOW_ONLY_HARMLESS,), 'ha_acceptance_missing'),
                 (self.state, (DEFAULT_HOME_ACE,), 'ha_acceptance_missing'),
                 (Path(rl.ha_record_path(str(self.home))), (DEFAULT_HOME_ACE,), 'ha_acceptance_missing'),
                 (self.socket_dir, (DEFAULT_HOME_ACE,), 'socket_dir_identity')]  # HA 記錄過關後由端點閘擋
        for target, entries, code in cases:
            saved = (DEFAULT_HOME_ACE,) if target == self.home else ()
            set_acl(target, *entries)
            self.assertEqual(self.reclaim(), (2, f'READER_RECLAIM_REFUSED {code}'), target)
            self.assertTrue(stat.S_ISSOCK(os.lstat(self.sock).st_mode), target)  # 端點不動
            set_acl(target, *saved)
        self.assertEqual(self.reclaim(), (0, 'MONITOR_READER_RECLAIM stale_removed'))


class HomeAclLayoutReader(ApprovedLayoutReader):
    """分盤＋真 home 形狀：繼承 ApprovedLayoutReader（因而含 DiskImageReader）全部案例，但合成 home 先帶 macOS 預設的
    `everyone deny delete`。真服務、--check-only、入口鏈、持鎖回收都應照舊；另加 allow／S 以下 ACL 的停點反例。"""

    def setUp(self):
        super().setUp()
        self.addCleanup(clear_acl_and_remove, self.base)  # 先拿掉 ACL，之後的 rmtree 才刪得掉
        make_synthetic_home(self.approved_dir / 'home')
        set_acl(self.home, DEFAULT_HOME_ACE)
        home_acl_receipt('layout', [self.home, self.state_root()])

    def test_home_shape_service_stop_points(self):
        mount, uuid = self.attach(self.image('first'))
        write_fixture(Path(mount))
        before = fingerprint(mount)
        check = subprocess.run(self.argv(mount, uuid, '--check-only'), capture_output=True, timeout=180)
        self.assertEqual(check.returncode, 0, check.stderr)  # 預設 deny：放行
        self.assertTrue(self.socket_dir.is_dir())
        shutil.rmtree(self.socket_dir)
        set_acl(self.home, DEFAULT_HOME_ACE, ALLOW_ACE)  # 混入 allow：服務在 HA 記錄就停（不建 socket 目錄）
        self.assertEqual(self.refused(mount, uuid), 'READER_LAUNCH_REFUSED ha_acceptance_missing')
        self.assertFalse(self.socket_dir.exists())
        check = subprocess.run(self.argv(mount, uuid, '--check-only'), capture_output=True, timeout=180)
        self.assertEqual(check.stderr.decode().strip().splitlines()[-1], 'READER_LAUNCH_REFUSED socket_parent_untrusted')
        self.assertFalse(self.socket_dir.exists())
        set_acl(self.home, DEFAULT_HOME_ACE)
        set_acl(self.state_root(), DEFAULT_HOME_ACE)  # S 本身有 ACL
        self.assertEqual(self.refused(mount, uuid), 'READER_LAUNCH_REFUSED ha_acceptance_missing')
        check = subprocess.run(self.argv(mount, uuid, '--check-only'), capture_output=True, timeout=180)
        self.assertEqual(check.stderr.decode().strip().splitlines()[-1], 'READER_LAUNCH_REFUSED socket_parent_untrusted')
        set_acl(self.state_root())
        self.socket_dir.mkdir(mode=0o700)
        set_acl(self.socket_dir, DEFAULT_HOME_ACE)  # socket 目錄有 ACL：HA 記錄過關，端點閘擋
        self.assertEqual(self.refused(mount, uuid), 'READER_LAUNCH_REFUSED socket_dir_identity')
        set_acl(self.socket_dir)
        child = self.launch(mount, uuid)
        self.assertNotEqual(self.ask('status'), 'MONITOR_READER_UNAVAILABLE')
        child.send_signal(signal.SIGTERM)
        child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0)
        self.assertEqual(fingerprint(mount), before)


# ---- OPS-53／JO-4 續作（HA 12/5 08:05）：lock 與端點本身的延伸 ACL ------------------------------------------------

def object_receipt(label, path):
    info = os.lstat(path)
    sys.stderr.write(f'\n[object {label}] {path.name}: dev={info.st_dev} ino={info.st_ino} ctime_ns={info.st_ctime_ns} '
                     f'type={stat.S_IFMT(info.st_mode):o} | {acl_listing(path)}\n')
    return (info.st_dev, info.st_ino)


@unittest.skipUnless(sys.platform == 'darwin', 'macOS 延伸 ACL（chmod +a）')
class EndpointObjectAcl(HomeAclReclaim):
    """reader.sock.lock 與 reader.sock 本身：任何延伸 ACL（含純 deny）都拒絕；正常服務的取鎖、bind 取樣、GO 前放行條件、
    服務接手的身分檢查，以及持鎖回收的取鎖與移除前，都以實際使用的那個物件核（lock 用持有的描述符；socket 以路徑讀、
    讀前讀後同一 inode、ctime 不變）。真 home 形狀（home 帶預設 deny）。"""

    def setUp(self):
        super().setUp()
        set_acl(self.home, DEFAULT_HOME_ACE)
        self.lock = self.socket_dir / 'reader.sock.lock'
        self.endpoints = []
        self.addCleanup(lambda: [rl.close_registered({'endpoint': e}) for e in self.endpoints])

    def endpoint(self):
        endpoint = rl.ReaderEndpoint(str(self.socket_dir), os.getegid(), [ME])
        self.endpoints.append(endpoint)
        endpoint.open_directory()
        return endpoint

    def premise_state(self, endpoint):
        args = SimpleNamespace(socket_dir=str(self.socket_dir), program_digest=self.digest, invocation=self.invocation)
        check = (args, str(self.program))
        return {'acceptance': rl.verify_acceptance(*check), 'acceptanceCheck': check, 'endpoint': endpoint}

    def test_lock_with_any_acl_is_refused_when_acquired_and_the_lock_is_released(self):
        self.endpoint().acquire()  # 無 ACL 對照
        rl.close_registered({'endpoint': self.endpoints.pop()})
        for entries in [(DEFAULT_HOME_ACE,), (ALLOW_ONLY_HARMLESS,), (DEFAULT_HOME_ACE, ALLOW_ACE)]:
            set_acl(self.lock, *entries)
            before = object_receipt('lock refused', self.lock)
            endpoint = self.endpoint()
            self.assertCode('socket_lock_acl', endpoint.acquire)
            self.assertIsNone(endpoint._lock_fd)
            probe = os.open(self.lock, os.O_RDONLY)
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)  # 鎖已放掉
            finally:
                os.close(probe)
            self.assertEqual(before, object_receipt('lock after', self.lock))
        set_acl(self.lock)
        self.endpoint().acquire()

    def test_go_premise_refuses_a_lock_or_endpoint_that_gains_an_acl(self):
        endpoint = self.endpoint()
        endpoint.acquire()
        state = self.premise_state(endpoint)
        rl.verify_endpoint_premise(state, endpoint_expected=False)
        set_acl(self.lock, DEFAULT_HOME_ACE)
        self.assertCode('endpoint_premise_lock', rl.verify_endpoint_premise, state, False)
        set_acl(self.lock)
        rl.bind_endpoint(endpoint)
        rl.verify_endpoint_premise(state, endpoint_expected=True)  # 無 ACL 對照
        self.assertEqual(endpoint.socket_identity()['exists'], True)
        sock = self.socket_dir / 'reader.sock'
        set_acl(sock, DEFAULT_HOME_ACE)
        object_receipt('socket refused', sock)
        self.assertCode('endpoint_premise_endpoint', rl.verify_endpoint_premise, state, True)
        self.assertCode('reader_socket_acl', endpoint.socket_identity)
        set_acl(sock)
        rl.verify_endpoint_premise(state, endpoint_expected=True)

    def test_bind_sampling_and_the_service_handover_check_the_named_socket(self):
        endpoint = self.endpoint()
        endpoint.acquire()
        real = rb.path_has_acl
        self.addCleanup(setattr, rb, 'path_has_acl', real)
        seen = []
        rb.path_has_acl = lambda path: seen.append(path) or True  # bind 後取樣時看到 ACL（或無法判定）
        self.assertCode('reader_socket_acl', rl.bind_endpoint, endpoint)
        self.assertEqual(seen, [str(self.socket_dir / 'reader.sock')])  # 讀的是名稱所指的物件，不是 listener fd
        rb.path_has_acl = real
        rl.close_registered({'endpoint': endpoint})
        os.unlink(self.socket_dir / 'reader.sock')
        endpoint = self.endpoint()
        endpoint.acquire()
        rl.bind_endpoint(endpoint)
        import reader_service
        inherited = reader_service.InheritedEndpoint(str(self.socket_dir), os.getegid(), [ME],
                                                     os.dup(endpoint.listener.fileno()), endpoint._dir_fd,
                                                     endpoint._lock_fd, endpoint._bound, 5.0)
        self.addCleanup(inherited.listener.close)
        self.assertTrue(inherited.socket_identity()['exists'])
        sock = self.socket_dir / 'reader.sock'
        set_acl(sock, ALLOW_ONLY_HARMLESS)
        self.assertCode('reader_socket_acl', inherited.socket_identity)
        set_acl(sock)
        # 名稱換成另一個 socket（同 owner／mode）：身分不符，不當成已驗
        os.rename(sock, self.socket_dir / 'moved.sock')
        other = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(other.close)
        previous = os.umask(0o117)
        try:
            other.bind(str(sock))
        finally:
            os.umask(previous)
        self.assertCode('socket_path_changed', inherited.socket_identity)

    def test_reclaim_refuses_an_acl_on_the_stale_endpoint_or_the_lock_and_touches_nothing(self):
        self.stale()
        sock = self.sock
        for target, entries, code in [(sock, (DEFAULT_HOME_ACE,), 'stale_socket_acl'),
                                      (sock, (ALLOW_ONLY_HARMLESS,), 'stale_socket_acl'),
                                      (self.lock, (DEFAULT_HOME_ACE,), 'socket_lock_acl'),
                                      (self.lock, (ALLOW_ACE, DEFAULT_HOME_ACE), 'socket_lock_acl')]:
            set_acl(target, *entries)
            before = (object_receipt('reclaim before', sock), os.lstat(sock).st_ctime_ns)
            self.assertEqual(self.reclaim(), (2, f'READER_RECLAIM_REFUSED {code}'), (target, entries))
            self.assertEqual((object_receipt('reclaim after', sock), os.lstat(sock).st_ctime_ns), before)
            set_acl(target)
        self.assertEqual(self.reclaim(), (0, 'MONITOR_READER_RECLAIM stale_removed'))  # 無 ACL：回收

    def test_reclaim_refuses_when_the_endpoint_changes_around_the_acl_read(self):
        self.stale()
        real = rb.path_has_acl
        self.addCleanup(setattr, rb, 'path_has_acl', real)
        sock = self.sock

        def swap(path):  # 讀 ACL 時名稱被換成另一個（無 ACL 的）socket
            os.rename(sock, self.socket_dir / 'old.sock')
            other = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            previous = os.umask(0o117)
            try:
                other.bind(str(sock))
            finally:
                os.umask(previous)
            other.close()
            rb.path_has_acl = real
            return False
        rb.path_has_acl = swap
        self.assertEqual(self.reclaim(), (2, 'READER_RECLAIM_REFUSED socket_path_changed'))
        self.assertTrue(stat.S_ISSOCK(os.lstat(sock).st_mode))
        self.assertTrue(stat.S_ISSOCK(os.lstat(self.socket_dir / 'old.sock').st_mode))  # 兩者都沒被刪

        rb.path_has_acl = real
        saved_cdll = rb.ctypes.CDLL
        rb.ctypes.CDLL = lambda *a, **k: (_ for _ in ()).throw(OSError('no libc'))  # ACL 讀不到：fail closed
        try:
            unreadable = rb.path_has_acl(str(sock))
        finally:
            rb.ctypes.CDLL = saved_cdll
        self.assertTrue(unreadable)
        rb.path_has_acl = lambda path: True  # 無法判定（同上的結果）時，回收拒絕且不動端點
        self.assertEqual(self.reclaim(), (2, 'READER_RECLAIM_REFUSED stale_socket_acl'))
        self.assertTrue(stat.S_ISSOCK(os.lstat(sock).st_mode))
        rb.path_has_acl = real
        self.assertEqual(self.reclaim(), (0, 'MONITOR_READER_RECLAIM stale_removed'))


# ---- OPS-53／JO-4 續作：JC-124 指定來源的 noowners 例外（合成 noowners APFS；不碰正式卷內容）----------------------

APPROVED_ROOT_REL = 'runtime/imap-producer/data'
APPROVED_SITE_REL = APPROVED_ROOT_REL + '/site'
APPROVED_LOCK_REL = APPROVED_ROOT_REL + '/state/run.lock'


class SourceApproval(Codes, unittest.TestCase):
    """寫死的核准值與「參數只能選中、不能授權」：不需要掛卷。"""

    def test_the_approved_source_is_hard_coded(self):
        import reader_source as rs
        self.assertEqual((rs.APPROVED_SOURCE_MOUNT, rs.APPROVED_SOURCE_UUID, rs.APPROVED_SOURCE_ROOT,
                          rs.APPROVED_SOURCE_SITE, rs.APPROVED_SOURCE_LOCK),
                         ('/Volumes/JCV-Projects', '88DFC98B-A54D-45E4-9099-9B069B9B843A', APPROVED_ROOT_REL,
                          APPROVED_SITE_REL, APPROVED_LOCK_REL))
        good = ('/Volumes/JCV-Projects', '88DFC98B-A54D-45E4-9099-9B069B9B843A', APPROVED_ROOT_REL, APPROVED_SITE_REL,
                [APPROVED_LOCK_REL])
        self.assertEqual(rs.approved_noowners_source(*good), sys.platform == 'darwin')
        bad = [('/Volumes/jcv-imap-recovery',) + good[1:], ('/Volumes/jcv-prod-snapshot',) + good[1:],
               (good[0], '00000000-0000-0000-0000-000000000000') + good[2:],
               good[:2] + ('runtime/imap-producer',) + good[3:], good[:2] + ('runtime/imap-producer/data/x',) + good[3:],
               good[:2] + ('runtime/imap-producer/data/',) + good[3:],
               good[:3] + ('runtime/imap-producer/site',) + good[4:], good[:3] + (APPROVED_ROOT_REL,) + good[4:],
               good[:4] + ([APPROVED_ROOT_REL + '/state/other.lock'],), good[:4] + ([],),
               good[:4] + ([APPROVED_LOCK_REL, APPROVED_ROOT_REL + '/publisher.lock'],),
               ('/Volumes/JCV-Projects/',) + good[1:], ('/volumes/jcv-projects',) + good[1:]]
        for case in bad:
            self.assertFalse(rs.approved_noowners_source(*case), case)
        with self.assertRaises(rb.BoundaryError) as caught:  # 服務端：掛載點／UUID 不是寫死值就不採用 launcher 交下的身分
            rs.VerifiedSource('/Volumes/other', good[1], [ME], probe=None, noowners={'keys': [[1, 2]] * 4})
        self.assertEqual(caught.exception.code, 'source_exception_invalid')
        with self.assertRaises(rb.BoundaryError):
            rs.VerifiedSource(good[0], good[1], [ME], probe=None, noowners={'keys': [[1, 2]] * 3})


@unittest.skipUnless(sys.platform == 'darwin' and os.path.exists(HDIUTIL) and node_ready()
                     and os.environ.get('OPS53_DISK_IMAGE') == '1',
                     'set OPS53_DISK_IMAGE=1 on macOS (after npm ci) to attach temporary disk images')
class ApprovedNoownersSource(DiskImageReader):
    """核准 noowners 來源：合成的 noowners APFS 映像代替 `/Volumes/JCV-Projects`。替身只有寫死的「掛載點＋UUID」兩行
    （程式樹複本與測試行程內各改一次，改後重算程式摘要）；root／site／lock 用正式的相對值。正式卷不讀不寫。"""

    def setUp(self):
        super().setUp()
        import reader_source
        self.rs = reader_source
        self.root_rel, self.site_rel, self.lock_rel = APPROVED_ROOT_REL, APPROVED_SITE_REL, APPROVED_LOCK_REL
        self.source_text = (self.program / 'reader_source.py').read_text()
        saved = (reader_source.APPROVED_SOURCE_MOUNT, reader_source.APPROVED_SOURCE_UUID)
        self.addCleanup(lambda: (setattr(reader_source, 'APPROVED_SOURCE_MOUNT', saved[0]),
                                 setattr(reader_source, 'APPROVED_SOURCE_UUID', saved[1])))

    def approve(self, mount, uuid):
        """把程式樹複本與本行程裡寫死的核准掛載點／UUID 改指這個合成卷（只改這兩行），重算程式摘要。"""
        text = self.source_text
        for original, value in (("APPROVED_SOURCE_MOUNT = '/Volumes/JCV-Projects'", mount),
                                ("APPROVED_SOURCE_UUID = '88DFC98B-A54D-45E4-9099-9B069B9B843A'", uuid)):
            self.assertEqual(text.count(original), 1)
            text = text.replace(original, original.split(' = ')[0] + ' = ' + repr(value))
        (self.program / 'reader_source.py').write_text(text)
        self.rs.APPROVED_SOURCE_MOUNT, self.rs.APPROVED_SOURCE_UUID = mount, uuid
        self.digest = rl.program_digest(str(self.program), TRUSTED)

    def layout(self, mount, root=APPROVED_ROOT_REL, site=None):
        site = site or root + '/site'
        out = subprocess.run([NODE, str(FIXTURE), 'write', f'{mount}/{root}', f'{mount}/{site}', LOGICAL], check=True,
                             capture_output=True, timeout=60)
        result = json.loads(out.stdout)
        lock = Path(mount) / root / 'state/run.lock'
        lock.write_bytes(b'synthetic shared producer lock\n')
        os.chmod(lock, 0o664)  # 現場 producer 共同鎖是 0664 一般檔（與 reader.sock.lock 不同鎖）；只要求卷內一般檔
        return {k: base64.b64decode(v) for k, v in result['expected'].items()}

    def launcher_args(self, mount, uuid, *extra, allowed=ME, digest=None, node_sha=None):
        base = ['--mount', mount, '--volume-uuid', uuid,
                '--root', self.root_rel, '--site', self.site_rel, '--logical-root', LOGICAL,
                '--socket-dir', str(self.socket_dir), '--socket-group', str(os.getegid()), '--allowed-uid', str(allowed),
                '--trusted-uid', '0', '--trusted-uid', str(ME)]
        locks = self.lock_rel if isinstance(self.lock_rel, list) else [self.lock_rel]
        for lock in locks:
            base += ['--producer-lock', lock]
        base += ['--node', self.node, '--node-sha256', node_sha or sha_file(self.node), '--python', self.python,
                 '--python-sha256', sha_file(self.python), '--python-prefix', self.prefix,
                 '--python-prefix-digest', self.prefix_digest, '--program-digest', digest or self.digest]
        self.approved = make_approved(getattr(self, 'approved_dir', self.base / 'approved'), self.socket_dir, self.program,
                                      digest or self.digest, base,
                                      bootstrap_sha=sha_file(self.program / 'reader_bootstrap.py'))
        use_approved(self, self.approved)
        return base + list(extra)

    def check_only(self, mount, uuid):
        result = subprocess.run(self.argv(mount, uuid, '--check-only'), capture_output=True, timeout=180)
        return result.returncode, (json.loads(result.stdout) if result.returncode == 0
                                   else result.stderr.decode().strip().splitlines()[-1])

    def test_only_the_exact_approved_source_on_a_known_noowners_volume_is_served(self):
        mount, uuid = self.attach(self.image('src'), owners='off')
        expected = self.layout(mount)
        before = fingerprint(mount)
        # 首版行為的對照：沒有選中核准值（UUID 寫死值不同）時仍是 ownership_not_enforced
        self.rs.APPROVED_SOURCE_MOUNT, self.rs.APPROVED_SOURCE_UUID = mount, '00000000-0000-0000-0000-000000000000'
        self.digest = rl.program_digest(str(self.program), TRUSTED)
        self.assertEqual(self.check_only(mount, uuid), (2, 'READER_LAUNCH_REFUSED ownership_not_enforced'))
        self.approve(mount, uuid)
        code, receipt = self.check_only(mount, uuid)
        self.assertEqual(code, 0, receipt)
        self.assertTrue(receipt['sourceNoowners'])
        self.assertEqual((receipt['volume']['type'], receipt['volume']['ownershipEnforced']), ('apfs', False))
        sys.stderr.write(f'\n[noowners source receipt] {json.dumps(receipt, sort_keys=True)}\n')
        child = self.launch(mount, uuid)
        for command, data in expected.items():
            self.assertEqual(self.ask(command), data, command)
        child.send_signal(signal.SIGTERM)
        child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0)
        self.reclaim()
        self.assertEqual(fingerprint(mount), before)  # 唯讀

    def test_wrong_volume_root_site_lock_or_unknown_ownership_still_refuse(self):
        mount, uuid = self.attach(self.image('src'), owners='off')
        self.layout(mount)
        self.approve(mount, uuid)
        self.assertEqual(self.check_only(mount, uuid)[0], 0)
        cases = [('root', 'runtime/imap-producer', 'runtime/imap-producer/data/site', APPROVED_LOCK_REL),  # 祖先當根
                 ('site', APPROVED_ROOT_REL, 'runtime/imap-producer/site', APPROVED_LOCK_REL),          # 根以外 site
                 ('lock', APPROVED_ROOT_REL, APPROVED_SITE_REL, APPROVED_ROOT_REL + '/state/other.lock'),
                 ('locks', APPROVED_ROOT_REL, APPROVED_SITE_REL, [APPROVED_LOCK_REL, APPROVED_ROOT_REL + '/secret.json'])]
        (Path(mount) / APPROVED_ROOT_REL / 'state/other.lock').write_bytes(b'x')
        self.layout(mount, root='runtime/imap-producer/other')  # 同卷兄弟樹
        Path(mount, 'runtime/imap-producer/site').mkdir()
        cases.append(('sibling', 'runtime/imap-producer/other', 'runtime/imap-producer/other/site',
                      'runtime/imap-producer/other/state/run.lock'))
        for name, root, site, lock in cases:
            self.root_rel, self.site_rel, self.lock_rel = root, site, lock
            code, out = self.check_only(mount, uuid)
            self.assertEqual((code, out), (2, 'READER_LAUNCH_REFUSED ownership_not_enforced'), name)
        self.root_rel, self.site_rel, self.lock_rel = APPROVED_ROOT_REL, APPROVED_SITE_REL, APPROVED_LOCK_REL
        # 錯卷：另一個 noowners 卷（UUID 不同）用同一組相對路徑
        other, other_uuid = self.attach(self.image('other'), owners='off')
        self.layout(other)
        self.assertEqual(self.check_only(other, other_uuid), (2, 'READER_LAUNCH_REFUSED ownership_not_enforced'))
        # 其餘條件照舊：group 可寫（現場 data/runs、data/manifests 0775）、延伸 ACL
        data = Path(mount) / APPROVED_ROOT_REL
        for target, change, restore in [(data / 'runs', lambda p: os.chmod(p, 0o775), lambda p: os.chmod(p, 0o755)),
                                        (data / 'manifests', lambda p: os.chmod(p, 0o775), lambda p: os.chmod(p, 0o755)),
                                        (data, lambda p: set_acl(p, DEFAULT_HOME_ACE), lambda p: set_acl(p))]:
            change(target)
            self.assertEqual(self.check_only(mount, uuid), (2, 'READER_LAUNCH_REFUSED source_untrusted'), target)
            restore(target)
        self.assertEqual(self.check_only(mount, uuid)[0], 0)

    def test_service_side_exception_is_bound_to_the_same_directories_and_targets_under_data(self):
        mount, uuid = self.attach(self.image('src'), owners='off')
        self.layout(mount)
        self.layout(mount, root='runtime/imap-producer/other')
        self.approve(mount, uuid)
        chain = rb.walk_directories(mount, 'm', 'm', keep_all=True)
        try:
            keys = [list(key) for key in self.rs.approved_source_keys(chain[-1])]
        finally:
            for descriptor in chain:
                os.close(descriptor)
        deadline = lambda: time.monotonic() + 20  # noqa: E731
        source = self.rs.VerifiedSource(mount, uuid, TRUSTED, rb.volume_identity, noowners={'keys': keys})
        handle = source.open_file(APPROVED_ROOT_REL + '/runs/latest.json', deadline())
        self.assertTrue(source.read_open(handle, deadline()))
        handle.close()
        self.assertEqual(source.stat_entry(APPROVED_ROOT_REL, deadline())[0], 'dir')  # data 本身
        for relative in ('runtime/imap-producer/other/runs/latest.json', 'runtime/imap-producer/other'):
            self.assertCode('ownership_not_enforced', source.stat_entry, relative, deadline())  # 兄弟樹
        self.assertCode('ownership_not_enforced', source.list_directory, 'runtime/imap-producer', 10, deadline())  # 祖先
        plain = self.rs.VerifiedSource(mount, uuid, TRUSTED, rb.volume_identity)  # 沒有例外：首版行為
        self.assertCode('ownership_not_enforced', plain.stat_entry, APPROVED_ROOT_REL + '/runs/latest.json', deadline())
        stale = [list(key) for key in keys]
        stale[3] = [keys[3][0], keys[3][1] + 1]  # data 換成另一個目錄（身分不同）
        moved = self.rs.VerifiedSource(mount, uuid, TRUSTED, rb.volume_identity, noowners={'keys': stale})
        self.assertCode('ownership_not_enforced', moved.stat_entry, APPROVED_ROOT_REL + '/runs/latest.json', deadline())
        real = self.rs.known_noowners
        self.addCleanup(setattr, self.rs, 'known_noowners', real)
        self.rs.known_noowners = lambda descriptor, mount_point: False  # 查不到／認不得掛載性質
        self.assertCode('ownership_not_enforced', source.stat_entry, APPROVED_ROOT_REL + '/runs/latest.json', deadline())
        self.rs.known_noowners = real
        saved = self.rs.APPROVED_SOURCE_MOUNT
        self.rs.APPROVED_SOURCE_MOUNT = '/Volumes/elsewhere'  # 掛載點不是核准值：fstatfs 的掛載點對不上
        self.assertFalse(self.rs.known_noowners(os.open(mount, rb.DIRECTORY_FLAGS), '/Volumes/elsewhere'))
        self.rs.APPROVED_SOURCE_MOUNT = saved

    # ---- HA 12/5 09:0x：release-path 只在核准實體根 data 本身仍是啟動時釘選的目錄時回成功 --------------------------
    def swap_root(self, mount):
        """同卷同名換根：data → data.pinned，另建一個新的 data（同 mode、同一組子目錄名，內容不同）。回傳復原函式。"""
        data = Path(mount) / APPROVED_ROOT_REL
        pinned = data.with_name('data.pinned')
        os.rename(data, pinned)
        data.mkdir(mode=0o755)
        for name in ('state', 'runs', 'manifests', 'site'):
            (data / name).mkdir(mode=0o755)

        def restore():
            shutil.rmtree(data)
            os.rename(pinned, data)
        return restore

    def test_root_itself_must_be_the_pinned_directory_for_a_name_sampled_lstat(self):
        mount, uuid = self.attach(self.image('src'), owners='off')
        self.layout(mount)
        self.approve(mount, uuid)
        chain = rb.walk_directories(mount, 'm', 'm', keep_all=True)
        try:
            keys = [list(key) for key in self.rs.approved_source_keys(chain[-1])]
        finally:
            for descriptor in chain:
                os.close(descriptor)
        deadline = lambda: time.monotonic() + 20  # noqa: E731
        source = self.rs.VerifiedSource(mount, uuid, TRUSTED, rb.volume_identity, noowners={'keys': keys})
        root_info = os.stat(Path(mount) / APPROVED_ROOT_REL)
        sys.stderr.write(f'\n[root identity] pinned={keys[-1]} named=({root_info.st_dev}, {root_info.st_ino})\n')
        self.assertEqual(source.stat_entry(APPROVED_ROOT_REL, deadline())[0], 'dir')  # 相符：回原合法結果
        # 不符（合成身分）：同一個實體根，但釘選的身分是另一個目錄
        sibling = os.stat(Path(mount) / APPROVED_ROOT_REL / 'runs')
        mismatched = [list(key) for key in keys[:-1]] + [[sibling.st_dev, sibling.st_ino]]
        other = self.rs.VerifiedSource(mount, uuid, TRUSTED, rb.volume_identity, noowners={'keys': mismatched})
        self.assertCode('source_root_changed', other.stat_entry, APPROVED_ROOT_REL, deadline())
        # 不符（真的換根）：父目錄身分不變、名稱相同、新目錄 mode 相同
        restore = self.swap_root(mount)
        replaced = os.stat(Path(mount) / APPROVED_ROOT_REL)
        sys.stderr.write(f'[root identity] after swap named=({replaced.st_dev}, {replaced.st_ino})\n')
        self.assertCode('source_root_changed', source.stat_entry, APPROVED_ROOT_REL, deadline())
        self.assertCode('ownership_not_enforced', source.stat_entry, APPROVED_ROOT_REL + '/runs', deadline())  # 子項（既有）
        restore()
        self.assertEqual(source.stat_entry(APPROVED_ROOT_REL, deadline())[0], 'dir')
        # 不可確認：取不到根的身分（名稱不存在）→ 沒有成功結果
        data = Path(mount) / APPROVED_ROOT_REL
        os.rename(data, data.with_name('data.away'))
        with self.assertRaises((rb.BoundaryError, OSError)):
            source.stat_entry(APPROVED_ROOT_REL, deadline())
        os.rename(data.with_name('data.away'), data)
        # 根被換成指向原目錄的 symlink：仍不是釘選的目錄本身
        os.rename(data, data.with_name('data.real'))
        os.symlink('data.real', data)
        self.assertCode('source_root_changed', source.stat_entry, APPROVED_ROOT_REL, deadline())
        self.assertCode('source_root_changed', source.read_link, APPROVED_ROOT_REL, deadline())
        os.unlink(data)
        os.rename(data.with_name('data.real'), data)
        self.assertEqual(source.stat_entry(APPROVED_ROOT_REL, deadline())[0], 'dir')

    def test_release_path_reply_requires_the_pinned_root_through_the_real_service(self):
        mount, uuid = self.attach(self.image('src'), owners='off')
        expected = self.layout(mount)
        self.approve(mount, uuid)
        child = self.launch(mount, uuid)
        command = f'release-path {RELEASE_ID}'
        self.assertEqual(self.ask(command), expected[command])  # 相符：原合法路徑
        restore = self.swap_root(mount)
        answer = self.ask(command)
        sys.stderr.write(f'\n[release-path after root swap] {answer!r}\n')
        self.assertNotEqual(answer, expected[command])  # 換根：不得回成功路徑
        self.assertIsInstance(answer, str)                # reader_client 回的是錯誤代碼，不是資料
        restore()
        self.assertEqual(self.ask(command), expected[command])
        child.send_signal(signal.SIGTERM)
        child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0)
        self.reclaim()

    def test_node_under_a_home_with_the_default_deny_acl_is_refused_independently(self):
        """新發現的前提（不放寬）：Node 父鏈的延伸 ACL 照 bootstrap／launcher 的 verify_executable 拒絕。"""
        home = make_synthetic_home(self.base / 'nh')
        target = home / '.nvm/versions/node/v24.13.1/bin'
        target.mkdir(parents=True)
        for directory in (home / '.nvm', home / '.nvm/versions', home / '.nvm/versions/node',
                          home / '.nvm/versions/node/v24.13.1', target):
            os.chmod(directory, 0o755)
        node = target / 'node'
        shutil.copy2(self.node, node)
        sha = sha_file(node)
        rl.verify_executable(str(node), sha, TRUSTED)  # 對照：無 ACL 通過
        set_acl(home, DEFAULT_HOME_ACE)
        self.addCleanup(set_acl, home)
        self.assertCode('runtime_untrusted', rl.verify_executable, str(node), sha, TRUSTED)
        with self.assertRaises(boot.Refused) as caught:
            boot.verify_executable(str(node), sha, frozenset(TRUSTED))
        self.assertEqual(caught.exception.code, 'runtime_untrusted')



# ---- OPS-53／JO-4 08:3x：核准 Node／Python 的嚴格祖先（共用 deny-only 核心）---------------------------------------

@unittest.skipUnless(sys.platform == 'darwin', 'macOS 延伸 ACL（chmod +a）')
class RuntimeAncestorAcl(Codes, unittest.TestCase):
    """真 home 形狀下的核准 Node 與 Python：所在目錄（python 為 prefix）的嚴格祖先接受只含 deny 項；所在目錄、受檢子樹、
    執行檔本體仍拒任何 ACL；allow／混合／未知、釘選不符照舊拒絕。perl 入口、bootstrap、launcher 各自實測。"""

    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53n-')))
        self.addCleanup(clear_acl_and_remove, self.base)
        os.chmod(self.base, 0o755)
        if not enforced(str(self.base))[1]:
            self.skipTest('暫存目錄所在檔案系統不執行所有權（請把 TMPDIR 指到 -owners on 的合成 APFS）')
        self.users = self.base / 'U'
        self.home = make_synthetic_home(self.users)
        set_acl(self.home, DEFAULT_HOME_ACE)
        # Node：<home>/.nvm/versions/node/v24.13.1/bin/node（HA 卡上的形狀；內容是合成小檔，只驗路徑與釘選）
        self.bin = self.home / '.nvm/versions/node/v24.13.1/bin'
        self.bin.mkdir(parents=True)
        for directory in [*reversed(self.bin.parents[:5]), self.bin]:
            os.chmod(directory, 0o755)
        self.node = self.bin / 'node'
        self.node.write_bytes(b'#!/bin/sh\nexit 0\n')
        os.chmod(self.node, 0o755)
        self.node_sha = sha_file(self.node)
        self.node_ancestors = [self.users, self.home] + [self.bin.parents[i] for i in (3, 2, 1, 0)]

    def node_check(self, anchor='dir'):
        anchor = os.path.dirname(str(self.node)) if anchor == 'dir' else anchor
        return rl.verify_executable(str(self.node), self.node_sha, TRUSTED, anchor=anchor)

    def test_node_strict_ancestors_accept_only_all_deny(self):
        home_acl_receipt('node chain', [self.home, self.bin, self.node])
        self.assertEqual(self.node_check(), str(self.node))  # 真 home 預設 deny：放行
        with self.assertRaises(boot.Refused):  # bootstrap 同一個函式
            boot.verify_executable(str(self.node), self.node_sha, frozenset(TRUSTED))  # 沒給 anchor：預設照舊拒
        self.assertEqual(boot.verify_executable(str(self.node), self.node_sha, frozenset(TRUSTED),
                                                anchor=str(self.bin)), str(self.node))
        for target in self.node_ancestors:  # 每個嚴格祖先都只含 deny
            set_acl(target, DEFAULT_HOME_ACE, 'group:staff deny delete_child')
        self.assertEqual(self.node_check(), str(self.node))
        for target in self.node_ancestors:
            for entries in [(ALLOW_ONLY_HARMLESS,), (DEFAULT_HOME_ACE, ALLOW_ACE), (ALLOW_ACE, DEFAULT_HOME_ACE)]:
                set_acl(target, *entries)
                self.assertCode('runtime_untrusted', self.node_check)
            set_acl(target, DEFAULT_HOME_ACE)
        self.assertEqual(self.node_check(), str(self.node))

    def test_node_directory_and_binary_reject_any_acl_and_other_gates_stay(self):
        for target in (self.bin, self.node):
            for entries in [(DEFAULT_HOME_ACE,), (ALLOW_ONLY_HARMLESS,)]:
                set_acl(target, *entries)
                self.assertCode('runtime_untrusted', self.node_check)
            set_acl(target)
        self.assertCode('runtime_digest_mismatch', rl.verify_executable, str(self.node), '0' * 64, TRUSTED,
                        os.path.dirname(str(self.node)))  # 釘選不符
        os.chmod(self.home, 0o775)
        self.assertCode('runtime_untrusted', self.node_check)  # 祖先可他寫照舊拒
        os.chmod(self.home, 0o755)
        self.assertCode('runtime_untrusted', self.node_check, None)  # 沒有 anchor：照舊拒
        self.assertCode('runtime_untrusted', self.node_check, str(self.base / 'elsewhere'))  # anchor 不是祖先
        real = boot.ancestor_acl_kind
        self.addCleanup(setattr, boot, 'ancestor_acl_kind', real)
        boot.ancestor_acl_kind = lambda descriptor: 'refuse'  # 讀不到／認不得
        self.assertCode('runtime_untrusted', self.node_check)
        boot.ancestor_acl_kind = real
        alias = self.base / 'alias'
        os.symlink(self.home, alias)  # 經 symlink 的路徑
        self.assertCode('runtime_invalid', rl.verify_executable,
                        str(alias / '.nvm/versions/node/v24.13.1/bin/node'), self.node_sha, TRUSTED,
                        str(alias / '.nvm/versions/node/v24.13.1/bin'))
        self.assertEqual(self.node_check(), str(self.node))


@unittest.skipUnless(sys.platform == 'darwin' and os.path.exists(PERL) and os.path.isfile(CLT_PYTHON),
                     '需要 macOS、系統 perl 與 CLT Python')
class PythonAncestorAcl(Codes, unittest.TestCase):
    """核准 Python（CLT 複本放在真 home 形狀下）：perl 入口（直譯器啟動前）、bootstrap 的 verify_executable／
    runtime_digest 同判。prefix 的嚴格祖先只含 deny：放行；prefix、受檢子樹、MacOS 目錄、本體有任何 ACL：拒。"""

    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53p-')))
        self.addCleanup(clear_acl_and_remove, self.base)
        os.chmod(self.base, 0o755)
        if not enforced(str(self.base))[1]:
            self.skipTest('暫存目錄所在檔案系統不執行所有權（請把 TMPDIR 指到 -owners on 的合成 APFS）')
        self.home = make_synthetic_home(self.base / 'U')
        source = os.path.realpath(os.path.join(os.path.realpath(CLT_PYTHON), '../../../../..'))
        self.versions = self.home / 'F' / 'Versions'
        self.versions.mkdir(parents=True)
        for directory in (self.home / 'F', self.versions):
            os.chmod(directory, 0o755)
        self.prefix = self.versions / '3.9'
        shutil.copytree(source, self.prefix, symlinks=True)
        self.python = self.prefix / 'Resources/Python.app/Contents/MacOS/Python'
        self.program = self.base / 'prog'
        self.program.mkdir()
        for name in ['reader_entry.pl', 'reader_bootstrap.py']:
            shutil.copy2(HERE / name, self.program / name)
        self.digest = boot.runtime_digest(str(self.prefix), TRUSTED)  # 無 ACL 時算的釘選
        set_acl(self.home, DEFAULT_HOME_ACE)

    def perl(self, sha=None):
        result = subprocess.run([*CLEAN, PERL, str(self.program / 'reader_entry.pl'), 'service', '--trusted-uid', '0',
                                 '--trusted-uid', str(ME), '--python', str(self.python), '--python-prefix', str(self.prefix),
                                 '--python-sha256', sha or sha_file(self.python), '--python-prefix-digest', self.digest,
                                 '--bootstrap-sha256', '0' * 64], capture_output=True, timeout=180)
        lines = result.stderr.decode().strip().splitlines()
        return lines[-1] if lines else ''

    def bootstrap(self, sha=None):
        try:
            boot.verify_executable(str(self.python), sha or sha_file(self.python), frozenset(TRUSTED), anchor=str(self.prefix))
            return 'ok' if boot.runtime_digest(str(self.prefix), frozenset(TRUSTED)) == self.digest else 'digest'
        except boot.Refused as error:
            return error.code

    PASS = 'READER_LAUNCH_REFUSED program_digest_mismatch'  # perl：runtime 各關都過，停在 bootstrap 釘選（合成值）

    def test_prefix_strict_ancestors_accept_only_all_deny(self):
        home_acl_receipt('python chain', [self.home, self.versions, self.prefix])
        self.assertEqual((self.perl(), self.bootstrap()), (self.PASS, 'ok'))
        set_acl(self.versions, DEFAULT_HOME_ACE)  # prefix 的上一層（也是啟動設定查詢目錄）只含 deny
        set_acl(self.base / 'U', DEFAULT_HOME_ACE, 'group:staff deny delete_child')
        self.assertEqual((self.perl(), self.bootstrap()), (self.PASS, 'ok'))
        for target in (self.home, self.versions):
            for entries in [(ALLOW_ONLY_HARMLESS,), (DEFAULT_HOME_ACE, ALLOW_ACE), (ALLOW_ACE, DEFAULT_HOME_ACE)]:
                set_acl(target, *entries)
                self.assertIn(self.perl(), {'READER_LAUNCH_REFUSED runtime_untrusted',
                                            'READER_LAUNCH_REFUSED runtime_search_path_writable'}, (target, entries))
                self.assertEqual(self.bootstrap(), 'runtime_untrusted', (target, entries))
            set_acl(target, DEFAULT_HOME_ACE)
        self.assertEqual((self.perl(), self.bootstrap()), (self.PASS, 'ok'))

    def test_prefix_subtree_directory_and_binary_reject_any_acl_and_pins_stay(self):
        for target in (self.prefix, self.prefix / 'lib', self.python.parent, self.python):
            set_acl(target, DEFAULT_HOME_ACE)
            self.assertEqual((self.perl(), self.bootstrap()),
                             ('READER_LAUNCH_REFUSED runtime_untrusted', 'runtime_untrusted'), target)
            set_acl(target)
        self.assertEqual(self.perl('0' * 64), 'READER_LAUNCH_REFUSED runtime_digest_mismatch')
        self.assertEqual(self.bootstrap('0' * 64), 'runtime_digest_mismatch')
        self.assertEqual((self.perl(), self.bootstrap()), (self.PASS, 'ok'))


class HomeAclNodeLayoutReader(HomeAclLayoutReader):
    """分盤＋真 home 形狀＋核准 Node 放在帶預設 deny 的 home 下（HA 卡的 `.nvm/versions/node/<版本>/bin/node` 形狀）：
    繼承全部案例（入口鏈、bootstrap、launcher、真服務、回收）；另驗 Node 鏈的停點。"""

    def setUp(self):
        super().setUp()
        nested = self.home / '.nvm/versions/node/v24.13.1/bin'
        nested.mkdir(parents=True)
        for directory in [*reversed(nested.parents[:4]), nested]:
            os.chmod(directory, 0o755)
        shutil.copy2(self.node, nested / 'node')
        self.node = str(nested / 'node')
        self.nested = nested
        home_acl_receipt('layout node', [self.home, nested, Path(self.node)])

    def test_node_chain_stop_points_through_the_real_entries(self):
        mount, uuid = self.attach(self.image('first'))
        write_fixture(Path(mount))
        check = subprocess.run(self.argv(mount, uuid, '--check-only'), capture_output=True, timeout=180)
        self.assertEqual(check.returncode, 0, check.stderr)  # launcher：Node 祖先只含 deny 放行
        self.assertEqual(self.refused(mount, uuid, chain=True), 'READER_LAUNCH_REFUSED approved_config_untrusted')
        # launcher 直跑時 HA 記錄（S 鏈，也經過 home）在 node 之前核：home 混入 allow 先停在 ha_acceptance_missing
        for target, entries, direct in [(self.home / '.nvm', (ALLOW_ACE,), 'runtime_untrusted'),
                                        (self.home, (DEFAULT_HOME_ACE, ALLOW_ACE), 'ha_acceptance_missing'),
                                        (self.nested, (DEFAULT_HOME_ACE,), 'runtime_untrusted'),
                                        (Path(self.node), (DEFAULT_HOME_ACE,), 'runtime_untrusted')]:
            saved = (DEFAULT_HOME_ACE,) if target == self.home else ()
            set_acl(target, *entries)
            # 正式入口鏈：perl 不驗 node，bootstrap 先擋
            self.assertEqual(self.refused(mount, uuid, chain=True), 'READER_LAUNCH_REFUSED runtime_untrusted', target)
            self.assertEqual(self.refused(mount, uuid), f'READER_LAUNCH_REFUSED {direct}', target)
            set_acl(target, *saved)
        self.assertEqual(self.refused(mount, uuid, chain=True), 'READER_LAUNCH_REFUSED approved_config_untrusted')

    # 父類的停點案例在 home 混入 allow 時預期 socket_parent_untrusted；Node 也在這個 home 下時，node 鏈會更早以
    # runtime_untrusted 停（上一案已驗）。該案例的原意由 HomeAclLayoutReader 驗，這裡不重跑。
    test_home_shape_service_stop_points = None


for _name in [name for name in vars(DiskImageReader) if name.startswith('test')]:
    if _name not in vars(ApprovedNoownersSource):
        setattr(ApprovedNoownersSource, _name, None)  # 只借 DiskImageReader 的掛卷工具，不重跑它的案例（版面不同）

if __name__ == '__main__':
    unittest.main(verbosity=2)
