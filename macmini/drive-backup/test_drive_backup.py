#!/usr/bin/env python3
"""Offline tests and restore drill for macmini/drive-backup/drive_backup.py."""
from __future__ import annotations

import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import tokenize
import unittest
from datetime import datetime
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "drive_backup.py"
sys.path.insert(0, str(HERE))
import drive_backup as db  # noqa: E402

SUN_OK = "2026-12-27T09:00:00+08:00"
RUN_DIR = "2026-12-27-090000"
FAKE_ID = "1fakeDriveItemIdForTest0000000001"


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_fake_drive_tools(bin_dir: Path, state_file: Path, *, mode: str = "ok") -> dict[str, str]:
    bin_dir.mkdir(parents=True, exist_ok=True)
    state_file.write_text("0", encoding="utf-8")
    if mode == "ok":
        xa = f"#!/bin/sh\necho '{FAKE_ID}'\nexit 0\n"
        fp = (
            "#!/bin/sh\n"
            "echo 'isUploaded = 1;'\n"
            "echo 'isUploading = 0;'\n"
            "echo 'hasUnresolvedConflicts = 0;'\n"
            "echo 'isExcludedFromSync = 0;'\n"
            "exit 0\n"
        )
    elif mode == "poll_then_ok":
        xa = (
            "#!/usr/bin/env python3\n"
            "from pathlib import Path\n"
            f"sf = Path({str(state_file)!r})\n"
            "n = int(sf.read_text()) + 1\n"
            "sf.write_text(str(n))\n"
            "if n < 2:\n"
            "    raise SystemExit(1)\n"
            f"print({FAKE_ID!r})\n"
        )
        fp = (
            "#!/bin/sh\n"
            "echo 'isUploaded = 1;'\n"
            "echo 'isUploading = 0;'\n"
            "echo 'hasUnresolvedConflicts = 0;'\n"
            "echo 'isExcludedFromSync = 0;'\n"
            "exit 0\n"
        )
    elif mode == "uploading":
        xa = f"#!/bin/sh\necho '{FAKE_ID}'\nexit 0\n"
        fp = (
            "#!/bin/sh\n"
            "echo 'isUploaded = 0;'\n"
            "echo 'isUploading = 1;'\n"
            "echo 'hasUnresolvedConflicts = 0;'\n"
            "echo 'isExcludedFromSync = 0;'\n"
            "exit 0\n"
        )
    elif mode == "local_id":
        xa = "#!/bin/sh\necho 'local-fakeTestPlaceholder000001'\nexit 0\n"
        fp = (
            "#!/bin/sh\n"
            "echo 'isUploaded = 1;'\n"
            "echo 'isUploading = 0;'\n"
            "echo 'hasUnresolvedConflicts = 0;'\n"
            "echo 'isExcludedFromSync = 0;'\n"
            "exit 0\n"
        )
    else:
        xa = "#!/bin/sh\nexit 1\n"
        fp = "#!/bin/sh\nexit 1\n"
    _write_exec(bin_dir / "xattr", xa)
    _write_exec(bin_dir / "fileproviderctl", fp)
    return {**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "")}


def _init_git_repo(repo: Path, filename: str, content: str) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (repo / filename).write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", filename], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, env=env, stdout=subprocess.DEVNULL)
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def _make_good_backup_dir(dest: Path, run_id: str, pkg_name: str = "p", *, file_bytes: bytes = b"ok", package_names: list[str] | None = None) -> Path:
    dd = dest / run_id
    dd.mkdir(parents=True, exist_ok=True)
    arc = dd / f"{pkg_name}.tar.gz"
    arc.write_bytes(file_bytes)
    doc = {
        "tool": "jcv-drive-backup",
        "ok": True,
        "run_id": run_id,
        "package_names": package_names if package_names is not None else [pkg_name],
        "packages": [{
            "name": pkg_name,
            "ok": True,
            "file_count": 1,
            "size": len(file_bytes),
            "source_bytes": len(file_bytes),
            "files": [{"name": arc.name, "size": len(file_bytes)}],
        }],
    }
    (dd / "backup-receipt.json").write_text(json.dumps(doc), encoding="utf-8")
    return dd


class DriveBackupTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="jo54-")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.src = self.root / "src"
        self.stage = self.root / "stage"
        self.dest = self.root / "dest"
        self.receipt = self.root / "logs" / "last.json"
        self.bin = self.root / "bin"
        self.state = self.root / "poll.state"
        self.src.mkdir()
        self.dest.mkdir()
        env_patch = patch.dict(os.environ, {"HOME": str(self.root)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _cfg(self, packages: list[dict], **extra) -> Path:
        data = {
            "destination": str(self.dest),
            "staging_dir": str(self.stage),
            "receipt_path": str(self.receipt),
            "internal_disk_path": str(self.root),
            "external_disk_path": str(self.root),
            "min_internal_gib": 0,
            "min_external_gib": 0,
            "keep_backups": 4,
            "upload_timeout_sec": 10,
            "upload_poll_sec": 0.05,
            "packages": packages,
        }
        data.update(extra)
        path = self.root / "config.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def _run_cli(self, cfg_path: Path, *extra_args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        run_env = dict(env or _make_fake_drive_tools(self.bin, self.state, mode="ok"))
        run_env["HOME"] = str(self.root)
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--config", str(cfg_path), *extra_args],
            capture_output=True,
            text=True,
            env=run_env,
            timeout=30,
        )

    def _tar_names(self, tar_path: Path) -> set[str]:
        with tarfile.open(tar_path, "r:gz") as tf:
            return {m.name for m in tf.getmembers()}

    def test_line_count_limit(self):
        lines = SCRIPT.read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 1228, f"drive_backup.py has {len(lines)} lines (> 1228)")
        with SCRIPT.open("rb") as handle:
            semis = [tok.start for tok in tokenize.tokenize(handle.readline) if tok.type == tokenize.OP and tok.string == ";"]
        self.assertEqual(semis, [], f"unexpected semicolon-joined statements at {semis}")

    def test_all_hard_excludes_blocked(self):
        pkg_dir = self.src / "pkg"
        pkg_dir.mkdir()
        (pkg_dir / "keep.txt").write_text("keep-me", encoding="utf-8")
        blocked_files = [
            "app.env", "app.env.local", ".env", ".env.prod",
            "google-oauth.json", "my_credential_file.json", "cert.pem", "private.key",
            "api_token.json", "api_token.txt", "api_token.env", ".token-cache",
            "client_secret.json", "client_secret.txt", "client_secret.env", "app_secret.yaml", "app_secret.yml", ".secret",
            ".podcast-local.json", "._appledouble", ".DS_Store", "photo.PNG", "archive.zip",
        ]
        blocked_dirs = ["keys", "token", "secret", "trial-1", "answer-side-notes", "node_modules", ".cache", ".tmp", "site-preview"]
        for fn in blocked_files:
            (pkg_dir / fn).write_text("fake-sensitive-data", encoding="utf-8")
        for dn in blocked_dirs:
            d = pkg_dir / dn
            d.mkdir()
            (d / "inside.txt").write_text("must-not-appear", encoding="utf-8")
        cfg = self._cfg([{"name": "p1", "base": str(self.src), "paths": ["pkg"], "exclude": ["*.png", "*.zip", "site-*"]}])
        env = _make_fake_drive_tools(self.bin, self.state, mode="ok")
        dry = self._run_cli(cfg, "--dry-run", "--now", SUN_OK, env=env)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        for name in blocked_files + blocked_dirs:
            self.assertIn(f"- [excluded] pkg/{name}", dry.stdout, name)
        run = self._run_cli(cfg, "--now", SUN_OK, env=env)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self._tar_names(self.dest / RUN_DIR / "p1.tar.gz"), {"pkg/keep.txt"})

    def test_narrowed_token_secret_excludes_keep_code_files(self):
        pkg_dir = self.src / "code"
        pkg_dir.mkdir()
        keep = ["design-tokens.css", "tokenizer.py", "redact-secrets-stream.sh", "secrets-guide.md"]
        drop = ["oauth-token.json", "my_token.txt", "app_token.env", ".token.local", "db_secret.yaml", "api_secret.yml", ".secret-key"]
        for fn in keep + drop:
            (pkg_dir / fn).write_text("ordinary code or doc", encoding="utf-8")
        cfg = self._cfg([{"name": "code", "base": str(self.src), "paths": ["code"], "exclude": []}])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        names = self._tar_names(self.dest / RUN_DIR / "code.tar.gz")
        self.assertEqual(names, {f"code/{fn}" for fn in keep})

    def test_symlink_stored_as_link_not_followed(self):
        pkg_dir = self.src / "sym"
        pkg_dir.mkdir()
        outside = self.root / "outside_dir"
        outside.mkdir()
        (outside / "note.txt").write_text("outside-content", encoding="utf-8")
        (pkg_dir / "file_link").symlink_to(outside / "note.txt")
        (pkg_dir / "dir_link").symlink_to(outside)
        (pkg_dir / "normal.txt").write_text("ok", encoding="utf-8")
        cfg = self._cfg([{"name": "s", "base": str(self.src), "paths": ["sym"], "exclude": []}])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        with tarfile.open(self.dest / RUN_DIR / "s.tar.gz", "r:gz") as tf:
            members = {m.name: m for m in tf.getmembers()}
        self.assertEqual(set(members), {"sym/file_link", "sym/dir_link", "sym/normal.txt"})
        self.assertTrue(members["sym/file_link"].issym())
        self.assertTrue(members["sym/dir_link"].issym())
        self.assertEqual(members["sym/file_link"].linkname, str(outside / "note.txt"))
        self.assertEqual(members["sym/dir_link"].linkname, str(outside))

    def test_spaces_and_chinese_filenames(self):
        d = self.src / "中文 資料夾"
        d.mkdir()
        (d / "測試 檔案.txt").write_text("你好世界", encoding="utf-8")
        (d / "連結 檔").symlink_to("測試 檔案.txt")
        cfg = self._cfg([{"name": "zh", "base": str(self.src), "paths": ["中文 資料夾"], "exclude": []}])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = self.root / "extract_zh"
        out.mkdir()
        with tarfile.open(self.dest / RUN_DIR / "zh.tar.gz", "r:gz") as tf:
            tf.extractall(out)
        self.assertEqual((out / "中文 資料夾" / "測試 檔案.txt").read_text(encoding="utf-8"), "你好世界")
        self.assertEqual(os.readlink(out / "中文 資料夾" / "連結 檔"), "測試 檔案.txt")

    def test_source_modified_mid_backup(self):
        pkg_dir = self.src / "live"
        pkg_dir.mkdir()
        target = pkg_dir / "HA-inbox.md"
        target.write_text("initial-" * 10000, encoding="utf-8")
        orig_open = Path.open
        mutated = {"done": False}

        def mutating_open(path_obj, *args, **kwargs):
            handle = orig_open(path_obj, *args, **kwargs)
            if path_obj == target and args[:1] == ("rb",) and not mutated["done"]:
                orig_read = handle.read

                def wrapped_read(size=-1):
                    data = orig_read(size)
                    if not mutated["done"]:
                        mutated["done"] = True
                        target.write_text("changed-during-copy", encoding="utf-8")
                    return data

                handle.read = wrapped_read
            return handle

        pkg = {"name": "live", "base": str(self.src), "paths": ["live"], "exclude": []}
        entries, excluded, skipped = db.collect_entries(pkg)
        with patch.object(Path, "open", autospec=True, side_effect=mutating_open):
            arts, info = db.build_tar(pkg, entries, self.stage / RUN_DIR, excluded, skipped)
        self.assertTrue(mutated["done"])
        self.assertEqual(info["file_count"], 1)
        self.assertEqual(json.loads(arts[1].read_text(encoding="utf-8"))["file_count"], 1)

    def test_include_filter_and_exclude_priority(self):
        bdir = self.src / "briefs"
        (bdir / "sub").mkdir(parents=True)
        (bdir / "keep.md").write_text("md", encoding="utf-8")
        (bdir / "sub" / "keep.PY").write_text("py", encoding="utf-8")
        (bdir / "drop.bin").write_text("bin", encoding="utf-8")
        proof = bdir / "my-proof-dir"
        proof.mkdir()
        (proof / "note.md").write_text("excluded-by-dir", encoding="utf-8")
        (bdir / "app.env.md").write_text("excluded-by-hard-rule", encoding="utf-8")
        (bdir / "sym_keep.txt").symlink_to("keep.md")
        (bdir / "sym_drop.png").symlink_to("keep.md")
        cfg = self._cfg([{"name": "briefs", "base": str(self.src), "paths": ["briefs"], "include": ["*.md", "*.py", "*.txt"], "exclude": ["*proof*"]}])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self._tar_names(self.dest / RUN_DIR / "briefs.tar.gz"), {"briefs/keep.md", "briefs/sub/keep.PY", "briefs/sym_keep.txt"})

    def test_max_file_mib_skipped_large(self):
        d = self.src / "capped"
        d.mkdir()
        (d / "small.txt").write_text("ok", encoding="utf-8")
        (d / "huge.txt").write_bytes(b"a" * (2 * 1024 * 1024))
        cfg = self._cfg([{"name": "capped", "base": str(self.src), "paths": ["capped"], "exclude": [], "max_file_mib": 1}])
        dry = self._run_cli(cfg, "--dry-run", "--now", SUN_OK)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("skipped_large=1", dry.stdout)
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self._tar_names(self.dest / RUN_DIR / "capped.tar.gz"), {"capped/small.txt"})
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual(rec["packages"][0]["skipped_large"], [{"path": "capped/huge.txt", "size": 2 * 1024 * 1024}])

    def test_secret_content_scan_skips_and_never_logs_values(self):
        d = self.src / "scan"
        d.mkdir()
        (d / "clean.md").write_text("ordinary text", encoding="utf-8")
        fake_secrets = {
            "f_ant.txt": ("anthropic_key", "sk-" + "ant-" + "api03-" + "A1B2C3D4E5F6G7H8I9J0"),
            "f_proj.txt": ("openai_like_key", "sk-" + "proj-" + "a1B2c3D4e5F6g7H8i9J0k1L2"),
            "f_mix.txt": ("openai_like_key", "sk-" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8"),
            "f_ghp.txt": ("github_token", "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"),
            "f_gho.txt": ("github_token", "gh" + "o_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"),
            "f_gpat.txt": ("github_token", "github_" + "pat_" + "11ABCDEFG0123456789_xyz"),
            "f_aiza.txt": ("google_api_key", "AI" + "za" + "SyFakeTestKey0123456789_abcdef01234"),
            "f_ya29.txt": ("google_oauth_token", "ya" + "29." + "a0FakeTestToken_0123456789abcdef"),
            "f_ref.txt": ("google_refresh_token", "1//" + "0g" + "FakeTestRefresh0123456789abcdef"),
            "f_xox.txt": ("slack_token", "xo" + "xb-" + "1234567890-abcdef"),
            "f_tg.txt": ("telegram_bot_token", "123456789" + ":" + "AAF_fakeTestTelegramBot0123456789ab"),
            "f_pk.txt": ("private_key", "-----" + "BEGIN " + "RSA PRIVATE KEY" + "-----\nbody\n"),
        }
        for fname, (_, value) in fake_secrets.items():
            (d / fname).write_text(f"val={value}\n", encoding="utf-8")
        cfg = self._cfg([{"name": "scan", "base": str(self.src), "paths": ["scan"], "exclude": []}])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self._tar_names(self.dest / RUN_DIR / "scan.tar.gz"), {"scan/clean.md"})
        rec_text = self.receipt.read_text(encoding="utf-8")
        manifest_text = (self.dest / RUN_DIR / "scan.manifest.json").read_text(encoding="utf-8")
        rec_obj = json.loads(rec_text)
        for fname, (expected_kind, value) in fake_secrets.items():
            self.assertNotIn(value.strip(), rec_text)
            self.assertNotIn(value.strip(), manifest_text)
            entry = next(e for e in rec_obj["packages"][0]["skipped_secrets"] if e["path"] == f"scan/{fname}")
            self.assertEqual(entry["kind"], expected_kind)
            self.assertEqual(set(entry), {"path", "kind"})

    def test_sk_regex_precision_and_repeated_chars(self):
        self.assertIsNone(db.detect_secret_text("https://example.invalid/sk-hynix-2026-memory-report-slug"))
        self.assertIsNone(db.detect_secret_text("sk-" + "proj-" + ("a" * 24)))
        self.assertIsNone(db.detect_secret_text("sk-" + "ant-" + ("A" * 24)))
        self.assertIsNone(db.detect_secret_text("sk-" + "lowercaseonly1234567890"))
        self.assertEqual(db.detect_secret_text("sk-" + "proj-" + "A1b2C3d4E5f6G7h8I9j0K1"), "openai_like_key")
        self.assertEqual(db.detect_secret_text("sk-" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7"), "openai_like_key")
        self.assertEqual(db.detect_secret_text("sk-" + "ant-" + "A1b2C3d4E5f6G7h8I9j0"), "anthropic_key")

    def test_utf16_telegram_bot_prefix_large_text_chunk_scan_and_binary_not_scanned(self):
        d = self.src / "scan2"
        d.mkdir()
        (d / "clean.txt").write_text("ok", encoding="utf-8")
        ant = "sk-" + "ant-" + "A1b2C3d4E5f6G7h8I9j0K1"
        tg = "123456789" + ":" + "AAF_fakeTestTelegramBot0123456789ab"
        (d / "u16le.txt").write_bytes(f"key={ant}\n".encode("utf-16-le"))
        (d / "u16be.txt").write_bytes(f"key={ant}\n".encode("utf-16-be"))
        (d / "u16bom.txt").write_bytes(f"key={ant}\n".encode("utf-16"))
        (d / "tg_bot_url.txt").write_text(f"https://example.invalid/bot{tg}/sendMessage\n", encoding="utf-8")
        # > 5 MiB text file with secret straddling a 256 KiB chunk boundary
        boundary_pad = b"x" * (db.SCAN_CHUNK - 11) + b" "
        large_secret = boundary_pad + ant.encode("ascii") + b" " + (b"y" * (5 * 1024 * 1024))
        (d / "large_boundary.txt").write_bytes(large_secret)
        # Binary file should NOT be scanned and MUST be counted in not_scanned
        (d / "blob.bin").write_bytes(b"\x00\xff\x01\x02" + ant.encode("ascii"))
        cfg = self._cfg([{"name": "scan2", "base": str(self.src), "paths": ["scan2"], "exclude": []}])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self._tar_names(self.dest / RUN_DIR / "scan2.tar.gz"), {"scan2/clean.txt", "scan2/blob.bin"})
        pkg_rec = json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]
        self.assertEqual(pkg_rec["not_scanned"], 1)
        skipped_paths = {e["path"] for e in pkg_rec["skipped_secrets"]}
        self.assertEqual(skipped_paths, {"scan2/u16le.txt", "scan2/u16be.txt", "scan2/u16bom.txt", "scan2/tg_bot_url.txt", "scan2/large_boundary.txt"})

    def test_in_memory_under_limit_and_spill_over_limit(self):
        d = self.src / "memtest"
        d.mkdir()
        (d / "small.bin").write_bytes(b"s" * 100)
        (d / "big.bin").write_bytes(b"b" * 300)
        pkg = {"name": "memtest", "base": str(self.src), "paths": ["memtest"], "exclude": []}
        stage = self.stage / RUN_DIR
        created_snap = []
        orig_open = Path.open

        def tracking_open(path_obj, *args, **kwargs):
            if path_obj.name.endswith(".snap.tmp") and args[:1] == ("wb",):
                created_snap.append(path_obj.name)
            return orig_open(path_obj, *args, **kwargs)

        with patch.object(db, "MEM_BUF_LIMIT", 200), patch.object(Path, "open", autospec=True, side_effect=tracking_open):
            entries, excluded, skipped = db.collect_entries(pkg)
            arts, info = db.build_tar(pkg, entries, stage, excluded, skipped)
        self.assertEqual(info["file_count"], 2)
        self.assertEqual(len(created_snap), 1)
        self.assertFalse((stage / ".memtest.snap.tmp").exists())
        self.assertEqual(self._tar_names(arts[0]), {"memtest/small.bin", "memtest/big.bin"})

    def test_per_run_timestamp_dir_and_failed_rename_cleanup(self):
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        cfg_ok = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}])
        r1 = self._run_cli(cfg_ok, "--now", "2026-12-27T09:00:00+08:00")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        cfg_bad = self._cfg([{"name": "p", "base": str(self.src), "paths": ["missing.txt"], "exclude": []}])
        r2 = self._run_cli(cfg_bad, "--now", "2026-12-27T10:00:00+08:00")
        self.assertNotEqual(r2.returncode, 0)
        self.assertTrue((self.dest / "2026-12-27-090000").is_dir())
        self.assertTrue((self.dest / "2026-12-27-100000-FAILED").is_dir())
        cfg_ok = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}])
        r3 = self._run_cli(cfg_ok, "--now", "2026-12-27T11:00:00+08:00")
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertTrue((self.dest / "2026-12-27-090000").is_dir())
        self.assertTrue((self.dest / "2026-12-27-110000").is_dir())
        self.assertFalse((self.dest / "2026-12-27-100000-FAILED").exists())

    def test_unreadable_directory_fails_package_and_records_path(self):
        if os.geteuid() == 0:
            self.skipTest("root bypasses chmod 000")
        d = self.src / "perm"
        locked = d / "locked_sub"
        locked.mkdir(parents=True)
        (d / "ok.txt").write_text("ok", encoding="utf-8")
        (locked / "secret.txt").write_text("hidden", encoding="utf-8")
        locked.chmod(0o000)
        self.addCleanup(lambda: locked.chmod(0o755))
        cfg = self._cfg([{"name": "perm", "base": str(self.src), "paths": ["perm"], "exclude": []}])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertNotEqual(res.returncode, 0)
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertFalse(rec["ok"])
        self.assertIn("locked_sub", rec["packages"][0]["error"])

    def test_empty_packages_and_zero_file_package_fail(self):
        cfg_empty = self._cfg([])
        self.assertNotEqual(self._run_cli(cfg_empty, "--now", SUN_OK).returncode, 0)
        self.assertNotEqual(self._run_cli(cfg_empty, "--dry-run", "--now", SUN_OK).returncode, 0)
        empty_dir = self.src / "empty_dir"
        empty_dir.mkdir()
        cfg_zero = self._cfg([{"name": "zero", "base": str(self.src), "paths": ["empty_dir"], "exclude": []}])
        self.assertNotEqual(self._run_cli(cfg_zero, "--dry-run", "--now", SUN_OK).returncode, 0)
        self.assertNotEqual(self._run_cli(cfg_zero, "--now", SUN_OK).returncode, 0)

    def test_shrink_guard_and_accept_shrink(self):
        d = self.src / "sh"
        d.mkdir()
        for i in range(10):
            (d / f"f{i}.txt").write_text("payload-" * 50, encoding="utf-8")
        cfg = self._cfg([{"name": "sh", "base": str(self.src), "paths": ["sh"], "exclude": []}])
        r1 = self._run_cli(cfg, "--now", "2026-12-27T09:00:00+08:00")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        # Drop > 20% files
        for i in range(5):
            (d / f"f{i}.txt").unlink()
        r2 = self._run_cli(cfg, "--now", "2026-12-27T10:00:00+08:00")
        self.assertNotEqual(r2.returncode, 0)
        rec2 = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIn("10 -> 5", rec2["packages"][0]["error"])
        # Even after a failed run overwrote last.json, shrink guard STILL compares against last good backup
        r3 = self._run_cli(cfg, "--now", "2026-12-27T11:00:00+08:00")
        self.assertNotEqual(r3.returncode, 0)
        # Manual override allows it
        r4 = self._run_cli(cfg, "--now", "2026-12-27T12:00:00+08:00", "--accept-shrink", "sh")
        self.assertEqual(r4.returncode, 0, r4.stderr)

    def test_post_copy_sha256_verification(self):
        src_file = self.src / "a.bin"
        src_file.write_bytes(b"hello world")
        dst_dir = self.dest / RUN_DIR
        dst_dir.mkdir()
        orig_sha = db.sha256_file
        with patch.object(db, "sha256_file", side_effect=lambda p: "0" * 64 if p.parent == dst_dir else orig_sha(p)):
            with self.assertRaisesRegex(RuntimeError, "post-copy SHA-256 mismatch"):
                db._copy_atomic(src_file, dst_dir)

    def test_destination_not_recreated_if_removed_mid_run(self):
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        dst_dir = self.dest / RUN_DIR
        with self.assertRaises(FileNotFoundError):
            db._copy_atomic(self.src / "a.txt", dst_dir)
        self.assertFalse(dst_dir.exists())

    def test_missing_destination_refuses(self):
        (self.src / "a.txt").write_text("a", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], destination=str(self.root / "absent"))
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("destination missing", res.stderr)
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual(rec["result"], "preflight_failed")

    def test_disk_space_preflight(self):
        (self.src / "a.txt").write_text("a", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], min_internal_gib=999999, min_external_gib=0)
        self.assertIn("internal disk free space", self._run_cli(cfg, "--now", SUN_OK).stderr)
        cfg2 = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], min_internal_gib=0, min_external_gib=999999)
        self.assertIn("external disk free space", self._run_cli(cfg2, "--now", SUN_OK).stderr)

    def test_startup_cleans_all_old_staging_leftovers(self):
        (self.src / "ok.txt").write_text("clean", encoding="utf-8")
        (self.stage / "2026-12-01").mkdir(parents=True)
        (self.stage / "2026-12-20-090000").mkdir(parents=True)
        (self.stage / "2026-12-21-090000-FAILED").mkdir(parents=True)
        (self.stage / "stray.part").write_text("stale", encoding="utf-8")
        (self.stage / "foreign_dir").mkdir(parents=True)
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["ok.txt"], "exclude": []}])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse((self.stage / "2026-12-01").exists())
        self.assertFalse((self.stage / "2026-12-20-090000").exists())
        self.assertFalse((self.stage / "2026-12-21-090000-FAILED").exists())
        self.assertFalse((self.stage / "stray.part").exists())
        self.assertTrue((self.stage / "foreign_dir").is_dir())

    def test_retention_verifies_files_never_deletes_current_and_keeps_when_le_4(self):
        for rid in ("2026-11-22-090000", "2026-11-29-090000", "2026-12-06-090000", "2026-12-13-090000"):
            _make_good_backup_dir(self.dest, rid)
        # Corrupt backup (size mismatch -> bad) and missing-artifact backup (FileNotFoundError -> uncertain)
        corrupt = _make_good_backup_dir(self.dest, "2026-12-20-090000")
        (corrupt / "p.tar.gz").write_bytes(b"corrupted-wrong-size")
        missing_art = _make_good_backup_dir(self.dest, "2026-12-21-090000")
        (missing_art / "p.tar.gz").unlink()
        # Missing artifact is uncertain -> nothing deleted even with 5th good backup
        with patch.object(db, "is_uploaded", return_value=True):
            _make_good_backup_dir(self.dest, "2026-12-27-090000")
            res_unc = db._prune_worker_exec(self.dest, 4, "2026-12-27-090000", ["p"])
            self.assertEqual(res_unc["pruned"], [])
            self.assertTrue(any("不確定" in w for w in res_unc["warnings"]))
            shutil.rmtree(missing_art)
            # With missing_art removed, confirmed bad (wrong-size corrupt) does NOT block pruning oldest good
            res1 = db._prune_worker_exec(self.dest, 4, "2026-12-27-090000", ["p"])
            self.assertEqual(res1["pruned"], ["2026-11-22-090000"])
            self.assertTrue(corrupt.is_dir())
            # current_run_id is NEVER deleted even if older than keep window
            res2 = db._prune_worker_exec(self.dest, 1, "2026-11-29-090000", ["p"])
            self.assertNotIn("2026-11-29-090000", res2["pruned"])
            self.assertTrue((self.dest / "2026-11-29-090000").is_dir())

    def test_failed_run_deletes_no_old_backups(self):
        old_ids = ["2026-11-22-090000", "2026-11-29-090000", "2026-12-06-090000", "2026-12-13-090000", "2026-12-20-090000"]
        for rid in old_ids:
            _make_good_backup_dir(self.dest, rid, pkg_name="bad")
        cfg = self._cfg([{"name": "bad", "base": str(self.src), "paths": ["missing"], "exclude": []}], keep_backups=4)
        self.assertNotEqual(self._run_cli(cfg, "--now", SUN_OK).returncode, 0)
        for rid in old_ids:
            self.assertTrue((self.dest / rid).is_dir())

    def test_manifest_excluded_and_receipt_counts(self):
        d = self.src / "vis"
        (d / "node_modules").mkdir(parents=True)
        (d / "node_modules" / "nested.js").write_text("x", encoding="utf-8")
        (d / "keep.txt").write_text("ok", encoding="utf-8")
        (d / "raw.bin").write_bytes(b"\x00\x01\x02")
        cfg = self._cfg([{"name": "vis", "base": str(self.src), "paths": ["vis"], "exclude": []}])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        manifest = json.loads((self.dest / RUN_DIR / "vis.manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["excluded"], ["vis/node_modules"])
        self.assertEqual(manifest["not_scanned"], 1)
        pkg_rec = json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]
        self.assertEqual(pkg_rec["excluded_count"], 1)
        self.assertEqual(pkg_rec["not_scanned"], 1)

    def test_lock_prevents_concurrent_run_without_touching_receipt(self):
        (self.src / "a.txt").write_text("a", encoding="utf-8")
        other_dest = self.root / "other-dest"
        other_dest.mkdir()
        other_receipt = self.root / "other-logs" / "last.json"
        lock_file = db.lock_path_for(self.dest)
        self.assertEqual(lock_file.parent, self.root / "Library" / "Logs" / "jcv-drive-backup")
        self.assertRegex(lock_file.name, r"^[0-9a-f]{16}\.lock$")
        # Same destination (even with trailing slash & different receipt) shares the same lock
        self.assertEqual(db.lock_path_for(Path(str(self.dest) + "/")), lock_file)
        self.assertNotEqual(db.lock_path_for(other_dest), lock_file)
        other_receipt.parent.mkdir(parents=True, exist_ok=True)
        sentinel = json.dumps({"ok": True, "sentinel": "keep"})
        other_receipt.write_text(sentinel, encoding="utf-8")
        cfg = self._cfg(
            [{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}],
            destination=str(self.dest) + "/",
            receipt_path=str(other_receipt),
        )
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            res = self._run_cli(cfg, "--now", SUN_OK)
        finally:
            os.close(fd)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("already running", res.stderr)
        self.assertEqual(other_receipt.read_text(encoding="utf-8"), sentinel)

    def test_escape_variants_and_raw_match(self):
        ant = "sk-" + "ant-" + "A1b2C3d4E5f6G7h8I9j0K1"
        ak = "AK" + "IA" + "0123456789ABCDEF"
        self.assertEqual(db.detect_secret_text(json.dumps({"k": f"val={ant}\n"}, ensure_ascii=True)), "anthropic_key")
        self.assertEqual(db.detect_secret_text(f"token%3D{ant}"), "anthropic_key")
        self.assertEqual(db.detect_secret_text(f"\\u003c{ak}\\u003e"), "aws_access_key")
        self.assertEqual(db.detect_secret_text(f"\x1b[31m{ant}\x1b[0m"), "anthropic_key")
        self.assertEqual(db.detect_secret_text(f"x\\f{ak}"), "aws_access_key")
        self.assertEqual(db.detect_secret_text(ant), "anthropic_key")

    def test_same_second_rerun_never_touches_existing_final_dir(self):
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}])
        r1 = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        final_dir = self.dest / RUN_DIR
        before = {p.name: p.read_bytes() for p in sorted(final_dir.iterdir())}
        r2 = self._run_cli(cfg, "--now", SUN_OK)
        self.assertNotEqual(r2.returncode, 0)
        after = {p.name: p.read_bytes() for p in sorted(final_dir.iterdir())}
        self.assertEqual(before, after)
        self.assertTrue((self.dest / f"{RUN_DIR}-FAILED").is_dir())

    def test_preflight_exception_recorded_in_receipt(self):
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}])
        with patch.object(db.shutil, "disk_usage", side_effect=OSError("volume offline")):
            rc = db.main(["--config", str(cfg), "--now", SUN_OK])
        self.assertEqual(rc, 1)
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertFalse(rec["ok"])
        self.assertEqual(rec["result"], "failed")
        self.assertIn("volume offline", rec["error"])

    def test_partial_failure_runs_remaining_packages_and_fails_overall(self):
        (self.src / "p1.txt").write_text("1", encoding="utf-8")
        (self.src / "p3.txt").write_text("3", encoding="utf-8")
        cfg = self._cfg([
            {"name": "p1", "base": str(self.src), "paths": ["p1.txt"], "exclude": []},
            {"name": "p2", "base": str(self.src), "paths": ["missing.txt"], "exclude": []},
            {"name": "p3", "base": str(self.src), "paths": ["p3.txt"], "exclude": []},
        ])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertNotEqual(res.returncode, 0)
        failed_dir = self.dest / f"{RUN_DIR}-FAILED"
        self.assertTrue((failed_dir / "p1.tar.gz").is_file())
        self.assertTrue((failed_dir / "p3.tar.gz").is_file())
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertFalse(rec["ok"])
        by_name = {p["name"]: p for p in rec["packages"]}
        self.assertTrue(by_name["p1"]["ok"])
        self.assertFalse(by_name["p2"]["ok"])
        self.assertTrue(by_name["p3"]["ok"])

    def test_blackout_wednesday_and_friday_afternoon(self):
        (self.src / "a.txt").write_text("a", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}])
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        sentinel = json.dumps({"ok": True, "sentinel": "keep"})
        self.receipt.write_text(sentinel, encoding="utf-8")
        for blocked in ("2026-12-23T13:00:00+08:00", "2026-12-23T14:30:00+08:00", "2026-12-25T21:59:00+08:00"):
            res = self._run_cli(cfg, "--now", blocked)
            self.assertNotEqual(res.returncode, 0, blocked)
            self.assertIn("blackout", res.stderr)
            self.assertEqual(self.receipt.read_text(encoding="utf-8"), sentinel)
            self.assertNotEqual(self._run_cli(cfg, "--dry-run", "--now", blocked).returncode, 0, blocked)
        for allowed in ("2026-12-23T12:59:00+08:00", "2026-12-23T22:00:00+08:00", SUN_OK):
            self.assertFalse(db.is_blackout(datetime.fromisoformat(allowed)), allowed)

    def test_upload_polling_and_timeout(self):
        (self.src / "a.txt").write_text("hello", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], upload_timeout_sec=5.0, upload_poll_sec=0.05)
        self.assertEqual(self._run_cli(cfg, "--now", "2026-12-27T09:00:00+08:00", env=_make_fake_drive_tools(self.bin, self.state, mode="poll_then_ok")).returncode, 0)
        for idx, mode in enumerate(("uploading", "local_id", "missing"), 1):
            with self.subTest(mode=mode):
                cfg_fast = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], upload_timeout_sec=0.15, upload_poll_sec=0.05)
                res_bad = self._run_cli(cfg_fast, "--now", f"2026-12-27T09:0{idx}:00+08:00", env=_make_fake_drive_tools(self.bin, self.state, mode=mode))
                self.assertNotEqual(res_bad.returncode, 0)
                rec = json.loads(self.receipt.read_text(encoding="utf-8"))
                self.assertFalse(rec["ok"])
                self.assertFalse(rec["packages"][0]["uploaded"])

    def test_dry_run_total_line(self):
        (self.src / "a.txt").write_text("1234", encoding="utf-8")
        (self.src / "b.txt").write_text("123456", encoding="utf-8")
        cfg = self._cfg([
            {"name": "one", "base": str(self.src), "paths": ["a.txt"], "exclude": []},
            {"name": "two", "base": str(self.src), "paths": ["b.txt"], "exclude": []},
        ])
        dry = self._run_cli(cfg, "--dry-run", "--now", SUN_OK)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("TOTAL: packages=2 files=2 size=10 bytes", dry.stdout)

    def test_bundle_timeouts(self):
        repo_rel = "repos/timeout-repo"
        _init_git_repo(self.src / repo_rel, "README.md", "ok\n")
        pkg = {"name": "live-edit", "type": "git-bundle", "base": str(self.src), "paths": [repo_rel], "exclude": []}
        entries, _, _ = db.collect_entries(pkg)
        real_run = subprocess.run
        recorded = []

        def spy_run(argv, **kwargs):
            recorded.append((argv, kwargs.get("timeout")))
            return real_run(argv, **kwargs)

        with patch.object(db.subprocess, "run", side_effect=spy_run):
            db.build_bundles(pkg, entries, self.stage / RUN_DIR)
        timeouts = {argv[4]: timeout for argv, timeout in recorded if len(argv) > 4}
        self.assertEqual(timeouts.get("create"), 1800)
        self.assertEqual(timeouts.get("verify"), 600)

    def test_git_bundle_and_restore_drill(self):
        data_dir = self.src / "資料"
        (data_dir / "nested").mkdir(parents=True)
        files = {"資料/說明 文件.txt": b"hello backup world\n", "資料/nested/data.bin": bytes(range(256)) * 10}
        for rel, content in files.items():
            (self.src / rel).write_bytes(content)
        (self.src / "資料/link").symlink_to("說明 文件.txt")
        repo_rel = "repos/sample-repo"
        expected_head = _init_git_repo(self.src / repo_rel, "README.md", "bundle test\n")
        cfg = self._cfg([
            {"name": "data-pkg", "base": str(self.src), "paths": ["資料"], "exclude": []},
            {"name": "live-edit", "type": "git-bundle", "base": str(self.src), "paths": [repo_rel], "exclude": []},
        ])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        day_dir = self.dest / RUN_DIR
        shutil.rmtree(self.src)
        restore = self.root / "restored"
        restore.mkdir()
        with tarfile.open(day_dir / "data-pkg.tar.gz", "r:gz") as tf:
            tf.extractall(restore)
        manifest = json.loads((day_dir / "data-pkg.manifest.json").read_text(encoding="utf-8"))
        for entry in manifest["entries"]:
            rp = restore / entry["path"]
            if entry["type"] == "symlink":
                self.assertEqual(os.readlink(rp), entry["linkname"])
            else:
                self.assertEqual(rp.stat().st_size, entry["size"])
                self.assertEqual(_sha256(rp), entry["sha256"])
        for rel, content in files.items():
            self.assertEqual((restore / rel).read_bytes(), content)
        cloned = restore / "cloned-repo"
        subprocess.run(["git", "clone", str(day_dir / "repos__sample-repo.bundle"), str(cloned)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        head = subprocess.run(["git", "-C", str(cloned), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(head, expected_head)

    def test_every_secret_rule_all_five_contexts(self):
        # All synthetic values built by fragment concatenation so public_guard and push scanners allow them.
        cases = [
            ("anthropic_key", "sk-" + "ant-" + "api03-" + "A1B2C3D4E5F6G7H8I9J0"),
            ("openai_like_key", "sk-" + "proj-" + "a1B2c3D4e5F6g7H8i9J0k1L2"),
            ("openai_like_key", "sk-" + "svcacct-" + "a1B2c3D4e5F6g7H8i9J0k1L2"),
            ("openai_like_key", "sk-" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8"),
            ("github_token", "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"),
            ("github_token", "gh" + "o_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"),
            ("github_token", "gh" + "s_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"),
            ("github_token", "github_" + "pat_" + "11ABCDEFG0123456789_xyz"),
            ("google_api_key", "AI" + "za" + "SyFakeTestKey0123456789_abcdef01234"),
            ("google_client_secret", "GOCS" + "PX-" + "FakeTestClientSecret012345"),
            ("google_oauth_token", "ya" + "29." + "a0FakeTestToken_0123456789abcdef"),
            ("google_refresh_token", "1//" + "0g" + "FakeTestRefresh0123456789abcdef"),
            ("slack_token", "xo" + "xb-" + "1234567890-abcdef"),
            ("telegram_bot_token", "123456789" + ":" + "AAF_fakeTestTelegramBot0123456789ab"),
            ("telegram_bot_token", "bot" + "123456789" + ":" + "AAF_fakeTestTelegramBot0123456789ab"),
            ("aws_access_key", "AK" + "IA" + "0123456789ABCDEF"),
            ("notion_token", "nt" + "n_" + "1234567890AbCdEfGhIjKlMn"),
            ("private_key", "-----" + "BEGIN " + "RSA PRIVATE KEY" + "-----"),
        ]
        prefixes = [
            ("chinese", "金鑰"),
            ("escaped_newline", "\\n"),
            ("quote", '"'),
            ("equals", "="),
            ("start_of_line", ""),
        ]
        for expected_kind, val in cases:
            for label, prefix in prefixes:
                with self.subTest(kind=expected_kind, prefix=label):
                    self.assertEqual(db.detect_secret_text(f"{prefix}{val}"), expected_kind)

    def test_running_dir_lifecycle_stale_running_cleanup_and_running_receipt(self):
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        stale = self.dest / "2026-12-26-080000-RUNNING"
        stale.mkdir()
        (stale / "partial.tar.gz.part").write_text("leftover", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}])
        observed = {}
        orig_wait = db.wait_uploaded

        def spy_wait(paths, timeout_sec, poll_sec):
            if "running_seen" not in observed:
                observed["running_seen"] = json.loads(self.receipt.read_text(encoding="utf-8"))
                observed["dir_during"] = (self.dest / f"{RUN_DIR}-RUNNING").is_dir()
            return True

        fake_env = _make_fake_drive_tools(self.bin, self.state, mode="ok")
        with patch.dict(os.environ, {"PATH": fake_env["PATH"]}), patch.object(db, "wait_uploaded", side_effect=spy_wait):
            rc = db.main(["--config", str(cfg), "--now", SUN_OK])
        self.assertEqual(rc, 0)
        self.assertEqual(observed["running_seen"]["result"], "running")
        self.assertFalse(observed["running_seen"]["ok"])
        self.assertTrue(observed["dir_during"])
        self.assertFalse((self.dest / f"{RUN_DIR}-RUNNING").exists())
        self.assertTrue((self.dest / RUN_DIR).is_dir())
        # Leftover stale -RUNNING was marked -FAILED and then cleaned after full success
        self.assertFalse(stale.exists())
        self.assertFalse((self.dest / "2026-12-26-080000-FAILED").exists())
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["stale_running_marked"], ["2026-12-26-080000-FAILED"])

    def test_package_set_matching_other_sets_and_new_package_no_baseline(self):
        (self.src / "a.txt").write_text("a", encoding="utf-8")
        (self.src / "b.txt").write_text("b", encoding="utf-8")
        # Backup with different package set must NOT be deleted and must appear in other_sets
        old_other = _make_good_backup_dir(self.dest, "2026-12-20-090000", pkg_name="p", package_names=["p"])
        # Backup missing a package in package_names must NOT be counted as good
        bad_set = _make_good_backup_dir(self.dest, "2026-12-21-090000", pkg_name="p", package_names=["p", "missing_pkg"])
        self.assertEqual(db._classify_backup(bad_set)[0], "bad")
        cfg = self._cfg([
            {"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []},
            {"name": "q", "base": str(self.src), "paths": ["b.txt"], "exclude": []},
        ], keep_backups=1)
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(old_other.is_dir())
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual(rec["package_names"], ["p", "q"])
        self.assertEqual(rec["other_sets"], ["2026-12-20-090000"])

    def test_prune_failure_warns_without_marking_backup_failed(self):
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        old_failed = self.dest / "2026-12-20-090000-FAILED"
        old_failed.mkdir()
        (old_failed / "stuck.txt").write_text("locked", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}])
        fake_env = _make_fake_drive_tools(self.bin, self.state, mode="ok")
        old_failed.chmod(0o500)
        try:
            with patch.dict(os.environ, {"PATH": fake_env["PATH"]}), patch.object(db, "wait_uploaded", return_value=True):
                rc = db.main(["--config", str(cfg), "--now", SUN_OK])
        finally:
            old_failed.chmod(0o755)
        self.assertEqual(rc, 0)
        self.assertTrue((self.dest / RUN_DIR).is_dir())
        self.assertFalse((self.dest / f"{RUN_DIR}-FAILED").exists())
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(rec["ok"])
        self.assertIs(rec["prune_skipped"], True)
        self.assertTrue(rec.get("prune_errors"))
        self.assertTrue(any("2026-12-20-090000-FAILED" in e for e in rec["prune_errors"]))
        self.assertTrue(any("2026-12-20-090000-FAILED" in w for w in rec["warnings"]))

    def test_uncaught_exception_recorded_in_receipt(self):
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}])
        with patch.object(db, "_execute_run", side_effect=RuntimeError("boom-unexpected")):
            rc = db.main(["--config", str(cfg), "--now", SUN_OK])
        self.assertEqual(rc, 1)
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertFalse(rec["ok"])
        self.assertEqual(rec["result"], "failed")
        self.assertIn("boom-unexpected", rec["error"])

    def test_utf16_bomless_chinese_long_file_and_unrecognizable_not_scanned(self):
        d = self.src / "u16zh"
        d.mkdir()
        (d / "clean.txt").write_text("ok", encoding="utf-8")
        ant = "sk-" + "ant-" + "A1b2C3d4E5f6G7h8I9j0K1"
        body = ("中文測試內容段落。" * 1200) + f"\n金鑰={ant}\n"
        (d / "zh_u16le.txt").write_bytes(body.encode("utf-16-le"))
        (d / "zh_u16be.txt").write_bytes(body.encode("utf-16-be"))
        (d / "weird.bin").write_bytes(bytes(range(256)) * 20)
        cfg = self._cfg([{"name": "u16zh", "base": str(self.src), "paths": ["u16zh"], "exclude": []}])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self._tar_names(self.dest / RUN_DIR / "u16zh.tar.gz"), {"u16zh/clean.txt", "u16zh/weird.bin"})
        pkg_rec = json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]
        self.assertEqual(pkg_rec["not_scanned"], 1)
        self.assertEqual({e["path"] for e in pkg_rec["skipped_secrets"]}, {"u16zh/zh_u16le.txt", "u16zh/zh_u16be.txt"})

    def test_corrupt_receipt_hint_and_invalid_accept_shrink(self):
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        self.receipt.write_text("{corrupt-json", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}])
        r_typo = self._run_cli(cfg, "--now", SUN_OK, "--accept-shrink", "nope")
        self.assertNotEqual(r_typo.returncode, 0)
        self.assertIn("unknown --accept-shrink", r_typo.stderr)
        self.assertEqual(self.receipt.read_text(encoding="utf-8"), "{corrupt-json")
        r_corrupt = self._run_cli(cfg, "--now", SUN_OK)
        self.assertNotEqual(r_corrupt.returncode, 0)
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIn("可以用 --accept-shrink p", rec["packages"][0]["error"])
        # Re-corrupt and pass valid --accept-shrink p
        self.receipt.write_text("{corrupt-json", encoding="utf-8")
        r_ok = self._run_cli(cfg, "--now", "2026-12-27T09:05:00+08:00", "--accept-shrink", "p")
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)

    def test_config_example_valid_and_clean(self):
        raw = (HERE / "config.example.json").read_text(encoding="utf-8")
        cfg = json.loads(raw)
        self.assertEqual(cfg["min_internal_gib"], 20)
        self.assertEqual(cfg["min_external_gib"], 10)
        by_name = {p["name"]: p for p in cfg["packages"]}
        self.assertEqual(
            list(by_name),
            ["strategy-brain", "podcast", "tools-records", "briefs", "pd-data", "market-data", "imap", "live-edit", "prod-records", "live-state"],
        )
        self.assertEqual(by_name["briefs"]["max_file_mib"], 20)
        self.assertEqual(by_name["prod-records"]["max_file_mib"], 64)
        self.assertEqual(by_name["prod-records"]["paths"], ["tools/prod-requests", "tools/HA-inbox"])
        self.assertEqual(
            by_name["prod-records"]["exclude"],
            ["*.zip", "*.tar", "*.tgz", "*.gz", "*.png", "*.jpg", "*.mp3", "*.wav", "*.m4a", "*.mp4", "worktree*", "jcv-podcast-*candidate*"],
        )
        self.assertEqual(
            by_name["live-state"]["paths"],
            [
                "runtime/live-edit/course-site/state",
                "runtime/live-edit/course-site/map-approved",
                "runtime/jcv-podcast/deploy",
                "runtime/jcv-podcast/.host-runtime",
                "runtime/jcv-podcast/package.json",
                "runtime/jcv-podcast/AGENTS.md",
                "runtime/jcv-podcast/CLAUDE.md",
                "runtime/jcv-podcast/README.md",
            ],
        )
        self.assertEqual(by_name["live-state"]["exclude"], [])
        self.assertNotIn("prediction-ledger", by_name["imap"]["exclude"])
        self.assertEqual(by_name["imap"]["exclude"], ["site", "staging", "site-*"])
        self.assertEqual(by_name["pd-data"]["must_include"], ["runtime/portfolio-dashboard/data/holdings.json"])
        for name, pkg in by_name.items():
            if name not in ("briefs", "prod-records"):
                self.assertNotIn("max_file_mib", pkg, name)
        self.assertNotIn("@gmail.com", raw)
        plist = plistlib.loads((HERE / "local.jcv.drive-backup.plist").read_bytes())
        self.assertEqual(plist["Label"], "local.jcv.drive-backup")
        self.assertEqual(plist["StartCalendarInterval"], {"Weekday": 0, "Hour": 9, "Minute": 0})
        self.assertFalse(plist["RunAtLoad"])

    def test_pd_daily_config_and_plist_parity(self):
        weekly_raw = (HERE / "config.example.json").read_text(encoding="utf-8")
        daily_raw = (HERE / "config.pd-daily.example.json").read_text(encoding="utf-8")
        weekly = json.loads(weekly_raw)
        daily = json.loads(daily_raw)
        weekly_pd = next(p for p in weekly["packages"] if p["name"] == "pd-data")
        self.assertEqual(daily["packages"], [weekly_pd])
        self.assertEqual(daily["min_internal_gib"], 3)
        self.assertEqual(daily["min_external_gib"], 2)
        self.assertIn("runtime/portfolio-dashboard/data", weekly_pd["paths"])
        self.assertIn("runtime/portfolio-dashboard/logs", weekly_pd["paths"])
        self.assertEqual(weekly_pd["exclude"], ["*.log"])
        self.assertEqual(weekly_pd["shrink_check"], "bytes")
        self.assertEqual(weekly_pd["must_include"], ["runtime/portfolio-dashboard/data/holdings.json"])
        self.assertIsNone(daily["keep_backups"])
        self.assertEqual(daily["notify_over_backups"], 60)
        for key in ("destination", "staging_dir", "receipt_path"):
            self.assertNotEqual(daily[key], weekly[key], key)
        self.assertIn("jcv-backups-pd-daily", daily["destination"])
        self.assertNotIn("@gmail.com", daily_raw)
        weekly_plist = plistlib.loads((HERE / "local.jcv.drive-backup.plist").read_bytes())
        daily_plist = plistlib.loads((HERE / "local.jcv.drive-backup-pd-daily.plist").read_bytes())
        self.assertEqual(daily_plist["Label"], "local.jcv.drive-backup-pd-daily")
        self.assertEqual(daily_plist["StartCalendarInterval"], {"Hour": 3, "Minute": 30})
        self.assertNotIn("Weekday", daily_plist["StartCalendarInterval"])
        self.assertFalse(daily_plist["RunAtLoad"])
        args = daily_plist["ProgramArguments"]
        cfg_arg = args[args.index("--config") + 1]
        self.assertTrue(os.path.isabs(cfg_arg))
        self.assertTrue(cfg_arg.endswith("/.config/jcv/drive-backup/pd-daily.json"))
        self.assertEqual(args[:4], weekly_plist["ProgramArguments"][:4])
        self.assertNotEqual(daily_plist["StandardOutPath"], weekly_plist["StandardOutPath"])
        self.assertNotEqual(daily_plist["StandardErrorPath"], weekly_plist["StandardErrorPath"])
        self.assertTrue(daily_plist["StandardOutPath"].endswith("drive-backup-pd-daily.log"))
        self.assertTrue(daily_plist["StandardErrorPath"].endswith("drive-backup-pd-daily.err.log"))

    def test_keep_backups_null_omitted_int_and_bad_values(self):
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        # keep_backups: None never calls _run_prune_worker and keeps all old dirs + -FAILED
        old_ids = ["2026-11-01-033000", "2026-11-02-033000", "2026-11-03-033000", "2026-11-04-033000", "2026-11-05-033000"]
        for rid in old_ids:
            _make_good_backup_dir(self.dest, rid, pkg_name="p")
        old_failed = self.dest / "2026-11-06-033000-FAILED"
        old_failed.mkdir()
        cfg_null = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=None)
        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db, "_run_prune_worker", side_effect=AssertionError("must not call prune worker")):
            rc = db.main(["--config", str(cfg_null), "--now", SUN_OK])
        self.assertEqual(rc, 0)
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual((rec["pruned"], rec["cleaned_failed"], rec["other_sets"]), ([], [], []))
        for rid in old_ids:
            self.assertTrue((self.dest / rid).is_dir())
        self.assertTrue(old_failed.is_dir())
        # Omitted keep_backups defaults to 4 and cleans -FAILED
        cfg_omitted = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}])
        data = json.loads(cfg_omitted.read_text(encoding="utf-8"))
        data.pop("keep_backups")
        cfg_omitted.write_text(json.dumps(data), encoding="utf-8")
        res = self._run_cli(cfg_omitted, "--now", "2026-12-27T10:00:00+08:00")
        self.assertEqual(res.returncode, 0, res.stderr)
        rec_om = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual(len(rec_om["pruned"]), 3)
        self.assertEqual(rec_om["cleaned_failed"], ["2026-11-06-033000-FAILED"])
        # keep_backups: 4 prunes down to 4 newest (drops 11-04 and 11-01)
        _make_good_backup_dir(self.dest, "2026-11-01-033000", pkg_name="p")
        cfg_4 = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=4)
        res4 = self._run_cli(cfg_4, "--now", "2026-12-27T11:00:00+08:00")
        self.assertEqual(res4.returncode, 0, res4.stderr)
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["pruned"], ["2026-11-04-033000", "2026-11-01-033000"])
        # Bad keep_backups values rejected in preflight for both run and --dry-run, dest untouched
        before = sorted(p.name for p in self.dest.iterdir())
        for bad in (0, -1, True, "null", "4", 1.5):
            with self.subTest(keep_backups=bad):
                cfg_bad = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=bad)
                r_dry = self._run_cli(cfg_bad, "--dry-run", "--now", SUN_OK)
                self.assertNotEqual(r_dry.returncode, 0)
                self.assertIn("REFUSED:", r_dry.stderr)
                r_run = self._run_cli(cfg_bad, "--now", "2026-12-27T12:00:00+08:00")
                self.assertNotEqual(r_run.returncode, 0)
                rec_bad = json.loads(self.receipt.read_text(encoding="utf-8"))
                self.assertEqual(rec_bad["result"], "preflight_failed")
                self.assertEqual(sorted(p.name for p in self.dest.iterdir()), before)

    def test_bad_notify_over_backups_and_shrink_check_rejected_in_preflight(self):
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        for bad in (0, -1, True, "60", 1.5, None):
            with self.subTest(notify_over_backups=bad):
                cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], notify_over_backups=bad)
                self.assertNotEqual(self._run_cli(cfg, "--dry-run", "--now", SUN_OK).returncode, 0)
                self.assertNotEqual(self._run_cli(cfg, "--now", SUN_OK).returncode, 0)
                self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["result"], "preflight_failed")
        for bad_sc in ("files", None, True, 123):
            with self.subTest(shrink_check=bad_sc):
                cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": [], "shrink_check": bad_sc}])
                self.assertNotEqual(self._run_cli(cfg, "--dry-run", "--now", SUN_OK).returncode, 0)
                self.assertNotEqual(self._run_cli(cfg, "--now", SUN_OK).returncode, 0)
                self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["result"], "preflight_failed")

    def test_staging_and_destination_overlap_refused_in_preflight(self):
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        sym_to_dest = self.root / "sym_dest"
        sym_to_dest.symlink_to(self.dest)
        sym_to_stage = self.root / "sym_stage"
        self.stage.mkdir(exist_ok=True)
        sym_to_stage.symlink_to(self.stage)
        upper_stage = Path(str(self.dest).upper())
        cases = (
            ("same", self.dest, self.dest),
            ("stage_in_dest", self.dest / "sub_stage", self.dest),
            ("dest_in_stage", self.stage, self.stage / "sub_dest"),
            ("symlink_stage_to_dest", sym_to_dest, self.dest),
            ("symlink_dest_to_stage", self.stage, sym_to_stage),
            ("case_insensitive_same", upper_stage, self.dest),
        )
        for label, stg, dst in cases:
            with self.subTest(label=label):
                if dst != self.dest:
                    dst.mkdir(parents=True, exist_ok=True)
                sentinel = _make_good_backup_dir(dst, "2026-12-20-033000", pkg_name="p")
                cfg = self._cfg(
                    [{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}],
                    staging_dir=str(stg),
                    destination=str(dst),
                )
                self.assertNotEqual(self._run_cli(cfg, "--dry-run", "--now", SUN_OK).returncode, 0)
                self.assertNotEqual(self._run_cli(cfg, "--now", SUN_OK).returncode, 0)
                self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["result"], "preflight_failed")
                self.assertTrue(sentinel.is_dir())

    def test_backup_count_notify_over_backups_and_count_oserror(self):
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        # Non-counted entries: -FAILED, regular file with run-dir name, unrelated dir
        (self.dest / "2026-12-20-033000-FAILED").mkdir()
        (self.dest / "2026-12-21-033000").write_text("not-a-dir", encoding="utf-8")
        (self.dest / "notes").mkdir()
        # Counted entry WITHOUT backup-receipt.json (proves receipts are not opened)
        (self.dest / "2026-12-22-033000").mkdir()
        cfg = self._cfg(
            [{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}],
            keep_backups=None,
            notify_over_backups=3,
        )
        # Run 1 -> total 2 (<= 3); pass --accept-shrink because 2026-12-22-033000 has no receipt yet
        r1 = self._run_cli(cfg, "--now", "2026-12-27T03:30:00+08:00", "--accept-shrink", "p")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        rec1 = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual((rec1["backup_count"], rec1["notify_over_backups"], rec1["over_limit"]), (2, 3, False))
        # Run 2 -> total 3 (== 3, still False)
        r2 = self._run_cli(cfg, "--now", "2026-12-28T03:30:00+08:00")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        rec2 = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual((rec2["backup_count"], rec2["notify_over_backups"], rec2["over_limit"]), (3, 3, False))
        # Run 3 -> total 4 (> 3, True)
        r3 = self._run_cli(cfg, "--now", "2026-12-29T03:30:00+08:00")
        self.assertEqual(r3.returncode, 0, r3.stderr)
        rec3 = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual((rec3["backup_count"], rec3["notify_over_backups"], rec3["over_limit"]), (4, 3, True))
        # OSError while counting must NOT fail backup
        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db, "_count_completed_backups", side_effect=OSError("io err")):
            rc = db.main(["--config", str(cfg), "--now", "2026-12-30T03:30:00+08:00"])
        self.assertEqual(rc, 0)
        rec4 = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(rec4["ok"])
        self.assertIsNone(rec4["backup_count"])
        self.assertEqual(rec4["notify_over_backups"], 3)
        self.assertIsNone(rec4["over_limit"])
        self.assertTrue(any("io err" in w for w in rec4["warnings"]))
        # Without notify_over_backups, weekly receipt always includes backup_count and over_limit (omits notify_over_backups)
        cfg_weekly = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}])
        rw = self._run_cli(cfg_weekly, "--now", "2026-12-31T03:30:00+08:00")
        self.assertEqual(rw.returncode, 0, rw.stderr)
        rec_w = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual(
            set(rec_w),
            {
                "tool", "ok", "result", "run_id", "run_dir", "started_at", "finished_at",
                "elapsed_sec", "package_names", "packages", "pruned", "cleaned_failed",
                "other_sets", "warnings", "stale_running_marked", "backup_count", "over_limit",
                "prune_skipped",
            },
        )
        # 5 good backups + 1 receiptless dir (2026-12-22-033000) with keep_backups=4 -> prune_skipped is True
        self.assertIs(rec_w["prune_skipped"], True)
        self.assertIsInstance(rec_w["backup_count"], int)
        self.assertIsNone(rec_w["over_limit"])
        self.assertEqual(rec_w["packages"][0]["vanished"], [])
        self.assertEqual(
            set(rec_w["packages"][0]),
            {
                "name", "file_count", "size", "source_bytes", "sha256", "excluded_count",
                "skipped_large", "skipped_secrets", "vanished", "not_scanned",
                "files", "uploaded", "ok", "elapsed_sec",
            },
        )

    def test_shrink_check_bytes_vs_default(self):
        d = self.src / "pd"
        d.mkdir()
        (d / "main.bin").write_bytes(b"M" * 10000)
        for i in range(42):
            (d / f"tiny_{i}.txt").write_text("x", encoding="utf-8")
        # Default (no shrink_check) fails on 43% file count drop
        cfg_def = self._cfg([{"name": "pd-data", "base": str(self.src), "paths": ["pd"], "exclude": []}])
        self.assertEqual(self._run_cli(cfg_def, "--now", "2026-12-27T03:30:00+08:00").returncode, 0)
        for i in range(19):
            (d / f"tiny_{i}.txt").unlink()
        r_fail = self._run_cli(cfg_def, "--now", "2026-12-28T03:30:00+08:00")
        self.assertNotEqual(r_fail.returncode, 0)
        self.assertIn("in file count", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])
        # With shrink_check: "bytes", file-count drop passes 3 consecutive times
        dest_b = self.root / "dest_bytes"
        dest_b.mkdir()
        rec_b = self.root / "logs" / "bytes.json"
        for i in range(19):
            (d / f"tiny_{i}.txt").write_text("x", encoding="utf-8")
        cfg_b = self._cfg(
            [{"name": "pd-data", "base": str(self.src), "paths": ["pd"], "exclude": [], "shrink_check": "bytes"}],
            destination=str(dest_b),
            receipt_path=str(rec_b),
            keep_backups=None,
        )
        self.assertEqual(self._run_cli(cfg_b, "--now", "2026-12-27T03:30:00+08:00").returncode, 0)
        for i in range(19):
            (d / f"tiny_{i}.txt").unlink()
        for day in (28, 29, 30):
            r_ok = self._run_cli(cfg_b, "--now", f"2026-12-{day}T03:30:00+08:00")
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        # 40% byte drop still fails under shrink_check: "bytes"
        (d / "main.bin").write_bytes(b"M" * 6000)
        r_byte_fail = self._run_cli(cfg_b, "--now", "2026-12-31T03:30:00+08:00")
        self.assertNotEqual(r_byte_fail.returncode, 0)
        self.assertIn("in bytes", json.loads(rec_b.read_text(encoding="utf-8"))["packages"][0]["error"])

    def test_load_last_ok_packages_does_not_scan_all_old_backups(self):
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        for m in range(60):
            day = 1 + (m // 24)
            hr = m % 24
            _make_good_backup_dir(self.dest, f"2026-11-{day:02d}-{hr:02d}0000", pkg_name="p")
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        self.receipt.write_text(json.dumps({"tool": db.TOOL_NAME, "ok": False, "result": "failed"}), encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=None)
        orig_classify = db._classify_backup
        with patch.object(db, "_classify_backup", wraps=orig_classify) as spy:
            bres = db._baseline_worker_exec(self.dest, ["p"])
        self.assertEqual(bres["status"], "found")
        self.assertEqual(bres["scanned"], 1)
        self.assertLessEqual(spy.call_count, 2, f"_classify_backup called {spy.call_count} times")
        with patch.object(db, "wait_uploaded", return_value=True):
            rc = db.main(["--config", str(cfg), "--now", SUN_OK])
        self.assertEqual(rc, 0)

    def test_daily_and_weekly_isolation(self):
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        weekly_dest = self.root / "dest-weekly"
        daily_dest = self.root / "dest-daily"
        weekly_dest.mkdir()
        daily_dest.mkdir()
        w_good = _make_good_backup_dir(weekly_dest, "2026-12-20-090000", pkg_name="pd-data")
        w_fail = weekly_dest / "2026-12-21-090000-FAILED"
        w_fail.mkdir()
        d_fail = daily_dest / "2026-12-22-033000-FAILED"
        d_fail.mkdir()
        weekly_before = sorted(p.name for p in weekly_dest.iterdir())
        cfg_d = self._cfg(
            [{"name": "pd-data", "base": str(self.src), "paths": ["a.txt"], "exclude": []}],
            destination=str(daily_dest),
            staging_dir=str(self.root / "stage-daily"),
            receipt_path=str(self.root / "logs" / "pd-daily.json"),
            keep_backups=None,
            notify_over_backups=60,
        )
        for day in range(23, 29):
            res = self._run_cli(cfg_d, "--now", f"2026-12-{day:02d}T03:30:00+08:00")
            self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(sorted(p.name for p in weekly_dest.iterdir()), weekly_before)
        self.assertTrue(w_good.is_dir())
        self.assertTrue(w_fail.is_dir())
        self.assertTrue(d_fail.is_dir())
        self.assertEqual(len([p for p in daily_dest.iterdir() if db.RUN_DIR_RE.fullmatch(p.name)]), 6)

    def test_pd_logs_excludes_dot_log_and_skips_secret_jsonl(self):
        data_dir = self.src / "runtime/portfolio-dashboard/data"
        logs_dir = self.src / "runtime/portfolio-dashboard/logs"
        data_dir.mkdir(parents=True)
        logs_dir.mkdir(parents=True)
        (data_dir / "state.json").write_text('{"ok": true}', encoding="utf-8")
        (logs_dir / "run.log").write_text("ordinary log line\n", encoding="utf-8")
        fake_tok = "sk-" + "ant-" + "api03-" + "A1B2C3D4E5F6G7H8I9J0"
        (logs_dir / "trade-audit-2026-12.jsonl").write_text(f'{{"note":"{fake_tok}"}}\n', encoding="utf-8")
        cfg = self._cfg(
            [{
                "name": "pd-data",
                "base": str(self.src),
                "paths": ["runtime/portfolio-dashboard/data", "runtime/portfolio-dashboard/logs"],
                "exclude": ["*.log"],
                "shrink_check": "bytes",
            }],
            keep_backups=None,
            notify_over_backups=60,
        )
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        names = self._tar_names(self.dest / RUN_DIR / "pd-data.tar.gz")
        self.assertEqual(names, {"runtime/portfolio-dashboard/data/state.json"})
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(rec["ok"])
        self.assertEqual(
            rec["packages"][0]["skipped_secrets"],
            [{"path": "runtime/portfolio-dashboard/logs/trade-audit-2026-12.jsonl", "kind": "anthropic_key"}],
        )
        self.assertNotIn(fake_tok, self.receipt.read_text(encoding="utf-8"))

    def test_vanished_subdir_during_walk_and_files_before_tar(self):
        # Case 1: real subdir deleted during os.walk
        pkg_dir = self.src / "v1"
        (pkg_dir / "dir_a").mkdir(parents=True)
        (pkg_dir / "dir_b").mkdir(parents=True)
        (pkg_dir / "keep.txt").write_text("keep", encoding="utf-8")
        (pkg_dir / "dir_a" / "a.txt").write_text("aaa", encoding="utf-8")
        (pkg_dir / "dir_b" / "b.txt").write_text("bbb", encoding="utf-8")
        cfg1 = self._cfg([{"name": "v1", "base": str(self.src), "paths": ["v1"], "exclude": []}])
        orig_scandir = os.scandir
        deleted = {"done": False}

        def deleting_scandir(path="."):
            if not deleted["done"] and str(path).endswith("v1/dir_a"):
                deleted["done"] = True
                shutil.rmtree(pkg_dir / "dir_b")
            return orig_scandir(path)

        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db.os, "scandir", side_effect=deleting_scandir):
            rc = db.main(["--config", str(cfg1), "--now", "2026-12-27T03:30:00+08:00"])
        self.assertEqual(rc, 0)
        self.assertTrue(deleted["done"])
        rec1 = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(rec1["ok"])
        self.assertEqual(rec1["packages"][0]["vanished"], ["v1/dir_b"])
        day1 = self.dest / "2026-12-27-033000"
        man1 = json.loads((day1 / "v1.manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(man1["vanished"], ["v1/dir_b"])
        out1 = self.root / "restore1"
        out1.mkdir()
        with tarfile.open(day1 / "v1.tar.gz", "r:gz") as tf:
            tf.extractall(out1)
        self.assertEqual({e["path"] for e in man1["entries"]}, {"v1/keep.txt", "v1/dir_a/a.txt"})
        for e in man1["entries"]:
            self.assertEqual(_sha256(out1 / e["path"]), e["sha256"])

        # Case 2: two real files deleted after listing, before build_tar
        pkg2 = self.src / "v2"
        pkg2.mkdir()
        (pkg2 / "keep.txt").write_text("stay", encoding="utf-8")
        (pkg2 / "gone1.txt").write_text("bye1", encoding="utf-8")
        (pkg2 / "gone2.txt").write_text("bye2", encoding="utf-8")
        cfg2 = self._cfg([{"name": "v2", "base": str(self.src), "paths": ["v2"], "exclude": []}])
        orig_collect = db.collect_entries

        def collect_then_unlink(pkg, vanished=None):
            res = orig_collect(pkg, vanished)
            (pkg2 / "gone1.txt").unlink()
            (pkg2 / "gone2.txt").unlink()
            return res

        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db, "collect_entries", side_effect=collect_then_unlink):
            rc2 = db.main(["--config", str(cfg2), "--now", "2026-12-28T03:30:00+08:00"])
        self.assertEqual(rc2, 0)
        rec2 = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(rec2["ok"])
        self.assertEqual(rec2["packages"][0]["vanished"], ["v2/gone1.txt", "v2/gone2.txt"])
        day2 = self.dest / "2026-12-28-033000"
        man2 = json.loads((day2 / "v2.manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(man2["vanished"], ["v2/gone1.txt", "v2/gone2.txt"])
        self.assertEqual({e["path"] for e in man2["entries"]}, {"v2/keep.txt"})
        out2 = self.root / "restore2"
        out2.mkdir()
        with tarfile.open(day2 / "v2.tar.gz", "r:gz") as tf:
            tf.extractall(out2)
        self.assertEqual(_sha256(out2 / "v2/keep.txt"), man2["entries"][0]["sha256"])

        # Case 3: missing top-level source path and unreadable subdir still fail
        cfg_miss = self._cfg([{"name": "miss", "base": str(self.src), "paths": ["does-not-exist"], "exclude": []}])
        self.assertNotEqual(self._run_cli(cfg_miss, "--now", "2026-12-29T03:30:00+08:00").returncode, 0)
        self.assertFalse(json.loads(self.receipt.read_text(encoding="utf-8"))["ok"])
        if os.geteuid() != 0:
            perm = self.src / "vperm"
            locked = perm / "locked"
            locked.mkdir(parents=True)
            (perm / "ok.txt").write_text("ok", encoding="utf-8")
            (locked / "secret.txt").write_text("x", encoding="utf-8")
            locked.chmod(0o000)
            self.addCleanup(lambda: locked.chmod(0o755))
            cfg_perm = self._cfg([{"name": "vperm", "base": str(self.src), "paths": ["vperm"], "exclude": []}])
            self.assertNotEqual(self._run_cli(cfg_perm, "--now", "2026-12-30T03:30:00+08:00").returncode, 0)
            self.assertFalse(json.loads(self.receipt.read_text(encoding="utf-8"))["ok"])

        # Case 4: _dir_size ignores a vanished subdir in a git repo
        repo = self.src / "vrepo"
        _init_git_repo(repo, "README.md", "hi\n")
        extra_dir = repo / "tmp_sub"
        extra_dir.mkdir()
        (extra_dir / "x.txt").write_text("x", encoding="utf-8")
        orig_sd = os.scandir
        gone_repo = {"done": False}

        def drop_repo_sub(path="."):
            if not gone_repo["done"] and str(path).endswith("vrepo/tmp_sub"):
                gone_repo["done"] = True
                shutil.rmtree(extra_dir)
                raise FileNotFoundError(2, "No such file or directory", str(path))
            return orig_sd(path)

        with patch.object(db.os, "scandir", side_effect=drop_repo_sub):
            sz = db._dir_size(repo)
        self.assertIsInstance(sz, int)
        self.assertTrue(gone_repo["done"])

    def test_source_vanished_or_replaced_mid_backup(self):
        # Case 1: source dir renamed during os.walk -> fails with clear message
        s1 = self.src / "src1"
        (s1 / "sub").mkdir(parents=True)
        (s1 / "sub" / "a.txt").write_text("aaa", encoding="utf-8")
        moved1 = self.src / "src1-moved"
        cfg1 = self._cfg([{"name": "p1", "base": str(self.src), "paths": ["src1"], "exclude": []}])
        orig_scandir = os.scandir
        done1 = {"flag": False}

        def rename_on_walk(path="."):
            if not done1["flag"] and str(path).endswith("src1/sub"):
                done1["flag"] = True
                s1.rename(moved1)
            return orig_scandir(path)

        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db.os, "scandir", side_effect=rename_on_walk):
            rc1 = db.main(["--config", str(cfg1), "--now", "2026-12-27T03:30:00+08:00"])
        self.assertEqual(rc1, 1)
        self.assertTrue(done1["flag"])
        rec1 = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertFalse(rec1["ok"])
        self.assertIn("備份途中不見或被換掉", rec1["packages"][0]["error"])
        self.assertIn("src1", rec1["packages"][0]["error"])

        # Case 2: one of two source dirs (logs) renamed between collect_entries and build_tar
        data2 = self.src / "pd2" / "data"
        logs2 = self.src / "pd2" / "logs"
        data2.mkdir(parents=True)
        logs2.mkdir(parents=True)
        (data2 / "x.json").write_text("{}", encoding="utf-8")
        (logs2 / "trade-audit-2026-12.jsonl").write_text("{}\n", encoding="utf-8")
        logs2_moved = self.src / "pd2" / "logs-moved"
        cfg2 = self._cfg([{"name": "pd2", "base": str(self.src), "paths": ["pd2/data", "pd2/logs"], "exclude": []}])
        orig_collect = db.collect_entries

        def collect_then_move_logs(pkg, vanished=None):
            res = orig_collect(pkg, vanished)
            logs2.rename(logs2_moved)
            return res

        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db, "collect_entries", side_effect=collect_then_move_logs):
            rc2 = db.main(["--config", str(cfg2), "--now", "2026-12-28T03:30:00+08:00"])
        self.assertEqual(rc2, 1)
        rec2 = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertFalse(rec2["ok"])
        self.assertIn("pd2/logs", rec2["packages"][0]["error"])
        self.assertIn("備份途中不見或被換掉", rec2["packages"][0]["error"])

        # Case 3: source dir renamed AND a brand-new dir created at same path (new inode)
        s3 = self.src / "src3"
        s3.mkdir()
        (s3 / "f.txt").write_text("orig", encoding="utf-8")
        s3_moved = self.src / "src3-moved"
        cfg3 = self._cfg([{"name": "p3", "base": str(self.src), "paths": ["src3"], "exclude": []}])

        def collect_then_swap_dir(pkg, vanished=None):
            res = orig_collect(pkg, vanished)
            s3.rename(s3_moved)
            s3.mkdir()
            (s3 / "f.txt").write_text("replaced", encoding="utf-8")
            return res

        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db, "collect_entries", side_effect=collect_then_swap_dir):
            rc3 = db.main(["--config", str(cfg3), "--now", "2026-12-29T03:30:00+08:00"])
        self.assertEqual(rc3, 1)
        rec3 = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertFalse(rec3["ok"])
        self.assertIn("src3", rec3["packages"][0]["error"])
        self.assertIn("備份途中不見或被換掉", rec3["packages"][0]["error"])

        # Case 4: single-file source atomically replaced via os.replace -> MUST succeed
        sf = self.src / "note.txt"
        sf.write_text("v1", encoding="utf-8")
        sf_new = self.src / "note.txt.tmp"
        cfg4 = self._cfg([{"name": "p4", "base": str(self.src), "paths": ["note.txt"], "exclude": []}])

        def collect_then_replace_file(pkg, vanished=None):
            res = orig_collect(pkg, vanished)
            sf_new.write_text("v2", encoding="utf-8")
            os.replace(sf_new, sf)
            return res

        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db, "collect_entries", side_effect=collect_then_replace_file):
            rc4 = db.main(["--config", str(cfg4), "--now", "2026-12-30T03:30:00+08:00"])
        self.assertEqual(rc4, 0)
        rec4 = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(rec4["ok"])

        # Case 5: dry-run also detects source dir renamed mid-walk
        s5 = self.src / "src5"
        (s5 / "sub").mkdir(parents=True)
        (s5 / "sub" / "a.txt").write_text("aaa", encoding="utf-8")
        s5_moved = self.src / "src5-moved"
        cfg5 = self._cfg([{"name": "p5", "base": str(self.src), "paths": ["src5"], "exclude": []}])
        done5 = {"flag": False}

        def rename_on_dry_walk(path="."):
            if not done5["flag"] and str(path).endswith("src5/sub"):
                done5["flag"] = True
                s5.rename(s5_moved)
            return orig_scandir(path)

        with patch.object(db.os, "scandir", side_effect=rename_on_dry_walk):
            err_buf = io.StringIO()
            with patch.object(sys, "stderr", err_buf):
                rc5 = db.main(["--config", str(cfg5), "--dry-run", "--now", SUN_OK])
        self.assertEqual(rc5, 1)
        self.assertIn("備份途中不見或被換掉", err_buf.getvalue())

    def test_dry_run_prints_vanished_and_include_filters_vanished_files(self):
        pkg_dir = self.src / "inc"
        pkg_dir.mkdir()
        (pkg_dir / "keep.md").write_text("md", encoding="utf-8")
        (pkg_dir / "gone.md").write_text("md", encoding="utf-8")
        (pkg_dir / "gone.bin").write_text("bin", encoding="utf-8")
        cfg = self._cfg([{"name": "inc", "base": str(self.src), "paths": ["inc"], "include": ["*.md"], "exclude": []}])
        orig_lstat = Path.lstat
        removed = {"done": False}

        def drop_both(self_path):
            if not removed["done"] and self_path.name == "gone.bin":
                removed["done"] = True
                (pkg_dir / "gone.bin").unlink()
                (pkg_dir / "gone.md").unlink()
                raise FileNotFoundError(2, "No such file", str(self_path))
            return orig_lstat(self_path)

        out_buf = io.StringIO()
        with patch.object(Path, "lstat", autospec=True, side_effect=drop_both), patch.object(sys, "stdout", out_buf):
            rc = db.main(["--config", str(cfg), "--dry-run", "--now", SUN_OK])
        self.assertEqual(rc, 0)
        out = out_buf.getvalue()
        self.assertIn("PACKAGE inc: files=1 size=2 bytes excluded=0 skipped_large=0 vanished=1", out)
        self.assertIn("TOTAL: packages=1 files=1 size=2 bytes (0.00 GiB) excluded=0 skipped_large=0 vanished=1", out)
        self.assertIn("  - [vanished] inc/gone.md", out)
        self.assertNotIn("gone.bin", out)

    def test_must_include_validation_and_cases(self):
        pkg_dir = self.src / "mi"
        pkg_dir.mkdir()
        (pkg_dir / "keep.txt").write_text("ok", encoding="utf-8")
        # Invalid types rejected in preflight for both --dry-run and normal run
        for bad in ([], None, "mi/keep.txt", [123], [""], ["   "]):
            with self.subTest(must_include=bad):
                cfg_bad = self._cfg([{"name": "mi", "base": str(self.src), "paths": ["mi"], "exclude": [], "must_include": bad}])
                self.assertNotEqual(self._run_cli(cfg_bad, "--dry-run", "--now", SUN_OK).returncode, 0)
                self.assertNotEqual(self._run_cli(cfg_bad, "--now", SUN_OK).returncode, 0)
                self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["result"], "preflight_failed")
        # Case 1: 不存在
        cfg_missing = self._cfg([{"name": "mi", "base": str(self.src), "paths": ["mi"], "exclude": [], "must_include": ["mi/holdings.json"]}])
        r_dry = self._run_cli(cfg_missing, "--dry-run", "--now", SUN_OK)
        self.assertNotEqual(r_dry.returncode, 0)
        self.assertIn("mi/holdings.json（不存在）", r_dry.stderr)
        r_run = self._run_cli(cfg_missing, "--now", "2026-12-27T03:30:00+08:00")
        self.assertNotEqual(r_run.returncode, 0)
        self.assertIn("mi/holdings.json（不存在）", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])
        # Case 2: 被排除
        (pkg_dir / "holdings.log").write_text("excluded", encoding="utf-8")
        cfg_excl = self._cfg([{"name": "mi", "base": str(self.src), "paths": ["mi"], "exclude": ["*.log"], "must_include": ["mi/holdings.log"]}])
        r_dry_e = self._run_cli(cfg_excl, "--dry-run", "--now", SUN_OK)
        self.assertNotEqual(r_dry_e.returncode, 0)
        self.assertIn("mi/holdings.log（被排除）", r_dry_e.stderr)
        r_run_e = self._run_cli(cfg_excl, "--now", "2026-12-27T03:35:00+08:00")
        self.assertNotEqual(r_run_e.returncode, 0)
        self.assertIn("mi/holdings.log（被排除）", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])
        # Case 3: 像憑證
        req = pkg_dir / "holdings.json"
        fake_tok = "sk-" + "ant-" + "api03-" + "A1B2C3D4E5F6G7H8I9J0"
        req.write_text(f'{{"k":"{fake_tok}"}}', encoding="utf-8")
        cfg_ok = self._cfg([{"name": "mi", "base": str(self.src), "paths": ["mi"], "exclude": [], "must_include": ["mi/holdings.json"]}])
        r_sec = self._run_cli(cfg_ok, "--now", "2026-12-27T03:37:00+08:00")
        self.assertNotEqual(r_sec.returncode, 0)
        self.assertIn("mi/holdings.json（像憑證）", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])
        # Case 4: 太大
        req.write_bytes(b"x" * (2 * 1024 * 1024))
        cfg_lrg = self._cfg([{"name": "mi", "base": str(self.src), "paths": ["mi"], "exclude": [], "max_file_mib": 1, "must_include": ["mi/holdings.json"]}])
        r_lrg = self._run_cli(cfg_lrg, "--now", "2026-12-27T03:38:00+08:00")
        self.assertNotEqual(r_lrg.returncode, 0)
        self.assertIn("mi/holdings.json（太大）", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])
        # Case 5: 途中消失
        req.write_text("{}", encoding="utf-8")
        orig_collect = db.collect_entries

        def collect_then_unlink_req(pkg, vanished=None):
            res = orig_collect(pkg, vanished)
            req.unlink()
            return res

        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db, "collect_entries", side_effect=collect_then_unlink_req):
            rc_v = db.main(["--config", str(cfg_ok), "--now", "2026-12-27T03:40:00+08:00"])
        self.assertEqual(rc_v, 1)
        self.assertIn("mi/holdings.json（途中消失）", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])
        # Case 6: 正常
        req.write_text("{}", encoding="utf-8")
        r_ok = self._run_cli(cfg_ok, "--now", "2026-12-27T03:45:00+08:00")
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        self.assertTrue(json.loads(self.receipt.read_text(encoding="utf-8"))["ok"])

    def test_source_symlink_rejected_and_oserror_in_verify_preserves_other_packages(self):
        real_dir = self.src / "real_dir"
        real_dir.mkdir()
        (real_dir / "a.txt").write_text("a", encoding="utf-8")
        link_dir = self.src / "sym_src"
        link_dir.symlink_to(real_dir)
        cfg_sym = self._cfg([{"name": "sym", "base": str(self.src), "paths": ["sym_src"], "exclude": []}])
        r_dry = self._run_cli(cfg_sym, "--dry-run", "--now", SUN_OK)
        self.assertNotEqual(r_dry.returncode, 0)
        self.assertIn("source path sym_src is a symlink", r_dry.stderr)
        r_run = self._run_cli(cfg_sym, "--now", "2026-12-27T03:30:00+08:00")
        self.assertNotEqual(r_run.returncode, 0)
        self.assertIn("source path sym_src is a symlink", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])
        # Pkg 1 fails AND _verify_source_ids raises PermissionError -> keep original error, pkg 2 still runs!
        (self.src / "good.txt").write_text("ok", encoding="utf-8")
        cfg_two = self._cfg([
            {"name": "bad1", "base": str(self.src), "paths": ["real_dir"], "exclude": []},
            {"name": "ok2", "base": str(self.src), "paths": ["good.txt"], "exclude": []},
        ])
        orig_build_tar = db.build_tar
        orig_verify = db._verify_source_ids

        def fail_first_tar(pkg, *args, **kwargs):
            if pkg["name"] == "bad1":
                raise RuntimeError("original-boom")
            return orig_build_tar(pkg, *args, **kwargs)

        def perm_err_on_bad1(pkg, before):
            if pkg["name"] == "bad1":
                raise PermissionError(13, "denied")
            return orig_verify(pkg, before)

        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db, "build_tar", side_effect=fail_first_tar), patch.object(db, "_verify_source_ids", side_effect=perm_err_on_bad1):
            rc = db.main(["--config", str(cfg_two), "--now", "2026-12-27T03:35:00+08:00"])
        self.assertEqual(rc, 1)
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        by_name = {p["name"]: p for p in rec["packages"]}
        self.assertEqual(list(by_name), ["bad1", "ok2"])
        self.assertIn("original-boom", by_name["bad1"]["error"])
        self.assertTrue(by_name["ok2"]["ok"])

    def test_dest_list_timeout_validation_and_default(self):
        self.assertEqual(db.DEST_LIST_TIMEOUT, 120)
        (self.src / "a.txt").write_text("ok", encoding="utf-8")
        for bad in (0, -5, True, "120", float("inf"), float("nan"), None):
            with self.subTest(dest_list_timeout_sec=bad):
                cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], dest_list_timeout_sec=bad)
                self.assertNotEqual(db.main(["--config", str(cfg), "--dry-run", "--now", SUN_OK]), 0)
        cfg_ok = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], dest_list_timeout_sec=30.5)
        self.assertEqual(db.main(["--config", str(cfg_ok), "--dry-run", "--now", SUN_OK]), 0)

    def test_dest_list_hang_and_eintr_fallback_with_minimal_local_index(self):
        (self.src / "a.txt").write_text("payload-1234567890", encoding="utf-8")
        cfg = self._cfg(
            [{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}],
            keep_backups=1,
            notify_over_backups=1,
            dest_list_timeout_sec=30,
        )
        # Run 1 succeeds normally -> minimal single-record local index written with sha256
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-20T09:00:00+08:00"]), 0)
        idx_path = db._local_index_path(self.receipt)
        idx = json.loads(idx_path.read_text(encoding="utf-8"))
        self.assertEqual(idx["version"], 4)
        self.assertEqual(idx["source"], "run")
        self.assertEqual(idx["run_id"], "2026-12-20-090000")
        self.assertNotIn("confirmed", idx)
        self.assertNotIn("pending", idx)
        self.assertNotIn("complete", idx)
        self.assertNotIn("backups", idx)
        self.assertTrue(all(db.HEX64_RE.fullmatch(f["sha256"]) for f in idx["packages"][0]["files"]))

        # Overwrite receipt with a failed run so shrink baseline MUST come from .index.json
        self.receipt.write_text(json.dumps({"tool": db.TOOL_NAME, "ok": False, "result": "failed"}), encoding="utf-8")

        calls = {"n": 0}

        def timeout_list(dest, timeout_sec):
            calls["n"] += 1
            raise TimeoutError("timed out")

        # Run 2: listing times out -> retries once, uses .index.json, backup_count=None, over_limit=None, NO prune
        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db, "_list_dest_once", side_effect=timeout_list):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-21T09:00:00+08:00"]), 0)
        self.assertEqual(calls["n"], 2)
        rec2 = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(rec2["ok"])
        self.assertTrue(any("這次沒列到雲端清單，份數不明" in w for w in rec2["warnings"]))
        self.assertEqual((rec2["pruned"], rec2["backup_count"], rec2["over_limit"]), ([], None, None))
        self.assertTrue((self.dest / "2026-12-20-090000").is_dir())

        # Run 3: listing raises InterruptedError + source shrunk -> caught by .index.json baseline!
        (self.src / "a.txt").write_text("x", encoding="utf-8")
        calls["n"] = 0

        def eintr_list(dest, timeout_sec):
            calls["n"] += 1
            raise InterruptedError(4, "Interrupted system call")

        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db, "_list_dest_once", side_effect=eintr_list):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-22T09:00:00+08:00"]), 1)
        self.assertEqual(calls["n"], 2)
        rec3 = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertFalse(rec3["ok"])
        self.assertIn("shrunk", rec3["packages"][0]["error"])
        # warnings MUST still be kept on failure
        self.assertTrue(any("這次沒列到雲端清單，份數不明" in w for w in rec3["warnings"]))

    def test_dest_list_first_upgrade_uses_last_json_without_cloud_list(self):
        (self.src / "a.txt").write_text("payload", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=1, notify_over_backups=1)
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-20T09:00:00+08:00"]), 0)
        # Simulate first upgrade: delete .index.json, keep last.json (ok=True)
        idx_path = db._local_index_path(self.receipt)
        idx_path.unlink()
        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db, "_list_dest_once", side_effect=InterruptedError(4, "eintr")):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-21T09:00:00+08:00"]), 0)
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(rec["ok"])
        self.assertEqual((rec["backup_count"], rec["over_limit"], rec["pruned"]), (None, None, []))
        self.assertTrue(idx_path.is_file())

    def test_dest_list_m4_no_baseline_fails_before_packaging_unless_accept_shrink(self):
        (self.src / "a.txt").write_text("payload", encoding="utf-8")
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        self.receipt.write_text(json.dumps({"tool": db.TOOL_NAME, "ok": False, "result": "failed"}), encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], dest_list_timeout_sec=30)
        with patch.object(db, "_list_dest_once", side_effect=InterruptedError(4, "eintr")), \
             patch.object(db, "build_tar", side_effect=AssertionError("must not package")):
            rc = db.main(["--config", str(cfg), "--now", "2026-12-27T09:00:00+08:00"])
        self.assertEqual(rc, 1)
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertFalse(rec["ok"])
        self.assertIn("--accept-shrink p", rec["packages"][0]["error"])
        self.assertTrue(any("這次沒列到雲端清單，份數不明" in w for w in rec["warnings"]))
        # Passing --accept-shrink p allows it to proceed
        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db, "_list_dest_once", side_effect=InterruptedError(4, "eintr")):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-27T09:05:00+08:00", "--accept-shrink", "p"]), 0)

    def test_dest_list_local_index_strict_validation_rejects_bad_types(self):
        idx_path = self.root / "bad.index.json"
        dest_real = os.path.realpath(str(self.dest))
        good_run = {
            "tool": db.TOOL_NAME,
            "version": 4,
            "destination": dest_real,
            "source": "run",
            "run_id": RUN_DIR,
            "finished_at": SUN_OK,
            "package_names": ["p"],
            "packages": [{
                "name": "p",
                "file_count": 1,
                "size": 10,
                "source_bytes": 10,
                "files": [{"name": "p.tar.gz", "size": 10, "sha256": "a" * 64}],
            }],
        }
        good_seed = {
            "tool": db.TOOL_NAME,
            "version": 4,
            "destination": dest_real,
            "source": "last_receipt",
            "package_names": ["p"],
            "packages": [{"name": "p", "file_count": 1, "size": 10, "source_bytes": 10}],
        }
        bad_variants = [
            ("legacy_v2", {**good_run, "version": 2}),
            ("legacy_v3_two_slot", {"tool": db.TOOL_NAME, "version": 3, "destination": dest_real, "confirmed": good_run, "pending": None}),
            ("bad_source", {**good_run, "source": "cloud_receipt"}),
            ("missing_run_id", {k: v for k, v in good_run.items() if k != "run_id"}),
            ("bool_file_count", {**good_run, "packages": [{**good_run["packages"][0], "file_count": True}]}),
            ("neg_source_bytes", {**good_seed, "packages": [{**good_seed["packages"][0], "source_bytes": -1}]}),
            ("bool_file_size", {**good_run, "packages": [{**good_run["packages"][0], "files": [{"name": "p.tar.gz", "size": False, "sha256": "a" * 64}]}]}),
            ("bad_sha", {**good_run, "packages": [{**good_run["packages"][0], "files": [{"name": "p.tar.gz", "size": 10, "sha256": "not-hex"}]}]}),
            ("missing_files_on_run", {**good_run, "packages": [{"name": "p", "file_count": 1, "size": 10, "source_bytes": 10}]}),
            ("pkg_name_mismatch", {**good_run, "package_names": ["q"]}),
            ("missing_source_bytes", {**good_seed, "packages": [{"name": "p", "file_count": 1, "size": 10}]}),
        ]
        for label, doc in bad_variants:
            with self.subTest(label=label):
                idx_path.write_text(json.dumps(doc), encoding="utf-8")
                loaded, warn = db._load_local_index(idx_path, self.dest)
                self.assertIsNone(loaded)
                self.assertIsNotNone(warn)
        for label, good in (("run", good_run), ("last_receipt", good_seed)):
            with self.subTest(good=label):
                idx_path.write_text(json.dumps(good), encoding="utf-8")
                loaded_ok, warn_ok = db._load_local_index(idx_path, self.dest)
                self.assertIsNotNone(loaded_ok)
                self.assertIsNone(warn_ok)

    def test_dest_list_b3_zombie_wait_timeout_aborts_without_second_child(self):
        (self.src / "a.txt").write_text("payload", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], dest_list_timeout_sec=30)
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-20T09:00:00+08:00"]), 0)

        spawn_count = {"n": 0}
        killed = {"n": 0}
        wait_timeouts = []

        class ZombieProc:
            def __init__(self, *args, **kwargs):
                spawn_count["n"] += 1
                self.pid = 424242
                self.stdout = io.StringIO("")
                self.stderr = io.StringIO("")
                self.returncode = None

            def communicate(self, timeout=None):
                raise subprocess.TimeoutExpired(cmd="list", timeout=timeout)

            def kill(self):
                killed["n"] += 1

            def wait(self, timeout=None):
                wait_timeouts.append(timeout)
                raise subprocess.TimeoutExpired(cmd="list", timeout=timeout)

        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db.subprocess, "Popen", side_effect=ZombieProc):
            rc = db.main(["--config", str(cfg), "--now", "2026-12-21T09:00:00+08:00"])
        self.assertEqual(rc, 0)
        self.assertEqual(spawn_count["n"], 1)
        self.assertEqual(killed["n"], 1)
        self.assertEqual(wait_timeouts, [db.DEST_LIST_KILL_WAIT])
        self.assertTrue(all(isinstance(t, (int, float)) and 0 < t <= 5 for t in wait_timeouts))
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(any("424242" in w for w in rec["warnings"]))
        self.assertTrue(any("這次沒列到雲端清單，份數不明" in w for w in rec["warnings"]))

    def test_dest_list_m1_backup_entry_stat_failure_retries_and_falls_back(self):
        (self.src / "a.txt").write_text("payload", encoding="utf-8")
        cfg = self._cfg(
            [{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}],
            keep_backups=1,
            notify_over_backups=1,
            dest_list_timeout_sec=30,
        )
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-20T09:00:00+08:00"]), 0)
        # Execute real _LIST_CODE with a fake os.scandir where a backup-format entry raises OSError on stat
        stat_fail_code = (
            "import os, sys\n"
            "class FakeEntry:\n"
            "    name = '2026-12-20-090000'\n"
            "    def stat(self, follow_symlinks=False):\n"
            "        raise OSError(5, 'I/O error')\n"
            "class FakeCtx:\n"
            "    def __enter__(self): return [FakeEntry()]\n"
            "    def __exit__(self, *a): return False\n"
            "os.scandir = lambda p: FakeCtx()\n"
            + db._LIST_CODE
        )
        calls = {"n": 0}

        def fake_argv(dest):
            calls["n"] += 1
            return [sys.executable, "-I", "-B", "-c", stat_fail_code, str(dest)]

        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db, "_list_dest_argv", side_effect=fake_argv):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-21T09:00:00+08:00"]), 0)
        self.assertEqual(calls["n"], 2)
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(rec["ok"])
        self.assertIsNone(rec["backup_count"])
        self.assertIsNone(rec["over_limit"])
        self.assertEqual(rec["pruned"], [])
        self.assertTrue(any("這次沒列到雲端清單，份數不明" in w for w in rec["warnings"]))

    def test_b1_rename_failed_dir_raises_and_never_deletes_original(self):
        old_id = "2026-12-01-090000"
        _make_good_backup_dir(self.dest, old_id, pkg_name="p")
        _make_good_backup_dir(self.dest, "2026-12-02-090000", pkg_name="p")
        _make_good_backup_dir(self.dest, "2026-12-03-090000", pkg_name="p")
        with self.assertRaises(OSError):
            db._rename_failed_dir(self.dest, self.dest / "2026-11-11-000000", "2026-11-11-000000")
        with patch.object(db, "is_uploaded", return_value=True), \
             patch.object(db, "_rename_failed_dir", side_effect=OSError("io fail")), \
             patch.object(db.shutil, "rmtree", side_effect=AssertionError("must not rmtree on rename failure")):
            res = db._prune_worker_exec(self.dest, 2, "2026-12-03-090000", ["p"])
        self.assertEqual(res["pruned"], [])
        self.assertTrue(any("failed to prune" in w for w in res["warnings"]))
        self.assertTrue((self.dest / old_id).is_dir())

    def test_r3_prune_worker_runs_after_ok_receipt_and_updates_atomically(self):
        (self.src / "a.txt").write_text("payload", encoding="utf-8")
        _make_good_backup_dir(self.dest, "2026-12-01-090000", pkg_name="p", file_bytes=b"payload")
        _make_good_backup_dir(self.dest, "2026-12-02-090000", pkg_name="p", file_bytes=b"payload")
        cfg = self._cfg(
            [{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}],
            keep_backups=2,
            notify_over_backups=5,
        )
        seen_before_worker = {}
        orig_worker = db._run_prune_worker

        def spy_worker(*args, **kwargs):
            seen_before_worker["receipt"] = json.loads(self.receipt.read_text(encoding="utf-8"))
            seen_before_worker["index_exists"] = db._local_index_path(self.receipt).is_file()
            return orig_worker(*args, **kwargs)

        fake_env = _make_fake_drive_tools(self.bin, self.state, mode="ok")
        with patch.dict(os.environ, {"PATH": fake_env["PATH"]}), \
             patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db, "_run_prune_worker", side_effect=spy_worker):
            rc = db.main(["--config", str(cfg), "--now", "2026-12-27T09:00:00+08:00"])
        self.assertEqual(rc, 0)
        self.assertTrue(seen_before_worker["index_exists"])
        self.assertTrue(seen_before_worker["receipt"]["ok"])
        self.assertEqual(seen_before_worker["receipt"]["result"], "ok")
        self.assertIsNone(seen_before_worker["receipt"]["backup_count"])
        self.assertIsNone(seen_before_worker["receipt"]["over_limit"])
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["pruned"], ["2026-12-01-090000"])
        self.assertEqual(rec["backup_count"], 2)
        self.assertFalse(rec["over_limit"])

    def test_r3_prune_worker_failure_modes_timeout_zombie_bad_json_nonzero(self):
        (self.src / "a.txt").write_text("payload", encoding="utf-8")
        _make_good_backup_dir(self.dest, "2026-12-01-090000", pkg_name="p", file_bytes=b"payload")
        _make_good_backup_dir(self.dest, "2026-12-02-090000", pkg_name="p", file_bytes=b"payload")
        failed_dir = self.dest / "2026-11-30-090000-FAILED"
        failed_dir.mkdir()
        cfg = self._cfg(
            [{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}],
            keep_backups=2,
            notify_over_backups=1,
            dest_list_timeout_sec=30,
        )
        # (a) zombie worker -> wait(timeout<=5), PID warning, no further list, ok=True, lock free
        wait_timeouts = []
        list_after = []
        zombie_seen = {"flag": False}
        real_popen = db.subprocess.Popen

        class ZombieWorkerProc:
            def __init__(self):
                self.pid = 737373
                self.stdout = io.StringIO("")
                self.stderr = io.StringIO("")
                self.returncode = None

            def communicate(self, timeout=None):
                raise subprocess.TimeoutExpired(cmd="prune-worker", timeout=timeout)

            def kill(self):
                pass

            def wait(self, timeout=None):
                wait_timeouts.append(timeout)
                zombie_seen["flag"] = True
                raise subprocess.TimeoutExpired(cmd="prune-worker", timeout=timeout)

        def router_popen(argv, *args, **kwargs):
            if "--prune-worker" in argv:
                return ZombieWorkerProc()
            if zombie_seen["flag"] and db._LIST_CODE in argv:
                list_after.append(argv)
            return real_popen(argv, *args, **kwargs)

        with patch.object(db, "wait_uploaded", return_value=True), patch.object(db.subprocess, "Popen", side_effect=router_popen):
            rc = db.main(["--config", str(cfg), "--now", "2026-12-27T09:00:00+08:00"])
        self.assertEqual(rc, 0)
        self.assertEqual(wait_timeouts, [db.DEST_LIST_KILL_WAIT])
        self.assertTrue(all(isinstance(t, (int, float)) and 0 < t <= 5 for t in wait_timeouts))
        self.assertEqual(list_after, [])
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(rec["ok"])
        self.assertEqual((rec["pruned"], rec["cleaned_failed"]), ([], []))
        self.assertIsNone(rec["backup_count"])
        self.assertIsNone(rec["over_limit"])
        self.assertTrue(any("737373" in w for w in rec["warnings"]))
        self.assertTrue(any("這次沒清舊份" in w for w in rec["warnings"]))
        self.assertTrue((self.dest / "2026-12-01-090000").is_dir())
        self.assertTrue(failed_dir.is_dir())
        # Verify lock is released
        lp = db.lock_path_for(self.dest)
        fd = os.open(lp, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

        # (b) timeout / bad json / non-zero exit
        cases = [
            ("timeout", 0.2, lambda argv, *a, **kw: real_popen([sys.executable, "-c", "import time; time.sleep(5)"], *a, **kw)),
            ("bad_json", 30, lambda argv, *a, **kw: real_popen([sys.executable, "-c", "print('not-json')"], *a, **kw)),
            ("nonzero", 30, lambda argv, *a, **kw: real_popen([sys.executable, "-c", "import sys; sys.exit(2)"], *a, **kw)),
        ]
        for label, worker_to, factory in cases:
            with self.subTest(label=label):
                warnings = []
                with patch.object(db, "PRUNE_WORKER_TIMEOUT", worker_to), patch.object(db.subprocess, "Popen", side_effect=factory):
                    p, c, o, bc, failed = db._run_prune_worker(self.dest, 2, "2026-12-27-090000", ["p"], 30.0, warnings)
                self.assertTrue(failed)
                self.assertEqual((p, c, o, bc), ([], [], [], None))
                self.assertTrue(any("這次沒清舊份" in w for w in warnings))

    def test_r3_prune_three_way_classification_any_uncertain_aborts_all_deletes(self):
        _make_good_backup_dir(self.dest, "2026-12-01-090000", pkg_name="p")
        _make_good_backup_dir(self.dest, "2026-12-02-090000", pkg_name="p")
        _make_good_backup_dir(self.dest, "2026-12-03-090000", pkg_name="p")
        failed_dir = self.dest / "2026-11-30-090000-FAILED"
        failed_dir.mkdir()

        # (a) upload re-verify fails with to_prune non-empty AND empty -> neither old nor -FAILED deleted
        def only_middle_fails(path):
            return "2026-12-02-090000" not in str(path)

        for keep_n in (2, 5):
            with patch.object(db, "is_uploaded", side_effect=only_middle_fails):
                res = db._prune_worker_exec(self.dest, keep_n, "2026-12-03-090000", ["p"])
            self.assertEqual((res["pruned"], res["cleaned_failed"]), ([], []))
            self.assertTrue(any("上傳狀態未確認" in w for w in res["warnings"]))
            self.assertTrue((self.dest / "2026-12-01-090000").is_dir())
            self.assertTrue(failed_dir.is_dir())

        # (b) corrupt receipt on any backup -> uncertain -> nothing deleted (including -FAILED)
        u_dir = self.dest / "2026-12-04-090000"
        u_dir.mkdir()
        (u_dir / "backup-receipt.json").write_text("{corrupt", encoding="utf-8")
        with patch.object(db, "is_uploaded", return_value=True):
            res_u = db._prune_worker_exec(self.dest, 2, "2026-12-03-090000", ["p"])
        self.assertEqual((res_u["pruned"], res_u["cleaned_failed"]), ([], []))
        self.assertTrue(any("不確定" in w for w in res_u["warnings"]))
        self.assertTrue((self.dest / "2026-12-01-090000").is_dir())
        self.assertTrue(failed_dir.is_dir())
        shutil.rmtree(u_dir)

        # (c) missing receipt -> uncertain -> nothing deleted
        m_dir = self.dest / "2026-12-05-090000"
        m_dir.mkdir()
        with patch.object(db, "is_uploaded", return_value=True):
            res_m = db._prune_worker_exec(self.dest, 2, "2026-12-03-090000", ["p"])
        self.assertEqual((res_m["pruned"], res_m["cleaned_failed"]), ([], []))
        self.assertTrue(any("不確定" in w for w in res_m["warnings"]))
        self.assertTrue(failed_dir.is_dir())
        shutil.rmtree(m_dir)

        # (d) lstat OSError (EIO) on artifact file -> uncertain -> nothing deleted
        orig_lstat = Path.lstat

        def eio_lstat(self_path):
            if self_path.parent.name == "2026-12-02-090000" and self_path.name == "p.tar.gz":
                raise OSError(5, "Input/output error")
            return orig_lstat(self_path)

        with patch.object(Path, "lstat", autospec=True, side_effect=eio_lstat), patch.object(db, "is_uploaded", return_value=True):
            res_e = db._prune_worker_exec(self.dest, 2, "2026-12-03-090000", ["p"])
        self.assertEqual((res_e["pruned"], res_e["cleaned_failed"]), ([], []))
        self.assertTrue(any("不確定" in w for w in res_e["warnings"]))
        self.assertTrue(failed_dir.is_dir())

        # (e) missing artifact (FileNotFoundError) is uncertain -> aborts ALL deletes including -FAILED
        miss_dir = _make_good_backup_dir(self.dest, "2026-12-06-090000", pkg_name="p")
        (miss_dir / "p.tar.gz").unlink()
        self.assertEqual(db._classify_backup(miss_dir)[0], "uncertain")
        with patch.object(db, "is_uploaded", return_value=True):
            res_miss = db._prune_worker_exec(self.dest, 2, "2026-12-03-090000", ["p"])
        self.assertEqual((res_miss["pruned"], res_miss["cleaned_failed"]), ([], []))
        self.assertTrue(any("不確定" in w for w in res_miss["warnings"]))
        self.assertTrue(failed_dir.is_dir())
        shutil.rmtree(miss_dir)

        # (f) confirmed bad backup (wrong file size) does NOT block pruning confirmed good
        bad_dir = _make_good_backup_dir(self.dest, "2026-12-07-090000", pkg_name="p")
        (bad_dir / "p.tar.gz").write_bytes(b"wrong-size-data")
        self.assertEqual(db._classify_backup(bad_dir)[0], "bad")
        with patch.object(db, "is_uploaded", return_value=True):
            res_ok = db._prune_worker_exec(self.dest, 2, "2026-12-03-090000", ["p"])
        self.assertEqual(res_ok["pruned"], ["2026-12-01-090000"])
        self.assertEqual(res_ok["cleaned_failed"], ["2026-11-30-090000-FAILED"])
        self.assertTrue(bad_dir.is_dir())

    def test_r4_post_success_receipt_rewrite_eio_keeps_ok_receipt_and_exit_0(self):
        (self.src / "a.txt").write_text("payload", encoding="utf-8")
        _make_good_backup_dir(self.dest, "2026-12-01-090000", pkg_name="p", file_bytes=b"payload")
        _make_good_backup_dir(self.dest, "2026-12-02-090000", pkg_name="p", file_bytes=b"payload")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=2)
        orig_wja = db._write_json_atomic
        rec_writes = {"n": 0}

        def eio_on_third_receipt(path, data, **kwargs):
            if Path(path) == self.receipt:
                rec_writes["n"] += 1
                if rec_writes["n"] == 3:
                    raise OSError(5, "Input/output error")
            return orig_wja(path, data, **kwargs)

        fake_env = _make_fake_drive_tools(self.bin, self.state, mode="ok")
        stderr_buf = io.StringIO()
        with patch.dict(os.environ, {"PATH": fake_env["PATH"]}), \
             patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db, "_write_json_atomic", side_effect=eio_on_third_receipt), \
             patch.object(sys, "stderr", stderr_buf):
            rc = db.main(["--config", str(cfg), "--now", "2026-12-27T09:00:00+08:00"])
        self.assertEqual(rc, 0)
        self.assertEqual(rec_writes["n"], 3)
        self.assertIn("WARNING: post-success prune/receipt update failed", stderr_buf.getvalue())
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["result"], "ok")
        self.assertEqual(len(rec["packages"]), 1)
        self.assertTrue(rec["packages"][0]["ok"])

    def test_r4_baseline_worker_detects_missing_expected_dirs_and_ignores_older_unreadable(self):
        # (a) expected dir missing from worker scan -> uncertain
        empty_dest = self.root / "dest_empty_r4"
        empty_dest.mkdir()
        res_m = db._baseline_worker_exec(empty_dest, ["p"], expected_run_dirs=["2026-12-20-090000"])
        self.assertEqual(res_m["status"], "uncertain")
        self.assertIn("2026-12-20-090000", res_m["reason"])

        # (b) newer good matching backup found; older corrupt backup ignored intentionally
        ok_dest = self.root / "dest_ok_r4"
        ok_dest.mkdir()
        _make_good_backup_dir(ok_dest, "2026-12-20-090000", pkg_name="p", file_bytes=b"payload")
        old_unc = ok_dest / "2026-12-10-090000"
        old_unc.mkdir()
        (old_unc / "backup-receipt.json").write_text("{corrupt", encoding="utf-8")
        res_f = db._baseline_worker_exec(ok_dest, ["p"], expected_run_dirs=["2026-12-10-090000", "2026-12-20-090000"])
        self.assertEqual(res_f["status"], "found")
        self.assertEqual(res_f["run_id"], "2026-12-20-090000")

        # (c) SCRIPT_REALPATH fixed once and reused in both worker argv helpers (m1)
        self.assertEqual(db.SCRIPT_REALPATH, os.path.realpath(db.__file__))
        self.assertIn(db.SCRIPT_REALPATH, db._baseline_worker_argv(ok_dest, ["p"], ["2026-12-20-090000"]))
        self.assertIn(db.SCRIPT_REALPATH, db._prune_worker_argv(ok_dest, 2, "2026-12-27-090000", ["p"], 120))

    def test_r3_baseline_order_index_then_last_json_then_cloud_worker(self):
        # 1) Valid .index.json wins BEFORE last.json and cloud worker (even if newest cloud receipt is unreadable!)
        (self.src / "a.txt").write_text("payload-1234567890", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=None)
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-20T09:00:00+08:00"]), 0)
        # Corrupt cloud receipt and mark last.json failed
        (self.dest / "2026-12-20-090000" / "backup-receipt.json").write_text("{corrupt", encoding="utf-8")
        self.receipt.write_text(json.dumps({"tool": db.TOOL_NAME, "ok": False, "result": "failed"}), encoding="utf-8")
        (self.src / "a.txt").write_text("x", encoding="utf-8")
        with patch.object(db, "_baseline_worker_argv", side_effect=AssertionError("must not call cloud worker when index valid")):
            rc_idx = db.main(["--config", str(cfg), "--now", "2026-12-21T09:00:00+08:00"])
        self.assertEqual(rc_idx, 1)
        self.assertIn("shrunk", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])

        # 2) Without .index.json, valid last.json wins BEFORE cloud worker; empty packages=[] is rejected
        idx_path = db._local_index_path(self.receipt)
        idx_path.unlink()
        self.receipt.write_text(json.dumps({
            "tool": db.TOOL_NAME, "ok": True, "package_names": ["p"],
            "packages": [{"name": "p", "file_count": 1, "size": 100, "source_bytes": 100}],
        }), encoding="utf-8")
        with patch.object(db, "_baseline_worker_argv", side_effect=AssertionError("must not call cloud worker when last.json valid")):
            prev, reason, lf = db._resolve_shrink_baseline(self.receipt, self.dest, ["p"], local_index=None, cloud_ok=True, timeout_sec=30)
        self.assertEqual((reason, lf), (None, False))
        self.assertEqual(prev["p"]["source_bytes"], 100)
        self.receipt.write_text(json.dumps({"tool": db.TOOL_NAME, "ok": True, "package_names": ["p"], "packages": []}), encoding="utf-8")
        # Empty packages=[] falls through to cloud worker -> finds corrupt 2026-12-20-090000 -> uncertain!
        prev2, reason2, _ = db._resolve_shrink_baseline(self.receipt, self.dest, ["p"], local_index=None, cloud_ok=True, timeout_sec=30)
        self.assertEqual(prev2, {})
        self.assertIsNotNone(reason2)

        # 3) R3 Major 2: newest backup uncertain NEVER skips to an older good backup
        older_dest = self.root / "dest_m2"
        older_dest.mkdir()
        _make_good_backup_dir(older_dest, "2026-12-10-090000", pkg_name="p", file_bytes=b"x" * 60)
        newest_unc = older_dest / "2026-12-20-090000"
        newest_unc.mkdir()
        (newest_unc / "backup-receipt.json").write_text("{corrupt", encoding="utf-8")
        bres = db._baseline_worker_exec(older_dest, ["p"])
        self.assertEqual(bres["status"], "uncertain")
        self.assertEqual(bres["scanned"], 1)

        # 4) Empty cloud or confirmed different package set -> status="none"
        empty_dest = self.root / "dest_empty"
        empty_dest.mkdir()
        self.assertEqual(db._baseline_worker_exec(empty_dest, ["p"])["status"], "none")
        _make_good_backup_dir(empty_dest, "2026-12-20-090000", pkg_name="other", package_names=["other"])
        self.assertEqual(db._baseline_worker_exec(empty_dest, ["p"])["status"], "none")

        # 5) Baseline worker timeout refuses before packaging and sets backup_count=None, over_limit=None
        real_popen = db.subprocess.Popen
        orig_run_bounded = db._run_bounded
        baseline_called = {"n": 0}

        def slow_baseline(argv, *args, **kwargs):
            if "--baseline-worker" in argv:
                baseline_called["n"] += 1
                return real_popen([sys.executable, "-c", "import time; time.sleep(5)"], *args, **kwargs)
            return real_popen(argv, *args, **kwargs)

        def short_baseline_timeout(argv, timeout_sec, label, **kwargs):
            return orig_run_bounded(argv, 0.2 if label == "查詢雲端基準" else timeout_sec, label, **kwargs)

        cfg_to = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], dest_list_timeout_sec=30)
        with patch.object(db.subprocess, "Popen", side_effect=slow_baseline), \
             patch.object(db, "_run_bounded", side_effect=short_baseline_timeout), \
             patch.object(db, "build_tar", side_effect=AssertionError("must not package")):
            rc_to = db.main(["--config", str(cfg_to), "--now", "2026-12-22T09:00:00+08:00"])
        self.assertEqual(rc_to, 1)
        self.assertEqual(baseline_called["n"], 1)
        rec_to = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIn("--accept-shrink p", rec_to["packages"][0]["error"])
        self.assertIsNone(rec_to["backup_count"])
        self.assertIsNone(rec_to["over_limit"])

    def test_r3_receipt_always_has_counts_and_none_on_any_list_failure(self):
        (self.src / "a.txt").write_text("payload", encoding="utf-8")
        cfg_weekly = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}])
        # (a) First list succeeds, prune worker fails list (R3 m3) -> backup_count=None, over_limit=None
        with patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db, "_run_prune_worker", return_value=([], [], [], None, True)):
            rc = db.main(["--config", str(cfg_weekly), "--now", "2026-12-27T09:00:00+08:00"])
        self.assertEqual(rc, 0)
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIn("backup_count", rec)
        self.assertIn("over_limit", rec)
        self.assertIsNone(rec["backup_count"])
        self.assertIsNone(rec["over_limit"])
        # (b) First list fails (refused & ok) -> both have backup_count=None, over_limit=None
        self.receipt.unlink()
        db._local_index_path(self.receipt).unlink()
        with patch.object(db, "_list_dest_once", side_effect=InterruptedError(4, "eintr")), \
             patch.object(db, "build_tar", side_effect=AssertionError("must not package")):
            rc_fail = db.main(["--config", str(cfg_weekly), "--now", "2026-12-27T09:05:00+08:00"])
        self.assertEqual(rc_fail, 1)
        rec_fail = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIsNone(rec_fail["backup_count"])
        self.assertIsNone(rec_fail["over_limit"])
        with patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db, "_list_dest_once", side_effect=InterruptedError(4, "eintr")):
            rc_ok = db.main(["--config", str(cfg_weekly), "--now", "2026-12-27T09:10:00+08:00", "--accept-shrink", "p"])
        self.assertEqual(rc_ok, 0)
        rec_ok = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIsNone(rec_ok["backup_count"])
        self.assertIsNone(rec_ok["over_limit"])

    def test_r3_wait_uploaded_zombie_returns_false_without_spawning_more(self):
        target = self.dest / "a.tar.gz"
        target.write_bytes(b"data")
        spawns = {"n": 0}
        wait_timeouts = []

        class ZombieUploadProc:
            def __init__(self, *args, **kwargs):
                spawns["n"] += 1
                self.pid = 626262
                self.stdout = io.StringIO("")
                self.stderr = io.StringIO("")
                self.returncode = None

            def communicate(self, timeout=None):
                raise subprocess.TimeoutExpired(cmd="xattr", timeout=timeout)

            def kill(self):
                pass

            def wait(self, timeout=None):
                wait_timeouts.append(timeout)
                raise subprocess.TimeoutExpired(cmd="xattr", timeout=timeout)

        warnings = []
        prev = db._ACTIVE_RUN
        db._ACTIVE_RUN = {"list_zombie": False, "upload_zombie": False, "worker_zombie": False, "warnings": warnings, "upload_deadline": None}
        try:
            with patch.object(db.subprocess, "Popen", side_effect=ZombieUploadProc):
                ok = db.wait_uploaded([target, self.dest / "b.tar.gz"], 10.0, 0.01)
        finally:
            db._ACTIVE_RUN = prev
        self.assertFalse(ok)
        self.assertEqual(spawns["n"], 1)
        self.assertEqual(wait_timeouts, [db.DEST_LIST_KILL_WAIT])
        self.assertTrue(any("626262" in w for w in warnings))

    def test_prune_renames_before_rmtree_so_interrupted_delete_is_cleaned(self):
        old_id = "2026-12-01-090000"
        _make_good_backup_dir(self.dest, old_id, pkg_name="p")
        _make_good_backup_dir(self.dest, "2026-12-02-090000", pkg_name="p")
        _make_good_backup_dir(self.dest, "2026-12-03-090000", pkg_name="p")
        seen_paths = []

        def interrupt_rmtree(path):
            seen_paths.append(Path(path).name)
            raise OSError("simulated kill mid-rmtree")

        with patch.object(db, "is_uploaded", return_value=True), patch.object(db.shutil, "rmtree", side_effect=interrupt_rmtree):
            res1 = db._prune_worker_exec(self.dest, 2, "2026-12-03-090000", ["p"])
        self.assertEqual(res1["pruned"], [])
        self.assertEqual(seen_paths, [f"{old_id}-FAILED"])
        self.assertTrue(res1["warnings"])
        self.assertFalse((self.dest / old_id).exists())
        self.assertTrue((self.dest / f"{old_id}-FAILED").is_dir())
        with patch.object(db, "is_uploaded", return_value=True):
            res2 = db._prune_worker_exec(self.dest, 2, "2026-12-03-090000", ["p"])
        self.assertEqual((res2["pruned"], res2["cleaned_failed"], res2["warnings"]), ([], [f"{old_id}-FAILED"], []))
        self.assertFalse((self.dest / f"{old_id}-FAILED").exists())

    def test_r6_first_upgrade_repro_fail_then_original_ok_and_shrink_blocked(self):
        # Exact repro from B-review-r6: only valid last.json (100B), NO .index.json
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        self.receipt.write_text(json.dumps({
            "tool": db.TOOL_NAME, "ok": True, "package_names": ["p"],
            "packages": [{"name": "p", "file_count": 1, "size": 100, "source_bytes": 100}],
        }), encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=None)
        idx_path = db._local_index_path(self.receipt)
        self.assertFalse(idx_path.exists())

        # Day 3: 85B fails post-rename upload confirmation -> .index.json must retain 100B seed
        (self.src / "a.txt").write_bytes(b"A" * 85)

        def fail_post_rename(paths, timeout_sec, poll_sec):
            return not any("2026-12-21-090000/" in str(p) for p in paths)

        with patch.object(db, "wait_uploaded", side_effect=fail_post_rename):
            rc3 = db.main(["--config", str(cfg), "--now", "2026-12-21T09:00:00+08:00"])
        self.assertEqual(rc3, 1)
        self.assertTrue((self.dest / "2026-12-21-090000-FAILED").is_dir())
        idx3 = json.loads(idx_path.read_text(encoding="utf-8"))
        self.assertEqual(idx3["version"], 4)
        self.assertEqual(idx3["source"], "last_receipt")
        self.assertEqual(idx3["packages"][0]["source_bytes"], 100)
        self.assertNotIn("files", idx3["packages"][0])

        # Day 4: back to 100B, cloud list times out -> MUST pass using seeded .index.json
        (self.src / "a.txt").write_bytes(b"B" * 100)
        with patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db, "_list_dest_once", side_effect=TimeoutError("timed out")):
            rc4 = db.main(["--config", str(cfg), "--now", "2026-12-22T09:00:00+08:00"])
        self.assertEqual(rc4, 0)
        idx4 = json.loads(idx_path.read_text(encoding="utf-8"))
        self.assertEqual(idx4["source"], "run")
        self.assertEqual(idx4["run_id"], "2026-12-22-090000")
        self.assertEqual(idx4["packages"][0]["source_bytes"], 100)

        # Day 5: shrinks to 60B -> MUST be blocked
        (self.src / "a.txt").write_bytes(b"C" * 60)
        with patch.object(db, "wait_uploaded", return_value=True):
            rc5 = db.main(["--config", str(cfg), "--now", "2026-12-23T09:00:00+08:00"])
        self.assertEqual(rc5, 1)
        self.assertIn("shrunk", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])

    def test_r6_three_consecutive_failures_keep_baseline_unchanged(self):
        (self.src / "a.txt").write_bytes(b"A" * 100)
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=None)
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-20T09:00:00+08:00"]), 0)
        idx_path = db._local_index_path(self.receipt)
        before_idx = idx_path.read_text(encoding="utf-8")

        # Failure 1: missing source
        (self.src / "a.txt").unlink()
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-21T09:00:00+08:00"]), 1)
        self.assertEqual(idx_path.read_text(encoding="utf-8"), before_idx)

        # Failure 2: rename failure at 150B
        (self.src / "a.txt").write_bytes(b"B" * 150)
        orig_rename = db.os.rename

        def fail_final_rename(src, dst):
            if str(dst).endswith("2026-12-22-090000"):
                raise OSError(5, "rename failed")
            return orig_rename(src, dst)

        with patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db.os, "rename", side_effect=fail_final_rename):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-22T09:00:00+08:00"]), 1)
        self.assertEqual(idx_path.read_text(encoding="utf-8"), before_idx)

        # Failure 3: post-rename upload timeout at 150B
        def fail_post_rename(paths, timeout_sec, poll_sec):
            return not any("2026-12-23-090000/" in str(p) for p in paths)

        with patch.object(db, "wait_uploaded", side_effect=fail_post_rename):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-23T09:00:00+08:00"]), 1)
        self.assertEqual(idx_path.read_text(encoding="utf-8"), before_idx)

        # Original 100B passes; 60B is blocked
        (self.src / "a.txt").write_bytes(b"C" * 100)
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-24T09:00:00+08:00"]), 0)
        (self.src / "a.txt").write_bytes(b"D" * 60)
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-25T09:00:00+08:00"]), 1)
        self.assertIn("shrunk", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])

    def test_r6_corrupt_index_synced_from_valid_last_json_and_blocks_shrink(self):
        idx_path = db._local_index_path(self.receipt)
        idx_path.parent.mkdir(parents=True, exist_ok=True)
        idx_path.write_text("{corrupt-index", encoding="utf-8")
        self.receipt.write_text(json.dumps({
            "tool": db.TOOL_NAME, "ok": True, "run_id": "2026-12-20-090000", "package_names": ["p"],
            "packages": [{"name": "p", "file_count": 1, "size": 100, "source_bytes": 100}],
        }), encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=None)

        # Shrunk 60B run: R7 Rule 2 syncs corrupt .index.json from valid last.json (100B) and blocks shrink
        (self.src / "a.txt").write_bytes(b"A" * 60)
        with patch.object(db, "wait_uploaded", return_value=True):
            rc_fail = db.main(["--config", str(cfg), "--now", "2026-12-21T09:00:00+08:00"])
        self.assertEqual(rc_fail, 1)
        self.assertIn("shrunk", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])
        synced_idx = json.loads(idx_path.read_text(encoding="utf-8"))
        self.assertEqual((synced_idx["version"], synced_idx["source"], synced_idx["run_id"]), (4, "last_receipt", "2026-12-20-090000"))
        self.assertEqual(synced_idx["packages"][0]["source_bytes"], 100)

        # Valid 100B run: succeeds and replaces .index.json with source="run"
        (self.src / "a.txt").write_bytes(b"B" * 100)
        with patch.object(db, "wait_uploaded", return_value=True):
            rc_ok = db.main(["--config", str(cfg), "--now", "2026-12-22T09:00:00+08:00"])
        self.assertEqual(rc_ok, 0)
        idx = json.loads(idx_path.read_text(encoding="utf-8"))
        self.assertEqual(idx["version"], 4)
        self.assertEqual(idx["source"], "run")
        self.assertEqual(idx["run_id"], "2026-12-22-090000")

    def test_r6_index_write_failures_rule2_aborts_untouched_and_rule3_warns_ok(self):
        legacy = json.dumps({
            "tool": db.TOOL_NAME, "ok": True, "package_names": ["p"],
            "packages": [{"name": "p", "file_count": 1, "size": 100, "source_bytes": 100}],
        })
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        self.receipt.write_text(legacy, encoding="utf-8")
        (self.src / "a.txt").write_bytes(b"A" * 100)
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=None)
        idx_path = db._local_index_path(self.receipt)
        orig_wja = db._write_json_atomic

        def fail_index_write(path, data, **kwargs):
            if Path(path) == idx_path:
                raise OSError(5, "read-only index")
            return orig_wja(path, data, **kwargs)

        # Rule 2 seed write failure -> stderr error, rc=1, last.json untouched
        stderr_buf = io.StringIO()
        with patch.object(db, "_write_json_atomic", side_effect=fail_index_write), \
             patch.object(sys, "stderr", stderr_buf):
            rc2 = db.main(["--config", str(cfg), "--now", "2026-12-21T09:00:00+08:00"])
        self.assertEqual(rc2, 1)
        self.assertIn("本機清單初始化寫入失敗", stderr_buf.getvalue())
        self.assertEqual(self.receipt.read_text(encoding="utf-8"), legacy)
        self.assertFalse(idx_path.exists())

        # Seed succeeds normally, then Rule 3 post-upload index update fails -> rc=0, ok=True, warning
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-22T09:00:00+08:00"]), 0)
        with patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db, "_write_json_atomic", side_effect=fail_index_write):
            rc3 = db.main(["--config", str(cfg), "--now", "2026-12-23T09:00:00+08:00"])
        self.assertEqual(rc3, 0)
        rec3 = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertTrue(rec3["ok"])
        self.assertTrue(any("本機清單確認更新失敗" in w for w in rec3["warnings"]))

    def test_r6_accept_shrink_updates_index_on_success_and_retries_after_kill(self):
        (self.src / "a.txt").write_bytes(b"A" * 100)
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=None)
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-20T09:00:00+08:00"]), 0)
        idx_path = db._local_index_path(self.receipt)
        (self.src / "a.txt").write_bytes(b"B" * 50)

        class SimKill(BaseException):
            pass

        with patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db, "_save_local_index", side_effect=SimKill()):
            with self.assertRaises(SimKill):
                db.main(["--config", str(cfg), "--now", "2026-12-21T09:00:00+08:00", "--accept-shrink", "p"])
        # Index still has 100B -> rerun without --accept-shrink is blocked
        idx_mid = json.loads(idx_path.read_text(encoding="utf-8"))
        self.assertEqual(idx_mid["packages"][0]["source_bytes"], 100)
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-22T09:00:00+08:00"]), 1)
        # With --accept-shrink -> succeeds and updates index to 50B
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-23T09:00:00+08:00", "--accept-shrink", "p"]), 0)
        self.assertEqual(json.loads(idx_path.read_text(encoding="utf-8"))["packages"][0]["source_bytes"], 50)
        # Subsequent run at 50B without flag passes
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-24T09:00:00+08:00"]), 0)

    def test_r7_index_update_fail_then_next_run_syncs_and_blocks_shrink(self):
        # Exact repro from B-review-r7: Week 1 100B ok -> Week 2 107B ok (index replace EIO) -> Week 3 82B blocked
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["x"], "exclude": []}], keep_backups=None)
        idx_path = db._local_index_path(self.receipt)
        real_replace = os.replace

        def fail_w2_index(src, dst):
            if Path(dst).name == "last.index.json" and (self.dest / "2027-01-10-090000").is_dir():
                raise OSError(5, "EIO")
            return real_replace(src, dst)

        with patch.object(db, "wait_uploaded", return_value=True):
            (self.src / "x").write_bytes(b"A" * 100)
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2027-01-03T09:00"]), 0)
            (self.src / "x").write_bytes(b"A" * 107)
            with patch.object(os, "replace", side_effect=fail_w2_index):
                self.assertEqual(db.main(["--config", str(cfg), "--now", "2027-01-10T09:00"]), 0)
            rec2_raw = self.receipt.read_text(encoding="utf-8")
            rec2 = json.loads(rec2_raw)
            self.assertTrue(rec2["ok"])
            self.assertTrue(any("本機清單確認更新失敗" in w for w in rec2["warnings"]))
            self.assertEqual(json.loads(idx_path.read_text(encoding="utf-8"))["packages"][0]["source_bytes"], 100)

            # If Rule 2 sync write fails, abort rc=1, print stderr error, keep last.json untouched
            (self.src / "x").write_bytes(b"A" * 82)
            stderr_buf = io.StringIO()
            with patch.object(os, "replace", side_effect=fail_w2_index), patch.object(sys, "stderr", stderr_buf):
                self.assertEqual(db.main(["--config", str(cfg), "--now", "2027-01-17T09:00"]), 1)
            self.assertIn("本機清單初始化寫入失敗", stderr_buf.getvalue())
            self.assertEqual(self.receipt.read_text(encoding="utf-8"), rec2_raw)

            # Once writable, Rule 2 syncs .index.json to 107B and blocks 82B (23.36% shrink)
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2027-01-17T09:00"]), 1)
            rec3 = json.loads(self.receipt.read_text(encoding="utf-8"))
            self.assertFalse(rec3["ok"])
            self.assertIn("shrunk", rec3["packages"][0]["error"])
            idx3 = json.loads(idx_path.read_text(encoding="utf-8"))
            self.assertEqual((idx3["source"], idx3["run_id"], idx3["packages"][0]["source_bytes"]), ("last_receipt", "2027-01-10-090000", 107))

    def test_r7_preflight_disk_space_failure_preserves_baseline_from_last_json(self):
        # First upgrade with only valid last.json (100B) and NO .index.json
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        self.receipt.write_text(json.dumps({
            "tool": db.TOOL_NAME, "ok": True, "run_id": "2026-12-20-090000", "package_names": ["p"],
            "packages": [{"name": "p", "file_count": 1, "size": 100, "source_bytes": 100}],
        }), encoding="utf-8")
        idx_path = db._local_index_path(self.receipt)
        (self.src / "a.txt").write_bytes(b"A" * 100)
        cfg_low = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], min_internal_gib=999999, min_external_gib=0, keep_backups=None)
        self.assertEqual(db.main(["--config", str(cfg_low), "--now", "2026-12-21T09:00:00+08:00"]), 1)
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["result"], "preflight_failed")
        seeded = json.loads(idx_path.read_text(encoding="utf-8"))
        self.assertEqual((seeded["version"], seeded["source"], seeded["run_id"]), (4, "last_receipt", "2026-12-20-090000"))
        self.assertEqual(seeded["packages"][0]["source_bytes"], 100)

        # Disk restored while cloud list times out: 100B succeeds, then 60B is blocked
        cfg_ok = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], min_internal_gib=0, min_external_gib=0, keep_backups=None)
        with patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db, "_list_dest_once", side_effect=TimeoutError("timed out")):
            self.assertEqual(db.main(["--config", str(cfg_ok), "--now", "2026-12-22T09:00:00+08:00"]), 0)
        (self.src / "a.txt").write_bytes(b"B" * 60)
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg_ok), "--now", "2026-12-23T09:00:00+08:00"]), 1)
        self.assertIn("shrunk", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])

    def test_r7_both_index_and_receipt_corrupt_falls_back_to_cloud_baseline(self):
        _make_good_backup_dir(self.dest, "2026-12-20-090000", pkg_name="p", file_bytes=b"A" * 100)
        idx_path = db._local_index_path(self.receipt)
        idx_path.parent.mkdir(parents=True, exist_ok=True)
        idx_path.write_text("{bad", encoding="utf-8")
        self.receipt.write_text("{bad", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=None)

        # 60B blocked by cloud baseline (and corrupt .index.json stays untouched until success)
        (self.src / "a.txt").write_bytes(b"B" * 60)
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-21T09:00:00+08:00"]), 1)
        self.assertIn("shrunk", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])
        self.assertEqual(idx_path.read_text(encoding="utf-8"), "{bad")

        # Re-corrupt receipt; 100B passes via cloud baseline and replaces .index.json with source="run"
        self.receipt.write_text("{bad", encoding="utf-8")
        (self.src / "a.txt").write_bytes(b"C" * 100)
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-22T09:00:00+08:00"]), 0)
        idx = json.loads(idx_path.read_text(encoding="utf-8"))
        self.assertEqual((idx["version"], idx["source"], idx["run_id"]), (4, "run", "2026-12-22-090000"))

    def test_r7_index_lstat_eio_not_overwritten_and_uses_last_json_baseline(self):
        (self.src / "a.txt").write_bytes(b"A" * 100)
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=None)
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-20T09:00:00+08:00"]), 0)
        idx_path = db._local_index_path(self.receipt)
        before_idx = idx_path.read_text(encoding="utf-8")
        self.assertEqual(json.loads(before_idx)["source"], "run")
        self.assertTrue(json.loads(before_idx)["packages"][0]["files"][0]["sha256"])

        real_lstat = Path.lstat
        real_read_text = Path.read_text
        lstat_hit = {"n": 0}
        read_hit = {"n": 0}

        def eio_lstat(self_p):
            if self_p == idx_path:
                lstat_hit["n"] += 1
                raise OSError(5, "EIO")
            return real_lstat(self_p)

        def eio_read(self_p, *args, **kwargs):
            if self_p == idx_path:
                read_hit["n"] += 1
                raise OSError(5, "EIO")
            return real_read_text(self_p, *args, **kwargs)

        (self.src / "a.txt").write_bytes(b"B" * 60)
        with patch.object(Path, "lstat", autospec=True, side_effect=eio_lstat), \
             patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-21T09:00:00+08:00"]), 1)
        self.assertGreaterEqual(lstat_hit["n"], 1)
        self.assertIn("shrunk", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])
        self.assertEqual(idx_path.read_text(encoding="utf-8"), before_idx)

        # Also restore ok receipt and verify read_text EIO leaves index untouched and blocks shrink
        self.receipt.write_text(json.dumps({
            "tool": db.TOOL_NAME, "ok": True, "run_id": "2026-12-20-090000", "package_names": ["p"],
            "packages": [{"name": "p", "file_count": 1, "size": 100, "source_bytes": 100}],
        }), encoding="utf-8")
        with patch.object(Path, "read_text", autospec=True, side_effect=eio_read), \
             patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2026-12-22T09:00:00+08:00"]), 1)
        self.assertGreaterEqual(read_hit["n"], 1)
        self.assertIn("shrunk", json.loads(self.receipt.read_text(encoding="utf-8"))["packages"][0]["error"])
        self.assertEqual(idx_path.read_text(encoding="utf-8"), before_idx)

    def test_r8_wrong_destination_keeps_valid_index_intact_and_restored_cfg_succeeds(self):
        # Exact case == 2 repro from B-review-r8: wrong destination must NOT overwrite valid index
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["x"], "exclude": []}], keep_backups=None)
        idx_path = db._local_index_path(self.receipt)
        (self.src / "x").write_bytes(b"A" * 100)
        with patch.object(db, "wait_uploaded", return_value=True):
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2027-01-03T09:00"]), 0)
            before_idx = idx_path.read_text(encoding="utf-8")

            orig_cfg = cfg.read_text(encoding="utf-8")
            cfg.write_text(json.dumps({**json.loads(orig_cfg), "destination": str(self.root / "missing")}), encoding="utf-8")
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2027-01-04T09:00"]), 1)
            self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["result"], "preflight_failed")
            self.assertEqual(idx_path.read_text(encoding="utf-8"), before_idx)

            # Restoring cfg while cloud listing times out MUST succeed using preserved index
            cfg.write_text(orig_cfg, encoding="utf-8")
            with patch.object(db, "_list_dest_once", side_effect=TimeoutError()):
                self.assertEqual(db.main(["--config", str(cfg), "--now", "2027-01-05T09:00"]), 0)
            idx5 = json.loads(idx_path.read_text(encoding="utf-8"))
            self.assertEqual((idx5["version"], idx5["source"], idx5["run_id"]), (4, "run", "2027-01-05-090000"))

            # Switching to a real new destination succeeds and only then replaces index destination
            other_dest = self.root / "other-dest"
            other_dest.mkdir()
            cfg.write_text(json.dumps({**json.loads(orig_cfg), "destination": str(other_dest)}), encoding="utf-8")
            self.assertEqual(db.main(["--config", str(cfg), "--now", "2027-01-06T09:00"]), 0)
            idx6 = json.loads(idx_path.read_text(encoding="utf-8"))
            self.assertEqual((idx6["destination"], idx6["run_id"]), (os.path.realpath(str(other_dest)), "2027-01-06-090000"))

    def test_prune_skipped_flag_and_warning(self):
        warn_msg = "舊份這次沒有自動清，雲端會一直變多"
        (self.src / "a.txt").write_text("payload", encoding="utf-8")
        cfg_weekly = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=2)

        # (2) Normal listing with weekly config -> prune_skipped=False, no warning
        fake_env = _make_fake_drive_tools(self.bin, self.state, mode="ok")
        with patch.dict(os.environ, {"PATH": fake_env["PATH"]}), \
             patch.object(db, "wait_uploaded", return_value=True):
            rc_ok = db.main(["--config", str(cfg_weekly), "--now", "2027-01-03T09:00:00+08:00"])
        self.assertEqual(rc_ok, 0)
        rec_ok = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIs(rec_ok["ok"], True)
        self.assertIs(rec_ok["prune_skipped"], False)
        self.assertNotIn(warn_msg, rec_ok["warnings"])

        # (1) List timeout with weekly config (valid local index) -> rc=0, prune_skipped=True, warning once
        with patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db, "_list_dest_once", side_effect=TimeoutError("list timed out")):
            rc_to = db.main(["--config", str(cfg_weekly), "--now", "2027-01-04T09:00:00+08:00"])
        self.assertEqual(rc_to, 0)
        rec_to = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIs(rec_to["ok"], True)
        self.assertIs(rec_to["prune_skipped"], True)
        self.assertEqual(rec_to["warnings"].count(warn_msg), 1)

        # (3a) Prune worker non-zero exit with weekly config -> rc=0, prune_skipped=True, warning once
        with patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db, "_prune_worker_argv", return_value=[sys.executable, "-c", "import sys; sys.exit(2)"]):
            rc_pw_exit = db.main(["--config", str(cfg_weekly), "--now", "2027-01-05T09:00:00+08:00"])
        self.assertEqual(rc_pw_exit, 0)
        rec_pw_exit = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIs(rec_pw_exit["ok"], True)
        self.assertIs(rec_pw_exit["prune_skipped"], True)
        self.assertEqual(rec_pw_exit["warnings"].count(warn_msg), 1)

        # (3b) Prune worker timeout (deterministic mock, no short real-time sleep) -> rc=0, prune_skipped=True, warning once
        orig_run_bounded = db._run_bounded

        def fail_prune_timeout(argv, timeout_sec, label, **kwargs):
            if label == "清理舊備份":
                raise TimeoutError("prune timed out")
            return orig_run_bounded(argv, timeout_sec, label, **kwargs)

        with patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db, "_run_bounded", side_effect=fail_prune_timeout):
            rc_pw_to = db.main(["--config", str(cfg_weekly), "--now", "2027-01-06T09:00:00+08:00"])
        self.assertEqual(rc_pw_to, 0)
        rec_pw_to = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIs(rec_pw_to["ok"], True)
        self.assertIs(rec_pw_to["prune_skipped"], True)
        self.assertEqual(rec_pw_to["warnings"].count(warn_msg), 1)

        # (4) keep_backups=None + list timeout -> rc=0, prune_skipped=False, no warning
        cfg_daily = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=None)
        with patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db, "_list_dest_once", side_effect=TimeoutError("list timed out")):
            rc_daily = db.main(["--config", str(cfg_daily), "--now", "2027-01-07T09:00:00+08:00"])
        self.assertEqual(rc_daily, 0)
        rec_daily = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIs(rec_daily["ok"], True)
        self.assertIs(rec_daily["prune_skipped"], False)
        self.assertNotIn(warn_msg, rec_daily["warnings"])

        # (5) Failed receipt omits prune_skipped
        (self.src / "a.txt").unlink()
        with patch.object(db, "wait_uploaded", return_value=True):
            rc_fail = db.main(["--config", str(cfg_weekly), "--now", "2027-01-08T09:00:00+08:00"])
        self.assertEqual(rc_fail, 1)
        rec_fail = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIs(rec_fail["ok"], False)
        self.assertNotIn("prune_skipped", rec_fail)

    def test_r1_m1_post_prune_count_oserror_keeps_prune_skipped_false(self):
        warn_msg = "舊份這次沒有自動清，雲端會一直變多"
        (self.src / "a.txt").write_text("payload", encoding="utf-8")
        helper_code = (
            "import json, sys\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {str(HERE)!r})\n"
            "import drive_backup as db\n"
            "orig_scan = db._scan_dest_entries\n"
            "calls = {'n': 0}\n"
            "def fail_second_scan(dest):\n"
            "    calls['n'] += 1\n"
            "    if calls['n'] == 2:\n"
            "        raise OSError(5, 'Input/output error')\n"
            "    return orig_scan(dest)\n"
            "db._scan_dest_entries = fail_second_scan\n"
            "res = db._prune_worker_exec(Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3], json.loads(sys.argv[4]), float(sys.argv[5]))\n"
            "print(json.dumps(res, ensure_ascii=False))\n"
        )

        def fake_worker_argv(dest, keep, current_run_id, pkg_names, list_timeout):
            return [sys.executable, "-I", "-B", "-c", helper_code, str(dest), str(keep), current_run_id, json.dumps(pkg_names, ensure_ascii=False), str(list_timeout)]

        # Case (a): 5 backups with keep_backups=4 -> oldest pruned, post-prune count fails -> prune_skipped=False
        for day in (1, 2, 3, 4):
            _make_good_backup_dir(self.dest, f"2026-12-0{day}-090000", pkg_name="p", file_bytes=b"payload")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=4, notify_over_backups=3)
        fake_env = _make_fake_drive_tools(self.bin, self.state, mode="ok")
        with patch.dict(os.environ, {"PATH": fake_env["PATH"]}), \
             patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db, "_prune_worker_argv", side_effect=fake_worker_argv):
            rc = db.main(["--config", str(cfg), "--now", "2026-12-05T09:00:00+08:00"])
        self.assertEqual(rc, 0)
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIs(rec["ok"], True)
        self.assertEqual(rec["pruned"], ["2026-12-01-090000"])
        self.assertFalse((self.dest / "2026-12-01-090000").exists())
        self.assertIs(rec["prune_skipped"], False)
        self.assertIsNone(rec["backup_count"])
        self.assertIsNone(rec["over_limit"])
        self.assertNotIn(warn_msg, rec["warnings"])
        self.assertTrue(any("count backups failed" in w for w in rec["warnings"]))

        # Case (b): 0 old backups (pruned == []) + post-prune count fails -> still prune_skipped=False
        empty_dest = self.root / "dest-m1-empty"
        empty_dest.mkdir()
        empty_rec = self.root / "logs" / "m1-empty.json"
        empty_cfg = self.root / "config-m1-empty.json"
        empty_cfg.write_text(json.dumps({
            "destination": str(empty_dest),
            "staging_dir": str(self.root / "stage-m1-empty"),
            "receipt_path": str(empty_rec),
            "internal_disk_path": str(self.root),
            "external_disk_path": str(self.root),
            "min_internal_gib": 0,
            "min_external_gib": 0,
            "keep_backups": 4,
            "upload_timeout_sec": 10,
            "upload_poll_sec": 0.05,
            "packages": [{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}],
        }), encoding="utf-8")
        with patch.dict(os.environ, {"PATH": fake_env["PATH"]}), \
             patch.object(db, "wait_uploaded", return_value=True), \
             patch.object(db, "_prune_worker_argv", side_effect=fake_worker_argv):
            rc_empty = db.main(["--config", str(empty_cfg), "--now", "2026-12-05T09:00:00+08:00"])
        self.assertEqual(rc_empty, 0)
        rec_empty = json.loads(empty_rec.read_text(encoding="utf-8"))
        self.assertIs(rec_empty["ok"], True)
        self.assertEqual(rec_empty["pruned"], [])
        self.assertIs(rec_empty["prune_skipped"], False)
        self.assertIsNone(rec_empty["backup_count"])
        self.assertNotIn(warn_msg, rec_empty["warnings"])
        self.assertTrue(any("count backups failed" in w for w in rec_empty["warnings"]))

    def test_r1_m2_sigkill_before_prune_leaves_prune_skipped_true(self):
        warn_msg = "舊份這次沒有自動清，雲端會一直變多"
        (self.src / "a.txt").write_text("payload", encoding="utf-8")
        for day in (1, 2, 3, 4):
            _make_good_backup_dir(self.dest, f"2026-12-0{day}-090000", pkg_name="p", file_bytes=b"payload")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=4)
        fake_env = _make_fake_drive_tools(self.bin, self.state, mode="ok")
        driver_code = (
            "import os, signal, sys\n"
            f"sys.path.insert(0, {str(HERE)!r})\n"
            "import drive_backup as db\n"
            "orig_popen = db.subprocess.Popen\n"
            "def kill_before_prune(argv, *args, **kwargs):\n"
            "    if '--prune-worker' in argv:\n"
            "        os.kill(os.getpid(), signal.SIGKILL)\n"
            "    return orig_popen(argv, *args, **kwargs)\n"
            "db.wait_uploaded = lambda *a, **kw: True\n"
            "db.subprocess.Popen = kill_before_prune\n"
            f"sys.exit(db.main(['--config', {str(cfg)!r}, '--now', '2026-12-05T09:00:00+08:00']))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", driver_code],
            env={**fake_env, "HOME": str(self.root)},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, -signal.SIGKILL, proc.stderr)
        for day in (1, 2, 3, 4, 5):
            self.assertTrue((self.dest / f"2026-12-0{day}-090000").is_dir())
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIs(rec["ok"], True)
        self.assertEqual(rec["result"], "ok")
        self.assertIs(rec["prune_skipped"], True)
        self.assertEqual(rec["warnings"].count(warn_msg), 1)
        self.assertIsNone(rec["backup_count"])
        self.assertIsNone(rec["over_limit"])

    def test_r1_no_old_backups_to_prune_normal_list_false_no_warning(self):
        warn_msg = "舊份這次沒有自動清，雲端會一直變多"
        (self.src / "a.txt").write_text("payload", encoding="utf-8")
        _make_good_backup_dir(self.dest, "2026-12-01-090000", pkg_name="p", file_bytes=b"payload")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], keep_backups=4)
        fake_env = _make_fake_drive_tools(self.bin, self.state, mode="ok")
        with patch.dict(os.environ, {"PATH": fake_env["PATH"]}), \
             patch.object(db, "wait_uploaded", return_value=True):
            rc = db.main(["--config", str(cfg), "--now", "2026-12-02T09:00:00+08:00"])
        self.assertEqual(rc, 0)
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertIs(rec["ok"], True)
        self.assertEqual(rec["pruned"], [])
        self.assertEqual(rec["backup_count"], 2)
        self.assertIs(rec["prune_skipped"], False)
        self.assertNotIn(warn_msg, rec["warnings"])
        self.assertEqual(rec["warnings"], [])

    def test_r2_early_return_prune_skipped_and_backup_count(self):
        warn_msg = "舊份這次沒有自動清，雲端會一直變多"
        (self.src / "a.txt").write_text("payload", encoding="utf-8")

        def run_case(label, existing_days, current_day, *, uncertain_id=None, failed_id=None, fail_upload_id=None):
            dest = self.root / f"dest-r2-{label}"
            dest.mkdir()
            rec_path = self.root / "logs" / f"r2-{label}.json"
            cfg_path = self.root / f"cfg-r2-{label}.json"
            bin_dir = self.root / f"bin-r2-{label}"
            for day in existing_days:
                _make_good_backup_dir(dest, f"2026-12-0{day}-090000", pkg_name="p", file_bytes=b"payload")
            if uncertain_id is not None:
                u_dir = dest / uncertain_id
                u_dir.mkdir()
                (u_dir / "backup-receipt.json").write_text("{corrupt", encoding="utf-8")
            if failed_id is not None:
                (dest / failed_id).mkdir()
            cfg_path.write_text(json.dumps({
                "destination": str(dest),
                "staging_dir": str(self.root / f"stage-r2-{label}"),
                "receipt_path": str(rec_path),
                "internal_disk_path": str(self.root),
                "external_disk_path": str(self.root),
                "min_internal_gib": 0,
                "min_external_gib": 0,
                "keep_backups": 4,
                "upload_timeout_sec": 10,
                "upload_poll_sec": 0.05,
                "packages": [{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}],
            }), encoding="utf-8")
            env = _make_fake_drive_tools(bin_dir, self.root / f"state-r2-{label}", mode="ok")
            if fail_upload_id is not None:
                _write_exec(
                    bin_dir / "fileproviderctl",
                    "#!/bin/sh\n"
                    f"case \"$2\" in *{fail_upload_id}*) exit 1 ;; esac\n"
                    "echo 'isUploaded = 1;'\n"
                    "echo 'isUploading = 0;'\n"
                    "echo 'hasUnresolvedConflicts = 0;'\n"
                    "echo 'isExcludedFromSync = 0;'\n"
                    "exit 0\n",
                )
            with patch.dict(os.environ, {"PATH": env["PATH"]}), \
                 patch.object(db, "wait_uploaded", return_value=True):
                rc = db.main(["--config", str(cfg_path), "--now", f"2026-12-0{current_day}T09:00:00+08:00"])
            self.assertEqual(rc, 0)
            return dest, json.loads(rec_path.read_text(encoding="utf-8"))

        # (1) 5 good + 1 uncertain (keep=4 -> need prune) -> prune_skipped=True, backup_count=6
        dest1, rec1 = run_case("5-uncertain", (1, 2, 3, 4), 5, uncertain_id="2026-11-30-090000")
        self.assertIs(rec1["ok"], True)
        self.assertIs(rec1["prune_skipped"], True)
        self.assertEqual(rec1["backup_count"], 6)
        self.assertEqual(rec1["warnings"].count(warn_msg), 1)
        self.assertTrue(any("不確定" in w for w in rec1["warnings"]))
        self.assertTrue((dest1 / "2026-12-01-090000").is_dir())

        # (2) 2 good + 1 uncertain (keep=4 -> nothing to prune) -> prune_skipped=False, backup_count=3
        _, rec2 = run_case("2-uncertain", (1,), 2, uncertain_id="2026-11-30-090000")
        self.assertIs(rec2["ok"], True)
        self.assertIs(rec2["prune_skipped"], False)
        self.assertEqual(rec2["backup_count"], 3)
        self.assertNotIn(warn_msg, rec2["warnings"])
        self.assertTrue(any("不確定" in w for w in rec2["warnings"]))

        # (3) 5 good, retained backup upload unverified (keep=4 -> need prune) -> prune_skipped=True, backup_count=5
        dest3, rec3 = run_case("5-unup", (1, 2, 3, 4), 5, fail_upload_id="2026-12-02-090000")
        self.assertIs(rec3["ok"], True)
        self.assertIs(rec3["prune_skipped"], True)
        self.assertEqual(rec3["backup_count"], 5)
        self.assertEqual(rec3["warnings"].count(warn_msg), 1)
        self.assertTrue(any("上傳狀態未確認" in w for w in rec3["warnings"]))
        self.assertTrue((dest3 / "2026-12-01-090000").is_dir())

        # (4) 2 good + -FAILED, upload unverified (keep=4 -> nothing to prune) -> prune_skipped=False, backup_count=2
        dest4, rec4 = run_case("2-failed-unup", (1,), 2, failed_id="2026-11-30-090000-FAILED", fail_upload_id="2026-12-01-090000")
        self.assertIs(rec4["ok"], True)
        self.assertIs(rec4["prune_skipped"], False)
        self.assertEqual(rec4["backup_count"], 2)
        self.assertNotIn(warn_msg, rec4["warnings"])
        self.assertTrue(any("上傳狀態未確認" in w for w in rec4["warnings"]))
        self.assertTrue((dest4 / "2026-11-30-090000-FAILED").is_dir())

    def test_ops_backup_01_rmtree_failure_marks_prune_skipped_and_alerts_summary(self):
        ha_pending_dir = Path(__file__).resolve().parents[1] / "ha-pending"
        if str(ha_pending_dir) not in sys.path:
            sys.path.insert(0, str(ha_pending_dir))
        import ops_prod_check as opc  # noqa: E402

        locked_dirs = []
        try:
            (self.src / "sample.txt").write_bytes(b"fake-archive-bytes")
            launch_agents = self.root / "LaunchAgents"
            launch_agents.mkdir(exist_ok=True)
            (launch_agents / "local.jcv.drive-backup.plist").write_text("stub", encoding="utf-8")

            for idx, run_id in enumerate(("2026-12-06-090000", "2026-12-13-090000", "2026-12-20-090000", "2026-12-27-090000")):
                d = self.dest / run_id
                d.mkdir(parents=True, exist_ok=True)
                content = b"fake-archive-bytes"
                (d / "p.tar.gz").write_bytes(content)
                sha = hashlib.sha256(content).hexdigest()
                (d / "backup-receipt.json").write_text(json.dumps({
                    "tool": db.TOOL_NAME,
                    "ok": True,
                    "run_id": run_id,
                    "package_names": ["p"],
                    "started_at": "2026-12-01T09:00:00+08:00",
                    "finished_at": "2026-12-01T09:01:00+08:00",
                    "packages": [{
                        "name": "p", "ok": True, "uploaded": True, "file_count": 1,
                        "size": len(content), "source_bytes": len(content), "sha256": sha,
                        "files": [{"name": "p.tar.gz", "size": len(content)}],
                    }],
                }), encoding="utf-8")
                if idx == 0:
                    locked = d / "locked"
                    locked.mkdir()
                    (locked / "f.txt").write_text("cannot delete", encoding="utf-8")
                    locked.chmod(0o500)
                    locked_dirs.append(locked)

            failed_locked = self.dest / "2026-12-01-090000-FAILED" / "locked"
            failed_locked.mkdir(parents=True)
            (failed_locked / "f.txt").write_text("old failed", encoding="utf-8")
            failed_locked.chmod(0o500)
            locked_dirs.append(failed_locked)

            cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["sample.txt"], "exclude": []}])
            fake_env = _make_fake_drive_tools(self.bin, self.state, mode="ok")
            with patch.dict(os.environ, {"PATH": fake_env["PATH"]}), patch.object(db, "wait_uploaded", return_value=True):
                rc = db.main(["--config", str(cfg), "--now", "2027-01-03T09:00:00+08:00"])

            rec = json.loads(self.receipt.read_text(encoding="utf-8"))
            self.assertEqual(rc, 0)
            self.assertIs(rec["ok"], True)
            self.assertIs(rec["prune_skipped"], True)
            self.assertEqual(len(rec.get("prune_errors", [])), 2)
            joined = "\n".join(rec["prune_errors"])
            self.assertIn("2026-12-06-090000", joined)
            self.assertIn("2026-12-01-090000-FAILED", joined)
            chk = opc.drive_backup_check(self.receipt, launch_agents, datetime.fromisoformat("2027-01-03T09:05:00+08:00"))
            self.assertEqual(chk["status"], "log_error")
            self.assertIn("刪舊備份失敗", chk["detail"])
        finally:
            for ld in locked_dirs:
                if ld.exists():
                    try:
                        ld.chmod(0o700)
                    except OSError:
                        pass

    def test_ast_guard_prune_worker_never_returns_constant_completed_true(self):
        import ast
        db_path = Path(db.__file__).resolve()
        src = db_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(db_path))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_prune_worker_exec")
        for node in ast.walk(fn):
            if isinstance(node, ast.Dict):
                for k, v in zip(node.keys, node.values):
                    if isinstance(k, ast.Constant) and k.value == "prune_completed":
                        self.assertFalse(
                            isinstance(v, ast.Constant) and v.value is True,
                            f"{db_path.name}:{node.lineno} _prune_worker_exec 不可回傳常數 prune_completed=True",
                        )


if __name__ == "__main__":
    unittest.main()
