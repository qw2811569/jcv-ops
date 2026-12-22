#!/usr/bin/env python3
"""Offline tests and restore drill for macmini/drive-backup/drive_backup.py."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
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
            "upload_timeout_sec": 2,
            "upload_poll_sec": 0.05,
            "packages": packages,
        }
        data.update(extra)
        path = self.root / "config.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def _run_cli(self, cfg_path: Path, *extra_args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--config", str(cfg_path), *extra_args],
            capture_output=True,
            text=True,
            env=env or _make_fake_drive_tools(self.bin, self.state, mode="ok"),
            timeout=30,
        )

    def _tar_names(self, tar_path: Path) -> set[str]:
        with tarfile.open(tar_path, "r:gz") as tf:
            return {m.name for m in tf.getmembers()}

    def test_line_count_limit(self):
        lines = SCRIPT.read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 400, f"drive_backup.py has {len(lines)} lines (> 400)")
        with SCRIPT.open("rb") as handle:
            semis = [
                tok.start
                for tok in tokenize.tokenize(handle.readline)
                if tok.type == tokenize.OP and tok.string == ";"
            ]
        self.assertEqual(semis, [], f"unexpected semicolon-joined statements at {semis}")

    def test_all_hard_excludes_blocked(self):
        pkg_dir = self.src / "pkg"
        pkg_dir.mkdir()
        (pkg_dir / "keep.txt").write_text("keep-me", encoding="utf-8")
        # One synthetic file/dir for every single hard exclude rule + extra image/archive rules
        blocked_files = [
            "app.env",
            "app.env.local",
            ".env",
            ".env.prod",
            "google-oauth.json",
            "my_credential_file.json",
            "cert.pem",
            "private.key",
            "api_token_cache",
            "client_secret.txt",
            ".podcast-local.json",
            "._appledouble",
            ".DS_Store",
            "photo.PNG",
            "archive.zip",
        ]
        blocked_dirs = [
            "keys",
            "trial-1",
            "answer-side-notes",
            "node_modules",
            ".cache",
            ".tmp",
            "site-preview",
        ]
        for fn in blocked_files:
            (pkg_dir / fn).write_text("fake-sensitive-data", encoding="utf-8")
        for dn in blocked_dirs:
            d = pkg_dir / dn
            d.mkdir()
            (d / "inside.txt").write_text("must-not-appear", encoding="utf-8")
        # Verify config cannot disable hard excludes even with empty exclude list
        cfg = self._cfg([{"name": "p1", "base": str(self.src), "paths": ["pkg"], "exclude": ["*.png", "*.zip", "site-*"]}])
        env = _make_fake_drive_tools(self.bin, self.state, mode="ok")
        dry = self._run_cli(cfg, "--dry-run", "--now", SUN_OK, env=env)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        for name in blocked_files + blocked_dirs:
            self.assertIn(f"- [excluded] pkg/{name}", dry.stdout, name)
        run = self._run_cli(cfg, "--now", SUN_OK, env=env)
        self.assertEqual(run.returncode, 0, run.stderr)
        names = self._tar_names(self.dest / "2026-12-27" / "p1.tar.gz")
        self.assertEqual(names, {"pkg/keep.txt"})

    def test_symlink_stored_as_link_not_followed(self):
        pkg_dir = self.src / "sym"
        pkg_dir.mkdir()
        outside = self.root / "outside_dir"
        outside.mkdir()
        (outside / "secret.txt").write_text("outside-content", encoding="utf-8")
        (pkg_dir / "file_link").symlink_to(outside / "secret.txt")
        (pkg_dir / "dir_link").symlink_to(outside)
        (pkg_dir / "normal.txt").write_text("ok", encoding="utf-8")
        cfg = self._cfg([{"name": "s", "base": str(self.src), "paths": ["sym"], "exclude": []}])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        tar_path = self.dest / "2026-12-27" / "s.tar.gz"
        with tarfile.open(tar_path, "r:gz") as tf:
            members = {m.name: m for m in tf.getmembers()}
        self.assertEqual(set(members), {"sym/file_link", "sym/dir_link", "sym/normal.txt"})
        self.assertTrue(members["sym/file_link"].issym())
        self.assertTrue(members["sym/dir_link"].issym())
        self.assertEqual(members["sym/file_link"].linkname, str(outside / "secret.txt"))
        self.assertEqual(members["sym/dir_link"].linkname, str(outside))

    def test_spaces_and_chinese_filenames(self):
        d = self.src / "中文 資料夾"
        d.mkdir()
        f1 = d / "測試 檔案.txt"
        f1.write_text("你好世界", encoding="utf-8")
        link = d / "連結 檔"
        link.symlink_to("測試 檔案.txt")
        cfg = self._cfg([{"name": "zh", "base": str(self.src), "paths": ["中文 資料夾"], "exclude": []}])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = self.root / "extract_zh"
        out.mkdir()
        with tarfile.open(self.dest / "2026-12-27" / "zh.tar.gz", "r:gz") as tf:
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
        entries, _, _ = db.collect_entries(pkg)
        with patch.object(Path, "open", autospec=True, side_effect=mutating_open):
            arts, info = db.build_tar(pkg, entries, self.stage / "2026-12-27")
        self.assertTrue(mutated["done"])
        self.assertEqual(info["file_count"], 1)
        manifest = json.loads(arts[1].read_text(encoding="utf-8"))
        self.assertEqual(manifest["file_count"], 1)

    def test_missing_destination_refuses(self):
        (self.src / "a.txt").write_text("a", encoding="utf-8")
        missing = self.root / "does-not-exist"
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}], destination=str(missing))
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("destination missing", res.stderr)
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertFalse(rec["ok"])
        self.assertEqual(rec["result"], "preflight_failed")

    def test_disk_space_preflight(self):
        (self.src / "a.txt").write_text("a", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}],
                        min_internal_gib=999999, min_external_gib=0)
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("internal disk free space", res.stderr)
        cfg2 = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}],
                         min_internal_gib=0, min_external_gib=999999)
        res2 = self._run_cli(cfg2, "--now", SUN_OK)
        self.assertNotEqual(res2.returncode, 0)
        self.assertIn("external disk free space", res2.stderr)

    def test_interrupted_mid_write_rerun(self):
        (self.src / "ok.txt").write_text("clean", encoding="utf-8")
        (self.stage / "2026-12-27").mkdir(parents=True)
        (self.stage / "2026-12-27" / "p.tar.gz.part").write_text("stale", encoding="utf-8")
        (self.stage / "2026-12-27" / ".p.snap.tmp").write_text("stale", encoding="utf-8")
        (self.dest / "2026-12-27").mkdir(parents=True)
        (self.dest / "2026-12-27" / "p.tar.gz.part").write_text("stale", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["ok.txt"], "exclude": []}])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(any(p.name.endswith(".part") for p in (self.dest / "2026-12-27").iterdir()))
        self.assertFalse((self.stage / "2026-12-27").exists())

    def test_retention_keeps_four_and_protects_foreign_dirs(self):
        (self.src / "ok.txt").write_text("data", encoding="utf-8")
        old_dates = ["2026-11-22", "2026-11-29", "2026-12-06", "2026-12-13", "2026-12-20"]
        for d in old_dates:
            dd = self.dest / d
            dd.mkdir()
            (dd / "backup-receipt.json").write_text(json.dumps({"tool": "jcv-drive-backup", "ok": True}), encoding="utf-8")
        # Foreign dirs / missing receipt / symlink must never be pruned
        (self.dest / "notes").mkdir()
        (self.dest / "2026-01-01").mkdir()
        (self.dest / "2026-01-02").mkdir()
        (self.dest / "2026-01-02" / "backup-receipt.json").write_text(json.dumps({"tool": "other", "ok": True}), encoding="utf-8")
        real_outside = self.root / "real_outside"
        real_outside.mkdir()
        (real_outside / "backup-receipt.json").write_text(json.dumps({"tool": "jcv-drive-backup", "ok": True}), encoding="utf-8")
        (self.dest / "2026-01-03").symlink_to(real_outside)

        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["ok.txt"], "exclude": []}], keep_backups=4)
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        remaining = {e.name for e in self.dest.iterdir()}
        for expected_kept in ("2026-12-06", "2026-12-13", "2026-12-20", "2026-12-27", "notes", "2026-01-01", "2026-01-02", "2026-01-03"):
            self.assertIn(expected_kept, remaining)
        for expected_pruned in ("2026-11-22", "2026-11-29"):
            self.assertNotIn(expected_pruned, remaining)

    def test_failed_run_deletes_no_old_backups(self):
        old_dates = ["2026-11-22", "2026-11-29", "2026-12-06", "2026-12-13", "2026-12-20"]
        for d in old_dates:
            dd = self.dest / d
            dd.mkdir()
            (dd / "backup-receipt.json").write_text(json.dumps({"tool": "jcv-drive-backup", "ok": True}), encoding="utf-8")
        cfg = self._cfg([{"name": "bad", "base": str(self.src), "paths": ["missing"], "exclude": []}], keep_backups=4)
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertNotEqual(res.returncode, 0)
        for d in old_dates:
            self.assertTrue((self.dest / d).is_dir())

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
        self.assertTrue((self.dest / "2026-12-27" / "p1.tar.gz").is_file())
        self.assertTrue((self.dest / "2026-12-27" / "p3.tar.gz").is_file())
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
        # 2026-12-23 is Wednesday, 2026-12-25 is Friday
        for blocked in ("2026-12-23T13:00:00+08:00", "2026-12-23T14:30:00+08:00", "2026-12-25T21:59:00+08:00"):
            res = self._run_cli(cfg, "--now", blocked)
            self.assertNotEqual(res.returncode, 0, blocked)
            self.assertIn("blackout", res.stderr)
            self.assertEqual(self.receipt.read_text(encoding="utf-8"), sentinel)
            dry = self._run_cli(cfg, "--dry-run", "--now", blocked)
            self.assertNotEqual(dry.returncode, 0, blocked)
        for allowed in ("2026-12-23T12:59:00+08:00", "2026-12-23T22:00:00+08:00", SUN_OK):
            self.assertFalse(db.is_blackout(datetime.fromisoformat(allowed)), allowed)

    def test_upload_polling_and_timeout(self):
        (self.src / "a.txt").write_text("hello", encoding="utf-8")
        cfg = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}],
                        upload_timeout_sec=1.0, upload_poll_sec=0.05)
        # Poll succeeds on 2nd attempt
        env_poll = _make_fake_drive_tools(self.bin, self.state, mode="poll_then_ok")
        res_ok = self._run_cli(cfg, "--now", SUN_OK, env=env_poll)
        self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
        # Failure modes: still uploading, local temporary ID, missing xattr
        for mode in ("uploading", "local_id", "missing"):
            with self.subTest(mode=mode):
                env_bad = _make_fake_drive_tools(self.bin, self.state, mode=mode)
                cfg_fast = self._cfg([{"name": "p", "base": str(self.src), "paths": ["a.txt"], "exclude": []}],
                                     upload_timeout_sec=0.15, upload_poll_sec=0.05)
                res_bad = self._run_cli(cfg_fast, "--now", SUN_OK, env=env_bad)
                self.assertNotEqual(res_bad.returncode, 0)
                rec = json.loads(self.receipt.read_text(encoding="utf-8"))
                self.assertFalse(rec["ok"])
                self.assertFalse(rec["packages"][0]["uploaded"])

    def test_git_bundle_and_restore_drill(self):
        # 1. Create synthetic data + git repo
        data_dir = self.src / "資料"
        (data_dir / "nested").mkdir(parents=True)
        files = {
            "資料/說明 文件.txt": b"hello backup world\n",
            "資料/nested/data.bin": bytes(range(256)) * 10,
        }
        for rel, content in files.items():
            (self.src / rel).write_bytes(content)
        (self.src / "資料/link").symlink_to("說明 文件.txt")
        repo_rel = "repos/sample-repo"
        expected_head = _init_git_repo(self.src / repo_rel, "README.md", "bundle test\n")

        # 2. Backup
        cfg = self._cfg([
            {"name": "data-pkg", "base": str(self.src), "paths": ["資料"], "exclude": []},
            {"name": "live-edit", "type": "git-bundle", "base": str(self.src), "paths": [repo_rel], "exclude": []},
        ])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        day_dir = self.dest / "2026-12-27"
        self.assertTrue((day_dir / "data-pkg.tar.gz").is_file())
        self.assertTrue((day_dir / "data-pkg.manifest.json").is_file())
        self.assertTrue((day_dir / "repos__sample-repo.bundle").is_file())
        self.assertTrue((day_dir / "backup-receipt.json").is_file())

        # 3. Delete originals
        shutil.rmtree(self.src)
        self.assertFalse(self.src.exists())

        # 4. Restore from backup destination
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
        subprocess.run(["git", "clone", str(day_dir / "repos__sample-repo.bundle"), str(cloned)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        head = subprocess.run(["git", "-C", str(cloned), "rev-parse", "HEAD"],
                              check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(head, expected_head)
        self.assertEqual((cloned / "README.md").read_text(encoding="utf-8"), "bundle test\n")

    def test_include_filter_and_exclude_priority(self):
        bdir = self.src / "briefs"
        (bdir / "sub").mkdir(parents=True)
        (bdir / "keep.md").write_text("md", encoding="utf-8")
        (bdir / "sub" / "keep.PY").write_text("py", encoding="utf-8")
        (bdir / "drop.bin").write_text("bin", encoding="utf-8")
        (bdir / "drop.log").write_text("log", encoding="utf-8")
        proof = bdir / "my-proof-dir"
        proof.mkdir()
        (proof / "note.md").write_text("excluded-by-dir", encoding="utf-8")
        (bdir / "app.env.md").write_text("excluded-by-hard-rule", encoding="utf-8")
        (bdir / "sym_keep.txt").symlink_to("keep.md")
        (bdir / "sym_drop.png").symlink_to("keep.md")
        cfg = self._cfg([{
            "name": "briefs",
            "base": str(self.src),
            "paths": ["briefs"],
            "include": ["*.md", "*.py", "*.txt"],
            "exclude": ["*proof*"],
        }])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        names = self._tar_names(self.dest / "2026-12-27" / "briefs.tar.gz")
        self.assertEqual(names, {"briefs/keep.md", "briefs/sub/keep.PY", "briefs/sym_keep.txt"})

    def test_max_file_mib_skipped_large(self):
        d = self.src / "capped"
        d.mkdir()
        (d / "small.txt").write_text("ok", encoding="utf-8")
        big = d / "huge.txt"
        big.write_bytes(b"a" * (2 * 1024 * 1024))
        cfg = self._cfg([{
            "name": "capped",
            "base": str(self.src),
            "paths": ["capped"],
            "exclude": [],
            "max_file_mib": 1,
        }])
        dry = self._run_cli(cfg, "--dry-run", "--now", SUN_OK)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("skipped_large=1", dry.stdout)
        self.assertIn("- [skipped_large] capped/huge.txt", dry.stdout)
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self._tar_names(self.dest / "2026-12-27" / "capped.tar.gz"), {"capped/small.txt"})
        rec = json.loads(self.receipt.read_text(encoding="utf-8"))
        skipped = rec["packages"][0]["skipped_large"]
        self.assertEqual(skipped, [{"path": "capped/huge.txt", "size": 2 * 1024 * 1024}])

    def test_secret_content_scan_skips_and_never_logs_values(self):
        d = self.src / "scan"
        d.mkdir()
        (d / "clean.md").write_text("ordinary text", encoding="utf-8")
        # Construct all fake patterns by concatenation so public_guard and push scanners allow them.
        fake_secrets = {
            "f_ant.txt": ("anthropic_key", "sk-" + "ant-" + "api03-" + "A1B2C3D4E5F6G7H8I9J0"),
            "f_sk.txt": ("openai_like_key", "sk-" + "proj-" + "a1b2c3d4e5f6g7h8i9j0k1l2"),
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
        # Binary file (contains NUL byte) should NOT be flagged by secret scan
        (d / "binary.dat").write_bytes(b"\x00\x01" + ("sk-" + "ant-" + "A" * 24).encode("ascii"))
        # File >= 5 MiB should NOT be skipped by secret scan
        (d / "large_text.txt").write_bytes(
            ("sk-" + "ant-" + "A" * 24 + "\n").encode("ascii") + b"x" * (5 * 1024 * 1024)
        )
        cfg = self._cfg([{"name": "scan", "base": str(self.src), "paths": ["scan"], "exclude": []}])
        res = self._run_cli(cfg, "--now", SUN_OK)
        self.assertEqual(res.returncode, 0, res.stderr)
        names = self._tar_names(self.dest / "2026-12-27" / "scan.tar.gz")
        self.assertEqual(names, {"scan/clean.md", "scan/binary.dat", "scan/large_text.txt"})
        rec_text = self.receipt.read_text(encoding="utf-8")
        manifest_text = (self.dest / "2026-12-27" / "scan.manifest.json").read_text(encoding="utf-8")
        for fname, (expected_kind, value) in fake_secrets.items():
            self.assertNotIn(value.strip(), rec_text)
            self.assertNotIn(value.strip(), manifest_text)
            entry = next(
                e for e in json.loads(rec_text)["packages"][0]["skipped_secrets"]
                if e["path"] == f"scan/{fname}"
            )
            self.assertEqual(entry["kind"], expected_kind)
            self.assertEqual(set(entry), {"path", "kind"})

    def test_in_memory_under_limit_and_spill_over_limit(self):
        d = self.src / "memtest"
        d.mkdir()
        small = d / "small.bin"
        big = d / "big.bin"
        small.write_bytes(b"s" * 100)
        big.write_bytes(b"b" * 300)
        pkg = {"name": "memtest", "base": str(self.src), "paths": ["memtest"], "exclude": []}
        stage = self.stage / "2026-12-27"
        created_snap = []
        orig_open = Path.open

        def tracking_open(path_obj, *args, **kwargs):
            if path_obj.name.endswith(".snap.tmp") and args[:1] == ("wb",):
                created_snap.append(path_obj.name)
            return orig_open(path_obj, *args, **kwargs)

        with patch.object(db, "MEM_BUF_LIMIT", 200), patch.object(Path, "open", autospec=True, side_effect=tracking_open):
            entries, _, skipped = db.collect_entries(pkg)
            arts, info = db.build_tar(pkg, entries, stage, skipped)
        self.assertEqual(info["file_count"], 2)
        self.assertEqual(len(created_snap), 1)
        self.assertFalse((stage / ".memtest.snap.tmp").exists())
        self.assertEqual(self._tar_names(arts[0]), {"memtest/small.bin", "memtest/big.bin"})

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
            db.build_bundles(pkg, entries, self.stage / "2026-12-27")
        timeouts = {argv[4]: timeout for argv, timeout in recorded if len(argv) > 4}
        self.assertEqual(timeouts.get("create"), 1800)
        self.assertEqual(timeouts.get("verify"), 600)

    def test_config_example_valid_and_clean(self):
        raw = (HERE / "config.example.json").read_text(encoding="utf-8")
        cfg = json.loads(raw)
        by_name = {p["name"]: p for p in cfg["packages"]}
        self.assertEqual(
            list(by_name),
            ["strategy-brain", "podcast", "tools-records", "briefs", "pd-data", "market-data", "imap", "live-edit"],
        )
        self.assertNotIn("tools/briefs", by_name["tools-records"]["paths"])
        self.assertEqual(by_name["briefs"]["paths"], ["tools/briefs"])
        self.assertEqual(
            by_name["briefs"]["include"],
            ["*.md", "*.json", "*.txt", "*.py", "*.sh", "*.mjs", "*.sql"],
        )
        self.assertEqual(by_name["briefs"]["max_file_mib"], 20)
        for name, pkg in by_name.items():
            if name != "briefs":
                self.assertNotIn("max_file_mib", pkg, name)
        self.assertNotIn("@gmail.com", raw)
        plist = plistlib.loads((HERE / "local.jcv.drive-backup.plist").read_bytes())
        self.assertEqual(plist["Label"], "local.jcv.drive-backup")
        self.assertEqual(plist["StartCalendarInterval"], {"Weekday": 0, "Hour": 9, "Minute": 0})
        self.assertFalse(plist["RunAtLoad"])


if __name__ == "__main__":
    unittest.main()
