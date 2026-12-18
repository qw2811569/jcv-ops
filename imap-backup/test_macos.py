#!/usr/bin/env python3
"""OPS-51 macOS 備份隔離測試：合成匯出、本機 bare repo；不連網、不載入 launchd、不碰快照與憑證。

在 Linux 也跑得動（renameat2、無 sandbox）；Darwin 才跑 sandbox-exec、renamex_np 與 plutil 案例。
"""
import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import platform
import plistlib
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
DARWIN = platform.system() == 'Darwin'
BIG = 44_205_650          # OPS-51 實測的超大單檔大小
PROD_REMOTE = "REMOTES = {'git@github.com:qw2811569/jcv-courses.git'}"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(*args, cwd=None, check=True):
    return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'core.hooksPath=/dev/null', *args],
                          cwd=cwd, check=check, capture_output=True, text=True,
                          env={'PATH': '/usr/bin:/bin', 'HOME': '/nonexistent', 'GIT_CONFIG_NOSYSTEM': '1',
                               'GIT_CONFIG_GLOBAL': '/dev/null'})


class Case(unittest.TestCase):
    def setUp(self):
        self.old_tz = os.environ.get('TZ')
        os.environ['TZ'] = 'Asia/Taipei'
        time.tzset()
        self.addCleanup(self.restore_tz)
        self.temporary = tempfile.TemporaryDirectory(prefix='ops51-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(os.path.realpath(self.temporary.name))
        self.remote = self.root / 'remote.git'
        source = (HERE / 'macos-backup.py').read_text()
        self.assertEqual(source.count(PROD_REMOTE), 1)
        # 測試用副本只換允許的目的地；子程序也跑這份副本。
        self.program = self.root / 'program' / 'macos-backup.py'
        self.program.parent.mkdir()
        self.program.write_text(source.replace(PROD_REMOTE, 'REMOTES = {%r}' % str(self.remote)))
        self.program.chmod(0o644)
        self.known_hosts = self.root / 'known_hosts.github'
        self.known_hosts.write_text((HERE / 'known_hosts.github').read_text())
        self.known_hosts.chmod(0o644)
        self.app = load(self.program, 'macos_backup_copy')
        self.assertEqual(self.app.PYTHON, '/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14')
        if not DARWIN:
            # Linux CI runs child stages under the same interpreter as the suite.
            self.app.PYTHON = sys.executable
        self.app.REQUIRE_DARWIN = False
        self.app.taipei = lambda: True
        self.app.VOLUMES_ROOT = self.root / 'Volumes'
        self.app.is_mount = lambda path: Path(path) == self.root / 'vol'
        self.uuid = '11111111-2222-3333-4444-555555555555'
        self.volume = {'MountPoint': str(self.root / 'vol'), 'VolumeUUID': self.uuid}
        self.app.volume_info = lambda path: dict(self.volume)
        vol = self.root / 'vol'
        self.data = vol / 'var/lib/jcv-imap'
        self.exports = self.data / 'ledger-exports'
        self.ledger = self.data / 'prediction-ledger'
        self.spool = self.root / 'spool'
        self.state = vol / 'var/lib/jcv-imap-backup'
        for path in [self.exports, self.ledger, self.spool, self.state]:
            path.mkdir(parents=True, mode=0o700)
            path.chmod(0o700)
        (self.root / 'keys').mkdir(mode=0o700)
        (self.root / 'keys/deploy_key').write_bytes(b'not a key\n')
        (self.root / 'keys/deploy_key').chmod(0o600)
        git('init', '-q', '--bare', '-b', 'data/imap-daily', str(self.remote))
        seed = self.root / 'seed'
        git('init', '-q', '-b', 'data/imap-daily', str(seed))
        (seed / 'README.md').write_text('seed\n')
        git('add', 'README.md', cwd=seed)
        git('commit', '-q', '-m', 'seed', cwd=seed)
        git('push', '-q', str(self.remote), 'data/imap-daily', cwd=seed)

    def restore_tz(self):
        if self.old_tz is None:
            os.environ.pop('TZ', None)
        else:
            os.environ['TZ'] = self.old_tz
        time.tzset()

    def config(self, **change):
        value = {'schema': 'jcv.imap-backup-macos/v1', 'exports': str(self.exports), 'data': str(self.data),
                 'ledger': str(self.ledger), 'mounts': [{'path': str(self.root / 'vol'), 'volumeUUID': self.uuid}],
                 'spool': str(self.spool), 'state': str(self.state), 'lock': str(self.root / 'lock/run.lock'),
                 'key': str(self.root / 'keys/deploy_key'), 'knownHosts': str(self.known_hosts),
                 'remote': str(self.remote), 'dailyGate': None}
        value.update(change)
        path = self.root / 'config.json'
        path.write_text(json.dumps(value))
        path.chmod(0o644)
        return path

    def batch(self, stamp='20261125T001529', tail='494e4724', events=({'n': 1},), big=None, kind='daily', ledger=True):
        path = self.exports / f'batch-{stamp}+0800-{tail}'
        (path / 'events').mkdir(parents=True, mode=0o700)
        rows = []
        raws = [json.dumps(e).encode() for e in events]
        if big:
            head = b'{"pad":"'
            raws.append(head + b'a' * (big - len(head) - 2) + b'"}')
        for raw in raws:
            target = path / 'events' / kind / (sha(raw) + '.json')
            target.parent.mkdir(mode=0o700, exist_ok=True)
            target.write_bytes(raw)
            rows.append({'path': kind + '/' + target.name, 'sha256': sha(raw), 'bytes': len(raw)})
            if ledger:
                (self.ledger / kind).mkdir(mode=0o700, exist_ok=True)
                (self.ledger / kind / target.name).write_bytes(raw)
        manifest = json.dumps({'schema': 'imap.ledger-export/v1', 'date': '2026-11-25', 'files': rows}).encode()
        (path / 'manifest.json').write_bytes(manifest)
        (path / 'receipt.json').write_text(json.dumps({'manifestSha256': sha(manifest), 'eventCount': len(rows),
                                                       'bytes': sum(r['bytes'] for r in rows), 'sourceStable': True}))
        for item in [path, *path.rglob('*')]:
            item.chmod(0o700 if item.is_dir() else 0o600)
        return path, rows

    def run_app(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = self.app.main(list(argv))
            except Exception as error:
                code, out_reason = 1, self.app.reason(error)
                print(json.dumps({'status': 'FAILED', 'reasonCode': out_reason}))
        lines = [json.loads(l) for l in out.getvalue().splitlines() if l.startswith('{')]
        return code, lines[-1] if lines else {}, out.getvalue() + err.getvalue()

    def collect(self, run_id):
        config = self.app.load_config(self.config())
        with self.hold(run_id, 'collect'), contextlib.redirect_stdout(io.StringIO()):
            self.app.collect(config, run_id)
        return config

    def push(self, config, run_id, gate=None):
        with self.hold(*(gate or (run_id, 'push'))), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            return self.app.push(config, run_id)

    @contextlib.contextmanager
    def hold(self, run_id, phase, pid=None):
        """模擬持鎖中的 run：另一個 fd 持有 run.lock，閘門檔指名本輪、本階段與父程序。"""
        (self.root / 'lock').mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.root / 'lock/run.lock', os.O_RDWR | os.O_CREAT, 0o600)
        gate = self.root / 'lock/run.lock.gate'
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            gate.write_text(json.dumps({'runId': run_id, 'phase': phase, 'pid': os.getppid() if pid is None else pid}))
            yield
        finally:
            gate.unlink(missing_ok=True)
            os.close(fd)

    def run_once(self):
        return self.run_app('run', '--config', str(self.config()))

    def log(self):
        return git('log', '--format=%s', 'data/imap-daily', cwd=self.remote).stdout.splitlines()

    def show(self, path):
        return subprocess.run(['git', 'show', 'data/imap-daily:' + path], cwd=self.remote, check=True,
                              capture_output=True).stdout

    def sealed(self):
        return sorted(p.name for p in self.spool.iterdir())


class Contract(Case):
    """同一份 fixture 給 Linux 現役 validate 與 macOS 串流 validate，結果要一致。"""

    def both(self, path):
        linux = load(HERE / 'imap-backup.py', 'imap_backup_linux')
        owner = (os.getuid(), os.getgid())
        results = []
        try:
            files, directories, _ = linux.snapshot(path, owner)
            linux.validate(files, directories)
            results.append('ok')
        except Exception as error:
            results.append(linux.reason(error))
        try:
            rows, raws, directories, _ = self.app.walk_batch(path, owner)
            self.app.validate(rows, raws, directories)
            results.append('ok')
        except Exception as error:
            results.append(self.app.reason(error))
        return results

    def test_same_verdicts_as_linux(self):
        path, _ = self.batch(events=({'n': 1}, {'n': 2}))
        self.assertEqual(self.both(path), ['ok', 'ok'])
        event = next((path / 'events/daily').iterdir())
        event.write_bytes(b'{"n":9}')
        self.assertEqual(self.both(path), ['event_hash_or_bytes'] * 2)
        shutil.rmtree(path)
        path, _ = self.batch()
        (path / 'extra.json').write_bytes(b'{}')
        (path / 'extra.json').chmod(0o600)
        self.assertEqual(self.both(path), ['unexpected_files'] * 2)
        (path / 'extra.json').unlink()
        receipt = json.loads((path / 'receipt.json').read_bytes())
        receipt['eventCount'] = 7
        (path / 'receipt.json').write_text(json.dumps(receipt))
        self.assertEqual(self.both(path), ['producer_receipt_mismatch'] * 2)
        (path / 'receipt.json').chmod(0o644)
        self.assertEqual(self.both(path), ['private_mode_required'] * 2)

    def test_big_event_linux_refuses_macos_keeps_whole(self):
        path, rows = self.batch(events=(), big=BIG)
        self.assertEqual(self.both(path), ['batch_size_limit', 'ok'])
        result, raws, directories, _ = self.app.walk_batch(path, (os.getuid(), os.getgid()))
        self.app.validate(result, raws, directories)
        self.assertEqual(result['events/' + rows[0]['path']], (rows[0]['sha256'], BIG))

    def test_single_file_and_batch_ceilings(self):
        path, rows = self.batch(events=())
        events = path / 'events/daily'
        events.mkdir(mode=0o700, exist_ok=True)
        over = events / ('0' * 64 + '.json')
        with open(over, 'wb') as handle:      # 稀疏檔：fstat 先擋，不需真的讀
            handle.truncate(64 * 1024 * 1024 + 1)
        with self.assertRaisesRegex(RuntimeError, 'batch_size_limit'):
            self.app.walk_batch(path)
        over.unlink()
        for index in range(3):                # 3 × 60 MiB > 128 MiB
            with open(events / f'{index:064x}.json', 'wb') as handle:
                handle.truncate(60 * 1024 * 1024)
        with self.assertRaisesRegex(RuntimeError, 'batch_size_limit'):
            self.app.walk_batch(path)


class Config(Case):
    def test_refuses_unsafe_configs(self):
        cases = {'config_path_spool': {'spool': str(self.spool) + '/../spool'},
                 'remote_not_allowed': {'remote': 'git@github.com:someone/else.git'},
                 'daily_gate_not_supported_yet': {'dailyGate': '/opt/jcv-imap/bin/imap-reader-gate.py'},
                 'config_paths_overlap': {'spool': str(self.data / 'spool')},
                 'config_sources_outside_data': {'exports': str(self.root / 'spool')},
                 'config_keys': {'extra': 1},
                 'config_keys ': {'collectUser': '_jcvimapcollect'}}
        for code, change in cases.items():
            with self.subTest(code=code):
                self.assertEqual(self.run_app('audit', '--config', str(self.config(**change)))[1]['reasonCode'], code.strip())
        link = self.root / 'link'
        link.symlink_to(self.spool)
        self.assertEqual(self.run_app('audit', '--config', str(self.config(spool=str(link))))[1]['reasonCode'],
                         'config_path_spool')


class Run(Case):
    def test_round_trip_with_big_event_then_no_change(self):
        big, rows = self.batch('20261128T002600', 'e903812f', events=({'k': 1},), big=BIG)
        small, _ = self.batch()
        (self.exports / '.pending-abc').mkdir(mode=0o700)
        (self.exports / '.export.lock').write_bytes(b'')
        code, last, out = self.run_once()
        self.assertEqual((code, last.get('status')), (0, 'RUN_OK'), out)
        run_id = last['runId']
        self.assertIn('ledger backed up 2', out)
        self.assertIn('pushed 1 commit(s)', out)
        self.assertIn('.pending-abc', out)
        for item in [p for root in (big, small) for p in root.rglob('*') if p.is_file()]:
            self.assertEqual(sha(self.show('ledger/' + item.relative_to(self.exports).as_posix())), sha(item.read_bytes()))
        clone = self.root / 'restore'
        git('clone', '-q', '--branch', 'data/imap-daily', str(self.remote), str(clone))
        restored = clone / 'ledger' / big.name / 'events/daily' / (rows[1]['sha256'] + '.json')
        self.assertEqual((restored.stat().st_size, sha(restored.read_bytes())), (BIG, rows[1]['sha256']))
        receipt = json.loads((self.state / 'receipts' / (run_id + '.json')).read_bytes())
        self.assertEqual(receipt['head'], git('rev-parse', 'data/imap-daily', cwd=self.remote).stdout.strip())
        self.assertEqual(self.sealed(), ['run-' + run_id])
        before = self.log()
        code, last, out = self.run_once()
        self.assertEqual((code, last.get('status')), (0, 'RUN_OK'), out)
        self.assertIn('ledger no change (2 batches)', out)
        self.assertIn('pushed 0 commit(s)', out)
        self.assertIn('remote verified', out)
        self.assertEqual(self.log(), before)
        self.assertEqual(len(self.sealed()), 2)
        self.run_once()
        self.assertEqual(len(self.sealed()), 2)

    def test_missing_or_foreign_mount_stops_before_collect(self):
        self.batch()
        self.app.is_mount = lambda path: False
        self.assertEqual(self.run_once()[1]['reasonCode'], 'mount_missing')
        self.app.is_mount = lambda path: True
        self.volume['VolumeUUID'] = '99999999-2222-3333-4444-555555555555'
        self.assertEqual(self.run_once()[1]['reasonCode'], 'mount_identity_mismatch')
        self.assertEqual((self.sealed(), self.log()), ([], ['seed']))

    def test_overlap_is_refused(self):
        (self.root / 'lock').mkdir(mode=0o700)
        fd = os.open(self.root / 'lock/run.lock', os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.assertEqual(self.run_once()[1]['reasonCode'], 'overlap_refused')
        self.assertEqual(self.sealed(), [])

    def test_collect_failure_does_not_push(self):
        self.batch()
        bad, _ = self.batch('20261126T001529', 'bbbbbbbb')
        next((bad / 'events/daily').iterdir()).write_bytes(b'{"n":2}')
        code, last, out = self.run_once()
        self.assertEqual(code, 1)
        self.assertEqual(last['reasonCode'], 'collect_failed:event_hash_or_bytes:' + bad.name)
        self.assertEqual((self.sealed(), self.log()), ([], ['seed']))
        self.assertFalse((self.state / 'claims').exists())

    def test_over_64mib_event_fails_collect_not_skipped(self):
        path, _ = self.batch('20261128T002600', 'e903812f')
        over = path / 'events/daily' / ('0' * 64 + '.json')
        with open(over, 'wb') as handle:
            handle.truncate(64 * 1024 * 1024 + 1)
        over.chmod(0o600)
        self.batch()
        last = self.run_once()[1]
        self.assertEqual(last['reasonCode'], 'collect_failed:batch_size_limit:batch-20261128T002600+0800-e903812f')
        self.assertEqual((self.sealed(), self.log()), ([], ['seed']))

    def test_deploy_key_must_be_0600(self):
        self.batch()
        (self.root / 'keys/deploy_key').chmod(0o644)
        self.assertEqual(self.run_once()[1]['reasonCode'], 'push_failed:deploy_key_mode')
        self.assertEqual(self.log(), ['seed'])

    def test_unpushed_commits_survive_offline_and_go_out_next_run(self):
        self.batch()
        self.assertEqual(self.run_once()[0], 0)
        self.batch('20261126T001529', 'cccccccc')
        hidden = self.root / 'remote.offline'
        self.remote.rename(hidden)
        code, last, out = self.run_once()
        self.assertEqual(last['reasonCode'], 'push_failed:git_fetch_failed', out)
        local = git('log', '--format=%s', '-1', cwd=self.state / 'repo').stdout
        self.assertIn('through batch-20261126T001529+0800-cccccccc', local)
        hidden.rename(self.remote)
        code, last, out = self.run_once()
        self.assertEqual(code, 0, out)
        self.assertIn('ledger no change (2 batches)', out)
        self.assertIn('pushed 1 commit(s)', out)
        self.assertIn('through batch-20261126T001529+0800-cccccccc', self.log()[0])

    def test_carried_linux_clone_with_unpushed_commit_is_pushed(self):
        git('clone', '-q', '--single-branch', '--branch', 'data/imap-daily', str(self.remote), str(self.state / 'repo'))
        repo = self.state / 'repo'
        (repo / 'daily').mkdir()
        (repo / 'daily/old.json').write_text('{"linux":1}\n')
        git('add', 'daily', cwd=repo)
        git('commit', '-q', '-m', 'data(imap): backup unpushed on linux', cwd=repo)
        code, _, out = self.run_once()
        self.assertEqual(code, 0, out)
        self.assertIn('pushed 1 commit(s)', out)
        self.assertEqual(self.log()[0], 'data(imap): backup unpushed on linux')

    def test_conflicting_remote_batch_retires_clone_and_keeps_commit(self):
        self.batch()
        self.assertEqual(self.run_once()[0], 0)
        path, _ = self.batch('20261126T001529', 'cccccccc')
        hidden = self.root / 'remote.offline'
        self.remote.rename(hidden)
        self.assertEqual(self.run_once()[0], 1)   # 斷網：本機 commit 留著
        hidden.rename(self.remote)
        other = self.root / 'other'
        git('clone', '-q', '--branch', 'data/imap-daily', str(self.remote), str(other))
        target = other / 'ledger' / path.name / 'manifest.json'
        target.parent.mkdir(parents=True)
        target.write_text('{"different":1}')
        git('add', 'ledger', cwd=other)
        git('commit', '-q', '-m', 'someone else', cwd=other)
        git('push', '-q', 'origin', 'data/imap-daily', cwd=other)
        code, last, out = self.run_once()
        self.assertEqual(code, 1)
        self.assertTrue(last['reasonCode'].startswith('push_failed:'), last)
        retired = [p for p in self.state.iterdir() if p.name.startswith('repo.retired-')]
        self.assertEqual(len(retired), 1)
        self.assertIn(path.name, git('log', '--format=%s', '-1', cwd=retired[0]).stdout)
        self.assertEqual(self.log()[0], 'someone else')
        self.assertEqual(self.run_once()[1]['reasonCode'], 'push_failed:remote_batch_differs:' + path.name)
        self.assertEqual(self.log()[0], 'someone else')


class PushBoundary(Case):
    """push 只吃本輪 ID 的封存包：舊收據、重放、改過的包、遠端讀回不符都拒。"""

    def test_replay_stale_and_tampered_packages(self):
        path, rows = self.batch()
        first = '20261201T170500+0800-aaaaaaaa'
        config = self.collect(first)
        self.assertEqual(self.push(config, first), 0)
        with self.assertRaisesRegex(RuntimeError, 'replay_refused'):
            self.push(config, first)
        with self.assertRaisesRegex(Exception, 'No such file'):
            self.push(config, '20261201T232000+0800-bbbbbbbb')
        second = '20261202T170500+0800-cccccccc'
        (self.spool / ('run-' + first)).rename(self.spool / ('run-' + second))
        with self.assertRaisesRegex(RuntimeError, 'stale_or_foreign_package'):
            self.push(config, second)
        third = '20261202T232000+0800-dddddddd'
        self.collect(third)
        event = self.spool / ('run-' + third) / 'ledger' / path.name / 'events' / rows[0]['path']
        event.write_bytes(b'{"n":2}')
        with self.assertRaisesRegex(RuntimeError, 'event_hash_or_bytes'):
            self.push(config, third)
        fourth = '20261203T170500+0800-eeeeeeee'
        self.collect(fourth)
        (self.spool / ('run-' + fourth) / 'ledger' / path.name / 'surprise').write_bytes(b'')
        with self.assertRaisesRegex(RuntimeError, 'unexpected_files'):
            self.push(config, fourth)

    def test_partial_collect_is_never_sealed(self):
        self.batch()
        config = self.app.load_config(self.config())
        real = self.app.validate
        self.app.validate = lambda *a: (_ for _ in ()).throw(RuntimeError('boom'))
        with self.assertRaisesRegex(RuntimeError, 'boom'):
            self.collect('20261201T170500+0800-aaaaaaaa')
        self.app.validate = real
        self.assertEqual(self.sealed(), [])
        with self.assertRaisesRegex(Exception, 'No such file'):
            self.push(config, '20261201T170500+0800-aaaaaaaa')

    def test_remote_readback_mismatch(self):
        self.batch()
        run_id = '20261201T170500+0800-aaaaaaaa'
        config = self.collect(run_id)
        real = self.app.Pusher.git

        def fake(pusher, *args, **kwargs):
            result = real(pusher, *args, **kwargs)
            if args[0] == 'ls-remote':
                result.stdout = '0' * 40 + '\trefs/heads/data/imap-daily\n'
            return result
        self.app.Pusher.git = fake
        self.addCleanup(setattr, self.app.Pusher, 'git', real)
        with self.assertRaisesRegex(RuntimeError, 'remote_readback_mismatch'):
            self.push(config, run_id)
        self.assertFalse((self.state / 'receipts' / (run_id + '.json')).exists())

    def test_remote_tree_must_hold_this_run(self):
        self.batch()
        run_id = '20261201T170500+0800-aaaaaaaa'
        config = self.collect(run_id)
        real = self.app.git_blob
        self.app.git_blob = lambda *a: '0' * 40
        self.addCleanup(setattr, self.app, 'git_blob', real)
        with self.assertRaisesRegex(RuntimeError, 'candidate_blob_mismatch'):
            self.push(config, run_id)
        self.assertEqual(self.log(), ['seed'])      # 推之前就擋下，遠端沒動


class M1Destination(Case):
    """審查 major 1：只推固定網址的唯一分支，不經 pushurl／insteadOf，不推 tag。"""

    def carried_clone(self):
        repo = self.state / 'repo'
        git('clone', '-q', '--no-tags', '--single-branch', '--branch', 'data/imap-daily', str(self.remote), str(repo))
        return repo

    def test_pushurl_or_insteadof_clone_is_retired_and_never_used(self):
        evil = self.root / 'evil.git'
        git('init', '-q', '--bare', '-b', 'data/imap-daily', str(evil))
        for key, value in [('remote.origin.pushurl', str(evil)), ('url.' + str(evil) + '.pushInsteadOf', str(self.remote))]:
            with self.subTest(key=key):
                shutil.rmtree(self.state / 'repo', ignore_errors=True)
                for old in self.state.glob('repo.retired-*'):
                    shutil.rmtree(old)
                repo = self.carried_clone()
                git('config', key, value, cwd=repo)
                self.batch('20261125T001529', 'a%07x' % len(key))
                code, _, out = self.run_once()
                self.assertEqual(code, 0, out)
                self.assertIn('clone retired: repo_untrusted:config:local:', out)
                self.assertEqual(len(list(self.state.glob('repo.retired-*'))), 1)   # 原 clone 整份留存
                self.assertEqual(git('for-each-ref', cwd=evil).stdout, '')          # 冒用目的地完全沒收到東西
                shutil.rmtree(self.exports / ('batch-20261125T001529+0800-a%07x' % len(key)))

    def test_any_config_outside_whitelist_or_worktree_scope_retires_clone(self):
        cases = {
            'worktree': (['config', 'core.repositoryformatversion', '1'], ['config', 'extensions.worktreeConfig', 'true'],
                         ['config', '--worktree', 'user.name', 'someone']),
            'include': (['config', 'include.path', 'extra.cfg'],),
            'benign_extra_key': (['config', 'user.name', 'someone'],),
        }
        for label, commands in cases.items():
            with self.subTest(label=label):
                shutil.rmtree(self.state / 'repo', ignore_errors=True)
                repo = self.carried_clone()
                head = git('rev-parse', 'HEAD', cwd=repo).stdout.strip()
                for command in commands:
                    git(*command, cwd=repo)
                why = self.app.Pusher(self.app.load_config(self.config()), '20261201T170500+0800-aaaaaaaa').trust(repo)
                self.assertIsNotNone(why)
                self.assertEqual(git('rev-parse', 'HEAD', cwd=repo).stdout.strip(), head)
        repo = self.state / 'repo'
        shutil.rmtree(repo)
        repo = self.carried_clone()
        self.assertIsNone(self.app.Pusher(self.app.load_config(self.config()), '20261201T170500+0800-aaaaaaaa').trust(repo))

    def test_tags_are_never_pushed(self):
        self.batch()
        self.assertEqual(self.run_once()[0], 0)
        repo = self.state / 'repo'
        git('tag', 'v-local', cwd=repo)
        git('tag', '-a', '-m', 'annotated', 'v-annotated', cwd=repo)
        self.batch('20261126T001529', 'cccccccc')
        code, _, out = self.run_once()
        self.assertEqual(code, 0, out)
        self.assertEqual(git('tag', '-l', cwd=self.remote).stdout, '')
        refs = git('for-each-ref', '--format=%(refname)', cwd=self.remote).stdout.split()
        self.assertEqual(refs, ['refs/heads/data/imap-daily'])

    def test_porcelain_reporting_other_ref_is_refused(self):
        pusher = self.app.Pusher(self.app.load_config(self.config()), '20261201T170500+0800-aaaaaaaa')
        fake = subprocess.CompletedProcess([], 0, 'To x\n*\trefs/tags/v1:refs/tags/v1\t[new tag]\nDone\n', '')
        pusher.git = lambda *a, **k: fake
        with self.assertRaisesRegex(RuntimeError, 'push_ref_unexpected'):
            self.app.push_once(pusher, self.root, '0' * 40)


class M2Preserve(Case):
    """審查 major 2：reset／clean／rebase 之前先保全未推 commit 與未提交內容；保全不了就停。"""

    def dirty_clone(self):
        repo = self.state / 'repo'
        git('clone', '-q', '--no-tags', '--single-branch', '--branch', 'data/imap-daily', str(self.remote), str(repo))
        (repo / 'notes.md').write_text('local unpushed\n')
        git('add', 'notes.md', cwd=repo)
        git('commit', '-q', '-m', 'unpushed on linux', cwd=repo)
        (repo / 'README.md').write_text('edited but not committed\n')
        (repo / 'untracked.txt').write_text('untracked\n')
        (repo / '.gitignore').write_text('*.ignored\n')
        (repo / 'x.ignored').write_text('ignored\n')
        (repo / '.git/index.lock').write_text('')
        return repo, git('rev-parse', 'HEAD', cwd=repo).stdout.strip()

    def test_dirty_clone_is_copied_and_head_pinned_before_rewrite(self):
        repo, head = self.dirty_clone()
        self.batch()
        code, last, out = self.run_once()
        self.assertEqual(code, 0, out)
        run_id = last['runId']
        kept = self.state / 'preserved' / (run_id + '-repo')
        self.assertEqual((kept / 'README.md').read_text(), 'edited but not committed\n')
        self.assertEqual((kept / 'untracked.txt').read_text(), 'untracked\n')
        self.assertEqual((kept / 'x.ignored').read_text(), 'ignored\n')
        self.assertTrue((kept / '.git/index.lock').exists())
        self.assertEqual(git('rev-parse', f'refs/jcv-preserve/{run_id}-0', cwd=repo).stdout.strip(), head)
        receipt = json.loads((self.state / 'receipts' / (run_id + '.json')).read_bytes())
        self.assertEqual(receipt['preserved'][0], {'ref': f'refs/jcv-preserve/{run_id}-0', 'commit': head})
        self.assertNotIn('refs/jcv-preserve', git('for-each-ref', cwd=self.remote).stdout)   # 保全 ref 不推

    def test_assume_unchanged_edit_is_still_preserved(self):
        self.batch()
        self.assertEqual(self.run_once()[0], 0)
        repo = self.state / 'repo'
        (repo / 'README.md').write_text('hidden local edit\n')
        for flag in ['--assume-unchanged', '--skip-worktree']:
            git('update-index', flag, 'README.md', cwd=repo)
            self.assertEqual(git('status', '--porcelain', cwd=repo).stdout, '')      # git status 看不到
            git('update-index', flag.replace('--', '--no-'), 'README.md', cwd=repo)
        git('update-index', '--assume-unchanged', 'README.md', cwd=repo)
        code, last, out = self.run_once()
        self.assertEqual(code, 0, out)
        kept = self.state / 'preserved' / (last['runId'] + '-repo')
        self.assertIn('worktree_differs', out)
        self.assertEqual((kept / 'README.md').read_text(), 'hidden local edit\n')

    def test_owner_exec_bit_change_is_preserved(self):
        self.batch()
        self.assertEqual(self.run_once()[0], 0)
        repo = self.state / 'repo'
        tool = repo / 'tool.sh'
        tool.write_text('#!/bin/sh\n')
        tool.chmod(0o755)
        git('add', 'tool.sh', cwd=repo)
        git('commit', '-q', '-m', 'exec file', cwd=repo)
        git('push', '-q', 'origin', 'HEAD:data/imap-daily', cwd=repo)
        git('fetch', '-q', 'origin', cwd=repo)
        tool.chmod(0o655)                                # 只拿掉擁有者 x，群組／其他人仍有 x
        self.assertIn('tool.sh', git('status', '--porcelain', cwd=repo).stdout)   # Git 認為 mode 已變
        code, last, out = self.run_once()
        self.assertEqual(code, 0, out)
        self.assertIn('worktree_differs', out)
        kept = self.state / 'preserved' / (last['runId'] + '-repo') / 'tool.sh'
        self.assertEqual(stat.S_IMODE(kept.lstat().st_mode), 0o655)

    def test_clean_clone_is_not_copied(self):
        self.batch()
        self.assertEqual(self.run_once()[0], 0)
        code, last, out = self.run_once()
        self.assertEqual(code, 0, out)
        self.assertFalse((self.state / 'preserved' / (last['runId'] + '-repo')).exists())
        self.assertIn(f'preserved refs/jcv-preserve/{last["runId"]}-0', out)

    def test_equivalent_commit_dropped_by_rebase_stays_pinned(self):
        self.batch()
        self.assertEqual(self.run_once()[0], 0)
        repo = self.state / 'repo'
        (repo / 'same.txt').write_text('same\n')
        git('add', 'same.txt', cwd=repo)
        git('commit', '-q', '-m', 'local copy', cwd=repo)
        local = git('rev-parse', 'HEAD', cwd=repo).stdout.strip()
        other = self.root / 'other'
        git('clone', '-q', '--branch', 'data/imap-daily', str(self.remote), str(other))
        (other / 'same.txt').write_text('same\n')
        git('add', 'same.txt', cwd=other)
        git('commit', '-q', '-m', 'remote copy', cwd=other)
        git('push', '-q', 'origin', 'data/imap-daily', cwd=other)
        code, last, out = self.run_once()
        self.assertEqual(code, 0, out)
        self.assertNotIn('local copy', self.log())                     # rebase 略過了等效提交
        self.assertEqual(git('rev-parse', f'refs/jcv-preserve/{last["runId"]}-0', cwd=repo).stdout.strip(), local)
        self.assertEqual(git('log', '-1', '--format=%s', local, cwd=repo).stdout.strip(), 'local copy')

    def test_preserve_failure_stops_before_any_rewrite(self):
        from unittest import mock
        repo, head = self.dirty_clone()
        self.batch()
        run_id = '20261201T170500+0800-aaaaaaaa'
        config = self.collect(run_id)
        with mock.patch.object(self.app.shutil, 'copytree', side_effect=OSError(28, 'No space left on device')):
            with self.assertRaisesRegex(RuntimeError, 'preserve_failed'):
                self.push(config, run_id)
        self.assertEqual(git('rev-parse', 'HEAD', cwd=repo).stdout.strip(), head)
        self.assertEqual((repo / 'README.md').read_text(), 'edited but not committed\n')
        self.assertTrue((repo / 'untracked.txt').exists() and (repo / 'x.ignored').exists())
        self.assertTrue((repo / '.git/index.lock').exists())
        self.assertEqual(self.log(), ['seed'])


class M3CandidateBlob(Case):
    """審查 major 3：每次推之前先核候選 commit 的 blob；Git attributes 不得改動位元。"""

    def test_candidate_mismatch_blocks_every_push_attempt(self):
        self.batch()
        run_id = '20261201T170500+0800-aaaaaaaa'
        config = self.collect(run_id)
        pushes = []
        real_push_once = self.app.push_once
        self.app.push_once = lambda *a: pushes.append(a) or real_push_once(*a)
        self.addCleanup(setattr, self.app, 'push_once', real_push_once)
        real = self.app.git_blob
        self.app.git_blob = lambda *a: '0' * 40
        self.addCleanup(setattr, self.app, 'git_blob', real)
        with self.assertRaisesRegex(RuntimeError, 'candidate_blob_mismatch'):
            self.push(config, run_id)
        self.assertEqual((pushes, self.log()), ([], ['seed']))

    def test_retry_candidate_is_verified_again(self):
        self.batch()
        run_id = '20261201T170500+0800-aaaaaaaa'
        config = self.collect(run_id)
        calls = []
        real_verify, real_push_once = self.app.verify_tree, self.app.push_once
        self.app.verify_tree = lambda *a: calls.append(('verify', a[2], a[4])) or real_verify(*a)

        def flaky(pusher, repo, head):
            calls.append(('push', head))
            if len([c for c in calls if c[0] == 'push']) == 1:
                return subprocess.CompletedProcess([], 1, '', 'rejected')
            return real_push_once(pusher, repo, head)
        self.app.push_once = flaky
        self.app.time.sleep = lambda _: None
        self.addCleanup(setattr, self.app, 'verify_tree', real_verify)
        self.addCleanup(setattr, self.app, 'push_once', real_push_once)
        self.assertEqual(self.push(config, run_id), 0)
        kinds = [(c[0], c[2]) if c[0] == 'verify' else ('push',) for c in calls]
        self.assertEqual(kinds, [('verify', 'candidate'), ('push',), ('verify', 'candidate'), ('push',), ('verify', 'remote')])

    def crlf_batch_under_remote_attributes(self):
        other = self.root / 'other'
        git('clone', '-q', '--branch', 'data/imap-daily', str(self.remote), str(other))
        (other / '.gitattributes').write_text('* text eol=lf\n')
        git('add', '.gitattributes', cwd=other)
        git('commit', '-q', '-m', 'attributes', cwd=other)
        git('push', '-q', 'origin', 'data/imap-daily', cwd=other)
        path, _ = self.batch(events=())
        raw = b'{"crlf":1}\r\n'
        name = path / 'events/daily' / (sha(raw) + '.json')
        name.parent.mkdir(mode=0o700, exist_ok=True)
        name.write_bytes(raw)
        name.chmod(0o600)
        manifest = json.dumps({'schema': 'imap.ledger-export/v1', 'date': '2026-11-25',
                               'files': [{'path': 'daily/' + name.name, 'sha256': sha(raw), 'bytes': len(raw)}]}).encode()
        (path / 'manifest.json').write_bytes(manifest)
        (path / 'receipt.json').write_text(json.dumps({'manifestSha256': sha(manifest), 'eventCount': 1,
                                                       'bytes': len(raw), 'sourceStable': True}))
        return path, name, raw

    def test_replace_refs_retire_carried_clone(self):
        self.batch()
        self.assertEqual(self.run_once()[0], 0)
        repo = self.state / 'repo'
        readme = git('rev-parse', 'HEAD:README.md', cwd=repo).stdout.strip()
        other = subprocess.run(['git', 'hash-object', '-w', '--stdin'], input='other\n', cwd=repo, capture_output=True,
                               text=True, check=True).stdout.strip()
        git('replace', readme, other, cwd=repo)
        self.batch('20261126T001529', 'cccccccc')
        code, _, out = self.run_once()
        self.assertEqual(code, 0, out)
        self.assertIn('clone retired: repo_untrusted:replace_refs', out)
        self.assertEqual(self.show('README.md'), b'seed\n')
        self.assertNotIn('refs/replace', git('for-each-ref', cwd=self.remote).stdout)

    def test_replace_ref_appearing_before_push_blocks_push(self):
        self.batch()
        run_id = '20261201T170500+0800-aaaaaaaa'
        config = self.collect(run_id)
        real = self.app.publish

        def sneaky(pusher, repo, expected, attempts=3):
            blob = git('rev-parse', 'HEAD:README.md', cwd=repo).stdout.strip()
            other = subprocess.run(['git', 'hash-object', '-w', '--stdin'], input='x\n', cwd=repo,
                                   capture_output=True, text=True, check=True).stdout.strip()
            git('replace', blob, other, cwd=repo)
            return real(pusher, repo, expected, attempts)
        self.app.publish = sneaky
        self.addCleanup(setattr, self.app, 'publish', real)
        with self.assertRaisesRegex(RuntimeError, 'repo_untrusted_before_push:replace_refs'):
            self.push(config, run_id)
        self.assertEqual(self.log(), ['seed'])

    def test_git_reads_original_objects(self):
        pusher = self.app.Pusher(self.app.load_config(self.config()), '20261201T170500+0800-aaaaaaaa')
        self.assertEqual(pusher.env['GIT_NO_REPLACE_OBJECTS'], '1')

    def test_remote_gitattributes_cannot_convert_bytes(self):
        path, name, raw = self.crlf_batch_under_remote_attributes()
        code, _, out = self.run_once()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.show(f'ledger/{path.name}/events/daily/{name.name}'), raw)

    def test_without_neutral_attributes_conversion_is_caught_before_push(self):
        path, name, raw = self.crlf_batch_under_remote_attributes()
        self.app.ATTRIBUTES = '* -merge\n'          # 拿掉中和設定，模擬 attributes 真的轉換了位元
        run_id = '20261201T170500+0800-aaaaaaaa'
        config = self.collect(run_id)
        before = self.log()
        with self.assertRaisesRegex(RuntimeError, 'candidate_blob_mismatch'):
            self.push(config, run_id)
        self.assertEqual(self.log(), before)


class M4Gate(Case):
    """審查 major 4：只准持鎖中的當輪 run、在 collect 成功後觸發 push；舊包與重放都拒。"""

    def test_standalone_or_foreign_push_is_refused(self):
        self.batch()
        run_id = '20261201T170500+0800-aaaaaaaa'
        config = self.collect(run_id)
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, 'run_lock_not_held'):
                self.app.push(config, run_id)                       # 沒有持鎖的 run
        for gate, code in [(('20261202T170500+0800-bbbbbbbb', 'push'), 'run_gate_mismatch'),   # 閘門指名別輪
                           ((run_id, 'collect'), 'run_gate_mismatch')]:                         # collect 還沒成功
            with self.assertRaisesRegex(RuntimeError, code):
                self.push(config, run_id, gate=gate)
        with self.hold(run_id, 'push', pid=1), self.assertRaisesRegex(RuntimeError, 'run_gate_mismatch'):
            self.app.push(config, run_id)                           # 不是 run 這個父程序啟動的
        self.assertFalse((self.state / 'claims' / run_id).exists())
        self.assertEqual(self.log(), ['seed'])

    def test_old_unclaimed_package_cannot_ride_a_new_run(self):
        self.batch()
        old = '20261201T170500+0800-aaaaaaaa'
        config = self.collect(old)
        new = '20261201T232000+0800-bbbbbbbb'
        with self.assertRaisesRegex(RuntimeError, 'run_gate_mismatch'):
            self.push(config, old, gate=(new, 'push'))
        self.assertEqual(self.log(), ['seed'])

    def test_cli_entries_refuse_without_run(self):
        self.batch()
        config = self.config()
        for kind in ['collect', 'push']:
            result = subprocess.run([self.app.PYTHON, '-IB', str(self.program), kind, '--config', str(config),
                                     '--run', '20261201T170500+0800-aaaaaaaa'], capture_output=True, text=True)
            self.assertEqual(json.loads(result.stdout.splitlines()[-1])['reasonCode'], 'run_lock_not_held')
        self.assertEqual((self.sealed(), self.log()), ([], ['seed']))

    def test_run_finishes_with_gate_removed(self):
        self.batch()
        self.assertEqual(self.run_once()[0], 0)
        self.assertFalse((self.root / 'lock/run.lock.gate').exists())


