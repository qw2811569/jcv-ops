#!/usr/bin/env python3
"""Isolated daily-sync locking tests, using the system Bash on macOS and Linux."""
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest


class DailySyncTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='daily sync ')
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        self.archive = home / 'jcv-archive'
        (self.archive / 'logs').mkdir(parents=True)
        self.lock = self.archive / '.daily-sync.lock'
        script = self.archive / 'daily-sync.sh'
        shutil.copyfile(Path(__file__).with_name(script.name), script)
        self.argv = ['/bin/bash', str(script)]
        # The production entry point resets PATH, so define the SSH stub in BASH_ENV.
        init = home / 'test-init.sh'
        init.write_text('ssh() { echo ssh >> "$HOME/ssh-calls"; }\n')
        self.env = {
            'HOME': str(home), 'BASH_ENV': str(init), 'WAIT_TRIES': '1',
            # If the stub is not loaded, real ssh rejects this option without connecting.
            'SYNC_HOST': '-?',
        }
        self.ssh_calls = home / 'ssh-calls'
        self.sync_calls = home / 'sync-calls'
        self.release = home / 'release'
        self.worker_pid = home / 'worker-pid'
        self.worker_signal = home / 'worker-signal'
        sync = self.archive / 'sync-dev-data.sh'
        sync.write_text('''#!/bin/bash
echo sync >> "$HOME/sync-calls"
if [[ -n $HOLD_SYNC ]]; then
  received() {
    printf '%s\\n' "$1" > "$HOME/worker-signal.tmp"
    mv "$HOME/worker-signal.tmp" "$HOME/worker-signal"
  }
  trap 'received TERM' TERM
  trap 'received HUP' HUP
  trap 'received INT' INT
  printf '%s\\n' "$$" > "$HOME/worker-pid.tmp"
  mv "$HOME/worker-pid.tmp" "$HOME/worker-pid"
  until [[ -e $HOME/release ]]; do sleep 0.05; done
fi
echo failed=0
''')
        sync.chmod(0o700)

    def stop(self, process):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            process.kill()  # The script may not have made its own group yet.
        process.communicate(timeout=5)

    def start(self, hold=False, new_session=True, options=()):
        argv = [self.argv[0], *options, self.argv[1]]
        process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   env={**self.env, 'HOLD_SYNC': '1' if hold else ''},
                                   text=True, start_new_session=new_session)
        self.addCleanup(self.stop, process)
        return process

    def result(self, process, status, message):
        output, _ = process.communicate(timeout=10)
        self.assertEqual(process.returncode, status, output)
        self.assertIn(message, output)

    def assert_one_backup(self):
        self.assertEqual(self.ssh_calls.read_text().splitlines(), ['ssh'])
        self.assertEqual(self.sync_calls.read_text().splitlines(), ['sync'])
        self.assertFalse(self.lock.exists())

    def wait_for(self, condition):
        deadline = time.monotonic() + 10
        while not condition():
            if time.monotonic() >= deadline:
                self.fail('timed out waiting for fixture')
            time.sleep(0.02)

    def test_no_lock(self):
        self.result(self.start(), 0, 'exit=0')
        self.assert_one_backup()

    def test_recovers_dead_pid(self):
        owner = self.start(hold=True)
        self.wait_for(self.sync_calls.exists)
        marker, = self.lock.glob('pid.*')
        self.assertEqual(marker.read_text().splitlines()[0], str(owner.pid))
        self.stop(owner)
        self.assertEqual(owner.returncode, -signal.SIGKILL)
        self.assertTrue(marker.exists())
        self.ssh_calls.unlink()
        self.sync_calls.unlink()
        self.result(self.start(), 0, 'cleared stale daily-sync lock')
        self.assert_one_backup()

    def test_recovers_legacy_empty_lock(self):
        self.lock.mkdir()
        self.result(self.start(), 0, 'removed stale empty daily-sync lock')
        self.assert_one_backup()

    def test_live_owner_returns_75(self):
        owner = self.start(hold=True)
        self.wait_for(self.sync_calls.exists)
        self.result(self.start(), 75, f'already running (pid={owner.pid}), skip')
        self.assertTrue(self.lock.is_dir())
        self.release.touch()
        self.result(owner, 0, 'exit=0')
        self.assert_one_backup()

    def test_parent_only_sigkill_keeps_lock_until_worker_exits(self):
        # Start in the caller's group to also exercise manual invocations.
        owner = self.start(hold=True, new_session=False)
        self.addCleanup(self.release.touch)
        self.wait_for(self.worker_pid.exists)
        worker = int(self.worker_pid.read_text())
        self.assertEqual(os.getpgid(worker), owner.pid)
        owner.kill()
        self.assertEqual(owner.wait(timeout=5), -signal.SIGKILL)
        os.kill(worker, 0)
        self.result(self.start(), 75, f'backup workers still running (pgid={owner.pid}), skip')
        self.assertTrue(self.lock.is_dir())
        self.assertEqual(self.ssh_calls.read_text().splitlines(), ['ssh'])
        self.assertEqual(self.sync_calls.read_text().splitlines(), ['sync'])
        self.release.touch()

        def worker_exited():
            state = subprocess.run(['/bin/ps', '-p', str(worker), '-o', 'stat='],
                                   capture_output=True, text=True)
            return state.returncode != 0 or state.stdout.lstrip().startswith('Z')

        self.wait_for(worker_exited)
        self.result(self.start(), 0, 'cleared stale daily-sync lock')
        self.assertFalse(self.lock.exists())
        self.assertEqual(self.sync_calls.read_text().splitlines(), ['sync', 'sync'])

    def check_parent_signal(self, sig):
        owner = self.start(hold=True)
        self.wait_for(self.worker_pid.exists)
        owner.send_signal(sig)
        # The worker traps the forwarded signal but remains alive until released.
        self.wait_for(self.worker_signal.exists)
        self.assertEqual(self.worker_signal.read_text().strip(), sig.name[3:])
        self.result(self.start(), 75, f'already running (pid={owner.pid}), skip')
        self.assertTrue(self.lock.is_dir())
        self.release.touch()
        output, _ = owner.communicate(timeout=10)
        self.assertEqual(owner.returncode, 128 + sig, output)
        self.assert_one_backup()

    def test_parent_only_term_waits_for_worker(self):
        self.check_parent_signal(signal.SIGTERM)

    def test_parent_only_hup_waits_for_worker(self):
        self.check_parent_signal(signal.SIGHUP)

    def test_parent_only_int_waits_for_worker(self):
        self.check_parent_signal(signal.SIGINT)

    def test_stale_boot_stamp_ignores_reused_pgid(self):
        owner = self.start(hold=True)
        self.wait_for(self.worker_pid.exists)
        worker = int(self.worker_pid.read_text())
        marker, = self.lock.glob('pid.*')
        fields = marker.read_text().splitlines()
        self.assertTrue(fields[3], 'expected a boot stamp on macOS and Linux')
        owner.kill()
        self.assertEqual(owner.wait(timeout=5), -signal.SIGKILL)
        self.assertEqual(os.getpgid(worker), owner.pid)
        # Model a lock from a previous boot whose PGID now has unrelated members.
        fields[3] = 'previous-boot'
        marker.write_text('\n'.join(fields) + '\n')
        self.result(self.start(), 0, 'cleared stale daily-sync lock')
        self.assertFalse(self.lock.exists())

    def check_bash_options(self, options):
        owner = self.start(hold=True, options=options)
        self.wait_for(self.worker_pid.exists)
        self.result(self.start(), 75, f'already running (pid={owner.pid}), skip')
        self.release.touch()
        self.result(owner, 0, 'exit=0')
        self.assert_one_backup()

    def test_bash_x_invocation(self):
        self.check_bash_options(('-x',))

    def test_bash_double_dash_invocation(self):
        self.check_bash_options(('--',))

    def test_pid_reused_by_unrelated_process(self):
        self.lock.mkdir()
        pid = os.getpid()
        identity = subprocess.check_output(
            ['/bin/ps', '-ww', '-p', str(pid), '-o', 'lstart=', '-o', 'command='],
            env={'TZ': 'UTC0', 'LC_ALL': 'C'}, text=True,
        )
        (self.lock / f'pid.{pid}.abcdefghij').write_text(f'{pid}\n{identity}{self.argv[1]}\n')
        self.result(self.start(), 0, 'cleared stale daily-sync lock')
        self.assert_one_backup()

    def test_reaps_only_dead_staging_directories(self):
        dead = subprocess.Popen(['/usr/bin/true'])
        dead.wait(timeout=5)
        empty = self.archive / f'{self.lock.name}.{dead.pid}.abcdefghij'
        populated = self.archive / f'{self.lock.name}.{dead.pid}.klmnopqrst'
        live = self.archive / f'{self.lock.name}.{os.getpid()}.abcdefghij'
        for stage in (empty, populated, live):
            stage.mkdir()
        (populated / f'pid.{dead.pid}.klmnopqrst').write_text(f'{dead.pid}\n')
        self.result(self.start(), 0, 'removed stale daily-sync staging directory')
        self.assertFalse(empty.exists())
        self.assertFalse(populated.exists())
        self.assertTrue(live.is_dir())
        self.assert_one_backup()

    def test_concurrent_recovery_has_one_winner(self):
        self.lock.mkdir()
        (self.lock / 'pid').write_text('999999999\n')
        contenders = [self.start(hold=True) for _ in range(6)]
        self.wait_for(lambda: sum(p.poll() is None for p in contenders) <= 1)
        winner, = [p for p in contenders if p.poll() is None]
        self.assertTrue(self.lock.is_dir())
        for process in contenders:
            if process is not winner:
                self.result(process, 75, f'already running (pid={winner.pid}), skip')
        self.release.touch()
        self.result(winner, 0, 'exit=0')
        self.assert_one_backup()


if __name__ == '__main__':
    unittest.main(verbosity=2)
