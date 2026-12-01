#!/usr/bin/env python3
"""OPS-53 reader 續段：macOS 啟動邊界的離線測試；只用合成資料，不碰真實卷、資料或鎖。

先在 `imap-monitor/macos/upstream` 跑 `npm ci --ignore-scripts`（依賴版本與 integrity 取自封存
manifest），再跑 `python3 -B imap-monitor/macos/test_reader_launch.py`。

- UpstreamPin／ReadScope／TrustedTree／LaunchArguments：可攜（macOS、Linux）。
- MacOSSandbox：macOS 才跑；上游 reader 在 `reader_profile` 規則內服務全部固定指令，越權動作得 EPERM。
- DiskImageReader：設 OPS53_DISK_IMAGE=1 才跑；暫存 APFS 映像（hdiutil，不需 sudo，掛在暫存
  目錄），經 `reader_launch.py` 真啟動上游 reader：正測、唯讀、錯卷／缺卷／同名普通目錄／忽略
  所有權、執行中強制卸載與換卷、第二個啟動者、殘留 socket。
"""
import base64
import hashlib
import json
import os
import plistlib
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import reader_boundary as rb  # noqa: E402
import reader_launch as rl  # noqa: E402

FIXTURE = HERE / 'reader_port_fixture.mjs'
SANDBOX = '/usr/bin/sandbox-exec'
HDIUTIL = '/usr/bin/hdiutil'
NODE = shutil.which('node')
NODE = os.path.realpath(NODE) if NODE else None
TRUSTED = (0, os.geteuid())  # fixture 由本身分擁有；正式信任集合由安裝卡決定
RELEASE_ID = '20261022-1930-0a1b2c3d'
ATTEMPT = '00000000-0000-4000-a000-000000000001'
ROOT_REL, SITE_REL = 'producer', 'site'


def fingerprint(root):
    rows = {}
    for path in sorted(Path(root).rglob('*')):
        info = os.lstat(path)
        row = [stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode), info.st_uid, info.st_ino,
               info.st_mtime_ns, info.st_ctime_ns]
        if stat.S_ISREG(info.st_mode):
            row.append(hashlib.sha256(path.read_bytes()).hexdigest())
        elif stat.S_ISLNK(info.st_mode):
            row.append(os.readlink(path))
        rows[str(path.relative_to(root))] = row
    return rows


def write_fixture(volume):
    """合成 producer 資料（node reader_port_fixture.mjs write）；回傳預期回覆與範圍外的檔。"""
    out = subprocess.run([NODE, str(FIXTURE), 'write', str(volume / ROOT_REL), str(volume / SITE_REL)],
                         check=True, capture_output=True, timeout=60)
    result = json.loads(out.stdout)
    return {k: base64.b64decode(v) for k, v in result['expected'].items()}, result['outside']


def request(socket_path, command):
    out = subprocess.run([NODE, str(FIXTURE), 'request', str(socket_path), command],
                         check=True, capture_output=True, timeout=30)
    reply = json.loads(out.stdout)
    return base64.b64decode(reply['data']) if 'data' in reply else reply['error']


def fixed_umask(test):
    previous = os.umask(0o022)
    test.addCleanup(os.umask, previous)


class Codes:
    def assertCode(self, code, function, *args, **kwargs):
        with self.assertRaises(rb.BoundaryError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)


def node_ready():
    return NODE is not None and (rl.UPSTREAM / 'node_modules').is_dir()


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
        summary = rl.verify_upstream()
        self.assertEqual(summary, {'manifestSha256': '4c7b1fbd058536809be1adbd21751fb115f150d6c5b2eda0328db5a4262cb8e5',
                                   'release': 'a9eb8d72f4e86b0e736f71a8eff06c431d543d7d4561d5a64917cd17ad36e7ae',
                                   'files': 17, 'nodeModules': 537})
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


# ---- 讀取範圍與規則 -------------------------------------------------------------