class M5Timeout(Case):
    """審查 major 5：整個 process group（含 git／ssh 孫程序）確認結束才放鎖；確認不了就持鎖等；
    標記先寫才送 go，寫不進去就不讓子程序動。"""

    def spawn(self, argv, timeout=30):
        marker = self.root / 'active'
        return self.app.spawn(argv, {'PATH': '/usr/bin:/bin'}, timeout, marker, {'phase': 'test'}), marker

    def test_timeout_kills_grandchildren_and_clears_marker(self):
        (code, out, err, timed, pgid), marker = self.spawn(['/bin/sh', '-c', 'sleep 60 & echo $!; wait'], timeout=1)
        self.assertEqual((code, timed), (124, True))
        with self.assertRaises(ProcessLookupError):
            os.kill(int(out.split()[0]), 0)
        self.assertFalse(self.app.group_alive(pgid))
        self.assertFalse(marker.exists())

    def test_lingering_grandchild_after_normal_exit_is_stopped(self):
        (code, out, err, timed, pgid), _ = self.spawn(
            ['/bin/sh', '-c', 'trap "" TERM; (trap "" TERM; sleep 60) </dev/null >/dev/null 2>&1 & echo $!'])
        self.assertEqual((code, timed), (0, False))
        with self.assertRaises(ProcessLookupError):
            os.kill(int(out.split()[0]), 0)

    def test_unconfirmed_stop_keeps_lock_until_group_is_gone(self):
        self.batch()
        real_alive, real_sleep = self.app.group_alive, self.app.time.sleep
        state = {'pgid': None, 'checks': 0, 'lock_held_while_waiting': []}

        def alive(pgid):
            if real_alive(pgid):
                return True
            if state['checks'] < 4:                    # 假裝前幾次都確認不了
                state['checks'] += 1
                fd = os.open(self.root / 'lock/run.lock', os.O_RDONLY)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    state['lock_held_while_waiting'].append(False)
                except BlockingIOError:
                    state['lock_held_while_waiting'].append(True)
                finally:
                    os.close(fd)
                return True
            return False
        real_stop = self.app.stop_group
        self.app.stop_group = lambda proc, **k: (real_stop(proc), False)[1]   # 真的停了，但回報「確認不了」
        self.addCleanup(setattr, self.app, 'stop_group', real_stop)
        self.app.group_alive = alive
        self.app.time.sleep = lambda _: None
        self.addCleanup(setattr, self.app, 'group_alive', real_alive)
        self.addCleanup(setattr, self.app.time, 'sleep', real_sleep)
        code, last, out = self.run_once()
        self.assertEqual((code, last['status']), (0, 'RUN_OK'), out)
        self.assertIn('writer_still_running', out)
        self.assertIn('writer_stopped', out)
        self.assertEqual(state['lock_held_while_waiting'], [True] * 4)

    def test_marker_write_failure_never_lets_child_start(self):
        flag = self.root / 'started'
        real = self.app.write_replace
        calls = {'n': 0}

        def failing(path, raw):
            calls['n'] += 1
            if calls['n'] == 2:                          # 啟動後寫 pgid 失敗
                raise OSError(28, 'No space left on device')
            return real(path, raw)
        self.app.write_replace = failing
        self.addCleanup(setattr, self.app, 'write_replace', real)
        with self.assertRaisesRegex(RuntimeError, 'writer_marker_failed'):
            self.spawn(['/bin/sh', '-c', f'read go; echo started > {flag}'])
        time.sleep(0.3)
        self.assertFalse(flag.exists())
        calls['n'] = 0
        self.app.write_replace = lambda path, raw: (_ for _ in ()).throw(OSError(28, 'No space left on device'))
        with self.assertRaises(OSError):                 # 連「即將啟動」標記都寫不進去：根本不啟動
            self.spawn(['/bin/sh', '-c', f'echo started > {flag}'])
        self.assertFalse(flag.exists())

    def marker_write_fails_once(self):
        real = self.app.write_replace
        calls = {'n': 0}

        def failing(path, raw):
            if path.name == 'run.lock.active':
                calls['n'] += 1
                if calls['n'] == 2:                      # 啟動後寫 pgid 那一次失敗
                    raise OSError(28, 'No space left on device')
            return real(path, raw)
        self.app.write_replace = failing
        self.addCleanup(setattr, self.app, 'write_replace', real)
        return real

    def test_pgid_write_failure_clears_own_marker_and_next_run_recovers(self):
        self.batch()
        real = self.marker_write_fails_once()
        code, last, out = self.run_once()
        self.assertEqual(last['reasonCode'], 'writer_marker_failed', out)
        self.assertIn('"markerCleared": true', out)
        self.assertIn('"groupStopped": true', out)
        self.assertFalse((self.root / 'lock/run.lock.active').exists())
        self.assertEqual((self.sealed(), self.log()), ([], ['seed']))   # 子程序沒開始，沒收集、沒推
        self.app.write_replace = real                   # 「補足空間」
        code, last, out = self.run_once()
        self.assertEqual((code, last['status']), (0, 'RUN_OK'), out)

    def test_pgid_write_failure_keeps_blocking_when_marker_cannot_be_removed(self):
        from unittest import mock
        self.batch()
        real = self.marker_write_fails_once()
        marker = self.root / 'lock/run.lock.active'
        real_unlink = Path.unlink

        def no_unlink(path, *args, **kwargs):
            if path == marker:
                raise PermissionError(1, 'Operation not permitted')
            return real_unlink(path, *args, **kwargs)
        with mock.patch.object(Path, 'unlink', no_unlink):
            code, last, out = self.run_once()
        self.assertEqual(last['reasonCode'], 'writer_marker_failed')
        self.assertIn('"markerCleared": false', out)
        self.assertEqual(json.loads(marker.read_text())['pgid'], None)
        self.app.write_replace = real
        for _ in range(2):                               # 刪不掉就一直擋，不自動放行
            self.assertEqual(self.run_once()[1]['reasonCode'], 'previous_writer_unconfirmed')
        self.assertEqual((self.sealed(), self.log()), ([], ['seed']))

    def test_marker_with_other_content_is_never_removed(self):
        marker = self.root / 'm.json'
        marker.write_text(json.dumps({'phase': 'push', 'runId': 'other', 'nonce': 'n2', 'pgid': None}))
        mine = {'phase': 'push', 'runId': 'mine', 'nonce': 'n1', 'pgid': None}
        self.assertFalse(self.app.remove_own_marker(marker, [mine]))
        self.assertTrue(marker.exists())
        marker.write_text(json.dumps(mine))
        self.assertTrue(self.app.remove_own_marker(marker, [mine]))
        self.assertFalse(marker.exists())

    def test_legacy_unsafe_marker_always_blocks(self):
        self.batch()
        (self.root / 'lock').mkdir(mode=0o700, exist_ok=True)
        legacy = self.root / 'lock/run.lock.unsafe'
        for content in [json.dumps({'pgid': 999999, 'phase': 'push', 'runId': 'old'}), 'garbage']:
            legacy.write_text(content)                   # 即使 pgid 已不存在或內容讀不懂，也不自動清
            for _ in range(2):
                self.assertEqual(self.run_once()[1]['reasonCode'], 'previous_writer_unconfirmed:legacy_unsafe_marker')
            self.assertTrue(legacy.exists())
        self.assertEqual((self.sealed(), self.log()), ([], ['seed']))
        legacy.rename(self.root / 'lock/run.lock.unsafe.cleared-by-ha')   # 照卡上的復原程序人工處理後
        self.assertEqual(self.run_once()[1]['status'], 'RUN_OK')

    def test_marker_from_killed_run_blocks_until_group_gone(self):
        self.batch()
        (self.root / 'lock').mkdir(mode=0o700, exist_ok=True)
        sleeper = subprocess.Popen(['/bin/sleep', '60'], start_new_session=True)
        self.addCleanup(lambda: (sleeper.kill(), sleeper.wait()))
        marker = self.root / 'lock/run.lock.active'
        marker.write_text(json.dumps({'phase': 'push', 'runId': 'x', 'pgid': sleeper.pid}))
        self.assertEqual(self.run_once()[1]['reasonCode'], 'previous_writer_unconfirmed')
        marker.write_text(json.dumps({'phase': 'push', 'runId': 'x', 'pgid': None}))   # run 在寫 pgid 前就被殺
        self.assertEqual(self.run_once()[1]['reasonCode'], 'previous_writer_unconfirmed')
        self.assertEqual((self.sealed(), self.log()), ([], ['seed']))
        marker.write_text(json.dumps({'phase': 'push', 'runId': 'x', 'pgid': sleeper.pid}))
        sleeper.kill()
        sleeper.wait()
        code, last, out = self.run_once()
        self.assertEqual((code, last['status']), (0, 'RUN_OK'), out)
        self.assertIn('previous_writer_stopped', out)
        self.assertFalse(marker.exists())


