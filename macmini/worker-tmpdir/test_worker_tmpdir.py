#!/usr/bin/env python3
"""Isolated tests for macmini/worker-tmpdir/worker-tmpdir.zsh and install.sh.

All temporary files live strictly inside REPO_ROOT/.tmp and each test cleans up
only its own TemporaryDirectory. Never touches real ~/.zshenv or /Volumes/JCV-Projects.
"""

import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
TMP_BASE = REPO_ROOT / ".tmp"
ZSH_SCRIPT = HERE / "worker-tmpdir.zsh"
INSTALL_SCRIPT = HERE / "install.sh"
ZSH_BIN = shutil.which("zsh") or ("/bin/zsh" if Path("/bin/zsh").is_file() else None)
if ZSH_BIN is None and (os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS")):
    raise RuntimeError("zsh is required for worker-tmpdir CI")
BASH_BIN = "/bin/bash" if Path("/bin/bash").is_file() else shutil.which("bash")
PROD_PREFIX_LEN = len("/Volumes/JCV-Projects/cache/tmp/")
VALID_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
# Guard against hangs without treating a busy VM as a performance failure.
SUBPROCESS_TIMEOUT = float(os.environ.get("JCV_TEST_SUBPROCESS_TIMEOUT", "120"))
if not math.isfinite(SUBPROCESS_TIMEOUT) or SUBPROCESS_TIMEOUT <= 0:
    raise ValueError("JCV_TEST_SUBPROCESS_TIMEOUT must be finite and positive")


def ensure_repo_tmp() -> Path:
    if TMP_BASE.is_symlink():
        raise RuntimeError(f"Refusing symlink .tmp dir: {TMP_BASE}")
    TMP_BASE.mkdir(mode=0o700, exist_ok=True)
    return TMP_BASE


class WorkerTmpdirTestBase(unittest.TestCase):
    def setUp(self):
        ensure_repo_tmp()
        self.td = tempfile.TemporaryDirectory(prefix="worker-tmpdir-test-", dir=TMP_BASE)
        self.root = Path(self.td.name)
        self.addCleanup(self._cleanup_root)
        self.home = self.root / "home"
        self.home.mkdir(mode=0o755)
        self.ssd = self.root / "ssd"
        self.ssd.mkdir(mode=0o755)
        self.orig_tmp = self.root / "orig_tmp"
        self.orig_tmp.mkdir(mode=0o700)
        self.parent_dev = str(os.lstat(self.ssd.parent).st_dev + 99999)

    def _cleanup_root(self):
        for p in [self.root, *self.root.rglob("*")]:
            if not p.is_symlink():
                try:
                    os.chmod(p, 0o700 if p.is_dir() else 0o600)
                except OSError:
                    pass
        self.td.cleanup()

    def base_env(self, *, mounted=True, task=None, extra=None):
        env = {
            "HOME": str(self.home),
            "ZDOTDIR": str(self.home),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LC_ALL": "C",
            "TMPDIR": str(self.orig_tmp),
            "TMP": str(self.orig_tmp),
            "TEMP": str(self.orig_tmp),
            "JCV_WORKER_TMPDIR_SSD_ROOT": str(self.ssd),
        }
        if mounted:
            env["JCV_WORKER_TMPDIR_FAKE_PARENT_DEV"] = self.parent_dev
        if task is not None:
            env["HERDR_BROWSER_TASK"] = task
        if extra:
            env.update(extra)
        return env

    def run_zsh_source(self, env, snippet="", script_path=ZSH_SCRIPT):
        if ZSH_BIN is None:
            self.skipTest("zsh not available on this host")
        cmd = [
            ZSH_BIN,
            "-f",
            "-c",
            f'source "{script_path}"; printf "TMPDIR=%s\\nTMP=%s\\nTEMP=%s\\n" "${{TMPDIR:-}}" "${{TMP:-}}" "${{TEMP:-}}" ; {snippet}',
        ]
        return subprocess.run(cmd, env=env, capture_output=True, text=True, check=False, timeout=SUBPROCESS_TIMEOUT)

    def parse_vars(self, stdout: str) -> dict:
        out = {}
        for line in stdout.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k] = v
        return out


