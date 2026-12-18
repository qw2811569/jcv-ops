import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BASH = "/bin/bash"
PINNED_PYTHON = "/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14"


@unittest.skipUnless(sys.platform.startswith("linux"), "用 Linux 模擬 Mac，避免讀到實機工具")
class MacMini(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ops29-macmini-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = {
            "HOME": str(self.home),
            "PATH": str(self.bin),
            "LC_ALL": "C",
            "MARKER": str(self.root / "commands"),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        for name in ("awk", "bash", "df", "dirname", "git", "id", "jq", "ln", "mkdir",
                     "mktemp", "mv", "readlink", "rm", "shasum"):
            self.link(name)
        self.platform("Darwin", "arm64")

    def link(self, name):
        (self.bin / name).symlink_to(shutil.which(name))

    def fake(self, name, body):
        file = self.bin / name
        file.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
        file.chmod(0o755)

    def platform(self, system, machine):
        self.fake("uname", f'case "$1" in -s) echo {system};; -m) echo {machine};; esac')

    def run_script(self, name, *args):
        return subprocess.run([BASH, str(ROOT / name), *args], env=self.env,
                              capture_output=True, text=True, check=False)

    def deny_install_calls(self):
        for name in ("brew", "bun", "curl", "fnm", "gh", "npm", "open", "xcode-select"):
            self.fake(name, f'echo "{name}" >> "$MARKER"; exit 91')

    def test_linux_and_intel_do_not_install(self):
        self.deny_install_calls()
        for system, machine in (("Linux", "x86_64"), ("Darwin", "x86_64")):
            self.platform(system, machine)
            for args in ((), ("--dry-run",)):
                with self.subTest(system=system, args=args):
                    result = self.run_script("bootstrap.sh", *args)
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("只能從 Mac", result.stderr)
                    self.assertFalse(Path(self.env["MARKER"]).exists())
            check = self.run_script("check.sh")
            self.assertEqual(check.returncode, 1)
            self.assertIn("MISSING macOS arm64", check.stdout)
            self.assertNotIn("GitHub", check.stdout)
            self.assertFalse(Path(self.env["MARKER"]).exists())

    def test_dry_run_prints_install_commands_without_running_them(self):
        self.deny_install_calls()
        result = self.run_script("bootstrap.sh", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        for command in (
            "xcode-select --install",
            "https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh",
            "brew bundle install --no-upgrade",
            "brew install --cask claude-code",
            "brew install --cask codex",
            "fnm install 20\n",
            "fnm install 22\n",
            "fnm install 24.13.1\n",
            "--userconfig=/dev/null --globalconfig=/dev/null --registry=https://registry.npmjs.org/",
            "@earendil-works/pi-coding-agent",
            "/v1.1.19/moli-installer.sh",
            "/herdrdev/herdr-core/142356e417f73941723a395720aae3aa42ec43d1/",
            "/herdrdev/herdr-app/4cff5791364ab77532c0a6965019fe7bc3df1ce4/",
            "curl -q --proto",
            "shasum -a 256",
            "brew install oven-sh/bun/bun",
            "clone --depth 1 --branch v3.1.44 https://github.com/eliasstravik/shepherdr.git",
            "bun install --frozen-lockfile",
            "--no-build --keys keep --yes",
        ):
            self.assertIn(command, result.stdout)
        self.assertFalse(Path(self.env["MARKER"]).exists())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_missing_tools_and_offline_checks_still_report(self):
        self.fake("sysctl", "echo 17179869184")
        self.fake("gh", """
if [ "$1" = --version ]; then echo "gh version fixture"; exit 0; fi
printf 'fixture-login-output-never-show\n'
printf 'fixture-login-output-never-show\n' >&2
exit 1
""")
        result = self.run_script("check.sh")
        self.assertEqual(result.returncode, 1)
        for row in ("PASS    記憶體 · 16.0 GiB", "MISSING brew", "MISSING Pi",
                    "MISSING test（找不到正確的專案", "MISSING jcv-ops",
                    "MISSING GitHub 登入未確認"):
            self.assertIn(row, result.stdout)
        self.assertIn("MISSING python3.13", result.stdout)
        self.assertNotIn("fixture-login-output-never-show", result.stdout + result.stderr)
        self.assertLess(result.stdout.index("MISSING jcv-ops"),
                        result.stdout.index("MISSING GitHub 登入未確認"))

    def test_tampered_herdr_installer_stops_before_running(self):
        for name in ("xcode-select", "brew", "fnm", "claude", "codex", "pi", "moli"):
            self.fake(name, "exit 0")
        self.fake("curl", """
[ "$1" = -q ] && [ "$CURL_HOME" != "$HOME" ] && [ -f "$CURL_HOME/.curlrc" ] || exit 93
[ "$HERDR_RELEASES_URL" = https://releases.herdr.dev ] || exit 94
while [ "$1" != -o ]; do url=$1; shift; done
printf '%s\n' ': harmless installer fixture' > "$2"
case "$url" in
    *herdr-core*|*herdr-app*) printf '%s\n' 'echo unexpected > "$MARKER"' >> "$2" ;;
esac
""")
        self.env["HERDR_RELEASES_URL"] = "https://example.invalid"
        for existing_core in (False, True):
            with self.subTest(existing_core=existing_core):
                if existing_core:
                    self.fake("herdr-core", "exit 0")
                    self.fake("hc", "exit 0")
                result = self.run_script("bootstrap.sh")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("Herdr 安裝器的檔案指紋不同", result.stderr)
                self.assertFalse(Path(self.env["MARKER"]).exists())

    def fake_github(self):
        self.fake("gh", """
case "$*" in
    'auth status --hostname github.com --active') exit 0 ;;
    '--version') echo "gh version fixture"; exit 0 ;;
esac
[ "$1 $2" = 'repo clone' ] && [ "$5 $6" = '-- --branch' ] || exit 92
case "$3" in https://github.com/*.git) ;; *) exit 92 ;; esac
repo=${3#https://github.com/}
printf '%s %s\n' "${repo%.git}" "$7" >> "$MARKER"
git init -q -b "$7" "$4"
git -C "$4" -c user.name=fixture -c user.email=fixture@example.invalid commit -q --allow-empty -m fixture
git -C "$4" remote add origin "$3"
""")

    def test_clone_uses_expected_branches_and_leaves_existing_work(self):
        self.fake_github()
        first = self.run_script("clone-repos.sh")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        marker = Path(self.env["MARKER"])
        self.assertEqual(marker.read_text().splitlines(), [
            "qw2811569/portfolio-dashboard main",
            "qw2811569/jcv-podcast migration/podcast-standalone-20261007",
            "qw2811569/jcv-courses-v2 migration/standalone-20261007",
            "qw2811569/jcv-self-media main",
            "qw2811569/jcv-ops main",
        ])
        app = self.home / "app"
        self.assertEqual(os.readlink(app / "持倉看板"), "test")
        self.assertEqual(os.readlink(app / "韭菜之聲"), "jcv-podcast")
        self.assertEqual(os.readlink(app / "課程與互動教學"), "jcv-courses")
        self.assertFalse((app / "jcv-agent-bridge").exists())

        test_repo = app / "test"
        subprocess.run(["git", "-C", str(test_repo), "checkout", "-q", "-b",
                        "keep-my-work"], env=self.env, check=True)
        (test_repo / "local.txt").write_text("keep this")
        second = self.run_script("clone-repos.sh")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(len(marker.read_text().splitlines()), 5)
        self.assertEqual((test_repo / "local.txt").read_text(), "keep this")
        check = self.run_script("check.sh")
        self.assertIn("MISSING test（目前 keep-my-work，預期 main", check.stdout)
        self.assertIn("PASS    jcv-podcast · migration/podcast-standalone-20261007", check.stdout)
        self.assertIn("PASS    GitHub 已登入", check.stdout)

    def test_background_service_only_allows_one_new_launchagent(self):
        launchagents = self.home / "Library" / "LaunchAgents"
        launchagents.mkdir(parents=True)
        (launchagents / "existing.plist").touch()
        subprocess.run([BASH, "-ec", '. "$1/shepherdr.sh"; remember_launchagents',
                        "fixture", str(ROOT)], env=self.env, check=True)
        service = self.home / ".local/share/shepherdr/service/main.ts"
        service.parent.mkdir(parents=True)
        service.write_text("synthetic service program")
        service_sha = hashlib.sha256(service.read_bytes()).hexdigest()
        self.fake("bun", "echo bun-fixture")
        (launchagents / "dev.shepherdr.service.plist").write_bytes(plistlib.dumps({
            "Label": "dev.shepherdr.service",
            "ProgramArguments": [str(self.bin / "bun"), str(service)],
            "RunAtLoad": True,
            "KeepAlive": True,
        }))
        receipt = self.home / ".local/share/jcv-macmini/shepherdr-3.1.44-installed"
        receipt.touch()
        self.fake("launchctl", '[ "$1" = print ] && [ "$2" = "gui/$(id -u)/dev.shepherdr.service" ]')

        args = [BASH, "-ec", '. "$1/shepherdr.sh"; shepherdr_service_sha=$2; shepherdr_python=$3; '
                'shepherdr_loaded; shepherdr_managed_service; extra_launchagents',
                "fixture", str(ROOT), service_sha, sys.executable]
        good = subprocess.run(args, env=self.env, capture_output=True, text=True)
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(good.stdout, "")

        (launchagents / "unexpected.plist").touch()
        extra = subprocess.run(args, env=self.env, capture_output=True, text=True)
        self.assertEqual(extra.returncode, 0, extra.stderr)
        self.assertEqual(extra.stdout.strip(), "unexpected.plist")
        service.write_text("tampered synthetic service program")
        self.assertNotEqual(subprocess.run(args, env=self.env).returncode, 0)
        bad = self.run_script("check.sh")
        self.assertIn("MISSING dev.shepherdr.service 尚未載入或服務檔未核對", bad.stdout)
        self.assertIn("dev.shepherdr.service.plist", bad.stdout)

    def test_foreign_hook_files_and_launchagents_never_reach_installer(self):
        paths = (".claude/settings.json", ".codex/hooks.json",
                 "Library/LaunchAgents/dev.shepherdr.service.plist")
        guard = [BASH, "-ec", '. "$1/shepherdr.sh"; shepherdr_install_paths_clear',
                 "fixture", str(ROOT)]
        self.assertEqual(subprocess.run(guard, env=self.env).returncode, 0)
        for relative in paths:
            with self.subTest(path=relative):
                candidate = self.home / relative
                candidate.parent.mkdir(parents=True, exist_ok=True)
                candidate.touch()
                self.assertEqual(subprocess.run(guard, env=self.env).returncode, 1)
                candidate.unlink()
                candidate.symlink_to(self.root / "foreign-target")
                self.assertEqual(subprocess.run(guard, env=self.env).returncode, 1)
                candidate.unlink()

    def test_only_complete_upstream_hook_receipt_passes(self):
        files = (".claude/settings.json", ".codex/hooks.json")
        for name in files:
            hook = self.home / name
            hook.parent.mkdir()
            hook.write_text("check must use the receipt")
        receipt = self.home / ".config/herdr-app/data/shepherdr/installed.json"
        receipt.parent.mkdir(parents=True)
        hooks = [[name, event, f"sh '/fixture/mods/chat/{script}'"]
                 for name in files
                 for event, script in (("SessionStart", "session-note.sh"),
                                       ("PermissionRequest", "ask-hook.sh"))]
        partial = {"root": str(self.home), "version": "3.1.44", "hooks": hooks[:-1]}
        receipt.write_text(json.dumps(partial))
        self.assertIn("MISSING Shepherdr 問答卡安裝紀錄未齊", self.run_script("check.sh").stdout)
        self.fake("shepherdr", "echo shepherdr 3.1.43")
        receipt.write_text(json.dumps({**partial, "version": "3.1.43", "hooks": hooks}))
        wrong = self.run_script("check.sh").stdout
        self.assertIn("MISSING Shepherdr 版本應為 3.1.44", wrong)
        self.assertIn("MISSING Shepherdr 問答卡安裝紀錄未齊", wrong)
        self.fake("shepherdr", "echo shepherdr 3.1.44")
        receipt.write_text(json.dumps({**partial, "hooks": hooks}))
        correct = self.run_script("check.sh").stdout
        self.assertIn("PASS    Shepherdr · 3.1.44", correct)
        self.assertIn("PASS    Claude Code 與 Codex 兩套問答卡都有安裝紀錄", correct)

    def test_shepherdr_allows_own_links_but_stops_before_legacy_data(self):
        legacy = self.home / ".herdr"
        legacy.mkdir()
        target = self.home / ".local/state/shepherdr/service"
        target.mkdir(parents=True)
        (legacy / "shepherdr").symlink_to(target)
        guard = [BASH, "-ec", '. "$1/shepherdr.sh"; shepherdr_python=$2; shepherdr_private_paths_safe',
                 "fixture", str(ROOT), sys.executable]
        journal = target.parent / "migrate.json"
        journal.write_text(json.dumps({"kinds": {"browser": "new"}}))
        self.assertEqual(subprocess.run(guard, env=self.env).returncode, 0)

        backup = legacy / "vault.json.pre-layout2"
        backup.write_text("synthetic old backup")
        journal.write_text(json.dumps({
            "kinds": {"vault": "swapping"},
            "backups": {"vault": str(backup)},
        }))
        self.assertFalse((legacy / "vault.json").exists())
        self.assertEqual(subprocess.run(guard, env=self.env).returncode, 1)
        self.assertEqual(backup.read_text(), "synthetic old backup")

        journal.write_text(json.dumps({}))
        (legacy / "browser").mkdir()
        self.assertEqual(subprocess.run(guard, env=self.env).returncode, 1)

    def test_repo_checks_ignore_ambient_git_worktree(self):
        self.fake_github()
        self.assertEqual(self.run_script("clone-repos.sh").returncode, 0)
        project = self.home / "app" / "test"
        other = self.root / "other"
        project.rename(other)
        project.mkdir()
        self.env["GIT_DIR"] = str(other / ".git")
        self.env["GIT_WORK_TREE"] = str(project)
        check = self.run_script("check.sh")
        self.assertIn("MISSING test（找不到正確的專案", check.stdout)
        clone = self.run_script("clone-repos.sh")
        self.assertEqual(clone.returncode, 1)
        self.assertIn("MISSING test 已存在", clone.stderr)
        self.assertFalse((project / ".git").exists())

    def test_clone_rejects_git_url_rewrites_before_download(self):
        self.fake_github()
        self.env.update({
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "url.https://example.invalid/redirect.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://github.com/qw2811569/portfolio-dashboard.git",
        })
        result = self.run_script("clone-repos.sh")
        self.assertEqual(result.returncode, 1)
        self.assertIn("test 的 Git 網址被改寫", result.stderr)
        self.assertFalse((self.home / "app" / "持倉看板").exists())
        self.assertNotIn("portfolio-dashboard", Path(self.env["MARKER"]).read_text())

    def test_existing_unrelated_directory_is_left_alone(self):
        self.fake_github()
        collision = self.home / "app" / "test"
        collision.mkdir(parents=True)
        (collision / "local.txt").write_text("keep this")
        result = self.run_script("clone-repos.sh")
        self.assertEqual(result.returncode, 1)
        self.assertIn("test 已存在", result.stderr)
        self.assertEqual((collision / "local.txt").read_text(), "keep this")
        self.assertFalse((collision.parent / "持倉看板").exists())
        self.assertNotIn("portfolio-dashboard", Path(self.env["MARKER"]).read_text())


class ShellChecks(unittest.TestCase):
    def test_installers_warn_only_without_runtime_python(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = {"HOME": temp, "PATH": "/usr/bin:/bin"}
            shutil.copy(ROOT / "worker-tmpdir/worker-tmpdir.zsh", root)
            for name, args, status in (
                ("tool-cache/install.sh", ["--help"], 0),
                ("worker-tmpdir/install.sh", ["--check", "--ssd-root", temp], 2),
                ("toolchains/install-node-toolchain.sh",
                 ["--check", "--dest-root", temp, "--allow-unmounted-dest"], 2),
            ):
                source = (ROOT / name).read_text()
                self.assertIn(PINNED_PYTHON, source, name)
                script = root / "install.sh"
                for python in (sys.executable, str(root / "absent")):
                    with self.subTest(installer=name, python=python):
                        script.write_text(source.replace(PINNED_PYTHON, python))
                        result = subprocess.run([BASH, str(script), *args], env=env,
                                                capture_output=True, text=True, timeout=15)
                        self.assertEqual(result.returncode, status, result.stderr)
                        warnings = [line for line in result.stderr.splitlines() if line.startswith("WARNING:")]
                        expected = [] if python == sys.executable else [
                            f"WARNING: {python} unavailable, using /usr/bin/python3"
                        ]
                        self.assertEqual(warnings, expected)

    def test_shepherdr_default_python(self):
        script = (ROOT / "shepherdr.sh").read_text()
        self.assertIn(f"shepherdr_python={PINNED_PYTHON}", script.splitlines())

    def test_shepherdr_bootstrap_without_runtime_volume(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = root / "shepherdr.sh"
            script.write_text((ROOT / "shepherdr.sh").read_text().replace(PINNED_PYTHON, '"$HOME/absent"'))
            env = {"HOME": temp, "PATH": temp}
            guard = [BASH, "-ec", '. "$1"; if ! shepherdr_home_matches; then echo mismatch; fi',
                     "fixture", str(script)]
            missing = subprocess.run(guard, env=env, capture_output=True, text=True)
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("python3.13", missing.stderr)
            self.assertNotIn("mismatch", missing.stdout)

            (root / "python3.13").symlink_to(sys.executable)
            subprocess.run([BASH, "-ec", '. "$1"; shepherdr_private_paths_safe', "fixture", str(script)],
                           env=env, check=True)
            wrong_home = subprocess.run(guard, env=env, capture_output=True, text=True, check=True)
            self.assertEqual(wrong_home.stdout.strip(), "mismatch")

    def test_shellcheck_if_available(self):
        shellcheck = shutil.which("shellcheck")
        if shellcheck is None:
            self.skipTest("shellcheck 未安裝")
        subprocess.run([shellcheck, "-x", "-S", "warning",
                        *[f"macmini/{name}.sh" for name in ("bootstrap", "clone-repos", "check", "activate")]],
                       cwd=ROOT.parent, check=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