class Audit(Case):
    def test_reports_exported_set_and_big_events(self):
        big, rows = self.batch('20261128T002600', 'e903812f', events=({'k': 1},), big=BIG)
        self.batch()
        (self.ledger / 'daily' / ('f' * 64 + '.json')).write_bytes(b'{}')
        code, report, out = self.run_app('audit', '--config', str(self.config()))
        self.assertEqual((code, report['status']), (0, 'PASS'), out)
        self.assertEqual((report['batches'], report['exportedEvents'], report['ledgerEventsNotYetExported']), (2, 3, 1))
        self.assertEqual(report['eventsOverLinux16MiB'], [{'batch': big.name, 'path': rows[1]['path'],
                                                     'sha256': rows[1]['sha256'], 'bytes': BIG}])
        self.assertEqual(report['lastBatch'], 'batch-20261128T002600+0800-e903812f')

    def test_missing_or_changed_ledger_source_and_double_export_fail(self):
        _, rows = self.batch()
        source = self.ledger / rows[0]['path']
        source.unlink()
        report = self.run_app('audit', '--config', str(self.config()))[1]
        self.assertEqual(report['problems'], [{'reason': 'source_event_disappeared', 'count': 1}])
        source.write_bytes(b'{"changed":1}')
        report = self.run_app('audit', '--config', str(self.config()))[1]
        self.assertEqual(report['problems'], [{'reason': 'ledger_hash_mismatch', 'count': 1}])
        source.write_bytes(b'{"n": 1}')
        self.batch('20261126T001529', 'dddddddd')
        report = self.run_app('audit', '--config', str(self.config()))[1]
        self.assertEqual(report['status'], 'FAIL')
        self.assertTrue(report['problems'][0]['reason'].startswith('exported_twice:'))


