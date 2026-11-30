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
        self.app = load(self.program, 'macos_backup_copy')
        self.app.REQUIRE_DARWIN = False
        self.app.taipei = lambda: True
        self.app.is_mount = lambda path: Path(path) == self.root / 'vol'
        self.uuid = '11111111-2222-3333-4444-555555555555'
        self.volume = {'MountPoint': str(self.root / 'vol'), 'VolumeUUID': self.uuid, 'GlobalPermissionsEnabled': True}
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
        (self.root / 'keys').mkdir()
        self.pinned = []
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
                 'key': str(self.root / 'keys/deploy_key'), 'knownHosts': str(HERE / 'known_hosts.github'),
                 'remote': str(self.remote), 'dailyGate': None, 'collectUser': '_jcvimapcollect',
                 'pushUser': '_jcvimappush', 'oversizeEvents': self.pinned}
        value.update(change)
        path = self.root / 'config.json'
        path.write_text(json.dumps(value))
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

    def pin(self, path, row):
        self.pinned.append({'batch': path.name, 'path': row['path'], 'sha256': row['sha256'], 'bytes': row['bytes']})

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
            rows, raws, directories, _ = self.app.walk_batch(path, path.name, {}, owner)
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

    def test_big_event_linux_refuses_macos_only_when_pinned(self):
        path, rows = self.batch(events=(), big=BIG)
        self.assertEqual(self.both(path)[0], 'batch_size_limit')
        self.assertEqual(self.both(path)[1], 'batch_size_limit')     # 沒釘：macOS 仍守 16 MiB
        allow = {(path.name, 'events/' + rows[0]['path']): (rows[0]['sha256'], BIG)}
        result, raws, directories, _ = self.app.walk_batch(path, path.name, allow, (os.getuid(), os.getgid()))
        self.app.validate(result, raws, directories)
        self.assertEqual(result['events/' + rows[0]['path']], (rows[0]['sha256'], BIG))
        wrong = {key: ('0' * 64, BIG) for key in allow}
        with self.assertRaisesRegex(RuntimeError, 'oversize_not_pinned'):
            self.app.walk_batch(path, path.name, wrong, None)
        other = {key: (rows[0]['sha256'], BIG + 1) for key in allow}
        with self.assertRaisesRegex(RuntimeError, 'batch_size_limit'):
            self.app.walk_batch(path, path.name, other, None)

    def test_batch_total_and_pinned_ceiling_unchanged(self):
        path, rows = self.batch(events=())
        events = path / 'events/daily'
        events.mkdir(mode=0o700, exist_ok=True)
        allow = {}
        for index in range(3):      # 3 × 60 MiB 稀疏檔 > 128 MiB；fstat 先擋，不需真的讀
            name = f'{index:064x}.json'
            with open(events / name, 'wb') as handle:
                handle.truncate(60 * 1024 * 1024)
            allow[(path.name, 'events/daily/' + name)] = (index, 60 * 1024 * 1024)
        with self.assertRaisesRegex(RuntimeError, 'batch_size_limit'):
            self.app.walk_batch(path, path.name, allow, None)
        self.pinned = [{'batch': path.name, 'path': 'daily/' + 'a' * 64 + '.json', 'sha256': 'a' * 64,
                        'bytes': 64 * 1024 * 1024 + 1}]
        self.assertEqual(self.run_app('audit', '--config', str(self.config()))[1]['reasonCode'], 'config_oversize')


class Config(Case):
    def test_refuses_unsafe_configs(self):
        cases = {'config_path_spool': {'spool': str(self.spool) + '/../spool'},
                 'remote_not_allowed': {'remote': 'git@github.com:someone/else.git'},
                 'daily_gate_not_supported_yet': {'dailyGate': '/opt/jcv-imap/bin/imap-reader-gate.py'},
                 'config_paths_overlap': {'spool': str(self.data / 'spool')},
                 'config_same_user': {'pushUser': '_jcvimapcollect'},
                 'config_sources_outside_data': {'exports': str(self.root / 'spool')},
                 'config_keys': {'extra': 1}}
        for code, change in cases.items():
            with self.subTest(code=code):
                self.assertEqual(self.run_app('audit', '--config', str(self.config(**change)))[1]['reasonCode'], code)
        link = self.root / 'link'
        link.symlink_to(self.spool)
        self.assertEqual(self.run_app('audit', '--config', str(self.config(spool=str(link))))[1]['reasonCode'],
                         'config_path_spool')


