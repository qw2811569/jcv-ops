#!/usr/bin/env python3
"""Isolated tests for macmini/toolchains/install-node-toolchain.sh.

Uses temporary directories, fake executable bin/node scripts, and mock mount
binaries. The default interpreter may run from the runtime volume, but installation
writes stay in the temporary destination.
"""

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "install-node-toolchain.sh"


class ToolchainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="jcv-toolchains-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source_dir = self.root / "nvm" / "v24.13.1"
        self.dest_root = self.root / "runtime" / "_toolchains"
        self.mount_bin = self.root / "mock-mount"
        self.mounts_file = self.root / "mounts.txt"
        self.mounts_file.write_text("", encoding="utf-8")
        self.mount_bin.write_text(f'#!/bin/sh\ncat "{self.mounts_file}"\n', encoding="utf-8")
        self.mount_bin.chmod(0o755)
        self.make_fake_node(self.source_dir, "v24.13.1")

    def make_fake_node(self, base_dir, version_output):
        bin_dir = base_dir / "bin"
        lib_dir = base_dir / "lib" / "node_modules" / "npm" / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        lib_dir.mkdir(parents=True, exist_ok=True)
        node_bin = bin_dir / "node"
        node_bin.write_text(
            f'#!/bin/sh\nif [ "${{1:-}}" = "-v" ]; then echo "{version_output}"; exit 0; fi\nexit 0\n',
            encoding="utf-8",
        )
        node_bin.chmod(0o755)
        npm_cli = lib_dir / "npm-cli.js"
        npm_cli.write_text("// npm fixture\n", encoding="utf-8")
        npm_link = bin_dir / "npm"
        if not npm_link.exists():
            npm_link.symlink_to("../lib/node_modules/npm/bin/npm-cli.js")
        return node_bin

    def run_tool(self, *args, allow_unmounted=True, use_default_python=False):
        cmd = [
            "/bin/bash",
            str(SCRIPT),
            *args,
            "--source",
            str(self.source_dir),
            "--dest-root",
            str(self.dest_root),
            "--mount-bin",
            str(self.mount_bin),
        ]
        if not use_default_python:
            cmd.extend(["--python-bin", sys.executable])
        if allow_unmounted:
            cmd.append("--allow-unmounted-dest")
        return subprocess.run(cmd, env=dict(os.environ, JCV_PYTHON_BIN=""),
                              capture_output=True, text=True, check=False, timeout=15)

    def cleanup_readonly_dest(self):
        dest = self.dest_root / "node-v24.13.1"
        if dest.exists():
            for path in [dest, *dest.rglob("*")]:
                if not path.is_symlink():
                    try:
                        path.chmod(0o755)
                    except OSError:
                        pass

    def test_check_missing_returns_2(self):
        res = self.run_tool("--check")
        self.assertEqual(res.returncode, 2)
        self.assertIn("NOT_INSTALLED", res.stdout)

    def test_dry_run_does_not_write_dest(self):
        res = self.run_tool("--dry-run")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("WOULD_INSTALL", res.stdout)
        self.assertFalse(self.dest_root.exists())

    def test_apply_is_idempotent_readonly_and_survives_source_removal(self):
        self.addCleanup(self.cleanup_readonly_dest)
        res1 = self.run_tool("--apply", use_default_python=True)
        self.assertEqual(res1.returncode, 0, res1.stderr)
        self.assertIn("INSTALLED:", res1.stdout)

        dest = self.dest_root / "node-v24.13.1"
        dest_node = dest / "bin" / "node"
        manifest = dest / ".toolchain-manifest.json"
        self.assertTrue(dest_node.is_file())
        self.assertFalse(dest_node.is_symlink())
        self.assertTrue((dest / "bin" / "npm").is_symlink())

        # Verify read-only mode on installed binary and manifest
        self.assertEqual(stat.S_IMODE(dest_node.stat().st_mode) & 0o222, 0)
        self.assertEqual(stat.S_IMODE(manifest.stat().st_mode) & 0o222, 0)

        expected_sha = hashlib.sha256((self.source_dir / "bin" / "node").read_bytes()).hexdigest()
        doc = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], "jcv.toolchain-manifest/v1")
        self.assertEqual(doc["version"], "v24.13.1")
        self.assertEqual(doc["node_bin_sha256"], expected_sha)
        self.assertNotIn(str(self.source_dir), manifest.read_text(encoding="utf-8"))

        # Second --apply is idempotent (no rewrite)
        mtime_before = manifest.stat().st_mtime_ns
        res2 = self.run_tool("--apply")
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertIn("ALREADY_INSTALLED:", res2.stdout)
        self.assertEqual(manifest.stat().st_mtime_ns, mtime_before)

        # --dry-run on installed dest reports ALREADY_INSTALLED
        res_dry = self.run_tool("--dry-run")
        self.assertEqual(res_dry.returncode, 0, res_dry.stderr)
        self.assertIn("ALREADY_INSTALLED:", res_dry.stdout)

        # --check passes with source present
        chk1 = self.run_tool("--check")
        self.assertEqual(chk1.returncode, 0, chk1.stderr)
        self.assertIn("OK:", chk1.stdout)
        self.assertIn(expected_sha, chk1.stdout)

        # --check still passes if source nvm is modified (decoupled from ~/.nvm)
        self.make_fake_node(self.source_dir, "v24.99.0")
        chk_mod = self.run_tool("--check")
        self.assertEqual(chk_mod.returncode, 0, chk_mod.stderr)
        self.assertIn("OK:", chk_mod.stdout)

        # --check still passes after source nvm directory is removed
        shutil.rmtree(self.source_dir)
        chk2 = self.run_tool("--check")
        self.assertEqual(chk2.returncode, 0, chk2.stderr)
        self.assertIn("OK:", chk2.stdout)

    def test_tamper_detection_fails_closed(self):
        self.addCleanup(self.cleanup_readonly_dest)
        self.assertEqual(self.run_tool("--apply").returncode, 0)

        dest = self.dest_root / "node-v24.13.1"
        dest_node = dest / "bin" / "node"
        dest.chmod(0o755)
        (dest / "bin").chmod(0o755)
        dest_node.chmod(0o755)
        original_bytes = dest_node.read_bytes()
        dest_node.write_bytes(original_bytes + b"# tampered\n")

        chk = self.run_tool("--check")
        self.assertEqual(chk.returncode, 1)
        self.assertIn("SHA-256 mismatch", chk.stderr)

        # --apply refuses to overwrite corrupted destination
        app = self.run_tool("--apply")
        self.assertEqual(app.returncode, 1)
        self.assertIn("refusing to overwrite", app.stderr)
        self.assertIn("# tampered", dest_node.read_text(encoding="utf-8"))

    def test_wrong_source_version_fails_before_install(self):
        self.make_fake_node(self.source_dir, "v22.0.0")
        res = self.run_tool("--apply")
        self.assertEqual(res.returncode, 1)
        self.assertIn("version mismatch", res.stderr)
        self.assertFalse((self.dest_root / "node-v24.13.1").exists())

    def test_symlink_dest_is_rejected(self):
        self.dest_root.mkdir(parents=True)
        (self.dest_root / "node-v24.13.1").symlink_to(self.root / "elsewhere")
        chk = self.run_tool("--check")
        self.assertEqual(chk.returncode, 1)
        self.assertIn("symlink", chk.stderr)
        app = self.run_tool("--apply")
        self.assertEqual(app.returncode, 1)
        self.assertIn("symlink", app.stderr)

    def test_unmounted_volumes_jcv_projects_guard(self):
        for mode in ("--apply", "--dry-run", "--check"):
            with self.subTest(mode=mode):
                cmd = [
                    "/bin/bash",
                    str(SCRIPT),
                    mode,
                    "--source",
                    str(self.source_dir),
                    "--dest-root",
                    "/Volumes/JCV-Projects/runtime/_toolchains",
                    "--mount-bin",
                    str(self.mount_bin),
                    "--python-bin",
                    sys.executable,
                ]
                res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=15)
                self.assertEqual(res.returncode, 1)
                self.assertIn("/Volumes/JCV-Projects is not mounted", res.stderr)

    def test_trailing_slash_normalization_and_version_validation(self):
        self.addCleanup(self.cleanup_readonly_dest)
        # Trailing slash on --source must still copy cleanly via cp -RPp
        cmd = [
            "/bin/bash",
            str(SCRIPT),
            "--apply",
            "--source",
            str(self.source_dir) + "/",
            "--dest-root",
            str(self.dest_root) + "/",
            "--allow-unmounted-dest",
            "--mount-bin",
            str(self.mount_bin),
            "--python-bin",
            sys.executable,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=15)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("INSTALLED:", res.stdout)

        # Symlink --dest-root with trailing slash must still be rejected
        sym_root = self.root / "sym-root"
        sym_root.symlink_to(self.dest_root)
        res_sym_root = subprocess.run(
            [
                "/bin/bash",
                str(SCRIPT),
                "--check",
                "--dest-root",
                str(sym_root) + "/",
                "--allow-unmounted-dest",
                "--python-bin",
                sys.executable,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(res_sym_root.returncode, 1)
        self.assertIn("symlink", res_sym_root.stderr)

        # Symlink --source with trailing slash must still be rejected
        sym_src = self.root / "sym-src"
        sym_src.symlink_to(self.source_dir)
        res_sym_src = subprocess.run(
            [
                "/bin/bash",
                str(SCRIPT),
                "--dry-run",
                "--source",
                str(sym_src) + "/",
                "--dest-root",
                str(self.dest_root),
                "--allow-unmounted-dest",
                "--python-bin",
                sys.executable,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(res_sym_src.returncode, 1)
        self.assertIn("symlink", res_sym_src.stderr)

        # Invalid --version values containing / or empty/.. must be rejected
        for bad_ver in ("", "..", "v24/13"):
            with self.subTest(bad_ver=bad_ver):
                res_ver = self.run_tool("--check", "--version", bad_ver)
                self.assertEqual(res_ver.returncode, 2)
                self.assertIn("invalid --version", res_ver.stderr)

    def test_shell_syntax(self):
        bash_res = subprocess.run(["/bin/bash", "-n", str(SCRIPT)], capture_output=True, text=True, check=False)
        self.assertEqual(bash_res.returncode, 0, bash_res.stderr)
        zsh_bin = shutil.which("zsh")
        if zsh_bin:
            zsh_res = subprocess.run([zsh_bin, "-n", str(SCRIPT)], capture_output=True, text=True, check=False)
            self.assertEqual(zsh_res.returncode, 0, zsh_res.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