class SameUser(Case):
    """一般帳號版：拒絕 root；程式、設定、spool、state 都要是本人擁有且別人不能寫。"""

    def test_root_is_refused(self):
        from unittest import mock
        with mock.patch.object(self.app.os, 'geteuid', return_value=0):
            self.assertEqual(self.run_once()[1]['reasonCode'], 'root_refused')
        self.assertEqual(self.sealed(), [])

    def test_writable_config_or_program_is_refused(self):
        config = self.config()
        config.chmod(0o666)
        self.assertEqual(self.run_app('run', '--config', str(config))[1]['reasonCode'], 'program_or_config_not_private')
        config.chmod(0o644)
        self.program.chmod(0o664)
        self.assertEqual(self.run_once()[1]['reasonCode'], 'program_or_config_not_private')
        self.program.chmod(0o644)
        self.spool.chmod(0o750)
        self.assertEqual(self.run_once()[1]['reasonCode'], 'spool_owner_or_mode')
        self.assertEqual(self.log(), ['seed'])

    def test_children_run_without_account_switch(self):
        from unittest import mock
        config = self.app.load_config(self.config())
        seen = []

        def fake_spawn(argv, env, timeout, marker, info):
            seen.append((argv, env))
            return 0, '', '', False, 1
        with mock.patch.object(self.app, 'spawn', side_effect=fake_spawn):
            self.app.child('collect', config, self.root / 'config.json', '20261201T170500+0800-aaaaaaaa')
            self.app.child('push', config, self.root / 'config.json', '20261201T170500+0800-aaaaaaaa')
        for argv, env in seen:
            self.assertNotIn('sudo', ' '.join(argv))
        if DARWIN:
            self.assertIn('(deny network*)', seen[0][0][2])
            self.assertNotIn('(deny network*)', seen[1][0][2])


class SshCommand(Case):
    RUN_ID = '20261201T170500+0800-aaaaaaaa'

    def pusher(self, folder_name):
        folder = self.root / folder_name
        folder.mkdir()
        (folder / 'deploy_key').write_text('')
        (folder / 'known_hosts').write_text('')
        config = self.app.load_config(self.config(key=str(folder / 'deploy_key'),
                                                  knownHosts=str(folder / 'known_hosts')))
        return folder, self.app.Pusher(config, self.RUN_ID).env['GIT_SSH_COMMAND']

    def test_paths_with_spaces_stay_one_argument(self):
        import shlex
        folder, command = self.pusher('Application Support')
        argv = shlex.split(command)
        self.assertEqual(argv[:4], ['/usr/bin/ssh', '-F', '/dev/null', '-i'])
        self.assertEqual(argv[4], str(folder / 'deploy_key'))
        self.assertIn('UserKnownHostsFile="' + str(folder / 'known_hosts') + '"', argv)

    def resolved(self, command):
        """跟 git 一樣經 /bin/sh 展開 GIT_SSH_COMMAND，再用 `ssh -G` 離線印出 OpenSSH 解析後的設定（不連線）。"""
        result = subprocess.run(['/bin/sh', '-c', command + ' -G "$@"', 'sh', 'git@github.com'],
                                capture_output=True, text=True, timeout=30,
                                env={'PATH': '/usr/bin:/bin', 'HOME': str(self.root / 'nohome'), 'LANG': 'C'})
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        return lines, {line.split(' ', 1)[0]: line.split(' ', 1)[1] for line in lines if ' ' in line}

    @unittest.skipUnless(os.access('/usr/bin/ssh', os.X_OK), 'no /usr/bin/ssh')
    def test_openssh_keeps_known_hosts_one_file(self):
        # 雙空格是關鍵：`ssh -G` 會用單一空格把多檔清單接回來，單空格案例看不出被拆檔；
        # 舊寫法下 OpenSSH 會把「A  B」拆成兩檔，印出來縮成一格。
        for name in ['plain', 'Application Support', 'Application  Support', 'trailing space ']:
            with self.subTest(name=name):
                folder, command = self.pusher(name)
                lines, options = self.resolved(command)
                self.assertIn('userknownhostsfile ' + str(folder / 'known_hosts'), lines)
                self.assertEqual(options['userknownhostsfile'], str(folder / 'known_hosts'))
                self.assertEqual(options['globalknownhostsfile'], '/dev/null')
                self.assertEqual(options['stricthostkeychecking'], 'true')
                self.assertEqual(options['updatehostkeys'], 'false')
                self.assertEqual(options['batchmode'], 'yes')
                self.assertIn('identityfile ' + str(folder / 'deploy_key'), lines)
                self.assertEqual([l for l in lines if l.startswith('identityfile ')],
                                 ['identityfile ' + str(folder / 'deploy_key')])

    @unittest.skipUnless(os.access('/usr/bin/ssh', os.X_OK), 'no /usr/bin/ssh')
    def test_regression_unquoted_value_splits(self):
        """證明測試抓得到 OPS-52：只做 shell 層引號時，OpenSSH 會把雙空格路徑拆掉。"""
        import shlex
        folder, command = self.pusher('Application  Support')
        known = str(folder / 'known_hosts')
        old = command.replace(shlex.quote('UserKnownHostsFile="' + known + '"'),
                              shlex.quote('UserKnownHostsFile=' + known))
        self.assertNotEqual(old, command)
        self.assertNotEqual(self.resolved(old)[1]['userknownhostsfile'], known)

    def test_unsupported_path_characters_stop(self):
        for char in ['"', "'", '\\', '%', '~', ',', '#', '=', '$', '`', '\n', '\t']:
            with self.subTest(char=char):
                bad = str(self.root / ('Application' + char + 'Support') / 'known_hosts')
                self.assertEqual(self.run_app('audit', '--config', str(self.config(knownHosts=bad)))[1]['reasonCode'],
                                 'config_path_knownHosts')
                config = self.app.load_config(self.config())
                config['knownHosts'] = self.app.Path(bad)
                with self.assertRaisesRegex(RuntimeError, '^config_path_knownHosts$'):
                    self.app.Pusher(config, self.RUN_ID)
        config = self.app.load_config(self.config())
        config['knownHosts'] = self.app.Path('known_hosts')
        with self.assertRaisesRegex(RuntimeError, '^config_path_knownHosts$'):
            self.app.Pusher(config, self.RUN_ID)