class ReadScope(Codes, unittest.TestCase):
    M, R, S = '/v/PUB', '/v/PUB/producer', '/v/PUB/site'

    def test_scope_covers_exactly_the_upstream_fixed_reads(self):
        reads = [f'{self.R}/state/finmind-calls.json', f'{self.R}/state/finmind-quota.json', f'{self.R}/runs/latest.json',
                 f'{self.R}/runs/attempts', f'{self.R}/runs/attempts/{ATTEMPT}-start.json',
                 f'{self.R}/runs/attempts/{ATTEMPT}-busy.json', f'{self.R}/manifests/{RELEASE_ID}.json',
                 f'{self.S}/status.json', f'{self.S}/current', f'{self.S}/releases', f'{self.S}/releases/{RELEASE_ID}',
                 f'{self.S}/releases/{RELEASE_ID}/release.json', f'{self.S}/releases/{RELEASE_ID}/packet.json']
        for path in reads:
            self.assertTrue(rl.in_scope(path, self.R, self.S), path)
        for path in [f'{self.R}/secret.json', f'{self.R}/publisher.lock', f'{self.R}/state/other.json',
                     f'{self.R}/runs/attempts/{ATTEMPT}-start.jsonx', f'{self.R}/runs/attempts/x/{ATTEMPT}-start.json',
                     f'{self.R}/manifests/{RELEASE_ID}.json.bak', f'{self.R}/manifests/{RELEASE_ID}xjson',
                     f'{self.S}/releases/{RELEASE_ID}/notes.txt', f'{self.S}/releases/{RELEASE_ID}/packet.json/x',
                     f'{self.S}/latest.json', f'{self.M}/other', '/etc/passwd']:
            self.assertFalse(rl.in_scope(path, self.R, self.S), path)

    def test_profile_denies_writes_network_exec_and_mount_reads_outside_scope(self):
        profile = rl.reader_profile('/r/run/jcv-imap-reader', self.M, self.R, self.S, [f'{self.R}/publisher.lock'],
                                    '/opt/node/bin/node')
        for line in ['(deny file-write*)', '(allow file-write* (subpath "/r/run/jcv-imap-reader"))', '(deny network*)',
                     '(deny process-fork)', '(deny process-exec*)', '(allow process-exec (literal "/opt/node/bin/node"))',
                     '(deny file-read* (subpath "/v/PUB"))', '(allow file-read* (literal "/v/PUB"))',
                     '(allow file-read* (literal "/v/PUB/producer/state/finmind-calls.json"))',
                     '(allow file-read* (regex #"^/v/PUB/site/releases/' + rl.ID + '/(release|packet)[.]json$"))']:
            self.assertIn(line, profile)
        self.assertNotIn('network-outbound', profile)
        self.assertTrue(profile.rstrip().endswith('(deny file-read* file-write* (literal "/v/PUB/producer/publisher.lock"))'))

    def test_profile_rejects_overlap_locks_in_scope_and_unsafe_paths(self):
        node = '/opt/node/bin/node'
        self.assertCode('sandbox_scope_overlap', rl.reader_profile, '/v/PUB/run', self.M, self.R, self.S, [], node)
        self.assertCode('sandbox_scope_overlap', rl.reader_profile, '/v', self.M, self.R, self.S, [], node)
        self.assertCode('sandbox_scope_outside_mount', rl.reader_profile, '/r', self.M, '/elsewhere', self.S, [], node)
        self.assertCode('sandbox_scope_outside_mount', rl.reader_profile, '/r', self.M, self.R, self.M, [], node)
        for lock in [f'{self.R}/runs/latest.json', f'{self.S}/releases/{RELEASE_ID}/packet.json', self.R, self.M]:
            self.assertCode('sandbox_lock_approved', rl.reader_profile, '/r', self.M, self.R, self.S, [lock], node)
        self.assertCode('sandbox_lock_outside_mount', rl.reader_profile, '/r', self.M, self.R, self.S, ['/x.lock'], node)
        for bad in ['/v/PUB/(x)', '/v/PUB/a"b', '/v/PUB/a\\b', '/v/PUB/a*b', '/v/PUB/中文']:
            self.assertCode('sandbox_path_invalid', rl.reader_profile, '/r', self.M, bad, self.S, [], node)


# ---- 信任前提（真 fstat；檔案系統類型寫進輸出） ----------------------------------

