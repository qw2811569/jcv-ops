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
import shutil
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
        self.app.REQUIRE_DARWIN = False
        self.app.taipei = lambda: True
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
            result = subprocess.run(['/usr/bin/python3', '-IB', str(self.program), kind, '--config', str(config),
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
            return subprocess.run(['/usr/bin/sandbox-exec', '-p', self.app.profile(kind, config), '/usr/bin/python3', '-IB',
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
                               '/usr/bin/python3', '-IB', '-c', reader, str(current / 'collect.json'),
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


if __name__ == '__main__':
    unittest.main(verbosity=1)