class Platform(Case):
    def test_rename_new_never_clobbers(self):
        (self.root / 'a').mkdir()
        (self.root / 'b').mkdir()
        with self.assertRaises(FileExistsError):
            self.app.rename_new(self.root / 'a', self.root / 'b')
        (self.root / 'b').rmdir()
        self.app.rename_new(self.root / 'a', self.root / 'b')
        self.assertTrue((self.root / 'b').is_dir())

    @unittest.skipUnless(DARWIN, 'sandbox-exec 只在 macOS')
    def test_sandbox_profiles(self):
        config = self.app.load_config(self.config())
        (self.exports / 'x').write_text('x')
        (self.state / 'y').write_text('y')
        probe = ('import socket,sys\n'
                 'def can(f):\n'
                 '    try:\n        f(); return 1\n    except OSError:\n        return 0\n'
                 'net=int(socket.socket().connect_ex(("127.0.0.1", 1)) != 1)\n'
                 'print(net, can(lambda: open(sys.argv[1]).read()), can(lambda: open(sys.argv[2]).read()),'
                 ' can(lambda: open(sys.argv[3] + "/w", "w").write("1")), can(lambda: open(sys.argv[4] + "/w", "w").write("1")))\n')
        def check(kind):
            return subprocess.run(['/usr/bin/sandbox-exec', '-p', self.app.profile(kind, config), self.app.PYTHON, '-IB',
                                   '-c', probe, str(self.exports / 'x'), str(self.state / 'y'), str(self.spool),
                                   str(self.state)], capture_output=True, text=True, check=True).stdout.split()
        # 欄位：網路、讀匯出、讀 state、寫 spool、寫 state
        self.assertEqual(check('collect'), ['0', '1', '0', '1', '0'])
        self.assertEqual(check('push')[1:], ['0', '1', '0', '1'])
        current, older = self.spool / 'run-20261201T170500+0800-aaaaaaaa', self.spool / 'run-20261130T232000+0800-bbbbbbbb'
        for folder in (current, older):
            folder.mkdir()
            (folder / 'collect.json').write_text('{}')
        reader = 'import sys\nfor p in sys.argv[1:]:\n    try:\n        open(p).read(); print(1)\n    except OSError:\n        print(0)\n'
        seen = subprocess.run(['/usr/bin/sandbox-exec', '-p', self.app.profile('push', config, '20261201T170500+0800-aaaaaaaa'),
                               self.app.PYTHON, '-IB', '-c', reader, str(current / 'collect.json'),
                               str(older / 'collect.json')], capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(seen, ['1', '0'])

    @unittest.skipUnless(DARWIN, 'plutil 只在 macOS')
    def test_launchd_plist(self):
        path = HERE / 'macos/tw.jcv.imap-backup.plist'
        subprocess.run(['/usr/bin/plutil', '-lint', str(path)], check=True, capture_output=True)
        plist = plistlib.loads(path.read_bytes())
        self.assertEqual(plist['StartCalendarInterval'], [{'Hour': 17, 'Minute': 5}, {'Hour': 23, 'Minute': 20}])
        runtime = '/Volumes/JCV-Projects/runtime/imap-backup/'
        self.assertEqual(plist['ProgramArguments'], ['/usr/bin/python3', '-IB', runtime + 'macos-backup.py',
                                                     'run', '--config', runtime + 'config.json'])
        self.assertEqual(plist['StandardOutPath'], '/Users/chenkuichen/Library/Logs/jcv-imap-backup/run.log')
        self.assertEqual(plist['StandardErrorPath'], '/Users/chenkuichen/Library/Logs/jcv-imap-backup/run.log')
        self.assertEqual(plist['Umask'], 63)
        self.assertFalse(plist['RunAtLoad'])
        self.assertNotIn('UserName', plist)

    def test_plist_static_fields_everywhere(self):
        plist = plistlib.loads((HERE / 'macos/tw.jcv.imap-backup.plist').read_bytes())
        runtime = '/Volumes/JCV-Projects/runtime/imap-backup/'
        self.assertEqual(plist['Label'], 'tw.jcv.imap-backup')
        self.assertEqual(plist['ProgramArguments'], ['/usr/bin/python3', '-IB', runtime + 'macos-backup.py',
                                                     'run', '--config', runtime + 'config.json'])
        self.assertEqual(plist['StandardOutPath'], '/Users/chenkuichen/Library/Logs/jcv-imap-backup/run.log')
        self.assertEqual(plist['StandardErrorPath'], '/Users/chenkuichen/Library/Logs/jcv-imap-backup/run.log')
        self.assertEqual(plist['Umask'], 63)
        self.assertFalse(plist['RunAtLoad'])
        self.assertNotIn('KeepAlive', plist)

    def test_linux_program_untouched_by_macos_path(self):
        linux = (HERE / 'imap-backup.py').read_text()
        self.assertIn("MAX_FILE, MAX_BATCH, MAX_ENTRIES = 16 * 1024 * 1024, 128 * 1024 * 1024, 40000", linux)
        self.assertEqual((self.app.MAX_FILE, self.app.MAX_BATCH, self.app.MAX_ENTRIES),
                         (64 * 1024 * 1024, 128 * 1024 * 1024, 40000))


class RuntimeLayout(Case):
    """W2-3b：模擬 /Volumes/JCV-Projects/runtime/imap-backup/ 與 /Volumes/jcv-imap-recovery 雙卷配置。"""

    def setUp(self):
        super().setUp()
        self.volumes = self.root / 'Volumes'
        self.projects_vol = self.volumes / 'JCV-Projects'
        self.recovery_vol = self.volumes / 'jcv-imap-recovery'
        self.projects_uuid = 'AAAAAAAA-BBBB-CCCC-DDDD-111111111111'
        self.recovery_uuid = '22222222-3333-4444-5555-666666666666'
        self.runtime_dir = self.projects_vol / 'runtime/imap-backup'
        self.runtime_keys = self.runtime_dir / 'keys'
        work = self.recovery_vol / 'jcv-imap-daily.zP1JmqJl'
        self.data = work / 'var/lib/jcv-imap'
        self.exports = self.data / 'ledger-exports'
        self.ledger = self.data / 'prediction-ledger'
        self.state = work / 'var/lib/jcv-imap-backup'
        self.spool = work / 'macos-spool'
        for path in [self.projects_vol, self.projects_vol / 'runtime', self.runtime_dir, self.runtime_keys,
                     self.recovery_vol, work, self.data, self.exports, self.ledger, self.state, self.spool]:
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o700)
        self.rt_program = self.runtime_dir / 'macos-backup.py'
        self.rt_program.write_text(self.program.read_text())
        self.rt_program.chmod(0o644)
        self.rt_key = self.runtime_keys / 'deploy_key'
        self.rt_key.write_bytes(b'not a key\n')
        self.rt_key.chmod(0o600)
        self.rt_known = self.runtime_dir / 'known_hosts'
        self.rt_known.write_text((HERE / 'known_hosts.github').read_text())
        self.rt_known.chmod(0o644)
        self.rt_lock = self.runtime_dir / 'run.lock'
        self.rt_config_path = self.runtime_dir / 'config.json'

        self.rt_app = load(self.rt_program, 'macos_backup_runtime')
        self.rt_app.PYTHON = self.app.PYTHON
        self.rt_app.REQUIRE_DARWIN = False
        self.rt_app.taipei = lambda: True
        self.rt_app.VOLUMES_ROOT = self.volumes
        self.rt_app.DEFAULT_RUNTIME_DIR = self.runtime_dir
        self.rt_app.DEFAULT_CONFIG = self.rt_config_path
        self.mount_map = {self.projects_vol: self.projects_uuid, self.recovery_vol: self.recovery_uuid}
        self.rt_app.is_mount = lambda path: Path(path) in self.mount_map
        self.rt_app.volume_info = lambda path: {'MountPoint': str(path), 'VolumeUUID': self.mount_map[Path(path)]}

    def rt_config(self, **change):
        value = {
            'schema': 'jcv.imap-backup-macos/v1',
            'exports': str(self.exports),
            'data': str(self.data),
            'ledger': str(self.ledger),
            'mounts': [
                {'path': str(self.recovery_vol), 'volumeUUID': self.recovery_uuid},
                {'path': str(self.projects_vol), 'volumeUUID': self.projects_uuid},
            ],
            'spool': str(self.spool),
            'state': str(self.state),
            'lock': str(self.rt_lock),
            'key': str(self.rt_key),
            'knownHosts': str(self.rt_known),
            'remote': str(self.remote),
            'dailyGate': None,
        }
        value.update(change)
        self.rt_config_path.write_text(json.dumps(value, indent=2) + '\n')
        self.rt_config_path.chmod(0o644)
        return self.rt_config_path

    def run_rt(self, *argv, app=None):
        target = self.rt_app if app is None else app
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = target.main(list(argv))
            except Exception as error:
                code, out_reason = 1, target.reason(error)
                print(json.dumps({'status': 'FAILED', 'reasonCode': out_reason}))
        lines = [json.loads(l) for l in out.getvalue().splitlines() if l.startswith('{')]
        return code, lines[-1] if lines else {}, out.getvalue() + err.getvalue()

    def test_runtime_dir_end_to_end_with_two_mounts_and_default_config(self):
        self.batch()
        cfg = self.rt_config()
        for argv in (('check-config', '--config', str(cfg)), ('check-config',)):
            code, payload, out = self.run_rt(*argv)
            self.assertEqual((code, payload.get('status')), (0, 'CONFIG_OK'), out)
            self.assertEqual(payload['keyMode'], '0600')
            self.assertEqual(payload['knownHostsEntries'], 1)
            self.assertEqual(payload['mounts'], [str(self.recovery_vol), str(self.projects_vol)])
            self.assertFalse(self.rt_lock.exists())
        code, report, out = self.run_rt('audit')
        self.assertEqual((code, report.get('status')), (0, 'PASS'), out)
        code, result, out = self.run_rt('run')
        self.assertEqual((code, result.get('status')), (0, 'RUN_OK'), out)
        self.assertTrue(self.rt_lock.exists())
        self.assertIn('remote verified', out)
        receipt = json.loads((self.state / 'receipts' / (result['runId'] + '.json')).read_bytes())
        self.assertEqual(receipt['head'], git('rev-parse', 'data/imap-daily', cwd=self.remote).stdout.strip())

    def test_runtime_paths_on_volumes_require_checked_mount(self):
        self.batch()
        cfg = self.rt_config(mounts=[{'path': str(self.recovery_vol), 'volumeUUID': self.recovery_uuid}])
        for cmd in ('check-config', 'run'):
            code, payload, out = self.run_rt(cmd, '--config', str(cfg))
            self.assertEqual((code, payload.get('reasonCode')), (1, 'path_not_on_checked_mount'), out)
        self.assertFalse(self.rt_lock.exists())

        # '/' 被 canonical 擋下；即使 mounts 列出 VOLUMES_ROOT（如 /Volumes）或其上層目錄（如 self.root），也不得涵蓋 /Volumes/... 下的任何路徑。
        slash_cfg = self.rt_config(mounts=[
            {'path': str(self.recovery_vol), 'volumeUUID': self.recovery_uuid},
            {'path': '/', 'volumeUUID': '00000000-0000-0000-0000-000000000000'},
        ])
        self.assertEqual(self.run_rt('check-config', '--config', str(slash_cfg))[1].get('reasonCode'), 'config_path_mount')

        for ancestor in (self.root, self.volumes):
            with self.subTest(ancestor=str(ancestor)):
                self.mount_map[ancestor] = '00000000-0000-0000-0000-000000000000'
                anc_cfg = self.rt_config(mounts=[
                    {'path': str(self.recovery_vol), 'volumeUUID': self.recovery_uuid},
                    {'path': str(ancestor), 'volumeUUID': '00000000-0000-0000-0000-000000000000'},
                ])
                for cmd in ('check-config', 'run'):
                    code, payload, out = self.run_rt(cmd, '--config', str(anc_cfg))
                    self.assertEqual((code, payload.get('reasonCode')), (1, 'path_not_on_checked_mount'), out)
        self.assertFalse(self.rt_lock.exists())

        # 即使程式與設定、lock 都在內碟，只要 key 或 knownHosts 落在未納管的 /Volumes 卷下也必須拒跑。
        self.app.VOLUMES_ROOT = self.volumes
        self.app.is_mount = lambda path: Path(path) in self.mount_map
        self.app.volume_info = lambda path: {'MountPoint': str(path), 'VolumeUUID': self.mount_map[Path(path)]}
        local_lock = self.root / 'local-lock/run.lock'
        base_local = {
            'schema': 'jcv.imap-backup-macos/v1',
            'exports': str(self.exports),
            'data': str(self.data),
            'ledger': str(self.ledger),
            'mounts': [{'path': str(self.recovery_vol), 'volumeUUID': self.recovery_uuid}],
            'spool': str(self.spool),
            'state': str(self.state),
            'lock': str(local_lock),
            'key': str(self.root / 'keys/deploy_key'),
            'knownHosts': str(self.known_hosts),
            'remote': str(self.remote),
            'dailyGate': None,
        }
        for field, value in (('key', str(self.rt_key)), ('knownHosts', str(self.rt_known))):
            with self.subTest(field=field):
                local_cfg = self.root / f'local-{field}.json'
                payload_cfg = {**base_local, field: value}
                local_cfg.write_text(json.dumps(payload_cfg))
                local_cfg.chmod(0o644)
                for cmd in ('check-config', 'run'):
                    code, result, out = self.run_rt(cmd, '--config', str(local_cfg), app=self.app)
                    self.assertEqual((code, result.get('reasonCode')), (1, 'path_not_on_checked_mount'), out)

        # 獨立驗證 extra_paths=(config_path, program)：所有 config 欄位都安全，僅 config_path 或僅 program 位於未納管卷。
        vol_only_cfg = self.runtime_dir / 'only-cfg.json'
        vol_only_cfg.write_text(json.dumps(base_local))
        vol_only_cfg.chmod(0o644)
        for cmd in ('check-config', 'run'):
            code, result, out = self.run_rt(cmd, '--config', str(vol_only_cfg), app=self.app)
            self.assertEqual((code, result.get('reasonCode')), (1, 'path_not_on_checked_mount'), out)

        local_only_cfg = self.root / 'all-safe-local.json'
        local_only_cfg.write_text(json.dumps(base_local))
        local_only_cfg.chmod(0o644)
        for cmd in ('check-config', 'run'):
            code, result, out = self.run_rt(cmd, '--config', str(local_only_cfg))
            self.assertEqual((code, result.get('reasonCode')), (1, 'path_not_on_checked_mount'), out)

    def test_runtime_mount_missing_or_wrong_uuid_blocks_before_lock_creation(self):
        self.batch()
        nested_lock = self.runtime_dir / 'nested-lock-dir/run.lock'
        cfg = self.rt_config(lock=str(nested_lock))
        self.mount_map.pop(self.projects_vol)
        code, result, out = self.run_rt('run', '--config', str(cfg))
        self.assertEqual((code, result.get('reasonCode')), (1, 'mount_missing'), out)
        self.assertFalse(nested_lock.parent.exists())
        self.assertFalse(nested_lock.exists())

        self.mount_map[self.projects_vol] = '99999999-8888-7777-6666-555555555555'
        code, result, out = self.run_rt('run', '--config', str(cfg))
        self.assertEqual((code, result.get('reasonCode')), (1, 'mount_identity_mismatch'), out)
        self.assertFalse(nested_lock.parent.exists())
        self.assertFalse(nested_lock.exists())

    def test_known_hosts_validation_in_push_and_check_config(self):
        self.batch()
        cfg = self.rt_config()
        invalid_cases = [
            ('empty', '', 0o644),
            ('comments_only', '# comment\n\n   # another\n', 0o644),
            ('too_few_fields', 'github.com ssh-ed25519\n', 0o644),
            ('group_writable', (HERE / 'known_hosts.github').read_text(), 0o664),
            ('missing', None, None),
        ]
        for label, content, mode in invalid_cases:
            with self.subTest(label=label):
                if content is None:
                    self.rt_known.unlink(missing_ok=True)
                else:
                    self.rt_known.write_text(content)
                    self.rt_known.chmod(mode)
                code, chk, out = self.run_rt('check-config', '--config', str(cfg))
                self.assertEqual((code, chk.get('reasonCode')), (1, 'known_hosts_invalid'), out)
                code, run_res, out = self.run_rt('run', '--config', str(cfg))
                self.assertEqual((code, run_res.get('reasonCode')), (1, 'push_failed:known_hosts_invalid'), out)
                self.assertEqual(self.log(), ['seed'])

        self.rt_known.write_text(
            '# GitHub host keys\n\n'
            + (HERE / 'known_hosts.github').read_text().strip()
            + '\nssh.github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl\n'
        )
        self.rt_known.chmod(0o644)
        code, chk, out = self.run_rt('check-config', '--config', str(cfg))
        self.assertEqual((code, chk.get('status'), chk.get('knownHostsEntries')), (0, 'CONFIG_OK', 2), out)

        from unittest import mock
        with mock.patch.object(self.rt_app, 'read_small', side_effect=PermissionError(1, 'Operation not permitted')):
            with self.assertRaises(PermissionError):
                self.rt_app.check_known_hosts(self.rt_known)

    def test_config_rejects_duplicate_mounts_and_key_or_known_hosts_overlap(self):
        dup = self.rt_config(mounts=[
            {'path': str(self.recovery_vol), 'volumeUUID': self.recovery_uuid},
            {'path': str(self.recovery_vol), 'volumeUUID': self.recovery_uuid},
        ])
        self.assertEqual(self.run_rt('check-config', '--config', str(dup))[1]['reasonCode'], 'config_mounts')

        overlaps = {
            'key_in_state': {'key': str(self.state / 'deploy_key')},
            'knownHosts_in_data': {'knownHosts': str(self.data / 'known_hosts')},
            'knownHosts_in_spool': {'knownHosts': str(self.spool / 'known_hosts')},
            'knownHosts_in_state': {'knownHosts': str(self.state / 'known_hosts')},
            'lock_in_key_dir': {'lock': str(self.rt_key)},
            'lock_in_known_hosts': {'lock': str(self.rt_known)},
        }
        for label, change in overlaps.items():
            with self.subTest(label=label):
                cfg = self.rt_config(**change)
                self.assertEqual(self.run_rt('audit', '--config', str(cfg))[1]['reasonCode'], 'config_paths_overlap')

    def test_check_config_rejects_non_0600_deploy_key_and_stays_readonly(self):
        cfg = self.rt_config()
        self.rt_key.chmod(0o644)
        code, res, out = self.run_rt('check-config', '--config', str(cfg))
        self.assertEqual((code, res.get('reasonCode')), (1, 'deploy_key_mode'), out)
        self.assertFalse(self.rt_lock.exists())
        self.assertFalse((self.state / 'claims').exists())
        self.assertFalse((self.state / 'receipts').exists())


class RepoLocation(Case):
    """JO-5：repo 位於 /Volumes/<某卷>/... 底下時，隔離測試不綁 repo 位置，且正式檢查不放寬。"""

    def test_repo_under_volumes_root_still_passes_without_relaxing_mount_check(self):
        from unittest import mock

        fake_volumes = self.root / 'Volumes'
        fake_repo = fake_volumes / 'JCV-Projects' / 'app' / 'jcv-ops' / 'imap-backup'
        fake_repo.mkdir(parents=True)
        shutil.copyfile(HERE / 'macos-backup.py', fake_repo / 'macos-backup.py')
        (fake_repo / 'macos-backup.py').chmod(0o644)
        shutil.copyfile(HERE / 'known_hosts.github', fake_repo / 'known_hosts.github')
        (fake_repo / 'known_hosts.github').chmod(0o644)

        class _Probe(Case):
            def runTest(self):
                pass

        with mock.patch.object(sys.modules[__name__], 'HERE', fake_repo):
            probe = _Probe()
            probe.setUp()
            self.addCleanup(probe.doCleanups)
            probe.app.VOLUMES_ROOT = fake_volumes
            probe.batch()

            cfg_path = probe.config()
            cfg_data = json.loads(cfg_path.read_text())
            self.assertFalse(Path(cfg_data['knownHosts']).is_relative_to(fake_volumes))
            self.assertFalse(probe.program.is_relative_to(fake_volumes))

            code, chk, out = probe.run_app('check-config', '--config', str(cfg_path))
            self.assertEqual((code, chk.get('status')), (0, 'CONFIG_OK'), out)
            code, res, out = probe.run_once()
            self.assertEqual((code, res.get('status')), (0, 'RUN_OK'), out)

            # 負面驗證：設定若指向未納管掛載卷底下的 repo 檔案，正式檢查仍必拒跑。
            unchecked_cfg = probe.config(knownHosts=str(fake_repo / 'known_hosts.github'))
            for cmd in ('check-config', 'run'):
                code, payload, out = probe.run_app(cmd, '--config', str(unchecked_cfg))
                self.assertEqual((code, payload.get('reasonCode')), (1, 'path_not_on_checked_mount'), out)


FORBIDDEN_PROD_PREFIXES = (
    '/Volumes/JCV-Projects/runtime',
    '/Volumes/jcv-imap-recovery',
    os.path.expanduser('~/Library/LaunchAgents'),
)


def assert_safe_test_path(testcase, path):
    resolved = os.path.realpath(str(path))
    for prefix in FORBIDDEN_PROD_PREFIXES:
        prefix_resolved = os.path.realpath(prefix)
        testcase.assertFalse(
            resolved == prefix_resolved or resolved.startswith(prefix_resolved + '/'),
            f'forbidden production path in test: {resolved}',
        )
    testcase.assertNotIn('jcv-courses', resolved)