class TrustedTree(Codes, unittest.TestCase):
    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-trust-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        for relative in ['producer/state', 'producer/runs/attempts', 'producer/manifests', 'site/releases']:
            (self.base / relative).mkdir(parents=True)
        chain = rb.walk_directories(str(self.base), 'mount_missing', 'mount_point_symlink', keep_all=True)
        self.addCleanup(lambda: [os.close(fd) for fd in chain])
        self.chain = chain
        kind, enforced = rb.ownership_semantics(chain[-1])
        sys.stderr.write(f'\n[TrustedTree fs] type={kind} ownershipEnforced={enforced}\n')
        if not enforced:
            self.skipTest(f'暫存目錄所在檔案系統（{kind}）不執行所有權；信任前提無法實測')

    def relatives(self):
        return [('producer', True), ('site', True)] + [(f'producer/{d}', False) for d in rl.ROOT_DIRS] + \
            [(f'site/{d}', False) for d in rl.SITE_DIRS]

    def test_trusted_tree_passes_and_missing_optional_directories_are_allowed(self):
        shutil.rmtree(self.base / 'producer/manifests')
        checked = rl.check_trusted_tree(self.chain, self.relatives(), TRUSTED)
        self.assertEqual(checked, ['producer', 'site', 'producer/state', 'producer/runs', 'producer/runs/attempts',
                                   'site/releases'])

    def test_untrusted_owner_writable_level_symlink_and_missing_root_are_refused(self):
        # 只信任 root：第一個非 root 擁有的層若在掛載點上方（macOS 暫存目錄），回卷外代碼；
        # 若上方都是 root（Linux /tmp），第一個不符的是掛載根本身，回卷內代碼。
        if os.geteuid() != 0:
            outside = any(os.fstat(fd).st_uid != 0 for fd in self.chain[:-1])
            self.assertCode('mount_ancestor_untrusted' if outside else 'source_untrusted',
                            rl.check_trusted_tree, self.chain, self.relatives(), (0,))
        os.chmod(self.base / 'producer/runs', 0o777)
        self.assertCode('source_untrusted', rl.check_trusted_tree, self.chain, self.relatives(), TRUSTED)
        os.chmod(self.base / 'producer/runs', 0o755)
        os.rename(self.base / 'site', self.base / 'site-real')
        os.symlink('site-real', self.base / 'site')
        self.assertCode('path_symlink', rl.check_trusted_tree, self.chain, self.relatives(), TRUSTED)
        os.unlink(self.base / 'site')
        self.assertCode('source_missing', rl.check_trusted_tree, self.chain, self.relatives(), TRUSTED)


# ---- 啟動參數 -------------------------------------------------------------------

def arguments(**change):
    values = {'mount': '/v/PUB', 'volume_uuid': 'U', 'root': ROOT_REL, 'site': SITE_REL, 'socket_dir': '/r/run',
              'socket_group': os.getegid(), 'trusted_uid': list(TRUSTED), 'producer_lock': [], 'node': NODE or '/x',
              'check_only': False}
    values.update(change)
    return SimpleNamespace(**values)


class LaunchArguments(Codes, unittest.TestCase):
    def test_invalid_arguments_are_refused_before_touching_any_volume(self):
        probe = lambda *a: self.fail('volume probed')  # noqa: E731
        for change, code in [({'mount': '/'}, 'mount_point_not_canonical'), ({'mount': 'v'}, 'mount_point_not_canonical'),
                             ({'mount': '/v/PUB/'}, 'mount_point_not_canonical'),
                             ({'root': '../x'}, 'path_outside_source'), ({'site': '/abs'}, 'path_outside_source'),
                             ({'producer_lock': ['a/../b']}, 'path_outside_source'),
                             ({'trusted_uid': [0, rb.UNKNOWN_UID]}, 'trusted_uids_invalid'),
                             ({'volume_uuid': ''}, 'volume_uuid_missing'), ({'node': 'node'}, 'node_invalid'),
                             ({'node': '/nonexistent/node'}, 'node_invalid'),
                             ({'socket_dir': '/v/PUB/run'}, 'sandbox_scope_overlap'),
                             ({'socket_dir': '/r/' + 'x' * 100}, 'socket_path_too_long')]:
            if change.get('node') is None and NODE is None:
                continue
            self.assertCode(code, rl.prepare, arguments(**change), probe=probe)

    @unittest.skipIf(sys.platform == 'darwin', 'Linux 等平台才驗拒絕')
    def test_non_macos_platforms_refuse_to_launch(self):
        self.assertEqual(rl.main(['--mount', '/v', '--volume-uuid', 'U', '--root', 'a', '--site', 'b',
                                  '--socket-dir', '/r', '--socket-group', '0', '--trusted-uid', '0', '--node', '/x'],
                                 execve=lambda *a: self.fail('exec')), 2)

    @unittest.skipUnless(sys.platform == 'darwin' and node_ready(), 'macOS + npm ci')
    def test_plain_directory_is_not_a_mount_and_nothing_is_executed(self):
        base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-arg-')))
        self.addCleanup(shutil.rmtree, base, True)
        (base / 'PUB').mkdir()
        argv = ['--mount', str(base / 'PUB'), '--volume-uuid', 'U', '--root', ROOT_REL, '--site', SITE_REL,
                '--socket-dir', str(base / 'run'), '--socket-group', str(os.getegid()),
                '--trusted-uid', str(os.geteuid()), '--node', NODE]
        self.assertEqual(rl.main(argv, execve=lambda *a: self.fail('exec')), 2)
        self.assertFalse((base / 'run').exists())