class Run(Case):
    def test_round_trip_with_pinned_big_event_then_no_change(self):
        big, rows = self.batch('20261128T002600', 'e903812f', events=({'k': 1},), big=BIG)
        self.pin(big, rows[1])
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
        self.volume['VolumeUUID'] = self.uuid
        self.volume['GlobalPermissionsEnabled'] = False
        self.assertEqual(self.run_once()[1]['reasonCode'], 'mount_ownership_disabled')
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

    def test_unpinned_big_event_fails_collect_not_skipped(self):
        self.batch('20261128T002600', 'e903812f', big=BIG)
        self.batch()
        last = self.run_once()[1]
        self.assertEqual(last['reasonCode'], 'collect_failed:batch_size_limit:batch-20261128T002600+0800-e903812f')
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

    def collect(self, run_id):
        config = self.app.load_config(self.config())
        with contextlib.redirect_stdout(io.StringIO()):
            self.app.collect(config, run_id)
        return config

    def push(self, config, run_id):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return self.app.push(config, run_id)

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
        with self.assertRaisesRegex(RuntimeError, 'remote_blob_mismatch'):
            self.push(config, run_id)


class Audit(Case):
    def test_reports_exported_set_and_oversize(self):
        big, rows = self.batch('20261128T002600', 'e903812f', events=({'k': 1},), big=BIG)
        self.batch()
        (self.ledger / 'daily' / ('f' * 64 + '.json')).write_bytes(b'{}')
        code, report, out = self.run_app('audit', '--config', str(self.config()))
        self.assertEqual((code, report['status']), (0, 'PASS'), out)
        self.assertEqual((report['batches'], report['exportedEvents'], report['ledgerEventsNotYetExported']), (2, 3, 1))
        self.assertEqual(report['oversizeEvents'], [{'batch': big.name, 'path': rows[1]['path'],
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


class RootMode(Case):
    """以 mock 模擬 root：子程序一定降成各自帳號、清空附加群組；設定或程式不是 root 擁有就拒。"""

    def test_children_drop_to_separate_accounts(self):
        from unittest import mock
        config = self.app.load_config(self.config())
        accounts = {'_jcvimapcollect': (461, 461), '_jcvimappush': (462, 462)}
        seen = []

        def fake_run(argv, **kwargs):
            seen.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, '{"status": "ok"}\n', '')
        with mock.patch.object(self.app.os, 'geteuid', return_value=0), \
                mock.patch.object(self.app.pwd, 'getpwnam',
                                  side_effect=lambda n: mock.Mock(pw_uid=accounts[n][0], pw_gid=accounts[n][1])), \
                mock.patch.object(self.app.subprocess, 'run', side_effect=fake_run):
            self.app.child('collect', config, self.root / 'config.json', '20261201T170500+0800-aaaaaaaa')
            self.app.child('push', config, self.root / 'config.json', '20261201T170500+0800-aaaaaaaa')
        (collect_argv, collect), (push_argv, push) = seen
        self.assertEqual((collect['user'], collect['group'], collect['extra_groups']), (461, 461, []))
        self.assertEqual((push['user'], push['group'], push['extra_groups']), (462, 462, []))
        self.assertEqual(collect['env']['HOME'], str(self.spool))
        self.assertNotIn('GIT_SSH_COMMAND', push['env'])
        if DARWIN:
            self.assertEqual(collect_argv[0], '/usr/bin/sandbox-exec')
            self.assertIn('(deny network*)', collect_argv[2])
            self.assertNotIn('(deny network*)', push_argv[2])
        accounts['_jcvimappush'] = (0, 0)
        with mock.patch.object(self.app.os, 'geteuid', return_value=0), \
                mock.patch.object(self.app.pwd, 'getpwnam',
                                  side_effect=lambda n: mock.Mock(pw_uid=accounts[n][0], pw_gid=accounts[n][1])):
            with self.assertRaisesRegex(RuntimeError, 'service_account_is_root'):
                self.app.child('push', config, self.root / 'config.json', '20261201T170500+0800-aaaaaaaa')

    def test_root_run_requires_root_owned_program_and_config(self):
        from unittest import mock
        with mock.patch.object(self.app.os, 'geteuid', return_value=0):
            self.assertEqual(self.run_once()[1]['reasonCode'], 'program_or_config_not_root_owned')
        self.assertEqual(self.sealed(), [])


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
        self.assertEqual(plist['ProgramArguments'], ['/usr/bin/python3', '-IB', '/Library/JCV/imap-backup/macos-backup.py',
                                                     'run', '--config', '/Library/JCV/imap-backup/config.json'])
        self.assertEqual((plist['UserName'], plist['RunAtLoad']), ('root', False))

    def test_plist_static_fields_everywhere(self):
        plist = plistlib.loads((HERE / 'macos/tw.jcv.imap-backup.plist').read_bytes())
        self.assertEqual(plist['Label'], 'tw.jcv.imap-backup')
        self.assertNotIn('KeepAlive', plist)

    def test_linux_program_untouched_by_macos_path(self):
        linux = (HERE / 'imap-backup.py').read_text()
        self.assertIn("MAX_FILE, MAX_BATCH, MAX_ENTRIES = 16 * 1024 * 1024, 128 * 1024 * 1024, 40000", linux)
        self.assertEqual((self.app.MAX_FILE, self.app.MAX_BATCH, self.app.MAX_ENTRIES),
                         (16 * 1024 * 1024, 128 * 1024 * 1024, 40000))


if __name__ == '__main__':
    unittest.main(verbosity=1)