class V2Case(Case):
    """JO-9 v2 隔離測試基底：exports 在 data 之外，全用暫存目錄與合成資料。"""

    def setUp(self):
        super().setUp()
        if hasattr(signal, 'SIGALRM'):
            def on_timeout(signum, frame):
                raise TimeoutError('V2Case test exceeded 90s timeout')
            old_handler = signal.signal(signal.SIGALRM, on_timeout)
            signal.alarm(90)
            self.addCleanup(lambda: (signal.alarm(0), signal.signal(signal.SIGALRM, old_handler)))
        self.v2_exports = self.root / 'v2-exports'
        self.v2_exports.mkdir(mode=0o700)
        self.v2_exports.chmod(0o700)
        self.data_state = self.data / 'state'
        self.data_state.mkdir(parents=True, mode=0o700)
        self.data_state.chmod(0o700)
        (self.data_state / 'run.lock').write_bytes(b'')
        (self.data_state / 'run.lock').chmod(0o600)
        for p in (self.root, self.remote, self.data, self.ledger, self.v2_exports, self.spool, self.state):
            assert_safe_test_path(self, p)

    def v2_config(self, **change):
        value = {
            'schema': 'jcv.imap-backup-macos/v2',
            'exports': str(self.v2_exports),
            'data': str(self.data),
            'ledger': str(self.ledger),
            'mounts': [{'path': str(self.root / 'vol'), 'volumeUUID': self.uuid}],
            'spool': str(self.spool),
            'state': str(self.state),
            'lock': str(self.root / 'lock/run.lock'),
            'key': str(self.root / 'keys/deploy_key'),
            'knownHosts': str(self.known_hosts),
            'remote': str(self.remote),
            'dailyGate': None,
            'exportRetryDelay': 0,
        }
        value.update(change)
        for key in ('exports', 'data', 'ledger', 'spool', 'state', 'lock', 'key', 'knownHosts', 'remote'):
            if isinstance(value.get(key), str):
                assert_safe_test_path(self, value[key])
        path = self.root / 'config.json'
        path.write_text(json.dumps(value))
        path.chmod(0o644)
        return path

    def run_v2(self, **change):
        return self.run_app('run', '--config', str(self.v2_config(**change)))

    def write_ledger_event(self, kind, payload=None, raw=None):
        if raw is None:
            raw = (json.dumps(payload or {'kind': kind}) + '\n').encode()
        hashed = sha(raw)
        directory = self.ledger / kind
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        path = directory / (hashed + '.json')
        path.write_bytes(raw)
        path.chmod(0o600)
        return path, raw, hashed

    def write_aux_event(self, subdir, name, payload=None, raw=None):
        if raw is None:
            raw = (json.dumps(payload or {'aux': subdir}) + '\n').encode()
        hashed = sha(raw)
        directory = self.data / subdir
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        path = directory / name
        path.write_bytes(raw)
        path.chmod(0o600)
        return path, raw, hashed

    def write_module_failure(self, payload=None, raw=None):
        if raw is None:
            raw = (json.dumps(payload or {'reportStatus': 'ledger_failed'}) + '\n').encode()
        hashed = sha(raw)
        path = self.data / 'runs/ledger-module-failure.json'
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        path.write_bytes(raw)
        path.chmod(0o600)
        return path, raw, hashed


class ExportPolicyParity(unittest.TestCase):
    """釘住 macos-backup.py 與 imap-ledger/export-events.py 的憑證字樣與 KINDS 規則一致。"""

    def test_policy_constants_and_assert_nonsecret_match_export_events(self):
        app = load(HERE / 'macos-backup.py', 'macos_backup_parity')
        legacy = load(HERE.parent / 'imap-ledger/export-events.py', 'legacy_export_events')
        self.assertEqual(app.KINDS, legacy.KINDS)
        self.assertEqual(app.POLICY_SOURCE_SHA256, legacy.POLICY_SOURCE_SHA256)
        self.assertEqual(app.POLICY_PATTERN_SHA256, legacy.POLICY_PATTERN_SHA256)
        self.assertEqual((app.UNSAFE.pattern, app.UNSAFE.flags), (legacy.UNSAFE.pattern, legacy.UNSAFE.flags))
        self.assertEqual((app.UNSAFE_ASCII.pattern, app.UNSAFE_ASCII.flags),
                         (legacy.UNSAFE_ASCII.pattern, legacy.UNSAFE_ASCII.flags))

        safe_cases = [
            b'{"schema":"imap.daily-blindspot/v1","asOfDate":"2026-12-10","count":3}',
            json.dumps({'note': '一般市場紀錄與中文說明', 'items': [1, 2, 3]}).encode(),
            json.dumps({'url': 'https://example.invalid/path?a=1&b=2'}).encode(),
        ]
        unsafe_cases = [
            json.dumps({'\u0074oken': 'CANARY'}).encode(),
            json.dumps({'note': '說明sk-' + 'x' * 16}).encode(),
            json.dumps({'note': '中文.env中文'}).encode(),
            json.dumps({'note': '授權Bearer\u00a0synthetic'}).encode(),
            json.dumps({'note': '授權Bearer\ufeffsynthetic'}).encode(),
            json.dumps({'note': '代碼AKIA' + 'A' * 16}).encode(),
            json.dumps({'note': '備註ghp_' + 'x' * 16}).encode(),
            json.dumps({'ref': '/synthetic/.ssh/id_rsa'}).encode(),
            json.dumps({'ref': '/synthetic/.aws/config'}).encode(),
            json.dumps({'ref': '/synthetic/.config/gcloud/config'}).encode(),
            json.dumps({'ref': '%2Fsynthetic%2F.ssh%2Fid_rsa'}).encode(),
            json.dumps({'ref': r'C:\synthetic\.ssh\id_rsa'}).encode(),
            json.dumps({'ref': '/synthetic/signing.pem'}).encode(),
            json.dumps({'pem': '-----BEGIN PRIVATE KEY-----'}).encode(),
            json.dumps({'note': '"a\\\nb" "\\u0074oken"'}).encode(),
            br'{"a":"\u002ffoo\u001cbar.pem"}',
        ]
        for raw in safe_cases:
            with self.subTest(kind='safe', raw=raw[:40]):
                legacy.assert_nonsecret(raw)
                app.assert_nonsecret(raw)
        for raw in unsafe_cases:
            with self.subTest(kind='unsafe', raw=raw[:40]):
                with self.assertRaisesRegex(RuntimeError, '^secret_pattern$'):
                    legacy.assert_nonsecret(raw)
                with self.assertRaisesRegex(RuntimeError, '^secret_pattern$'):
                    app.assert_nonsecret(raw)


class V2ConfigAndAudit(V2Case):
    def test_v2_config_rejects_exports_inside_data_and_overlaps(self):
        bad_cases = {
            'config_exports_inside_data': {'exports': str(self.data / 'ledger-exports')},
            'config_exports_inside_data ': {'exports': str(self.data)},
            'config_exports_inside_data  ': {'exports': str(self.root / 'vol/var/lib')},
            'config_paths_overlap': {'exports': str(self.spool / 'exports')},
            'config_paths_overlap ': {'exports': str(self.state / 'exports')},
            'config_paths_overlap  ': {'exports': str(self.root / 'keys')},
            'config_paths_overlap   ': {'exports': str(self.root / 'lock')},
            'config_sources_outside_data': {'ledger': str(self.root / 'outside-ledger')},
            'config_sources_outside_data ': {'ledger': str(self.data)},
            'config_export_retry_delay': {'exportRetryDelay': -1},
            'config_export_retry_delay ': {'exportRetryDelay': 301},
            'config_export_retry_delay  ': {'exportRetryDelay': True},
            'config_export_retry_delay   ': {'exportRetryDelay': '0'},
            'config_keys': {'unexpected': 1},
        }
        (self.root / 'outside-ledger').mkdir(mode=0o700, exist_ok=True)
        for code, change in bad_cases.items():
            with self.subTest(code=code, change=change):
                res = self.run_app('check-config', '--config', str(self.v2_config(**change)))[1]
                self.assertEqual(res.get('reasonCode'), code.strip())
        bad_json_cfg = self.root / 'list-cfg.json'
        bad_json_cfg.write_text('[]')
        bad_json_cfg.chmod(0o644)
        self.assertEqual(self.run_app('check-config', '--config', str(bad_json_cfg))[1]['reasonCode'], 'config_schema')

    def test_v2_check_config_readonly_and_validates_paths(self):
        cfg = self.v2_config()
        code, payload, out = self.run_app('check-config', '--config', str(cfg))
        self.assertEqual((code, payload.get('status')), (0, 'CONFIG_OK'), out)
        self.assertEqual(payload.get('schema'), 'jcv.imap-backup-macos/v2')
        self.assertEqual(payload.get('exports'), str(self.v2_exports))
        self.assertEqual(payload.get('data'), str(self.data))
        self.assertEqual(payload.get('ledger'), str(self.ledger))
        self.assertFalse((self.root / 'lock/run.lock').exists())

        self.v2_exports.chmod(0o755)
        self.assertEqual(self.run_app('check-config', '--config', str(cfg))[1]['reasonCode'], 'exports_owner_or_mode')
        self.v2_exports.chmod(0o700)

        shutil.rmtree(self.ledger)
        self.assertEqual(self.run_app('check-config', '--config', str(cfg))[1]['reasonCode'], 'source_directory_missing')
        self.ledger.write_text('not-a-dir')
        self.assertEqual(self.run_app('check-config', '--config', str(cfg))[1]['reasonCode'], 'source_directory_type')
        self.ledger.unlink()
        self.ledger.symlink_to(self.spool)
        self.assertEqual(self.run_app('check-config', '--config', str(cfg))[1]['reasonCode'], 'config_path_ledger')

    def test_v1_run_and_audit_behavior_unchanged_with_unexported_sources(self):
        self.write_ledger_event('daily', {'n': 1})
        self.write_aux_event('runs/ledger-adoptions', 'a' * 64 + '.json', {'adopt': 1})
        self.write_module_failure({'fail': 1})
        v1_cfg = self.config()
        code, report, out = self.run_app('audit', '--config', str(v1_cfg))
        self.assertEqual((code, report.get('status')), (0, 'PASS'), out)
        # v1 audit 只計 prediction-ledger，不計 runs 三項
        self.assertEqual(report['ledgerEventsNotYetExported'], 1)
        code, last, out = self.run_app('run', '--config', str(v1_cfg))
        self.assertEqual((code, last.get('status')), (0, 'RUN_OK'), out)
        self.assertEqual(set(last.keys()), {'status', 'runId'})
        self.assertEqual(list(self.exports.glob('batch-*')), [])

        # v2 audit 會把 runs 三項也算進 ledgerEventsNotYetExported
        code, v2_report, out = self.run_app('audit', '--config', str(self.v2_config()))
        self.assertEqual((code, v2_report.get('status')), (0, 'PASS'), out)
        self.assertEqual(v2_report['ledgerEventsNotYetExported'], 3)

        # v1 audit 在 exports 目錄不存在時不能回 PASS（維持原本失敗行為）
        v1_cfg = self.config()
        shutil.rmtree(self.exports)
        code_missing, res_missing, _ = self.run_app('audit', '--config', str(v1_cfg))
        self.assertEqual(code_missing, 1)
        self.assertNotEqual(res_missing.get('status'), 'PASS')

    def test_export_cli_refused_without_gate_or_on_v1_config(self):
        run_id = '20261211T120000+0800-aaaaaaaa'
        v2_cfg = self.v2_config()
        result = subprocess.run([self.app.PYTHON, '-IB', str(self.program), 'export', '--config', str(v2_cfg),
                                 '--run', run_id], capture_output=True, text=True)
        self.assertEqual(json.loads(result.stdout.splitlines()[-1])['reasonCode'], 'run_lock_not_held')
        with self.hold(run_id, 'collect'), self.assertRaisesRegex(RuntimeError, 'run_gate_mismatch'):
            self.app.export_stage(self.app.load_config(v2_cfg), run_id)
        v1_cfg = self.config()
        with self.hold(run_id, 'export'), self.assertRaisesRegex(RuntimeError, 'export_requires_v2'):
            self.app.export_stage(self.app.load_config(v1_cfg), run_id)


