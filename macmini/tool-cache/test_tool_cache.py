#!/usr/bin/env python3
"""Isolated JO-15 tests. All fixture writes stay under a private /tmp directory."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
FRAGMENT = HERE / "tool-cache.zsh"
INSTALL = HERE / "install.sh"
BASH = "/bin/bash"
ZSH = "/bin/zsh" if Path("/bin/zsh").is_file() else shutil.which("zsh")
TARGETS = {
    "npm_config_cache": "tool/npm",
    "npm_config_devdir": "tool/node-gyp",
    "PIP_CACHE_DIR": "tool/pip",
    "UV_CACHE_DIR": "tool/uv",
    "BUN_INSTALL_CACHE_DIR": "tool/bun",
    "HOMEBREW_CACHE": "tool/homebrew",
    "COREPACK_HOME": "tool/corepack",
    "YARN_CACHE_FOLDER": "tool/yarn",
    "npm_config_store_dir": "tool/pnpm-store",
    "PUPPETEER_CACHE_DIR": "tool/puppeteer",
    "HF_HUB_CACHE": "tool/huggingface-hub",
    "GOCACHE": "tool/go-build",
    "PLAYWRIGHT_BROWSERS_PATH": "ms-playwright",
}
WORKER = b"# >>> jcv-worker-tmpdir >>>\nexport JO12_LOADED=1\n# <<< jcv-worker-tmpdir <<<\n"
START = b"# >>> jcv-tool-cache >>>"


class CacheTestBase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="jcv-tool-cache-", dir="/tmp")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.ssd = self.root / "ssd"
        self.ssd.mkdir()
        self.cache = self.ssd / "cache"
        self.tool = self.cache / "tool"
        self.zshenv = self.home / ".zshenv"
        self.installed = self.home / ".local/share/jcv-tool-cache/tool-cache.zsh"
        self.backups = self.installed.parent / "backups"
        self.caches = self.home / "Library/Caches"
        self.lima = self.caches / "lima"
        self.lima_target = self.tool / "lima"
        self.playwright = self.cache / "ms-playwright"
        self.fake_bin = self.root / "bin"
        self.fake_bin.mkdir()
        self.fake_pgrep = self.fake_bin / "pgrep"
        self.set_pgrep('exit 1')
        self.tmp_path = self.root / "orig-tmp"

    def require_zsh(self):
        if ZSH is None:
            if os.environ.get("CI", "").strip().lower() in {"1", "true", "yes", "on"}:
                self.fail("zsh is required in CI")
            self.skipTest("zsh not installed on this runner")

    def set_pgrep(self, body):
        self.fake_pgrep.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        self.fake_pgrep.chmod(0o700)

    def env(self, *, mounted=True, ssd=None, **extra):
        env = {
            "HOME": str(self.home),
            "ZDOTDIR": str(self.home),
            "PATH": f"{self.fake_bin}:/usr/bin:/bin",
            "LC_ALL": "C",
            "TMPDIR": str(self.tmp_path),
            "JCV_TOOL_CACHE_SSD_ROOT": str(ssd or self.ssd),
        }
        if mounted:
            env["JCV_TOOL_CACHE_FAKE_PARENT_DEV"] = str(self.root.stat().st_dev + 1)
        env.update(extra)
        return env

    def run_zsh(self, command, *, startup=False, **env_args):
        argv = [ZSH, "-c" if startup else "-fc", command, "cache-test", str(FRAGMENT)]
        result = subprocess.run(argv, env=self.env(**env_args), capture_output=True,
                                text=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return result.stdout

    def read_zsh(self, *, startup=False, prefix="", **env_args):
        command = prefix
        if not startup:
            command += 'source "$1"\n'
        command += "/usr/bin/env"
        output = self.run_zsh(command, startup=startup, **env_args)
        return dict(line.split("=", 1) for line in output.splitlines())

    def run_install(self, mode, *, mounted=True, ssd=None, status=0, **env_args):
        result = subprocess.run(
            [BASH, str(INSTALL), mode, "--home", str(self.home), "--ssd-root", str(ssd or self.ssd)],
            env=self.env(mounted=mounted, ssd=ssd, **env_args), capture_output=True, text=True,
            timeout=15, check=False,
        )
        self.assertEqual(result.returncode, status, f"{result.stdout}\n{result.stderr}")
        return result

    def existing_playwright(self):
        self.caches.mkdir(parents=True)
        self.playwright.mkdir(parents=True, mode=0o755)
        (self.caches / "ms-playwright").symlink_to(self.playwright)


class FragmentTests(CacheTestBase):
    def setUp(self):
        self.require_zsh()
        super().setUp()

    def test_unmounted_missing_and_same_device_do_not_create_or_export(self):
        missing = self.root / "missing-ssd"
        for ssd, mounted in ((missing, True), (self.ssd, False)):
            with self.subTest(ssd=ssd):
                values = self.read_zsh(ssd=ssd, mounted=mounted)
                self.assertFalse(TARGETS.keys() & values.keys())
                self.assertEqual(values["TMPDIR"], str(self.tmp_path))
                self.assertFalse((ssd / "cache").exists())
        self.assertFalse(missing.exists())

    def test_mounted_sets_all_variables_and_keeps_existing_playwright(self):
        self.existing_playwright()
        prior_mode = stat.S_IMODE(self.playwright.stat().st_mode)
        values = self.read_zsh()
        for key, subdir in TARGETS.items():
            with self.subTest(key=key):
                path = self.cache / subdir
                self.assertEqual(values[key], str(path))
                self.assertTrue(path.is_dir())
                expected = prior_mode if key == "PLAYWRIGHT_BROWSERS_PATH" else 0o700
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), expected)
        self.assertEqual(stat.S_IMODE(self.tool.stat().st_mode), 0o700)
        self.assertEqual(values["TMPDIR"], str(self.tmp_path))
        self.assertFalse({"CARGO_HOME", "RUSTUP_HOME", "GOPATH"} & values.keys())

    def test_fragment_leaves_xdg_and_hugging_face_token_settings_unset(self):
        values = self.read_zsh()
        self.assertFalse({"XDG_CACHE_HOME", "HF_HOME", "HF_TOKEN_PATH"} & values.keys())
        self.assertEqual(values["HF_HUB_CACHE"], str(self.tool / "huggingface-hub"))
        self.assertFalse((self.tool / "xdg").exists())

    def test_existing_set_and_empty_values_and_unexported_parameter_are_preserved(self):
        values = self.read_zsh(prefix="PIP_CACHE_DIR=/custom/pip\n",
                               XDG_CACHE_HOME="/custom/xdg", npm_config_cache="")
        self.assertEqual(values["XDG_CACHE_HOME"], "/custom/xdg")
        self.assertEqual(values["npm_config_cache"], "")
        self.assertNotIn("PIP_CACHE_DIR", values)
        for name in ("xdg", "npm", "pip"):
            self.assertFalse((self.tool / name).exists())
        self.assertEqual(values["GOCACHE"], str(self.tool / "go-build"))

    def test_symlinked_cache_or_tool_root_rejected(self):
        other = self.root / "other"
        other.mkdir(mode=0o700)
        self.cache.symlink_to(other)
        self.assertFalse(TARGETS.keys() & self.read_zsh().keys())
        self.assertEqual(list(other.iterdir()), [])
        self.cache.unlink()
        self.cache.mkdir()
        self.tool.symlink_to(other)
        self.assertFalse(TARGETS.keys() & self.read_zsh().keys())
        self.assertEqual(list(other.iterdir()), [])

    def test_rejects_symlinked_mount_even_with_trailing_slashes(self):
        alias = self.root / "ssd-link"
        alias.symlink_to(self.ssd)
        values = self.read_zsh(JCV_TOOL_CACHE_SSD_ROOT=f"{alias}///")
        self.assertFalse(TARGETS.keys() & values.keys())
        self.assertFalse(self.cache.exists())

    def test_wrong_owner_or_mode_are_rejected(self):
        self.tool.mkdir(parents=True, mode=0o700)
        self.assertFalse(TARGETS.keys() & self.read_zsh(JCV_TOOL_CACHE_FAKE_EUID=str(os.geteuid() + 1)).keys())
        self.tool.chmod(0o755)
        self.assertFalse(TARGETS.keys() & self.read_zsh().keys())
        self.assertEqual(stat.S_IMODE(self.tool.stat().st_mode), 0o755)
        self.assertEqual(list(self.tool.iterdir()), [])

    def test_invalid_child_skips_only_that_variable(self):
        self.tool.mkdir(parents=True, mode=0o700)
        (self.tool / "npm").touch()
        (self.tool / "pip").symlink_to(self.root / "missing")
        values = self.read_zsh()
        self.assertEqual(TARGETS.keys() - values.keys(), {"npm_config_cache", "PIP_CACHE_DIR"})

    def test_fragment_silent_including_rejected_path(self):
        command = 'set -eu; source "$1"; source "$1"'
        self.assertEqual(self.run_zsh(command), "")
        self.assertEqual(self.run_zsh(command, mounted=False), "")

    def test_readonly_probe_creates_nothing_even_if_mounted(self):
        self.assertFalse(TARGETS.keys() & self.read_zsh(JCV_TOOL_CACHE_READONLY_CHECK="1").keys())
        self.assertFalse(self.cache.exists())


class InstallTests(CacheTestBase):
    def test_check_is_readonly_before_and_after_apply(self):
        self.require_zsh()
        self.existing_playwright()
        self.zshenv.write_text("export npm_config_cache=/custom/npm\n", encoding="utf-8")
        legacy_lima = self.caches / "lima-extra.pre-jo15-example"
        legacy_lima.mkdir()
        before = self.zshenv.read_bytes()
        result = self.run_install("--check", status=2)
        self.assertIn("STATUS=NOT_INSTALLED", result.stdout)
        self.assertIn("ssd_mount=mounted", result.stdout)
        self.assertIn("npm_config_cache='/custom/npm' ssd=no", result.stdout)
        self.assertIn("ms-playwright_link=match", result.stdout)
        self.assertIn(f"legacy={legacy_lima} size=", result.stdout)
        self.assertNotIn(f"legacy={legacy_lima} size=missing", result.stdout)
        for legacy in (".npm", ".cache", "Library/Caches/pip", "Library/Caches/node-gyp",
                       "Library/Caches/Homebrew", ".bun/install/cache"):
            self.assertIn(f"legacy={self.home / legacy} size=missing", result.stdout)
        self.assertFalse(self.installed.parent.exists())
        self.assertFalse(self.tool.exists())
        self.assertEqual(self.zshenv.read_bytes(), before)

        self.run_install("--apply")
        result = self.run_install("--check", status=1)
        self.assertIn("script=match", result.stdout)
        self.assertIn("zshenv_block=match", result.stdout)
        self.assertIn("GOCACHE=<unset> ssd=no", result.stdout)
        self.assertFalse((self.tool / "go-build").exists())

    def test_check_ignores_inherited_cache_variables_even_after_remove(self):
        self.require_zsh()
        self.existing_playwright()
        self.run_install("--apply")
        self.read_zsh(startup=True)
        inherited = dict.fromkeys(TARGETS, str(self.lima_target))

        installed = self.run_install("--check", **inherited)
        for key, subdir in TARGETS.items():
            with self.subTest(key=key):
                self.assertIn(f"{key}={str(self.cache / subdir)!r} ssd=yes", installed.stdout)

        self.run_install("--remove")
        removed = self.run_install("--check", status=2, **inherited)
        self.assertIn("STATUS=NOT_INSTALLED", removed.stdout)
        for key in TARGETS:
            with self.subTest(key=key):
                self.assertIn(f"{key}=<unset> ssd=no", removed.stdout)

    def test_apply_idempotent_readback_remove_cleanly_and_preserve_edits(self):
        self.require_zsh()
        self.existing_playwright()
        original = b"# user setting\n" + WORKER + b"export KEEP_ME=yes\n"
        self.zshenv.write_bytes(original)
        self.zshenv.chmod(0o640)

        self.assertIn("STATUS=APPLIED", self.run_install("--apply").stdout)
        current = self.zshenv.read_bytes()
        self.assertEqual(current.count(START), 1)
        self.assertIn(WORKER + START, current)
        self.assertIn(b"# <<< jcv-tool-cache <<<\nexport KEEP_ME=yes\n", current)
        self.assertEqual(stat.S_IMODE(self.zshenv.stat().st_mode), 0o640)
        self.assertFalse(self.installed.is_symlink())
        self.assertEqual(self.installed.read_bytes(), FRAGMENT.read_bytes())
        self.assertEqual([p.read_bytes() for p in self.backups.glob("*.bak")], [original])
        mtime = self.installed.stat().st_mtime_ns
        self.assertIn("STATUS=ALREADY_APPLIED", self.run_install("--apply").stdout)
        self.assertEqual(self.installed.stat().st_mtime_ns, mtime)
        self.assertEqual(self.zshenv.read_bytes(), current)
        self.assertEqual(len(list(self.backups.glob("*.bak"))), 1)

        values = self.read_zsh(startup=True)
        self.assertEqual(values["JO12_LOADED"], "1")
        self.assertEqual(values["TMPDIR"], str(self.tmp_path))
        result = self.run_install("--check")
        self.assertIn("STATUS=INSTALLED", result.stdout)
        for key, subdir in TARGETS.items():
            self.assertIn(f"{key}={str(self.cache / subdir)!r} ssd=yes", result.stdout)

        edited = b"export ADDED=after\n"
        with self.zshenv.open("ab") as output:
            output.write(edited)
        removed = self.run_install("--remove")
        self.assertIn("STATUS=REMOVED", removed.stdout)
        self.assertIn("unlink", removed.stdout)
        self.assertEqual(self.zshenv.read_bytes(), original + edited)
        self.assertIn(current + edited, [p.read_bytes() for p in self.backups.glob("*.bak")])
        self.assertFalse(self.installed.exists())
        self.assertTrue(self.lima.is_symlink())
        self.assertIn("STATUS=ALREADY_ABSENT", self.run_install("--remove").stdout)
        self.run_install("--check", status=2)

    def test_remove_restores_absent_or_no_final_newline(self):
        for raw in (None, b"export KEEP_ME=yes", WORKER.rstrip(b"\n")):
            with self.subTest(raw=raw):
                if raw is not None:
                    self.zshenv.write_bytes(raw)
                self.run_install("--apply")
                self.run_install("--apply")
                self.run_install("--remove")
                if raw is None:
                    self.assertFalse(self.zshenv.exists())
                else:
                    self.assertEqual(self.zshenv.read_bytes(), raw)

    def test_remove_recreates_missing_backup_parents(self):
        original = b"export KEEP_ME=yes\n"
        self.zshenv.write_bytes(original)
        self.run_install("--apply")
        current = self.zshenv.read_bytes()
        shutil.rmtree(self.home / ".local")

        result = self.run_install("--remove")
        self.assertIn("STATUS=REMOVED", result.stdout)
        self.assertEqual(self.zshenv.read_bytes(), original)
        self.assertEqual([p.read_bytes() for p in self.backups.glob("zshenv.pre-remove.*.bak")], [current])
        self.assertFalse(self.installed.exists())
        self.assertFalse(self.cache.exists())

    def test_concurrent_apply_keeps_one_block_and_one_lima_backup(self):
        self.existing_playwright()
        self.zshenv.write_bytes(b"export KEEP_ME=yes\n")
        self.lima.mkdir()
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(self.run_install, ("--apply", "--apply")))
        self.assertEqual(sum("STATUS=APPLIED" in result.stdout for result in results), 1)
        self.assertEqual(self.zshenv.read_bytes().count(START), 1)
        self.assertEqual(len(list(self.backups.glob("*.bak"))), 1)
        self.assertEqual(len(list(self.caches.glob("lima.pre-jo15-*"))), 1)
        self.assertEqual(self.lima.readlink(), self.lima_target)

    def test_refuses_zshenv_symlink_and_malformed_markers_before_writes(self):
        other = self.root / "other-zshenv"
        other.write_bytes(b"ignored\n")
        self.zshenv.symlink_to(other)
        for mode in ("--check", "--apply", "--remove"):
            result = self.run_install(mode, status=1)
            self.assertIn(str(self.zshenv), result.stderr)
        self.assertEqual(other.read_bytes(), b"ignored\n")
        self.assertFalse(self.installed.parent.exists())
        self.zshenv.unlink()
        self.zshenv.write_bytes(START + b"\n")
        self.run_install("--apply", status=1)
        self.assertFalse(self.installed.parent.exists())

    def test_missing_ssd_and_same_device_apply_do_not_make_cache(self):
        self.caches.mkdir(parents=True)
        self.lima.mkdir()
        missing = self.root / "missing-ssd"
        for ssd, mounted in ((missing, True), (self.ssd, False)):
            result = self.run_install("--apply", mounted=mounted, ssd=ssd)
            self.assertIn("lima_link=skipped (unmounted_", result.stdout)
            self.assertTrue(self.lima.is_dir())
            self.assertFalse(self.lima.is_symlink())
            self.assertFalse((ssd / "cache").exists())
        self.assertFalse(missing.exists())
        self.run_install("--check", mounted=False, status=1)

    def test_lima_directory_is_renamed_preserved_and_linked(self):
        self.existing_playwright()
        self.lima.mkdir()
        payload = self.lima / "keep"
        payload.write_bytes(b"old cache")
        original_inode = self.lima.stat().st_ino

        result = self.run_install("--apply")
        backups = list(self.caches.glob("lima.pre-jo15-*"))
        self.assertEqual(len(backups), 1)
        self.assertIn(f"lima_backup={backups[0]} (", result.stdout)
        self.assertEqual(backups[0].stat().st_ino, original_inode)
        self.assertEqual((backups[0] / "keep").read_bytes(), b"old cache")
        self.assertEqual(self.lima.readlink(), self.lima_target)
        self.assertEqual(list(self.lima_target.iterdir()), [])
        self.assertEqual((self.caches / "ms-playwright").readlink(), self.playwright)
        self.assertIn(f"legacy={backups[0]} size=", self.run_install("--check", status=1).stdout)
        removed = self.run_install("--remove")
        self.assertIn(f"mv {backups[0]} {self.lima}", removed.stdout)
        self.assertTrue(self.lima.is_symlink())

    def test_existing_relative_lima_link_to_correct_place_is_untouched(self):
        self.require_zsh()
        self.existing_playwright()
        self.tool.mkdir(mode=0o700)
        self.lima_target.mkdir(mode=0o700)
        relative_target = os.path.relpath(self.lima_target, self.caches)
        self.lima.symlink_to(relative_target)
        before = self.lima.lstat().st_ino
        result = self.run_install("--apply")
        self.assertIn("lima_link=match", result.stdout)
        self.assertEqual(self.lima.lstat().st_ino, before)
        self.assertEqual(str(self.lima.readlink()), relative_target)
        self.assertEqual(list(self.caches.glob("lima.pre-jo15-*")), [])
        self.read_zsh(startup=True)
        self.run_install("--check")

    def test_foreign_lima_link_and_non_directory_are_reported_and_untouched(self):
        self.existing_playwright()
        for state in ("foreign_link", "other_type"):
            with self.subTest(state=state):
                if state == "foreign_link":
                    self.lima.symlink_to(self.root / "missing")
                else:
                    self.lima.write_bytes(b"leave alone")
                self.assertIn(f"lima_link=skipped ({state}", self.run_install("--apply").stdout)
                self.assertIn(f"lima_link={state}", self.run_install("--check", status=1).stdout)
                self.assertFalse(self.lima_target.exists())
                self.lima.unlink()

    def test_lima_running_and_pgrep_error_skip_without_rename(self):
        self.caches.mkdir(parents=True)
        self.lima.mkdir()
        for command, reason in (
            ('[ "$2" != limactl ] && exit 1; echo 42', "PID"),
            ('[ "$2" = limactl ] && exit 1; echo 43', "PID"),
            ("exit 2", "pgrep failed"),
        ):
            with self.subTest(command=command):
                self.set_pgrep(command)
                result = self.run_install("--apply")
                self.assertIn("lima_link=skipped", result.stdout)
                self.assertIn(reason, result.stdout)
                self.assertFalse(self.lima.is_symlink())
                self.assertEqual(list(self.caches.glob("lima.pre-jo15-*")), [])
                self.assertFalse(self.lima_target.exists())

    def test_lima_nonempty_ssd_target_leaves_both_directories_alone(self):
        self.caches.mkdir(parents=True)
        self.lima.mkdir()
        self.tool.mkdir(parents=True, mode=0o700)
        self.lima_target.mkdir(mode=0o700)
        (self.lima_target / "existing").touch()
        self.assertIn("lima_link=skipped", self.run_install("--apply").stdout)
        self.assertFalse(self.lima.is_symlink())
        self.assertEqual(list(self.caches.glob("lima.pre-jo15-*")), [])
        self.assertTrue((self.lima_target / "existing").is_file())


if __name__ == "__main__":
    unittest.main()