@unittest.skipIf(ZSH_BIN is None, "zsh not installed on this runner")
class WorkerZshTests(WorkerTmpdirTestBase):
    def test_zsh_syntax(self):
        res_zsh = subprocess.run([ZSH_BIN, "-n", str(ZSH_SCRIPT)], capture_output=True, text=True, check=False)
        self.assertEqual(res_zsh.returncode, 0, res_zsh.stderr)

    def test_no_ticket_or_empty_keeps_original_tmpdir_and_silent(self):
        for task in (None, ""):
            with self.subTest(task=task):
                env = self.base_env(mounted=True, task=task)
                res = self.run_zsh_source(env)
                self.assertEqual(res.returncode, 0)
                self.assertEqual(res.stderr, "")
                vals = self.parse_vars(res.stdout)
                self.assertEqual(vals["TMPDIR"], str(self.orig_tmp))
                self.assertEqual(vals["TMP"], str(self.orig_tmp))
                self.assertEqual(vals["TEMP"], str(self.orig_tmp))
                self.assertFalse((self.ssd / "cache").exists())

    def test_valid_ticket_creates_0700_dir_and_does_not_shadow_stat(self):
        env = self.base_env(mounted=True, task="Volumes-JCV-Projects-app-jcv-podcast#37")
        res = self.run_zsh_source(
            env,
            snippet='source "' + str(ZSH_SCRIPT) + '"; printf "STAT=%s\\n" "$(whence -w stat)"',
        )
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stderr, "")
        vals = self.parse_vars(res.stdout)
        expected = f"{self.ssd}/cache/tmp/jcv-podcast-37/"
        self.assertEqual(vals["TMPDIR"], expected)
        self.assertEqual(vals["TMP"], expected)
        self.assertEqual(vals["TEMP"], expected)
        self.assertEqual(vals["STAT"], "stat: command")

        target = Path(expected)
        self.assertTrue(target.is_dir())
        self.assertFalse(target.is_symlink())
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o700)

    def test_caller_set_eu_preserved(self):
        env_with = self.base_env(mounted=True, task="Volumes-JCV-Projects-app-jcv-ops#12")
        res_with = subprocess.run(
            [ZSH_BIN, "-f", "-c", f'set -eu; source "{ZSH_SCRIPT}"; printf "OK:%s\\n" "$TMPDIR"'],
            env=env_with,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_with.returncode, 0, res_with.stderr)
        self.assertEqual(res_with.stdout.strip(), f"OK:{self.ssd}/cache/tmp/jcv-ops-12/")

        env_without = self.base_env(mounted=True, task=None)
        res_without = subprocess.run(
            [ZSH_BIN, "-f", "-c", f'set -eu; unset HERDR_BROWSER_TASK 2>/dev/null || true; source "{ZSH_SCRIPT}"; echo OK'],
            env=env_without,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_without.returncode, 0, res_without.stderr)
        self.assertEqual(res_without.stdout.strip(), "OK")

    def test_malicious_and_malformed_tickets_ignored(self):
        bad_tasks = [
            "../evil#1",
            "Volumes-JCV-Projects-app-foo/../bar#1",
            "Volumes-JCV-Projects-app-foo/bar#1",
            "Volumes-JCV-Projects-app-foo#1/../../etc",
            "Volumes-JCV-Projects-app-foo#1;id",
            "Volumes-JCV-Projects-app-foo#$(id)",
            "Volumes-JCV-Projects-app-foo#abc",
            "Volumes-JCV-Projects-app-foo#",
            "#37",
            "Volumes-JCV-Projects-app-foo",
            "Volumes-JCV-Projects-app-foo#1#2",
            "..#1",
            ".hidden#1",
            "-flag#1",
            "Volumes-JCV-Projects-app-foo#1\nbar",
            "Volumes-JCV-Projects-app-foo bar#1",
            "Volumes-JCV-Projects-app-#1",
        ]
        for task in bad_tasks:
            with self.subTest(task=task):
                env = self.base_env(mounted=True, task=task)
                res = self.run_zsh_source(env)
                self.assertEqual(res.returncode, 0)
                self.assertEqual(res.stderr, "")
                vals = self.parse_vars(res.stdout)
                self.assertEqual(vals["TMPDIR"], str(self.orig_tmp))
                self.assertFalse((self.ssd / "cache").exists())

    def test_unmounted_missing_ssd_never_created(self):
        missing_ssd = self.root / "missing_ssd"
        env = self.base_env(mounted=True, task="Volumes-JCV-Projects-app-jcv-podcast#37", extra={
            "JCV_WORKER_TMPDIR_SSD_ROOT": str(missing_ssd),
        })
        res = self.run_zsh_source(env)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stderr, "")
        self.assertEqual(self.parse_vars(res.stdout)["TMPDIR"], str(self.orig_tmp))
        self.assertFalse(missing_ssd.exists())

    def test_unmounted_same_filesystem_dir_rejected(self):
        # Omit JCV_WORKER_TMPDIR_FAKE_PARENT_DEV so zstat sees ssd.st_dev == ssd.parent.st_dev
        env = self.base_env(mounted=False, task="Volumes-JCV-Projects-app-jcv-podcast#37")
        res = self.run_zsh_source(env)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stderr, "")
        self.assertEqual(self.parse_vars(res.stdout)["TMPDIR"], str(self.orig_tmp))
        self.assertFalse((self.ssd / "cache").exists())

    def test_insufficient_permissions_on_parent_or_target(self):
        # Case 1: cache/tmp is read-only (0500) -> cannot create target subdir
        tmp_root = self.ssd / "cache" / "tmp"
        tmp_root.mkdir(parents=True, mode=0o700)
        tmp_root.chmod(0o500)
        env = self.base_env(mounted=True, task="Volumes-JCV-Projects-app-jcv-podcast#37")
        res = self.run_zsh_source(env)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stderr, "")
        self.assertEqual(self.parse_vars(res.stdout)["TMPDIR"], str(self.orig_tmp))
        self.assertFalse((tmp_root / "jcv-podcast-37").exists())

        # Case 2: pre-existing target subdir is 0500 -> rejected, not chmodded
        tmp_root.chmod(0o700)
        target = tmp_root / "jcv-podcast-37"
        target.mkdir(mode=0o500)
        target.chmod(0o500)
        res2 = self.run_zsh_source(env)
        self.assertEqual(res2.returncode, 0)
        self.assertEqual(res2.stderr, "")
        self.assertEqual(self.parse_vars(res2.stdout)["TMPDIR"], str(self.orig_tmp))
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o500)

    def test_other_uid_owned_target_rejected(self):
        target = self.ssd / "cache" / "tmp" / "jcv-podcast-37"
        target.mkdir(parents=True, mode=0o700)
        env = self.base_env(
            mounted=True,
            task="Volumes-JCV-Projects-app-jcv-podcast#37",
            extra={"JCV_WORKER_TMPDIR_FAKE_EUID": str(os.geteuid() + 1)},
        )
        res = self.run_zsh_source(env)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stderr, "")
        self.assertEqual(self.parse_vars(res.stdout)["TMPDIR"], str(self.orig_tmp))

    def test_symlinks_and_nondir_rejected_and_loose_mode_tightened(self):
        real_elsewhere = self.root / "elsewhere"
        real_elsewhere.mkdir(mode=0o700)

        # 1. SSD root symlink
        ssd_link = self.root / "ssd_link"
        ssd_link.symlink_to(self.ssd)
        env_link_ssd = self.base_env(mounted=True, task="Volumes-JCV-Projects-app-jcv-podcast#37", extra={
            "JCV_WORKER_TMPDIR_SSD_ROOT": str(ssd_link),
        })
        res = self.run_zsh_source(env_link_ssd)
        self.assertEqual(self.parse_vars(res.stdout)["TMPDIR"], str(self.orig_tmp))

        # 2. cache symlink
        (self.ssd / "cache").symlink_to(real_elsewhere)
        env = self.base_env(mounted=True, task="Volumes-JCV-Projects-app-jcv-podcast#37")
        res = self.run_zsh_source(env)
        self.assertEqual(self.parse_vars(res.stdout)["TMPDIR"], str(self.orig_tmp))
        (self.ssd / "cache").unlink()

        # 3. cache/tmp symlink
        (self.ssd / "cache").mkdir(mode=0o755)
        (self.ssd / "cache" / "tmp").symlink_to(real_elsewhere)
        res = self.run_zsh_source(env)
        self.assertEqual(self.parse_vars(res.stdout)["TMPDIR"], str(self.orig_tmp))
        (self.ssd / "cache" / "tmp").unlink()

        # 4. target symlink
        (self.ssd / "cache" / "tmp").mkdir(mode=0o700)
        (self.ssd / "cache" / "tmp" / "jcv-podcast-37").symlink_to(real_elsewhere)
        res = self.run_zsh_source(env)
        self.assertEqual(self.parse_vars(res.stdout)["TMPDIR"], str(self.orig_tmp))
        (self.ssd / "cache" / "tmp" / "jcv-podcast-37").unlink()

        # 5. target regular file
        (self.ssd / "cache" / "tmp" / "jcv-podcast-37").write_text("file", encoding="utf-8")
        res = self.run_zsh_source(env)
        self.assertEqual(self.parse_vars(res.stdout)["TMPDIR"], str(self.orig_tmp))
        (self.ssd / "cache" / "tmp" / "jcv-podcast-37").unlink()

        # 6. pre-existing loose 0755 cache/tmp and target dirs owned by self -> tightened to 0700 and accepted
        (self.ssd / "cache" / "tmp").chmod(0o755)
        target = self.ssd / "cache" / "tmp" / "jcv-podcast-37"
        target.mkdir(mode=0o755)
        target.chmod(0o755)
        res = self.run_zsh_source(env)
        self.assertEqual(self.parse_vars(res.stdout)["TMPDIR"], f"{target}/")
        self.assertEqual(stat.S_IMODE((self.ssd / "cache" / "tmp").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o700)

    def test_full_task_binding_and_reserved_hash_names(self):
        def lookup(key):
            res = self.run_zsh_source(self.base_env(task=key))
            self.assertEqual((res.returncode, res.stderr), (0, ""))
            vals = self.parse_vars(res.stdout)
            self.assertEqual(vals["TMPDIR"], vals["TMP"])
            self.assertEqual(vals["TMPDIR"], vals["TEMP"])
            return Path(vals["TMPDIR"])

        prefix = "Volumes-JCV-Projects-app-"
        keys = [
            prefix + "jcv-courses#2", "Volumes-JCV-Projects-jcv-courses#2",
            "jcv-courses#2", "jcv-courses.bak-private-20261209#2",
            prefix + "jcv-courses.bak-private-20261209#2",
            prefix + "jcv-courses.bak-e9ec5354#2",
            prefix + "JCV-COURSES#2",
        ]
        targets = [lookup(key) for key in keys]
        self.assertNotIn(self.orig_tmp, targets)
        self.assertEqual(len({t.name.lower() for t in targets}), len(keys))
        for key, target in zip(keys, targets):
            self.assertEqual(lookup(key), target)
            self.assertEqual((target / ".herdr-task").read_bytes(), key.encode())

        marker = targets[0] / ".herdr-task"
        for invalid in (keys[1].encode(), keys[0].encode() + b"\n", b""):
            marker.write_bytes(invalid)
            self.assertEqual(lookup(keys[0]), self.orig_tmp)
            self.assertEqual(marker.read_bytes(), invalid)
        marker.unlink()
        marker.symlink_to(self.root / "missing")
        self.assertEqual(lookup(keys[0]), self.orig_tmp)
        self.assertFalse(marker.exists())

    def test_path_length_limit_and_collision_resistance(self):
        tasks = [
            "Volumes-JCV-Projects-app-jcv-podcast#37",
            "Volumes-JCV-Projects-app-jcv-courses.bak-private-20261209#2",
            "Volumes-JCV-Projects-app-jcv-courses.bak-private-20261208#2",
            "Volumes-JCV-Projects-app-" + ("a" * 70) + "-alpha#1",
            "Volumes-JCV-Projects-app-" + ("a" * 70) + "-beta#1",
            "Volumes-JCV-Projects-app-super-long-repo-name#1234567890123456789012345",
        ]
        seen_names = {}
        for task in tasks:
            with self.subTest(task=task):
                env = self.base_env(mounted=True, task=task)
                res1 = self.run_zsh_source(env)
                res2 = self.run_zsh_source(env)
                self.assertEqual(res1.returncode, 0)
                self.assertEqual(res1.stderr, "")
                t1 = self.parse_vars(res1.stdout)["TMPDIR"]
                t2 = self.parse_vars(res2.stdout)["TMPDIR"]
                self.assertEqual(t1, t2)
                dirname = Path(t1).name
                self.assertRegex(dirname, VALID_NAME_RE)
                self.assertNotIn("..", dirname)
                self.assertFalse(dirname.startswith((".", "-")))
                prod_len = PROD_PREFIX_LEN + len(dirname) + 1
                self.assertLessEqual(prod_len, 60, f"path too long ({prod_len}): {dirname}")
                self.assertNotIn(dirname, seen_names, f"collision between {task} and {seen_names.get(dirname)}")
                seen_names[dirname] = task
        self.assertEqual(
            seen_names.get("jcv-courses.bak-e9ec5354-2"),
            "Volumes-JCV-Projects-app-jcv-courses.bak-private-20261209#2",
        )


class InstallScriptTests(WorkerTmpdirTestBase):
    def test_install_script_syntax(self):
        res_bash = subprocess.run([BASH_BIN, "-n", str(INSTALL_SCRIPT)], capture_output=True, text=True, check=False)
        self.assertEqual(res_bash.returncode, 0, res_bash.stderr)

    def run_install(self, *args):
        cmd = [
            BASH_BIN,
            str(INSTALL_SCRIPT),
            *args,
            "--home",
            str(self.home),
            "--ssd-root",
            str(self.ssd),
            "--python-bin",
            sys.executable,
        ]
        return subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=SUBPROCESS_TIMEOUT)

    def test_check_apply_idempotent_and_byte_exact_rollback_with_newline(self):
        zshenv = self.home / ".zshenv"
        original = b"# existing config\nexport FOO='bar'\n"
        zshenv.write_bytes(original)
        zshenv.chmod(0o640)

        # Before install: --check returns 2 and creates nothing
        chk0 = self.run_install("--check")
        self.assertEqual(chk0.returncode, 2, chk0.stderr)
        self.assertIn("STATUS=NOT_INSTALLED", chk0.stdout)
        self.assertFalse((self.home / ".local").exists())
        self.assertEqual(zshenv.read_bytes(), original)

        # Apply
        app1 = self.run_install("--apply")
        self.assertEqual(app1.returncode, 0, app1.stderr)
        self.assertIn("STATUS=APPLIED", app1.stdout)

        installed_zsh = self.home / ".local" / "share" / "jcv-worker-tmpdir" / "worker-tmpdir.zsh"
        self.assertTrue(installed_zsh.is_file())
        self.assertFalse(installed_zsh.is_symlink())
        self.assertEqual(installed_zsh.read_bytes(), ZSH_SCRIPT.read_bytes())
        zshenv_text = zshenv.read_text(encoding="utf-8")
        self.assertNotIn(".worktrees", zshenv_text)
        self.assertIn("${HOME}/.local/share/jcv-worker-tmpdir/worker-tmpdir.zsh", zshenv_text)

        # --check after apply -> 0
        chk1 = self.run_install("--check")
        self.assertEqual(chk1.returncode, 0, chk1.stderr)
        self.assertIn("STATUS=INSTALLED", chk1.stdout)

        # Repeat --apply -> idempotent, no duplicate block
        after_first = zshenv.read_bytes()
        app2 = self.run_install("--apply")
        self.assertEqual(app2.returncode, 0, app2.stderr)
        self.assertIn("STATUS=ALREADY_INSTALLED", app2.stdout)
        self.assertEqual(zshenv.read_bytes(), after_first)
        self.assertEqual(zshenv_text.count("# >>> jcv-worker-tmpdir >>>"), 1)

        # End-to-end zsh -ic loading fake HOME/.zshenv
        if ZSH_BIN is not None:
            env = self.base_env(mounted=True, task="Volumes-JCV-Projects-app-jcv-podcast#37")
            res = subprocess.run(
                [ZSH_BIN, "-ic", 'printf "TMPDIR=%s\\n" "$TMPDIR"; exit'],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(f"TMPDIR={self.ssd}/cache/tmp/jcv-podcast-37/", res.stdout)

        # Rollback -> exact byte-for-byte + mode match
        rb1 = self.run_install("--rollback")
        self.assertEqual(rb1.returncode, 0, rb1.stderr)
        self.assertIn("STATUS=ROLLED_BACK", rb1.stdout)
        self.assertEqual(zshenv.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(zshenv.stat().st_mode), 0o640)
        self.assertFalse(installed_zsh.exists())

        chk2 = self.run_install("--check")
        self.assertEqual(chk2.returncode, 2)
        self.assertIn("STATUS=NOT_INSTALLED", chk2.stdout)

        # Repeat rollback -> idempotent
        rb2 = self.run_install("--rollback")
        self.assertEqual(rb2.returncode, 0, rb2.stderr)
        self.assertIn("STATUS=ALREADY_ABSENT", rb2.stdout)
        self.assertEqual(zshenv.read_bytes(), original)

    def test_byte_exact_rollback_without_trailing_newline(self):
        zshenv = self.home / ".zshenv"
        original = b"export NO_TRAILING_NL=1"
        zshenv.write_bytes(original)

        self.assertEqual(self.run_install("--apply").returncode, 0)
        self.assertEqual(self.run_install("--apply").returncode, 0)
        self.assertEqual(self.run_install("--rollback").returncode, 0)
        self.assertEqual(zshenv.read_bytes(), original)

    def test_apply_and_rollback_when_zshenv_initially_absent(self):
        zshenv = self.home / ".zshenv"
        self.assertFalse(zshenv.exists())
        self.assertEqual(self.run_install("--apply").returncode, 0)
        self.assertTrue(zshenv.is_file())
        self.assertEqual(self.run_install("--check").returncode, 0)
        self.assertEqual(self.run_install("--rollback").returncode, 0)
        self.assertFalse(zshenv.exists())
        self.assertEqual(self.run_install("--check").returncode, 2)

    def test_rollback_preserves_user_edits_added_after_apply(self):
        zshenv = self.home / ".zshenv"
        zshenv.write_bytes(b"export A=1\n")
        self.assertEqual(self.run_install("--apply").returncode, 0)
        with zshenv.open("ab") as f:
            f.write(b"export B=2\n")
        self.assertEqual(self.run_install("--rollback").returncode, 0)
        self.assertEqual(zshenv.read_bytes(), b"export A=1\nexport B=2\n")

    def test_reinstall_after_rollback_preserves_later_user_file(self):
        env = self.home / ".zshenv"
        backups = self.home / ".local/share/jcv-worker-tmpdir/backups"
        for original in (None, b"", b"export SECOND=2"):
            if original is not None:
                env.write_bytes(original)
                env.chmod(0o640)
            self.assertEqual(self.run_install("--apply").returncode, 0)
            self.assertEqual(self.run_install("--rollback").returncode, 0)
            if original is None:
                self.assertFalse(env.exists())
            else:
                self.assertEqual(env.read_bytes(), original)
                self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o640)
        self.assertEqual(len(list(backups.glob("apply-*"))), 3)
        self.assertEqual(len(list(backups.glob("pre-rollback-*"))), 3)

    def test_upgrade_returns_to_previous_script_and_keeps_legacy_backups(self):
        install = self.home / ".local/share/jcv-worker-tmpdir"
        backups = install / "backups"
        backups.mkdir(parents=True)
        legacy = backups / "zshenv.orig.absent"
        legacy.write_bytes(b"absent\n")
        script = install / "worker-tmpdir.zsh"
        script.write_bytes(b"# earlier version\n")
        script.chmod(0o640)
        env = self.home / ".zshenv"
        env.write_bytes(self.installer()["BLOCK_BYTES"])
        before = env.read_bytes()
        self.assertEqual(self.run_install("--apply").returncode, 0)
        self.assertEqual(script.read_bytes(), ZSH_SCRIPT.read_bytes())
        self.assertEqual(self.run_install("--rollback").returncode, 0)
        self.assertEqual(script.read_bytes(), b"# earlier version\n")
        self.assertEqual(stat.S_IMODE(script.stat().st_mode), 0o640)
        self.assertEqual(env.read_bytes(), before)
        self.assertEqual(legacy.read_bytes(), b"absent\n")
        self.assertNotEqual(self.run_install("--rollback").returncode, 0)
        self.assertEqual(env.read_bytes(), before)

    def test_replacement_after_install_is_not_removed(self):
        self.assertEqual(self.run_install("--apply").returncode, 0)
        env = self.home / ".zshenv"
        replacement = self.home / "replacement"
        replacement.write_bytes(env.read_bytes())
        replacement.replace(env)
        self.assertEqual(self.run_install("--rollback").returncode, 0)
        self.assertEqual(env.read_bytes(), b"")

    def test_busy_lock_and_invalid_backup_leave_script_untouched(self):
        install = self.home / ".local/share/jcv-worker-tmpdir"
        backups = install / "backups"
        backups.mkdir(parents=True)
        script = install / "worker-tmpdir.zsh"
        script.write_bytes(b"# prior")
        lock = self.home / ".jcv-worker-tmpdir.lock"
        lock.mkdir()
        for mode in ("--apply", "--rollback"):
            result = self.run_install(mode)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("locked", result.stderr)
            self.assertTrue(lock.is_dir())
        lock.rmdir()
        (backups / "zshenv.orig").symlink_to(self.home / "missing")
        self.assertNotEqual(self.run_install("--apply").returncode, 0)
        self.assertEqual(script.read_bytes(), b"# prior")
        self.assertFalse((self.home / ".zshenv").exists())
        self.assertFalse(lock.exists())

    @staticmethod
    def installer():
        # Exercise the embedded functions without adding production fault hooks.
        source = INSTALL_SCRIPT.read_text().split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
        namespace = {"__name__": "installer"}
        exec(compile(source, str(INSTALL_SCRIPT), "exec"), namespace)
        return namespace

    def test_replace_failure_restores_existing_and_absent_files(self):
        api = self.installer()
        replace = os.replace
        first, second, last = [self.root / n for n in ("first", "second", "last")]
        first.write_bytes(b"prior")
        first.chmod(0o640)
        original = api["read_file"](first)
        new = (b"new", 0o600)

        def reject_last(src, dest):
            if dest == last:
                raise OSError("injected publication failure")
            replace(src, dest)

        changes = [(first, original, new), (second, None, new), (last, None, new)]
        with self.assertRaisesRegex(OSError, "injected"), mock.patch.object(os, "replace", reject_last):
            with api["ExitStack"]() as cleanup:
                api["replace_all"](changes, cleanup)
        self.assertEqual(api["read_file"](first), original)
        self.assertFalse(second.exists())
        self.assertFalse(last.exists())

    def test_backup_and_publication_failures_do_not_advance_restore_point(self):
        api = self.installer()
        self.assertEqual(self.run_install("--apply").returncode, 0)
        install = self.home / ".local/share/jcv-worker-tmpdir"
        env = self.home / ".zshenv"
        env.write_bytes(b"# manual change")
        script = install / "worker-tmpdir.zsh"
        script.write_bytes(b"# prior")
        previous = {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file()}
        replace = os.replace
        for step in ("backup", ".zshenv", "last-apply.json"):
            def reject_step(src, dest):
                if dest.name == step:
                    raise OSError("injected replace failure")
                replace(src, dest)

            fault = (mock.patch.object(os, "fsync", side_effect=OSError("injected backup failure"))
                     if step == "backup" else mock.patch.object(os, "replace", reject_step))
            with fault, self.assertRaisesRegex(OSError, "injected"):
                api["run_change"]("apply", self.home, ZSH_SCRIPT)
            self.assertEqual({p: p.read_bytes() for p in self.home.rglob("*") if p.is_file()}, previous)
            self.assertFalse((self.home / ".jcv-worker-tmpdir.lock").exists())

    def test_refuses_symlink_zshenv(self):
        target = self.root / "real_zshenv"
        target.write_text("# keep\n", encoding="utf-8")
        (self.home / ".zshenv").symlink_to(target)
        for mode in ("--check", "--apply", "--rollback"):
            res = self.run_install(mode)
            self.assertEqual(res.returncode, 1)
            self.assertEqual(target.read_text(encoding="utf-8"), "# keep\n")

    def test_corrupt_markers_fail_before_installing_script(self):
        zshenv = self.home / ".zshenv"
        zshenv.write_text("# >>> jcv-worker-tmpdir >>>\n# missing end marker\n", encoding="utf-8")
        res = self.run_install("--apply")
        self.assertEqual(res.returncode, 1)
        self.assertFalse((self.home / ".local" / "share" / "jcv-worker-tmpdir" / "worker-tmpdir.zsh").exists())


if __name__ == "__main__":
    unittest.main()