# ---- macOS sandbox：上游 reader 在規則內 -----------------------------------------

DENIED = ['readUnapproved', 'statUnapproved', 'readStrayInRelease', 'readLock', 'writeLock', 'appendSource',
          'createInSource', 'mkdirInSource', 'renameSource', 'unlinkSource', 'chmodSource', 'writeOutsideSocketDir',
          'tcpConnect', 'tcp6Connect', 'tcpListen', 'udpSend', 'unixOutsideSocketDir', 'spawnChild']
ALLOWED = ['readScopeFile', 'readlinkCurrent', 'listAttempts', 'listReleases']


def wait_line(child, marker, timeout=20):
    """讀 child stdout 直到出現 marker；回傳之前的所有行。"""
    deadline = time.monotonic() + timeout
    lines, buffer = [], b''
    selector = selectors.DefaultSelector()
    selector.register(child.stdout, selectors.EVENT_READ)
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or not selector.select(left):
                return None
            block = os.read(child.stdout.fileno(), 4096)
            if not block:
                return None
            buffer += block
            while b'\n' in buffer:
                line, buffer = buffer.split(b'\n', 1)
                if line.decode() == marker:
                    return lines
                lines.append(line.decode())
    finally:
        selector.close()


def wait_socket(path, child, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if child.poll() is not None:
            return False
        try:
            if stat.S_ISSOCK(os.lstat(path).st_mode):
                return True
        except FileNotFoundError:
            pass
        time.sleep(0.05)
    return False


def reap(child):
    if child.poll() is None:
        child.kill()
    try:
        return child.communicate(timeout=10)
    except (subprocess.TimeoutExpired, ValueError):
        return b'', b''


@unittest.skipUnless(sys.platform == 'darwin' and os.path.exists(SANDBOX) and node_ready(), 'macOS sandbox-exec + npm ci')
class MacOSSandbox(unittest.TestCase):
    def setUp(self):
        fixed_umask(self)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='ops53-sb-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.volume = self.base / 'PUB'
        self.expected, self.outside = write_fixture(self.volume)
        self.socket_dir = self.base / 'run'
        self.socket_dir.mkdir(mode=0o750)

    def test_upstream_reader_serves_every_command_inside_the_profile_and_cannot_overreach(self):
        root, site = str(self.volume / ROOT_REL), str(self.volume / SITE_REL)
        profile = rl.reader_profile(str(self.socket_dir), str(self.volume), root, site, [self.outside['lock']], NODE)
        # 對照：不在 sandbox 時同一身分可讀寫這些檔；拒絕是 sandbox 造成的。
        self.assertTrue(os.access(self.outside['secret'], os.R_OK | os.W_OK))
        self.assertTrue(os.access(self.outside['lock'], os.R_OK | os.W_OK))
        before = fingerprint(self.volume)
        config = {'root': root, 'site': site, 'socket': str(self.socket_dir / 'reader.sock'), 'outside': self.outside,
                  'outsideSocket': str(self.base / 'outside.sock'), 'outsideFile': str(self.base / 'outside.txt')}
        child = subprocess.Popen([SANDBOX, '-p', profile, NODE, str(FIXTURE), 'probe', json.dumps(config)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={'PATH': '/usr/bin:/bin'})
        self.addCleanup(reap, child)
        lines = wait_line(child, 'READY')
        if lines is None:
            self.fail('sandboxed reader not ready: ' + reap(child)[1].decode(errors='replace'))
        results = json.loads(lines[-1])
        for name in ALLOWED:
            self.assertEqual(results[name], 'allowed', name)
        for name in DENIED:
            self.assertEqual(results[name], 'EPERM', f'{name}: {results[name]}')
        for command, expected in self.expected.items():
            self.assertEqual(request(self.socket_dir / 'reader.sock', command), expected, command)
        child.send_signal(signal.SIGTERM)
        child.wait(timeout=10)
        self.assertEqual(fingerprint(self.volume), before)
        self.assertFalse((self.base / 'outside.sock').exists() or (self.base / 'outside.txt').exists())


# ---- 真卷端到端 -----------------------------------------------------------------

@unittest.skipUnless(sys.platform == 'darwin' and os.path.exists(HDIUTIL) and node_ready()
                     and os.environ.get('OPS53_DISK_IMAGE') == '1',
                     'set OPS53_DISK_IMAGE=1 on macOS (after npm ci) to attach temporary disk images')
class DiskImageReader(Codes, unittest.TestCase):
    def setUp(self):
        fixed_umask(self)
        # macOS 的 Unix socket 路徑上限 104 bytes：暫存路徑要短。
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='o53-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.mountroot = self.base / 'mnt'
        self.mountroot.mkdir()
        self.socket_dir = self.base / 'r'
        self.socket = self.socket_dir / 'reader.sock'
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
            kind, enforced = rb.ownership_semantics(descriptor)
            uuid = rb.volume_identity(descriptor, mount, time.monotonic() + 30)['VolumeUUID']
        finally:
            os.close(descriptor)
        sys.stderr.write(f'\n[APFS receipt] {image.name}: hdiutil -owners {owners}; f_fstypename={kind}; '
                         f'f_flags={raw.f_flags:#x}; MNT_IGNORE_OWNERSHIP='
                         f'{"set" if raw.f_flags & rb.MNT_IGNORE_OWNERSHIP else "clear"}; enforced={enforced}\n')
        self.assertEqual(enforced, owners == 'on')
        return mount, uuid

    def detach(self, mount, force=False):
        subprocess.run([HDIUTIL, 'detach', '-quiet'] + (['-force'] if force else []) + [mount], check=True, timeout=120)
        self.attached.remove(mount)

    def detach_all(self):
        for mount in list(self.attached):
            subprocess.run([HDIUTIL, 'detach', '-quiet', '-force', mount], timeout=120)
        self.attached.clear()

    def argv(self, mount, uuid, *extra):
        return [sys.executable, '-B', str(HERE / 'reader_launch.py'), '--mount', mount, '--volume-uuid', uuid,
                '--root', ROOT_REL, '--site', SITE_REL, '--socket-dir', str(self.socket_dir),
                '--socket-group', str(os.getegid()), '--trusted-uid', '0', '--trusted-uid', str(os.geteuid()),
                '--producer-lock', f'{ROOT_REL}/publisher.lock', '--node', NODE, *extra]

    def launch(self, mount, uuid):
        child = subprocess.Popen(self.argv(mount, uuid), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(reap, child)
        if not wait_socket(self.socket, child):
            self.fail('reader not ready: ' + reap(child)[1].decode(errors='replace'))
        return child

    def refused(self, mount, uuid):
        result = subprocess.run(self.argv(mount, uuid), capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 2, result.stderr)
        return result.stderr.decode().strip().splitlines()[-1]

    def stop(self, child):
        child.send_signal(signal.SIGTERM)
        _, err = child.communicate(timeout=20)
        return child.returncode, err.decode(errors='replace')

    def test_launch_serves_original_protocol_read_only_and_refuses_a_second_launcher(self):
        mount, uuid = self.attach(self.image('first'))
        expected, outside = write_fixture(Path(mount))
        before = fingerprint(mount)
        check = subprocess.run(self.argv(mount, uuid, '--check-only'), capture_output=True, timeout=60)
        self.assertEqual(check.returncode, 0, check.stderr)
        receipt = json.loads(check.stdout)
        self.assertEqual((receipt['volume']['VolumeUUID'], receipt['volume']['type'], receipt['volume']['ownershipEnforced']),
                         (uuid, 'apfs', True))
        self.assertEqual(receipt['upstream']['files'], 17)
        sys.stderr.write(f'\n[launch receipt] {json.dumps(receipt, sort_keys=True)}\n')
        child = self.launch(mount, uuid)
        info, directory = os.lstat(self.socket), os.lstat(self.socket_dir)
        self.assertEqual((stat.S_IMODE(info.st_mode), info.st_gid), (0o660, os.getegid()))
        self.assertEqual((stat.S_IMODE(directory.st_mode), directory.st_gid), (0o750, os.getegid()))
        for command, data in expected.items():
            self.assertEqual(request(self.socket, command), data, command)
        self.assertEqual(request(self.socket, 'secret'), 'MONITOR_READER_INVALID')
        # 第二個啟動者：lock 由執行中的 reader 持有，啟動前即拒絕；第一個不受影響。
        self.assertEqual(self.refused(mount, uuid), 'READER_LAUNCH_REFUSED socket_endpoint_live')
        self.assertEqual(request(self.socket, 'status'), expected['status'])
        # 持有掛載根描述符：一般卸載被拒（卷忙碌），只有強制卸載能拔。
        busy = subprocess.run([HDIUTIL, 'detach', '-quiet', mount], capture_output=True, timeout=120)
        self.assertNotEqual(busy.returncode, 0)
        self.assertEqual(self.stop(child)[0], 0)
        self.assertFalse(self.socket.exists())
        self.assertEqual(fingerprint(mount), before)
        self.assertEqual(Path(outside['lock']).read_bytes(), b'synthetic producer lock\n')

    def test_forced_unmount_and_volume_swap_while_running_stop_the_reader(self):
        mount, uuid = self.attach(self.image('first'))
        expected, _ = write_fixture(Path(mount))
        child = self.launch(mount, uuid)
        self.assertEqual(request(self.socket, 'status'), expected['status'])
        self.detach(mount, force=True)
        self.assertEqual(request(self.socket, 'status'), 'MONITOR_READER_UNAVAILABLE')
        child.wait(timeout=20)
        self.assertEqual(child.returncode, 1)
        self.assertIn('MONITOR_READER_VOLUME_CHANGED', child.stderr.read().decode())
        self.assertFalse(self.socket.exists())
        # 同名普通目錄（內容相同）：不是掛載根，拒絕。
        if not os.path.exists(mount):
            os.mkdir(mount)
        write_fixture(Path(mount))
        self.assertEqual(self.refused(mount, uuid), 'READER_LAUNCH_REFUSED mount_missing')
        shutil.rmtree(mount)
        # 同一路徑掛上另一個卷：以原 UUID 啟動即拒絕。
        second, second_uuid = self.attach(self.image('second'))
        self.assertEqual(second, mount)
        write_fixture(Path(second))
        self.assertEqual(self.refused(second, uuid), 'READER_LAUNCH_REFUSED mount_identity_mismatch')
        # 以第二卷啟動後，執行中換成第三卷（同一路徑）：下一個請求拒絕並停止。
        child = self.launch(second, second_uuid)
        self.assertEqual(request(self.socket, 'status'), expected['status'])
        self.detach(second, force=True)
        third, _ = self.attach(self.image('third'))
        self.assertEqual(third, mount)
        write_fixture(Path(third))
        self.assertEqual(request(self.socket, 'status'), 'MONITOR_READER_UNAVAILABLE')
        child.wait(timeout=20)
        self.assertEqual(child.returncode, 1)
        self.assertIn('MONITOR_READER_VOLUME_CHANGED', child.stderr.read().decode())

    def test_missing_volume_ownership_ignored_and_stale_socket_are_refused(self):
        self.assertEqual(self.refused(str(self.mountroot / 'absent'), 'U'), 'READER_LAUNCH_REFUSED mount_missing')
        mount, uuid = self.attach(self.image('noowners'), owners='off')
        write_fixture(Path(mount))
        before = fingerprint(mount)
        self.assertEqual(self.refused(mount, uuid), 'READER_LAUNCH_REFUSED ownership_not_enforced')
        self.assertEqual(fingerprint(mount), before)
        self.assertFalse(self.socket.exists())
        self.detach(mount)
        # 殘留 socket（前一個 reader 被強制結束；lock 已釋放）：沿用上游，拒絕啟動且不刪它。
        mount, uuid = self.attach(self.image('first'))
        write_fixture(Path(mount))
        child = self.launch(mount, uuid)
        child.kill()
        child.wait(timeout=20)
        self.assertTrue(stat.S_ISSOCK(os.lstat(self.socket).st_mode))
        result = subprocess.run(self.argv(mount, uuid), capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 1)
        self.assertIn('MONITOR_READER_START_FAILED', result.stderr.decode())
        self.assertTrue(stat.S_ISSOCK(os.lstat(self.socket).st_mode))


if __name__ == '__main__':
    unittest.main(verbosity=2)