class V2ExportAndRun(V2Case):
    def test_first_catchup_splits_batches_with_45mb_file_then_second_run_zero_new(self):
        # 45 MB 與 25 MB 合計超過 64 MiB，必須拆成兩批；failure 與 measurement 缺席屬正常
        pad45 = b'{"pad":"' + b'0' * (45_000_000 - 10) + b'"}'
        pad25 = b'{"pad":"' + b'0' * (25_000_000 - 10) + b'"}'
        self.assertEqual((len(pad45), len(pad25)), (45_000_000, 25_000_000))
        self.write_ledger_event('reconciliation', raw=pad45)
        self.write_ledger_event('reconciliation', raw=pad25)
        for kind in ('adoption', 'adoption-intent', 'adoption-link', 'prediction',
                     'coverage', 'daily', 'snapshot', 'outbox-completed'):
            self.write_ledger_event(kind, {'kind': kind, 'ok': True})

        code, last, out = self.run_v2()
        self.assertEqual((code, last.get('status')), (0, 'RUN_OK'), out)
        self.assertEqual(len(last['newBatches']), 2)
        self.assertEqual(last['newEvents'], 10)
        self.assertEqual(last['pendingAfter'], 0)
        self.assertEqual(last['largeFiles'], [])

        batches = sorted(self.v2_exports.glob('batch-*'))
        self.assertEqual([b.name for b in batches], sorted(last['newBatches']))
        linux = load(HERE / 'imap-backup.py', 'imap_backup_linux_v2')
        owner = (os.getuid(), os.getgid())
        for batch in batches:
            rows, raws, dirs, _ = self.app.walk_batch(batch, owner)
            manifest = self.app.validate(rows, raws, dirs)
            receipt = json.loads(raws['receipt.json'])
            self.assertEqual(receipt['status'], 'EXPORTED_PENDING_P4_GITHUB_READBACK')
            self.assertFalse(receipt['backupSuccessful'])
            self.assertEqual(receipt['externalCalls'], 0)
            self.assertLessEqual(sum(r['bytes'] for r in manifest['files']), 64 * 1024 * 1024)
            if all(r['bytes'] <= 16 * 1024 * 1024 for r in manifest['files']):
                files, ldirs, _ = linux.snapshot(batch, owner)
                linux.validate(files, ldirs)

        receipt = json.loads((self.state / 'receipts' / (last['runId'] + '.json')).read_bytes())
        self.assertEqual(receipt['newBatches'], last['newBatches'])
        self.assertEqual(receipt['newEvents'], 10)
        self.assertEqual(receipt['pendingAfter'], 0)
        self.assertEqual(receipt['largeFiles'], [])

        code2, audit2, _ = self.run_app('audit', '--config', str(self.v2_config()))
        self.assertEqual((code2, audit2['status'], audit2['ledgerEventsNotYetExported']), (0, 'PASS', 0))

        # 第二場：0 新增、不產空批
        before_log = self.log()
        code, second, out = self.run_v2()
        self.assertEqual((code, second.get('status')), (0, 'RUN_OK'), out)
        self.assertEqual(second['newBatches'], [])
        self.assertEqual(second['newEvents'], 0)
        self.assertEqual(second['pendingAfter'], 0)
        self.assertEqual(len(list(self.v2_exports.glob('batch-*'))), 2)
        self.assertIn('pushed 0 commit(s)', out)
        self.assertEqual(self.log(), before_log)

        # 增量：新增 1 筆事件時，不重讀既有批次的 events/ 也不重讀已匯出的 prediction-ledger 原檔
        inc_path, _, _ = self.write_ledger_event('daily', {'kind': 'daily', 'seq': 2})
        read_paths = []
        real_read_small = self.app.read_small

        def spy_read(path, limit=self.app.MAX_FILE, dir_fd=None):
            read_paths.append(os.path.realpath(str(path)))
            return real_read_small(path, limit, dir_fd)

        cfg_obj = self.app.load_config(self.v2_config())
        inc_run = '20261211T130000+0800-11111111'
        self.app.read_small = spy_read
        self.addCleanup(setattr, self.app, 'read_small', real_read_small)
        with self.hold(inc_run, 'export'), contextlib.redirect_stdout(io.StringIO()) as buf:
            self.app.export_stage(cfg_obj, inc_run)
        inc_meta = json.loads(buf.getvalue().splitlines()[-1])
        self.assertEqual(inc_meta['newEvents'], 1)
        self.assertEqual(inc_meta['pendingAfter'], 0)
        self.assertIn(os.path.realpath(str(inc_path)), read_paths)
        self.assertFalse(any('/events/' in p for p in read_paths))
        self.assertFalse(any(p.startswith(os.path.realpath(str(self.ledger)) + '/')
                             and p != os.path.realpath(str(inc_path)) for p in read_paths))

    def test_over_50mb_reported_in_large_files_and_over_64mib_rejected(self):
        big50 = b'{"pad":"' + b'0' * (50_000_001 - 10) + b'"}'
        self.assertEqual(len(big50), 50_000_001)
        _, _, hashed = self.write_ledger_event('reconciliation', raw=big50)
        code, last, out = self.run_v2()
        self.assertEqual((code, last.get('status')), (0, 'RUN_OK'), out)
        expected_large = [{'path': f'reconciliation/{hashed}.json', 'bytes': 50_000_001}]
        self.assertEqual(last['largeFiles'], expected_large)
        receipt = json.loads((self.state / 'receipts' / (last['runId'] + '.json')).read_bytes())
        self.assertEqual(receipt['largeFiles'], expected_large)

        over = self.ledger / 'daily' / ('f' * 64 + '.json')
        over.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with open(over, 'wb') as handle:
            handle.truncate(64 * 1024 * 1024 + 1)
        over.chmod(0o600)
        code, fail, out = self.run_v2()
        self.assertEqual(code, 1)
        self.assertTrue(fail['reasonCode'].startswith('export_failed:file_size_limit:'), out)

    def test_file_count_ceiling_splits_batches(self):
        for i in range(7):
            self.write_ledger_event('daily', {'seq': i})
        real_max = self.app.EXPORT_BATCH_MAX_FILES
        self.app.EXPORT_BATCH_MAX_FILES = 3
        self.addCleanup(setattr, self.app, 'EXPORT_BATCH_MAX_FILES', real_max)
        cfg_obj = self.app.load_config(self.v2_config())
        run_id = '20261211T131000+0800-22222222'
        with self.hold(run_id, 'export'), contextlib.redirect_stdout(io.StringIO()) as buf:
            self.app.export_stage(cfg_obj, run_id)
        meta = json.loads(buf.getvalue().splitlines()[-1])
        self.assertEqual(len(meta['newBatches']), 3)
        self.assertEqual((meta['newEvents'], meta['pendingAfter']), (7, 0))
        counts = [json.loads((self.v2_exports / b / 'receipt.json').read_text())['eventCount'] for b in meta['newBatches']]
        self.assertEqual(counts, [3, 3, 1])

    def test_runs_adoptions_failures_and_module_failure_lifecycle(self):
        # adoptions 檔名是 outbox key（不等於內容 sha256）
        adopt_key = '1' * 64 + '.json'
        adopt_path, adopt_raw, adopt_sha = self.write_aux_event('runs/ledger-adoptions', adopt_key, {'adopt': 1})
        self.assertNotEqual(adopt_path.stem, adopt_sha)
        fail_raw = b'{"fail":1}\n'
        fail_sha = sha(fail_raw)
        fail_path, _, _ = self.write_aux_event('runs/ledger-failures', fail_sha + '.json', raw=fail_raw)
        mod_path, mod_raw1, mod_sha1 = self.write_module_failure({'attempt': 1})

        code, first, out = self.run_v2()
        self.assertEqual((code, first.get('status')), (0, 'RUN_OK'), out)
        self.assertEqual((first['newEvents'], first['pendingAfter']), (3, 0))
        manifest = json.loads((self.v2_exports / first['newBatches'][0] / 'manifest.json').read_text())
        by_path = {r['path']: r for r in manifest['files']}
        self.assertEqual(by_path[f'runs/ledger-adoptions/{adopt_sha}.json']['sourcePath'],
                         f'runs/ledger-adoptions/{adopt_key}')
        self.assertEqual(by_path[f'runs/ledger-failures/{fail_sha}.json']['sourcePath'],
                         f'runs/ledger-failures/{fail_sha}.json')
        self.assertEqual(by_path[f'runs/ledger-module-failure/{mod_sha1}.json']['sourcePath'],
                         'runs/ledger-module-failure.json')

        # 第二場：0 新增
        code, second, out = self.run_v2()
        self.assertEqual((code, second.get('status')), (0, 'RUN_OK'), out)
        self.assertEqual((second['newBatches'], second['newEvents'], second['pendingAfter']), ([], 0, 0))

        # 同名 adoptions 內容改變時停下，不產批
        adopt_path.write_bytes(b'{"adopt":2}\n')
        code, fail, _ = self.run_v2()
        self.assertEqual((code, fail['reasonCode']), (1, 'export_failed:source_event_disappeared'))
        self.assertEqual(len(list(self.v2_exports.glob('batch-*'))), 1)
        adopt_path.write_bytes(adopt_raw)

        # module-failure 內容改變時收成新事件；消失不算錯
        _, _, mod_sha2 = self.write_module_failure({'attempt': 2})
        code, third, out = self.run_v2()
        self.assertEqual((code, third.get('status')), (0, 'RUN_OK'), out)
        self.assertEqual((third['newEvents'], third['pendingAfter']), (1, 0))
        m3 = json.loads((self.v2_exports / third['newBatches'][0] / 'manifest.json').read_text())
        self.assertEqual([r['path'] for r in m3['files']], [f'runs/ledger-module-failure/{mod_sha2}.json'])

        mod_path.unlink()
        code, fourth, out = self.run_v2()
        self.assertEqual((code, fourth.get('status')), (0, 'RUN_OK'), out)
        self.assertEqual((fourth['newBatches'], fourth['newEvents'], fourth['pendingAfter']), ([], 0, 0))

        # failures 消失與內容竄改都停下
        fail_path.write_bytes(b'{"fail":9}\n')
        self.assertEqual(self.run_v2()[1]['reasonCode'], 'export_failed:source_hash_mismatch')
        fail_path.unlink()
        self.assertEqual(self.run_v2()[1]['reasonCode'], 'export_failed:source_event_disappeared')

    def test_writer_busy_retries_and_never_deletes_or_renames_writer(self):
        self.assertEqual((self.app.EXPORT_RETRY_LIMIT, self.app.EXPORT_RETRY_DELAY), (3, 60))
        self.assertGreaterEqual(self.app.TIMEOUT['export'], 30 * 60)
        self.write_ledger_event('daily', {'n': 1})
        writer = self.ledger / '.writer'

        # .writer 可以是目錄、一般檔或 dangling symlink，最多重試 3 次（共 4 次）後失敗且絕不刪改 .writer
        for kind in ('dir', 'file', 'symlink'):
            with self.subTest(kind=kind):
                if kind == 'dir':
                    writer.mkdir(mode=0o700)
                elif kind == 'file':
                    writer.write_text('busy')
                else:
                    writer.symlink_to('missing-lock')
                attempts = {'n': 0}
                real_snap = self.app.snapshot_sources

                def count_snap(*a):
                    attempts['n'] += 1
                    return real_snap(*a)

                cfg_obj = self.app.load_config(self.v2_config())
                run_id = f'20261211T132000+0800-aaaa000{len(kind)}'
                self.app.snapshot_sources = count_snap
                try:
                    with self.hold(run_id, 'export'), contextlib.redirect_stdout(io.StringIO()):
                        with self.assertRaisesRegex(RuntimeError, '^ledger_busy$'):
                            self.app.export_stage(cfg_obj, run_id)
                finally:
                    self.app.snapshot_sources = real_snap
                self.assertEqual(attempts['n'], 4)
                self.assertTrue(os.path.lexists(writer))
                self.assertEqual(list(self.v2_exports.glob('batch-*')), [])
                if kind == 'dir':
                    writer.rmdir()
                else:
                    writer.unlink()

        # 第 2 次重試時 .writer 目錄消失 -> 成功
        writer.mkdir(mode=0o700)
        seen = {'n': 0}
        real_snap = self.app.snapshot_sources

        def clear_on_retry(*a):
            seen['n'] += 1
            if seen['n'] == 2 and writer.exists():
                writer.rmdir()
            return real_snap(*a)

        cfg_obj = self.app.load_config(self.v2_config())
        run_id = '20261211T132100+0800-bbbb0001'
        self.app.snapshot_sources = clear_on_retry
        self.addCleanup(setattr, self.app, 'snapshot_sources', real_snap)
        with self.hold(run_id, 'export'), contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(self.app.export_stage(cfg_obj, run_id), 0)
        self.assertEqual(seen['n'], 4)
        self.assertFalse(writer.exists())
        self.assertEqual(len(list(self.v2_exports.glob('batch-*'))), 1)
        self.assertEqual(json.loads(buf.getvalue().splitlines()[-1])['pendingAfter'], 0)

        # 最後一批封好後才出現 .writer：最後一次 count_pending_sources 也要重試（最多 3 次）
        self.write_ledger_event('daily', {'n': 2})
        real_count = self.app.count_pending_sources
        after_calls = {'n': 0}

        def writer_on_final_count(ledger, data, exported_paths):
            after_calls['n'] += 1
            if after_calls['n'] == 1:
                writer.mkdir(mode=0o700)
            elif after_calls['n'] == 2 and writer.exists():
                writer.rmdir()
            return real_count(ledger, data, exported_paths)

        self.app.count_pending_sources = writer_on_final_count
        self.addCleanup(setattr, self.app, 'count_pending_sources', real_count)
        run_id_retry = '20261211T132200+0800-bbbb0002'
        with self.hold(run_id_retry, 'export'), contextlib.redirect_stdout(io.StringIO()) as buf2:
            self.assertEqual(self.app.export_stage(cfg_obj, run_id_retry), 0)
        self.assertEqual(after_calls['n'], 2)
        self.assertEqual(json.loads(buf2.getvalue().splitlines()[-1])['pendingAfter'], 0)

        # 若最後一次點數期間 .writer 一直都在，重試 3 次（共 4 次）後回 ledger_busy 且不刪 .writer
        exhaust_calls = {'n': 0}

        def writer_stuck_on_final_count(ledger, data, exported_paths):
            exhaust_calls['n'] += 1
            if exhaust_calls['n'] == 1 and not os.path.lexists(str(writer)):
                writer.mkdir(mode=0o700)
            return real_count(ledger, data, exported_paths)

        self.app.count_pending_sources = writer_stuck_on_final_count
        run_id_busy = '20261211T132300+0800-bbbb0003'
        with self.hold(run_id_busy, 'export'), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, '^ledger_busy$'):
                self.app.export_stage(cfg_obj, run_id_busy)
        self.assertEqual(exhaust_calls['n'], 4)
        self.assertTrue(writer.is_dir())
        writer.rmdir()

    def test_source_changes_without_writer_retries_and_gives_up(self):
        # 沒有 .writer 時，adoption-intent 或 runs/ledger-adoptions 變動要靠前後清單＋stat 擋下並重試
        self.write_ledger_event('adoption-intent', {'step': 1})
        self.write_aux_event('runs/ledger-adoptions', '2' * 64 + '.json', {'adopt': 1})

        real_snap = self.app.snapshot_sources
        calls = {'n': 0}

        def unstable_always(*a):
            calls['n'] += 1
            if calls['n'] % 2 == 0:
                # 在 after 快照之前寫入新檔，才能測到前後快照不同
                self.write_ledger_event('adoption-intent', {'race': calls['n']})
            return real_snap(*a)

        cfg_obj = self.app.load_config(self.v2_config())
        run_id = '20261211T133000+0800-cccc0001'
        self.app.snapshot_sources = unstable_always
        try:
            with self.hold(run_id, 'export'), contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(RuntimeError, '^source_changed_retry_after_writer$'):
                    self.app.export_stage(cfg_obj, run_id)
        finally:
            self.app.snapshot_sources = real_snap
        self.assertEqual(calls['n'], 8)
        self.assertEqual(list(self.v2_exports.glob('batch-*')), [])
        self.assertEqual(list(self.v2_exports.glob('.pending-*')), [])

        # 變動一次後穩定下來 -> 重試成功
        calls['n'] = 0

        def unstable_once(*a):
            calls['n'] += 1
            if calls['n'] == 2:
                self.write_aux_event('runs/ledger-adoptions', '3' * 64 + '.json', {'adopt': 2})
            return real_snap(*a)

        self.app.snapshot_sources = unstable_once
        self.addCleanup(setattr, self.app, 'snapshot_sources', real_snap)
        run_id2 = '20261211T133100+0800-cccc0002'
        with self.hold(run_id2, 'export'), contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(self.app.export_stage(cfg_obj, run_id2), 0)
        self.assertEqual(calls['n'], 5)
        self.assertEqual(json.loads(buf.getvalue().splitlines()[-1])['pendingAfter'], 0)

    def test_source_contract_rejections(self):
        # 點開頭暫存檔被安全略過，不影響正常備份
        _, _, ok_sha = self.write_ledger_event('daily', {'ok': 1})
        (self.ledger / 'daily/.tmp-writing').write_text('partial')
        (self.data / 'runs/ledger-adoptions').mkdir(parents=True, exist_ok=True)
        (self.data / 'runs/ledger-adoptions/.tmp-adopt').write_text('partial')
        code, ok_res, out = self.run_v2()
        self.assertEqual((code, ok_res.get('status'), ok_res.get('newEvents')), (0, 'RUN_OK', 1), out)

        # 各種違約都必須停下並指出原因，且不產新批
        cases = []

        def add_case(label, expected, setup_fn, cleanup_fn):
            cases.append((label, expected, setup_fn, cleanup_fn))

        unknown = self.ledger / 'mystery_dir'
        add_case('unknown_dir', 'export_failed:unknown_ledger_dir:mystery_dir',
                 lambda: unknown.mkdir(), lambda: unknown.rmdir())

        weird = self.ledger / 'daily/weird.json'
        add_case('weird_name', 'export_failed:unexpected_source_name:weird.json',
                 lambda: weird.write_text('{}'), lambda: weird.unlink())

        env_file = self.ledger / 'daily/.env.local'
        add_case('secret_filename', 'export_failed:secret_filename',
                 lambda: env_file.write_text('X=1'), lambda: env_file.unlink())

        sym_file = self.ledger / 'daily' / ('4' * 64 + '.json')
        add_case('symlink_file', 'export_failed:source_not_regular',
                 lambda: sym_file.symlink_to(self.ledger / 'daily' / (ok_sha + '.json')),
                 lambda: sym_file.unlink())

        sym_dir = self.ledger / 'failure'
        add_case('symlink_dir', 'export_failed:source_directory_type',
                 lambda: sym_dir.symlink_to(self.ledger / 'daily'),
                 lambda: sym_dir.unlink())

        bad_hash = self.ledger / 'daily' / ('5' * 64 + '.json')
        add_case('hash_mismatch', 'export_failed:source_hash_mismatch',
                 lambda: bad_hash.write_text('{"x":1}\n'), lambda: bad_hash.unlink())

        secret_raw = json.dumps({'\u0074oken': 'CANARY'}).encode()
        secret_file = self.ledger / 'daily' / (sha(secret_raw) + '.json')
        add_case('secret_pattern', 'export_failed:secret_pattern',
                 lambda: secret_file.write_bytes(secret_raw), lambda: secret_file.unlink())

        empty_file = self.ledger / 'daily' / ('6' * 64 + '.json')
        add_case('empty_file', 'export_failed:source_empty_file:' + empty_file.name,
                 lambda: empty_file.write_bytes(b''), lambda: empty_file.unlink())

        bad_json_raw = b'{not json'
        bad_json = self.ledger / 'daily' / (sha(bad_json_raw) + '.json')
        add_case('bad_json', 'export_failed:source_invalid_json',
                 lambda: bad_json.write_bytes(bad_json_raw), lambda: bad_json.unlink())

        for label, expected, setup_fn, cleanup_fn in cases:
            with self.subTest(label=label):
                setup_fn()
                try:
                    code, fail, out = self.run_v2()
                    self.assertEqual((code, fail.get('reasonCode')), (1, expected), out)
                    self.assertEqual(len(list(self.v2_exports.glob('batch-*'))), 1)
                finally:
                    cleanup_fn()

        # 已匯出事件在來源消失也要停
        exported_src = self.ledger / 'daily' / (ok_sha + '.json')
        saved = exported_src.read_bytes()
        exported_src.unlink()
        self.assertEqual(self.run_v2()[1]['reasonCode'], 'export_failed:source_event_disappeared')
        exported_src.write_bytes(saved)

        # 既有批次 manifest / receipt 損毀也要停
        batch = next(self.v2_exports.glob('batch-*'))
        (batch / 'receipt.json').write_text('{"corrupt":true}\n')
        self.assertEqual(self.run_v2()[1]['reasonCode'], 'export_failed:previous_manifest_drift')

    def test_resume_after_mid_multibatch_interruption(self):
        # 模擬第一批已原子封存，第二批寫到 .pending-* 時被殺；下次要安全清理 .pending-* 並從剩餘事件接續
        self.write_ledger_event('daily', {'seq': 1})
        p2, _, h2 = self.write_ledger_event('daily', {'seq': 2})
        raw2 = p2.read_bytes()
        p2.unlink()

        code, first, out = self.run_v2()
        self.assertEqual((code, first.get('status')), (0, 'RUN_OK'), out)
        first_batch = self.v2_exports / first['newBatches'][0]

        stale = self.v2_exports / '.pending-killed-mid-batch'
        (stale / 'events/daily').mkdir(parents=True, mode=0o700)
        (stale / 'events/daily' / (h2 + '.json')).write_bytes(raw2)
        self.write_ledger_event('daily', raw=raw2)

        code, resumed, out = self.run_v2()
        self.assertEqual((code, resumed.get('status')), (0, 'RUN_OK'), out)
        self.assertFalse(stale.exists())
        self.assertTrue(first_batch.is_dir())
        self.assertEqual((resumed['newEvents'], resumed['pendingAfter']), (1, 0))
        self.assertEqual(len(list(self.v2_exports.glob('batch-*'))), 2)

    def test_pending_after_nonzero_refused_and_runs_counted(self):
        # runs 三項任一未匯出，count_pending_sources 必不為 0
        self.write_aux_event('runs/ledger-adoptions', '7' * 64 + '.json', {'a': 1})
        self.assertEqual(self.app.count_pending_sources(self.ledger, self.data, set()), 1)

        self.write_ledger_event('daily', {'n': 1})
        cfg_obj = self.app.load_config(self.v2_config())
        real_count = self.app.count_pending_sources
        self.app.count_pending_sources = lambda *a: 1
        self.addCleanup(setattr, self.app, 'count_pending_sources', real_count)
        run_id = '20261211T134000+0800-dddd0001'
        with self.hold(run_id, 'export'), contextlib.redirect_stdout(io.StringIO()) as buf:
            with self.assertRaisesRegex(RuntimeError, '^export_pending_remaining$'):
                self.app.export_stage(cfg_obj, run_id)
        emitted = json.loads(buf.getvalue().splitlines()[-1])
        self.assertEqual((emitted['status'], emitted['pendingAfter']), ('PENDING_REMAINING', 1))

        # 即使 export 階段回傳了非 0 pendingAfter，run() 也絕不回 RUN_OK
        self.app.count_pending_sources = real_count
        real_child = self.app.child

        def fake_child(kind, config, config_path, rid):
            if kind == 'export':
                fake_out = json.dumps({'phase': 'export', 'status': 'EXPORTED', 'runId': rid,
                                       'newBatches': [], 'newEvents': 0, 'pendingAfter': 2, 'largeFiles': []}) + '\n'
                return 0, 'unknown', fake_out
            return real_child(kind, config, config_path, rid)

        self.app.child = fake_child
        self.addCleanup(setattr, self.app, 'child', real_child)
        code, fail2, out2 = self.run_v2()
        self.assertEqual((code, fail2.get('reasonCode')), (1, 'export_pending_remaining'), out2)
        self.assertNotEqual(fail2.get('status'), 'RUN_OK')

    def test_new_file_arriving_after_batch_seal_stops_finitely_with_nonzero_pending(self):
        # 來源每封一批就多一個新檔時，export 必須在有限批次內結束、pendingAfter > 0 且 run 不回 RUN_OK
        for i in range(2):
            self.write_ledger_event('daily', {'init': i})
        real_max_files = self.app.EXPORT_BATCH_MAX_FILES
        real_rename = self.app.rename_new
        arrived = {'n': 0}

        def rename_then_new_event(src, dst):
            real_rename(src, dst)
            if dst.name.startswith('batch-'):
                arrived['n'] += 1
                self.write_ledger_event('daily', {'arrived_after_seal': arrived['n']})

        self.app.EXPORT_BATCH_MAX_FILES = 1
        self.app.rename_new = rename_then_new_event
        self.addCleanup(setattr, self.app, 'EXPORT_BATCH_MAX_FILES', real_max_files)
        self.addCleanup(setattr, self.app, 'rename_new', real_rename)

        cfg_path = self.v2_config()
        cfg_obj = self.app.load_config(cfg_path)
        run_id = '20261211T134500+0800-eeee0001'
        with self.hold(run_id, 'export'), contextlib.redirect_stdout(io.StringIO()) as buf:
            with self.assertRaisesRegex(RuntimeError, '^export_pending_remaining$'):
                self.app.export_stage(cfg_obj, run_id)
        emitted = json.loads(buf.getvalue().splitlines()[-1])
        self.assertEqual(len(emitted['newBatches']), 2)
        self.assertEqual(emitted['newEvents'], 2)
        self.assertEqual(emitted['pendingAfter'], 2)
        self.assertEqual(emitted['status'], 'PENDING_REMAINING')

        # 在 run() 流程裡同樣不能回 RUN_OK，而下一場穩定後可把剩下的 2 筆接續收完
        self.app.rename_new = real_rename
        self.app.EXPORT_BATCH_MAX_FILES = real_max_files
        real_child = self.app.child

        def child_with_arriving_files(kind, config, config_path, rid):
            if kind == 'export':
                return 1, 'export_pending_remaining', buf.getvalue()
            return real_child(kind, config, config_path, rid)

        self.app.child = child_with_arriving_files
        self.addCleanup(setattr, self.app, 'child', real_child)
        code, fail_run, out = self.run_app('run', '--config', str(cfg_path))
        self.assertEqual((code, fail_run.get('reasonCode')), (1, 'export_failed:export_pending_remaining'), out)
        self.assertNotEqual(fail_run.get('status'), 'RUN_OK')

        self.app.child = real_child
        code, ok_run, out = self.run_app('run', '--config', str(cfg_path))
        self.assertEqual((code, ok_run.get('status')), (0, 'RUN_OK'), out)
        export_line = self.app.parse_phase_line(out, 'export')
        self.assertEqual((export_line['newEvents'], len(export_line['newBatches'])), (2, 1))
        self.assertEqual((ok_run['newEvents'], ok_run['pendingAfter']), (4, 0))
        self.assertEqual(len(list(self.v2_exports.glob('batch-*'))), 3)

    def test_export_batch_limit_exceeded_and_timeout_guard(self):
        for i in range(3):
            self.write_ledger_event('daily', {'seq': i})
        real_max_files = self.app.EXPORT_BATCH_MAX_FILES
        real_max_batches = self.app.EXPORT_MAX_BATCHES
        self.app.EXPORT_BATCH_MAX_FILES = 1
        self.app.EXPORT_MAX_BATCHES = 2
        self.addCleanup(setattr, self.app, 'EXPORT_BATCH_MAX_FILES', real_max_files)
        self.addCleanup(setattr, self.app, 'EXPORT_MAX_BATCHES', real_max_batches)

        cfg_path = self.v2_config()
        cfg_obj = self.app.load_config(cfg_path)
        run_id = '20261211T135000+0800-ffff0001'
        with self.hold(run_id, 'export'), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, '^export_batch_limit_exceeded$'):
                self.app.export_stage(cfg_obj, run_id)
        self.assertEqual(len(list(self.v2_exports.glob('batch-*'))), 2)

        # 恢復上限後下一場接續收完第 3 筆
        self.app.EXPORT_MAX_BATCHES = real_max_batches
        self.app.EXPORT_BATCH_MAX_FILES = real_max_files
        code, ok_run, out = self.run_app('run', '--config', str(cfg_path))
        self.assertEqual((code, ok_run.get('status')), (0, 'RUN_OK'), out)
        export_line = self.app.parse_phase_line(out, 'export')
        self.assertEqual((export_line['newEvents'], len(export_line['newBatches'])), (1, 1))
        self.assertEqual((ok_run['newEvents'], ok_run['pendingAfter']), (3, 0))

        # 逾時保護（SIGALRM）確實能在卡住時觸發 TimeoutError（不依賴可能被其他測試暫改的 time.sleep）
        if hasattr(signal, 'SIGALRM') and hasattr(signal, 'setitimer'):
            signal.setitimer(signal.ITIMER_REAL, 0.1)
            with self.assertRaisesRegex(TimeoutError, 'timeout'):
                select.select([], [], [], 2.0)
            signal.alarm(90)

    def test_large_files_and_batches_reported_when_pushed_on_later_run(self):
        # 1) 斷網時 export+commit 成功但推送失敗；下一場補推時 RUN_OK 與收據仍要報告 newBatches／newEvents／largeFiles
        git('clone', '-q', '--no-tags', '--single-branch', '--branch', 'data/imap-daily',
            str(self.remote), str(self.state / 'repo'))
        big50 = b'{"pad":"' + b'0' * (50_000_001 - 10) + b'"}'
        _, _, h50 = self.write_ledger_event('reconciliation', raw=big50)
        hidden = self.root / 'remote.offline'
        self.remote.rename(hidden)
        code, fail, out = self.run_v2()
        self.assertEqual((code, fail.get('reasonCode')), (1, 'push_failed:git_fetch_failed'), out)
        hidden.rename(self.remote)

        code, ok1, out1 = self.run_v2()
        self.assertEqual((code, ok1.get('status')), (0, 'RUN_OK'), out1)
        batches1 = sorted(b.name for b in self.v2_exports.glob('batch-*'))
        expected_large = [{'path': f'reconciliation/{h50}.json', 'bytes': 50_000_001}]
        self.assertEqual(ok1['newBatches'], batches1)
        self.assertEqual(ok1['newEvents'], 1)
        self.assertEqual(ok1['pendingAfter'], 0)
        self.assertEqual(ok1['largeFiles'], expected_large)
        r1 = json.loads((self.state / 'receipts' / (ok1['runId'] + '.json')).read_bytes())
        self.assertEqual((r1['newBatches'], r1['newEvents'], r1['largeFiles']), (batches1, 1, expected_large))

        # 2) 已推送過的批次，下一場回 0 新增與空 largeFiles
        code, ok2, out2 = self.run_v2()
        self.assertEqual((code, ok2.get('status')), (0, 'RUN_OK'), out2)
        self.assertEqual((ok2['newBatches'], ok2['newEvents'], ok2['largeFiles']), ([], 0, []))

        # 3) export 封批後在 collect／push 前失敗（尚未 commit），下一場補推也要報告 largeFiles
        _, _, h_small = self.write_ledger_event('daily', {'large_threshold_test': 'x' * 40})
        real_child = self.app.child

        def fail_collect_once(kind, config, config_path, rid):
            if kind == 'collect':
                return 1, 'simulated_collect_failure', ''
            return real_child(kind, config, config_path, rid)

        self.app.child = fail_collect_once
        self.addCleanup(setattr, self.app, 'child', real_child)
        code, fail_collect, out_c = self.run_v2()
        self.assertEqual((code, fail_collect.get('reasonCode')), (1, 'collect_failed:simulated_collect_failure'), out_c)
        self.app.child = real_child

        # 在測試中以程式內 push 模擬 LARGE_FILE_THRESHOLD 較小門檻，確認 push 端直接由 manifest 計算 largeFiles
        real_thresh = self.app.LARGE_FILE_THRESHOLD
        self.app.LARGE_FILE_THRESHOLD = 10
        self.addCleanup(setattr, self.app, 'LARGE_FILE_THRESHOLD', real_thresh)
        cfg_obj = self.app.load_config(self.v2_config())
        rid_push = '20261211T135500+0800-aaaa9999'
        with self.hold(rid_push, 'collect'), contextlib.redirect_stdout(io.StringIO()):
            self.app.collect(cfg_obj, rid_push)
        # 同時模擬新版 Git 在 push_once 時就順手更新 refs/remotes/origin/data/imap-daily
        real_push_once = self.app.push_once

        def push_once_updates_tracking_ref(pusher, repo, head):
            res = real_push_once(pusher, repo, head)
            if res.returncode == 0:
                pusher.git('update-ref', 'refs/remotes/origin/' + self.app.BRANCH, head, cwd=repo)
            return res

        self.app.push_once = push_once_updates_tracking_ref
        self.addCleanup(setattr, self.app, 'push_once', real_push_once)
        (self.root / 'lock').mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.root / 'lock/run.lock', os.O_RDWR | os.O_CREAT, 0o600)
        gate_file = self.root / 'lock/run.lock.gate'
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            gate_file.write_text(json.dumps({'runId': rid_push, 'phase': 'push', 'pid': os.getppid(),
                                             'pendingAfter': 0}))
            with contextlib.redirect_stdout(io.StringIO()) as pbuf, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self.app.push(cfg_obj, rid_push), 0)
        finally:
            gate_file.unlink(missing_ok=True)
            os.close(fd)
        push_meta = self.app.parse_phase_line(pbuf.getvalue(), 'push')
        self.assertEqual(len(push_meta['newBatches']), 1)
        self.assertEqual(push_meta['newEvents'], 1)
        self.assertEqual(push_meta['largeFiles'][0]['path'], f'daily/{h_small}.json')
        r_push = json.loads((self.state / 'receipts' / (rid_push + '.json')).read_bytes())
        self.assertEqual(r_push['largeFiles'], push_meta['largeFiles'])

    def test_planned_ledger_event_disappearing_between_batches_stops(self):
        p1, _, _ = self.write_ledger_event('daily', {'seq': 1})
        p2, _, _ = self.write_ledger_event('daily', {'seq': 2})
        real_max = self.app.EXPORT_BATCH_MAX_FILES
        real_rename = self.app.rename_new
        deleted = {'done': False}

        def delete_remaining_after_first_seal(src, dst):
            real_rename(src, dst)
            if dst.name.startswith('batch-') and not deleted['done']:
                deleted['done'] = True
                (p2 if p1.name < p2.name else p1).unlink()

        self.app.EXPORT_BATCH_MAX_FILES = 1
        self.app.rename_new = delete_remaining_after_first_seal
        self.addCleanup(setattr, self.app, 'EXPORT_BATCH_MAX_FILES', real_max)
        self.addCleanup(setattr, self.app, 'rename_new', real_rename)
        cfg_obj = self.app.load_config(self.v2_config())
        run_id = '20261211T135800+0800-99990001'
        with self.hold(run_id, 'export'), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, '^source_event_disappeared$'):
                self.app.export_stage(cfg_obj, run_id)

    @unittest.skipUnless(DARWIN, 'sandbox-exec 只在 macOS')
    def test_export_sandbox_blocks_source_writes_network_and_secrets(self):
        cfg = self.app.load_config(self.v2_config())
        src_file, _, _ = self.write_ledger_event('daily', {'ok': 1})
        (self.state / 'y').write_text('y')
        (self.spool / 'z').write_text('z')
        probe = (
            'import socket, sys\n'
            'def can(fn):\n'
            '    try:\n'
            '        fn(); return 1\n'
            '    except OSError:\n'
            '        return 0\n'
            'net = int(socket.socket().connect_ex(("127.0.0.1", 1)) != 1)\n'
            'print('
            'net,'
            'can(lambda: open(sys.argv[1]).read()),'
            'can(lambda: open(sys.argv[2] + "/w", "w").write("1")),'
            'can(lambda: open(sys.argv[3] + "/w", "w").write("1")),'
            'can(lambda: open(sys.argv[4]).read()),'
            'can(lambda: open(sys.argv[5]).read()),'
            'can(lambda: open(sys.argv[6]).read()),'
            'can(lambda: open(sys.argv[7]).read()),'
            'can(lambda: open(sys.argv[8] + "/w", "w").write("1"))'
            ')\n'
        )
        res = subprocess.run(
            ['/usr/bin/sandbox-exec', '-p', self.app.profile('export', cfg), self.app.PYTHON, '-IB', '-c', probe,
             str(src_file), str(self.ledger), str(self.data_state),
             str(self.data_state / 'run.lock'), str(self.root / 'keys/deploy_key'),
             str(self.state / 'y'), str(self.spool / 'z'), str(self.v2_exports)],
            capture_output=True, text=True, check=True,
        ).stdout.split()
        # 網路=0, 讀ledger=1, 寫ledger=0, 寫data/state=0, 讀data/state/run.lock=0, 讀key=0, 讀state=0, 讀spool=0, 寫exports=1
        self.assertEqual(res, ['0', '1', '0', '0', '0', '0', '0', '0', '1'])

        # v2 下 push 也不准讀 exports
        (self.v2_exports / 'x').write_text('x')
        push_read = subprocess.run(
            ['/usr/bin/sandbox-exec', '-p', self.app.profile('push', cfg, '20261211T120000+0800-aaaaaaaa'),
             self.app.PYTHON, '-IB', '-c',
             'import sys\ntry:\n open(sys.argv[1]).read(); print(1)\nexcept OSError:\n print(0)',
             str(self.v2_exports / 'x')],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        self.assertEqual(push_read, '0')


if __name__ == '__main__':
    unittest.main(verbosity=1)
